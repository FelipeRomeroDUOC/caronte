"""Tests sintéticos de extremo a extremo para caronte/cli.py."""

from __future__ import annotations

import json
import struct

import numpy as np
from PIL import Image

from caronte.cli import main
from caronte.hints import IndirectTargetHint, save_hints
from tests.test_extractor import _build_fake_3ds


def _minimal_dvlb_vertex_shader() -> bytes:
    """Construye un DVLB vertex shader mínimo válido: mov o0, v0 ; end."""
    opdesc = 0xF | (0x1B << 5) | (0x1B << 14) | (0x1B << 23)
    ins_mov = (0x13 << 26) | (0 << 21) | (0 << 12) | 0
    ins_end = 0x22 << 26
    dvlp = struct.pack(
        "<4sIIIIIIIIIII",
        b"DVLP", 0x1002,
        0x28, 2,
        0x30, 1,
        0, 0,
        0x38, 0,
        ins_mov, ins_end,
    )
    dvlp += struct.pack("<II", opdesc, 0x0F)

    dvle = struct.pack(
        "<4sHBBIIII10I",
        b"DVLE", 0x1002, 0, 0,
        0, 2, 0, 0,
        0x40, 0,
        0x40, 0,
        0x40, 1,
        0x48, 0,
        0x48, 0,
    )
    dvle += struct.pack("<HHHH", 0, 0, 0xF, 0)  # position -> o0
    return struct.pack("<4sII", b"DVLB", 1, 12 + len(dvlp)) + dvlp + dvle


def _write_synthetic_rom(path, *, alter_byte: bool = False) -> None:
    text = bytearray(0x1000)
    # 0x100000: blx r3 ; bx lr
    struct.pack_into("<II", text, 0x00, 0xE12FFF33, 0xE12FFF1E)
    # 0x100020: mov r0, #42 ; bx lr (solo alcanzable vía hint)
    struct.pack_into("<II", text, 0x20, 0xE3A0002A, 0xE12FFF1E)
    if alter_byte:
        text[0x20] = 0x2B  # mov r0, #43 -> distinto code_sha256

    rodata = bytearray(0x1000)
    shader = _minimal_dvlb_vertex_shader()
    rodata[: len(shader)] = shader

    data = bytearray(0x1000)
    code_bytes = bytes(text) + bytes(rodata) + bytes(data)
    rom_bytes = _build_fake_3ds(
        code_bytes=code_bytes,
        title_id=0x0004000000999900,
        product_code="CTR-P-CLIT",
        text_section=(0x00100000, 1, 0x1000),
        rodata_section=(0x00101000, 1, len(shader)),
        data_section=(0x00102000, 1, 0x100),
    )
    path.write_bytes(rom_bytes)


def test_cli_inspect_reports_rom_metadata_and_shaders(tmp_path, capsys) -> None:
    rom = tmp_path / "synthetic.3ds"
    _write_synthetic_rom(rom)

    rc = main(["inspect", str(rom)])
    out = capsys.readouterr().out

    assert rc == 0
    assert "0x0004000000999900" in out
    assert "CTR-P-CLIT" in out
    assert "Shaders DVLB:   1" in out


def test_cli_kit_build_validate_and_apply_roundtrip(tmp_path, capsys) -> None:
    rom = tmp_path / "base.3ds"
    other_rom = tmp_path / "other.3ds"
    _write_synthetic_rom(rom)
    _write_synthetic_rom(other_rom, alter_byte=True)

    hints_file = save_hints(
        [IndirectTargetHint(0x00100000, 0x00100020, "arm", "r3")],
        tmp_path / "hints.json",
    )
    kit_file = tmp_path / "demo.crtkit"
    out_dir = tmp_path / "applied"

    assert main(["kit-build", str(rom), "-o", str(kit_file), "--hints", str(hints_file)]) == 0
    assert kit_file.exists()

    assert main(["kit-validate", str(kit_file), "--rom", str(rom)]) == 0
    assert main(["apply", str(rom), str(kit_file), "-o", str(out_dir), "--chunk-size", "0"]) == 0

    assert (out_dir / "functions.c").is_file()
    assert (out_dir / "shaders" / "shader_00.vert").is_file()
    report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    # La pista en hints.json debe desbloquear fn_00100020 además de 0x00100000.
    assert report["arm_functions"] == 2
    assert report["c_files"] == 1
    assert report["shaders_translated"] == 1
    assert report["shaders_skipped"] == []

    # Una ROM base distinta debe bloquearse con código 1.
    capsys.readouterr()
    rc_bad = main(["apply", str(other_rom), str(kit_file), "-o", str(tmp_path / "bad_out")])
    err_out = capsys.readouterr().err
    assert rc_bad == 1
    assert "no coincide" in err_out


def test_cli_apply_emits_split_c_units(tmp_path) -> None:
    rom = tmp_path / "base.3ds"
    _write_synthetic_rom(rom)
    hints_file = save_hints(
        [IndirectTargetHint(0x00100000, 0x00100020, "arm", "r3")],
        tmp_path / "hints.json",
    )
    kit_file = tmp_path / "split.crtkit"
    out_dir = tmp_path / "split_applied"

    assert main(["kit-build", str(rom), "-o", str(kit_file), "--hints", str(hints_file)]) == 0
    assert main(["apply", str(rom), str(kit_file), "-o", str(out_dir), "--chunk-size", "1"]) == 0

    src_dir = out_dir / "src"
    assert not (out_dir / "functions.c").exists()
    assert (src_dir / "caronte_gen.h").is_file()
    assert (src_dir / "functions_000.c").is_file()
    assert (src_dir / "functions_001.c").is_file()
    assert (src_dir / "entry.c").is_file()

    report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    assert report["arm_functions"] == 2
    assert report["c_files"] == 3


def test_cli_diff_exit_codes_for_match_and_mismatch(tmp_path, capsys) -> None:
    img_a = np.full((64, 64, 3), 40, dtype=np.uint8)
    img_b = img_a.copy()
    img_b[10:30, 10:30] = (255, 0, 0)

    pa = tmp_path / "a.png"
    pb = tmp_path / "b.png"
    diff_out = tmp_path / "diff.png"
    Image.fromarray(img_a, mode="RGB").save(pa)
    Image.fromarray(img_b, mode="RGB").save(pb)

    assert main(["diff", str(pa), str(pa)]) == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["passed"] is True

    assert main(["diff", str(pa), str(pb), "--out", str(diff_out)]) == 1
    fail_payload = json.loads(capsys.readouterr().out)
    assert fail_payload["passed"] is False
    assert diff_out.is_file()


def test_cli_apply_with_svc_hooks_emits_caronte_svc(tmp_path) -> None:
    text = bytearray(0x1000)
    # 0x100000: svc #0x28 ; bx lr
    struct.pack_into("<II", text, 0x00, 0xEF000028, 0xE12FFF1E)
    code_bytes = bytes(text) + bytes(0x1000) + bytes(0x1000)
    rom = tmp_path / "svc_rom.3ds"
    rom.write_bytes(
        _build_fake_3ds(
            code_bytes=code_bytes,
            title_id=0x0004000000999901,
            product_code="CTR-P-SVCT",
            text_section=(0x00100000, 1, 0x1000),
            rodata_section=(0x00101000, 1, 0x100),
            data_section=(0x00102000, 1, 0x100),
        )
    )
    kit = tmp_path / "svc.crtkit"
    assert main(["kit-build", str(rom), "-o", str(kit)]) == 0

    out_no_hooks = tmp_path / "no_hooks"
    out_with_hooks = tmp_path / "with_hooks"
    assert main(["apply", str(rom), str(kit), "-o", str(out_no_hooks), "--chunk-size", "0"]) == 0
    assert main(["apply", str(rom), str(kit), "-o", str(out_with_hooks), "--chunk-size", "0", "--svc-hooks"]) == 0

    rep_off = json.loads((out_no_hooks / "report.json").read_text(encoding="utf-8"))
    rep_on = json.loads((out_with_hooks / "report.json").read_text(encoding="utf-8"))
    assert rep_off["svc_hooks"] is False
    assert rep_off["unsupported_instructions"] == 1
    assert rep_on["svc_hooks"] is True
    assert rep_on["unsupported_instructions"] == 0
    assert "caronte_svc(cpu, mem, mem_base, mem_size, 0x28u);" in (
        out_with_hooks / "functions.c"
    ).read_text(encoding="utf-8")
