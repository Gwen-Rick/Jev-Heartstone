"""Prepare Hearthstone window screenshots for OCR."""

import os

import cv2
import numpy as np

from src.recommendation_config import RecommendationConfig

# 缩放系数集中定义于 config（ocr_preprocess_scale），
# 环境变量 OCR_PREPROCESS_SCALE 可临时覆盖。
_SCALE = float(
    os.environ.get("OCR_PREPROCESS_SCALE")
    or RecommendationConfig().ocr_preprocess_scale
)


def iter_preprocess_recommendation(image: np.ndarray, scale: float = 1.0):
    """Generate OCR candidates lazily, stopping work after a successful one.

    ``scale`` 可以额外补偿客户区的缩放。默认 1.0，使用配置中的预处理倍数。
    """
    factor = _SCALE * float(scale or 1.0)
    # 放大用 LANCZOS4（比 CUBIC 更锐，利于细笔画），降采样用 CUBIC。
    interpolation = cv2.INTER_LANCZOS4 if factor > 1.0 else cv2.INTER_CUBIC
    scaled = cv2.resize(image, None, fx=factor, fy=factor, interpolation=interpolation)
    yield "scaled_color_v1", scaled
    gray = cv2.cvtColor(scaled, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    yield "gray_clahe_v1", clahe
    binary = cv2.inRange(scaled, (105, 105, 105), (255, 255, 255))
    yield "light_text_binary_v1", binary


def preprocess_recommendation(
    image: np.ndarray, scale: float = 1.0
) -> dict[str, np.ndarray]:
    """Compatibility wrapper for callers that require every candidate."""
    return dict(iter_preprocess_recommendation(image, scale))
