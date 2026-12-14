from __future__ import annotations

import os

from app.config import env_bool, is_production
from app.vision.base import BaseVisionExtractor
from app.vision.extractors import DisabledVisionExtractor, MockVisionExtractor
from app.vision.openai import OpenAIVisionExtractor


def build_vision_extractor() -> BaseVisionExtractor:
    provider = os.getenv("VISION_PROVIDER", "disabled").strip().lower()
    if provider in {"", "disabled", "none", "off"}:
        return DisabledVisionExtractor()
    if provider == "mock":
        if is_production():
            raise ValueError("生产环境不允许 VISION_PROVIDER=mock")
        return MockVisionExtractor()
    if provider == "openai":
        api_key = os.getenv("VISION_API_KEY", "").strip()
        base_url = os.getenv("VISION_BASE_URL", "").strip()
        model = os.getenv("VISION_MODEL", "").strip()
        if not (api_key and base_url and model):
            return DisabledVisionExtractor()
        return OpenAIVisionExtractor(
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout=float(os.getenv("VISION_TIMEOUT", "30")),
            trust_env=env_bool("HTTP_TRUST_ENV", False),
        )
    raise ValueError(f"不支持的 VISION_PROVIDER: {provider}")
