from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import RequestContext
from app.api.diagnoses import append_diagnosis_version, dispatch_diagnosis_verification
from app.auth import issue_token
from app.db import Base, create_db_engine
from app.models import AuditLog, Diagnosis, DiagnosisVersion
from app.schemas.requests import DiagnosisConfirm, DiagnosisVersionCreate
from app.seed import seed_demo

BASE = "/api/v1/diagnoses"
LEGACY = f"{BASE}/DIAG-20250518-0938"
FIRST = {
    "deviceId": "AC-07",
    "question": "测点变化，需要补充什么？",
    "conclusion": "缺少现场读数",
    "riskLevel": "high",
    "evidence": {
        "diagnosisContext": {"measuringPoint": "outlet"},
        "sources": [{"id": "manual@1#p5", "page": 5}],
    },
    "analysis": {"status": "pending", "questions": [{"id": "q1"}]},
}
SECOND = {
    "parentVersion": 1,
    "question": "现场复测后有变化吗？",
    "inputs": {"answers": [{"id": "q1", "value": 52, "unit": "°C"}]},
    "evidenceIds": ["manual@2#p6", "sensor-1"],
    "evidence": {"sources": [{"id": "manual@2#p6", "page": 6}]},
    "analysis": {"status": "ok", "statements": [{"type": "pending"}]},
    "conclusion": "需核验测点位置",
    "modelSource": "test-c",
    "confidence": 81.5,
}


def test_append_preserves_rounds_and_updates_projection(api):
    client, ids, sessions = api
    created = client.post(BASE, json=FIRST)
    assert created.status_code == 201
    assert created.json()["version"] == 1
    code = created.json()["id"]
    url = f"{BASE}/{code}/versions"
    first = client.get(f"{url}/1").json()
    assert first["inputs"] == FIRST["evidence"]["diagnosisContext"]
    assert first["evidenceIds"] == ["manual@1#p5"]
    assert first["analysis"] == FIRST["analysis"]
    assert first["parentVersion"] is None
    appended = client.post(url, json=SECOND, headers={"X-User-Id": "tech@example.com"})
    assert appended.status_code == 201
    second = appended.json()
    assert second == client.get(f"{url}/2").json()
    for key, value in SECOND.items():
        assert second[key] == value
    assert second["createdBy"] == str(ids["users"]["tech@example.com"])
    assert second["version"] == 2
    assert second["riskLevelCode"] == "high"
    assert second["diagnosisId"] == code
    assert client.get(f"{url}/1").json() == first
    page = client.get(url, params={"pageSize": 1}).json()
    assert page["total"] == page["totalPages"] == 2
    assert page["items"][0]["version"] == 2
    assert "inputs" not in page["items"][0]
    assert client.get(f"{url}?page=2&pageSize=1").json()["items"][0]["version"] == 1
    assert client.get(f"{url}/3").status_code == 404
    current = client.get(f"{BASE}/{code}").json()
    assert current["version"] == 2
    assert current["question"] == SECOND["question"]
    assert current["conclusion"] == SECOND["conclusion"]
    assert current["evidence"] == SECOND["evidence"]
    assert client.get(BASE, params={"q": code}).json()["items"] == [current]
    with sessions() as db:
        event = db.scalar(
            select(AuditLog).where(AuditLog.action == "diagnosis.version.create")
        )
        assert event.actor_user_id == ids["users"]["tech@example.com"]
        assert event.before == {"version": 1}
        assert event.after == {"code": code, "version": 2}


def test_legacy_round_is_read_only_until_first_append(api):
    client, _, sessions = api
    url = f"{LEGACY}/versions"
    first = client.get(f"{url}/1").json()
    assert first["version"] == 1
    assert first["evidence"] == client.get(LEGACY).json()["evidence"]
    assert first["evidenceIds"] == []
    assert client.get(f"{url}?page=2").json()["items"] == []
    with sessions() as db:
        assert db.scalar(select(DiagnosisVersion.id)) is None
    assert client.post(url, json=SECOND).status_code == 201
    third = client.post(url, json={**SECOND, "parentVersion": 2, "riskLevel": "low"})
    assert third.status_code == 201
    assert third.json()["version"] == 3
    assert client.get(f"{url}/1").json() == first
    assert [row["version"] for row in client.get(url).json()["items"]] == [3, 2, 1]


def test_stale_writers_and_dispatched_or_confirmed_diagnoses_are_rejected(api):
    client, _, _ = api
    url = f"{LEGACY}/versions"
    assert client.post(url, json=SECOND).status_code == 201
    stale = client.post(url, json=SECOND)
    assert stale.status_code == 409
    assert stale.json()["error"]["details"] == {"currentVersion": 2}
    dispatch = f"{LEGACY}/dispatch"
    assert client.post(dispatch, json={"expectedVersion": 1}).status_code == 409
    payload = {"expectedVersion": 2, "verificationItems": [{"name": "测点位置"}]}
    order = client.post(dispatch, json=payload).json()
    assert order["diagnosis"]["version"] == 2
    assert order["workOrder"]["verificationItems"][0]["name"] == "测点位置"
    assert client.post(url, json={**SECOND, "parentVersion": 2}).status_code == 409
    assert client.get(url).json()["total"] == 2
    confirmed = f"{BASE}/DIAG-20250518-0941/versions"
    assert client.post(confirmed, json=SECOND).status_code == 409


def test_history_is_scoped_to_bearer_and_role(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setenv("AUTH_SECRET", "test-version-history-signing-secret")
    monkeypatch.setattr("app.api.deps.AUTH_MODE", "token")
    url = f"{LEGACY}/versions"
    assert client.get(url).status_code == 401
    assert client.get(f"{url}/1").status_code == 401
    assert client.post(url, json=SECOND).status_code == 401

    viewer = issue_token("demo-org", "viewer@example.com")
    headers = {"Authorization": f"Bearer {viewer}", "X-User-Id": "demo@example.com"}
    assert client.get(f"{url}/1", headers=headers).status_code == 200
    assert client.post(url, json=SECOND, headers=headers).status_code == 403
    other = issue_token("northwind-org", "other@example.com")
    foreign = {"Authorization": f"Bearer {other}", "X-Organization-Id": "demo-org"}
    assert client.get(url, headers=foreign).status_code == 404
    assert client.get(f"{url}/1", headers=foreign).status_code == 404
    assert client.post(url, json=SECOND, headers=foreign).status_code == 404


@pytest.mark.parametrize(
    "fields",
    [
        {"parentVersion": 0},
        {"parentVersion": True},
        {"evidenceIds": [" "]},
        {"organizationId": "northwind-org"},
        {"createdBy": "demo@example.com"},
        {"question": " "},
    ],
)
def test_invalid_append_is_not_persisted(api, fields):
    client, _, _ = api
    url = f"{LEGACY}/versions"
    assert client.post(url, json={**SECOND, **fields}).status_code == 422
    assert client.get(url).json()["total"] == 1


def test_append_audit_failure_rolls_back_projection_and_both_versions(api, monkeypatch):
    client, _, sessions = api
    initial = client.get(LEGACY).json()

    def fail_audit(*args, **kwargs):
        raise RuntimeError("audit failure")

    monkeypatch.setattr("app.api.diagnoses.write_audit", fail_audit)
    with pytest.raises(RuntimeError, match="audit failure"):
        client.post(f"{LEGACY}/versions", json=SECOND)
    assert client.get(LEGACY).json() == initial
    with sessions() as db:
        assert db.scalar(select(DiagnosisVersion.id)) is None
        diagnosis = db.scalar(select(Diagnosis).where(Diagnosis.code == initial["id"]))
        assert diagnosis.conclusion == initial["conclusion"]


@pytest.mark.parametrize("competing_action", ["append", "dispatch"])
def test_only_one_writer_can_use_the_same_parent_version(tmp_path, competing_action):
    # The shared in-memory API fixture cannot simulate two independent transactions.
    engine = create_db_engine(f"sqlite+pysqlite:///{tmp_path / 'writers.db'}")
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            ids = seed_demo(db)
        context = RequestContext(
            ids["organizations"]["demo-org"],
            ids["users"]["tech@example.com"],
            "technician",
        )
        barrier = Barrier(2, timeout=10)

        def write(action):
            with Session(engine) as db:
                code = LEGACY.rsplit("/", 1)[-1]
                barrier.wait()
                try:
                    if action == "append":
                        append_diagnosis_version(
                            code, DiagnosisVersionCreate(**SECOND), context, db
                        )
                    else:
                        dispatch_diagnosis_verification(
                            code, DiagnosisConfirm(expected_version=1), context, db
                        )
                except HTTPException as exc:
                    return exc.status_code
                return 200

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(write, ["append", competing_action])) == [200, 409]
    finally:
        engine.dispose()
