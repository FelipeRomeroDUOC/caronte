#ifndef CARONTE_GLES_H
#define CARONTE_GLES_H

/* Renderer mínimo OpenGL ES 3.0 en C11 puro, desacoplado de EGL y de Android.
 *
 * Decisión de proyecto: ubicar este módulo en caronte/gfx/ (fuera de
 * caronte/hle/) evita que los enlaces puros de CPU+HLE dependan de -lGLESv2, y
 * no incluir nada de EGL/X11/JNI permite reutilizar exactamente el mismo
 * archivo C11 en pruebas headless sobre Linux (Mesa) y en Android (SurfaceView).
 */

#include <GLES3/gl3.h>
#include <stdint.h>

#include "caronte_pica_cmd.h"
#include "caronte_pica_tex.h"

#define CARONTE_GLES_DEFAULT_WIDTH 400u
#define CARONTE_GLES_DEFAULT_HEIGHT 240u
#define CARONTE_GLES_BOTTOM_WIDTH 320u
#define CARONTE_GLES_BOTTOM_HEIGHT 240u
#define CARONTE_GLES_MAX_PROGRAMS 64u
#define CARONTE_GLES_MAX_ATTR_BUFS 12u
#define CARONTE_GLES_MAX_TEX_UNITS 3u
#define CARONTE_GLES_TEV_STAGES 6u
#define CARONTE_GLES_NUM_SCREENS 2u
#define CARONTE_GLES_ERROR_MAX 512u

typedef enum {
    CARONTE_SCREEN_TOP = 0,
    CARONTE_SCREEN_BOTTOM = 1
} CaronteScreenId;

typedef struct {
    uint64_t code_hash;
    uint32_t entrypoint;
    GLuint program;
    GLint loc_c;
    GLint loc_tex[CARONTE_GLES_MAX_TEX_UNITS];
    GLint loc_tev_enabled;
    GLint loc_tev_source;
    GLint loc_tev_operand;
    GLint loc_tev_combiner;
    GLint loc_tev_color;
    GLint loc_tev_scale;
    GLint loc_tev_buf_color;
    GLint loc_tev_update_buf;
    GLint loc_alpha_test;
    uint8_t used;
} CaronteGlesProgram;

typedef struct {
    uint32_t width;
    uint32_t height;
    GLuint fbo;
    GLuint color_tex;
    GLuint depth_rbo;
    GLuint vao;
    GLuint vbos[CARONTE_GLES_MAX_ATTR_BUFS];
    GLuint ebo;
    GLuint tex_units[CARONTE_GLES_MAX_TEX_UNITS];
    GLuint fallback_tex;
    GLuint screen_tex[CARONTE_GLES_NUM_SCREENS];
    GLuint screen_read_fbo;
    uint32_t screen_width[CARONTE_GLES_NUM_SCREENS];
    uint32_t screen_height[CARONTE_GLES_NUM_SCREENS];
    uint32_t screen_fb_addr[CARONTE_GLES_NUM_SCREENS];
    GLuint blit_program;
    GLint blit_loc_tex;
    uint32_t last_colorbuf_addr;
    uint8_t has_drawn_fbo;
    uint8_t *tex_decode_buf;
    uint32_t tex_decode_cap;
    CaronteGlesProgram programs[CARONTE_GLES_MAX_PROGRAMS];
    int32_t active_program;
    uint32_t draws_executed;
    uint32_t dropped_draws;
    uint32_t display_transfers;
    char last_error[CARONTE_GLES_ERROR_MAX];
} CaronteGles;

/* Requiere un contexto OpenGL ES 3.0 activo antes de llamar. */
int caronte_gles_init(CaronteGles *gles, uint32_t width, uint32_t height);
void caronte_gles_destroy(CaronteGles *gles);

/* Compila y registra un programa GLSL ES 3.00 (frag_src == NULL genera el
 * fragment shader TEV de 6 etapas ajustado a los outputs del vertex shader).
 * En caso de error escribe last_error y devuelve 0.
 */
int caronte_gles_register_program(
    CaronteGles *gles,
    uint64_t code_hash,
    uint32_t entrypoint,
    const char *vert_src,
    const char *frag_src,
    uint32_t *out_program_id
);

int caronte_gles_select_program(CaronteGles *gles, uint32_t program_id);
void caronte_gles_clear(CaronteGles *gles, float r, float g, float b, float a);
int caronte_gles_read_pixels(CaronteGles *gles, uint8_t *rgba_out, uint32_t out_size);

/* Configura las direcciones destino de DisplayTransfer para pantalla superior/inferior. */
void caronte_gles_set_screen_addrs(CaronteGles *gles, uint32_t top_addr, uint32_t bottom_addr);
int caronte_gles_read_screen_pixels(
    CaronteGles *gles,
    CaronteScreenId screen,
    uint8_t *rgba_out,
    uint32_t out_size
);

/* Compone pantalla superior (400:240) e inferior centrada (320:240) sobre dst_fbo. */
int caronte_gles_present_dual_screen(
    CaronteGles *gles,
    GLuint dst_fbo,
    uint32_t dst_width,
    uint32_t dst_height
);

/* Conecta los callbacks de dibujo y DisplayTransfer de PICA200 a este renderer. */
void caronte_gles_bind_pica(CaronteGles *gles, CarontePicaCallbacks *cbs);

/* Hash FNV-1a estable para emparejar binarios VSH cargados con shaders GLSL. */
uint64_t caronte_gles_hash_words(const uint32_t *words, uint32_t count);

#endif /* CARONTE_GLES_H */
