"""Pruebas reales del renderer OpenGL ES 3.0 (caronte/gfx/caronte_gles.c) sobre Mesa EGL headless.

Decisión de proyecto (Regla 5): estas pruebas abren un contexto OpenGL ES 3.0
real con EGL/Mesa sin mocks, compilan shaders GLSL ES 3.00 reales (incluyendo
uno traducido por pica_glsl.py desde binario DVLB), procesan listas binarias de
comandos PICA200 y verifican los píxeles RGBA8 rasterizados.
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import struct
import subprocess

from caronte.pica_glsl import translate_vertex_shader_to_glsl
from caronte.pica_shader import parse_dvlb
from caronte.verifier import _find_c_compiler

_ROOT = Path(__file__).resolve().parent.parent
_HLE_DIR = _ROOT / "caronte" / "hle"
_GFX_DIR = _ROOT / "caronte" / "gfx"
_PICA_C = _HLE_DIR / "caronte_pica_cmd.c"
_GSP_C = _HLE_DIR / "caronte_gsp.c"
_SRV_C = _HLE_DIR / "caronte_srv.c"
_HLE_C = _HLE_DIR / "caronte_hle.c"
_PICA_TEX_C = _GFX_DIR / "caronte_pica_tex.c"
_GLES_C = _GFX_DIR / "caronte_gles.c"

_EGL_HARNESS_C = r"""
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "caronte_gles.h"

#ifndef EGL_PLATFORM_SURFACELESS_MESA
#define EGL_PLATFORM_SURFACELESS_MESA 0x31DD
#endif

static EGLDisplay g_dpy = EGL_NO_DISPLAY;
static EGLContext g_ctx = EGL_NO_CONTEXT;
static EGLSurface g_surf = EGL_NO_SURFACE;
static CaronteGles g_gles;
static CarontePica g_pica;

int harness_init(uint32_t width, uint32_t height) {
    PFNEGLGETPLATFORMDISPLAYEXTPROC get_platform_dpy =
        (PFNEGLGETPLATFORMDISPLAYEXTPROC)eglGetProcAddress("eglGetPlatformDisplayEXT");
    if (get_platform_dpy) {
        g_dpy = get_platform_dpy(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, NULL);
    }
    if (g_dpy == EGL_NO_DISPLAY) {
        g_dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    }
    if (g_dpy == EGL_NO_DISPLAY) {
        return 0;
    }
    if (!eglInitialize(g_dpy, NULL, NULL)) {
        return 0;
    }
    if (!eglBindAPI(EGL_OPENGL_ES_API)) {
        return 0;
    }

    const EGLint cfg_attrs[] = {
        EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
        EGL_RED_SIZE, 8,
        EGL_GREEN_SIZE, 8,
        EGL_BLUE_SIZE, 8,
        EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 24,
        EGL_NONE
    };
    EGLConfig cfg = NULL;
    EGLint num_cfg = 0;
    if (!eglChooseConfig(g_dpy, cfg_attrs, &cfg, 1, &num_cfg) || num_cfg < 1) {
        return 0;
    }

    const EGLint pbuf_attrs[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE};
    g_surf = eglCreatePbufferSurface(g_dpy, cfg, pbuf_attrs);
    const EGLint ctx_attrs[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
    g_ctx = eglCreateContext(g_dpy, cfg, EGL_NO_CONTEXT, ctx_attrs);
    if (g_ctx == EGL_NO_CONTEXT) {
        return 0;
    }
    if (!eglMakeCurrent(g_dpy, g_surf, g_surf, g_ctx)) {
        return 0;
    }

    if (!caronte_gles_init(&g_gles, width, height)) {
        return 0;
    }
    CarontePicaCallbacks cbs = {0};
    caronte_gles_bind_pica(&g_gles, &cbs);
    return caronte_pica_init(&g_pica, NULL, &cbs);
}

void harness_shutdown(void) {
    caronte_gles_destroy(&g_gles);
    if (g_dpy != EGL_NO_DISPLAY) {
        eglMakeCurrent(g_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        if (g_ctx != EGL_NO_CONTEXT) {
            eglDestroyContext(g_dpy, g_ctx);
        }
        if (g_surf != EGL_NO_SURFACE) {
            eglDestroySurface(g_dpy, g_surf);
        }
        eglTerminate(g_dpy);
    }
    g_dpy = EGL_NO_DISPLAY;
    g_ctx = EGL_NO_CONTEXT;
    g_surf = EGL_NO_SURFACE;
}

int harness_register_program(
    uint64_t code_hash,
    uint32_t entrypoint,
    const char *vert_src,
    const char *frag_src
) {
    uint32_t prog_id = 0u;
    return caronte_gles_register_program(&g_gles, code_hash, entrypoint, vert_src, frag_src, &prog_id);
}

uint64_t harness_hash_words(const uint32_t *words, uint32_t count) {
    return caronte_gles_hash_words(words, count);
}

void harness_clear(float r, float g, float b, float a) {
    caronte_gles_clear(&g_gles, r, g, b, a);
}

uint32_t harness_process_cmds(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t cmd_addr,
    uint32_t cmd_size
) {
    return caronte_pica_process_command_list(&g_pica, mem, mem_base, mem_size, cmd_addr, cmd_size);
}

int harness_read_pixels(uint8_t *out, uint32_t out_size) {
    return caronte_gles_read_pixels(&g_gles, out, out_size);
}

uint32_t harness_draws_executed(void) { return g_gles.draws_executed; }
uint32_t harness_dropped_draws(void) { return g_gles.dropped_draws; }
const char *harness_last_error(void) { return g_gles.last_error; }
"""


def _pica_packet(reg_id: int, params: list[int], *, mask: int = 0xF, consecutive: bool = False) -> bytes:
    extra = len(params) - 1
    header = (
        (reg_id & 0xFFFF)
        | ((mask & 0xF) << 16)
        | ((extra & 0xFF) << 20)
        | ((1 if consecutive else 0) << 31)
    )
    words = [params[0], header, *params[1:]]
    if extra & 1:
        words.append(0xDEAD0000)
    return struct.pack(f"<{len(words)}I", *words)


def _pack_f24(val: float) -> int:
    bits = struct.unpack("<I", struct.pack("<f", val))[0]
    sign = (bits >> 31) & 1
    exp32 = (bits >> 23) & 0xFF
    mant32 = bits & 0x7FFFFF
    if exp32 == 0 and mant32 == 0:
        return sign << 23
    exp24 = exp32 - 64
    return (sign << 23) | ((exp24 & 0x7F) << 16) | ((mant32 >> 7) & 0xFFFF)


def _pack_vec4_f24(x: float, y: float, z: float, w: float) -> list[int]:
    rw, rz, ry, rx = _pack_f24(w), _pack_f24(z), _pack_f24(y), _pack_f24(x)
    w0 = ((rw & 0xFFFFFF) << 8) | ((rz >> 16) & 0xFF)
    w1 = ((rz & 0xFFFF) << 16) | ((ry >> 8) & 0xFFFF)
    w2 = ((ry & 0xFF) << 24) | (rx & 0xFFFFFF)
    return [w0, w1, w2]


def _build_dvlb_shift_shader() -> tuple[bytes, list[int]]:
    """Construye un vertex shader binario PICA200 sintético: o0 = v0 + c0; o1 = v1; end."""
    # opdesc 0: dst_mask=0xF, swz1=xyzw (0x1B), swz2=xyzw (0x1B)
    opdesc0 = 0xF | (0x1B << 5) | (0x1B << 14)
    # En formato 1 PICA200, src1 (7 bits) direcciona c0..c95 (0x20..0x7F) y src2 (5 bits) v/r.
    ins_add = (0x00 << 26) | (0 << 21) | (0x20 << 12) | (0x00 << 7) | 0
    # mov o1 (dst=1), v1 (src1=0x01)
    ins_mov = (0x13 << 26) | (1 << 21) | (0x01 << 12) | 0
    # end (op=0x22)
    ins_end = 0x22 << 26
    instructions = [ins_add, ins_mov, ins_end]
    opdescs = [opdesc0]

    code_off = 0x28
    opdesc_off = code_off + len(instructions) * 4
    dvlp_sym_off = opdesc_off + len(opdescs) * 8
    dvlp = struct.pack(
        "<4sIIIIIIIII",
        b"DVLP",
        0x1002,
        code_off,
        len(instructions),
        opdesc_off,
        len(opdescs),
        0,
        0,
        dvlp_sym_off,
        0,
    )
    dvlp += struct.pack(f"<{len(instructions)}I", *instructions)
    for d in opdescs:
        dvlp += struct.pack("<II", d, 0)

    outputs = [(0, 0), (2, 1)]  # position -> o0, color -> o1
    out_off = 0x40
    dvle = struct.pack(
        "<4sHBBIIIIIIIIIIIIII",
        b"DVLE",
        0x1002,
        0,  # vertex
        0,
        0,  # main_offset
        len(instructions),  # endmain_offset
        0,
        0,
        out_off,
        0,  # consts
        out_off,
        0,  # labels
        out_off,
        len(outputs),
        out_off + len(outputs) * 8,
        0,  # uniforms
        out_off + len(outputs) * 8,
        0,  # sym table
    )
    for sem, reg_id in outputs:
        dvle += struct.pack("<HHBBH", sem, reg_id, 0xF, 0, 0)

    dvlb_hdr_size = 12
    dvle_offset = dvlb_hdr_size + len(dvlp)
    dvlb = struct.pack("<4sII", b"DVLB", 1, dvle_offset) + dvlp + dvle
    return dvlb, instructions


def _build_gles_harness(tmp_path: Path) -> ctypes.CDLL:
    harness_src = tmp_path / "gles_harness.c"
    so_path = tmp_path / "gles_test.so"
    harness_src.write_text(_EGL_HARNESS_C, encoding="utf-8")

    compiler = _find_c_compiler()
    c_flags = [
        "-fPIC",
        "-O1",
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        f"-I{_HLE_DIR}",
        f"-I{_GFX_DIR}",
    ]
    objs = []
    for src in (_HLE_C, _SRV_C, _GSP_C, _PICA_C, _PICA_TEX_C, _GLES_C, harness_src):
        obj = tmp_path / f"{src.stem}.o"
        comp = subprocess.run(
            [compiler, "-c", *c_flags, "-o", str(obj), str(src)],
            capture_output=True,
            text=True,
        )
        assert comp.returncode == 0, comp.stderr or comp.stdout
        objs.append(str(obj))

    link = subprocess.run(
        [
            compiler,
            "-shared",
            "-Wl,--no-undefined",
            "-o",
            str(so_path),
            *objs,
            "-lEGL",
            "-lGLESv2",
        ],
        capture_output=True,
        text=True,
    )
    assert link.returncode == 0, link.stderr or link.stdout

    lib = ctypes.CDLL(str(so_path))
    lib.harness_init.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    lib.harness_init.restype = ctypes.c_int
    lib.harness_register_program.argtypes = [
        ctypes.c_uint64,
        ctypes.c_uint32,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    lib.harness_register_program.restype = ctypes.c_int
    lib.harness_hash_words.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_uint32]
    lib.harness_hash_words.restype = ctypes.c_uint64
    lib.harness_clear.argtypes = [ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
    lib.harness_process_cmds.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    lib.harness_process_cmds.restype = ctypes.c_uint32
    lib.harness_read_pixels.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.harness_read_pixels.restype = ctypes.c_int
    lib.harness_draws_executed.restype = ctypes.c_uint32
    lib.harness_dropped_draws.restype = ctypes.c_uint32
    lib.harness_last_error.restype = ctypes.c_char_p
    return lib


def _pixel_at(rgba: bytes, width: int, x: int, y: int) -> tuple[int, int, int, int]:
    off = (y * width + x) * 4
    return (rgba[off], rgba[off + 1], rgba[off + 2], rgba[off + 3])


def test_gles_draw_arrays_triangle_via_pica_command_list(tmp_path: Path) -> None:
    lib = _build_gles_harness(tmp_path)
    width, height = 64, 64
    assert lib.harness_init(width, height) == 1
    try:
        vs_src = (
            b"#version 300 es\n"
            b"precision highp float;\n"
            b"in vec4 v0;\n"
            b"in vec4 v1;\n"
            b"out vec4 out_color;\n"
            b"void main() {\n"
            b"    gl_Position = v0;\n"
            b"    out_color = v1;\n"
            b"}\n"
        )
        assert lib.harness_register_program(0, 0, vs_src, None) == 1
        lib.harness_clear(0.0, 0.0, 0.5, 1.0)

        base = 0x14000000
        vbo_off = 0x000
        cmd_off = 0x200
        mem = ctypes.create_string_buffer(0x1000)

        # 3 vértices (pos vec4 + color vec4 = 32 bytes stride) cubriendo el centro.
        verts = struct.pack(
            "<24f",
            0.0, 0.6, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0,
            -0.6, -0.6, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0,
            0.6, -0.6, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0,
        )
        mem[vbo_off : vbo_off + len(verts)] = verts

        # attr0 = float4 (nibble 0xF), attr1 = float4 (nibble 0xF) -> fmt_lo = 0xFF
        # buf0: offset=0, cfg1=0x10 (slot0=attr0, slot1=attr1), cfg2=(2<<28)|(32<<16)
        cmds = b"".join(
            [
                _pica_packet(0x040, [0]),  # culling desactivado
                _pica_packet(0x041, [_pack_f24(width / 2.0)]),
                _pica_packet(0x043, [_pack_f24(height / 2.0)]),
                _pica_packet(0x068, [0]),
                _pica_packet(0x200, [(base + vbo_off) >> 3]),
                _pica_packet(0x201, [0x000000FF]),
                _pica_packet(0x202, [0x10000000]),
                _pica_packet(0x203, [0, 0x00000010, (2 << 28) | (32 << 16)], consecutive=True),
                _pica_packet(0x25E, [0]),  # GL_TRIANGLES
                _pica_packet(0x228, [3]),
                _pica_packet(0x22A, [0]),
                _pica_packet(0x22E, [1]),  # DRAWARRAYS
                _pica_packet(0x010, [1]),  # FINALIZE
            ]
        )
        mem[cmd_off : cmd_off + len(cmds)] = cmds

        res = lib.harness_process_cmds(mem, base, len(mem), base + cmd_off, len(cmds))
        assert res == 0
        assert lib.harness_draws_executed() == 1
        assert lib.harness_dropped_draws() == 0

        pixels = ctypes.create_string_buffer(width * height * 4)
        assert lib.harness_read_pixels(pixels, len(pixels)) == 1
        rgba = pixels.raw

        center = _pixel_at(rgba, width, width // 2, height // 2)
        corner = _pixel_at(rgba, width, 2, 2)
        assert center == (255, 0, 0, 255)
        assert corner[0] == 0 and corner[1] == 0 and abs(corner[2] - 128) <= 2 and corner[3] == 255
    finally:
        lib.harness_shutdown()


def test_gles_real_pica_glsl_shader_float24_uniforms_and_draw_elements(tmp_path: Path) -> None:
    dvlb_bytes, ins_words = _build_dvlb_shift_shader()
    lib_dvlb = parse_dvlb(dvlb_bytes)
    glsl_vs = translate_vertex_shader_to_glsl(lib_dvlb, dvle_index=0)
    assert "uniform vec4 c[96];" in glsl_vs
    assert "out vec4 out_color;" in glsl_vs

    lib = _build_gles_harness(tmp_path)
    width, height = 64, 64
    assert lib.harness_init(width, height) == 1
    try:
        c_words = (ctypes.c_uint32 * len(ins_words))(*ins_words)
        code_hash = lib.harness_hash_words(c_words, len(ins_words))
        assert lib.harness_register_program(code_hash, 0, glsl_vs.encode("utf-8"), None) == 1
        lib.harness_clear(0.0, 0.0, 0.0, 1.0)

        base = 0x14000000
        vbo_off = 0x000
        ibo_off = 0x100
        cmd_off = 0x200
        mem = ctypes.create_string_buffer(0x1000)

        # Triángulo pequeño verde centrado alrededor de (0, 0); al sumar c[0]=(+0.5, +0.5, 0, 0)
        # se desplazará exactamente al cuadrante superior derecho (+0.5, +0.5).
        verts = struct.pack(
            "<24f",
            0.0, 0.25, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0,
            -0.25, -0.25, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0,
            0.25, -0.25, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0,
        )
        indices = struct.pack("<3H", 0, 1, 2)
        mem[vbo_off : vbo_off + len(verts)] = verts
        mem[ibo_off : ibo_off + len(indices)] = indices

        shift_f24 = _pack_vec4_f24(0.5, 0.5, 0.0, 0.0)
        cmds = b"".join(
            [
                # Subir el binario VSH real para que caronte_gles haga auto-match por hash.
                _pica_packet(0x2BA, [0]),
                _pica_packet(0x2CB, [0]),
                _pica_packet(0x2CC, ins_words, consecutive=False),
                # Subir uniforme c[0] en formato float24.
                _pica_packet(0x2C0, [0x00000000]),
                _pica_packet(0x2C1, shift_f24, consecutive=False),
                # Configurar atributos e índice uint16 (bit 31 = 1).
                _pica_packet(0x200, [(base + vbo_off) >> 3]),
                _pica_packet(0x201, [0x000000FF]),
                _pica_packet(0x202, [0x10000000]),
                _pica_packet(0x203, [0, 0x00000010, (2 << 28) | (32 << 16)], consecutive=True),
                _pica_packet(0x227, [0x80000000 | (ibo_off - vbo_off)]),
                _pica_packet(0x228, [3]),
                _pica_packet(0x22F, [1]),  # DRAWELEMENTS
                _pica_packet(0x010, [1]),
            ]
        )
        mem[cmd_off : cmd_off + len(cmds)] = cmds

        res = lib.harness_process_cmds(mem, base, len(mem), base + cmd_off, len(cmds))
        assert res == 0
        assert lib.harness_draws_executed() == 1
        assert lib.harness_dropped_draws() == 0

        pixels = ctypes.create_string_buffer(width * height * 4)
        assert lib.harness_read_pixels(pixels, len(pixels)) == 1
        rgba = pixels.raw

        # En NDC (+0.5, +0.5) corresponde al píxel (3*width/4, 3*height/4).
        shifted = _pixel_at(rgba, width, (3 * width) // 4, (3 * height) // 4)
        origin = _pixel_at(rgba, width, width // 2, height // 2)
        assert shifted == (0, 255, 0, 255)
        assert origin == (0, 0, 0, 255)
    finally:
        lib.harness_shutdown()


def test_gles_honest_shader_and_bounds_errors(tmp_path: Path) -> None:
    lib = _build_gles_harness(tmp_path)
    assert lib.harness_init(32, 32) == 1
    try:
        # 1) Shader con error de sintaxis -> fallo explícito y last_error poblado.
        bad_vs = b"#version 300 es\nvoid main() { esto_no_compila }\n"
        assert lib.harness_register_program(0, 0, bad_vs, None) == 0
        err = lib.harness_last_error().decode("utf-8", errors="replace")
        assert len(err) > 0

        # 2) Shader válido pero buffer de vértices fuera de rango -> dropped_draws = 1 sin crash.
        good_vs = (
            b"#version 300 es\n"
            b"precision highp float;\n"
            b"in vec4 v0;\n"
            b"out vec4 out_color;\n"
            b"void main() { gl_Position = v0; out_color = vec4(1.0); }\n"
        )
        assert lib.harness_register_program(0, 0, good_vs, None) == 1

        base = 0x14000000
        mem = ctypes.create_string_buffer(0x200)
        cmds = b"".join(
            [
                _pica_packet(0x200, [(base + 0x10000) >> 3]),  # Fuera de [base, base + 0x200]
                _pica_packet(0x201, [0x0000000F]),
                _pica_packet(0x202, [0x00000000]),
                _pica_packet(0x203, [0, 0x00000000, (1 << 28) | (16 << 16)], consecutive=True),
                _pica_packet(0x228, [3]),
                _pica_packet(0x22E, [1]),
            ]
        )
        mem[0 : len(cmds)] = cmds

        res = lib.harness_process_cmds(mem, base, len(mem), base, len(cmds))
        assert res == 0
        assert lib.harness_draws_executed() == 0
        assert lib.harness_dropped_draws() == 1
        assert "fuera de rango" in lib.harness_last_error().decode("utf-8", errors="replace")
    finally:
        lib.harness_shutdown()


def _encode_morton_8x8(pixels_rgba: list[tuple[int, int, int, int]], width: int, height: int, fmt: int) -> bytes:
    """Codifica independientemente una imagen lineal RGBA8 al orden Morton 8x8 de PICA200."""
    assert width % 8 == 0 and height % 8 == 0
    bpp = {0: 4, 3: 2, 4: 2}[fmt]
    out = bytearray(width * height * bpp)
    tiles_per_row = width // 8
    for y in range(height):
        for x in range(width):
            lx, ly = x & 7, y & 7
            morton = (
                (lx & 1)
                | ((ly & 1) << 1)
                | ((lx & 2) << 1)
                | ((ly & 2) << 2)
                | ((lx & 4) << 2)
                | ((ly & 4) << 3)
            )
            tile_idx = (y // 8) * tiles_per_row + (x // 8)
            off = (tile_idx * 64 + morton) * bpp
            r, g, b, a = pixels_rgba[y * width + x]
            if fmt == 0:  # RGBA8 -> ABGR en RAM PICA200
                out[off : off + 4] = bytes([a, b, g, r])
            elif fmt == 3:  # RGB565
                raw = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
                struct.pack_into("<H", out, off, raw)
            elif fmt == 4:  # RGBA4
                raw = ((r >> 4) << 12) | ((g >> 4) << 8) | ((b >> 4) << 4) | (a >> 4)
                struct.pack_into("<H", out, off, raw)
    return bytes(out)


def _tev_passthrough_stages(start_stage: int) -> bytes:
    """Configura etapas TEV sobrantes como passthrough hardware (Previous + Replace)."""
    bases = [0x0C0, 0x0C8, 0x0D0, 0x0D8, 0x0F0, 0x0F8]
    chunks: list[bytes] = []
    for base in bases[start_stage:]:
        chunks.append(_pica_packet(base, [0x000F000F, 0, 0, 0, 0], consecutive=True))
    return b"".join(chunks)


def test_pica_tex_morton_8x8_decoding_and_bounds(tmp_path: Path) -> None:
    lib = _build_gles_harness(tmp_path)
    lib.caronte_pica_tex_decode_rgba8.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    lib.caronte_pica_tex_decode_rgba8.restype = ctypes.c_int

    width, height = 16, 8
    # Imagen con dos bloques 8x8 y valores distintos en cada (x, y).
    pixels = [
        ((x * 17) & 0xF0, (y * 31) & 0xF0, ((x + y) * 11) & 0xF0, 0xF0 if (x + y) % 2 == 0 else 0x50)
        for y in range(height)
        for x in range(width)
    ]

    for fmt in (0, 3, 4):
        src = _encode_morton_8x8(pixels, width, height, fmt)
        dst = ctypes.create_string_buffer(width * height * 4)
        ok = lib.caronte_pica_tex_decode_rgba8(src, len(src), fmt, width, height, dst, len(dst))
        assert ok == 1
        out = dst.raw
        for y in range(height):
            for x in range(width):
                r, g, b, a = pixels[y * width + x]
                got = _pixel_at(out, width, x, y)
                if fmt == 0:
                    assert got == (r, g, b, a)
                elif fmt == 3:
                    exp_r = ((r >> 3) << 3) | (r >> 5)
                    exp_g = ((g >> 2) << 2) | (g >> 6)
                    exp_b = ((b >> 3) << 3) | (b >> 5)
                    assert got == (exp_r, exp_g, exp_b, 255)
                elif fmt == 4:
                    exp_r = ((r >> 4) << 4) | (r >> 4)
                    exp_g = ((g >> 4) << 4) | (g >> 4)
                    exp_b = ((b >> 4) << 4) | (b >> 4)
                    exp_a = ((a >> 4) << 4) | (a >> 4)
                    assert got == (exp_r, exp_g, exp_b, exp_a)

    # Límites: buffer truncado o dimensiones no múltiplos de 8 -> devuelve 0 honestamente.
    dst = ctypes.create_string_buffer(width * height * 4)
    assert lib.caronte_pica_tex_decode_rgba8(b"\x00" * 16, 16, 0, width, height, dst, len(dst)) == 0
    assert lib.caronte_pica_tex_decode_rgba8(b"\x00" * 256, 256, 0, 10, 8, dst, len(dst)) == 0


def test_gles_textured_quad_morton_rgba8_and_tev_replace(tmp_path: Path) -> None:
    lib = _build_gles_harness(tmp_path)
    width, height = 64, 64
    assert lib.harness_init(width, height) == 1
    try:
        # Vertex shader sin out_color (solo out_texcoord0) para validar emparejamiento estricto.
        vs_src = (
            b"#version 300 es\n"
            b"precision highp float;\n"
            b"in vec4 v0;\n"
            b"in vec4 v1;\n"
            b"out vec4 out_texcoord0;\n"
            b"void main() {\n"
            b"    gl_Position = v0;\n"
            b"    out_texcoord0 = v1;\n"
            b"}\n"
        )
        assert lib.harness_register_program(0, 0, vs_src, None) == 1
        lib.harness_clear(0.0, 0.0, 0.0, 1.0)

        base = 0x14000000
        vbo_off = 0x000
        tex_off = 0x200
        cmd_off = 0x500
        mem = ctypes.create_string_buffer(0x1000)

        # Quad a pantalla completa (6 vértices, pos vec4 + uv vec4 = 32 bytes stride).
        verts = struct.pack(
            "<48f",
            -1.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0,
             1.0, -1.0, 0.0, 1.0, 1.0, 0.0, 0.0, 0.0,
             1.0,  1.0, 0.0, 1.0, 1.0, 1.0, 0.0, 0.0,
            -1.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0,
             1.0,  1.0, 0.0, 1.0, 1.0, 1.0, 0.0, 0.0,
            -1.0,  1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0,
        )
        # Textura 8x8: mitad izquierda roja (255,0,0,255), mitad derecha azul (0,0,255,255).
        tex_pixels = [
            (255, 0, 0, 255) if x < 4 else (0, 0, 255, 255)
            for _y in range(8)
            for x in range(8)
        ]
        tex_morton = _encode_morton_8x8(tex_pixels, 8, 8, fmt=0)
        mem[vbo_off : vbo_off + len(verts)] = verts
        mem[tex_off : tex_off + len(tex_morton)] = tex_morton

        cmds = b"".join(
            [
                _pica_packet(0x080, [1]),  # Habilitar tex0
                _pica_packet(0x082, [(8 << 16) | 8]),
                _pica_packet(0x083, [0]),  # NEAREST + CLAMP_TO_EDGE
                _pica_packet(0x085, [(base + tex_off) >> 3]),
                _pica_packet(0x08E, [0]),  # RGBA8
                # Etapa TEV 0: Replace con Texture0 (src=3 en RGB y Alpha).
                _pica_packet(0x0C0, [(3 << 16) | 3, 0, 0, 0, 0], consecutive=True),
                _tev_passthrough_stages(1),
                _pica_packet(0x200, [(base + vbo_off) >> 3]),
                _pica_packet(0x201, [0x000000FF]),
                _pica_packet(0x202, [0x10000000]),
                _pica_packet(0x203, [0, 0x00000010, (2 << 28) | (32 << 16)], consecutive=True),
                _pica_packet(0x228, [6]),
                _pica_packet(0x22A, [0]),
                _pica_packet(0x22E, [1]),
                _pica_packet(0x010, [1]),
            ]
        )
        mem[cmd_off : cmd_off + len(cmds)] = cmds

        assert lib.harness_process_cmds(mem, base, len(mem), base + cmd_off, len(cmds)) == 0
        assert lib.harness_draws_executed() == 1
        assert lib.harness_dropped_draws() == 0

        pixels = ctypes.create_string_buffer(width * height * 4)
        assert lib.harness_read_pixels(pixels, len(pixels)) == 1
        rgba = pixels.raw

        assert _pixel_at(rgba, width, width // 4, height // 2) == (255, 0, 0, 255)
        assert _pixel_at(rgba, width, (3 * width) // 4, height // 2) == (0, 0, 255, 255)
    finally:
        lib.harness_shutdown()


def test_gles_multistage_tev_modulate_and_add_constant(tmp_path: Path) -> None:
    lib = _build_gles_harness(tmp_path)
    width, height = 64, 64
    assert lib.harness_init(width, height) == 1
    try:
        vs_src = (
            b"#version 300 es\n"
            b"precision highp float;\n"
            b"in vec4 v0;\n"
            b"in vec4 v1;\n"
            b"in vec4 v2;\n"
            b"out vec4 out_color;\n"
            b"out vec4 out_texcoord0;\n"
            b"void main() {\n"
            b"    gl_Position = v0;\n"
            b"    out_texcoord0 = v1;\n"
            b"    out_color = v2;\n"
            b"}\n"
        )
        assert lib.harness_register_program(0, 0, vs_src, None) == 1
        lib.harness_clear(0.0, 0.0, 0.0, 1.0)

        base = 0x14000000
        vbo_off = 0x000
        tex_off = 0x300
        cmd_off = 0x600
        mem = ctypes.create_string_buffer(0x1000)

        # 6 vértices: pos (vec4) + uv (vec4) + primary_color (0.5, 1.0, 0.0, 1.0) -> stride 48 bytes.
        quad_pts = [
            (-1.0, -1.0, 0.0, 0.0),
            ( 1.0, -1.0, 1.0, 0.0),
            ( 1.0,  1.0, 1.0, 1.0),
            (-1.0, -1.0, 0.0, 0.0),
            ( 1.0,  1.0, 1.0, 1.0),
            (-1.0,  1.0, 0.0, 1.0),
        ]
        v_floats: list[float] = []
        for x, y, u, v in quad_pts:
            v_floats.extend([x, y, 0.0, 1.0, u, v, 0.0, 0.0, 0.5, 1.0, 0.0, 1.0])
        verts = struct.pack(f"<{len(v_floats)}f", *v_floats)

        tex_pixels = [
            (255, 0, 0, 255) if x < 4 else (0, 0, 255, 255)
            for _y in range(8)
            for x in range(8)
        ]
        tex_morton = _encode_morton_8x8(tex_pixels, 8, 8, fmt=0)
        mem[vbo_off : vbo_off + len(verts)] = verts
        mem[tex_off : tex_off + len(tex_morton)] = tex_morton

        # Etapa 0: Modulate (1) de Texture0 (3) * PrimaryColor (0) -> izq (0.5,0,0), der (0,0,0).
        tev0_src = (0 << 20) | (3 << 16) | (0 << 4) | 3
        tev0_cmb = (1 << 16) | 1
        # Etapa 1: Add (2) de Previous (15) + Constant (14) con constante RGBA(0, 64, 128, 255).
        tev1_src = (14 << 20) | (15 << 16) | (14 << 4) | 15
        tev1_cmb = (0 << 16) | 2  # RGB=Add, Alpha=Replace(Previous=1.0)
        tev1_col = (255 << 24) | (128 << 16) | (64 << 8) | 0

        cmds = b"".join(
            [
                _pica_packet(0x080, [1]),
                _pica_packet(0x082, [(8 << 16) | 8]),
                _pica_packet(0x083, [0]),
                _pica_packet(0x085, [(base + tex_off) >> 3]),
                _pica_packet(0x08E, [0]),
                _pica_packet(0x0C0, [tev0_src, 0, tev0_cmb, 0, 0], consecutive=True),
                _pica_packet(0x0C8, [tev1_src, 0, tev1_cmb, tev1_col, 0], consecutive=True),
                _tev_passthrough_stages(2),
                _pica_packet(0x200, [(base + vbo_off) >> 3]),
                _pica_packet(0x201, [0x00000FFF]),  # v0, v1, v2 = float4
                _pica_packet(0x202, [0x20000000]),
                _pica_packet(0x203, [0, 0x00000210, (3 << 28) | (48 << 16)], consecutive=True),
                _pica_packet(0x228, [6]),
                _pica_packet(0x22A, [0]),
                _pica_packet(0x22E, [1]),
                _pica_packet(0x010, [1]),
            ]
        )
        mem[cmd_off : cmd_off + len(cmds)] = cmds

        assert lib.harness_process_cmds(mem, base, len(mem), base + cmd_off, len(cmds)) == 0
        assert lib.harness_draws_executed() == 1

        pixels = ctypes.create_string_buffer(width * height * 4)
        assert lib.harness_read_pixels(pixels, len(pixels)) == 1
        rgba = pixels.raw

        left = _pixel_at(rgba, width, width // 4, height // 2)
        right = _pixel_at(rgba, width, (3 * width) // 4, height // 2)
        assert abs(left[0] - 128) <= 2 and abs(left[1] - 64) <= 2 and abs(left[2] - 128) <= 2 and left[3] == 255
        assert right[0] == 0 and abs(right[1] - 64) <= 2 and abs(right[2] - 128) <= 2 and right[3] == 255
    finally:
        lib.harness_shutdown()

