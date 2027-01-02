"""Pruebas reales del esqueleto Android (Java plano + NDK C11 arm64-v8a).

Decisión de proyecto (Regla 5): cuando el Android SDK y NDK están disponibles
en el entorno, la prueba compila un APK arm64-v8a real y firmado offline y
verifica su manifiesto (minSdk=26, targetSdk=28), su firma apksigner, el DEX y
el ELF AArch64 libcaronte_android.so sin dependencias externas.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import zipfile

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_ANDROID_DIR = _ROOT / "android"
_BUILD_SCRIPT = _ANDROID_DIR / "scripts" / "build_apk_offline.sh"


def test_android_skeleton_files_and_target_sdk_config() -> None:
    app_gradle = (_ANDROID_DIR / "app" / "build.gradle").read_text(encoding="utf-8")
    manifest = (_ANDROID_DIR / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    cmake = (_ANDROID_DIR / "app" / "src" / "main" / "cpp" / "CMakeLists.txt").read_text(encoding="utf-8")

    assert "minSdk 26" in app_gradle
    assert "targetSdk 28" in app_gradle
    assert "arm64-v8a" in app_gradle
    assert "kotlin-android" not in app_gradle
    assert "kotlin-stdlib" not in app_gradle
    assert "android:glEsVersion=\"0x00030000\"" in manifest
    assert "REQUEST_INSTALL_PACKAGES" in manifest
    assert "caronte_gles.c" in cmake
    assert "caronte_pica_cmd.c" in cmake
    assert "-Werror" in cmake


def test_android_builds_signed_arm64_apk_with_valid_elf_and_manifest(tmp_path: Path) -> None:
    sdk_dir = Path(os.environ.get("ANDROID_HOME", "/opt/android-sdk"))
    ndk_dir = Path(os.environ.get("ANDROID_NDK_HOME", str(sdk_dir / "ndk" / "27.3.13750724")))
    build_tools = sdk_dir / "build-tools" / "35.0.0"
    if not (sdk_dir.exists() and ndk_dir.exists() and build_tools.exists()):
        pytest.skip("Android SDK/NDK no instalado en este host")

    out_dir = tmp_path / "apk_out"
    res = subprocess.run(
        ["bash", str(_BUILD_SCRIPT), str(out_dir)],
        cwd=str(_ROOT),
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr

    apk_path = out_dir / "caronte-debug-arm64.apk"
    assert apk_path.is_file()
    assert apk_path.stat().st_size > 16_000

    with zipfile.ZipFile(apk_path, "r") as zf:
        names = set(zf.namelist())
        assert "AndroidManifest.xml" in names
        assert "classes.dex" in names
        assert "lib/arm64-v8a/libcaronte_android.so" in names
        so_bytes = zf.read("lib/arm64-v8a/libcaronte_android.so")

    so_path = tmp_path / "libcaronte_android.so"
    so_path.write_bytes(so_bytes)

    hdr = subprocess.run(["readelf", "-h", str(so_path)], capture_output=True, text=True, check=True)
    assert "ELF64" in hdr.stdout
    assert "AArch64" in hdr.stdout

    dyn = subprocess.run(["readelf", "-d", str(so_path)], capture_output=True, text=True, check=True)
    for lib_name in ("libEGL.so", "libGLESv3.so", "libandroid.so", "liblog.so", "libc.so"):
        assert lib_name in dyn.stdout

    syms = subprocess.run(["nm", "-D", str(so_path)], capture_output=True, text=True, check=True)
    for fn in (
        "Java_dev_caronte_CaronteNative_nativeCreate",
        "Java_dev_caronte_CaronteNative_nativeDestroy",
        "Java_dev_caronte_CaronteNative_nativeSurfaceChanged",
        "Java_dev_caronte_CaronteNative_nativeSurfaceDestroyed",
        "Java_dev_caronte_CaronteNative_nativeRenderFrame",
        "Java_dev_caronte_CaronteNative_nativeSetInput",
        "Java_dev_caronte_CaronteNative_nativeGetRendererInfo",
    ):
        assert fn in syms.stdout

    badging = subprocess.run(
        [str(build_tools / "aapt2"), "dump", "badging", str(apk_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "name='dev.caronte'" in badging.stdout
    assert "minSdkVersion:'26'" in badging.stdout
    assert "targetSdkVersion:'28'" in badging.stdout
    assert "arm64-v8a" in badging.stdout


def test_android_custom_keystore_and_version_override(tmp_path: Path) -> None:
    sdk_dir = Path(os.environ.get("ANDROID_HOME", "/opt/android-sdk"))
    ndk_dir = Path(os.environ.get("ANDROID_NDK_HOME", str(sdk_dir / "ndk" / "27.3.13750724")))
    build_tools = sdk_dir / "build-tools" / "35.0.0"
    if not (sdk_dir.exists() and ndk_dir.exists() and build_tools.exists()):
        pytest.skip("Android SDK/NDK no instalado en este host")

    ks_path = tmp_path / "custom_release.keystore"
    subprocess.run(
        [
            "keytool",
            "-genkeypair",
            "-noprompt",
            "-keystore",
            str(ks_path),
            "-storepass",
            "secret123",
            "-keypass",
            "secret123",
            "-alias",
            "caronte_rel",
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            "365",
            "-dname",
            "CN=Caronte Release Test,O=Caronte,C=CL",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    out_dir = tmp_path / "rel_out"
    env = os.environ.copy()
    env.update(
        {
            "CARONTE_KEYSTORE": str(ks_path),
            "CARONTE_KEYSTORE_PASS": "secret123",
            "CARONTE_KEY_ALIAS": "caronte_rel",
            "CARONTE_KEY_PASS": "secret123",
            "CARONTE_VERSION_NAME": "0.9.5",
            "CARONTE_VERSION_CODE": "42",
            "CARONTE_APK_NAME": "caronte-release-0.9.5.apk",
        }
    )
    res = subprocess.run(
        ["bash", str(_BUILD_SCRIPT), str(out_dir)],
        cwd=str(_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr

    apk_path = out_dir / "caronte-release-0.9.5.apk"
    assert apk_path.is_file()

    verify = subprocess.run(
        [str(build_tools / "apksigner"), "verify", "--print-certs", str(apk_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Caronte Release Test" in verify.stdout

    badging = subprocess.run(
        [str(build_tools / "aapt2"), "dump", "badging", str(apk_path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "versionCode='42'" in badging.stdout
    assert "versionName='0.9.5'" in badging.stdout


def test_github_actions_workflow_structure() -> None:
    wf_path = _ROOT / ".github" / "workflows" / "ci-android.yml"
    req_path = _ROOT / "requirements.txt"
    assert wf_path.is_file()
    assert req_path.is_file()

    wf_text = wf_path.read_text(encoding="utf-8")
    for required in (
        "test-core:",
        "build-android-apk:",
        "tags: ['v*']",
        "workflow_dispatch:",
        "requirements.txt",
        "android/scripts/build_apk_offline.sh",
        "SHA256SUMS.txt",
        "gh release create",
        "ANDROID_KEYSTORE_BASE64",
    ):
        assert required in wf_text

    req_text = req_path.read_text(encoding="utf-8")
    for pkg in ("capstone", "unicorn", "mcp", "pillow", "numpy", "scikit-image", "pytest"):
        assert pkg in req_text

    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return
    parsed = yaml.safe_load(wf_text)
    assert isinstance(parsed, dict)
    assert "jobs" in parsed and "test-core" in parsed["jobs"] and "build-android-apk" in parsed["jobs"]

