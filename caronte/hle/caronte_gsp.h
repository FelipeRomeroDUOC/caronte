#ifndef CARONTE_GSP_H
#define CARONTE_GSP_H

/* Servicio IPC "gsp::Gpu" y gestión de memoria compartida GSP en C11 puro.
 *
 * Decisión de proyecto: mantener gsp::Gpu desacoplado de OpenGL ES 3.0/Vulkan.
 * Este módulo solo gestiona derechos de GPU, interrupciones y el consumo de la
 * cola de comandos GX, entregando cada comando de 8 palabras al backend gráfico
 * mediante el callback on_gx_command.
 */

#include "caronte_srv.h"

#define CARONTE_GSP_IRQ_QUEUE_OFFSET 0x000u
#define CARONTE_GSP_IRQ_QUEUE_CAP 0x34u
#define CARONTE_GSP_IRQ_PDC_CAP 0x20u
#define CARONTE_GSP_IRQ_LIST_OFFSET 0x0Cu

#define CARONTE_GSP_GX_QUEUE_OFFSET 0x800u
#define CARONTE_GSP_GX_HEADER_SIZE 0x20u
#define CARONTE_GSP_GX_ENTRY_SIZE 0x20u
#define CARONTE_GSP_GX_MAX_COMMANDS 15u

#define CARONTE_GSP_SHM_MIN_SIZE (CARONTE_GSP_GX_QUEUE_OFFSET + 0x200u)

#define CARONTE_GSP_STATUS_HALTED 0x01u
#define CARONTE_GSP_STATUS_ERROR 0x80u

#define CARONTE_GSP_RES_NO_RIGHT 0xD8202A06u

typedef enum {
    CARONTE_GSP_IRQ_PSC0 = 0,
    CARONTE_GSP_IRQ_PSC1 = 1,
    CARONTE_GSP_IRQ_PDC0 = 2, /* VBlank pantalla superior */
    CARONTE_GSP_IRQ_PDC1 = 3, /* VBlank pantalla inferior */
    CARONTE_GSP_IRQ_PPF = 4,
    CARONTE_GSP_IRQ_P3D = 5,
    CARONTE_GSP_IRQ_DMA = 6
} CaronteGspInterrupt;

typedef enum {
    CARONTE_GX_CMD_REQUEST_DMA = 0x00,
    CARONTE_GX_CMD_PROCESS_COMMAND_LIST = 0x01,
    CARONTE_GX_CMD_MEMORY_FILL = 0x02,
    CARONTE_GX_CMD_DISPLAY_TRANSFER = 0x03,
    CARONTE_GX_CMD_TEXTURE_COPY = 0x04,
    CARONTE_GX_CMD_FLUSH_CACHE_REGIONS = 0x05
} CaronteGxCommandId;

typedef uint32_t (*CaronteGxCommandHandler)(
    void *user_data,
    uint8_t cmd_id,
    const uint32_t words[8],
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
);

typedef struct {
    void *user_data;
    CaronteGxCommandHandler on_gx_command;
    void (*on_lcd_force_black)(void *user_data, uint8_t force_black);
} CaronteGspCallbacks;

typedef struct {
    CaronteHleContext *hle;
    CaronteGspCallbacks callbacks;
    uint32_t shared_mem_addr;
    uint32_t shared_mem_handle;
    uint32_t relay_event_handle;
    uint32_t relay_registered;
    uint32_t has_right;
    uint8_t lcd_force_black;
} CaronteGsp;

int caronte_gsp_init(
    CaronteGsp *gsp,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    uint32_t shared_mem_addr,
    const CaronteGspCallbacks *callbacks
);

uint32_t caronte_gsp_signal_interrupt(
    CaronteGsp *gsp,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    CaronteGspInterrupt irq
);

#endif /* CARONTE_GSP_H */
