"""Pruebas de comportamiento real para caronte.recompiler verificadas contra Unicorn.

Decisión de proyecto (Regla 5): cada caso recompila varias funciones ARMv6
enlazadas entre sí, genera una unidad C real con emit_single_c_unit y comprueba
que registros, pila, banderas y RAM coincidan bit a bit con Unicorn.
"""

import subprocess

from caronte.extractor import CodeSection, MemoryLayout
from caronte.recompiler import (
    RecompilerError,
    emit_single_c_unit,
    emit_split_c_units,
    recompile_text,
)
from caronte.verifier import (
    CPSR_NZCV_MASK,
    CpuState,
    Snapshot,
    _find_c_compiler,
    _run_compiled_candidate,
    run_unicorn_reference,
    verify_candidate,
)

import pytest


def _layout(address: int, size: int) -> MemoryLayout:
    return MemoryLayout(
        text=CodeSection(address=address, max_pages=1, size=size),
        rodata=CodeSection(address=address + 0x1000, max_pages=0, size=0),
        data=CodeSection(address=address + 0x2000, max_pages=0, size=0),
        stack_size=0x1000,
        bss_size=0,
    )


def _snapshot(code: bytes, *, regs: dict[int, int] | None = None, start: int = 0x00100000) -> Snapshot:
    mem = bytearray(0x1000)
    mem[: len(code)] = code
    reg_list = [0] * 16
    if regs:
        for idx, val in regs.items():
            reg_list[idx] = val
    return Snapshot(
        mode="arm",
        start_address=start,
        initial_cpu=CpuState(regs=tuple(reg_list)),
        mem_base=0x00100000,
        initial_mem=bytes(mem),
    )


def test_recompiles_and_verifies_multi_function_bl_calls() -> None:
    # A (0x100000): push {r4, lr}; mov r4, r1; bl B; add r0, r0, r4; pop {r4, pc}
    # B (0x100014): push {lr}; bl C; add r0, r0, #1; pop {pc}
    # C (0x100024): add r0, r0, #10; bx lr
    code = bytes.fromhex(
        "10 40 2D E9  "  # 0x100000: push {r4, lr}
        "01 40 A0 E1  "  # 0x100004: mov  r4, r1
        "01 00 00 EB  "  # 0x100008: bl   0x100014 (B)
        "04 00 80 E0  "  # 0x10000C: add  r0, r0, r4
        "10 80 BD E8  "  # 0x100010: pop  {r4, pc}
        "00 40 2D E9  "  # 0x100014: push {lr}
        "01 00 00 EB  "  # 0x100018: bl   0x100024 (C)
        "01 00 80 E2  "  # 0x10001C: add  r0, r0, #1
        "00 80 BD E8  "  # 0x100020: pop  {pc}
        "0A 00 80 E2  "  # 0x100024: add  r0, r0, #10
        "1E FF 2F E1"    # 0x100028: bx   lr
    )
    result = recompile_text(code, _layout(0x00100000, len(code)))

    assert result.arm_functions == {0x00100000, 0x00100014, 0x00100024}
    assert result.fully_lifted_count == 3
    assert result.partial_count == 0

    c_unit = emit_single_c_unit(result, 0x00100000)
    snap = _snapshot(code, regs={0: 5, 1: 7, 4: 0xDEAD1234, 13: 0x00100800})
    ver = verify_candidate(snap, c_unit, check_flags=True)
    assert ver.passed is True, ver.format_feedback()


def test_recompiles_tail_call_b_to_known_function() -> None:
    # A (0x100000): add r0, r0, #2; b B (tail call, preserva lr)
    # B (0x100008): add r0, r0, #3; bx lr
    code = bytes.fromhex(
        "02 00 80 E2  "  # 0x100000: add r0, r0, #2
        "00 00 00 EA  "  # 0x100004: b   0x100008 (B)
        "03 00 80 E2  "  # 0x100008: add r0, r0, #3
        "1E FF 2F E1"    # 0x10000C: bx  lr
    )
    result = recompile_text(
        code,
        _layout(0x00100000, len(code)),
        entry_points=[(0x00100000, "arm"), (0x00100008, "arm")],
    )

    assert result.arm_functions == {0x00100000, 0x00100008}
    assert result.fully_lifted_count == 2
    c_unit = emit_single_c_unit(result, 0x00100000)
    assert "fn_00100008(" in c_unit

    ver = verify_candidate(_snapshot(code, regs={0: 10}), c_unit, check_flags=True)
    assert ver.passed is True, ver.format_feedback()


def test_follows_branches_beyond_128_bytes_without_artificial_cut() -> None:
    # Función de ~176 bytes: cmp r0, #1; beq -> salto de 160 bytes sobre NOPs.
    nop = bytes.fromhex("00 F0 20 E3")
    # 0x100000: cmp r0, #1
    # 0x100004: beq +0x94 (PC=0x10000C -> target=0x1000A0, 37 nops desde 0x10000C)
    # 0x100008: b   +0x98 (PC=0x100010 -> target=0x1000A8)
    # 0x10000C..0x10009F: 37 NOPs (148 bytes)
    # 0x1000A0: mov r0, #42 ; bx lr
    # 0x1000A8: mov r0, #99 ; bx lr
    code = (
        bytes.fromhex(
            "01 00 50 E3  "  # 0x100000: cmp r0, #1
            "25 00 00 0A  "  # 0x100004: beq 0x1000A0 (imm24 = 0x25 -> +0x94)
            "26 00 00 EA"    # 0x100008: b   0x1000A8 (imm24 = 0x26 -> +0x98)
        )
        + nop * 37
        + bytes.fromhex(
            "2A 00 A0 E3  "  # 0x1000A0: mov r0, #42
            "1E FF 2F E1  "  # 0x1000A4: bx  lr
            "63 00 A0 E3  "  # 0x1000A8: mov r0, #99
            "1E FF 2F E1"    # 0x1000AC: bx  lr
        )
    )
    assert len(code) > 128

    result = recompile_text(code, _layout(0x00100000, len(code)))
    assert result.fully_lifted_count == 1
    c_unit = emit_single_c_unit(result, 0x00100000)

    assert verify_candidate(_snapshot(code, regs={0: 1}), c_unit, check_flags=True).passed is True
    assert verify_candidate(_snapshot(code, regs={0: 0}), c_unit, check_flags=True).passed is True


def test_marks_unresolved_external_bl_and_indirect_blx_honestly() -> None:
    # 0x100000: bl #0x100080 (fuera de .text -> no existe en known_functions)
    # 0x100004: blx r3
    # 0x100008: bx  lr
    code = bytes.fromhex(
        "1E 00 00 EB  "  # bl  0x100080
        "33 FF 2F E1  "  # blx r3
        "1E FF 2F E1"    # bx  lr
    )
    result = recompile_text(code, _layout(0x00100000, len(code)))
    fn_res = result.lifted_functions[0x00100000]

    assert fn_res.fully_lifted is False
    assert result.fully_lifted_count == 0
    assert result.partial_count == 1
    assert [(u.address, u.mnemonic) for u in fn_res.unsupported] == [
        (0x00100000, "bl"),
        (0x00100004, "blx"),
    ]

    with pytest.raises(RecompilerError, match="no está"):
        emit_single_c_unit(result, 0x00999999)


def test_emit_split_c_units_compiles_and_matches_unicorn(tmp_path) -> None:
    # Tres funciones ARM enlazadas (A -> B -> C) emitidas en archivos separados.
    code = bytes.fromhex(
        "10 40 2D E9  "  # 0x100000: push {r4, lr}
        "01 40 A0 E1  "  # 0x100004: mov  r4, r1
        "01 00 00 EB  "  # 0x100008: bl   0x100014 (B)
        "04 00 80 E0  "  # 0x10000C: add  r0, r0, r4
        "10 80 BD E8  "  # 0x100010: pop  {r4, pc}
        "00 40 2D E9  "  # 0x100014: push {lr}
        "01 00 00 EB  "  # 0x100018: bl   0x100024 (C)
        "01 00 80 E2  "  # 0x10001C: add  r0, r0, #1
        "00 80 BD E8  "  # 0x100020: pop  {pc}
        "0A 00 80 E2  "  # 0x100024: add  r0, r0, #10
        "1E FF 2F E1"    # 0x100028: bx   lr
    )
    result = recompile_text(code, _layout(0x00100000, len(code)))
    units = emit_split_c_units(result, 0x00100000, functions_per_file=1)

    assert sorted(units) == [
        "caronte_gen.h",
        "entry.c",
        "functions_000.c",
        "functions_001.c",
        "functions_002.c",
    ]
    for name, content in units.items():
        (tmp_path / name).write_text(content, encoding="utf-8")

    compiler = _find_c_compiler()
    obj_files = []
    for name in sorted(units):
        if not name.endswith(".c"):
            continue
        obj_path = tmp_path / f"{name}.o"
        proc = subprocess.run(
            [compiler, "-c", "-fPIC", "-O1", "-std=c11", "-ffp-contract=off", "-o", str(obj_path), str(tmp_path / name)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        obj_files.append(str(obj_path))

    so_path = tmp_path / "split.so"
    link = subprocess.run(
        [compiler, "-shared", "-o", str(so_path), *obj_files, "-lm"],
        capture_output=True,
        text=True,
    )
    assert link.returncode == 0, link.stderr or link.stdout

    snap = _snapshot(code, regs={0: 5, 1: 7, 4: 0xDEAD1234, 13: 0x00100800})
    expected_cpu, expected_mem = run_unicorn_reference(snap)
    actual_cpu, actual_mem = _run_compiled_candidate(so_path, snap)

    assert actual_cpu.regs[:15] == expected_cpu.regs[:15]
    assert actual_cpu.s == expected_cpu.s
    assert (actual_cpu.cpsr & CPSR_NZCV_MASK) == (expected_cpu.cpsr & CPSR_NZCV_MASK)
    assert actual_mem == expected_mem


def test_emit_split_c_units_rejects_invalid_chunk_size_or_entry() -> None:
    code = bytes.fromhex("1E FF 2F E1")  # bx lr
    result = recompile_text(code, _layout(0x00100000, len(code)))

    with pytest.raises(RecompilerError, match="functions_per_file"):
        emit_split_c_units(result, 0x00100000, functions_per_file=0)
    with pytest.raises(RecompilerError, match="no está"):
        emit_split_c_units(result, 0x00999999, functions_per_file=1)


def test_recompiles_arm_to_thumb_interworking_blx() -> None:
    import struct

    # 0x100000 (ARM):   stmdb sp!, {lr}; blx 0x100010; adds r0, r0, #3; ldm sp!, {pc}
    # 0x100010 (Thumb): adds r0, #7; lsls r0, r0, #1; bx lr
    arm_code = struct.pack("<IIII", 0xE92D4000, 0xFA000001, 0xE2900003, 0xE8BD8000)
    thumb_code = struct.pack("<HHH", 0x3007, 0x0040, 0x4770)
    code = arm_code + thumb_code

    result = recompile_text(
        code,
        _layout(0x00100000, len(code)),
        entry_points=[(0x00100000, "arm"), (0x00100010, "thumb")],
    )
    assert result.arm_functions == {0x00100000}
    assert result.thumb_functions == {0x00100010}
    assert result.fully_lifted_count == 2, [
        (hex(a), r.unsupported) for a, r in result.lifted_functions.items() if not r.fully_lifted
    ]

    c_unit = emit_single_c_unit(result, 0x00100000)
    snap = _snapshot(code, regs={0: 5, 13: 0x00100800})
    ver = verify_candidate(snap, c_unit, check_flags=True)
    assert ver.passed is True, ver.format_feedback()
