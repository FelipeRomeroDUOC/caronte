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
_GSP_C = _HLE_DIR / "caronte_gsp.c"
_HID_C = _HLE_DIR / "caronte_hid.c"
_DSP_C = _HLE_DIR / "caronte_dsp.c"
_MEM_C = _HLE_DIR / "caronte_mem.c"


def _build_hle_lib(tmp_path: Path, extra_c: str, lifted_c: str = "") -> ctypes.CDLL:
    driver_src = tmp_path / "hle_driver.c"
    so_path = tmp_path / "hle_test.so"
    driver_src.write_text(
        "#include <stddef.h>\n"
        '#include "caronte_hle.h"\n'
        '#include "caronte_srv.h"\n'
        '#include "caronte_fs.h"\n'
        '#include "caronte_gsp.h"\n'
        '#include "caronte_hid.h"\n'
        '#include "caronte_dsp.h"\n'
        '#include "caronte_mem.h"\n'
        + ("" if not lifted_c else lifted_c + "\n")
        + extra_c
        + "\n",
        encoding="utf-8",
    )
    compiler = _find_c_compiler()
    c_flags = ["-fPIC", "-O1", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{_HLE_DIR}"]
    objs = []
    for src in (_HLE_C, _SRV_C, _FS_C, _GSP_C, _HID_C, _DSP_C, _MEM_C):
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


def test_gsp_gpu_handshake_gx_queue_and_interrupts(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
static CaronteSrv g_srv;
static CaronteGsp g_gsp;
static uint32_t g_cmd_count = 0;
static uint8_t g_cmd_ids[8];
static uint32_t g_cmd_words[8][8];
static uint8_t g_last_black = 99u;

static uint32_t on_gx(
    void *user_data,
    uint8_t cmd_id,
    const uint32_t words[8],
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
) {
    (void)user_data; (void)mem; (void)mem_base; (void)mem_size;
    if (g_cmd_count < 8u) {
        g_cmd_ids[g_cmd_count] = cmd_id;
        for (uint32_t i = 0u; i < 8u; i++) {
            g_cmd_words[g_cmd_count][i] = words[i];
        }
    }
    g_cmd_count++;
    return CARONTE_RES_OK;
}

static void on_black(void *user_data, uint8_t force_black) {
    (void)user_data;
    g_last_black = force_black;
}

void test_init(uint32_t shm_addr) {
    CaronteGspCallbacks cb = {0};
    cb.on_gx_command = on_gx;
    cb.on_lcd_force_black = on_black;
    caronte_hle_init(&g_ctx, NULL);
    caronte_srv_init(&g_srv, &g_ctx);
    caronte_gsp_init(&g_gsp, &g_ctx, &g_srv, shm_addr, &cb);
    caronte_hle_set_active(&g_ctx);
}
uint32_t trigger_irq(uint8_t *mem, uint32_t base, uint32_t size, uint32_t irq) {
    return caronte_gsp_signal_interrupt(&g_gsp, mem, base, size, (CaronteGspInterrupt)irq);
}
uint32_t cmd_count(void) { return g_cmd_count; }
uint32_t cmd_id_at(uint32_t i) { return g_cmd_ids[i]; }
uint32_t cmd_word_at(uint32_t i, uint32_t w) { return g_cmd_words[i][w]; }
uint32_t last_black(void) { return g_last_black; }
""",
    )
    mem_base = 0x00100000
    shm_off = 0x0400
    raw = bytearray(0x1000)
    raw[0x40:0x45] = b"srv:\x00"
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))
    lib.test_init(mem_base + shm_off)

    cpu = _CtypesCpu()
    cpu.tls = mem_base + 0x200
    ipc_off = 0x280

    # ConnectToPort("srv:") -> RegisterClient -> GetServiceHandle("gsp::Gpu")
    cpu.r[1] = mem_base + 0x40
    _call_svc_helper(lib, cpu, mem, mem_base, 0x2D)
    srv_handle = cpu.r[1]

    _write_u32(mem, ipc_off, 0x00010002)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)

    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"gsp::Gpu", 8)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0
    gsp_handle = _read_u32(mem, ipc_off + 12)

    # AcquireRight (0x00160042)
    _write_u32(mem, ipc_off, 0x00160042)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00160040
    assert _read_u32(mem, ipc_off + 4) == 0

    # CreateEvent (ONESHOT) -> RegisterInterruptRelayQueue (0x00130042)
    cpu.r[1] = 0
    _call_svc_helper(lib, cpu, mem, mem_base, 0x17)
    assert cpu.r[0] == 0
    ev_handle = cpu.r[1]

    _write_u32(mem, ipc_off, 0x00130042)
    _write_u32(mem, ipc_off + 12, ev_handle)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00130082
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 0
    assert _read_u32(mem, ipc_off + 16) != 0

    # SetLcdForceBlack (0x000B0040)
    _write_u32(mem, ipc_off, 0x000B0040)
    _write_u32(mem, ipc_off + 4, 1)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x000B0040
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.last_black() == 1

    # Escribir 3 comandos en la cola GX (shm + 0x800): MemoryFill, ProcessCommandList (stop=1), TextureCopy.
    q_off = shm_off + 0x800
    struct.pack_into("<BBBB", mem, q_off, 0, 3, 0, 0)
    # cmd 0: MemoryFill (0x02)
    struct.pack_into("<8I", mem, q_off + 0x20, 0x02, 0x14000000, 0xFF0000FF, 0x14001000, 0, 0, 0, 0x201)
    # cmd 1: ProcessCommandList (0x01) con bit stop (byte2 = 1 -> 0x00010001)
    struct.pack_into("<8I", mem, q_off + 0x40, 0x00010001, 0x14002000, 0x400, 1, 0, 0, 0, 1)
    # cmd 2: TextureCopy (0x04) — NO debe ejecutarse en este trigger por el bit stop
    struct.pack_into("<8I", mem, q_off + 0x60, 0x04, 0, 0, 0, 0, 0, 0, 0)

    _write_u32(mem, ipc_off, 0x000C0000)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x000C0040
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.cmd_count() == 2
    assert lib.cmd_id_at(0) == 0x02
    assert lib.cmd_word_at(0, 1) == 0x14000000
    assert lib.cmd_word_at(0, 7) == 0x201
    assert lib.cmd_id_at(1) == 0x01
    assert lib.cmd_word_at(1, 2) == 0x400
    # Debe quedar 1 comando pendiente y bandera halted (0x01) activa.
    q_hdr = bytes(mem.raw)[q_off : q_off + 4]
    assert q_hdr[0] == 2 and q_hdr[1] == 1 and (q_hdr[2] & 0x01)

    # Interrupciones PDC0 (2) y P3D (5) -> cola compartida + evento real señalizado.
    lib.trigger_irq.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
    assert lib.trigger_irq(mem, mem_base, len(raw), 2) == 0
    assert lib.trigger_irq(mem, mem_base, len(raw), 5) == 0
    irq_bytes = bytes(mem.raw)[shm_off : shm_off + 0x10]
    assert irq_bytes[1] == 2
    assert irq_bytes[0x0C] == 2
    assert irq_bytes[0x0D] == 5

    cpu.r[0] = ev_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x24)
    assert cpu.r[0] == 0


def test_gsp_gpu_honest_errors_without_backend_or_right(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
static CaronteSrv g_srv;
static CaronteGsp g_gsp;
void test_init(uint32_t shm_addr) {
    caronte_hle_init(&g_ctx, NULL);
    caronte_srv_init(&g_srv, &g_ctx);
    caronte_gsp_init(&g_gsp, &g_ctx, &g_srv, shm_addr, NULL);
    caronte_hle_set_active(&g_ctx);
}
""",
    )
    mem_base = 0x00100000
    shm_off = 0x0400
    raw = bytearray(0x1000)
    raw[0x40:0x45] = b"srv:\x00"
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))
    lib.test_init(mem_base + shm_off)

    cpu = _CtypesCpu()
    cpu.tls = mem_base + 0x200
    ipc_off = 0x280

    cpu.r[1] = mem_base + 0x40
    _call_svc_helper(lib, cpu, mem, mem_base, 0x2D)
    srv_handle = cpu.r[1]
    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"gsp::Gpu", 8)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    gsp_handle = _read_u32(mem, ipc_off + 12)

    # Sin AcquireRight, ProcessCommandList debe fallar con 0xD8202A06 y status error (0x80).
    q_off = shm_off + 0x800
    struct.pack_into("<BBBB", mem, q_off, 0, 1, 0, 0)
    struct.pack_into("<8I", mem, q_off + 0x20, 0x01, 0x14002000, 0x100, 0, 0, 0, 0, 0)
    _write_u32(mem, ipc_off, 0x000C0000)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert bytes(mem.raw)[q_off + 2] & 0x80
    assert _read_u32(mem, q_off + 4) == 0xD8202A06

    # Con AcquireRight pero sin callback on_gx_command -> error 0xF8C007F4.
    _write_u32(mem, ipc_off, 0x00160042)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)

    struct.pack_into("<BBBB", mem, q_off, 0, 1, 0, 0)
    _write_u32(mem, ipc_off, 0x000C0000)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert bytes(mem.raw)[q_off + 2] & 0x80
    assert _read_u32(mem, q_off + 4) == 0xF8C007F4

    # Comando gsp::Gpu desconocido -> 0xF8C007F4.
    _write_u32(mem, ipc_off, 0x001F0082)
    cpu.r[0] = gsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x001F0040
    assert _read_u32(mem, ipc_off + 4) == 0xF8C007F4


def test_hid_user_ipc_handles_updates_and_bounds(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
static CaronteSrv g_srv;
static CaronteHid g_hid;
void test_init(uint32_t shm_addr) {
    caronte_hle_init(&g_ctx, NULL);
    caronte_srv_init(&g_srv, &g_ctx);
    caronte_hid_init(&g_hid, &g_ctx, &g_srv, shm_addr);
    caronte_hle_set_active(&g_ctx);
}
uint32_t push_input(
    uint8_t *mem,
    uint32_t base,
    uint32_t size,
    uint32_t pad,
    int16_t cx,
    int16_t cy,
    uint8_t touch_on,
    uint16_t tx,
    uint16_t ty,
    uint64_t ticks
) {
    return caronte_hid_update(&g_hid, mem, base, size, pad, cx, cy, touch_on, tx, ty, ticks);
}
""",
    )
    mem_base = 0x00100000
    shm_off = 0x0400
    raw = bytearray(0x800)
    raw[0x40:0x45] = b"srv:\x00"
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))
    lib.test_init(mem_base + shm_off)

    cpu = _CtypesCpu()
    cpu.tls = mem_base + 0x200
    ipc_off = 0x280

    # ConnectToPort("srv:") -> RegisterClient -> GetServiceHandle("hid:USER")
    cpu.r[1] = mem_base + 0x40
    _call_svc_helper(lib, cpu, mem, mem_base, 0x2D)
    srv_handle = cpu.r[1]
    _write_u32(mem, ipc_off, 0x00010002)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"hid:USER", 8)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0
    hid_handle = _read_u32(mem, ipc_off + 12)

    # GetIPCHandles (0x000A0000) -> 0x000A0047, desc 0x14000000, 6 handles únicos
    _write_u32(mem, ipc_off, 0x000A0000)
    cpu.r[0] = hid_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x000A0047
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 0x14000000
    handles = [_read_u32(mem, ipc_off + 12 + i * 4) for i in range(6)]
    assert all(h != 0 for h in handles)
    assert len(set(handles)) == 6
    ev_pad0, ev_pad1 = handles[1], handles[2]

    # GetSoundVolume (0x00170000)
    _write_u32(mem, ipc_off, 0x00170000)
    cpu.r[0] = hid_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00170080
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 63

    # Comando hid:USER no implementado -> 0xF8C007F4
    _write_u32(mem, ipc_off, 0x00110000)
    cpu.r[0] = hid_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00110040
    assert _read_u32(mem, ipc_off + 4) == 0xF8C007F4

    # Frame 1: pulsar A (1<<0), circle pad (100, -50), tocar (160, 120) en tick 1000
    lib.push_input.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_int16,
        ctypes.c_int16,
        ctypes.c_uint8,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint64,
    ]
    lib.push_input.restype = ctypes.c_uint32
    assert lib.push_input(mem, mem_base, len(raw), 1, 100, -50, 1, 160, 120, 1000) == 0
    expected_pad = 1 | (1 << 28) | (1 << 31)
    assert _read_u32(mem, shm_off + 0x00) == 1000
    assert _read_u32(mem, shm_off + 0x10) == 0
    e0 = shm_off + 0x28
    assert _read_u32(mem, e0 + 0) == expected_pad
    assert _read_u32(mem, e0 + 4) == expected_pad
    assert _read_u32(mem, e0 + 8) == 0
    cx_u, cy_u = struct.unpack_from("<hh", bytes(mem.raw), e0 + 12)
    assert (cx_u, cy_u) == (100, -50)

    t0 = shm_off + 0xA8 + 0x20
    tx_u, ty_u, t_active = struct.unpack_from("<HHI", bytes(mem.raw), t0)
    assert (tx_u, ty_u, t_active) == (160, 120, 1)

    for ev in (ev_pad0, ev_pad1):
        cpu.r[0] = ev
        _call_svc_helper(lib, cpu, mem, mem_base, 0x24)
        assert cpu.r[0] == 0

    # Frame 2: soltar A y el toque en tick 2000 -> last_index=1, tick_prev=1000, released incluye A
    assert lib.push_input(mem, mem_base, len(raw), 0, 100, -50, 0, 0, 0, 2000) == 0
    assert _read_u32(mem, shm_off + 0x00) == 2000
    assert _read_u32(mem, shm_off + 0x08) == 1000
    assert _read_u32(mem, shm_off + 0x10) == 1
    e1 = shm_off + 0x28 + 0x10
    assert _read_u32(mem, e1 + 8) == 1  # solo A fue soltado
    t1 = shm_off + 0xA8 + 0x20 + 0x08
    assert struct.unpack_from("<HHI", bytes(mem.raw), t1) == (0, 0, 0)

    # Fuera de rango de RAM -> 0xE0E01BF5
    assert lib.push_input(mem, mem_base, 0x100, 0, 0, 0, 0, 0, 0, 3000) == 0xE0E01BF5


def test_dsp_lifecycle_events_pipes_and_errors(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
#include <string.h>

static CaronteHleContext g_ctx;
static CaronteSrv g_srv;
static CaronteDsp g_dsp;
static uint32_t g_loaded_size = 0;
static uint32_t g_unload_calls = 0;
static uint32_t g_pipe_ch = 99u;
static uint32_t g_pipe_len = 0;
static uint8_t g_pipe_buf[32];

static uint32_t on_load(
    void *user_data,
    const uint8_t *bytes,
    uint32_t size,
    uint16_t prog_mask,
    uint16_t data_mask
) {
    (void)user_data; (void)bytes; (void)prog_mask; (void)data_mask;
    g_loaded_size = size;
    return CARONTE_RES_OK;
}

static void on_unload(void *user_data) {
    (void)user_data;
    g_unload_calls++;
}

static uint32_t on_pipe_write(void *user_data, uint32_t ch, const uint8_t *data, uint32_t size) {
    (void)user_data;
    g_pipe_ch = ch;
    g_pipe_len = size;
    if (size <= sizeof(g_pipe_buf) && data) {
        memcpy(g_pipe_buf, data, size);
    }
    return CARONTE_RES_OK;
}

void test_init(void) {
    CaronteDspCallbacks cb = {0};
    cb.on_component_load = on_load;
    cb.on_component_unload = on_unload;
    cb.on_pipe_write = on_pipe_write;
    caronte_hle_init(&g_ctx, NULL);
    caronte_srv_init(&g_srv, &g_ctx);
    caronte_dsp_init(&g_dsp, &g_ctx, &g_srv, &cb);
    g_dsp.headphone_inserted = 1u;
    caronte_hle_set_active(&g_ctx);
}

uint32_t push_pipe_bytes(uint32_t ch, const uint8_t *data, uint32_t size) {
    return caronte_dsp_push_pipe(&g_dsp, ch, data, size);
}
uint32_t trigger_dsp_irq(uint8_t *mem, uint32_t base, uint32_t size, uint32_t ch) {
    return caronte_dsp_signal_interrupt(&g_dsp, mem, base, size, ch);
}
uint32_t loaded_size(void) { return g_loaded_size; }
uint32_t unload_calls(void) { return g_unload_calls; }
uint32_t pipe_ch(void) { return g_pipe_ch; }
uint32_t pipe_len(void) { return g_pipe_len; }
uint32_t pipe_byte(uint32_t i) { return g_pipe_buf[i]; }
uint32_t sem_mask(void) { return g_dsp.semaphore_mask; }
""",
    )
    lib.test_init()
    lib.push_pipe_bytes.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
    lib.push_pipe_bytes.restype = ctypes.c_uint32
    lib.trigger_dsp_irq.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32]
    lib.trigger_dsp_irq.restype = ctypes.c_uint32

    mem_base = 0x00100000
    raw = bytearray(0x800)
    raw[0x40:0x45] = b"srv:\x00"
    raw[0x80:0x88] = b"DSP_FW!!"
    raw[0x90:0x96] = b"PING42"
    mem = ctypes.create_string_buffer(bytes(raw), len(raw))

    cpu = _CtypesCpu()
    cpu.tls = mem_base + 0x200
    ipc_off = 0x280
    recv_off = ipc_off + 0x100

    # ConnectToPort("srv:") -> RegisterClient -> GetServiceHandle("dsp::DSP")
    cpu.r[1] = mem_base + 0x40
    _call_svc_helper(lib, cpu, mem, mem_base, 0x2D)
    srv_handle = cpu.r[1]
    _write_u32(mem, ipc_off, 0x00010002)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    _write_u32(mem, ipc_off, 0x00050100)
    struct.pack_into("<8sI", mem, ipc_off + 4, b"dsp::DSP", 8)
    cpu.r[0] = srv_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0
    dsp_handle = _read_u32(mem, ipc_off + 12)

    # 1) Ciclo de componente: GetIsDspOccupied (0) -> LoadComponent -> (1) -> UnloadComponent -> (0)
    _write_u32(mem, ipc_off, 0x00210000)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00210080
    assert _read_u32(mem, ipc_off + 8) == 0

    _write_u32(mem, ipc_off, 0x001100C2)
    _write_u32(mem, ipc_off + 4, 8)
    _write_u32(mem, ipc_off + 8, 0xFF)
    _write_u32(mem, ipc_off + 12, 0xFF)
    _write_u32(mem, ipc_off + 20, mem_base + 0x80)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00110080
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 1
    assert lib.loaded_size() == 8

    _write_u32(mem, ipc_off, 0x00210000)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 8) == 1

    _write_u32(mem, ipc_off, 0x001F0000)  # GetHeadphoneStatus
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x001F0080
    assert _read_u32(mem, ipc_off + 8) == 1

    _write_u32(mem, ipc_off, 0x000C0040)  # ConvertProcessAddressFromDspDram(0x100)
    _write_u32(mem, ipc_off + 4, 0x100)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x000C0080
    assert _read_u32(mem, ipc_off + 8) == 0x1FF40200

    # 2) Semáforo y eventos reales
    _write_u32(mem, ipc_off, 0x00160000)  # GetSemaphoreEventHandle
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00160042
    sem_ev = _read_u32(mem, ipc_off + 12)
    assert sem_ev != 0
    cpu.r[0] = sem_ev
    _call_svc_helper(lib, cpu, mem, mem_base, 0x18)
    assert cpu.r[0] == 0

    _write_u32(mem, ipc_off, 0x00070040)  # SetSemaphore(0x00F0)
    _write_u32(mem, ipc_off + 4, 0x00F0)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    _write_u32(mem, ipc_off, 0x00090040)  # ClearSemaphore(0x0030)
    _write_u32(mem, ipc_off + 4, 0x0030)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    _write_u32(mem, ipc_off, 0x00080000)  # GetSemaphore -> 0x00C0
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 8) == 0x00C0

    _write_u32(mem, ipc_off, 0x00170040)  # SetSemaphoreMask(0x1234)
    _write_u32(mem, ipc_off + 4, 0x1234)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert lib.sem_mask() == 0x1234

    # Crear evento de interrupción y registrarlo en canal 2
    cpu.r[1] = 0
    _call_svc_helper(lib, cpu, mem, mem_base, 0x17)
    irq_ev = cpu.r[1]
    _write_u32(mem, ipc_off, 0x00150082)
    _write_u32(mem, ipc_off + 4, 2)
    _write_u32(mem, ipc_off + 8, 2)
    _write_u32(mem, ipc_off + 16, irq_ev)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.trigger_dsp_irq(mem, mem_base, len(raw), 2) == 0
    cpu.r[0] = irq_ev
    _call_svc_helper(lib, cpu, mem, mem_base, 0x24)
    assert cpu.r[0] == 0

    # 3) Pipes: WriteProcessPipe + push + GetPipeReadableSize + ReadPipeIfPossible + ReadPipe
    _write_u32(mem, ipc_off, 0x000D0082)
    _write_u32(mem, ipc_off + 4, 2)
    _write_u32(mem, ipc_off + 8, 6)
    _write_u32(mem, ipc_off + 16, mem_base + 0x90)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0
    assert lib.pipe_ch() == 2 and lib.pipe_len() == 6
    assert bytes(lib.pipe_byte(i) for i in range(6)) == b"PING42"

    reply_payload = ctypes.create_string_buffer(b"AUDIO_OK", 8)
    assert lib.push_pipe_bytes(2, reply_payload, 8) == 0

    _write_u32(mem, ipc_off, 0x000F0080)  # GetPipeReadableSize(2)
    _write_u32(mem, ipc_off + 4, 2)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 8) == 8

    # ReadPipeIfPossible pidiendo 12 bytes (solo hay 8) -> 0 bytes leídos, conserva los 8
    _write_u32(mem, ipc_off, 0x001000C0)
    _write_u32(mem, ipc_off + 4, 2)
    _write_u32(mem, ipc_off + 12, 12)
    _write_u32(mem, recv_off + 4, mem_base + 0x500)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x00100082
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 0

    # ReadPipe pidiendo 8 bytes -> lee "AUDIO_OK" en 0x00100500
    _write_u32(mem, ipc_off, 0x000E00C0)
    _write_u32(mem, ipc_off + 4, 2)
    _write_u32(mem, ipc_off + 12, 8)
    _write_u32(mem, recv_off + 4, mem_base + 0x500)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x000E0082
    assert _read_u32(mem, ipc_off + 4) == 0
    assert _read_u32(mem, ipc_off + 8) == 8
    assert bytes(mem.raw)[0x500:0x508] == b"AUDIO_OK"

    # UnloadComponent
    _write_u32(mem, ipc_off, 0x00120000)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert lib.unload_calls() == 1
    _write_u32(mem, ipc_off, 0x00210000)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 8) == 0

    # 4) Errores honestos: canal inválido (0xD8E007ED), puntero fuera de RAM (0xE0E01BF5), comando desconocido (0xF8C007F4)
    _write_u32(mem, ipc_off, 0x000F0080)
    _write_u32(mem, ipc_off + 4, 9)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0xD8E007ED

    _write_u32(mem, ipc_off, 0x000D0082)
    _write_u32(mem, ipc_off + 4, 2)
    _write_u32(mem, ipc_off + 8, 16)
    _write_u32(mem, ipc_off + 16, mem_base + 0x7FC)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off + 4) == 0xE0E01BF5

    _write_u32(mem, ipc_off, 0x001A0042)
    cpu.r[0] = dsp_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x32)
    assert _read_u32(mem, ipc_off) == 0x001A0040
    assert _read_u32(mem, ipc_off + 4) == 0xF8C007F4


def test_mem_control_query_linear_and_shared_blocks(tmp_path: Path) -> None:
    lib = _build_hle_lib(
        tmp_path,
        """
static CaronteHleContext g_ctx;
static CaronteMem g_mem;
void test_init(void) {
    caronte_hle_init(&g_ctx, NULL);
    caronte_mem_init(
        &g_mem,
        &g_ctx,
        0x08000000u,
        0x00010000u,
        0x14000000u,
        0x00006000u
    );
    caronte_hle_set_active(&g_ctx);
}
""",
    )
    lib.test_init()
    mem_base = 0x08000000
    mem = ctypes.create_string_buffer(b"\xAA" * 0x4000, 0x4000)
    cpu = _CtypesCpu()

    # 1) ControlMemory COMMIT (heap regular) -> limpia RAM a ceros y QueryMemory reporta PRIVATE/RW
    cpu.r[0] = 3  # COMMIT
    cpu.r[1] = 0x08001000
    cpu.r[2] = 0
    cpu.r[3] = 0x2000
    cpu.r[4] = 3  # RW
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0
    assert cpu.r[1] == 0x08001000
    assert bytes(mem.raw)[0x1000:0x3000] == b"\x00" * 0x2000

    cpu.r[2] = 0x08001800
    _call_svc_helper(lib, cpu, mem, mem_base, 0x02)
    assert (cpu.r[0], cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4]) == (0, 0x08001000, 0x2000, 3, 5)

    # PROTECT -> cambia permisos a R (1)
    cpu.r[0] = 6  # PROTECT
    cpu.r[1] = 0x08001000
    cpu.r[3] = 0x2000
    cpu.r[4] = 1  # R
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0
    cpu.r[2] = 0x08001000
    _call_svc_helper(lib, cpu, mem, mem_base, 0x02)
    assert cpu.r[3] == 1 and cpu.r[4] == 5

    # FREE -> vuelve a STATE=FREE (0)
    cpu.r[0] = 1  # FREE
    cpu.r[1] = 0x08001000
    cpu.r[3] = 0x2000
    cpu.r[4] = 0
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0
    cpu.r[2] = 0x08001000
    _call_svc_helper(lib, cpu, mem, mem_base, 0x02)
    assert cpu.r[0] == 0 and cpu.r[4] == 0

    # 2) COMMIT | LINEAR (0x10003) -> asigna dos bloques contiguos y luego agota el heap lineal
    cpu.r[0] = 0x10003
    cpu.r[1] = 0
    cpu.r[3] = 0x2000
    cpu.r[4] = 3
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0 and cpu.r[1] == 0x14000000

    cpu.r[0] = 0x10003
    cpu.r[1] = 0
    cpu.r[3] = 0x4000
    cpu.r[4] = 3
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0 and cpu.r[1] == 0x14002000

    cpu.r[2] = 0x14002000
    _call_svc_helper(lib, cpu, mem, mem_base, 0x02)
    assert (cpu.r[1], cpu.r[2], cpu.r[4]) == (0x14002000, 0x4000, 7)  # CONTINUOUS

    # Tercer bloque excede los 0x6000 configurados -> 0xC860180A (OUT_OF_MEMORY)
    cpu.r[0] = 0x10003
    cpu.r[1] = 0
    cpu.r[3] = 0x1000
    cpu.r[4] = 3
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0xC860180A

    # 3) CreateMemoryBlock (0x1E) -> MapMemoryBlock (0x1F) -> QueryMemory(SHARED) -> Unmap (0x20) -> CloseHandle
    cpu.r[0] = 3  # other_perm = RW
    cpu.r[1] = 0
    cpu.r[2] = 0x2000
    cpu.r[3] = 3  # my_perm = RW
    _call_svc_helper(lib, cpu, mem, mem_base, 0x1E)
    assert cpu.r[0] == 0
    blk_handle = cpu.r[1]
    assert blk_handle != 0

    cpu.r[0] = blk_handle
    cpu.r[1] = 0x10000000
    cpu.r[2] = 3
    cpu.r[3] = 0x10000000  # DONTCARE
    _call_svc_helper(lib, cpu, mem, mem_base, 0x1F)
    assert cpu.r[0] == 0

    cpu.r[2] = 0x10000400
    _call_svc_helper(lib, cpu, mem, mem_base, 0x02)
    assert (cpu.r[0], cpu.r[1], cpu.r[2], cpu.r[3], cpu.r[4]) == (0, 0x10000000, 0x2000, 3, 6)  # SHARED

    cpu.r[0] = blk_handle
    cpu.r[1] = 0x10000000
    _call_svc_helper(lib, cpu, mem, mem_base, 0x20)
    assert cpu.r[0] == 0

    cpu.r[2] = 0x10000400
    _call_svc_helper(lib, cpu, mem, mem_base, 0x02)
    assert cpu.r[4] == 0  # FREE

    cpu.r[0] = blk_handle
    _call_svc_helper(lib, cpu, mem, mem_base, 0x23)
    assert cpu.r[0] == 0

    # 4) Errores honestos: desalineado (0xD8E007F1), permiso W-only (0xD8E007ED), handle cerrado (0xD8E007F7)
    cpu.r[0] = 3
    cpu.r[1] = 0x08001004
    cpu.r[3] = 0x1000
    cpu.r[4] = 3
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0xD8E007F1

    cpu.r[0] = 3
    cpu.r[1] = 0x08001000
    cpu.r[3] = 0x1000
    cpu.r[4] = 2  # W sin R (inválido en ARM11)
    _call_svc_helper(lib, cpu, mem, mem_base, 0x01)
    assert cpu.r[0] == 0xD8E007ED

    cpu.r[0] = blk_handle
    cpu.r[1] = 0x10000000
    cpu.r[2] = 3
    cpu.r[3] = 0x10000000
    _call_svc_helper(lib, cpu, mem, mem_base, 0x1F)
    assert cpu.r[0] == 0xD8E007F7
