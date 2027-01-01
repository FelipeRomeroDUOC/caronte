"""Descubrimiento genérico de posibles funciones mediante punteros en .rodata y .data.

Decisión de proyecto: en juegos de 3DS escritos en C/C++, el recorrido CFG desde
0x00100000 no ve funciones invocadas por vtables o callbacks (en Fire Emblem
Echoes solo cubrió el 3,94 % de '.text'). Este módulo busca tablas de punteros
a código usando únicamente reglas universales de ARMv6/Thumb, sin código
específico de ningún juego. Efecto práctico: amplía la cobertura de cualquier
juego manteniendo separados los hallazgos raros de un título (que irán en su
perfil/kit vía CEGIS + MCP).

También se mantiene desacoplado de extractor.py, disasm.py y cfg.py (Regla 3):
solo produce una lista de entry_points lista para pasársela a build_cfg().
"""

from __future__ import annotations

from dataclasses import dataclass
import struct

from caronte.disasm import CpuMode, create_disassembler
from caronte.extractor import MemoryLayout

# Tamaño de página estándar de la MMU de Nintendo 3DS. Dentro de '.code', cada
# sección (.text, .rodata, .data) inicia en el múltiplo de página siguiente.
PAGE_SIZE_BYTES = 0x1000
POINTER_SIZE_BYTES = 4
MAX_FIRST_INSN_BYTES = 4
THUMB_PLAUSIBILITY_BYTES = 16


class DiscoveryError(Exception):
    """Error al validar parámetros o límites de secciones durante el escaneo."""


@dataclass(frozen=True)
class PointerRun:
    section_name: str
    table_address: int
    count: int


@dataclass(frozen=True)
class DiscoveryResult:
    entry_points: list[tuple[int, CpuMode]]
    pointer_runs: list[PointerRun]
    rejected_candidates: int


def _decode_candidate_pointer(
    word: int, text_start: int, text_end: int
) -> tuple[int, CpuMode] | None:
    # Convención oficial ARMv6/Thumb: el bit menos significativo en 1 indica
    # modo Thumb (la dirección real es par); en 0 exige alineación de 4 bytes.
    if word & 1:
        target = word & ~1
        mode: CpuMode = "thumb"
    elif word % 4 == 0:
        target = word
        mode = "arm"
    else:
        return None

    if not (text_start <= target < text_end):
        return None
    return target, mode


def _starts_with_plausible_instruction(
    code: bytes,
    text_start: int,
    text_end: int,
    target: int,
    mode: CpuMode,
    disassemblers: dict[CpuMode, object],
    cache: dict[tuple[int, CpuMode], bool],
) -> bool:
    key = (target, mode)
    if key in cache:
        return cache[key]

    offset = target - text_start
    if mode == "thumb":
        end_offset = min(offset + THUMB_PLAUSIBILITY_BYTES, text_end - text_start)
        chunk = code[offset:end_offset]
        insns = list(disassemblers[mode].disasm(chunk, target))
        if not insns or not any(byte != 0 for byte in insns[0].bytes):
            cache[key] = False
            return False
        for insn in insns:
            # En ARMv6K (Nintendo 3DS) no existe Thumb-2: las únicas instrucciones
            # Thumb de 4 bytes válidas son bl y blx.
            if insn.size == 4 and insn.mnemonic not in ("bl", "blx"):
                cache[key] = False
                return False
            if insn.mnemonic == "bx" or insn.mnemonic == "b":
                break
            if insn.mnemonic == "pop" and "pc" in insn.op_str:
                break
        cache[key] = True
        return True

    end_offset = min(offset + MAX_FIRST_INSN_BYTES, text_end - text_start)
    chunk = code[offset:end_offset]

    insn = next(disassemblers[mode].disasm(chunk, target, count=1), None)
    # Descarta relleno de ceros (0x00000000 decodifica como 'andeq' en ARM y
    # 0x0000 como 'movs r0, r0' en Thumb, pero no representan código real).
    is_valid = insn is not None and any(byte != 0 for byte in insn.bytes)
    cache[key] = is_valid
    return is_valid


def discover_entry_points(
    code: bytes,
    layout: MemoryLayout,
    *,
    min_run_length: int = 2,
) -> DiscoveryResult:
    """Escanea '.rodata' y '.data' buscando rachas de punteros válidos hacia '.text'.

    Decisión de diseño: exigir por defecto al menos 2 punteros válidos seguidos
    (min_run_length=2). Efecto práctico: filtra casi todos los enteros sueltos
    que por azar coinciden con direcciones de '.text', mientras captura vtables,
    tablas de callbacks y arreglos de punteros generados por compiladores C/C++.
    """
    if min_run_length < 1:
        raise DiscoveryError(
            f"min_run_length debe ser al menos 1 (se recibió {min_run_length})."
        )

    text = layout.text
    text_start = text.address
    text_end = text_start + text.size
    if text.size == 0:
        raise DiscoveryError("La sección '.text' del MemoryLayout está vacía.")
    if text.size > len(code):
        raise DiscoveryError(
            f"La sección '.text' ({text.size} bytes) excede el tamaño de '.code' ({len(code)} bytes)."
        )

    rodata_offset = text.max_pages * PAGE_SIZE_BYTES
    data_offset = (text.max_pages + layout.rodata.max_pages) * PAGE_SIZE_BYTES
    sections = (
        (".rodata", layout.rodata, rodata_offset),
        (".data", layout.data, data_offset),
    )

    disassemblers: dict[CpuMode, object] = {
        "arm": create_disassembler("arm", skipdata=False),
        "thumb": create_disassembler("thumb", skipdata=False),
    }
    validity_cache: dict[tuple[int, CpuMode], bool] = {}

    found_entries: set[tuple[int, CpuMode]] = set()
    pointer_runs: list[PointerRun] = []
    rejected_candidates = 0

    for section_name, section, file_offset in sections:
        if section.size == 0:
            continue
        if file_offset + section.size > len(code):
            raise DiscoveryError(
                f"La sección '{section_name}' (offset 0x{file_offset:X}, {section.size} bytes) "
                f"excede el tamaño de '.code' ({len(code)} bytes)."
            )

        section_bytes = code[file_offset : file_offset + section.size]
        aligned_size = section.size - (section.size % POINTER_SIZE_BYTES)

        run_start_addr = 0
        run_entries: list[tuple[int, CpuMode]] = []

        def flush_run() -> None:
            if len(run_entries) >= min_run_length:
                pointer_runs.append(
                    PointerRun(
                        section_name=section_name,
                        table_address=run_start_addr,
                        count=len(run_entries),
                    )
                )
                found_entries.update(run_entries)
            run_entries.clear()

        for rel_offset in range(0, aligned_size, POINTER_SIZE_BYTES):
            word = struct.unpack_from("<I", section_bytes, rel_offset)[0]
            candidate = _decode_candidate_pointer(word, text_start, text_end)
            if candidate is None:
                flush_run()
                continue

            target, mode = candidate
            if not _starts_with_plausible_instruction(
                code, text_start, text_end, target, mode, disassemblers, validity_cache
            ):
                rejected_candidates += 1
                flush_run()
                continue

            if not run_entries:
                run_start_addr = section.address + rel_offset
            run_entries.append((target, mode))

        flush_run()

    return DiscoveryResult(
        entry_points=sorted(found_entries),
        pointer_runs=pointer_runs,
        rejected_candidates=rejected_candidates,
    )
