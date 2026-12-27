"""SQLAlchemy engine/session management shared by the API and the worker."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# Arbitrary constant shared by every process that creates the schema (pg_advisory_xact_lock).
_SCHEMA_LOCK_ID = 7_190_221


class Base(DeclarativeBase):
    pass


class Database:
    def __init__(self, url: str) -> None:
        connect_args: dict[str, Any] = {}
        if url.startswith("sqlite"):
            # The API serves requests from a threadpool; each session is still used by one thread.
            connect_args = {"check_same_thread": False, "timeout": 30}

        self.engine: Engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
        if url.startswith("sqlite"):
            event.listen(self.engine, "connect", _configure_sqlite)

        self._session_factory = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        """Create tables if missing. (Shortcut: a real deployment would use Alembic migrations.)

        The API and the worker both call this at startup, usually at the same moment. SQLite's
        file lock happened to serialise them; on Postgres two concurrent ``CREATE TABLE``s can
        make one of them fail, so we take an advisory lock first. It is transaction-scoped:
        released automatically on commit or rollback, even if this process dies.
        """
        from app import models  # noqa: F401  # registers the tables on Base.metadata

        if self.engine.dialect.name == "postgresql":
            with self.engine.begin() as connection:
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _SCHEMA_LOCK_ID}
                )
                Base.metadata.create_all(connection)
        else:
            Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A unit of work: commits on success, rolls back on any exception."""
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def ping(self) -> None:
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    def dispose(self) -> None:
        self.engine.dispose()


def _configure_sqlite(dbapi_connection: Any, _record: Any) -> None:
    """WAL lets the API and the worker (separate processes) read/write the same file safely."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()
