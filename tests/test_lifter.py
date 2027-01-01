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


def test_rejects_out_of_bounds_and_invalid_mode() -> None:
    code = bytes.fromhex("1E FF 2F E1")

    with pytest.raises(LifterError, match="Modo inválido"):
        lift_function(code, 0x00100000, 0x00100000, 4, mode="arm64")  # type: ignore[arg-type]

    with pytest.raises(LifterError, match="excede"):
        lift_function(code, 0x00100000, 0x00100000, 16)


def test_lifts_armv6_hint_nop_without_side_effects() -> None:
    # 0xE320F000 es el nop real de ARMv6 (Capstone lo marca como ARM_INS_HINT).
    code = bytes.fromhex(
        "07 00 A0 E3  "  # mov r0, #7
        "00 F0 20 E3  "  # nop (ARM_INS_HINT)
        "1E FF 2F E1"    # bx  lr
    )

    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True
    assert lifted.unsupported == []

    res = verify_candidate(_make_snapshot(code, regs={0: 0, 1: 42}), lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_stm_ldm_variants_and_ldrd_strd() -> None:
    # Bloque 1: stm/ldm con y sin '!', más strd/ldrd de 64 bits.
    code_mem = bytes.fromhex(
        "0E 00 A4 E8  "  # stmia r4!, {r1, r2, r3}
        "0E 00 24 E9  "  # stmdb r4!, {r1, r2, r3}
        "F8 20 C4 E1  "  # strd  r2, r3, [r4, #8]
        "D8 60 C4 E1  "  # ldrd  r6, r7, [r4, #8]
        "0E 00 94 E8  "  # ldmia r4,  {r1, r2, r3}
        "1E FF 2F E1"    # bx    lr
    )
    lifted_mem = lift_function(code_mem, 0x00100000, 0x00100000, len(code_mem))
    assert lifted_mem.fully_lifted is True, lifted_mem.unsupported

    snap_mem = _make_snapshot(
        code_mem,
        regs={1: 0x11111111, 2: 0x22222222, 3: 0x33333333, 4: 0x00100400},
    )
    res_mem = verify_candidate(snap_mem, lifted_mem.c_code, check_flags=True)
    assert res_mem.passed is True, res_mem.format_feedback()

    # Bloque 2: retorno usando ldmia sp!, {r4, pc} (con literal basura después).
    code_ret = bytes.fromhex(
        "10 40 2D E9  "  # push  {r4, lr}
        "09 40 A0 E3  "  # mov   r4, #9
        "10 80 BD E8  "  # ldmia sp!, {r4, pc}
        "FF FF FF FF"    # relleno inalcanzable
    )
    lifted_ret = lift_function(code_ret, 0x00100000, 0x00100000, len(code_ret))
    assert lifted_ret.fully_lifted is True, lifted_ret.unsupported

    snap_ret = _make_snapshot(code_ret, regs={4: 0xABCD1234, 13: 0x00100800})
    res_ret = verify_candidate(snap_ret, lifted_ret.c_code, check_flags=True)
    assert res_ret.passed is True, res_ret.format_feedback()


def test_lifts_integer_multiplies_and_flags() -> None:
    code = bytes.fromhex(
        "91 02 00 E0  "  # mul   r0, r1, r2
        "91 32 24 E0  "  # mla   r4, r1, r2, r3
        "91 56 80 E0  "  # umull r5, r6, r1, r0
        "91 78 C2 E0  "  # smull r7, r8, r1, r2
        "99 09 10 E0  "  # muls  r0, r9, r9  -> actualiza NZ
        "1E FF 2F E1"    # bx    lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    snap = _make_snapshot(
        code,
        regs={
            1: 0xFFFFFFFD,  # -3 en complemento a 2
            2: 5,
            3: 100,
            9: 0x80000000,  # cuadrado da 0 en 32 bits -> activa Z
        },
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_sign_zero_extensions_and_byte_reversals() -> None:
    code = bytes.fromhex(
        "71 00 AF E6  "  # sxtb  r0, r1
        "72 30 BF E6  "  # sxth  r3, r2
        "71 40 EF E6  "  # uxtb  r4, r1
        "72 50 FF E6  "  # uxth  r5, r2
        "36 7F BF E6  "  # rev   r7, r6
        "B6 8F BF E6  "  # rev16 r8, r6
        "1E FF 2F E1"    # bx    lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    snap = _make_snapshot(
        code,
        regs={
            1: 0x000000FE,  # -2 como byte con signo
            2: 0x00008001,  # -32767 como media palabra con signo
            6: 0x11223344,
        },
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def _f32_bits(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", value))[0]


def test_lifts_vfp_memory_and_stack() -> None:
    # 0x100000: vldr   s0, [pc, #0x1C]  -> carga literal 3.5f en 0x100024
    # 0x100004: vstr   s0, [r0, #0]
    # 0x100008: vpush  {s0, s1}
    # 0x10000C: vpop   {s2, s3}
    # 0x100010: vstmia r0!, {s2, s3}
    # 0x100014: sub    r0, r0, #8
    # 0x100018: vldmia r0!, {s4, s5}
    # 0x10001C: vldr   d3, [r0, #-8]
    # 0x100020: bx     lr
    # 0x100024: literal 3.5f
    code = (
        bytes.fromhex(
            "07 0A 9F ED  "  # vldr   s0, [pc, #0x1C]
            "00 0A 80 ED  "  # vstr   s0, [r0]
            "02 0A 2D ED  "  # vpush  {s0, s1}
            "02 1A BD EC  "  # vpop   {s2, s3}
            "02 1A A0 EC  "  # vstmia r0!, {s2, s3}
            "08 00 40 E2  "  # sub    r0, r0, #8
            "02 2A B0 EC  "  # vldmia r0!, {s4, s5}
            "02 3B 10 ED  "  # vldr   d3, [r0, #-8]
            "1E FF 2F E1"    # bx     lr
        )
        + struct.pack("<f", 3.5)
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    s_init = [0] * 32
    s_init[1] = _f32_bits(-1.25)
    regs = [0] * 16
    regs[0] = 0x00100400
    regs[13] = 0x00100800
    snap = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(regs=tuple(regs), s=tuple(s_init)),
        mem_base=0x00100000,
        initial_mem=code.ljust(0x1000, b"\x00"),
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_vfp_arithmetic_mov_and_conversions() -> None:
    #   s0 = r0 (-7) -> vcvt.f32.s32 s0, s0 (-7.0)
    #   s3 = vadd.f32 s1, s2 (2.5 + 4.0 = 6.5)
    #   s4 = vsub.f32 s3, s1 (6.5 - 2.5 = 4.0)
    #   s5 = vmul.f32 s4, s0 (4.0 * -7.0 = -28.0)
    #   s6 = vdiv.f32 s5, s2 (-28.0 / 4.0 = -7.0)
    #   s7 = vmla.f32 s7, s1, s2  (1.75 + 2.5 * 4.0 = 11.75)
    #   s8 = vmov.f32 s7
    #   s9 = vcvt.s32.f32 s8 (trunca hacia cero -> 11)
    #   r1 = vmov s9
    code = bytes.fromhex(
        "10 0A 00 EE  "  # vmov         s0, r0
        "C0 0A B8 EE  "  # vcvt.f32.s32 s0, s0
        "81 1A 70 EE  "  # vadd.f32     s3, s1, s2
        "C0 2A 31 EE  "  # vsub.f32     s4, s3, s1
        "80 2A 62 EE  "  # vmul.f32     s5, s4, s0
        "81 3A 82 EE  "  # vdiv.f32     s6, s5, s2
        "01 3A 41 EE  "  # vmla.f32     s7, s1, s2
        "63 4A B0 EE  "  # vmov.f32     s8, s7
        "C4 4A FD EE  "  # vcvt.s32.f32 s9, s8
        "90 1A 14 EE  "  # vmov         r1, s9
        "1E FF 2F E1"    # bx           lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    s_init = [0] * 32
    s_init[1] = _f32_bits(2.5)
    s_init[2] = _f32_bits(4.0)
    s_init[7] = _f32_bits(1.75)
    regs = [0] * 16
    regs[0] = 0xFFFFFFF9  # -7 en complemento a 2
    snap = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(regs=tuple(regs), s=tuple(s_init)),
        mem_base=0x00100000,
        initial_mem=code.ljust(0x1000, b"\x00"),
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_vfp_compare_and_vmrs_branch() -> None:
    # 0x100000: vcmpe.f32 s0, s1
    # 0x100004: vmrs      apsr_nzcv, fpscr
    # 0x100008: bgt       #0x100018
    # 0x10000C: blt       #0x100020
    # 0x100010: mov       r0, #0   (igual)
    # 0x100014: bx        lr
    # 0x100018: mov       r0, #1   (mayor)
    # 0x10001C: bx        lr
    # 0x100020: mvn       r0, #0   (menor -> -1)
    # 0x100024: bx        lr
    code = bytes.fromhex(
        "E0 0A B4 EE  "  # vcmpe.f32 s0, s1
        "10 FA F1 EE  "  # vmrs      apsr_nzcv, fpscr
        "02 00 00 CA  "  # bgt       +8 -> 0x100018
        "03 00 00 BA  "  # blt       +12 -> 0x100020
        "00 00 A0 E3  "  # mov       r0, #0
        "1E FF 2F E1  "  # bx        lr
        "01 00 A0 E3  "  # mov       r0, #1
        "1E FF 2F E1  "  # bx        lr
        "00 00 E0 E3  "  # mvn       r0, #0
        "1E FF 2F E1"    # bx        lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    for left, right in ((1.0, 2.0), (2.0, 2.0), (3.0, 2.0)):
        s_init = [0] * 32
        s_init[0] = _f32_bits(left)
        s_init[1] = _f32_bits(right)
        snap = Snapshot(
            mode="arm",
            start_address=0x00100000,
            initial_cpu=CpuState(regs=(0,) * 16, s=tuple(s_init)),
            mem_base=0x00100000,
            initial_mem=code.ljust(0x1000, b"\x00"),
        )
        res = verify_candidate(snap, lifted.c_code, check_flags=True)
        assert res.passed is True, f"fallo para ({left}, {right}):\n{res.format_feedback()}"


def test_lifts_remaining_vfp_ops_and_unsigned_conversions() -> None:
    #   s2 = 0x80000001 (uint32 grande)
    #   s4 = 9.0f
    #   s5 = 2.5f
    #   s6 = -4.5f
    #   s8 = 20.0f
    code = bytes.fromhex(
        "41 0A B8 EE  "  # vcvt.f32.u32 s0, s2
        "C3 1A BC EE  "  # vcvt.u32.f32 s2, s6 (-4.5f -> satura a 0)
        "C2 4A 03 EE  "  # vmls.f32     s8, s6, s4 (20.0 - (-4.5 * 9.0))
        "C2 5A B1 EE  "  # vsqrt.f32    s10, s4 (3.0)
        "42 6A B1 EE  "  # vneg.f32     s12, s4 (-9.0)
        "1E FF 2F E1"    # bx           lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    s_init = [0] * 32
    s_init[2] = 0x80000001
    s_init[4] = _f32_bits(9.0)
    s_init[5] = _f32_bits(2.5)
    s_init[6] = _f32_bits(-4.5)
    s_init[8] = _f32_bits(20.0)
    snap = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(regs=(0,) * 16, s=tuple(s_init)),
        mem_base=0x00100000,
        initial_mem=code.ljust(0x1000, b"\x00"),
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_three_operand_shift_and_adc_with_carry() -> None:
    code = bytes.fromhex(
        "11 02 A0 E1  "  # lsl  r0, r1, r2
        "02 30 A1 E0  "  # adc  r3, r1, r2  (NO debe cambiar flags)
        "02 40 B1 E0  "  # adcs r4, r1, r2  (SÍ actualiza NZCV)
        "1E FF 2F E1"    # bx   lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    for initial_cpsr in (0x00000000, 0x20000000):  # C=0 y C=1
        snap = _make_snapshot(code, regs={1: 0xFFFFFFFF, 2: 3}, cpsr=initial_cpsr)
        res = verify_candidate(snap, lifted.c_code, check_flags=True)
        assert res.passed is True, f"fallo con cpsr=0x{initial_cpsr:08X}:\n{res.format_feedback()}"


def test_lifts_mrc_tls_register_read() -> None:
    # 0x100000: mrc p15, #0, r4, c13, c0, #3
    # 0x100004: bx  lr
    code = bytes.fromhex("70 4F 1D EE  1E FF 2F E1")
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    snap = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(regs=(0,) * 16, tls=0x1FF80000),
        mem_base=0x00100000,
        initial_mem=code.ljust(0x1000, b"\x00"),
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_arm_switch_jump_table_ldrlo_pc() -> None:
    import struct

    code = bytearray(0x40)
    struct.pack_into("<I", code, 0x00, 0xE3500003)  # cmp r0, #3
    struct.pack_into("<I", code, 0x04, 0x379FF100)  # ldrlo pc, [pc, r0, lsl #2]
    struct.pack_into("<I", code, 0x08, 0xEA00000A)  # b 0x00100038 (default)
    struct.pack_into("<III", code, 0x0C, 0x00100018, 0x00100020, 0x0010002C)
    struct.pack_into("<II", code, 0x18, 0xE3A0100B, 0xE12FFF1E)  # case 0: r1=11; bx lr
    struct.pack_into("<II", code, 0x20, 0xE3A01016, 0xE12FFF1E)  # case 1: r1=22; bx lr
    struct.pack_into("<I", code, 0x28, 0xE320F000)               # nop
    struct.pack_into("<II", code, 0x2C, 0xE3A01021, 0xE12FFF1E)  # case 2: r1=33; bx lr
    struct.pack_into("<II", code, 0x38, 0xE3A01063, 0xE12FFF1E)  # default: r1=99; bx lr

    lifted = lift_function(bytes(code), 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported
    assert "switch (cpu->r[0])" in lifted.c_code

    for selector in (0, 1, 2, 3, 99):
        snap = _make_snapshot(bytes(code), regs={0: selector})
        res = verify_candidate(snap, lifted.c_code, check_flags=True)
        assert res.passed is True, f"fallo en case r0={selector}:\n{res.format_feedback()}"


def test_lifts_sbc_sbcs_without_clobbering_flags() -> None:
    import struct

    code = struct.pack(
        "<III",
        0xE0C10002,  # sbc  r0, r1, r2  (NO debe cambiar flags)
        0xE0D13002,  # sbcs r3, r1, r2  (SÍ actualiza NZCV)
        0xE12FFF1E,  # bx   lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    for cpsr in (0x00000000, 0x20000000):  # C=0 (préstamo) y C=1 (sin préstamo)
        for r1, r2 in ((10, 3), (3, 10), (0, 0)):
            snap = _make_snapshot(code, regs={1: r1, 2: r2}, cpsr=cpsr)
            res = verify_candidate(snap, lifted.c_code, check_flags=True)
            assert res.passed is True, f"fallo r1={r1}, r2={r2}, cpsr=0x{cpsr:08X}:\n{res.format_feedback()}"


def test_lifts_smulbb_smlal_and_uqsub8() -> None:
    import struct

    code = struct.pack(
        "<IIII",
        0xE1600281,  # smulbb r0, r1, r2
        0xE0F34291,  # smlals r4, r3, r1, r2
        0xE6665FF7,  # uqsub8 r5, r6, r7
        0xE12FFF1E,  # bx     lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    snap = _make_snapshot(
        code,
        regs={
            1: 0x0001FFF6,  # low16 = -10
            2: 0x00020007,  # low16 = 7
            3: 0xFFFFFFFF,  # acc hi
            4: 0xFFFFFF00,  # acc lo
            6: 0x0A05FF00,  # bytes para uqsub8
            7: 0x03080102,  # espera 0x0700FE00 (saturación en 0)
        },
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_vnmls_and_vabs_f32() -> None:
    import struct

    code = struct.pack(
        "<III",
        0xEE100A81,  # vnmls.f32 s0, s1, s2
        0xEEB01AC2,  # vabs.f32  s3, s4
        0xE12FFF1E,  # bx        lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    def _f32_bits(val: float) -> int:
        return struct.unpack("<I", struct.pack("<f", val))[0]

    snap = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(
            regs=(0,) * 16,
            s=(
                _f32_bits(1.5),   # s0 (acc)
                _f32_bits(3.0),   # s1
                _f32_bits(2.0),   # s2 -> vnmls: (3*2) - 1.5 = 4.5
                0,                # s3
                0x80000000,       # s4 = -0.0 -> vabs: +0.0 exacto
                *([0] * 27),
            ),
        ),
        mem_base=0x00100000,
        initial_mem=code.ljust(0x1000, b"\x00"),
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_lifts_ldrex_strex_and_clrex_against_unicorn() -> None:
    import struct

    # Secuencia:
    # 1) ldrex r0, [r1] -> lee 0x11223344 y reserva r1
    # 2) strex r2, r3, [r1] -> éxito (r2=0, escribe 0xAABBCCDD y limpia reserva)
    # 3) strex r4, r5, [r1] -> fallo sin reserva (r4=1, no sobrescribe)
    # 4) ldrex r6, [r1] ; clrex ; strex r7, r5, [r1] -> fallo por clrex (r7=1)
    code = struct.pack(
        "<IIIIIII",
        0xE1910F9F,  # ldrex r0, [r1]
        0xE1812F93,  # strex r2, r3, [r1]
        0xE1814F95,  # strex r4, r5, [r1]
        0xE1916F9F,  # ldrex r6, [r1]
        0xF57FF01F,  # clrex
        0xE1817F95,  # strex r7, r5, [r1]
        0xE12FFF1E,  # bx lr
    )
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert lifted.fully_lifted is True, lifted.unsupported

    mem = bytearray(code.ljust(0x1000, b"\x00"))
    struct.pack_into("<I", mem, 0x100, 0x11223344)
    snap = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(
            regs=(0, 0x00100100, 99, 0xAABBCCDD, 99, 0xDEAD0000, 0, 99, 0, 0, 0, 0, 0, 0, 0, 0)
        ),
        mem_base=0x00100000,
        initial_mem=bytes(mem),
    )
    res = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert res.passed is True, res.format_feedback()


def test_svc_stays_unsupported_by_default_and_emits_hook_when_enabled() -> None:
    import struct

    code = struct.pack("<II", 0xEF000032, 0xE12FFF1E)  # svc #0x32 ; bx lr

    strict = lift_function(code, 0x00100000, 0x00100000, len(code))
    assert strict.fully_lifted is False
    assert [u.mnemonic for u in strict.unsupported] == ["svc"]

    with_hooks = lift_function(code, 0x00100000, 0x00100000, len(code), allow_svc_hooks=True)
    assert with_hooks.fully_lifted is True, with_hooks.unsupported
    assert "caronte_svc(cpu, mem, mem_base, mem_size, 0x32u);" in with_hooks.c_code


def test_svc_hook_executes_real_c_handler(tmp_path) -> None:
    import ctypes
    import struct
    import subprocess
    from caronte.verifier import CARONTE_C_PREAMBLE, _CtypesCpu, _find_c_compiler

    code = struct.pack("<II", 0xEF000001, 0xE12FFF1E)  # svc #0x01 ; bx lr
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code), allow_svc_hooks=True)
    assert lifted.fully_lifted is True

    fake_hle = """
void caronte_svc(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size, uint32_t imm) {
    (void)mem; (void)mem_base; (void)mem_size;
    cpu->r[0] = imm + 0x100u;
    cpu->r[1] = cpu->r[2] * 2u;
}
"""
    src = tmp_path / "svc_test.c"
    so = tmp_path / "svc_test.so"
    src.write_text(CARONTE_C_PREAMBLE + "\n" + fake_hle + "\n" + lifted.c_code, encoding="utf-8")
    compiler = _find_c_compiler()
    proc = subprocess.run([compiler, "-shared", "-fPIC", "-O1", "-std=c11", "-o", str(so), str(src)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    lib = ctypes.CDLL(str(so))
    lib.caronte_fn.argtypes = [ctypes.POINTER(_CtypesCpu), ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    cpu = _CtypesCpu()
    cpu.r[2] = 21
    mem = ctypes.create_string_buffer(0x100)
    lib.caronte_fn(ctypes.byref(cpu), mem, 0x00100000, 0x100)
    assert cpu.r[0] == 0x101
    assert cpu.r[1] == 42


def test_lifts_thumb_arithmetic_flags_and_branch() -> None:
    import struct

    # Bucle Thumb: movs r2,#0; cmp r0,#0; beq +end; adds r2,r2,r1; subs r0,#1; bne loop; lsls r0,r2,#1; bx lr
    loop_code = struct.pack("<HHHHHHHH", 0x2200, 0x2800, 0xD003, 0x1852, 0x3801, 0xD1FC, 0x0050, 0x4770)
    lifted = lift_function(loop_code, 0x00100000, 0x00100000, len(loop_code), mode="thumb")
    assert lifted.fully_lifted is True, lifted.unsupported

    for n, val in [(0, 9), (4, 7)]:
        mem = bytearray(0x100)
        mem[: len(loop_code)] = loop_code
        regs = [0] * 16
        regs[0], regs[1] = n, val
        snap = Snapshot(mode="thumb", start_address=0x00100000, initial_cpu=CpuState(regs=tuple(regs)), mem_base=0x00100000, initial_mem=bytes(mem))
        ver = verify_candidate(snap, lifted.c_code, check_flags=True)
        assert ver.passed is True, ver.format_feedback()

    # Operaciones de bits y shifts (2 y 3 operandos) + movs reg,reg (ARM_INS_MOVS): orrs, bics, mvns, lsrs, asrs, lsls, movs
    bit_code = struct.pack("<HHHHHHHH", 0x4308, 0x4388, 0x43C8, 0x0889, 0x108A, 0x4088, 0x0003, 0x4770)
    lifted_bits = lift_function(bit_code, 0x00100000, 0x00100000, len(bit_code), mode="thumb")
    assert lifted_bits.fully_lifted is True, lifted_bits.unsupported
    mem2 = bytearray(0x100)
    mem2[: len(bit_code)] = bit_code
    regs2 = [0] * 16
    regs2[0], regs2[1] = 0x123400FF, 0x80000010
    snap2 = Snapshot(mode="thumb", start_address=0x00100000, initial_cpu=CpuState(regs=tuple(regs2)), mem_base=0x00100000, initial_mem=bytes(mem2))
    ver2 = verify_candidate(snap2, lifted_bits.c_code, check_flags=True)
    assert ver2.passed is True, ver2.format_feedback()


def test_lifts_thumb_pc_relative_aligned_and_unaligned() -> None:
    import struct

    # 0x100002 (desalineado a 2B): ldr r0,[pc,#8] -> 0x10000C
    # 0x100004 (alineado a 4B):    adr r1,#8        -> 0x100010
    # 0x100006 (desalineado a 2B): ldr r2,[pc,#8] -> 0x100010
    code = struct.pack("<HHHHH", 0x2300, 0x4802, 0xA102, 0x4A02, 0x4770)
    mem = bytearray(0x100)
    mem[: len(code)] = code
    struct.pack_into("<II", mem, 0x0C, 0xCAFEBABE, 0x13579BDF)

    lifted = lift_function(bytes(mem), 0x00100000, 0x00100000, len(code), mode="thumb")
    assert lifted.fully_lifted is True, lifted.unsupported

    snap = Snapshot(mode="thumb", start_address=0x00100000, initial_cpu=CpuState(regs=(0,) * 16), mem_base=0x00100000, initial_mem=bytes(mem))
    ver = verify_candidate(snap, lifted.c_code, check_flags=True)
    assert ver.passed is True, ver.format_feedback()


def test_lifts_thumb_stack_stm_ldm_and_bl() -> None:
    import struct

    # 0x100000: push {r4,lr}; stm r1!,{r0,r2}; bl 0x100010; ldm r3!,{r2,r4}; adds r0,r0,r2; pop {r4,pc}
    # 0x100010: adds r0,#5; bx lr
    code = struct.pack("<HHHHHHHHHH", 0xB510, 0xC105, 0xF000, 0xF804, 0xCB14, 0x1880, 0xBD10, 0x0000, 0x3005, 0x4770)
    fn_main = lift_function(code, 0x00100000, 0x00100000, len(code), mode="thumb", func_name="fn_00100000", known_functions={0x00100000, 0x00100010}, include_helpers=False)
    fn_sub = lift_function(code, 0x00100000, 0x00100010, len(code) - 0x10, mode="thumb", func_name="fn_00100010", known_functions={0x00100000, 0x00100010}, include_helpers=False)
    assert fn_main.fully_lifted is True, fn_main.unsupported
    assert fn_sub.fully_lifted is True, fn_sub.unsupported

    from caronte.lifter import C_RUNTIME_HELPERS
    unit = (
        C_RUNTIME_HELPERS
        + "\nvoid fn_00100010(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size);\n"
        + fn_main.c_code
        + fn_sub.c_code
        + "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) { fn_00100000(cpu, mem, mem_base, mem_size); }\n"
    )
    mem = bytearray(0x200)
    mem[: len(code)] = code
    struct.pack_into("<II", mem, 0x80, 100, 200)
    regs = [0] * 16
    regs[0], regs[1], regs[2], regs[3], regs[4], regs[13] = 10, 0x00100060, 20, 0x00100080, 0xDEAD, 0x00100180
    snap = Snapshot(mode="thumb", start_address=0x00100000, initial_cpu=CpuState(regs=tuple(regs)), mem_base=0x00100000, initial_mem=bytes(mem))
    ver = verify_candidate(snap, unit, check_flags=True)
    assert ver.passed is True, ver.format_feedback()


def test_thumb_reports_unsupported_indirect_blx_honestly() -> None:
    import struct

    code = struct.pack("<HH", 0x4798, 0x4770)  # blx r3 ; bx lr
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code), mode="thumb")
    assert lifted.fully_lifted is False
    assert [(u.address, u.mnemonic, u.op_str) for u in lifted.unsupported] == [
        (0x00100000, "blx", "r3"),
    ]



