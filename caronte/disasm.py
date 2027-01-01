"""Desensamblado y diagnóstico de secciones ARMv6/Thumb usando Capstone.

Decisión de proyecto: este módulo recibe únicamente los bytes ya extraídos de
'.code' y el MemoryLayout, sin abrir archivos .3ds. Efecto práctico: cuando
Caronte soporte .cia, .3dsx o updates en extractor.py, este código seguirá
funcionando igual sin tocar una línea (Regla 3).

El objetivo de analizar '.text' antes de escribir el traductor a C es medir con
datos reales de un juego qué instrucciones son mayoritarias, qué llamadas al
sistema (svc) usa y dónde están los saltos indirectos que requerirán CEGIS/MCP.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Literal

from capstone import (
    CS_ARCH_ARM,
    CS_MODE_ARM,
    CS_MODE_LITTLE_ENDIAN,
    CS_MODE_THUMB,
    Cs,
)
from capstone.arm import (
    ARM_INS_BL,
    ARM_INS_BLX,
    ARM_INS_BX,
    ARM_INS_BXJ,
    ARM_INS_SVC,
    ARM_OP_IMM,
    ARM_OP_REG,
    ARM_REG_LR,
)

from caronte.extractor import MemoryLayout

CpuMode = Literal["arm", "thumb"]

_MODE_FLAGS: dict[str, int] = {
    "arm": CS_MODE_ARM | CS_MODE_LITTLE_ENDIAN,
    "thumb": CS_MODE_THUMB | CS_MODE_LITTLE_ENDIAN,
}


class DisasmError(Exception):
    """Error al validar el modo de CPU o los rangos de memoria a desensamblar."""


@dataclass(frozen=True)
class Instruction:
    address: int
    mnemonic: str
    op_str: str
    raw_bytes: bytes
    is_data: bool


@dataclass(frozen=True)
class DirectCall:
    address: int
    target: int


@dataclass(frozen=True)
class IndirectBranch:
    address: int
    mnemonic: str
    op_str: str


@dataclass(frozen=True)
class SystemCall:
    address: int
    number: int


@dataclass(frozen=True)
class TextAnalysis:
    mode: CpuMode
    instruction_count: int
    undecoded_bytes: int
    mnemonic_counts: Counter[str]
    direct_calls: list[DirectCall]
    indirect_branches: list[IndirectBranch]
    system_calls: list[SystemCall]
    return_count: int


def create_disassembler(mode: CpuMode, *, skipdata: bool = True) -> Cs:
    """Crea una instancia de Capstone configurada para ARMv6 o Thumb.

    Decisión de proyecto: centralizar aquí la creación de Capstone para que
    módulos como cfg.py reutilicen una única configuración (Regla 3). El efecto
    práctico de skipdata=False en el análisis de flujo (CFG) es que un camino
    se detiene al instante si cae en bytes que no son instrucciones válidas.
    """
    if mode not in _MODE_FLAGS:
        raise DisasmError(f"Modo de CPU no soportado: '{mode}'. Usa 'arm' o 'thumb'.")
    disassembler = Cs(CS_ARCH_ARM, _MODE_FLAGS[mode])
    # Decisión: habilitar detail para clasificar instrucciones usando metadatos
    # reales de Capstone en vez de analizar texto con expresiones regulares.
    # Efecto práctico: evita falsos positivos con instrucciones condicionales.
    disassembler.detail = True
    # Decisión: en barridos lineales se activa skipdata porque 3DS mezcla
    # constantes (literal pools) en '.text', evitando que el análisis se corte.
    disassembler.skipdata = skipdata
    return disassembler


def _create_disassembler(mode: CpuMode) -> Cs:
    return create_disassembler(mode, skipdata=True)


def iter_instructions_from(
    disassembler: Cs,
    code: bytes,
    base_address: int,
    start_address: int,
    end_address: int,
):
    """Itera instrucciones decodificables desde start_address hasta end_address.

    Decisión de rendimiento: entregar un flujo continuo de Capstone por bloque
    en vez de invocarlo instrucción por instrucción. Efecto práctico: acelera
    varias veces el recorrido CFG sobre juegos comerciales grandes como Echoes.
    """
    start_offset, end_offset = _validate_range(
        code, base_address, start_address, end_address - start_address
    )
    return disassembler.disasm(code[start_offset:end_offset], start_address)


def _validate_range(
    code: bytes,
    base_address: int,
    start_address: int,
    size: int,
) -> tuple[int, int]:
    if size < 0:
        raise DisasmError(f"El tamaño a desensamblar no puede ser negativo ({size}).")
    if start_address < base_address:
        raise DisasmError(
            f"La dirección inicial 0x{start_address:08X} es menor que la base 0x{base_address:08X}."
        )
    start_offset = start_address - base_address
    end_offset = start_offset + size
    if end_offset > len(code):
        raise DisasmError(
            f"El rango pedido (offset 0x{start_offset:X}..0x{end_offset:X}) "
            f"excede el tamaño disponible de '.code' ({len(code)} bytes)."
        )
    return start_offset, end_offset


def disassemble_range(
    code: bytes,
    base_address: int,
    start_address: int,
    size: int,
    mode: CpuMode = "arm",
) -> list[Instruction]:
    """Desensambla un tramo concreto de '.code' respetando su dirección real.

    Decisión de diseño: devolver objetos Instruction simples con bandera is_data
    en lugar de exponer objetos internos de Capstone. Efecto práctico: si algún
    día cambiamos de desensamblador, el resto de Caronte (traductor y MCP) no
    depende de la API de Capstone (Regla 3).
    """
    start_offset, end_offset = _validate_range(code, base_address, start_address, size)
    disassembler = _create_disassembler(mode)
    chunk = code[start_offset:end_offset]

    instructions: list[Instruction] = []
    for insn in disassembler.disasm(chunk, start_address):
        # En Capstone, los fragmentos saltados por skipdata tienen id == 0.
        instructions.append(
            Instruction(
                address=insn.address,
                mnemonic=insn.mnemonic,
                op_str=insn.op_str,
                raw_bytes=bytes(insn.bytes),
                is_data=(insn.id == 0),
            )
        )
    return instructions


def analyze_text_section(
    code: bytes,
    layout: MemoryLayout,
    mode: CpuMode = "arm",
) -> TextAnalysis:
    """Recorre '.text' para resumir instrucciones, llamadas, saltos indirectos y svc.

    Decisión de clasificación: 'bx lr' se cuenta aparte como retorno normal y NO
    como salto indirecto. Efecto práctico: no infla artificialmente la lista de
    puntos ambiguos que luego tendría que revisar el agente vía MCP.
    """
    text_section = layout.text
    if text_section.size == 0:
        raise DisasmError("La sección '.text' del MemoryLayout está vacía.")
    start_offset, end_offset = _validate_range(
        code, text_section.address, text_section.address, text_section.size
    )
    disassembler = _create_disassembler(mode)
    chunk = code[start_offset:end_offset]

    instruction_count = 0
    undecoded_bytes = 0
    mnemonic_counts: Counter[str] = Counter()
    direct_calls: list[DirectCall] = []
    indirect_branches: list[IndirectBranch] = []
    system_calls: list[SystemCall] = []
    return_count = 0

    for insn in disassembler.disasm(chunk, text_section.address):
        if insn.id == 0:
            undecoded_bytes += insn.size
            continue

        instruction_count += 1
        mnemonic_counts[insn.mnemonic] += 1

        if insn.id == ARM_INS_SVC:
            if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                system_calls.append(SystemCall(address=insn.address, number=insn.operands[0].imm))
        elif insn.id == ARM_INS_BL:
            if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                direct_calls.append(DirectCall(address=insn.address, target=insn.operands[0].imm))
        elif insn.id == ARM_INS_BLX:
            if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                direct_calls.append(DirectCall(address=insn.address, target=insn.operands[0].imm))
            elif insn.operands and insn.operands[0].type == ARM_OP_REG:
                indirect_branches.append(
                    IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
                )
        elif insn.id == ARM_INS_BX:
            if insn.operands and insn.operands[0].type == ARM_OP_REG:
                if insn.operands[0].reg == ARM_REG_LR:
                    return_count += 1
                else:
                    indirect_branches.append(
                        IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
                    )
        elif insn.id == ARM_INS_BXJ:
            indirect_branches.append(
                IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
            )

    return TextAnalysis(
        mode=mode,
        instruction_count=instruction_count,
        undecoded_bytes=undecoded_bytes,
        mnemonic_counts=mnemonic_counts,
        direct_calls=direct_calls,
        indirect_branches=indirect_branches,
        system_calls=system_calls,
        return_count=return_count,
    )
