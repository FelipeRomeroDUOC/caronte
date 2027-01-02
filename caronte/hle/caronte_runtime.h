#ifndef CARONTE_RUNTIME_H
#define CARONTE_RUNTIME_H

/* Fachada única del runtime HLE de Caronte en C11 puro.
 *
 * Decisión de proyecto: agrupar en una sola estructura y una única llamada de
 * inicialización los 7 módulos HLE (kernel, srv:, memoria, fs:USER, gsp::Gpu,
 * hid:USER y dsp::DSP) evita que el futuro puente JNI de Android o el harness
 * de pruebas en PC tengan que cablear cada servicio por separado.
 */

#include "caronte_dsp.h"
#include "caronte_fs.h"
#include "caronte_gsp.h"
#include "caronte_hid.h"
#include "caronte_hle.h"
#include "caronte_mem.h"
#include "caronte_srv.h"

#define CARONTE_DEFAULT_HEAP_BASE 0x08000000u
#define CARONTE_DEFAULT_HEAP_SIZE 0x04000000u
#define CARONTE_DEFAULT_LINEAR_BASE 0x14000000u
#define CARONTE_DEFAULT_LINEAR_SIZE 0x04000000u
#define CARONTE_DEFAULT_GSP_SHM_ADDR 0x10002000u
#define CARONTE_DEFAULT_HID_SHM_ADDR 0x10000000u

typedef struct {
    uint32_t heap_base;
    uint32_t heap_size;
    uint32_t linear_base;
    uint32_t linear_size;
    uint32_t gsp_shm_addr;
    uint32_t hid_shm_addr;
    CaronteHleCallbacks hle_callbacks;
    CaronteFsCallbacks fs_callbacks;
    CaronteGspCallbacks gsp_callbacks;
    CaronteDspCallbacks dsp_callbacks;
} CaronteRuntimeConfig;

typedef struct {
    CaronteHleContext hle;
    CaronteSrv srv;
    CaronteMem mem;
    CaronteFs fs;
    CaronteGsp gsp;
    CaronteHid hid;
    CaronteDsp dsp;
} CaronteRuntime;

int caronte_runtime_init(CaronteRuntime *rt, const CaronteRuntimeConfig *cfg);

#endif /* CARONTE_RUNTIME_H */
