"""Пользователи бота: заведение, отметки активности, блокировки.

Анкеты здесь нет: ФИО и телефон бот не спрашивает — всё остальное
Telegram присылает сам вместе с сообщением. Единственное исключение —
адрес почты: его спрашивают перед оплатой, потому что кассовый чек по
54-ФЗ отправить больше некуда.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime

from aiogram.types import User as TgUser
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import EventKind
from app.models import BotUser
from app.services import settings_service as cfg
from app.services.events import log_event

log = logging.getLogger(__name__)


def now() -> datetime:
    return cfg.now_local()


# ---------------------------------------------------------------------------
#  Заведение и обновление
# ---------------------------------------------------------------------------


async def get_or_create_user(
    session: AsyncSession, tg_user: TgUser, source_code: str | None = None
) -> tuple[BotUser, bool]:
    """Возвращает (пользователь, создан_ли_впервые).

    UPSERT, а не «проверить и вставить»: два быстрых /start подряд
    не создадут дубль и не поймают ошибку уникальности.

    Признак «новый» определяется не тем, что мы его не нашли, а тем, что
    база вернула время вставки, равное нашему: при конфликте `created_at`
    остаётся прежним и не совпадёт. По этому признаку пишется событие
    старта, из которого считается первая ступень воронки — сколько людей
    вообще запустили бота. Ошибка здесь означала бы, что каждый повторный
    /start добавляет нового «пришедшего», и конверсия поедет вниз
    без всякой причины.
    """
    moment = now()

    stmt = (
        pg_insert(BotUser)
        .values(
            id=tg_user.id,
            username=tg_user.username,
            first_name=tg_user.first_name,
            language_code=tg_user.language_code,
            source_code=source_code,
            created_at=moment,
            updated_at=moment,
            last_active_at=moment,
        )
        .on_conflict_do_update(
            index_elements=[BotUser.id],
            set_={
                # Профиль освежаем всегда — люди меняют имя и username
                "username": tg_user.username,
                "first_name": tg_user.first_name,
                "updated_at": moment,
                "last_active_at": moment,
                # Раз пишет боту, значит не заблокирован
                "is_blocked": False,
            },
        )
        .returning(BotUser.created_at)
    )

    inserted_at = (await session.execute(stmt)).scalar_one()
    is_new = inserted_at == moment

    user = await session.get(BotUser, tg_user.id)
    assert user is not None  # только что записали
    await session.refresh(user)

    if is_new:
        await log_event(session, EventKind.start, user.id, {"source": source_code})
        log.info("Новый пользователь %s, метка: %s", user.id, source_code or "нет")
    elif source_code and not user.source_code:
        # Метку записываем и задним числом: человек мог запустить бота
        # напрямую, а потом прийти по ссылке блогера. Первая непустая
        # метка и остаётся — переписывать её на более позднюю нельзя,
        # иначе площадка, приведшая человека, потеряет свою продажу.
        user.source_code = source_code
        await session.flush()

    return user, is_new


async def mark_blocked(session: AsyncSession, user_id: int) -> None:
    """Пометить, что человек заблокировал бота.

    Вызывается отправкой, когда Telegram отвечает отказом. Заблокировавшие
    исключаются из рассылок и напоминаний: слать им — это тратить квоту
    отправки на заведомо потерянные сообщения.
    """
    user = await session.get(BotUser, user_id)
    if user is None or user.is_blocked:
        return
    user.is_blocked = True
    user.blocked_at = now()
    await log_event(session, EventKind.blocked, user_id)
    await session.flush()


# Адрес почты для чека. Проверка намеренно строгая и простая: по 54-ФЗ
# чек уходит ровно на тот адрес, который мы передали в ЮKassa, и
# опечатка означает, что человек заплатил, а чека не получил. Исправить
# это задним числом нельзя — чек уже пробит на чужой адрес.
EMAIL_RE = re.compile(
    r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}$"
)
EMAIL_MAX = 128


def normalize_email(raw: str) -> str | None:
    """Привести адрес к виду для хранения или вернуть None, если он негоден.

    Кириллица в адресе отбрасывается осознанно: домены вроде «почта.рф»
    существуют, но в заголовках письма они живут в punycode, а
    переводить их на лету — значит угадывать за человека. Таких
    покупателей единицы, и им проще указать латинский адрес, чем нам
    чинить непробитый чек.
    """
    clean = (raw or "").strip().strip("<>").lower()
    # Телефонные клавиатуры любят ставить пробел после точки
    clean = clean.replace(" ", "")
    if not clean or len(clean) > EMAIL_MAX:
        return None
    if not EMAIL_RE.match(clean):
        return None
    return clean


async def save_email(session: AsyncSession, user: BotUser, email: str) -> bool:
    """Запомнить почту для кассового чека.

    Хранится, чтобы спросить один раз: повторный вопрос при каждой
    покупке выглядит как недоверие к человеку и добавляет шаг там,
    где его быть не должно.

    Возвращает False, если адрес не похож на адрес, — вызывающий просит
    ввести его заново.
    """
    clean = normalize_email(email)
    if clean is None:
        return False
    if user.email != clean:
        user.email = clean
        await session.flush()
    return True


async def set_followups(
    session: AsyncSession, user: BotUser, enabled: bool
) -> None:
    """Включить или выключить напоминания для человека.

    Отписка не трогает доступы: купленное остаётся купленным.
    Это разные вещи, и объединять их — верный способ потерять покупателя,
    который всего лишь не хотел получать сообщения.
    """
    if user.followups_enabled == enabled:
        return
    user.followups_enabled = enabled
    if not enabled:
        await log_event(session, EventKind.unsubscribed, user.id)
    await session.flush()


# ---------------------------------------------------------------------------
#  Счётчики для панели
# ---------------------------------------------------------------------------


async def count_users(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count(BotUser.id))) or 0)
