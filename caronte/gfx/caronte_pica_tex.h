#ifndef CARONTE_PICA_TEX_H
#define CARONTE_PICA_TEX_H

/* Decodificador puro en C11 de texturas PICA200 (mosaico Morton 8x8 -> RGBA8).
 *
 * Decisión de proyecto: aislar la decodificación de píxeles sin dependencias
 * de OpenGL ES permite verificarla píxel a píxel en Linux y reutilizarla sin
 * cambios tanto en caronte_gles como en el futuro backend Vulkan (caronte_vk).
 */

#include <stdint.h>

typedef enum {
    CARONTE_PICA_TEX_RGBA8 = 0,
    CARONTE_PICA_TEX_RGB8 = 1,
    CARONTE_PICA_TEX_RGBA5551 = 2,
    CARONTE_PICA_TEX_RGB565 = 3,
    CARONTE_PICA_TEX_RGBA4 = 4,
    CARONTE_PICA_TEX_LA8 = 5,
    CARONTE_PICA_TEX_HILO8 = 6,
    CARONTE_PICA_TEX_L8 = 8,
    CARONTE_PICA_TEX_A8 = 9,
    CARONTE_PICA_TEX_ETC1 = 12,
    CARONTE_PICA_TEX_ETC1A4 = 13
} CarontePicaTexFormat;

/* Devuelve el tamaño en bytes de la textura en memoria PICA200, o 0 si el
 * formato aún no está soportado o las dimensiones no son múltiplos de 8.
 */
uint32_t caronte_pica_tex_byte_size(
    CarontePicaTexFormat fmt,
    uint32_t width,
    uint32_t height
);

/* Decodifica una textura PICA200 en orden Morton 8x8 a RGBA8 lineal
 * (fila 0 = parte superior de la textura en memoria de la 3DS).
 * Devuelve 1 si tuvo éxito, 0 si los parámetros o tamaños son inválidos.
 */
int caronte_pica_tex_decode_rgba8(
    const uint8_t *src,
    uint32_t src_size,
    CarontePicaTexFormat fmt,
    uint32_t width,
    uint32_t height,
    uint8_t *rgba_out,
    uint32_t rgba_out_size
);

#endif /* CARONTE_PICA_TEX_H */
