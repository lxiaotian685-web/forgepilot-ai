from __future__ import annotations

from abc import ABC, abstractmethod

from app.schemas.vision import VisionExtractionResult


class VisionError(Exception):
    """图片识别适配层错误。"""


class VisionDisabledError(VisionError):
    """图片识别能力未配置或已禁用。"""


class VisionUnavailableError(VisionError):
    """已配置的图片识别服务不可用。"""


class BaseVisionExtractor(ABC):
    name = "unknown"
    is_mock = True
    enabled = False

    @abstractmethod
    def extract(
        self, filename: str, data: bytes, content_type: str
    ) -> VisionExtractionResult:
        raise NotImplementedError

    def close(self) -> None:
        pass
