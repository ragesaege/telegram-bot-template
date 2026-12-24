"""Параметры проекта, которые правятся в панели без перезапуска.

Контакт поддержки, поведение цепочки напоминаний —
всё в таблице app_settings. Владелец заполняет их сам, разработчик для
смены формулировки не нужен.

Цены и состав тарифов сюда НЕ входят: они живут в таблице tariffs и
правятся в разделе «Тарифы». Юридические документы — в разделе
«Документы», с редакциями.

Значения кешируются в памяти процесса на короткое время: экран бота
читает их на каждое нажатие, и ходить за ними в базу каждый раз незачем.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as env
from app.models import AppSetting

log = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 10

_cache: dict[str, str] = {}
_cache_at: float = 0.0


@dataclass(frozen=True, slots=True)
class Param:
    key: str
    default: str
    title: str
    kind: str = "text"       # text | textarea | int | money | bool
    section: str = "Общее"
    hint: str = ""
    # Показывать во вкладке «Настройки». Напоминания настраиваются на своём листе
    in_panel: bool = True


# ---------------------------------------------------------------------------
#  Реестр параметров. Порядок задаёт вид страницы настроек.
# ---------------------------------------------------------------------------

PARAMS: tuple[Param, ...] = (
    # --- Общее ------------------------------------------------------------
    Param("project_name", "Мой бот", "Название панели", "text", section="Общее",
          hint="Видно в меню и на странице входа. Например: Студия Анны"),
    Param("support_contact", "", "Контакт поддержки", "text", section="Общее",
          hint="Куда писать, если доступ не открылся или не проходит оплата. "
               "Например: @имя_аккаунта. Если оставить пусто, человек в трудной "
               "ситуации останется без выхода"),

    # --- Доступ за подписку ------------------------------------------------
    Param("legacy_access_enabled", "0", "Выдавать доступ за подписку", "bool",
          section="Доступ за подписку",
          hint="На время перехода: каждый, кто состоит в вашем канале и нажал "
               "/start, получает права тарифа ниже без оплаты. В продажах не "
               "учитывается. После перехода ВЫКЛЮЧИТЕ: иначе любой, кто просто "
               "вступил в канал, получит доступ бесплатно"),
    Param("legacy_access_tariff", "", "Код тарифа для подписчиков канала", "text",
          section="Доступ за подписку",
          hint="Код тарифа из раздела «Тарифы». Подписчикам канала проверки "
               "бот выдаст права этого тарифа"),
    Param("legacy_access_channel_id", "", "Канал проверки подписки", "text",
          section="Доступ за подписку",
          hint="ID канала Telegram, начинается с -100. "
               "Проверяется только этот канал, независимо от состава тарифа"),

    # --- Напоминания ------------------------------------------------------
    Param("followups_enabled", "0", "Отправлять напоминания", "bool",
          section="Напоминания", in_panel=False,
          hint="Выключено по умолчанию намеренно: сначала напишите тексты "
               "шагов и проверьте их на себе. Включённая цепочка начнёт "
               "писать всем, кто уже в базе, и отозвать отправленное нельзя"),
    Param("followups_quiet_from", "22", "Не писать с часа", "int",
          section="Напоминания", in_panel=False,
          hint="Ночные сообщения дают отписки и жалобы, а не продажи. "
               "Напоминание, чья очередь подошла ночью, ждёт утра"),
    Param("followups_quiet_to", "9", "Не писать до часа", "int",
          section="Напоминания", in_panel=False,
          hint="По времени бота (часовой пояс задан при развёртывании)"),
)

BY_KEY = {param.key: param for param in PARAMS}
PANEL_PARAMS = tuple(param for param in PARAMS if param.in_panel)
SECTIONS = tuple(dict.fromkeys(param.section for param in PANEL_PARAMS))


# ---------------------------------------------------------------------------
#  Время
# ---------------------------------------------------------------------------


def tz() -> ZoneInfo:
    return ZoneInfo(env.tz)


def now_local() -> datetime:
    """Текущее время в часовом поясе проекта."""
    return datetime.now(tz())


def local_iso(value: datetime | None) -> str | None:
    """Время для панели: строка ISO в поясе проекта. Пусто остаётся пустым."""
    return value.astimezone(tz()).isoformat() if value is not None else None


def today_local() -> date:
    return now_local().date()


# ---------------------------------------------------------------------------
#  Чтение и запись
# ---------------------------------------------------------------------------


async def load_all(session: AsyncSession, *, force: bool = False) -> dict[str, str]:
    """Все параметры одним запросом, с коротким кешем."""
    global _cache, _cache_at

    if not force and _cache and (time.monotonic() - _cache_at) < CACHE_TTL_SECONDS:
        return _cache

    rows = (await session.execute(select(AppSetting.key, AppSetting.value))).all()
    stored = {key: value for key, value in rows}

    _cache = {param.key: stored.get(param.key, param.default) for param in PARAMS}
    # Ключи, добавленные вручную помимо реестра, тоже отдаём
    _cache.update({k: v for k, v in stored.items() if k not in _cache})
    _cache_at = time.monotonic()
    return _cache


def invalidate_cache() -> None:
    global _cache_at
    _cache_at = 0.0


async def get(session: AsyncSession, key: str, default: str | None = None) -> str:
    values = await load_all(session)
    if key in values:
        return values[key]
    param = BY_KEY.get(key)
    return default if default is not None else (param.default if param else "")


async def get_int(session: AsyncSession, key: str) -> int:
    raw = (await get(session, key)).strip()
    try:
        return int(raw)
    except (TypeError, ValueError):
        param = BY_KEY.get(key)
        log.warning("Параметр %s не число (%r), беру значение по умолчанию", key, raw)
        return int(param.default) if param else 0


async def get_bool(session: AsyncSession, key: str) -> bool:
    return (await get(session, key)).strip().lower() in ("1", "true", "да", "on", "yes")


async def set_value(session: AsyncSession, key: str, value: str) -> None:
    await session.execute(
        pg_insert(AppSetting)
        .values(key=key, value=value or "")
        .on_conflict_do_update(
            index_elements=[AppSetting.key], set_={"value": value or ""}
        )
    )
    invalidate_cache()


async def ensure_defaults(session: AsyncSession) -> None:
    """Создаёт недостающие параметры и заполняет пустые тексты.

    Пустое поле текста и так означает «показывать значение по умолчанию»,
    но оператор в панели видел бы пустоту и не понимал, что бот вообще
    пишет. Поэтому пустые тексты подставляем явно: для бота это ничего
    не меняет, зато в панели видно настоящее содержимое, и его можно
    править, а не сочинять заново.
    """
    rows = (await session.execute(select(AppSetting.key, AppSetting.value))).all()
    existing = {key: value for key, value in rows}

    created = filled = 0
    for param in PARAMS:
        if param.key not in existing:
            session.add(AppSetting(key=param.key, value=param.default))
            created += 1
        elif (
            param.kind == "textarea"
            and not (existing[param.key] or "").strip()
            and param.default
        ):
            setting = await session.get(AppSetting, param.key)
            if setting is not None:
                setting.value = param.default
                filled += 1

    if created or filled:
        await session.flush()
        log.info("Параметры проекта: создано %s, заполнено текстов %s", created, filled)
    invalidate_cache()


# ---------------------------------------------------------------------------
#  Производные значения
# ---------------------------------------------------------------------------


async def support_contact(session: AsyncSession) -> str:
    """Контакт поддержки или прочерк.

    Прочерк вместо пустоты намеренно: «напишите нам: » с оборванной
    фразой выглядит как поломка бота, а прочерк — просто как незаполненное
    поле. Панель отдельно предупреждает, что контакт не задан.
    """
    return (await get(session, "support_contact")).strip() or "—"


async def project_name(session: AsyncSession) -> str:
    """Название панели. Стёртое поле — снова название по умолчанию."""
    return (await get(session, "project_name")).strip() or BY_KEY["project_name"].default


async def quiet_hours(session: AsyncSession) -> tuple[int, int]:
    """Промежуток, когда напоминания не отправляются: (с часа, до часа).

    Значения вне 0-23 приводим к границам, а не отбрасываем: оператор,
    написавший 25, имел в виду «поздно вечером», и молча выключать из-за
    этого всю тишину — хуже, чем округлить.
    """
    start = min(23, max(0, await get_int(session, "followups_quiet_from")))
    end = min(23, max(0, await get_int(session, "followups_quiet_to")))
    return start, end


def in_quiet_hours(moment: datetime, start: int, end: int) -> bool:
    """Попадает ли время в «тихие часы».

    Промежуток почти всегда переходит через полночь (с 22 до 9), поэтому
    сравнение двусоставное. Равные границы означают «тишины нет»: 0-0
    иначе запретило бы отправку в любой час суток.
    """
    if start == end:
        return False
    hour = moment.hour
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end
