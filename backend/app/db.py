"""Подключение к PostgreSQL и базовый класс моделей."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.ext.asyncio import (
    AsyncAttrs,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.config import settings

log = logging.getLogger(__name__)


class Base(AsyncAttrs, DeclarativeBase):
    """Базовый класс всех моделей."""


class TimestampMixin:
    """Поля created_at / updated_at, проставляются базой автоматически."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


engine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_pre_ping=True,   # проверяем соединение перед использованием — переживаем рестарт БД
    pool_size=10,
    max_overflow=10,
    pool_recycle=1800,    # пересоздаём соединения раз в 30 минут
)

session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,  # объекты остаются пригодными после commit()
    autoflush=False,
)


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    """Сессия БД с автоматическим commit/rollback.

    Использование:
        async with get_session() as session:
            ...
    """
    session = session_factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def dispose_engine() -> None:
    """Аккуратно закрыть пул соединений при остановке бота."""
    await engine.dispose()
    log.info("Пул соединений с базой данных закрыт")
