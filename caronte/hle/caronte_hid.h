#ifndef CARONTE_HID_H
#define CARONTE_HID_H

/* Servicio IPC "hid:USER" y memoria compartida HID (0x2B0 bytes) en C11 puro.
 *
 * Decisión de proyecto: en Android/PC, la capa de plataforma llama a
 * caronte_hid_update() una vez por frame o evento de entrada en lugar de cruzar
 * JNI en cada lectura del juego, manteniendo cero overhead en el bucle caliente.
 */

#include "caronte_srv.h"

#define CARONTE_HID_SHM_SIZE 0x2B0u
#define CARONTE_HID_PAD_OFFSET 0x000u
#define CARONTE_HID_PAD_ENTRIES_OFFSET 0x028u
#define CARONTE_HID_TOUCH_OFFSET 0x0A8u
#define CARONTE_HID_TOUCH_ENTRIES_OFFSET 0x020u
#define CARONTE_HID_RING_COUNT 8u

#define CARONTE_HID_CPAD_THRESHOLD 41

/* Máscaras oficiales de botones (3DBrew / HID Shared Memory). */
#define CARONTE_KEY_A (1u << 0)
#define CARONTE_KEY_B (1u << 1)
#define CARONTE_KEY_SELECT (1u << 2)
#define CARONTE_KEY_START (1u << 3)
#define CARONTE_KEY_RIGHT (1u << 4)
#define CARONTE_KEY_LEFT (1u << 5)
#define CARONTE_KEY_UP (1u << 6)
#define CARONTE_KEY_DOWN (1u << 7)
#define CARONTE_KEY_R (1u << 8)
#define CARONTE_KEY_L (1u << 9)
#define CARONTE_KEY_X (1u << 10)
#define CARONTE_KEY_Y (1u << 11)
#define CARONTE_KEY_CPAD_RIGHT (1u << 28)
#define CARONTE_KEY_CPAD_LEFT (1u << 29)
#define CARONTE_KEY_CPAD_UP (1u << 30)
#define CARONTE_KEY_CPAD_DOWN (1u << 31)

typedef struct {
    CaronteHleContext *hle;
    uint32_t shared_mem_addr;
    uint32_t shared_mem_handle;
    uint32_t event_pad0;
    uint32_t event_pad1;
    uint32_t event_accel;
    uint32_t event_gyro;
    uint32_t event_debugpad;
    uint32_t prev_pad_state;
    uint32_t ring_index;
    uint32_t ring_initialized;
    uint8_t sound_volume;
} CaronteHid;

int caronte_hid_init(
    CaronteHid *hid,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    uint32_t shared_mem_addr
);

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
);

#endif /* CARONTE_HID_H */
