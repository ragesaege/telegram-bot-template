"""Цепочки: сообщения, которые бот пишет сам через заданное время.

Владелец пишет тексты и задержки в панели, бот раз в минуту смотрит, кому
подошла очередь, и отправляет. Отложенных отправок заранее никто не
создаёт: получатели считаются в момент отправки. Поэтому перезапуск бота
ничего не теряет и не начинает цепочку заново, а купивший между шагами
следующего предложения купить уже не получит.

--------------------------------------------------------------------------
ПРАВИЛА, БЕЗ КОТОРЫХ ЦЕПОЧКА ВРЕДИТ

1. ПАУЗА МЕЖДУ СООБЩЕНИЯМИ СОХРАНЯЕТСЯ.

   Шаги стоят на 6, 24 и 48 часов. Человек, зашедший три дня назад,
   подходит под все три сразу: цепочку только что включили или бот
   стоял. Три сообщения подряд выглядят как поломка и стоят отписки.
   Поэтому следующий шаг уходит не раньше, чем через ту же паузу после
   предыдущего, какая задумана между ними.

2. ОКНО ОПОЗДАНИЯ.

   Шаг не отправляется, если его время прошло больше недели назад.
   Иначе включение цепочки означало бы рассылку по всей накопленной
   базе — людям, которые давно забыли про бота. Для них есть обычная
   рассылка по сегменту.

3. ТИХИЕ ЧАСЫ.

   Подошедшая ночью очередь ждёт утра.

--------------------------------------------------------------------------
ЗАПУСКИ

  зашёл в бота — всем, без условий;
  зашёл в бота и не начинал оплату;
  начал оплату и не оплатил;
  купил тариф с каналом и не вступил (свой запуск у каждого такого тарифа).

Из трёх последних человек стоит только в одном. Начал оплату — цепочка
«не купил» для него закончилась. Оплатил — закончилась «не оплатил».
Купил второй тариф — напоминаем только про последний.

Условия проверяются в момент отправки, поэтому вступивший в канал
следующего напоминания уже не получит.

--------------------------------------------------------------------------
ПРАВКИ НА ХОДУ

  текст, кнопки, файл    после публикации — всем, кому шаг ещё не ушёл
  время, выключатель     сразу; время считается от запуска, как и раньше
  новый шаг              после публикации; получат и те, чьё время прошло
                         не больше недели назад (см. правило 2)
  перенос в другой       получившие шаг второй раз его не получат
  запуск
  удаление               стирает и отметки о получении

--------------------------------------------------------------------------
НЕ ДОШЛО

Связь и сбои Telegram бот пережидает сам: ещё три попытки через 5 минут,
30 минут и 2 часа. Отказ по существу (например, битая ссылка в кнопке)
повторять бесполезно, он сразу виден в панели с причиной. Там же кнопка
«Повторить». Заблокировавший бота — не сбой, на него попытки не тратятся.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from aiogram import Bot
from sqlalchemy import and_, exists, func, not_, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import access_codes
from app.enums import DeliveryStatus, EventKind, PaymentStatus
from app.models import (
    AppSetting,
    BotBlock,
    BotMedia,
    BotUser,
    FollowupLog,
    FollowupStep,
    Payment,
    Tariff,
)
from app.services import bot_blocks, events
from app.services import settings_service as cfg
from app.services.sender import Sender, SendResult
from app.services.segments import has_paid, _not_in_channel, _owns
from app.services.users import mark_blocked

log = logging.getLogger(__name__)

# Насколько поздно ещё имеет смысл отправлять просроченный шаг
LATE_WINDOW = timedelta(days=7)

# Сколько человек обслуживаем за один проход. Ограничение защищает
# не Telegram (за этим следит ограничитель скорости), а сам проход:
# он держит соединение с базой, и растягивать его на часы незачем.
BATCH_LIMIT = 200

# Через сколько пробовать снова, если связь подвела. Дальше решает владелец.
RETRY_AFTER = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2))

EVERYONE = "all"
STARTED = "started"
ABANDONED = "abandoned_pay"
NOT_JOINED_PREFIX = "not_joined:"


def tariff_of(audience: str) -> int | None:
    """Номер тарифа, если это запуск «купил и не вступил»."""
    if audience.startswith(NOT_JOINED_PREFIX):
        tail = audience[len(NOT_JOINED_PREFIX):]
        return int(tail) if tail.isdigit() else None
    return None


async def tariff_channels(session: AsyncSession) -> dict[int, tuple[str, list[str]]]:
    """Действующие тарифы с каналами: номер → название и коды каналов.

    Тариф без каналов сюда не попадает: вступать ему некуда.
    """
    rows = await session.scalars(
        select(Tariff).where(Tariff.is_active.is_(True)).order_by(Tariff.sort_order, Tariff.id)
    )
    found: dict[int, tuple[str, list[str]]] = {}
    for tariff in rows.all():
        channels = [code for code in tariff.features if access_codes.is_channel(code)]
        if channels:
            found[tariff.id] = (tariff.title, channels)
    return found


async def lanes(session: AsyncSession) -> list[dict]:
    """Запуски для листа в панели.

    Про покупку — только когда есть что покупать: боту без тарифов эти
    запуски ни к чему, а новичка сбивают.
    """
    result = [
        {"value": EVERYONE, "label": "Всем, кто запустил бота", "after": "после запуска бота"},
    ]
    if not await session.scalar(select(Tariff.id).limit(1)):
        return result
    result += [
        {"value": STARTED, "label": "Запустил бота и не купил", "after": "после запуска бота"},
        {"value": ABANDONED, "label": "Начал оплату и не оплатил", "after": "после начала оплаты"},
    ]
    for tariff_id, (title, _) in (await tariff_channels(session)).items():
        result.append(
            {
                "value": f"{NOT_JOINED_PREFIX}{tariff_id}",
                "label": f"Купил «{title}» и не вступил в канал",
                "after": "после покупки",
            }
        )
    return result


async def active_steps(
    session: AsyncSession, audience: str | None = None
) -> list[FollowupStep]:
    # Неопубликованное напоминание не отправляем, даже если его включили
    query = (
        select(FollowupStep)
        .join(BotBlock, BotBlock.key == FollowupStep.block_key)
        .where(FollowupStep.is_active.is_(True), BotBlock.published.is_not(None))
    )
    if audience is not None:
        query = query.where(FollowupStep.audience == audience)
    rows = await session.scalars(
        query.order_by(FollowupStep.audience, FollowupStep.delay_minutes, FollowupStep.id)
    )
    return list(rows.all())


async def all_steps(session: AsyncSession) -> list[FollowupStep]:
    """Все шаги для панели, включая выключенные."""
    rows = await session.scalars(
        select(FollowupStep).order_by(
            FollowupStep.audience, FollowupStep.position, FollowupStep.delay_minutes
        )
    )
    return list(rows.all())


def _last_paid(column):
    """Значение из последней успешной оплаты человека."""
    return (
        select(column)
        .where(Payment.user_id == BotUser.id, Payment.status == PaymentStatus.succeeded)
        .order_by(func.coalesce(Payment.paid_at, Payment.created_at).desc(), Payment.id.desc())
        .limit(1)
        .scalar_subquery()
    )


def pauses(steps: list[FollowupStep]) -> dict[int, timedelta]:
    """Пауза перед каждым шагом: сколько задумано после предыдущего в ряду."""
    result: dict[int, timedelta] = {}
    previous: dict[str, int] = {}
    for step in sorted(steps, key=lambda item: (item.delay_minutes, item.id)):
        before = previous.get(step.audience)
        result[step.id] = timedelta(
            minutes=0 if before is None else step.delay_minutes - before
        )
        previous[step.audience] = step.delay_minutes
    return result


def _lane(audience: str, channels: dict[int, tuple[str, list[str]]]):
    """Точка отсчёта и условия запуска. None — такого запуска больше нет.

    Точка отсчёта у каждого запуска своя: сутки после знакомства — это
    нормальная пауза, сутки после брошенной оплаты — потерянный клиент.
    """
    tariff_id = tariff_of(audience)
    if audience == EVERYONE:
        return BotUser.created_at, []
    if audience == STARTED:
        # Начал оплату — уже следующий запуск
        return BotUser.created_at, [not_(exists().where(Payment.user_id == BotUser.id))]
    if audience == ABANDONED:
        anchor = (
            select(func.max(Payment.created_at))
            .where(Payment.user_id == BotUser.id)
            .scalar_subquery()
        )
        # Купившим не предлагают купить. Проверяем по платежам, а не по
        # отметке в профиле: деньги — факт, отметка — производная.
        return anchor, [anchor.is_not(None), not_(has_paid())]
    if tariff_id in channels:
        anchor = _last_paid(func.coalesce(Payment.paid_at, Payment.created_at))
        codes = channels[tariff_id][1]
        return anchor, [
            anchor.is_not(None),
            # Только про последнюю покупку: два тарифа — не две цепочки
            _last_paid(Payment.tariff_id) == tariff_id,
            or_(*[and_(_owns(code), _not_in_channel(code)) for code in codes]),
        ]
    # Тариф удалён, скрыт или в нём больше нет канала
    return None


def _due(
    step: FollowupStep,
    channels: dict[int, tuple[str, list[str]]],
    pause: timedelta = timedelta(0),
) -> list | None:
    """Условия: кому этот шаг положен прямо сейчас."""
    lane = _lane(step.audience, channels)
    if lane is None:
        return None
    anchor, conditions = lane

    now = cfg.now_local()
    due_before = now - timedelta(minutes=step.delay_minutes)
    own_log = and_(FollowupLog.user_id == BotUser.id, FollowupLog.step_id == step.id)
    waits_retry = exists().where(own_log, FollowupLog.status == DeliveryStatus.retry)
    retry_now = exists().where(
        own_log,
        FollowupLog.status == DeliveryStatus.retry,
        or_(FollowupLog.retry_at.is_(None), FollowupLog.retry_at <= now),
    )
    result = [
        BotUser.is_blocked.is_(False),
        BotUser.followups_enabled.is_(True),
        *conditions,
        anchor <= due_before,
        or_(
            # Ещё не отправляли, и время прошло не слишком давно
            and_(not_(exists().where(own_log)), anchor >= due_before - LATE_WINDOW),
            # Не дошло, пора пробовать снова: срок давности тут не нужен
            retry_now,
        ),
    ]
    if pause > timedelta(0):
        result.append(
            or_(
                waits_retry,
                not_(
                    exists().where(
                        FollowupLog.user_id == BotUser.id,
                        FollowupLog.step_id == FollowupStep.id,
                        FollowupStep.audience == step.audience,
                        FollowupLog.status == DeliveryStatus.sent,
                        FollowupLog.sent_at > now - pause,
                    )
                ),
            )
        )
    return result


def _candidates_query(
    step: FollowupStep,
    channels: dict[int, tuple[str, list[str]]],
    pause: timedelta = timedelta(0),
):
    conditions = _due(step, channels, pause)
    if conditions is None:
        return None
    return select(BotUser).where(and_(*conditions)).order_by(BotUser.id).limit(BATCH_LIMIT)


async def due_count(session: AsyncSession, step: FollowupStep, pause: timedelta) -> int:
    """Скольким людям шаг ушёл бы прямо сейчас. Владелец видит это до включения."""
    conditions = _due(step, await tariff_channels(session), pause)
    if conditions is None:
        return 0
    return await session.scalar(select(func.count()).select_from(BotUser).where(and_(*conditions)))


async def run_once(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    sender: Sender | None = None,
) -> int:
    """Один проход цепочки. Возвращает число отправленных сообщений.

    Собственная сессия на проход, а не переданная снаружи: проход идёт
    по расписанию в фоне и не должен держать чужую транзакцию открытой
    всё время отправки.
    """
    async with session_factory() as session:
        if not await cfg.get_bool(session, "followups_enabled"):
            return 0

        start, end = await cfg.quiet_hours(session)
        if cfg.in_quiet_hours(cfg.now_local(), start, end):
            return 0

        steps = await active_steps(session)
        if not steps:
            return 0
        channels = await tariff_channels(session)

    sender = sender or Sender(bot)
    sent_total = 0
    # Кем уже занимались в этом проходе: не больше одного сообщения за раз,
    # даже если подошла очередь в двух запусках.
    served: set[int] = set()

    pause = pauses(steps)
    for step in steps:
        query = _candidates_query(step, channels, pause[step.id])
        if query is None:
            continue
        async with session_factory() as session:
            rows = await session.scalars(query)
            candidates = [u for u in rows.all() if u.id not in served]

        for user in candidates:
            served.add(user.id)
            try:
                result = await _send_step(bot, session_factory, sender, step, user)
            except Exception:  # noqa: BLE001
                # Сбой на одном человеке не должен останавливать остальных
                log.exception("Напоминание %s человеку %s: сбой", step.id, user.id)
                continue
            if result.ok:
                sent_total += 1
            elif result.temporary:
                # Telegram недоступен. Остальных не трогаем: они остаются в
                # очереди и попыток не теряют, продолжим через минуту. Другие
                # шаги идут дальше: дело могло быть и в файле этого.
                log.warning("Напоминание %s: нет связи с Telegram, отложено", step.id)
                break

    if sent_total:
        log.info("Напоминания: отправлено %s сообщений", sent_total)
    return sent_total


async def _send_step(
    bot: Bot,
    session_factory: async_sessionmaker[AsyncSession],
    sender: Sender,
    step: FollowupStep,
    user: BotUser,
) -> SendResult:
    """Отправить один шаг одному человеку и записать исход.

    Запись в журнал делается ПОСЛЕ отправки. Запись до неё при сбое
    означала бы, что человек не получил ничего, а шаг считается
    пройденным. Обратный порядок в худшем случае повторит одно сообщение,
    если бот упал ровно между отправкой и записью.
    """
    from aiogram.types import BufferedInputFile

    # Текст, кнопки и файл собираются так же, как у блоков воронки
    # и рассылок: подстановки {name} и {contact} работают и здесь.
    async with session_factory() as session:
        text, keyboard, media = await bot_blocks.render(
            session, step.block_key, bot_blocks.esc(user.first_name or "")
        )
        file_ref = None
        if media is not None:
            if media.file_id:
                file_ref = media.file_id
            else:
                await session.refresh(media, ["data"])
                file_ref = BufferedInputFile(media.data, filename=media.filename)

    if media is not None:
        result = await sender.send_media(user.id, text, keyboard, media.kind, file_ref)
        if result.ok and result.file_id and not isinstance(file_ref, str):
            # Файл загружен один раз, дальше идёт по file_id
            async with session_factory() as session:
                stored = await session.get(BotMedia, media.id)
                if stored is not None and not stored.file_id:
                    stored.file_id = result.file_id
                    await session.commit()
    else:
        result = await sender.send(user.id, text, reply_markup=keyboard)

    async with session_factory() as session:
        if result.blocked:
            await mark_blocked(session, user.id)
            await session.commit()
            return result

        await _record(session, user.id, step.id, result)
        if result.ok:
            await session.execute(
                FollowupStep.__table__.update()
                .where(FollowupStep.id == step.id)
                .values(sent_count=FollowupStep.sent_count + 1)
            )
            await events.log_event(
                session,
                EventKind.followup_sent,
                user.id,
                {"step_id": step.id, "audience": step.audience},
            )
        else:
            log.warning(
                "Напоминание %s не ушло пользователю %s: %s", step.id, user.id, result.error
            )
        await session.commit()
        return result


async def _record(session: AsyncSession, user_id: int, step_id: int, result: SendResult) -> None:
    """Записать исход попытки поверх прежнего."""
    attempts = 1 + int(
        await session.scalar(
            select(FollowupLog.attempts).where(
                FollowupLog.user_id == user_id, FollowupLog.step_id == step_id
            )
        )
        or 0
    )
    status, retry_at = DeliveryStatus.sent, None
    if not result.ok:
        status = DeliveryStatus.failed
        if result.temporary and attempts <= len(RETRY_AFTER):
            status, retry_at = DeliveryStatus.retry, cfg.now_local() + RETRY_AFTER[attempts - 1]
    values = {
        "status": status,
        "attempts": attempts,
        "retry_at": retry_at,
        "error": None if result.ok else explain(result),
        "sent_at": cfg.now_local(),
    }
    await session.execute(
        pg_insert(FollowupLog)
        .values(user_id=user_id, step_id=step_id, **values)
        .on_conflict_do_update(constraint="uq_followup_user_step", set_=values)
    )


def explain(result: SendResult) -> str:
    """Причина отказа словами: её читает владелец, а не программист."""
    error = result.error or ""
    lowered = error.lower()
    if result.temporary:
        return "Не было связи с Telegram."
    if "button" in lowered and ("url" in lowered or "invalid" in lowered):
        return "Telegram не принял кнопку: проверьте ссылки в кнопках этого сообщения."
    if "wrong file" in lowered or "file" in lowered and "invalid" in lowered:
        return "Telegram не принял файл: загрузите его заново."
    return f"Telegram отказал: {error}"[:300]


async def retry_failed(session: AsyncSession, step_id: int, user_id: int | None = None) -> int:
    """Поставить недошедшее на повтор. Уйдёт в ближайшую минуту."""
    query = (
        FollowupLog.__table__.update()
        .where(
            FollowupLog.step_id == step_id,
            FollowupLog.status.in_([DeliveryStatus.failed, DeliveryStatus.retry]),
        )
        .values(status=DeliveryStatus.retry, attempts=0, retry_at=None)
    )
    if user_id is not None:
        query = query.where(FollowupLog.user_id == user_id)
    return (await session.execute(query)).rowcount or 0


# ---------------------------------------------------------------------------
#  Где сейчас человек
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class StepState:
    step: FollowupStep
    title: str
    # sent | retry | failed | next | waiting | missed
    state: str
    at: datetime | None = None
    error: str | None = None


async def progress(session: AsyncSession, user_id: int) -> list[tuple[dict, list[StepState]]]:
    """Цепочки, в которых человек стоит сейчас, и что с каждым шагом.

    Время следующего шага — «не раньше»: тихие часы и общий выключатель
    могут его отодвинуть.
    """
    channels = await tariff_channels(session)
    steps = await active_steps(session)
    # Недавнее уже отправленное показываем и из выключенных шагов не берём:
    # в карточке важно, что будет дальше.
    pause = pauses(steps)
    logs = {
        row.step_id: row
        for row in await session.scalars(select(FollowupLog).where(FollowupLog.user_id == user_id))
    }
    titles = dict(
        (await session.execute(select(BotBlock.key, BotBlock.title))).tuples().all()
    )
    now = cfg.now_local()
    result = []
    for lane in await lanes(session):
        own = [step for step in steps if step.audience == lane["value"]]
        rule = _lane(lane["value"], channels)
        if not own or rule is None:
            continue
        anchor, conditions = rule
        started = await session.scalar(
            select(anchor).select_from(BotUser).where(BotUser.id == user_id, *conditions)
        )
        if started is None:
            continue

        states: list[StepState] = []
        last_sent = max(
            (logs[s.id].sent_at for s in own
             if s.id in logs and logs[s.id].status == DeliveryStatus.sent),
            default=None,
        )
        found_next = False
        for step in own:
            title = titles.get(step.block_key, "")
            entry = logs.get(step.id)
            if entry is not None:
                at = entry.retry_at if entry.status == DeliveryStatus.retry else entry.sent_at
                states.append(StepState(step, title, entry.status.value, at, entry.error))
                continue
            due = started + timedelta(minutes=step.delay_minutes)
            if due < now - LATE_WINDOW:
                states.append(StepState(step, title, "missed", due))
                continue
            if found_next:
                states.append(StepState(step, title, "waiting", due))
                continue
            found_next = True
            if last_sent is not None:
                due = max(due, last_sent + pause[step.id])
            states.append(StepState(step, title, "next", due))
        result.append((lane, states))
    return result


# ---------------------------------------------------------------------------
#  Первый запуск
# ---------------------------------------------------------------------------


SEEDED_KEY = "followups_seeded"


async def default_buttons(
    session: AsyncSession, audience: str, button_text: str | None = None
) -> list[dict]:
    """Кнопки нового напоминания. Клиентка может их поменять или убрать."""
    if tariff_of(audience) is not None:
        # Купившему нужны ссылки на каналы, а не тарифы
        main = {"text": button_text or "Открыть мои доступы", "kind": "block", "target": "access"}
    elif audience == EVERYONE:
        main = None
    else:
        tariffs = await bot_blocks.label(session, "followups", "tariffs")
        main = {"text": button_text or tariffs, "kind": "block", "target": "start"}
    stop = await bot_blocks.label(session, "followups", "stop")
    return [
        *([{"id": bot_blocks.new_button_id(), **main}] if main else []),
        {"id": bot_blocks.new_button_id(), "text": stop, "kind": "stop"},
    ]


async def add_step(
    session: AsyncSession,
    *,
    audience: str,
    delay_minutes: int,
    text: str = "Текст напоминания. Нажмите на блок, чтобы его изменить.",
    button_text: str | None = None,
    is_active: bool = False,
    published: bool = False,
) -> FollowupStep:
    """Новое напоминание вместе с его блоком."""
    last = await session.scalar(
        select(func.max(FollowupStep.position)).where(FollowupStep.audience == audience)
    )
    position = int(last or 0) + 1
    key = bot_blocks.REMINDER_PREFIX + bot_blocks.new_key()
    block = BotBlock(
        key=key,
        system=False,
        title=f"Напоминание {position}",
        text=text,
        buttons=await default_buttons(session, audience, button_text),
        fragments={},
    )
    if published:
        block.published = bot_blocks.snapshot(block)
    session.add(block)
    await session.flush()
    step = FollowupStep(
        audience=audience,
        position=position,
        delay_minutes=delay_minutes,
        block_key=key,
        is_active=is_active,
    )
    session.add(step)
    await session.flush()
    bot_blocks.invalidate()
    return step


async def delete_step(session: AsyncSession, step: FollowupStep) -> None:
    """Удалить напоминание, его блок и файл."""
    block = await session.get(BotBlock, step.block_key)
    await session.delete(step)
    await session.flush()
    if block is not None:
        await bot_blocks.erase(session, block)
    bot_blocks.invalidate()


async def ensure_defaults(session: AsyncSession) -> int:
    """Заготовки шагов, если цепочка ещё не настроена.

    Тексты рабочие, но владельцу их править: это его голос, а не наш.
    Сама цепочка выключена — см. параметр followups_enabled.

    Только один раз: удалённые владельцем напоминания не должны
    возвращаться при следующем обновлении и уходить людям.
    """
    if await session.get(AppSetting, SEEDED_KEY) is not None:
        return 0
    session.add(AppSetting(key=SEEDED_KEY, value="1"))
    existing = await session.scalar(select(FollowupStep.id).limit(1))
    if existing is not None:
        return 0

    # Нейтральные заготовки: ученик переписывает их под своё дело. Вторая
    # появится в панели вместе с первым тарифом.
    drafts = [
        dict(
            audience=EVERYONE,
            delay_minutes=24 * 60,
            text=(
                "{name}, вы заглядывали к нам вчера.\n\n"
                "Если остались вопросы, напишите: {contact}. Поможем разобраться."
            ),
        ),
        dict(
            audience=ABANDONED,
            delay_minutes=2 * 60,
            text=(
                "Похоже, оплата не завершилась.\n\n"
                "Если что-то пошло не так, напишите: {contact}. А если "
                "просто отвлеклись, ссылка на оплату создастся заново одной "
                "кнопкой."
            ),
            button_text="Вернуться к оплате",
        ),
    ]
    for draft in drafts:
        await add_step(session, is_active=True, published=True, **draft)
    await session.flush()
    log.info("Созданы заготовки напоминаний: %s шт. Цепочка выключена.", len(drafts))
    return len(drafts)
