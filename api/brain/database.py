from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _configure_sqlite_connection(dbapi_connection, connection_record) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA temp_store=MEMORY")
    finally:
        cursor.close()


def _create_engine():
    settings = get_settings()
    url = make_url(settings.database_url)
    if url.get_backend_name() == "sqlite":
        path = url.database
        file_backed = bool(
            path and path not in {":memory:", "file::memory:"} and url.query.get("mode") != "memory"
        )
        if file_backed and not (path.startswith("file:") and url.query.get("uri") == "true"):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        sqlite_engine = create_engine(url, connect_args={"check_same_thread": False})
        if file_backed:
            event.listen(sqlite_engine, "connect", _configure_sqlite_connection)
        return sqlite_engine
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


engine = _create_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def _reset_workspace_context(dbapi_connection, connection_record) -> None:
    if dbapi_connection is None or engine.dialect.name != "postgresql" or not get_settings().db_rls:
        return
    try:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SELECT set_config('brain.workspace_id', '', false)")
            dbapi_connection.commit()
        finally:
            cursor.close()
    except Exception as exc:
        try:
            dbapi_connection.rollback()
        except Exception:
            pass
        connection_record.invalidate(exc)


def _restore_workspace_context(session, transaction, connection) -> None:
    workspace_id = session.info.get("brain.workspace_id")
    if workspace_id is None or connection.dialect.name != "postgresql" or not get_settings().db_rls:
        return
    connection.execute(
        text("SELECT set_config('brain.workspace_id', :workspace_id, false)"),
        {"workspace_id": workspace_id},
    )


event.listen(engine.pool, "checkin", _reset_workspace_context)
event.listen(SessionLocal, "after_begin", _restore_workspace_context)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session
