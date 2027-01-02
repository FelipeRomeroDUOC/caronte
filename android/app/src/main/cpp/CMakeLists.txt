cmake_minimum_required(VERSION 3.22.1)
project(caronte_android LANGUAGES C)

# Fuente única de verdad (Regla 3): compilamos directamente los módulos C11
# compartidos de caronte/hle/ y caronte/gfx/ sin duplicar código en android/.
get_filename_component(CARONTE_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../../../.." ABSOLUTE)
set(CARONTE_HLE_DIR "${CARONTE_ROOT}/caronte/hle")
set(CARONTE_GFX_DIR "${CARONTE_ROOT}/caronte/gfx")

set(CARONTE_HLE_SOURCES
    "${CARONTE_HLE_DIR}/caronte_dsp.c"
    "${CARONTE_HLE_DIR}/caronte_fs.c"
    "${CARONTE_HLE_DIR}/caronte_gsp.c"
    "${CARONTE_HLE_DIR}/caronte_hid.c"
    "${CARONTE_HLE_DIR}/caronte_hle.c"
    "${CARONTE_HLE_DIR}/caronte_mem.c"
    "${CARONTE_HLE_DIR}/caronte_pica_cmd.c"
    "${CARONTE_HLE_DIR}/caronte_runtime.c"
    "${CARONTE_HLE_DIR}/caronte_srv.c"
)

set(CARONTE_GFX_SOURCES
    "${CARONTE_GFX_DIR}/caronte_pica_tex.c"
    "${CARONTE_GFX_DIR}/caronte_gles.c"
)

add_library(caronte_android SHARED
    caronte_jni.c
    ${CARONTE_HLE_SOURCES}
    ${CARONTE_GFX_SOURCES}
)

target_include_directories(caronte_android PRIVATE
    "${CARONTE_HLE_DIR}"
    "${CARONTE_GFX_DIR}"
)

target_compile_options(caronte_android PRIVATE
    -std=c11
    -Wall
    -Wextra
    -Werror
)

target_link_options(caronte_android PRIVATE
    -Wl,--no-undefined
)

target_link_libraries(caronte_android PRIVATE
    EGL
    GLESv3
    android
    log
    m
)
