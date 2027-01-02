"""Interfaz de línea de comandos de Caronte (python3 -m caronte.cli).

Decisión de proyecto: unir extracción, descubrimiento, pistas en vivo,
recompilación ARMv6->C, traducción de shaders PICA200->GLSL, comparación visual
y empaquetado de kits .crtkit bajo una única entrada con argparse (cero
dependencias externas y sin acoplar ningún módulo existente).

Efecto práctico: tanto quien crea un kit como quien aplica un .crtkit a su
propia ROM desencriptada puede hacerlo con un solo comando y mensajes claros en
español si algo falla.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Sequence

from caronte.discovery import discover_entry_points
from caronte.extractor import ExtractorError, extract_3ds
from caronte.hints import load_hints, merge_entry_points
from caronte.kit import (
    VALID_VERIFICATION_STATUSES,
    KitError,
    ShaderMetadata,
    build_kit,
    check_rom_compatibility,
    pack_kit,
    sha256_bytes,
    unpack_kit,
    validate_kit,
)
from caronte.pica_glsl import ShaderTranslateError, translate_vertex_shader_to_glsl
from caronte.pica_shader import ShaderParseError, find_dvlb_offsets, parse_dvlb
from caronte.recompiler import RecompilerError, emit_single_c_unit, emit_split_c_units, recompile_text
from caronte.verifier import CARONTE_C_PREAMBLE
from caronte.visual_diff import compare_images

_HANDLED_ERRORS = (
    ExtractorError,
    KitError,
    RecompilerError,
    ShaderParseError,
    ShaderTranslateError,
    ValueError,
    OSError,
)


def _collect_shader_metadata(code_bytes: bytes) -> list[ShaderMetadata]:
    shaders: list[ShaderMetadata] = []
    for offset in find_dvlb_offsets(code_bytes):
        lib = parse_dvlb(code_bytes, offset)
        entry = lib.entries[0]
        raw_insns = b"".join(word.to_bytes(4, "little") for word in lib.program.instructions)
        shaders.append(
            ShaderMetadata(
                code_offset=offset,
                sha256=sha256_bytes(raw_insns),
                shader_type=entry.shader_type,
                inputs=tuple(u.name for u in entry.uniforms if u.register_kind == "input"),
                outputs=tuple(o.semantic for o in entry.outputs),
            )
        )
    return shaders


def _cmd_inspect(args: argparse.Namespace) -> int:
    game = extract_3ds(args.rom)
    disc = discover_entry_points(game.code, game.layout, min_run_length=args.min_run)
    shaders = _collect_shader_metadata(game.code)
    arm_entries = sum(1 for _addr, mode in disc.entry_points if mode == "arm")
    thumb_entries = len(disc.entry_points) - arm_entries
    layout = game.layout
    print(f"Title ID:       0x{game.title_id:016X}")
    print(f"Product Code:   {game.product_code}")
    print(f"code_sha256:    {sha256_bytes(game.code)}")
    print(f".code comprim.: {'sí (BLZ)' if game.code_was_compressed else 'no'}")
    print(
        f"Memoria:        .text=0x{layout.text.address:08X} ({layout.text.size} B), "
        f".rodata=0x{layout.rodata.address:08X} ({layout.rodata.size} B), "
        f".data=0x{layout.data.address:08X} ({layout.data.size} B)"
    )
    print(f"Entradas:       {len(disc.entry_points)} (ARM={arm_entries}, Thumb={thumb_entries})")
    print(f"Shaders DVLB:   {len(shaders)}")
    return 0


def _cmd_kit_build(args: argparse.Namespace) -> int:
    game = extract_3ds(args.rom)
    hints = load_hints(args.hints) if args.hints else []
    shaders = _collect_shader_metadata(game.code)
    with tempfile.TemporaryDirectory(prefix="caronte_build_") as tmp:
        kit_dir = build_kit(
            Path(tmp) / "kit",
            title_id=f"{game.title_id:016X}",
            product_code=game.product_code,
            code_bytes=game.code,
            hints=hints,
            shaders=shaders,
            verification_status=args.status,
        )
        out_path = pack_kit(kit_dir, args.output)
    print(f"Kit creado: {out_path} ({out_path.stat().st_size:,} bytes)")
    print(f"Estado: {args.status} | Pistas: {len(hints)} | Shaders: {len(shaders)}")
    return 0


def _cmd_kit_validate(args: argparse.Namespace) -> int:
    if args.rom:
        game = extract_3ds(args.rom)
        manifest = check_rom_compatibility(args.kit, game.code)
        print("Kit válido y compatible con la ROM base.")
    else:
        manifest = validate_kit(args.kit)
        print("Kit válido.")
    base_rom = manifest["base_rom"]
    assert isinstance(base_rom, dict)
    print(
        f"Producto: {base_rom.get('product_code')} | "
        f"Title ID: {base_rom.get('title_id')} | "
        f"Estado: {manifest.get('verification_status')}"
    )
    print(f"Conteos: {manifest.get('counts')}")
    return 0


def _load_kit_hints(kit_path: Path, manifest: dict[str, object]):
    files = manifest["files"]
    assert isinstance(files, dict)
    hints_name = files.get("hints")
    if not isinstance(hints_name, str):
        return []
    if kit_path.is_dir():
        return load_hints(kit_path / hints_name)
    with tempfile.TemporaryDirectory(prefix="caronte_apply_") as tmp:
        extracted = unpack_kit(kit_path, tmp)
        return load_hints(extracted / hints_name)


def _cmd_apply(args: argparse.Namespace) -> int:
    kit_path = Path(args.kit)
    game = extract_3ds(args.rom)
    manifest = check_rom_compatibility(kit_path, game.code)
    hints = _load_kit_hints(kit_path, manifest)

    disc = discover_entry_points(game.code, game.layout, min_run_length=args.min_run)
    # Incluir siempre la entrada principal de .text por si una ROM pequeña no tiene tablas de punteros.
    static_entries = [(game.layout.text.address, "arm"), *disc.entry_points]
    merged_entries = merge_entry_points(static_entries, hints)

    result = recompile_text(
        game.code,
        game.layout,
        entry_points=merged_entries,
        allow_svc_hooks=bool(args.svc_hooks),
    )
    if not result.lifted_functions:
        raise RecompilerError("No se encontraron funciones ARM para recompilar.")

    out_dir = Path(args.output)
    shaders_dir = out_dir / "shaders"
    shaders_dir.mkdir(parents=True, exist_ok=True)

    entry_addr = (
        game.layout.text.address
        if game.layout.text.address in result.lifted_functions
        else min(result.lifted_functions)
    )
    if args.chunk_size < 0:
        raise ValueError("--chunk-size debe ser >= 0.")
    if args.chunk_size == 0:
        c_unit = CARONTE_C_PREAMBLE + "\n" + emit_single_c_unit(result, entry_addr)
        (out_dir / "functions.c").write_text(c_unit, encoding="utf-8")
        c_files = ["functions.c"]
    else:
        src_dir = out_dir / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        units = emit_split_c_units(result, entry_addr, functions_per_file=args.chunk_size)
        for rel_name, content in units.items():
            (src_dir / rel_name).write_text(content, encoding="utf-8")
        c_files = sorted(f"src/{name}" for name in units if name.endswith(".c"))

    translated_shaders = 0
    skipped_shaders: list[dict[str, str]] = []
    for idx, offset in enumerate(find_dvlb_offsets(game.code)):
        lib = parse_dvlb(game.code, offset)
        try:
            glsl = translate_vertex_shader_to_glsl(lib, 0)
        except ShaderTranslateError as exc:
            skipped_shaders.append({"offset": f"0x{offset:08X}", "reason": str(exc)})
            continue
        (shaders_dir / f"shader_{idx:02d}.vert").write_text(glsl, encoding="utf-8")
        translated_shaders += 1

    complete = sum(1 for fn in result.lifted_functions.values() if fn.fully_lifted)
    total_insns = sum(fn.instruction_count for fn in result.lifted_functions.values())
    unsupported_insns = sum(len(fn.unsupported) for fn in result.lifted_functions.values())
    report = {
        "base_rom": manifest["base_rom"],
        "kit_status": manifest["verification_status"],
        "arm_functions": len(result.arm_functions),
        "thumb_functions": len(result.thumb_functions),
        "complete_functions": complete,
        "total_instructions": total_insns,
        "translated_instructions": total_insns - unsupported_insns,
        "unsupported_instructions": unsupported_insns,
        "svc_hooks": bool(args.svc_hooks),
        "c_files": len(c_files),
        "shaders_translated": translated_shaders,
        "shaders_skipped": skipped_shaders,
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"Salida generada en: {out_dir}")
    print(
        f"Funciones ARM: {len(result.arm_functions)} "
        f"(completas: {complete}) | Shaders GLSL: {translated_shaders}"
    )
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    result = compare_images(
        args.reference,
        args.candidate,
        diff_map_path=args.out,
        min_ssim=args.min_ssim,
        min_psnr_db=args.min_psnr,
        pixel_tolerance=args.tolerance,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="caronte",
        description="Herramienta offline de Caronte para inspeccionar ROMs 3DS, kits .crtkit y capturas.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspecciona una ROM desencriptada (.3ds/.cci).")
    p_inspect.add_argument("rom", help="Ruta al archivo .3ds/.cci desencriptado.")
    p_inspect.add_argument("--min-run", type=int, default=2, help="Mínimo de punteros seguidos en discovery.")
    p_inspect.set_defaults(handler=_cmd_inspect)

    p_build = sub.add_parser("kit-build", help="Construye un kit .crtkit sin bytes con copyright.")
    p_build.add_argument("rom", help="Ruta a la ROM base desencriptada.")
    p_build.add_argument("-o", "--output", required=True, help="Archivo .crtkit de salida.")
    p_build.add_argument("--hints", help="Archivo hints.json opcional con saltos indirectos.")
    p_build.add_argument(
        "--status",
        choices=sorted(VALID_VERIFICATION_STATUSES),
        default="experimental",
        help="Etiqueta de verificación del kit.",
    )
    p_build.set_defaults(handler=_cmd_kit_build)

    p_val = sub.add_parser("kit-validate", help="Valida una carpeta de kit o un archivo .crtkit.")
    p_val.add_argument("kit", help="Ruta a la carpeta del kit o al archivo .crtkit.")
    p_val.add_argument("--rom", help="ROM base opcional para comprobar compatibilidad SHA-256.")
    p_val.set_defaults(handler=_cmd_kit_validate)

    p_apply = sub.add_parser("apply", help="Aplica un kit .crtkit a la ROM base y genera C + GLSL.")
    p_apply.add_argument("rom", help="Ruta a la ROM base desencriptada.")
    p_apply.add_argument("kit", help="Ruta a la carpeta del kit o archivo .crtkit.")
    p_apply.add_argument("-o", "--output", required=True, help="Carpeta donde escribir la salida.")
    p_apply.add_argument("--min-run", type=int, default=2, help="Mínimo de punteros seguidos en discovery.")
    p_apply.add_argument(
        "--chunk-size",
        type=int,
        default=500,
        help="Funciones por archivo .c (0 genera un único functions.c).",
    )
    p_apply.add_argument(
        "--svc-hooks",
        action="store_true",
        help="Traduce instrucciones svc a llamadas caronte_svc() para enlazar con caronte/hle.",
    )
    p_apply.set_defaults(handler=_cmd_apply)

    p_diff = sub.add_parser("diff", help="Compara dos capturas PNG usando SSIM y PSNR.")
    p_diff.add_argument("reference", help="Imagen PNG de referencia.")
    p_diff.add_argument("candidate", help="Imagen PNG candidata.")
    p_diff.add_argument("--out", help="Ruta opcional para guardar el mapa PNG de diferencias.")
    p_diff.add_argument("--min-ssim", type=float, default=0.95, help="Umbral mínimo de SSIM.")
    p_diff.add_argument("--min-psnr", type=float, default=30.0, help="Umbral mínimo de PSNR en dB.")
    p_diff.add_argument("--tolerance", type=int, default=2, help="Tolerancia por canal (0..255).")
    p_diff.set_defaults(handler=_cmd_diff)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except _HANDLED_ERRORS as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
