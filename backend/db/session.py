"""SQLAlchemy async session factory, FastAPI dependency, and app lifecycle helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from backend.core.config import Settings, get_settings
from backend.db.connection import (
    DatabaseConfigurationError,
    create_db_engine,
    dispose_db_engine,
)

if TYPE_CHECKING:
    from fastapi import FastAPI


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async_sessionmaker configured for SQLAlchemy 2.x async sessions."""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        autoflush=False,
        expire_on_commit=False,
    )


class DatabaseManager:
    """Holds lazy/lifespan-managed AsyncEngine and async_sessionmaker instances."""

    def __init__(self) -> None:
        self.engine: AsyncEngine | None = None
        self.session_factory: async_sessionmaker[AsyncSession] | None = None

    @property
    def is_initialized(self) -> bool:
        """Return True when both engine and session factory have been created."""
        return self.engine is not None and self.session_factory is not None

    def init(self, settings: Settings | None = None) -> async_sessionmaker[AsyncSession]:
        """Initialize the AsyncEngine and session factory if not already initialized."""
        if self.session_factory is not None:
            return self.session_factory
        engine = create_db_engine(settings)
        self.engine = engine
        self.session_factory = create_session_factory(engine)
        return self.session_factory

    def init_if_configured(self, settings: Settings | None = None) -> bool:
        """Initialize DB resources only when DATABASE_URL is configured."""
        if self.is_initialized:
            return True
        cfg = settings or get_settings()
        raw_url = cfg.DATABASE_URL.get_secret_value().strip() if cfg.DATABASE_URL else ""
        if not raw_url:
            return False
        self.init(cfg)
        return True

    async def dispose(self) -> None:
        """Dispose the active AsyncEngine and clear references idempotently."""
        engine = self.engine
        self.engine = None
        self.session_factory = None
        await dispose_db_engine(engine)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield an AsyncSession, rolling back on errors and always closing it."""
        if self.session_factory is None:
            raise DatabaseConfigurationError(
                "Database session factory is not initialized. Verify DATABASE_URL is configured."
            )
        db_session = self.session_factory()
        try:
            yield db_session
        except Exception:
            await db_session.rollback()
            raise
        finally:
            await db_session.close()


def get_db_manager(app: FastAPI) -> DatabaseManager:
    """Return or attach the FastAPI application's DatabaseManager on app.state.db."""
    manager = getattr(app.state, "db", None)
    if not isinstance(manager, DatabaseManager):
        manager = DatabaseManager()
        app.state.db = manager
    return manager


async def get_db_session(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a safely managed AsyncSession per request."""
    manager = get_db_manager(request.app)
    if manager.session_factory is None:
        manager.init(settings)
    async with manager.session() as db_session:
        yield db_session
