#include "caronte_pica_cmd.h"

#include <stddef.h>
#include <string.h>

static int pica_range_valid(uint32_t mem_base, uint32_t mem_size, uint32_t addr, uint32_t len) {
    if (len > mem_size) {
        return 0;
    }
    if (addr < mem_base) {
        return 0;
    }
    return (addr - mem_base) <= (mem_size - len);
}

static int pica_read_u32(
    const uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t addr,
    uint32_t *out
) {
    if (!mem || !out || !pica_range_valid(mem_base, mem_size, addr, 4u)) {
        return 0;
    }
    const uint8_t *p = mem + (addr - mem_base);
    *out = (uint32_t)p[0]
        | ((uint32_t)p[1] << 8)
        | ((uint32_t)p[2] << 16)
        | ((uint32_t)p[3] << 24);
    return 1;
}

static uint32_t pica_expand_byte_mask(uint32_t mask4) {
    uint32_t m = 0u;
    if (mask4 & 0x1u) {
        m |= 0x000000FFu;
    }
    if (mask4 & 0x2u) {
        m |= 0x0000FF00u;
    }
    if (mask4 & 0x4u) {
        m |= 0x00FF0000u;
    }
    if (mask4 & 0x8u) {
        m |= 0xFF000000u;
    }
    return m;
}

static float pica_bits_to_f32(uint32_t bits) {
    float val = 0.0f;
    memcpy(&val, &bits, sizeof(val));
    return val;
}

/* Convierte el formato flotante de 24 bits de PICA200 (1 signo, 7 exp sesgo 63,
 * 16 mantisa) a IEEE-754 de 32 bits para pasarlo directo a uniformes GLSL.
 */
float caronte_pica_float24_to_f32(uint32_t raw24) {
    uint32_t f24 = raw24 & 0xFFFFFFu;
    uint32_t sign = (f24 >> 23) & 1u;
    uint32_t exp = (f24 >> 16) & 0x7Fu;
    uint32_t mant = f24 & 0xFFFFu;

    if ((f24 & 0x7FFFFFu) == 0u) {
        return pica_bits_to_f32(sign << 31);
    }

    uint32_t f32_exp = 0u;
    uint32_t f32_mant = 0u;
    if (exp == 0x7Fu) {
        f32_exp = 0xFFu;
        f32_mant = mant << 7;
    } else if (exp == 0u) {
        f32_exp = 65u;
        while ((mant & 0x10000u) == 0u) {
            mant <<= 1;
            f32_exp -= 1u;
        }
        f32_mant = (mant & 0xFFFFu) << 7;
    } else {
        f32_exp = exp + 64u;
        f32_mant = mant << 7;
    }

    return pica_bits_to_f32((sign << 31) | (f32_exp << 23) | f32_mant);
}

static void pica_push_float_uniform_word(CarontePica *pica, uint32_t word) {
    uint8_t needed = pica->vsh_float_uniform_is32 ? 4u : 3u;
    pica->vsh_float_staging[pica->vsh_float_staging_count++] = word;
    if (pica->vsh_float_staging_count < needed) {
        return;
    }
    pica->vsh_float_staging_count = 0u;

    /* En hardware los componentes llegan en orden w, z, y, x; los guardamos en
     * orden x, y, z, w para coincidir directamente con vec4 en GLSL ES 3.00.
     */
    uint32_t idx = pica->vsh_float_uniform_index;
    if (idx < CARONTE_PICA_VSH_FLOAT_UNIFORMS_MAX) {
        if (pica->vsh_float_uniform_is32) {
            pica->vsh_float_uniforms[idx][3] = pica_bits_to_f32(pica->vsh_float_staging[0]);
            pica->vsh_float_uniforms[idx][2] = pica_bits_to_f32(pica->vsh_float_staging[1]);
            pica->vsh_float_uniforms[idx][1] = pica_bits_to_f32(pica->vsh_float_staging[2]);
            pica->vsh_float_uniforms[idx][0] = pica_bits_to_f32(pica->vsh_float_staging[3]);
        } else {
            uint32_t w0 = pica->vsh_float_staging[0];
            uint32_t w1 = pica->vsh_float_staging[1];
            uint32_t w2 = pica->vsh_float_staging[2];
            uint32_t raw_w = (w0 >> 8) & 0xFFFFFFu;
            uint32_t raw_z = ((w0 & 0xFFu) << 16) | ((w1 >> 16) & 0xFFFFu);
            uint32_t raw_y = ((w1 & 0xFFFFu) << 8) | ((w2 >> 24) & 0xFFu);
            uint32_t raw_x = w2 & 0xFFFFFFu;
            pica->vsh_float_uniforms[idx][3] = caronte_pica_float24_to_f32(raw_w);
            pica->vsh_float_uniforms[idx][2] = caronte_pica_float24_to_f32(raw_z);
            pica->vsh_float_uniforms[idx][1] = caronte_pica_float24_to_f32(raw_y);
            pica->vsh_float_uniforms[idx][0] = caronte_pica_float24_to_f32(raw_x);
        }
    }
    pica->vsh_float_uniform_index = (idx + 1u) & 0x7Fu;
}

typedef enum {
    PICA_WRITE_CONTINUE = 0,
    PICA_WRITE_FINALIZE = 1,
    PICA_WRITE_JUMP0 = 2,
    PICA_WRITE_JUMP1 = 3
} PicaWriteAction;

static PicaWriteAction pica_write_reg(CarontePica *pica, uint32_t reg_id, uint32_t value, uint32_t byte_mask) {
    if (reg_id >= CARONTE_PICA_NUM_REGS) {
        return PICA_WRITE_CONTINUE;
    }

    uint32_t write_mask = pica_expand_byte_mask(byte_mask);
    uint32_t new_val = (pica->regs[reg_id] & ~write_mask) | (value & write_mask);
    pica->regs[reg_id] = new_val;

    if (reg_id == CARONTE_PICA_REG_FINALIZE) {
        return PICA_WRITE_FINALIZE;
    }
    if (reg_id == CARONTE_PICA_REG_CMDBUF_JUMP0) {
        return PICA_WRITE_JUMP0;
    }
    if (reg_id == CARONTE_PICA_REG_CMDBUF_JUMP1) {
        return PICA_WRITE_JUMP1;
    }

    if (reg_id == CARONTE_PICA_REG_DRAWARRAYS) {
        pica->draws_submitted += 1u;
        if (pica->callbacks.on_draw_arrays) {
            pica->callbacks.on_draw_arrays(
                pica->callbacks.user_data,
                pica,
                pica->regs[CARONTE_PICA_REG_NUMVERTICES],
                pica->regs[CARONTE_PICA_REG_VERTEX_OFFSET]
            );
        }
        return PICA_WRITE_CONTINUE;
    }

    if (reg_id == CARONTE_PICA_REG_DRAWELEMENTS) {
        pica->draws_submitted += 1u;
        if (pica->callbacks.on_draw_elements) {
            pica->callbacks.on_draw_elements(
                pica->callbacks.user_data,
                pica,
                pica->regs[CARONTE_PICA_REG_NUMVERTICES],
                pica->regs[CARONTE_PICA_REG_INDEXBUFFER_CONFIG]
            );
        }
        return PICA_WRITE_CONTINUE;
    }

    if (reg_id == CARONTE_PICA_REG_VSH_FLOATUNIFORM_INDEX) {
        pica->vsh_float_uniform_index = new_val & 0x7Fu;
        pica->vsh_float_uniform_is32 = (uint8_t)((new_val >> 31) & 1u);
        pica->vsh_float_staging_count = 0u;
        return PICA_WRITE_CONTINUE;
    }
    if (reg_id >= CARONTE_PICA_REG_VSH_FLOATUNIFORM_DATA0
        && reg_id <= CARONTE_PICA_REG_VSH_FLOATUNIFORM_DATA7) {
        pica_push_float_uniform_word(pica, new_val);
        return PICA_WRITE_CONTINUE;
    }

    if (reg_id == CARONTE_PICA_REG_VSH_CODETRANSFER_INDEX) {
        pica->vsh_code_index = new_val & (CARONTE_PICA_VSH_CODE_MAX - 1u);
        return PICA_WRITE_CONTINUE;
    }
    if (reg_id >= CARONTE_PICA_REG_VSH_CODETRANSFER_DATA0
        && reg_id <= CARONTE_PICA_REG_VSH_CODETRANSFER_DATA7) {
        pica->vsh_code[pica->vsh_code_index] = new_val;
        pica->vsh_code_index = (pica->vsh_code_index + 1u) & (CARONTE_PICA_VSH_CODE_MAX - 1u);
        return PICA_WRITE_CONTINUE;
    }

    if (reg_id == CARONTE_PICA_REG_VSH_OPDESCS_INDEX) {
        pica->vsh_opdescs_index = new_val & (CARONTE_PICA_VSH_OPDESCS_MAX - 1u);
        return PICA_WRITE_CONTINUE;
    }
    if (reg_id >= CARONTE_PICA_REG_VSH_OPDESCS_DATA0
        && reg_id <= CARONTE_PICA_REG_VSH_OPDESCS_DATA7) {
        pica->vsh_opdescs[pica->vsh_opdescs_index] = new_val;
        pica->vsh_opdescs_index =
            (pica->vsh_opdescs_index + 1u) & (CARONTE_PICA_VSH_OPDESCS_MAX - 1u);
        return PICA_WRITE_CONTINUE;
    }

    return PICA_WRITE_CONTINUE;
}

static uint32_t pica_exec_memory_fill_one(
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t start,
    uint32_t value,
    uint32_t end,
    uint32_t ctrl,
    CaronteGsp *gsp,
    CaronteGspInterrupt irq
) {
    if (start == 0u || end <= start) {
        return CARONTE_RES_OK;
    }
    uint32_t length = end - start;
    if (!mem || !pica_range_valid(mem_base, mem_size, start, length)) {
        return CARONTE_RES_INVALID_ADDRESS;
    }

    uint32_t width_mode = (ctrl >> 8) & 0x3u;
    uint32_t stride = 2u;
    if (width_mode == 1u) {
        stride = 3u;
    } else if (width_mode == 2u) {
        stride = 4u;
    }

    uint8_t pattern[4];
    pattern[0] = (uint8_t)(value & 0xFFu);
    pattern[1] = (uint8_t)((value >> 8) & 0xFFu);
    pattern[2] = (uint8_t)((value >> 16) & 0xFFu);
    pattern[3] = (uint8_t)((value >> 24) & 0xFFu);

    uint8_t *dst = mem + (start - mem_base);
    uint32_t pos = 0u;
    while (pos < length) {
        uint32_t chunk = stride;
        if (length - pos < chunk) {
            chunk = length - pos;
        }
        memcpy(dst + pos, pattern, chunk);
        pos += chunk;
    }

    if (gsp) {
        return caronte_gsp_signal_interrupt(gsp, mem, mem_base, mem_size, irq);
    }
    return CARONTE_RES_OK;
}

int caronte_pica_init(
    CarontePica *pica,
    CaronteGsp *gsp,
    const CarontePicaCallbacks *callbacks
) {
    if (!pica) {
        return 0;
    }
    memset(pica, 0, sizeof(*pica));
    pica->gsp = gsp;
    if (callbacks) {
        pica->callbacks = *callbacks;
    }
    return 1;
}

static uint32_t pica_process_loop(
    CarontePica *pica,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t cmd_addr,
    uint32_t cmd_size
) {
    uint32_t cur_addr = cmd_addr;
    uint32_t cur_size = cmd_size & ~7u;
    uint32_t jump_count = 0u;

    for (;;) {
        if (cur_size == 0u) {
            return CARONTE_RES_OK;
        }
        if (!pica_range_valid(mem_base, mem_size, cur_addr, cur_size)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }

        uint32_t offset = 0u;
        int jumped = 0;

        while (offset + 8u <= cur_size) {
            uint32_t first_param = 0u;
            uint32_t header = 0u;
            if (!pica_read_u32(mem, mem_base, mem_size, cur_addr + offset, &first_param)
                || !pica_read_u32(mem, mem_base, mem_size, cur_addr + offset + 4u, &header)) {
                return CARONTE_RES_INVALID_ADDRESS;
            }

            uint32_t reg_id = header & 0xFFFFu;
            uint32_t byte_mask = (header >> 16) & 0xFu;
            uint32_t extra_params = (header >> 20) & 0xFFu;
            uint32_t consecutive = (header >> 31) & 1u;

            uint32_t packet_words = 2u + extra_params + (extra_params & 1u);
            uint32_t packet_bytes = packet_words * 4u;
            if (packet_bytes > cur_size - offset) {
                return CARONTE_RES_INVALID_ADDRESS;
            }

            pica->commands_processed += 1u;

            PicaWriteAction action = PICA_WRITE_CONTINUE;
            for (uint32_t i = 0u; i <= extra_params; ++i) {
                uint32_t val = first_param;
                if (i > 0u) {
                    uint32_t param_addr = cur_addr + offset + 8u + (i - 1u) * 4u;
                    if (!pica_read_u32(mem, mem_base, mem_size, param_addr, &val)) {
                        return CARONTE_RES_INVALID_ADDRESS;
                    }
                }
                uint32_t target_reg = consecutive ? (reg_id + i) : reg_id;
                action = pica_write_reg(pica, target_reg, val, byte_mask);
                if (action != PICA_WRITE_CONTINUE) {
                    break;
                }
            }

            offset += packet_bytes;

            if (action == PICA_WRITE_FINALIZE) {
                if (pica->callbacks.on_finalize) {
                    pica->callbacks.on_finalize(pica->callbacks.user_data, pica);
                }
                if (pica->gsp) {
                    return caronte_gsp_signal_interrupt(
                        pica->gsp, mem, mem_base, mem_size, CARONTE_GSP_IRQ_P3D
                    );
                }
                return CARONTE_RES_OK;
            }

            if (action == PICA_WRITE_JUMP0 || action == PICA_WRITE_JUMP1) {
                if (jump_count >= CARONTE_PICA_MAX_JUMPS) {
                    return CARONTE_PICA_RES_JUMP_LIMIT;
                }
                jump_count += 1u;
                uint32_t addr_reg = (action == PICA_WRITE_JUMP0)
                    ? CARONTE_PICA_REG_CMDBUF_ADDR0
                    : CARONTE_PICA_REG_CMDBUF_ADDR1;
                uint32_t size_reg = (action == PICA_WRITE_JUMP0)
                    ? CARONTE_PICA_REG_CMDBUF_SIZE0
                    : CARONTE_PICA_REG_CMDBUF_SIZE1;
                cur_addr = (pica->regs[addr_reg] & 0x1FFFFFFFu) << 3;
                cur_size = (pica->regs[size_reg] & 0x1FFFFFu) << 3;
                jumped = 1;
                break;
            }
        }

        if (!jumped) {
            return CARONTE_RES_OK;
        }
    }
}

uint32_t caronte_pica_process_command_list(
    CarontePica *pica,
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size,
    uint32_t cmd_addr,
    uint32_t cmd_size
) {
    if (!pica || !mem) {
        return CARONTE_RES_INVALID_ADDRESS;
    }

    const uint8_t *prev_mem = pica->cur_mem;
    uint32_t prev_base = pica->cur_mem_base;
    uint32_t prev_size = pica->cur_mem_size;
    pica->cur_mem = mem;
    pica->cur_mem_base = mem_base;
    pica->cur_mem_size = mem_size;

    uint32_t res = pica_process_loop(pica, mem, mem_base, mem_size, cmd_addr, cmd_size);

    pica->cur_mem = prev_mem;
    pica->cur_mem_base = prev_base;
    pica->cur_mem_size = prev_size;
    return res;
}

uint32_t caronte_pica_on_gx_command(
    void *user_data,
    uint8_t cmd_id,
    const uint32_t words[8],
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
) {
    CarontePica *pica = (CarontePica *)user_data;
    if (!pica || !words) {
        return CARONTE_RES_INVALID_ADDRESS;
    }

    switch (cmd_id) {
    case CARONTE_GX_CMD_PROCESS_COMMAND_LIST:
        return caronte_pica_process_command_list(
            pica, mem, mem_base, mem_size, words[1], words[2]
        );

    case CARONTE_GX_CMD_MEMORY_FILL: {
        uint32_t res = pica_exec_memory_fill_one(
            mem,
            mem_base,
            mem_size,
            words[1],
            words[2],
            words[3],
            words[7] & 0xFFFFu,
            pica->gsp,
            CARONTE_GSP_IRQ_PSC0
        );
        if (res != CARONTE_RES_OK) {
            return res;
        }
        return pica_exec_memory_fill_one(
            mem,
            mem_base,
            mem_size,
            words[4],
            words[5],
            words[6],
            (words[7] >> 16) & 0xFFFFu,
            pica->gsp,
            CARONTE_GSP_IRQ_PSC1
        );
    }

    case CARONTE_GX_CMD_DISPLAY_TRANSFER:
        if (pica->callbacks.on_display_transfer) {
            uint32_t res = pica->callbacks.on_display_transfer(
                pica->callbacks.user_data, words, mem, mem_base, mem_size
            );
            if (res == CARONTE_RES_OK && pica->gsp) {
                return caronte_gsp_signal_interrupt(
                    pica->gsp, mem, mem_base, mem_size, CARONTE_GSP_IRQ_PPF
                );
            }
            return res;
        }
        return CARONTE_RES_NOT_IMPLEMENTED;

    case CARONTE_GX_CMD_TEXTURE_COPY:
        if (pica->callbacks.on_texture_copy) {
            uint32_t res = pica->callbacks.on_texture_copy(
                pica->callbacks.user_data, words, mem, mem_base, mem_size
            );
            if (res == CARONTE_RES_OK && pica->gsp) {
                return caronte_gsp_signal_interrupt(
                    pica->gsp, mem, mem_base, mem_size, CARONTE_GSP_IRQ_PPF
                );
            }
            return res;
        }
        return CARONTE_RES_NOT_IMPLEMENTED;

    case CARONTE_GX_CMD_FLUSH_CACHE_REGIONS:
        return CARONTE_RES_OK;

    default:
        return CARONTE_RES_NOT_IMPLEMENTED;
    }
}
