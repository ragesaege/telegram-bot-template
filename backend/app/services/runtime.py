"""Ключи и настройки подключений, которые владелец вводит в панели.

Остальной код читает их как обычно, из app.config.settings: этот модуль
подставляет туда значения из базы. Поля, которых в базе нет, остаются
такими, какими пришли из окружения.

Бот и панель — два процесса. Каждый раз в несколько секунд перечитывает
таблицу сам, поэтому сохранённый в панели ключ начинает действовать без
участия человека. Боту для смены токена нужен новый запуск: он замечает
перемену и завершается, а Docker тут же поднимает его снова.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import crypto
from app.config import settings
from app.models import IntegrationSecret, IntegrationStatus

log = logging.getLogger(__name__)

POLL_SECONDS = 5

# Что можно задать в панели. Имена совпадают с полями app.config.Settings
FIELDS = (
    "bot_token",
    "bot_username",
    "telegram_api_url",
    "telegram_login_client_id",
    "telegram_login_client_secret",
    "payment_provider",
    "yookassa_shop_id",
    "yookassa_secret_key",
    "yookassa_receipts",
    "yookassa_vat_code",
    "prodamus_form_url",
    "prodamus_secret_key",
    "fal_api_key",
    "fal_proxy",
    "ai_user_limit",
    "ai_total_limit",
)

# Значения из окружения: к ним возвращаемся, когда запись из базы убрали
_base = {name: getattr(settings, name) for name in FIELDS}

# Поля, которые не удалось расшифровать, и почему. Панель показывает это
problems: dict[str, str] = {}


def _typed(name: str, value: str):
    kind = type(_base[name])
    if kind is bool:
        return value == "1"
    return int(value) if kind is int else value


async def load(session: AsyncSession) -> None:
    """Подставить в settings то, что сохранено в базе."""
    rows = (await session.execute(select(IntegrationSecret.name, IntegrationSecret.value))).all()
    found: dict[str, object] = {}
    broken: dict[str, str] = {}
    for name, stored in rows:
        if name not in _base:
            continue
        try:
            found[name] = _typed(name, crypto.decrypt(name, stored))
        except (crypto.SecretsError, ValueError) as error:
            broken[name] = str(error)
    for name, reason in broken.items():
        if problems.get(name) != reason:
            log.error("Настройка %s не прочиталась: %s", name, reason)
    problems.clear()
    problems.update(broken)

    for name in FIELDS:
        value = found.get(name, _base[name])
        if getattr(settings, name) != value:
            setattr(settings, name, value)


async def save(session: AsyncSession, **values: str | bool | int) -> None:
    """Зашифровать и записать. Пустая строка убирает значение.

    Не фиксирует: записать ключ и отметить проверку надо одним разом.
    После commit вызывающий делает load.
    """
    for name, value in values.items():
        if name not in _base:
            raise KeyError(name)
        text = ("1" if value else "0") if isinstance(value, bool) else str(value).strip()
        if not text:
            await session.execute(
                delete(IntegrationSecret).where(IntegrationSecret.name == name)
            )
            continue
        sealed = crypto.encrypt(name, text)
        await session.execute(
            pg_insert(IntegrationSecret)
            .values(name=name, value=sealed)
            .on_conflict_do_update(
                index_elements=[IntegrationSecret.name],
                set_={"value": sealed, "updated_at": datetime.now(UTC)},
            )
        )


async def set_status(
    session: AsyncSession, name: str, *, ok: bool, detail: str = "", data: dict | None = None
) -> None:
    """Итог последней проверки подключения: её и показывает панель."""
    values = {"ok": ok, "detail": detail[:500], "checked_at": datetime.now(UTC)}
    if data is not None:
        values["data"] = data
    await session.execute(
        pg_insert(IntegrationStatus)
        .values(name=name, **values)
        .on_conflict_do_update(index_elements=[IntegrationStatus.name], set_=values)
    )


async def get_status(session: AsyncSession, name: str) -> IntegrationStatus | None:
    return await session.scalar(
        select(IntegrationStatus)
        .where(IntegrationStatus.name == name)
        .execution_options(populate_existing=True)
    )


def bot_fingerprint() -> str:
    """Отпечаток того, с чем запущен бот. Изменился — нужен новый запуск."""
    parts = (settings.bot_token, settings.telegram_api_url)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


async def watch(session_factory) -> None:
    """Перечитывать настройки, пока процесс жив."""
    while True:
        await asyncio.sleep(POLL_SECONDS)
        try:
            async with session_factory() as session:
                await load(session)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — база моргнула, прочтём в другой раз
            log.warning("Настройки не перечитаны: %s", type(exc).__name__)
