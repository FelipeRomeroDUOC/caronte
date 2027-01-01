"""Pruebas de comportamiento real para caronte.lifter verificadas contra Unicorn.

Decisión de proyecto (Regla 5): ningún test se limita a buscar texto en el C
generado; cada función traducida se compila de verdad y se compara bit a bit
contra la ejecución ARMv6 en Unicorn usando caronte.verifier.
"""

import struct

import pytest

from caronte.lifter import LifterError, lift_function
from caronte.verifier import CpuState, Snapshot, verify_candidate


def _make_snapshot(
    code: bytes,
    *,
    regs: dict[int, int] | None = None,
    cpsr: int = 0,
    extra_writes: dict[int, bytes] | None = None,
    mem_base: int = 0x00100000,
    mem_size: int = 0x1000,
) -> Snapshot:
    mem = bytearray(mem_size)
    mem[: len(code)] = code
    if extra_writes:
        for addr, payload in extra_writes.items():
            off = addr - mem_base
            mem[off : off + len(payload)] = payload
    reg_list = [0] * 16
    if regs:
        for idx, val in regs.items():
            reg_list[idx] = val
    return Snapshot(
        mode="arm",
        start_address=mem_base,
        initial_cpu=CpuState(regs=tuple(reg_list), cpsr=cpsr),
        mem_base=mem_base,
        initial_mem=bytes(mem),
    )


def test_lifts_arithmetic_flags_and_conditional_branch() -> None:
    # 0x100000: cmp r0, #10
    # 0x100004: beq #0x100010
    # 0x100008: sub r0, r0, #1
    # 0x10000C: b   #0x100014
    # 0x100010: orr r0, r0, #0x10
    # 0x100014: mvn r1, r0
    # 0x100018: bx  lr
    code = bytes.fromhex(
        "0A 00 50 E3  "  # cmp r0, #10
        "01 00 00 0A  "  # beq +8 -> 0x100010
        "01 00 40 E2  "  # sub r0, r0, #1
        "00 00 00 EA  "  # b   +8 -> 0x100014
        "10 00 80 E3  "  # orr r0, r0, #0x10
        "00 10 E0 E1  "  # mvn r1, r0
        "1E FF 2F E1"    # bx  lr
    )

    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True
    assert lifted.unsupported == []

    # Camino donde SÍ se cumple eq (r0 == 10)
    equal_res = verify_candidate(_make_snapshot(code, regs={0: 10}), lifted.c_code, check_flags=True)
    assert equal_res.passed is True, equal_res.format_feedback()

    # Camino donde NO se cumple eq (r0 == 7)
    diff_res = verify_candidate(_make_snapshot(code, regs={0: 7}), lifted.c_code, check_flags=True)
    assert diff_res.passed is True, diff_res.format_feedback()


def test_lifts_memory_accesses_and_pc_relative_literal_load() -> None:
    # 0x100000: ldr   r1, [pc, #0x14]  -> carga literal en 0x10001C
    # 0x100004: str   r1, [r0, #0]
    # 0x100008: ldrb  r2, [r0, #0]
    # 0x10000C: strb  r2, [r0, #4]
    # 0x100010: ldrsb r3, [r0, #0]     (0xFE -> -2 -> 0xFFFFFFFE)
    # 0x100014: ldr   r4, [r0, #0]
    # 0x100018: bx    lr
    # 0x10001C: literal 0x123456FE (NO debe marcarse como unsupported)
    code = (
        bytes.fromhex(
            "14 10 9F E5  "  # ldr   r1, [pc, #0x14]
            "00 10 80 E5  "  # str   r1, [r0]
            "00 20 D0 E5  "  # ldrb  r2, [r0]
            "04 20 C0 E5  "  # strb  r2, [r0, #4]
            "D0 30 D0 E1  "  # ldrsb r3, [r0]
            "00 40 90 E5  "  # ldr   r4, [r0]
            "1E FF 2F E1"    # bx    lr
        )
        + struct.pack("<I", 0x123456FE)
    )

    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True
    assert lifted.unsupported == []

    snapshot = _make_snapshot(code, regs={0: 0x00100400})
    result = verify_candidate(snapshot, lifted.c_code, check_flags=True)
    assert result.passed is True, result.format_feedback()


def test_lifts_push_and_pop_pc_stack_frame() -> None:
    # 0x100000: push {r4, lr}
    # 0x100004: mov  r4, r0
    # 0x100008: add  r0, r4, #5
    # 0x10000C: pop  {r4, pc}
    code = bytes.fromhex(
        "10 40 2D E9  "  # push {r4, lr}
        "00 40 A0 E1  "  # mov  r4, r0
        "05 00 84 E2  "  # add  r0, r4, #5
        "10 80 BD E8"    # pop  {r4, pc}
    )

    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True

    snapshot = _make_snapshot(code, regs={0: 37, 4: 0xCAFEBABE, 13: 0x00100800})
    result = verify_candidate(snapshot, lifted.c_code, check_flags=True)
    assert result.passed is True, result.format_feedback()


def test_reports_unsupported_instructions_honestly() -> None:
    # 0x100000: add r0, r1, r2
    # 0x100004: svc #0x32
    # 0x100008: blx r3
    # 0x10000C: bx  lr
    code = bytes.fromhex(
        "02 00 81 E0  "
        "32 00 00 EF  "
        "33 FF 2F E1  "
        "1E FF 2F E1"
    )

    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))

    assert lifted.fully_lifted is False
    assert [(u.address, u.mnemonic, u.op_str) for u in lifted.unsupported] == [
        (0x00100004, "svc", "#0x32"),
        (0x00100008, "blx", "r3"),
    ]


def test_rejects_out_of_bounds_and_unsupported_thumb_mode() -> None:
    code = bytes.fromhex("1E FF 2F E1")

    with pytest.raises(LifterError, match="thumb"):
        lift_function(code, 0x00100000, 0x00100000, 4, mode="thumb")

    with pytest.raises(LifterError, match="excede"):
        lift_function(code, 0x00100000, 0x00100000, 16)
