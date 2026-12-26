from fastapi.testclient import TestClient

from app.core.device_provider import DeviceProviderError
from app.deps import rag
from app.llm.mock import UnavailableLLM
from app.main import app

client = TestClient(app)

AIR_CONTENT = "概述\n\n---PAGE---\n\n排气温度过高排查：冷却器、油位。"

REQUIRED_ANSWERS = [
    {"question_id": "operating_mode", "value": "加载"},
    {"question_id": "measurement_point", "value": "排气端 温度 °C"},
    {"question_id": "symptom_detail", "value": "排气温度持续偏高"},
]


class UnauthorizedDeviceProvider:
    source = "http"

    def get_device(self, device_id, auth=None):
        raise DeviceProviderError("device_unauthorized", "无权访问该设备")

    def close(self):
        pass


def _ingest():
    response = client.post(
        "/api/v1/documents/ingest",
        json={
            "title": "空压机维修规范",
            "equipment_model": "compressor-002",
            "version": "1.0",
            "content": AIR_CONTENT,
        },
    )
    assert response.status_code == 200


def _guided_payload(**overrides):
    payload = {
        "device_id": "AC-07",
        "question": "排气温度过高怎么排查？",
        "equipment_model": "compressor-002",
        "version": "1.0",
    }
    payload.update(overrides)
    return payload


def test_guided_diagnosis_asks_required_questions_first():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided", json=_guided_payload()
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_input"
    assert body["analysis_id"]
    assert body["parent_analysis_id"] is None
    assert body["revision"] == 1
    by_id = {question["id"]: question for question in body["questions"]}
    assert {"operating_mode", "measurement_point", "symptom_detail"} <= set(
        by_id
    )
    for key in ("operating_mode", "measurement_point", "symptom_detail"):
        question = by_id[key]
        assert question["required"] is True
        assert question["reason"]
        assert question["answer_type"]
    assert by_id["operating_mode"]["answer_type"] == "single_choice"
    assert by_id["operating_mode"]["options"]
    assert "recent_maintenance" in by_id
    assert by_id["recent_maintenance"]["required"] is False
    assert all(
        statement["type"] != "fact" for statement in body["statements"]
    )


def test_guided_diagnosis_returns_stable_question_ids():
    _ingest()
    first = client.post(
        "/api/v1/diagnosis/guided", json=_guided_payload()
    ).json()
    second = client.post(
        "/api/v1/diagnosis/guided", json=_guided_payload()
    ).json()

    assert [q["id"] for q in first["questions"]] == [
        q["id"] for q in second["questions"]
    ]
    assert first["analysis_id"] != second["analysis_id"]


def test_preliminary_analysis_does_not_block_on_optional_context():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided", json=_guided_payload(preliminary=True)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] != "needs_input"
    assert body["questions"]


def test_guided_diagnosis_produces_analysis_and_version_link():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            answers=REQUIRED_ANSWERS,
            new_measurements=[
                {"name": "temperature", "value": 88.5, "unit": "°C"}
            ],
            parent_analysis_id="analysis-v1",
            revision=2,
        ),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["analysis_id"]
    assert body["parent_analysis_id"] == "analysis-v1"
    assert body["revision"] == 2
    assert body["sources"]
    assert body["evidence_snapshot"] == body["sources"]
    assert {s["equipment_model"] for s in body["sources"]} == {
        "compressor-002"
    }
    source_ids = {source["id"] for source in body["sources"]}
    facts = [
        statement
        for statement in body["statements"]
        if statement["type"] == "fact"
    ]
    assert facts
    for fact in facts:
        assert fact["source_ids"]
        assert set(fact["source_ids"]) <= source_ids
    snapshot = body["input_snapshot"]
    assert snapshot["answers"]["operating_mode"] == "加载"
    assert snapshot["new_measurements"][0]["name"] == "temperature"
    assert all(
        "88.5" not in fact["text"] for fact in facts
    )


def test_guided_diagnosis_rejects_unknown_question_id():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            answers=[{"question_id": "not_a_question", "value": "x"}]
        ),
    )

    assert response.status_code == 422


def test_guided_diagnosis_rejects_invalid_choice():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            answers=[
                {"question_id": "operating_mode", "value": "不存在的选项"}
            ]
        ),
    )

    assert response.status_code == 422


def test_guided_diagnosis_returns_needs_verification_without_evidence():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            question="锅炉汽包水位如何调节？",
            answers=[
                {"question_id": "operating_mode", "value": "加载"},
                {"question_id": "measurement_point", "value": "测点A"},
                {
                    "question_id": "symptom_detail",
                    "value": "人工补充说明",
                },
            ],
        ),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_verification"
    assert body["sources"] == []
    assert any(
        question["id"] == "missing_evidence"
        for question in body["questions"]
    )


def test_guided_answers_returned_questions_and_resubmits():
    _ingest()
    first = client.post(
        "/api/v1/diagnosis/guided", json=_guided_payload()
    )
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "needs_input"

    answers = []
    for question in body["questions"]:
        if not question["required"]:
            continue
        if question["answer_type"] == "single_choice":
            value = (
                "加载"
                if "加载" in question["options"]
                else question["options"][0]
            )
        else:
            value = "排气端 温度 °C"
        answers.append({"question_id": question["id"], "value": value})
    assert len(answers) == 3

    second = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(answers=answers),
    )

    assert second.status_code == 200
    result = second.json()
    assert result["status"] == "ok"
    assert result["sources"]
    assert {
        answer["question_id"] for answer in result["answered_questions"]
    } == {answer["question_id"] for answer in answers}


def test_guided_accepts_missing_evidence_answer_and_resubmits():
    _ingest()
    question = "锅炉汽包水位如何调节？"
    first = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(question=question, answers=REQUIRED_ANSWERS),
    )
    assert first.status_code == 200
    body = first.json()
    assert body["status"] == "needs_verification"
    missing = [
        item for item in body["questions"]
        if item["id"] == "missing_evidence"
    ]
    assert missing
    assert missing[0]["answer_type"] == "text"
    assert missing[0]["required"] is False

    second = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            question=question,
            answers=REQUIRED_ANSWERS
            + [
                {
                    "question_id": "missing_evidence",
                    "value": "已补充现场维修资料说明",
                }
            ],
        ),
    )

    assert second.status_code == 200
    result = second.json()
    assert result["status"] == "needs_verification"
    assert (
        result["input_snapshot"]["answers"]["missing_evidence"]
        == "已补充现场维修资料说明"
    )


def test_guided_continues_analysis_after_evidence_added():
    first = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(answers=REQUIRED_ANSWERS),
    )
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["status"] == "needs_verification"
    assert any(
        item["id"] == "missing_evidence"
        for item in first_body["questions"]
    )

    ingest = client.post(
        "/api/v1/documents/ingest",
        json={
            "title": "空压机维修规范",
            "equipment_model": "compressor-002",
            "version": "1.0",
            "content": AIR_CONTENT,
        },
    )
    assert ingest.status_code == 200

    second = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            answers=REQUIRED_ANSWERS
            + [
                {
                    "question_id": "missing_evidence",
                    "value": "已上传空压机维修规范",
                }
            ],
            parent_analysis_id=first_body["analysis_id"],
            revision=2,
        ),
    )

    assert second.status_code == 200
    result = second.json()
    assert result["status"] == "ok"
    assert result["parent_analysis_id"] == first_body["analysis_id"]
    assert result["revision"] == 2
    assert result["sources"]
    assert any(
        source["title"] == "空压机维修规范"
        for source in result["sources"]
    )


def test_guided_diagnosis_propagates_device_error():
    response = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(device_id="UNKNOWN-99"),
    )

    assert response.status_code == 404
    body = response.json()
    assert body["status"] == "device_not_found"


def test_guided_diagnosis_unauthorized_device():
    _ingest()
    original = rag.device_provider
    rag.device_provider = UnauthorizedDeviceProvider()
    try:
        response = client.post(
            "/api/v1/diagnosis/guided",
            json=_guided_payload(answers=REQUIRED_ANSWERS),
        )
    finally:
        rag.device_provider = original

    assert response.status_code == 403
    body = response.json()
    assert body["status"] == "device_unauthorized"


def test_guided_diagnosis_model_unavailable_keeps_evidence():
    _ingest()
    original = rag.llm
    rag.llm = UnavailableLLM()
    try:
        response = client.post(
            "/api/v1/diagnosis/guided",
            json=_guided_payload(answers=REQUIRED_ANSWERS),
        )
    finally:
        rag.llm = original

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "model_unavailable"
    assert body["sources"]


def test_guided_diagnosis_accepts_provided_context_fields():
    _ingest()
    response = client.post(
        "/api/v1/diagnosis/guided",
        json=_guided_payload(
            operating_mode="加载",
            measurement_point="排气端 温度 °C",
            answers=[
                {
                    "question_id": "symptom_detail",
                    "value": "排气温度持续偏高",
                }
            ],
        ),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
