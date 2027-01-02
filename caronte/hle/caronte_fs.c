/* Implementación C11 de "fs:USER" y sub-sesiones de archivo ("fs:FILE").
 *
 * Comandos cubiertos (según 3DBrew):
 *   fs:USER:
 *     0x0801 Initialize                -> 0x08010040
 *     0x0861 InitializeWithSdkVersion  -> 0x08610040
 *     0x0802 OpenFile                  -> 0x08020042 (sesión "fs:FILE")
 *     0x0803 OpenFileDirectly          -> 0x08030042 (sesión "fs:FILE")
 *     0x080C OpenArchive               -> 0x080C00C0 (handle u64 en [2..3])
 *     0x080E CloseArchive              -> 0x080E0040
 *   FSFile ("fs:FILE"):
 *     0x0802 Read                      -> 0x08020082 (bytes leídos en [2])
 *     0x0803 Write                     -> 0x08030082 (bytes escritos en [2])
 *     0x0804 GetSize                   -> 0x080400C0 (tamaño u64 en [2..3])
 *     0x0808 Close                     -> 0x08080040
 *     0x0809 Flush                     -> 0x08090040
 *
 * Cero copias intermedias: Read/Write entregan al callback el puntero directo
 * dentro de la RAM del juego tras validar estrictamente [mem_base, +mem_size).
 */

#include "caronte_fs.h"

#include <stddef.h>
#include <string.h>

static int fs_addr_in_range(uint32_t addr, uint32_t len, uint32_t mem_base, uint32_t mem_size) {
    if (addr < mem_base) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    if (off > mem_size || len > mem_size - off) {
        return 0;
    }
    return 1;
}

static int fs_read_u32(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !fs_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    *out = (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1u] << 8)
        | ((uint32_t)mem[off + 2u] << 16)
        | ((uint32_t)mem[off + 3u] << 24);
    return 1;
}

static int fs_write_u32(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t val
) {
    if (!mem || !fs_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1u] = (uint8_t)((val >> 8) & 0xFFu);
    mem[off + 2u] = (uint8_t)((val >> 16) & 0xFFu);
    mem[off + 3u] = (uint8_t)((val >> 24) & 0xFFu);
    return 1;
}

static CaronteFsArchive *find_archive(CaronteFs *fs, uint64_t handle) {
    if (handle == 0ull) {
        return NULL;
    }
    for (uint32_t i = 0u; i < CARONTE_FS_MAX_ARCHIVES; i++) {
        if (fs->archives[i].active && fs->archives[i].handle == handle) {
            return &fs->archives[i];
        }
    }
    return NULL;
}

static CaronteFsArchive *alloc_archive(CaronteFs *fs, uint32_t archive_id) {
    for (uint32_t i = 0u; i < CARONTE_FS_MAX_ARCHIVES; i++) {
        if (!fs->archives[i].active) {
            CaronteFsArchive *slot = &fs->archives[i];
            slot->active = 1u;
            slot->archive_id = archive_id;
            slot->handle = fs->next_archive_handle++;
            if (fs->next_archive_handle == 0ull) {
                fs->next_archive_handle = 1ull;
            }
            return slot;
        }
    }
    return NULL;
}

static CaronteFsFile *find_file(CaronteFs *fs, uint32_t session_handle) {
    if (session_handle == 0u) {
        return NULL;
    }
    for (uint32_t i = 0u; i < CARONTE_FS_MAX_FILES; i++) {
        if (fs->files[i].active && fs->files[i].session_handle == session_handle) {
            return &fs->files[i];
        }
    }
    return NULL;
}

static CaronteFsFile *alloc_file(CaronteFs *fs) {
    for (uint32_t i = 0u; i < CARONTE_FS_MAX_FILES; i++) {
        if (!fs->files[i].active) {
            memset(&fs->files[i], 0, sizeof(fs->files[i]));
            return &fs->files[i];
        }
    }
    return NULL;
}

static uint32_t open_file_common(
    CaronteFs *fs,
    uint32_t archive_id,
    uint32_t path_type,
    uint32_t path_ptr,
    uint32_t path_size,
    uint32_t open_flags,
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t *out_session_handle
) {
    if (!fs->callbacks.open) {
        return CARONTE_RES_NOT_IMPLEMENTED;
    }
    const uint8_t *path_bytes = NULL;
    if (path_size > 0u) {
        if (!mem || !fs_addr_in_range(path_ptr, path_size, mem_base, mem_size)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        path_bytes = mem + (path_ptr - mem_base);
    }
    CaronteFsFile *slot = alloc_file(fs);
    if (!slot) {
        return CARONTE_RES_OUT_OF_HANDLES;
    }
    void *file_ctx = NULL;
    uint32_t res = fs->callbacks.open(
        fs->callbacks.user_data,
        archive_id,
        path_type,
        path_bytes,
        path_size,
        open_flags,
        &file_ctx
    );
    if (res != CARONTE_RES_OK) {
        return res;
    }
    uint32_t sess_handle = 0u;
    res = caronte_hle_create_session(fs->hle, CARONTE_FS_FILE_PORT_NAME, &sess_handle);
    if (res != CARONTE_RES_OK) {
        if (fs->callbacks.close) {
            fs->callbacks.close(fs->callbacks.user_data, file_ctx);
        }
        return res;
    }
    slot->active = 1u;
    slot->session_handle = sess_handle;
    slot->file_ctx = file_ctx;
    *out_session_handle = sess_handle;
    return CARONTE_RES_OK;
}

static uint32_t fs_user_handler(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)cpu;
    CaronteFs *fs = (CaronteFs *)user_data;
    uint32_t ipc = req->ipc_addr;

    switch (req->command_id) {
    case 0x0801u: /* Initialize */
        fs->initialized = 1u;
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08010040u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0861u: { /* InitializeWithSdkVersion */
        uint32_t sdk_ver = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 4u, &sdk_ver)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        fs->initialized = 1u;
        fs->sdk_version = sdk_ver;
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08610040u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x080Cu: { /* OpenArchive */
        uint32_t archive_id = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 4u, &archive_id)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        CaronteFsArchive *arch = alloc_archive(fs, archive_id);
        if (!arch) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x080C0040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OUT_OF_HANDLES)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x080C00C0u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 8u, (uint32_t)(arch->handle & 0xFFFFFFFFull))
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 12u, (uint32_t)(arch->handle >> 32))) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x080Eu: { /* CloseArchive */
        uint32_t h_lo = 0u, h_hi = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 4u, &h_lo)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 8u, &h_hi)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint64_t handle = ((uint64_t)h_hi << 32) | (uint64_t)h_lo;
        CaronteFsArchive *arch = find_archive(fs, handle);
        uint32_t res = CARONTE_RES_INVALID_HANDLE;
        if (arch) {
            memset(arch, 0, sizeof(*arch));
            res = CARONTE_RES_OK;
        }
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x080E0040u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0802u: { /* OpenFile */
        uint32_t h_lo = 0u, h_hi = 0u, path_type = 0u, path_size = 0u, open_flags = 0u, path_ptr = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 8u, &h_lo)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 12u, &h_hi)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 16u, &path_type)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 20u, &path_size)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 24u, &open_flags)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 36u, &path_ptr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint64_t arch_handle = ((uint64_t)h_hi << 32) | (uint64_t)h_lo;
        CaronteFsArchive *arch = find_archive(fs, arch_handle);
        if (!arch) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08020040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_HANDLE)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        uint32_t sess_handle = 0u;
        uint32_t res = open_file_common(
            fs, arch->archive_id, path_type, path_ptr, path_size, open_flags,
            mem, mem_base, mem_size, &sess_handle
        );
        if (res != CARONTE_RES_OK) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08020040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08020042u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 8u, 0u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 12u, sess_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0803u: { /* OpenFileDirectly */
        uint32_t archive_id = 0u, path_type = 0u, path_size = 0u, open_flags = 0u, path_ptr = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 8u, &archive_id)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 20u, &path_type)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 24u, &path_size)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 28u, &open_flags)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 48u, &path_ptr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint32_t sess_handle = 0u;
        uint32_t res = open_file_common(
            fs, archive_id, path_type, path_ptr, path_size, open_flags,
            mem, mem_base, mem_size, &sess_handle
        );
        if (res != CARONTE_RES_OK) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08030040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08030042u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 8u, 0u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 12u, sess_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    default: {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    }
}

static uint32_t fs_file_handler(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)cpu;
    CaronteFs *fs = (CaronteFs *)user_data;
    uint32_t ipc = req->ipc_addr;
    CaronteFsFile *file = find_file(fs, req->session_handle);
    if (!file) {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_HANDLE)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    switch (req->command_id) {
    case 0x0802u: { /* Read */
        uint32_t off_lo = 0u, off_hi = 0u, size = 0u, dst_ptr = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 4u, &off_lo)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 8u, &off_hi)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 12u, &size)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 20u, &dst_ptr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        if (!fs->callbacks.read) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08020040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!fs_addr_in_range(dst_ptr, size, mem_base, mem_size)) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08020040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_ADDRESS)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        uint64_t offset = ((uint64_t)off_hi << 32) | (uint64_t)off_lo;
        uint32_t bytes_read = 0u;
        uint32_t res = fs->callbacks.read(
            fs->callbacks.user_data,
            file->file_ctx,
            offset,
            mem + (dst_ptr - mem_base),
            size,
            &bytes_read
        );
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08020082u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, res)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 8u, bytes_read)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0803u: { /* Write */
        uint32_t off_lo = 0u, off_hi = 0u, size = 0u, src_ptr = 0u;
        if (!fs_read_u32(mem, mem_base, mem_size, ipc + 4u, &off_lo)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 8u, &off_hi)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 12u, &size)
            || !fs_read_u32(mem, mem_base, mem_size, ipc + 24u, &src_ptr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        if (!fs->callbacks.write) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08030040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!fs_addr_in_range(src_ptr, size, mem_base, mem_size)) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08030040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_ADDRESS)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        uint64_t offset = ((uint64_t)off_hi << 32) | (uint64_t)off_lo;
        uint32_t bytes_written = 0u;
        uint32_t res = fs->callbacks.write(
            fs->callbacks.user_data,
            file->file_ctx,
            offset,
            mem + (src_ptr - mem_base),
            size,
            &bytes_written
        );
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08030082u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, res)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 8u, bytes_written)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0804u: { /* GetSize */
        if (!fs->callbacks.get_size) {
            if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08040040u)
                || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        uint64_t file_size = 0ull;
        uint32_t res = fs->callbacks.get_size(fs->callbacks.user_data, file->file_ctx, &file_size);
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x080400C0u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, res)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 8u, (uint32_t)(file_size & 0xFFFFFFFFull))
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 12u, (uint32_t)(file_size >> 32))) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0808u: /* Close */
        if (fs->callbacks.close) {
            fs->callbacks.close(fs->callbacks.user_data, file->file_ctx);
        }
        memset(file, 0, sizeof(*file));
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08080040u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0809u: /* Flush */
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x08090040u)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    default: {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!fs_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !fs_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    }
}

int caronte_fs_init(
    CaronteFs *fs,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    const CaronteFsCallbacks *callbacks
) {
    if (!fs || !hle || !srv) {
        return 0;
    }
    memset(fs, 0, sizeof(*fs));
    fs->hle = hle;
    if (callbacks) {
        fs->callbacks = *callbacks;
    }
    fs->next_archive_handle = 1ull;
    if (!caronte_srv_register(srv, "fs:USER", fs_user_handler, fs)) {
        return 0;
    }
    return caronte_srv_register(srv, CARONTE_FS_FILE_PORT_NAME, fs_file_handler, fs);
}
