"""Lector y desensamblador determinista de shaders PICA200 (DVLB/DVLP/DVLE).

Decisión de proyecto: antes de fijar el formato del kit de juego o traducir
shaders a GLSL para Android, Caronte necesita extraer y entender de forma
determinista los binarios SHBIN reales de la 3DS siguiendo la especificación
de 3dbrew y GBATEK. Este módulo separa la lectura binaria y decodificación de
la futura emisión GLSL para que ambos pasos evolucionen sin acoplarse.

Regla de honestidad: cualquier cabecera truncada, tabla fuera de rango o
opcode desconocido se informa explícitamente (ShaderParseError o mnemonic
'unknown') en lugar de adivinar valores.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from typing import Sequence

_DVLB_MAGIC = b"DVLB"
_DVLP_MAGIC = b"DVLP"
_DVLE_MAGIC = b"DVLE"
_MAX_DVLE_COUNT = 4096
_DVLP_HEADER_SIZE = 0x28
_DVLE_HEADER_SIZE = 0x40
_CONST_ENTRY_SIZE = 0x14
_LABEL_ENTRY_SIZE = 0x10
_OUTPUT_ENTRY_SIZE = 0x08
_UNIFORM_ENTRY_SIZE = 0x08
_OPDESC_ENTRY_SIZE = 0x08

_SHADER_TYPES: dict[int, str] = {
    0: "vertex",
    1: "geometry",
}

_OUTPUT_TYPES: dict[int, str] = {
    0: "position",
    1: "normalquat",
    2: "color",
    3: "texcoord0",
    4: "texcoord0w",
    5: "texcoord1",
    6: "texcoord2",
    8: "view",
}

_INDEX_REG_NAMES: tuple[str, ...] = ("", "a0.x", "a0.y", "aL")
_COMPONENTS = "xyzw"
_CMP_OPS: tuple[str, ...] = ("eq", "ne", "lt", "le", "gt", "ge", "lg", "or")
_COND_OPS: tuple[str, ...] = ("or", "and", "x", "y")

# Tabla única de opcodes PICA200 (6 bits altos de la palabra de 32 bits) y su formato.
# Concentrarlos aquí evita desincronizar el decodificador y el formateador de texto.
_OPCODE_INFO: dict[int, tuple[str, str]] = {
    0x00: ("add", "1"),
    0x01: ("dp3", "1"),
    0x02: ("dp4", "1"),
    0x03: ("dph", "1"),
    0x04: ("dst", "1"),
    0x05: ("ex2", "1u"),
    0x06: ("lg2", "1u"),
    0x07: ("litp", "1u"),
    0x08: ("mul", "1"),
    0x09: ("sge", "1"),
    0x0A: ("slt", "1"),
    0x0B: ("flr", "1u"),
    0x0C: ("max", "1"),
    0x0D: ("min", "1"),
    0x0E: ("rcp", "1u"),
    0x0F: ("rsq", "1u"),
    0x12: ("mova", "1u"),
    0x13: ("mov", "1u"),
    0x18: ("dphi", "1i"),
    0x19: ("dsti", "1i"),
    0x1A: ("sgei", "1i"),
    0x1B: ("slti", "1i"),
    0x20: ("break", "0"),
    0x21: ("nop", "0"),
    0x22: ("end", "0"),
    0x23: ("breakc", "2"),
    0x24: ("call", "2"),
    0x25: ("callc", "2"),
    0x26: ("callu", "3"),
    0x27: ("ifu", "3"),
    0x28: ("ifc", "2"),
    0x29: ("loop", "3"),
    0x2A: ("emit", "0"),
    0x2B: ("setemit", "4"),
    0x2C: ("jmpc", "2"),
    0x2D: ("jmpu", "3"),
    0x2E: ("cmp", "1c"),
    0x2F: ("cmp", "1c"),
}


class ShaderParseError(ValueError):
    """Error lanzado cuando un binario DVLB/DVLP/DVLE es inválido o está truncado."""


@dataclass(frozen=True)
class ShaderConstant:
    kind: str  # "bool" | "ivec4" | "fvec4"
    reg_id: int
    value: bool | tuple[int, int, int, int] | tuple[float, float, float, float]


@dataclass(frozen=True)
class ShaderLabel:
    label_id: int
    address: int
    name: str


@dataclass(frozen=True)
class ShaderOutput:
    output_type: int
    semantic: str
    reg_id: int
    component_mask: int


@dataclass(frozen=True)
class ShaderUniform:
    name: str
    start_reg: int
    end_reg: int

    @property
    def register_kind(self) -> str:
        if 0x00 <= self.start_reg <= 0x0F:
            return "input"
        if 0x10 <= self.start_reg <= 0x6F:
            return "fvec"
        if 0x70 <= self.start_reg <= 0x73:
            return "ivec"
        if 0x78 <= self.start_reg <= 0x87:
            return "bool"
        return "unknown"


@dataclass(frozen=True)
class ShaderProgram:
    version: int
    instructions: tuple[int, ...]
    operand_descriptors: tuple[int, ...]
    operand_flags: tuple[int, ...]
    filenames: tuple[str, ...]


@dataclass(frozen=True)
class ShaderEntry:
    version: int
    shader_type: str
    main_offset: int
    endmain_offset: int
    constants: tuple[ShaderConstant, ...]
    labels: tuple[ShaderLabel, ...]
    outputs: tuple[ShaderOutput, ...]
    uniforms: tuple[ShaderUniform, ...]


@dataclass(frozen=True)
class ShaderLibrary:
    offset: int
    program: ShaderProgram
    entries: tuple[ShaderEntry, ...]


@dataclass(frozen=True)
class PicaInstruction:
    raw: int
    opcode: int
    mnemonic: str
    fmt: str
    dst: str | None = None
    dst_mask: str = ""
    sources: tuple[str, ...] = ()
    cmp_x: str | None = None
    cmp_y: str | None = None
    target: int | None = None
    num: int | None = None
    cond_op: str | None = None
    ref_x: bool | None = None
    ref_y: bool | None = None
    const_id: int | None = None
    vtx_id: int | None = None
    prim_emit: bool | None = None
    winding: bool | None = None
    opdesc_id: int | None = None

    def format_text(self) -> str:
        if self.mnemonic == "unknown":
            return f"unknown 0x{self.raw:08X} (op=0x{self.opcode:02X})"
        if self.fmt == "0":
            return self.mnemonic
        if self.fmt in ("1", "1i", "1u", "5", "5i"):
            dst_text = f"{self.dst}.{self.dst_mask}" if self.dst and self.dst_mask else (self.dst or "")
            parts = [dst_text, *self.sources]
            return f"{self.mnemonic} {', '.join(parts)}"
        if self.fmt == "1c":
            return f"{self.mnemonic} {self.sources[0]}, {self.cmp_x}, {self.cmp_y}, {self.sources[1]}"
        if self.fmt == "2":
            cond = _format_condition(self.cond_op or "or", bool(self.ref_x), bool(self.ref_y))
            if self.mnemonic == "call":
                return f"call 0x{self.target or 0:X} (+{self.num or 0})"
            if self.mnemonic == "breakc":
                return f"breakc {cond}"
            if self.mnemonic == "jmpc":
                return f"jmpc {cond}, 0x{self.target or 0:X}"
            return f"{self.mnemonic} {cond}, 0x{self.target or 0:X} (+{self.num or 0})"
        if self.fmt == "3":
            if self.mnemonic == "loop":
                return f"loop i{self.const_id or 0}, 0x{self.target or 0:X}"
            if self.mnemonic == "jmpu":
                inv = "!" if (self.num or 0) & 1 else ""
                return f"jmpu {inv}b{self.const_id or 0}, 0x{self.target or 0:X}"
            return f"{self.mnemonic} b{self.const_id or 0}, 0x{self.target or 0:X} (+{self.num or 0})"
        if self.fmt == "4":
            flags = []
            if self.prim_emit:
                flags.append("prim")
            if self.winding:
                flags.append("inv")
            suffix = f", {'|'.join(flags)}" if flags else ""
            return f"setemit {self.vtx_id or 0}{suffix}"
        return f"{self.mnemonic} 0x{self.raw:08X}"


def decode_float24(raw: int) -> float:
    """Convierte un flotante PICA200 de 24 bits (1-7-16) a float IEEE-754.

    Decisión: respetar la semántica de PICA200 (sin cero negativo y subnormales
    llevados a +0.0) evita discrepancias silenciosas al leer constantes DVLE.
    """
    raw &= 0xFFFFFF
    sign = (raw >> 23) & 0x1
    exp = (raw >> 16) & 0x7F
    mant = raw & 0xFFFF
    if exp == 0:
        return 0.0
    if exp == 0x7F:
        if mant == 0:
            return -math.inf if sign else math.inf
        return math.nan
    f32_bits = (sign << 31) | ((exp + 64) << 23) | (mant << 7)
    return struct.unpack("<f", struct.pack("<I", f32_bits))[0]


def _require_range(data: bytes, offset: int, size: int, label: str) -> None:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise ShaderParseError(f"{label} fuera de rango (offset=0x{offset:X}, size={size})")


def _read_c_string(data: bytes, table_start: int, table_size: int, rel_offset: int) -> str:
    if table_size == 0 or rel_offset >= table_size:
        return ""
    start = table_start + rel_offset
    end = data.find(b"\x00", start, table_start + table_size)
    if end == -1:
        end = table_start + table_size
    return data[start:end].decode("ascii", errors="replace")


def _parse_dvlp(data: bytes, offset: int) -> ShaderProgram:
    _require_range(data, offset, _DVLP_HEADER_SIZE, "Cabecera DVLP")
    if data[offset : offset + 4] != _DVLP_MAGIC:
        raise ShaderParseError(f"Firma DVLP inválida en 0x{offset:X}")

    version = struct.unpack_from("<I", data, offset + 4)[0]
    code_rel, code_count, opdesc_rel, opdesc_count, _line_rel, _line_count, sym_rel, sym_size = (
        struct.unpack_from("<8I", data, offset + 8)
    )

    code_start = offset + code_rel
    _require_range(data, code_start, code_count * 4, "Tabla de instrucciones DVLP")
    instructions = struct.unpack_from(f"<{code_count}I", data, code_start) if code_count else ()

    opdesc_start = offset + opdesc_rel
    _require_range(data, opdesc_start, opdesc_count * _OPDESC_ENTRY_SIZE, "Tabla opdesc DVLP")
    opdescs: list[int] = []
    opflags: list[int] = []
    for i in range(opdesc_count):
        desc, flags = struct.unpack_from("<II", data, opdesc_start + i * _OPDESC_ENTRY_SIZE)
        opdescs.append(desc)
        opflags.append(flags)

    filenames: list[str] = []
    if sym_size > 0:
        sym_start = offset + sym_rel
        _require_range(data, sym_start, sym_size, "Tabla de símbolos DVLP")
        raw_syms = data[sym_start : sym_start + sym_size]
        filenames = [s.decode("ascii", errors="replace") for s in raw_syms.split(b"\x00") if s]

    return ShaderProgram(
        version=version,
        instructions=instructions,
        operand_descriptors=tuple(opdescs),
        operand_flags=tuple(opflags),
        filenames=tuple(filenames),
    )


def _parse_dvle(data: bytes, offset: int) -> ShaderEntry:
    _require_range(data, offset, _DVLE_HEADER_SIZE, "Cabecera DVLE")
    if data[offset : offset + 4] != _DVLE_MAGIC:
        raise ShaderParseError(f"Firma DVLE inválida en 0x{offset:X}")

    version = struct.unpack_from("<H", data, offset + 4)[0]
    shader_type_raw = data[offset + 6]
    shader_type = _SHADER_TYPES.get(shader_type_raw, f"unknown_{shader_type_raw}")
    main_offset, endmain_offset = struct.unpack_from("<II", data, offset + 8)
    (
        const_rel, const_count,
        label_rel, label_count,
        output_rel, output_count,
        uniform_rel, uniform_count,
        sym_rel, sym_size,
    ) = struct.unpack_from("<10I", data, offset + 0x18)

    sym_start = offset + sym_rel
    if sym_size > 0:
        _require_range(data, sym_start, sym_size, "Tabla de símbolos DVLE")

    const_start = offset + const_rel
    _require_range(data, const_start, const_count * _CONST_ENTRY_SIZE, "Tabla de constantes DVLE")
    constants: list[ShaderConstant] = []
    for i in range(const_count):
        base = const_start + i * _CONST_ENTRY_SIZE
        ctype = data[base]
        reg_id = data[base + 2]
        if ctype == 0:
            constants.append(ShaderConstant(kind="bool", reg_id=reg_id, value=bool(data[base + 4])))
        elif ctype == 1:
            x, y, z, w = struct.unpack_from("<4B", data, base + 4)
            constants.append(ShaderConstant(kind="ivec4", reg_id=reg_id, value=(x, y, z, w)))
        elif ctype == 2:
            raw_vals = struct.unpack_from("<4I", data, base + 4)
            fvals = tuple(decode_float24(v) for v in raw_vals)
            constants.append(ShaderConstant(kind="fvec4", reg_id=reg_id, value=fvals))
        else:
            raise ShaderParseError(f"Tipo de constante DVLE desconocido: {ctype}")

    label_start = offset + label_rel
    _require_range(data, label_start, label_count * _LABEL_ENTRY_SIZE, "Tabla de etiquetas DVLE")
    labels: list[ShaderLabel] = []
    for i in range(label_count):
        base = label_start + i * _LABEL_ENTRY_SIZE
        label_id = data[base]
        addr = struct.unpack_from("<I", data, base + 4)[0]
        name_rel = struct.unpack_from("<I", data, base + 12)[0]
        name = _read_c_string(data, sym_start, sym_size, name_rel)
        labels.append(ShaderLabel(label_id=label_id, address=addr, name=name))

    output_start = offset + output_rel
    _require_range(data, output_start, output_count * _OUTPUT_ENTRY_SIZE, "Tabla de salidas DVLE")
    outputs: list[ShaderOutput] = []
    for i in range(output_count):
        base = output_start + i * _OUTPUT_ENTRY_SIZE
        out_type, reg_id, mask, _unk = struct.unpack_from("<4H", data, base)
        semantic = _OUTPUT_TYPES.get(out_type, f"unknown_{out_type}")
        outputs.append(
            ShaderOutput(
                output_type=out_type,
                semantic=semantic,
                reg_id=reg_id & 0xF,
                component_mask=mask & 0xF,
            )
        )

    uniform_start = offset + uniform_rel
    _require_range(data, uniform_start, uniform_count * _UNIFORM_ENTRY_SIZE, "Tabla de uniformes DVLE")
    uniforms: list[ShaderUniform] = []
    for i in range(uniform_count):
        base = uniform_start + i * _UNIFORM_ENTRY_SIZE
        name_rel, start_reg, end_reg = struct.unpack_from("<IHH", data, base)
        name = _read_c_string(data, sym_start, sym_size, name_rel)
        uniforms.append(ShaderUniform(name=name, start_reg=start_reg, end_reg=end_reg))

    return ShaderEntry(
        version=version,
        shader_type=shader_type,
        main_offset=main_offset,
        endmain_offset=endmain_offset,
        constants=tuple(constants),
        labels=tuple(labels),
        outputs=tuple(outputs),
        uniforms=tuple(uniforms),
    )


def parse_dvlb(data: bytes, offset: int = 0) -> ShaderLibrary:
    """Lee un contenedor DVLB completo (DVLP + una o más entradas DVLE)."""
    _require_range(data, offset, 8, "Cabecera DVLB")
    if data[offset : offset + 4] != _DVLB_MAGIC:
        raise ShaderParseError(f"Firma DVLB inválida en 0x{offset:X}")

    dvle_count = struct.unpack_from("<I", data, offset + 4)[0]
    if dvle_count == 0 or dvle_count > _MAX_DVLE_COUNT:
        raise ShaderParseError(f"Cantidad de DVLE inválida: {dvle_count}")

    table_size = dvle_count * 4
    _require_range(data, offset + 8, table_size, "Tabla de offsets DVLE")
    dvle_rel_offsets = struct.unpack_from(f"<{dvle_count}I", data, offset + 8)

    dvlp_offset = offset + 8 + table_size
    program = _parse_dvlp(data, dvlp_offset)
    entries = tuple(_parse_dvle(data, offset + rel) for rel in dvle_rel_offsets)
    return ShaderLibrary(offset=offset, program=program, entries=entries)


def find_dvlb_offsets(data: bytes) -> list[int]:
    """Localiza todos los contenedores DVLB válidos dentro de un bloque binario.

    Decisión: reutilizar parse_dvlb como filtro evita duplicar reglas de
    validación y descarta falsas coincidencias ASCII 'DVLB' en datos o texto.
    """
    offsets: list[int] = []
    pos = 0
    while True:
        idx = data.find(_DVLB_MAGIC, pos)
        if idx == -1:
            break
        try:
            parse_dvlb(data, idx)
        except ShaderParseError:
            pos = idx + 1
            continue
        offsets.append(idx)
        pos = idx + 4
    return offsets


def _format_dst_reg(code: int) -> str:
    if 0x00 <= code <= 0x0F:
        return f"o{code}"
    if 0x10 <= code <= 0x1F:
        return f"r{code - 0x10}"
    return f"dst_{code}"


def _format_dst_mask(mask: int) -> str:
    # En PICA200: bit 3 = x, bit 2 = y, bit 1 = z, bit 0 = w.
    return "".join(_COMPONENTS[i] for i in range(4) if (mask >> (3 - i)) & 1)


def _format_swizzle(selector: int) -> str:
    chars = "".join(_COMPONENTS[(selector >> shift) & 0x3] for shift in (6, 4, 2, 0))
    return "" if chars == "xyzw" else f".{chars}"


def _format_src_reg(code: int, idx_reg: int = 0) -> str:
    if 0x00 <= code <= 0x0F:
        name = f"v{code}"
    elif 0x10 <= code <= 0x1F:
        name = f"r{code - 0x10}"
    elif 0x20 <= code <= 0x7F:
        name = f"c{code - 0x20}"
    else:
        name = f"src_{code}"
    if idx_reg and 0x20 <= code <= 0x7F:
        return f"{name}[{_INDEX_REG_NAMES[idx_reg]}]"
    return name


def _format_src_operand(code: int, negate: bool, selector: int, idx_reg: int = 0) -> str:
    prefix = "-" if negate else ""
    return f"{prefix}{_format_src_reg(code, idx_reg)}{_format_swizzle(selector)}"


def _format_condition(cond_op: str, ref_x: bool, ref_y: bool) -> str:
    tx = "cmp.x" if ref_x else "!cmp.x"
    ty = "cmp.y" if ref_y else "!cmp.y"
    if cond_op == "or":
        return f"{tx} || {ty}"
    if cond_op == "and":
        return f"{tx} && {ty}"
    if cond_op == "x":
        return tx
    return ty


def _get_opdesc(opdescs: Sequence[int], desc_id: int) -> int:
    if desc_id >= len(opdescs):
        raise ShaderParseError(
            f"Descriptor de operando {desc_id} fuera de rango (total={len(opdescs)})"
        )
    return opdescs[desc_id]


def decode_pica_instruction(word: int, opdescs: Sequence[int]) -> PicaInstruction:
    """Decodifica una instrucción PICA200 de 32 bits según la tabla oficial de 3dbrew."""
    op6 = (word >> 26) & 0x3F
    op3 = (word >> 29) & 0x7

    if op3 == 0x7 or op3 == 0x6:
        # 0x38..0x3F = MAD (formato 5), 0x30..0x37 = MADI (formato 5i)
        is_madi = op3 == 0x6
        mnemonic = "madi" if is_madi else "mad"
        fmt = "5i" if is_madi else "5"
        desc_id = word & 0x1F
        if is_madi:
            src3 = (word >> 5) & 0x7F
            src2 = (word >> 12) & 0x1F
            src1 = (word >> 17) & 0x1F
            idx2, idx3 = 0, (word >> 22) & 0x3
        else:
            src3 = (word >> 5) & 0x1F
            src2 = (word >> 10) & 0x7F
            src1 = (word >> 17) & 0x1F
            idx2, idx3 = (word >> 22) & 0x3, 0
        dst = (word >> 24) & 0x1F
        desc = _get_opdesc(opdescs, desc_id)
        return PicaInstruction(
            raw=word,
            opcode=op6,
            mnemonic=mnemonic,
            fmt=fmt,
            dst=_format_dst_reg(dst),
            dst_mask=_format_dst_mask(desc & 0xF),
            sources=(
                _format_src_operand(src1, bool((desc >> 4) & 1), (desc >> 5) & 0xFF),
                _format_src_operand(src2, bool((desc >> 13) & 1), (desc >> 14) & 0xFF, idx2),
                _format_src_operand(src3, bool((desc >> 22) & 1), (desc >> 23) & 0xFF, idx3),
            ),
            opdesc_id=desc_id,
        )

    info = _OPCODE_INFO.get(op6)
    if info is None:
        return PicaInstruction(raw=word, opcode=op6, mnemonic="unknown", fmt="?")

    mnemonic, fmt = info
    if fmt == "0":
        return PicaInstruction(raw=word, opcode=op6, mnemonic=mnemonic, fmt=fmt)

    if fmt in ("1", "1i", "1u", "1c"):
        desc_id = word & 0x7F
        desc = _get_opdesc(opdescs, desc_id)
        if fmt == "1u":
            src1 = (word >> 12) & 0x7F
            idx1 = (word >> 19) & 0x3
            dst = (word >> 21) & 0x1F
            return PicaInstruction(
                raw=word,
                opcode=op6,
                mnemonic=mnemonic,
                fmt=fmt,
                dst=_format_dst_reg(dst),
                dst_mask=_format_dst_mask(desc & 0xF),
                sources=(_format_src_operand(src1, bool((desc >> 4) & 1), (desc >> 5) & 0xFF, idx1),),
                opdesc_id=desc_id,
            )
        if fmt == "1i":
            src2 = (word >> 7) & 0x7F
            src1 = (word >> 14) & 0x1F
            idx2 = (word >> 19) & 0x3
            dst = (word >> 21) & 0x1F
            return PicaInstruction(
                raw=word,
                opcode=op6,
                mnemonic=mnemonic,
                fmt=fmt,
                dst=_format_dst_reg(dst),
                dst_mask=_format_dst_mask(desc & 0xF),
                sources=(
                    _format_src_operand(src1, bool((desc >> 4) & 1), (desc >> 5) & 0xFF),
                    _format_src_operand(src2, bool((desc >> 13) & 1), (desc >> 14) & 0xFF, idx2),
                ),
                opdesc_id=desc_id,
            )
        src2 = (word >> 7) & 0x1F
        src1 = (word >> 12) & 0x7F
        idx1 = (word >> 19) & 0x3
        sources = (
            _format_src_operand(src1, bool((desc >> 4) & 1), (desc >> 5) & 0xFF, idx1),
            _format_src_operand(src2, bool((desc >> 13) & 1), (desc >> 14) & 0xFF),
        )
        if fmt == "1c":
            cmp_y = (word >> 21) & 0x7
            cmp_x = (word >> 24) & 0x7
            return PicaInstruction(
                raw=word,
                opcode=op6,
                mnemonic=mnemonic,
                fmt=fmt,
                sources=sources,
                cmp_x=_CMP_OPS[cmp_x],
                cmp_y=_CMP_OPS[cmp_y],
                opdesc_id=desc_id,
            )
        dst = (word >> 21) & 0x1F
        return PicaInstruction(
            raw=word,
            opcode=op6,
            mnemonic=mnemonic,
            fmt=fmt,
            dst=_format_dst_reg(dst),
            dst_mask=_format_dst_mask(desc & 0xF),
            sources=sources,
            opdesc_id=desc_id,
        )

    if fmt == "2":
        return PicaInstruction(
            raw=word,
            opcode=op6,
            mnemonic=mnemonic,
            fmt=fmt,
            num=word & 0xFF,
            target=(word >> 10) & 0xFFF,
            cond_op=_COND_OPS[(word >> 22) & 0x3],
            ref_y=bool((word >> 24) & 1),
            ref_x=bool((word >> 25) & 1),
        )

    if fmt == "3":
        return PicaInstruction(
            raw=word,
            opcode=op6,
            mnemonic=mnemonic,
            fmt=fmt,
            num=word & 0xFF,
            target=(word >> 10) & 0xFFF,
            const_id=(word >> 22) & 0xF,
        )

    return PicaInstruction(
        raw=word,
        opcode=op6,
        mnemonic=mnemonic,
        fmt=fmt,
        winding=bool((word >> 22) & 1),
        prim_emit=bool((word >> 23) & 1),
        vtx_id=(word >> 24) & 0x3,
    )


def disassemble_dvle(library: ShaderLibrary, dvle_index: int = 0) -> list[PicaInstruction]:
    """Desensambla todas las instrucciones del programa asociado a un DVLB."""
    if not (0 <= dvle_index < len(library.entries)):
        raise IndexError(f"Índice DVLE fuera de rango: {dvle_index}")
    return [
        decode_pica_instruction(word, library.program.operand_descriptors)
        for word in library.program.instructions
    ]
