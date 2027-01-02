#!/usr/bin/env bash
# Compila un APK arm64-v8a real y firmado 100% offline usando las herramientas
# oficiales del Android SDK/NDK (CMake, aapt2, javac, d8, zipalign y apksigner),
# sin depender de descargas de Maven/Gradle.
#
# Variables opcionales para releases/OTA con firma persistente:
#   CARONTE_KEYSTORE, CARONTE_KEYSTORE_PASS, CARONTE_KEY_ALIAS, CARONTE_KEY_PASS
#   CARONTE_VERSION_NAME (default: 0.1.0), CARONTE_VERSION_CODE (default: 1)
#   CARONTE_APK_NAME (default: caronte-debug-arm64.apk)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ANDROID_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
APP_DIR="${ANDROID_DIR}/app"

SDK_DIR="${ANDROID_HOME:-/opt/android-sdk}"
BUILD_TOOLS="${SDK_DIR}/build-tools/35.0.0"
PLATFORM_JAR="${SDK_DIR}/platforms/android-35/android.jar"
NDK_DIR="${ANDROID_NDK_HOME:-${SDK_DIR}/ndk/27.3.13750724}"
CMAKE_BIN="${SDK_DIR}/cmake/3.22.1/bin/cmake"
if [[ ! -x "${CMAKE_BIN}" ]]; then
    CMAKE_BIN="$(command -v cmake)"
fi
NINJA_BIN="${SDK_DIR}/cmake/3.22.1/bin/ninja"
if [[ ! -x "${NINJA_BIN}" ]]; then
    NINJA_BIN="$(command -v ninja || true)"
fi

VERSION_NAME="${CARONTE_VERSION_NAME:-0.1.0}"
VERSION_CODE="${CARONTE_VERSION_CODE:-1}"
APK_NAME="${CARONTE_APK_NAME:-caronte-debug-arm64.apk}"

OUT_DIR="${1:-${ANDROID_DIR}/build/offline}"
mkdir -p "${OUT_DIR}"
OUT_DIR="$(cd "${OUT_DIR}" && pwd)"
WORK_DIR="${OUT_DIR}/work"
APK_OUT="${OUT_DIR}/${APK_NAME}"

rm -rf "${WORK_DIR}"
mkdir -p "${WORK_DIR}/classes" "${WORK_DIR}/dex" "${WORK_DIR}/native" "${WORK_DIR}/apk_stage/lib/arm64-v8a"

# 1) Compilar libcaronte_android.so (arm64-v8a) con el CMakeLists.txt real.
CMAKE_GEN_ARGS=()
if [[ -n "${NINJA_BIN}" ]]; then
    CMAKE_GEN_ARGS=(-G Ninja "-DCMAKE_MAKE_PROGRAM=${NINJA_BIN}")
fi

"${CMAKE_BIN}" \
    -S "${APP_DIR}/src/main/cpp" \
    -B "${WORK_DIR}/native" \
    "${CMAKE_GEN_ARGS[@]}" \
    -DCMAKE_TOOLCHAIN_FILE="${NDK_DIR}/build/cmake/android.toolchain.cmake" \
    -DANDROID_ABI=arm64-v8a \
    -DANDROID_PLATFORM=android-26 \
    -DCMAKE_BUILD_TYPE=Release >/dev/null

"${CMAKE_BIN}" --build "${WORK_DIR}/native" >/dev/null
cp "${WORK_DIR}/native/libcaronte_android.so" "${WORK_DIR}/apk_stage/lib/arm64-v8a/"

# 2) Compilar Java plano -> bytecode -> DEX.
javac --release 11 \
    -classpath "${PLATFORM_JAR}" \
    -d "${WORK_DIR}/classes" \
    "${APP_DIR}/src/main/java/dev/caronte/CaronteNative.java" \
    "${APP_DIR}/src/main/java/dev/caronte/MainActivity.java"

"${BUILD_TOOLS}/d8" \
    --min-api 26 \
    --lib "${PLATFORM_JAR}" \
    --output "${WORK_DIR}/dex" \
    "${WORK_DIR}/classes/dev/caronte/"*.class

# 3) Empaquetar manifiesto con aapt2 (minSdk=26, targetSdk=28) y añadir DEX + .so.
sed 's|<manifest |<manifest package="dev.caronte" |' \
    "${APP_DIR}/src/main/AndroidManifest.xml" > "${WORK_DIR}/AndroidManifest.xml"

"${BUILD_TOOLS}/aapt2" link \
    -I "${PLATFORM_JAR}" \
    --manifest "${WORK_DIR}/AndroidManifest.xml" \
    --min-sdk-version 26 \
    --target-sdk-version 28 \
    --version-code "${VERSION_CODE}" \
    --version-name "${VERSION_NAME}" \
    -o "${WORK_DIR}/unaligned.apk"

cp "${WORK_DIR}/dex/classes.dex" "${WORK_DIR}/apk_stage/classes.dex"
(cd "${WORK_DIR}/apk_stage" && zip -q -0 -r "${WORK_DIR}/unaligned.apk" classes.dex lib/arm64-v8a/libcaronte_android.so)

# 4) Alinear páginas y firmar con keystore persistente (si se dio) o debug efímera.
"${BUILD_TOOLS}/zipalign" -f -p 4 "${WORK_DIR}/unaligned.apk" "${APK_OUT}"

if [[ -n "${CARONTE_KEYSTORE:-}" ]]; then
    KEYSTORE="${CARONTE_KEYSTORE}"
    KS_PASS="${CARONTE_KEYSTORE_PASS:?CARONTE_KEYSTORE_PASS requerido}"
    KEY_ALIAS="${CARONTE_KEY_ALIAS:?CARONTE_KEY_ALIAS requerido}"
    KEY_PASS="${CARONTE_KEY_PASS:-${KS_PASS}}"
else
    KEYSTORE="${WORK_DIR}/debug.keystore"
    KS_PASS="android"
    KEY_ALIAS="androiddebugkey"
    KEY_PASS="android"
    keytool -genkeypair -noprompt \
        -keystore "${KEYSTORE}" \
        -storepass "${KS_PASS}" -keypass "${KEY_PASS}" \
        -alias "${KEY_ALIAS}" \
        -keyalg RSA -keysize 2048 -validity 365 \
        -dname "CN=Caronte Debug,O=Caronte,C=CL" >/dev/null 2>&1
fi

"${BUILD_TOOLS}/apksigner" sign \
    --ks "${KEYSTORE}" \
    --ks-pass "pass:${KS_PASS}" \
    --key-pass "pass:${KEY_PASS}" \
    --ks-key-alias "${KEY_ALIAS}" \
    "${APK_OUT}"

"${BUILD_TOOLS}/apksigner" verify "${APK_OUT}"
echo "APK_OK=${APK_OUT}"
