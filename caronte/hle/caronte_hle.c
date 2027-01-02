/* Implementación v1 del núcleo HLE mínimo de Caronte en C11 portátil.
 *
 * Honestidad de comportamiento: cualquier SVC, handle o comando IPC que aún no
 * tenga soporte real devuelve los códigos de error documentados de Horizon OS
 * (p. ej. 0xF8C007F4 o 0xD8E007F7) en lugar de fingir éxito silenciosamente.
 */

#include "caronte_hle.h"

#include <stddef.h>
#include <string.h>

static CaronteHleContext *g_active_ctx = NULL;

static int addr_in_range(uint32_t addr, uint32_t len, uint32_t mem_base, uint32_t mem_size) {
    if (addr < mem_base) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    if (off > mem_size || len > mem_size - off) {
        return 0;
    }
    return 1;
}

static int read_u32_checked(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    *out = (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1u] << 8)
        | ((uint32_t)mem[off + 2u] << 16)
        | ((uint32_t)mem[off + 3u] << 24);
    return 1;
}

static int read_cstr_checked(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    char *dst,
    size_t dst_cap
) {
    if (!mem || dst_cap == 0u || !addr_in_range(addr, 1u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    size_t i = 0u;
    while (i + 1u < dst_cap && off + i < mem_size) {
        char ch = (char)mem[off + i];
        dst[i] = ch;
        if (ch == '\0') {
            return 1;
        }
        i++;
    }
    dst[i] = '\0';
    return 1;
}

static CaronteHandleEntry *find_handle(CaronteHleContext *ctx, uint32_t handle) {
    if (handle == 0u) {
        return NULL;
    }
    for (uint32_t i = 0u; i < CARONTE_HLE_MAX_HANDLES; i++) {
        if (ctx->handles[i].kind != CARONTE_OBJ_FREE && ctx->handles[i].handle == handle) {
            return &ctx->handles[i];
        }
    }
    return NULL;
}

static CaronteHandleEntry *alloc_handle(CaronteHleContext *ctx, CaronteHandleKind kind) {
    for (uint32_t i = 0u; i < CARONTE_HLE_MAX_HANDLES; i++) {
        if (ctx->handles[i].kind == CARONTE_OBJ_FREE) {
            CaronteHandleEntry *entry = &ctx->handles[i];
            memset(entry, 0, sizeof(*entry));
            /* Arrancar en 0x00010001 evita colisiones con 0 y pseudo-handles (0xFFFF8000+). */
            entry->handle = ctx->next_handle_id++;
            if (ctx->next_handle_id >= 0xFFFF0000u || ctx->next_handle_id < 0x00010001u) {
                ctx->next_handle_id = 0x00010001u;
            }
            entry->kind = kind;
            return entry;
        }
    }
    return NULL;
}

void caronte_hle_init(CaronteHleContext *ctx, const CaronteHleCallbacks *callbacks) {
    if (!ctx) {
        return;
    }
    memset(ctx, 0, sizeof(*ctx));
    if (callbacks) {
        ctx->callbacks = *callbacks;
    }
    ctx->next_handle_id = 0x00010001u;
    ctx->process_id = 1u;
    ctx->thread_id = 1u;
}

void caronte_hle_set_active(CaronteHleContext *ctx) {
    g_active_ctx = ctx;
}

uint32_t caronte_hle_create_event(
    CaronteHleContext *ctx,
    CaronteResetType reset_type,
    uint32_t *out_handle
) {
    if (!ctx || !out_handle) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    if ((uint32_t)reset_type > CARONTE_RESET_PULSE) {
        return CARONTE_RES_INVALID_ENUM;
    }
    CaronteHandleEntry *entry = alloc_handle(ctx, CARONTE_OBJ_EVENT);
    if (!entry) {
        return CARONTE_RES_OUT_OF_HANDLES;
    }
    entry->reset_type = (uint32_t)reset_type;
    entry->signaled = 0u;
    *out_handle = entry->handle;
    return CARONTE_RES_OK;
}

uint32_t caronte_hle_create_session(
    CaronteHleContext *ctx,
    const char *port_name,
    uint32_t *out_handle
) {
    if (!ctx || !port_name || !out_handle) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    size_t len = strlen(port_name);
    if (len == 0u || len >= CARONTE_HLE_PORT_NAME_MAX) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    CaronteHandleEntry *entry = alloc_handle(ctx, CARONTE_OBJ_SESSION);
    if (!entry) {
        return CARONTE_RES_OUT_OF_HANDLES;
    }
    memcpy(entry->port_name, port_name, len);
    entry->port_name[len] = '\0';
    *out_handle = entry->handle;
    return CARONTE_RES_OK;
}

uint32_t caronte_hle_create_memblock(
    CaronteHleContext *ctx,
    uint32_t *out_handle
) {
    if (!ctx || !out_handle) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    CaronteHandleEntry *entry = alloc_handle(ctx, CARONTE_OBJ_MEMBLOCK);
    if (!entry) {
        return CARONTE_RES_OUT_OF_HANDLES;
    }
    *out_handle = entry->handle;
    return CARONTE_RES_OK;
}

int caronte_hle_has_handle(
    CaronteHleContext *ctx,
    uint32_t handle,
    CaronteHandleKind kind
) {
    if (!ctx) {
        return 0;
    }
    CaronteHandleEntry *entry = find_handle(ctx, handle);
    return (entry != NULL && entry->kind == kind) ? 1 : 0;
}

void caronte_hle_dispatch_svc(
    CaronteHleContext *ctx,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t imm
) {
    if (!ctx || !cpu) {
        return;
    }

    switch (imm) {
    case 0x01u: /* ControlMemory */
    case 0x02u: /* QueryMemory */
    case 0x1Eu: /* CreateMemoryBlock */
    case 0x1Fu: /* MapMemoryBlock */
    case 0x20u: /* UnmapMemoryBlock */
        if (ctx->callbacks.on_memory_svc) {
            void *mem_ctx = ctx->callbacks.mem_user_data
                ? ctx->callbacks.mem_user_data
                : ctx->callbacks.user_data;
            ctx->callbacks.on_memory_svc(mem_ctx, cpu, mem, mem_base, mem_size, imm);
            return;
        }
        if (ctx->callbacks.on_unimplemented_svc) {
            ctx->callbacks.on_unimplemented_svc(ctx->callbacks.user_data, imm, cpu);
        }
        cpu->r[0] = CARONTE_RES_NOT_IMPLEMENTED;
        return;

    case 0x03u: /* ExitProcess */
        ctx->exited = 1u;
        if (ctx->callbacks.on_exit) {
            ctx->callbacks.on_exit(ctx->callbacks.user_data);
        }
        return;

    case 0x13u: { /* CreateMutex(out* -> r1, initialLocked = r1) */
        CaronteHandleEntry *entry = alloc_handle(ctx, CARONTE_OBJ_MUTEX);
        if (!entry) {
            cpu->r[0] = CARONTE_RES_OUT_OF_HANDLES;
            return;
        }
        /* Convención de señal: un mutex está listo para adquirirse cuando NO está bloqueado. */
        entry->signaled = (cpu->r[1] & 1u) ? 0u : 1u;
        cpu->r[0] = CARONTE_RES_OK;
        cpu->r[1] = entry->handle;
        return;
    }

    case 0x14u: { /* ReleaseMutex(handle = r0) */
        CaronteHandleEntry *entry = find_handle(ctx, cpu->r[0]);
        if (!entry || entry->kind != CARONTE_OBJ_MUTEX) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        entry->signaled = 1u;
        cpu->r[0] = CARONTE_RES_OK;
        return;
    }

    case 0x17u: { /* CreateEvent(out* -> r1, resetType = r1) */
        uint32_t handle = 0u;
        uint32_t res = caronte_hle_create_event(ctx, (CaronteResetType)cpu->r[1], &handle);
        cpu->r[0] = res;
        if (res == CARONTE_RES_OK) {
            cpu->r[1] = handle;
        }
        return;
    }

    case 0x18u: { /* SignalEvent(handle = r0) */
        CaronteHandleEntry *entry = find_handle(ctx, cpu->r[0]);
        if (!entry || entry->kind != CARONTE_OBJ_EVENT) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        entry->signaled = 1u;
        cpu->r[0] = CARONTE_RES_OK;
        return;
    }

    case 0x19u: { /* ClearEvent(handle = r0) */
        CaronteHandleEntry *entry = find_handle(ctx, cpu->r[0]);
        if (!entry || entry->kind != CARONTE_OBJ_EVENT) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        entry->signaled = 0u;
        cpu->r[0] = CARONTE_RES_OK;
        return;
    }

    case 0x23u: { /* CloseHandle(handle = r0) */
        CaronteHandleEntry *entry = find_handle(ctx, cpu->r[0]);
        if (!entry) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        memset(entry, 0, sizeof(*entry));
        cpu->r[0] = CARONTE_RES_OK;
        return;
    }

    case 0x24u: { /* WaitSynchronization1(handle = r0, timeout_ns = r2:r3) */
        CaronteHandleEntry *entry = find_handle(ctx, cpu->r[0]);
        if (!entry || (entry->kind != CARONTE_OBJ_EVENT && entry->kind != CARONTE_OBJ_MUTEX)) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        if (!entry->signaled) {
            /* En un runtime monohilo inicial nunca bloqueamos indefinidamente el proceso;
             * devolver timeout permite probar rutas de espera sin congelar tests ni depuración. */
            cpu->r[0] = CARONTE_RES_TIMEOUT;
            return;
        }
        if (entry->kind == CARONTE_OBJ_MUTEX) {
            entry->signaled = 0u;
        } else if (entry->reset_type != CARONTE_RESET_STICKY) {
            entry->signaled = 0u;
        }
        cpu->r[0] = CARONTE_RES_OK;
        return;
    }

    case 0x28u: { /* GetSystemTick() -> r0:r1 */
        uint64_t ticks = ctx->callbacks.get_ticks
            ? ctx->callbacks.get_ticks(ctx->callbacks.user_data)
            : ++ctx->fallback_ticks;
        cpu->r[0] = (uint32_t)(ticks & 0xFFFFFFFFull);
        cpu->r[1] = (uint32_t)(ticks >> 32);
        return;
    }

    case 0x2Du: { /* ConnectToPort(out* -> r1, portName_ptr = r1) */
        char name[CARONTE_HLE_PORT_NAME_MAX];
        if (!read_cstr_checked(mem, mem_base, mem_size, cpu->r[1], name, sizeof(name))) {
            cpu->r[0] = CARONTE_RES_INVALID_ADDRESS;
            return;
        }
        uint32_t handle = 0u;
        uint32_t res = caronte_hle_create_session(ctx, name, &handle);
        cpu->r[0] = res;
        if (res == CARONTE_RES_OK) {
            cpu->r[1] = handle;
        }
        return;
    }

    case 0x32u: { /* SendSyncRequest(session = r0), cabecera IPC en TLS + 0x80 */
        CaronteHandleEntry *entry = find_handle(ctx, cpu->r[0]);
        if (!entry || entry->kind != CARONTE_OBJ_SESSION) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        uint32_t ipc_addr = cpu->tls + CARONTE_IPC_BUFFER_OFFSET;
        uint32_t header = 0u;
        if (!read_u32_checked(mem, mem_base, mem_size, ipc_addr, &header)) {
            cpu->r[0] = CARONTE_RES_INVALID_ADDRESS;
            return;
        }
        if (!ctx->callbacks.on_ipc_request) {
            cpu->r[0] = CARONTE_RES_NOT_IMPLEMENTED;
            return;
        }
        CaronteIpcRequest req;
        req.session_handle = entry->handle;
        req.port_name = entry->port_name;
        req.ipc_addr = ipc_addr;
        req.header = header;
        req.command_id = (uint16_t)(header >> 16);
        req.normal_params = (uint8_t)((header >> 6) & 0x3Fu);
        req.translate_params = (uint8_t)(header & 0x3Fu);
        void *ipc_ctx = ctx->callbacks.ipc_user_data
            ? ctx->callbacks.ipc_user_data
            : ctx->callbacks.user_data;
        cpu->r[0] = ctx->callbacks.on_ipc_request(
            ipc_ctx, cpu, mem, mem_base, mem_size, &req
        );
        return;
    }

    case 0x35u: { /* GetProcessId(out* -> r1, process = r1) */
        if (cpu->r[1] != CARONTE_HANDLE_CURRENT_PROCESS) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        cpu->r[0] = CARONTE_RES_OK;
        cpu->r[1] = ctx->process_id;
        return;
    }

    case 0x37u: { /* GetThreadId(out* -> r1, thread = r1) */
        if (cpu->r[1] != CARONTE_HANDLE_CURRENT_THREAD) {
            cpu->r[0] = CARONTE_RES_INVALID_HANDLE;
            return;
        }
        cpu->r[0] = CARONTE_RES_OK;
        cpu->r[1] = ctx->thread_id;
        return;
    }

    case 0x3Cu: /* Break(reason = r0) */
        ctx->last_break_reason = cpu->r[0];
        if (ctx->callbacks.on_break) {
            ctx->callbacks.on_break(ctx->callbacks.user_data, cpu->r[0]);
        }
        return;

    default:
        if (ctx->callbacks.on_unimplemented_svc) {
            ctx->callbacks.on_unimplemented_svc(ctx->callbacks.user_data, imm, cpu);
        }
        cpu->r[0] = CARONTE_RES_NOT_IMPLEMENTED;
        return;
    }
}

void caronte_svc(CaronteCpu *cpu, uint8_t *mem, uint32_t mem_base, uint32_t mem_size, uint32_t imm) {
    if (!g_active_ctx) {
        if (cpu) {
            cpu->r[0] = CARONTE_RES_NOT_IMPLEMENTED;
        }
        return;
    }
    caronte_hle_dispatch_svc(g_active_ctx, cpu, mem, mem_base, mem_size, imm);
}
