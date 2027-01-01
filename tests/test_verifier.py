"""Pruebas de comportamiento real para caronte.verifier con funciones ARMv6/Thumb mínimas.

Decisión de proyecto (Reglas 4 y 5): las pruebas ejecutan código ARMv6/Thumb
real en Unicorn y código C real compilado con clang/gcc, sin depender de ROMs.
Efecto práctico: comprueban el bucle CEGIS completo (PASS, contraejemplos,
errores de compilación, bucles infinitos y snapshots) en menos de un segundo.
"""

from pathlib import Path

from caronte.verifier import (
    CpuState,
    Snapshot,
    load_snapshot,
    save_snapshot,
    verify_candidate,
)


def _make_snapshot(
    code: bytes,
    *,
    mode: str = "arm",
    regs: dict[int, int] | None = None,
    cpsr: int = 0,
    mem_base: int = 0x00100000,
    mem_size: int = 0x1000,
    max_instructions: int = 1000,
) -> Snapshot:
    mem = bytearray(mem_size)
    mem[: len(code)] = code
    reg_list = [0] * 16
    if regs:
        for index, value in regs.items():
            reg_list[index] = value
    return Snapshot(
        mode=mode,  # type: ignore[arg-type]
        start_address=mem_base,
        initial_cpu=CpuState(regs=tuple(reg_list), cpsr=cpsr),
        mem_base=mem_base,
        initial_mem=bytes(mem),
        max_instructions=max_instructions,
    )


def test_passes_matching_c_candidate_for_regs_and_ram() -> None:
    # ARMv6:
    #   add r0, r1, r2
    #   str r0, [r3]
    #   bx  lr
    code = bytes.fromhex("02 00 81 E0  00 00 83 E5  1E FF 2F E1")
    snapshot = _make_snapshot(code, regs={1: 40, 2: 2, 3: 0x00100400})

    c_code = """
    void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {
        (void)mem_size;
        cpu->r[0] = cpu->r[1] + cpu->r[2];
        uint32_t offset = cpu->r[3] - mem_base;
        mem[offset + 0] = (uint8_t)(cpu->r[0] & 0xFF);
        mem[offset + 1] = (uint8_t)((cpu->r[0] >> 8) & 0xFF);
        mem[offset + 2] = (uint8_t)((cpu->r[0] >> 16) & 0xFF);
        mem[offset + 3] = (uint8_t)((cpu->r[0] >> 24) & 0xFF);
    }
    """

    result = verify_candidate(snapshot, c_code)

    assert result.passed is True
    assert result.reg_diffs == []
    assert result.mem_diffs == []
    assert result.compile_error is None
    assert result.runtime_error is None


def test_reports_exact_register_and_memory_counterexamples() -> None:
    code = bytes.fromhex("02 00 81 E0  00 00 83 E5  1E FF 2F E1")
    snapshot = _make_snapshot(code, regs={1: 10, 2: 5, 3: 0x00100400})

    wrong_reg_c = """
    void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {
        (void)mem_size;
        cpu->r[0] = cpu->r[1] + cpu->r[2] + 1;
        uint32_t offset = cpu->r[3] - mem_base;
        mem[offset] = 15;
    }
    """
    reg_result = verify_candidate(snapshot, wrong_reg_c)
    assert reg_result.passed is False
    assert [(d.name, d.expected, d.actual) for d in reg_result.reg_diffs] == [("r0", 15, 16)]
    assert "r0" in reg_result.format_feedback()

    wrong_mem_c = """
    void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {
        (void)mem_size;
        cpu->r[0] = cpu->r[1] + cpu->r[2];
        uint32_t offset = cpu->r[3] - mem_base;
        mem[offset] = 99;
    }
    """
    mem_result = verify_candidate(snapshot, wrong_mem_c)
    assert mem_result.passed is False
    assert mem_result.reg_diffs == []
    assert [(d.address, d.expected, d.actual) for d in mem_result.mem_diffs] == [(0x00100400, 15, 99)]
    assert "0x00100400" in mem_result.format_feedback()


def test_supports_thumb_mode_and_optional_cpsr_flags_check() -> None:
    # Thumb: movs r0, #0 ; bx lr  (debe activar bandera Z en CPSR: bit 30 = 0x40000000)
    code = bytes.fromhex("00 20  70 47")
    snapshot = _make_snapshot(code, mode="thumb", regs={0: 7}, cpsr=0)

    c_without_flags = """
    void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {
        (void)mem; (void)mem_base; (void)mem_size;
        cpu->r[0] = 0;
    }
    """

    assert verify_candidate(snapshot, c_without_flags, check_flags=False).passed is True

    strict = verify_candidate(snapshot, c_without_flags, check_flags=True)
    assert strict.passed is False
    assert [(d.name, d.expected, d.actual) for d in strict.reg_diffs] == [
        ("cpsr(NZCV)", 0x40000000, 0x00000000)
    ]


def test_reports_compile_error_and_stops_infinite_loop() -> None:
    code = bytes.fromhex("1E FF 2F E1")  # bx lr
    snapshot = _make_snapshot(code)

    broken_c = "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) { BROKEN }"
    compile_res = verify_candidate(snapshot, broken_c)
    assert compile_res.passed is False
    assert compile_res.compile_error is not None
    assert "FAIL (compilación)" in compile_res.format_feedback()

    # Bucle infinito ARM: b . (0xEAFFFFFE)
    loop_snapshot = _make_snapshot(bytes.fromhex("FE FF FF EA"), max_instructions=50)
    valid_c = "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {}"
    loop_res = verify_candidate(loop_snapshot, valid_c)
    assert loop_res.passed is False
    assert loop_res.runtime_error is not None
    assert "50" in loop_res.runtime_error


def test_saves_and_loads_snapshot_as_json_and_bin(tmp_path: Path) -> None:
    code = bytes.fromhex("02 00 81 E0  1E FF 2F E1")
    original = _make_snapshot(code, mode="arm", regs={1: 3, 2: 4}, cpsr=0x20000000)

    json_path, bin_path = save_snapshot(original, tmp_path / "func_a")
    assert json_path.suffix == ".json" and json_path.is_file()
    assert bin_path.suffix == ".bin" and bin_path.is_file()

    reloaded = load_snapshot(json_path)
    assert reloaded == original


def test_verifies_vfp_registers_and_fpscr_in_unicorn() -> None:
    import struct

    def f32_bits(value: float) -> int:
        return struct.unpack("<I", struct.pack("<f", value))[0]

    # ARMv6 VFP: vadd.f32 s0, s1, s2 ; bx lr
    code = bytes.fromhex("81 0A 30 EE  1E FF 2F E1")
    s_init = [0] * 32
    s_init[1] = f32_bits(1.5)
    s_init[2] = f32_bits(2.25)
    snapshot = Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(regs=(0,) * 16, s=tuple(s_init)),
        mem_base=0x00100000,
        initial_mem=code.ljust(0x1000, b"\x00"),
    )

    good_c = """
    #include <string.h>
    void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {
        (void)mem; (void)b; (void)s;
        float a, c, res;
        memcpy(&a, &cpu->s[1], 4);
        memcpy(&c, &cpu->s[2], 4);
        res = a + c;
        memcpy(&cpu->s[0], &res, 4);
    }
    """
    assert verify_candidate(snapshot, good_c, check_flags=True).passed is True

    bad_c = """
    #include <string.h>
    void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {
        (void)mem; (void)b; (void)s;
        float wrong = 4.0f;
        memcpy(&cpu->s[0], &wrong, 4);
    }
    """
    fail = verify_candidate(snapshot, bad_c, check_flags=True)
    assert fail.passed is False
    assert [(d.name, d.expected, d.actual) for d in fail.reg_diffs] == [
        ("s0", f32_bits(3.75), f32_bits(4.0))
    ]
    assert "s0" in fail.format_feedback()
