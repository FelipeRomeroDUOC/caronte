"""Cliente TCP mínimo del GDB Remote Serial Protocol (RSP) para Azahar.

Decisión de proyecto: Azahar 2127 incluye un GDB stub (--gdbport 24689) que
permite frenar la CPU real del juego en un punto exacto (por ejemplo un salto
indirecto blx rX o ldrlo pc) y leer registros y RAM sin modificar el emulador.
Usar Python estándar sobre TCP evita depender de wrappers frágiles de gdb y
reutiliza directamente CpuState, Snapshot y save_snapshot de verifier.py.

Regla de honestidad: cualquier checksum inválido, paquete de error (E..) o
respuesta truncada lanza GdbProtocolError en lugar de devolver datos corruptos.
"""

from __future__ import annotations

from pathlib import Path
import socket
import struct

from caronte.disasm import CpuMode
from caronte.verifier import CpuState, Snapshot, save_snapshot

_DEFAULT_CHUNK_SIZE = 1024
_MAX_PACKET_RETRIES = 3


class GdbProtocolError(RuntimeError):
    """Error de comunicación o validación del protocolo GDB RSP."""


def _rsp_checksum(payload: bytes) -> int:
    return sum(payload) & 0xFF


def _frame_packet(payload: bytes) -> bytes:
    chk = _rsp_checksum(payload)
    return b"$" + payload + f"#{chk:02x}".encode("ascii")


def _expand_rsp_rle(payload: bytes) -> bytes:
    """Expande codificación RLE ('*' + len+29) y escapes ('}' ^ 0x20) de RSP."""
    out = bytearray()
    i = 0
    length = len(payload)
    while i < length:
        byte = payload[i]
        if byte == ord("}") and i + 1 < length:
            out.append(payload[i + 1] ^ 0x20)
            i += 2
        elif byte == ord("*") and i + 1 < length and out:
            repeat = payload[i + 1] - 29
            if repeat < 0:
                raise GdbProtocolError(f"Conteo RLE inválido en respuesta RSP: {repeat}")
            out.extend([out[-1]] * repeat)
            i += 2
        else:
            out.append(byte)
            i += 1
    return bytes(out)


def _check_error_packet(reply: bytes, context: str) -> None:
    if reply.startswith(b"E") and len(reply) in (3, 4):
        raise GdbProtocolError(f"Error GDB en {context}: {reply.decode('ascii', errors='replace')}")


def _decode_arm_registers(raw: bytes) -> CpuState:
    """Decodifica el paquete 'g' ARMv6 en un CpuState de verifier.py.

    Soporta el formato compacto actual (r0..r15 + cpsr, opcionalmente seguido
    de s0..s31 + fpscr) y el formato clásico con relleno FPA (168 bytes).
    """
    if len(raw) < 68:
        raise GdbProtocolError(f"Paquete de registros ARM demasiado corto: {len(raw)} bytes")

    regs = struct.unpack_from("<16I", raw, 0)
    if len(raw) == 168:
        # Formato ARM clásico: r0..r15 (64) + f0..f7 (96) + fps (4) + cpsr (4).
        cpsr = struct.unpack_from("<I", raw, 164)[0]
        return CpuState(regs=regs, cpsr=cpsr)

    # Formato compacto / target.xml: r0..r15 (64) + cpsr (4) [+ VFP s0..s31 (128) + fpscr (4)].
    cpsr = struct.unpack_from("<I", raw, 64)[0]
    if len(raw) >= 200:
        s_regs = struct.unpack_from("<32I", raw, 68)
        fpscr = struct.unpack_from("<I", raw, 196)[0]
        return CpuState(regs=regs, cpsr=cpsr, s=s_regs, fpscr=fpscr)
    return CpuState(regs=regs, cpsr=cpsr)


class GdbClient:
    """Cliente síncrono del GDB stub de Azahar sobre TCP local."""

    def __init__(self, host: str = "127.0.0.1", port: int = 24689, timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buffer = bytearray()

    def connect(self) -> None:
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._sock = sock
        self._buffer.clear()

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None
                self._buffer.clear()

    def __enter__(self) -> GdbClient:
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _require_socket(self) -> socket.socket:
        if self._sock is None:
            raise GdbProtocolError("No hay conexión activa con el GDB stub")
        return self._sock

    def _read_byte(self, timeout: float | None = None) -> int:
        sock = self._require_socket()
        prev_timeout = sock.gettimeout()
        if timeout is not None:
            sock.settimeout(timeout)
        try:
            while not self._buffer:
                chunk = sock.recv(4096)
                if not chunk:
                    raise GdbProtocolError("Conexión cerrada por el GDB stub")
                self._buffer.extend(chunk)
            return self._buffer.pop(0)
        finally:
            if timeout is not None:
                sock.settimeout(prev_timeout)

    def _recv_packet(self, timeout: float | None = None) -> bytes:
        sock = self._require_socket()
        while True:
            ch = self._read_byte(timeout=timeout)
            if ch == ord("+") or ch == ord("-"):
                continue
            if ch == ord("$"):
                break

        payload = bytearray()
        while True:
            ch = self._read_byte(timeout=timeout)
            if ch == ord("#"):
                break
            payload.append(ch)

        chk_hex = bytes([self._read_byte(timeout=timeout), self._read_byte(timeout=timeout)])
        try:
            expected_chk = int(chk_hex.decode("ascii"), 16)
        except ValueError as exc:
            sock.sendall(b"-")
            raise GdbProtocolError(f"Checksum RSP ilegible: {chk_hex!r}") from exc

        actual_chk = _rsp_checksum(payload)
        if actual_chk != expected_chk:
            sock.sendall(b"-")
            raise GdbProtocolError(
                f"Checksum RSP inválido (esperado=0x{expected_chk:02x}, recibido=0x{actual_chk:02x})"
            )

        sock.sendall(b"+")
        return _expand_rsp_rle(bytes(payload))

    def send_command(self, payload: bytes, *, timeout: float | None = None) -> bytes:
        sock = self._require_socket()
        frame = _frame_packet(payload)
        for _attempt in range(_MAX_PACKET_RETRIES):
            sock.sendall(frame)
            ack = self._read_byte(timeout=timeout)
            if ack == ord("+"):
                return self._recv_packet(timeout=timeout)
            if ack == ord("-"):
                continue
            if ack == ord("$"):
                # Algunos stubs omiten el '+' si responden directamente.
                self._buffer.insert(0, ack)
                return self._recv_packet(timeout=timeout)
            raise GdbProtocolError(f"Respuesta ACK inesperada del GDB stub: 0x{ack:02x}")
        raise GdbProtocolError("El GDB stub rechazó repetidamente el paquete enviado")

    def read_raw_registers(self) -> bytes:
        reply = self.send_command(b"g")
        _check_error_packet(reply, "read_registers")
        try:
            return bytes.fromhex(reply.decode("ascii"))
        except ValueError as exc:
            raise GdbProtocolError("Paquete de registros RSP no es hexadecimal válido") from exc

    def read_registers(self) -> CpuState:
        return _decode_arm_registers(self.read_raw_registers())

    def read_memory(self, address: int, size: int, *, chunk_size: int = _DEFAULT_CHUNK_SIZE) -> bytes:
        if address < 0 or size < 0 or chunk_size <= 0:
            raise ValueError("Dirección, tamaño y chunk_size deben ser no negativos (chunk_size > 0)")
        result = bytearray()
        remaining = size
        cursor = address
        while remaining > 0:
            step = min(remaining, chunk_size)
            cmd = f"m{cursor:x},{step:x}".encode("ascii")
            reply = self.send_command(cmd)
            _check_error_packet(reply, f"read_memory(0x{cursor:08X}, {step})")
            try:
                data = bytes.fromhex(reply.decode("ascii"))
            except ValueError as exc:
                raise GdbProtocolError(
                    f"Respuesta de memoria no hexadecimal en 0x{cursor:08X}"
                ) from exc
            if len(data) != step:
                raise GdbProtocolError(
                    f"Lectura truncada en 0x{cursor:08X}: pedidos {step} B, recibidos {len(data)} B"
                )
            result.extend(data)
            cursor += step
            remaining -= step
        return bytes(result)

    def set_breakpoint(self, address: int, *, kind: int = 4) -> None:
        reply = self.send_command(f"Z0,{address:x},{kind:x}".encode("ascii"))
        if reply != b"OK":
            raise GdbProtocolError(
                f"No se pudo colocar breakpoint en 0x{address:08X}: {reply.decode('ascii', errors='replace')}"
            )

    def remove_breakpoint(self, address: int, *, kind: int = 4) -> None:
        reply = self.send_command(f"z0,{address:x},{kind:x}".encode("ascii"))
        if reply != b"OK":
            raise GdbProtocolError(
                f"No se pudo quitar breakpoint en 0x{address:08X}: {reply.decode('ascii', errors='replace')}"
            )

    def continue_until_stop(self, *, timeout_s: float = 30.0) -> str:
        reply = self.send_command(b"c", timeout=timeout_s)
        text = reply.decode("ascii", errors="replace")
        if not text or text[0] not in ("T", "S", "W", "X"):
            raise GdbProtocolError(f"Respuesta de parada RSP inesperada: '{text}'")
        return text

    def interrupt(self) -> None:
        self._require_socket().sendall(b"\x03")

    def detach(self) -> None:
        if self._sock is None:
            return
        try:
            self.send_command(b"D", timeout=2.0)
        except (GdbProtocolError, OSError):
            pass
        finally:
            self.close()

    def query_target_xml(self, offset: int = 0, length: int = 4096) -> str:
        reply = self.send_command(
            f"qXfer:features:read:target.xml:{offset:x},{length:x}".encode("ascii")
        )
        return reply.decode("ascii", errors="replace")

    def capture_snapshot(
        self,
        base_path: str | Path,
        mem_base: int,
        mem_size: int,
        *,
        start_address: int | None = None,
        mode: CpuMode | None = None,
        stop_address: int = 0xE0000000,
    ) -> tuple[Path, Path]:
        """Captura CPU + región de RAM y guarda un snapshot listo para verifier.py."""
        cpu = self.read_registers()
        ram = self.read_memory(mem_base, mem_size)
        if mode is None:
            mode = "thumb" if (cpu.cpsr & 0x20) else "arm"
        entry = cpu.regs[15] if start_address is None else start_address
        snapshot = Snapshot(
            mode=mode,
            start_address=entry,
            initial_cpu=cpu,
            mem_base=mem_base,
            initial_mem=ram,
            stop_address=stop_address,
        )
        return save_snapshot(snapshot, base_path)
