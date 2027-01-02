#define _POSIX_C_SOURCE 200809L

/* Puente JNI mínimo entre la cáscara Java de Android y el núcleo C11 de Caronte.
 *
 * Decisión de proyecto: mantener todo el estado del runtime HLE, el decodificador
 * PICA200, el contexto EGL/GLES 3.0 y la memoria compartida HID dentro de una
 * sola estructura nativa permite que el bucle del juego corra 100% en C11 sin
 * cruzar a ART ni crear objetos Java por frame.
 */

#include <EGL/egl.h>
#include <GLES3/gl3.h>
#include <android/log.h>
#include <android/native_window_jni.h>
#include <jni.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "caronte_gles.h"
#include "caronte_pica_cmd.h"
#include "caronte_runtime.h"

#define CARONTE_LOG_TAG "CaronteNative"
#define CARONTE_3DS_CPU_HZ 268111856ull

typedef struct {
    CaronteRuntime runtime;
    CarontePica pica;
    CaronteGles gles;
    uint8_t hid_shm[CARONTE_HID_SHM_SIZE];
    EGLDisplay dpy;
    EGLSurface surf;
    EGLContext ctx;
    ANativeWindow *window;
    uint32_t surface_w;
    uint32_t surface_h;
    int gles_ready;
    char renderer_info[256];
} CaronteAndroidSession;

static uint64_t android_get_3ds_ticks(void *user_data) {
    (void)user_data;
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return 0ull;
    }
    uint64_t sec_ticks = (uint64_t)ts.tv_sec * CARONTE_3DS_CPU_HZ;
    uint64_t nsec_ticks = ((uint64_t)ts.tv_nsec * CARONTE_3DS_CPU_HZ) / 1000000000ull;
    return sec_ticks + nsec_ticks;
}

static void android_destroy_surface(CaronteAndroidSession *s) {
    if (!s) {
        return;
    }
    if (s->gles_ready && s->dpy != EGL_NO_DISPLAY && s->ctx != EGL_NO_CONTEXT) {
        eglMakeCurrent(s->dpy, s->surf, s->surf, s->ctx);
        caronte_gles_destroy(&s->gles);
    }
    s->gles_ready = 0;

    if (s->dpy != EGL_NO_DISPLAY) {
        eglMakeCurrent(s->dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        if (s->ctx != EGL_NO_CONTEXT) {
            eglDestroyContext(s->dpy, s->ctx);
        }
        if (s->surf != EGL_NO_SURFACE) {
            eglDestroySurface(s->dpy, s->surf);
        }
        eglTerminate(s->dpy);
    }
    s->dpy = EGL_NO_DISPLAY;
    s->surf = EGL_NO_SURFACE;
    s->ctx = EGL_NO_CONTEXT;

    if (s->window) {
        ANativeWindow_release(s->window);
        s->window = NULL;
    }
    s->surface_w = 0u;
    s->surface_h = 0u;
}

static CaronteAndroidSession *from_handle(jlong handle) {
    return (CaronteAndroidSession *)(uintptr_t)handle;
}

JNIEXPORT jlong JNICALL
Java_dev_caronte_CaronteNative_nativeCreate(JNIEnv *env, jclass cls) {
    (void)env;
    (void)cls;
    CaronteAndroidSession *s = (CaronteAndroidSession *)calloc(1u, sizeof(*s));
    if (!s) {
        return 0;
    }
    s->dpy = EGL_NO_DISPLAY;
    s->surf = EGL_NO_SURFACE;
    s->ctx = EGL_NO_CONTEXT;
    snprintf(s->renderer_info, sizeof(s->renderer_info), "GLES 3.0 sin inicializar");

    CaronteRuntimeConfig cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.hle_callbacks.get_ticks = android_get_3ds_ticks;
    cfg.gsp_callbacks.user_data = &s->pica;
    cfg.gsp_callbacks.on_gx_command = caronte_pica_on_gx_command;

    if (!caronte_runtime_init(&s->runtime, &cfg)) {
        free(s);
        return 0;
    }
    if (!caronte_pica_init(&s->pica, &s->runtime.gsp, NULL)) {
        free(s);
        return 0;
    }
    return (jlong)(uintptr_t)s;
}

JNIEXPORT void JNICALL
Java_dev_caronte_CaronteNative_nativeDestroy(JNIEnv *env, jclass cls, jlong handle) {
    (void)env;
    (void)cls;
    CaronteAndroidSession *s = from_handle(handle);
    if (!s) {
        return;
    }
    android_destroy_surface(s);
    free(s);
}

JNIEXPORT jboolean JNICALL
Java_dev_caronte_CaronteNative_nativeSurfaceChanged(
    JNIEnv *env,
    jclass cls,
    jlong handle,
    jobject surface,
    jint width,
    jint height
) {
    (void)cls;
    CaronteAndroidSession *s = from_handle(handle);
    if (!s || !surface || width <= 0 || height <= 0) {
        return JNI_FALSE;
    }

    android_destroy_surface(s);
    s->window = ANativeWindow_fromSurface(env, surface);
    if (!s->window) {
        snprintf(s->renderer_info, sizeof(s->renderer_info), "Error: ANativeWindow nulo");
        return JNI_FALSE;
    }

    s->dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    if (s->dpy == EGL_NO_DISPLAY || !eglInitialize(s->dpy, NULL, NULL)) {
        snprintf(s->renderer_info, sizeof(s->renderer_info), "Error: eglInitialize");
        android_destroy_surface(s);
        return JNI_FALSE;
    }

    const EGLint cfg_attrs[] = {
        EGL_SURFACE_TYPE, EGL_WINDOW_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
        EGL_RED_SIZE, 8,
        EGL_GREEN_SIZE, 8,
        EGL_BLUE_SIZE, 8,
        EGL_ALPHA_SIZE, 8,
        EGL_DEPTH_SIZE, 24,
        EGL_NONE
    };
    EGLConfig cfg = NULL;
    EGLint num_cfg = 0;
    if (!eglChooseConfig(s->dpy, cfg_attrs, &cfg, 1, &num_cfg) || num_cfg < 1) {
        snprintf(s->renderer_info, sizeof(s->renderer_info), "Error: sin config EGL ES3");
        android_destroy_surface(s);
        return JNI_FALSE;
    }

    s->surf = eglCreateWindowSurface(s->dpy, cfg, s->window, NULL);
    const EGLint ctx_attrs[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
    s->ctx = eglCreateContext(s->dpy, cfg, EGL_NO_CONTEXT, ctx_attrs);
    if (s->surf == EGL_NO_SURFACE || s->ctx == EGL_NO_CONTEXT
        || !eglMakeCurrent(s->dpy, s->surf, s->surf, s->ctx)) {
        snprintf(s->renderer_info, sizeof(s->renderer_info), "Error: contexto EGL ES3");
        android_destroy_surface(s);
        return JNI_FALSE;
    }

    if (!caronte_gles_init(&s->gles, CARONTE_GLES_DEFAULT_WIDTH, CARONTE_GLES_DEFAULT_HEIGHT)) {
        snprintf(
            s->renderer_info, sizeof(s->renderer_info), "Error GLES: %s", s->gles.last_error
        );
        android_destroy_surface(s);
        return JNI_FALSE;
    }

    CarontePicaCallbacks pica_cbs;
    memset(&pica_cbs, 0, sizeof(pica_cbs));
    caronte_gles_bind_pica(&s->gles, &pica_cbs);
    s->pica.callbacks = pica_cbs;

    s->surface_w = (uint32_t)width;
    s->surface_h = (uint32_t)height;
    s->gles_ready = 1;

    const char *vendor = (const char *)glGetString(GL_VENDOR);
    const char *renderer = (const char *)glGetString(GL_RENDERER);
    snprintf(
        s->renderer_info,
        sizeof(s->renderer_info),
        "%s | %s (%ux%u)",
        vendor ? vendor : "desconocido",
        renderer ? renderer : "desconocido",
        (unsigned)s->surface_w,
        (unsigned)s->surface_h
    );
    __android_log_print(ANDROID_LOG_INFO, CARONTE_LOG_TAG, "GPU activa: %s", s->renderer_info);

    caronte_gles_present_dual_screen(&s->gles, 0u, s->surface_w, s->surface_h);
    eglSwapBuffers(s->dpy, s->surf);
    return JNI_TRUE;
}

JNIEXPORT void JNICALL
Java_dev_caronte_CaronteNative_nativeSurfaceDestroyed(JNIEnv *env, jclass cls, jlong handle) {
    (void)env;
    (void)cls;
    android_destroy_surface(from_handle(handle));
}

JNIEXPORT jboolean JNICALL
Java_dev_caronte_CaronteNative_nativeRenderFrame(JNIEnv *env, jclass cls, jlong handle) {
    (void)env;
    (void)cls;
    CaronteAndroidSession *s = from_handle(handle);
    if (!s || !s->gles_ready || s->dpy == EGL_NO_DISPLAY || s->surf == EGL_NO_SURFACE) {
        return JNI_FALSE;
    }
    if (!caronte_gles_present_dual_screen(&s->gles, 0u, s->surface_w, s->surface_h)) {
        return JNI_FALSE;
    }
    return eglSwapBuffers(s->dpy, s->surf) ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT void JNICALL
Java_dev_caronte_CaronteNative_nativeSetInput(
    JNIEnv *env,
    jclass cls,
    jlong handle,
    jint buttons_mask,
    jshort circle_x,
    jshort circle_y,
    jboolean touching,
    jint touch_x,
    jint touch_y
) {
    (void)env;
    (void)cls;
    CaronteAndroidSession *s = from_handle(handle);
    if (!s) {
        return;
    }
    uint16_t tx = (touch_x < 0) ? 0u : (uint16_t)touch_x;
    uint16_t ty = (touch_y < 0) ? 0u : (uint16_t)touch_y;
    (void)caronte_hid_update(
        &s->runtime.hid,
        s->hid_shm,
        CARONTE_DEFAULT_HID_SHM_ADDR,
        sizeof(s->hid_shm),
        (uint32_t)buttons_mask,
        (int16_t)circle_x,
        (int16_t)circle_y,
        touching ? 1u : 0u,
        tx,
        ty,
        android_get_3ds_ticks(NULL)
    );
}

JNIEXPORT jstring JNICALL
Java_dev_caronte_CaronteNative_nativeGetRendererInfo(JNIEnv *env, jclass cls, jlong handle) {
    (void)cls;
    CaronteAndroidSession *s = from_handle(handle);
    if (!s) {
        return (*env)->NewStringUTF(env, "Sesión nativa inactiva");
    }
    return (*env)->NewStringUTF(env, s->renderer_info);
}
