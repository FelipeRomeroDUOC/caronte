"""Verificador diferencial (juez CEGIS) para funciones ARMv6/Thumb traducidas a C.

Decisión de proyecto: toda función candidata (determinista o propuesta por un
LLM vía MCP) se valida ejecutándola sobre una copia fresca del mismo snapshot
que Unicorn. Efecto práctico: ninguna traducción se aprueba a ciegas; si falla,
el verificador entrega el registro, la dirección de RAM o el error de
compilación exacto para que el bucle CEGIS pueda corregirlo.

El contrato C (CaronteCpu + caronte_fn) vive aquí como única fuente de verdad
(Regla 3) y usa únicamente tipos estándar de C11, sin depender de Python ni de
Unicorn. Efecto práctico: las funciones verificadas podrán compilarse más
adelante directamente para Android (NDK) sin reescribirse.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from unicorn import UC_ARCH_ARM, UC_MODE_ARM, UC_MODE_THUMB, Uc, UcError
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_C13_C0_3,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_FPSCR,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R7,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_R10,
    UC_ARM_REG_R11,
    UC_ARM_REG_R12,
    UC_ARM_REG_S0,
    UC_ARM_REG_SP,
)

from caronte.disasm import CpuMode

PAGE_SIZE_BYTES = 0x1000
DEFAULT_SENTINEL_RETURN_ADDRESS = 0xE0000000
DEFAULT_MAX_INSTRUCTIONS = 100_000
MAX_REPORTED_MEM_DIFFS = 32
CPSR_NZCV_MASK = 0xF0000000
CPACR_VFP_ENABLE_MASK = 0x00F00000
FPEXC_ENABLE_BIT = 0x40000000
_ZERO_VFP_REGS = (0,) * 32

_UC_VFP_REGISTERS = tuple(UC_ARM_REG_S0 + i for i in range(32))

_UC_REGISTERS = (
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R7,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_R10,
    UC_ARM_REG_R11,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
)

_REGISTER_NAMES = (
    "r0",
    "r1",
    "r2",
    "r3",
    "r4",
    "r5",
    "r6",
    "r7",
    "r8",
    "r9",
    "r10",
    "r11",
    "r12",
    "sp",
    "lr",
    "pc",
)

# Única fuente de verdad del contrato C que ven las funciones candidatas.
# Decisión VFP: s[32] almacena los bits crudos IEEE-754 de s0..s31 (d0..d15 son
# pares adyacentes) para comparar bit a bit sin confundir -0.0, +0.0 o NaN.
CARONTE_C_PREAMBLE = """\
#include <stdint.h>

typedef struct {
    uint32_t r[16];
    uint32_t s[32];
    uint32_t cpsr;
    uint32_t fpscr;
    uint32_t tls;
    uint32_t exclusive_addr;
    uint32_t exclusive_valid;
} CaronteCpu;

void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size);
void caronte_svc(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size, uint32_t imm);
"""


class VerifierError(Exception):
    """Error al validar parámetros o ejecutar el entorno de verificación."""


class _CtypesCpu(ctypes.Structure):
    _fields_ = [
        ("r", ctypes.c_uint32 * 16),
        ("s", ctypes.c_uint32 * 32),
        ("cpsr", ctypes.c_uint32),
        ("fpscr", ctypes.c_uint32),
        ("tls", ctypes.c_uint32),
        ("exclusive_addr", ctypes.c_uint32),
        ("exclusive_valid", ctypes.c_uint32),
    ]


@dataclass(frozen=True)
class CpuState:
    regs: tuple[int, ...]
    cpsr: int = 0
    s: tuple[int, ...] = _ZERO_VFP_REGS
    fpscr: int = 0
    tls: int = 0
    exclusive_addr: int = 0
    exclusive_valid: int = 0

    def __post_init__(self) -> None:
        if len(self.regs) != 16:
            raise VerifierError(f"Se esperan exactamente 16 registros (se recibieron {len(self.regs)}).")
        if len(self.s) != 32:
            raise VerifierError(f"Se esperan exactamente 32 registros VFP s0..s31 (se recibieron {len(self.s)}).")


@dataclass(frozen=True)
class Snapshot:
    mode: CpuMode
    start_address: int
    initial_cpu: CpuState
    mem_base: int
    initial_mem: bytes
    stop_address: int = DEFAULT_SENTINEL_RETURN_ADDRESS
    max_instructions: int = DEFAULT_MAX_INSTRUCTIONS

    @property
    def mem_size(self) -> int:
        return len(self.initial_mem)


@dataclass(frozen=True)
class RegisterDiff:
    name: str
    expected: int
    actual: int


@dataclass(frozen=True)
class MemoryDiff:
    address: int
    expected: int
    actual: int


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    compile_error: str | None = None
    runtime_error: str | None = None
    reg_diffs: list[RegisterDiff] = field(default_factory=list)
    mem_diffs: list[MemoryDiff] = field(default_factory=list)
    total_mem_diffs: int = 0

    def format_feedback(self) -> str:
        """Formatea el veredicto en texto breve listo para devolver al agente MCP."""
        if self.passed:
            return "PASS: registros y memoria coinciden exactamente con Unicorn."
        if self.compile_error:
            return f"FAIL (compilación):\n{self.compile_error.strip()}"
        if self.runtime_error:
            return f"FAIL (ejecución): {self.runtime_error}"

        lines = ["FAIL (diferencias respecto a Unicorn):"]
        for diff in self.reg_diffs:
            lines.append(
                f"  - Registro {diff.name}: esperado=0x{diff.expected:08X}, obtenido=0x{diff.actual:08X}"
            )
        for diff in self.mem_diffs:
            lines.append(
                f"  - RAM 0x{diff.address:08X}: esperado=0x{diff.expected:02X}, obtenido=0x{diff.actual:02X}"
            )
        if self.total_mem_diffs > len(self.mem_diffs):
            omitted = self.total_mem_diffs - len(self.mem_diffs)
            lines.append(f"  - ... y {omitted} byte(s) de RAM adicionales con diferencias.")
        return "\n".join(lines)


def _align_down(value: int, alignment: int = PAGE_SIZE_BYTES) -> int:
    return value & ~(alignment - 1)


def _align_up(value: int, alignment: int = PAGE_SIZE_BYTES) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def _validate_snapshot(snapshot: Snapshot) -> None:
    if snapshot.mode not in ("arm", "thumb"):
        raise VerifierError(f"Modo de CPU no soportado: '{snapshot.mode}'. Usa 'arm' o 'thumb'.")
    if snapshot.mem_size == 0:
        raise VerifierError("La memoria del snapshot no puede estar vacía.")
    mem_end = snapshot.mem_base + snapshot.mem_size
    if not (snapshot.mem_base <= snapshot.start_address < mem_end):
        raise VerifierError(
            f"La dirección inicial 0x{snapshot.start_address:08X} está fuera de la RAM "
            f"del snapshot (0x{snapshot.mem_base:08X}..0x{mem_end:08X})."
        )
    if snapshot.max_instructions < 1:
        raise VerifierError("max_instructions debe ser al menos 1.")


def run_unicorn_reference(snapshot: Snapshot) -> tuple[CpuState, bytes]:
    """Ejecuta la función ARMv6/Thumb original en Unicorn como oráculo de referencia."""
    _validate_snapshot(snapshot)

    uc_mode = UC_MODE_THUMB if snapshot.mode == "thumb" else UC_MODE_ARM
    emulator = Uc(UC_ARCH_ARM, uc_mode)

    map_start = _align_down(snapshot.mem_base)
    map_end = _align_up(snapshot.mem_base + snapshot.mem_size)
    emulator.mem_map(map_start, map_end - map_start)
    emulator.mem_write(snapshot.mem_base, snapshot.initial_mem)

    # Mapea una página para la dirección centinela si cae fuera de la RAM del
    # snapshot, evitando que Unicorn falle antes de reconocer la condición until.
    stop_page = _align_down(snapshot.stop_address)
    if not (map_start <= stop_page < map_end):
        emulator.mem_map(stop_page, PAGE_SIZE_BYTES)

    # Habilita CP10/CP11 y FPEXC.EN porque ARMv6 arranca con la unidad VFP
    # desactivada; sin esto cualquier instrucción vldr/vadd dispara excepción.
    cpacr = emulator.reg_read(UC_ARM_REG_C1_C0_2)
    emulator.reg_write(UC_ARM_REG_C1_C0_2, cpacr | CPACR_VFP_ENABLE_MASK)
    emulator.reg_write(UC_ARM_REG_FPEXC, FPEXC_ENABLE_BIT)

    for index, uc_reg in enumerate(_UC_REGISTERS):
        if index == 14:
            # Fija lr en la dirección centinela para detener la ejecución al volver.
            emulator.reg_write(uc_reg, snapshot.stop_address)
        elif index == 15:
            continue
        else:
            emulator.reg_write(uc_reg, snapshot.initial_cpu.regs[index])
    for index, uc_vfp_reg in enumerate(_UC_VFP_REGISTERS):
        emulator.reg_write(uc_vfp_reg, snapshot.initial_cpu.s[index])
    emulator.reg_write(UC_ARM_REG_CPSR, snapshot.initial_cpu.cpsr)
    emulator.reg_write(UC_ARM_REG_FPSCR, snapshot.initial_cpu.fpscr)
    emulator.reg_write(UC_ARM_REG_C13_C0_3, snapshot.initial_cpu.tls)

    start_pc = snapshot.start_address | 1 if snapshot.mode == "thumb" else snapshot.start_address
    try:
        emulator.emu_start(start_pc, snapshot.stop_address, count=snapshot.max_instructions)
    except UcError as exc:
        raise VerifierError(f"Unicorn falló al ejecutar el bloque de referencia: {exc}") from exc

    final_pc = emulator.reg_read(UC_ARM_REG_PC)
    if final_pc != snapshot.stop_address:
        raise VerifierError(
            f"El bloque no retornó a la dirección centinela 0x{snapshot.stop_address:08X} "
            f"dentro del límite de {snapshot.max_instructions} instrucciones "
            f"(PC final: 0x{final_pc:08X})."
        )

    final_regs = tuple(emulator.reg_read(uc_reg) & 0xFFFFFFFF for uc_reg in _UC_REGISTERS)
    final_s = tuple(emulator.reg_read(uc_vfp_reg) & 0xFFFFFFFF for uc_vfp_reg in _UC_VFP_REGISTERS)
    final_cpsr = emulator.reg_read(UC_ARM_REG_CPSR) & 0xFFFFFFFF
    final_fpscr = emulator.reg_read(UC_ARM_REG_FPSCR) & 0xFFFFFFFF
    final_tls = emulator.reg_read(UC_ARM_REG_C13_C0_3) & 0xFFFFFFFF
    final_mem = bytes(emulator.mem_read(snapshot.mem_base, snapshot.mem_size))
    return (
        CpuState(regs=final_regs, cpsr=final_cpsr, s=final_s, fpscr=final_fpscr, tls=final_tls),
        final_mem,
    )


def _find_c_compiler() -> str:
    compiler = shutil.which("clang") or shutil.which("gcc")
    if compiler is None:
        raise VerifierError("No se encontró 'clang' ni 'gcc' en el sistema para compilar candidatos C.")
    return compiler


def _compile_candidate(c_code: str, temp_dir: Path) -> tuple[Path | None, str | None]:
    compiler = _find_c_compiler()
    source_path = temp_dir / "candidate.c"
    lib_path = temp_dir / "candidate.so"
    source_path.write_text(CARONTE_C_PREAMBLE + "\n" + c_code, encoding="utf-8")

    # -ffp-contract=off evita que clang/gcc fusionen multiplicación+suma en FMA,
    # manteniendo el mismo redondeo en dos pasos que la unidad VFPv2 de la 3DS.
    proc = subprocess.run(
        [
            compiler,
            "-shared",
            "-fPIC",
            "-O1",
            "-std=c11",
            "-ffp-contract=off",
            "-o",
            str(lib_path),
            str(source_path),
            "-lm",
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout).strip()
    return lib_path, None


def _run_compiled_candidate(lib_path: Path, snapshot: Snapshot) -> tuple[CpuState, bytes]:
    lib = ctypes.CDLL(str(lib_path))
    if not hasattr(lib, "caronte_fn"):
        raise VerifierError("El código C compilado no define la función requerida 'caronte_fn'.")

    fn = lib.caronte_fn
    fn.argtypes = [ctypes.POINTER(_CtypesCpu), ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    fn.restype = None

    cpu = _CtypesCpu()
    for index in range(16):
        cpu.r[index] = snapshot.stop_address if index == 14 else snapshot.initial_cpu.regs[index]
    for index in range(32):
        cpu.s[index] = snapshot.initial_cpu.s[index]
    cpu.cpsr = snapshot.initial_cpu.cpsr
    cpu.fpscr = snapshot.initial_cpu.fpscr
    cpu.tls = snapshot.initial_cpu.tls
    cpu.exclusive_addr = snapshot.initial_cpu.exclusive_addr
    cpu.exclusive_valid = snapshot.initial_cpu.exclusive_valid

    mem_buffer = ctypes.create_string_buffer(snapshot.initial_mem, snapshot.mem_size)
    fn(ctypes.byref(cpu), mem_buffer, snapshot.mem_base, snapshot.mem_size)

    final_regs = tuple(int(cpu.r[index]) & 0xFFFFFFFF for index in range(16))
    final_s = tuple(int(cpu.s[index]) & 0xFFFFFFFF for index in range(32))
    return (
        CpuState(
            regs=final_regs,
            cpsr=int(cpu.cpsr) & 0xFFFFFFFF,
            s=final_s,
            fpscr=int(cpu.fpscr) & 0xFFFFFFFF,
            tls=int(cpu.tls) & 0xFFFFFFFF,
        ),
        bytes(mem_buffer.raw),
    )


def verify_candidate(
    snapshot: Snapshot,
    c_code: str,
    *,
    check_flags: bool = False,
) -> VerificationResult:
    """Compara una función candidata en C contra la ejecución real en Unicorn.

    Decisión de comparación: siempre exige igualdad exacta en r0..r14, s0..s31 y
    toda la RAM del snapshot; las banderas NZCV de CPSR/FPSCR son opcionales
    porque muchas funciones en C no necesitan emular banderas internas sin uso.
    """
    try:
        expected_cpu, expected_mem = run_unicorn_reference(snapshot)
    except VerifierError as exc:
        return VerificationResult(passed=False, runtime_error=str(exc))

    with tempfile.TemporaryDirectory(prefix="caronte_verify_") as temp_dir_name:
        lib_path, compile_error = _compile_candidate(c_code, Path(temp_dir_name))
        if compile_error is not None or lib_path is None:
            return VerificationResult(passed=False, compile_error=compile_error)

        try:
            actual_cpu, actual_mem = _run_compiled_candidate(lib_path, snapshot)
        except VerifierError as exc:
            return VerificationResult(passed=False, runtime_error=str(exc))

    reg_diffs: list[RegisterDiff] = []
    # Compara r0..lr (índices 0..14); pc solo marca el retorno centinela en Unicorn.
    for index in range(15):
        if actual_cpu.regs[index] != expected_cpu.regs[index]:
            reg_diffs.append(
                RegisterDiff(
                    name=_REGISTER_NAMES[index],
                    expected=expected_cpu.regs[index],
                    actual=actual_cpu.regs[index],
                )
            )
    for index in range(32):
        if actual_cpu.s[index] != expected_cpu.s[index]:
            reg_diffs.append(
                RegisterDiff(
                    name=f"s{index}",
                    expected=expected_cpu.s[index],
                    actual=actual_cpu.s[index],
                )
            )

    if check_flags:
        expected_flags = expected_cpu.cpsr & CPSR_NZCV_MASK
        actual_flags = actual_cpu.cpsr & CPSR_NZCV_MASK
        if actual_flags != expected_flags:
            reg_diffs.append(
                RegisterDiff(name="cpsr(NZCV)", expected=expected_flags, actual=actual_flags)
            )
        expected_fp_flags = expected_cpu.fpscr & CPSR_NZCV_MASK
        actual_fp_flags = actual_cpu.fpscr & CPSR_NZCV_MASK
        if actual_fp_flags != expected_fp_flags:
            reg_diffs.append(
                RegisterDiff(name="fpscr(NZCV)", expected=expected_fp_flags, actual=actual_fp_flags)
            )

    mem_diffs: list[MemoryDiff] = []
    total_mem_diffs = 0
    for offset, (exp_byte, act_byte) in enumerate(zip(expected_mem, actual_mem)):
        if exp_byte != act_byte:
            total_mem_diffs += 1
            if len(mem_diffs) < MAX_REPORTED_MEM_DIFFS:
                mem_diffs.append(
                    MemoryDiff(
                        address=snapshot.mem_base + offset,
                        expected=exp_byte,
                        actual=act_byte,
                    )
                )

    passed = not reg_diffs and total_mem_diffs == 0
    return VerificationResult(
        passed=passed,
        reg_diffs=reg_diffs,
        mem_diffs=mem_diffs,
        total_mem_diffs=total_mem_diffs,
    )


def save_snapshot(snapshot: Snapshot, base_path: str | Path) -> tuple[Path, Path]:
    """Guarda un snapshot en formato JSON (metadatos/registros) + .bin (RAM cruda).

    Decisión de formato: guardar el nombre relativo del .bin dentro del .json
    permite mover ambos archivos juntos entre carpetas sin romper la referencia.
    """
    base = Path(base_path)
    json_path = base.with_suffix(".json")
    bin_path = base.with_suffix(".bin")

    bin_path.write_bytes(snapshot.initial_mem)
    metadata = {
        "mode": snapshot.mode,
        "start_address": snapshot.start_address,
        "stop_address": snapshot.stop_address,
        "max_instructions": snapshot.max_instructions,
        "mem_base": snapshot.mem_base,
        "mem_file": bin_path.name,
        "regs": list(snapshot.initial_cpu.regs),
        "cpsr": snapshot.initial_cpu.cpsr,
        "s": list(snapshot.initial_cpu.s),
        "fpscr": snapshot.initial_cpu.fpscr,
        "tls": snapshot.initial_cpu.tls,
    }
    json_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return json_path, bin_path


def load_snapshot(json_path: str | Path) -> Snapshot:
    """Recarga un snapshot guardado con save_snapshot()."""
    path = Path(json_path)
    metadata = json.loads(path.read_text(encoding="utf-8"))
    bin_path = path.parent / metadata["mem_file"]
    return Snapshot(
        mode=metadata["mode"],
        start_address=metadata["start_address"],
        stop_address=metadata["stop_address"],
        max_instructions=metadata["max_instructions"],
        mem_base=metadata["mem_base"],
        initial_mem=bin_path.read_bytes(),
        initial_cpu=CpuState(
            regs=tuple(metadata["regs"]),
            cpsr=metadata["cpsr"],
            s=tuple(metadata.get("s", _ZERO_VFP_REGS)),
            fpscr=metadata.get("fpscr", 0),
            tls=metadata.get("tls", 0),
        ),
    )
