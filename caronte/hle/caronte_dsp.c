/* Implementación C11 de "dsp::DSP" (según 3DBrew).
 *
 * Comandos cubiertos:
 *   0x0007 SetSemaphore                      -> 0x00070040
 *   0x0008 GetSemaphore                      -> 0x00080080
 *   0x0009 ClearSemaphore                    -> 0x00090040
 *   0x000C ConvertProcessAddressFromDspDram  -> 0x000C0080
 *   0x000D WriteProcessPipe                  -> 0x000D0040
 *   0x000E ReadPipe                          -> 0x000E0082
 *   0x000F GetPipeReadableSize               -> 0x000F0080
 *   0x0010 ReadPipeIfPossible                -> 0x00100082
 *   0x0011 LoadComponent                     -> 0x00110080
 *   0x0012 UnloadComponent                   -> 0x00120040
 *   0x0015 RegisterInterruptEvents           -> 0x00150040
 *   0x0016 GetSemaphoreEventHandle           -> 0x00160042
 *   0x0017 SetSemaphoreMask                  -> 0x00170040
 *   0x001F GetHeadphoneStatus                -> 0x001F0080
 *   0x0021 GetIsDspOccupied                  -> 0x00210080
 *
 * Honestidad: cualquier canal fuera de 0..7 devuelve 0xD8E007ED, los punteros
 * fuera de [mem_base, +mem_size) devuelven 0xE0E01BF5 y los comandos aún no
 * implementados devuelven 0xF8C007F4 en la palabra [1] del buffer IPC.
 */

#include "caronte_dsp.h"

#include <stddef.h>
#include <string.h>

static int dsp_addr_in_range(uint32_t addr, uint32_t len, uint32_t mem_base, uint32_t mem_size) {
    if (addr < mem_base) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    if (off > mem_size || len > mem_size - off) {
        return 0;
    }
    return 1;
}

static int dsp_read_u32(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !dsp_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    *out = (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1u] << 8)
        | ((uint32_t)mem[off + 2u] << 16)
        | ((uint32_t)mem[off + 3u] << 24);
    return 1;
}

static int dsp_write_u32(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t val
) {
    if (!mem || !dsp_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1u] = (uint8_t)((val >> 8) & 0xFFu);
    mem[off + 2u] = (uint8_t)((val >> 16) & 0xFFu);
    mem[off + 3u] = (uint8_t)((val >> 24) & 0xFFu);
    return 1;
}

static uint32_t pop_pipe_bytes(CaronteDspPipe *pipe, uint8_t *dst, uint32_t size) {
    uint32_t to_read = (size < pipe->count) ? size : pipe->count;
    for (uint32_t i = 0u; i < to_read; i++) {
        dst[i] = pipe->data[pipe->head];
        pipe->head = (pipe->head + 1u) % CARONTE_DSP_PIPE_CAPACITY;
    }
    pipe->count -= to_read;
    return to_read;
}

static uint32_t handle_read_pipe(
    CaronteDsp *dsp,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t ipc,
    uint16_t cmd_id,
    int only_if_possible
) {
    uint32_t channel = 0u, req_size = 0u, recv_ptr = 0u;
    if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &channel)
        || !dsp_read_u32(mem, mem_base, mem_size, ipc + 12u, &req_size)
        || !dsp_read_u32(mem, mem_base, mem_size, ipc + CARONTE_DSP_RECV_BUF_OFFSET + 4u, &recv_ptr)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    req_size &= 0xFFFFu;
    if (channel >= CARONTE_DSP_MAX_CHANNELS) {
        uint32_t hdr = ((uint32_t)cmd_id << 16) | 0x0040u;
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, hdr)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_ENUM)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    if (req_size > 0u && !dsp_addr_in_range(recv_ptr, req_size, mem_base, mem_size)) {
        uint32_t hdr = ((uint32_t)cmd_id << 16) | 0x0040u;
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, hdr)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_ADDRESS)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    CaronteDspPipe *pipe = &dsp->pipes[channel];
    uint32_t bytes_read = 0u;
    if (!only_if_possible || pipe->count >= req_size) {
        bytes_read = pop_pipe_bytes(pipe, mem + (recv_ptr - mem_base), req_size);
    }

    uint32_t resp_hdr = ((uint32_t)cmd_id << 16) | 0x0082u;
    uint32_t buf_desc = (bytes_read << 14) | 0x0002u;
    if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
        || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
        || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, bytes_read)
        || !dsp_write_u32(mem, mem_base, mem_size, ipc + 12u, buf_desc)
        || !dsp_write_u32(mem, mem_base, mem_size, ipc + 16u, recv_ptr)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    return CARONTE_RES_OK;
}

static uint32_t dsp_service_handler(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)cpu;
    CaronteDsp *dsp = (CaronteDsp *)user_data;
    uint32_t ipc = req->ipc_addr;

    switch (req->command_id) {
    case 0x0007u: { /* SetSemaphore */
        uint32_t val = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &val)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        dsp->semaphore |= (uint16_t)(val & 0xFFFFu);
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00070040u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0008u: /* GetSemaphore */
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00080080u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, (uint32_t)dsp->semaphore)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0009u: { /* ClearSemaphore */
        uint32_t mask = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &mask)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        dsp->semaphore &= (uint16_t)~(mask & 0xFFFFu);
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00090040u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x000Cu: { /* ConvertProcessAddressFromDspDram */
        uint32_t dsp_addr = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &dsp_addr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint32_t proc_addr = dsp->dram_base + ((dsp_addr & 0xFFFFu) << 1);
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000C0080u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, proc_addr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x000Du: { /* WriteProcessPipe */
        uint32_t channel = 0u, size = 0u, buf_ptr = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &channel)
            || !dsp_read_u32(mem, mem_base, mem_size, ipc + 8u, &size)
            || !dsp_read_u32(mem, mem_base, mem_size, ipc + 16u, &buf_ptr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint32_t res = CARONTE_RES_OK;
        if (channel >= CARONTE_DSP_MAX_CHANNELS) {
            res = CARONTE_RES_INVALID_ENUM;
        } else if (size > 0u && !dsp_addr_in_range(buf_ptr, size, mem_base, mem_size)) {
            res = CARONTE_RES_INVALID_ADDRESS;
        } else if (dsp->callbacks.on_pipe_write) {
            const uint8_t *src = (size > 0u) ? (mem + (buf_ptr - mem_base)) : NULL;
            res = dsp->callbacks.on_pipe_write(dsp->callbacks.user_data, channel, src, size);
        }
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000D0040u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x000Eu: /* ReadPipe */
        return handle_read_pipe(dsp, mem, mem_base, mem_size, ipc, 0x000Eu, 0);

    case 0x000Fu: { /* GetPipeReadableSize */
        uint32_t channel = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &channel)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        if (channel >= CARONTE_DSP_MAX_CHANNELS) {
            if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000F0040u)
                || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_ENUM)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000F0080u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, dsp->pipes[channel].count)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0010u: /* ReadPipeIfPossible */
        return handle_read_pipe(dsp, mem, mem_base, mem_size, ipc, 0x0010u, 1);

    case 0x0011u: { /* LoadComponent */
        uint32_t size = 0u, prog_mask = 0u, data_mask = 0u, buf_ptr = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &size)
            || !dsp_read_u32(mem, mem_base, mem_size, ipc + 8u, &prog_mask)
            || !dsp_read_u32(mem, mem_base, mem_size, ipc + 12u, &data_mask)
            || !dsp_read_u32(mem, mem_base, mem_size, ipc + 20u, &buf_ptr)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        if (size > 0u && !dsp_addr_in_range(buf_ptr, size, mem_base, mem_size)) {
            if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00110040u)
                || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_INVALID_ADDRESS)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        uint32_t res = CARONTE_RES_OK;
        if (dsp->callbacks.on_component_load) {
            const uint8_t *src = (size > 0u) ? (mem + (buf_ptr - mem_base)) : NULL;
            res = dsp->callbacks.on_component_load(
                dsp->callbacks.user_data,
                src,
                size,
                (uint16_t)(prog_mask & 0xFFFFu),
                (uint16_t)(data_mask & 0xFFFFu)
            );
        }
        uint32_t loaded = (res == CARONTE_RES_OK) ? 1u : 0u;
        if (loaded) {
            dsp->component_loaded = 1u;
        }
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00110080u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, res)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, loaded)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0012u: /* UnloadComponent */
        dsp->component_loaded = 0u;
        if (dsp->callbacks.on_component_unload) {
            dsp->callbacks.on_component_unload(dsp->callbacks.user_data);
        }
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00120040u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0015u: { /* RegisterInterruptEvents */
        uint32_t channel = 0u, ev_handle = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 8u, &channel)
            || !dsp_read_u32(mem, mem_base, mem_size, ipc + 16u, &ev_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint32_t res = CARONTE_RES_OK;
        if (channel >= CARONTE_DSP_MAX_CHANNELS) {
            res = CARONTE_RES_INVALID_ENUM;
        } else {
            dsp->interrupt_events[channel] = ev_handle;
        }
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00150040u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0016u: { /* GetSemaphoreEventHandle */
        if (dsp->semaphore_event_handle == 0u) {
            uint32_t res = caronte_hle_create_event(
                dsp->hle, CARONTE_RESET_ONESHOT, &dsp->semaphore_event_handle
            );
            if (res != CARONTE_RES_OK) {
                if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00160040u)
                    || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                    return CARONTE_RES_INVALID_ADDRESS;
                }
                return CARONTE_RES_OK;
            }
        }
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00160042u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, 0u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 12u, dsp->semaphore_event_handle)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0017u: { /* SetSemaphoreMask */
        uint32_t mask = 0u;
        if (!dsp_read_u32(mem, mem_base, mem_size, ipc + 4u, &mask)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        dsp->semaphore_mask = (uint16_t)(mask & 0xFFFFu);
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00170040u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x001Fu: /* GetHeadphoneStatus */
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x001F0080u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, (uint32_t)dsp->headphone_inserted)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    case 0x0021u: /* GetIsDspOccupied */
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00210080u)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 8u, (uint32_t)dsp->component_loaded)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    default: {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!dsp_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !dsp_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    }
}

int caronte_dsp_init(
    CaronteDsp *dsp,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    const CaronteDspCallbacks *callbacks
) {
    if (!dsp || !hle || !srv) {
        return 0;
    }
    memset(dsp, 0, sizeof(*dsp));
    dsp->hle = hle;
    dsp->dram_base = CARONTE_DSP_DEFAULT_DRAM_BASE;
    if (callbacks) {
        dsp->callbacks = *callbacks;
    }
    return caronte_srv_register(srv, "dsp::DSP", dsp_service_handler, dsp);
}

uint32_t caronte_dsp_push_pipe(
    CaronteDsp *dsp,
    uint32_t channel,
    const uint8_t *data,
    uint32_t size
) {
    if (!dsp || (size > 0u && !data)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    if (channel >= CARONTE_DSP_MAX_CHANNELS) {
        return CARONTE_RES_INVALID_ENUM;
    }
    CaronteDspPipe *pipe = &dsp->pipes[channel];
    if (size > CARONTE_DSP_PIPE_CAPACITY - pipe->count) {
        return CARONTE_RES_OUT_OF_HANDLES;
    }
    for (uint32_t i = 0u; i < size; i++) {
        uint32_t tail = (pipe->head + pipe->count) % CARONTE_DSP_PIPE_CAPACITY;
        pipe->data[tail] = data[i];
        pipe->count++;
    }
    return CARONTE_RES_OK;
}

uint32_t caronte_dsp_signal_interrupt(
    CaronteDsp *dsp,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t channel
) {
    if (!dsp || !dsp->hle) {
        return CARONTE_RES_INVALID_ADDRESS;
    }
    if (channel >= CARONTE_DSP_MAX_CHANNELS) {
        return CARONTE_RES_INVALID_ENUM;
    }
    uint32_t ev_handle = dsp->interrupt_events[channel];
    if (ev_handle == 0u) {
        return CARONTE_RES_INVALID_HANDLE;
    }
    CaronteCpu tmp = {0};
    tmp.r[0] = ev_handle;
    caronte_hle_dispatch_svc(dsp->hle, &tmp, mem, mem_base, mem_size, 0x18u);
    return tmp.r[0];
}
