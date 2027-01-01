"""Traductor determinista inicial de funciones ARMv6 a código C portátil.

Decisión de proyecto: en Caronte la mayoría de las instrucciones estándar deben
traducirse de forma mecánica y exacta sin gastar llamadas al LLM. Este módulo
cubre en v1 el subconjunto de enteros, memoria y flujo interno más frecuente
medido en Fire Emblem Echoes, y reutiliza exactamente la firma C definida en
verifier.py (CaronteCpu + caronte_fn).

Regla de honestidad: nunca se omite ni adivina una instrucción desconocida. Si
una función contiene cualquier instrucción fuera de v1 (por ejemplo punto
flotante VFP, llamadas externas bl, saltos indirectos o svc), el resultado
marca fully_lifted=False y entrega la lista exacta de instrucciones pendientes
para ampliar el traductor o enviarlas al bucle CEGIS/MCP.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import struct

from capstone.arm import (
    ARM_CC_AL,
    ARM_CC_EQ,
    ARM_CC_GE,
    ARM_CC_GT,
    ARM_CC_HI,
    ARM_CC_HS,
    ARM_CC_INVALID,
    ARM_CC_LE,
    ARM_CC_LO,
    ARM_CC_LS,
    ARM_CC_LT,
    ARM_CC_MI,
    ARM_CC_NE,
    ARM_CC_PL,
    ARM_CC_VC,
    ARM_CC_VS,
    ARM_INS_ADC,
    ARM_INS_ADD,
    ARM_INS_ADR,
    ARM_INS_AND,
    ARM_INS_ASR,
    ARM_INS_B,
    ARM_INS_BIC,
    ARM_INS_BL,
    ARM_INS_BLX,
    ARM_INS_BX,
    ARM_INS_CLREX,
    ARM_INS_CMN,
    ARM_INS_CMP,
    ARM_INS_EOR,
    ARM_INS_FCONSTS,
    ARM_INS_FMSTAT,
    ARM_INS_HINT,
    ARM_INS_LDM,
    ARM_INS_LDMDA,
    ARM_INS_LDMDB,
    ARM_INS_LDMIB,
    ARM_INS_LDR,
    ARM_INS_LDRB,
    ARM_INS_LDRD,
    ARM_INS_LDREX,
    ARM_INS_LDRH,
    ARM_INS_LDRSB,
    ARM_INS_LDRSH,
    ARM_INS_LSL,
    ARM_INS_LSR,
    ARM_INS_MLA,
    ARM_INS_MOV,
    ARM_INS_MOVS,
    ARM_INS_MRC,
    ARM_INS_MUL,
    ARM_INS_MVN,
    ARM_INS_NOP,
    ARM_INS_ORR,
    ARM_INS_POP,
    ARM_INS_PUSH,
    ARM_INS_REV,
    ARM_INS_REV16,
    ARM_INS_ROR,
    ARM_INS_RSB,
    ARM_INS_SBC,
    ARM_INS_SMLAL,
    ARM_INS_SMULBB,
    ARM_INS_SMULL,
    ARM_INS_STM,
    ARM_INS_STMDA,
    ARM_INS_STMDB,
    ARM_INS_STMIB,
    ARM_INS_STR,
    ARM_INS_STRB,
    ARM_INS_STRD,
    ARM_INS_STREX,
    ARM_INS_STRH,
    ARM_INS_SUB,
    ARM_INS_SVC,
    ARM_INS_SXTB,
    ARM_INS_SXTH,
    ARM_INS_TEQ,
    ARM_INS_TST,
    ARM_INS_UMULL,
    ARM_INS_UQSUB8,
    ARM_INS_UXTB,
    ARM_INS_UXTH,
    ARM_INS_VABS,
    ARM_INS_VADD,
    ARM_INS_VCMP,
    ARM_INS_VCMPE,
    ARM_INS_VCVT,
    ARM_INS_VDIV,
    ARM_INS_VLDMIA,
    ARM_INS_VLDR,
    ARM_INS_VMLA,
    ARM_INS_VMLS,
    ARM_INS_VMOV,
    ARM_INS_VMRS,
    ARM_INS_VMUL,
    ARM_INS_VNEG,
    ARM_INS_VNMLS,
    ARM_INS_VPOP,
    ARM_INS_VPUSH,
    ARM_INS_VSQRT,
    ARM_INS_VSTMIA,
    ARM_INS_VSTR,
    ARM_INS_VSUB,
    ARM_OP_CIMM,
    ARM_OP_FP,
    ARM_OP_IMM,
    ARM_OP_MEM,
    ARM_OP_PIMM,
    ARM_OP_REG,
    ARM_REG_APSR_NZCV,
    ARM_REG_D0,
    ARM_REG_D15,
    ARM_REG_FP,
    ARM_REG_FPSCR,
    ARM_REG_IP,
    ARM_REG_LR,
    ARM_REG_PC,
    ARM_REG_R0,
    ARM_REG_R1,
    ARM_REG_R2,
    ARM_REG_R3,
    ARM_REG_R4,
    ARM_REG_R5,
    ARM_REG_R6,
    ARM_REG_R7,
    ARM_REG_R8,
    ARM_REG_R9,
    ARM_REG_R10,
    ARM_REG_R11,
    ARM_REG_R12,
    ARM_REG_S0,
    ARM_REG_S31,
    ARM_REG_SB,
    ARM_REG_SL,
    ARM_REG_SP,
    ARM_SFT_ASR,
    ARM_SFT_ASR_REG,
    ARM_SFT_INVALID,
    ARM_SFT_LSL,
    ARM_SFT_LSL_REG,
    ARM_SFT_LSR,
    ARM_SFT_LSR_REG,
    ARM_SFT_ROR,
    ARM_SFT_ROR_REG,
)

from caronte.disasm import CpuMode, DisasmError, create_disassembler, iter_instructions_from

# Mapeo explícito de IDs de registro de Capstone a índices 0..15 de CaronteCpu.
# Incluir alias (sb/sl/fp/ip) evita fallos según el nombre que elija el desensamblador.
_REG_TO_INDEX: dict[int, int] = {
    ARM_REG_R0: 0,
    ARM_REG_R1: 1,
    ARM_REG_R2: 2,
    ARM_REG_R3: 3,
    ARM_REG_R4: 4,
    ARM_REG_R5: 5,
    ARM_REG_R6: 6,
    ARM_REG_R7: 7,
    ARM_REG_R8: 8,
    ARM_REG_R9: 9,
    ARM_REG_SB: 9,
    ARM_REG_R10: 10,
    ARM_REG_SL: 10,
    ARM_REG_R11: 11,
    ARM_REG_FP: 11,
    ARM_REG_R12: 12,
    ARM_REG_IP: 12,
    ARM_REG_SP: 13,
    ARM_REG_LR: 14,
    ARM_REG_PC: 15,
}

_COND_EXPRESSIONS: dict[int, str] = {
    ARM_CC_EQ: "((cpu->cpsr >> 30) & 1u)",
    ARM_CC_NE: "(!((cpu->cpsr >> 30) & 1u))",
    ARM_CC_HS: "((cpu->cpsr >> 29) & 1u)",
    ARM_CC_LO: "(!((cpu->cpsr >> 29) & 1u))",
    ARM_CC_MI: "((cpu->cpsr >> 31) & 1u)",
    ARM_CC_PL: "(!((cpu->cpsr >> 31) & 1u))",
    ARM_CC_VS: "((cpu->cpsr >> 28) & 1u)",
    ARM_CC_VC: "(!((cpu->cpsr >> 28) & 1u))",
    ARM_CC_HI: "(((cpu->cpsr >> 29) & 1u) && !((cpu->cpsr >> 30) & 1u))",
    ARM_CC_LS: "(!((cpu->cpsr >> 29) & 1u) || ((cpu->cpsr >> 30) & 1u))",
    ARM_CC_GE: "(((cpu->cpsr >> 31) & 1u) == ((cpu->cpsr >> 28) & 1u))",
    ARM_CC_LT: "(((cpu->cpsr >> 31) & 1u) != ((cpu->cpsr >> 28) & 1u))",
    ARM_CC_GT: "(!((cpu->cpsr >> 30) & 1u) && (((cpu->cpsr >> 31) & 1u) == ((cpu->cpsr >> 28) & 1u)))",
    ARM_CC_LE: "(((cpu->cpsr >> 30) & 1u) || (((cpu->cpsr >> 31) & 1u) != ((cpu->cpsr >> 28) & 1u)))",
}

_MEMORY_LOAD_HELPERS: dict[int, str] = {
    ARM_INS_LDR: "caronte_read_u32",
    ARM_INS_LDRB: "caronte_read_u8",
    ARM_INS_LDRH: "caronte_read_u16",
    ARM_INS_LDRSB: "caronte_read_s8",
    ARM_INS_LDRSH: "caronte_read_s16",
}

_MEMORY_STORE_HELPERS: dict[int, str] = {
    ARM_INS_STR: "caronte_write_u32",
    ARM_INS_STRB: "caronte_write_u8",
    ARM_INS_STRH: "caronte_write_u16",
}

# Funciones auxiliares emitidas dentro del mismo archivo C generado para que
# el candidato compile por sí solo y no dependa de librerías ni cabeceras externas.
_C_RUNTIME_HELPERS = """\
static inline uint8_t caronte_read_u8(const uint8_t *mem, uint32_t base, uint32_t addr) {
    return mem[addr - base];
}
static inline uint32_t caronte_read_s8(const uint8_t *mem, uint32_t base, uint32_t addr) {
    return (uint32_t)(int32_t)(int8_t)mem[addr - base];
}
static inline uint32_t caronte_read_u16(const uint8_t *mem, uint32_t base, uint32_t addr) {
    uint32_t off = addr - base;
    return (uint32_t)mem[off] | ((uint32_t)mem[off + 1] << 8);
}
static inline uint32_t caronte_read_s16(const uint8_t *mem, uint32_t base, uint32_t addr) {
    return (uint32_t)(int32_t)(int16_t)caronte_read_u16(mem, base, addr);
}
static inline uint32_t caronte_read_u32(const uint8_t *mem, uint32_t base, uint32_t addr) {
    uint32_t off = addr - base;
    return (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1] << 8)
        | ((uint32_t)mem[off + 2] << 16)
        | ((uint32_t)mem[off + 3] << 24);
}
static inline void caronte_write_u8(uint8_t *mem, uint32_t base, uint32_t addr, uint32_t val) {
    mem[addr - base] = (uint8_t)(val & 0xFFu);
}
static inline void caronte_write_u16(uint8_t *mem, uint32_t base, uint32_t addr, uint32_t val) {
    uint32_t off = addr - base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1] = (uint8_t)((val >> 8) & 0xFFu);
}
static inline void caronte_write_u32(uint8_t *mem, uint32_t base, uint32_t addr, uint32_t val) {
    uint32_t off = addr - base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1] = (uint8_t)((val >> 8) & 0xFFu);
    mem[off + 2] = (uint8_t)((val >> 16) & 0xFFu);
    mem[off + 3] = (uint8_t)((val >> 24) & 0xFFu);
}
static inline uint32_t caronte_shift_val(uint32_t val, int type, uint32_t amount, uint32_t *carry_out) {
    if (amount == 0) return val;
    if (type == 1) { // LSL
        if (amount < 32) {
            *carry_out = (val >> (32 - amount)) & 1u;
            return val << amount;
        }
        *carry_out = (amount == 32) ? (val & 1u) : 0u;
        return 0u;
    }
    if (type == 2) { // LSR
        if (amount < 32) {
            *carry_out = (val >> (amount - 1)) & 1u;
            return val >> amount;
        }
        *carry_out = (amount == 32) ? ((val >> 31) & 1u) : 0u;
        return 0u;
    }
    if (type == 3) { // ASR
        if (amount < 32) {
            *carry_out = (val >> (amount - 1)) & 1u;
            return (uint32_t)((int32_t)val >> amount);
        }
        uint32_t sign = (val >> 31) & 1u;
        *carry_out = sign;
        return sign ? 0xFFFFFFFFu : 0u;
    }
    if (type == 4) { // ROR
        uint32_t r = amount & 31u;
        if (r == 0) {
            *carry_out = (val >> 31) & 1u;
            return val;
        }
        uint32_t res = (val >> r) | (val << (32 - r));
        *carry_out = (res >> 31) & 1u;
        return res;
    }
    return val;
}
static inline void caronte_set_nz(CaronteCpu *cpu, uint32_t val) {
    uint32_t cpsr = cpu->cpsr & ~0xC0000000u;
    if (val & 0x80000000u) cpsr |= 0x80000000u;
    if (val == 0u) cpsr |= 0x40000000u;
    cpu->cpsr = cpsr;
}
static inline void caronte_set_nzc(CaronteCpu *cpu, uint32_t val, uint32_t carry) {
    uint32_t cpsr = cpu->cpsr & ~0xE0000000u;
    if (val & 0x80000000u) cpsr |= 0x80000000u;
    if (val == 0u) cpsr |= 0x40000000u;
    if (carry) cpsr |= 0x20000000u;
    cpu->cpsr = cpsr;
}
static inline uint32_t caronte_add_flags(CaronteCpu *cpu, uint32_t a, uint32_t b) {
    uint64_t full = (uint64_t)a + (uint64_t)b;
    uint32_t res = (uint32_t)full;
    uint32_t cpsr = cpu->cpsr & ~0xF0000000u;
    if (res & 0x80000000u) cpsr |= 0x80000000u;
    if (res == 0u) cpsr |= 0x40000000u;
    if (full > 0xFFFFFFFFull) cpsr |= 0x20000000u;
    if ((~(a ^ b) & (a ^ res)) & 0x80000000u) cpsr |= 0x10000000u;
    cpu->cpsr = cpsr;
    return res;
}
static inline uint32_t caronte_sub_flags(CaronteCpu *cpu, uint32_t a, uint32_t b) {
    uint32_t res = a - b;
    uint32_t cpsr = cpu->cpsr & ~0xF0000000u;
    if (res & 0x80000000u) cpsr |= 0x80000000u;
    if (res == 0u) cpsr |= 0x40000000u;
    // En ARMv6, C=1 en SUB/CMP significa "sin préstamo" (a >= b sin signo).
    if (a >= b) cpsr |= 0x20000000u;
    if (((a ^ b) & (a ^ res)) & 0x80000000u) cpsr |= 0x10000000u;
    cpu->cpsr = cpsr;
    return res;
}
static inline float caronte_bits_to_f32(uint32_t bits) {
    float val;
    __builtin_memcpy(&val, &bits, 4);
    return val;
}
static inline uint32_t caronte_f32_to_bits(float val) {
    uint32_t bits;
    __builtin_memcpy(&bits, &val, 4);
    return bits;
}
static inline uint32_t caronte_f32_to_s32(float val) {
    // Reglas VFP de ARMv6: NaN->0 y saturación en los extremos de int32_t.
    if (val != val) return 0u;
    if (val >= 2147483648.0f) return 0x7FFFFFFFu;
    if (val <= -2147483648.0f) return 0x80000000u;
    return (uint32_t)(int32_t)val;
}
static inline uint32_t caronte_f32_to_u32(float val) {
    // Reglas VFP de ARMv6: NaN o negativo satura a 0; desborde satura a UINT32_MAX.
    if (val != val || val < 0.0f) return 0u;
    if (val >= 4294967296.0f) return 0xFFFFFFFFu;
    return (uint32_t)val;
}
static inline uint32_t caronte_adc_flags(CaronteCpu *cpu, uint32_t a, uint32_t b, uint32_t carry_in) {
    uint64_t full = (uint64_t)a + (uint64_t)b + (uint64_t)(carry_in & 1u);
    uint32_t res = (uint32_t)full;
    uint32_t cpsr = cpu->cpsr & ~0xF0000000u;
    if (res & 0x80000000u) cpsr |= 0x80000000u;
    if (res == 0u) cpsr |= 0x40000000u;
    if (full > 0xFFFFFFFFull) cpsr |= 0x20000000u;
    if ((~(a ^ b) & (a ^ res)) & 0x80000000u) cpsr |= 0x10000000u;
    cpu->cpsr = cpsr;
    return res;
}
static inline uint32_t caronte_sbc_flags(CaronteCpu *cpu, uint32_t a, uint32_t b, uint32_t carry_in) {
    // En ARMv6, SBC equivale a a + ~b + C (C=1 significa "sin préstamo").
    uint32_t nb = ~b;
    uint64_t full = (uint64_t)a + (uint64_t)nb + (uint64_t)(carry_in & 1u);
    uint32_t res = (uint32_t)full;
    uint32_t cpsr = cpu->cpsr & ~0xF0000000u;
    if (res & 0x80000000u) cpsr |= 0x80000000u;
    if (res == 0u) cpsr |= 0x40000000u;
    if (full > 0xFFFFFFFFull) cpsr |= 0x20000000u;
    if ((~(a ^ nb) & (a ^ res)) & 0x80000000u) cpsr |= 0x10000000u;
    cpu->cpsr = cpsr;
    return res;
}
static inline uint32_t caronte_uqsub8(uint32_t a, uint32_t b) {
    uint32_t out = 0u;
    for (int i = 0; i < 4; ++i) {
        int32_t diff = (int32_t)((a >> (i * 8)) & 0xFFu) - (int32_t)((b >> (i * 8)) & 0xFFu);
        if (diff > 0) out |= ((uint32_t)diff << (i * 8));
    }
    return out;
}
static inline void caronte_fcmp_flags(CaronteCpu *cpu, float a, float b) {
    uint32_t fpscr = cpu->fpscr & ~0xF0000000u;
    if (a != a || b != b) {
        fpscr |= 0x30000000u; // NaN / no ordenado: C=1, V=1
    } else if (a == b) {
        fpscr |= 0x60000000u; // Igual: Z=1, C=1
    } else if (a < b) {
        fpscr |= 0x80000000u; // Menor: N=1
    } else {
        fpscr |= 0x20000000u; // Mayor: C=1
    }
    cpu->fpscr = fpscr;
}
"""


class LifterError(Exception):
    """Error al validar el modo o los límites del bloque que se intenta traducir."""


@dataclass(frozen=True)
class UnsupportedInstruction:
    address: int
    mnemonic: str
    op_str: str
    reason: str


@dataclass(frozen=True)
class LiftResult:
    c_code: str
    fully_lifted: bool
    instruction_count: int
    unsupported: list[UnsupportedInstruction]


def _pc_value(insn_addr: int, mode: CpuMode = "arm") -> int:
    # En Thumbv6 las lecturas PC-relative truncan a múltiplo de 4 (Align(addr+4, 4));
    # en ARMv6 siempre equivalen a addr + 8.
    if mode == "thumb":
        return (insn_addr + 4) & ~3
    return insn_addr + 8


def _reg_expr(reg_id: int, insn_addr: int, mode: CpuMode = "arm") -> str | None:
    index = _REG_TO_INDEX.get(reg_id)
    if index is None:
        return None
    if index == 15:
        return f"0x{_pc_value(insn_addr, mode) & 0xFFFFFFFF:08X}u"
    return f"cpu->r[{index}]"


def _shift_code(shift_type: int) -> int | None:
    if shift_type in (ARM_SFT_LSL, ARM_SFT_LSL_REG):
        return 1
    if shift_type in (ARM_SFT_LSR, ARM_SFT_LSR_REG):
        return 2
    if shift_type in (ARM_SFT_ASR, ARM_SFT_ASR_REG):
        return 3
    if shift_type in (ARM_SFT_ROR, ARM_SFT_ROR_REG):
        return 4
    return None


def _operand_expr(op, insn_addr: int, mode: CpuMode = "arm") -> tuple[str, str] | None:
    """Devuelve (expresión_valor, expresión_carry) para un operando ARMv6/Thumb."""
    carry_init = "((cpu->cpsr >> 29) & 1u)"
    if op.type == ARM_OP_IMM:
        value = op.imm & 0xFFFFFFFF
        return f"0x{value:08X}u", carry_init

    if op.type == ARM_OP_REG:
        base = _reg_expr(op.reg, insn_addr, mode)
        if base is None:
            return None
        if op.shift.type == ARM_SFT_INVALID:
            return base, carry_init
        code = _shift_code(op.shift.type)
        if code is None:
            return None
        if op.shift.type in (ARM_SFT_LSL_REG, ARM_SFT_LSR_REG, ARM_SFT_ASR_REG, ARM_SFT_ROR_REG):
            shift_reg = _reg_expr(op.shift.value, insn_addr, mode)
            if shift_reg is None:
                return None
            amount_expr = f"({shift_reg} & 0xFFu)"
        else:
            amount_expr = f"{op.shift.value}u"
        return f"caronte_shift_val({base}, {code}, {amount_expr}, &_c)", "_c"

    return None


def _unsupported(insn, reason: str) -> UnsupportedInstruction:
    return UnsupportedInstruction(
        address=insn.address,
        mnemonic=insn.mnemonic,
        op_str=insn.op_str,
        reason=reason,
    )


_VFP_INSN_IDS = frozenset(
    {
        ARM_INS_VLDR,
        ARM_INS_VSTR,
        ARM_INS_VPUSH,
        ARM_INS_VPOP,
        ARM_INS_VLDMIA,
        ARM_INS_VSTMIA,
        ARM_INS_VMOV,
        ARM_INS_FCONSTS,
        ARM_INS_VCVT,
        ARM_INS_VADD,
        ARM_INS_VSUB,
        ARM_INS_VMUL,
        ARM_INS_VDIV,
        ARM_INS_VMLA,
        ARM_INS_VMLS,
        ARM_INS_VNMLS,
        ARM_INS_VABS,
        ARM_INS_VNEG,
        ARM_INS_VSQRT,
        ARM_INS_VCMP,
        ARM_INS_VCMPE,
        ARM_INS_FMSTAT,
        ARM_INS_VMRS,
    }
)


def _s_reg_index(reg_id: int) -> int | None:
    if ARM_REG_S0 <= reg_id <= ARM_REG_S31:
        return reg_id - ARM_REG_S0
    return None


def _d_reg_index(reg_id: int) -> int | None:
    if ARM_REG_D0 <= reg_id <= ARM_REG_D15:
        return reg_id - ARM_REG_D0
    return None


def _expand_vfp_reg_list(ops) -> list[int] | None:
    """Expande registros VFP (sN o dN) a índices lineales de cpu->s[0..31]."""
    indices: list[int] = []
    for op in ops:
        if op.type != ARM_OP_REG:
            return None
        s_idx = _s_reg_index(op.reg)
        if s_idx is not None:
            indices.append(s_idx)
            continue
        d_idx = _d_reg_index(op.reg)
        if d_idx is not None:
            indices.extend([d_idx * 2, d_idx * 2 + 1])
            continue
        return None
    return indices if indices else None


def _translate_vfp_instruction(insn) -> tuple[list[str] | None, UnsupportedInstruction | None]:
    """Traduce el subconjunto VFPv2 de 32 bits (y cargas/guardados de d0..d15).

    Decisión de diseño: trabajar con los bits crudos de cpu->s[32] y activar
    -ffp-contract=off al compilar. Efecto práctico: las operaciones f32 y las
    cargas/copias dN coinciden al bit con la unidad VFP de la 3DS.
    """
    ops = insn.operands
    addr = insn.address

    if insn.id in (ARM_INS_VLDR, ARM_INS_VSTR):
        if len(ops) != 2 or ops[0].type != ARM_OP_REG or ops[1].type != ARM_OP_MEM:
            return None, _unsupported(insn, "forma de vldr/vstr no soportada")
        mem_op = ops[1].mem
        base_expr = _reg_expr(mem_op.base, addr)
        if base_expr is None or mem_op.index:
            return None, _unsupported(insn, "dirección de vldr/vstr no soportada")
        s_idx = _s_reg_index(ops[0].reg)
        d_idx = _d_reg_index(ops[0].reg)
        if s_idx is None and d_idx is None:
            return None, _unsupported(insn, "registro VFP de vldr/vstr no soportado")
        addr_line = f"uint32_t _addr = {base_expr} + ({mem_op.disp}u);"
        if s_idx is not None:
            if insn.id == ARM_INS_VLDR:
                return [addr_line, f"cpu->s[{s_idx}] = caronte_read_u32(mem, mem_base, _addr);"], None
            return [addr_line, f"caronte_write_u32(mem, mem_base, _addr, cpu->s[{s_idx}]);"], None
        lo, hi = d_idx * 2, d_idx * 2 + 1
        if insn.id == ARM_INS_VLDR:
            return [
                addr_line,
                f"cpu->s[{lo}] = caronte_read_u32(mem, mem_base, _addr);",
                f"cpu->s[{hi}] = caronte_read_u32(mem, mem_base, _addr + 4u);",
            ], None
        return [
            addr_line,
            f"caronte_write_u32(mem, mem_base, _addr, cpu->s[{lo}]);",
            f"caronte_write_u32(mem, mem_base, _addr + 4u, cpu->s[{hi}]);",
        ], None

    if insn.id in (ARM_INS_VPUSH, ARM_INS_VPOP):
        s_indices = _expand_vfp_reg_list(ops)
        if s_indices is None:
            return None, _unsupported(insn, "lista de registros vpush/vpop no soportada")
        byte_count = 4 * len(s_indices)
        if insn.id == ARM_INS_VPUSH:
            lines = [f"uint32_t _sp = cpu->r[13] - {byte_count}u;"]
            for slot, s_idx in enumerate(s_indices):
                lines.append(f"caronte_write_u32(mem, mem_base, _sp + {slot * 4}u, cpu->s[{s_idx}]);")
            lines.append("cpu->r[13] = _sp;")
            return lines, None
        lines = ["uint32_t _sp = cpu->r[13];"]
        for slot, s_idx in enumerate(s_indices):
            lines.append(f"cpu->s[{s_idx}] = caronte_read_u32(mem, mem_base, _sp + {slot * 4}u);")
        lines.append(f"cpu->r[13] = _sp + {byte_count}u;")
        return lines, None

    if insn.id in (ARM_INS_VLDMIA, ARM_INS_VSTMIA):
        if len(ops) < 2 or ops[0].type != ARM_OP_REG:
            return None, _unsupported(insn, "forma de vldmia/vstmia no soportada")
        base_idx = _REG_TO_INDEX.get(ops[0].reg)
        s_indices = _expand_vfp_reg_list(ops[1:])
        if base_idx is None or base_idx == 15 or s_indices is None:
            return None, _unsupported(insn, "operandos de vldmia/vstmia no soportados")
        lines = [f"uint32_t _base = cpu->r[{base_idx}];"]
        for slot, s_idx in enumerate(s_indices):
            if insn.id == ARM_INS_VLDMIA:
                lines.append(f"cpu->s[{s_idx}] = caronte_read_u32(mem, mem_base, _base + {slot * 4}u);")
            else:
                lines.append(f"caronte_write_u32(mem, mem_base, _base + {slot * 4}u, cpu->s[{s_idx}]);")
        if insn.writeback:
            lines.append(f"cpu->r[{base_idx}] = _base + {4 * len(s_indices)}u;")
        return lines, None

    if insn.id == ARM_INS_FCONSTS:
        if len(ops) == 2 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_FP:
            s_idx = _s_reg_index(ops[0].reg)
            if s_idx is not None:
                bits = struct.unpack("<I", struct.pack("<f", ops[1].fp))[0]
                return [f"cpu->s[{s_idx}] = 0x{bits:08X}u;"], None
        return None, _unsupported(insn, "constante VFP no soportada")

    if insn.id == ARM_INS_VMOV:
        if len(ops) == 2 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_REG:
            dst_s, src_s = _s_reg_index(ops[0].reg), _s_reg_index(ops[1].reg)
            dst_r, src_r = _REG_TO_INDEX.get(ops[0].reg), _REG_TO_INDEX.get(ops[1].reg)
            dst_d, src_d = _d_reg_index(ops[0].reg), _d_reg_index(ops[1].reg)
            if dst_s is not None and src_s is not None:
                return [f"cpu->s[{dst_s}] = cpu->s[{src_s}];"], None
            if dst_s is not None and src_r is not None and src_r != 15:
                return [f"cpu->s[{dst_s}] = cpu->r[{src_r}];"], None
            if dst_r is not None and dst_r != 15 and src_s is not None:
                return [f"cpu->r[{dst_r}] = cpu->s[{src_s}];"], None
            if dst_d is not None and src_d is not None:
                return [
                    f"cpu->s[{dst_d * 2}] = cpu->s[{src_d * 2}];",
                    f"cpu->s[{dst_d * 2 + 1}] = cpu->s[{src_d * 2 + 1}];",
                ], None
        return None, _unsupported(insn, "variante de vmov no soportada")

    if insn.id == ARM_INS_VCVT:
        if len(ops) == 2 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_REG:
            dst_s, src_s = _s_reg_index(ops[0].reg), _s_reg_index(ops[1].reg)
            if dst_s is not None and src_s is not None:
                if ".f32.s32" in insn.mnemonic:
                    return [
                        f"float _f = (float)(int32_t)cpu->s[{src_s}];",
                        f"cpu->s[{dst_s}] = caronte_f32_to_bits(_f);",
                    ], None
                if ".s32.f32" in insn.mnemonic:
                    return [
                        f"float _f = caronte_bits_to_f32(cpu->s[{src_s}]);",
                        f"cpu->s[{dst_s}] = caronte_f32_to_s32(_f);",
                    ], None
                if ".f32.u32" in insn.mnemonic:
                    return [
                        f"float _f = (float)cpu->s[{src_s}];",
                        f"cpu->s[{dst_s}] = caronte_f32_to_bits(_f);",
                    ], None
                if ".u32.f32" in insn.mnemonic:
                    return [
                        f"float _f = caronte_bits_to_f32(cpu->s[{src_s}]);",
                        f"cpu->s[{dst_s}] = caronte_f32_to_u32(_f);",
                    ], None
        return None, _unsupported(insn, f"conversión '{insn.mnemonic}' aún no soportada")

    if insn.id in (ARM_INS_VADD, ARM_INS_VSUB, ARM_INS_VMUL, ARM_INS_VDIV, ARM_INS_VMLA, ARM_INS_VMLS, ARM_INS_VNMLS):
        if ".f32" in insn.mnemonic and len(ops) == 3 and all(op.type == ARM_OP_REG for op in ops):
            sd, sn, sm = _s_reg_index(ops[0].reg), _s_reg_index(ops[1].reg), _s_reg_index(ops[2].reg)
            if sd is not None and sn is not None and sm is not None:
                a = f"caronte_bits_to_f32(cpu->s[{sn}])"
                b = f"caronte_bits_to_f32(cpu->s[{sm}])"
                if insn.id in (ARM_INS_VMLA, ARM_INS_VMLS, ARM_INS_VNMLS):
                    acc = f"caronte_bits_to_f32(cpu->s[{sd}])"
                    if insn.id == ARM_INS_VNMLS:
                        # En ARMv6 VFPv2, vnmls.f32 calcula (sn * sm) - sd sin fusión FMA.
                        expr = f"(({a} * {b}) - {acc})"
                    else:
                        op_sign = "+" if insn.id == ARM_INS_VMLA else "-"
                        # En ARMv6 VFPv2, vmla/vmls.f32 acumulan el producto sin fusión FMA.
                        expr = f"({acc} {op_sign} ({a} * {b}))"
                else:
                    op_char = {
                        ARM_INS_VADD: "+",
                        ARM_INS_VSUB: "-",
                        ARM_INS_VMUL: "*",
                        ARM_INS_VDIV: "/",
                    }[insn.id]
                    expr = f"({a} {op_char} {b})"
                return [f"cpu->s[{sd}] = caronte_f32_to_bits({expr});"], None
        return None, _unsupported(insn, f"operación '{insn.mnemonic}' aún no soportada")

    if insn.id == ARM_INS_VSQRT:
        if ".f32" in insn.mnemonic and len(ops) == 2 and all(op.type == ARM_OP_REG for op in ops):
            sd, sm = _s_reg_index(ops[0].reg), _s_reg_index(ops[1].reg)
            if sd is not None and sm is not None:
                return [
                    f"cpu->s[{sd}] = caronte_f32_to_bits(__builtin_sqrtf(caronte_bits_to_f32(cpu->s[{sm}])));",
                ], None
        return None, _unsupported(insn, f"operación '{insn.mnemonic}' aún no soportada")

    if insn.id in (ARM_INS_VNEG, ARM_INS_VABS):
        if ".f32" in insn.mnemonic and len(ops) == 2 and all(op.type == ARM_OP_REG for op in ops):
            sd, sm = _s_reg_index(ops[0].reg), _s_reg_index(ops[1].reg)
            if sd is not None and sm is not None:
                # Operar solo sobre el bit de signo conserva exactamente -0.0 y NaN según IEEE-754.
                if insn.id == ARM_INS_VNEG:
                    return [f"cpu->s[{sd}] = cpu->s[{sm}] ^ 0x80000000u;"], None
                return [f"cpu->s[{sd}] = cpu->s[{sm}] & 0x7FFFFFFFu;"], None
        return None, _unsupported(insn, f"operación '{insn.mnemonic}' aún no soportada")

    if insn.id in (ARM_INS_VCMP, ARM_INS_VCMPE):
        if ".f32" in insn.mnemonic and len(ops) == 2 and ops[0].type == ARM_OP_REG:
            sd = _s_reg_index(ops[0].reg)
            if sd is not None:
                left = f"caronte_bits_to_f32(cpu->s[{sd}])"
                if ops[1].type == ARM_OP_REG:
                    sm = _s_reg_index(ops[1].reg)
                    if sm is not None:
                        return [f"caronte_fcmp_flags(cpu, {left}, caronte_bits_to_f32(cpu->s[{sm}]));"], None
                elif (ops[1].type == ARM_OP_IMM and ops[1].imm == 0) or (
                    ops[1].type == ARM_OP_FP and ops[1].fp == 0.0
                ):
                    return [f"caronte_fcmp_flags(cpu, {left}, 0.0f);"], None
        return None, _unsupported(insn, f"comparación '{insn.mnemonic}' aún no soportada")

    if insn.id == ARM_INS_FMSTAT or (
        insn.id == ARM_INS_VMRS
        and len(ops) == 2
        and ops[0].type == ARM_OP_REG
        and ops[0].reg == ARM_REG_APSR_NZCV
        and ops[1].type == ARM_OP_REG
        and ops[1].reg == ARM_REG_FPSCR
    ):
        return ["cpu->cpsr = (cpu->cpsr & ~0xF0000000u) | (cpu->fpscr & 0xF0000000u);"], None

    return None, _unsupported(insn, f"instrucción VFP '{insn.mnemonic}' aún no soportada")


def _translate_instruction(
    insn,
    func_start: int,
    func_end: int,
    labels_needed: set[int],
    known_functions: set[int] | None = None,
    visited_addresses: set[int] | None = None,
    allow_svc_hooks: bool = False,
    mode: CpuMode = "arm",
) -> tuple[list[str] | None, UnsupportedInstruction | None]:
    ops = insn.operands
    addr = insn.address

    if insn.id in _VFP_INSN_IDS:
        return _translate_vfp_instruction(insn)

    if insn.id == ARM_INS_ADR:
        if len(ops) == 2 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_IMM:
            rd_idx = _REG_TO_INDEX.get(ops[0].reg)
            if rd_idx is not None and rd_idx != 15:
                target = (_pc_value(addr, mode) + ops[1].imm) & 0xFFFFFFFF
                return [f"cpu->r[{rd_idx}] = 0x{target:08X}u;"], None
        return None, _unsupported(insn, "forma de adr no soportada")

    if insn.id == ARM_INS_NOP or (insn.id == ARM_INS_HINT and insn.mnemonic == "nop"):
        # En ARMv6, 0xE320F000 se decodifica como ARM_INS_HINT con mnemonic 'nop'.
        # Filtrar por mnemonic evita silenciar otros hints reales (como wfi/wfe).
        return ["/* nop */"], None

    if insn.id == ARM_INS_SVC:
        if len(ops) == 1 and ops[0].type == ARM_OP_IMM and allow_svc_hooks:
            svc_id = ops[0].imm & 0xFFFFFF
            # Delegar en un hook externo mantiene el código C desacoplado de Android
            # y del runtime HLE que implementará cada servicio de 3DS.
            return [f"caronte_svc(cpu, mem, mem_base, mem_size, 0x{svc_id:X}u);"], None
        return None, _unsupported(insn, "llamada al sistema svc requiere runtime HLE (allow_svc_hooks=True)")

    if insn.id == ARM_INS_CLREX:
        return ["cpu->exclusive_valid = 0u;"], None

    if insn.id == ARM_INS_LDREX:
        if len(ops) == 2 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_MEM:
            rt_idx = _REG_TO_INDEX.get(ops[0].reg)
            base_idx = _REG_TO_INDEX.get(ops[1].mem.base)
            if (
                rt_idx is not None and rt_idx != 15
                and base_idx is not None and base_idx != 15
                and not ops[1].mem.index and ops[1].mem.disp == 0
            ):
                return [
                    f"uint32_t _addr = cpu->r[{base_idx}];",
                    f"cpu->r[{rt_idx}] = caronte_read_u32(mem, mem_base, _addr);",
                    "cpu->exclusive_addr = _addr;",
                    "cpu->exclusive_valid = 1u;",
                ], None
        return None, _unsupported(insn, "forma de ldrex no soportada")

    if insn.id == ARM_INS_STREX:
        if (
            len(ops) == 3
            and ops[0].type == ARM_OP_REG
            and ops[1].type == ARM_OP_REG
            and ops[2].type == ARM_OP_MEM
        ):
            rd_idx = _REG_TO_INDEX.get(ops[0].reg)
            rt_idx = _REG_TO_INDEX.get(ops[1].reg)
            base_idx = _REG_TO_INDEX.get(ops[2].mem.base)
            if (
                rd_idx is not None and rd_idx != 15
                and rt_idx is not None and rt_idx != 15
                and base_idx is not None and base_idx != 15
                and not ops[2].mem.index and ops[2].mem.disp == 0
            ):
                # Modelo monohilo exacto frente a Unicorn; en Android multihilo este
                # paso deberá sustituirse por intercambio atómico sobre RAM compartida.
                return [
                    f"uint32_t _addr = cpu->r[{base_idx}];",
                    f"uint32_t _val = cpu->r[{rt_idx}];",
                    "if (cpu->exclusive_valid && cpu->exclusive_addr == _addr) {",
                    "    caronte_write_u32(mem, mem_base, _addr, _val);",
                    f"    cpu->r[{rd_idx}] = 0u;",
                    "} else {",
                    f"    cpu->r[{rd_idx}] = 1u;",
                    "}",
                    "cpu->exclusive_valid = 0u;",
                ], None
        return None, _unsupported(insn, "forma de strex no soportada")

    if insn.id == ARM_INS_MRC:
        # En 3DS, el único mrc usado habitualmente en código de juego es la lectura del puntero TLS
        # (TPIDRURO). Restringirlo evita inventar el efecto de otros registros de coprocesador del sistema.
        if (
            len(ops) == 6
            and ops[0].type == ARM_OP_PIMM and ops[0].imm == 15
            and ops[1].type == ARM_OP_IMM and ops[1].imm == 0
            and ops[2].type == ARM_OP_REG
            and ops[3].type == ARM_OP_CIMM and ops[3].imm == 13
            and ops[4].type == ARM_OP_CIMM and ops[4].imm == 0
            and ops[5].type == ARM_OP_IMM and ops[5].imm == 3
        ):
            rd_idx = _REG_TO_INDEX.get(ops[2].reg)
            if rd_idx is not None and rd_idx != 15:
                return [f"cpu->r[{rd_idx}] = cpu->tls;"], None
        return None, _unsupported(insn, f"instrucción mrc no soportada: {insn.op_str}")

    if insn.id in (ARM_INS_STM, ARM_INS_STMIB, ARM_INS_STMDA, ARM_INS_STMDB,
                   ARM_INS_LDM, ARM_INS_LDMIB, ARM_INS_LDMDA, ARM_INS_LDMDB):
        if insn.usermode:
            return None, _unsupported(insn, "stm/ldm con modo sistema (^) no soportado")
        if len(ops) < 2 or ops[0].type != ARM_OP_REG:
            return None, _unsupported(insn, "forma de stm/ldm no soportada")
        base_idx = _REG_TO_INDEX.get(ops[0].reg)
        reg_indices = [_REG_TO_INDEX.get(op.reg) for op in ops[1:] if op.type == ARM_OP_REG]
        if base_idx is None or base_idx == 15 or not reg_indices or any(idx is None for idx in reg_indices):
            return None, _unsupported(insn, "lista de registros stm/ldm no soportada")

        count = len(reg_indices)
        is_store = insn.id in (ARM_INS_STM, ARM_INS_STMIB, ARM_INS_STMDA, ARM_INS_STMDB)
        if insn.id in (ARM_INS_STM, ARM_INS_LDM):
            start_expr = f"cpu->r[{base_idx}]"
            next_base_expr = f"cpu->r[{base_idx}] + {4 * count}u"
        elif insn.id in (ARM_INS_STMIB, ARM_INS_LDMIB):
            start_expr = f"cpu->r[{base_idx}] + 4u"
            next_base_expr = f"cpu->r[{base_idx}] + {4 * count}u"
        elif insn.id in (ARM_INS_STMDA, ARM_INS_LDMDA):
            start_expr = f"cpu->r[{base_idx}] - {4 * (count - 1)}u"
            next_base_expr = f"cpu->r[{base_idx}] - {4 * count}u"
        else:
            start_expr = f"cpu->r[{base_idx}] - {4 * count}u"
            next_base_expr = f"cpu->r[{base_idx}] - {4 * count}u"

        lines = [
            f"uint32_t _base = {start_expr};",
            f"uint32_t _next_base = {next_base_expr};",
        ]
        returns = False
        for slot, idx in enumerate(reg_indices):
            if is_store:
                val_expr = f"0x{_pc_value(addr, mode) & 0xFFFFFFFF:08X}u" if idx == 15 else f"cpu->r[{idx}]"
                lines.append(f"caronte_write_u32(mem, mem_base, _base + {slot * 4}u, {val_expr});")
            elif idx == 15:
                # En ARMv6, cargar PC desde ldm equivale a retornar de la función.
                returns = True
            else:
                lines.append(f"cpu->r[{idx}] = caronte_read_u32(mem, mem_base, _base + {slot * 4}u);")
        if insn.writeback and (is_store or base_idx not in reg_indices):
            lines.append(f"cpu->r[{base_idx}] = _next_base;")
        if returns:
            lines.append("return;")
        return lines, None

    if insn.id in (ARM_INS_LDRD, ARM_INS_STRD):
        if len(ops) < 3 or ops[0].type != ARM_OP_REG or ops[1].type != ARM_OP_REG or ops[2].type != ARM_OP_MEM:
            return None, _unsupported(insn, "forma de ldrd/strd no soportada")
        rt_idx = _REG_TO_INDEX.get(ops[0].reg)
        rt2_idx = _REG_TO_INDEX.get(ops[1].reg)
        mem_op = ops[2].mem
        base_expr = _reg_expr(mem_op.base, addr)
        base_idx = _REG_TO_INDEX.get(mem_op.base)
        if rt_idx is None or rt2_idx is None or rt_idx == 15 or rt2_idx == 15 or base_expr is None or base_idx is None:
            return None, _unsupported(insn, "registros de ldrd/strd no soportados")

        if mem_op.index:
            idx_expr = _reg_expr(mem_op.index, addr)
            if idx_expr is None:
                return None, _unsupported(insn, "índice de ldrd/strd no soportado")
            op_sign = "-" if ops[2].subtracted else "+"
            addr_expr = f"({base_expr} {op_sign} {idx_expr})"
        else:
            addr_expr = f"({base_expr} + ({mem_op.disp}u))"

        lines = [f"uint32_t _addr = {addr_expr};"]
        post_indexed = len(ops) == 4
        if insn.id == ARM_INS_LDRD:
            lines.append("uint32_t _v0 = caronte_read_u32(mem, mem_base, _addr);")
            lines.append("uint32_t _v1 = caronte_read_u32(mem, mem_base, _addr + 4u);")
        else:
            lines.append(f"caronte_write_u32(mem, mem_base, _addr, cpu->r[{rt_idx}]);")
            lines.append(f"caronte_write_u32(mem, mem_base, _addr + 4u, cpu->r[{rt2_idx}]);")

        if post_indexed:
            post_op = _operand_expr(ops[3], addr)
            if post_op is None:
                return None, _unsupported(insn, "offset post-indexado en ldrd/strd no soportado")
            post_sign = "-" if ops[3].subtracted else "+"
            lines.append(f"cpu->r[{base_idx}] = {base_expr} {post_sign} {post_op[0]};")
        elif insn.writeback:
            lines.append(f"cpu->r[{base_idx}] = _addr;")

        if insn.id == ARM_INS_LDRD:
            lines.append(f"cpu->r[{rt_idx}] = _v0;")
            lines.append(f"cpu->r[{rt2_idx}] = _v1;")
        return lines, None

    if insn.id in (ARM_INS_MUL, ARM_INS_MLA):
        expected_ops = 3 if insn.id == ARM_INS_MUL else 4
        if len(ops) != expected_ops or any(op.type != ARM_OP_REG for op in ops):
            return None, _unsupported(insn, "forma de mul/mla no soportada")
        indices = [_REG_TO_INDEX.get(op.reg) for op in ops]
        if any(idx is None or idx == 15 for idx in indices):
            return None, _unsupported(insn, "registros de mul/mla no soportados")
        rd, rn, rm = indices[0], indices[1], indices[2]
        expr = f"(cpu->r[{rn}] * cpu->r[{rm}])"
        if insn.id == ARM_INS_MLA:
            ra = indices[3]
            expr = f"({expr} + cpu->r[{ra}])"
        lines = [f"uint32_t _res = {expr};", f"cpu->r[{rd}] = _res;"]
        if insn.update_flags:
            lines.append("caronte_set_nz(cpu, _res);")
        return lines, None

    if insn.id in (ARM_INS_UMULL, ARM_INS_SMULL):
        if len(ops) != 4 or any(op.type != ARM_OP_REG for op in ops):
            return None, _unsupported(insn, "forma de umull/smull no soportada")
        indices = [_REG_TO_INDEX.get(op.reg) for op in ops]
        if any(idx is None or idx == 15 for idx in indices):
            return None, _unsupported(insn, "registros de umull/smull no soportados")
        rdlo, rdhi, rn, rm = indices
        if insn.id == ARM_INS_UMULL:
            mul_expr = f"((uint64_t)cpu->r[{rn}] * (uint64_t)cpu->r[{rm}])"
        else:
            mul_expr = f"((uint64_t)((int64_t)(int32_t)cpu->r[{rn}] * (int64_t)(int32_t)cpu->r[{rm}]))"
        lines = [
            f"uint64_t _full = {mul_expr};",
            f"cpu->r[{rdlo}] = (uint32_t)(_full & 0xFFFFFFFFull);",
            f"cpu->r[{rdhi}] = (uint32_t)(_full >> 32);",
        ]
        if insn.update_flags:
            # En ARMv6, NZ de umull/smull provienen del resultado completo de 64 bits.
            lines.extend([
                "uint32_t _cpsr = cpu->cpsr & ~0xC0000000u;",
                "if (_full & 0x8000000000000000ull) _cpsr |= 0x80000000u;",
                "if (_full == 0ull) _cpsr |= 0x40000000u;",
                "cpu->cpsr = _cpsr;",
            ])
        return lines, None

    if insn.id == ARM_INS_SMLAL:
        if len(ops) != 4 or any(op.type != ARM_OP_REG for op in ops):
            return None, _unsupported(insn, "forma de smlal no soportada")
        indices = [_REG_TO_INDEX.get(op.reg) for op in ops]
        if any(idx is None or idx == 15 for idx in indices):
            return None, _unsupported(insn, "registros de smlal no soportados")
        rdlo, rdhi, rn, rm = indices
        lines = [
            f"uint64_t _acc = ((uint64_t)cpu->r[{rdhi}] << 32) | (uint64_t)cpu->r[{rdlo}];",
            f"uint64_t _prod = (uint64_t)((int64_t)(int32_t)cpu->r[{rn}] * (int64_t)(int32_t)cpu->r[{rm}]);",
            "uint64_t _full = _acc + _prod;",
            f"cpu->r[{rdlo}] = (uint32_t)(_full & 0xFFFFFFFFull);",
            f"cpu->r[{rdhi}] = (uint32_t)(_full >> 32);",
        ]
        if insn.update_flags:
            lines.extend([
                "uint32_t _cpsr = cpu->cpsr & ~0xC0000000u;",
                "if (_full & 0x8000000000000000ull) _cpsr |= 0x80000000u;",
                "if (_full == 0ull) _cpsr |= 0x40000000u;",
                "cpu->cpsr = _cpsr;",
            ])
        return lines, None

    if insn.id == ARM_INS_SMULBB:
        if len(ops) != 3 or any(op.type != ARM_OP_REG for op in ops):
            return None, _unsupported(insn, "forma de smulbb no soportada")
        indices = [_REG_TO_INDEX.get(op.reg) for op in ops]
        if any(idx is None or idx == 15 for idx in indices):
            return None, _unsupported(insn, "registros de smulbb no soportados")
        rd, rn, rm = indices
        return [
            f"int32_t _a = (int32_t)(int16_t)(cpu->r[{rn}] & 0xFFFFu);",
            f"int32_t _b = (int32_t)(int16_t)(cpu->r[{rm}] & 0xFFFFu);",
            f"cpu->r[{rd}] = (uint32_t)(_a * _b);",
        ], None

    if insn.id == ARM_INS_UQSUB8:
        if len(ops) != 3 or any(op.type != ARM_OP_REG for op in ops):
            return None, _unsupported(insn, "forma de uqsub8 no soportada")
        indices = [_REG_TO_INDEX.get(op.reg) for op in ops]
        if any(idx is None or idx == 15 for idx in indices):
            return None, _unsupported(insn, "registros de uqsub8 no soportados")
        rd, rn, rm = indices
        return [f"cpu->r[{rd}] = caronte_uqsub8(cpu->r[{rn}], cpu->r[{rm}]);"], None

    if insn.id in (ARM_INS_SXTB, ARM_INS_SXTH, ARM_INS_UXTB, ARM_INS_UXTH, ARM_INS_REV, ARM_INS_REV16):
        if len(ops) != 2 or ops[0].type != ARM_OP_REG:
            return None, _unsupported(insn, "forma de extensión/rev no soportada")
        rd_idx = _REG_TO_INDEX.get(ops[0].reg)
        src = _operand_expr(ops[1], addr, mode)
        if rd_idx is None or rd_idx == 15 or src is None:
            return None, _unsupported(insn, "operandos de extensión/rev no soportados")
        val_expr = src[0]
        expr_map = {
            ARM_INS_SXTB: "(uint32_t)(int32_t)(int8_t)(_v & 0xFFu)",
            ARM_INS_SXTH: "(uint32_t)(int32_t)(int16_t)(_v & 0xFFFFu)",
            ARM_INS_UXTB: "(_v & 0xFFu)",
            ARM_INS_UXTH: "(_v & 0xFFFFu)",
            ARM_INS_REV: "((_v >> 24) | ((_v >> 8) & 0xFF00u) | ((_v << 8) & 0xFF0000u) | (_v << 24))",
            ARM_INS_REV16: "(((_v >> 8) & 0x00FF00FFu) | ((_v << 8) & 0xFF00FF00u))",
        }
        return [
            "uint32_t _c = (cpu->cpsr >> 29) & 1u; (void)_c;",
            f"uint32_t _v = {val_expr};",
            f"cpu->r[{rd_idx}] = {expr_map[insn.id]};",
        ], None

    if insn.id == ARM_INS_BX:
        if len(ops) == 1 and ops[0].type == ARM_OP_REG and ops[0].reg == ARM_REG_LR:
            return ["return;"], None
        return None, _unsupported(insn, "salto indirecto bx no soportado en v1")

    if insn.id == ARM_INS_B:
        if len(ops) == 1 and ops[0].type == ARM_OP_IMM:
            target = ops[0].imm & 0xFFFFFFFF
            if known_functions is not None and target in known_functions and target != func_start:
                # Tail call: conserva el lr actual y delega en la otra función conocida.
                return [
                    f"fn_{target:08X}(cpu, mem, mem_base, mem_size);",
                    "return;",
                ], None
            if func_start <= target < func_end and (
                visited_addresses is None or target in visited_addresses
            ):
                labels_needed.add(target)
                return [f"goto L_{target:08X};"], None
            return None, _unsupported(insn, f"salto fuera de la función hacia 0x{target:08X}")
        return None, _unsupported(insn, "salto b no soportado")

    if insn.id in (ARM_INS_BL, ARM_INS_BLX):
        if len(ops) == 1 and ops[0].type == ARM_OP_IMM:
            target = ops[0].imm & 0xFFFFFFFF
            if known_functions is not None and target in known_functions:
                # En Thumb, lr conserva el bit 0 en 1 para indicar retorno en estado Thumb.
                ret_addr = (addr + insn.size) | (1 if mode == "thumb" else 0)
                return [
                    f"cpu->r[14] = 0x{ret_addr & 0xFFFFFFFF:08X}u;",
                    f"fn_{target:08X}(cpu, mem, mem_base, mem_size);",
                ], None
            return None, _unsupported(insn, f"llamada {insn.mnemonic} a destino desconocido 0x{target:08X}")
        return None, _unsupported(insn, f"llamada {insn.mnemonic} no soportada")

    if insn.id == ARM_INS_PUSH:
        reg_indices = [_REG_TO_INDEX.get(op.reg) for op in ops if op.type == ARM_OP_REG]
        if not reg_indices or any(idx is None for idx in reg_indices):
            return None, _unsupported(insn, "lista de registros push no soportada")
        lines = [f"uint32_t _sp = cpu->r[13] - {4 * len(reg_indices)}u;"]
        for slot, idx in enumerate(reg_indices):
            val_expr = f"0x{_pc_value(addr, mode) & 0xFFFFFFFF:08X}u" if idx == 15 else f"cpu->r[{idx}]"
            lines.append(f"caronte_write_u32(mem, mem_base, _sp + {slot * 4}u, {val_expr});")
        lines.append("cpu->r[13] = _sp;")
        return lines, None

    if insn.id == ARM_INS_POP:
        reg_indices = [_REG_TO_INDEX.get(op.reg) for op in ops if op.type == ARM_OP_REG]
        if not reg_indices or any(idx is None for idx in reg_indices):
            return None, _unsupported(insn, "lista de registros pop no soportada")
        lines = ["uint32_t _sp = cpu->r[13];"]
        returns = False
        for slot, idx in enumerate(reg_indices):
            if idx == 15:
                # Restaurar PC desde la pila equivale a retornar de la función.
                returns = True
                continue
            lines.append(f"cpu->r[{idx}] = caronte_read_u32(mem, mem_base, _sp + {slot * 4}u);")
        lines.append(f"cpu->r[13] = _sp + {4 * len(reg_indices)}u;")
        if returns:
            lines.append("return;")
        return lines, None

    if insn.id in _MEMORY_LOAD_HELPERS or insn.id in _MEMORY_STORE_HELPERS:
        if len(ops) < 2 or ops[0].type != ARM_OP_REG or ops[1].type != ARM_OP_MEM:
            return None, _unsupported(insn, "forma de acceso a memoria no soportada")
        rd_idx = _REG_TO_INDEX.get(ops[0].reg)
        if rd_idx is None or rd_idx == 15:
            return None, _unsupported(insn, "destino de memoria no soportado")
        mem_op = ops[1].mem
        base_expr = _reg_expr(mem_op.base, addr, mode)
        base_idx = _REG_TO_INDEX.get(mem_op.base)
        if base_expr is None or base_idx is None:
            return None, _unsupported(insn, "registro base de memoria no soportado")

        if mem_op.index:
            idx_expr = _reg_expr(mem_op.index, addr, mode)
            if idx_expr is None:
                return None, _unsupported(insn, "registro índice de memoria no soportado")
            shift_part = idx_expr
            if ops[1].shift.type != ARM_SFT_INVALID:
                code = _shift_code(ops[1].shift.type)
                if code is None:
                    return None, _unsupported(insn, "shift en acceso a memoria no soportado")
                shift_part = f"caronte_shift_val({idx_expr}, {code}, {ops[1].shift.value}u, &_c)"
            op_sign = "-" if ops[1].subtracted else "+"
            addr_expr = f"({base_expr} {op_sign} {shift_part})"
        else:
            addr_expr = f"({base_expr} + ({mem_op.disp}u))"

        lines = [
            "uint32_t _c = (cpu->cpsr >> 29) & 1u; (void)_c;",
            f"uint32_t _addr = {addr_expr};",
        ]
        # Post-indexado: en Capstone trae un tercer operando con el ajuste de base.
        post_indexed = len(ops) == 3
        if insn.id in _MEMORY_LOAD_HELPERS:
            helper = _MEMORY_LOAD_HELPERS[insn.id]
            lines.append(f"uint32_t _val = {helper}(mem, mem_base, _addr);")
        else:
            helper = _MEMORY_STORE_HELPERS[insn.id]
            lines.append(f"{helper}(mem, mem_base, _addr, cpu->r[{rd_idx}]);")

        if post_indexed:
            post_op = _operand_expr(ops[2], addr, mode)
            if post_op is None:
                return None, _unsupported(insn, "offset post-indexado no soportado")
            post_sign = "-" if ops[2].subtracted else "+"
            lines.append(f"cpu->r[{base_idx}] = {base_expr} {post_sign} {post_op[0]};")
        elif insn.writeback:
            lines.append(f"cpu->r[{base_idx}] = _addr;")

        if insn.id in _MEMORY_LOAD_HELPERS:
            lines.append(f"cpu->r[{rd_idx}] = _val;")
        return lines, None

    if insn.id in (ARM_INS_MOV, ARM_INS_MOVS, ARM_INS_MVN, ARM_INS_LSL, ARM_INS_LSR, ARM_INS_ASR, ARM_INS_ROR):
        if insn.id in (ARM_INS_LSL, ARM_INS_LSR, ARM_INS_ASR, ARM_INS_ROR):
            shift_code = {
                ARM_INS_LSL: 1,
                ARM_INS_LSR: 2,
                ARM_INS_ASR: 3,
                ARM_INS_ROR: 4,
            }[insn.id]
            if len(ops) == 3 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_REG:
                rd_idx = _REG_TO_INDEX.get(ops[0].reg)
                lhs = _reg_expr(ops[1].reg, addr, mode)
                if ops[2].type == ARM_OP_REG:
                    rhs = _reg_expr(ops[2].reg, addr, mode)
                    amt_expr = f"({rhs}) & 0xFFu" if rhs is not None else None
                elif ops[2].type == ARM_OP_IMM:
                    amt_expr = f"{ops[2].imm & 0xFF}u"
                else:
                    amt_expr = None
                if rd_idx is None or rd_idx == 15 or lhs is None or amt_expr is None:
                    return None, _unsupported(insn, "operando de shift de 3 operandos no soportado")
                lines = [
                    "uint32_t _c = (cpu->cpsr >> 29) & 1u; (void)_c;",
                    # En ARMv6/Thumb, un desplazamiento por registro usa únicamente el byte bajo (bits 7..0).
                    f"uint32_t _res = caronte_shift_val({lhs}, {shift_code}, {amt_expr}, &_c);",
                    f"cpu->r[{rd_idx}] = _res;",
                ]
                if insn.update_flags:
                    lines.append("caronte_set_nzc(cpu, _res, _c);")
                return lines, None
            if len(ops) == 2 and ops[0].type == ARM_OP_REG and mode == "thumb":
                rd_idx = _REG_TO_INDEX.get(ops[0].reg)
                lhs = _reg_expr(ops[0].reg, addr, mode)
                if ops[1].type == ARM_OP_REG:
                    rhs = _reg_expr(ops[1].reg, addr, mode)
                    amt_expr = f"({rhs}) & 0xFFu" if rhs is not None else None
                elif ops[1].type == ARM_OP_IMM:
                    amt_expr = f"{ops[1].imm & 0xFF}u"
                else:
                    amt_expr = None
                if rd_idx is None or rd_idx == 15 or lhs is None or amt_expr is None:
                    return None, _unsupported(insn, "operando de shift Thumb no soportado")
                lines = [
                    "uint32_t _c = (cpu->cpsr >> 29) & 1u; (void)_c;",
                    f"uint32_t _res = caronte_shift_val({lhs}, {shift_code}, {amt_expr}, &_c);",
                    f"cpu->r[{rd_idx}] = _res;",
                ]
                if insn.update_flags:
                    lines.append("caronte_set_nzc(cpu, _res, _c);")
                return lines, None
        if len(ops) != 2 or ops[0].type != ARM_OP_REG:
            return None, _unsupported(insn, "forma de mov/shift no soportada")
        rd_idx = _REG_TO_INDEX.get(ops[0].reg)
        src = _operand_expr(ops[1], addr, mode)
        if rd_idx is None or rd_idx == 15 or src is None:
            return None, _unsupported(insn, "operando de mov/shift no soportado")
        val_expr, carry_expr = src
        lines = [
            "uint32_t _c = (cpu->cpsr >> 29) & 1u; (void)_c;",
            f"uint32_t _res = {'~(' + val_expr + ')' if insn.id == ARM_INS_MVN else val_expr};",
            f"cpu->r[{rd_idx}] = _res;",
        ]
        if insn.update_flags:
            lines.append(f"caronte_set_nzc(cpu, _res, {carry_expr});")
        return lines, None

    if insn.id in (ARM_INS_CMP, ARM_INS_CMN, ARM_INS_TST, ARM_INS_TEQ):
        if len(ops) != 2 or ops[0].type != ARM_OP_REG:
            return None, _unsupported(insn, "forma de comparación no soportada")
        lhs = _reg_expr(ops[0].reg, addr, mode)
        rhs = _operand_expr(ops[1], addr, mode)
        if lhs is None or rhs is None:
            return None, _unsupported(insn, "operando de comparación no soportado")
        rhs_val, rhs_carry = rhs
        lines = ["uint32_t _c = (cpu->cpsr >> 29) & 1u; (void)_c;"]
        if insn.id == ARM_INS_CMP:
            lines.append(f"(void)caronte_sub_flags(cpu, {lhs}, {rhs_val});")
        elif insn.id == ARM_INS_CMN:
            lines.append(f"(void)caronte_add_flags(cpu, {lhs}, {rhs_val});")
        elif insn.id == ARM_INS_TST:
            lines.append(f"caronte_set_nzc(cpu, {lhs} & {rhs_val}, {rhs_carry});")
        else:
            lines.append(f"caronte_set_nzc(cpu, {lhs} ^ {rhs_val}, {rhs_carry});")
        return lines, None

    if insn.id in (
        ARM_INS_ADD,
        ARM_INS_ADC,
        ARM_INS_SUB,
        ARM_INS_SBC,
        ARM_INS_RSB,
        ARM_INS_AND,
        ARM_INS_ORR,
        ARM_INS_EOR,
        ARM_INS_BIC,
    ):
        if len(ops) == 3 and ops[0].type == ARM_OP_REG and ops[1].type == ARM_OP_REG:
            rd_idx = _REG_TO_INDEX.get(ops[0].reg)
            lhs = _reg_expr(ops[1].reg, addr, mode)
            rhs = _operand_expr(ops[2], addr, mode)
        elif len(ops) == 2 and ops[0].type == ARM_OP_REG:
            # En Thumb, Capstone emite formas de 2 operandos (p. ej. subs r0, #1 o orrs r0, r1).
            rd_idx = _REG_TO_INDEX.get(ops[0].reg)
            lhs = _reg_expr(ops[0].reg, addr, mode)
            rhs = _operand_expr(ops[1], addr, mode)
        else:
            return None, _unsupported(insn, "forma aritmética/lógica no soportada")
        if rd_idx is None or rd_idx == 15 or lhs is None or rhs is None:
            return None, _unsupported(insn, "operando aritmético/lógico no soportado")
        rhs_val, rhs_carry = rhs
        lines = [
            "uint32_t _carry_in = (cpu->cpsr >> 29) & 1u; (void)_carry_in;",
            "uint32_t _c = _carry_in; (void)_c;",
        ]
        if insn.id == ARM_INS_ADD:
            expr = f"caronte_add_flags(cpu, {lhs}, {rhs_val})" if insn.update_flags else f"({lhs} + {rhs_val})"
        elif insn.id == ARM_INS_ADC:
            # En Capstone 5.0.7, update_flags vale True incluso para 'adc' sin 's'.
            # Comprobar el mnemónico evita corromper las banderas NZCV en sumas normales con acarreo.
            sets_flags = insn.mnemonic.startswith("adcs")
            expr = (
                f"caronte_adc_flags(cpu, {lhs}, {rhs_val}, _carry_in)"
                if sets_flags
                else f"({lhs} + {rhs_val} + _carry_in)"
            )
        elif insn.id == ARM_INS_SBC:
            # Mismo fallo de Capstone 5.0.7: 'sbc' sin 's' también reporta update_flags=True.
            sets_flags = insn.mnemonic.startswith("sbcs")
            expr = (
                f"caronte_sbc_flags(cpu, {lhs}, {rhs_val}, _carry_in)"
                if sets_flags
                else f"({lhs} + ~({rhs_val}) + _carry_in)"
            )
        elif insn.id == ARM_INS_SUB:
            expr = f"caronte_sub_flags(cpu, {lhs}, {rhs_val})" if insn.update_flags else f"({lhs} - {rhs_val})"
        elif insn.id == ARM_INS_RSB:
            expr = f"caronte_sub_flags(cpu, {rhs_val}, {lhs})" if insn.update_flags else f"({rhs_val} - {lhs})"
        else:
            op_map = {
                ARM_INS_AND: f"({lhs} & {rhs_val})",
                ARM_INS_ORR: f"({lhs} | {rhs_val})",
                ARM_INS_EOR: f"({lhs} ^ {rhs_val})",
                ARM_INS_BIC: f"({lhs} & ~({rhs_val}))",
            }
            expr = op_map[insn.id]
        lines.append(f"uint32_t _res = {expr};")
        lines.append(f"cpu->r[{rd_idx}] = _res;")
        if insn.update_flags and insn.id in (ARM_INS_AND, ARM_INS_ORR, ARM_INS_EOR, ARM_INS_BIC):
            lines.append(f"caronte_set_nzc(cpu, _res, {rhs_carry});")
        return lines, None

    return None, _unsupported(insn, f"instrucción '{insn.mnemonic}' aún no soportada en lifter v1")


def _detect_switch_table(
    prev_insn,
    insn,
    code: bytes,
    base_address: int,
    start_address: int,
    end_address: int,
) -> tuple[int, list[int]] | None:
    """Reconoce tablas switch ARMv6: cmp rX, #N ; ldrlo pc, [pc, rX, lsl #2].

    Decisión de diseño: validar que el límite superior N sea razonable y que cada
    puntero apunte dentro del rango de la función (fuera de la propia tabla)
    evita confundir cargas indirectas arbitrarias con tablas switch.
    """
    if prev_insn is None or prev_insn.address + 4 != insn.address:
        return None
    if prev_insn.id != ARM_INS_CMP or prev_insn.cc not in (ARM_CC_AL, ARM_CC_INVALID):
        return None
    if len(prev_insn.operands) != 2:
        return None
    cmp_reg_op, cmp_imm_op = prev_insn.operands
    if cmp_reg_op.type != ARM_OP_REG or cmp_imm_op.type != ARM_OP_IMM:
        return None
    case_count = cmp_imm_op.imm
    if not (1 <= case_count <= 256):
        return None

    if insn.id != ARM_INS_LDR or insn.cc != ARM_CC_LO or len(insn.operands) != 2:
        return None
    dst_op, mem_op = insn.operands
    if dst_op.type != ARM_OP_REG or dst_op.reg != ARM_REG_PC or mem_op.type != ARM_OP_MEM:
        return None
    mem = mem_op.mem
    if (
        mem.base != ARM_REG_PC
        or mem.index != cmp_reg_op.reg
        or mem_op.subtracted
        or mem.disp != 0
        or mem_op.shift.type != ARM_SFT_LSL
        or mem_op.shift.value != 2
    ):
        return None

    reg_idx = _REG_TO_INDEX.get(cmp_reg_op.reg)
    if reg_idx is None or reg_idx == 15:
        return None

    table_addr = insn.address + 8
    table_off = table_addr - base_address
    table_end = table_addr + case_count * 4
    if table_off < 0 or table_off + case_count * 4 > len(code):
        return None

    targets: list[int] = []
    for i in range(case_count):
        target = int.from_bytes(code[table_off + i * 4 : table_off + (i + 1) * 4], "little")
        if (target & 3) != 0 or not (start_address <= target < end_address):
            return None
        if table_addr <= target < table_end:
            return None
        targets.append(target)
    return reg_idx, targets


def _collect_reachable_function_instructions(
    code: bytes,
    base_address: int,
    start_address: int,
    end_address: int,
    known_functions: set[int] | None = None,
    switch_tables: dict[int, tuple[int, list[int]]] | None = None,
    mode: CpuMode = "arm",
) -> list:
    """Recorre solo las instrucciones alcanzables dentro del rango de la función.

    Decisión de diseño: detener el recorrido en retornos incondicionales y no
    cruzar hacia otra función conocida (tail call) evita mezclar literal pools
    ni fusionar funciones vecinas en el modo multi-función.
    """
    disassembler = create_disassembler(mode, skipdata=False)
    visited: dict[int, object] = {}
    queue: deque[int] = deque([start_address])
    queued: set[int] = {start_address}

    while queue:
        block_start = queue.popleft()
        prev_insn = None
        for insn in iter_instructions_from(disassembler, code, base_address, block_start, end_address):
            if insn.address in visited:
                break
            visited[insn.address] = insn

            unconditional = insn.cc in (ARM_CC_AL, ARM_CC_INVALID)
            stop = False
            sw = (
                _detect_switch_table(prev_insn, insn, code, base_address, start_address, end_address)
                if mode == "arm"
                else None
            )
            if sw is not None:
                if switch_tables is not None:
                    switch_tables[insn.address] = sw
                for target in sw[1]:
                    if target not in queued:
                        queued.add(target)
                        queue.append(target)
            elif insn.id == ARM_INS_B and insn.operands and insn.operands[0].type == ARM_OP_IMM:
                target = insn.operands[0].imm & 0xFFFFFFFF
                is_tail_call = (
                    known_functions is not None
                    and target in known_functions
                    and target != start_address
                )
                if not is_tail_call and start_address <= target < end_address and target not in queued:
                    queued.add(target)
                    queue.append(target)
                if unconditional:
                    stop = True
            elif insn.id == ARM_INS_BX and unconditional:
                stop = True
            elif insn.id in (ARM_INS_POP, ARM_INS_LDM, ARM_INS_LDMIB, ARM_INS_LDMDA, ARM_INS_LDMDB) and unconditional:
                if any(op.type == ARM_OP_REG and op.reg == ARM_REG_PC for op in insn.operands):
                    stop = True

            prev_insn = insn
            if stop:
                break

    return [visited[addr] for addr in sorted(visited)]


# Alias público para que recompiler.py incluya los helpers una sola vez por archivo C.
C_RUNTIME_HELPERS = _C_RUNTIME_HELPERS


def lift_function(
    code: bytes,
    base_address: int,
    start_address: int,
    size: int | None,
    mode: CpuMode = "arm",
    *,
    func_name: str = "caronte_fn",
    known_functions: set[int] | None = None,
    include_helpers: bool = True,
    allow_svc_hooks: bool = False,
) -> LiftResult:
    """Traduce una función ARMv6 o Thumb a C compatible con verifier.py.

    Si size es None, recorre hasta los retornos reales dentro de todo '.code'
    (sin cortes artificiales de ventana). Efecto práctico: permite traducir
    funciones completas de cualquier tamaño en modo multi-función.
    """
    if mode not in ("arm", "thumb"):
        raise LifterError(
            f"Modo inválido para el traductor determinista: '{mode}' (se esperaba 'arm' o 'thumb')."
        )
    if start_address < base_address:
        raise LifterError(
            f"La dirección inicial 0x{start_address:08X} es menor que la base 0x{base_address:08X}."
        )
    if size is None:
        effective_size = len(code) - (start_address - base_address)
    else:
        effective_size = size
    if effective_size <= 0:
        raise LifterError(f"El tamaño de la función debe ser positivo (se recibió {effective_size}).")
    if (start_address - base_address) + effective_size > len(code):
        raise LifterError("El rango de la función excede los bytes disponibles de '.code'.")

    end_address = start_address + effective_size
    switch_tables: dict[int, tuple[int, list[int]]] = {}
    try:
        insns = _collect_reachable_function_instructions(
            code,
            base_address,
            start_address,
            end_address,
            known_functions=known_functions,
            switch_tables=switch_tables,
            mode=mode,
        )
    except DisasmError as exc:
        raise LifterError(str(exc)) from exc

    visited_addresses = {insn.address for insn in insns}
    labels_needed: set[int] = set()
    unsupported: list[UnsupportedInstruction] = []
    emitted: list[tuple[int, str, list[str]]] = []

    for insn in insns:
        if insn.address in switch_tables:
            reg_idx, targets = switch_tables[insn.address]
            if all(t in visited_addresses for t in targets):
                body_lines = [f"switch (cpu->r[{reg_idx}]) {{"]
                for case_idx, target in enumerate(targets):
                    labels_needed.add(target)
                    body_lines.append(f"    case {case_idx}u: goto L_{target:08X};")
                body_lines.append("    default: break;")
                body_lines.append("}")
                error = None
            else:
                body_lines = None
                error = _unsupported(insn, "tabla switch con destino no alcanzado")
        else:
            body_lines, error = _translate_instruction(
                insn,
                start_address,
                end_address,
                labels_needed,
                known_functions=known_functions,
                visited_addresses=visited_addresses,
                allow_svc_hooks=allow_svc_hooks,
                mode=mode,
            )
        if error is not None:
            unsupported.append(error)
            emitted.append((insn.address, f"{insn.mnemonic} {insn.op_str}", [f"/* UNSUPPORTED: {error.reason} */"]))
            continue

        assert body_lines is not None
        if insn.cc in (ARM_CC_AL, ARM_CC_INVALID):
            wrapped = ["{", *[f"    {line}" for line in body_lines], "}"]
        else:
            cond = _COND_EXPRESSIONS.get(insn.cc)
            if cond is None:
                err = _unsupported(insn, f"condición ARM {insn.cc} no soportada")
                unsupported.append(err)
                emitted.append((insn.address, f"{insn.mnemonic} {insn.op_str}", [f"/* UNSUPPORTED: {err.reason} */"]))
                continue
            wrapped = [f"if ({cond}) {{", *[f"    {line}" for line in body_lines], "}"]
        emitted.append((insn.address, f"{insn.mnemonic} {insn.op_str}", wrapped))

    c_lines: list[str] = []
    if include_helpers:
        c_lines.append(_C_RUNTIME_HELPERS)
    c_lines.extend([
        f"void {func_name}(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {{",
        "    (void)mem_size;",
    ])
    for addr, asm_text, block_lines in emitted:
        if addr in labels_needed:
            c_lines.append(f"L_{addr:08X}:;")
        c_lines.append(f"    /* 0x{addr:08X}: {asm_text} */")
        for line in block_lines:
            c_lines.append(f"    {line}")
    c_lines.append("}")

    return LiftResult(
        c_code="\n".join(c_lines) + "\n",
        fully_lifted=(len(unsupported) == 0),
        instruction_count=len(insns),
        unsupported=unsupported,
    )
