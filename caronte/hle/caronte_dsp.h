#ifndef CARONTE_DSP_H
#define CARONTE_DSP_H

/* Servicio IPC "dsp::DSP" (control de componente, semáforo, eventos y pipes) en C11 puro.
 *
 * Decisión de proyecto: mantener el protocolo IPC de dsp::DSP separado del
 * mezclador/salida PCM (AAudio/Oboe en Android). Este módulo entrega las
 * escrituras de pipes sin copias mediante callback y expone helpers para
 * responder por pipe o disparar interrupciones hacia el juego.
 */

#include "caronte_srv.h"

#define CARONTE_DSP_MAX_CHANNELS 8u
#define CARONTE_DSP_PIPE_CAPACITY 256u
/* En Horizon OS, los static receive buffers (para ReadPipe*) viven en TLS + 0x180 (IPC + 0x100). */
#define CARONTE_DSP_RECV_BUF_OFFSET 0x100u
#define CARONTE_DSP_DEFAULT_DRAM_BASE 0x1FF40000u

typedef struct {
    void *user_data;
    uint32_t (*on_component_load)(
        void *user_data,
        const uint8_t *component_bytes,
        uint32_t size,
        uint16_t prog_mask,
        uint16_t data_mask
    );
    void (*on_component_unload)(void *user_data);
    uint32_t (*on_pipe_write)(
        void *user_data,
        uint32_t channel,
        const uint8_t *data,
        uint32_t size
    );
} CaronteDspCallbacks;

typedef struct {
    uint8_t data[CARONTE_DSP_PIPE_CAPACITY];
    uint32_t head;
    uint32_t count;
} CaronteDspPipe;

typedef struct {
    CaronteHleContext *hle;
    CaronteDspCallbacks callbacks;
    uint32_t dram_base;
    uint32_t semaphore_event_handle;
    uint32_t interrupt_events[CARONTE_DSP_MAX_CHANNELS];
    CaronteDspPipe pipes[CARONTE_DSP_MAX_CHANNELS];
    uint16_t semaphore;
    uint16_t semaphore_mask;
    uint8_t component_loaded;
    uint8_t headphone_inserted;
} CaronteDsp;

int caronte_dsp_init(
    CaronteDsp *dsp,
    CaronteHleContext *hle,
    CaronteSrv *srv,
    const CaronteDspCallbacks *callbacks
);

uint32_t caronte_dsp_push_pipe(
    CaronteDsp *dsp,
    uint32_t channel,
    const uint8_t *data,
    uint32_t size
);

uint32_t caronte_dsp_signal_interrupt(
    CaronteDsp *dsp,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t channel
);

#endif /* CARONTE_DSP_H */
