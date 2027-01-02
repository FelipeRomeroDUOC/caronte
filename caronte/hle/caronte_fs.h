#ifndef CARONTE_FS_H
#define CARONTE_FS_H

/* Servicio IPC "fs:USER" y sub-sesiones de archivo ("fs:FILE") en C11 puro.
 *
 * Decisión de proyecto: delegar la E/S real en callbacks permite conectar hoy
 * archivos reales de prueba en PC y mañana la carpeta elegida por el usuario en
 * Android (SAF/fd/pread) sin modificar una línea de la lógica IPC de 3DS.
 */

#include "caronte_srv.h"

#define CARONTE_FS_MAX_ARCHIVES 32u
#define CARONTE_FS_MAX_FILES 32u
#define CARONTE_FS_FILE_PORT_NAME "fs:FILE"

#define CARONTE_ARCHIVE_ROMFS 0x00000003u
#define CARONTE_ARCHIVE_SAVEDATA 0x00000004u
#define CARONTE_ARCHIVE_SDMC 0x00000009u

#define CARONTE_RES_FS_NOT_FOUND 0xC8804478u

typedef struct {
    void *user_data;
    uint32_t (*open)(
        void *user_data,
        uint32_t archive_id,
        uint32_t path_type,
        const uint8_t *path_bytes,
        uint32_t path_size,
        uint32_t open_flags,
        void **out_file_ctx
    );
    uint32_t (*read)(
        void *user_data,
        void *file_ctx,
        uint64_t offset,
        uint8_t *dst,
        uint32_t size,
        uint32_t *out_bytes_read
    );
    uint32_t (*write)(
        void *user_data,
        void *file_ctx,
        uint64_t offset,
        const uint8_t *src,
        uint32_t size,
        uint32_t *out_bytes_written
    );
    uint32_t (*get_size)(
        void *user_data,
        void *file_ctx,
        uint64_t *out_size
    );
    void (*close)(void *user_data, void *file_ctx);
} CaronteFsCallbacks;

typedef struct {
    uint32_t active;
    uint32_t archive_id;
    uint64_t handle;
} CaronteFsArchive;

typedef struct {
    uint32_t active;
    uint32_t session_handle;
    void *file_ctx;
} CaronteFsFile;

typedef struct {
    CaronteHleContext *hle;
    CaronteFsCallbacks callbacks;
    CaronteFsArchive archives[CARONTE_FS_MAX_ARCHIVES];
    CaronteFsFile files[CARONTE_FS_MAX_FILES];
    uint64_t next_archive_handle;
    uint32_t initialized;
    uint32_t sdk_version;
} CaronteFs;

int caronte_fs_init(
    CaronteFs *fs,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    const CaronteFsCallbacks *callbacks
);

#endif /* CARONTE_FS_H */
