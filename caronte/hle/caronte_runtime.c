/* Inicializador unificado del runtime HLE de Caronte (C11 portátil).
 *
 * Efecto práctico: tanto un ejecutable de prueba en Linux como la librería
 * nativa JNI en Android levantan todo el entorno Horizon OS en una sola llamada
 * y enlazan directamente contra caronte_fn/caronte_svc del juego recompilado.
 */

#include "caronte_runtime.h"

#include <stddef.h>
#include <string.h>

int caronte_runtime_init(CaronteRuntime *rt, const CaronteRuntimeConfig *cfg) {
    if (!rt) {
        return 0;
    }
    memset(rt, 0, sizeof(*rt));

    uint32_t heap_base = (cfg && cfg->heap_base) ? cfg->heap_base : CARONTE_DEFAULT_HEAP_BASE;
    uint32_t heap_size = (cfg && cfg->heap_size) ? cfg->heap_size : CARONTE_DEFAULT_HEAP_SIZE;
    uint32_t linear_base = (cfg && cfg->linear_base) ? cfg->linear_base : CARONTE_DEFAULT_LINEAR_BASE;
    uint32_t linear_size = (cfg && cfg->linear_size) ? cfg->linear_size : CARONTE_DEFAULT_LINEAR_SIZE;
    uint32_t gsp_shm = (cfg && cfg->gsp_shm_addr) ? cfg->gsp_shm_addr : CARONTE_DEFAULT_GSP_SHM_ADDR;
    uint32_t hid_shm = (cfg && cfg->hid_shm_addr) ? cfg->hid_shm_addr : CARONTE_DEFAULT_HID_SHM_ADDR;

    caronte_hle_init(&rt->hle, cfg ? &cfg->hle_callbacks : NULL);
    caronte_srv_init(&rt->srv, &rt->hle);

    if (!caronte_mem_init(&rt->mem, &rt->hle, heap_base, heap_size, linear_base, linear_size)) {
        return 0;
    }
    if (!caronte_fs_init(&rt->fs, &rt->hle, &rt->srv, cfg ? &cfg->fs_callbacks : NULL)) {
        return 0;
    }
    if (!caronte_gsp_init(&rt->gsp, &rt->hle, &rt->srv, gsp_shm, cfg ? &cfg->gsp_callbacks : NULL)) {
        return 0;
    }
    if (!caronte_hid_init(&rt->hid, &rt->hle, &rt->srv, hid_shm)) {
        return 0;
    }
    if (!caronte_dsp_init(&rt->dsp, &rt->hle, &rt->srv, cfg ? &cfg->dsp_callbacks : NULL)) {
        return 0;
    }

    caronte_hle_set_active(&rt->hle);
    return 1;
}
