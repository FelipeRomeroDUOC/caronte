"""Pruebas reales del runtime HLE C11 (caronte/hle/caronte_hle.c) compilado con gcc.

Decisión de proyecto (Regla 5): cada caso enlaza el caronte_hle.c real junto a
funciones ARM traducidas por lifter.py con allow_svc_hooks=True y comprueba
respuestas reales del ABI de Horizon OS (códigos de error, handles, IPC y reloj).
"""

from __future__ import annotations

import ctypes
from pathlib import Path
import struct
import subprocess

from caronte.lifter import lift_function
from caronte.verifier import CARONTE_C_PREAMBLE, _CtypesCpu, _find_c_compiler

_HLE_DIR = Path(__file__).resolve().parent.parent / "caronte" / "hle"
_HLE_C = _HLE_DIR / "caronte_hle.c"


def _build_hle_lib(tmp_path: Path, extra_c: str, lifted_c: str = "") -> ctypes.CDLL:
    driver_src = tmp_path / "hle_driver.c"
    so_path = tmp_path / "hle_test.so"
    driver_src.write_text(
        "#include <stddef.h>\n"
        '#include "caronte_hle.h"\n'
        + ("" if not lifted_c else lifted_c + "\n")
        + extra_c
        + "\n",
        encoding="utf-8",
    )
    compiler = _find_c_compiler()
    hle_obj = tmp_path / "caronte_hle.o"
    c_flags = ["-fPIC", "-O1", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{_HLE_DIR}"]
    comp_hle = subprocess.run(
        [compiler, "-c", *c_flags, "-o", str(hle_obj), str(_HLE_C)],
        capture_output=True,
        text=True,
    )
    assert comp_hle.returncode == 0, comp_hle.stderr or comp_hle.stdout

    driver_flags = [*c_flags, *(["-Wno-unused-function"] if lifted_c else [])]
    proc = subprocess.run(
        [
            compiler,
            "-shared",
            *driver_flags,
            "-o",
            str(so_path),
            str(hle_obj),
            str(driver_src),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return ctypes.CDLL(str(so_path))


def _call_svc_helper(lib: ctypes.CDLL, cpu: _CtypesCpu, mem: ctypes.Array, base: int, imm: int) -> None:
    lib.caronte_svc.argtypes = [
        ctypes.POINTER(_CtypesCpu),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    lib.caronte_svc(ctypes.byref(cpu), mem, base, len(mem), imm)


def test_hle_events_mutex_wait_and_close_handle(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
void test_init(void) {
    caronte_hle_init(&g_ctx, NULL);
    caronte_hle_set_active(&g_ctx);
}
""",
    )
    lib.test_init()
    cpu = _CtypesCpu()
    mem = ctypes.create_string_buffer(0x100)

    # Evento ONESHOT (resetType=0): timeout inicial -> signal -> ok -> auto-reset -> timeout.
    cpu.r[1] = 0
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x17)
    assert cpu.r[0] == 0
    ev_oneshot = cpu.r[1]

    cpu.r[0] = ev_oneshot
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0x09401BFE

    cpu.r[0] = ev_oneshot
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x18)
    assert cpu.r[0] == 0

    cpu.r[0] = ev_oneshot
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0

    cpu.r[0] = ev_oneshot
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0x09401BFE

    # Evento STICKY (resetType=1): sigue señalizado hasta ClearEvent (0x19).
    cpu.r[1] = 1
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x17)
    assert cpu.r[0] == 0
    ev_sticky = cpu.r[1]

    cpu.r[0] = ev_sticky
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x18)
    assert cpu.r[0] == 0
    for _ in range(2):
        cpu.r[0] = ev_sticky
        _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
        assert cpu.r[0] == 0

    cpu.r[0] = ev_sticky
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x19)
    assert cpu.r[0] == 0
    cpu.r[0] = ev_sticky
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0x09401BFE

    # Mutex bloqueado al crear (initialLocked=1): timeout -> ReleaseMutex -> acquire -> timeout.
    cpu.r[1] = 1
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x13)
    assert cpu.r[0] == 0
    mtx = cpu.r[1]

    cpu.r[0] = mtx
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0x09401BFE

    cpu.r[0] = mtx
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x14)
    assert cpu.r[0] == 0

    cpu.r[0] = mtx
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0

    cpu.r[0] = mtx
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x24)
    assert cpu.r[0] == 0x09401BFE

    # CloseHandle (0x23) invalida el handle para usos posteriores.
    cpu.r[0] = mtx
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x23)
    assert cpu.r[0] == 0
    cpu.r[0] = mtx
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x14)
    assert cpu.r[0] == 0xD8E007F7


def test_hle_connect_to_port_and_send_sync_request_ipc(tmp_path: Path) -> None:
    # Código ARM real traducido por lifter.py con hooks SVC:
    # svc #0x2d (ConnectToPort) ; mov r0, r1 ; svc #0x32 (SendSyncRequest) ; bx lr
    code = struct.pack("<IIII", 0xEF00002D, 0xE1A00001, 0xEF000032, 0xE12FFF1E)
    lifted = lift_function(code, 0x00100000, 0x00100000, len(code), allow_svc_hooks=True)
    assert lifted.fully_lifted is True

    # Confirmar que verifier.py lee exactamente el mismo caronte_cpu.h.
    assert "CARONTE_CPU_H" in CARONTE_C_PREAMBLE

    lib = _build_hle_lib(
        tmp_path,
        """
#include <string.h>
static CaronteHleContext g_ctx;
static char g_last_port[16];
static uint16_t g_last_cmd = 0;
static uint8_t g_last_normal = 0;
static uint8_t g_last_translate = 0;

static uint32_t handle_ipc(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)user_data; (void)cpu; (void)mem; (void)mem_base; (void)mem_size;
    strncpy(g_last_port, req->port_name, sizeof(g_last_port) - 1u);
    g_last_port[sizeof(g_last_port) - 1u] = '\\0';
    g_last_cmd = req->command_id;
    g_last_normal = req->normal_params;
    g_last_translate = req->translate_params;
    return 0x12345678u;
}

void test_init(void) {
    CaronteHleCallbacks cb = {0};
    cb.on_ipc_request = handle_ipc;
    caronte_hle_init(&g_ctx, &cb);
    caronte_hle_set_active(&g_ctx);
}
const char *last_port(void) { return g_last_port; }
uint32_t last_cmd(void) { return g_last_cmd; }
uint32_t last_normal(void) { return g_last_normal; }
uint32_t last_translate(void) { return g_last_translate; }
""",
        lifted_c=lifted.c_code,
    )
    lib.test_init()
    lib.last_port.restype = ctypes.c_char_p

    mem_base = 0x00100000
    raw = bytearray(0x400)
    # Nombre de puerto en 0x00100040 y cabecera IPC en TLS + 0x80 (0x00100280).
    raw[0x40:0x45] = b"srv:\x00"
    ipc_header = (0x0005 << 16) | (2 << 6) | 1
    struct.pack_into("<I", raw, 0x280, ipc_header)
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))

    cpu = _CtypesCpu()
    cpu.r[1] = mem_base + 0x40
    cpu.tls = mem_base + 0x200
    lib.caronte_fn.argtypes = [ctypes.POINTER(_CtypesCpu), ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    lib.caronte_fn(ctypes.byref(cpu), mem, mem_base, len(raw))

    assert cpu.r[0] == 0x12345678
    assert lib.last_port() == b"srv:"
    assert lib.last_cmd() == 5
    assert lib.last_normal() == 2
    assert lib.last_translate() == 1


def test_hle_ticks_and_process_thread_ids(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
static uint64_t fake_ticks(void *user_data) {
    (void)user_data;
    return 0x0123456789ABCDEFull;
}
void test_init(void) {
    CaronteHleCallbacks cb = {0};
    cb.get_ticks = fake_ticks;
    caronte_hle_init(&g_ctx, &cb);
    g_ctx.process_id = 42u;
    g_ctx.thread_id = 7u;
    caronte_hle_set_active(&g_ctx);
}
""",
    )
    lib.test_init()
    cpu = _CtypesCpu()
    mem = ctypes.create_string_buffer(0x100)

    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x28)
    assert cpu.r[0] == 0x89ABCDEF
    assert cpu.r[1] == 0x01234567

    cpu.r[1] = 0xFFFF8001
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x35)
    assert cpu.r[0] == 0
    assert cpu.r[1] == 42

    cpu.r[1] = 0xFFFF8000
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x37)
    assert cpu.r[0] == 0
    assert cpu.r[1] == 7


def test_hle_reports_unimplemented_svc_exit_and_break_honestly(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
static uint32_t g_last_unimpl = 0;
static uint32_t g_exited = 0;
static uint32_t g_break_reason = 0;

static void on_unimpl(void *user_data, uint32_t imm, CaronteCpu *cpu) {
    (void)user_data; (void)cpu;
    g_last_unimpl = imm;
}
static void on_exit_cb(void *user_data) {
    (void)user_data;
    g_exited = 1u;
}
static void on_break_cb(void *user_data, uint32_t reason) {
    (void)user_data;
    g_break_reason = reason;
}
void test_init(void) {
    CaronteHleCallbacks cb = {0};
    cb.on_unimplemented_svc = on_unimpl;
    cb.on_exit = on_exit_cb;
    cb.on_break = on_break_cb;
    caronte_hle_init(&g_ctx, &cb);
    caronte_hle_set_active(&g_ctx);
}
uint32_t last_unimpl(void) { return g_last_unimpl; }
uint32_t did_exit(void) { return g_exited; }
uint32_t break_reason(void) { return g_break_reason; }
""",
    )
    lib.test_init()
    cpu = _CtypesCpu()
    mem = ctypes.create_string_buffer(0x100)

    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x55)
    assert cpu.r[0] == 0xF8C007F4
    assert lib.last_unimpl() == 0x55

    cpu.r[0] = 0xDEADBEEF
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x32)
    assert cpu.r[0] == 0xD8E007F7

    cpu.r[0] = 2
    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x3C)
    assert lib.break_reason() == 2

    _call_svc_helper(lib, cpu, mem, 0x00100000, 0x03)
    assert lib.did_exit() == 1
