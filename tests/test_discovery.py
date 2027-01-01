"""Pruebas de comportamiento real para caronte.discovery con bloques .code sintéticos.

Decisión de proyecto (Reglas 4 y 5): los binarios de prueba se construyen en
memoria con instrucciones ARMv6/Thumb conocidas y sin depender de ninguna ROM
real. Efecto práctico: validan las reglas de alineación, páginas y filtros en
milisegundos dentro del repositorio público.
"""

import struct

import pytest

from caronte.discovery import PAGE_SIZE_BYTES, DiscoveryError, discover_entry_points
from caronte.extractor import CodeSection, MemoryLayout


def _build_code_image(
    text_bytes: bytes,
    rodata_bytes: bytes = b"",
    data_bytes: bytes = b"",
    *,
    text_address: int = 0x00100000,
) -> tuple[bytes, MemoryLayout]:
    """Empaqueta .text, .rodata y .data alineados a páginas de 0x1000 bytes como en 3DS."""
    text_pages = max(1, (len(text_bytes) + PAGE_SIZE_BYTES - 1) // PAGE_SIZE_BYTES)
    rodata_pages = (len(rodata_bytes) + PAGE_SIZE_BYTES - 1) // PAGE_SIZE_BYTES if rodata_bytes else 0
    data_pages = (len(data_bytes) + PAGE_SIZE_BYTES - 1) // PAGE_SIZE_BYTES if data_bytes else 0

    rodata_address = text_address + text_pages * PAGE_SIZE_BYTES
    data_address = rodata_address + rodata_pages * PAGE_SIZE_BYTES

    image = bytearray()
    image.extend(text_bytes.ljust(text_pages * PAGE_SIZE_BYTES, b"\x00"))
    if rodata_pages:
        image.extend(rodata_bytes.ljust(rodata_pages * PAGE_SIZE_BYTES, b"\x00"))
    if data_pages:
        image.extend(data_bytes.ljust(data_pages * PAGE_SIZE_BYTES, b"\x00"))

    layout = MemoryLayout(
        text=CodeSection(address=text_address, max_pages=text_pages, size=len(text_bytes)),
        rodata=CodeSection(address=rodata_address, max_pages=rodata_pages, size=len(rodata_bytes)),
        data=CodeSection(address=data_address, max_pages=data_pages, size=len(data_bytes)),
        stack_size=0x1000,
        bss_size=0,
    )
    return bytes(image), layout


def test_discovers_arm_table_in_rodata_and_thumb_table_in_data() -> None:
    # Dos funciones ARM en 0x100000 y 0x100008, y dos Thumb en 0x100010 y 0x100014.
    text = bytes.fromhex(
        "02 00 81 E0  1E FF 2F E1  "  # 0x100000: add r0,r1,r2 ; bx lr (ARM)
        "00 00 A0 E1  1E FF 2F E1  "  # 0x100008: mov r0,r0    ; bx lr (ARM)
        "01 20  70 47  "              # 0x100010: movs r0, #1  ; bx lr (Thumb)
        "02 20  70 47"                # 0x100014: movs r0, #2  ; bx lr (Thumb)
    )
    rodata = struct.pack("<II", 0x00100000, 0x00100008)
    # Bit bajo en 1 indica destino Thumb según la especificación ARMv6/Thumb.
    data = struct.pack("<II", 0x00100010 | 1, 0x00100014 | 1)
    code, layout = _build_code_image(text, rodata, data)

    result = discover_entry_points(code, layout)

    assert result.entry_points == [
        (0x00100000, "arm"),
        (0x00100008, "arm"),
        (0x00100010, "thumb"),
        (0x00100014, "thumb"),
    ]
    assert [(r.section_name, r.table_address, r.count) for r in result.pointer_runs] == [
        (".rodata", layout.rodata.address, 2),
        (".data", layout.data.address, 2),
    ]
    assert result.rejected_candidates == 0


def test_filters_isolated_pointer_and_misaligned_address() -> None:
    text = bytes.fromhex("02 00 81 E0  1E FF 2F E1")
    # Puntero válido aislado, valor terminando en 2 (ni ARM ni Thumb) y separador 0.
    rodata = struct.pack("<III", 0x00100000, 0x00100002, 0)
    code, layout = _build_code_image(text, rodata)

    strict = discover_entry_points(code, layout, min_run_length=2)
    assert strict.entry_points == []
    assert strict.pointer_runs == []

    permissive = discover_entry_points(code, layout, min_run_length=1)
    assert permissive.entry_points == [(0x00100000, "arm")]


def test_rejects_pointers_targeting_zero_padding_or_undecodable_bytes() -> None:
    text = bytes.fromhex("00 00 00 00  FF FF FF FF")
    rodata = struct.pack("<II", 0x00100000, 0x00100004)
    code, layout = _build_code_image(text, rodata)

    result = discover_entry_points(code, layout)

    assert result.entry_points == []
    assert result.pointer_runs == []
    assert result.rejected_candidates == 2


def test_handles_empty_sections_and_rejects_invalid_inputs() -> None:
    text = bytes.fromhex("1E FF 2F E1")
    code, layout = _build_code_image(text)

    empty_result = discover_entry_points(code, layout)
    assert empty_result.entry_points == []
    assert empty_result.pointer_runs == []

    with pytest.raises(DiscoveryError, match="min_run_length"):
        discover_entry_points(code, layout, min_run_length=0)

    out_of_bounds_layout = MemoryLayout(
        text=layout.text,
        rodata=CodeSection(address=0x00101000, max_pages=1, size=0x2000),
        data=layout.data,
        stack_size=0x1000,
        bss_size=0,
    )
    with pytest.raises(DiscoveryError, match="excede"):
        discover_entry_points(code, out_of_bounds_layout)


def test_rejects_thumb_candidate_with_thumb2_32bit_instruction() -> None:
    # 0x100000: push {r4, lr} ; bx lr (Thumb ARMv6K válido)
    # 0x100008: movs r0, #1 ; add.w r0, r0, r1 (Thumb-2 de 32 bits imposible en 3DS)
    text = bytes.fromhex(
        "10 B5  70 47  00 00 00 00  "
        "01 20  00 EB 01 00  70 47"
    )
    rodata = struct.pack("<II", 0x00100000 | 1, 0x00100008 | 1)
    code, layout = _build_code_image(text, rodata)

    result = discover_entry_points(code, layout, min_run_length=1)

    assert result.entry_points == [(0x00100000, "thumb")]
    assert result.rejected_candidates == 1

