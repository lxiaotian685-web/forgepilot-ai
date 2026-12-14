import httpx
from fastapi.testclient import TestClient

from app.deps import get_vision
from app.main import app
from app.vision import build_vision_extractor
from app.vision.extractors import DisabledVisionExtractor, MockVisionExtractor
from app.vision.openai import OpenAIVisionExtractor

client = TestClient(app)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _override(extractor):
    app.dependency_overrides[get_vision] = lambda: extractor


def _clear():
    app.dependency_overrides.pop(get_vision, None)


def _upload(filename="nameplate.png", data=PNG_BYTES):
    return client.post(
        "/api/v1/images/extract-repair-fields",
        files={"file": (filename, data, "image/png")},
        headers={"X-Organization-Id": "demo-org"},
    )


def test_vision_disabled_by_default():
    _clear()
    response = _upload()

    assert response.status_code == 503
    assert "禁用" in response.json()["detail"]


def test_vision_mock_returns_candidates_requiring_confirmation():
    _override(MockVisionExtractor())
    try:
        response = _upload()
    finally:
        _clear()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["is_mock"] is True
    assert body["requires_human_confirmation"] is True
    fields = {item["field"] for item in body["candidates"]}
    assert fields == {"equipment_model", "alarm_code"}
    for candidate in body["candidates"]:
        assert candidate["value"]
        assert candidate["source"]
        assert candidate["requires_confirmation"] is True


def test_vision_rejects_unsupported_extension():
    response = _upload(filename="nameplate.gif", data=b"GIF89a")

    assert response.status_code == 415


def test_vision_rejects_invalid_image_content():
    response = _upload(
        filename="nameplate.png", data=b"not an image"
    )

    assert response.status_code == 415


def test_vision_rejects_empty_file():
    response = _upload(filename="nameplate.png", data=b"")

    assert response.status_code == 422


def test_vision_rejects_oversized_image(monkeypatch):
    monkeypatch.setenv("MAX_IMAGE_BYTES", "8")
    response = _upload()

    assert response.status_code == 413


def test_vision_requires_auth_when_enabled(monkeypatch):
    _clear()
    monkeypatch.setenv("C_REQUIRE_AUTH", "true")
    response = client.post(
        "/api/v1/images/extract-repair-fields",
        files={"file": ("nameplate.png", PNG_BYTES, "image/png")},
    )

    assert response.status_code == 401


def test_vision_factory_disabled_when_not_configured(monkeypatch):
    monkeypatch.setenv("VISION_PROVIDER", "openai")
    monkeypatch.delenv("VISION_API_KEY", raising=False)
    monkeypatch.delenv("VISION_BASE_URL", raising=False)
    monkeypatch.delenv("VISION_MODEL", raising=False)

    assert isinstance(build_vision_extractor(), DisabledVisionExtractor)


def test_openai_vision_extractor_parses_candidates():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"equipment_model": "GX11",'
                                ' "alarm_code": "A-101", "extra": "ignored"}'
                            )
                        }
                    }
                ]
            },
        )

    extractor = OpenAIVisionExtractor(
        api_key="k",
        base_url="http://vision.test",
        model="vision-model",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    result = extractor.extract("nameplate.png", PNG_BYTES, "image/png")

    assert result.is_mock is False
    assert {item.field for item in result.candidates} == {
        "equipment_model",
        "alarm_code",
    }
    for candidate in result.candidates:
        assert candidate.requires_confirmation is True
        assert candidate.source == "vision:vision-model"
