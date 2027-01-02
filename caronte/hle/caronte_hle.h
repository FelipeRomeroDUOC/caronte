#ifndef CARONTE_HLE_H
#define CARONTE_HLE_H

/* Núcleo HLE mínimo en C11 puro (sin dependencias de Android ni de Python).
 *
 * Decisión de proyecto: mantener la lógica de Horizon OS detrás de una tabla
 * pequeña de callbacks permite probar todo el runtime en Linux con pytest y gcc
 * hoy, y luego conectarlo al puente JNI/EGL/AAudio de Android sin reescribirlo.
 */

#include <stdint.h>

#include "caronte_cpu.h"

#define CARONTE_HLE_MAX_HANDLES 256u
#define CARONTE_HLE_PORT_NAME_MAX 16u
#define CARONTE_IPC_BUFFER_OFFSET 0x80u

/* Códigos oficiales de resultado de Horizon OS (3DBrew). */
#define CARONTE_RES_OK 0x00000000u
#define CARONTE_RES_TIMEOUT 0x09401BFEu
#define CARONTE_RES_OUT_OF_HANDLES 0xC8601801u
#define CARONTE_RES_OUT_OF_MEMORY 0xC860180Au
#define CARONTE_RES_PORT_NOT_FOUND 0xD88007FAu
#define CARONTE_RES_INVALID_ENUM 0xD8E007EDu
#define CARONTE_RES_MISALIGNED 0xD8E007F1u
#define CARONTE_RES_INVALID_HANDLE 0xD8E007F7u
#define CARONTE_RES_INVALID_ADDRESS 0xE0E01BF5u
#define CARONTE_RES_NOT_IMPLEMENTED 0xF8C007F4u

#define CARONTE_HANDLE_CURRENT_THREAD 0xFFFF8000u
#define CARONTE_HANDLE_CURRENT_PROCESS 0xFFFF8001u

typedef enum {
    CARONTE_RESET_ONESHOT = 0,
    CARONTE_RESET_STICKY = 1,
    CARONTE_RESET_PULSE = 2
} CaronteResetType;

typedef enum {
    CARONTE_OBJ_FREE = 0,
    CARONTE_OBJ_EVENT = 1,
    CARONTE_OBJ_MUTEX = 2,
    CARONTE_OBJ_SESSION = 3,
    CARONTE_OBJ_MEMBLOCK = 4
} CaronteHandleKind;

typedef struct {
    uint32_t handle;
    CaronteHandleKind kind;
    uint32_t reset_type;
    uint32_t signaled;
    char port_name[CARONTE_HLE_PORT_NAME_MAX];
} CaronteHandleEntry;

typedef struct {
    uint32_t session_handle;
    const char *port_name;
    uint32_t ipc_addr;
    uint32_t header;
    uint16_t command_id;
    uint8_t normal_params;
    uint8_t translate_params;
} CaronteIpcRequest;

typedef uint32_t (*CaronteIpcHandler)(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
);

typedef void (*CaronteMemSvcHandler)(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t imm
);

typedef struct {
    void *user_data;
    /* Punteros separados para que los módulos IPC y memoria no pisen el
     * user_data de los callbacks de plataforma. */
    void *ipc_user_data;
    void *mem_user_data;
    uint64_t (*get_ticks)(void *user_data);
    CaronteIpcHandler on_ipc_request;
    CaronteMemSvcHandler on_memory_svc;
    void (*on_unimplemented_svc)(void *user_data, uint32_t imm, CaronteCpu *cpu);
    void (*on_exit)(void *user_data);
    void (*on_break)(void *user_data, uint32_t reason);
} CaronteHleCallbacks;

typedef struct {
    CaronteHleCallbacks callbacks;
    CaronteHandleEntry handles[CARONTE_HLE_MAX_HANDLES];
    uint32_t next_handle_id;
    uint32_t process_id;
    uint32_t thread_id;
    uint64_t fallback_ticks;
    uint32_t exited;
    uint32_t last_break_reason;
} CaronteHleContext;

void caronte_hle_init(CaronteHleContext *ctx, const CaronteHleCallbacks *callbacks);
void caronte_hle_set_active(CaronteHleContext *ctx);
uint32_t caronte_hle_create_event(
    CaronteHleContext *ctx,
    CaronteResetType reset_type,
    uint32_t *out_handle
);
uint32_t caronte_hle_create_session(
    CaronteHleContext *ctx,
    const char *port_name,
    uint32_t *out_handle
);
uint32_t caronte_hle_create_memblock(
    CaronteHleContext *ctx,
    uint32_t *out_handle
);
int caronte_hle_has_handle(
    CaronteHleContext *ctx,
    uint32_t handle,
    CaronteHandleKind kind
);
void caronte_hle_dispatch_svc(
    CaronteHleContext *ctx,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t imm
);

#endif /* CARONTE_HLE_H */
