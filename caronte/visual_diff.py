"""Comparador visual determinista (Nivel 2) usando SSIM, PSNR y mapa de diferencias.

Decisión de proyecto: antes de involucrar a un agente visual (Nivel 3) para
diagnosticar errores gráficos, Caronte filtra de forma rápida y reproducible
comparando capturas de referencia (Azahar) contra candidatas mediante métricas
numéricas (SSIM/PSNR) y una imagen PNG que resalta las zonas con discrepancias.

Regla de honestidad: nunca se reescalan ni recortan en silencio imágenes de
dimensiones distintas; si no coinciden, se lanza ValueError.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path

import numpy as np
from PIL import Image
from skimage.metrics import peak_signal_noise_ratio, structural_similarity


@dataclass(frozen=True)
class VisualDiffResult:
    """Resultado numérico de comparar una captura de referencia contra una candidata."""

    ssim: float
    psnr_db: float
    changed_pixel_ratio: float
    width: int
    height: int
    passed: bool
    diff_map_path: Path | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "ssim": self.ssim,
            "psnr_db": "inf" if math.isinf(self.psnr_db) else self.psnr_db,
            "changed_pixel_ratio": self.changed_pixel_ratio,
            "width": self.width,
            "height": self.height,
            "passed": self.passed,
            "diff_map_path": str(self.diff_map_path) if self.diff_map_path else None,
        }


def _load_rgb_array(path: str | Path) -> np.ndarray:
    with Image.open(path) as img:
        return np.asarray(img.convert("RGB"), dtype=np.uint8)


def _save_diff_map(diff_per_channel: np.ndarray, out_path: Path, pixel_tolerance: int) -> Path:
    """Genera un mapa RGB: negro donde coincide, rojo intenso donde diverge."""
    max_delta = diff_per_channel.max(axis=2)
    mask = max_delta > pixel_tolerance
    # Amplificar diferencias pequeñas para que sean visibles a simple vista o por un VLM.
    heat = np.clip(max_delta.astype(np.float32) * 4.0, 0.0, 255.0).astype(np.uint8)

    canvas = np.zeros_like(diff_per_channel, dtype=np.uint8)
    canvas[:, :, 0] = np.where(mask, np.maximum(heat, 120), 0)
    canvas[:, :, 1] = np.where(mask, (heat // 4), 0)
    canvas[:, :, 2] = np.where(mask, (heat // 4), 0)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(canvas, mode="RGB").save(out_path)
    return out_path


def compare_images(
    reference_path: str | Path,
    candidate_path: str | Path,
    *,
    diff_map_path: str | Path | None = None,
    min_ssim: float = 0.95,
    min_psnr_db: float = 30.0,
    pixel_tolerance: int = 2,
) -> VisualDiffResult:
    """Compara dos capturas PNG y opcionalmente guarda un mapa de diferencias.

    Decisión práctica: tolerar pequeñas variaciones por canal (pixel_tolerance=2)
    evita falsos negativos causados por redondeos mínimos entre distintos drivers
    y GPUs en Android, sin ocultar elementos faltantes ni errores de mezcla.
    """
    if pixel_tolerance < 0:
        raise ValueError("pixel_tolerance debe ser >= 0")

    ref = _load_rgb_array(reference_path)
    cand = _load_rgb_array(candidate_path)
    if ref.shape != cand.shape:
        raise ValueError(
            f"Las dimensiones no coinciden: referencia={ref.shape[1]}x{ref.shape[0]}, "
            f"candidata={cand.shape[1]}x{cand.shape[0]}"
        )

    height, width, _channels = ref.shape
    diff = np.abs(ref.astype(np.int16) - cand.astype(np.int16)).astype(np.uint8)
    changed_mask = diff.max(axis=2) > pixel_tolerance
    changed_ratio = float(changed_mask.sum()) / float(width * height)

    if np.array_equal(ref, cand):
        ssim = 1.0
        psnr_db = math.inf
    else:
        win_size = min(7, height, width)
        if win_size % 2 == 0:
            win_size -= 1
        ssim = float(
            structural_similarity(
                ref,
                cand,
                channel_axis=2,
                data_range=255,
                win_size=win_size,
            )
        )
        psnr_db = float(peak_signal_noise_ratio(ref, cand, data_range=255))

    saved_diff: Path | None = None
    if diff_map_path is not None:
        saved_diff = _save_diff_map(diff, Path(diff_map_path), pixel_tolerance)

    passed = (ssim >= min_ssim) and (psnr_db >= min_psnr_db)
    return VisualDiffResult(
        ssim=ssim,
        psnr_db=psnr_db,
        changed_pixel_ratio=changed_ratio,
        width=width,
        height=height,
        passed=passed,
        diff_map_path=saved_diff,
    )
