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
    "uniform uint u_alpha_test;\n"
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
    "void caronte_check_alpha_test(float a) {\n"
    "    if ((u_alpha_test & 1u) == 0u) return;\n"
    "    uint fn = (u_alpha_test >> 4u) & 7u;\n"
    "    uint ref_val = (u_alpha_test >> 8u) & 0xFFu;\n"
    "    uint alpha_u8 = uint(clamp(a, 0.0, 1.0) * 255.0 + 0.5);\n"
    "    bool pass = true;\n"
    "    if (fn == 0u) pass = false;\n"
    "    else if (fn == 1u) pass = true;\n"
    "    else if (fn == 2u) pass = (alpha_u8 == ref_val);\n"
    "    else if (fn == 3u) pass = (alpha_u8 != ref_val);\n"
    "    else if (fn == 4u) pass = (alpha_u8 < ref_val);\n"
    "    else if (fn == 5u) pass = (alpha_u8 <= ref_val);\n"
    "    else if (fn == 6u) pass = (alpha_u8 > ref_val);\n"
    "    else if (fn == 7u) pass = (alpha_u8 >= ref_val);\n"
    "    if (!pass) discard;\n"
    "}\n"
    "\n"
    "void main() {\n"
    "    vec4 prim = caronte_primary_color();\n"
    "    if (u_tev_enabled == 0) {\n"
    "        caronte_check_alpha_test(prim.a);\n"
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
    "    caronte_check_alpha_test(prev.a);\n"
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

static const char *kBlitVertShader =
    "#version 300 es\n"
    "precision highp float;\n"
    "out vec2 v_uv;\n"
    "void main() {\n"
    "    vec2 pos[4] = vec2[4](\n"
    "        vec2(-1.0, -1.0),\n"
    "        vec2( 1.0, -1.0),\n"
    "        vec2(-1.0,  1.0),\n"
    "        vec2( 1.0,  1.0)\n"
    "    );\n"
    "    vec2 uv[4] = vec2[4](\n"
    "        vec2(0.0, 0.0),\n"
    "        vec2(1.0, 0.0),\n"
    "        vec2(0.0, 1.0),\n"
    "        vec2(1.0, 1.0)\n"
    "    );\n"
    "    gl_Position = vec4(pos[gl_VertexID], 0.0, 1.0);\n"
    "    v_uv = uv[gl_VertexID];\n"
    "}\n";

static const char *kBlitFragShader =
    "#version 300 es\n"
    "precision highp float;\n"
    "in vec2 v_uv;\n"
    "uniform sampler2D u_screen_tex;\n"
    "out vec4 frag_color;\n"
    "void main() {\n"
    "    frag_color = texture(u_screen_tex, v_uv);\n"
    "}\n";

static int gles_init_blit_program(CaronteGles *gles) {
    GLuint vs = gles_compile_shader(gles, GL_VERTEX_SHADER, kBlitVertShader);
    if (vs == 0u) {
        return 0;
    }
    GLuint fs = gles_compile_shader(gles, GL_FRAGMENT_SHADER, kBlitFragShader);
    if (fs == 0u) {
        glDeleteShader(vs);
        return 0;
    }
    GLuint prog = glCreateProgram();
    if (prog == 0u) {
        glDeleteShader(vs);
        glDeleteShader(fs);
        return 0;
    }
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);
    glLinkProgram(prog);
    glDeleteShader(vs);
    glDeleteShader(fs);

    GLint linked = GL_FALSE;
    glGetProgramiv(prog, GL_LINK_STATUS, &linked);
    if (linked != GL_TRUE) {
        glDeleteProgram(prog);
        gles_set_error(gles, "Error al enlazar shader interno de blit");
        return 0;
    }
    gles->blit_program = prog;
    gles->blit_loc_tex = glGetUniformLocation(prog, "u_screen_tex");
    return 1;
}

int caronte_gles_init(CaronteGles *gles, uint32_t width, uint32_t height) {
    if (!gles) {
        return 0;
    }
    memset(gles, 0, sizeof(*gles));
    gles->width = width ? width : CARONTE_GLES_DEFAULT_WIDTH;
    gles->height = height ? height : CARONTE_GLES_DEFAULT_HEIGHT;
    gles->screen_width[CARONTE_SCREEN_TOP] = CARONTE_GLES_DEFAULT_WIDTH;
    gles->screen_height[CARONTE_SCREEN_TOP] = CARONTE_GLES_DEFAULT_HEIGHT;
    gles->screen_width[CARONTE_SCREEN_BOTTOM] = CARONTE_GLES_BOTTOM_WIDTH;
    gles->screen_height[CARONTE_SCREEN_BOTTOM] = CARONTE_GLES_BOTTOM_HEIGHT;
    gles->active_program = -1;
    gles->blit_loc_tex = -1;

    glGenFramebuffers(1, &gles->fbo);
    glGenFramebuffers(1, &gles->screen_read_fbo);
    glGenTextures(1, &gles->color_tex);
    glGenTextures((GLsizei)CARONTE_GLES_MAX_TEX_UNITS, gles->tex_units);
    glGenTextures((GLsizei)CARONTE_GLES_NUM_SCREENS, gles->screen_tex);
    glGenTextures(1, &gles->fallback_tex);
    glGenRenderbuffers(1, &gles->depth_rbo);
    glGenVertexArrays(1, &gles->vao);
    glGenBuffers((GLsizei)CARONTE_GLES_MAX_ATTR_BUFS, gles->vbos);
    glGenBuffers(1, &gles->ebo);

    static const uint8_t kWhitePixel[4] = {255u, 255u, 255u, 255u};
    static const uint8_t kBlackPixel[4] = {0u, 0u, 0u, 255u};
    glBindTexture(GL_TEXTURE_2D, gles->fallback_tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 1, 1, 0, GL_RGBA, GL_UNSIGNED_BYTE, kWhitePixel);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);

    for (uint32_t s = 0u; s < CARONTE_GLES_NUM_SCREENS; ++s) {
        glBindTexture(GL_TEXTURE_2D, gles->screen_tex[s]);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 1, 1, 0, GL_RGBA, GL_UNSIGNED_BYTE, kBlackPixel);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    }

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
    if (status != GL_FRAMEBUFFER_COMPLETE || !gles_init_blit_program(gles)) {
        if (status != GL_FRAMEBUFFER_COMPLETE) {
            snprintf(
                gles->last_error, sizeof(gles->last_error), "FBO incompleto: 0x%X", (unsigned)status
            );
        }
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
    if (gles->blit_program) {
        glDeleteProgram(gles->blit_program);
        gles->blit_program = 0u;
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
    glDeleteTextures((GLsizei)CARONTE_GLES_NUM_SCREENS, gles->screen_tex);
    memset(gles->screen_tex, 0, sizeof(gles->screen_tex));
    glDeleteTextures((GLsizei)CARONTE_GLES_MAX_TEX_UNITS, gles->tex_units);
    memset(gles->tex_units, 0, sizeof(gles->tex_units));
    if (gles->color_tex) {
        glDeleteTextures(1, &gles->color_tex);
        gles->color_tex = 0u;
    }
    if (gles->screen_read_fbo) {
        glDeleteFramebuffers(1, &gles->screen_read_fbo);
        gles->screen_read_fbo = 0u;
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
    entry->loc_alpha_test = glGetUniformLocation(prog, "u_alpha_test");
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
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glDepthMask(GL_TRUE);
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
    if (prog->loc_alpha_test >= 0) {
        glUniform1ui(prog->loc_alpha_test, pica->regs[CARONTE_PICA_REG_FRAGOP_ALPHA_TEST]);
    }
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

static GLenum gles_compare_func(uint32_t fn) {
    switch (fn & 0x7u) {
    case 0u:
        return GL_NEVER;
    case 1u:
        return GL_ALWAYS;
    case 2u:
        return GL_EQUAL;
    case 3u:
        return GL_NOTEQUAL;
    case 4u:
        return GL_LESS;
    case 5u:
        return GL_LEQUAL;
    case 6u:
        return GL_GREATER;
    case 7u:
    default:
        return GL_GEQUAL;
    }
}

static GLenum gles_blend_equation(uint32_t eq) {
    switch (eq & 0xFu) {
    case 1u:
        return GL_FUNC_SUBTRACT;
    case 2u:
        return GL_FUNC_REVERSE_SUBTRACT;
    case 3u:
        return GL_MIN;
    case 4u:
        return GL_MAX;
    case 0u:
    default:
        return GL_FUNC_ADD;
    }
}

static GLenum gles_blend_factor(uint32_t f) {
    switch (f & 0xFu) {
    case 0u:
        return GL_ZERO;
    case 1u:
        return GL_ONE;
    case 2u:
        return GL_SRC_COLOR;
    case 3u:
        return GL_ONE_MINUS_SRC_COLOR;
    case 4u:
        return GL_DST_COLOR;
    case 5u:
        return GL_ONE_MINUS_DST_COLOR;
    case 6u:
        return GL_SRC_ALPHA;
    case 7u:
        return GL_ONE_MINUS_SRC_ALPHA;
    case 8u:
        return GL_DST_ALPHA;
    case 9u:
        return GL_ONE_MINUS_DST_ALPHA;
    case 10u:
        return GL_CONSTANT_COLOR;
    case 11u:
        return GL_ONE_MINUS_CONSTANT_COLOR;
    case 12u:
        return GL_CONSTANT_ALPHA;
    case 13u:
        return GL_ONE_MINUS_CONSTANT_ALPHA;
    case 14u:
        return GL_SRC_ALPHA_SATURATE;
    default:
        return GL_ONE;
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

    uint32_t color_op = pica->regs[CARONTE_PICA_REG_COLOR_OPERATION];
    if ((color_op >> 8) & 1u) {
        uint32_t bf = pica->regs[CARONTE_PICA_REG_BLEND_FUNC];
        uint32_t bc = pica->regs[CARONTE_PICA_REG_BLEND_COLOR];
        glEnable(GL_BLEND);
        glBlendEquationSeparate(
            gles_blend_equation(bf & 0xFu),
            gles_blend_equation((bf >> 8) & 0xFu)
        );
        glBlendFuncSeparate(
            gles_blend_factor((bf >> 16) & 0xFu),
            gles_blend_factor((bf >> 20) & 0xFu),
            gles_blend_factor((bf >> 24) & 0xFu),
            gles_blend_factor((bf >> 28) & 0xFu)
        );
        glBlendColor(
            (float)(bc & 0xFFu) / 255.0f,
            (float)((bc >> 8) & 0xFFu) / 255.0f,
            (float)((bc >> 16) & 0xFFu) / 255.0f,
            (float)((bc >> 24) & 0xFFu) / 255.0f
        );
    } else {
        glDisable(GL_BLEND);
    }

    /* Si el juego nunca escribió DEPTH_COLOR_MASK (valor 0), mantenemos la
     * escritura de color abierta y depth desactivado para draws simples.
     */
    uint32_t dcm = pica->regs[CARONTE_PICA_REG_DEPTH_COLOR_MASK];
    if (dcm == 0u) {
        glDisable(GL_DEPTH_TEST);
        glDepthMask(GL_TRUE);
        glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    } else {
        if (dcm & 1u) {
            glEnable(GL_DEPTH_TEST);
            glDepthFunc(gles_compare_func((dcm >> 4) & 7u));
        } else {
            glDisable(GL_DEPTH_TEST);
        }
        glDepthMask(((dcm >> 12) & 1u) ? GL_TRUE : GL_FALSE);
        glColorMask(
            ((dcm >> 8) & 1u) ? GL_TRUE : GL_FALSE,
            ((dcm >> 9) & 1u) ? GL_TRUE : GL_FALSE,
            ((dcm >> 10) & 1u) ? GL_TRUE : GL_FALSE,
            ((dcm >> 11) & 1u) ? GL_TRUE : GL_FALSE
        );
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
        gles->last_colorbuf_addr =
            (pica->regs[CARONTE_PICA_REG_COLORBUFFER_LOC] & 0x1FFFFFFFu) << 3;
        gles->has_drawn_fbo = 1u;
    }

    for (uint32_t attr = 0u; attr < 16u; ++attr) {
        if (enabled_mask & (1u << attr)) {
            glDisableVertexAttribArray(attr);
        }
    }
    glBindVertexArray(0u);
}

static int gles_ensure_scratch(CaronteGles *gles, uint32_t bytes) {
    if (gles->tex_decode_cap >= bytes) {
        return 1;
    }
    uint8_t *grown = (uint8_t *)realloc(gles->tex_decode_buf, bytes);
    if (!grown) {
        gles_set_error(gles, "Sin memoria para buffer temporal de transferencia");
        return 0;
    }
    gles->tex_decode_buf = grown;
    gles->tex_decode_cap = bytes;
    return 1;
}

static void gles_flip_rgba_rows(uint8_t *rgba, uint32_t width, uint32_t height) {
    uint32_t row_bytes = width * 4u;
    for (uint32_t y = 0u; y < height / 2u; ++y) {
        uint8_t *top = rgba + y * row_bytes;
        uint8_t *bot = rgba + (height - 1u - y) * row_bytes;
        for (uint32_t i = 0u; i < row_bytes; ++i) {
            uint8_t tmp = top[i];
            top[i] = bot[i];
            bot[i] = tmp;
        }
    }
}

static uint8_t gles_expand5(uint32_t v) {
    return (uint8_t)((v << 3) | (v >> 2));
}

static uint8_t gles_expand6(uint32_t v) {
    return (uint8_t)((v << 2) | (v >> 4));
}

static uint8_t gles_expand4(uint32_t v) {
    return (uint8_t)((v << 4) | v);
}

static int gles_decode_linear_pixels(
    const uint8_t *src,
    uint32_t in_fmt,
    uint32_t width,
    uint32_t height,
    uint8_t *rgba_out
) {
    uint32_t count = width * height;
    for (uint32_t i = 0u; i < count; ++i) {
        uint8_t *dst = rgba_out + i * 4u;
        switch (in_fmt) {
        case 0u: /* RGBA8 (ABGR en 3DS) */
            dst[0] = src[i * 4u + 3u];
            dst[1] = src[i * 4u + 2u];
            dst[2] = src[i * 4u + 1u];
            dst[3] = src[i * 4u + 0u];
            break;
        case 1u: /* RGB8 (BGR en 3DS) */
            dst[0] = src[i * 3u + 2u];
            dst[1] = src[i * 3u + 1u];
            dst[2] = src[i * 3u + 0u];
            dst[3] = 255u;
            break;
        case 2u: { /* RGB565 */
            uint16_t raw = (uint16_t)((uint16_t)src[i * 2u] | ((uint16_t)src[i * 2u + 1u] << 8));
            dst[0] = gles_expand5((raw >> 11) & 0x1Fu);
            dst[1] = gles_expand6((raw >> 5) & 0x3Fu);
            dst[2] = gles_expand5(raw & 0x1Fu);
            dst[3] = 255u;
            break;
        }
        case 3u: { /* RGB5A1 */
            uint16_t raw = (uint16_t)((uint16_t)src[i * 2u] | ((uint16_t)src[i * 2u + 1u] << 8));
            dst[0] = gles_expand5((raw >> 11) & 0x1Fu);
            dst[1] = gles_expand5((raw >> 6) & 0x1Fu);
            dst[2] = gles_expand5((raw >> 1) & 0x1Fu);
            dst[3] = (raw & 1u) ? 255u : 0u;
            break;
        }
        case 4u: { /* RGBA4 */
            uint16_t raw = (uint16_t)((uint16_t)src[i * 2u] | ((uint16_t)src[i * 2u + 1u] << 8));
            dst[0] = gles_expand4((raw >> 12) & 0xFu);
            dst[1] = gles_expand4((raw >> 8) & 0xFu);
            dst[2] = gles_expand4((raw >> 4) & 0xFu);
            dst[3] = gles_expand4(raw & 0xFu);
            break;
        }
        default:
            return 0;
        }
    }
    return 1;
}

static uint32_t gles_on_display_transfer(
    void *user_data,
    const uint32_t words[8],
    uint8_t *mem,
    uint32_t mem_base,
    uint32_t mem_size
) {
    CaronteGles *gles = (CaronteGles *)user_data;
    if (!gles || !words || gles->fbo == 0u) {
        return CARONTE_RES_INVALID_ADDRESS;
    }

    uint32_t in_addr = words[1];
    uint32_t out_addr = words[2];
    uint32_t in_w = words[3] & 0xFFFFu;
    uint32_t in_h = (words[3] >> 16) & 0xFFFFu;
    uint32_t out_w = words[4] & 0xFFFFu;
    uint32_t out_h = (words[4] >> 16) & 0xFFFFu;
    uint32_t flags = words[5];

    uint32_t screen_id = CARONTE_SCREEN_TOP;
    if (gles->screen_fb_addr[CARONTE_SCREEN_BOTTOM] != 0u
        && out_addr == gles->screen_fb_addr[CARONTE_SCREEN_BOTTOM]) {
        screen_id = CARONTE_SCREEN_BOTTOM;
    } else if (gles->screen_fb_addr[CARONTE_SCREEN_TOP] != 0u
        && out_addr == gles->screen_fb_addr[CARONTE_SCREEN_TOP]) {
        screen_id = CARONTE_SCREEN_TOP;
    } else if (out_w == CARONTE_GLES_BOTTOM_WIDTH || out_h == CARONTE_GLES_BOTTOM_WIDTH) {
        screen_id = CARONTE_SCREEN_BOTTOM;
    }

    uint32_t w = in_w ? in_w : gles->screen_width[screen_id];
    uint32_t h = in_h ? in_h : gles->screen_height[screen_id];
    int from_fbo = gles->has_drawn_fbo
        && ((gles->last_colorbuf_addr != 0u && in_addr == gles->last_colorbuf_addr) || in_addr == 0u);

    if (from_fbo) {
        w = gles->width;
        h = gles->height;
        uint32_t dst_bytes = w * h * 4u;
        if (!gles_ensure_scratch(gles, dst_bytes)) {
            return CARONTE_RES_OUT_OF_MEMORY;
        }
        if (!caronte_gles_read_pixels(gles, gles->tex_decode_buf, dst_bytes)) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
    } else {
        if (w == 0u || h == 0u || w > 1024u || h > 1024u || !mem) {
            return CARONTE_RES_INVALID_ADDRESS;
        }
        uint32_t in_fmt = (flags >> 8) & 0x7u;
        uint32_t tiled = (flags >> 1) & 1u;
        uint32_t dst_bytes = w * h * 4u;
        if (!gles_ensure_scratch(gles, dst_bytes)) {
            return CARONTE_RES_OUT_OF_MEMORY;
        }

        if (tiled) {
            static const CarontePicaTexFormat kFmtMap[5] = {
                CARONTE_PICA_TEX_RGBA8,
                CARONTE_PICA_TEX_RGB8,
                CARONTE_PICA_TEX_RGB565,
                CARONTE_PICA_TEX_RGBA5551,
                CARONTE_PICA_TEX_RGBA4
            };
            if (in_fmt >= 5u) {
                return CARONTE_RES_NOT_IMPLEMENTED;
            }
            CarontePicaTexFormat tex_fmt = kFmtMap[in_fmt];
            uint32_t src_bytes = caronte_pica_tex_byte_size(tex_fmt, w, h);
            if (src_bytes == 0u || !gles_range_valid(mem_base, mem_size, in_addr, src_bytes)) {
                gles_set_error(gles, "DisplayTransfer tiled fuera de rango");
                return CARONTE_RES_INVALID_ADDRESS;
            }
            const uint8_t *src_ptr = mem + (in_addr - mem_base);
            if (!caronte_pica_tex_decode_rgba8(
                    src_ptr, src_bytes, tex_fmt, w, h, gles->tex_decode_buf, dst_bytes
                )) {
                return CARONTE_RES_INVALID_ADDRESS;
            }
        } else {
            uint32_t bpp = 0u;
            if (in_fmt == 0u) {
                bpp = 4u;
            } else if (in_fmt == 1u) {
                bpp = 3u;
            } else if (in_fmt <= 4u) {
                bpp = 2u;
            } else {
                return CARONTE_RES_NOT_IMPLEMENTED;
            }
            uint32_t src_bytes = w * h * bpp;
            if (!gles_range_valid(mem_base, mem_size, in_addr, src_bytes)) {
                gles_set_error(gles, "DisplayTransfer lineal fuera de rango");
                return CARONTE_RES_INVALID_ADDRESS;
            }
            const uint8_t *src_ptr = mem + (in_addr - mem_base);
            if (!gles_decode_linear_pixels(src_ptr, in_fmt, w, h, gles->tex_decode_buf)) {
                return CARONTE_RES_NOT_IMPLEMENTED;
            }
        }
    }

    if (flags & 1u) {
        gles_flip_rgba_rows(gles->tex_decode_buf, w, h);
    }

    glBindTexture(GL_TEXTURE_2D, gles->screen_tex[screen_id]);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    glTexImage2D(
        GL_TEXTURE_2D,
        0,
        GL_RGBA8,
        (GLsizei)w,
        (GLsizei)h,
        0,
        GL_RGBA,
        GL_UNSIGNED_BYTE,
        gles->tex_decode_buf
    );
    gles->screen_width[screen_id] = w;
    gles->screen_height[screen_id] = h;
    gles->display_transfers += 1u;
    return CARONTE_RES_OK;
}

void caronte_gles_set_screen_addrs(CaronteGles *gles, uint32_t top_addr, uint32_t bottom_addr) {
    if (!gles) {
        return;
    }
    gles->screen_fb_addr[CARONTE_SCREEN_TOP] = top_addr;
    gles->screen_fb_addr[CARONTE_SCREEN_BOTTOM] = bottom_addr;
}

int caronte_gles_read_screen_pixels(
    CaronteGles *gles,
    CaronteScreenId screen,
    uint8_t *rgba_out,
    uint32_t out_size
) {
    if (!gles || !rgba_out || (uint32_t)screen >= CARONTE_GLES_NUM_SCREENS
        || gles->screen_read_fbo == 0u) {
        return 0;
    }
    uint32_t w = gles->screen_width[screen];
    uint32_t h = gles->screen_height[screen];
    uint64_t needed = (uint64_t)w * (uint64_t)h * 4ull;
    if (w == 0u || h == 0u || (uint64_t)out_size < needed) {
        gles_set_error(gles, "Buffer destino insuficiente para read_screen_pixels");
        return 0;
    }

    glBindFramebuffer(GL_FRAMEBUFFER, gles->screen_read_fbo);
    glFramebufferTexture2D(
        GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, gles->screen_tex[screen], 0
    );
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
        glBindFramebuffer(GL_FRAMEBUFFER, gles->fbo);
        return 0;
    }
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(0, 0, (GLsizei)w, (GLsizei)h, GL_RGBA, GL_UNSIGNED_BYTE, rgba_out);
    glBindFramebuffer(GL_FRAMEBUFFER, gles->fbo);
    return 1;
}

int caronte_gles_present_dual_screen(
    CaronteGles *gles,
    GLuint dst_fbo,
    uint32_t dst_width,
    uint32_t dst_height
) {
    if (!gles || gles->blit_program == 0u || dst_width == 0u || dst_height == 0u) {
        return 0;
    }

    /* Lienzo lógico de 3DS: superior 400x240 arriba + inferior 320x240 centrada abajo (400x480). */
    float scale_x = (float)dst_width / 400.0f;
    float scale_y = (float)dst_height / 480.0f;
    float scale = (scale_x < scale_y) ? scale_x : scale_y;

    GLsizei top_w = (GLsizei)(400.0f * scale + 0.5f);
    GLsizei top_h = (GLsizei)(240.0f * scale + 0.5f);
    GLsizei bot_w = (GLsizei)(320.0f * scale + 0.5f);
    GLsizei bot_h = (GLsizei)(240.0f * scale + 0.5f);
    GLint off_x = ((GLint)dst_width - top_w) / 2;
    GLint off_y = ((GLint)dst_height - (top_h + bot_h)) / 2;
    GLint bot_x = off_x + (top_w - bot_w) / 2;

    glBindFramebuffer(GL_FRAMEBUFFER, dst_fbo);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_CULL_FACE);
    glDisable(GL_BLEND);
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glViewport(0, 0, (GLsizei)dst_width, (GLsizei)dst_height);
    glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);

    glUseProgram(gles->blit_program);
    glBindVertexArray(gles->vao);
    glActiveTexture(GL_TEXTURE0);
    if (gles->blit_loc_tex >= 0) {
        glUniform1i(gles->blit_loc_tex, 0);
    }

    /* En OpenGL (0,0) está abajo a la izquierda: inferior en off_y, superior arriba en off_y + bot_h. */
    glViewport(off_x, off_y + bot_h, top_w, top_h);
    glBindTexture(GL_TEXTURE_2D, gles->screen_tex[CARONTE_SCREEN_TOP]);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);

    glViewport(bot_x, off_y, bot_w, bot_h);
    glBindTexture(GL_TEXTURE_2D, gles->screen_tex[CARONTE_SCREEN_BOTTOM]);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);

    glBindVertexArray(0u);
    return 1;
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
    cbs->on_display_transfer = gles_on_display_transfer;
}
