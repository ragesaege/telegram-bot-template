"""Подключение бота до первого входа.

Вход в панель идёт через Telegram, а для него сначала нужны токен бота и
Client Secret. Поэтому сразу после установки вкладка «Подключения»
открыта без входа, и в ней доступны только эти два поля.

Чужому это ничего не даёт: войти может лишь тот, чей Telegram ID записан
на сервере (OWNER_IDS). Самое большее он подключит не того бота, и
владелец впишет свой заново. Чтобы не было и этого, вкладка открыта час и
закрывается первым же входом. Снова открыть её можно только с сервера:
ops/server.sh setup.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_auth.models import AdminAccount
from app.models import AppSetting

KEY = "setup_open_until"
MINUTES = 60


async def is_open(session: AsyncSession) -> bool:
    # Мимо общего кеша настроек: открывают вкладку из другого процесса
    value = await session.scalar(select(AppSetting.value).where(AppSetting.key == KEY))
    try:
        return bool(value) and datetime.fromisoformat(value) > datetime.now(UTC)
    except ValueError:
        return False


async def was_login(session: AsyncSession) -> bool:
    # Не по сессиям: закончившиеся через неделю стираются
    return bool(await session.scalar(select(func.count()).select_from(AdminAccount)))


async def open_for_owner(session: AsyncSession) -> None:
    until = datetime.now(UTC) + timedelta(minutes=MINUTES)
    await session.merge(AppSetting(key=KEY, value=until.isoformat()))


async def close(session: AsyncSession) -> None:
    await session.execute(delete(AppSetting).where(AppSetting.key == KEY))
