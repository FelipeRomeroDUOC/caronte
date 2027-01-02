/* Implementación C11 de "hid:USER" y memoria compartida HID (según 3DBrew).
 *
 * Comandos cubiertos:
 *   0x000A GetIPCHandles  -> 0x000A0047, desc 0x14000000 (6 handles reales)
 *   0x0017 GetSoundVolume -> 0x00170080, volumen actual (0..63)
 *
 * Honestidad: acelerómetro, giroscopio y comandos de calibración aún no
 * implementados devuelven 0xF8C007F4 en la palabra [1] del buffer IPC.
 */

#include "caronte_hid.h"

#include <stddef.h>
#include <string.h>

static int hid_addr_in_range(uint32_t addr, uint32_t len, uint32_t mem_base, uint32_t mem_size) {
    if (addr < mem_base) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    if (off > mem_size || len > mem_size - off) {
        return 0;
    }
    return 1;
}

static int hid_read_u32(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !hid_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    *out = (uint32_t)mem[off]
        | ((uint32_t)mem[off + 1u] << 8)
        | ((uint32_t)mem[off + 2u] << 16)
        | ((uint32_t)mem[off + 3u] << 24);
    return 1;
}

static int hid_write_u16(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint16_t val
) {
    if (!mem || !hid_addr_in_range(addr, 2u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1u] = (uint8_t)((val >> 8) & 0xFFu);
    return 1;
}

static int hid_write_u32(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t val
) {
    if (!mem || !hid_addr_in_range(addr, 4u, mem_base, mem_size)) {
        return 0;
    }
    uint32_t off = addr - mem_base;
    mem[off] = (uint8_t)(val & 0xFFu);
    mem[off + 1u] = (uint8_t)((val >> 8) & 0xFFu);
    mem[off + 2u] = (uint8_t)((val >> 16) & 0xFFu);
    mem[off + 3u] = (uint8_t)((val >> 24) & 0xFFu);
    return 1;
}

static int hid_write_u64(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint64_t val
) {
    return hid_write_u32(mem, mem_base, mem_size, addr, (uint32_t)(val & 0xFFFFFFFFull))
        && hid_write_u32(mem, mem_base, mem_size, addr + 4u, (uint32_t)(val >> 32));
}

static uint64_t hid_read_u64(const uint8_t *mem, uint32_t mem_base, uint32_t mem_size, uint32_t addr) {
    uint32_t lo = 0u, hi = 0u;
    (void)hid_read_u32(mem, mem_base, mem_size, addr, &lo);
    (void)hid_read_u32(mem, mem_base, mem_size, addr + 4u, &hi);
    return ((uint64_t)hi << 32) | (uint64_t)lo;
}

static void signal_hid_event(CaronteHleContext *hle, uint32_t handle, uint8_t *mem, uint32_t mem_base, uint32_t mem_size) {
    if (!hle || handle == 0u) {
        return;
    }
    /* Reutiliza el mismo camino SVC 0x18 (SignalEvent) como única fuente de verdad. */
    CaronteCpu tmp = {0};
    tmp.r[0] = handle;
    caronte_hle_dispatch_svc(hle, &tmp, mem, mem_base, mem_size, 0x18u);
}

static uint32_t ensure_ipc_handles(CaronteHid *hid) {
    uint32_t res = CARONTE_RES_OK;
    if (hid->shared_mem_handle == 0u) {
        res = caronte_hle_create_session(hid->hle, "hid:SHM", &hid->shared_mem_handle);
        if (res != CARONTE_RES_OK) {
            return res;
        }
    }
    uint32_t *events[5] = {
        &hid->event_pad0,
        &hid->event_pad1,
        &hid->event_accel,
        &hid->event_gyro,
        &hid->event_debugpad,
    };
    for (uint32_t i = 0u; i < 5u; i++) {
        if (*events[i] == 0u) {
            res = caronte_hle_create_event(hid->hle, CARONTE_RESET_ONESHOT, events[i]);
            if (res != CARONTE_RES_OK) {
                return res;
            }
        }
    }
    return CARONTE_RES_OK;
}

static uint32_t hid_user_handler(
    void *user_data,
    CaronteCpu *cpu,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    const CaronteIpcRequest *req
) {
    (void)cpu;
    CaronteHid *hid = (CaronteHid *)user_data;
    uint32_t ipc = req->ipc_addr;

    switch (req->command_id) {
    case 0x000Au: { /* GetIPCHandles */
        uint32_t res = ensure_ipc_handles(hid);
        if (res != CARONTE_RES_OK) {
            if (!hid_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000A0040u)
                || !hid_write_u32(mem, mem_base, mem_size, ipc + 4u, res)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
            return CARONTE_RES_OK;
        }
        /* Descriptor 0x14000000 = copiar 6 handles (bits 31..26 = count - 1 = 5). */
        if (!hid_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x000A0047u)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 8u, 0x14000000u)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 12u, hid->shared_mem_handle)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 16u, hid->event_pad0)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 20u, hid->event_pad1)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 24u, hid->event_accel)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 28u, hid->event_gyro)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 32u, hid->event_debugpad)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }

    case 0x0017u: /* GetSoundVolume */
        if (!hid_write_u32(mem, mem_base, mem_size, ipc + 0u, 0x00170080u)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_OK)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 8u, (uint32_t)hid->sound_volume)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;

    default: {
        uint32_t resp_hdr = ((uint32_t)req->command_id << 16) | 0x0040u;
        if (!hid_write_u32(mem, mem_base, mem_size, ipc + 0u, resp_hdr)
            || !hid_write_u32(mem, mem_base, mem_size, ipc + 4u, CARONTE_RES_NOT_IMPLEMENTED)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        return CARONTE_RES_OK;
    }
    }
}

int caronte_hid_init(
    CaronteHid *hid,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    uint32_t shared_mem_addr
) {
    if (!hid || !hle || !srv) {
        return 0;
    }
    memset(hid, 0, sizeof(*hid));
    hid->hle = hle;
    hid->shared_mem_addr = shared_mem_addr;
    hid->sound_volume = 63u;
    return caronte_srv_register(srv, "hid:USER", hid_user_handler, hid);
}

uint32_t caronte_hid_update(
    CaronteHid *hid,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t pad_mask,
    int16_t circle_x,
    int16_t circle_y,
    uint8_t touch_active,
    uint16_t touch_x,
    uint16_t touch_y,
    uint64_t ticks
) {
    if (!hid || !mem || !hid_addr_in_range(hid->shared_mem_addr, CARONTE_HID_SHM_SIZE, mem_base, mem_size)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }

    uint32_t next_idx = hid->ring_initialized ? ((hid->ring_index + 1u) % CARONTE_HID_RING_COUNT) : 0u;
    hid->ring_index = next_idx;
    hid->ring_initialized = 1u;

    /* Bits 28..31 reflejan el pad circular como direcciones digitales (umbral ±41, 3DBrew). */
    uint32_t full_pad = pad_mask & 0x0FFFFFFFu;
    if (circle_x >= CARONTE_HID_CPAD_THRESHOLD) {
        full_pad |= CARONTE_KEY_CPAD_RIGHT;
    } else if (circle_x <= -CARONTE_HID_CPAD_THRESHOLD) {
        full_pad |= CARONTE_KEY_CPAD_LEFT;
    }
    if (circle_y >= CARONTE_HID_CPAD_THRESHOLD) {
        full_pad |= CARONTE_KEY_CPAD_UP;
    } else if (circle_y <= -CARONTE_HID_CPAD_THRESHOLD) {
        full_pad |= CARONTE_KEY_CPAD_DOWN;
    }

    uint32_t pressed = full_pad & ~hid->prev_pad_state;
    uint32_t released = hid->prev_pad_state & ~full_pad;
    hid->prev_pad_state = full_pad;
    uint32_t cpad_packed = (uint32_t)(uint16_t)circle_x | ((uint32_t)(uint16_t)circle_y << 16);

    /* Sección PAD + Circle Pad (+0x00). */
    uint32_t pad_base = hid->shared_mem_addr + CARONTE_HID_PAD_OFFSET;
    uint64_t prev_pad_ticks = hid_read_u64(mem, mem_base, mem_size, pad_base + 0x00u);
    (void)hid_write_u64(mem, mem_base, mem_size, pad_base + 0x08u, prev_pad_ticks);
    (void)hid_write_u64(mem, mem_base, mem_size, pad_base + 0x00u, ticks);
    (void)hid_write_u32(mem, mem_base, mem_size, pad_base + 0x10u, next_idx);
    (void)hid_write_u32(mem, mem_base, mem_size, pad_base + 0x1Cu, pad_mask & 0x0FFFFFFFu);
    (void)hid_write_u32(mem, mem_base, mem_size, pad_base + 0x20u, cpad_packed);

    uint32_t pad_entry = pad_base + CARONTE_HID_PAD_ENTRIES_OFFSET + next_idx * 0x10u;
    (void)hid_write_u32(mem, mem_base, mem_size, pad_entry + 0x00u, full_pad);
    (void)hid_write_u32(mem, mem_base, mem_size, pad_entry + 0x04u, pressed);
    (void)hid_write_u32(mem, mem_base, mem_size, pad_entry + 0x08u, released);
    (void)hid_write_u32(mem, mem_base, mem_size, pad_entry + 0x0Cu, cpad_packed);

    /* Sección Touch Screen (+0xA8). */
    uint32_t touch_base = hid->shared_mem_addr + CARONTE_HID_TOUCH_OFFSET;
    uint64_t prev_touch_ticks = hid_read_u64(mem, mem_base, mem_size, touch_base + 0x00u);
    (void)hid_write_u64(mem, mem_base, mem_size, touch_base + 0x08u, prev_touch_ticks);
    (void)hid_write_u64(mem, mem_base, mem_size, touch_base + 0x00u, ticks);
    (void)hid_write_u32(mem, mem_base, mem_size, touch_base + 0x10u, next_idx);

    uint32_t touch_entry = touch_base + CARONTE_HID_TOUCH_ENTRIES_OFFSET + next_idx * 0x08u;
    uint16_t tx = touch_active ? touch_x : 0u;
    uint16_t ty = touch_active ? touch_y : 0u;
    (void)hid_write_u16(mem, mem_base, mem_size, touch_entry + 0x00u, tx);
    (void)hid_write_u16(mem, mem_base, mem_size, touch_entry + 0x02u, ty);
    (void)hid_write_u32(mem, mem_base, mem_size, touch_entry + 0x04u, touch_active ? 1u : 0u);

    signal_hid_event(hid->hle, hid->event_pad0, mem, mem_base, mem_size);
    signal_hid_event(hid->hle, hid->event_pad1, mem, mem_base, mem_size);
    return CARONTE_RES_OK;
}
