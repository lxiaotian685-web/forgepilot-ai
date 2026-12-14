from __future__ import annotations

import os
from collections.abc import Generator
from typing import TypeVar

from sqlalchemy import Engine, Select, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+pysqlite:///./forgepilot.db")
_Row = TypeVar("_Row")


class Base(DeclarativeBase):
    pass


def lock_for_update(db: Session, statement: Select[tuple[_Row]]) -> _Row | None:
    """Read the current row in the same write transaction as its audit entry."""
    connection = db.connection()
    if connection.dialect.name == "sqlite":
        # SQLite ignores FOR UPDATE. In sqlite3 legacy mode a SELECT (e.g. auth)
        # starts a SQLAlchemy transaction but not yet a database transaction.
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    return db.scalar(
        statement.with_for_update().execution_options(populate_existing=True)
    )


def create_db_engine(url: str) -> Engine:
    if os.getenv(
        "APP_ENV", "development"
    ).lower() == "production" and not url.startswith("postgresql"):
        raise RuntimeError("生产环境必须配置 PostgreSQL DATABASE_URL")
    kwargs: dict[str, object] = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    elif url.startswith("postgresql"):
        kwargs["pool_pre_ping"] = True
    return create_engine(url, **kwargs)


_engine: Engine | None = None
_session_factory: sessionmaker | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_db_engine(DATABASE_URL)
    return _engine


def get_sessionmaker() -> sessionmaker:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(
            bind=get_engine(), autoflush=False, expire_on_commit=False
        )
    return _session_factory


def get_db() -> Generator[Session, None, None]:
    db = get_sessionmaker()()
    try:
        yield db
    finally:
        db.close()
