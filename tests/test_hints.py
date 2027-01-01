"""Tests sintéticos para las pistas de saltos indirectos (caronte/hints.py)."""

from __future__ import annotations

import struct

import pytest

from caronte.extractor import CodeSection, MemoryLayout
from caronte.hints import (
    IndirectTargetHint,
    capture_indirect_targets,
    load_hints,
    merge_entry_points,
    save_hints,
)
from caronte.recompiler import recompile_text
from caronte.verifier import CpuState


class _FakeGdbClient:
    """Cliente GDB mínimo en memoria que reproduce paradas y registra breakpoints."""

    def __init__(self, stops: list[tuple[int, int, int]]) -> None:
        # Cada tupla es (pc, reg_idx, target_raw)
        self._stops = list(stops)
        self.active_bps: set[int] = set()
        self.removed_bps: list[int] = []

    def set_breakpoint(self, address: int, *, kind: int = 4) -> None:
        assert kind == 4
        self.active_bps.add(address)

    def remove_breakpoint(self, address: int, *, kind: int = 4) -> None:
        assert kind == 4
        self.active_bps.discard(address)
        self.removed_bps.append(address)

    def continue_until_stop(self, *, timeout_s: float = 10.0) -> str:
        if not self._stops:
            raise TimeoutError("no more stops")
        self._current = self._stops.pop(0)
        return "T05"

    def read_registers(self) -> CpuState:
        pc, reg_idx, target_raw = self._current
        regs = [0] * 16
        regs[15] = pc
        regs[reg_idx] = target_raw
        return CpuState(regs=tuple(regs), cpsr=0x10)


def test_saves_loads_and_deduplicates_hints_roundtrip(tmp_path) -> None:
    hints = [
        IndirectTargetHint(site_address=0x108630, target_address=0x2ECBF0, mode="arm", register="r3"),
        IndirectTargetHint(site_address=0x109F84, target_address=0x1A90D8, mode="arm", register="r1"),
        IndirectTargetHint(site_address=0x10A100, target_address=0x1B0002, mode="thumb", register="r2"),
    ]
    out_file = save_hints(hints, tmp_path / "hints.json")
    raw_text = out_file.read_text(encoding="utf-8")
    assert "0x002ECBF0" in raw_text

    loaded = load_hints(out_file)
    assert loaded == hints

    static_entries = [(0x00100000, "arm"), (0x001A90D8, "arm")]
    merged = merge_entry_points(static_entries, loaded)
    assert merged == [
        (0x00100000, "arm"),
        (0x001A90D8, "arm"),
        (0x002ECBF0, "arm"),
        (0x001B0002, "thumb"),
    ]


def test_rejects_invalid_or_misaligned_hints(tmp_path) -> None:
    with pytest.raises(ValueError, match="alineado"):
        IndirectTargetHint(site_address=0x100000, target_address=0x100002, mode="arm", register="r0")
    with pytest.raises(ValueError, match="Modo inválido"):
        IndirectTargetHint(site_address=0x100000, target_address=0x100004, mode="mips", register="r0")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="inválido"):
        IndirectTargetHint(site_address=-4, target_address=0x100004, mode="arm", register="r0")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{no es json", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON"):
        load_hints(bad_json)


def test_capture_indirect_targets_collects_unique_hits_and_cleans_breakpoints() -> None:
    fake = _FakeGdbClient(
        [
            (0x108630, 3, 0x002ECBF0),  # ARM nuevo
            (0x108630, 3, 0x002ECBF0),  # repetido -> debe retirar breakpoint de 0x108630
            (0x106B20, 1, 0x0011E28D),  # Thumb (bit 0 = 1)
        ]
    )
    sites = {0x108630: 3, 0x106B20: 1}
    hints = capture_indirect_targets(fake, sites, max_hits=10, timeout_per_stop_s=1.0)

    assert hints == [
        IndirectTargetHint(site_address=0x108630, target_address=0x002ECBF0, mode="arm", register="r3"),
        IndirectTargetHint(site_address=0x106B20, target_address=0x0011E28C, mode="thumb", register="r1"),
    ]
    # Incluso al terminar por timeout, no debe quedar ningún breakpoint activo.
    assert fake.active_bps == set()
    assert set(fake.removed_bps) == {0x108630, 0x106B20}


def test_merged_hints_unlock_new_functions_in_recompiler() -> None:
    code = bytearray(0x60)
    # 0x100000: blx r3 ; bx lr
    struct.pack_into("<II", code, 0x00, 0xE12FFF33, 0xE12FFF1E)
    # 0x100020: push {lr} ; bl 0x100040 ; pop {pc}
    struct.pack_into("<III", code, 0x20, 0xE92D4000, 0xEB000005, 0xE8BD8000)
    # 0x100040: mov r0, #7 ; bx lr
    struct.pack_into("<II", code, 0x40, 0xE3A00007, 0xE12FFF1E)

    layout = MemoryLayout(
        text=CodeSection(address=0x00100000, max_pages=1, size=len(code)),
        rodata=CodeSection(address=0x00101000, max_pages=0, size=0),
        data=CodeSection(address=0x00101000, max_pages=0, size=0),
        stack_size=0x1000,
        bss_size=0,
    )

    without_hints = recompile_text(bytes(code), layout, entry_points=[(0x00100000, "arm")])
    assert set(without_hints.arm_functions) == {0x00100000}

    hints = [IndirectTargetHint(site_address=0x00100000, target_address=0x00100020, mode="arm", register="r3")]
    merged_entries = merge_entry_points([(0x00100000, "arm")], hints)
    with_hints = recompile_text(bytes(code), layout, entry_points=merged_entries)
    assert set(with_hints.arm_functions) == {0x00100000, 0x00100020, 0x00100040}
    assert with_hints.lifted_functions[0x00100020].fully_lifted is True
    assert with_hints.lifted_functions[0x00100040].fully_lifted is True
