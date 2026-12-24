"""Очередь задач и обслуживание.

Зачем очередь. Уведомление об оплате приходит в веб-приложение, а писать
в Telegram должен один процесс — тот, у которого ограничитель скорости
отправки. Если слать из обоих, поток удваивается и Telegram выдаёт 429,
а при настойчивости — бан. Поэтому приложение ставит задачу, а бот её
исполняет.

Задачи берутся с `FOR UPDATE SKIP LOCKED`: даже если воркеров окажется
два (перезапуск внахлёст, случайно поднятый второй контейнер), одну
задачу они не выполнят дважды. Проверка «взять, если статус queued»
такой гарантии не даёт.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta

from aiogram import Bot
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from aiogram.types import InlineKeyboardMarkup

from app import access_codes
from app.bot import screens
from app.bot.show import send_file
from app.config import settings
from app.enums import JobStatus, JobType
from app.models import BotUser, BroadcastMessage, Job, Payment
from app.services import alerts, bot_blocks, channels, entitlements, payments, tokens, users
from app.services import settings_service as cfg
from app.services.sender import Sender

log = logging.getLogger(__name__)

# Паузы между попытками, в секундах. Попыток на одну больше, чем пауз.
#
# Без пауз три попытки сгорают за секунды, а Telegram бывает недоступен
# часами. Поэтому то, за что человек заплатил, повторяем около суток, а
# остальное — недолго.
RETRY_DELAYS = (30, 120)
PATIENT_DELAYS = (30, 120, 600, 1800, 3600, 10800, 21600, 43200)
PATIENT = {
    JobType.notify_payment,
    JobType.channel_invite,
    JobType.grant_access,
    JobType.approve_join,
    JobType.remove_from_channel,
    JobType.send_receipt,
}

# Длинная задача отмечается раз в полминуты. Молчит дольше пяти минут —
# процесс умер. Молчит дольше шести часов — продолжать поздно: рассылка
# «только сегодня» на следующий день хуже, чем никакой.
HEARTBEAT_SECONDS = 30
STALE_AFTER = timedelta(minutes=5)
TOO_LATE_AFTER = timedelta(hours=6)


def _delays(job_type: JobType) -> tuple[int, ...]:
    return PATIENT_DELAYS if job_type in PATIENT else RETRY_DELAYS


# ---------------------------------------------------------------------------
#  Исполнение задач
# ---------------------------------------------------------------------------


async def _notify_payment(
    session: AsyncSession, bot: Bot, sender: Sender, payload: dict
) -> str:
    """Сказать человеку, что оплата прошла, и показать купленное."""
    payment = await session.get(Payment, int(payload["payment_id"]))
    if payment is None:
        return "платёж исчез"

    text, markup = await screens.access_screen(session, bot, payment.user_id)
    head = await bot_blocks.text(
        session,
        "paid",
        title=bot_blocks.esc(payment.tariff_title) or "доступ",
        name=await bot_blocks.name_of(session, payment.user_id),
    )
    await bot_blocks.track(session, "paid", payment.user_id)
    message = f"{head}\n\n{text}"

    result = await sender.send(payment.user_id, message, markup)
    if result.blocked:
        await users.mark_blocked(session, payment.user_id)
        return "человек заблокировал бота"
    if not result.ok:
        raise RuntimeError(f"Telegram отказал: {result.error}")
    await _note_invites(session, payment.user_id)

    # Файлы тарифа приходят сразу. Ошибку не поднимаем: повтор задачи
    # прислал бы сообщение об оплате второй раз, а файл есть и в /menu.
    bought = await entitlements.features_of_tariff(session, payment.tariff_id, payment.tariff_code)
    for item in await screens.owned_files(session, bought):
        if await entitlements.has(session, payment.user_id, access_codes.file(item.id)):
            await send_file(session, bot, payment.user_id, item)
    return "сообщение об оплате отправлено"


async def _note_invites(session: AsyncSession, user_id: int) -> None:
    """Экран доступов ушёл: ссылки на готовые каналы у человека есть."""
    owned = await entitlements.active_features(session, user_id)
    ready = [item for item in await channels.active(session, owned) if item.invite_url]
    await channels.mark_invited(session, user_id, ready)


async def _channel_invite(
    session: AsyncSession, bot: Bot, sender: Sender, payload: dict
) -> str:
    """Выдать доступ в канал: одобрить висящую заявку и прислать ссылку.

    Сначала одобрение, потом ссылка. Порядок важен: человек мог нажать
    ссылку до оплаты и получить отказ, а теперь заплатил — его заявки
    уже нет, но если она ещё висит, он войдёт без второго нажатия.

    Обычно ссылка уже ушла вместе с сообщением об оплате. Тогда второе
    такое же сообщение не нужно: эта задача страхует первую.
    """
    user_id = int(payload["user_id"])
    payment = await session.get(Payment, int(payload.get("payment_id") or 0))

    approved = await channels.approve_pending(session, bot, user_id)
    owned = await entitlements.active_features(session, user_id)
    ready = await channels.invite_link_for(session, bot, owned)

    if not ready:
        log.error("Доступ к каналу оплачен, но готового канала нет (%s)", user_id)
        await alerts.notify(
            "Человек получил доступ к каналу, а выдать ссылку бот не может: канал не готов.\n\n"
            "Откройте раздел «Каналы», там написано, что исправить. Как только канал заработает, "
            "бот пришлёт ссылку сам.",
            key="channel-not-ready",
            bot=bot,
            owners=True,
        )
        result = await sender.send(
            user_id, await bot_blocks.fragment(session, "access", "channel_wait")
        )
        return "канал не готов" if result.ok else "канал не готов, и сообщение не ушло"

    if approved:
        # Заявка уже одобрена — ссылка не нужна, человек в канале
        return f"висящих заявок одобрено: {approved}"
    if await channels.invited_since(session, user_id, ready, payment.granted_at if payment else None):
        return "ссылка уже отправлена"

    text, markup = await screens.access_screen(session, bot, user_id)
    result = await sender.send(user_id, text, markup)
    if result.blocked:
        await users.mark_blocked(session, user_id)
        return "человек заблокировал бота"
    if not result.ok:
        raise RuntimeError(f"Telegram отказал: {result.error}")
    await channels.mark_invited(session, user_id, ready)
    return "ссылка на канал отправлена"


async def _grant_access(
    session: AsyncSession, bot: Bot, sender: Sender, payload: dict
) -> str:
    """Доступ выдал оператор руками — сообщить человеку."""
    user_id = int(payload["user_id"])

    await channels.approve_pending(session, bot, user_id)
    text, markup = await screens.access_screen(session, bot, user_id)

    name = await bot_blocks.name_of(session, user_id)
    if payload.get("tokens"):
        head = await bot_blocks.fragment(
            session, "granted", "tokens", tokens=tokens.label(int(payload["tokens"])), name=name
        )
    else:
        head = await bot_blocks.text(session, "granted", name=name)
    await bot_blocks.track(session, "granted", user_id)
    result = await sender.send(user_id, f"{head}\n\n{text}", markup)
    if result.blocked:
        await users.mark_blocked(session, user_id)
        return "человек заблокировал бота"
    if not result.ok:
        raise RuntimeError(f"Telegram отказал: {result.error}")
    await _note_invites(session, user_id)
    return "сообщение отправлено"


async def _approve_join(
    session: AsyncSession, bot: Bot, sender: Sender, payload: dict
) -> str:
    """Заявка оплатившего не одобрилась с первого раза."""
    return await channels.approve_again(
        session, bot, int(payload["user_id"]), int(payload["chat_id"])
    )


async def _remove_from_channel(
    session: AsyncSession, bot: Bot, sender: Sender, payload: dict
) -> str:
    """Доступ закрыли: убрать человека из канала.

    О первой же неудаче говорим владельцу. Чаще всего у бота нет прав, и
    выдать их может только человек, а повторы тем временем дождутся.
    """
    user_id, chat_id = int(payload["user_id"]), int(payload["chat_id"])
    try:
        return await channels.remove_member(session, bot, user_id, chat_id)
    except Exception as exc:
        channel = await channels.get_by_chat_id(session, chat_id)
        title = channel.title if channel else str(chat_id)
        await alerts.notify(
            f"Доступ закрыт, но бот не смог удалить человека (id {user_id}) из канала "
            f"«{bot_blocks.esc(title)}».\n\nОтвет Telegram: {bot_blocks.esc(str(exc)[:200])}\n\n"
            "Проверьте, что бот — администратор канала и может удалять подписчиков. "
            "Он попробует ещё несколько раз в течение суток. Быстрее удалить вручную.",
            key=f"channel-remove-{chat_id}-{user_id}",
            bot=bot,
            owners=True,
        )
        raise


async def _send_receipt(
    session: AsyncSession, bot: Bot, sender: Sender, payload: dict
) -> str:
    """Вручить покупателю чек из «Моего налога».

    Продавец на НПД обязан передать чек покупателю (ст. 14 закона
    422-ФЗ), а ЮKassa с 29.12.2025 перестала пробивать чеки
    за самозанятых. Почты у нас нет: бот её не спрашивает, чтобы
    не удлинять покупку. Значит единственный надёжный канал это тот же
    чат, где человек оплачивал.
    """
    payment = await session.get(Payment, int(payload["payment_id"]))
    if payment is None:
        return "платёж исчез"

    url = (payload.get("url") or "").strip()
    if not url:
        raise ValueError("В задаче нет ссылки на чек")

    text = await bot_blocks.text(
        session, "receipt", url=bot_blocks.esc(url), name=await bot_blocks.name_of(session, payment.user_id)
    )
    await bot_blocks.track(session, "receipt", payment.user_id)
    rows = await bot_blocks.custom_rows(session, "receipt")
    markup = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    result = await sender.send(payment.user_id, text, markup)

    if result.blocked:
        await users.mark_blocked(session, payment.user_id)
        return "человек заблокировал бота"
    if not result.ok:
        raise RuntimeError(f"Telegram отказал: {result.error}")

    # Отметка ставится только после успешной отправки: иначе платёж
    # выпал бы из списка «чек не отправлен», а покупатель его так
    # и не получил.
    payment.receipt_sent_at = cfg.now_local()
    await session.flush()
    return "чек отправлен"


# ---------------------------------------------------------------------------
#  Рассылка и её отзыв
# ---------------------------------------------------------------------------
#
# Эти задачи длинные: тысяча получателей — это минуты. Поэтому у них свои
# сессии на каждую пачку и отчёт о ходе работы в саму задачу, который
# панель показывает полосой прогресса.


async def enqueue(
    session: AsyncSession,
    job_type: JobType,
    payload: dict | None = None,
    created_by: str = "",
    run_after=None,
) -> Job:
    job = Job(
        type=job_type,
        status=JobStatus.queued,
        payload=payload or {},
        created_by=created_by or None,
        run_after=run_after,
    )
    session.add(job)
    await session.commit()
    await session.refresh(job)
    log.info("Задача #%s поставлена в очередь: %s", job.id, job_type.value)
    return job


async def has_active(session: AsyncSession, job_type: JobType) -> bool:
    """Идёт ли уже такая задача — чтобы не запустить рассылку дважды."""
    found = await session.scalar(
        select(Job.id).where(
            Job.type == job_type,
            Job.status.in_([JobStatus.queued, JobStatus.running]),
        )
    )
    return found is not None


# ---------------------------------------------------------------------------
#  Что не дошло до людей
# ---------------------------------------------------------------------------

DELIVERIES = (
    JobType.notify_payment,
    JobType.channel_invite,
    JobType.grant_access,
    JobType.approve_join,
    JobType.remove_from_channel,
)


async def undelivered(session: AsyncSession, user_id: int | None = None) -> list[dict]:
    """Выдачи, которые не удались: бот ещё пробует или уже сдался."""
    rows = await session.scalars(
        select(Job)
        .where(
            Job.type.in_(DELIVERIES),
            or_(
                Job.status == JobStatus.failed,
                (Job.status == JobStatus.queued) & Job.error.is_not(None),
            ),
        )
        .order_by(Job.id.desc())
        .limit(200)
    )
    result = []
    for job in rows:
        payload = job.payload or {}
        person = payload.get("user_id")
        if person is None and payload.get("payment_id"):
            payment = await session.get(Payment, int(payload["payment_id"]))
            person = payment.user_id if payment else None
        if person is None or (user_id is not None and person != user_id):
            continue
        user = await session.get(BotUser, person)
        channel = (
            await channels.get_by_chat_id(session, payload["chat_id"])
            if payload.get("chat_id") else None
        )
        result.append(
            {
                "id": job.id,
                "title": job.type.label,
                "user_id": person,
                "user_name": " ".join(
                    filter(None, (user.first_name, user.last_name))
                ) if user else "",
                "channel": channel.title if channel else "",
                "reason": _human(job.error or ""),
                "error": job.error or "",
                "attempts": job.attempts or 0,
                "next_at": cfg.local_iso(job.run_after)
                if job.status is JobStatus.queued and job.run_after else None,
            }
        )
    return result


def _human(error: str) -> str:
    low = error.lower()
    if "not enough rights" in low or "chat_admin_required" in low:
        return "Боту не хватает прав в канале. Нажмите «Проверить» у этого канала."
    if "not a member" in low or "chat not found" in low or "kicked" in low:
        return "Бота нет в этом канале. Добавьте его администратором."
    if "network" in low or "timeout" in low or "обрыв" in low or "reset by peer" in low:
        return "Telegram не отвечал."
    return "Telegram отказал."


async def _delivery(session: AsyncSession, job_id: int) -> Job | None:
    job = await session.get(Job, job_id, with_for_update=True)
    if job is None or job.type not in DELIVERIES or job.status not in (
        JobStatus.failed, JobStatus.queued
    ):
        return None
    return job


async def retry_delivery(session: AsyncSession, job_id: int) -> bool:
    """Повторить сейчас. Оплату это не трогает: задача только выдаёт доступ."""
    job = await _delivery(session, job_id)
    if job is None:
        return False
    job.status, job.attempts, job.run_after, job.finished_at = JobStatus.queued, 0, None, None
    await session.flush()
    return True


async def drop_delivery(session: AsyncSession, job_id: int) -> bool:
    """Владелец разобрался сам: больше не повторять и не показывать."""
    job = await _delivery(session, job_id)
    if job is None:
        return False
    job.status, job.finished_at = JobStatus.cancelled, func.now()
    await session.flush()
    return True


async def _progress_writer(session_factory: async_sessionmaker, job_id: int):
    async def report(current: int, total: int, text: str = "") -> None:
        async with session_factory() as session:
            job = await session.get(Job, job_id)
            if job is None:
                return
            job.progress_current = current
            job.progress_total = total
            job.progress_text = text[:256] or None
            await session.commit()

    return report


async def _run_broadcast(
    bot: Bot, session_factory: async_sessionmaker, sender: Sender, job: Job
) -> dict:
    """Разослать текст выбранному сегменту.

    Получатели берутся из того же определения сегмента, что показано
    оператору в панели (segments.py). Своего запроса здесь нет намеренно:
    два разных запроса однажды разошлись бы, и сообщение ушло бы не тем.
    """
    from app.bot.keyboards import broadcast_kb
    from app.services import bot_blocks
    from app.services import segments as segment_service

    payload = job.payload or {}
    text = (payload.get("text") or "").strip()
    if not text and not payload.get("block"):
        raise ValueError("Пустой текст рассылки")

    segment = segment_service.get(payload.get("segment"))
    report = await _progress_writer(session_factory, job.id)

    async with session_factory() as session:
        user_ids = list(
            (await session.scalars(segment_service.recipient_ids_query(segment))).all()
        )
        # Рассылку мог прервать перезапуск. Кому уже ушло, второй раз не шлём.
        reached = set(
            await session.scalars(
                select(BroadcastMessage.chat_id).where(BroadcastMessage.job_id == job.id)
            )
        )
        user_ids = [user_id for user_id in user_ids if user_id not in reached]
        # Подстановки те же, что и везде: «{contact}» в рассылке должен
        # стать контактом, а не уйти к сотне людей фигурными скобками.
        text = screens.safe_format(text, **await screens.values(session))
        await bot_blocks.load(session)

    markup = broadcast_kb(payload.get("button") == "buy")

    total = len(user_ids) + len(reached)
    planned = payload.get("planned")
    if planned is not None and planned != total:
        log.info(
            "Рассылка #%s: получателей %s вместо %s на момент постановки",
            job.id, total, planned,
        )

    sent = len(reached)
    blocked = failed = 0

    # Сообщение из редактора блоков: свои кнопки, вложение и имя каждого
    # получателя. Без него — прежняя рассылка одним текстом.
    block_key = payload.get("block")
    names: dict[int, str] = {}
    media = None
    file_ref = None
    if block_key:
        from aiogram.types import BufferedInputFile

        from app.models import BotMedia

        async with session_factory() as session:
            rows = await session.execute(
                select(BotUser.id, BotUser.first_name).where(BotUser.id.in_(user_ids))
            )
            names = {uid: bot_blocks.esc(first or "") for uid, first in rows.all()}
            media_id = await bot_blocks.media_of(session, block_key)
            media = await session.get(BotMedia, media_id) if media_id else None
            if media is not None:
                await session.refresh(media, ["data"])
                file_ref = media.file_id or BufferedInputFile(media.data, filename=media.filename)

    for index, user_id in enumerate(user_ids, start=len(reached) + 1):
        if block_key:
            async with session_factory() as session:
                text, markup, _ = await bot_blocks.render(session, block_key, names.get(user_id, ""))
            if media is not None:
                result = await sender.send_media(user_id, text, markup, media.kind, file_ref)
                if result.ok and result.file_id and not isinstance(file_ref, str):
                    # Файл загружен один раз, дальше идёт по file_id
                    file_ref = result.file_id
                    async with session_factory() as session:
                        stored = await session.get(BotMedia, media.id)
                        if stored is not None and not stored.file_id:
                            stored.file_id = result.file_id
                            await session.commit()
            else:
                result = await sender.send(user_id, text, reply_markup=markup)
        else:
            result = await sender.send(user_id, text, reply_markup=markup)
        if result.ok:
            sent += 1
            # Записываем сразу, а не пачкой: по этим строкам прерванная
            # рассылка знает, кому писать уже не нужно. Коммит на сообщение
            # незаметен, скорость всё равно ограничивает Telegram.
            async with session_factory() as session:
                session.add_all(
                    BroadcastMessage(job_id=job.id, chat_id=user_id, message_id=message_id)
                    for message_id in result.message_ids or [result.message_id]
                    if message_id is not None
                )
                await session.commit()
        elif result.blocked:
            blocked += 1
            async with session_factory() as session:
                await users.mark_blocked(session, user_id)
                await session.commit()
        else:
            failed += 1

        if index % 50 == 0 or index == total:
            await report(index, total, f"Отправлено {sent} из {total}")

    return {
        "segment": segment.key,
        "segment_title": segment.title,
        "planned": planned,
        "total": total,
        "sent": sent,
        "blocked": blocked,
        "failed": failed,
    }


async def _run_revoke(
    bot: Bot, session_factory: async_sessionmaker, sender: Sender, job: Job
) -> dict:
    """Удалить разосланное сообщение у получателей.

    Telegram разрешает боту удалять свои сообщения только 48 часов,
    поэтому часть удалений неизбежно провалится, и это не ошибка задачи.
    """
    source_job_id = (job.payload or {}).get("job_id")
    if not source_job_id:
        raise ValueError("В задаче нет номера рассылки")

    async with session_factory() as session:
        rows = await session.scalars(
            select(BroadcastMessage).where(
                BroadcastMessage.job_id == int(source_job_id),
                BroadcastMessage.deleted_at.is_(None),
            )
        )
        messages = list(rows.all())

    report = await _progress_writer(session_factory, job.id)
    total = len(messages)
    deleted = failed = 0

    for index, item in enumerate(messages, start=1):
        if await sender.delete(item.chat_id, item.message_id):
            deleted += 1
            async with session_factory() as session:
                fresh = await session.get(BroadcastMessage, item.id)
                if fresh is not None:
                    fresh.deleted_at = cfg.now_local()
                    await session.commit()
        else:
            failed += 1

        if index % 50 == 0 or index == total:
            await report(index, total, f"Удалено {deleted} из {total}")

    return {"job_id": int(source_job_id), "total": total, "deleted": deleted, "failed": failed}


# Длинные задачи: свои сессии и итог словарём для панели
LONG_HANDLERS = {
    JobType.broadcast: _run_broadcast,
    JobType.revoke_broadcast: _run_revoke,
}


HANDLERS = {
    JobType.notify_payment: _notify_payment,
    JobType.channel_invite: _channel_invite,
    JobType.grant_access: _grant_access,
    JobType.approve_join: _approve_join,
    JobType.remove_from_channel: _remove_from_channel,
    JobType.send_receipt: _send_receipt,
}


# ---------------------------------------------------------------------------
#  Воркер
# ---------------------------------------------------------------------------


async def _claim(session: AsyncSession, long: bool | None) -> Job | None:
    """Взять одну задачу так, чтобы её не взял никто другой."""
    kind = Job.type.in_(LONG_HANDLERS)
    job = await session.scalar(
        select(Job)
        .where(
            Job.status == JobStatus.queued,
            # Отложенная рассылка и повтор не берутся раньше своего времени
            or_(Job.run_after.is_(None), Job.run_after <= func.now()),
            *([] if long is None else [kind if long else ~kind]),
        )
        .order_by(Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job is None:
        return None

    job.status = JobStatus.running
    job.started_at = job.heartbeat_at = func.now()
    job.attempts = (job.attempts or 0) + 1
    await session.flush()
    return job


async def _record_failure(
    session_factory: async_sessionmaker, bot: Bot, job_id: int, attempts: int, exc: Exception
) -> None:
    """Отложить упавшую задачу или, если попытки кончились, закрыть её.

    Номер попытки приходит снаружи, а не читается из базы: откат неудачной
    транзакции откатил и его, и задача повторялась бы вечно и без пауз,
    не подпуская к очереди остальных.
    """
    async with session_factory() as session:
        job = await session.get(Job, job_id)
        if job is None:
            return
        delays = _delays(job.type)
        last_try = attempts > len(delays)
        job.attempts = attempts
        job.error = str(exc)[:500]
        if last_try:
            job.status = JobStatus.failed
            job.finished_at = func.now()
        else:
            job.status = JobStatus.queued
            job.run_after = cfg.now_local() + timedelta(seconds=delays[attempts - 1])
        await session.commit()

    if last_try and job.type in PATIENT:
        user_id = (job.payload or {}).get("user_id")
        payment_id = (job.payload or {}).get("payment_id")
        about = ", ".join(
            part
            for part in (
                f"заказ №{payment_id}" if payment_id else "",
                f"покупатель id {user_id}" if user_id else "",
            )
            if part
        )
        await alerts.notify(
            f"Не получилось: {job.type.label.lower()} ({about}).\n\n"
            f"Бот пробовал около суток. Последний ответ: {bot_blocks.esc(job.error)}\n\n"
            "Свяжитесь с человеком сами или откройте его карточку в панели.",
            key=f"job-failed-{job_id}",
            bot=bot,
            owners=True,
        )


async def release_stale(session_factory: async_sessionmaker) -> int:
    """Подобрать длинные задачи, чей процесс умер на полпути.

    Без этого рассылка осталась бы «выполняется» навсегда и не дала
    запустить следующую. Она продолжается с места остановки, а если прошло
    слишком много времени — закрывается с объяснением.
    """
    now = cfg.now_local()
    async with session_factory() as session:
        alive = func.coalesce(Job.heartbeat_at, Job.started_at, Job.created_at)
        rows = await session.execute(
            select(Job, alive)
            .where(Job.status == JobStatus.running, alive < now - STALE_AFTER)
            .with_for_update(of=Job, skip_locked=True)
        )
        found = 0
        for job, seen in rows.all():
            found += 1
            if seen < now - TOO_LATE_AFTER or (job.attempts or 0) > len(_delays(job.type)):
                job.status = JobStatus.failed
                job.finished_at = func.now()
                job.error = "Остановилась при перезапуске сервера. Дошло не до всех."
            else:
                job.status = JobStatus.queued
                job.run_after = None
            log.warning("Задача %s (%s) прервалась: %s", job.id, job.type.value, job.status.value)
        await session.commit()
    return found


async def _beat(session_factory: async_sessionmaker, job_id: int) -> None:
    """Отмечать, что длинная задача жива, пока её не отменят."""
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            async with session_factory() as session:
                await session.execute(
                    update(Job).where(Job.id == job_id).values(heartbeat_at=func.now())
                )
                await session.commit()
        except Exception:  # noqa: BLE001 — одна пропущенная отметка не беда
            log.exception("Задача %s: не удалось отметиться", job_id)


async def run_once(
    session_factory: async_sessionmaker, bot: Bot, sender: Sender, *, long: bool | None = None
) -> bool:
    """Выполнить одну задачу. Возвращает False, если очередь пуста.

    long — брать только рассылки (True) или только остальное (False).
    """
    async with session_factory() as session:
        job = await _claim(session, long)
        if job is None:
            return False

        long_handler = LONG_HANDLERS.get(job.type)
        if long_handler is not None:
            # Захват фиксируется сразу: длинная задача работает своими
            # сессиями, и держать эту открытой всё время рассылки нельзя.
            await session.commit()
        # Запоминаем до работы: после отката к полям задачи не обратиться
        job_id, job_type, attempts = job.id, job.type, job.attempts
        handler = HANDLERS.get(job.type)
        if long_handler is None and handler is None:
            job.status = JobStatus.failed
            job.error = f"неизвестный тип задачи: {job.type}"
            job.finished_at = func.now()
            await session.commit()
            log.error("Задача %s: %s", job.id, job.error)
            return True

        if long_handler is not None:
            await _run_long(session_factory, bot, sender, job_id, attempts, long_handler)
            return True

        try:
            note = await handler(session, bot, sender, job.payload or {})
            job.status = JobStatus.done
            job.result = {"note": note}
            job.error = None
            job.finished_at = func.now()
            await session.commit()
            log.info("Задача %s (%s): %s", job_id, job_type.value, note)
        except Exception as exc:  # noqa: BLE001
            # Откат чистит незавершённые изменения обработчика, но сама
            # задача должна остаться помеченной — иначе она потеряется.
            await session.rollback()
            log.exception("Задача %s (%s) упала: %s", job_id, job_type.value, exc)
            await _record_failure(session_factory, bot, job_id, attempts, exc)

        return True


async def _run_long(
    session_factory, bot: Bot, sender: Sender, job_id: int, attempts: int, handler
) -> None:
    """Выполнить рассылку или её отзыв и записать итог."""
    async with session_factory() as session:
        job = await session.get(Job, job_id)
    if job is None:
        return

    beat = asyncio.create_task(_beat(session_factory, job_id))
    try:
        result = await handler(bot, session_factory, sender, job)
    except Exception as exc:  # noqa: BLE001
        log.exception("Задача %s упала: %s", job_id, exc)
        await _record_failure(session_factory, bot, job_id, attempts, exc)
        return
    finally:
        beat.cancel()

    async with session_factory() as session:
        done = await session.get(Job, job_id)
        if done is not None:
            done.status = JobStatus.done
            done.result = result
            done.error = None
            done.finished_at = func.now()
            await session.commit()
    log.info("Задача %s (%s): %s", job_id, job.type.value, result)


async def worker(
    bot: Bot, session_factory: async_sessionmaker, sender: Sender, *, long: bool
) -> None:
    """Бесконечный цикл: разбирает очередь, пока бот жив.

    Воркеров два: рассылка на всю базу идёт долго, и покупатель не должен
    всё это время ждать доступ. Скорость отправки у них общая (sender).
    """
    log.info("Воркер очереди запущен, опрос раз в %s c", settings.job_tick_seconds)
    next_check = 0.0
    while True:
        try:
            if long and time.monotonic() >= next_check:
                next_check = time.monotonic() + 60
                await release_stale(session_factory)
            worked = await run_once(session_factory, bot, sender, long=long)
            if not worked:
                await asyncio.sleep(settings.job_tick_seconds)
        except asyncio.CancelledError:
            log.info("Воркер очереди остановлен")
            raise
        except Exception:  # noqa: BLE001
            # Воркер не имеет права умереть: вместе с ним встанет выдача
            # всех оплаченных доступов.
            log.exception("Воркер очереди споткнулся, продолжаем")
            await asyncio.sleep(settings.job_tick_seconds)


# ---------------------------------------------------------------------------
#  Обслуживание
# ---------------------------------------------------------------------------


async def watch_fresh_payments(session_factory: async_sessionmaker) -> None:
    """Частая проверка только что выставленных счетов.

    Нужна потому, что кнопки «Я оплатил» в боте нет. Человек возвращается
    из формы оплаты через несколько секунд, и доступ должен появиться
    сам — уведомление ЮKassa обычно успевает раньше, но если его нет
    (не настроен адрес, лежит сеть, сервер перезапускался), работает эта
    петля.

    Нагрузки она почти не создаёт: раз в несколько секунд уходит один
    SELECT, и только если он что-то нашёл — запрос к ЮKassa по каждому
    найденному счёту. Неоплаченных счетов моложе получаса в каждый момент
    единицы, иначе у продукта проблемы поинтереснее этой петли.
    """
    interval = max(5, settings.payment_watch_seconds)
    window = max(1, settings.payment_watch_minutes)
    log.info("Слежение за свежими платежами: раз в %s c", interval)

    while True:
        try:
            await asyncio.sleep(interval)
            async with session_factory() as session:
                changed = await payments.recheck_pending(
                    session, since_minutes=window
                )
                await session.commit()
            if changed:
                log.info("Свежие платежи: обновлено %s", changed)
        except asyncio.CancelledError:
            log.info("Слежение за платежами остановлено")
            raise
        except Exception:  # noqa: BLE001
            log.exception("Слежение за платежами споткнулось, продолжаем")


async def maintenance(bot: Bot, session_factory: async_sessionmaker) -> None:
    """Догоняющая проверка платежей и досоздание ссылок на каналы.

    Вебхук — не гарантия. Сервер мог лежать ровно те сутки, что ЮKassa
    повторяла уведомление; тогда человек заплатил, а доступа нет. Эта
    проверка идёт от нашей базы к API и закрывает дыру.
    """
    interval = max(60, settings.payment_recheck_seconds)
    log.info("Обслуживание запущено, проверка раз в %s c", interval)

    while True:
        try:
            await asyncio.sleep(interval)
            async with session_factory() as session:
                changed = await payments.recheck_pending(session)
                fixed = await channels.retry_missing_links(bot, session)
                await session.commit()
            if changed:
                log.info("Догоняющая проверка: платежей обновлено %s", changed)
            if fixed:
                log.info("Досоздано ссылок на каналы: %s", fixed)
        except asyncio.CancelledError:
            log.info("Обслуживание остановлено")
            raise
        except Exception:  # noqa: BLE001
            log.exception("Обслуживание споткнулось, продолжаем")
