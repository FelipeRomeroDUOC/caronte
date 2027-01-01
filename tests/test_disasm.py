"""Pruebas de comportamiento real para caronte.disasm con bytes ARMv6/Thumb conocidos.

Decisión de proyecto (Reglas 4 y 5): cada caso usa secuencias cortas calculadas
según el manual de arquitectura ARMv6/Thumb, sin depender de ninguna ROM real.
Efecto práctico: las pruebas son rápidas, legales en el repo público y verifican
el resultado contra una especificación externa independiente.
"""

import pytest

from caronte.disasm import DisasmError, analyze_text_section, disassemble_range
from caronte.extractor import CodeSection, MemoryLayout


def _layout_for_text(address: int, size: int) -> MemoryLayout:
    return MemoryLayout(
        text=CodeSection(address=address, max_pages=1, size=size),
        rodata=CodeSection(address=address + 0x1000, max_pages=0, size=0),
        data=CodeSection(address=address + 0x2000, max_pages=0, size=0),
        stack_size=0x1000,
        bss_size=0,
    )


def test_disassembles_arm_instructions_with_real_addresses() -> None:
    # Codificaciones ARMv6 little-endian tomadas de la especificación ARM:
    #   add r0, r1, r2  -> E0810002
    #   bl  +0x10       -> EB000004 (desde 0x00100004 apunta a 0x0010001C)
    #   svc #0x08       -> EF000008
    #   bx  lr          -> E12FFF1E
    code = bytes.fromhex("02 00 81 E0  04 00 00 EB  08 00 00 EF  1E FF 2F E1")

    instructions = disassemble_range(code, 0x00100000, 0x00100000, len(code), mode="arm")

    assert [(i.address, i.mnemonic, i.op_str, i.is_data) for i in instructions] == [
        (0x00100000, "add", "r0, r1, r2", False),
        (0x00100004, "bl", "#0x10001c", False),
        (0x00100008, "svc", "#8", False),
        (0x0010000C, "bx", "lr", False),
    ]


def test_disassembles_thumb_instructions_in_16bit_steps() -> None:
    # Codificaciones Thumb (16 bits, little-endian):
    #   movs r0, #1 -> 2001
    #   bx   lr     -> 4770
    code = bytes.fromhex("01 20  70 47")

    instructions = disassemble_range(code, 0x00200000, 0x00200000, len(code), mode="thumb")

    assert [(i.address, i.mnemonic, i.op_str, i.is_data) for i in instructions] == [
        (0x00200000, "movs", "r0, #1", False),
        (0x00200002, "bx", "lr", False),
    ]


def test_skips_undecodable_bytes_and_continues_disassembling() -> None:
    # Entre dos instrucciones válidas se intercala 0xFFFFFFFF, que no tiene
    # decodificación en ARMv6 y obliga a Capstone a activar skipdata (id == 0).
    # Nota práctica: esto verifica el salto de bytes inválidos, NO la detección
    # completa de literal pools (textos/constantes pueden parecer instrucciones).
    code = bytes.fromhex("02 00 81 E0  FF FF FF FF  1E FF 2F E1")
    layout = _layout_for_text(0x00100000, len(code))

    instructions = disassemble_range(code, 0x00100000, 0x00100000, len(code), mode="arm")
    valid = [i for i in instructions if not i.is_data]
    assert [(i.address, i.mnemonic) for i in valid] == [
        (0x00100000, "add"),
        (0x00100008, "bx"),
    ]

    report = analyze_text_section(code, layout, mode="arm")
    assert report.instruction_count == 2
    assert report.undecoded_bytes == 4


def test_classifies_direct_calls_indirect_branches_svc_and_returns() -> None:
    # Bloque de prueba con un caso de cada categoría:
    #   0x100000: bl  #0x100020  -> llamada directa
    #   0x100004: blx r3         -> salto indirecto
    #   0x100008: bx  r0         -> salto indirecto
    #   0x10000C: svc #0x25      -> llamada al sistema 0x25
    #   0x100010: bx  lr         -> retorno normal (NO salto indirecto)
    code = bytes.fromhex(
        "06 00 00 EB  "
        "33 FF 2F E1  "
        "10 FF 2F E1  "
        "25 00 00 EF  "
        "1E FF 2F E1"
    )
    layout = _layout_for_text(0x00100000, len(code))

    report = analyze_text_section(code, layout, mode="arm")

    assert report.instruction_count == 5
    assert report.undecoded_bytes == 0
    assert [(c.address, c.target) for c in report.direct_calls] == [(0x00100000, 0x00100020)]
    assert [(b.address, b.mnemonic, b.op_str) for b in report.indirect_branches] == [
        (0x00100004, "blx", "r3"),
        (0x00100008, "bx", "r0"),
    ]
    assert [(s.address, s.number) for s in report.system_calls] == [(0x0010000C, 0x25)]
    assert report.return_count == 1
    assert report.mnemonic_counts["bx"] == 2


def test_rejects_out_of_bounds_ranges_and_invalid_mode() -> None:
    code = bytes.fromhex("1E FF 2F E1")

    with pytest.raises(DisasmError, match="excede"):
        disassemble_range(code, 0x00100000, 0x00100000, 8, mode="arm")

    with pytest.raises(DisasmError, match="menor que la base"):
        disassemble_range(code, 0x00100000, 0x000FFFFC, 4, mode="arm")

    with pytest.raises(DisasmError, match="excede"):
        analyze_text_section(code, _layout_for_text(0x00100000, 16), mode="arm")

    with pytest.raises(DisasmError, match="Modo"):
        disassemble_range(code, 0x00100000, 0x00100000, 4, mode="x86")  # type: ignore[arg-type]
