"""Pruebas de comportamiento real para caronte.cfg con secuencias ARMv6/Thumb hechas a mano.

Decisión de proyecto (Reglas 4 y 5): los flujos se arman con bytes pequeños
según el manual de ARMv6/Thumb, sin usar ninguna ROM real. Efecto práctico:
verifica que el recorrido descarte datos incrustados y siga correctamente saltos
y cambios ARM/Thumb en milisegundos.
"""

import pytest

from caronte.cfg import CfgError, build_cfg
from caronte.extractor import CodeSection, MemoryLayout


def _layout_for_text(address: int, size: int) -> MemoryLayout:
    return MemoryLayout(
        text=CodeSection(address=address, max_pages=1, size=size),
        rodata=CodeSection(address=address + 0x1000, max_pages=0, size=0),
        data=CodeSection(address=address + 0x2000, max_pages=0, size=0),
        stack_size=0x1000,
        bss_size=0,
    )


def test_ignores_embedded_data_after_return() -> None:
    # 0x100000: add r0, r1, r2
    # 0x100004: bx  lr
    # 0x100008: 0xEF435461 (texto ASCII que en barrido lineal parece 'svc #0x435461')
    code = bytes.fromhex("02 00 81 E0  1E FF 2F E1  61 54 43 EF")
    layout = _layout_for_text(0x00100000, len(code))

    cfg = build_cfg(code, layout)

    assert sorted(cfg.instructions) == [0x00100000, 0x00100004]
    assert cfg.system_calls == []


def test_follows_direct_calls_discovers_functions_and_terminates_on_loops() -> None:
    # 0x100000: bl  #0x10000C  (llama a función B)
    # 0x100004: bx  lr         (fin de A)
    # 0x100008: 0x00000000     (relleno entre funciones, no debe visitarse)
    # 0x10000C: beq #0x10000C  (bucle sobre sí misma en B)
    # 0x100010: bx  lr         (fin de B)
    code = bytes.fromhex(
        "01 00 00 EB  "  # bl  0x10000C
        "1E FF 2F E1  "  # bx  lr
        "00 00 00 00  "  # relleno
        "FE FF FF 0A  "  # beq 0x10000C
        "1E FF 2F E1"    # bx  lr
    )
    layout = _layout_for_text(0x00100000, len(code))

    cfg = build_cfg(code, layout)

    assert sorted(cfg.instructions) == [0x00100000, 0x00100004, 0x0010000C, 0x00100010]
    assert cfg.functions == {0x00100000, 0x0010000C}
    assert [(c.address, c.target, c.target_mode) for c in cfg.direct_calls] == [
        (0x00100000, 0x0010000C, "arm")
    ]


def test_switches_to_thumb_on_blx_immediate_and_continues_in_arm() -> None:
    # 0x100000: blx #0x10000C  (ARM -> Thumb; FA000001 = imm24=1 -> +8+4 = +0x0C)
    # 0x100004: add r0, r1, r2 (sigue en ARM tras volver del blx)
    # 0x100008: bx  lr
    # 0x10000C: movs r0, #1    (Thumb, 16 bits)
    # 0x10000E: bx   lr        (Thumb, 16 bits)
    code = bytes.fromhex(
        "01 00 00 FA  "  # blx  0x10000C (Thumb)
        "02 00 81 E0  "  # add  r0, r1, r2
        "1E FF 2F E1  "  # bx   lr
        "01 20  70 47"   # movs r0, #1 ; bx lr (Thumb)
    )
    layout = _layout_for_text(0x00100000, len(code))

    cfg = build_cfg(code, layout)

    modes = {addr: mode for addr, (_, mode) in cfg.instructions.items()}
    assert modes == {
        0x00100000: "arm",
        0x00100004: "arm",
        0x00100008: "arm",
        0x0010000C: "thumb",
        0x0010000E: "thumb",
    }
    assert cfg.functions == {0x00100000, 0x0010000C}
    assert [(c.address, c.target, c.target_mode) for c in cfg.direct_calls] == [
        (0x00100000, 0x0010000C, "thumb")
    ]


def test_classifies_svc_indirect_branches_and_bx_lr() -> None:
    # 0x100000: svc #0x32
    # 0x100004: blx r3         (llamada indirecta, continúa en la siguiente)
    # 0x100008: bx  r0         (salto indirecto incondicional, corta caída)
    # 0x10000C: svc #0x99      (inalcanzable tras bx r0)
    #
    # Entrada secundaria en 0x100010:
    # 0x100010: bx  lr         (retorno normal, NO salto indirecto)
    code = bytes.fromhex(
        "32 00 00 EF  "  # svc #0x32
        "33 FF 2F E1  "  # blx r3
        "10 FF 2F E1  "  # bx  r0
        "99 00 00 EF  "  # svc #0x99 (inalcanzable)
        "1E FF 2F E1"    # bx  lr
    )
    layout = _layout_for_text(0x00100000, len(code))

    cfg = build_cfg(code, layout, entry_points=[(0x00100000, "arm"), (0x00100010, "arm")])

    assert [(s.address, s.number) for s in cfg.system_calls] == [(0x00100000, 0x32)]
    assert [(b.address, b.mnemonic, b.op_str) for b in cfg.indirect_branches] == [
        (0x00100004, "blx", "r3"),
        (0x00100008, "bx", "r0"),
    ]
    assert 0x0010000C not in cfg.instructions
    assert 0x00100010 in cfg.instructions


def test_records_out_of_range_targets_and_rejects_invalid_entries() -> None:
    # 0x100000: b #0x100040 (fuera de un .text de 4 bytes)
    code = bytes.fromhex("0E 00 00 EA")
    layout = _layout_for_text(0x00100000, len(code))

    cfg = build_cfg(code, layout)
    assert cfg.out_of_range_targets == {0x00100040}

    with pytest.raises(CfgError, match="fuera de"):
        build_cfg(code, layout, entry_points=[(0x00200000, "arm")])

    with pytest.raises(CfgError, match="Modo"):
        build_cfg(code, layout, entry_points=[(0x00100000, "mips")])  # type: ignore[list-item]
