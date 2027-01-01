"""Tests del cliente GDB RSP usando un servidor TCP local en loopback."""

from __future__ import annotations

import socket
import struct
import threading
from typing import Callable

import pytest

from caronte.gdb_bridge import GdbClient, GdbProtocolError, _frame_packet
from caronte.verifier import load_snapshot


class _FakeRspServer:
    """Servidor TCP mínimo que habla RSP en un hilo aparte para pruebas reales de red."""

    def __init__(self, handler: Callable[[bytes], bytes]) -> None:
        self._handler = handler
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(1)
        self.port = self._srv.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self.received_commands: list[bytes] = []

    def __enter__(self) -> _FakeRspServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        self._srv.close()
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        try:
            conn, _addr = self._srv.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(2.0)
            buf = bytearray()
            while not self._stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                while b"$" in buf and b"#" in buf:
                    start = buf.index(b"$")
                    end = buf.find(b"#", start)
                    if end == -1 or end + 3 > len(buf):
                        break
                    payload = bytes(buf[start + 1 : end])
                    del buf[: end + 3]
                    self.received_commands.append(payload)
                    conn.sendall(b"+")
                    reply = self._handler(payload)
                    conn.sendall(reply)


def test_rsp_framing_checksum_and_register_decoding() -> None:
    expected_regs = tuple(0x1000 + i for i in range(16))
    expected_cpsr = 0x60000010
    reg_bytes = struct.pack("<16II", *expected_regs, expected_cpsr)
    reg_hex = reg_bytes.hex().encode("ascii")

    corrupt_next = {"flag": False}

    def handler(cmd: bytes) -> bytes:
        assert cmd == b"g"
        if corrupt_next["flag"]:
            # Enviar checksum incorrecto intencionadamente.
            return b"$" + reg_hex + b"#00"
        return _frame_packet(reg_hex)

    with _FakeRspServer(handler) as srv:
        with GdbClient("127.0.0.1", srv.port, timeout=2.0) as client:
            cpu = client.read_registers()
            assert cpu.regs == expected_regs
            assert cpu.cpsr == expected_cpsr

            corrupt_next["flag"] = True
            with pytest.raises(GdbProtocolError, match="Checksum RSP inválido"):
                client.read_registers()


def test_reads_chunked_memory_and_handles_error_packets() -> None:
    base = 0x08000000
    memory = bytes((i * 17 + 3) & 0xFF for i in range(2500))

    def handler(cmd: bytes) -> bytes:
        assert cmd.startswith(b"m")
        addr_hex, size_hex = cmd[1:].decode("ascii").split(",")
        addr = int(addr_hex, 16)
        size = int(size_hex, 16)
        if addr < base or addr + size > base + len(memory):
            return _frame_packet(b"E01")
        off = addr - base
        return _frame_packet(memory[off : off + size].hex().encode("ascii"))

    with _FakeRspServer(handler) as srv:
        with GdbClient("127.0.0.1", srv.port, timeout=2.0) as client:
            got = client.read_memory(base, len(memory), chunk_size=1024)
            assert got == memory
            # 2500 bytes con chunks de 1024 => 3 peticiones (1024 + 1024 + 452).
            assert len(srv.received_commands) == 3

            with pytest.raises(GdbProtocolError, match="E01"):
                client.read_memory(0xDEADBEEF, 16)


def test_breakpoint_continue_and_capture_snapshot_integrates_with_verifier(tmp_path) -> None:
    regs = tuple(0x2000 + i for i in range(15)) + (0x00100120,)
    cpsr = 0x00000010  # modo ARM (bit T = 0)
    reg_hex = struct.pack("<16II", *regs, cpsr).hex().encode("ascii")
    ram = bytes(range(64))

    def handler(cmd: bytes) -> bytes:
        if cmd.startswith(b"Z0,") or cmd.startswith(b"z0,"):
            return _frame_packet(b"OK")
        if cmd == b"c":
            return _frame_packet(b"T05")
        if cmd == b"g":
            return _frame_packet(reg_hex)
        if cmd.startswith(b"m"):
            return _frame_packet(ram.hex().encode("ascii"))
        return _frame_packet(b"")

    with _FakeRspServer(handler) as srv:
        with GdbClient("127.0.0.1", srv.port, timeout=2.0) as client:
            client.set_breakpoint(0x00100120, kind=4)
            stop_reply = client.continue_until_stop(timeout_s=2.0)
            assert stop_reply == "T05"
            client.remove_breakpoint(0x00100120, kind=4)
            json_path, bin_path = client.capture_snapshot(
                tmp_path / "live_shot",
                mem_base=0x08000000,
                mem_size=len(ram),
            )

    assert json_path.exists() and bin_path.exists()
    loaded = load_snapshot(json_path)
    assert loaded.mode == "arm"
    assert loaded.start_address == 0x00100120
    assert loaded.initial_cpu.regs == regs
    assert loaded.initial_cpu.cpsr == cpsr
    assert loaded.mem_base == 0x08000000
    assert loaded.initial_mem == ram
