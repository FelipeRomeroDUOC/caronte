"""Tests sintéticos para el comparador visual Nivel 2 (caronte/visual_diff.py)."""

from __future__ import annotations

import math

import numpy as np
from PIL import Image
import pytest

from caronte.visual_diff import compare_images


def _write_png(path, array: np.ndarray) -> None:
    Image.fromarray(array, mode="RGB").save(path)


def test_identical_images_pass_with_perfect_scores(tmp_path) -> None:
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :, 0] = 60
    img[:, :, 1] = 120
    img[:, :, 2] = 180

    ref = tmp_path / "ref.png"
    cand = tmp_path / "cand.png"
    _write_png(ref, img)
    _write_png(cand, img)

    result = compare_images(ref, cand)
    assert result.ssim == 1.0
    assert math.isinf(result.psnr_db)
    assert result.changed_pixel_ratio == 0.0
    assert result.width == 100 and result.height == 100
    assert result.passed is True


def test_detects_missing_region_fails_and_writes_diff_map(tmp_path) -> None:
    base = np.full((100, 100, 3), 20, dtype=np.uint8)
    with_square = base.copy()
    # Cuadrado exacto de 10x10 = 100 de 10,000 píxeles (1%).
    with_square[10:20, 30:40] = (255, 255, 255)

    ref = tmp_path / "ref.png"
    cand = tmp_path / "cand.png"
    diff_map = tmp_path / "diff.png"
    _write_png(ref, with_square)
    _write_png(cand, base)

    result = compare_images(ref, cand, diff_map_path=diff_map, min_ssim=0.995, min_psnr_db=40.0)
    assert result.passed is False
    assert result.changed_pixel_ratio == pytest.approx(0.01)
    assert diff_map.exists()

    diff_arr = np.asarray(Image.open(diff_map).convert("RGB"))
    # Dentro del cuadrado debe resaltarse en rojo; fuera debe permanecer negro.
    assert diff_arr[15, 35, 0] > 100
    assert tuple(diff_arr[0, 0]) == (0, 0, 0)


def test_minor_rounding_noise_passes_tolerance_check(tmp_path) -> None:
    rng = np.random.default_rng(42)
    base = rng.integers(10, 240, size=(80, 80, 3), dtype=np.uint8)
    noise = rng.integers(-1, 2, size=(80, 80, 3), dtype=np.int16)
    noisy = np.clip(base.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    ref = tmp_path / "ref.png"
    cand = tmp_path / "cand.png"
    _write_png(ref, base)
    _write_png(cand, noisy)

    result = compare_images(ref, cand, min_ssim=0.95, min_psnr_db=30.0, pixel_tolerance=2)
    assert result.changed_pixel_ratio == 0.0
    assert result.ssim >= 0.95
    assert result.psnr_db >= 30.0
    assert result.passed is True


def test_rejects_mismatched_dimensions(tmp_path) -> None:
    ref = tmp_path / "ref.png"
    cand = tmp_path / "cand.png"
    _write_png(ref, np.zeros((64, 64, 3), dtype=np.uint8))
    _write_png(cand, np.zeros((64, 32, 3), dtype=np.uint8))

    with pytest.raises(ValueError, match="dimensiones"):
        compare_images(ref, cand)
