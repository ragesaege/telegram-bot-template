"""Нейросеть: от просьбы человека до результата в чате.

Что именно делать, описывают сценарии (app/scenarios). Здесь общее для
всех: токены, лимиты, очередь и доставка.

Каждая просьба — строка `generations`. Состояния идут по порядку:

    queued   принята, токены списаны, запрос к fal ещё не ушёл
    sending  запрос уходит прямо сейчас
    running  fal дал номер, ждём и забираем результат
    done / failed

Платный шаг один, между queued и running, и он выполняется не больше
одного раза. Обрыв до него — запрос уйдёт позже. Обрыв после — результат
забирается по номеру, сколько бы раз ни пришлось пробовать. Обрыв ровно
посередине — неизвестно, дошёл ли запрос, поэтому повторно не отправляем:
лучше попросить человека нажать ещё раз, чем заплатить дважды.

Не получилось — токены возвращаются в той же транзакции, где просьба
становится failed: одно без другого невозможно.

Второе нажатие, пока первая просьба в работе, отсекает уникальный индекс
в базе, а не проверка в коде.

Фото человека лежит в строке, только пока просьба в работе.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import scenarios
from app.config import settings
from app.enums import ConsentKind
from app.enums import GenerationStatus as State
from app.models import BotUser, Consent, Generation
from app.scenarios import Ask, Scenario
from app.services import alerts, bot_blocks, consents, fal_api, runtime, tokens, users
from app.services import settings_service as cfg
from app.services.fal_api import FalError
from app.services.sender import Sender

log = logging.getLogger(__name__)

# Общие ответы: согласие, «готовлю», отказы. У сценариев свои сообщения
BLOCK = "ai"
STATUS = "ai"
WORDS_MIN, WORDS_MAX = 3, 1000
PHOTO_LIMIT = 10 * 1024 * 1024
PHOTO_TYPES = ("image/jpeg", "image/png", "image/webp")
# Столько Telegram принимает от бота
FILE_LIMIT = 50 * 1024 * 1024

# Сколько просьб в работе одновременно. Остальные ждут своей очереди
PARALLEL = 8
POLL_SECONDS = 1.5
# Столько ждём fal, потом отменяем запрос и говорим человеку
WAIT = timedelta(minutes=10)
# Готовый результат уже оплачен, поэтому доставить его пробуем около часа
DELIVERY_DELAYS = (15, 60, 300, 900, 1800)

PHOTO_CONSENT = "ai_photo"
ACTIVE = (State.queued, State.sending, State.running)
_LOCK = 72_010_001  # счёт дневного лимита ведём по одному


class Refusal(Exception):
    """Просьбу не приняли. `part` — фрагмент блока с объяснением."""

    def __init__(self, part: str) -> None:
        super().__init__(part)
        self.part = part


def connected() -> bool:
    return bool(settings.fal_api_key.strip())


# ---------------------------------------------------------------------------
#  Настройки сценария
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Setup:
    """Что владелец выбрал в панели."""

    enabled: bool
    tokens: int
    free: int
    prompt: str


async def setup_of(session: AsyncSession, scenario: Scenario) -> Setup:
    try:
        saved = json.loads(await cfg.get(session, f"ai.{scenario.key}", "") or "{}")
    except ValueError:
        saved = {}
    return Setup(
        enabled=bool(saved.get("enabled", False)),
        tokens=int(saved.get("tokens", scenario.tokens)),
        free=int(saved.get("free", scenario.free)),
        prompt=str(saved.get("prompt") or scenario.prompt),
    )


async def save_setup(session: AsyncSession, scenario: Scenario, setup: Setup) -> None:
    value = {"enabled": setup.enabled, "tokens": setup.tokens, "free": setup.free}
    if setup.prompt != scenario.prompt:
        # Непоменянное задание не храним: обновление шаблона его улучшит
        value["prompt"] = setup.prompt
    await cfg.set_value(session, f"ai.{scenario.key}", json.dumps(value, ensure_ascii=False))


async def enabled(session: AsyncSession, scenario: Scenario | None) -> bool:
    return connected() and scenario is not None and (await setup_of(session, scenario)).enabled


# ---------------------------------------------------------------------------
#  Согласие на обработку фото
# ---------------------------------------------------------------------------


async def agreed(session: AsyncSession, user_id: int) -> bool:
    found = await session.scalar(
        select(Consent.id).where(Consent.user_id == user_id, Consent.context == PHOTO_CONSENT).limit(1)
    )
    return found is not None


async def agree(session: AsyncSession, user: BotUser) -> None:
    if not await agreed(session, user.id):
        await consents.record(session, user, ConsentKind.privacy, context=PHOTO_CONSENT)


# ---------------------------------------------------------------------------
#  Просьба
# ---------------------------------------------------------------------------


def _today() -> datetime:
    return cfg.now_local().replace(hour=0, minute=0, second=0, microsecond=0)


async def _used_by(session: AsyncSession, user_id: int) -> int:
    """Сколько человек потратил сегодня. Наши сбои не считаем, а вот
    запрещённую просьбу считаем: иначе её можно слать без конца."""
    return await session.scalar(
        select(func.count(Generation.id)).where(
            Generation.user_id == user_id,
            Generation.is_test.is_(False),
            Generation.created_at >= _today(),
            or_(Generation.status != State.failed, Generation.error_kind == "moderation"),
        )
    ) or 0


def _maybe_paid():
    """Запрос дошёл до fal или мог дойти: за него могли взять деньги."""
    return or_(Generation.status.in_(ACTIVE), Generation.submitted_at.is_not(None))


async def free_left(session: AsyncSession, user_id: int, scenario: Scenario) -> int:
    """Сколько бесплатных попыток осталось. Неудачные не считаются."""
    used = await session.scalar(
        select(func.count(Generation.id)).where(
            Generation.user_id == user_id,
            Generation.scenario == scenario.key,
            Generation.is_free.is_(True),
            Generation.status != State.failed,
        )
    )
    return max(0, (await setup_of(session, scenario)).free - (used or 0))


async def affordable(session: AsyncSession, user_id: int, scenario: Scenario) -> bool:
    price = (await setup_of(session, scenario)).tokens
    return (
        price == 0
        or await free_left(session, user_id, scenario) > 0
        or await tokens.balance(session, user_id) >= price
    )


async def request(
    session: AsyncSession, scenario: Scenario, *, user_id: int, chat_id: int, option: str = "",
    words: str = "", photo: bytes | None = None, photo_type: str = "image/jpeg",
    source_id: int | None = None, test: bool = False,
) -> Generation | None:
    """Принять просьбу, списать токены и зафиксировать. None — это сообщение
    уже обработано.

    Проба владельца токенов и лимитов не тратит и работает до того, как
    сценарий включили для людей.
    """
    words = " ".join(words.split())[:WORDS_MAX]
    if scenario.wants_photo(option):
        if not photo:
            raise Refusal("wrong_photo")
    elif len(words) < WORDS_MIN:
        raise Refusal("wrong_words")
    if not (connected() if test else await enabled(session, scenario)):
        raise Refusal("off")

    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK})
    # Telegram присылает одно и то же сообщение второй раз, если связь
    # оборвалась. Вторая работа по нему — второй платёж.
    if source_id is not None and await session.scalar(
        select(Generation.id).where(
            Generation.user_id == user_id, Generation.source_id == source_id
        )
    ):
        return None
    if not test:
        if await _used_by(session, user_id) >= settings.ai_user_limit:
            raise Refusal("limit")
        spent = await session.scalar(
            select(func.count(Generation.id)).where(Generation.created_at >= _today(), _maybe_paid())
        )
        if (spent or 0) >= settings.ai_total_limit:
            await session.rollback()  # отпускаем счётчик до похода в сеть
            await alerts.notify(
                f"Дневной лимит нейросети ({settings.ai_total_limit}) закончился. До завтра бот "
                "новых просьб не берёт. Увеличить лимит можно в «Подключениях».",
                key="ai-limit", owners=True,
            )
            raise Refusal("limit_all")

    setup = await setup_of(session, scenario)
    price = 0 if test else setup.tokens
    is_free = price > 0 and await free_left(session, user_id, scenario) > 0
    row = Generation(
        user_id=user_id, chat_id=chat_id, source_id=source_id, is_test=test, is_free=is_free,
        scenario=scenario.key, option=option or None, words=words,
        photo=photo if scenario.wants_photo(option) else None, photo_type=photo_type,
        cost_usd=scenario.price_usd, status=State.queued,
        # Даём обработчику записать номер сообщения «Готовлю…»
        retry_at=cfg.now_local() + timedelta(seconds=5),
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise Refusal("busy") from None
    if not is_free and not await tokens.spend(session, user_id, price, row.id):
        await session.rollback()
        raise Refusal("no_tokens")
    await session.commit()
    return row


async def waiting_shown(session: AsyncSession, generation_id: int, message_id: int | None) -> None:
    """Человеку показали «Готовлю…»: можно начинать."""
    await session.execute(
        update(Generation).where(Generation.id == generation_id).values(wait_message_id=message_id)
    )
    await session.execute(
        update(Generation)
        .where(Generation.id == generation_id, Generation.status == State.queued)
        .values(retry_at=None)
    )
    await session.commit()


# ---------------------------------------------------------------------------
#  Работа
# ---------------------------------------------------------------------------


async def recover(session_factory: async_sessionmaker, bot: Bot, sender: Sender) -> None:
    """После перезапуска: просьбы, которые оборвались на самой отправке."""
    async with session_factory() as session:
        ids = list(
            await session.scalars(select(Generation.id).where(Generation.status == State.sending))
        )
    for generation_id in ids:
        await _fail(
            session_factory, bot, sender, generation_id,
            FalError("restart", "Сервер перезапустился во время отправки запроса.", sent=True),
        )


async def run(
    session_factory: async_sessionmaker, bot: Bot, sender: Sender, generation_id: int
) -> None:
    """Довести одну просьбу до конца или до следующей попытки."""
    try:
        async with session_factory() as session:
            row = await session.get(Generation, generation_id)
            if row is None or row.status not in (State.queued, State.running):
                return
            if row.status is State.queued and not await _send(session, row):
                return
            scenario = scenarios.get(row.scenario)
            status_url, cancel_url = row.status_url, row.cancel_url
            response_url, deadline = row.response_url, row.submitted_at + WAIT
        if scenario is None:
            raise FalError("off", "Сценарий убрали, пока просьба ждала.", sent=True)
        await _wait(status_url, cancel_url, deadline)
        result, cost = await fal_api.result(response_url, scenario.result)
        if scenario.result != "text":
            result = await fal_api.download(str(result), FILE_LIMIT)
        if not result:
            raise FalError("other", "fal.ai вернул пустой результат.", sent=True)
    except FalError as error:
        # Результат уже оплачен: из-за связи его не бросаем
        if error.kind in fal_api.TEMPORARY and await _later(session_factory, generation_id):
            log.warning("Просьба %s: %s, попробую ещё раз", generation_id, error)
            return
        await _fail(session_factory, bot, sender, generation_id, error)
        return
    await _deliver(session_factory, bot, sender, generation_id, scenario, result, cost)


async def _send(session: AsyncSession, row: Generation) -> bool:
    """Платный шаг. False — просьбу взял кто-то другой."""
    scenario = scenarios.get(row.scenario)
    if scenario is None or not (
        connected() if row.is_test else await enabled(session, scenario)
    ):
        raise FalError("off", "Сценарий выключили, пока просьба ждала.")
    setup = await setup_of(session, scenario)
    chosen = scenario.option(row.option or "")
    parts = [setup.prompt, chosen.prompt if chosen else ""]
    if row.words:
        parts.append(f"Слова человека: {row.words}")
    photo_url = ""
    if row.photo:
        try:
            photo_url = await fal_api.upload(row.photo, row.photo_type)
        except FalError as error:
            error.sent = False  # загрузка бесплатная, до модели не дошло
            raise
    call = scenario.build(
        Ask(prompt="\n\n".join(filter(None, parts)), photo=photo_url, option=row.option or "")
    )
    taken = await session.execute(
        update(Generation)
        .where(Generation.id == row.id, Generation.status == State.queued)
        .values(status=State.sending, submitted_at=cfg.now_local(), retry_at=None)
        .returning(Generation.id)
    )
    if taken.scalar_one_or_none() is None:
        await session.rollback()
        return False
    await session.commit()
    answer = await fal_api.submit(call.model, call.payload)
    await session.refresh(row)
    row.status = State.running
    row.request_id = answer["request_id"]
    row.status_url, row.response_url = answer["status_url"], answer["response_url"]
    row.cancel_url = answer["cancel_url"]
    await session.commit()
    return True


async def _wait(status_url: str, cancel_url: str, deadline: datetime) -> None:
    while True:
        try:
            if await fal_api.finished(status_url):
                return
        except FalError as error:
            if error.kind not in fal_api.TEMPORARY:
                raise
        if cfg.now_local() >= deadline and await fal_api.cancel(cancel_url):
            raise FalError("timeout", "fal.ai не успел за отведённое время.", sent=True)
        await asyncio.sleep(POLL_SECONDS)


async def _later(session_factory: async_sessionmaker, generation_id: int) -> bool:
    """Отложить уже оплаченный результат. False — нечего или попытки кончились."""
    async with session_factory() as session:
        row = await session.get(Generation, generation_id, with_for_update=True)
        if row is None or row.status is not State.running or row.attempts >= len(DELIVERY_DELAYS):
            return False
        row.retry_at = cfg.now_local() + timedelta(seconds=DELIVERY_DELAYS[row.attempts])
        row.attempts += 1
        await session.commit()
        return True


def _pages(answer: str, limit: int = 3900) -> list[str]:
    """Длинный ответ — несколькими сообщениями, по границам строк."""
    pages, page = [], ""
    for line in html.escape(answer.strip(), quote=False).split("\n"):
        while len(line) > limit:
            pages.append(page) if page else None
            page, line = line[:limit], line[limit:]
        if len(page) + len(line) + 1 > limit:
            pages.append(page)
            page = line
        else:
            page = f"{page}\n{line}" if page else line
    return [*pages, page] if page else pages


async def _deliver(
    session_factory: async_sessionmaker, bot: Bot, sender: Sender, generation_id: int,
    scenario: Scenario, made: bytes | str, cost: Decimal | None,
) -> None:
    block = scenarios.block_of(scenario.key)
    async with session_factory() as session:
        row = await session.get(Generation, generation_id)
        if row is None:
            return
        name = await bot_blocks.name_of(session, row.user_id)
        caption = await bot_blocks.fragment(session, block, "done", name=name)
        again = InlineKeyboardButton(
            text=await bot_blocks.label(session, BLOCK, "again"),
            callback_data=f"ai:try:{scenario.key}" if row.is_test else f"ai:open:{scenario.key}",
        )
        chat_id, user_id, wait_id = row.chat_id, row.user_id, row.wait_message_id
    markup = InlineKeyboardMarkup(inline_keyboard=[[again]])

    if isinstance(made, str):
        pages = _pages(made)
        if len(pages[-1]) + len(caption) < 3900:
            pages[-1] = f"{pages[-1]}\n\n{caption}".strip()
        else:
            pages.append(caption)
        for number, page in enumerate(pages, 1):
            result = await sender.send(chat_id, page, markup if number == len(pages) else None)
            if not result.ok:
                break
    else:
        kind, ending = ("video", "mp4") if scenario.result == "video" else ("photo", "jpg")
        result = await sender.send_made(
            chat_id, kind, BufferedInputFile(made, filename=f"result.{ending}"), caption, markup,
            size=len(made),
        )
    if result.temporary and await _later(session_factory, generation_id):
        return

    async with session_factory() as session:
        row = await session.get(Generation, generation_id, with_for_update=True)
        if row is None or row.status in (State.done, State.failed):
            return
        row.finished_at = cfg.now_local()
        row.photo = None
        if cost is not None:
            row.cost_usd = cost
        if result.ok:
            row.status = State.done
            # Дошло до человека целиком: только это и значит «работает»
            await runtime.set_status(
                session, STATUS, ok=True, data={"made_at": cfg.now_local().isoformat()}
            )
        else:
            row.status = State.failed
            row.error_kind = "blocked" if result.blocked else "telegram"
            row.error = f"Результат готов, но Telegram его не принял: {result.error}"[:500]
            await tokens.give_back(session, generation_id)
            if result.blocked:
                await users.mark_blocked(session, user_id)
        failed = await bot_blocks.fragment(session, BLOCK, "failed", name=name)
        await session.commit()
    if row.error_kind == "telegram":
        await _tell(bot, sender, chat_id, wait_id, failed)
    if wait_id and result.ok:
        try:
            await bot.delete_message(chat_id, wait_id)
        except Exception as exc:  # noqa: BLE001 — сообщение могли удалить сами
            log.info("Сообщение «Готовлю…» не убрать: %s", exc)


# Поломки, которые повторятся у каждого, пока их не исправит владелец
OWNER_KINDS = ("key", "balance", "locked", "geo", "proxy", "model")


async def _fail(
    session_factory: async_sessionmaker, bot: Bot, sender: Sender, generation_id: int, error: FalError
) -> None:
    async with session_factory() as session:
        row = await session.get(Generation, generation_id, with_for_update=True)
        if row is None or row.status in (State.done, State.failed):
            return
        row.status = State.failed
        row.error_kind, row.error = error.kind, str(error)[:500]
        row.finished_at = cfg.now_local()
        row.photo = None
        returned = await tokens.give_back(session, generation_id)
        if not error.sent and row.request_id is None:
            row.submitted_at = None  # до fal не дошло, денег не стоило
        if error.kind in OWNER_KINDS:
            await runtime.set_status(
                session, STATUS, ok=False, detail=str(error), data={"kind": error.kind}
            )
        part = {"moderation": "moderation", "off": "off"}.get(error.kind, "failed")
        message = await bot_blocks.fragment(
            session, BLOCK, part, name=await bot_blocks.name_of(session, row.user_id)
        )
        if returned:
            back = await bot_blocks.fragment(
                session, BLOCK, "returned", tokens=tokens.label(returned)
            )
            message = f"{message}\n\n{back}"
        chat_id, wait_id, is_test = row.chat_id, row.wait_message_id, row.is_test
        await session.commit()
    log.warning("Просьба %s не получилась (%s): %s", generation_id, error.kind, error)

    if is_test:
        message = f"Проба не получилась.\n\n{html.escape(str(error), quote=False)}"
    await _tell(bot, sender, chat_id, wait_id, message)
    if error.kind in (*OWNER_KINDS, "other") and not is_test:
        await alerts.notify(
            f"Нейросеть не работает.\n\n{bot_blocks.esc(str(error))}\n\n"
            "Подписчикам бот отвечает, что сейчас не получилось, и возвращает токены.",
            key=f"ai-{error.kind}", bot=bot, owners=True,
        )


async def _tell(bot: Bot, sender: Sender, chat_id: int, wait_id: int | None, message: str) -> None:
    """Заменить «Готовлю…» ответом, а не оставить висеть."""
    if wait_id:
        try:
            await bot.edit_message_text(message, chat_id=chat_id, message_id=wait_id)
            return
        except Exception as exc:  # noqa: BLE001
            log.info("Сообщение «Готовлю…» не заменить: %s", exc)
    await sender.send(chat_id, message)


async def worker(bot: Bot, session_factory: async_sessionmaker, sender: Sender) -> None:
    """Своя петля, а не общая очередь: видео готовится минуты, и всё
    это время выдача оплаченных доступов стояла бы."""
    tasks: dict[int, asyncio.Task] = {}
    recovered = False
    try:
        while True:
            try:
                if not recovered:
                    await recover(session_factory, bot, sender)
                    recovered = True
                tasks = {key: task for key, task in tasks.items() if not task.done()}
                for generation_id in await _due(session_factory, set(tasks), PARALLEL - len(tasks)):
                    tasks[generation_id] = asyncio.create_task(
                        _guarded(session_factory, bot, sender, generation_id)
                    )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — база моргнула, продолжаем
                log.exception("Очередь нейросети споткнулась, продолжаем")
            await asyncio.sleep(1)
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


async def _guarded(session_factory, bot: Bot, sender: Sender, generation_id: int) -> None:
    try:
        await run(session_factory, bot, sender, generation_id)
    except Exception as exc:  # noqa: BLE001
        log.exception("Просьба %s: непредвиденный сбой", generation_id)
        await _fail(
            session_factory, bot, sender, generation_id,
            FalError("other", f"{type(exc).__name__}: {exc}", sent=True),
        )


async def _due(session_factory: async_sessionmaker, busy: set[int], room: int) -> list[int]:
    if room <= 0:
        return []
    async with session_factory() as session:
        return list(
            await session.scalars(
                select(Generation.id)
                .where(
                    Generation.status.in_((State.queued, State.running)),
                    or_(Generation.retry_at.is_(None), Generation.retry_at <= func.now()),
                    Generation.id.not_in(busy),
                )
                .order_by(Generation.id)
                .limit(room)
            )
        )


# ---------------------------------------------------------------------------
#  Для панели
# ---------------------------------------------------------------------------


async def state(session: AsyncSession) -> dict[str, str]:
    """Одной меткой: off, setup, ok или error, и что с этим делать."""
    if "fal_api_key" in runtime.problems:
        return {"state": "error", "detail": "Ключ fal.ai не прочитался. Вставьте его заново."}
    if not settings.fal_api_key.strip():
        return {"state": "off", "detail": ""}
    status = await runtime.get_status(session, STATUS)
    if status is not None and not status.ok:
        return {"state": "error", "detail": status.detail}
    if status is None or not (status.data or {}).get("made_at"):
        return {
            "state": "setup",
            "detail": "Ключ принят. Попробуйте любой сценарий на себе: только это покажет, что на "
                      "счёте есть деньги и всё доходит до бота.",
        }
    for scenario in scenarios.ALL.values():
        if (await setup_of(session, scenario)).enabled:
            return {"state": "ok", "detail": ""}
    return {"state": "setup", "detail": "Всё проверено. Включите сценарии для подписчиков."}


async def spending(session: AsyncSession, since: datetime) -> dict:
    """Сколько сделано и во сколько это примерно обошлось."""
    made, cost = (
        await session.execute(
            select(func.count(Generation.id), func.coalesce(func.sum(Generation.cost_usd), 0)).where(
                Generation.created_at >= since, _maybe_paid()
            )
        )
    ).one()
    return {"count": made, "cost": float(Decimal(cost))}


async def last_test(session: AsyncSession, scenario: Scenario) -> Generation | None:
    return await session.scalar(
        select(Generation)
        .where(Generation.is_test.is_(True), Generation.scenario == scenario.key)
        .order_by(Generation.id.desc())
        .limit(1)
    )
