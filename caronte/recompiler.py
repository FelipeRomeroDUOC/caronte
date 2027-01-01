"""Orquestador multi-función que une CFG + lifter para recompilar grupos de funciones ARMv6.

Decisión de proyecto: mantener la lógica multi-función en un módulo separado
en lugar de inflar lifter.py (Regla 3). lifter.py sigue sabiendo traducir una
función limpia a la vez, mientras recompiler.py conoce el grafo completo
(build_cfg), resuelve llamadas directas 'bl' y 'tail calls' entre funciones
conocidas y emite una unidad C lista para compilar y verificar contra Unicorn.

Honestidad de cobertura: las llamadas a funciones Thumb ('blx <imm>'), los
saltos indirectos ('blx rX', 'bx rX') y las llamadas al sistema ('svc') quedan
registrados explícitamente en LiftResult.unsupported para el siguiente nivel
(Thumb lifter, CEGIS/MCP o capa HLE de Android).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from caronte.cfg import build_cfg
from caronte.disasm import CpuMode
from caronte.extractor import MemoryLayout
from caronte.lifter import C_RUNTIME_HELPERS, LiftResult, lift_function


class RecompilerError(Exception):
    """Error al empaquetar o localizar una función dentro del resultado recompilado."""


@dataclass(frozen=True)
class RecompileResult:
    arm_functions: set[int]
    thumb_functions: set[int]
    lifted_functions: dict[int, LiftResult]
    missing_mnemonic_counts: Counter[str]

    @property
    def fully_lifted_count(self) -> int:
        return sum(1 for res in self.lifted_functions.values() if res.fully_lifted)

    @property
    def partial_count(self) -> int:
        return len(self.lifted_functions) - self.fully_lifted_count


def recompile_text(
    code: bytes,
    layout: MemoryLayout,
    entry_points: Iterable[tuple[int, CpuMode]] | None = None,
) -> RecompileResult:
    """Construye el CFG y traduce todas las funciones ARM alcanzables sin cortes artificiales."""
    cfg = build_cfg(code, layout, entry_points=entry_points)
    text_start = layout.text.address
    text_end = text_start + layout.text.size

    arm_functions: set[int] = set()
    thumb_functions: set[int] = set()
    for func_addr in cfg.functions:
        entry = cfg.instructions.get(func_addr)
        if entry is None:
            continue
        _, mode = entry
        if mode == "arm":
            arm_functions.add(func_addr)
        else:
            thumb_functions.add(func_addr)

    lifted_functions: dict[int, LiftResult] = {}
    missing_mnemonic_counts: Counter[str] = Counter()

    for func_addr in sorted(arm_functions):
        # Límite real: hasta el final de '.text' (los retornos y tail calls cortan antes).
        max_size = text_end - func_addr
        res = lift_function(
            code,
            text_start,
            func_addr,
            max_size,
            mode="arm",
            func_name=f"fn_{func_addr:08X}",
            known_functions=arm_functions,
            include_helpers=False,
        )
        lifted_functions[func_addr] = res
        for unsup in res.unsupported:
            missing_mnemonic_counts[unsup.mnemonic] += 1

    return RecompileResult(
        arm_functions=arm_functions,
        thumb_functions=thumb_functions,
        lifted_functions=lifted_functions,
        missing_mnemonic_counts=missing_mnemonic_counts,
    )


def emit_single_c_unit(result: RecompileResult, entry_address: int) -> str:
    """Genera un único bloque C listo para verify_candidate() con todas las funciones ARM.

    Decisión de diseño: no repite CARONTE_C_PREAMBLE porque verifier.py lo
    antepone automáticamente al compilar (única fuente de verdad, Regla 3).
    Las declaraciones adelantadas permiten que las funciones se llamen entre sí
    sin importar en qué orden fueron emitidas.
    """
    if entry_address not in result.lifted_functions:
        raise RecompilerError(
            f"La función de entrada 0x{entry_address:08X} no está en las funciones ARM recompiladas."
        )

    addresses = sorted(result.lifted_functions)
    lines = [C_RUNTIME_HELPERS]
    for addr in addresses:
        lines.append(
            f"void fn_{addr:08X}(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size);"
        )
    lines.append("")
    for addr in addresses:
        lines.append(result.lifted_functions[addr].c_code)
    lines.extend([
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {",
        f"    fn_{entry_address:08X}(cpu, mem, mem_base, mem_size);",
        "}",
    ])
    return "\n".join(lines) + "\n"
