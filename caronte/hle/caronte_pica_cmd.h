#ifndef CARONTE_PICA_CMD_H
#define CARONTE_PICA_CMD_H

/* Decodificador de listas de comandos de la GPU PICA200 en C11 puro.
 *
 * Decisión de proyecto: separar la decodificación binaria de registros,
 * shaders y uniformes de PICA200 de cualquier llamada a OpenGL ES 3.0 o
 * Vulkan permite probar el flujo completo CPU -> gsp::Gpu -> PICA200 en Linux
 * sin contexto gráfico y cambiar o añadir backends sin tocar el parser.
 */

#include <stdint.h>

#include "caronte_gsp.h"

#define CARONTE_PICA_NUM_REGS 0x300u
#define CARONTE_PICA_VSH_CODE_MAX 1024u
#define CARONTE_PICA_VSH_OPDESCS_MAX 128u
#define CARONTE_PICA_VSH_FLOAT_UNIFORMS_MAX 96u
#define CARONTE_PICA_MAX_JUMPS 16u

/* Código propio para cortar bucles circulares en CMDBUF_JUMP sin colgarse. */
#define CARONTE_PICA_RES_JUMP_LIMIT 0xD8E02A01u

/* Registros clave de PICA200 (3DBrew GPU/Internal_Registers). */
#define CARONTE_PICA_REG_FINALIZE 0x010u
#define CARONTE_PICA_REG_FACECULLING_CONFIG 0x040u
#define CARONTE_PICA_REG_VIEWPORT_WIDTH 0x041u
#define CARONTE_PICA_REG_VIEWPORT_INVW 0x042u
#define CARONTE_PICA_REG_VIEWPORT_HEIGHT 0x043u
#define CARONTE_PICA_REG_VIEWPORT_INVH 0x044u
#define CARONTE_PICA_REG_VIEWPORT_XY 0x068u
#define CARONTE_PICA_REG_TEXUNIT_CONFIG 0x080u
#define CARONTE_PICA_REG_TEXUNIT0_DIM 0x082u
#define CARONTE_PICA_REG_TEXUNIT0_PARAM 0x083u
#define CARONTE_PICA_REG_TEXUNIT0_ADDR1 0x085u
#define CARONTE_PICA_REG_TEXUNIT0_TYPE 0x08Eu
#define CARONTE_PICA_REG_TEXUNIT1_DIM 0x092u
#define CARONTE_PICA_REG_TEXUNIT1_PARAM 0x093u
#define CARONTE_PICA_REG_TEXUNIT1_ADDR 0x095u
#define CARONTE_PICA_REG_TEXUNIT1_TYPE 0x096u
#define CARONTE_PICA_REG_TEXUNIT2_DIM 0x09Au
#define CARONTE_PICA_REG_TEXUNIT2_PARAM 0x09Bu
#define CARONTE_PICA_REG_TEXUNIT2_ADDR 0x09Du
#define CARONTE_PICA_REG_TEXUNIT2_TYPE 0x09Eu
#define CARONTE_PICA_REG_TEXENV0_SOURCE 0x0C0u
#define CARONTE_PICA_REG_TEXENV1_SOURCE 0x0C8u
#define CARONTE_PICA_REG_TEXENV2_SOURCE 0x0D0u
#define CARONTE_PICA_REG_TEXENV3_SOURCE 0x0D8u
#define CARONTE_PICA_REG_TEXENV_UPDATE_BUFFER 0x0E0u
#define CARONTE_PICA_REG_TEXENV4_SOURCE 0x0F0u
#define CARONTE_PICA_REG_TEXENV5_SOURCE 0x0F8u
#define CARONTE_PICA_REG_TEXENV_BUFFER_COLOR 0x0FDu
#define CARONTE_PICA_REG_COLOR_OPERATION 0x100u
#define CARONTE_PICA_REG_BLEND_FUNC 0x101u
#define CARONTE_PICA_REG_BLEND_COLOR 0x103u
#define CARONTE_PICA_REG_FRAGOP_ALPHA_TEST 0x104u
#define CARONTE_PICA_REG_DEPTH_COLOR_MASK 0x107u
#define CARONTE_PICA_REG_COLORBUFFER_LOC 0x11Cu
#define CARONTE_PICA_REG_DEPTHBUFFER_LOC 0x11Du
#define CARONTE_PICA_REG_FRAMEBUFFER_DIM 0x11Eu
#define CARONTE_PICA_REG_ATTRIBBUFFERS_LOC 0x200u
#define CARONTE_PICA_REG_ATTRIBBUFFERS_FORMAT_LOW 0x201u
#define CARONTE_PICA_REG_ATTRIBBUFFERS_FORMAT_HIGH 0x202u
#define CARONTE_PICA_REG_INDEXBUFFER_CONFIG 0x227u
#define CARONTE_PICA_REG_NUMVERTICES 0x228u
#define CARONTE_PICA_REG_VERTEX_OFFSET 0x22Au
#define CARONTE_PICA_REG_DRAWARRAYS 0x22Eu
#define CARONTE_PICA_REG_DRAWELEMENTS 0x22Fu
#define CARONTE_PICA_REG_CMDBUF_SIZE0 0x238u
#define CARONTE_PICA_REG_CMDBUF_SIZE1 0x239u
#define CARONTE_PICA_REG_CMDBUF_ADDR0 0x23Au
#define CARONTE_PICA_REG_CMDBUF_ADDR1 0x23Bu
#define CARONTE_PICA_REG_CMDBUF_JUMP0 0x23Cu
#define CARONTE_PICA_REG_CMDBUF_JUMP1 0x23Du
#define CARONTE_PICA_REG_PRIMITIVE_CONFIG 0x25Eu
#define CARONTE_PICA_REG_VSH_BOOLUNIFORM 0x2B0u
#define CARONTE_PICA_REG_VSH_INTUNIFORM_I0 0x2B1u
#define CARONTE_PICA_REG_VSH_ENTRYPOINT 0x2BAu
#define CARONTE_PICA_REG_VSH_FLOATUNIFORM_INDEX 0x2C0u
#define CARONTE_PICA_REG_VSH_FLOATUNIFORM_DATA0 0x2C1u
#define CARONTE_PICA_REG_VSH_FLOATUNIFORM_DATA7 0x2C8u
#define CARONTE_PICA_REG_VSH_CODETRANSFER_INDEX 0x2CBu
#define CARONTE_PICA_REG_VSH_CODETRANSFER_DATA0 0x2CCu
#define CARONTE_PICA_REG_VSH_CODETRANSFER_DATA7 0x2D3u
#define CARONTE_PICA_REG_VSH_OPDESCS_INDEX 0x2D5u
#define CARONTE_PICA_REG_VSH_OPDESCS_DATA0 0x2D6u
#define CARONTE_PICA_REG_VSH_OPDESCS_DATA7 0x2DDu

typedef struct CarontePica CarontePica;

typedef struct {
    void *user_data;
    void (*on_draw_arrays)(
        void *user_data,
        const CarontePica *pica,
        uint32_t num_vertices,
        uint32_t vertex_offset
    );
    void (*on_draw_elements)(
        void *user_data,
        const CarontePica *pica,
        uint32_t num_vertices,
        uint32_t index_config
    );
    void (*on_finalize)(void *user_data, const CarontePica *pica);
    uint32_t (*on_display_transfer)(
        void *user_data,
        const uint32_t words[8],
        uint8_t *mem,
        uint32_t mem_base,
        uint32_t mem_size
    );
    uint32_t (*on_texture_copy)(
        void *user_data,
        const uint32_t words[8],
        uint8_t *mem,
        uint32_t mem_base,
        uint32_t mem_size
    );
} CarontePicaCallbacks;

struct CarontePica {
    CaronteGsp *gsp;
    CarontePicaCallbacks callbacks;
    uint32_t regs[CARONTE_PICA_NUM_REGS];
    uint32_t vsh_code[CARONTE_PICA_VSH_CODE_MAX];
    uint32_t vsh_opdescs[CARONTE_PICA_VSH_OPDESCS_MAX];
    float vsh_float_uniforms[CARONTE_PICA_VSH_FLOAT_UNIFORMS_MAX][4];
    uint32_t vsh_code_index;
    uint32_t vsh_opdescs_index;
    uint32_t vsh_float_uniform_index;
    uint8_t vsh_float_uniform_is32;
    uint8_t vsh_float_staging_count;
    uint32_t vsh_float_staging[4];
    uint32_t commands_processed;
    uint32_t draws_submitted;
    /* Vista temporal de memoria válida solo durante process_command_list. */
    const uint8_t *cur_mem;
    uint32_t cur_mem_base;
    uint32_t cur_mem_size;
};

int caronte_pica_init(
    CarontePica *pica,
    CaronteGsp *gsp,
    const CarontePicaCallbacks *callbacks
);

float caronte_pica_float24_to_f32(uint32_t raw24);

uint32_t caronte_pica_process_command_list(
    CarontePica *pica,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t cmd_addr,
    uint32_t cmd_size
);

/* Adaptador con la firma exacta de CaronteGxCommandHandler para gsp::Gpu. */
uint32_t caronte_pica_on_gx_command(
    void *user_data,
    uint8_t cmd_id,
    const uint32_t words[8],
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
);

#endif /* CARONTE_PICA_CMD_H */
