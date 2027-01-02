"""Pruebas estrictas en C11 del decodificador de comandos PICA200 (caronte_pica_cmd.c).

Decisión de proyecto (Regla 5): compilamos los archivos C11 reales con flags
estrictos (-std=c11 -Wall -Wextra -Werror) y verificamos tanto la decodificación
binaria (máscaras, relleno, float24, saltos, límites) como la integración real
con la cola GX y las interrupciones de gsp::Gpu.
"""

from __future__ import annotations

import ctypes
import math
from pathlib import Path
import struct
import subprocess

from caronte.verifier import _CtypesCpu, _find_c_compiler

_HLE_DIR = Path(__file__).resolve().parent.parent / "caronte" / "hle"
_SOURCES = (
    _HLE_DIR / "caronte_hle.c",
    _HLE_DIR / "caronte_srv.c",
    _HLE_DIR / "caronte_gsp.c",
    _HLE_DIR / "caronte_pica_cmd.c",
)


def _pica_packet(reg_id: int, params: list[int], *, mask: int = 0xF, consecutive: bool = False) -> bytes:
    assert len(params) >= 1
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


def _f32_to_bits(val: float) -> int:
    return struct.unpack("<I", struct.pack("<f", val))[0]


def _pack_f24(val: float) -> int:
    """Empaqueta independientemente un float IEEE-754 a PICA200 float24 (1s/7e/16m)."""
    bits = _f32_to_bits(val)
    sign = (bits >> 31) & 1
    exp32 = (bits >> 23) & 0xFF
    mant32 = bits & 0x7FFFFF
    if exp32 == 0 and mant32 == 0:
        return sign << 23
    exp24 = exp32 - 64
    if exp24 <= 0:
        # Subnormal float24: desplaza la mantisa con el bit implícito.
        shift = 1 - exp24
        full_mant = (1 << 23) | mant32
        mant24 = full_mant >> (7 + shift)
        return (sign << 23) | (mant24 & 0xFFFF)
    return (sign << 23) | ((exp24 & 0x7F) << 16) | ((mant32 >> 7) & 0xFFFF)


def _pack_vec4_f24(x: float, y: float, z: float, w: float) -> list[int]:
    """Empaqueta (w, z, y, x) en 3 palabras de 32 bits según el formato PICA200."""
    rw = _pack_f24(w)
    rz = _pack_f24(z)
    ry = _pack_f24(y)
    rx = _pack_f24(x)
    w0 = ((rw & 0xFFFFFF) << 8) | ((rz >> 16) & 0xFF)
    w1 = ((rz & 0xFFFF) << 16) | ((ry >> 8) & 0xFFFF)
    w2 = ((ry & 0xFF) << 24) | (rx & 0xFFFFFF)
    return [w0, w1, w2]


def _build_pica_lib(tmp_path: Path, driver_c: str) -> ctypes.CDLL:
    driver_src = tmp_path / "pica_driver.c"
    so_path = tmp_path / "pica_test.so"
    driver_src.write_text(
        "#include <stddef.h>\n"
        '#include "caronte_hle.h"\n'
        '#include "caronte_srv.h"\n'
        '#include "caronte_gsp.h"\n'
        '#include "caronte_pica_cmd.h"\n'
        + driver_c
        + "\n",
        encoding="utf-8",
    )
    compiler = _find_c_compiler()
    c_flags = ["-fPIC", "-O1", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{_HLE_DIR}"]
    objs = []
    for src in _SOURCES:
        obj = tmp_path / f"{src.stem}.o"
        comp = subprocess.run(
            [compiler, "-c", *c_flags, "-o", str(obj), str(src)],
            capture_output=True,
            text=True,
        )
        assert comp.returncode == 0, comp.stderr or comp.stdout
        objs.append(str(obj))

    proc = subprocess.run(
        [compiler, "-shared", *c_flags, "-o", str(so_path), *objs, str(driver_src)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return ctypes.CDLL(str(so_path))


def test_pica_packet_decoding_masks_and_padding(tmp_path: Path) -> None:
    lib = _build_pica_lib(
        tmp_path,
        """
static CarontePica g_pica;

void test_init(void) {
    caronte_pica_init(&g_pica, NULL, NULL);
}

uint32_t run_list(uint8_t *mem, uint32_t base, uint32_t size, uint32_t addr, uint32_t len) {
    return caronte_pica_process_command_list(&g_pica, mem, base, size, addr, len);
}

uint32_t get_reg(uint32_t idx) { return g_pica.regs[idx]; }
uint32_t get_vsh_code(uint32_t idx) { return g_pica.vsh_code[idx]; }
uint32_t get_cmds_processed(void) { return g_pica.commands_processed; }
""",
    )
    lib.run_list.restype = ctypes.c_uint32
    lib.get_reg.restype = ctypes.c_uint32
    lib.get_vsh_code.restype = ctypes.c_uint32
    lib.get_cmds_processed.restype = ctypes.c_uint32

    lib.test_init()
    base = 0x14000000
    cmd_bytes = b"".join(
        [
            # Escritura simple en 0x040.
            _pica_packet(0x040, [0x11223344]),
            # Máscara parcial: solo bytes bajos (0x3) -> 0x1122BBAA.
            _pica_packet(0x040, [0xFFFFBBAA], mask=0x3),
            # Máscara parcial: solo bytes altos (0xC) -> 0xCCDD0000 | 0xBBAA = 0xCCDDBBAA.
            _pica_packet(0x040, [0xCCDD0000], mask=0xC),
            # Escritura consecutiva con extra_params impar (extra=1 -> padding de 4 bytes).
            _pica_packet(0x041, [0x00000190, 0x000000F0], consecutive=True),
            # Escritura no consecutiva a FIFO de código VSH (bit 31 = 0, extra=2).
            _pica_packet(0x2CB, [0x00000002]),
            _pica_packet(0x2CC, [0xAAAAAAAA, 0xBBBBBBBB, 0xCCCCCCCC], consecutive=False),
            # Comando posterior para confirmar que el padding impar se saltó correctamente.
            _pica_packet(0x068, [0x00F00190]),
        ]
    )
    mem = ctypes.create_string_buffer(cmd_bytes, len(cmd_bytes))
    res = lib.run_list(mem, base, len(cmd_bytes), base, len(cmd_bytes))
    assert res == 0
    assert lib.get_reg(0x040) == 0xCCDDBBAA
    assert lib.get_reg(0x041) == 0x00000190
    assert lib.get_reg(0x042) == 0x000000F0
    assert lib.get_reg(0x068) == 0x00F00190
    assert lib.get_vsh_code(2) == 0xAAAAAAAA
    assert lib.get_vsh_code(3) == 0xBBBBBBBB
    assert lib.get_vsh_code(4) == 0xCCCCCCCC
    assert lib.get_cmds_processed() == 7


def test_pica_vsh_uploads_float24_and_draw_callbacks(tmp_path: Path) -> None:
    lib = _build_pica_lib(
        tmp_path,
        """
typedef struct {
    uint32_t arrays_calls;
    uint32_t arrays_verts;
    uint32_t arrays_offset;
    uint32_t elems_calls;
    uint32_t elems_verts;
    uint32_t elems_idx_cfg;
} DrawCapture;

static CarontePica g_pica;
static DrawCapture g_cap;

static void on_arrays(void *ud, const CarontePica *pica, uint32_t verts, uint32_t offset) {
    (void)pica;
    DrawCapture *cap = (DrawCapture *)ud;
    cap->arrays_calls += 1u;
    cap->arrays_verts = verts;
    cap->arrays_offset = offset;
}

static void on_elems(void *ud, const CarontePica *pica, uint32_t verts, uint32_t idx_cfg) {
    (void)pica;
    DrawCapture *cap = (DrawCapture *)ud;
    cap->elems_calls += 1u;
    cap->elems_verts = verts;
    cap->elems_idx_cfg = idx_cfg;
}

void test_init(void) {
    g_cap.arrays_calls = 0u;
    g_cap.elems_calls = 0u;
    CarontePicaCallbacks cbs = {0};
    cbs.user_data = &g_cap;
    cbs.on_draw_arrays = on_arrays;
    cbs.on_draw_elements = on_elems;
    caronte_pica_init(&g_pica, NULL, &cbs);
}

uint32_t run_list(uint8_t *mem, uint32_t base, uint32_t size) {
    return caronte_pica_process_command_list(&g_pica, mem, base, size, base, size);
}

float get_uniform(uint32_t idx, uint32_t comp) {
    return g_pica.vsh_float_uniforms[idx][comp];
}
uint32_t get_opdesc(uint32_t idx) { return g_pica.vsh_opdescs[idx]; }
uint32_t get_arrays_calls(void) { return g_cap.arrays_calls; }
uint32_t get_arrays_verts(void) { return g_cap.arrays_verts; }
uint32_t get_arrays_offset(void) { return g_cap.arrays_offset; }
uint32_t get_elems_calls(void) { return g_cap.elems_calls; }
uint32_t get_elems_verts(void) { return g_cap.elems_verts; }
uint32_t get_elems_idx_cfg(void) { return g_cap.elems_idx_cfg; }
""",
    )
    lib.run_list.restype = ctypes.c_uint32
    lib.get_uniform.restype = ctypes.c_float
    lib.get_opdesc.restype = ctypes.c_uint32
    lib.get_elems_idx_cfg.restype = ctypes.c_uint32

    lib.test_init()
    base = 0x14001000
    f32_words = [
        _f32_to_bits(4.0),   # w
        _f32_to_bits(0.5),   # z
        _f32_to_bits(-2.25), # y
        _f32_to_bits(1.5),   # x
    ]
    subnormal_val = 2.0 ** -64  # Subnormal en float24 (exp24=0, mant=0x4000).
    f24_words_a = _pack_vec4_f24(-3.5, 0.25, 12.0, -0.0)
    f24_words_b = _pack_vec4_f24(subnormal_val, 1.0, -1.0, 0.0)

    cmd_bytes = b"".join(
        [
            # Subir 3 opdescs desde índice 4.
            _pica_packet(0x2D5, [4]),
            _pica_packet(0x2D6, [0x11110001, 0x22220002, 0x33330003], consecutive=True),
            # Uniforme float32 en índice 5 (bit 31 = 1).
            _pica_packet(0x2C0, [0x80000005]),
            _pica_packet(0x2C1, f32_words, consecutive=True),
            # Dos uniformes consecutivos float24 desde índice 10 (auto-incremento a 11).
            _pica_packet(0x2C0, [0x0000000A]),
            _pica_packet(0x2C1, f24_words_a + f24_words_b, consecutive=False),
            # DrawArrays (36 vértices, offset 12).
            _pica_packet(0x228, [36]),
            _pica_packet(0x22A, [12]),
            _pica_packet(0x22E, [1]),
            # DrawElements (108 índices, config 0x80001234).
            _pica_packet(0x228, [108]),
            _pica_packet(0x227, [0x80001234]),
            _pica_packet(0x22F, [1]),
        ]
    )
    mem = ctypes.create_string_buffer(cmd_bytes, len(cmd_bytes))
    assert lib.run_list(mem, base, len(cmd_bytes)) == 0

    assert lib.get_opdesc(4) == 0x11110001
    assert lib.get_opdesc(5) == 0x22220002
    assert lib.get_opdesc(6) == 0x33330003

    assert math.isclose(lib.get_uniform(5, 0), 1.5, rel_tol=1e-6)
    assert math.isclose(lib.get_uniform(5, 1), -2.25, rel_tol=1e-6)
    assert math.isclose(lib.get_uniform(5, 2), 0.5, rel_tol=1e-6)
    assert math.isclose(lib.get_uniform(5, 3), 4.0, rel_tol=1e-6)

    assert math.isclose(lib.get_uniform(10, 0), -3.5, rel_tol=1e-4)
    assert math.isclose(lib.get_uniform(10, 1), 0.25, rel_tol=1e-4)
    assert math.isclose(lib.get_uniform(10, 2), 12.0, rel_tol=1e-4)
    assert lib.get_uniform(10, 3) == 0.0

    assert math.isclose(lib.get_uniform(11, 0), subnormal_val, rel_tol=1e-3)
    assert math.isclose(lib.get_uniform(11, 1), 1.0, rel_tol=1e-4)
    assert math.isclose(lib.get_uniform(11, 2), -1.0, rel_tol=1e-4)
    assert lib.get_uniform(11, 3) == 0.0

    assert lib.get_arrays_calls() == 1
    assert lib.get_arrays_verts() == 36
    assert lib.get_arrays_offset() == 12
    assert lib.get_elems_calls() == 1
    assert lib.get_elems_verts() == 108
    assert lib.get_elems_idx_cfg() == 0x80001234


def test_pica_gsp_integration_finalize_p3d_and_memory_fill(tmp_path: Path) -> None:
    lib = _build_pica_lib(
        tmp_path,
        """
static CaronteHleContext g_hle;
static CaronteSrv g_srv;
static CaronteGsp g_gsp;
static CarontePica g_pica;
static uint32_t g_finalize_calls = 0u;
static uint32_t g_draw_verts = 0u;

static void on_draw(void *ud, const CarontePica *pica, uint32_t verts, uint32_t off) {
    (void)ud;
    (void)pica;
    (void)off;
    g_draw_verts = verts;
}

static void on_fin(void *ud, const CarontePica *pica) {
    (void)ud;
    (void)pica;
    g_finalize_calls += 1u;
}

int test_init(uint32_t shm_addr) {
    g_finalize_calls = 0u;
    g_draw_verts = 0u;
    caronte_hle_init(&g_hle, NULL);
    caronte_hle_set_active(&g_hle);
    caronte_srv_init(&g_srv, &g_hle);
    CaronteGspCallbacks gsp_cbs = {0};
    gsp_cbs.user_data = &g_pica;
    gsp_cbs.on_gx_command = caronte_pica_on_gx_command;
    if (!caronte_gsp_init(&g_gsp, &g_hle, &g_srv, shm_addr, &gsp_cbs)) {
        return 0;
    }
    CarontePicaCallbacks pica_cbs = {0};
    pica_cbs.on_draw_arrays = on_draw;
    pica_cbs.on_finalize = on_fin;
    return caronte_pica_init(&g_pica, &g_gsp, &pica_cbs);
}

uint32_t get_finalize_calls(void) { return g_finalize_calls; }
uint32_t get_draw_verts(void) { return g_draw_verts; }
uint32_t get_draws_submitted(void) { return g_pica.draws_submitted; }
uint32_t get_reg(uint32_t idx) { return g_pica.regs[idx]; }
""",
    )
    lib.caronte_svc.argtypes = [
        ctypes.POINTER(_CtypesCpu),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    lib.get_reg.restype = ctypes.c_uint32

    base = 0x10000000
    shm_addr = base + 0x1000
    cmd_addr = base + 0x2000
    fill1_addr = base + 0x2400
    fill2_addr = base + 0x2420
    mem = ctypes.create_string_buffer(0x3000)

    assert lib.test_init(shm_addr) == 1

    cpu = _CtypesCpu()
    cpu.tls = base
    ipc_off = 0x80

    def svc(imm: int) -> None:
        lib.caronte_svc(ctypes.byref(cpu), mem, base, len(mem), imm)

    # 1) Conectar a srv:, registrar cliente y abrir gsp::Gpu.
    struct.pack_into("<5s", mem, 0x40, b"srv:\x00")
    cpu.r[1] = base + 0x40
    svc(0x2D)
    assert cpu.r[0] == 0
    srv_handle = cpu.r[1]

    struct.pack_into("<I", mem, ipc_off, 0x00010002)
    cpu.r[0] = srv_handle
    svc(0x32)
    assert cpu.r[0] == 0

    name_bytes = b"gsp::Gpu"
    struct.pack_into("<I8sII", mem, ipc_off, 0x00050100, name_bytes, len(name_bytes), 0)
    cpu.r[0] = srv_handle
    svc(0x32)
    assert cpu.r[0] == 0
    resp_hdr, resp_res, _, gsp_handle = struct.unpack_from("<4I", mem, ipc_off)
    assert resp_hdr == 0x00050042 and resp_res == 0

    # 2) Crear evento de interrupciones GSP, adquirir derecho y registrar relay.
    cpu.r[1] = 0
    svc(0x17)  # CreateEvent
    assert cpu.r[0] == 0
    irq_event = cpu.r[1]

    struct.pack_into("<I", mem, ipc_off, 0x00160000)  # AcquireRight
    cpu.r[0] = gsp_handle
    svc(0x32)
    assert struct.unpack_from("<2I", mem, ipc_off)[1] == 0

    struct.pack_into("<4I", mem, ipc_off, 0x00130042, 0, 0, irq_event)
    cpu.r[0] = gsp_handle
    svc(0x32)
    assert struct.unpack_from("<2I", mem, ipc_off)[1] == 0

    # 3) Construir lista PICA200 con comandos tras FINALIZE que NO deben ejecutarse.
    pica_cmds = b"".join(
        [
            _pica_packet(0x228, [6]),
            _pica_packet(0x22E, [1]),
            _pica_packet(0x010, [0x12345678]),  # GPUREG_FINALIZE
            _pica_packet(0x040, [0xBAD0BEEF]),  # Debe ignorarse
            _pica_packet(0x22E, [1]),           # Debe ignorarse
        ]
    )
    mem[cmd_addr - base : cmd_addr - base + len(pica_cmds)] = pica_cmds

    # 4) Encolar 3 comandos GX en shm + 0x800: FlushCache, ProcessCommandList y MemoryFill.
    q_off = (shm_addr - base) + 0x800
    struct.pack_into("<BB", mem, q_off, 0, 3)

    # Entrada 0: FlushCacheRegions (0x05)
    struct.pack_into("<8I", mem, q_off + 0x20, 0x05, 0, 0, 0, 0, 0, 0, 0)
    # Entrada 1: ProcessCommandList (0x01)
    struct.pack_into("<8I", mem, q_off + 0x40, 0x01, cmd_addr, len(pica_cmds), 0, 0, 0, 0, 0)
    # Entrada 2: MemoryFill (0x02) -> buf1 24-bit (ctrl=0x0101), buf2 32-bit (ctrl=0x0201)
    struct.pack_into(
        "<8I",
        mem,
        q_off + 0x60,
        0x02,
        fill1_addr,
        0x00112233,
        fill1_addr + 12,
        fill2_addr,
        0xCAFEBABE,
        fill2_addr + 8,
        (0x0201 << 16) | 0x0101,
    )

    struct.pack_into("<I", mem, ipc_off, 0x000C0000)  # TriggerCmdReqQueue
    cpu.r[0] = gsp_handle
    svc(0x32)
    assert struct.unpack_from("<2I", mem, ipc_off)[1] == 0
    assert mem.raw[q_off + 1] == 0
    assert (mem.raw[q_off + 2] & 0x80) == 0

    assert lib.get_draws_submitted() == 1
    assert lib.get_draw_verts() == 6
    assert lib.get_finalize_calls() == 1
    assert lib.get_reg(0x040) == 0

    assert mem.raw[fill1_addr - base : fill1_addr - base + 12] == b"\x33\x22\x11" * 4
    assert mem.raw[fill2_addr - base : fill2_addr - base + 8] == b"\xBE\xBA\xFE\xCA" * 2

    # Verificar cola de interrupciones GSP (P3D=5, PSC0=0, PSC1=1) y evento señalizado.
    irq_off = shm_addr - base
    assert mem.raw[irq_off + 1] == 3
    irqs = list(mem.raw[irq_off + 0x0C : irq_off + 0x0C + 3])
    assert irqs == [5, 0, 1]

    cpu.r[0] = irq_event
    cpu.r[1] = 0
    cpu.r[2] = 0
    svc(0x24)  # WaitSynchronization1 timeout=0 debe despertar inmediato
    assert cpu.r[0] == 0

    # 5) Verificar error honesto ante DisplayTransfer (0x03) sin backend conectado.
    struct.pack_into("<BB", mem, q_off, 0, 1)
    struct.pack_into("<8I", mem, q_off + 0x20, 0x03, 0, 0, 0, 0, 0, 0, 0)
    struct.pack_into("<I", mem, ipc_off, 0x000C0000)
    cpu.r[0] = gsp_handle
    svc(0x32)
    assert (mem.raw[q_off + 2] & 0x80) != 0
    assert struct.unpack_from("<I", mem, q_off + 4)[0] == 0xF8C007F4


def test_pica_cmdbuf_jump_loop_limit_and_bounds_safety(tmp_path: Path) -> None:
    lib = _build_pica_lib(
        tmp_path,
        """
static CarontePica g_pica;

void test_init(void) {
    caronte_pica_init(&g_pica, NULL, NULL);
}

uint32_t run_list(uint8_t *mem, uint32_t base, uint32_t size, uint32_t addr, uint32_t len) {
    return caronte_pica_process_command_list(&g_pica, mem, base, size, addr, len);
}

uint32_t get_reg(uint32_t idx) { return g_pica.regs[idx]; }
""",
    )
    lib.run_list.restype = ctypes.c_uint32
    lib.get_reg.restype = ctypes.c_uint32

    base = 0x14000000
    buf_a_addr = base + 0x000
    buf_b_addr = base + 0x100
    loop_addr = base + 0x200
    mem = ctypes.create_string_buffer(0x300)

    # Buffer B escribe 0x041 y finaliza.
    buf_b = b"".join(
        [
            _pica_packet(0x041, [0x55667788]),
            _pica_packet(0x010, [1]),
        ]
    )
    # Buffer A salta a Buffer B; el comando posterior en A no debe ejecutarse.
    buf_a = b"".join(
        [
            _pica_packet(0x238, [len(buf_b) >> 3]),
            _pica_packet(0x23A, [buf_b_addr >> 3]),
            _pica_packet(0x23C, [1]),
            _pica_packet(0x042, [0xDEADBEEF]),
        ]
    )
    # Buffer circular que salta a sí mismo.
    loop_buf = b"".join(
        [
            _pica_packet(0x238, [3]),  # 24 bytes
            _pica_packet(0x23A, [loop_addr >> 3]),
            _pica_packet(0x23C, [1]),
        ]
    )
    mem[0 : len(buf_a)] = buf_a
    mem[0x100 : 0x100 + len(buf_b)] = buf_b
    mem[0x200 : 0x200 + len(loop_buf)] = loop_buf

    lib.test_init()
    assert lib.run_list(mem, base, len(mem), buf_a_addr, len(buf_a)) == 0
    assert lib.get_reg(0x041) == 0x55667788
    assert lib.get_reg(0x042) == 0

    # Bucle infinito de saltos -> error controlado CARONTE_PICA_RES_JUMP_LIMIT.
    lib.test_init()
    assert lib.run_list(mem, base, len(mem), loop_addr, len(loop_buf)) == 0xD8E02A01

    # Dirección fuera de rango -> CARONTE_RES_INVALID_ADDRESS sin lectura inválida.
    lib.test_init()
    assert lib.run_list(mem, base, len(mem), base + 0x400, 16) == 0xE0E01BF5
    assert lib.run_list(mem, base, len(mem), buf_a_addr, 0x500) == 0xE0E01BF5
