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
_SRV_C = _HLE_DIR / "caronte_srv.c"
_FS_C = _HLE_DIR / "caronte_fs.c"


def _build_hle_lib(tmp_path: Path, extra_c: str, lifted_c: str = "") -> ctypes.CDLL:
    driver_src = tmp_path / "hle_driver.c"
    so_path = tmp_path / "hle_test.so"
    driver_src.write_text(
        "#include <stddef.h>\n"
        '#include "caronte_hle.h"\n'
        '#include "caronte_srv.h"\n'
        '#include "caronte_fs.h"\n'
        + ("" if not lifted_c else lifted_c + "\n")
        + extra_c
        + "\n",
        encoding="utf-8",
    )
    compiler = _find_c_compiler()
    c_flags = ["-fPIC", "-O1", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{_HLE_DIR}"]
    objs = []
    for src in (_HLE_C, _SRV_C, _FS_C):
        obj = tmp_path / f"{src.stem}.o"
        comp = subprocess.run(
            [compiler, "-c", *c_flags, "-o", str(obj), str(src)],
            capture_output=True,
            text=True,
        )
        assert comp.returncode == 0, comp.stderr or comp.stdout
        objs.append(str(obj))

    driver_flags = [*c_flags, *(["-Wno-unused-function"] if lifted_c else [])]
    proc = subprocess.run(
        [
            compiler,
            "-shared",
            *driver_flags,
            "-o",
            str(so_path),
            *objs,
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


def _read_u32(mem: ctypes.Array, offset: int) -> int:
    return struct.unpack_from("<I", bytes(mem.raw), offset)[0]


def _write_u32(mem: ctypes.Array, offset: int, value: int) -> None:
    struct.pack_into("<I", mem, offset, value)


def test_srv_register_client_enable_notification_and_routing(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
#include <string.h>
static CaronteHleContext g_ctx;
static CaronteSrv g_srv;
static uint32_t g_fs_calls = 0;
static uint16_t g_fs_last_cmd = 0;
static char g_missing[16];

static uint32_t fake_fs_handler(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)user_data; (void)cpu; (void)mem; (void)mem_base; (void)mem_size;
    g_fs_calls++;
    g_fs_last_cmd = req->command_id;
    return 0x00A1B2C3u;
}

static void on_missing(void *user_data, const char *service_name) {
    (void)user_data;
    strncpy(g_missing, service_name, sizeof(g_missing) - 1u);
    g_missing[sizeof(g_missing) - 1u] = '\\0';
}

static uint64_t custom_ticks(void *user_data) {
    return *(uint64_t *)user_data;
}

static uint64_t g_ticks = 0x55667788u;

void test_init(void) {
    CaronteHleCallbacks cb = {0};
    cb.user_data = &g_ticks;
    cb.get_ticks = custom_ticks;
    caronte_hle_init(&g_ctx, &cb);
    caronte_srv_init(&g_srv, &g_ctx);
    caronte_srv_register(&g_srv, "fs:USER", fake_fs_handler, NULL);
    caronte_srv_set_missing_callback(&g_srv, on_missing, NULL);
    caronte_hle_set_active(&g_ctx);
}
uint32_t fs_calls(void) { return g_fs_calls; }
uint32_t fs_last_cmd(void) { return g_fs_last_cmd; }
const char *last_missing(void) { return g_missing; }
""",
    )
    lib.test_init()
    lib.last_missing.restype = ctypes.c_char_p

    mem_base = 0x00100000
    raw = bytearray(0x400)
    raw[0x40:0x45] = b"srv:\x00"
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))
    cpu = _CtypesCpu()
    cpu.tls = mem_base + 0x200
    ipc_off = 0x280

    # Verificar que caronte_srv_init no pisó el user_data de get_ticks.
    _call_svc_helper(lib, cpu, mem, mem_base, 0x28)
    assert cpu.r[0] == 0x55667788

    # ConnectToPort("srv:")
    cpu.r[1] = mem_base + 0x40
    _call_svc_helper(lib, cpu, mem, mem_base, 0x2D)
    assert cpu.r[0] == 0
    srv_handle = cpu.r[1]

    # 1) RegisterClient (0x00010002)
    _write_u32(mem, ipc_off, 0x00010002)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert cpu.r[0] == 0
    assert _read_u32(mem, ipc_off) == 0x00010040
    assert _read_u32(mem, ipc_off + 4) == 0

    # 2) EnableNotification (0x00020000) -> devuelve evento ONESHOT real utilizable
    _write_u32(mem, ipc_off, 0x00020000)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert cpu.r[0] == 0
    assert _read_u32(mem, ipc_off) == 0x00020042
    assert _read_u32(mem, ipc_off + 4) == 0
    ev_handle = _read_u32(mem, ipc_off + 12)

    cpu.r[0] = ev_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x24)
    assert cpu.r[0] == 0x09401BFE  # timeout antes de señalar
    cpu.r[0] = ev_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x18)
    assert cpu.r[0] == 0
    cpu.r[0] = ev_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x24)
    assert cpu.r[0] == 0
    cpu.r[0] = ev_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x23)
    assert cpu.r[0] == 0

    # 3) GetServiceHandle("fs:USER") + enrutamiento real SendSyncRequest
    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"fs:USER\x00", 7)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert cpu.r[0] == 0
    assert _read_u32(mem, ipc_off) == 0x00050042
    assert _read_u32(mem, ipc_off + 4) == 0
    fs_handle = _read_u32(mem, ipc_off + 12)

    _write_u32(mem, ipc_off, 0x08020040)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert cpu.r[0] == 0x00A1B2C3
    assert lib.fs_calls() == 1
    assert lib.fs_last_cmd() == 0x0802

    # 4) Servicio no registrado ("no:EXIST") -> 0xD88007FA + callback on_missing
    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"no:EXIST", 8)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert cpu.r[0] == 0
    assert _read_u32(mem, ipc_off) == 0x00050040
    assert _read_u32(mem, ipc_off + 4) == 0xD88007FA
    assert lib.last_missing() == b"no:EXIST"

    # 5) Comando srv: desconocido -> 0xF8C007F4
    _write_u32(mem, ipc_off, 0x000B0000)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert cpu.r[0] == 0
    assert _read_u32(mem, ipc_off) == 0x000B0040
    assert _read_u32(mem, ipc_off + 4) == 0xF8C007F4


def test_fs_user_full_roundtrip_open_read_write_close_and_errors(tmp_path: Path) -> None:
    backing_file = tmp_path / "sample.bin"
    backing_file.write_bytes(b"IVFC_CARONTE_DATA_1234")
    c_path = str(backing_file).replace("\\", "\\\\").replace('"', '\\"')

    lib = _build_hle_lib(
        tmp_path,
        f"""
#include <stdio.h>
#include <string.h>

static CaronteHleContext g_ctx;
static CaronteSrv g_srv;
static CaronteFs g_fs;
static uint32_t g_last_archive_id = 0;
static uint32_t g_close_calls = 0;

static uint32_t disk_open(
    void *user_data,
    uint32_t archive_id,
    uint32_t path_type,
    const uint8_t *path_bytes,
    uint32_t path_size,
    uint32_t open_flags,
    void **out_file_ctx
) {{
    (void)user_data; (void)path_type; (void)open_flags;
    g_last_archive_id = archive_id;
    if (path_size >= 6u && memcmp(path_bytes, "/miss", 5u) == 0) {{
        return CARONTE_RES_FS_NOT_FOUND;
    }}
    FILE *fp = fopen("{c_path}", "r+b");
    if (!fp) {{
        return CARONTE_RES_FS_NOT_FOUND;
    }}
    *out_file_ctx = fp;
    return CARONTE_RES_OK;
}}

static uint32_t disk_read(
    void *user_data,
    void *file_ctx,
    uint64_t offset,
    uint8_t *dst,
    uint32_t size,
    uint32_t *out_bytes_read
) {{
    (void)user_data;
    FILE *fp = (FILE *)file_ctx;
    if (fseek(fp, (long)offset, SEEK_SET) != 0) {{
        return CARONTE_RES_INVALID_ADDRESS;
    }}
    *out_bytes_read = (uint32_t)fread(dst, 1u, size, fp);
    return CARONTE_RES_OK;
}}

static uint32_t disk_write(
    void *user_data,
    void *file_ctx,
    uint64_t offset,
    const uint8_t *src,
    uint32_t size,
    uint32_t *out_bytes_written
) {{
    (void)user_data;
    FILE *fp = (FILE *)file_ctx;
    if (fseek(fp, (long)offset, SEEK_SET) != 0) {{
        return CARONTE_RES_INVALID_ADDRESS;
    }}
    *out_bytes_written = (uint32_t)fwrite(src, 1u, size, fp);
    fflush(fp);
    return CARONTE_RES_OK;
}}

static uint32_t disk_get_size(void *user_data, void *file_ctx, uint64_t *out_size) {{
    (void)user_data;
    FILE *fp = (FILE *)file_ctx;
    if (fseek(fp, 0, SEEK_END) != 0) {{
        return CARONTE_RES_INVALID_ADDRESS;
    }}
    long sz = ftell(fp);
    if (sz < 0) {{
        return CARONTE_RES_INVALID_ADDRESS;
    }}
    *out_size = (uint64_t)sz;
    return CARONTE_RES_OK;
}}

static void disk_close(void *user_data, void *file_ctx) {{
    (void)user_data;
    if (file_ctx) {{
        fclose((FILE *)file_ctx);
        g_close_calls++;
    }}
}}

void test_init(void) {{
    CaronteFsCallbacks fscb = {{0}};
    fscb.open = disk_open;
    fscb.read = disk_read;
    fscb.write = disk_write;
    fscb.get_size = disk_get_size;
    fscb.close = disk_close;
    caronte_hle_init(&g_ctx, NULL);
    caronte_srv_init(&g_srv, &g_ctx);
    caronte_fs_init(&g_fs, &g_ctx, &g_srv, &fscb);
    caronte_hle_set_active(&g_ctx);
}}
uint32_t last_archive_id(void) {{ return g_last_archive_id; }}
uint32_t close_calls(void) {{ return g_close_calls; }}
uint32_t sdk_version(void) {{ return g_fs.sdk_version; }}
""",
    )
    lib.test_init()

    mem_base = 0x00100000
    raw = bytearray(0x600)
    raw[0x40:0x45] = b"srv:\x00"
    raw[0x60:0x66] = b"/ok\x00\x00\x00"
    raw[0x80:0x86] = b"/miss\x00"
    raw[0x100:0x104] = b"TEST"
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))
    cpu = _CtypesCpu()
    cpu.tls = mem_base + 0x200
    ipc_off = 0x280

    # ConnectToPort("srv:") -> RegisterClient -> GetServiceHandle("fs:USER")
    cpu.r[1] = mem_base + 0x40
    _call_svc_helper(lib, cpu, mem, mem_base, 0x2D)
    srv_handle = cpu.r[1]

    _write_u32(mem, ipc_off, 0x00010002)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)

    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"fs:USER\x00", 7)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0
    fs_handle = _read_u32(mem, ipc_off + 12)

    # InitializeWithSdkVersion (0x08610042)
    _write_u32(mem, ipc_off, 0x08610042)
    _write_u32(mem, ipc_off + 4, 0x0B040000)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x08610040
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.sdk_version() == 0x0B040000

    # OpenArchive (RomFS = 0x00000003)
    _write_u32(mem, ipc_off, 0x080C00C2)
    _write_u32(mem, ipc_off + 4, 0x00000003)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x080C00C0
    assert _read_u32(mem, ipc_off + 4) == 0
    arch_lo = _read_u32(mem, ipc_off + 8)
    arch_hi = _read_u32(mem, ipc_off + 12)

    # OpenFile (0x080201C2) sobre el archivo real
    _write_u32(mem, ipc_off, 0x080201C2)
    _write_u32(mem, ipc_off + 8, arch_lo)
    _write_u32(mem, ipc_off + 12, arch_hi)
    _write_u32(mem, ipc_off + 16, 3)  # ASCII
    _write_u32(mem, ipc_off + 20, 4)
    _write_u32(mem, ipc_off + 24, 3)  # Read|Write
    _write_u32(mem, ipc_off + 36, mem_base + 0x60)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x08020042
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.last_archive_id() == 0x00000003
    file_handle = _read_u32(mem, ipc_off + 12)

    # GetSize (0x08040000)
    _write_u32(mem, ipc_off, 0x08040000)
    cpu.r[0] = file_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x080400C0
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == len(b"IVFC_CARONTE_DATA_1234")

    # Read (0x080200C2) offset=5, size=7 -> "CARONTE" en 0x00100400
    _write_u32(mem, ipc_off, 0x080200C2)
    _write_u32(mem, ipc_off + 4, 5)
    _write_u32(mem, ipc_off + 8, 0)
    _write_u32(mem, ipc_off + 12, 7)
    _write_u32(mem, ipc_off + 20, mem_base + 0x400)
    cpu.r[0] = file_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x08020082
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 7
    assert bytes(mem.raw)[0x400:0x407] == b"CARONTE"

    # Write (0x08030102) offset=18, size=4 -> reemplaza "1234" por "TEST" en disco
    _write_u32(mem, ipc_off, 0x08030102)
    _write_u32(mem, ipc_off + 4, 18)
    _write_u32(mem, ipc_off + 8, 0)
    _write_u32(mem, ipc_off + 12, 4)
    _write_u32(mem, ipc_off + 24, mem_base + 0x100)
    cpu.r[0] = file_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x08030082
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 4
    assert backing_file.read_bytes() == b"IVFC_CARONTE_DATA_TEST"

    # Read fuera de RAM -> 0xE0E01BF5
    _write_u32(mem, ipc_off, 0x080200C2)
    _write_u32(mem, ipc_off + 4, 0)
    _write_u32(mem, ipc_off + 8, 0)
    _write_u32(mem, ipc_off + 12, 16)
    _write_u32(mem, ipc_off + 20, mem_base + 0x5FC)
    cpu.r[0] = file_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0xE0E01BF5

    # Close (0x08080000) -> llama callback close y libera slot
    _write_u32(mem, ipc_off, 0x08080000)
    cpu.r[0] = file_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x08080040
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.close_calls() == 1

    # OpenFileDirectly (0x08030204) sobre ruta inexistente -> 0xC8804478
    _write_u32(mem, ipc_off, 0x08030204)
    _write_u32(mem, ipc_off + 8, 0x00000004)  # SaveData
    _write_u32(mem, ipc_off + 20, 3)
    _write_u32(mem, ipc_off + 24, 6)
    _write_u32(mem, ipc_off + 28, 1)
    _write_u32(mem, ipc_off + 48, mem_base + 0x80)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x08030040
    assert _read_u32(mem, ipc_off + 4) == 0xC8804478

    # CloseArchive (0x080E0080) -> OK y segundo CloseArchive -> 0xD8E007F7
    _write_u32(mem, ipc_off, 0x080E0080)
    _write_u32(mem, ipc_off + 4, arch_lo)
    _write_u32(mem, ipc_off + 8, arch_hi)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0

    _write_u32(mem, ipc_off, 0x080E0080)
    _write_u32(mem, ipc_off + 4, arch_lo)
    _write_u32(mem, ipc_off + 8, arch_hi)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0xD8E007F7

    # Comando fs:USER desconocido -> 0xF8C007F4
    _write_u32(mem, ipc_off, 0x087F0000)
    cpu.r[0] = fs_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x087F0040
    assert _read_u32(mem, ipc_off + 4) == 0xF8C007F4
