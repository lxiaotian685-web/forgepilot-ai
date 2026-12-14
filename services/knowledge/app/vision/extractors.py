from __future__ import annotations

from app.schemas.vision import VisionCandidate, VisionExtractionResult
from app.vision.base import (
    BaseVisionExtractor,
    VisionDisabledError,
    VisionUnavailableError,
)


class DisabledVisionExtractor(BaseVisionExtractor):
    name = "disabled"
    is_mock = True
    enabled = False

    def extract(
        self, filename: str, data: bytes, content_type: str
    ) -> VisionExtractionResult:
        raise VisionDisabledError("图片识别能力未配置或已禁用")


class MockVisionExtractor(BaseVisionExtractor):
    name = "mock-vision"
    is_mock = True
    enabled = True

    def extract(
        self, filename: str, data: bytes, content_type: str
    ) -> VisionExtractionResult:
        return VisionExtractionResult(
            provider=self.name,
            is_mock=True,
            candidates=[
                VisionCandidate(
                    field="equipment_model",
                    value="GX11",
                    source=self.name,
                    requires_confirmation=True,
                ),
                VisionCandidate(
                    field="alarm_code",
                    value="A-101",
                    source=self.name,
                    requires_confirmation=True,
                ),
            ],
            notes="模拟图片识别结果，仅用于联调与测试，必须人工确认。",
        )


__all__ = [
    "DisabledVisionExtractor",
    "MockVisionExtractor",
    "VisionDisabledError",
    "VisionUnavailableError",
]
