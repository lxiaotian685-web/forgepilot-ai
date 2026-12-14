from __future__ import annotations

import base64
import json
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.schemas.vision import VisionCandidate, VisionExtractionResult
from app.vision.base import BaseVisionExtractor, VisionUnavailableError

_SYSTEM_PROMPT = """\
你是设备铭牌与报警画面识别助手。只提取图片中可见的文字，不要猜测或补全。
只输出一个 JSON 对象，结构如下：
{"equipment_model": "铭牌型号或空字符串", "alarm_code": "报警码或空字符串"}
看不清或未出现时返回空字符串，不要编造。"""


class _VisionPayload(BaseModel):
    equipment_model: str = Field(default="", max_length=200)
    alarm_code: str = Field(default="", max_length=200)


class OpenAIVisionExtractor(BaseVisionExtractor):
    name = "openai-vision"
    is_mock = False
    enabled = True

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        *,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
        trust_env: bool = False,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=timeout, trust_env=trust_env
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def extract(
        self, filename: str, data: bytes, content_type: str
    ) -> VisionExtractionResult:
        mime = content_type or _mime_from_filename(filename)
        encoded = base64.b64encode(data).decode("ascii")
        payload = {
            "model": self.model,
            "response_format": {"type": "json_object"},
            "max_tokens": 256,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "请提取铭牌型号和报警码。"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:{mime};base64,{encoded}"
                            },
                        },
                    ],
                },
            ],
        }
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise VisionUnavailableError("图片识别服务调用超时") from exc
        except httpx.HTTPError as exc:
            raise VisionUnavailableError("图片识别服务调用失败") from exc

        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise VisionUnavailableError("图片识别服务响应格式不正确") from exc

        parsed = self._parse(content)
        candidates: list[VisionCandidate] = []
        for field_name in ("equipment_model", "alarm_code"):
            value = getattr(parsed, field_name).strip()
            if value:
                candidates.append(
                    VisionCandidate(
                        field=field_name,
                        value=value,
                        source=f"vision:{self.model}",
                        requires_confirmation=True,
                    )
                )
        return VisionExtractionResult(
            provider=self.name,
            is_mock=False,
            candidates=candidates,
            notes="图片识别结果仅作为候选字段，必须人工确认后才能使用。",
        )

    @staticmethod
    def _parse(content: object) -> _VisionPayload:
        if not isinstance(content, str) or not content.strip():
            raise VisionUnavailableError("图片识别服务返回内容为空")
        text = content.strip()
        if text.startswith("```"):
            parts = text.split("```")
            if len(parts) >= 2:
                text = parts[1].strip()
                if text.lower().startswith("json"):
                    text = text[4:].strip()
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, TypeError) as exc:
            raise VisionUnavailableError(
                "图片识别服务输出不是合法 JSON"
            ) from exc
        try:
            return _VisionPayload.model_validate(payload)
        except ValidationError as exc:
            raise VisionUnavailableError(
                "图片识别服务输出不符合 schema"
            ) from exc


def _mime_from_filename(filename: str) -> str:
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    mapping: dict[str, Literal["image/png", "image/jpeg", "image/webp"]] = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
    }
    return mapping.get(suffix, "application/octet-stream")
