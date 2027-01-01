"""Tests para el lector y desensamblador de shaders PICA200 (DVLB/DVLP/DVLE).

Regla del proyecto: todos los binarios de prueba son sintéticos y construidos
en memoria para no depender de ROMs ni datos con copyright dentro del repo.
"""

from __future__ import annotations

import math
import struct

import pytest

from caronte.pica_shader import (
    ShaderParseError,
    decode_float24,
    decode_pica_instruction,
    disassemble_dvle,
    find_dvlb_offsets,
    parse_dvlb,
)


def _opdesc(
    dst_mask: int = 0xF,
    neg1: int = 0,
    swz1: int = 0x1B,
    neg2: int = 0,
    swz2: int = 0x1B,
    neg3: int = 0,
    swz3: int = 0x1B,
) -> int:
    """Empaqueta un descriptor de operando PICA200 según 3dbrew."""
    return (
        (dst_mask & 0xF)
        | ((neg1 & 1) << 4)
        | ((swz1 & 0xFF) << 5)
        | ((neg2 & 1) << 13)
        | ((swz2 & 0xFF) << 14)
        | ((neg3 & 1) << 22)
        | ((swz3 & 0xFF) << 23)
    )


def _build_synthetic_dvlb(
    instructions: list[int],
    opdescs: list[int],
    *,
    filename: str = "test_shader.vsh",
) -> bytes:
    """Construye un contenedor DVLB/DVLP/DVLE válido mínimo para pruebas."""
    # DVLP
    dvlp_sym = filename.encode("ascii") + b"\x00"
    code_off = 0x28
    opdesc_off = code_off + len(instructions) * 4
    dvlp_sym_off = opdesc_off + len(opdescs) * 8
    dvlp = bytearray()
    dvlp += struct.pack(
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
        len(dvlp_sym),
    )
    for word in instructions:
        dvlp += struct.pack("<I", word)
    for desc in opdescs:
        dvlp += struct.pack("<II", desc, 0x0F)
    dvlp += dvlp_sym

    # DVLE (constantes: bool, ivec4 y fvec4 con float24)
    sym_entries = [b"main", b"endmain", b"v_pos", b"u_mat"]
    sym_blob = bytearray()
    sym_offs: dict[bytes, int] = {}
    for s in sym_entries:
        sym_offs[s] = len(sym_blob)
        sym_blob += s + b"\x00"

    # float24: 1.0=0x3F0000, -2.5=0xC04000, 0.0=0x000000, 0.5=0x3E0000
    c_bool = struct.pack("<BBBBB15x", 0, 0, 2, 0, 1)
    c_ivec = struct.pack("<BBBBBBBB12x", 1, 0, 1, 0, 4, 0, 1, 0)
    c_fvec = struct.pack("<BBBBIIII", 2, 0, 3, 0, 0x3F0000, 0xC04000, 0x000000, 0x3E0000)
    const_tbl = c_bool + c_ivec + c_fvec

    label_tbl = struct.pack("<B3xIII", 0, 0, 0xFFFFFFFF, sym_offs[b"main"])
    label_tbl += struct.pack("<B3xIII", 1, len(instructions), 0xFFFFFFFF, sym_offs[b"endmain"])

    out_tbl = struct.pack("<HHHH", 0, 0, 0xF, 0)  # position -> o0
    out_tbl += struct.pack("<HHHH", 2, 1, 0xF, 0)  # color -> o1

    unif_tbl = struct.pack("<IHH", sym_offs[b"v_pos"], 0x00, 0x00)  # v0
    unif_tbl += struct.pack("<IHH", sym_offs[b"u_mat"], 0x14, 0x17)  # c4..c7

    const_off = 0x40
    label_off = const_off + len(const_tbl)
    out_off = label_off + len(label_tbl)
    unif_off = out_off + len(out_tbl)
    sym_off = unif_off + len(unif_tbl)

    dvle = bytearray()
    dvle += struct.pack(
        "<4sHBBIIII",
        b"DVLE",
        0x1002,
        0,  # vertex shader
        0,
        0,
        len(instructions),
        0,
        0,
    )
    dvle += struct.pack(
        "<10I",
        const_off, 3,
        label_off, 2,
        out_off, 2,
        unif_off, 2,
        sym_off, len(sym_blob),
    )
    dvle += const_tbl + label_tbl + out_tbl + unif_tbl + sym_blob

    dvle_offset = 12 + len(dvlp)
    header = struct.pack("<4sII", b"DVLB", 1, dvle_offset)
    return header + bytes(dvlp) + bytes(dvle)


def test_parses_dvlb_metadata_and_float24_constants() -> None:
    nop = 0x21 << 26
    end = 0x22 << 26
    blob = _build_synthetic_dvlb([nop, end], [_opdesc()])

    lib = parse_dvlb(blob)
    assert lib.program.version == 0x1002
    assert lib.program.instructions == (nop, end)
    assert lib.program.filenames == ("test_shader.vsh",)

    assert len(lib.entries) == 1
    entry = lib.entries[0]
    assert entry.shader_type == "vertex"
    assert (entry.main_offset, entry.endmain_offset) == (0, 2)

    assert len(entry.constants) == 3
    assert entry.constants[0].kind == "bool"
    assert entry.constants[0].reg_id == 2
    assert entry.constants[0].value is True

    assert entry.constants[1].kind == "ivec4"
    assert entry.constants[1].reg_id == 1
    assert entry.constants[1].value == (4, 0, 1, 0)

    assert entry.constants[2].kind == "fvec4"
    assert entry.constants[2].reg_id == 3
    assert entry.constants[2].value == (1.0, -2.5, 0.0, 0.5)

    assert [(lb.name, lb.address) for lb in entry.labels] == [("main", 0), ("endmain", 2)]
    assert [(o.semantic, o.reg_id) for o in entry.outputs] == [("position", 0), ("color", 1)]
    assert [(u.name, u.register_kind, u.start_reg, u.end_reg) for u in entry.uniforms] == [
        ("v_pos", "input", 0x00, 0x00),
        ("u_mat", "fvec", 0x14, 0x17),
    ]


def test_decodes_key_pica200_instruction_formats() -> None:
    # Descriptores con máscaras, negaciones y swizzles distintos.
    opdescs = [
        _opdesc(dst_mask=0xC, neg1=1, swz1=0x00),  # .xy, -src1.xxxx
        _opdesc(dst_mask=0xF, neg1=0, swz1=0x1B, neg2=0, swz2=0xE4),  # xyzw, wzyx
        _opdesc(dst_mask=0xF, neg1=0, swz1=0x1B, neg2=1, swz2=0x1B, neg3=0, swz3=0x1B),
    ]
    # MOV o0.xy, -v0.xxxx  (fmt 1u: op=0x13, dst=0, src1=0, desc=0)
    ins_mov = (0x13 << 26) | (0 << 21) | (0 << 12) | 0
    # ADD r0, r1, r2.wzyx  (fmt 1: op=0x00, dst=r0(0x10), src1=r1(0x11), src2=r2(0x12), desc=1)
    ins_add = (0x00 << 26) | (0x10 << 21) | (0x11 << 12) | (0x12 << 7) | 1
    # DP4 o0, c4[a0.x], v1  (fmt 1: op=0x02, dst=o0, idx1=1(a0.x), src1=c4(0x24), src2=v1(1), desc=0)
    ins_dp4 = (0x02 << 26) | (0 << 21) | (1 << 19) | (0x24 << 12) | (1 << 7) | 0
    # MAD r3, r0, -c0, r2  (fmt 5: op3=7, dst=r3(0x13), idx2=0, src1=r0(0x10), src2=c0(0x20), src3=r2(0x12), desc=2)
    ins_mad = (0x7 << 29) | (0x13 << 24) | (0x10 << 17) | (0x20 << 10) | (0x12 << 5) | 2
    # MADI r4, r0, -r1, c1[aL]  (fmt 5i: op3=6, dst=r4(0x14), idx3=3(aL), src1=r0(0x10), src2=r1(0x11), src3=c1(0x21), desc=2)
    ins_madi = (0x6 << 29) | (0x14 << 24) | (3 << 22) | (0x10 << 17) | (0x11 << 12) | (0x21 << 5) | 2
    # CMP r0, lt, ge, r1  (fmt 1c: op6=0x2E, cmpx=2(lt), cmpy=5(ge), src1=r0(0x10), src2=r1(0x11), desc=1)
    ins_cmp = (0x2E << 26) | (2 << 24) | (5 << 21) | (0x10 << 12) | (0x11 << 7) | 1
    # CALL 0x10 (+4) (fmt 2: op=0x24)
    ins_call = (0x24 << 26) | (0x10 << 10) | 4
    # IFC cmp.x && !cmp.y, 0x20 (+3) (fmt 2: op=0x28, refx=1, refy=0, cond=1(and))
    ins_ifc = (0x28 << 26) | (1 << 25) | (0 << 24) | (1 << 22) | (0x20 << 10) | 3
    # LOOP i2, 0x30 (fmt 3: op=0x29, const=2)
    ins_loop = (0x29 << 26) | (2 << 22) | (0x30 << 10)
    ins_nop = 0x21 << 26
    ins_end = 0x22 << 26

    blob = _build_synthetic_dvlb(
        [ins_mov, ins_add, ins_dp4, ins_mad, ins_madi, ins_cmp, ins_call, ins_ifc, ins_loop, ins_nop, ins_end],
        opdescs,
    )
    decoded = disassemble_dvle(parse_dvlb(blob))
    texts = [ins.format_text() for ins in decoded]
    assert texts == [
        "mov o0.xy, -v0.xxxx",
        "add r0.xyzw, r1, r2.wzyx",
        "dp4 o0.xy, -c4[a0.x].xxxx, v1",
        "mad r3.xyzw, r0, -c0, r2",
        "madi r4.xyzw, r0, -r1, c1[aL]",
        "cmp r0, lt, ge, r1.wzyx",
        "call 0x10 (+4)",
        "ifc cmp.x && !cmp.y, 0x20 (+3)",
        "loop i2, 0x30",
        "nop",
        "end",
    ]


def test_decodes_unknown_opcode_and_handles_edge_float24() -> None:
    unknown = decode_pica_instruction(0x10 << 26, [])
    assert unknown.mnemonic == "unknown"
    assert unknown.opcode == 0x10
    assert "unknown" in unknown.format_text()

    assert decode_float24(0x7F0000) == math.inf
    assert decode_float24(0xFF0000) == -math.inf
    assert math.isnan(decode_float24(0x7F0001))
    # Subnormal (exponente 0, mantisa no nula) debe colapsarse a +0.0 en PICA200.
    subnormal = decode_float24(0x001234)
    assert subnormal == 0.0 and not math.copysign(1.0, subnormal) < 0


def test_rejects_truncated_or_invalid_dvlb_and_filters_false_magic() -> None:
    with pytest.raises(ShaderParseError):
        parse_dvlb(b"NOPE1234")

    valid = _build_synthetic_dvlb([0x22 << 26], [_opdesc()])
    with pytest.raises(ShaderParseError):
        parse_dvlb(valid[:20])

    # Un "DVLB" falso seguido de basura debe ser ignorado por find_dvlb_offsets.
    haystack = b"basura DVLB\x01\x02\x03\x04 mas texto " + valid + b" cola"
    expected_offset = haystack.index(valid)
    assert find_dvlb_offsets(haystack) == [expected_offset]
