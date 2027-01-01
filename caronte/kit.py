"""Empaquetado, validación y compatibilidad de kits de juego Caronte (.crtkit).

Decisión de proyecto: un kit .crtkit es un archivo ZIP estándar (sin formato
binario cerrado ni firma obligatoria) que guarda únicamente la "receta" sin
datos con copyright: identidad de la ROM base (title_id, product_code y
code_sha256), pistas de saltos indirectos (hints.json), parches verificados
por CEGIS (verified/), metadatos de shaders PICA200 (shaders.json) y umbrales
visuales (visual_checks.json). Updates y DLC se reservan en secciones separadas
para no acoplar su hash al de la ROM base.

Efecto práctico: cualquier usuario puede abrir un .crtkit con un extractor ZIP
para estudiarlo o modificarlo, y la app de Android puede cargar un único archivo
liviano desde la carpeta elegida por el usuario.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import tempfile
from typing import Iterable, Mapping
import zipfile

from caronte.hints import IndirectTargetHint, load_hints, save_hints

KIT_EXTENSION = ".crtkit"
KIT_SCHEMA_VERSION = 1
VALID_VERIFICATION_STATUSES: frozenset[str] = frozenset({"experimental", "verified"})
_DEFAULT_TARGET = "android"


class KitError(ValueError):
    """Error de estructura, integridad o formato de un kit .crtkit."""


class KitCompatibilityError(KitError):
    """Error lanzado cuando la ROM base del usuario no coincide con el kit."""


@dataclass(frozen=True)
class ShaderMetadata:
    """Metadatos sin copyright de un shader DVLB presente en .code."""

    code_offset: int
    sha256: str
    shader_type: str
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()


@dataclass(frozen=True)
class VisualCheckRule:
    """Umbrales numéricos para validar una escena sin incluir capturas."""

    scene: str
    min_ssim: float = 0.95
    min_psnr_db: float = 30.0
    pixel_tolerance: int = 2


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_rel_name(name: str) -> str:
    path = Path(name)
    if not name or path.is_absolute() or ".." in path.parts or path.name != name:
        raise KitError(f"Nombre de archivo inseguro dentro del kit: {name!r}")
    return name


def build_kit(
    out_dir: str | Path,
    *,
    title_id: str,
    product_code: str,
    code_bytes: bytes,
    hints: Iterable[IndirectTargetHint] = (),
    verified_blocks: Mapping[str, str] | None = None,
    shaders: Iterable[ShaderMetadata] = (),
    visual_checks: Iterable[VisualCheckRule] = (),
    verification_status: str = "experimental",
    target: str = _DEFAULT_TARGET,
    summary: Mapping[str, object] | None = None,
) -> Path:
    """Construye una carpeta de kit Caronte lista para inspeccionar o empaquetar."""
    if verification_status not in VALID_VERIFICATION_STATUSES:
        raise KitError(f"verification_status inválido: {verification_status!r}")
    if not title_id or not product_code:
        raise KitError("title_id y product_code son obligatorios")

    kit_dir = Path(out_dir)
    kit_dir.mkdir(parents=True, exist_ok=True)
    hints_list = list(hints)
    shaders_list = list(shaders)
    checks_list = list(visual_checks)

    save_hints(hints_list, kit_dir / "hints.json")

    verified_dir = kit_dir / "verified"
    verified_manifest: dict[str, str] = {}
    if verified_blocks:
        verified_dir.mkdir(parents=True, exist_ok=True)
        for raw_name, source_code in sorted(verified_blocks.items()):
            safe_name = _safe_rel_name(raw_name)
            encoded = source_code.encode("utf-8")
            (verified_dir / safe_name).write_bytes(encoded)
            verified_manifest[safe_name] = sha256_bytes(encoded)

    shaders_payload = {
        "schema_version": KIT_SCHEMA_VERSION,
        "shaders": [
            {
                "code_offset": f"0x{s.code_offset:08X}",
                "sha256": s.sha256,
                "shader_type": s.shader_type,
                "inputs": list(s.inputs),
                "outputs": list(s.outputs),
            }
            for s in shaders_list
        ],
    }
    (kit_dir / "shaders.json").write_text(
        json.dumps(shaders_payload, indent=2) + "\n", encoding="utf-8"
    )

    if checks_list:
        checks_payload = {
            "schema_version": KIT_SCHEMA_VERSION,
            "scenes": [
                {
                    "scene": c.scene,
                    "min_ssim": c.min_ssim,
                    "min_psnr_db": c.min_psnr_db,
                    "pixel_tolerance": c.pixel_tolerance,
                }
                for c in checks_list
            ],
        }
        (kit_dir / "visual_checks.json").write_text(
            json.dumps(checks_payload, indent=2) + "\n", encoding="utf-8"
        )

    manifest = {
        "schema_version": KIT_SCHEMA_VERSION,
        "format": "caronte-kit",
        "extension": KIT_EXTENSION,
        "target": target,
        # Los kits nuevos nacen como "experimental" hasta que alguien autorizado los valide.
        "verification_status": verification_status,
        "base_rom": {
            "title_id": title_id,
            "product_code": product_code,
            "code_sha256": sha256_bytes(code_bytes),
        },
        # Reservados para cuando se soporten parches y DLC sin mezclar sus hashes con la ROM base.
        "updates": [],
        "dlc": [],
        "files": {
            "hints": "hints.json",
            "shaders": "shaders.json",
            "visual_checks": "visual_checks.json" if checks_list else None,
            "verified": verified_manifest,
        },
        "counts": {
            "indirect_hints": len(hints_list),
            "verified_blocks": len(verified_manifest),
            "shaders": len(shaders_list),
            "visual_checks": len(checks_list),
        },
        "summary": dict(summary or {}),
    }
    (kit_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    return kit_dir


def _validate_kit_directory(kit_dir: Path) -> dict[str, object]:
    manifest_path = kit_dir / "manifest.json"
    if not manifest_path.is_file():
        raise KitError(f"Falta manifest.json en {kit_dir}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise KitError(f"manifest.json inválido: {exc}") from exc

    if not isinstance(manifest, dict):
        raise KitError("manifest.json debe ser un objeto JSON")
    if manifest.get("schema_version") != KIT_SCHEMA_VERSION:
        raise KitError(f"Versión de kit no soportada: {manifest.get('schema_version')!r}")
    if manifest.get("verification_status") not in VALID_VERIFICATION_STATUSES:
        raise KitError(f"verification_status inválido: {manifest.get('verification_status')!r}")

    base_rom = manifest.get("base_rom")
    if not isinstance(base_rom, dict) or not isinstance(base_rom.get("code_sha256"), str):
        raise KitError("manifest.json debe incluir base_rom.code_sha256")

    files = manifest.get("files")
    if not isinstance(files, dict):
        raise KitError("manifest.json debe incluir el bloque 'files'")

    hints_file = files.get("hints")
    if not isinstance(hints_file, str) or not (kit_dir / hints_file).is_file():
        raise KitError(f"Falta archivo de pistas declarado: {hints_file!r}")
    try:
        load_hints(kit_dir / hints_file)
    except ValueError as exc:
        raise KitError(f"hints.json inválido: {exc}") from exc

    shaders_file = files.get("shaders")
    if not isinstance(shaders_file, str) or not (kit_dir / shaders_file).is_file():
        raise KitError(f"Falta archivo de shaders declarado: {shaders_file!r}")

    visual_file = files.get("visual_checks")
    if visual_file is not None and (
        not isinstance(visual_file, str) or not (kit_dir / visual_file).is_file()
    ):
        raise KitError(f"Falta archivo visual_checks declarado: {visual_file!r}")

    verified = files.get("verified", {})
    if not isinstance(verified, dict):
        raise KitError("files.verified debe ser un mapa nombre->sha256")
    for raw_name, expected_hash in verified.items():
        safe_name = _safe_rel_name(raw_name)
        block_path = kit_dir / "verified" / safe_name
        if not block_path.is_file():
            raise KitError(f"Falta bloque verificado declarado: verified/{safe_name}")
        actual_hash = sha256_bytes(block_path.read_bytes())
        if actual_hash != expected_hash:
            raise KitError(
                f"Integridad rota en verified/{safe_name}: hash esperado {expected_hash}, real {actual_hash}"
            )
    return manifest


def pack_kit(kit_dir: str | Path, out_crtkit: str | Path) -> Path:
    """Empaqueta una carpeta validada de kit en un único archivo .crtkit (ZIP estándar)."""
    src_dir = Path(kit_dir)
    _validate_kit_directory(src_dir)

    out_path = Path(out_crtkit)
    if out_path.suffix != KIT_EXTENSION:
        out_path = out_path.with_suffix(KIT_EXTENSION)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(p for p in src_dir.rglob("*") if p.is_file()):
            arcname = file_path.relative_to(src_dir).as_posix()
            zf.write(file_path, arcname=arcname)
    return out_path


def unpack_kit(crtkit_path: str | Path, out_dir: str | Path) -> Path:
    """Extrae un archivo .crtkit bloqueando rutas peligrosas (Zip Slip / symlinks)."""
    archive_path = Path(crtkit_path)
    if not archive_path.is_file():
        raise KitError(f"No existe el kit: {archive_path}")

    dest_root = Path(out_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                member_name = info.filename
                member_path = Path(member_name)
                if member_path.is_absolute() or ".." in member_path.parts:
                    raise KitError(f"Ruta insegura en .crtkit: {member_name!r}")
                # Rechazar enlaces simbólicos Unix (mode >> 16 == 0o120000).
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise KitError(f"No se permiten enlaces simbólicos en .crtkit: {member_name!r}")
                target = (dest_root / member_path).resolve()
                if not target.is_relative_to(dest_root):
                    raise KitError(f"Ruta fuera del directorio destino en .crtkit: {member_name!r}")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(info))
    except zipfile.BadZipFile as exc:
        raise KitError(f"Archivo .crtkit corrupto o no es ZIP válido: {archive_path}") from exc
    return dest_root


def validate_kit(kit_path: str | Path) -> dict[str, object]:
    """Valida tanto una carpeta de kit como un archivo empaquetado .crtkit."""
    target = Path(kit_path)
    if target.is_dir():
        return _validate_kit_directory(target)
    if target.is_file():
        with tempfile.TemporaryDirectory(prefix="caronte_kit_") as tmp:
            extracted = unpack_kit(target, tmp)
            return _validate_kit_directory(extracted)
    raise KitError(f"Ruta de kit inexistente: {target}")


def check_rom_compatibility(kit_path: str | Path, code_bytes: bytes) -> dict[str, object]:
    """Comprueba que el .code de la ROM base del usuario coincida con el kit."""
    manifest = validate_kit(kit_path)
    base_rom = manifest["base_rom"]
    assert isinstance(base_rom, dict)
    expected_sha = base_rom["code_sha256"]
    actual_sha = sha256_bytes(code_bytes)
    if actual_sha != expected_sha:
        raise KitCompatibilityError(
            f"La ROM base no coincide con el kit ({base_rom.get('product_code', '?')}): "
            f"esperado {expected_sha[:12]}..., recibido {actual_sha[:12]}..."
        )
    return manifest
