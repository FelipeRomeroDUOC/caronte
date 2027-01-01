"""Extracción de ExeFS y metadatos de memoria desde imágenes Nintendo 3DS (.3ds).

Decisión de proyecto: este módulo vive separado del desensamblado (capstone) y
de la verificación (unicorn) para que los formatos de contenedor queden aislados
en un solo lugar. Efecto práctico: cuando Caronte soporte .cia, .3dsx o updates,
solo habrá que tocar este archivo sin arrastrar cambios al resto de la tubería.

También lee el archivo por desplazamientos concretos (seek/read) en lugar de
cargarlo completo en memoria. Efecto práctico: puede abrir juegos de 1 a 4 GB
consumiendo apenas unos megabytes de RAM.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct

# Única fuente de verdad para posiciones y tamaños del formato NCSD/NCCH/ExeFS.
# Efecto práctico: si una auditoría o cambio de formato obliga a corregir un
# dato, se actualiza en un solo sitio sin riesgo de desincronización (Regla 3).
MEDIA_UNIT_BYTES = 0x200
NCSD_MAGIC = b"NCSD"
NCSD_MAGIC_OFFSET = 0x100
NCSD_PARTITION_TABLE_OFFSET = 0x120

NCCH_MAGIC = b"NCCH"
NCCH_HEADER_BYTES = 0x200
NCCH_MAGIC_OFFSET = 0x100
NCCH_TITLE_ID_OFFSET = 0x118
NCCH_PRODUCT_CODE_OFFSET = 0x150
NCCH_EXHEADER_SIZE_OFFSET = 0x180
NCCH_FLAGS_OFFSET = 0x188
NCCH_FLAG_NO_CRYPTO = 0x04
NCCH_EXEFS_OFFSET_OFFSET = 0x1A0
NCCH_EXEFS_SIZE_OFFSET = 0x1A4

EXHEADER_MIN_BYTES = 0x40
EXHEADER_FLAGS_OFFSET = 0x0D
EXHEADER_FLAG_CODE_COMPRESSED = 0x01
EXHEADER_TEXT_OFFSET = 0x10
EXHEADER_RODATA_OFFSET = 0x20
EXHEADER_DATA_OFFSET = 0x30
EXHEADER_STACK_SIZE_OFFSET = 0x1C
EXHEADER_BSS_SIZE_OFFSET = 0x3C

EXEFS_HEADER_BYTES = 0x200
EXEFS_MAX_ENTRIES = 10
EXEFS_ENTRY_BYTES = 16

BLZ_FOOTER_BYTES = 8
# Tope de seguridad para descompresión BLZ. Efecto práctico: evita que una ROM
# dañada o manipulada declare un tamaño falso y agote la RAM del PC o Android.
BLZ_MAX_DECOMPRESSED_BYTES = 128 * 1024 * 1024


class ExtractorError(Exception):
    """Error base al leer o validar una imagen de 3DS."""


class EncryptedRomError(ExtractorError):
    """La imagen está cifrada y no se proporcionaron claves de descifrado.

    Decisión de proyecto: se separa de ExtractorError para distinguir "faltan
    claves" de "archivo dañado". Efecto práctico: la futura app de Android o CLI
    podrá pedir claves al usuario en vez de mostrar un error genérico de lectura.
    """


@dataclass(frozen=True)
class CodeSection:
    address: int
    max_pages: int
    size: int


@dataclass(frozen=True)
class MemoryLayout:
    """Mapa de memoria real del juego (.text, .rodata, .data, stack y bss).

    Decisión de proyecto: extraerlo desde el primer paso junto a los bytes de
    '.code'. Efecto práctico: capstone necesita estas direcciones base para
    resolver saltos, y unicorn las necesita para reconstruir el espacio de
    memoria exacto al verificar funciones en el bucle CEGIS.
    """

    text: CodeSection
    rodata: CodeSection
    data: CodeSection
    stack_size: int
    bss_size: int


@dataclass(frozen=True)
class ExeFSEntry:
    name: str
    offset: int
    size: int


@dataclass(frozen=True)
class ExtractedGame:
    title_id: int
    product_code: str
    layout: MemoryLayout
    code_was_compressed: bool
    exefs_files: dict[str, bytes]

    @property
    def code(self) -> bytes:
        return self.exefs_files[".code"]


def _read_exact(stream, offset: int, size: int, label: str) -> bytes:
    stream.seek(offset)
    data = stream.read(size)
    if len(data) != size:
        raise ExtractorError(
            f"Archivo truncado al leer {label} "
            f"(se esperaban {size} bytes en 0x{offset:X}, se leyeron {len(data)})."
        )
    return data


def _read_code_section(exheader: bytes, offset: int) -> CodeSection:
    address, max_pages, size = struct.unpack_from("<III", exheader, offset)
    return CodeSection(address=address, max_pages=max_pages, size=size)


def _parse_memory_layout(exheader: bytes) -> tuple[MemoryLayout, bool]:
    if len(exheader) < EXHEADER_MIN_BYTES:
        raise ExtractorError("El ExHeader es demasiado pequeño para describir las secciones.")
    flags = exheader[EXHEADER_FLAGS_OFFSET]
    code_compressed = bool(flags & EXHEADER_FLAG_CODE_COMPRESSED)
    layout = MemoryLayout(
        text=_read_code_section(exheader, EXHEADER_TEXT_OFFSET),
        rodata=_read_code_section(exheader, EXHEADER_RODATA_OFFSET),
        data=_read_code_section(exheader, EXHEADER_DATA_OFFSET),
        stack_size=struct.unpack_from("<I", exheader, EXHEADER_STACK_SIZE_OFFSET)[0],
        bss_size=struct.unpack_from("<I", exheader, EXHEADER_BSS_SIZE_OFFSET)[0],
    )
    return layout, code_compressed


def _is_valid_plaintext_exefs_header(exefs_header: bytes, exefs_total_bytes: int) -> bool:
    """Detecta si una cabecera ExeFS es legible aunque la bandera NoCrypto no esté activa.

    Decisión de proyecto (detectada con Fire Emblem Echoes): varias herramientas
    antiguas descifran el contenido real pero dejan flags[7] sin cambiar a 0x04.
    Efecto práctico: exigimos '.code' exacto, nombres ASCII válidos y huecos en
    cero para aceptar esas ROMs reales sin confundir ruido AES con texto plano
    ni intentar romper cifrado (Regla 4).
    """
    if len(exefs_header) < EXEFS_HEADER_BYTES:
        return False

    found_code = False
    for index in range(EXEFS_MAX_ENTRIES):
        start = index * EXEFS_ENTRY_BYTES
        raw_name, offset, size = struct.unpack_from("<8sII", exefs_header, start)
        if raw_name == b"\x00" * 8:
            if offset != 0 or size != 0:
                return False
            continue

        null_pos = raw_name.find(b"\x00")
        name_bytes = raw_name if null_pos == -1 else raw_name[:null_pos]
        padding = b"" if null_pos == -1 else raw_name[null_pos:]
        if not name_bytes or any(byte != 0 for byte in padding):
            return False
        if any(byte < 0x20 or byte > 0x7E for byte in name_bytes):
            return False
        if size == 0 or EXEFS_HEADER_BYTES + offset + size > exefs_total_bytes:
            return False
        if name_bytes == b".code":
            found_code = True

    return found_code


def _parse_exefs_entries(exefs_header: bytes) -> list[ExeFSEntry]:
    entries: list[ExeFSEntry] = []
    for index in range(EXEFS_MAX_ENTRIES):
        start = index * EXEFS_ENTRY_BYTES
        raw_name, offset, size = struct.unpack_from("<8sII", exefs_header, start)
        name = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        if not name:
            continue
        entries.append(ExeFSEntry(name=name, offset=offset, size=size))
    return entries


def decompress_blz(compressed: bytes, max_output_bytes: int = BLZ_MAX_DECOMPRESSED_BYTES) -> bytes:
    """Descomprime un bloque BLZ (Backward LZ77) usado por .code en 3DS.

    Decisión de proyecto: la descompresión ocurre dentro del extractor y de
    atrás hacia adelante (como exige el formato oficial de Nintendo). Efecto
    práctico: los juegos comerciales suelen comprimir '.code'; sin este paso,
    capstone recibiría bytes comprimidos en vez de instrucciones ARMv6 reales.
    """
    if len(compressed) < BLZ_FOOTER_BYTES:
        raise ExtractorError("Bloque BLZ demasiado pequeño: falta el pie de 8 bytes.")

    comp_info, extra_size = struct.unpack_from("<II", compressed, len(compressed) - BLZ_FOOTER_BYTES)
    footer_and_pad_size = comp_info >> 24
    compressed_region_size = comp_info & 0x00FFFFFF

    if footer_and_pad_size < BLZ_FOOTER_BYTES:
        raise ExtractorError("Bloque BLZ dañado: tamaño de pie inválido.")
    if compressed_region_size == 0 or compressed_region_size > len(compressed):
        raise ExtractorError("Bloque BLZ dañado: el tamaño comprimido excede el archivo.")
    if footer_and_pad_size > compressed_region_size:
        raise ExtractorError("Bloque BLZ dañado: el pie supera la región comprimida.")

    decompressed_size = len(compressed) + extra_size
    if decompressed_size > max_output_bytes:
        raise ExtractorError(
            f"Bloque BLZ excede el límite seguro de memoria ({decompressed_size} > {max_output_bytes} bytes)."
        )

    prefix_end = len(compressed) - compressed_region_size
    in_pos = len(compressed) - footer_and_pad_size
    out_pos = decompressed_size
    output = bytearray(decompressed_size)
    # La parte inicial no está comprimida y se copia tal cual al principio de la salida.
    output[:prefix_end] = compressed[:prefix_end]

    while in_pos > prefix_end:
        in_pos -= 1
        flags = compressed[in_pos]
        for _ in range(8):
            if in_pos <= prefix_end:
                break
            if flags & 0x80:
                if in_pos - 2 < prefix_end:
                    raise ExtractorError("Bloque BLZ dañado: referencia truncada.")
                in_pos -= 2
                high_byte = compressed[in_pos + 1]
                low_byte = compressed[in_pos]
                match_length = (high_byte >> 4) + 3
                displacement = (((high_byte & 0x0F) << 8) | low_byte) + 3
                if out_pos - match_length < prefix_end or out_pos + displacement - 1 >= decompressed_size:
                    raise ExtractorError("Bloque BLZ dañado: referencia fuera de rango.")
                # Se copia byte a byte porque en BLZ el origen y el destino pueden solaparse.
                for _ in range(match_length):
                    out_pos -= 1
                    output[out_pos] = output[out_pos + displacement]
            else:
                if in_pos - 1 < prefix_end or out_pos - 1 < prefix_end:
                    raise ExtractorError("Bloque BLZ dañado: literal fuera de rango.")
                in_pos -= 1
                out_pos -= 1
                output[out_pos] = compressed[in_pos]
            flags = (flags << 1) & 0xFF

    if out_pos != prefix_end:
        raise ExtractorError(
            f"Bloque BLZ dañado: desfase al finalizar ({out_pos} != {prefix_end})."
        )
    return bytes(output)


def _raise_encrypted_error(keys_path: str | Path | None) -> None:
    if keys_path is None:
        raise EncryptedRomError(
            "Esta ROM está cifrada y no se proporcionaron claves de descifrado. "
            "Usa una copia ya descifrada o indica la ruta de tus claves locales."
        )
    raise EncryptedRomError(
        "El descifrado con archivo de claves aún no está implementado; "
        "usa por ahora una copia ya descifrada."
    )


def extract_3ds(rom_path: str | Path, keys_path: str | Path | None = None) -> ExtractedGame:
    """Extrae ExeFS y metadatos de la partición principal (juego) de un .3ds descifrado.

    Decisión de proyecto: keys_path ya forma parte de la firma aunque todavía no
    se descifre con claves. Efecto práctico: cuando añadamos soporte para claves
    locales del usuario (Regla 4), quienes llamen a esta función no tendrán que
    cambiar sus llamadas.
    """
    path = Path(rom_path)
    if not path.is_file():
        raise ExtractorError(f"No se encontró el archivo: {path}")

    file_size = path.stat().st_size
    with path.open("rb") as rom_file:
        ncsd_magic = _read_exact(rom_file, NCSD_MAGIC_OFFSET, 4, "firma NCSD")
        if ncsd_magic != NCSD_MAGIC:
            raise ExtractorError(f"El archivo no es una imagen .3ds (NCSD) válida: {path}")

        partition_offset_units, partition_size_units = struct.unpack(
            "<II", _read_exact(rom_file, NCSD_PARTITION_TABLE_OFFSET, 8, "tabla de particiones NCSD")
        )
        if partition_size_units == 0:
            raise ExtractorError("La imagen .3ds no contiene una partición principal de juego.")

        ncch_offset = partition_offset_units * MEDIA_UNIT_BYTES
        partition_end = ncch_offset + partition_size_units * MEDIA_UNIT_BYTES
        if partition_end > file_size:
            raise ExtractorError(
                f"Archivo truncado: la partición principal declara {partition_end} bytes, "
                f"pero el archivo solo tiene {file_size}."
            )

        ncch_header = _read_exact(rom_file, ncch_offset, NCCH_HEADER_BYTES, "cabecera NCCH")
        if ncch_header[NCCH_MAGIC_OFFSET : NCCH_MAGIC_OFFSET + 4] != NCCH_MAGIC:
            raise ExtractorError("La partición principal no contiene una cabecera NCCH válida.")

        ncch_flags = ncch_header[NCCH_FLAGS_OFFSET : NCCH_FLAGS_OFFSET + 8]
        flag_marks_decrypted = bool(ncch_flags[7] & NCCH_FLAG_NO_CRYPTO)

        title_id = struct.unpack_from("<Q", ncch_header, NCCH_TITLE_ID_OFFSET)[0]
        raw_product_code = ncch_header[NCCH_PRODUCT_CODE_OFFSET : NCCH_PRODUCT_CODE_OFFSET + 16]
        product_code = raw_product_code.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        exheader_size = struct.unpack_from("<I", ncch_header, NCCH_EXHEADER_SIZE_OFFSET)[0]
        exefs_offset_units = struct.unpack_from("<I", ncch_header, NCCH_EXEFS_OFFSET_OFFSET)[0]
        exefs_size_units = struct.unpack_from("<I", ncch_header, NCCH_EXEFS_SIZE_OFFSET)[0]

        if exheader_size < EXHEADER_MIN_BYTES:
            raise ExtractorError("La partición NCCH no tiene un ExHeader válido.")
        if exefs_size_units == 0:
            raise ExtractorError("La partición NCCH no contiene una sección ExeFS.")

        exefs_start = ncch_offset + exefs_offset_units * MEDIA_UNIT_BYTES
        exefs_total_bytes = exefs_size_units * MEDIA_UNIT_BYTES
        if exefs_start + exefs_total_bytes > file_size:
            raise ExtractorError(
                f"Archivo truncado: ExeFS declara llegar hasta {exefs_start + exefs_total_bytes} bytes, "
                f"pero el archivo solo tiene {file_size}."
            )

        exefs_header = _read_exact(rom_file, exefs_start, EXEFS_HEADER_BYTES, "cabecera ExeFS")
        # Decisión de orden: validamos si ExeFS es legible ANTES de interpretar
        # ExHeader. Efecto práctico: si una ROM sigue cifrada con bandera antigua,
        # rechazamos de inmediato con EncryptedRomError en vez de leer direcciones
        # de memoria basura desde un ExHeader cifrado (Regla 4).
        if not flag_marks_decrypted and not _is_valid_plaintext_exefs_header(exefs_header, exefs_total_bytes):
            _raise_encrypted_error(keys_path)

        exheader = _read_exact(rom_file, ncch_offset + NCCH_HEADER_BYTES, exheader_size, "ExHeader")
        layout, code_compressed = _parse_memory_layout(exheader)
        entries = _parse_exefs_entries(exefs_header)

        exefs_files: dict[str, bytes] = {}
        for entry in entries:
            if EXEFS_HEADER_BYTES + entry.offset + entry.size > exefs_total_bytes:
                raise ExtractorError(f"La entrada ExeFS '{entry.name}' excede el tamaño declarado de ExeFS.")
            data = _read_exact(
                rom_file,
                exefs_start + EXEFS_HEADER_BYTES + entry.offset,
                entry.size,
                f"entrada ExeFS '{entry.name}'",
            )
            exefs_files[entry.name] = data

    if ".code" not in exefs_files:
        raise ExtractorError("La sección ExeFS no contiene el archivo ejecutable '.code'.")

    if code_compressed:
        exefs_files[".code"] = decompress_blz(exefs_files[".code"])

    return ExtractedGame(
        title_id=title_id,
        product_code=product_code,
        layout=layout,
        code_was_compressed=code_compressed,
        exefs_files=exefs_files,
    )
