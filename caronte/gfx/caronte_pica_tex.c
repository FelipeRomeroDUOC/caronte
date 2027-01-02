#include "caronte_pica_tex.h"

#include <stddef.h>

static const int kEtc1Modifiers[8][2] = {
    {2, 8},
    {5, 17},
    {9, 29},
    {13, 42},
    {18, 60},
    {24, 80},
    {33, 106},
    {47, 183}
};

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

static uint8_t clamp_u8(int v) {
    if (v < 0) {
        return 0u;
    }
    if (v > 255) {
        return 255u;
    }
    return (uint8_t)v;
}

static int sign_extend_3(uint32_t v) {
    return (v & 4u) ? (int)(v | ~7u) : (int)(v & 7u);
}

static uint64_t read_u64_le(const uint8_t *p) {
    uint64_t v = 0u;
    for (uint32_t i = 0u; i < 8u; ++i) {
        v |= ((uint64_t)p[i]) << (i * 8u);
    }
    return v;
}

/* Decodifica un bloque ETC1 (o ETC1A4 si has_alpha != 0) de 4x4 en orden
 * little-endian de PICA200 y lo vuelca en la región (ox, oy) de rgba_out.
 */
static void decode_etc1_block_4x4(
    const uint8_t *src_block,
    int has_alpha,
    uint8_t *rgba_out,
    uint32_t width,
    uint32_t ox,
    uint32_t oy
) {
    uint64_t alpha_bits = 0xFFFFFFFFFFFFFFFFull;
    const uint8_t *color_ptr = src_block;
    if (has_alpha) {
        alpha_bits = read_u64_le(src_block);
        color_ptr = src_block + 8u;
    }

    uint64_t block = read_u64_le(color_ptr);
    uint32_t low = (uint32_t)(block & 0xFFFFFFFFu);
    uint32_t high = (uint32_t)(block >> 32);

    uint32_t flip = high & 1u;
    uint32_t diff = (high >> 1) & 1u;
    uint32_t table2 = (high >> 2) & 7u;
    uint32_t table1 = (high >> 5) & 7u;

    uint8_t base_r[2];
    uint8_t base_g[2];
    uint8_t base_b[2];

    if (diff) {
        uint32_t r1 = (high >> 27) & 0x1Fu;
        uint32_t g1 = (high >> 19) & 0x1Fu;
        uint32_t b1 = (high >> 11) & 0x1Fu;
        uint32_t r2 = (uint32_t)((int)r1 + sign_extend_3((high >> 24) & 7u)) & 0x1Fu;
        uint32_t g2 = (uint32_t)((int)g1 + sign_extend_3((high >> 16) & 7u)) & 0x1Fu;
        uint32_t b2 = (uint32_t)((int)b1 + sign_extend_3((high >> 8) & 7u)) & 0x1Fu;
        base_r[0] = expand5(r1);
        base_g[0] = expand5(g1);
        base_b[0] = expand5(b1);
        base_r[1] = expand5(r2);
        base_g[1] = expand5(g2);
        base_b[1] = expand5(b2);
    } else {
        base_r[0] = expand4((high >> 28) & 0xFu);
        base_r[1] = expand4((high >> 24) & 0xFu);
        base_g[0] = expand4((high >> 20) & 0xFu);
        base_g[1] = expand4((high >> 16) & 0xFu);
        base_b[0] = expand4((high >> 12) & 0xFu);
        base_b[1] = expand4((high >> 8) & 0xFu);
    }

    uint32_t tables[2] = {table1, table2};

    for (uint32_t by = 0u; by < 4u; ++by) {
        for (uint32_t bx = 0u; bx < 4u; ++bx) {
            uint32_t pixel_idx = bx * 4u + by;
            uint32_t sub = flip ? (by >= 2u ? 1u : 0u) : (bx >= 2u ? 1u : 0u);
            uint32_t lsb = (low >> pixel_idx) & 1u;
            uint32_t msb = (low >> (pixel_idx + 16u)) & 1u;
            int delta = kEtc1Modifiers[tables[sub]][lsb];
            if (msb) {
                delta = -delta;
            }
            uint8_t *dst = rgba_out + ((oy + by) * width + (ox + bx)) * 4u;
            dst[0] = clamp_u8((int)base_r[sub] + delta);
            dst[1] = clamp_u8((int)base_g[sub] + delta);
            dst[2] = clamp_u8((int)base_b[sub] + delta);
            if (has_alpha) {
                uint32_t a4 = (uint32_t)((alpha_bits >> (pixel_idx * 4u)) & 0xFu);
                dst[3] = expand4(a4);
            } else {
                dst[3] = 255u;
            }
        }
    }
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
    if (fmt == CARONTE_PICA_TEX_ETC1) {
        return (width * height) / 2u;
    }
    if (fmt == CARONTE_PICA_TEX_ETC1A4) {
        return width * height;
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

    if (fmt == CARONTE_PICA_TEX_ETC1 || fmt == CARONTE_PICA_TEX_ETC1A4) {
        int has_alpha = (fmt == CARONTE_PICA_TEX_ETC1A4);
        uint32_t block_bytes = has_alpha ? 16u : 8u;
        uint32_t tiles_x = width >> 3;
        uint32_t tiles_y = height >> 3;
        const uint8_t *cursor = src;
        static const uint32_t kSubOff[4][2] = {{0u, 0u}, {4u, 0u}, {0u, 4u}, {4u, 4u}};

        for (uint32_t ty = 0u; ty < tiles_y; ++ty) {
            for (uint32_t tx = 0u; tx < tiles_x; ++tx) {
                for (uint32_t sb = 0u; sb < 4u; ++sb) {
                    decode_etc1_block_4x4(
                        cursor,
                        has_alpha,
                        rgba_out,
                        width,
                        tx * 8u + kSubOff[sb][0],
                        ty * 8u + kSubOff[sb][1]
                    );
                    cursor += block_bytes;
                }
            }
        }
        return 1;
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
