"""R9 migration and restart checks. Only temporary, file-backed SQLite DBs."""

import io
import secrets
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from app import db
from app.api import deps
from app.main import app
from app.models import AuditLog, DeviceParameter, DiagnosisVersion, WorkOrder
from app.seed import DEMO_PASSWORD, USER_TECH_ID, prepare_sqlite_demo, seed_demo
from scripts.sqlite_copy import copy_database

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = "0004_work_order_planned_start"
CURRENT = "0005_verification_history"
NEW_FIELDS = {"verification_items", "return_reason", "cancel_reason", "archived_at"}


def _migration_config(output=None):
    config = Config(output_buffer=output)
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return config


def test_postgres_migration_sql(monkeypatch):
    # Compile both directions without connecting to any PostgreSQL instance.
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/offline")
    output = io.StringIO()
    config = _migration_config(output)
    command.upgrade(config, f"{PREVIOUS}:{CURRENT}", sql=True)
    command.downgrade(config, f"{CURRENT}:{PREVIOUS}", sql=True)
    sql = output.getvalue()
    assert "verification_items JSONB DEFAULT '[]' NOT NULL" in sql
    assert "CREATE TABLE diagnosis_versions" in sql
    assert "DROP TABLE diagnosis_versions" in sql
    assert "DROP COLUMN archived_at" in sql


def test_upgrade_and_rollback_keep_legacy_rows(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{(tmp_path / 'migration.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", url)
    engine = create_engine(url)
    prepare_sqlite_demo(engine)
    with Session(engine) as session:
        seed_demo(session)
    config = _migration_config()
    command.stamp(config, CURRENT)

    def saved_orders():
        with engine.connect() as connection:
            return connection.exec_driver_sql(
                "SELECT id, code, status, planned_start_at FROM work_orders ORDER BY id"
            ).all()

    original = saved_orders()
    assert original
    command.downgrade(config, PREVIOUS)
    assert saved_orders() == original
    assert not inspect(engine).has_table("diagnosis_versions")
    assert not NEW_FIELDS & {
        c["name"] for c in inspect(engine).get_columns("work_orders")
    }
    with pytest.raises(RuntimeError, match="alembic upgrade"):
        prepare_sqlite_demo(engine)
    command.upgrade(config, "head")
    assert saved_orders() == original
    assert inspect(engine).has_table(DiagnosisVersion.__tablename__)
    with Session(engine) as session:
        assert all(
            order.verification_items == [] and order.archived_at is None
            for order in session.scalars(select(WorkOrder))
        )
    engine.dispose()


def test_unversioned_demo_upgrades_in_place(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'demo.db').as_posix()}")
    # The demo launcher creates the schema directly and does not stamp Alembic.
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE work_orders (code TEXT PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO work_orders VALUES ('WO-OLD')")
    prepare_sqlite_demo(engine)
    prepare_sqlite_demo(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT code, verification_items, planned_start_at, archived_at, "
            "return_reason, cancel_reason FROM work_orders"
        ).one() == ("WO-OLD", "[]", None, None, None, None)
    assert inspect(engine).has_table("diagnosis_versions")
    engine.dispose()


def test_backup_includes_committed_wal_and_skips_uncommitted_rows(tmp_path):
    source = tmp_path / "local.db"
    backup = tmp_path / "copy.db"
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE work_orders (code TEXT PRIMARY KEY)")
        writer.execute("INSERT INTO work_orders VALUES ('WO-01')")
        writer.commit()
        writer.execute("INSERT INTO work_orders VALUES ('WO-02')")
        copy_database(source, backup)
        writer.rollback()
    with closing(sqlite3.connect(backup)) as restored:
        assert restored.execute("SELECT code FROM work_orders").fetchall() == [
            ("WO-01",)
        ]


@contextmanager
def _restart(database, monkeypatch):
    """Run the actual launcher initialization in a new process, then reconnect."""
    url = f"sqlite+pysqlite:///{database.as_posix()}"
    with monkeypatch.context() as env:
        env.setenv("APP_ENV", "development")
        env.setenv("DATABASE_URL", url)
        env.setenv("AUTH_MODE", "token")
        env.setenv("AUTH_SECRET", secrets.token_hex(32))
        env.setattr(deps, "AUTH_MODE", "token")
        env.setattr(db, "DATABASE_URL", url)
        env.setattr(db, "_engine", None)
        env.setattr(db, "_session_factory", None)
        subprocess.run(
            [sys.executable, "-m", "app.seed"],
            cwd=ROOT,
            check=True,
            timeout=60,
            stdout=subprocess.DEVNULL,
        )
        try:
            with TestClient(app, base_url="http://testserver/api/v1/") as client:
                yield client
        finally:
            db.get_engine().dispose()


def _login(client, role):
    response = client.post(
        "auth/login", json={"email": f"{role}@example.com", "password": DEMO_PASSWORD}
    )
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["accessToken"]}


def _request(client, method, path, headers, payload=None, expected=200):
    response = client.request(method, path, headers=headers, json=payload)
    assert response.status_code == expected, (path, response.text)
    return response.json()


def test_concurrent_batch_retry_creates_one_set_of_points_and_audits(
    tmp_path, monkeypatch
):
    with _restart(tmp_path / "race.db", monkeypatch) as client:
        headers = _login(client, "tech")
        batch = {
            "recordedAt": "2026-12-14T09:00:00+08:00",
            "sourceRef": "concurrent inspection",
            "items": [
                {"name": "temperature", "unit": "°C", "value": 81},
                {"name": "pressure", "unit": "MPa", "value": 0.7},
            ],
        }
        barrier = Barrier(2, timeout=10)

        def send():
            barrier.wait()
            return client.post(
                "devices/AC-07/parameters/batch", headers=headers, json=batch
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(send) for _ in range(2)]
            responses = [task.result() for task in tasks]
        success, conflict = sorted(responses, key=lambda response: response.status_code)
        assert (success.status_code, conflict.status_code) == (201, 409)
        assert conflict.json()["error"]["code"] == "CONFLICT"
        with db.get_sessionmaker()() as session:
            points = session.scalars(
                select(DeviceParameter.id).where(
                    DeviceParameter.source_ref == batch["sourceRef"]
                )
            ).all()
            assert len(points) == 2
            events = session.scalars(
                select(AuditLog).where(AuditLog.entity_id.in_(points))
            ).all()
            assert len(events) == 2
            assert {event.after["batchId"] for event in events} == {
                success.json()["batchId"]
            }


def test_inspection_to_acceptance_restart_and_restore(tmp_path, monkeypatch):
    live = tmp_path / "live.db"
    params = "devices/AC-07/parameters"
    item_name = "温度复测"
    with _restart(live, monkeypatch) as client:
        assert client.get(params).status_code == 401
        tech = _login(client, "tech")
        manager = _login(client, "manager")
        batch = {
            "recordedAt": "2026-12-14T08:00:00+08:00",
            "sourceRef": "R9-AC07",
            "items": [
                {"name": "temperature", "unit": "°C", "value": 81},
                {"name": "vibration", "unit": "mm/s", "value": 3.5},
                {"name": "pressure", "unit": "MPa", "value": 0.7},
            ],
        }
        result = _request(client, "POST", params + "/batch", tech, batch, 201)
        assert result["total"] == 3
        _request(client, "POST", params + "/batch", tech, batch, 409)
        point = result["items"][0]["id"]
        corrections = f"{params}/{point}/corrections"
        _request(client, "POST", corrections, tech, {"value": 78, "reason": "核对读数"})
        trend = _request(client, "GET", params + "?name=temperature", tech)
        assert trend["items"][0]["value"] == 78
        assert trend["items"][0]["originalValue"] == 81

        first = _request(
            client,
            "POST",
            "diagnoses",
            tech,
            {
                "deviceId": "AC-07",
                "question": "待核验哪些读数？",
                "conclusion": "需要补充记录",
                "evidenceIds": ["manual-v1#p2"],
            },
            201,
        )
        diagnosis = "diagnoses/" + first["id"]
        _request(
            client,
            "POST",
            diagnosis + "/versions",
            tech,
            {
                "parentVersion": 1,
                "question": "复核现场读数",
                "inputs": {"parameterId": point},
                "evidenceIds": ["manual-v2#p3"],
                "conclusion": "核实温度",
                "analysis": {"pending": [item_name]},
            },
            201,
        )
        dispatch = _request(
            client,
            "POST",
            diagnosis + "/dispatch",
            manager,
            {
                "ownerId": str(USER_TECH_ID),
                "expectedVersion": 2,
                "verificationItems": [{"name": item_name}],
            },
        )
        order_id = dispatch["workOrder"]["id"]
        order = "work-orders/" + order_id
        _request(client, "PATCH", order, tech, {"status": "processing"})
        check = {
            "name": item_name,
            "result": "已读数",
            "measuredValue": 78,
            "unit": "°C",
        }
        _request(client, "PATCH", order, tech, {"verificationItems": [check]})
        _request(client, "PATCH", order, tech, {"status": "verifying"})
        _request(
            client,
            "PATCH",
            order,
            manager,
            {
                "status": "processing",
                "returnReason": "补充记录引用",
            },
        )
        check["attachmentRefs"] = ["ATT-R9-001"]
        _request(
            client,
            "PATCH",
            order,
            tech,
            {
                "verificationItems": [check],
                "status": "verifying",
            },
        )
        _request(
            client,
            "PATCH",
            order,
            manager,
            {
                "status": "completed",
                "actionTaken": "已复测并核对现场记录",
            },
        )
        _request(client, "PATCH", order, manager, {"archived": True})

    backup = tmp_path / "backup.db"
    restored = tmp_path / "restored.db"
    copy_database(live, backup)
    with pytest.raises(FileExistsError):
        copy_database(backup, live)
    copy_database(backup, restored)
    for database in (live, restored):
        with _restart(database, monkeypatch) as client:
            manager = _login(client, "manager")

            def read(path):
                return _request(client, "GET", path, manager)

            assert read(corrections)["items"][0]["before"]["value"] == 81
            assert (
                read(params + "?latest=true&name=temperature")["items"][0]["value"]
                == 78
            )
            assert read(diagnosis)["status"] == "confirmed"
            assert read(diagnosis + "/versions/1")["evidenceIds"] == ["manual-v1#p2"]
            assert read(diagnosis + "/versions/2")["inputs"]["parameterId"] == point
            archived = read("work-orders?archived=true&q=" + order_id)["items"]
            assert len(archived) == 1 and archived[0]["status"] == "已完成"
            assert archived[0]["verificationItems"] == [check]
            history = read("maintenance-records?workOrderId=" + order_id)
            assert history["total"] == 1
            assert history["items"][0]["actionTaken"] == "已复测并核对现场记录"
            events = read("audit-events?entityType=work_order")["items"]
            actions = [
                event["action"]
                for event in events
                if (event["after"] or {}).get("code") == order_id
            ]
            assert actions.count("work_order.submit") == 2
            assert {
                "work_order.return",
                "work_order.complete",
                "work_order.archive",
            } <= set(actions)
