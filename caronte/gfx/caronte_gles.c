#include "caronte_gles.h"

#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const uint32_t kTevStageBases[CARONTE_GLES_TEV_STAGES] = {
    CARONTE_PICA_REG_TEXENV0_SOURCE,
    CARONTE_PICA_REG_TEXENV1_SOURCE,
    CARONTE_PICA_REG_TEXENV2_SOURCE,
    CARONTE_PICA_REG_TEXENV3_SOURCE,
    CARONTE_PICA_REG_TEXENV4_SOURCE,
    CARONTE_PICA_REG_TEXENV5_SOURCE
};

/* Cuerpo del ubershader TEV de 6 etapas en GLSL ES 3.00.
 *
 * Decisión de proyecto: dirigir las 6 etapas TEV por uniformes evita compilar
 * shaders nuevos en mitad de un frame (cero shader stutter en Android), y
 * generar las declaraciones 'in vec4 out_*' según lo que exporta cada vertex
 * shader garantiza compatibilidad estricta con drivers móviles Adreno/Mali.
 */
static const char *kTevFragmentBody =
    "uniform sampler2D u_tex0;\n"
    "uniform sampler2D u_tex1;\n"
    "uniform sampler2D u_tex2;\n"
    "uniform int u_tev_enabled;\n"
    "uniform uint u_tev_source[6];\n"
    "uniform uint u_tev_operand[6];\n"
    "uniform uint u_tev_combiner[6];\n"
    "uniform vec4 u_tev_color[6];\n"
    "uniform vec2 u_tev_scale[6];\n"
    "uniform vec4 u_tev_buf_color;\n"
    "uniform uint u_tev_update_buf;\n"
    "out vec4 frag_color;\n"
    "\n"
    "vec4 tev_pick_src(uint id, vec4 prim, vec4 t0, vec4 t1, vec4 t2, vec4 pbuf, vec4 cst, vec4 prev) {\n"
    "    if (id == 0u) return prim;\n"
    "    if (id == 3u) return t0;\n"
    "    if (id == 4u) return t1;\n"
    "    if (id == 5u) return t2;\n"
    "    if (id == 13u) return pbuf;\n"
    "    if (id == 14u) return cst;\n"
    "    if (id == 15u) return prev;\n"
    "    return vec4(0.0);\n"
    "}\n"
    "\n"
    "vec3 tev_rgb_op(vec4 s, uint op) {\n"
    "    if (op == 0u) return s.rgb;\n"
    "    if (op == 1u) return vec3(1.0) - s.rgb;\n"
    "    if (op == 2u) return s.aaa;\n"
    "    if (op == 3u) return vec3(1.0) - s.aaa;\n"
    "    if (op == 4u) return s.rrr;\n"
    "    if (op == 5u) return vec3(1.0) - s.rrr;\n"
    "    if (op == 6u) return s.ggg;\n"
    "    if (op == 7u) return vec3(1.0) - s.ggg;\n"
    "    if (op == 8u) return s.bbb;\n"
    "    if (op == 9u) return vec3(1.0) - s.bbb;\n"
    "    return s.rgb;\n"
    "}\n"
    "\n"
    "float tev_alpha_op(vec4 s, uint op) {\n"
    "    if (op == 0u) return s.a;\n"
    "    if (op == 1u) return 1.0 - s.a;\n"
    "    if (op == 2u) return s.r;\n"
    "    if (op == 3u) return 1.0 - s.r;\n"
    "    if (op == 4u) return s.g;\n"
    "    if (op == 5u) return 1.0 - s.g;\n"
    "    if (op == 6u) return s.b;\n"
    "    if (op == 7u) return 1.0 - s.b;\n"
    "    return s.a;\n"
    "}\n"
    "\n"
    "vec3 tev_combine_rgb(uint mode, vec3 a, vec3 b, vec3 c) {\n"
    "    if (mode == 0u) return a;\n"
    "    if (mode == 1u) return a * b;\n"
    "    if (mode == 2u) return a + b;\n"
    "    if (mode == 3u) return a + b - vec3(0.5);\n"
    "    if (mode == 4u) return mix(b, a, c);\n"
    "    if (mode == 5u) return a - b;\n"
    "    if (mode == 6u || mode == 7u) return vec3(4.0 * dot(a - vec3(0.5), b - vec3(0.5)));\n"
    "    if (mode == 8u) return a * b + c;\n"
    "    if (mode == 9u) return (a + b) * c;\n"
    "    return a;\n"
    "}\n"
    "\n"
    "float tev_combine_alpha(uint mode, float a, float b, float c) {\n"
    "    if (mode == 0u) return a;\n"
    "    if (mode == 1u) return a * b;\n"
    "    if (mode == 2u) return a + b;\n"
    "    if (mode == 3u) return a + b - 0.5;\n"
    "    if (mode == 4u) return mix(b, a, c);\n"
    "    if (mode == 5u) return a - b;\n"
    "    if (mode == 8u) return a * b + c;\n"
    "    if (mode == 9u) return (a + b) * c;\n"
    "    return a;\n"
    "}\n"
    "\n"
    "void main() {\n"
    "    vec4 prim = caronte_primary_color();\n"
    "    if (u_tev_enabled == 0) {\n"
    "        frag_color = prim;\n"
    "        return;\n"
    "    }\n"
    "    vec2 uv0 = caronte_uv0();\n"
    "    vec2 uv1 = caronte_uv1();\n"
    "    vec2 uv2 = caronte_uv2();\n"
    "    vec4 t0 = texture(u_tex0, vec2(uv0.x, 1.0 - uv0.y));\n"
    "    vec4 t1 = texture(u_tex1, vec2(uv1.x, 1.0 - uv1.y));\n"
    "    vec4 t2 = texture(u_tex2, vec2(uv2.x, 1.0 - uv2.y));\n"
    "    vec4 prev = prim;\n"
    "    vec4 prev_buf = u_tev_buf_color;\n"
    "    for (int s = 0; s < 6; ++s) {\n"
    "        uint src = u_tev_source[s];\n"
    "        uint op = u_tev_operand[s];\n"
    "        uint cmb = u_tev_combiner[s];\n"
    "        vec4 cst = u_tev_color[s];\n"
    "        vec4 rs0 = tev_pick_src(src & 0xFu, prim, t0, t1, t2, prev_buf, cst, prev);\n"
    "        vec4 rs1 = tev_pick_src((src >> 4u) & 0xFu, prim, t0, t1, t2, prev_buf, cst, prev);\n"
    "        vec4 rs2 = tev_pick_src((src >> 8u) & 0xFu, prim, t0, t1, t2, prev_buf, cst, prev);\n"
    "        vec4 as0 = tev_pick_src((src >> 16u) & 0xFu, prim, t0, t1, t2, prev_buf, cst, prev);\n"
    "        vec4 as1 = tev_pick_src((src >> 20u) & 0xFu, prim, t0, t1, t2, prev_buf, cst, prev);\n"
    "        vec4 as2 = tev_pick_src((src >> 24u) & 0xFu, prim, t0, t1, t2, prev_buf, cst, prev);\n"
    "        vec3 ra = tev_rgb_op(rs0, op & 0xFu);\n"
    "        vec3 rb = tev_rgb_op(rs1, (op >> 4u) & 0xFu);\n"
    "        vec3 rc = tev_rgb_op(rs2, (op >> 8u) & 0xFu);\n"
    "        float aa = tev_alpha_op(as0, (op >> 12u) & 0x7u);\n"
    "        float ab = tev_alpha_op(as1, (op >> 16u) & 0x7u);\n"
    "        float ac = tev_alpha_op(as2, (op >> 20u) & 0x7u);\n"
    "        uint rgb_mode = cmb & 0xFu;\n"
    "        uint alpha_mode = (cmb >> 16u) & 0xFu;\n"
    "        vec3 out_rgb = clamp(tev_combine_rgb(rgb_mode, ra, rb, rc) * u_tev_scale[s].x, 0.0, 1.0);\n"
    "        float out_a = (rgb_mode == 7u)\n"
    "            ? out_rgb.r\n"
    "            : clamp(tev_combine_alpha(alpha_mode, aa, ab, ac) * u_tev_scale[s].y, 0.0, 1.0);\n"
    "        vec4 next_prev = vec4(out_rgb, out_a);\n"
    "        if (s < 4) {\n"
    "            if ((u_tev_update_buf & (1u << (8u + uint(s)))) != 0u) prev_buf.rgb = next_prev.rgb;\n"
    "            if ((u_tev_update_buf & (1u << (12u + uint(s)))) != 0u) prev_buf.a = next_prev.a;\n"
    "        }\n"
    "        prev = next_prev;\n"
    "    }\n"
    "    frag_color = prev;\n"
    "}\n";

static void gles_set_error(CaronteGles *gles, const char *msg) {
    if (!gles || !msg) {
        return;
    }
    snprintf(gles->last_error, sizeof(gles->last_error), "%s", msg);
}

static int gles_range_valid(uint32_t mem_base, uint32_t mem_size, uint32_t addr, uint32_t len) {
    if (len > mem_size || addr < mem_base) {
        return 0;
    }
    return (addr - mem_base) <= (mem_size - len);
}

static int gles_vs_declares_output(const char *vert_src, const char *sym) {
    return vert_src && sym && strstr(vert_src, sym) != NULL;
}

static char *gles_build_default_fragment(const char *vert_src) {
    int has_color = gles_vs_declares_output(vert_src, "out_color");
    int has_uv0 = gles_vs_declares_output(vert_src, "out_texcoord0");
    int has_uv1 = gles_vs_declares_output(vert_src, "out_texcoord1");
    int has_uv2 = gles_vs_declares_output(vert_src, "out_texcoord2");

    size_t body_len = strlen(kTevFragmentBody);
    size_t cap = body_len + 1024u;
    char *buf = (char *)malloc(cap);
    if (!buf) {
        return NULL;
    }
    int n = snprintf(
        buf,
        cap,
        "#version 300 es\n"
        "precision highp float;\n"
        "precision highp int;\n"
        "%s%s%s%s"
        "vec4 caronte_primary_color() { return %s; }\n"
        "vec2 caronte_uv0() { return %s; }\n"
        "vec2 caronte_uv1() { return %s; }\n"
        "vec2 caronte_uv2() { return %s; }\n"
        "%s",
        has_color ? "in vec4 out_color;\n" : "",
        has_uv0 ? "in vec4 out_texcoord0;\n" : "",
        has_uv1 ? "in vec4 out_texcoord1;\n" : "",
        has_uv2 ? "in vec4 out_texcoord2;\n" : "",
        has_color ? "out_color" : "vec4(1.0)",
        has_uv0 ? "out_texcoord0.xy" : "vec2(0.0)",
        has_uv1 ? "out_texcoord1.xy" : "vec2(0.0)",
        has_uv2 ? "out_texcoord2.xy" : "vec2(0.0)",
        kTevFragmentBody
    );
    if (n < 0 || (size_t)n >= cap) {
        free(buf);
        return NULL;
    }
    return buf;
}

static GLuint gles_compile_shader(CaronteGles *gles, GLenum type, const char *src) {
    GLuint shader = glCreateShader(type);
    if (shader == 0u) {
        gles_set_error(gles, "glCreateShader devolvió 0");
        return 0u;
    }
    glShaderSource(shader, 1, &src, NULL);
    glCompileShader(shader);
    GLint ok = GL_FALSE;
    glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (ok != GL_TRUE) {
        GLsizei log_len = 0;
        glGetShaderInfoLog(shader, (GLsizei)(sizeof(gles->last_error) - 1u), &log_len, gles->last_error);
        gles->last_error[sizeof(gles->last_error) - 1u] = '\0';
        if (log_len <= 0) {
            gles_set_error(gles, "Error al compilar shader GLSL ES 3.00");
        }
        glDeleteShader(shader);
        return 0u;
    }
    return shader;
}

uint64_t caronte_gles_hash_words(const uint32_t *words, uint32_t count) {
    uint64_t h = 14695981039346656037ull;
    if (!words) {
        return h;
    }
    for (uint32_t i = 0u; i < count; ++i) {
        uint32_t w = words[i];
        for (uint32_t b = 0u; b < 4u; ++b) {
            h ^= (uint64_t)((w >> (b * 8u)) & 0xFFu);
            h *= 1099511628211ull;
        }
    }
    return h;
}

int caronte_gles_init(CaronteGles *gles, uint32_t width, uint32_t height) {
    if (!gles) {
        return 0;
    }
    memset(gles, 0, sizeof(*gles));
    gles->width = width ? width : CARONTE_GLES_DEFAULT_WIDTH;
    gles->height = height ? height : CARONTE_GLES_DEFAULT_HEIGHT;
    gles->active_program = -1;

    glGenFramebuffers(1, &gles->fbo);
    glGenTextures(1, &gles->color_tex);
    glGenTextures((GLsizei)CARONTE_GLES_MAX_TEX_UNITS, gles->tex_units);
    glGenTextures(1, &gles->fallback_tex);
    glGenRenderbuffers(1, &gles->depth_rbo);
    glGenVertexArrays(1, &gles->vao);
    glGenBuffers((GLsizei)CARONTE_GLES_MAX_ATTR_BUFS, gles->vbos);
    glGenBuffers(1, &gles->ebo);

    static const uint8_t kWhitePixel[4] = {255u, 255u, 255u, 255u};
    glBindTexture(GL_TEXTURE_2D, gles->fallback_tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 1, 1, 0, GL_RGBA, GL_UNSIGNED_BYTE, kWhitePixel);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);

    glBindTexture(GL_TEXTURE_2D, gles->color_tex);
    glTexImage2D(
        GL_TEXTURE_2D,
        0,
        GL_RGBA8,
        (GLsizei)gles->width,
        (GLsizei)gles->height,
        0,
        GL_RGBA,
        GL_UNSIGNED_BYTE,
        NULL
    );
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);

    glBindRenderbuffer(GL_RENDERBUFFER, gles->depth_rbo);
    glRenderbufferStorage(
        GL_RENDERBUFFER,
        GL_DEPTH_COMPONENT24,
        (GLsizei)gles->width,
        (GLsizei)gles->height
    );

    glBindFramebuffer(GL_FRAMEBUFFER, gles->fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, gles->color_tex, 0);
    glFramebufferRenderbuffer(
        GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, gles->depth_rbo
    );

    GLenum status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    if (status != GL_FRAMEBUFFER_COMPLETE) {
        snprintf(gles->last_error, sizeof(gles->last_error), "FBO incompleto: 0x%X", (unsigned)status);
        caronte_gles_destroy(gles);
        return 0;
    }

    glViewport(0, 0, (GLsizei)gles->width, (GLsizei)gles->height);
    glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT);
    return 1;
}

void caronte_gles_destroy(CaronteGles *gles) {
    if (!gles) {
        return;
    }
    for (uint32_t i = 0u; i < CARONTE_GLES_MAX_PROGRAMS; ++i) {
        if (gles->programs[i].used && gles->programs[i].program != 0u) {
            glDeleteProgram(gles->programs[i].program);
            gles->programs[i].program = 0u;
            gles->programs[i].used = 0u;
        }
    }
    if (gles->ebo) {
        glDeleteBuffers(1, &gles->ebo);
        gles->ebo = 0u;
    }
    glDeleteBuffers((GLsizei)CARONTE_GLES_MAX_ATTR_BUFS, gles->vbos);
    memset(gles->vbos, 0, sizeof(gles->vbos));
    if (gles->vao) {
        glDeleteVertexArrays(1, &gles->vao);
        gles->vao = 0u;
    }
    if (gles->depth_rbo) {
        glDeleteRenderbuffers(1, &gles->depth_rbo);
        gles->depth_rbo = 0u;
    }
    if (gles->fallback_tex) {
        glDeleteTextures(1, &gles->fallback_tex);
        gles->fallback_tex = 0u;
    }
    glDeleteTextures((GLsizei)CARONTE_GLES_MAX_TEX_UNITS, gles->tex_units);
    memset(gles->tex_units, 0, sizeof(gles->tex_units));
    if (gles->color_tex) {
        glDeleteTextures(1, &gles->color_tex);
        gles->color_tex = 0u;
    }
    if (gles->fbo) {
        glDeleteFramebuffers(1, &gles->fbo);
        gles->fbo = 0u;
    }
    free(gles->tex_decode_buf);
    gles->tex_decode_buf = NULL;
    gles->tex_decode_cap = 0u;
    gles->active_program = -1;
}

int caronte_gles_register_program(
    CaronteGles *gles,
    uint64_t code_hash,
    uint32_t entrypoint,
    const char *vert_src,
    const char *frag_src,
    uint32_t *out_program_id
) {
    if (!gles || !vert_src) {
        return 0;
    }
    int32_t slot = -1;
    for (uint32_t i = 0u; i < CARONTE_GLES_MAX_PROGRAMS; ++i) {
        if (!gles->programs[i].used) {
            slot = (int32_t)i;
            break;
        }
    }
    if (slot < 0) {
        gles_set_error(gles, "Sin ranuras libres para programas GLES");
        return 0;
    }

    GLuint vs = gles_compile_shader(gles, GL_VERTEX_SHADER, vert_src);
    if (vs == 0u) {
        return 0;
    }

    char *generated_fs = NULL;
    const char *effective_fs = frag_src;
    if (!effective_fs) {
        generated_fs = gles_build_default_fragment(vert_src);
        if (!generated_fs) {
            glDeleteShader(vs);
            gles_set_error(gles, "Sin memoria al construir fragment shader TEV");
            return 0;
        }
        effective_fs = generated_fs;
    }

    GLuint fs = gles_compile_shader(gles, GL_FRAGMENT_SHADER, effective_fs);
    free(generated_fs);
    if (fs == 0u) {
        glDeleteShader(vs);
        return 0;
    }

    GLuint prog = glCreateProgram();
    if (prog == 0u) {
        glDeleteShader(vs);
        glDeleteShader(fs);
        gles_set_error(gles, "glCreateProgram devolvió 0");
        return 0;
    }
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);

    /* Vinculamos v0..v15 a ubicaciones fijas 0..15 para coincidir directo con
     * los atributos declarados por pica_glsl.py sin tocar los shaders emitidos.
     */
    for (uint32_t reg = 0u; reg < 16u; ++reg) {
        char name[8];
        snprintf(name, sizeof(name), "v%u", (unsigned)reg);
        glBindAttribLocation(prog, reg, name);
    }

    glLinkProgram(prog);
    glDeleteShader(vs);
    glDeleteShader(fs);

    GLint linked = GL_FALSE;
    glGetProgramiv(prog, GL_LINK_STATUS, &linked);
    if (linked != GL_TRUE) {
        GLsizei log_len = 0;
        glGetProgramInfoLog(prog, (GLsizei)(sizeof(gles->last_error) - 1u), &log_len, gles->last_error);
        gles->last_error[sizeof(gles->last_error) - 1u] = '\0';
        if (log_len <= 0) {
            gles_set_error(gles, "Error al enlazar programa GLSL ES 3.00");
        }
        glDeleteProgram(prog);
        return 0;
    }

    CaronteGlesProgram *entry = &gles->programs[slot];
    entry->code_hash = code_hash;
    entry->entrypoint = entrypoint;
    entry->program = prog;
    entry->loc_c = glGetUniformLocation(prog, "c");
    entry->loc_tex[0] = glGetUniformLocation(prog, "u_tex0");
    entry->loc_tex[1] = glGetUniformLocation(prog, "u_tex1");
    entry->loc_tex[2] = glGetUniformLocation(prog, "u_tex2");
    entry->loc_tev_enabled = glGetUniformLocation(prog, "u_tev_enabled");
    entry->loc_tev_source = glGetUniformLocation(prog, "u_tev_source");
    entry->loc_tev_operand = glGetUniformLocation(prog, "u_tev_operand");
    entry->loc_tev_combiner = glGetUniformLocation(prog, "u_tev_combiner");
    entry->loc_tev_color = glGetUniformLocation(prog, "u_tev_color");
    entry->loc_tev_scale = glGetUniformLocation(prog, "u_tev_scale");
    entry->loc_tev_buf_color = glGetUniformLocation(prog, "u_tev_buf_color");
    entry->loc_tev_update_buf = glGetUniformLocation(prog, "u_tev_update_buf");
    entry->used = 1u;
    gles->active_program = slot;
    if (out_program_id) {
        *out_program_id = (uint32_t)slot;
    }
    return 1;
}

int caronte_gles_select_program(CaronteGles *gles, uint32_t program_id) {
    if (!gles || program_id >= CARONTE_GLES_MAX_PROGRAMS || !gles->programs[program_id].used) {
        return 0;
    }
    gles->active_program = (int32_t)program_id;
    return 1;
}

void caronte_gles_clear(CaronteGles *gles, float r, float g, float b, float a) {
    if (!gles || gles->fbo == 0u) {
        return;
    }
    glBindFramebuffer(GL_FRAMEBUFFER, gles->fbo);
    glClearColor(r, g, b, a);
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT);
}

int caronte_gles_read_pixels(CaronteGles *gles, uint8_t *rgba_out, uint32_t out_size) {
    if (!gles || !rgba_out || gles->fbo == 0u) {
        return 0;
    }
    uint64_t needed = (uint64_t)gles->width * (uint64_t)gles->height * 4ull;
    if ((uint64_t)out_size < needed) {
        gles_set_error(gles, "Buffer destino insuficiente para read_pixels");
        return 0;
    }
    glBindFramebuffer(GL_FRAMEBUFFER, gles->fbo);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(
        0,
        0,
        (GLsizei)gles->width,
        (GLsizei)gles->height,
        GL_RGBA,
        GL_UNSIGNED_BYTE,
        rgba_out
    );
    return 1;
}

static const CaronteGlesProgram *gles_pick_program(const CaronteGles *gles, const CarontePica *pica) {
    if (pica->vsh_code_index > 0u) {
        uint64_t h = caronte_gles_hash_words(pica->vsh_code, pica->vsh_code_index);
        uint32_t entry = pica->regs[CARONTE_PICA_REG_VSH_ENTRYPOINT] & 0xFFFFu;
        for (uint32_t i = 0u; i < CARONTE_GLES_MAX_PROGRAMS; ++i) {
            if (gles->programs[i].used
                && gles->programs[i].code_hash != 0u
                && gles->programs[i].code_hash == h
                && gles->programs[i].entrypoint == entry) {
                return &gles->programs[i];
            }
        }
    }
    if (gles->active_program >= 0
        && (uint32_t)gles->active_program < CARONTE_GLES_MAX_PROGRAMS
        && gles->programs[gles->active_program].used) {
        return &gles->programs[gles->active_program];
    }
    return NULL;
}

static GLenum gles_primitive_mode(uint32_t prim_reg) {
    switch ((prim_reg >> 8) & 0x3u) {
    case 1u:
        return GL_TRIANGLE_STRIP;
    case 2u:
        return GL_TRIANGLE_FAN;
    case 0u:
    default:
        return GL_TRIANGLES;
    }
}

static int gles_attr_type_info(uint32_t type_code, GLenum *gl_type, uint32_t *elem_bytes) {
    switch (type_code & 0x3u) {
    case 0u:
        *gl_type = GL_BYTE;
        *elem_bytes = 1u;
        return 1;
    case 1u:
        *gl_type = GL_UNSIGNED_BYTE;
        *elem_bytes = 1u;
        return 1;
    case 2u:
        *gl_type = GL_SHORT;
        *elem_bytes = 2u;
        return 1;
    case 3u:
        *gl_type = GL_FLOAT;
        *elem_bytes = 4u;
        return 1;
    default:
        return 0;
    }
}

static GLint gles_wrap_mode(uint32_t mode) {
    switch (mode & 0x7u) {
    case 2u:
        return GL_REPEAT;
    case 3u:
        return GL_MIRRORED_REPEAT;
    case 0u:
    case 1u:
    default:
        return GL_CLAMP_TO_EDGE;
    }
}

static void gles_bind_textures(
    CaronteGles *gles,
    const CarontePica *pica,
    const CaronteGlesProgram *prog
) {
    static const uint32_t kDimRegs[3] = {
        CARONTE_PICA_REG_TEXUNIT0_DIM,
        CARONTE_PICA_REG_TEXUNIT1_DIM,
        CARONTE_PICA_REG_TEXUNIT2_DIM
    };
    static const uint32_t kParamRegs[3] = {
        CARONTE_PICA_REG_TEXUNIT0_PARAM,
        CARONTE_PICA_REG_TEXUNIT1_PARAM,
        CARONTE_PICA_REG_TEXUNIT2_PARAM
    };
    static const uint32_t kAddrRegs[3] = {
        CARONTE_PICA_REG_TEXUNIT0_ADDR1,
        CARONTE_PICA_REG_TEXUNIT1_ADDR,
        CARONTE_PICA_REG_TEXUNIT2_ADDR
    };
    static const uint32_t kTypeRegs[3] = {
        CARONTE_PICA_REG_TEXUNIT0_TYPE,
        CARONTE_PICA_REG_TEXUNIT1_TYPE,
        CARONTE_PICA_REG_TEXUNIT2_TYPE
    };

    uint32_t cfg = pica->regs[CARONTE_PICA_REG_TEXUNIT_CONFIG];
    for (uint32_t u = 0u; u < CARONTE_GLES_MAX_TEX_UNITS; ++u) {
        glActiveTexture((GLenum)(GL_TEXTURE0 + u));
        if (prog->loc_tex[u] >= 0) {
            glUniform1i(prog->loc_tex[u], (GLint)u);
        }
        if ((cfg & (1u << u)) == 0u) {
            glBindTexture(GL_TEXTURE_2D, gles->fallback_tex);
            continue;
        }

        uint32_t dim = pica->regs[kDimRegs[u]];
        uint32_t height = dim & 0x7FFu;
        uint32_t width = (dim >> 16) & 0x7FFu;
        uint32_t addr = (pica->regs[kAddrRegs[u]] & 0x1FFFFFFFu) << 3;
        CarontePicaTexFormat fmt = (CarontePicaTexFormat)(pica->regs[kTypeRegs[u]] & 0xFu);
        uint32_t src_bytes = caronte_pica_tex_byte_size(fmt, width, height);

        if (src_bytes == 0u
            || !gles_range_valid(pica->cur_mem_base, pica->cur_mem_size, addr, src_bytes)) {
            glBindTexture(GL_TEXTURE_2D, gles->fallback_tex);
            continue;
        }

        uint32_t dst_bytes = width * height * 4u;
        if (gles->tex_decode_cap < dst_bytes) {
            uint8_t *grown = (uint8_t *)realloc(gles->tex_decode_buf, dst_bytes);
            if (!grown) {
                glBindTexture(GL_TEXTURE_2D, gles->fallback_tex);
                continue;
            }
            gles->tex_decode_buf = grown;
            gles->tex_decode_cap = dst_bytes;
        }

        const uint8_t *src_ptr = pica->cur_mem + (addr - pica->cur_mem_base);
        if (!caronte_pica_tex_decode_rgba8(
                src_ptr, src_bytes, fmt, width, height, gles->tex_decode_buf, gles->tex_decode_cap
            )) {
            glBindTexture(GL_TEXTURE_2D, gles->fallback_tex);
            continue;
        }

        uint32_t param = pica->regs[kParamRegs[u]];
        GLint mag_filter = (param & (1u << 1)) ? GL_LINEAR : GL_NEAREST;
        GLint min_filter = (param & (1u << 2)) ? GL_LINEAR : GL_NEAREST;
        GLint wrap_t = gles_wrap_mode((param >> 8) & 0x7u);
        GLint wrap_s = gles_wrap_mode((param >> 12) & 0x7u);

        glBindTexture(GL_TEXTURE_2D, gles->tex_units[u]);
        glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
        glTexImage2D(
            GL_TEXTURE_2D,
            0,
            GL_RGBA8,
            (GLsizei)width,
            (GLsizei)height,
            0,
            GL_RGBA,
            GL_UNSIGNED_BYTE,
            gles->tex_decode_buf
        );
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, mag_filter);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, min_filter);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, wrap_s);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, wrap_t);
    }
    glActiveTexture(GL_TEXTURE0);
}

static void gles_upload_tev_state(const CarontePica *pica, const CaronteGlesProgram *prog) {
    if (prog->loc_tev_enabled < 0) {
        return;
    }

    GLuint sources[CARONTE_GLES_TEV_STAGES];
    GLuint operands[CARONTE_GLES_TEV_STAGES];
    GLuint combiners[CARONTE_GLES_TEV_STAGES];
    GLfloat colors[CARONTE_GLES_TEV_STAGES * 4u];
    GLfloat scales[CARONTE_GLES_TEV_STAGES * 2u];
    int any_tev = 0;

    for (uint32_t s = 0u; s < CARONTE_GLES_TEV_STAGES; ++s) {
        uint32_t base = kTevStageBases[s];
        uint32_t src = pica->regs[base + 0u];
        uint32_t op = pica->regs[base + 1u];
        uint32_t cmb = pica->regs[base + 2u];
        uint32_t col = pica->regs[base + 3u];
        uint32_t scl = pica->regs[base + 4u];
        if (src || op || cmb || col || scl) {
            any_tev = 1;
        }
        sources[s] = src;
        operands[s] = op;
        combiners[s] = cmb;
        colors[s * 4u + 0u] = (float)(col & 0xFFu) / 255.0f;
        colors[s * 4u + 1u] = (float)((col >> 8) & 0xFFu) / 255.0f;
        colors[s * 4u + 2u] = (float)((col >> 16) & 0xFFu) / 255.0f;
        colors[s * 4u + 3u] = (float)((col >> 24) & 0xFFu) / 255.0f;
        uint32_t rgb_shift = scl & 0x3u;
        uint32_t alpha_shift = (scl >> 16) & 0x3u;
        if (rgb_shift > 2u) {
            rgb_shift = 2u;
        }
        if (alpha_shift > 2u) {
            alpha_shift = 2u;
        }
        scales[s * 2u + 0u] = (float)(1u << rgb_shift);
        scales[s * 2u + 1u] = (float)(1u << alpha_shift);
    }

    glUniform1i(prog->loc_tev_enabled, any_tev);
    if (!any_tev) {
        return;
    }

    if (prog->loc_tev_source >= 0) {
        glUniform1uiv(prog->loc_tev_source, (GLsizei)CARONTE_GLES_TEV_STAGES, sources);
    }
    if (prog->loc_tev_operand >= 0) {
        glUniform1uiv(prog->loc_tev_operand, (GLsizei)CARONTE_GLES_TEV_STAGES, operands);
    }
    if (prog->loc_tev_combiner >= 0) {
        glUniform1uiv(prog->loc_tev_combiner, (GLsizei)CARONTE_GLES_TEV_STAGES, combiners);
    }
    if (prog->loc_tev_color >= 0) {
        glUniform4fv(prog->loc_tev_color, (GLsizei)CARONTE_GLES_TEV_STAGES, colors);
    }
    if (prog->loc_tev_scale >= 0) {
        glUniform2fv(prog->loc_tev_scale, (GLsizei)CARONTE_GLES_TEV_STAGES, scales);
    }
    if (prog->loc_tev_buf_color >= 0) {
        uint32_t bc = pica->regs[CARONTE_PICA_REG_TEXENV_BUFFER_COLOR];
        glUniform4f(
            prog->loc_tev_buf_color,
            (float)(bc & 0xFFu) / 255.0f,
            (float)((bc >> 8) & 0xFFu) / 255.0f,
            (float)((bc >> 16) & 0xFFu) / 255.0f,
            (float)((bc >> 24) & 0xFFu) / 255.0f
        );
    }
    if (prog->loc_tev_update_buf >= 0) {
        glUniform1ui(prog->loc_tev_update_buf, pica->regs[CARONTE_PICA_REG_TEXENV_UPDATE_BUFFER]);
    }
}

static void gles_apply_pipeline_state(const CaronteGles *gles, const CarontePica *pica) {
    float half_w = caronte_pica_float24_to_f32(pica->regs[CARONTE_PICA_REG_VIEWPORT_WIDTH]);
    float half_h = caronte_pica_float24_to_f32(pica->regs[CARONTE_PICA_REG_VIEWPORT_HEIGHT]);
    GLsizei vp_w = (GLsizei)(half_w * 2.0f + 0.5f);
    GLsizei vp_h = (GLsizei)(half_h * 2.0f + 0.5f);
    if (vp_w > 0 && vp_h > 0) {
        uint32_t xy = pica->regs[CARONTE_PICA_REG_VIEWPORT_XY];
        GLint vp_x = (GLint)(xy & 0x3FFu);
        GLint vp_y = (GLint)((xy >> 16) & 0x3FFu);
        glViewport(vp_x, vp_y, vp_w, vp_h);
    } else {
        glViewport(0, 0, (GLsizei)gles->width, (GLsizei)gles->height);
    }

    uint32_t cull_mode = pica->regs[CARONTE_PICA_REG_FACECULLING_CONFIG] & 0x3u;
    if (cull_mode == 1u) {
        glEnable(GL_CULL_FACE);
        glCullFace(GL_FRONT);
    } else if (cull_mode == 2u) {
        glEnable(GL_CULL_FACE);
        glCullFace(GL_BACK);
    } else {
        glDisable(GL_CULL_FACE);
    }
}

static void gles_draw_common(
    CaronteGles *gles,
    const CarontePica *pica,
    uint32_t num_vertices,
    uint32_t vertex_offset,
    int is_indexed,
    uint32_t index_config
) {
    if (!gles || !pica || !pica->cur_mem || gles->fbo == 0u || num_vertices == 0u) {
        if (gles) {
            gles->dropped_draws += 1u;
        }
        return;
    }

    const CaronteGlesProgram *prog = gles_pick_program(gles, pica);
    if (!prog) {
        gles_set_error(gles, "Sin programa GLES activo para ejecutar el draw");
        gles->dropped_draws += 1u;
        return;
    }

    uint32_t base_addr = (pica->regs[CARONTE_PICA_REG_ATTRIBBUFFERS_LOC] & 0x1FFFFFFFu) << 3;
    uint32_t needed_vertices = num_vertices;
    GLenum idx_gl_type = GL_UNSIGNED_BYTE;
    uint32_t idx_addr = 0u;
    uint32_t idx_bytes = 0u;

    if (is_indexed) {
        uint32_t is_u16 = (index_config >> 31) & 1u;
        uint32_t idx_elem_size = is_u16 ? 2u : 1u;
        idx_gl_type = is_u16 ? GL_UNSIGNED_SHORT : GL_UNSIGNED_BYTE;
        idx_addr = base_addr + (index_config & 0x0FFFFFFFu);
        if (num_vertices > UINT32_MAX / idx_elem_size) {
            gles->dropped_draws += 1u;
            return;
        }
        idx_bytes = num_vertices * idx_elem_size;
        if (!gles_range_valid(pica->cur_mem_base, pica->cur_mem_size, idx_addr, idx_bytes)) {
            gles_set_error(gles, "Buffer de índices PICA200 fuera de rango");
            gles->dropped_draws += 1u;
            return;
        }
        const uint8_t *idx_ptr = pica->cur_mem + (idx_addr - pica->cur_mem_base);
        uint32_t max_idx = 0u;
        for (uint32_t i = 0u; i < num_vertices; ++i) {
            uint32_t val = is_u16
                ? ((uint32_t)idx_ptr[i * 2u] | ((uint32_t)idx_ptr[i * 2u + 1u] << 8))
                : (uint32_t)idx_ptr[i];
            if (val > max_idx) {
                max_idx = val;
            }
        }
        needed_vertices = max_idx + 1u;
    }

    uint64_t fmt_all = (uint64_t)pica->regs[CARONTE_PICA_REG_ATTRIBBUFFERS_FORMAT_LOW]
        | ((uint64_t)pica->regs[CARONTE_PICA_REG_ATTRIBBUFFERS_FORMAT_HIGH] << 32);

    glBindFramebuffer(GL_FRAMEBUFFER, gles->fbo);
    gles_apply_pipeline_state(gles, pica);
    glUseProgram(prog->program);
    if (prog->loc_c >= 0) {
        glUniform4fv(
            prog->loc_c,
            (GLsizei)CARONTE_PICA_VSH_FLOAT_UNIFORMS_MAX,
            &pica->vsh_float_uniforms[0][0]
        );
    }
    gles_bind_textures(gles, pica, prog);
    gles_upload_tev_state(pica, prog);

    glBindVertexArray(gles->vao);
    uint32_t enabled_mask = 0u;
    int range_error = 0;

    for (uint32_t b = 0u; b < CARONTE_GLES_MAX_ATTR_BUFS; ++b) {
        uint32_t reg_base = 0x203u + b * 3u;
        uint32_t buf_off = pica->regs[reg_base] & 0x0FFFFFFFu;
        uint32_t cfg1 = pica->regs[reg_base + 1u];
        uint32_t cfg2 = pica->regs[reg_base + 2u];
        uint32_t num_comp = (cfg2 >> 28) & 0xFu;
        uint32_t stride = (cfg2 >> 16) & 0xFFu;
        if (num_comp == 0u || stride == 0u) {
            continue;
        }
        if (num_comp > 12u) {
            num_comp = 12u;
        }

        uint32_t start_off = is_indexed ? 0u : (vertex_offset * stride);
        uint32_t buf_addr = base_addr + buf_off + start_off;
        if (needed_vertices > UINT32_MAX / stride) {
            range_error = 1;
            break;
        }
        uint32_t buf_bytes = needed_vertices * stride;
        if (!gles_range_valid(pica->cur_mem_base, pica->cur_mem_size, buf_addr, buf_bytes)) {
            gles_set_error(gles, "Buffer de vértices PICA200 fuera de rango");
            range_error = 1;
            break;
        }

        const uint8_t *src_ptr = pica->cur_mem + (buf_addr - pica->cur_mem_base);
        glBindBuffer(GL_ARRAY_BUFFER, gles->vbos[b]);
        glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)buf_bytes, src_ptr, GL_STREAM_DRAW);

        uint32_t attr_byte_off = 0u;
        for (uint32_t s = 0u; s < num_comp; ++s) {
            uint32_t attr_id = (s < 8u)
                ? ((cfg1 >> (s * 4u)) & 0xFu)
                : ((cfg2 >> ((s - 8u) * 4u)) & 0xFu);
            if (attr_id >= 12u) {
                attr_byte_off += (attr_id - 11u) * 4u;
                continue;
            }
            uint32_t nibble = (uint32_t)((fmt_all >> (attr_id * 4u)) & 0xFu);
            GLenum gl_type = GL_FLOAT;
            uint32_t elem_bytes = 4u;
            if (!gles_attr_type_info(nibble & 0x3u, &gl_type, &elem_bytes)) {
                continue;
            }
            uint32_t comp_count = 1u + ((nibble >> 2) & 0x3u);
            glEnableVertexAttribArray(attr_id);
            /* PICA200 nunca normaliza atributos en el ensamblador de entrada. */
            glVertexAttribPointer(
                attr_id,
                (GLint)comp_count,
                gl_type,
                GL_FALSE,
                (GLsizei)stride,
                (const void *)(uintptr_t)attr_byte_off
            );
            enabled_mask |= (1u << attr_id);
            attr_byte_off += comp_count * elem_bytes;
        }
    }

    if (range_error || enabled_mask == 0u) {
        gles->dropped_draws += 1u;
    } else {
        GLenum mode = gles_primitive_mode(pica->regs[CARONTE_PICA_REG_PRIMITIVE_CONFIG]);
        if (is_indexed) {
            const uint8_t *idx_ptr = pica->cur_mem + (idx_addr - pica->cur_mem_base);
            glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, gles->ebo);
            glBufferData(GL_ELEMENT_ARRAY_BUFFER, (GLsizeiptr)idx_bytes, idx_ptr, GL_STREAM_DRAW);
            glDrawElements(mode, (GLsizei)num_vertices, idx_gl_type, (const void *)0);
        } else {
            glDrawArrays(mode, 0, (GLsizei)num_vertices);
        }
        gles->draws_executed += 1u;
    }

    for (uint32_t attr = 0u; attr < 16u; ++attr) {
        if (enabled_mask & (1u << attr)) {
            glDisableVertexAttribArray(attr);
        }
    }
    glBindVertexArray(0u);
}

static void gles_on_draw_arrays(
    void *user_data,
    const CarontePica *pica,
    uint32_t num_vertices,
    uint32_t vertex_offset
) {
    gles_draw_common((CaronteGles *)user_data, pica, num_vertices, vertex_offset, 0, 0u);
}

static void gles_on_draw_elements(
    void *user_data,
    const CarontePica *pica,
    uint32_t num_vertices,
    uint32_t index_config
) {
    gles_draw_common((CaronteGles *)user_data, pica, num_vertices, 0u, 1, index_config);
}

void caronte_gles_bind_pica(CaronteGles *gles, CarontePicaCallbacks *cbs) {
    if (!gles || !cbs) {
        return;
    }
    cbs->user_data = gles;
    cbs->on_draw_arrays = gles_on_draw_arrays;
    cbs->on_draw_elements = gles_on_draw_elements;
}
