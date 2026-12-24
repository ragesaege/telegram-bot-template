"""Закрытый канал: подключение, ссылки с заявкой, решения по заявкам.

Канал здесь — товар: вход идёт по заявке, и одобряет её бот, глядя на оплату.

--------------------------------------------------------------------------
ПОЧЕМУ ССЫЛКА С ЗАЯВКОЙ, А НЕ ОБЫЧНАЯ

Обычная пригласительная ссылка пускает любого, кто её получил. Переслать
её другу — дело одной секунды, и канал, за который заплатили, растекается
бесплатно. Ссылка с `creates_join_request` этого не позволяет: по ней
нельзя войти, можно только попросить, а решение принимает бот по
telegram id — то есть по тому, кто именно платил.

--------------------------------------------------------------------------
НЕОПЛАЧЕННАЯ ЗАЯВКА ОТКЛОНЯЕТСЯ

Так устроена воронка: ссылку на канал человек получает только после
оплаты. Значит, заявка без оплаты пришла по
пересланной ссылке, и держать её висящей незачем — очередь заявок копила
бы чужих людей, а оператор разбирал бы их руками.

Отклонение не закрывает дорогу: после оплаты бот присылает ссылку заново,
и вторая заявка одобряется сразу.

Остаётся одна узкая щель — человек жмёт ссылку и платит в те же секунды,
и отклонение успевает раньше, чем выдача права. Поэтому, во-первых, при
отклонении бот пишет человеку, что делать дальше, а во-вторых,
`approve_pending` после оплаты всё равно пробует одобрить висящую заявку.

--------------------------------------------------------------------------
ЧТО TELEGRAM ОТВЕЧАЕТ, КОГДА ОДОБРЯТЬ НЕЧЕГО

Проверено живьём на тестовом канале:
  • USER_ALREADY_PARTICIPANT — человек уже в канале;
  • HIDE_REQUESTER_MISSING — заявки нет: её обработали или не подавали.

Это не сбои. Но второй ответ и не вход в канал: тогда спрашиваем
у Telegram, состоит ли человек в канале, и верим только этому.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import access_codes
from app.enums import ChannelMemberStatus, EventKind, JobStatus, JobType
from app.models import BotUser, Channel, ChannelMember, Entitlement, Job
from app.services import bot_blocks, entitlements, events
from app.services import settings_service as cfg

log = logging.getLogger(__name__)

ADMIN_STATUSES = ("administrator", "creator")

# Ответы Telegram, которые значат «заявки уже нет»: её либо одобрили,
# либо человек уже в канале. Это не ошибка.
ALREADY_MEMBER = "USER_ALREADY_PARTICIPANT"
NO_REQUEST = "HIDE_REQUESTER_MISSING"

# Права администратора, без которых канал не работает как товар.
#   invite — без него Telegram не присылает боту заявки и не даёт их одобрять
#   ban    — без него бот не уберёт человека, когда доступ закрыт
RIGHTS = {"invite": "can_invite_users", "ban": "can_restrict_members"}
LINK_NAME = "Вход по заявке"

# Сколько ждать между попытками выпустить ссылку. Telegram присылает
# my_chat_member в момент повышения бота, но права расходятся по его
# серверам не мгновенно: запрос через миллисекунду отлетает с
# «bot is not a member of the channel chat». Через секунду-другую всё
# работает, поэтому пробуем несколько раз.
INVITE_RETRY_DELAYS = (0.0, 1.5, 4.0)


async def active(
    session: AsyncSession, features: Iterable[str] | None = None
) -> list[Channel]:
    """Рабочие каналы. С набором прав — только те, что эти права открывают.

    Без отбора по праву покупатель одного курса получал бы ссылку и на канал
    другого: это раздача неоплаченного.
    """
    statement = select(Channel).where(Channel.is_active.is_(True))
    if features is not None:
        chat_ids = [
            access_codes.chat_id_of(code) for code in features if access_codes.is_channel(code)
        ]
        if not chat_ids:
            return []
        statement = statement.where(Channel.chat_id.in_(chat_ids))

    rows = await session.scalars(statement.order_by(Channel.sort_order, Channel.id))
    return list(rows.all())


async def get_by_chat_id(session: AsyncSession, chat_id: int) -> Channel | None:
    return await session.scalar(select(Channel).where(Channel.chat_id == chat_id))


# ---------------------------------------------------------------------------
#  Подключение канала
# ---------------------------------------------------------------------------


async def build_invite_url(bot: Bot, chat_id: int) -> tuple[str | None, str]:
    """Выпустить ссылку, по которой подают заявку.

    Публичное имя канала здесь не годится, даже если оно есть: по
    `t.me/username` человек входит сам, без заявки, и оплата перестаёт
    что-либо решать. Поэтому всегда своя ссылка с `creates_join_request`.

    Возвращает (ссылка, причина неудачи). Причину отдаём наружу целиком:
    гадать за Telegram и показывать оператору выдуманный диагноз хуже,
    чем показать настоящий текст ошибки.
    """
    last_error = ""
    for attempt, delay in enumerate(INVITE_RETRY_DELAYS, start=1):
        if delay:
            await asyncio.sleep(delay)
        try:
            link = await bot.create_chat_invite_link(
                chat_id,
                name=LINK_NAME,
                creates_join_request=True,
            )
            if attempt > 1:
                log.info("Ссылка для канала %s выпущена с %s попытки", chat_id, attempt)
            return link.invite_link, ""
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            log.warning(
                "Попытка %s: не удалось выпустить ссылку для канала %s: %s",
                attempt,
                chat_id,
                exc,
            )

    return None, last_error


def missing_rights(member) -> list[str]:
    """Каких прав не хватает боту. member — он сам среди участников канала."""
    if member.status == "creator":
        return []
    return [name for name, field in RIGHTS.items() if not getattr(member, field, False)]


def works(channel: Channel) -> bool:
    """Канал выдаётся, и бот может в него впускать."""
    problem = problem_of(channel)
    return channel.is_active and bool(channel.invite_url) and not (
        problem and problem[2] == "danger"
    )


def problem_of(channel: Channel) -> tuple[str, str, str] | None:
    """Что мешает каналу работать: (коротко, что сделать, тон). None — ничего."""
    missing = channel.missing_rights or []
    if not channel.bot_is_admin:
        return (
            "бот не администратор",
            "Бот не администратор этого канала и не может впускать людей. Добавьте его "
            "кнопкой «Добавить канал» и выберите этот же канал.",
            "danger",
        )
    if "invite" in missing:
        return (
            "нет права «Добавление подписчиков»",
            "Бот не видит заявки и не может впускать людей. В Telegram откройте канал → "
            "Управление каналом → Администраторы → ваш бот и включите «Добавление подписчиков».",
            "danger",
        )
    if not channel.invite_url:
        return (
            "нет ссылки для вступления",
            "Нажмите «Проверить»: бот выпустит ссылку сам.",
            "warn",
        )
    if channel.username:
        return (
            "канал открытый",
            f"У канала есть публичное имя @{channel.username}, поэтому войти может любой, без "
            "оплаты. Чтобы продавать доступ, сделайте канал частным в его настройках.",
            "warn",
        )
    if "ban" in missing:
        return (
            "бот не сможет удалять людей",
            "Впускать бот может, а убрать человека после возврата денег нет: не хватает права "
            "на блокировку. Нажмите «Добавить канал» и выберите этот канал ещё раз: Telegram "
            "предложит нужные права.",
            "warn",
        )
    return None


class CheckFailed(Exception):
    """Telegram не ответил. Текст показываем владельцу."""


async def check(bot: Bot, session: AsyncSession, channel: Channel) -> None:
    """Сверить канал с Telegram: права бота и ссылку. Фиксирует вызывающий."""
    worked = works(channel)
    try:
        chat = await bot.get_chat(channel.chat_id)
        member = await bot.get_chat_member(channel.chat_id, bot.id)
    except (TelegramBadRequest, TelegramForbiddenError):
        # Бота убрали из канала или канал удалили
        channel.bot_is_admin = False
    except Exception as exc:
        raise CheckFailed("Telegram не ответил. Повторите через минуту.") from exc
    else:
        channel.title = chat.title or channel.title
        channel.username = getattr(chat, "username", None)
        channel.bot_is_admin = member.status in ADMIN_STATUSES
        channel.missing_rights = missing_rights(member) if channel.bot_is_admin else []
        if channel.bot_is_admin and "invite" not in channel.missing_rights:
            await _confirm_link(bot, channel)
    channel.checked_at = cfg.now_local()
    await session.flush()
    if works(channel) and not worked:
        await _invite_waiting(session, channel)


async def _confirm_link(bot: Bot, channel: Channel) -> None:
    """Убедиться, что ссылка жива, своя и пускает только по заявке.

    Правкой, а не чтением: посмотреть чужую ссылку Telegram боту не даёт,
    а правка заодно возвращает режим заявок, если его сняли.
    """
    if channel.invite_url:
        try:
            await bot.edit_chat_invite_link(
                channel.chat_id, channel.invite_url, name=LINK_NAME, creates_join_request=True
            )
            return
        except TelegramBadRequest as exc:
            if "NOT_MODIFIED" in str(exc).upper().replace(" ", "_"):
                return
            log.info("Ссылка канала «%s» не годится (%s), выпускаю новую", channel.title, exc)
    channel.invite_url, _error = await build_invite_url(bot, channel.chat_id)


async def renew_link(bot: Bot, session: AsyncSession, channel: Channel) -> str:
    """Выпустить новую ссылку и погасить прежнюю. Возвращает ошибку или пусто."""
    old = channel.invite_url
    url, error = await build_invite_url(bot, channel.chat_id)
    if not url:
        return error
    channel.invite_url = url
    await session.flush()
    if old:
        try:
            await bot.revoke_chat_invite_link(channel.chat_id, old)
        except Exception as exc:  # noqa: BLE001 — прежняя могла быть уже погашена
            log.info("Прежняя ссылка канала «%s» не погашена: %s", channel.title, exc)
    return ""


async def remember(
    bot: Bot, session: AsyncSession, chat, member=None
) -> tuple[Channel, str]:
    """Записать канал, в который добавили бота.

    member — сам бот среди участников: по нему видно, каких прав не хватает.

    Рабочим канал НЕ становится: бота могут добавить куда угодно, и состав
    товара не должен меняться сам собой. Включается отдельно, в панели.

    Возвращает (канал, текст ошибки выпуска ссылки). Канал записывается в
    любом случае — потерять находку из-за ссылки нельзя.

    Ссылка выпускается только если её ещё нет. Событие о правах бота
    приходит не один раз: канал переименовали, права переназначили, бота
    убрали и вернули. Выпускать новую ссылку на каждое такое событие
    значит плодить ссылки на один канал — старые при этом продолжают
    работать, и понять, какая у кого, уже невозможно.
    """
    existing = await session.scalar(select(Channel).where(Channel.chat_id == chat.id))
    missing = missing_rights(member) if member is not None else []

    invite_url, link_error = "", ""
    if (existing is None or not existing.invite_url) and "invite" not in missing:
        invite_url, link_error = await build_invite_url(bot, chat.id)

    worked = existing is not None and works(existing)
    if existing is not None:
        existing.title = chat.title or existing.title
        existing.username = getattr(chat, "username", None)
        if invite_url:
            existing.invite_url = invite_url
        existing.bot_is_admin = True
        existing.missing_rights = missing
        existing.checked_at = cfg.now_local()
        session.add(existing)
        channel = existing
    else:
        channel = Channel(
            chat_id=chat.id,
            title=chat.title or str(chat.id),
            username=getattr(chat, "username", None),
            invite_url=invite_url,
            is_active=False,
            bot_is_admin=True,
            missing_rights=missing,
            checked_at=cfg.now_local(),
        )
        session.add(channel)

    await session.flush()
    if works(channel) and not worked:
        await _invite_waiting(session, channel)
    return channel, link_error


async def mark_admin_lost(session: AsyncSession, channel: Channel) -> None:
    """Бота лишили прав. Канал не удаляем: он мог быть рабочим, и молча
    выкинуть его из состава товара нельзя."""
    channel.bot_is_admin = False
    session.add(channel)
    await session.flush()
    log.warning("Потеряны права администратора в канале «%s»", channel.title)


async def set_active(session: AsyncSession, channel: Channel, active: bool) -> None:
    problem = problem_of(channel) if active else None
    if problem and (problem[2] == "danger" or not channel.invite_url):
        raise ValueError(problem[1])
    turned_on = active and not channel.is_active
    channel.is_active = active
    session.add(channel)
    await session.flush()
    if turned_on:
        await _invite_waiting(session, channel)
    log.info("Канал «%s» %s", channel.title, "включён" if active else "выключен")


async def _invite_waiting(session: AsyncSession, channel: Channel) -> None:
    """Канал заработал: впустить и позвать тех, кто заплатил раньше.

    Бот обещал им: «пришлём ссылку сразу, как он будет готов». У кого ссылка
    уже есть, второй раз её не получит, но зависшую заявку задача одобрит.
    """
    inside = select(ChannelMember.user_id).where(
        ChannelMember.channel_id == channel.id,
        ChannelMember.status == ChannelMemberStatus.approved,
    )
    waiting = await session.scalars(
        select(Entitlement.user_id)
        .join(BotUser, BotUser.id == Entitlement.user_id)
        .where(
            Entitlement.feature == channel.access_code,
            Entitlement.revoked_at.is_(None),
            BotUser.is_blocked.is_(False),
            Entitlement.user_id.not_in(inside),
        )
        .distinct()
    )
    for user_id in waiting:
        session.add(
            Job(type=JobType.channel_invite, status=JobStatus.queued, payload={"user_id": user_id})
        )
    await session.flush()


async def mark_invited(session: AsyncSession, user_id: int, channels: Iterable[Channel]) -> None:
    """Ссылка на канал ушла человеку."""
    for channel in channels:
        row = await member_row(session, user_id, channel.id)
        row.invite_sent_at = cfg.now_local()
    await session.flush()


async def invited_since(
    session: AsyncSession, user_id: int, channels: list[Channel], since: datetime | None
) -> bool:
    """Все ли эти ссылки человек уже получил (после указанного времени)."""
    rows = await session.scalars(
        select(ChannelMember).where(
            ChannelMember.user_id == user_id,
            ChannelMember.channel_id.in_([channel.id for channel in channels]),
            ChannelMember.invite_sent_at.is_not(None),
        )
    )
    fresh = [row for row in rows if since is None or row.invite_sent_at >= since]
    return len(fresh) == len(channels)


async def retry_missing_links(bot: Bot, session: AsyncSession) -> int:
    """Досоздать ссылки каналам, где их не удалось выпустить сразу.

    Вызывается воркером обслуживания: если в момент добавления бота
    Telegram ещё не считал его участником канала, со второго-третьего
    захода ссылка обычно выпускается без вмешательства человека.
    """
    pending = list(
        (
            await session.scalars(
                select(Channel).where(
                    Channel.bot_is_admin.is_(True),
                    (Channel.invite_url.is_(None)) | (Channel.invite_url == ""),
                )
            )
        ).all()
    )
    if not pending:
        return 0

    fixed = 0
    for channel in pending:
        if "invite" in (channel.missing_rights or []):
            continue  # права выдаёт человек, повтор здесь не поможет
        url, _error = await build_invite_url(bot, channel.chat_id)
        if url:
            channel.invite_url = url
            await session.flush()
            if works(channel):
                await _invite_waiting(session, channel)
            fixed += 1

    if fixed:
        log.info("Досоздано ссылок для каналов: %s", fixed)
    return fixed


# ---------------------------------------------------------------------------
#  Участники и заявки
# ---------------------------------------------------------------------------


async def member_row(
    session: AsyncSession, user_id: int, channel_id: int
) -> ChannelMember:
    """Запись о человеке в канале. Создаётся при первом обращении."""
    # Заявка и выдача ссылки могут прийтись на одну секунду: строка одна
    await session.execute(
        pg_insert(ChannelMember)
        .values(user_id=user_id, channel_id=channel_id)
        .on_conflict_do_nothing(
            index_elements=[ChannelMember.user_id, ChannelMember.channel_id]
        )
    )
    return await session.scalar(
        select(ChannelMember).where(
            ChannelMember.user_id == user_id,
            ChannelMember.channel_id == channel_id,
        )
    )


async def _approve(bot: Bot, chat_id: int, user_id: int) -> tuple[bool, str]:
    """Впустить человека. Возвращает (он в канале, причина).

    (True, …) — только если он действительно внутри: заявку одобрили сейчас
    или раньше. (False, "") — заявки нет и в канале его нет, это не сбой.
    """
    try:
        await bot.approve_chat_join_request(chat_id, user_id)
        return True, ""
    except TelegramBadRequest as exc:
        message = str(exc)
        if ALREADY_MEMBER in message:
            return True, "уже в канале"
        if NO_REQUEST not in message:
            return False, message
    except Exception as exc:  # noqa: BLE001
        return False, str(exc) or type(exc).__name__

    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except TelegramBadRequest:
        return False, ""  # Telegram его в этом канале не знает
    except Exception as exc:  # noqa: BLE001
        return False, str(exc) or type(exc).__name__
    inside = getattr(member, "status", "") in ("member", *ADMIN_STATUSES)
    return inside, "уже в канале" if inside else ""


async def _decline(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Отклонить заявку. «Уже обработана» — тоже успех: заявки больше нет."""
    try:
        await bot.decline_chat_join_request(chat_id, user_id)
        return True
    except TelegramBadRequest as exc:
        if ALREADY_MEMBER in str(exc) or NO_REQUEST in str(exc):
            return True
        log.error("Не удалось отклонить заявку от %s: %s", user_id, exc)
        return False
    except Exception as exc:  # noqa: BLE001
        log.error("Не удалось отклонить заявку от %s: %s", user_id, exc)
        return False


async def _notify_declined(
    bot: Bot, session: AsyncSession, chat_id: int, channel: Channel, name: str
) -> None:
    """Сказать человеку, почему не пустили и что делать.

    Молча отклонённая заявка — худший вариант: человек не понимает, что
    произошло. Не дошло — не беда: заявку всё равно отклоняем.
    """
    text = await bot_blocks.fragment(
        session, "access", "join_declined",
        title=bot_blocks.esc(channel.title), name=bot_blocks.esc(name),
    )
    try:
        await bot.send_message(chat_id, text)
    except Exception as exc:  # noqa: BLE001
        log.info("Не удалось написать %s об отклонении заявки: %s", chat_id, exc)


async def decide(session: AsyncSession, bot: Bot, request) -> str:
    """Решение по заявке: пускаем или отклоняем.

    Решает оплата, а не ссылка: ссылку могли переслать, а право куплено
    конкретным telegram id. Решение пишется в журнал — спорную ситуацию
    «я оплатил, а меня не пустили» разбирать больше нечем, потому что
    решение принимает бот, а не человек.
    """
    chat_id = request.chat.id
    user_id = request.from_user.id

    channel = await get_by_chat_id(session, chat_id)
    if channel is None:
        # Бота добавили администратором в чужой канал и там подали заявку.
        # Не наше дело: молча уходим, иначе бот начнёт распоряжаться
        # каналами, о которых продукт ничего не знает.
        log.info("Заявка в неизвестный канал %s от %s — пропущена", chat_id, user_id)
        return "канал не наш"

    # Человек по пересланной ссылке мог ни разу не открыть бота. Карточки у
    # него нет, а без неё нет и купленного доступа.
    known = await session.get(BotUser, user_id) is not None
    row = await member_row(session, user_id, channel.id) if known else None
    if row is not None:
        row.status = ChannelMemberStatus.requested

    await events.log_event(
        session,
        EventKind.join_requested,
        user_id,
        {"channel": channel.title, "chat_id": chat_id},
    )

    # Право берётся у канала, а не задано в коде: курсов несколько, и
    # оплата одного не должна пускать в канал другого.
    paid = row is not None and await entitlements.has(session, user_id, channel.access_code)
    if not paid:
        # Сначала пишем, потом отклоняем: незнакомому человеку Telegram
        # разрешает боту написать, только пока его заявка не обработана.
        await _notify_declined(
            bot, session, getattr(request, "user_chat_id", None) or user_id, channel,
            request.from_user.first_name or "",
        )
        ok = await _decline(bot, chat_id, user_id)
        if row is not None:
            row.status = ChannelMemberStatus.declined if ok else ChannelMemberStatus.requested
            row.decided_at = cfg.now_local() if ok else None

        await events.log_event(
            session,
            EventKind.join_declined,
            user_id,
            {"channel": channel.title, "reason": "доступ не оплачен", "auto": True},
        )
        await session.flush()
        log.info(
            "Заявка от %s в «%s» отклонена: доступ не оплачен", user_id, channel.title
        )
        return "отклонена: не оплачено"

    ok, reason = await _approve(bot, chat_id, user_id)
    if not ok and not reason:
        await session.flush()
        return "заявки уже нет"
    if not ok:
        log.error(
            "Не удалось одобрить заявку от %s в «%s»: %s", user_id, channel.title, reason
        )
        # Человек заплатил и стоит под дверью. Второй раз Telegram о заявке
        # не напомнит, поэтому повторяем сами, через очередь.
        session.add(
            Job(
                type=JobType.approve_join,
                status=JobStatus.queued,
                payload={"user_id": user_id, "chat_id": chat_id},
            )
        )
        await session.flush()
        return f"не одобрена, повторим: {reason}"

    await _mark_approved(session, row, channel, reason or "по оплате")
    return "одобрена"


async def _mark_approved(
    session: AsyncSession, row: ChannelMember, channel: Channel, note: str
) -> None:
    row.status = ChannelMemberStatus.approved
    row.decided_at = cfg.now_local()
    await events.log_event(
        session,
        EventKind.join_approved,
        row.user_id,
        {"channel": channel.title, "note": note},
    )
    await session.flush()
    log.info("Заявка от %s в «%s» одобрена: %s", row.user_id, channel.title, note)


async def approve_again(session: AsyncSession, bot: Bot, user_id: int, chat_id: int) -> str:
    """Повторить одобрение, которое не прошло. Неудача поднимает ошибку."""
    channel = await get_by_chat_id(session, chat_id)
    if channel is None or not await entitlements.has(session, user_id, channel.access_code):
        return "одобрять уже нечего"
    ok, reason = await _approve(bot, chat_id, user_id)
    if not ok and not reason:
        return "заявки уже нет, человек может подать её снова"
    if not ok:
        raise RuntimeError(f"Заявка в «{channel.title}» не одобрена: {reason}")
    row = await member_row(session, user_id, channel.id)
    await _mark_approved(session, row, channel, reason or "со второй попытки")
    return "заявка одобрена"


# ---------------------------------------------------------------------------
#  Удаление из канала
# ---------------------------------------------------------------------------

# Telegram отвечает так, когда человека в канале и не было
NOT_A_MEMBER = ("PARTICIPANT_ID_INVALID", "USER_NOT_PARTICIPANT", "user not found")
# А так — когда он там администратор или владелец
IS_ADMIN = ("administrator of the chat", "chat owner", "USER_ADMIN_INVALID")


def queue_removal(
    session: AsyncSession, user_id: int, feature: str, *, created_by: str | None = None
) -> bool:
    """Доступ закрыт: поручить боту убрать человека из канала.

    Без этого закрытие доступа ничего не закрывает: вошедший однажды читал
    бы канал и после возврата денег. False — право не про канал.
    """
    if not access_codes.is_channel(feature):
        return False
    session.add(
        Job(
            type=JobType.remove_from_channel,
            status=JobStatus.queued,
            payload={"user_id": user_id, "chat_id": access_codes.chat_id_of(feature)},
            created_by=created_by,
        )
    )
    return True


async def remove_member(session: AsyncSession, bot: Bot, user_id: int, chat_id: int) -> str:
    """Удалить из канала. Блокировка тут же снимается: человек сможет
    купить доступ заново и подать заявку."""
    if await entitlements.has(session, user_id, access_codes.channel(chat_id)):
        return "доступ уже открыли снова, человек остаётся"

    channel = await get_by_chat_id(session, chat_id)
    try:
        await bot.ban_chat_member(chat_id, user_id)
        await bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    except TelegramBadRequest as exc:
        message = str(exc)
        if any(marker in message for marker in IS_ADMIN):
            return "это администратор канала, убрать его может только владелец"
        if not any(marker in message for marker in NOT_A_MEMBER):
            raise

    if channel is not None:
        row = await member_row(session, user_id, channel.id)
        row.status = ChannelMemberStatus.kicked
        row.decided_at = cfg.now_local()
    await events.log_event(
        session,
        EventKind.channel_removed,
        user_id,
        {"channel": channel.title if channel else str(chat_id)},
    )
    await session.flush()
    return "удалён из канала"


async def approve_pending(session: AsyncSession, bot: Bot, user_id: int) -> int:
    """Одобрить висящие заявки человека. Вызывается после оплаты.

    Порядок «сначала заявка, потом оплата» встречается не реже обратного:
    человек получил ссылку от знакомого, попросился, потом купил. Без
    этого вызова он остался бы снаружи с оплаченным доступом.

    Одобряем во всех каналах, которые человек оплатил, а не только там,
    где нашли заявку: узнать о висящей заявке иначе нельзя, Telegram не
    отдаёт их списком. А вот в неоплаченный канал лезть нельзя: заявка туда
    может висеть, и одобрить её означало бы впустить бесплатно.
    """
    owned = await entitlements.active_features(session, user_id)
    approved = 0
    for channel in await active(session, owned):
        ok, reason = await _approve(bot, channel.chat_id, user_id)
        if not ok:
            # Заявки нет — штатная ситуация: человек ещё не нажимал ссылку
            continue

        row = await member_row(session, user_id, channel.id)
        if row.status is ChannelMemberStatus.approved:
            continue

        row.status = ChannelMemberStatus.approved
        row.decided_at = cfg.now_local()
        await events.log_event(
            session,
            EventKind.join_approved,
            user_id,
            {"channel": channel.title, "note": reason or "после оплаты"},
        )
        approved += 1
        log.info(
            "Висящая заявка от %s в «%s» одобрена после оплаты", user_id, channel.title
        )

    if approved:
        await session.flush()
    return approved


async def invite_link_for(
    session: AsyncSession, bot: Bot, features: Iterable[str] | None = None
) -> list[Channel]:
    """Каналы со ссылками, которые отправляются покупателю.

    Канал без ссылки в выдачу не попадает: сообщение «вот ваш канал» без
    ссылки бесполезно, а чинить это должен оператор, а не покупатель.
    """
    channels = await active(session, features)
    ready = [channel for channel in channels if channel.invite_url]
    if len(ready) != len(channels):
        await retry_missing_links(bot, session)
        ready = [
            channel
            for channel in await active(session, features)
            if channel.invite_url
        ]
    return ready
