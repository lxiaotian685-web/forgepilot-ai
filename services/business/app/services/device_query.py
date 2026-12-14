from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.models import Device, DeviceParameter, Plant


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _device_base(device: Device, plant: Plant | None) -> dict:
    return {
        "id": device.code,
        "name": device.name,
        "type": device.type,
        "model": device.model,
        "serialNumber": device.serial_number,
        "location": device.location,
        "plantId": plant.code if plant else None,
        "health": float(device.health),
        "state": device.state,
    }


def parameter_query(
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    *,
    latest: bool,
    name: str | None = None,
    source: str | None = None,
    from_time: datetime | None = None,
    to_time: datetime | None = None,
    include_non_authoritative: bool = False,
) -> Select:
    """Apply filters before ranking. Corrections never change the sampling time."""
    filters = [
        DeviceParameter.organization_id == organization_id,
        DeviceParameter.device_id == device_id,
        DeviceParameter.deleted_at.is_(None),
    ]
    if latest or not include_non_authoritative:
        filters.extend([
            DeviceParameter.is_authoritative.is_(True),
            DeviceParameter.source != "model_inference",
        ])
    if name:
        filters.append(DeviceParameter.name == name)
    if source:
        filters.append(DeviceParameter.source == source)
    if from_time:
        if from_time.tzinfo is not None:
            from_time = from_time.astimezone(timezone.utc)
        filters.append(DeviceParameter.recorded_at >= from_time)
    if to_time:
        if to_time.tzinfo is not None:
            to_time = to_time.astimezone(timezone.utc)
        filters.append(DeviceParameter.recorded_at <= to_time)
    if latest:
        # The active unique index permits only one row per metric and sampling time.
        ranked = select(
            DeviceParameter.id,
            func.row_number().over(
                partition_by=DeviceParameter.name,
                order_by=DeviceParameter.recorded_at.desc(),
            ).label("position"),
        ).where(*filters).subquery()
        stmt = select(DeviceParameter).join(
            ranked, ranked.c.id == DeviceParameter.id
        ).where(ranked.c.position == 1)
    else:
        stmt = select(DeviceParameter).where(*filters)
    return stmt.order_by(DeviceParameter.recorded_at.desc(), DeviceParameter.name)


def list_device_facts(
    db: Session, organization_id: uuid.UUID, limit: int = 100
) -> list[dict]:
    devices = db.scalars(
        select(Device)
        .where(
            Device.organization_id == organization_id,
            Device.deleted_at.is_(None),
        )
        .order_by(Device.code)
        .limit(limit)
    ).all()
    plant_ids = {device.plant_id for device in devices if device.plant_id}
    plants = (
        {
            plant.id: plant
            for plant in db.scalars(
                select(Plant).where(
                    Plant.id.in_(plant_ids),
                    Plant.organization_id == organization_id,
                    Plant.deleted_at.is_(None),
                )
            ).all()
        }
        if plant_ids
        else {}
    )
    return [
        _device_base(device, plants.get(device.plant_id))
        for device in devices
    ]


def get_device_facts(
    db: Session, organization_id: uuid.UUID, code: str
) -> dict | None:
    device = db.scalar(
        select(Device).where(
            Device.organization_id == organization_id,
            Device.code == code,
            Device.deleted_at.is_(None),
        )
    )
    if device is None:
        return None
    plant = None
    if device.plant_id:
        plant = db.scalar(
            select(Plant).where(
                Plant.id == device.plant_id,
                Plant.organization_id == organization_id,
                Plant.deleted_at.is_(None),
            )
        )
    parameters = db.scalars(parameter_query(organization_id, device.id, latest=True))
    facts = _device_base(device, plant)
    facts["parameters"] = [
        {
            "name": parameter.name,
            "value": float(parameter.value),
            "unit": parameter.unit,
            "source": parameter.source,
            "sourceRef": parameter.source_ref,
            "recordedAt": _iso(parameter.recorded_at),
        }
        for parameter in parameters
    ]
    return facts
