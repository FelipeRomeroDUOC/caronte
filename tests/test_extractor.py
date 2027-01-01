"""Pruebas de comportamiento real para caronte.extractor usando datos sintéticos.

Decisión de proyecto: ningún test depende de una ROM real; todos construyen
mini-archivos .3ds falsos en memoria. Efecto práctico: el repositorio público se
mantiene libre de contenido con copyright (Regla 4 y 5) y la batería corre en
milisegundos en cualquier PC.
"""

from pathlib import Path
import struct

import pytest

from caronte.extractor import (
    EncryptedRomError,
    ExtractorError,
    decompress_blz,
    extract_3ds,
)

MEDIA_UNIT = 0x200


def _build_fake_3ds(
    *,
    code_bytes: bytes,
    extra_files: dict[str, bytes] | None = None,
    decrypted: bool = True,
    code_compressed: bool = False,
    title_id: int = 0x00040000001B4000,
    product_code: str = "CTR-P-TEST",
    text_section: tuple[int, int, int] = (0x00100000, 1, 0x1000),
    rodata_section: tuple[int, int, int] = (0x00101000, 1, 0x0400),
    data_section: tuple[int, int, int] = (0x00102000, 1, 0x0200),
    stack_size: int = 0x4000,
    bss_size: int = 0x0800,
    include_code_entry: bool = True,
) -> bytes:
    """Construye una imagen .3ds mínima siguiendo los offsets del formato NCSD/NCCH."""
    files: dict[str, bytes] = {}
    if include_code_entry:
        files[".code"] = code_bytes
    if extra_files:
        files.update(extra_files)

    exefs_header = bytearray(0x200)
    exefs_body = bytearray()
    for index, (name, payload) in enumerate(files.items()):
        offset = len(exefs_body)
        struct.pack_into("<8sII", exefs_header, index * 16, name.encode("ascii"), offset, len(payload))
        exefs_body.extend(payload)
        remainder = len(exefs_body) % MEDIA_UNIT
        if remainder:
            exefs_body.extend(b"\x00" * (MEDIA_UNIT - remainder))

    exefs = bytes(exefs_header) + bytes(exefs_body)
    exefs_size_units = len(exefs) // MEDIA_UNIT

    exheader = bytearray(0x400)
    exheader[0x0D] = 0x01 if code_compressed else 0x00
    struct.pack_into("<III", exheader, 0x10, *text_section)
    struct.pack_into("<I", exheader, 0x1C, stack_size)
    struct.pack_into("<III", exheader, 0x20, *rodata_section)
    struct.pack_into("<III", exheader, 0x30, *data_section)
    struct.pack_into("<I", exheader, 0x3C, bss_size)

    ncch_header = bytearray(0x200)
    ncch_header[0x100:0x104] = b"NCCH"
    struct.pack_into("<Q", ncch_header, 0x118, title_id)
    ncch_header[0x150 : 0x150 + len(product_code)] = product_code.encode("ascii")
    struct.pack_into("<I", ncch_header, 0x180, len(exheader))
    ncch_header[0x188 + 7] = 0x04 if decrypted else 0x00

    exefs_offset_units = (len(ncch_header) + len(exheader)) // MEDIA_UNIT
    struct.pack_into("<II", ncch_header, 0x1A0, exefs_offset_units, exefs_size_units)

    ncch = bytes(ncch_header) + bytes(exheader) + exefs
    ncch_offset_units = 0x4000 // MEDIA_UNIT
    ncch_size_units = len(ncch) // MEDIA_UNIT

    ncsd_header = bytearray(0x4000)
    ncsd_header[0x100:0x104] = b"NCSD"
    struct.pack_into("<II", ncsd_header, 0x120, ncch_offset_units, ncch_size_units)

    return bytes(ncsd_header) + ncch


def _hand_encoded_blz_sample() -> tuple[bytes, bytes]:
    """Devuelve (comprimido, esperado) calculado a mano según la especificación BLZ.

    Decisión de prueba (Regla 5): no se usa un compresor escrito por nosotros
    para generar el caso de prueba. Efecto práctico: si nuestro descompresor
    tuviera un bug espejo al codificador, este dato independiente lo detectaría.

    Salida esperada: b"XY" (prefijo sin comprimir) + b"ABCD" * 6 (26 bytes totales).
    Stream inverso (banderas 0b00001000 = 0x08):
      - bits 7..4 (0): literales D, C, B, A -> out[22:26] = b"ABCD"
      - bit 3 (1):     ref atrás (disp=4, len=18) -> out[4:22] = b"CD" + b"ABCD"*4
      - bits 2..1 (0): literales B, A -> out[2:4] = b"AB"
      - bit 0:         no se lee porque el stream ya llegó al prefijo
    """
    expected = b"XY" + b"ABCD" * 6
    prefix = b"XY"
    stream = bytes([ord("A"), ord("B"), 0x01, 0xF0, ord("A"), ord("B"), ord("C"), ord("D"), 0x08])
    header_size = 8
    comp_region_size = len(stream) + header_size
    total_len = len(prefix) + comp_region_size
    extra_size = len(expected) - total_len
    comp_info = (header_size << 24) | comp_region_size
    compressed = prefix + stream + struct.pack("<II", comp_info, extra_size)
    return compressed, expected


def test_extracts_decrypted_3ds_and_memory_layout(tmp_path: Path) -> None:
    expected_code = bytes.fromhex("02 00 81 E0 1E FF 2F E1")
    expected_icon = b"ICONDATA"
    rom_path = tmp_path / "sample.3ds"
    rom_path.write_bytes(
        _build_fake_3ds(
            code_bytes=expected_code,
            extra_files={"icon": expected_icon},
            decrypted=True,
            code_compressed=False,
        )
    )

    game = extract_3ds(rom_path)

    assert game.title_id == 0x00040000001B4000
    assert game.product_code == "CTR-P-TEST"
    assert game.code_was_compressed is False
    assert game.code == expected_code
    assert game.exefs_files["icon"] == expected_icon
    assert game.layout.text.address == 0x00100000
    assert game.layout.text.size == 0x1000
    assert game.layout.rodata.address == 0x00101000
    assert game.layout.data.address == 0x00102000
    assert game.layout.stack_size == 0x4000
    assert game.layout.bss_size == 0x0800


def test_decompresses_blz_code_automatically(tmp_path: Path) -> None:
    compressed, expected = _hand_encoded_blz_sample()
    assert decompress_blz(compressed) == expected

    rom_path = tmp_path / "compressed.3ds"
    rom_path.write_bytes(_build_fake_3ds(code_bytes=compressed, code_compressed=True))

    game = extract_3ds(rom_path)

    assert game.code_was_compressed is True
    assert game.code == expected


def test_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ExtractorError, match="No se encontró"):
        extract_3ds(tmp_path / "no_existe.3ds")


def test_rejects_non_ncsd_file(tmp_path: Path) -> None:
    bogus = tmp_path / "basura.3ds"
    bogus.write_bytes(b"NO_ES_UNA_ROM" * 100)

    with pytest.raises(ExtractorError, match="NCSD"):
        extract_3ds(bogus)


def test_rejects_truncated_rom(tmp_path: Path) -> None:
    full = _build_fake_3ds(code_bytes=b"\x01\x02\x03\x04")
    truncated = tmp_path / "cortada.3ds"
    truncated.write_bytes(full[:-0x180])

    with pytest.raises(ExtractorError, match="truncado"):
        extract_3ds(truncated)


def test_rejects_exefs_without_code_entry(tmp_path: Path) -> None:
    rom_path = tmp_path / "nocode.3ds"
    rom_path.write_bytes(
        _build_fake_3ds(code_bytes=b"", extra_files={"banner": b"BAN"}, include_code_entry=False)
    )

    with pytest.raises(ExtractorError, match=r"\.code"):
        extract_3ds(rom_path)


def test_rejects_corrupted_blz_sizes() -> None:
    bad_footer = struct.pack("<II", (8 << 24) | 0x00FFFFFF, 0)
    with pytest.raises(ExtractorError, match="BLZ"):
        decompress_blz(b"\x00" * 4 + bad_footer)

    huge_output = struct.pack("<II", (8 << 24) | 8, 1024 * 1024 * 1024)
    with pytest.raises(ExtractorError, match="límite"):
        decompress_blz(huge_output)


def test_accepts_plaintext_exefs_when_nocrypto_flag_was_not_flipped(tmp_path: Path) -> None:
    expected_code = bytes.fromhex("07 00 00 EB 1E FF 2F E1")
    raw = bytearray(_build_fake_3ds(code_bytes=expected_code, decrypted=False))
    # Replica el caso real de dumps descifrados con herramienta antigua (flags[7] = 0x01).
    raw[0x4000 + 0x188 + 7] = 0x01
    rom_path = tmp_path / "legacy_decrypted.3ds"
    rom_path.write_bytes(raw)

    game = extract_3ds(rom_path)

    assert game.code == expected_code


def test_rejects_unmarked_rom_with_unreadable_exefs_header(tmp_path: Path) -> None:
    raw = bytearray(_build_fake_3ds(code_bytes=b"\xAA" * 16, decrypted=False))
    # Reemplaza la cabecera ExeFS por bytes que simulan cifrado AES.
    exefs_header_start = 0x4000 + 0x200 + 0x400
    raw[exefs_header_start : exefs_header_start + 0x200] = bytes((i * 73 + 19) & 0xFF for i in range(0x200))
    rom_path = tmp_path / "truly_encrypted.3ds"
    rom_path.write_bytes(raw)

    with pytest.raises(EncryptedRomError, match="cifrada"):
        extract_3ds(rom_path)
