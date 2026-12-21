from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _create_engine():
    database_url = get_settings().database_url
    if database_url.startswith("sqlite"):
        path = database_url.removeprefix("sqlite:///")
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(database_url, connect_args={"check_same_thread": False})
    return create_engine(database_url, pool_pre_ping=True)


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
