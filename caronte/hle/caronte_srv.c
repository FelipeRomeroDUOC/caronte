/* Implementación C11 del puerto "srv:" (Horizon OS / 3DBrew).
 *
 * Comandos cubiertos:
 *   0x0001 RegisterClient     -> header 0x00010040, result 0
 *   0x0002 EnableNotification -> header 0x00020042, result 0, evento ONESHOT
 *   0x0005 GetServiceHandle   -> header 0x00050042, sesión o error 0xD88007FA
 *
 * Honestidad: en Horizon OS, SendSyncRequest devuelve 0 cuando el transporte IPC
 * se completó y coloca el código de resultado del comando en la palabra [1] del
 * buffer IPC. Cualquier servicio no registrado o comando desconocido se informa
 * explícitamente con error sin crear handles falsos.
 */

#include "caronte_srv.h"

#include <stddef.h>
#include <string.h>

static int srv_addr_in_range(uint32_t addr, uint32_t len, uint32_t mem_base, uint32_t mem_size) {
    if (addr < mem_base) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    if (off > mem_size || len > mem_size - off) {
        return 0;
    }
    return 1;
}

static int srv_read_u32(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !srv_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    *out = (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1u] << 8)
        | ((uint32_t)mem[off + 2u] << 16)
        | ((uint32_t)mem[off + 3u] << 24);
    return 1;
}

static int srv_write_u32(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t val
) {
    if (!mem || !srv_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1u] = (uint8_t)((val >> 8) & 0xFFu);
    mem[off + 2u] = (uint8_t)((val >> 16) & 0xFFu);
    mem[off + 3u] = (uint8_t)((val >> 24) & 0xFFu);
    return 1;
}

static const CaronteServiceEntry *find_service(const CaronteSrv *srv, const char *name) {
    for (uint32_t i = 0u; i < srv->service_count; i++) {
        if (strcmp(srv->services[i].name, name) == 0) {
            return &srv->services[i];
        }
    }
    return NULL;
}

static uint32_t handle_srv_command(
    CaronteSrv *srv,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    uint32_t ipc = req->ipc_addr;

    switch (req->command_id) {
    case 0x0001u: /* RegisterClient */
        if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00010040u)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0002u: { /* EnableNotification */
        uint32_t ev_handle = 0u;
        uint32_t res = caronte_hle_create_event(srv->hle, CARONTE_RESET_ONESHOT, &ev_handle);
        if (res != CARONTE_RES_OK) {
            if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00020040u)
                || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00020042u)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 8u, 0u)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 12u, ev_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0005u: { /* GetServiceHandle */
        uint32_t w1 = 0u, w2 = 0u, name_len = 0u;
        if (!srv_read_u32(mem, mem_base, mem_size, ipc + 4u, &w1)
            || !srv_read_u32(mem, mem_base, mem_size, ipc + 8u, &w2)
            || !srv_read_u32(mem, mem_base, mem_size, ipc + 12u, &name_len)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        if (name_len > 8u) {
            name_len = 8u;
        }
        char raw[8];
        raw[0] = (char)(w1 & 0xFFu);
        raw[1] = (char)((w1 >> 8) & 0xFFu);
        raw[2] = (char)((w1 >> 16) & 0xFFu);
        raw[3] = (char)((w1 >> 24) & 0xFFu);
        raw[4] = (char)(w2 & 0xFFu);
        raw[5] = (char)((w2 >> 8) & 0xFFu);
        raw[6] = (char)((w2 >> 16) & 0xFFu);
        raw[7] = (char)((w2 >> 24) & 0xFFu);

        char name[CARONTE_HLE_PORT_NAME_MAX];
        memset(name, 0, sizeof(name));
        for (uint32_t i = 0u; i < name_len; i++) {
            name[i] = raw[i];
        }

        const CaronteServiceEntry *svc_entry = find_service(srv, name);
        if (!svc_entry) {
            if (srv->on_missing_service) {
                srv->on_missing_service(srv->missing_user_data, name);
            }
            if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00050040u)
                || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_PORT_NOT_FOUND)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }

        uint32_t sess_handle = 0u;
        uint32_t res = caronte_hle_create_session(srv->hle, name, &sess_handle);
        if (res != CARONTE_RES_OK) {
            if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00050040u)
                || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00050042u)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 8u, 0u)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 12u, sess_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    default: {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!srv_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !srv_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    }
}

static uint32_t srv_dispatch_ipc(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    CaronteSrv *srv = (CaronteSrv *)user_data;
    if (!srv || !req || !req->port_name) {
        return CARONTE_RES_INVALID_HANDLE;
    }
    if (strcmp(req->port_name, "srv:") == 0) {
        return handle_srv_command(srv, mem, mem_base, mem_size, req);
    }
    const CaronteServiceEntry *entry = find_service(srv, req->port_name);
    if (!entry || !entry->handler) {
        return CARONTE_RES_NOT_IMPLEMENTED;
    }
    return entry->handler(entry->user_data, cpu, mem, mem_base, mem_size, req);
}

void caronte_srv_init(CaronteSrv *srv, CaronteHleContext *hle) {
    if (!srv || !hle) {
        return;
    }
    memset(srv, 0, sizeof(*srv));
    srv->hle = hle;
    hle->callbacks.ipc_user_data = srv;
    hle->callbacks.on_ipc_request = srv_dispatch_ipc;
}

int caronte_srv_register(
    CaronteSrv *srv,
    const char *name,
    CaronteIpcHandler handler,
    void *user_data
) {
    if (!srv || !name || !handler) {
        return 0;
    }
    size_t len = strlen(name);
    if (len == 0u || len >= CARONTE_HLE_PORT_NAME_MAX) {
        return 0;
    }
    for (uint32_t i = 0u; i < srv->service_count; i++) {
        if (strcmp(srv->services[i].name, name) == 0) {
            srv->services[i].handler = handler;
            srv->services[i].user_data = user_data;
            return 1;
        }
    }
    if (srv->service_count >= CARONTE_SRV_MAX_SERVICES) {
        return 0;
    }
    CaronteServiceEntry *entry = &srv->services[srv->service_count++];
    memset(entry, 0, sizeof(*entry));
    memcpy(entry->name, name, len);
    entry->handler = handler;
    entry->user_data = user_data;
    return 1;
}

void caronte_srv_set_missing_callback(
    CaronteSrv *srv,
    void (*on_missing)(void *user_data, const char *service_name),
    void *user_data
) {
    if (!srv) {
        return;
    }
    srv->on_missing_service = on_missing;
    srv->missing_user_data = user_data;
}
