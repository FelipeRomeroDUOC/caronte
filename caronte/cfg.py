"""Recorrido de código alcanzable (CFG) para separar instrucciones reales de datos.

Decisión de proyecto: en lugar de hacer un barrido lineal sobre '.text' (que en
Fire Emblem Echoes confundió textos y constantes con cientos de supuestos svc),
recorremos el binario siguiendo el flujo real de ejecución desde los puntos de
entrada conocidos. Efecto práctico: descarta el relleno y los literal pools sin
necesitar heurísticas frágiles, y deja una lista limpia de llamadas indirectas
donde entrarán las reglas deterministas o el bucle CEGIS/MCP.

Límite asumido: el código que solo se alcanza mediante punteros a función o
tablas de saltos no aparecerá en el primer recorrido. Cuando se resuelvan esos
destinos, basta pasarlos en entry_points para ampliar el grafo.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from capstone.arm import (
    ARM_CC_AL,
    ARM_CC_INVALID,
    ARM_INS_B,
    ARM_INS_BL,
    ARM_INS_BLX,
    ARM_INS_BX,
    ARM_INS_BXJ,
    ARM_INS_LDM,
    ARM_INS_LDMDA,
    ARM_INS_LDMDB,
    ARM_INS_LDMIB,
    ARM_INS_MOV,
    ARM_INS_POP,
    ARM_INS_SVC,
    ARM_OP_IMM,
    ARM_OP_REG,
    ARM_REG_LR,
    ARM_REG_PC,
)

from caronte.disasm import (
    CpuMode,
    DisasmError,
    IndirectBranch,
    Instruction,
    SystemCall,
    create_disassembler,
    iter_instructions_from,
)
from caronte.extractor import MemoryLayout

_MULTI_LOAD_INSNS = frozenset(
    {ARM_INS_POP, ARM_INS_LDM, ARM_INS_LDMDA, ARM_INS_LDMDB, ARM_INS_LDMIB}
)


class CfgError(Exception):
    """Error al validar puntos de entrada o parámetros del recorrido CFG."""


@dataclass(frozen=True)
class CfgDirectCall:
    address: int
    target: int
    target_mode: CpuMode


@dataclass(frozen=True)
class ControlFlowGraph:
    instructions: dict[int, tuple[Instruction, CpuMode]]
    functions: set[int]
    direct_calls: list[CfgDirectCall]
    indirect_branches: list[IndirectBranch]
    system_calls: list[SystemCall]
    out_of_range_targets: set[int]


def _is_unconditional(cc: int) -> bool:
    return cc in (ARM_CC_AL, ARM_CC_INVALID)


def _other_mode(mode: CpuMode) -> CpuMode:
    return "thumb" if mode == "arm" else "arm"


def _writes_pc_from_register_list(insn) -> bool:
    return any(op.type == ARM_OP_REG and op.reg == ARM_REG_PC for op in insn.operands)


def build_cfg(
    code: bytes,
    layout: MemoryLayout,
    entry_points: Iterable[tuple[int, CpuMode]] | None = None,
) -> ControlFlowGraph:
    """Construye el grafo de instrucciones alcanzables dentro de la sección '.text'.

    Decisión de diseño: reutiliza create_disassembler(..., skipdata=False) desde
    disasm.py. Efecto práctico: toda la configuración de Capstone vive en un solo
    archivo (Regla 3), y cualquier camino que toque bytes inválidos se corta de
    inmediato en vez de seguir inventando instrucciones sobre basura.
    """
    text = layout.text
    text_start = text.address
    text_end = text_start + text.size
    if text.size == 0:
        raise CfgError("La sección '.text' del MemoryLayout está vacía.")
    if text.size > len(code):
        raise CfgError(
            f"La sección '.text' ({text.size} bytes) excede el tamaño de '.code' ({len(code)} bytes)."
        )

    entries = list(entry_points) if entry_points is not None else [(text_start, "arm")]
    if not entries:
        raise CfgError("Debe indicarse al menos un punto de entrada.")

    disassemblers: dict[CpuMode, object] = {}
    queue: deque[tuple[int, CpuMode]] = deque()
    queued_or_visited: set[tuple[int, CpuMode]] = set()
    instructions: dict[int, tuple[Instruction, CpuMode]] = {}
    functions: set[int] = set()
    direct_calls: list[CfgDirectCall] = []
    indirect_branches: list[IndirectBranch] = []
    system_calls: list[SystemCall] = []
    out_of_range_targets: set[int] = set()

    def enqueue(target: int, target_mode: CpuMode, *, is_function: bool = False) -> None:
        if not (text_start <= target < text_end):
            out_of_range_targets.add(target)
            return
        if is_function:
            functions.add(target)
        key = (target, target_mode)
        if key not in queued_or_visited:
            queued_or_visited.add(key)
            queue.append(key)

    for entry_address, entry_mode in entries:
        if entry_mode not in ("arm", "thumb"):
            raise CfgError(f"Modo de CPU no soportado en entry_point: '{entry_mode}'.")
        if not (text_start <= entry_address < text_end):
            raise CfgError(
                f"El punto de entrada 0x{entry_address:08X} está fuera de '.text' "
                f"(0x{text_start:08X}..0x{text_end:08X})."
            )
        if entry_mode not in disassemblers:
            try:
                disassemblers[entry_mode] = create_disassembler(entry_mode, skipdata=False)
            except DisasmError as exc:
                raise CfgError(str(exc)) from exc
        enqueue(entry_address, entry_mode, is_function=True)

    while queue:
        block_start, mode = queue.popleft()
        if mode not in disassemblers:
            disassemblers[mode] = create_disassembler(mode, skipdata=False)
        disassembler = disassemblers[mode]

        for insn in iter_instructions_from(disassembler, code, text_start, block_start, text_end):
            if insn.address in instructions:
                break

            instructions[insn.address] = (
                Instruction(
                    address=insn.address,
                    mnemonic=insn.mnemonic,
                    op_str=insn.op_str,
                    raw_bytes=bytes(insn.bytes),
                    is_data=False,
                ),
                mode,
            )

            unconditional = _is_unconditional(insn.cc)
            stop_fallthrough = False

            if insn.id == ARM_INS_SVC:
                if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                    system_calls.append(SystemCall(address=insn.address, number=insn.operands[0].imm))

            elif insn.id == ARM_INS_B:
                if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                    enqueue(insn.operands[0].imm, mode)
                if unconditional:
                    stop_fallthrough = True

            elif insn.id == ARM_INS_BL:
                if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                    target = insn.operands[0].imm
                    direct_calls.append(CfgDirectCall(address=insn.address, target=target, target_mode=mode))
                    enqueue(target, mode, is_function=True)

            elif insn.id == ARM_INS_BLX:
                if insn.operands and insn.operands[0].type == ARM_OP_IMM:
                    # En ARMv6, blx con dirección inmediata alterna entre ARM y Thumb.
                    target = insn.operands[0].imm
                    target_mode = _other_mode(mode)
                    direct_calls.append(
                        CfgDirectCall(address=insn.address, target=target, target_mode=target_mode)
                    )
                    enqueue(target, target_mode, is_function=True)
                elif insn.operands and insn.operands[0].type == ARM_OP_REG:
                    indirect_branches.append(
                        IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
                    )

            elif insn.id == ARM_INS_BX:
                if insn.operands and insn.operands[0].type == ARM_OP_REG:
                    # 'bx lr' es un retorno normal de función, no un salto ambiguo para CEGIS/MCP.
                    if insn.operands[0].reg != ARM_REG_LR:
                        indirect_branches.append(
                            IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
                        )
                if unconditional:
                    stop_fallthrough = True

            elif insn.id == ARM_INS_BXJ:
                indirect_branches.append(
                    IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
                )
                if unconditional:
                    stop_fallthrough = True

            elif insn.id in _MULTI_LOAD_INSNS and _writes_pc_from_register_list(insn):
                # 'pop {..., pc}' / 'ldm ..., {..., pc}' actúa como retorno de función en ARMv6.
                if unconditional:
                    stop_fallthrough = True

            elif (
                insn.id == ARM_INS_MOV
                and len(insn.operands) >= 2
                and insn.operands[0].type == ARM_OP_REG
                and insn.operands[0].reg == ARM_REG_PC
            ):
                if insn.operands[1].type == ARM_OP_REG and insn.operands[1].reg != ARM_REG_LR:
                    indirect_branches.append(
                        IndirectBranch(address=insn.address, mnemonic=insn.mnemonic, op_str=insn.op_str)
                    )
                if unconditional:
                    stop_fallthrough = True

            if stop_fallthrough:
                break

    return ControlFlowGraph(
        instructions=instructions,
        functions=functions,
        direct_calls=direct_calls,
        indirect_branches=indirect_branches,
        system_calls=system_calls,
        out_of_range_targets=out_of_range_targets,
    )
