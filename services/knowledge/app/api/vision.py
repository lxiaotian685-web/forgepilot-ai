from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from app.api.context import RequestContext, get_request_context
from app.config import max_image_bytes
from app.core.upload import safe_filename
from app.deps import get_vision
from app.schemas.vision import VisionExtractionResponse
from app.vision.base import (
    BaseVisionExtractor,
    VisionDisabledError,
    VisionError,
    VisionUnavailableError,
)

router = APIRouter(prefix="/api/v1/images", tags=["vision"])

ALLOWED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def _image_magic_ok(suffix: str, data: bytes) -> bool:
    if suffix == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix in {".jpg", ".jpeg"}:
        return data.startswith(b"\xff\xd8\xff")
    if suffix == ".webp":
        return (
            len(data) >= 12
            and data[:4] == b"RIFF"
            and data[8:12] == b"WEBP"
        )
    return False


@router.post(
    "/extract-repair-fields",
    response_model=VisionExtractionResponse,
)
def extract_repair_fields(
    file: UploadFile = File(...),
    context: RequestContext = Depends(get_request_context),
    extractor: BaseVisionExtractor = Depends(get_vision),
):
    filename = safe_filename(file.filename or "")
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_IMAGE_SUFFIXES:
        raise HTTPException(
            status_code=415, detail="仅支持 PNG、JPG、JPEG、WEBP 图片"
        )
    limit = max_image_bytes()
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail="图片过大")
    if not data:
        raise HTTPException(status_code=422, detail="图片为空")
    if not _image_magic_ok(suffix, data):
        raise HTTPException(status_code=415, detail="文件内容不是有效的图片")

    try:
        result = extractor.extract(filename, data, file.content_type or "")
    except VisionDisabledError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except VisionUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except VisionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return VisionExtractionResponse(
        status="ok",
        provider=result.provider,
        is_mock=result.is_mock,
        candidates=result.candidates,
        requires_human_confirmation=True,
        notes=result.notes,
    )
