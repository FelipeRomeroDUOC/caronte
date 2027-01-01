"""Servidor MCP mínimo para ejecutar el bucle CEGIS de Caronte desde un agente externo.

Decisión de proyecto: conectar Caronte mediante MCP sobre stdio permite usar
un harness ya existente (Antigravity, Claude Code u otro) sin meter claves ni
consumo de API de LLM dentro del repositorio. También mantiene la lógica de
cola y verificación en CegisWorkspace, separada del envoltorio MCPServer, para
poder probarla de forma directa sin mocks de red (Regla 5).

Seguridad práctica: mark_verified() exige que el hash SHA-256 del archivo
candidate.c actual coincida con un verify_candidate() que terminó en PASS.
Efecto práctico: un agente no puede aprobar por error un código no verificado
ni editar la solución después de probarla sin volver a validarla contra Unicorn.

Nota de librería: usamos mcp 2.x, donde FastMCP se llama MCPServer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from mcp.server.mcpserver import MCPServer

from caronte.verifier import CARONTE_C_PREAMBLE, load_snapshot, verify_candidate

_VALID_BLOCK_ID = re.compile(r"^[A-Za-z0-9_-]+$")
_STATUS_VERIFIED = "verified"
_STATUS_SUBMITTED = "candidate_submitted"
_STATUS_PENDING = "pending"


class WorkspaceError(Exception):
    """Error al validar identificadores, rutas o estado de un bloque CEGIS."""


def _sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class CegisWorkspace:
    """Gestiona la cola local de bloques pendientes, candidatos y funciones verificadas.

    Decisión de proyecto (Regla 4): el workspace vive en una carpeta local fuera
    de git (por ejemplo, local/), porque puede contener snapshots derivados de
    una ROM real del usuario.
    """

    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.blocks_dir = self.root_dir / "blocks"
        self.verified_dir = self.root_dir / "verified"

    def _resolve_block_dir(self, block_id: str) -> Path:
        # Bloquea traversal de rutas (como '../algo') antes de tocar el disco.
        if not block_id or not _VALID_BLOCK_ID.match(block_id):
            raise WorkspaceError(
                f"Identificador de bloque inválido: '{block_id}'. "
                "Usa solo letras, números, '-' y '_'."
            )
        block_dir = (self.blocks_dir / block_id).resolve()
        blocks_root = self.blocks_dir.resolve()
        if blocks_root not in block_dir.parents:
            raise WorkspaceError(f"Ruta fuera del directorio de bloques: '{block_id}'.")
        if not (block_dir / "block.json").is_file():
            raise WorkspaceError(f"No existe el bloque '{block_id}'.")
        return block_dir

    def _read_metadata(self, block_dir: Path) -> dict[str, Any]:
        return json.loads((block_dir / "block.json").read_text(encoding="utf-8"))

    def _write_metadata(self, block_dir: Path, metadata: dict[str, Any]) -> None:
        (block_dir / "block.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def _snapshot_paths(self, block_dir: Path, metadata: dict[str, Any]) -> list[Path]:
        if "snapshots" in metadata:
            raw_list = metadata["snapshots"]
        elif "snapshot" in metadata:
            raw_list = [metadata["snapshot"]]
        else:
            raise WorkspaceError(f"El bloque '{block_dir.name}' no define ningún snapshot.")
        if not raw_list:
            raise WorkspaceError(f"El bloque '{block_dir.name}' tiene una lista de snapshots vacía.")

        paths: list[Path] = []
        for raw_name in raw_list:
            snap_path = (block_dir / raw_name).resolve()
            if block_dir not in snap_path.parents or not snap_path.is_file():
                raise WorkspaceError(
                    f"Snapshot inválido o ausente '{raw_name}' en el bloque '{block_dir.name}'."
                )
            paths.append(snap_path)
        return paths

    def get_next_block(self) -> dict[str, Any]:
        """Devuelve el siguiente bloque aún no verificado junto con su contexto."""
        if not self.blocks_dir.is_dir():
            return {"status": "empty", "message": "No hay bloques pendientes en el workspace."}

        for entry in sorted(self.blocks_dir.iterdir()):
            meta_file = entry / "block.json"
            if not entry.is_dir() or not meta_file.is_file():
                continue
            metadata = self._read_metadata(entry)
            if metadata.get("status", _STATUS_PENDING) == _STATUS_VERIFIED:
                continue

            snapshot_summaries = []
            for snap_path in self._snapshot_paths(entry, metadata):
                snap = load_snapshot(snap_path)
                snapshot_summaries.append(
                    {
                        "file": snap_path.name,
                        "mode": snap.mode,
                        "start_address": f"0x{snap.start_address:08X}",
                        "mem_base": f"0x{snap.mem_base:08X}",
                        "mem_size": snap.mem_size,
                        "initial_regs": [f"0x{val:08X}" for val in snap.initial_cpu.regs],
                        "initial_cpsr": f"0x{snap.initial_cpu.cpsr:08X}",
                    }
                )

            return {
                "status": metadata.get("status", _STATUS_PENDING),
                "block_id": entry.name,
                "address": metadata.get("address"),
                "mode": metadata.get("mode", "arm"),
                "disasm": metadata.get("disasm", ""),
                "unsupported": metadata.get("unsupported", []),
                "check_flags": bool(metadata.get("check_flags", False)),
                "c_contract": CARONTE_C_PREAMBLE,
                "snapshots": snapshot_summaries,
            }

        return {"status": "empty", "message": "Todos los bloques ya fueron verificados."}

    def submit_candidate(self, block_id: str, c_code: str) -> dict[str, Any]:
        """Guarda el C propuesto para un bloque e invalida cualquier verificación previa."""
        block_dir = self._resolve_block_dir(block_id)
        if not c_code or not c_code.strip():
            raise WorkspaceError("El código C candidato no puede estar vacío.")

        (block_dir / "candidate.c").write_text(c_code, encoding="utf-8")
        # Invalida el veredicto anterior para obligar a re-verificar el nuevo código.
        last_result = block_dir / "last_result.json"
        if last_result.is_file():
            last_result.unlink()

        metadata = self._read_metadata(block_dir)
        metadata["status"] = _STATUS_SUBMITTED
        self._write_metadata(block_dir, metadata)

        return {
            "block_id": block_id,
            "status": _STATUS_SUBMITTED,
            "candidate_sha256": _sha256_text(c_code),
            "message": "Candidato guardado. Ejecuta verify_candidate para comprobarlo contra Unicorn.",
        }

    def verify_candidate(self, block_id: str) -> dict[str, Any]:
        """Compila candidate.c y lo valida contra todos los snapshots del bloque."""
        block_dir = self._resolve_block_dir(block_id)
        candidate_file = block_dir / "candidate.c"
        if not candidate_file.is_file():
            raise WorkspaceError(
                f"El bloque '{block_id}' no tiene un candidato guardado. "
                "Llama primero a submit_candidate."
            )

        c_code = candidate_file.read_text(encoding="utf-8")
        code_hash = _sha256_text(c_code)
        metadata = self._read_metadata(block_dir)
        check_flags = bool(metadata.get("check_flags", False))
        snap_paths = self._snapshot_paths(block_dir, metadata)

        # Se prueban todos los snapshots para evitar soluciones que solo aciertan un caso fijo.
        checked = 0
        for snap_path in snap_paths:
            snapshot = load_snapshot(snap_path)
            result = verify_candidate(snapshot, c_code, check_flags=check_flags)
            checked += 1
            if not result.passed:
                feedback = f"[snapshot: {snap_path.name}]\n{result.format_feedback()}"
                verdict = {
                    "block_id": block_id,
                    "passed": False,
                    "candidate_sha256": code_hash,
                    "snapshots_checked": checked,
                    "failed_snapshot": snap_path.name,
                    "feedback": feedback,
                }
                (block_dir / "last_result.json").write_text(
                    json.dumps(verdict, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                return verdict

        verdict = {
            "block_id": block_id,
            "passed": True,
            "candidate_sha256": code_hash,
            "snapshots_checked": checked,
            "failed_snapshot": None,
            "feedback": f"PASS: {checked}/{checked} snapshot(s) coinciden exactamente con Unicorn.",
        }
        (block_dir / "last_result.json").write_text(
            json.dumps(verdict, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return verdict

    def mark_verified(self, block_id: str) -> dict[str, Any]:
        """Aprueba y copia a verified/ un bloque solo si su código actual pasó Unicorn."""
        block_dir = self._resolve_block_dir(block_id)
        candidate_file = block_dir / "candidate.c"
        last_result_file = block_dir / "last_result.json"

        if not candidate_file.is_file():
            raise WorkspaceError(f"El bloque '{block_id}' no tiene candidato guardado.")
        if not last_result_file.is_file():
            raise WorkspaceError(
                f"El bloque '{block_id}' no ha sido verificado con su código actual. "
                "Ejecuta verify_candidate primero."
            )

        c_code = candidate_file.read_text(encoding="utf-8")
        current_hash = _sha256_text(c_code)
        last_result = json.loads(last_result_file.read_text(encoding="utf-8"))

        if not last_result.get("passed", False):
            raise WorkspaceError(
                f"No se puede aprobar '{block_id}': la última verificación falló."
            )
        if last_result.get("candidate_sha256") != current_hash:
            raise WorkspaceError(
                f"No se puede aprobar '{block_id}': el código cambió tras la última verificación."
            )

        self.verified_dir.mkdir(parents=True, exist_ok=True)
        out_c = self.verified_dir / f"{block_id}.c"
        out_meta = self.verified_dir / f"{block_id}.json"
        out_c.write_text(c_code, encoding="utf-8")

        metadata = self._read_metadata(block_dir)
        metadata["status"] = _STATUS_VERIFIED
        self._write_metadata(block_dir, metadata)

        verified_record = {
            "block_id": block_id,
            "address": metadata.get("address"),
            "mode": metadata.get("mode", "arm"),
            "candidate_sha256": current_hash,
            "snapshots_checked": last_result.get("snapshots_checked", 0),
            "check_flags": bool(metadata.get("check_flags", False)),
        }
        out_meta.write_text(
            json.dumps(verified_record, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return {
            "block_id": block_id,
            "status": _STATUS_VERIFIED,
            "verified_c": str(out_c),
            "message": f"Bloque '{block_id}' aprobado y guardado en verified/.",
        }


def create_mcp_server(workspace_dir: str | Path) -> MCPServer:
    """Construye el servidor MCP conectado al workspace indicado."""
    workspace = CegisWorkspace(workspace_dir)
    server = MCPServer("caronte-cegis")

    @server.tool()
    def get_next_block() -> dict[str, Any]:
        """Obtiene el siguiente bloque ARMv6/Thumb pendiente de verificar."""
        return workspace.get_next_block()

    @server.tool()
    def submit_candidate(block_id: str, c_code: str) -> dict[str, Any]:
        """Guarda una función candidata en C (caronte_fn) para el bloque indicado."""
        return workspace.submit_candidate(block_id, c_code)

    @server.tool()
    def verify_candidate(block_id: str) -> dict[str, Any]:
        """Compila y verifica el candidato actual contra todos los snapshots en Unicorn."""
        return workspace.verify_candidate(block_id)

    @server.tool()
    def mark_verified(block_id: str) -> dict[str, Any]:
        """Marca el bloque como verificado y lo guarda en verified/ tras un PASS vigente."""
        return workspace.mark_verified(block_id)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor MCP CEGIS de Caronte (stdio)")
    parser.add_argument(
        "--workspace",
        default="local/cegis",
        help="Carpeta local con blocks/ y verified/ (fuera de git).",
    )
    args = parser.parse_args()
    server = create_mcp_server(args.workspace)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
