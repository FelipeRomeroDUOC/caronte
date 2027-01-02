#include "caronte_pica_tex.h"

#include <stddef.h>

static uint32_t tex_bytes_per_texel(CarontePicaTexFormat fmt) {
    switch (fmt) {
    case CARONTE_PICA_TEX_RGBA8:
        return 4u;
    case CARONTE_PICA_TEX_RGB8:
        return 3u;
    case CARONTE_PICA_TEX_RGBA5551:
    case CARONTE_PICA_TEX_RGB565:
    case CARONTE_PICA_TEX_RGBA4:
    case CARONTE_PICA_TEX_LA8:
        return 2u;
    case CARONTE_PICA_TEX_L8:
    case CARONTE_PICA_TEX_A8:
        return 1u;
    default:
        return 0u;
    }
}

static uint32_t tex_morton_index_8x8(uint32_t lx, uint32_t ly) {
    return (lx & 1u)
        | ((ly & 1u) << 1)
        | ((lx & 2u) << 1)
        | ((ly & 2u) << 2)
        | ((lx & 4u) << 2)
        | ((ly & 4u) << 3);
}

static uint8_t expand5(uint32_t v) {
    return (uint8_t)((v << 3) | (v >> 2));
}

static uint8_t expand6(uint32_t v) {
    return (uint8_t)((v << 2) | (v >> 4));
}

static uint8_t expand4(uint32_t v) {
    return (uint8_t)((v << 4) | v);
}

uint32_t caronte_pica_tex_byte_size(
    CarontePicaTexFormat fmt,
    uint32_t width,
    uint32_t height
) {
    if (width == 0u || height == 0u || width > 1024u || height > 1024u) {
        return 0u;
    }
    if ((width & 7u) != 0u || (height & 7u) != 0u) {
        return 0u;
    }
    uint32_t bpp = tex_bytes_per_texel(fmt);
    if (bpp == 0u) {
        return 0u;
    }
    return width * height * bpp;
}

int caronte_pica_tex_decode_rgba8(
    const uint8_t *src,
    uint32_t src_size,
    CarontePicaTexFormat fmt,
    uint32_t width,
    uint32_t height,
    uint8_t *rgba_out,
    uint32_t rgba_out_size
) {
    if (!src || !rgba_out) {
        return 0;
    }
    uint32_t needed_src = caronte_pica_tex_byte_size(fmt, width, height);
    if (needed_src == 0u || src_size < needed_src) {
        return 0;
    }
    uint32_t needed_dst = width * height * 4u;
    if (rgba_out_size < needed_dst) {
        return 0;
    }

    uint32_t bpp = tex_bytes_per_texel(fmt);
    uint32_t tiles_per_row = width >> 3;

    for (uint32_t y = 0u; y < height; ++y) {
        uint32_t tile_y = y >> 3;
        uint32_t ly = y & 7u;
        for (uint32_t x = 0u; x < width; ++x) {
            uint32_t tile_x = x >> 3;
            uint32_t lx = x & 7u;
            uint32_t texel_idx = (tile_y * tiles_per_row + tile_x) * 64u
                + tex_morton_index_8x8(lx, ly);
            const uint8_t *p = src + texel_idx * bpp;
            uint8_t *dst = rgba_out + (y * width + x) * 4u;

            switch (fmt) {
            case CARONTE_PICA_TEX_RGBA8:
                /* Orden en RAM de PICA200: ABGR (byte 0 = A, byte 3 = R). */
                dst[0] = p[3];
                dst[1] = p[2];
                dst[2] = p[1];
                dst[3] = p[0];
                break;

            case CARONTE_PICA_TEX_RGB8:
                dst[0] = p[2];
                dst[1] = p[1];
                dst[2] = p[0];
                dst[3] = 255u;
                break;

            case CARONTE_PICA_TEX_RGBA5551: {
                uint16_t raw = (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
                dst[0] = expand5((raw >> 11) & 0x1Fu);
                dst[1] = expand5((raw >> 6) & 0x1Fu);
                dst[2] = expand5((raw >> 1) & 0x1Fu);
                dst[3] = (raw & 1u) ? 255u : 0u;
                break;
            }

            case CARONTE_PICA_TEX_RGB565: {
                uint16_t raw = (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
                dst[0] = expand5((raw >> 11) & 0x1Fu);
                dst[1] = expand6((raw >> 5) & 0x3Fu);
                dst[2] = expand5(raw & 0x1Fu);
                dst[3] = 255u;
                break;
            }

            case CARONTE_PICA_TEX_RGBA4: {
                uint16_t raw = (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
                dst[0] = expand4((raw >> 12) & 0xFu);
                dst[1] = expand4((raw >> 8) & 0xFu);
                dst[2] = expand4((raw >> 4) & 0xFu);
                dst[3] = expand4(raw & 0xFu);
                break;
            }

            case CARONTE_PICA_TEX_LA8:
                dst[0] = p[1];
                dst[1] = p[1];
                dst[2] = p[1];
                dst[3] = p[0];
                break;

            case CARONTE_PICA_TEX_L8:
                dst[0] = p[0];
                dst[1] = p[0];
                dst[2] = p[0];
                dst[3] = 255u;
                break;

            case CARONTE_PICA_TEX_A8:
                dst[0] = 0u;
                dst[1] = 0u;
                dst[2] = 0u;
                dst[3] = p[0];
                break;

            default:
                return 0;
            }
        }
    }
    return 1;
}
