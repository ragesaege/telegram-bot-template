"""Рассылки по сегментам.

Панель не отправляет сама: она ставит задачу, а исполняет её бот
(app/services/jobs.py). Причина простая — ограничение скорости отправки
в Telegram должно быть одно на всё приложение. Если бы слали оба процесса,
поток удвоился бы и прилетел бы бан.

Сегмент получателей определяется в одном месте на весь проект
(app/services/segments.py), поэтому список на экране и адресаты письма
не могут разойтись.
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import Integer, desc, func, literal_column, select

from app.api.deps import DbSession, CurrentUser
from app.api.routers.serializers import describe_broadcast, moment
from app.enums import EventKind, JobStatus, JobType, PaymentStatus
from app.models import BroadcastMessage, Event, Job, Payment
from app.services import jobs as job_service
from app.services import markup
from app.services import segments as segment_service
from app.services import settings_service as cfg

log = logging.getLogger(__name__)
router = APIRouter(prefix="/broadcasts", tags=["Рассылки"])

MAX_TEXT = 3900  # у Telegram лимит 4096, оставляем запас на разметку


async def _results(session, history: list[Job]) -> dict[int, dict]:
    """Что рассылка принесла: нажали, купили, заблокировали.

    «Доставлено» — ещё не результат. Сообщение, дошедшее до сорока
    человек и не получившее ни одного нажатия, значит, что текст
    не сработал, и узнать это надо до следующей рассылки, а не после.

    Покупка считается по тем, кто нажал кнопку именно в этой рассылке,
    и только после её отправки. Приписывать рассылке всех купивших
    в тот день — врать себе: человек мог идти из напоминания, из меню
    или вернуться сам.
    """
    ids = [job.id for job in history]
    if not ids:
        return {}

    # Нажатия: событие пишет обработчик кнопки, в payload лежит номер
    # рассылки. Считаем людей, а не нажатия: пять нажатий одного
    # человека — это один заинтересовавшийся.
    job_of_click = Event.payload["job"].astext.cast(Integer)

    # Группируем по номеру колонки, а не по выражению. Обращение к JSON
    # несёт внутри параметр запроса, и PostgreSQL считает два одинаково
    # написанных выражения разными: в SELECT одно, в GROUP BY другое,
    # и запрос падает на «payload must appear in the GROUP BY clause».
    rows = await session.execute(
        select(job_of_click, func.count(func.distinct(Event.user_id)))
        .where(Event.kind == EventKind.broadcast_click)
        .where(job_of_click.in_(ids))
        .group_by(literal_column("1"))
    )
    clicks = {int(job_id): int(count or 0) for job_id, count in rows if job_id}

    # Купившие среди нажавших. Отдельным запросом на рассылку: их
    # единицы, а запрос на каждую дешевле одного общего с окном.
    buys: dict[int, int] = {}
    for job in history:
        if not clicks.get(job.id):
            continue
        clicked = (
            select(Event.user_id)
            .where(Event.kind == EventKind.broadcast_click)
            .where(Event.payload["job"].astext.cast(Integer) == job.id)
        )

        since = job.created_at
        count = await session.scalar(
            select(func.count(func.distinct(Payment.user_id)))
            .where(Payment.status == PaymentStatus.succeeded)
            .where(Payment.user_id.in_(clicked))
            .where(Payment.created_at >= since)
        )
        buys[job.id] = int(count or 0)

    result: dict[int, dict] = {}
    for job in history:
        data = job.result or {}
        result[job.id] = {
            "sent": data.get("sent") or 0,
            "total": data.get("total") or data.get("planned") or 0,
            "failed": data.get("failed") or 0,
            "clicked": clicks.get(job.id, 0),
            "bought": buys.get(job.id, 0),
            "blocked": data.get("blocked") or 0,
        }
    return result


@router.get("")
async def broadcast_state(session: DbSession, user: CurrentUser):
    history = list(
        (
            await session.scalars(
                select(Job)
                .where(Job.type == JobType.broadcast)
                .order_by(desc(Job.created_at))
                .limit(200)
            )
        ).all()
    )

    # Сколько сообщений каждой рассылки ещё можно удалить у получателей.
    # Кнопку «отозвать» показываем только там, где реально есть что удалять:
    # у старых рассылок номера сообщений не сохранялись, а Telegram
    # в любом случае разрешает удаление только 48 часов.
    revocable: dict[int, int] = {}
    if history:
        rows = (
            await session.execute(
                select(BroadcastMessage.job_id, func.count())
                .where(
                    BroadcastMessage.job_id.in_([job.id for job in history]),
                    BroadcastMessage.deleted_at.is_(None),
                )
                .group_by(BroadcastMessage.job_id)
            )
        ).all()
        revocable = {job_id: count for job_id, count in rows}

    # Под защитой: это украшение отчёта, а на странице стоит сама
    # отправка. Уронить рассылки из-за счётчика нажатий нельзя.
    try:
        stats = await _results(session, history)
    except Exception:  # noqa: BLE001
        log.exception("Не удалось посчитать отдачу рассылок")
        stats = {}

    return {
        "segments": [
            {
                "key": item.key,
                "title": item.title,
                "hint": item.hint,
                "count": await segment_service.count_recipients(session, item),
            }
            for item in await segment_service.listing(session)
            if item.mailable
        ],
        "owners": await _test_recipients(session),
        "buy_label": await _buy_label(session),
        "running": await _busy_now(session),
        "now": moment(cfg.now_local()),
        "max_text": MAX_TEXT,
        "history": [
            {
                "id": job.id,
                "created_at": moment(job.created_at),
                "finished_at": moment(job.finished_at),
                "status": job.status.value,
                "status_label": job.status.label,
                "text": (job.payload or {}).get("text", ""),
                "planned": (job.payload or {}).get("planned", 0),
                "result": describe_broadcast(job.result),
                "stats": stats.get(job.id),
                "error": job.error,
                # Сколько уже ушло, пока рассылка идёт
                "progress": (job.progress_text or "") if job.status is JobStatus.running else "",
                "revocable": revocable.get(job.id, 0),
                "created_by": job.created_by,
                "name": (job.payload or {}).get("name") or "",
                "segment_title": _segment_title((job.payload or {}).get("segment")),
                "run_after": moment(job.run_after),
            }
            for job in history
        ],
    }


def _segment_title(key: str | None) -> str:
    if not key:
        return "сегмент неизвестен"
    segment = segment_service.get(key)
    return segment.title if segment.key == key else key


async def _buy_label(session) -> str | None:
    """Надпись кнопки под рассылкой — та же, что увидят в боте.

    Тарифов несколько, поэтому кнопка ведёт к их списку, а не к одному
    с ценой: угадывать, какой тариф нужен получателю, рассылка не должна.
    """
    from app.services import bot_blocks

    return await bot_blocks.label(session, "followups", "tariffs")


# Кому уходит проверочное сообщение. Список ведётся в панели и лежит
# в настройках проекта; пока его ни разу не меняли — это OWNER_IDS,
# как было до появления списка.
TESTERS_KEY = "broadcast_testers"


async def _tester_ids(session) -> list[int]:
    from app.config import settings
    from app.models import AppSetting

    stored = await session.get(AppSetting, TESTERS_KEY)
    if stored is None:
        return list(settings.owner_ids)
    return [int(item) for item in stored.value.split(",") if item.strip().isdigit()]


async def _save_tester_ids(session, ids: list[int]) -> None:
    await cfg.set_value(session, TESTERS_KEY, ",".join(str(i) for i in ids))


async def _test_recipients(session) -> list[dict]:
    """Кому можно отправить проверочное сообщение.

    Только люди из списка проверяющих: это «себе и своим», а не
    произвольная отправка любому человеку из базы. Имена подтягиваем
    из бота — выбирать из голых чисел невозможно, а ошибиться
    получателем проверки означает показать сырой текст не тому.
    """
    from app.models import BotUser

    ids = await _tester_ids(session)
    if not ids:
        return []

    rows = await session.scalars(select(BotUser).where(BotUser.id.in_(ids)))
    known = {person.id: person for person in rows.all()}

    recipients = []
    for tester_id in ids:
        person = known.get(tester_id)
        if person is None:
            # Не нажимал /start — писать ему бот не сможет, и честнее
            # сказать это в списке, чем ошибкой после нажатия.
            title = f"{tester_id} — не запускал бота"
        else:
            name = person.first_name or str(tester_id)
            if person.username:
                name += f" @{person.username}"
            title = f"{name} ({tester_id})"
        recipients.append({"id": tester_id, "title": title})
    return recipients


class TesterRequest(BaseModel):
    # Числовой Telegram ID или @username — как человеку удобнее
    who: str = ""


@router.post("/testers")
async def tester_add(body: TesterRequest, session: DbSession, user: CurrentUser):
    """Добавить проверяющего.

    Искать можно только среди тех, кто запускал бота: Telegram не даёт
    боту писать первым, и человек, которого бот не знает, проверку
    всё равно не получит. По username — тоже только из базы бота:
    у Telegram нет способа узнать ID по имени для бота.
    """
    from app.models import BotUser

    if not user.can_edit:
        raise HTTPException(status_code=403, detail="Нет прав на изменения.")

    who = body.who.strip()
    if not who:
        raise HTTPException(status_code=400, detail="Укажите Telegram ID или @username.")

    if re.fullmatch(r"[0-9]{1,18}", who):
        person = await session.get(BotUser, int(who))
    else:
        person = await session.scalar(
            select(BotUser).where(func.lower(BotUser.username) == who.lstrip("@").lower())
        )

    if person is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "Такого человека нет среди пользователей бота. Пусть сначала "
                "откроет бота и нажмёт /start — без этого Telegram не даст "
                "боту ему написать."
            ),
        )

    ids = await _tester_ids(session)
    if person.id in ids:
        return {"message": f"{person.display_name} уже в списке проверяющих."}

    await _save_tester_ids(session, ids + [person.id])
    await session.commit()
    log.info("%s добавил проверяющего рассылок %s", user.username, person.id)
    return {"message": f"{person.display_name} добавлен в проверяющие."}


@router.delete("/testers/{tester_id}")
async def tester_remove(tester_id: int, session: DbSession, user: CurrentUser):
    if not user.can_edit:
        raise HTTPException(status_code=403, detail="Нет прав на изменения.")

    ids = await _tester_ids(session)
    if tester_id not in ids:
        return {"message": "Этого человека уже нет в списке."}

    await _save_tester_ids(session, [i for i in ids if i != tester_id])
    await session.commit()
    log.info("%s убрал проверяющего рассылок %s", user.username, tester_id)
    return {"message": "Убран из проверяющих."}


class SendRequest(BaseModel):
    segment: str = "all"
    text: str = ""
    button: str = "menu"
    # Сообщение рассылки, собранное в редакторе блоков: текст, кнопки,
    # вложение. Если задано, text и button не нужны.
    draft: str | None = None
    # Название для списка рассылок. Получатели его не видят.
    name: str = ""
    # Когда отправить: местное время проекта, «2026-11-09T10:00».
    # Пусто — сразу.
    send_at: str | None = None


# Дальше месяца не планируем: за это время меняются тарифы и тексты,
# и забытая рассылка ушла бы со старым содержанием.
MAX_SCHEDULE_DAYS = 31


def _send_time(raw: str | None):
    """Время отправки из формы или None для «сразу»."""
    from datetime import datetime, timedelta

    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Не понял дату и время отправки.") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=cfg.tz())
    now = cfg.now_local()
    if moment <= now + timedelta(minutes=1):
        raise HTTPException(status_code=400, detail="Время отправки уже прошло. Выберите позже.")
    if moment > now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise HTTPException(
            status_code=400, detail=f"Запланировать можно не дальше чем на {MAX_SCHEDULE_DAYS} день."
        )
    return moment


async def _busy_now(session) -> bool:
    """Идёт ли рассылка прямо сейчас или вот-вот начнётся.

    Запланированная на завтра не мешает отправить сегодня: две разом
    делили бы лимит Telegram, а разнесённые по времени — нет.
    """
    found = await session.scalar(
        select(Job.id).where(
            Job.type == JobType.broadcast,
            Job.status.in_([JobStatus.queued, JobStatus.running]),
            (Job.run_after.is_(None)) | (Job.run_after <= cfg.now_local()),
        )
    )
    return found is not None


async def _draft_text(session, key: str | None) -> str | None:
    """Текст черновика рассылки или None, если черновика нет."""
    from app.models import BotBlock
    from app.services import bot_blocks

    if not key:
        return None
    if not bot_blocks.is_broadcast(key):
        raise HTTPException(status_code=400, detail="Это не сообщение рассылки.")
    row = await session.get(BotBlock, key)
    if row is None:
        raise HTTPException(status_code=404, detail="Черновик рассылки не найден.")
    return (row.text or "").strip()


@router.post("/draft", status_code=201)
async def broadcast_draft(session: DbSession, user: CurrentUser):
    """Новое сообщение рассылки. Правится тем же редактором, что и блоки
    бота: текст, свои кнопки, вложение."""
    from app.api.routers.funnel import _serialize
    from app.models import BotBlock
    from app.services import bot_blocks

    await _drop_stale_drafts(session)

    key = bot_blocks.BROADCAST_PREFIX + bot_blocks.new_key()
    row = BotBlock(
        key=key,
        system=False,
        title="Рассылка",
        text="",
        buttons=[
            {
                "id": bot_blocks.new_button_id(),
                "text": await _buy_label(session) or "Посмотреть тарифы",
                "kind": "block",
                "target": "start",
            }
        ],
        fragments={},
    )
    session.add(row)
    await session.commit()
    return {"key": key, "block": _serialize(row, {}, {})}


async def _drop_stale_drafts(session) -> None:
    """Черновики, брошенные больше недели назад и не ушедшие в рассылку."""
    from datetime import timedelta

    from app.models import BotBlock, BotMedia
    from app.services import bot_blocks
    used = {
        (job.payload or {}).get("block")
        for job in await session.scalars(select(Job).where(Job.type == JobType.broadcast))
    }
    cutoff = cfg.now_local() - timedelta(days=7)
    stale = await session.scalars(
        select(BotBlock).where(
            BotBlock.key.startswith(bot_blocks.BROADCAST_PREFIX), BotBlock.updated_at < cutoff
        )
    )
    for row in stale:
        if row.key in used:
            continue
        media_id = row.media_id
        await session.delete(row)
        if media_id:
            media = await session.get(BotMedia, media_id)
            if media is not None:
                await session.delete(media)


@router.get("/draft/{key}")
async def broadcast_draft_get(key: str, session: DbSession, user: CurrentUser):
    from app.api.routers.funnel import _serialize
    from app.models import BotBlock, BotMedia
    from app.services import bot_blocks

    if not bot_blocks.is_broadcast(key):
        raise HTTPException(status_code=404, detail="Черновик не найден.")
    row = await session.get(BotBlock, key)
    if row is None:
        raise HTTPException(status_code=404, detail="Черновик не найден.")
    media = {}
    if row.media_id:
        item = await session.get(BotMedia, row.media_id)
        if item is not None:
            media = {item.id: item}
    return {"block": _serialize(row, {}, media)}


@router.post("/send", status_code=202)
async def broadcast_send(body: SendRequest, session: DbSession, user: CurrentUser):
    chosen = segment_service.get(body.segment)
    drafted = await _draft_text(session, body.draft)
    if drafted is not None:
        body.text = drafted

    if not chosen.mailable:
        raise HTTPException(status_code=400, detail="По этому сегменту писать нельзя.")

    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Текст рассылки пустой.")
    if len(text) > MAX_TEXT:
        raise HTTPException(
            status_code=400,
            detail=f"Текст длиннее {MAX_TEXT} символов — Telegram не пропустит.",
        )

    # Ловим сломанную разметку здесь, а не на отчёте через час:
    # Telegram отказался бы принять такое сообщение у всех получателей.
    problems = markup.validate(text)
    if problems:
        raise HTTPException(
            status_code=400,
            detail="Ошибка в оформлении текста — " + " ".join(problems),
        )

    send_at = _send_time(body.send_at)

    # Две рассылки разом делят один и тот же лимит отправки и растягивают
    # обе. Пусть первая закончится.
    if send_at is None and await _busy_now(session):
        raise HTTPException(
            status_code=409, detail="Одна рассылка уже идёт. Дождитесь её окончания."
        )

    recipients = await segment_service.count_recipients(session, chosen)
    if not recipients:
        raise HTTPException(status_code=400, detail="В этом сегменте некому писать.")

    job = await job_service.enqueue(
        session,
        JobType.broadcast,
        payload={
            "segment": chosen.key,
            "text": text,
            "planned": recipients,
            # Какую кнопку подставить под сообщение: «купить» или просто
            # возврат в меню. Решает оператор — рассылка бывает и полезной,
            # а не только продающей.
            "button": "buy" if body.button == "buy" else "menu",
            "name": body.name.strip()[:80],
            "block": body.draft or None,
        },
        created_by=user.username,
        run_after=send_at,
    )

    log.info(
        "Оператор %s поставил рассылку #%s: сегмент «%s», получателей %s",
        user.username,
        job.id,
        chosen.title,
        recipients,
    )
    if send_at is not None:
        return {
            "id": job.id,
            "message": f"Рассылка запланирована на {send_at:%d.%m в %H:%M}: «{chosen.title}». "
            "Число получателей посчитается заново в момент отправки.",
        }
    return {
        "id": job.id,
        "message": (
            f"Рассылка запущена: «{chosen.title}», "
            f"{recipients} получателей. Отчёт появится в списке."
        ),
    }


class TestRequest(BaseModel):
    text: str = ""
    button: str = "menu"
    draft: str | None = None
    # Кому отправить проверку. Пусто — всем проверяющим.
    to: int | None = None


@router.post("/test")
async def broadcast_test(body: TestRequest, session: DbSession, user: CurrentUser):
    """Отправить сообщение себе — до того, как его увидят все.

    Рассылку нельзя отозвать по-настоящему: Telegram разрешает удалять
    свои сообщения двое суток, а прочитают их за первые минуты. Поэтому
    единственная настоящая проверка — увидеть письмо своими глазами
    и нажать кнопку под ним. Один раз нажатая кнопка, которая не привела
    куда надо, стоит дороже всей рассылки.

    Отправляем напрямую, минуя очередь: получателей один-два, скорость
    Telegram это не задевает, а ждать своей очереди за чужой рассылкой
    тут нечего — проверка нужна сейчас.

    Получатели — список проверяющих, который ведётся здесь же, в панели.
    """

    from app.bot.keyboards import broadcast_kb

    drafted = await _draft_text(session, body.draft)
    if drafted is not None:
        body.text = drafted
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Текст рассылки пустой.")
    if len(text) > MAX_TEXT:
        raise HTTPException(
            status_code=400,
            detail=f"Текст длиннее {MAX_TEXT} символов — Telegram не пропустит.",
        )

    problems = markup.validate(text)
    if problems:
        raise HTTPException(
            status_code=400,
            detail="Ошибка в оформлении текста — " + " ".join(problems),
        )

    testers = await _tester_ids(session)
    if not testers:
        raise HTTPException(
            status_code=400,
            detail="Некому отправлять: добавьте себя в список проверяющих.",
        )

    if body.to is not None and body.to not in testers:
        # Проверка — это «себе». Отправка произвольному человеку из базы
        # отсюда невозможна намеренно: сырой текст, который ещё правят,
        # не должен уйти покупателю.
        raise HTTPException(
            status_code=400,
            detail="Этого получателя нет в списке проверяющих.",
        )

    targets = [body.to] if body.to is not None else testers

    from app.services import bot_blocks

    await bot_blocks.load(session)
    keyboard = broadcast_kb(body.button == "buy")

    from app.telegram_api import make_bot

    bot = make_bot()

    sent = 0
    failures: list[str] = []
    try:
        for owner_id in targets:
            try:
                if body.draft:
                    await _send_drafted(session, bot, owner_id, body.draft)
                else:
                    await bot.send_message(owner_id, text, reply_markup=keyboard)
                sent += 1
            except Exception as exc:  # noqa: BLE001
                log.warning("Проверочная отправка владельцу %s не удалась: %s",
                            owner_id, exc)
                failures.append(str(exc)[:160])
    finally:
        await bot.session.close()

    if not sent:
        # Самая частая причина — владелец не нажимал /start у своего бота:
        # Telegram не даёт боту писать первым.
        raise HTTPException(
            status_code=400,
            detail=(
                "Не удалось отправить. Чаще всего это значит, что вы ещё "
                "не нажимали /start в своём боте — Telegram не разрешает "
                "боту писать первым. "
                + (failures[0] if failures else "")
            ),
        )

    log.info("%s отправил себе проверочное сообщение рассылки", user.username)
    return {
        "message": (
            "Отправил вам в Telegram. Проверьте текст и обязательно нажмите "
            "кнопку под сообщением — до того, как это сделают люди."
        )
    }


async def _send_drafted(session, bot, chat_id: int, key: str) -> None:
    """Проверочная отправка сообщения из редактора: как его получит клиент."""
    from app.models import BotUser
    from app.services import bot_blocks, preview

    person = await session.get(BotUser, chat_id)
    text, markup, media = await bot_blocks.render(
        session, key, bot_blocks.esc(person.first_name if person else "")
    )
    await preview.deliver(session, bot, chat_id, text, markup, media)


@router.post("/{job_id}/cancel")
async def broadcast_cancel(job_id: int, session: DbSession, user: CurrentUser):
    """Отменить рассылку, которая ещё не начала отправляться."""
    # Под замком: бот мог взять её в работу в эту же секунду
    job = await session.get(Job, job_id, with_for_update=True)
    if job is None or job.type != JobType.broadcast:
        raise HTTPException(status_code=404, detail="Рассылка не найдена.")

    if job.status != JobStatus.queued:
        raise HTTPException(
            status_code=409,
            detail="Отменить можно только рассылку, которая ещё не началась.",
        )

    job.status = JobStatus.cancelled
    await session.commit()

    log.info("Оператор %s отменил рассылку #%s", user.username, job_id)
    return {"message": "Рассылка отменена."}


@router.post("/{job_id}/revoke", status_code=202)
async def broadcast_revoke(job_id: int, session: DbSession, user: CurrentUser):
    """Удалить сообщения рассылки у получателей.

    Telegram разрешает боту удалять свои сообщения только 48 часов.
    Что старше — останется в чатах, это ограничение платформы.
    """
    job = await session.get(Job, job_id)
    if job is None or job.type != JobType.broadcast:
        raise HTTPException(status_code=404, detail="Рассылка не найдена.")

    remaining = (
        await session.scalar(
            select(func.count())
            .select_from(BroadcastMessage)
            .where(
                BroadcastMessage.job_id == job_id,
                BroadcastMessage.deleted_at.is_(None),
            )
        )
        or 0
    )
    if not remaining:
        raise HTTPException(
            status_code=409,
            detail=(
                "Удалять нечего: сообщения уже отозваны или рассылка была "
                "раньше, чем мы начали запоминать их номера."
            ),
        )

    if await job_service.has_active(session, JobType.revoke_broadcast):
        raise HTTPException(status_code=409, detail="Другой отзыв уже выполняется.")

    await job_service.enqueue(
        session,
        JobType.revoke_broadcast,
        payload={"job_id": job_id},
        created_by=user.username,
    )

    log.info(
        "Оператор %s отзывает рассылку #%s (%s сообщений)",
        user.username,
        job_id,
        remaining,
    )
    return {
        "message": (
            f"Отзыв запущен: {remaining} сообщений. Те, что старше 48 часов, "
            "Telegram удалить не позволит."
        )
    }


@router.delete("/{job_id}")
async def broadcast_delete(job_id: int, session: DbSession, user: CurrentUser):
    """Убрать рассылку из истории панели. У получателей сообщения останутся."""
    job = await session.get(Job, job_id, with_for_update=True)
    if job is None or job.type != JobType.broadcast:
        raise HTTPException(status_code=404, detail="Рассылка не найдена.")

    if job.status in (JobStatus.running, JobStatus.queued):
        raise HTTPException(
            status_code=409,
            detail="Рассылка ещё не закончилась. Дождитесь конца или сначала отмените её.",
        )

    await session.delete(job)
    await session.commit()

    log.info("Оператор %s удалил рассылку #%s из истории", user.username, job_id)
    return {"message": "Рассылка убрана из истории."}
