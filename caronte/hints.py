"""Pistas de saltos indirectos capturadas en vivo para enriquecer el CFG y el recompilador.

Decisión de proyecto: el descubrimiento estático de tablas de punteros encuentra
gran parte del juego, pero llamadas virtuales o callbacks (blx rX) suelen escapar
al análisis estático. Este módulo guarda únicamente direcciones, modos y nombres
de registro (cero datos con copyright) en un JSON reutilizable luego por el kit
de juego, y las fusiona con los puntos de entrada de discovery.py sin modificar
cfg.py ni recompiler.py.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Iterable, Mapping

from caronte.disasm import CpuMode

_VALID_MODES: frozenset[str] = frozenset({"arm", "thumb"})
_REG_NAMES: tuple[str, ...] = tuple(f"r{i}" for i in range(13)) + ("sp", "lr", "pc")
_HINTS_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class IndirectTargetHint:
    """Destino real observado en tiempo de ejecución para un salto indirecto."""

    site_address: int
    target_address: int
    mode: CpuMode
    register: str

    def __post_init__(self) -> None:
        if not isinstance(self.site_address, int) or self.site_address < 0:
            raise ValueError(f"site_address inválido: {self.site_address!r}")
        if not isinstance(self.target_address, int) or self.target_address < 0:
            raise ValueError(f"target_address inválido: {self.target_address!r}")
        if self.mode not in _VALID_MODES:
            raise ValueError(f"Modo inválido: {self.mode!r}")
        alignment = 4 if self.mode == "arm" else 2
        if self.target_address % alignment != 0:
            raise ValueError(
                f"target_address 0x{self.target_address:08X} no está alineado a {alignment} bytes ({self.mode})"
            )
        if self.register not in _REG_NAMES:
            raise ValueError(f"Registro inválido: {self.register!r}")


def _parse_hex_addr(raw: object, field_name: str) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        try:
            return int(text, 16) if text.lower().startswith("0x") else int(text, 10)
        except ValueError as exc:
            raise ValueError(f"Dirección ilegible en '{field_name}': {raw!r}") from exc
    raise ValueError(f"Tipo inválido en '{field_name}': {raw!r}")


def save_hints(hints: Iterable[IndirectTargetHint], path: str | Path) -> Path:
    """Serializa pistas de saltos indirectos a JSON legible en hexadecimal."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": _HINTS_SCHEMA_VERSION,
        "indirect_targets": [
            {
                "site": f"0x{h.site_address:08X}",
                "target": f"0x{h.target_address:08X}",
                "mode": h.mode,
                "register": h.register,
            }
            for h in hints
        ],
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out_path


def load_hints(path: str | Path) -> list[IndirectTargetHint]:
    """Carga y valida pistas de saltos indirectos desde un archivo JSON."""
    in_path = Path(path)
    try:
        data = json.loads(in_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON de pistas inválido en {in_path}: {exc}") from exc

    if not isinstance(data, dict) or data.get("schema_version") != _HINTS_SCHEMA_VERSION:
        raise ValueError(f"Versión o formato de pistas no soportado en {in_path}")
    items = data.get("indirect_targets")
    if not isinstance(items, list):
        raise ValueError("El campo 'indirect_targets' debe ser una lista")

    hints: list[IndirectTargetHint] = []
    for entry in items:
        if not isinstance(entry, dict):
            raise ValueError(f"Entrada de pista inválida: {entry!r}")
        hints.append(
            IndirectTargetHint(
                site_address=_parse_hex_addr(entry.get("site"), "site"),
                target_address=_parse_hex_addr(entry.get("target"), "target"),
                mode=entry.get("mode"),  # type: ignore[arg-type]
                register=entry.get("register"),  # type: ignore[arg-type]
            )
        )
    return hints


def merge_entry_points(
    static_entries: Iterable[tuple[int, CpuMode]],
    hints: Iterable[IndirectTargetHint],
) -> list[tuple[int, CpuMode]]:
    """Fusiona entradas estáticas con destinos descubiertos en vivo sin duplicados."""
    merged: list[tuple[int, CpuMode]] = []
    seen: set[tuple[int, CpuMode]] = set()
    for entry in static_entries:
        if entry not in seen:
            seen.add(entry)
            merged.append(entry)
    for hint in hints:
        pair = (hint.target_address, hint.mode)
        if pair not in seen:
            seen.add(pair)
            merged.append(pair)
    return merged


def capture_indirect_targets(
    client,
    sites: Mapping[int, int],
    *,
    max_hits: int = 32,
    timeout_per_stop_s: float = 10.0,
) -> list[IndirectTargetHint]:
    """Ejecuta bajo breakpoints los sitios blx rX dados y recoge destinos únicos.

    Decisión práctica: si un sitio repite exactamente el mismo par (sitio, destino),
    se retira su breakpoint para que la ejecución avance hacia otros sitios menos
    frecuentes. El bloque finally asegura limpiar todos los breakpoints colocados
    incluso si ocurre un timeout o error.
    """
    active_bps: set[int] = set()
    seen_pairs: set[tuple[int, int]] = set()
    captured: list[IndirectTargetHint] = []
    try:
        for site_addr in sites:
            client.set_breakpoint(site_addr, kind=4)
            active_bps.add(site_addr)

        for _ in range(max_hits * 2):
            if not active_bps or len(captured) >= max_hits:
                break
            try:
                client.continue_until_stop(timeout_s=timeout_per_stop_s)
            except Exception:
                break
            cpu = client.read_registers()
            pc = cpu.regs[15]
            if pc not in sites:
                continue
            reg_idx = sites[pc]
            raw_target = cpu.regs[reg_idx]
            mode: CpuMode = "thumb" if (raw_target & 1) else "arm"
            target_addr = raw_target & ~1
            pair = (pc, raw_target)
            if pair in seen_pairs:
                if pc in active_bps:
                    client.remove_breakpoint(pc, kind=4)
                    active_bps.discard(pc)
                continue
            seen_pairs.add(pair)
            captured.append(
                IndirectTargetHint(
                    site_address=pc,
                    target_address=target_addr,
                    mode=mode,
                    register=_REG_NAMES[reg_idx],
                )
            )
    finally:
        for bp_addr in list(active_bps):
            try:
                client.remove_breakpoint(bp_addr, kind=4)
            except Exception:
                pass
    return captured
