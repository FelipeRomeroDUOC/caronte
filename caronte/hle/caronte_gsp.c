/* Implementación C11 de "gsp::Gpu" y memoria compartida GSP (según 3DBrew).
 *
 * Comandos cubiertos:
 *   0x000B SetLcdForceBlack             -> 0x000B0040
 *   0x000C TriggerCmdReqQueue           -> 0x000C0040 (despacha cola GX en +0x800)
 *   0x0013 RegisterInterruptRelayQueue  -> 0x00130082 (devuelve thread_id + handle SHM)
 *   0x0014 UnregisterInterruptRelayQueue-> 0x00140040
 *   0x0015 TryAcquireRight              -> 0x00150040
 *   0x0016 AcquireRight                 -> 0x00160040
 *   0x0017 ReleaseRight                 -> 0x00170040
 *
 * Nota de diseño: el bloque GX mide 0x200 bytes por cliente (cabecera de 0x20
 * bytes + 15 entradas de 8 palabras = 0x1E0 bytes). Si no hay callback gráfico
 * conectado, cada comando se marca explícitamente con estado de error (0x80) y
 * 0xF8C007F4 en la cabecera de la cola.
 */

#include "caronte_gsp.h"

#include <stddef.h>

static int gsp_addr_in_range(uint32_t addr, uint32_t len, uint32_t mem_base, uint32_t mem_size) {
    if (addr < mem_base) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    if (off > mem_size || len > mem_size - off) {
        return 0;
    }
    return 1;
}

static int gsp_read_u32(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !gsp_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    *out = (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1u] << 8)
        | ((uint32_t)mem[off + 2u] << 16)
        | ((uint32_t)mem[off + 3u] << 24);
    return 1;
}

static int gsp_write_u32(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t val
) {
    if (!mem || !gsp_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1u] = (uint8_t)((val >> 8) & 0xFFu);
    mem[off + 2u] = (uint8_t)((val >> 16) & 0xFFu);
    mem[off + 3u] = (uint8_t)((val >> 24) & 0xFFu);
    return 1;
}

static uint32_t process_gx_queue(
    CaronteGsp *gsp,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
) {
    uint32_t q_addr = gsp->shared_mem_addr + CARONTE_GSP_GX_QUEUE_OFFSET;
    if (!mem || !gsp_addr_in_range(q_addr, 0x200u, mem_base, mem_size)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    uint8_t *q = mem + (q_addr - mem_base);
    if (q[3] & 1u) {
        /* Cola congelada por el cliente hasta que limpie el bit y reintente. */
        q[2] |= CARONTE_GSP_STATUS_HALTED;
        return CARONTE_RES_OK;
    }
    q[2] &= (uint8_t)~CARONTE_GSP_STATUS_HALTED;

    while (q[1] > 0u) {
        uint8_t idx = (uint8_t)(q[0] % CARONTE_GSP_GX_MAX_COMMANDS);
        q[0] = (uint8_t)((idx + 1u) % CARONTE_GSP_GX_MAX_COMMANDS);
        q[1] = (uint8_t)(q[1] - 1u);

        uint32_t entry_addr = q_addr + CARONTE_GSP_GX_HEADER_SIZE + (uint32_t)idx * CARONTE_GSP_GX_ENTRY_SIZE;
        uint32_t words[8];
        for (uint32_t w = 0u; w < 8u; w++) {
            if (!gsp_read_u32(mem, mem_base, mem_size, entry_addr + w * 4u, &words[w])) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
        }

        uint8_t cmd_id = (uint8_t)(words[0] & 0xFFu);
        uint8_t stop_after = (uint8_t)((words[0] >> 16) & 1u);
        uint32_t res = CARONTE_RES_NOT_IMPLEMENTED;
        if (!gsp->has_right && cmd_id != CARONTE_GX_CMD_MEMORY_FILL) {
            res = CARONTE_GSP_RES_NO_RIGHT;
        } else if (gsp->callbacks.on_gx_command) {
            res = gsp->callbacks.on_gx_command(
                gsp->callbacks.user_data, cmd_id, words, mem, mem_base, mem_size
            );
        }

        if (res != CARONTE_RES_OK) {
            q[2] |= CARONTE_GSP_STATUS_ERROR;
            (void)gsp_write_u32(mem, mem_base, mem_size, q_addr + 4u, res);
            break;
        }
        if (stop_after) {
            q[2] |= CARONTE_GSP_STATUS_HALTED;
            break;
        }
    }
    return CARONTE_RES_OK;
}

static uint32_t gsp_gpu_handler(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)cpu;
    CaronteGsp *gsp = (CaronteGsp *)user_data;
    uint32_t ipc = req->ipc_addr;

    switch (req->command_id) {
    case 0x000Bu: { /* SetLcdForceBlack */
        uint32_t flag = 0u;
        if (!gsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &flag)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        gsp->lcd_force_black = (uint8_t)(flag & 1u);
        if (gsp->callbacks.on_lcd_force_black) {
            gsp->callbacks.on_lcd_force_black(gsp->callbacks.user_data, gsp->lcd_force_black);
        }
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000B0040u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x000Cu: { /* TriggerCmdReqQueue */
        uint32_t res = process_gx_queue(gsp, mem, mem_base, mem_size);
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000C0040u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0013u: { /* RegisterInterruptRelayQueue */
        uint32_t ev_handle = 0u;
        if (!gsp_read_u32(mem, mem_base, mem_size, ipc + 12u, &ev_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint32_t shm_handle = gsp->shared_mem_handle;
        if (shm_handle == 0u) {
            uint32_t res = caronte_hle_create_session(gsp->hle, "gsp:SHM", &shm_handle);
            if (res != CARONTE_RES_OK) {
                if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00130040u)
                    || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                    return CARONTE_RES_INVALID_ADDRESS;
                }
                return CARONTE_RES_OK;
            }
            gsp->shared_mem_handle = shm_handle;
        }
        gsp->relay_event_handle = ev_handle;
        gsp->relay_registered = 1u;
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00130082u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 8u, 0u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 12u, 0u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 16u, shm_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0014u: /* UnregisterInterruptRelayQueue */
        gsp->relay_event_handle = 0u;
        gsp->relay_registered = 0u;
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00140040u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0015u: /* TryAcquireRight */
        gsp->has_right = 1u;
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00150040u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0016u: /* AcquireRight */
        gsp->has_right = 1u;
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00160040u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0017u: /* ReleaseRight */
        gsp->has_right = 0u;
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00170040u)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    default: {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!gsp_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !gsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    }
}

int caronte_gsp_init(
    CaronteGsp *gsp,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    uint32_t shared_mem_addr,
    const CaronteGspCallbacks *callbacks
) {
    if (!gsp || !hle || !srv) {
        return 0;
    }
    gsp->hle = hle;
    if (callbacks) {
        gsp->callbacks = *callbacks;
    } else {
        gsp->callbacks.user_data = NULL;
        gsp->callbacks.on_gx_command = NULL;
        gsp->callbacks.on_lcd_force_black = NULL;
    }
    gsp->shared_mem_addr = shared_mem_addr;
    gsp->shared_mem_handle = 0u;
    gsp->relay_event_handle = 0u;
    gsp->relay_registered = 0u;
    gsp->has_right = 0u;
    gsp->lcd_force_black = 0u;
    return caronte_srv_register(srv, "gsp::Gpu", gsp_gpu_handler, gsp);
}

uint32_t caronte_gsp_signal_interrupt(
    CaronteGsp *gsp,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    CaronteGspInterrupt irq
) {
    if (!gsp || !gsp->hle || !mem) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    if ((uint32_t)irq > (uint32_t)CARONTE_GSP_IRQ_DMA) {
        return CARONTE_RES_INVALID_ENUM;
    }
    uint32_t q_addr = gsp->shared_mem_addr + CARONTE_GSP_IRQ_QUEUE_OFFSET;
    if (!gsp_addr_in_range(q_addr, 0x40u, mem_base, mem_size)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    uint8_t *q = mem + (q_addr - mem_base);
    uint8_t index = q[0];
    uint8_t count = q[1];
    uint32_t is_pdc = (irq == CARONTE_GSP_IRQ_PDC0 || irq == CARONTE_GSP_IRQ_PDC1);

    if (is_pdc) {
        if (count >= CARONTE_GSP_IRQ_PDC_CAP) {
            uint32_t miss_off = (irq == CARONTE_GSP_IRQ_PDC0) ? 4u : 8u;
            uint32_t missed = 0u;
            (void)gsp_read_u32(mem, mem_base, mem_size, q_addr + miss_off, &missed);
            (void)gsp_write_u32(mem, mem_base, mem_size, q_addr + miss_off, missed + 1u);
            return CARONTE_RES_OK;
        }
    } else if (count >= CARONTE_GSP_IRQ_QUEUE_CAP) {
        q[2] = 1u;
        return CARONTE_RES_OK;
    }

    uint32_t slot = ((uint32_t)index + (uint32_t)count) % CARONTE_GSP_IRQ_QUEUE_CAP;
    q[CARONTE_GSP_IRQ_LIST_OFFSET + slot] = (uint8_t)irq;
    q[1] = (uint8_t)(count + 1u);

    if (gsp->relay_registered && gsp->relay_event_handle != 0u) {
        /* Reutiliza el mismo camino SVC 0x18 (SignalEvent) como única fuente de verdad. */
        CaronteCpu tmp = {0};
        tmp.r[0] = gsp->relay_event_handle;
        caronte_hle_dispatch_svc(gsp->hle, &tmp, mem, mem_base, mem_size, 0x18u);
        return tmp.r[0];
    }
    return CARONTE_RES_OK;
}
