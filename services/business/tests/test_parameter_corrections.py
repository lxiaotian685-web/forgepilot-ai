from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.api import deps, device_parameters
from app.models import AuditLog, DeviceParameter
from app.services.device_query import get_device_facts
from tests.test_batch_inspection import counts, payload
from tests.test_device_parameters import auth

PATH = "/api/v1/devices/AC-07/parameters"
FIX = {"value": 3.6, "reason": "  复核原始记录  "}


@pytest.fixture()
def reading(api):
    client, ids, _ = api
    result = client.post(PATH + "/batch", headers=auth(ids), json=payload())
    assert result.status_code == 201, result.text
    return result.json()["items"][0]


def path_for(reading):
    return f"{PATH}/{reading['id']}/corrections"


def test_correct_twice_and_read_audit_trail(api, reading):
    client, ids, factory = api
    path = path_for(reading)
    initial = counts(factory)
    tech = auth(ids, user="tech@example.com")
    manager = auth(ids, user="manager@example.com")
    first = client.post(path, headers=tech, json=FIX)
    assert first.status_code == 200, first.text
    corrected = first.json()
    assert corrected["value"] == 3.6
    assert corrected["originalValue"] == 3.2
    assert corrected["correctionReason"] == "复核原始记录"
    assert corrected["correctedBy"] == str(ids["users"]["tech@example.com"])
    assert corrected["correctedAt"]
    assert corrected["correctionCount"] == 1
    for key in ("id", "name", "unit", "source", "sourceRef", "recordedAt", "createdAt"):
        assert corrected[key] == reading[key]
    second = client.post(path, headers=manager, json={"value": 3.4, "reason": "校对"})
    assert second.status_code == 200
    assert second.json()["originalValue"] == 3.2
    assert second.json()["correctionCount"] == 2
    assert second.json()["correctionReason"] == "校对"
    assert counts(factory) == (initial[0], initial[1] + 2)
    history = client.get(path, headers=manager).json()
    assert history["total"] == 2
    latest, prior = history["items"]
    assert latest["before"]["value"] == prior["after"]["value"] == 3.6
    assert latest["after"]["value"] == 3.4
    assert prior["before"]["value"] == 3.2
    assert prior["reason"] == "复核原始记录"
    assert latest["correctedBy"] == str(ids["users"]["manager@example.com"])
    assert client.get(path + "?page=2&pageSize=1", headers=manager).json()["items"] == [
        prior
    ]
    audit = client.get(
        "/api/v1/audit-events",
        headers=manager,
        params={
            "entityType": "device_parameter",
            "entityId": reading["id"],
            "action": "device_parameter.correct",
        },
    ).json()
    assert {e["id"] for e in audit["items"]} == {e["id"] for e in history["items"]}
    # A retry cannot overwrite the corrected item or partially save a new metric.
    retry = payload()
    retry["items"].insert(0, {"name": "extra", "value": 4})
    retry["recordedAt"] = "2026-11-11T06:30:00Z"
    assert client.post(PATH + "/batch", headers=tech, json=retry).status_code == 409
    assert counts(factory) == (initial[0], initial[1] + 2)


def test_patch_value_history_keeps_legacy_clients_and_ignores_metadata(api, reading):
    client, ids, _ = api
    path = path_for(reading)
    update = path.removesuffix("/corrections")
    headers = auth(ids)
    previous = client.patch(update, json={"value": 5}, headers=headers)
    assert previous.status_code == 200
    assert previous.json()["originalValue"] == 3.2
    assert previous.json()["correctionReason"] is None
    assert (
        client.patch(update, json={"sourceRef": "复核"}, headers=headers).status_code
        == 200
    )
    assert client.patch(update, json=FIX, headers=headers).status_code == 200
    assert (
        client.post(
            path, json={"value": 4, "reason": "重核"}, headers=headers
        ).status_code
        == 200
    )
    history = client.get(path, headers=headers).json()
    assert history["total"] == 3
    assert [i["reason"] for i in history["items"]] == ["重核", "复核原始记录", None]
    assert [i["before"]["value"] for i in history["items"]] == [3.6, 5, 3.2]


@pytest.mark.parametrize(
    "bad",
    [
        {"value": 5},
        {"value": 5, "reason": "  "},
        {"reason": "无读数"},
        FIX | {"value": "Infinity"},
        FIX | {"value": "NaN"},
        FIX | {"value": "0.0000001"},
        FIX | {"reason": "a" * 501},
        FIX | {"recordedAt": "2026-11-12T08:00:00Z"},
        FIX | {"source": "manual"},
        FIX | {"unit": "bar"},
        FIX | {"correctedBy": "owner"},
    ],
)
def test_invalid_correction(api, reading, bad):
    client, ids, factory = api
    initial = counts(factory)
    response = client.post(path_for(reading), headers=auth(ids), json=bad)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert counts(factory) == initial


def test_scope_permissions_and_soft_delete(api, reading, monkeypatch):
    client, ids, factory = api
    path = path_for(reading)
    headers = auth(ids)
    initial = counts(factory)
    viewer = auth(ids, user="viewer@example.com")
    assert client.post(path, headers=viewer, json=FIX).status_code == 403
    assert (
        client.get(path, headers=auth(ids, user="tech@example.com")).status_code == 403
    )
    north = auth(ids, org="northwind-org", user="other@example.com")
    for target, identity in [
        (path, north),
        (path.replace("AC-07", "NV-01"), north),
        (path.replace("AC-07", "CNC-04"), headers),
    ]:
        assert client.post(target, headers=identity, json=FIX).status_code == 404
        assert client.get(target, headers=identity).status_code == 404
    with monkeypatch.context() as scoped:
        scoped.setattr(deps, "AUTH_MODE", "token")
        assert client.post(path, headers=headers, json=FIX).status_code == 401
    assert counts(factory) == initial
    assert (
        client.delete(path.removesuffix("/corrections"), headers=headers).status_code
        == 204
    )
    assert client.post(path, headers=headers, json=FIX).status_code == 404
    assert client.get(path, headers=headers).status_code == 404


def test_audit_failure_keeps_original_value(api, reading, monkeypatch):
    client, ids, factory = api
    initial = counts(factory)
    write = device_parameters.write_audit

    def fail(db, **kwargs):
        write(db, **kwargs)
        db.flush()
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(device_parameters, "write_audit", fail)
    with pytest.raises(RuntimeError, match="simulated audit failure"):
        client.post(path_for(reading), headers=auth(ids), json=FIX)
    assert counts(factory) == initial
    with factory() as db:
        assert float(db.get(DeviceParameter, uuid.UUID(reading["id"])).value) == 3.2
        assert (
            db.scalar(
                select(AuditLog).where(AuditLog.action == "device_parameter.correct")
            )
            is None
        )


def test_latest_and_trend_use_corrected_values_at_sampling_time(api, reading):
    client, ids, factory = api
    headers = auth(ids)

    def add(day, **fields):
        response = client.post(
            PATH,
            headers=headers,
            json={
                "name": "vibration",
                "unit": "mm/s",
                "value": day,
                "recordedAt": f"2026-11-{day}T06:30:00Z",
                **fields,
            },
        )
        assert response.status_code == 201
        return response.json()

    newer = add(12)
    inferred = add(13, source="model_inference")
    pending = add(14, isAuthoritative=False)
    for invalid in (inferred, pending):
        assert (
            client.post(path_for(invalid), headers=headers, json=FIX).status_code == 409
        )
    assert (
        client.patch(
            f"{PATH}/{inferred['id']}",
            headers=headers,
            json={
                "source": "manual",
                "isAuthoritative": True,
            },
        ).status_code
        == 409
    )
    path = path_for(reading)
    assert client.post(path, headers=headers, json=FIX).status_code == 200
    assert client.post(path, headers=headers, json=FIX).status_code == 409

    def values(**params):
        query = {"name": "vibration", "from": "2026-11-11T14:30:00+08:00", **params}
        return client.get(PATH, headers=headers, params=query).json()["items"]

    assert [i["value"] for i in values()] == [12, 3.6]
    assert [i["value"] for i in values(latest=True)] == [12]
    assert [i["value"] for i in values(latest=True, source="manual")] == [3.6]
    assert [i["value"] for i in values(includeNonAuthoritative=True)] == [
        14,
        13,
        12,
        3.6,
    ]
    assert [i["value"] for i in values(source="model_inference")] == [13]
    assert client.delete(f"{PATH}/{newer['id']}", headers=headers).status_code == 204
    (latest,) = values(latest=True, includeNonAuthoritative=True)
    assert latest["value"] == 3.6
    assert latest["originalValue"] == 3.2
    assert latest["correctionReason"] == "复核原始记录"
    with factory() as db:
        facts = get_device_facts(db, ids["organizations"]["demo-org"], "AC-07")
        measurements = {item["name"]: item for item in facts["parameters"]}
        assert measurements["vibration"]["value"] == 3.6
        assert measurements["vibration"]["recordedAt"] == reading["recordedAt"]
