"""Tests sintéticos para el formato de kits Caronte (.crtkit)."""

from __future__ import annotations

import json
import zipfile

import pytest

from caronte.hints import IndirectTargetHint
from caronte.kit import (
    KIT_EXTENSION,
    KitCompatibilityError,
    KitError,
    ShaderMetadata,
    VisualCheckRule,
    build_kit,
    check_rom_compatibility,
    pack_kit,
    sha256_bytes,
    unpack_kit,
    validate_kit,
)


def _sample_kit(tmp_path):
    code_bytes = b"\x00\x00\xA0\xE1\x1E\xFF\x2F\xE1" * 8
    kit_dir = build_kit(
        tmp_path / "sample_kit",
        title_id="00040000001B4000",
        product_code="CTR-P-TEST",
        code_bytes=code_bytes,
        hints=[IndirectTargetHint(0x100000, 0x100020, "arm", "r3")],
        verified_blocks={"fn_00100020.c": "void fn_00100020(void) {}\n"},
        shaders=[
            ShaderMetadata(
                code_offset=0x449400,
                sha256=sha256_bytes(b"DVLB-demo"),
                shader_type="vertex",
                inputs=("v_inPos",),
                outputs=("position", "color"),
            )
        ],
        visual_checks=[VisualCheckRule(scene="title_menu", min_ssim=0.96, min_psnr_db=32.0)],
        summary={"arm_functions": 3, "complete_functions": 2},
    )
    return kit_dir, code_bytes


def test_builds_validates_and_roundtrips_folder_to_crtkit(tmp_path) -> None:
    kit_dir, code_bytes = _sample_kit(tmp_path)

    manifest_dir = validate_kit(kit_dir)
    assert manifest_dir["extension"] == KIT_EXTENSION == ".crtkit"
    assert manifest_dir["verification_status"] == "experimental"
    assert manifest_dir["updates"] == []
    assert manifest_dir["dlc"] == []
    assert manifest_dir["counts"] == {
        "indirect_hints": 1,
        "verified_blocks": 1,
        "shaders": 1,
        "visual_checks": 1,
    }

    crtkit_path = pack_kit(kit_dir, tmp_path / "echoes_test.crtkit")
    assert crtkit_path.exists() and crtkit_path.suffix == ".crtkit"
    assert zipfile.is_zipfile(crtkit_path)

    manifest_zip = validate_kit(crtkit_path)
    assert manifest_zip == manifest_dir
    assert check_rom_compatibility(crtkit_path, code_bytes)["base_rom"] == manifest_dir["base_rom"]

    unpacked = unpack_kit(crtkit_path, tmp_path / "unpacked")
    assert (unpacked / "manifest.json").read_text(encoding="utf-8") == (
        kit_dir / "manifest.json"
    ).read_text(encoding="utf-8")
    assert (unpacked / "verified" / "fn_00100020.c").read_text(encoding="utf-8") == (
        "void fn_00100020(void) {}\n"
    )


def test_check_rom_compatibility_accepts_match_and_blocks_mismatch(tmp_path) -> None:
    kit_dir, code_bytes = _sample_kit(tmp_path)
    crtkit_path = pack_kit(kit_dir, tmp_path / "compat.crtkit")

    manifest = check_rom_compatibility(crtkit_path, code_bytes)
    assert manifest["base_rom"]["product_code"] == "CTR-P-TEST"

    modified_code = code_bytes[:-1] + bytes([code_bytes[-1] ^ 0x01])
    with pytest.raises(KitCompatibilityError, match="no coincide"):
        check_rom_compatibility(crtkit_path, modified_code)


def test_validate_kit_rejects_tampered_verified_block_and_bad_status(tmp_path) -> None:
    kit_dir, _ = _sample_kit(tmp_path)
    # Alterar un bloque verificado debe romper la validación de integridad.
    (kit_dir / "verified" / "fn_00100020.c").write_text("/* alterado */\n", encoding="utf-8")
    with pytest.raises(KitError, match="Integridad rota"):
        validate_kit(kit_dir)

    kit_dir2, _ = _sample_kit(tmp_path / "case2")
    manifest_path = kit_dir2 / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["verification_status"] = "official_magic"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(KitError, match="verification_status"):
        validate_kit(kit_dir2)


def test_unpack_kit_blocks_zip_slip_traversal(tmp_path) -> None:
    evil_zip = tmp_path / "evil.crtkit"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../evil.txt", "no deberia salir")

    dest = tmp_path / "extract_here"
    with pytest.raises(KitError, match="insegura"):
        unpack_kit(evil_zip, dest)
    assert not (tmp_path / "evil.txt").exists()
