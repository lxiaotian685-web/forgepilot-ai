from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api import work_orders
from app.models import AuditLog, MaintenanceRecord, WorkOrder

ORDERS = "/api/v1/work-orders"
TECH = {"X-User-Id": "tech@example.com"}
MANAGER = {"X-User-Id": "manager@example.com"}
VIEWER = {"X-User-Id": "viewer@example.com"}
OTHER = {"X-Organization-Id": "northwind-org", "X-User-Id": "other@example.com"}
CHECK = {"name": "驱动端振动"}
RESULT = {
    **CHECK,
    "result": "已复测",
    "measuredValue": 3.2,
    "unit": "mm/s",
    "attachmentRefs": ["ATT-AC07-01"],
}


def create_order(api, owner="tech@example.com"):
    client, ids, _ = api
    response = client.post(
        ORDERS,
        headers=MANAGER,
        json={
            "title": "复核测点",
            "deviceId": "AC-07",
            "ownerId": str(ids["users"][owner]),
            "verificationItems": [CHECK],
        },
    )
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["verificationItems"] == [{**CHECK, "attachmentRefs": []}]
    assert not order["archived"] and order["archivedAt"] is None
    return order["id"]


def patch(client, code, body, headers=TECH, expected=200):
    response = client.patch(f"{ORDERS}/{code}", json=body, headers=headers)
    assert response.status_code == expected, response.text
    return response.json()


def events(api, code, action):
    _, _, session_factory = api
    with session_factory() as session:
        return session.scalars(
            select(AuditLog)
            .join(WorkOrder, WorkOrder.id == AuditLog.entity_id)
            .where(WorkOrder.code == code, AuditLog.action == action)
        ).all()


def test_return_resubmit_complete_archive_and_preserve_history(api):
    client, _, _ = api
    code = create_order(api)
    patch(client, code, {"status": "processing"})
    saved = patch(client, code, {"verificationItems": [RESULT]})
    assert saved["verificationItems"] == [RESULT]
    patch(client, code, {"status": "待验收"})
    patch(client, code, {"status": "处理中"}, MANAGER, 422)
    patch(client, code, {"status": "处理中", "returnReason": "  "}, MANAGER, 422)
    patch(client, code, {"verificationItems": [RESULT]}, TECH, 409)
    returned = patch(
        client, code, {"status": "processing", "returnReason": " 补充复测 "}, MANAGER
    )
    assert returned["returnReason"] == "补充复测"
    assert returned["verificationItems"] == [RESULT]
    assert returned["closedAt"] is None

    revised = {**RESULT, "measuredValue": 0, "result": "复核零点"}
    patch(client, code, {"status": "verifying", "verificationItems": [revised]})
    done = patch(
        client, code, {"status": "completed", "actionTaken": "复核零点"}, MANAGER
    )
    assert done["closedAt"] and done["verificationItems"] == [revised]
    patch(client, code, {"status": "completed"}, MANAGER)
    patch(client, code, {"status": "processing"}, MANAGER, 409)
    patch(client, code, {"verificationItems": [RESULT]}, MANAGER, 409)
    patch(client, code, {"title": "改写历史"}, MANAGER, 409)
    patch(client, code, {"archived": True}, TECH, 403)
    archived = patch(client, code, {"archived": True}, MANAGER)
    assert archived["archived"] and archived["archivedAt"]
    assert archived["closedAt"] == done["closedAt"]
    assert archived["status"] == "已完成"
    assert archived == patch(client, code, {"archived": True}, MANAGER)
    patch(client, code, {"archived": False}, MANAGER, 422)
    history = client.get(
        "/api/v1/maintenance-records", params={"workOrderId": code}, headers=VIEWER
    ).json()
    assert history["total"] == 1
    assert history["items"][0]["actionTaken"] == "复核零点"
    assert len(events(api, code, "work_order.submit")) == 2
    (returned_event,) = events(api, code, "work_order.return")
    assert returned_event.before["status"] == "verifying"
    assert returned_event.after["returnReason"] == "补充复测"
    assert returned_event.after["verificationItems"] == [RESULT]
    (complete_event,) = events(api, code, "work_order.complete")
    assert complete_event.after["verificationItems"] == [revised]
    (archive_event,) = events(api, code, "work_order.archive")
    assert archive_event.before["archivedAt"] is None
    assert archive_event.after["archivedAt"] == archived["archivedAt"]


def test_assignee_permissions_and_org_scope(api):
    client, _, _ = api
    code = create_order(api)
    patch(client, code, {"status": "processing"}, VIEWER, 403)
    patch(client, code, {"status": "processing"}, OTHER, 404)
    unassigned = create_order(api, owner="manager@example.com")
    patch(client, unassigned, {"verificationItems": [RESULT]}, TECH, 403)
    patch(client, code, {"status": "processing", "verificationItems": [RESULT]})
    patch(client, code, {"status": "verifying"})
    for body in (
        {"status": "processing"},
        {"status": "processing", "returnReason": "补充"},
        {"status": "completed", "actionTaken": "复测"},
        {"archived": True},
        {"status": "cancelled", "cancelReason": "误建"},
    ):
        patch(client, code, body, TECH, 403)
    assert client.get(ORDERS, headers=OTHER, params={"q": code}).json()["total"] == 0
    assert not events(api, code, "work_order.return")


def test_incomplete_results_cannot_be_removed_or_submitted(api):
    client, _, _ = api
    code = create_order(api)
    bad = patch(
        client, code, {"status": "completed", "actionTaken": "跳步"}, MANAGER, 409
    )
    assert bad["error"]["code"] == "INVALID_TRANSITION"
    patch(client, code, {"archived": True}, MANAGER, 409)
    patch(client, code, {"status": "processing"})
    patch(client, code, {"status": "verifying"}, TECH, 422)
    for items in (None, [], [CHECK], [{**RESULT, "name": "别的测点"}], [RESULT, CHECK]):
        body = {"status": "verifying", "verificationItems": items}
        patch(client, code, body, TECH, 422)
    assert not events(api, code, "work_order.submit")
    patch(client, code, {"status": "verifying", "verificationItems": [RESULT]})
    patch(client, code, {"status": "completed", "actionTaken": "   "}, MANAGER, 422)


def test_measurement_and_attachment_validation(api):
    client, _, _ = api
    code = create_order(api)
    patch(client, code, {"status": "processing"})
    for invalid in (
        {"result": " "},
        {"measuredValue": 4},
        {"unit": "mm/s"},
        {"measuredValue": True, "unit": "°C"},
        {"measuredValue": "NaN", "unit": "°C"},
        {"attachmentRefs": ["ATT-42", "ATT-42"]},
        {"attachmentRefs": ["https://example.invalid/a?token=test-value"]},
        {"attachmentRefs": ["../private.txt"]},
        {"attachmentRefs": ["ATT-123?secret=test-value"]},
        {"attachmentRefs": ["data:text/plain;base64,dGVzdA=="]},
        {"attachmentRefs": ["Bearer test-value"]},
        {"attachmentRefs": [f"ATT-{n}" for n in range(9)]},
        {"attachmentUrl": "https://example.invalid/a?token=test-value"},
    ):
        body = {"verificationItems": [{**CHECK, **invalid}]}
        error = patch(client, code, body, TECH, 422)
        assert error["error"]["code"] == "VALIDATION_ERROR"
        assert "test-value" not in str(error)
        assert "dGVzdA==" not in str(error)
    assert all(
        "test-value" not in str(a.after) for a in events(api, code, "work_order.update")
    )


def test_cancel_with_reason_and_filter_archives(api):
    client, _, _ = api
    code = create_order(api)
    patch(client, code, {"cancelReason": "误建"}, MANAGER, 422)
    patch(client, code, {"status": "cancelled", "cancelReason": "  "}, MANAGER, 422)
    cancel = patch(
        client, code, {"status": "已取消", "cancelReason": " 误建 "}, MANAGER
    )
    assert cancel["cancelReason"] == "误建" and cancel["closedAt"]
    patch(client, code, {"status": "processing"}, MANAGER, 409)
    patch(client, code, {"archived": True, "title": "改名"}, MANAGER, 422)
    patch(client, code, {"archived": True}, MANAGER)
    patch(client, code, {"cancelReason": "改写"}, MANAGER, 409)
    for extra, count in (({}, 1), ({"archived": True}, 1), ({"archived": False}, 0)):
        params = {"q": code, "status": "cancelled", **extra}
        page = client.get(ORDERS, headers=VIEWER, params=params).json()
        assert page["total"] == count
        if count:
            assert page["items"][0]["cancelReason"] == "误建"
            assert page["items"][0]["archived"]
    assert (
        client.get(ORDERS, headers=OTHER, params={"archived": True, "q": code}).json()[
            "total"
        ]
        == 0
    )
    (cancel_event,) = events(api, code, "work_order.cancel")
    assert cancel_event.after["cancelReason"] == "误建"
    assert (
        client.get(
            "/api/v1/maintenance-records", params={"workOrderId": code}, headers=MANAGER
        ).json()["total"]
        == 0
    )


def test_legacy_manager_can_return_unstructured_order_without_invented_reason(api):
    client, _, _ = api
    order = patch(client, "WO-20250518-02", {"status": "处理中"}, MANAGER)
    assert order["status"] == "处理中"
    assert order["returnReason"] is None


def test_acceptance_audit_failure_rolls_back_every_write(api, monkeypatch):
    client, _, factory = api
    code = create_order(api)
    patch(client, code, {"status": "processing"})
    patch(client, code, {"status": "verifying", "verificationItems": [RESULT]})
    original = work_orders.write_audit

    def fail_after_history(db, **kwargs):
        original(db, **kwargs)
        if kwargs["action"] == "maintenance_record.create":
            db.flush()
            raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(work_orders, "write_audit", fail_after_history)
    with pytest.raises(RuntimeError, match="simulated audit failure"):
        patch(client, code, {"status": "completed", "actionTaken": "复测"}, MANAGER)
    with factory() as db:
        order = db.scalar(select(WorkOrder).where(WorkOrder.code == code))
        assert order.status == "verifying" and order.closed_at is None
        assert order.verification_items == [RESULT]
        assert (
            db.scalar(
                select(MaintenanceRecord.id).where(
                    MaintenanceRecord.work_order_id == order.id
                )
            )
            is None
        )
    assert not events(api, code, "work_order.complete")
