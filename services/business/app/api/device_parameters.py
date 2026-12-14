from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.audit import write_audit
from app.api.deps import RequestContext, get_context, require_role
from app.api.errors import api_error
from app.api.labels import PARAMETER_SOURCES
from app.api.serializers import device_parameter_to_dict, iso, page_response
from app.db import get_db, lock_for_update
from app.models import AuditLog, Device, DeviceParameter, utcnow
from app.schemas.requests import (
    DeviceParameterBatchCreate,
    DeviceParameterCorrection,
    DeviceParameterCreate,
    DeviceParameterUpdate,
)
from app.services.device_query import parameter_query

router = APIRouter(prefix="/api/v1/devices", tags=["device-parameters"])


def _get_device(
    db: Session, organization_id: uuid.UUID, code: str
) -> Device | None:
    return db.scalar(
        select(Device).where(
            Device.organization_id == organization_id,
            Device.code == code,
            Device.deleted_at.is_(None),
        )
    )


def _load_parameter(
    db: Session,
    organization_id: uuid.UUID,
    device_id: str,
    parameter_id: uuid.UUID,
    *,
    for_update: bool,
) -> tuple[Device, DeviceParameter]:
    device = _get_device(db, organization_id, device_id)
    if device is None:
        raise api_error(404, "NOT_FOUND", "设备不存在")
    stmt = select(DeviceParameter).where(
        DeviceParameter.id == parameter_id,
        DeviceParameter.organization_id == organization_id,
        DeviceParameter.device_id == device.id,
        DeviceParameter.deleted_at.is_(None),
    )
    parameter = lock_for_update(db, stmt) if for_update else db.scalar(stmt)
    if parameter is None:
        raise api_error(404, "NOT_FOUND", "参数不存在")
    return device, parameter


def _corrections(organization_id: uuid.UUID, ids: list[uuid.UUID]) -> Select:
    # Include legacy PATCH value changes, but not metadata-only edits or annotations.
    return select(AuditLog).where(
        AuditLog.organization_id == organization_id,
        AuditLog.entity_type == "device_parameter",
        AuditLog.entity_id.in_(ids),
        or_(
            AuditLog.action == "device_parameter.correct",
            and_(
                AuditLog.action == "device_parameter.update",
                AuditLog.before["value"].as_float() != AuditLog.after["value"].as_float(),
            ),
        ),
    ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())


def _parameter_items(
    db: Session, device: Device, parameters: list[DeviceParameter]
) -> list[dict]:
    items = {
        p.id: {
            **device_parameter_to_dict(p, device),
            "originalValue": float(p.value),
            "correctionCount": 0,
            "correctionReason": None,
            "correctedBy": None,
            "correctedAt": None,
        }
        for p in parameters
    }
    if items:
        # One audit query per page. The newest change supplies the last correction;
        # the oldest change supplies the original reading, including legacy edits.
        for event in db.scalars(_corrections(device.organization_id, list(items))):
            item = items[event.entity_id]
            if not item["correctionCount"]:
                item["correctionReason"] = event.after.get("reason")
                item["correctedAt"] = iso(event.created_at)
                item["correctedBy"] = str(event.actor_user_id) if event.actor_user_id else None
            item["originalValue"] = event.before["value"]
            item["correctionCount"] += 1
    return list(items.values())


def _validate_source(source: str) -> None:
    if source not in PARAMETER_SOURCES:
        raise api_error(
            422,
            "VALIDATION_ERROR",
            "source 取值不合法",
            {"field": "source", "allowed": sorted(PARAMETER_SOURCES)},
        )


def _duplicate_exists(
    db: Session,
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    name: str,
    recorded_at: datetime,
    exclude_id: uuid.UUID | None = None,
) -> bool:
    stmt = select(DeviceParameter.id).where(
        DeviceParameter.organization_id == organization_id,
        DeviceParameter.device_id == device_id,
        DeviceParameter.name == name,
        DeviceParameter.recorded_at == recorded_at,
        DeviceParameter.deleted_at.is_(None),
    )
    if exclude_id is not None:
        stmt = stmt.where(DeviceParameter.id != exclude_id)
    return db.scalar(stmt) is not None


@router.get("/{device_id}/parameters")
def list_device_parameters(
    device_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100, alias="pageSize"),
    name: str | None = Query(default=None),
    source: str | None = Query(default=None),
    from_time: datetime | None = Query(default=None, alias="from"),
    to_time: datetime | None = Query(default=None, alias="to"),
    latest: bool = Query(default=False),
    include_non_authoritative: bool = Query(False, alias="includeNonAuthoritative"),
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    device = _get_device(db, context.organization_id, device_id)
    if device is None:
        raise api_error(404, "NOT_FOUND", "设备不存在")

    if source:
        _validate_source(source)
    stmt = parameter_query(
        context.organization_id, device.id, latest=latest, name=name, source=source,
        from_time=from_time, to_time=to_time,
        include_non_authoritative=include_non_authoritative or source == "model_inference",
    )
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    rows = db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)).all()
    items = _parameter_items(db, device, rows)
    return page_response(items, page, page_size, total)


@router.post("/{device_id}/parameters", status_code=201)
def create_device_parameter(
    device_id: str,
    payload: DeviceParameterCreate,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    device = _get_device(db, context.organization_id, device_id)
    if device is None:
        raise api_error(404, "NOT_FOUND", "设备不存在")
    _validate_source(payload.source)

    recorded_at = payload.recorded_at or utcnow()
    if _duplicate_exists(
        db,
        context.organization_id,
        device.id,
        payload.name,
        recorded_at,
    ):
        raise api_error(
            409,
            "CONFLICT",
            "同一设备、参数名和采集时间已存在",
            {"name": payload.name, "recordedAt": recorded_at.isoformat()},
        )

    is_authoritative = (
        False
        if payload.source == "model_inference"
        else (
            payload.is_authoritative
            if payload.is_authoritative is not None
            else True
        )
    )
    try:
        parameter = DeviceParameter(
            organization_id=context.organization_id,
            device_id=device.id,
            name=payload.name,
            value=payload.value,
            unit=payload.unit,
            source=payload.source,
            source_ref=payload.source_ref,
            is_authoritative=is_authoritative,
            recorded_at=recorded_at,
            created_by=context.user_id,
            updated_by=context.user_id,
        )
        db.add(parameter)
        db.flush()
        write_audit(
            db,
            organization_id=context.organization_id,
            actor_user_id=context.user_id,
            action="device_parameter.create",
            entity_type="device_parameter",
            entity_id=parameter.id,
            after={
                "deviceId": device.code,
                "name": parameter.name,
                "value": float(parameter.value),
                "unit": parameter.unit,
                "source": parameter.source,
                "isAuthoritative": parameter.is_authoritative,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(parameter)
    return device_parameter_to_dict(parameter, device)


@router.post("/{device_id}/parameters/batch", status_code=201)
def create_inspection_batch(
    device_id: str,
    payload: DeviceParameterBatchCreate,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    device = _get_device(db, context.organization_id, device_id)
    if device is None:
        raise api_error(404, "NOT_FOUND", "设备不存在")

    for item in payload.items:
        if _duplicate_exists(
            db, context.organization_id, device.id, item.name, payload.recorded_at
        ):
            raise api_error(
                409, "CONFLICT", "同一设备、参数名和采集时间已存在，整批未保存",
                {"name": item.name, "recordedAt": payload.recorded_at.isoformat()},
            )

    batch_id = str(uuid.uuid4())
    parameters = []
    try:
        for item in payload.items:
            parameter = DeviceParameter(
                organization_id=context.organization_id,
                device_id=device.id,
                name=item.name,
                value=item.value,
                unit=item.unit,
                source="manual",
                source_ref=payload.source_ref,
                is_authoritative=True,
                recorded_at=payload.recorded_at,
                created_by=context.user_id,
                updated_by=context.user_id,
            )
            db.add(parameter)
            db.flush()
            write_audit(
                db,
                organization_id=context.organization_id,
                actor_user_id=context.user_id,
                action="device_parameter.create",
                entity_type="device_parameter",
                entity_id=parameter.id,
                after={
                    "batchId": batch_id,
                    "deviceId": device.code,
                    "name": parameter.name,
                    "value": float(parameter.value),
                    "unit": parameter.unit,
                    "source": parameter.source,
                    "sourceRef": parameter.source_ref,
                    "recordedAt": payload.recorded_at.isoformat(),
                    "isAuthoritative": True,
                },
            )
            parameters.append(parameter)
        # Prepare the response before committing so serialization failures roll back too.
        result = {
            "batchId": batch_id,
            "items": [device_parameter_to_dict(p, device) for p in parameters],
            "total": len(parameters),
        }
        db.commit()
    except IntegrityError:
        db.rollback()
        # The unique index also protects against concurrent single/batch writers.
        raise api_error(
            409, "CONFLICT", "巡检数据与已有记录冲突，整批未保存"
        ) from None
    except Exception:
        db.rollback()
        raise
    return result


def _save_change(
    db: Session,
    context: RequestContext,
    device: Device,
    parameter: DeviceParameter,
    *,
    before: dict,
    action: str,
    reason: str | None,
) -> dict:
    parameter.updated_by = context.user_id
    try:
        db.flush()
        after = device_parameter_to_dict(parameter, device)
        event = write_audit(
            db,
            organization_id=context.organization_id,
            actor_user_id=context.user_id,
            action=action,
            entity_type="device_parameter",
            entity_id=parameter.id,
            before=before,
            after={**after, "reason": reason},
        )
        # SQLite's server default timestamp has only second precision.
        event.created_at = utcnow()
        db.flush()
        result = _parameter_items(db, device, [parameter])[0]
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise api_error(409, "CONFLICT", "测点更新冲突，未保存") from exc
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/{device_id}/parameters/{parameter_id}/corrections")
def correct_device_parameter(
    device_id: str,
    parameter_id: uuid.UUID,
    payload: DeviceParameterCorrection,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    device, parameter = _load_parameter(
        db, context.organization_id, device_id, parameter_id, for_update=True
    )
    if not parameter.is_authoritative or parameter.source == "model_inference":
        raise api_error(409, "CONFLICT", "仅可修正有效的权威测点")
    if parameter.value == payload.value:
        raise api_error(409, "CONFLICT", "修正值与当前值相同")

    before = device_parameter_to_dict(parameter, device)
    parameter.value = payload.value
    return _save_change(
        db, context, device, parameter,
        before=before, action="device_parameter.correct", reason=payload.reason,
    )


@router.get("/{device_id}/parameters/{parameter_id}/corrections")
def list_parameter_corrections(
    device_id: str,
    parameter_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100, alias="pageSize"),
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "manager")
    _load_parameter(
        db, context.organization_id, device_id, parameter_id, for_update=False
    )
    stmt = _corrections(context.organization_id, [parameter_id])
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    events = db.scalars(stmt.offset((page - 1) * page_size).limit(page_size))
    items = [
        {
            "id": str(event.id),
            "action": event.action,
            "correctedBy": str(event.actor_user_id) if event.actor_user_id else None,
            "correctedAt": iso(event.created_at),
            "reason": event.after.get("reason"),
            "before": event.before,
            "after": event.after,
        }
        for event in events
    ]
    return page_response(items, page, page_size, total)


@router.patch("/{device_id}/parameters/{parameter_id}")
def update_device_parameter(
    device_id: str,
    parameter_id: uuid.UUID,
    payload: DeviceParameterUpdate,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    device, parameter = _load_parameter(
        db, context.organization_id, device_id, parameter_id, for_update=True
    )

    fields = payload.model_fields_set
    before = device_parameter_to_dict(parameter, device)

    new_source = parameter.source
    if "source" in fields and payload.source is not None:
        _validate_source(payload.source)
        new_source = payload.source
        if parameter.source == "model_inference" and new_source != parameter.source:
            raise api_error(409, "CONFLICT", "模型推断不能改为实测来源")
    new_recorded_at = (
        payload.recorded_at
        if "recorded_at" in fields and payload.recorded_at is not None
        else parameter.recorded_at
    )
    if _duplicate_exists(
        db,
        context.organization_id,
        device.id,
        parameter.name,
        new_recorded_at,
        exclude_id=parameter.id,
    ):
        raise api_error(
            409,
            "CONFLICT",
            "同一设备、参数名和采集时间已存在",
            {
                "name": parameter.name,
                "recordedAt": new_recorded_at.isoformat(),
            },
        )

    if "value" in fields and payload.value is not None:
        parameter.value = payload.value
    if "unit" in fields:
        parameter.unit = payload.unit
    if "source_ref" in fields:
        parameter.source_ref = payload.source_ref
    if "recorded_at" in fields and payload.recorded_at is not None:
        parameter.recorded_at = payload.recorded_at
    parameter.source = new_source
    if new_source == "model_inference":
        parameter.is_authoritative = False
    elif "is_authoritative" in fields and payload.is_authoritative is not None:
        parameter.is_authoritative = payload.is_authoritative
    return _save_change(
        db, context, device, parameter,
        before=before, action="device_parameter.update", reason=payload.reason,
    )


@router.delete("/{device_id}/parameters/{parameter_id}", status_code=204)
def delete_device_parameter(
    device_id: str,
    parameter_id: uuid.UUID,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "manager")
    device, parameter = _load_parameter(
        db, context.organization_id, device_id, parameter_id, for_update=True
    )

    parameter.deleted_at = utcnow()
    parameter.updated_by = context.user_id
    try:
        write_audit(
            db,
            organization_id=context.organization_id,
            actor_user_id=context.user_id,
            action="device_parameter.delete",
            entity_type="device_parameter",
            entity_id=parameter.id,
            before={
                "deviceId": device.code,
                "name": parameter.name,
                "value": float(parameter.value),
                "unit": parameter.unit,
                "source": parameter.source,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return None
