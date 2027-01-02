"""Intérprete de referencia y traductor GLSL ES 3.00 para vertex shaders PICA200.

Decisión de proyecto: antes de llevar shaders de 3DS a Android (OpenGL ES 3 /
Vulkan), Caronte necesita dos piezas desacopladas del emulador:
1. Un intérprete de referencia en Python que reproduzca las reglas reales de
   PICA200 (mul/mad sin fusión FMA, inf*0=0, rcp/rsq sin -0 y direccionamiento
   relativo con límite en c95) para servir como oráculo matemático.
2. Un traductor determinista a GLSL ES 3.00 legible y autocontenido.

Regla de honestidad: los geometry shaders (emit/setemit), opcodes desconocidos
o saltos no estructurados se rechazan con ShaderTranslateError en vez de emitir
GLSL incompleto o incorrecto.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re

from caronte.pica_shader import PicaInstruction, ShaderEntry, ShaderLibrary, disassemble_dvle

_OPERAND_RE = re.compile(
    r"^(?P<neg>-)?(?P<bank>[vro])(?P<idx>\d+)(?:\.(?P<swz>[xyzw]{4}))?$"
    r"|^(?P<cneg>-)?c(?P<cidx>\d+)(?:\[(?P<areg>a0\.x|a0\.y|aL)\])?(?:\.(?P<cswz>[xyzw]{4}))?$"
)
_COMPONENT_INDEX = {"x": 0, "y": 1, "z": 2, "w": 3}
_UNSUPPORTED_CONTROL_FLOW = frozenset(
    {"jmpc", "jmpu", "ifu", "callu", "callc", "loop", "break", "breakc", "emit", "setemit"}
)
_MAX_CALL_DEPTH = 16


class ShaderTranslateError(ValueError):
    """Error lanzado cuando un shader usa características aún no soportadas."""


@dataclass(frozen=True)
class _ParsedOperand:
    bank: str  # "v" | "r" | "o" | "c"
    index: int
    negate: bool
    swizzle: str  # 4 chars from xyzw
    addr_reg: str | None = None


@dataclass
class PicaVmState:
    inputs: list[tuple[float, float, float, float]] = field(
        default_factory=lambda: [(0.0, 0.0, 0.0, 0.0)] * 16
    )
    consts: list[tuple[float, float, float, float]] = field(
        default_factory=lambda: [(0.0, 0.0, 0.0, 0.0)] * 96
    )
    temps: list[tuple[float, float, float, float]] = field(
        default_factory=lambda: [(0.0, 0.0, 0.0, 0.0)] * 16
    )
    outputs: list[tuple[float, float, float, float]] = field(
        default_factory=lambda: [(0.0, 0.0, 0.0, 0.0)] * 16
    )
    a0: list[int] = field(default_factory=lambda: [0, 0])
    aL: int = 0
    cmp_x: bool = False
    cmp_y: bool = False


def _parse_operand(text: str) -> _ParsedOperand:
    match = _OPERAND_RE.match(text)
    if not match:
        raise ShaderTranslateError(f"Operando PICA200 no reconocido: '{text}'")
    if match.group("bank") is not None:
        return _ParsedOperand(
            bank=match.group("bank"),
            index=int(match.group("idx")),
            negate=bool(match.group("neg")),
            swizzle=match.group("swz") or "xyzw",
        )
    return _ParsedOperand(
        bank="c",
        index=int(match.group("cidx")),
        negate=bool(match.group("cneg")),
        swizzle=match.group("cswz") or "xyzw",
        addr_reg=match.group("areg"),
    )


def _pica_mul(a: float, b: float) -> float:
    # Según 3dbrew, en PICA200 inf * 0 = 0 (mientras que NaN * 0 sigue siendo NaN).
    if math.isinf(a) and b == 0.0:
        return 0.0
    if math.isinf(b) and a == 0.0:
        return 0.0
    return a * b


def _pica_rcp(x: float) -> float:
    if math.isnan(x):
        return math.nan
    if x == 0.0:
        return math.inf
    if math.isinf(x):
        return 0.0
    return 1.0 / x


def _pica_rsq(x: float) -> float:
    if math.isnan(x) or x < 0.0:
        return math.nan
    if x == 0.0:
        return math.inf
    if math.isinf(x):
        return 0.0
    return 1.0 / math.sqrt(x)


def _pica_min(a: float, b: float) -> float:
    # Regla de 3dbrew/GLSL: si el primer operando es NaN devuelve b; si el segundo es NaN devuelve NaN.
    return a if a < b else b


def _pica_max(a: float, b: float) -> float:
    return a if a > b else b


def _pica_trunc_int(x: float) -> int:
    if math.isnan(x) or math.isinf(x):
        return 0
    return int(x)


def _read_const_vec(state: PicaVmState, base: int, addr_reg: str | None) -> tuple[float, float, float, float]:
    offset = 0
    if addr_reg == "a0.x":
        offset = state.a0[0]
    elif addr_reg == "a0.y":
        offset = state.a0[1]
    elif addr_reg == "aL":
        offset = state.aL
    # Regla de 3dbrew: desplazamientos fuera de [-128, 127] se ignoran y el índice > 95 lee (1,1,1,1).
    if offset < -128 or offset > 127:
        offset = 0
    idx = (base + offset) & 0x7F
    if idx > 95:
        return (1.0, 1.0, 1.0, 1.0)
    return state.consts[idx]


def _read_operand(state: PicaVmState, op: _ParsedOperand) -> tuple[float, float, float, float]:
    if op.bank == "v":
        vec = state.inputs[op.index]
    elif op.bank == "r":
        vec = state.temps[op.index]
    elif op.bank == "o":
        vec = state.outputs[op.index]
    else:
        vec = _read_const_vec(state, op.index, op.addr_reg)
    swizzled = [vec[_COMPONENT_INDEX[ch]] for ch in op.swizzle]
    if op.negate:
        swizzled = [-v for v in swizzled]
    return (swizzled[0], swizzled[1], swizzled[2], swizzled[3])


def _write_dst(
    state: PicaVmState,
    dst: str,
    dst_mask: str,
    value: tuple[float, float, float, float],
) -> None:
    bank, idx_str = dst[0], dst[1:]
    idx = int(idx_str)
    target = state.outputs if bank == "o" else state.temps
    current = list(target[idx])
    for ch in dst_mask:
        pos = _COMPONENT_INDEX[ch]
        current[pos] = value[pos]
    target[idx] = (current[0], current[1], current[2], current[3])


def _eval_cmp(op: str, a: float, b: float) -> bool:
    if op == "eq":
        return a == b
    if op == "ne":
        return a != b
    if op == "lt":
        return a < b
    if op == "le":
        return a <= b
    if op == "gt":
        return a > b
    if op == "ge":
        return a >= b
    if op == "lg":
        return (a < b) or (a > b)
    if op == "or":
        return (a <= b) or (a >= b)
    raise ShaderTranslateError(f"Comparador PICA200 desconocido: '{op}'")


def _eval_cond(ins: PicaInstruction, state: PicaVmState) -> bool:
    mx = state.cmp_x == bool(ins.ref_x)
    my = state.cmp_y == bool(ins.ref_y)
    if ins.cond_op == "or":
        return mx or my
    if ins.cond_op == "and":
        return mx and my
    if ins.cond_op == "x":
        return mx
    return my


def _validate_vertex_entry(entry: ShaderEntry, instructions: list[PicaInstruction]) -> None:
    if entry.shader_type != "vertex":
        raise ShaderTranslateError(
            f"Solo se soportan vertex shaders por ahora (tipo='{entry.shader_type}')"
        )
    for pc, ins in enumerate(instructions):
        if ins.mnemonic == "unknown":
            raise ShaderTranslateError(
                f"Instrucción desconocida en 0x{pc:X}: 0x{ins.raw:08X} (op=0x{ins.opcode:02X})"
            )
        if ins.mnemonic in _UNSUPPORTED_CONTROL_FLOW:
            raise ShaderTranslateError(
                f"Instrucción '{ins.mnemonic}' en 0x{pc:X} aún no soportada en pica_glsl"
            )


def _exec_range(
    instructions: list[PicaInstruction],
    start: int,
    end: int,
    state: PicaVmState,
    depth: int,
) -> bool:
    """Ejecuta [start, end). Devuelve True si se alcanzó una instrucción 'end'."""
    if depth > _MAX_CALL_DEPTH:
        raise ShaderTranslateError("Profundidad máxima de llamadas excedida en shader PICA200")
    pc = start
    limit = min(end, len(instructions))
    while pc < limit:
        ins = instructions[pc]
        m = ins.mnemonic
        if m == "nop":
            pc += 1
            continue
        if m == "end":
            return True
        if m == "call":
            target = ins.target or 0
            count = ins.num or 0
            if target + count > len(instructions):
                raise ShaderTranslateError(f"call fuera de rango: 0x{target:X} (+{count})")
            _exec_range(instructions, target, target + count, state, depth + 1)
            pc += 1
            continue
        if m == "ifc":
            then_end = ins.target or (pc + 1)
            else_count = ins.num or 0
            if then_end < pc + 1 or then_end + else_count > len(instructions):
                raise ShaderTranslateError(f"ifc fuera de rango en 0x{pc:X}")
            if _eval_cond(ins, state):
                ended = _exec_range(instructions, pc + 1, then_end, state, depth)
            elif else_count > 0:
                ended = _exec_range(instructions, then_end, then_end + else_count, state, depth)
            else:
                ended = False
            if ended:
                return True
            pc = then_end + else_count
            continue
        if m == "cmp":
            s1 = _read_operand(state, _parse_operand(ins.sources[0]))
            s2 = _read_operand(state, _parse_operand(ins.sources[1]))
            state.cmp_x = _eval_cmp(ins.cmp_x or "eq", s1[0], s2[0])
            state.cmp_y = _eval_cmp(ins.cmp_y or "eq", s1[1], s2[1])
            pc += 1
            continue
        if m == "mova":
            # En PICA200, mova ignora el ID de destino y usa solo la máscara para escribir a0.x / a0.y.
            s1 = _read_operand(state, _parse_operand(ins.sources[0]))
            if "x" in ins.dst_mask:
                state.a0[0] = _pica_trunc_int(s1[0])
            if "y" in ins.dst_mask:
                state.a0[1] = _pica_trunc_int(s1[1])
            pc += 1
            continue

        if not ins.dst:
            raise ShaderTranslateError(f"Instrucción sin destino en 0x{pc:X}: {m}")

        if m == "mov":
            res = _read_operand(state, _parse_operand(ins.sources[0]))
        elif m == "add":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            res = tuple(a[i] + b[i] for i in range(4))
        elif m == "mul":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            res = tuple(_pica_mul(a[i], b[i]) for i in range(4))
        elif m == "dp3":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            dot = _pica_mul(a[0], b[0]) + _pica_mul(a[1], b[1]) + _pica_mul(a[2], b[2])
            res = (dot, dot, dot, dot)
        elif m == "dp4":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            dot = sum(_pica_mul(a[i], b[i]) for i in range(4))
            res = (dot, dot, dot, dot)
        elif m in ("dph", "dphi"):
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            dot = _pica_mul(a[0], b[0]) + _pica_mul(a[1], b[1]) + _pica_mul(a[2], b[2]) + b[3]
            res = (dot, dot, dot, dot)
        elif m in ("mad", "madi"):
            # Sin fusión FMA: coincide con la semántica oficial de PICA200 documentada en 3dbrew.
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            c = _read_operand(state, _parse_operand(ins.sources[2]))
            res = tuple(_pica_mul(a[i], b[i]) + c[i] for i in range(4))
        elif m == "flr":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            res = tuple(math.floor(a[i]) for i in range(4))
        elif m == "max":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            res = tuple(_pica_max(a[i], b[i]) for i in range(4))
        elif m == "min":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            res = tuple(_pica_min(a[i], b[i]) for i in range(4))
        elif m == "rcp":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            val = _pica_rcp(a[0])
            res = (val, val, val, val)
        elif m == "rsq":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            val = _pica_rsq(a[0])
            res = (val, val, val, val)
        elif m == "ex2":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            val = math.pow(2.0, a[0]) if not math.isnan(a[0]) else math.nan
            res = (val, val, val, val)
        elif m == "lg2":
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            val = math.log2(a[0]) if a[0] > 0.0 else (-math.inf if a[0] == 0.0 else math.nan)
            res = (val, val, val, val)
        elif m in ("sge", "sgei"):
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            res = tuple(1.0 if a[i] >= b[i] else 0.0 for i in range(4))
        elif m in ("slt", "slti"):
            a = _read_operand(state, _parse_operand(ins.sources[0]))
            b = _read_operand(state, _parse_operand(ins.sources[1]))
            res = tuple(1.0 if a[i] < b[i] else 0.0 for i in range(4))
        else:
            raise ShaderTranslateError(f"Instrucción '{m}' en 0x{pc:X} no implementada en intérprete")

        _write_dst(state, ins.dst, ins.dst_mask, res)
        pc += 1
    return False


def execute_vertex_shader(
    library: ShaderLibrary,
    inputs: dict[int, tuple[float, float, float, float]],
    uniforms: dict[int, tuple[float, float, float, float]] | None = None,
    dvle_index: int = 0,
) -> PicaVmState:
    """Ejecuta un vertex shader PICA200 con entradas dadas y devuelve el estado final."""
    entry = library.entries[dvle_index]
    instructions = disassemble_dvle(library, dvle_index)
    _validate_vertex_entry(entry, instructions)

    state = PicaVmState()
    for const in entry.constants:
        if const.kind == "fvec4" and 0 <= const.reg_id < 96:
            state.consts[const.reg_id] = const.value  # type: ignore[assignment]
    if uniforms:
        for reg_id, vec in uniforms.items():
            if 0 <= reg_id < 96:
                state.consts[reg_id] = vec
    for reg_id, vec in inputs.items():
        if 0 <= reg_id < 16:
            state.inputs[reg_id] = vec

    _exec_range(instructions, entry.main_offset, entry.endmain_offset, state, depth=0)
    return state


def _glsl_operand(text: str) -> str:
    op = _parse_operand(text)
    if op.bank == "c":
        if op.addr_reg is not None:
            base_expr = f"pica_read_c({op.index}, {op.addr_reg})"
        else:
            base_expr = f"c[{op.index}]"
    else:
        base_expr = f"{op.bank}[{op.index}]"
    if op.swizzle != "xyzw":
        base_expr = f"{base_expr}.{op.swizzle}"
    return f"(-({base_expr}))" if op.negate else base_expr


def _glsl_cmp_expr(op: str, a: str, b: str) -> str:
    if op == "eq":
        return f"({a} == {b})"
    if op == "ne":
        return f"({a} != {b})"
    if op == "lt":
        return f"({a} < {b})"
    if op == "le":
        return f"({a} <= {b})"
    if op == "gt":
        return f"({a} > {b})"
    if op == "ge":
        return f"({a} >= {b})"
    if op == "lg":
        return f"(({a} < {b}) || ({a} > {b}))"
    if op == "or":
        return f"(({a} <= {b}) || ({a} >= {b}))"
    raise ShaderTranslateError(f"Comparador PICA200 desconocido: '{op}'")


def _glsl_cond_expr(ins: PicaInstruction) -> str:
    tx = "cmp_flag.x" if ins.ref_x else "(!cmp_flag.x)"
    ty = "cmp_flag.y" if ins.ref_y else "(!cmp_flag.y)"
    if ins.cond_op == "or":
        return f"({tx} || {ty})"
    if ins.cond_op == "and":
        return f"({tx} && {ty})"
    if ins.cond_op == "x":
        return tx
    return ty


def _glsl_vec_literal(vec: tuple[float, float, float, float]) -> str:
    def _fmt(v: float) -> str:
        if math.isnan(v):
            return "(0.0 / 0.0)"
        if math.isinf(v):
            return "(-1.0 / 0.0)" if v < 0 else "(1.0 / 0.0)"
        return repr(float(v))

    return f"vec4({', '.join(_fmt(x) for x in vec)})"


def _fn_name(target: int, count: int) -> str:
    return f"pica_fn_{target:04X}_{count:04X}"


def _emit_glsl_range(
    instructions: list[PicaInstruction],
    start: int,
    end: int,
    indent: str,
    pending_calls: set[tuple[int, int]],
    used_inputs: set[int],
    *,
    is_main: bool = False,
) -> list[str]:
    lines: list[str] = []
    pc = start
    limit = min(end, len(instructions))
    while pc < limit:
        ins = instructions[pc]
        for src in ins.sources:
            op = _parse_operand(src)
            if op.bank == "v":
                used_inputs.add(op.index)
        m = ins.mnemonic
        if m == "nop":
            pc += 1
            continue
        if m == "end":
            lines.append(f"{indent}return;")
            break
        if m == "call":
            key = (ins.target or 0, ins.num or 0)
            pending_calls.add(key)
            lines.append(f"{indent}{_fn_name(*key)}();")
            pc += 1
            continue
        if m == "ifc":
            then_end = ins.target or (pc + 1)
            else_count = ins.num or 0
            if then_end < pc + 1 or then_end + else_count > len(instructions):
                raise ShaderTranslateError(f"ifc fuera de rango en 0x{pc:X}")
            lines.append(f"{indent}if ({_glsl_cond_expr(ins)}) {{")
            lines.extend(
                _emit_glsl_range(
                    instructions, pc + 1, then_end, indent + "    ", pending_calls, used_inputs, is_main=is_main
                )
            )
            if else_count > 0:
                lines.append(f"{indent}}} else {{")
                lines.extend(
                    _emit_glsl_range(
                        instructions,
                        then_end,
                        then_end + else_count,
                        indent + "    ",
                        pending_calls,
                        used_inputs,
                        is_main=is_main,
                    )
                )
            lines.append(f"{indent}}}")
            pc = then_end + else_count
            continue
        if m == "cmp":
            s1 = _glsl_operand(ins.sources[0])
            s2 = _glsl_operand(ins.sources[1])
            lines.append(f"{indent}cmp_flag.x = {_glsl_cmp_expr(ins.cmp_x or 'eq', f'({s1}).x', f'({s2}).x')};")
            lines.append(f"{indent}cmp_flag.y = {_glsl_cmp_expr(ins.cmp_y or 'eq', f'({s1}).y', f'({s2}).y')};")
            pc += 1
            continue
        if m == "mova":
            s1 = _glsl_operand(ins.sources[0])
            if "x" in ins.dst_mask:
                lines.append(f"{indent}a0.x = int(({s1}).x);")
            if "y" in ins.dst_mask:
                lines.append(f"{indent}a0.y = int(({s1}).y);")
            pc += 1
            continue

        if not ins.dst:
            raise ShaderTranslateError(f"Instrucción sin destino en 0x{pc:X}: {m}")
        dst_expr = f"{ins.dst[0]}[{int(ins.dst[1:])}]"
        mask = ins.dst_mask or "xyzw"
        rhs_sources = [_glsl_operand(s) for s in ins.sources]

        if m == "mov":
            expr = rhs_sources[0]
        elif m == "add":
            expr = f"({rhs_sources[0]} + {rhs_sources[1]})"
        elif m == "mul":
            expr = f"pica_mul4({rhs_sources[0]}, {rhs_sources[1]})"
        elif m == "dp3":
            expr = f"vec4(pica_dp3({rhs_sources[0]}, {rhs_sources[1]}))"
        elif m == "dp4":
            expr = f"vec4(pica_dp4({rhs_sources[0]}, {rhs_sources[1]}))"
        elif m in ("dph", "dphi"):
            expr = f"vec4(pica_dp3({rhs_sources[0]}, {rhs_sources[1]}) + ({rhs_sources[1]}).w)"
        elif m in ("mad", "madi"):
            # Producto separado de la suma para respetar la ausencia de FMA en PICA200.
            expr = f"(pica_mul4({rhs_sources[0]}, {rhs_sources[1]}) + {rhs_sources[2]})"
        elif m == "flr":
            expr = f"floor({rhs_sources[0]})"
        elif m == "max":
            expr = f"max({rhs_sources[0]}, {rhs_sources[1]})"
        elif m == "min":
            expr = f"min({rhs_sources[0]}, {rhs_sources[1]})"
        elif m == "rcp":
            expr = f"vec4(pica_rcp(({rhs_sources[0]}).x))"
        elif m == "rsq":
            expr = f"vec4(pica_rsq(({rhs_sources[0]}).x))"
        elif m == "ex2":
            expr = f"vec4(exp2(({rhs_sources[0]}).x))"
        elif m == "lg2":
            expr = f"vec4(log2(({rhs_sources[0]}).x))"
        elif m in ("sge", "sgei"):
            expr = f"vec4(greaterThanEqual({rhs_sources[0]}, {rhs_sources[1]}))"
        elif m in ("slt", "slti"):
            expr = f"vec4(lessThan({rhs_sources[0]}, {rhs_sources[1]}))"
        else:
            raise ShaderTranslateError(f"Instrucción '{m}' en 0x{pc:X} no soportada en GLSL")

        if mask == "xyzw":
            lines.append(f"{indent}{dst_expr} = {expr};")
        else:
            lines.append(f"{indent}{dst_expr}.{mask} = ({expr}).{mask};")
        pc += 1
    return lines


def translate_vertex_shader_to_glsl(library: ShaderLibrary, dvle_index: int = 0) -> str:
    """Traduce un vertex shader PICA200 (DVLB/DVLE) a GLSL ES 3.00 autocontenido."""
    entry = library.entries[dvle_index]
    instructions = disassemble_dvle(library, dvle_index)
    _validate_vertex_entry(entry, instructions)

    pending_calls: set[tuple[int, int]] = set()
    used_inputs: set[int] = set()
    main_body = _emit_glsl_range(
        instructions,
        entry.main_offset,
        entry.endmain_offset,
        "    ",
        pending_calls,
        used_inputs,
        is_main=True,
    )

    emitted_bodies: dict[tuple[int, int], list[str]] = {}
    queue = list(sorted(pending_calls))
    while queue:
        key = queue.pop(0)
        if key in emitted_bodies:
            continue
        target, count = key
        if target + count > len(instructions):
            raise ShaderTranslateError(f"Subrutina fuera de rango: 0x{target:X} (+{count})")
        sub_calls: set[tuple[int, int]] = set()
        emitted_bodies[key] = _emit_glsl_range(
            instructions, target, target + count, "    ", sub_calls, used_inputs
        )
        for next_key in sorted(sub_calls):
            if next_key not in emitted_bodies:
                queue.append(next_key)

    for unif in entry.uniforms:
        if unif.register_kind == "input":
            for reg in range(unif.start_reg, unif.end_reg + 1):
                used_inputs.add(reg)

    lines: list[str] = [
        "#version 300 es",
        "precision highp float;",
        "precision highp int;",
        "",
        "// Entradas de vértice (atributos PICA200 v0..v15)",
    ]
    for reg in sorted(used_inputs):
        lines.append(f"in vec4 v{reg};")

    lines.extend(["", "uniform vec4 c[96];", ""])

    if entry.constants:
        lines.append("// Constantes fijas declaradas en DVLE (el runtime debe cargarlas en c[reg])")
        for const in entry.constants:
            if const.kind == "fvec4":
                lines.append(f"const vec4 PICA_CONST_c{const.reg_id} = {_glsl_vec_literal(const.value)};")
        lines.append("")

    lines.append("// Salidas declaradas por semántica en DVLE")
    for out in entry.outputs:
        lines.append(f"out vec4 out_{out.semantic};")

    lines.extend(
        [
            "",
            "vec4 v[16];",
            "vec4 r[16];",
            "vec4 o[16];",
            "ivec2 a0;",
            "int aL;",
            "bvec2 cmp_flag;",
            "",
            "float pica_mul(float a, float b) {",
            "    if ((isinf(a) && b == 0.0) || (isinf(b) && a == 0.0)) return 0.0;",
            "    return a * b;",
            "}",
            "vec4 pica_mul4(vec4 a, vec4 b) {",
            "    return vec4(pica_mul(a.x, b.x), pica_mul(a.y, b.y), pica_mul(a.z, b.z), pica_mul(a.w, b.w));",
            "}",
            "float pica_dp3(vec4 a, vec4 b) {",
            "    return pica_mul(a.x, b.x) + pica_mul(a.y, b.y) + pica_mul(a.z, b.z);",
            "}",
            "float pica_dp4(vec4 a, vec4 b) {",
            "    return pica_dp3(a, b) + pica_mul(a.w, b.w);",
            "}",
            "float pica_rcp(float x) {",
            "    if (isnan(x)) return x;",
            "    if (x == 0.0) return uintBitsToFloat(0x7F800000u);",
            "    if (isinf(x)) return 0.0;",
            "    return 1.0 / x;",
            "}",
            "float pica_rsq(float x) {",
            "    if (isnan(x) || x < 0.0) return uintBitsToFloat(0x7FC00000u);",
            "    if (x == 0.0) return uintBitsToFloat(0x7F800000u);",
            "    if (isinf(x)) return 0.0;",
            "    return inversesqrt(x);",
            "}",
            "vec4 pica_read_c(int base, int off) {",
            "    if (off < -128 || off > 127) off = 0;",
            "    int idx = (base + off) & 0x7F;",
            "    if (idx > 95) return vec4(1.0);",
            "    return c[idx];",
            "}",
            "",
        ]
    )

    for key in sorted(emitted_bodies):
        lines.append(f"void {_fn_name(*key)}();")
    if emitted_bodies:
        lines.append("")

    for key in sorted(emitted_bodies):
        lines.append(f"void {_fn_name(*key)}() {{")
        lines.extend(emitted_bodies[key])
        lines.append("}")
        lines.append("")

    lines.append("void main() {")
    for reg in range(16):
        lines.append(f"    r[{reg}] = vec4(0.0);")
        lines.append(f"    o[{reg}] = vec4(0.0);")
    for reg in sorted(used_inputs):
        lines.append(f"    v[{reg}] = v{reg};")
    lines.append("    a0 = ivec2(0);")
    lines.append("    aL = 0;")
    lines.append("    cmp_flag = bvec2(false);")
    lines.append("")
    lines.append("    pica_entry();")
    lines.append("")
    for out in entry.outputs:
        lines.append(f"    out_{out.semantic} = o[{out.reg_id}];")
        if out.semantic == "position":
            lines.append(f"    gl_Position = o[{out.reg_id}];")
    lines.append("}")
    lines.append("")

    # Emitir pica_entry antes de main para que el 'return;' de 'end' no omita copiar las salidas.
    entry_fn = ["void pica_entry() {"] + main_body + ["}", ""]
    main_idx = lines.index("void main() {")
    lines[main_idx:main_idx] = entry_fn
    return "\n".join(lines)
