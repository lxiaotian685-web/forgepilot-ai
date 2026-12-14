from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.audit import write_audit
from app.api.codes import next_diagnosis_code, next_work_order_code
from app.api.deps import ROLE_LEVELS, RequestContext, get_context, require_role
from app.api.errors import api_error
from app.api.labels import (
    DIAGNOSIS_STATUS_LABELS,
    RISK_LEVEL_LABELS,
    WORK_ORDER_PRIORITY_LABELS,
    label_to_code,
)
from app.api.serializers import (
    diagnosis_to_dict,
    iso,
    page_response,
    work_order_to_dict,
)
from app.db import get_db, lock_for_update
from app.models import (
    Alert,
    Device,
    Diagnosis,
    DiagnosisVersion,
    Membership,
    User,
    WorkOrder,
    utcnow,
)
from app.schemas.requests import (
    DiagnosisAnalysis,
    DiagnosisConfirm,
    DiagnosisCreate,
    DiagnosisVersionCreate,
    serialize_verification_items,
)

router = APIRouter(prefix="/api/v1/diagnoses", tags=["diagnoses"])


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


def _get_device_by_id(
    db: Session, organization_id: uuid.UUID, device_id: uuid.UUID
) -> Device | None:
    return db.scalar(
        select(Device).where(
            Device.id == device_id,
            Device.organization_id == organization_id,
            Device.deleted_at.is_(None),
        )
    )


def _diagnoses_with_version():
    # Fetch the current projection and its version in the same read.
    latest = (
        select(func.max(DiagnosisVersion.version))
        .where(
            DiagnosisVersion.organization_id == Diagnosis.organization_id,
            DiagnosisVersion.diagnosis_id == Diagnosis.id,
        )
        .correlate(Diagnosis)
        .scalar_subquery()
    )
    return select(Diagnosis, latest)


def _get_diagnosis(
    db: Session, organization_id: uuid.UUID, code: str, *, lock: bool = False
) -> tuple[Diagnosis, int | None]:
    filters = (
        Diagnosis.organization_id == organization_id,
        Diagnosis.code == code,
        Diagnosis.deleted_at.is_(None),
    )
    if lock:
        # Dispatch and append serialize on the same parent. Read the version
        # after waiting for the lock, so it includes the previous writer.
        if lock_for_update(db, select(Diagnosis.id).where(*filters)) is None:
            raise api_error(404, "NOT_FOUND", "诊断不存在")
    row = db.execute(_diagnoses_with_version().where(*filters)).one_or_none()
    if row is None:
        raise api_error(404, "NOT_FOUND", "诊断不存在")
    return row[0], row[1]


def _version_row(
    diagnosis: Diagnosis, number: int, payload: DiagnosisAnalysis | None = None
) -> DiagnosisVersion:
    evidence = diagnosis.evidence
    analysis = payload.analysis if payload else {}
    inputs = payload.inputs if payload else {}
    evidence_ids = payload.evidence_ids if payload else []
    # Existing clients put context and C's original source IDs in evidence.
    if isinstance(evidence, dict) and not inputs:
        context = evidence.get("diagnosisContext")
        if isinstance(context, dict):
            inputs = context
    if not evidence_ids:
        sources = evidence.get("sources") if isinstance(evidence, dict) else evidence
        if not sources:
            sources = analysis.get("sources")
        if isinstance(sources, list):
            evidence_ids = list(
                dict.fromkeys(
                    item["id"]
                    for item in sources
                    if isinstance(item, dict)
                    and isinstance(item.get("id"), str)
                    and item["id"].strip()
                )
            )
    return DiagnosisVersion(
        diagnosis_id=diagnosis.id,
        organization_id=diagnosis.organization_id,
        version=number,
        created_by=diagnosis.created_by if number == 1 else diagnosis.updated_by,
        created_at=diagnosis.created_at if number == 1 else utcnow(),
        snapshot={
            "question": diagnosis.question,
            "conclusion": diagnosis.conclusion,
            "inputs": inputs,
            "evidenceIds": evidence_ids,
            "evidence": evidence,
            "analysis": analysis,
            "riskLevel": RISK_LEVEL_LABELS[diagnosis.risk_level],
            "riskLevelCode": diagnosis.risk_level,
            "modelSource": diagnosis.model_source,
            "confidence": (
                float(diagnosis.confidence)
                if diagnosis.confidence is not None
                else None
            ),
        },
    )


def _version_dict(code: str, row: DiagnosisVersion, *, summary: bool = False):
    fields = row.snapshot.copy()
    if summary:
        for key in ("evidence", "inputs", "analysis"):
            fields.pop(key, None)
    return {
        **fields,
        "diagnosisId": code,
        "version": row.version,
        "parentVersion": row.version - 1 if row.version > 1 else None,
        "createdBy": str(row.created_by) if row.created_by else None,
        "createdAt": iso(row.created_at),
    }


def _versions(diagnosis: Diagnosis):
    return select(DiagnosisVersion).where(
        DiagnosisVersion.organization_id == diagnosis.organization_id,
        DiagnosisVersion.diagnosis_id == diagnosis.id,
    )


def _require_current(expected: int, current: int):
    if expected != current:
        raise api_error(
            409,
            "VERSION_CONFLICT",
            "诊断版本已变化，请刷新后重试",
            {"currentVersion": current},
        )


def _get_alert(
    db: Session, organization_id: uuid.UUID, code: str
) -> Alert | None:
    return db.scalar(
        select(Alert).where(
            Alert.organization_id == organization_id,
            Alert.code == code,
            Alert.deleted_at.is_(None),
        )
    )


def _validate_owner(
    db: Session, organization_id: uuid.UUID, user_id: uuid.UUID
) -> User:
    membership = db.scalar(
        select(Membership).where(
            Membership.organization_id == organization_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    user = db.get(User, user_id)
    if membership is None or user is None or user.status != "active":
        raise api_error(
            422,
            "VALIDATION_ERROR",
            "负责人不存在、已停用或不属于当前组织",
            {"ownerId": str(user_id)},
        )
    if ROLE_LEVELS.get(membership.role, -1) < ROLE_LEVELS["technician"]:
        raise api_error(
            422,
            "VALIDATION_ERROR",
            "工单负责人至少需要维修人员权限",
            {"ownerId": str(user_id)},
        )
    return user


def _load_related(db: Session, organization_id: uuid.UUID, diagnoses: list[Diagnosis]):
    device_ids = {diagnosis.device_id for diagnosis in diagnoses}
    alert_ids = {
        diagnosis.alert_id for diagnosis in diagnoses if diagnosis.alert_id
    }
    confirmer_ids = {
        diagnosis.confirmed_by
        for diagnosis in diagnoses
        if diagnosis.confirmed_by
    }
    diagnosis_ids = [diagnosis.id for diagnosis in diagnoses]

    devices = (
        {
            device.id: device
            for device in db.scalars(
                select(Device).where(
                    Device.id.in_(device_ids),
                    Device.organization_id == organization_id,
                )
            ).all()
        }
        if device_ids
        else {}
    )
    alerts = (
        {
            alert.id: alert
            for alert in db.scalars(
                select(Alert).where(
                    Alert.id.in_(alert_ids),
                    Alert.organization_id == organization_id,
                )
            ).all()
        }
        if alert_ids
        else {}
    )
    confirmers = (
        {
            user.id: user
            for user in db.scalars(
                select(User).where(User.id.in_(confirmer_ids))
            ).all()
        }
        if confirmer_ids
        else {}
    )
    work_orders = (
        db.scalars(
            select(WorkOrder).where(
                WorkOrder.organization_id == organization_id,
                WorkOrder.diagnosis_id.in_(diagnosis_ids),
                WorkOrder.deleted_at.is_(None),
            )
        ).all()
        if diagnosis_ids
        else []
    )
    work_order_by_diagnosis = {
        order.diagnosis_id: order for order in work_orders
    }
    return devices, alerts, confirmers, work_order_by_diagnosis


@router.post("", status_code=201)
def create_diagnosis(
    payload: DiagnosisCreate,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    device = _get_device(db, context.organization_id, payload.device_id)
    if device is None:
        raise api_error(404, "NOT_FOUND", "设备不存在")

    alert = None
    if payload.alert_id:
        alert = _get_alert(db, context.organization_id, payload.alert_id)
        if alert is None:
            raise api_error(
                422,
                "VALIDATION_ERROR",
                "来源告警不存在",
                {"alertId": payload.alert_id},
            )
        if alert.device_id != device.id:
            raise api_error(
                422,
                "VALIDATION_ERROR",
                "来源告警不属于目标设备",
                {"alertId": alert.code, "deviceId": device.code},
            )

    risk_level = label_to_code(
        payload.risk_level or "low", RISK_LEVEL_LABELS, "riskLevel"
    )
    now = utcnow()
    try:
        diagnosis = Diagnosis(
            organization_id=context.organization_id,
            device_id=device.id,
            alert_id=alert.id if alert else None,
            code=next_diagnosis_code(db, context.organization_id, now),
            question=payload.question,
            conclusion=payload.conclusion,
            risk_level=risk_level,
            confidence=payload.confidence,
            evidence=payload.evidence,
            model_source=payload.model_source,
            status="draft",
            created_by=context.user_id,
            updated_by=context.user_id,
        )
        db.add(diagnosis)
        db.flush()
        db.add(_version_row(diagnosis, 1, payload))
        write_audit(
            db,
            organization_id=context.organization_id,
            actor_user_id=context.user_id,
            action="diagnosis.create",
            entity_type="diagnosis",
            entity_id=diagnosis.id,
            after={
                "code": diagnosis.code,
                "status": diagnosis.status,
                "deviceId": device.code,
                "modelSource": diagnosis.model_source,
                "version": 1,
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(diagnosis)
    return diagnosis_to_dict(diagnosis, device, alert, None, None, version=1)


@router.get("")
def list_diagnoses(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100, alias="pageSize"),
    status: str | None = Query(default=None),
    device_id: str | None = Query(default=None, alias="deviceId"),
    q: str | None = Query(default=None),
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    stmt = _diagnoses_with_version().where(
        Diagnosis.organization_id == context.organization_id,
        Diagnosis.deleted_at.is_(None),
    )
    if status:
        stmt = stmt.where(
            Diagnosis.status
            == label_to_code(status, DIAGNOSIS_STATUS_LABELS, "status")
        )
    if device_id:
        stmt = stmt.join(Device, Diagnosis.device_id == Device.id).where(
            Device.organization_id == context.organization_id,
            Device.code == device_id,
            Device.deleted_at.is_(None),
        )
    if q:
        like = f"%{q}%"
        stmt = stmt.where(
            or_(
                Diagnosis.code.ilike(like),
                Diagnosis.question.ilike(like),
                Diagnosis.conclusion.ilike(like),
            )
        )

    stmt = stmt.order_by(Diagnosis.updated_at.desc())
    total = (
        db.scalar(
            select(func.count()).select_from(stmt.order_by(None).subquery())
        )
        or 0
    )
    rows = db.execute(
        stmt.offset((page - 1) * page_size).limit(page_size)
    ).all()
    devices, alerts, confirmers, work_order_by_diagnosis = _load_related(
        db, context.organization_id, [diagnosis for diagnosis, _ in rows]
    )
    items = [
        diagnosis_to_dict(
            diagnosis,
            devices.get(diagnosis.device_id),
            alerts.get(diagnosis.alert_id) if diagnosis.alert_id else None,
            confirmers.get(diagnosis.confirmed_by)
            if diagnosis.confirmed_by
            else None,
            work_order_by_diagnosis.get(diagnosis.id),
            version=version or 1,
        )
        for diagnosis, version in rows
    ]
    return page_response(items, page, page_size, total)


@router.get("/{diagnosis_id}")
def get_diagnosis(
    diagnosis_id: str,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    diagnosis, version = _get_diagnosis(db, context.organization_id, diagnosis_id)
    devices, alerts, confirmers, work_order_by_diagnosis = _load_related(
        db, context.organization_id, [diagnosis]
    )
    return diagnosis_to_dict(
        diagnosis,
        devices.get(diagnosis.device_id),
        alerts.get(diagnosis.alert_id) if diagnosis.alert_id else None,
        confirmers.get(diagnosis.confirmed_by)
        if diagnosis.confirmed_by
        else None,
        work_order_by_diagnosis.get(diagnosis.id),
        version=version or 1,
    )


@router.get("/{diagnosis_id}/versions")
def list_diagnosis_versions(
    diagnosis_id: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100, alias="pageSize"),
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    diagnosis, latest = _get_diagnosis(db, context.organization_id, diagnosis_id)
    # Legacy diagnoses have one implicit version until their first append.
    if latest is None:
        rows = [_version_row(diagnosis, 1)] if page == 1 else []
    else:
        rows = db.scalars(
            _versions(diagnosis)
            .where(DiagnosisVersion.version <= latest)
            .order_by(DiagnosisVersion.version.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    items = [_version_dict(diagnosis.code, row, summary=True) for row in rows]
    return page_response(items, page, page_size, latest or 1)


@router.get("/{diagnosis_id}/versions/{version}")
def get_diagnosis_version(
    diagnosis_id: str,
    version: int = Path(ge=1),
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    diagnosis, latest = _get_diagnosis(db, context.organization_id, diagnosis_id)
    if latest is None and version == 1:
        return _version_dict(diagnosis.code, _version_row(diagnosis, 1))
    row = db.scalar(_versions(diagnosis).where(DiagnosisVersion.version == version))
    if row is None:
        raise api_error(404, "NOT_FOUND", "诊断版本不存在")
    return _version_dict(diagnosis.code, row)


@router.post("/{diagnosis_id}/versions", status_code=201)
def append_diagnosis_version(
    diagnosis_id: str,
    payload: DiagnosisVersionCreate,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    diagnosis, latest = _get_diagnosis(
        db, context.organization_id, diagnosis_id, lock=True
    )
    if diagnosis.status != "draft" or db.scalar(
        select(WorkOrder.id).where(
            WorkOrder.organization_id == context.organization_id,
            WorkOrder.diagnosis_id == diagnosis.id,
            WorkOrder.deleted_at.is_(None),
        )
    ):
        raise api_error(409, "INVALID_STATE", "仅未派单的诊断草稿可追加版本")
    _require_current(payload.parent_version, latest or 1)
    number = payload.parent_version + 1
    try:
        if latest is None:
            db.add(_version_row(diagnosis, 1))
        diagnosis.question = payload.question
        diagnosis.conclusion = payload.conclusion
        diagnosis.confidence = payload.confidence
        diagnosis.model_source = payload.model_source
        diagnosis.evidence = payload.evidence
        if "risk_level" in payload.model_fields_set:
            diagnosis.risk_level = label_to_code(
                payload.risk_level, RISK_LEVEL_LABELS, "riskLevel"
            )
        diagnosis.updated_by = context.user_id
        diagnosis.updated_at = utcnow()
        row = _version_row(diagnosis, number, payload)
        db.add(row)
        db.flush()
        write_audit(
            db,
            organization_id=context.organization_id,
            actor_user_id=context.user_id,
            action="diagnosis.version.create",
            entity_type="diagnosis",
            entity_id=diagnosis.id,
            before={"version": payload.parent_version},
            after={"code": diagnosis.code, "version": number},
        )
        result = _version_dict(diagnosis.code, row)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return result


@router.post("/{diagnosis_id}/dispatch")
def dispatch_diagnosis_verification(
    diagnosis_id: str,
    payload: DiagnosisConfirm | None = None,
    context: RequestContext = Depends(get_context),
    db: Session = Depends(get_db),
):
    require_role(context, "technician")
    diagnosis, latest = _get_diagnosis(
        db, context.organization_id, diagnosis_id, lock=True
    )
    if payload and payload.expected_version is not None:
        _require_current(payload.expected_version, latest or 1)
    if diagnosis.status == "rejected":
        raise api_error(
            409,
            "INVALID_STATE",
            "诊断已拒绝，不能派发现场核验工单",
            {"diagnosisId": diagnosis.code, "status": diagnosis.status},
        )

    device = _get_device_by_id(
        db, context.organization_id, diagnosis.device_id
    )
    if device is None:
        raise api_error(404, "NOT_FOUND", "设备不存在")

    existing_order = db.scalar(
        select(WorkOrder).where(
            WorkOrder.organization_id == context.organization_id,
            WorkOrder.diagnosis_id == diagnosis.id,
            WorkOrder.deleted_at.is_(None),
        )
    )

    alert = db.get(Alert, diagnosis.alert_id) if diagnosis.alert_id else None
    confirmer = (
        db.get(User, diagnosis.confirmed_by)
        if diagnosis.confirmed_by
        else None
    )
    if existing_order is not None:
        owner = (
            db.get(User, existing_order.owner_user_id)
            if existing_order.owner_user_id
            else None
        )
        return {
            "diagnosis": diagnosis_to_dict(
                diagnosis, device, alert, confirmer, existing_order, version=latest or 1
            ),
            "workOrder": work_order_to_dict(existing_order, device, owner, alert, diagnosis),
        }

    owner = (
        _validate_owner(db, context.organization_id, payload.owner_id)
        if payload and payload.owner_id
        else None
    )
    priority = label_to_code(
        payload.priority if payload and payload.priority else "P3 中",
        WORK_ORDER_PRIORITY_LABELS,
        "priority",
    )
    title = (
        payload.title if payload and payload.title else None
    ) or f"{device.code} 现场诊断核验：{diagnosis.conclusion or diagnosis.code}"[:255]
    description = (
        payload.description
        if payload and payload.description is not None
        else diagnosis.conclusion
    )
    if payload and payload.planned_start_at is not None:
        if payload.due_at is None:
            raise api_error(422, "VALIDATION_ERROR", "计划开始时间需要配套结束时间")
        if payload.planned_start_at.date() > payload.due_at.date():
            raise api_error(422, "VALIDATION_ERROR", "计划结束日期不能早于开始日期")

    try:
        if existing_order is None:
            now = utcnow()
            existing_order = WorkOrder(
                organization_id=context.organization_id,
                device_id=diagnosis.device_id,
                alert_id=diagnosis.alert_id,
                diagnosis_id=diagnosis.id,
                code=next_work_order_code(
                    db, context.organization_id, now
                ),
                title=title,
                description=description,
                priority=priority,
                status="pending",
                owner_user_id=owner.id if owner else None,
                planned_start_at=payload.planned_start_at if payload else None,
                due_at=payload.due_at if payload else None,
                verification_items=(
                    serialize_verification_items(payload.verification_items)
                    if payload
                    else []
                ),
                created_by=context.user_id,
                updated_by=context.user_id,
            )
            db.add(existing_order)
            db.flush()
            write_audit(
                db,
                organization_id=context.organization_id,
                actor_user_id=context.user_id,
                action="work_order.create",
                entity_type="work_order",
                entity_id=existing_order.id,
                after={
                    "code": existing_order.code,
                    "status": existing_order.status,
                    "priority": existing_order.priority,
                    "deviceId": device.code,
                    "diagnosisId": diagnosis.code,
                    "diagnosisVersion": latest or 1,
                    "verificationItems": existing_order.verification_items,
                },
            )
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(diagnosis)
    db.refresh(existing_order)
    alert = db.get(Alert, diagnosis.alert_id) if diagnosis.alert_id else None
    confirmer = (
        db.get(User, diagnosis.confirmed_by)
        if diagnosis.confirmed_by
        else None
    )
    return {
        "diagnosis": diagnosis_to_dict(
            diagnosis, device, alert, confirmer, existing_order, version=latest or 1
        ),
        "workOrder": work_order_to_dict(existing_order, device, owner, alert, diagnosis),
    }
