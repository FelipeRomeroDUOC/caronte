#ifndef CARONTE_SRV_H
#define CARONTE_SRV_H

/* Servicio "srv:" (Service Manager) y tabla de enrutamiento IPC de Caronte.
 *
 * Decisión de proyecto: separar "srv:" del núcleo de SVCs permite ir añadiendo
 * cada servicio de 3DS (fs:USER, gsp::Gpu, hid:USER, dsp::DSP) en su propio
 * módulo pequeño sin agrandar caronte_hle.c.
 */

#include "caronte_hle.h"

#define CARONTE_SRV_MAX_SERVICES 32u

typedef struct {
    char name[CARONTE_HLE_PORT_NAME_MAX];
    CaronteIpcHandler handler;
    void *user_data;
} CaronteServiceEntry;

typedef struct {
    CaronteHleContext *hle;
    CaronteServiceEntry services[CARONTE_SRV_MAX_SERVICES];
    uint32_t service_count;
    void (*on_missing_service)(void *user_data, const char *service_name);
    void *missing_user_data;
} CaronteSrv;

void caronte_srv_init(CaronteSrv *srv, CaronteHleContext *hle);
int caronte_srv_register(
    CaronteSrv *srv,
    const char *name,
    CaronteIpcHandler handler,
    void *user_data
);
void caronte_srv_set_missing_callback(
    CaronteSrv *srv,
    void (*on_missing)(void *user_data, const char *service_name),
    void *user_data
);

#endif /* CARONTE_SRV_H */
