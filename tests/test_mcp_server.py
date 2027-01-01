"""Pruebas de comportamiento real para caronte.mcp_server usando compilación y Unicorn reales.

Decisión de proyecto (Reglas 4 y 5): las pruebas crean workspaces temporales en
tmp_path con instrucciones ARMv6 mínimas, sin ROMs ni mocks del verificador.
Efecto práctico: validan el ciclo CEGIS completo y el candado anti-trampa de
mark_verified exactamente como los verá un agente conectado por MCP.
"""

import asyncio
import json
from pathlib import Path

import pytest

from caronte.mcp_server import CegisWorkspace, WorkspaceError, create_mcp_server
from caronte.verifier import CpuState, Snapshot, save_snapshot


def _make_snapshot(code: bytes, regs: dict[int, int]) -> Snapshot:
    mem = bytearray(0x1000)
    mem[: len(code)] = code
    reg_list = [0] * 16
    for idx, val in regs.items():
        reg_list[idx] = val
    return Snapshot(
        mode="arm",
        start_address=0x00100000,
        initial_cpu=CpuState(regs=tuple(reg_list)),
        mem_base=0x00100000,
        initial_mem=bytes(mem),
    )


def _seed_block(
    root: Path,
    block_id: str,
    code: bytes,
    snapshots: list[Snapshot],
    *,
    disasm_text: str = "add r0, r1, r2\nbx lr",
    check_flags: bool = False,
) -> Path:
    block_dir = root / "blocks" / block_id
    block_dir.mkdir(parents=True, exist_ok=True)
    snap_names = []
    for idx, snap in enumerate(snapshots):
        json_path, _ = save_snapshot(snap, block_dir / f"snap_{idx}")
        snap_names.append(json_path.name)

    metadata = {
        "address": "0x00100000",
        "mode": "arm",
        "status": "pending",
        "disasm": disasm_text,
        "unsupported": [],
        "check_flags": check_flags,
        "snapshots": snap_names,
    }
    (block_dir / "block.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return block_dir


def test_get_next_block_returns_pending_and_reports_empty(tmp_path: Path) -> None:
    empty_ws = CegisWorkspace(tmp_path / "empty")
    assert empty_ws.get_next_block()["status"] == "empty"

    ws_root = tmp_path / "ws"
    add_code = bytes.fromhex("02 00 81 E0  1E FF 2F E1")  # add r0, r1, r2 ; bx lr
    _seed_block(ws_root, "fn_add", add_code, [_make_snapshot(add_code, {1: 2, 2: 3})])

    ws = CegisWorkspace(ws_root)
    nxt = ws.get_next_block()
    assert nxt["block_id"] == "fn_add"
    assert nxt["status"] == "pending"
    assert "add r0, r1, r2" in nxt["disasm"]
    assert len(nxt["snapshots"]) == 1


def test_full_cegis_loop_fail_then_fix_then_verify_and_save(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    add_code = bytes.fromhex("02 00 81 E0  1E FF 2F E1")
    _seed_block(ws_root, "fn_add", add_code, [_make_snapshot(add_code, {1: 10, 2: 5})])
    ws = CegisWorkspace(ws_root)

    buggy_c = (
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {"
        " (void)mem; (void)b; (void)s; cpu->r[0] = cpu->r[1] + cpu->r[2] + 1; }"
    )
    ws.submit_candidate("fn_add", buggy_c)
    fail_res = ws.verify_candidate("fn_add")
    assert fail_res["passed"] is False
    assert "r0" in fail_res["feedback"]

    fixed_c = (
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {"
        " (void)mem; (void)b; (void)s; cpu->r[0] = cpu->r[1] + cpu->r[2]; }"
    )
    ws.submit_candidate("fn_add", fixed_c)
    pass_res = ws.verify_candidate("fn_add")
    assert pass_res["passed"] is True

    approved = ws.mark_verified("fn_add")
    assert approved["status"] == "verified"
    assert (ws_root / "verified" / "fn_add.c").is_file()
    assert (ws_root / "verified" / "fn_add.json").is_file()
    assert ws.get_next_block()["status"] == "empty"


def test_mark_verified_blocks_unverified_failed_or_stale_candidates(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    add_code = bytes.fromhex("02 00 81 E0  1E FF 2F E1")
    _seed_block(ws_root, "fn_guard", add_code, [_make_snapshot(add_code, {1: 4, 2: 6})])
    ws = CegisWorkspace(ws_root)

    good_c = (
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {"
        " (void)mem; (void)b; (void)s; cpu->r[0] = cpu->r[1] + cpu->r[2]; }"
    )
    bad_c = (
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {"
        " (void)mem; (void)b; (void)s; cpu->r[0] = 999; }"
    )

    # Caso 1: nunca verificado.
    ws.submit_candidate("fn_guard", good_c)
    with pytest.raises(WorkspaceError, match="no ha sido verificado"):
        ws.mark_verified("fn_guard")

    # Caso 2: último resultado fue FAIL.
    ws.submit_candidate("fn_guard", bad_c)
    assert ws.verify_candidate("fn_guard")["passed"] is False
    with pytest.raises(WorkspaceError, match="falló"):
        ws.mark_verified("fn_guard")

    # Caso 3: pasó PASS, pero luego se modificó el código sin re-verificar.
    ws.submit_candidate("fn_guard", good_c)
    assert ws.verify_candidate("fn_guard")["passed"] is True
    ws.submit_candidate("fn_guard", bad_c)
    with pytest.raises(WorkspaceError, match="no ha sido verificado"):
        ws.mark_verified("fn_guard")

    assert not (ws_root / "verified" / "fn_guard.c").exists()


def test_verifies_against_multiple_snapshots_to_catch_hardcoded_cheats(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    add_code = bytes.fromhex("02 00 81 E0  1E FF 2F E1")
    _seed_block(
        ws_root,
        "fn_multi",
        add_code,
        [
            _make_snapshot(add_code, {1: 2, 2: 3}),
            _make_snapshot(add_code, {1: 10, 2: 20}),
        ],
    )
    ws = CegisWorkspace(ws_root)

    cheat_c = (
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {"
        " (void)mem; (void)b; (void)s; cpu->r[0] = 5; }"
    )
    ws.submit_candidate("fn_multi", cheat_c)
    fail_res = ws.verify_candidate("fn_multi")
    assert fail_res["passed"] is False
    assert fail_res["failed_snapshot"] == "snap_1.json"
    assert "0x0000001E" in fail_res["feedback"]  # 30

    real_c = (
        "void caronte_fn(CaronteCpu *cpu, uint8_t *mem, uint32_t b, uint32_t s) {"
        " (void)mem; (void)b; (void)s; cpu->r[0] = cpu->r[1] + cpu->r[2]; }"
    )
    ws.submit_candidate("fn_multi", real_c)
    pass_res = ws.verify_candidate("fn_multi")
    assert pass_res["passed"] is True
    assert pass_res["snapshots_checked"] == 2


def test_rejects_missing_or_traversal_block_ids(tmp_path: Path) -> None:
    ws = CegisWorkspace(tmp_path / "ws")

    with pytest.raises(WorkspaceError, match="No existe"):
        ws.submit_candidate("no_existe", "void caronte_fn(CaronteCpu *c, uint8_t *m, uint32_t b, uint32_t s) {}")

    with pytest.raises(WorkspaceError, match="inválido"):
        ws.verify_candidate("../../escape")


def test_mcp_server_registers_all_four_cegis_tools(tmp_path: Path) -> None:
    server = create_mcp_server(tmp_path / "ws")
    tool_names = {tool.name for tool in asyncio.run(server.list_tools())}
    assert tool_names == {
        "get_next_block",
        "submit_candidate",
        "verify_candidate",
        "mark_verified",
    }
