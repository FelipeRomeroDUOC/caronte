"""Tests sintéticos para el intérprete de referencia y traductor GLSL ES 3.00 de PICA200."""

from __future__ import annotations

import struct

import pytest

from caronte.pica_glsl import (
    ShaderTranslateError,
    execute_vertex_shader,
    translate_vertex_shader_to_glsl,
)
from caronte.pica_shader import parse_dvlb


def _opdesc(
    dst_mask: int = 0xF,
    neg1: int = 0,
    swz1: int = 0x1B,
    neg2: int = 0,
    swz2: int = 0x1B,
    neg3: int = 0,
    swz3: int = 0x1B,
) -> int:
    return (
        (dst_mask & 0xF)
        | ((neg1 & 1) << 4)
        | ((swz1 & 0xFF) << 5)
        | ((neg2 & 1) << 13)
        | ((swz2 & 0xFF) << 14)
        | ((neg3 & 1) << 22)
        | ((swz3 & 0xFF) << 23)
    )


def _encode_fmt1(op: int, dst: int, src1: int, src2: int, desc: int, idx1: int = 0) -> int:
    return (op << 26) | (dst << 21) | (idx1 << 19) | (src1 << 12) | (src2 << 7) | desc


def _encode_fmt1u(op: int, dst: int, src1: int, desc: int, idx1: int = 0) -> int:
    return (op << 26) | (dst << 21) | (idx1 << 19) | (src1 << 12) | desc


def _encode_mad(dst: int, src1: int, src2: int, src3: int, desc: int, idx2: int = 0) -> int:
    assert 0 <= dst <= 0x1F and 0 <= src1 <= 0x1F and 0 <= src2 <= 0x7F and 0 <= src3 <= 0x1F
    assert 0 <= desc <= 0x1F and 0 <= idx2 <= 0x3
    return (0x7 << 29) | (dst << 24) | (idx2 << 22) | (src1 << 17) | (src2 << 10) | (src3 << 5) | desc


def _encode_madi(dst: int, src1: int, src2: int, src3: int, desc: int, idx3: int = 0) -> int:
    assert 0 <= dst <= 0x1F and 0 <= src1 <= 0x1F and 0 <= src2 <= 0x1F and 0 <= src3 <= 0x7F
    assert 0 <= desc <= 0x1F and 0 <= idx3 <= 0x3
    return (0x6 << 29) | (dst << 24) | (idx3 << 22) | (src1 << 17) | (src2 << 12) | (src3 << 5) | desc


def _encode_cmp(cmpx: int, cmpy: int, src1: int, src2: int, desc: int) -> int:
    return (0x2E << 26) | (cmpx << 24) | (cmpy << 21) | (src1 << 12) | (src2 << 7) | desc


def _encode_fmt2(op: int, refx: int, refy: int, cond: int, target: int, num: int) -> int:
    return (op << 26) | (refx << 25) | (refy << 24) | (cond << 22) | (target << 10) | num


def _build_shader(
    instructions: list[int],
    opdescs: list[int],
    *,
    shader_type: int = 0,
    main_offset: int = 0,
    endmain_offset: int | None = None,
    fvec_consts: list[tuple[int, tuple[int, int, int, int]]] | None = None,
    outputs: list[tuple[int, int]] | None = None,
) -> bytes:
    if endmain_offset is None:
        endmain_offset = len(instructions)
    if outputs is None:
        outputs = [(0, 0), (2, 1)]  # position -> o0, color -> o1
    fvec_consts = fvec_consts or []

    code_off = 0x28
    opdesc_off = code_off + len(instructions) * 4
    dvlp_sym_off = opdesc_off + len(opdescs) * 8
    dvlp = struct.pack(
        "<4sIIIIIIIII",
        b"DVLP", 0x1002,
        code_off, len(instructions),
        opdesc_off, len(opdescs),
        0, 0,
        dvlp_sym_off, 0,
    )
    dvlp += b"".join(struct.pack("<I", w) for w in instructions)
    dvlp += b"".join(struct.pack("<II", d, 0x0F) for d in opdescs)

    const_tbl = b"".join(
        struct.pack("<BBBBIIII", 2, 0, reg_id, 0, *raw_f24)
        for reg_id, raw_f24 in fvec_consts
    )
    out_tbl = b"".join(struct.pack("<HHHH", otype, reg_id, 0xF, 0) for otype, reg_id in outputs)

    const_off = 0x40
    label_off = const_off + len(const_tbl)
    out_off = label_off
    unif_off = out_off + len(out_tbl)
    sym_off = unif_off

    dvle = struct.pack(
        "<4sHBBIIII",
        b"DVLE", 0x1002, shader_type, 0,
        main_offset, endmain_offset, 0, 0,
    )
    dvle += struct.pack(
        "<10I",
        const_off, len(fvec_consts),
        label_off, 0,
        out_off, len(outputs),
        unif_off, 0,
        sym_off, 0,
    )
    dvle += const_tbl + out_tbl

    header = struct.pack("<4sII", b"DVLB", 1, 12 + len(dvlp))
    return header + dvlp + dvle


def test_interpreter_matches_matrix_transform_and_mad_rounding() -> None:
    # o0 = (dp4(c4, v0), dp4(c5, v0)) ; o1 = mad(v1, c0, v0) ; o2 = madi(v1, v0, c1)
    # float24: 1.0=0x3F0000, 2.0=0x400000, 0.5=0x3E0000, 0.0=0x000000
    opdescs = [
        _opdesc(dst_mask=0x8),  # .x
        _opdesc(dst_mask=0x4),  # .y
        _opdesc(dst_mask=0xF),  # .xyzw
    ]
    insns = [
        _encode_fmt1(0x02, 0x00, 0x24, 0x00, 0),  # dp4 o0.x, c4, v0
        _encode_fmt1(0x02, 0x00, 0x25, 0x00, 1),  # dp4 o0.y, c5, v0
        _encode_mad(0x01, 0x01, 0x20, 0x00, 2),   # mad o1.xyzw, v1, c0, v0
        _encode_madi(0x02, 0x01, 0x00, 0x21, 2),  # madi o2.xyzw, v1, v0, c1
        0x22 << 26,                               # end
    ]
    blob = _build_shader(
        insns,
        opdescs,
        fvec_consts=[
            (0, (0x400000, 0x400000, 0x400000, 0x3F0000)),  # (2, 2, 2, 1)
            (1, (0x3E0000, 0x000000, 0x3F0000, 0x000000)),  # (0.5, 0, 1, 0)
        ],
        outputs=[(0, 0), (2, 1), (3, 2)],
    )
    lib = parse_dvlb(blob)
    state = execute_vertex_shader(
        lib,
        inputs={
            0: (1.0, 2.0, 3.0, 1.0),
            1: (3.0, -1.0, 0.25, 5.0),
        },
        uniforms={
            4: (1.0, 0.0, 0.0, 10.0),
            5: (0.0, 2.0, 1.0, -3.0),
        },
    )
    assert state.outputs[0] == (11.0, 4.0, 0.0, 0.0)
    assert state.outputs[1] == (7.0, 0.0, 3.5, 6.0)
    assert state.outputs[2] == (3.5, -2.0, 1.75, 5.0)


def test_interpreter_handles_call_ifc_cmp_and_relative_indexing() -> None:
    opdescs = [
        _opdesc(dst_mask=0x8),  # .x
        _opdesc(dst_mask=0xF),  # .xyzw
    ]
    # Subrutina [0..2): mova a0.x, v0.x ; mov o1, c4[a0.x]
    # main [2..8):
    #   2: call 0 (+2)
    #   3: cmp v1, gt, eq, c0
    #   4: ifc cmp.x, 0x6 (+1)
    #   5:   mov o0, c1      (then)
    #   6:   mov o0, c2      (else)
    #   7: end
    insns = [
        _encode_fmt1u(0x12, 0x00, 0x00, 0),            # 0: mova o0.x, v0
        _encode_fmt1u(0x13, 0x01, 0x24, 1, idx1=1),    # 1: mov o1, c4[a0.x]
        _encode_fmt2(0x24, 0, 0, 0, 0, 2),             # 2: call 0 (+2)
        _encode_cmp(4, 0, 0x01, 0x20, 1),              # 3: cmp v1, gt, eq, c0
        _encode_fmt2(0x28, 1, 0, 2, 6, 1),             # 4: ifc cmp.x, 6 (+1)
        _encode_fmt1u(0x13, 0x00, 0x21, 1),            # 5: mov o0, c1
        _encode_fmt1u(0x13, 0x00, 0x22, 1),            # 6: mov o0, c2
        0x22 << 26,                                    # 7: end
    ]
    lib = parse_dvlb(_build_shader(insns, opdescs, main_offset=2, endmain_offset=8))

    uniforms = {
        0: (5.0, 0.0, 0.0, 0.0),
        1: (10.0, 0.0, 0.0, 1.0),
        2: (-10.0, 0.0, 0.0, 1.0),
        6: (7.0, 8.0, 9.0, 1.0),  # c4[2]
    }
    taken = execute_vertex_shader(
        lib,
        inputs={0: (2.8, 0.0, 0.0, 0.0), 1: (6.0, 0.0, 0.0, 0.0)},
        uniforms=uniforms,
    )
    assert taken.a0[0] == 2
    assert taken.outputs[1] == (7.0, 8.0, 9.0, 1.0)
    assert taken.outputs[0] == (10.0, 0.0, 0.0, 1.0)

    skipped = execute_vertex_shader(
        lib,
        inputs={0: (2.0, 0.0, 0.0, 0.0), 1: (1.0, 0.0, 0.0, 0.0)},
        uniforms=uniforms,
    )
    assert skipped.outputs[0] == (-10.0, 0.0, 0.0, 1.0)


def test_translates_vertex_shader_to_valid_glsl_es300() -> None:
    opdescs = [_opdesc(dst_mask=0xF)]
    insns = [
        _encode_fmt1u(0x13, 0x00, 0x00, 0),            # 0: mov o0, v0 (subrutina)
        _encode_fmt2(0x24, 0, 0, 0, 0, 1),             # 1: call 0 (+1)
        _encode_cmp(4, 0, 0x00, 0x20, 0),              # 2: cmp v0, gt, eq, c0
        _encode_fmt2(0x28, 1, 0, 2, 4, 0),             # 3: ifc cmp.x, 4 (+0)
        _encode_fmt1(0x00, 0x01, 0x00, 0x21, 0),       # 4: add o1, v0, c1
        0x22 << 26,                                    # 5: end
    ]
    lib = parse_dvlb(
        _build_shader(
            insns,
            opdescs,
            main_offset=1,
            endmain_offset=6,
            fvec_consts=[(0, (0x3F0000, 0x0, 0x0, 0x0))],
            outputs=[(0, 0), (2, 1)],
        )
    )
    glsl = translate_vertex_shader_to_glsl(lib)
    assert glsl.startswith("#version 300 es\n")
    assert "in vec4 v0;" in glsl
    assert "uniform vec4 c[96];" in glsl
    assert "const vec4 PICA_CONST_c0 = vec4(1.0, 0.0, 0.0, 0.0);" in glsl
    assert "out vec4 out_position;" in glsl
    assert "out vec4 out_color;" in glsl
    assert "gl_Position = o[0];" in glsl
    assert "void pica_fn_0000_0001()" in glsl
    assert "if (cmp_flag.x)" in glsl
    assert "1.0 / 0.0" not in glsl
    assert "0.0 / 0.0" not in glsl
    assert "uintBitsToFloat(0x7F800000u)" in glsl
    assert "uintBitsToFloat(0x7FC00000u)" in glsl

    import shutil
    import subprocess
    import tempfile

    validator = shutil.which("glslangValidator")
    if validator:
        with tempfile.NamedTemporaryFile(suffix=".vert", mode="w", encoding="utf-8") as tmp:
            tmp.write(glsl)
            tmp.flush()
            res = subprocess.run([validator, tmp.name], capture_output=True, text=True)
            assert res.returncode == 0, res.stdout + res.stderr

    # Geometry shader debe rechazarse explícitamente.
    gs_lib = parse_dvlb(_build_shader([0x2A << 26, 0x22 << 26], opdescs, shader_type=1))
    with pytest.raises(ShaderTranslateError):
        translate_vertex_shader_to_glsl(gs_lib)


def test_reports_unsupported_instruction_honestly() -> None:
    bad_lib = parse_dvlb(_build_shader([0x10 << 26, 0x22 << 26], [_opdesc()]))
    with pytest.raises(ShaderTranslateError, match="desconocida"):
        execute_vertex_shader(bad_lib, inputs={})
    with pytest.raises(ShaderTranslateError, match="desconocida"):
        translate_vertex_shader_to_glsl(bad_lib)
