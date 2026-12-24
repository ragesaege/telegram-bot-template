"""Сообщения бота: холст блоков в панели.

Что можно:
  * править текст, фрагменты и подписи кнопок любого блока;
  * заводить свои блоки, давать им команду (/about) и вложение
    (фото, видео, аудио, документ);
  * добавлять под сообщение свои кнопки: в другой блок или по ссылке;
  * двигать карточки (место хранится на сервере, оно общее для всех,
    кто работает в панели);
  * удалять свои блоки. Системные удалить нельзя, их можно вернуть
    к исходному тексту.

Всё это — черновик. Подписчики видят правки только после «Опубликовать»,
а до того сообщение можно отправить себе на проверку.

Число на карточке — сколько разных людей видели это сообщение.
"""

from __future__ import annotations

import logging
import re

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import select, update

from app import scenarios
from app.api.deps import CurrentUser, DbSession
from app.enums import EventKind
from app.models import BotBlock, BotMedia, Channel, ProductFile, Tariff
from app.services import ai, bot_blocks, events, markup, preview

log = logging.getLogger(__name__)
router = APIRouter(prefix="/funnel", tags=["Сообщения бота"])

RESERVED_COMMANDS = {"/start", "/menu", "/help"}
COMMAND_RE = re.compile(r"^/[a-z0-9_]{1,30}$")
MEDIA_LIMIT = 20 * 1024 * 1024  # Telegram принимает от бота до 50 МБ, держим запас
MEDIA_KINDS = {
    "photo": "Фото",
    "video": "Видео",
    "video_note": "Видео-кружок",
    "audio": "Аудио",
    "document": "Документ",
}
# Блоки, к которым можно приложить файл. Экран доступов и счёт собраны
# из нескольких частей с кнопками оплаты и каналов, файл там лишний.
MEDIA_SYSTEM = {"start", "help", "no_access", "invoice", "followups_stopped"}


def _about_ai(key: str) -> bool:
    return key == ai.BLOCK or scenarios.by_block(key) is not None


def _media_allowed(key: str) -> bool:
    spec = bot_blocks.BY_KEY.get(key)
    return spec is None or key in MEDIA_SYSTEM or scenarios.by_block(key) is not None


def _placeholders(spec) -> list[tuple[str, str]]:
    """Имя и контакт работают в любом сообщении, остальное зависит от блока."""
    own = list(spec.placeholders) if spec else []
    taken = {name for name, _ in own}
    return [*(p for p in bot_blocks.COMMON_PLACEHOLDERS if p[0] not in taken), *own]


async def _row(session, key: str) -> BotBlock:
    row = await session.get(BotBlock, key)
    if row is None:
        spec = bot_blocks.BY_KEY.get(key)
        if spec is None:
            raise HTTPException(status_code=404, detail="Блок не найден.")
        # Системный блок, которого ещё нет в базе: создаём по реестру
        await bot_blocks.ensure_defaults(session)
        row = await session.get(BotBlock, key)
    if row.removed:
        raise HTTPException(status_code=404, detail="Блок не найден.")
    return row


def _serialize(
    row: BotBlock,
    views: dict[str, int],
    media: dict[int, BotMedia],
    samples: dict[str, list[str]] | None = None,
) -> dict:
    spec = bot_blocks.BY_KEY.get(row.key)
    block = bot_blocks._from_row(row)
    item = media.get(row.media_id) if row.media_id else None
    buttons = []
    for button in block.buttons:
        entry = {
            "id": button.get("id"),
            "text": button.get("text") or "",
            "kind": button.get("kind") or "block",
            "target": button.get("target"),
            "url": button.get("url"),
        }
        if entry["kind"] == "system" and spec:
            sb = next((b for b in spec.buttons if b.id == entry["id"]), None)
            if sb is None:
                continue
            entry["target"] = sb.target
            entry["hint"] = sb.hint
            entry["default"] = sb.default
        buttons.append(entry)

    return {
        "key": row.key,
        "status": bot_blocks.status_of(row),
        "testable": preview.testable(row.key),
        "system": spec is not None,
        "title": block.title,
        "hint": spec.hint if spec else "",
        "text": block.text,
        "default_text": spec.text if spec else None,
        "text_editable": spec.text_editable if spec else True,
        "entry": list(spec.entry) if spec else ([row.command] if row.command else []),
        "command": row.command,
        "placeholders": [
            {"name": name, "hint": hint}
            for name, hint in _placeholders(spec)
        ],
        "fragments": [
            {
                "key": f.key,
                "title": f.title,
                "hint": f.hint,
                "value": block.fragments.get(f.key, f.default),
                "default": f.default,
            }
            for f in (spec.fragments if spec else ())
        ],
        "buttons": buttons,
        "auto": [
            {
                "label": a.label,
                "target": a.target,
                "hint": a.hint,
                "when": a.when,
                "items": (samples or {}).get(a.source, []),
            }
            for a in (spec.auto if spec else ())
        ],
        "flows": [{"target": t, "label": label} for t, label in (spec.flows if spec else ())],
        "targetable": spec.targetable if spec else True,
        "custom_buttons": spec.custom_buttons if spec else True,
        "media_allowed": _media_allowed(row.key),
        "media": (
            {
                "id": item.id,
                "kind": item.kind,
                "kind_label": MEDIA_KINDS.get(item.kind, item.kind),
                "filename": item.filename,
                "size": item.size,
            }
            if item
            else None
        ),
        "views": views.get(row.key, 0),
        # Пусто — карточку расставит панель: она знает размеры и связи
        "x": row.x,
        "y": row.y,
    }


async def _all(session) -> list[dict]:
    rows = [
        row
        for row in (await session.scalars(select(BotBlock))).all()
        if not bot_blocks.is_hidden(row.key) and not row.removed
        # Нейросеть не подключена — её сообщения только загромождали бы холст
        and (ai.connected() or not _about_ai(row.key))
    ]
    views = await bot_blocks.view_counts(session)
    media_ids = [r.media_id for r in rows if r.media_id]
    media = {}
    if media_ids:
        found = await session.scalars(select(BotMedia).where(BotMedia.id.in_(media_ids)))
        media = {m.id: m for m in found}

    order = {spec.key: i for i, spec in enumerate(bot_blocks.SPECS)}
    rows = sorted(rows, key=lambda r: (order.get(r.key, 999), r.updated_at or 0))
    samples = await _samples(session)
    return [_serialize(r, views, media, samples) for r in rows]


async def _samples(session) -> dict[str, list[str]]:
    """Подписи кнопок, которые бот строит сам, как их увидит человек."""
    from app.bot import keyboards
    from app.services import tariffs as tariff_service

    selling = [keyboards._tariff_button(t) for t in await tariff_service.active(session)]
    channels = [
        keyboards._fit(c.button_label)
        for c in await session.scalars(
            select(Channel)
            .where(Channel.is_active.is_(True), Channel.invite_url.is_not(None))
            .order_by(Channel.sort_order, Channel.id)
        )
    ]
    files = [
        keyboards._fit(title)
        for title in await session.scalars(select(ProductFile.title).order_by(ProductFile.id))
    ]
    return {"tariffs": selling, "offers": selling, "channels": channels, "files": files}


@router.get("")
async def funnel(session: DbSession, user: CurrentUser):
    await bot_blocks.ensure_defaults(session)
    await session.commit()
    return {
        "blocks": await _all(session),
        "changes": await bot_blocks.pending(session),
        "media_kinds": [{"value": k, "label": v} for k, v in MEDIA_KINDS.items()],
        "tariffs": [
            {"value": code, "label": title}
            for code, title in (
                await session.execute(
                    select(Tariff.code, Tariff.title).order_by(Tariff.sort_order, Tariff.id)
                )
            ).all()
        ],
    }


# ---------------------------------------------------------------------------
#  Правка блока
# ---------------------------------------------------------------------------


class ButtonIn(BaseModel):
    id: str | None = None
    text: str = ""
    kind: str = "block"  # block | url | pay | stop | system
    target: str | None = None
    url: str | None = None


class BlockPatch(BaseModel):
    title: str | None = None
    text: str | None = None
    fragments: dict[str, str] | None = None
    buttons: list[ButtonIn] | None = None
    command: str | None = None


def _check_markup(label: str, text: str) -> None:
    problems = markup.validate(text)
    if problems:
        raise HTTPException(
            status_code=400, detail=f"{label}: ошибка в оформлении — " + " ".join(problems)
        )


@router.patch("/blocks/{key}")
async def block_update(key: str, body: BlockPatch, session: DbSession, user: CurrentUser):
    row = await _row(session, key)
    spec = bot_blocks.BY_KEY.get(key)

    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Название блока пустое.")
        row.title = title[:80]

    if body.text is not None:
        if spec and not spec.text_editable:
            raise HTTPException(status_code=400, detail="Текст этого блока задаётся в другом разделе.")
        text = body.text.strip()
        if not text and not spec:
            raise HTTPException(status_code=400, detail="Пустое сообщение Telegram не отправит.")
        if len(text) > bot_blocks.TEXT_LIMIT:
            raise HTTPException(
                status_code=400,
                detail=f"Текст длиннее {bot_blocks.TEXT_LIMIT} знаков — Telegram не пропустит.",
            )
        _check_markup("Текст", text)
        row.text = text

    if body.fragments is not None and spec:
        fragments = dict(row.fragments or {})
        for frag in spec.fragments:
            if frag.key in body.fragments:
                value = (body.fragments[frag.key] or "").strip()
                _check_markup(frag.title, value)
                fragments[frag.key] = value or frag.default
        row.fragments = fragments

    if body.buttons is not None:
        row.buttons = await _clean_buttons(session, key, spec, body.buttons)

    if body.command is not None:
        if spec:
            raise HTTPException(status_code=400, detail="У системного блока своя команда.")
        row.command = await _clean_command(session, key, body.command)

    await events.log_event(
        session, EventKind.admin_action, None,
        {"action": "bot_block", "block": key, "by": user.username},
    )
    await session.commit()
    bot_blocks.invalidate()
    if bot_blocks.is_broadcast(key):
        return {"message": "Сохранено."}
    return {"message": "Сохранено в черновик. Подписчики увидят после публикации."}


async def _clean_command(session, key: str, raw: str) -> str | None:
    command = (raw or "").strip().lower()
    if not command:
        return None
    if not command.startswith("/"):
        command = "/" + command
    if not COMMAND_RE.match(command):
        raise HTTPException(
            status_code=400,
            detail="Команда — латиница, цифры и «_», до 30 знаков. Например /about",
        )
    if command in RESERVED_COMMANDS:
        raise HTTPException(status_code=400, detail=f"{command} уже занята ботом.")
    taken = await session.scalar(
        select(BotBlock.key).where(BotBlock.command == command, BotBlock.key != key)
    )
    if taken:
        raise HTTPException(status_code=400, detail=f"{command} уже открывает другой блок.")
    return command


async def _clean_buttons(session, key: str, spec, items: list[ButtonIn]) -> list[dict]:
    keys = set(
        (await session.scalars(select(BotBlock.key).where(BotBlock.removed.is_(False)))).all()
    )
    targetable = {
        k
        for k in keys
        if not bot_blocks.is_hidden(k)
        and (bot_blocks.BY_KEY[k].targetable if k in bot_blocks.BY_KEY else True)
    }
    system_ids = {b.id: b for b in (spec.buttons if spec else ())}
    allow_custom = spec.custom_buttons if spec else True

    result: list[dict] = []
    seen_system: set[str] = set()
    custom = 0
    for item in items:
        text = " ".join((item.text or "").split())
        if item.kind == "system" or (item.id in system_ids):
            if item.id not in system_ids:
                continue
            seen_system.add(item.id)
            result.append(
                {"id": item.id, "kind": "system", "text": text[: bot_blocks.BUTTON_TEXT_LIMIT]
                 or system_ids[item.id].default}
            )
            continue

        if not allow_custom:
            raise HTTPException(status_code=400, detail="Под этим сообщением свои кнопки не ставятся.")
        if not text:
            raise HTTPException(status_code=400, detail="У кнопки нет подписи.")
        if len(text) > bot_blocks.BUTTON_TEXT_LIMIT:
            raise HTTPException(
                status_code=400,
                detail=f"Подпись «{text}» длиннее {bot_blocks.BUTTON_TEXT_LIMIT} знаков: "
                "на телефоне она обрежется.",
            )
        custom += 1
        entry = {"id": item.id or bot_blocks.new_button_id(), "text": text, "kind": item.kind}
        if item.kind == "url":
            url = (item.url or "").strip()
            if url and not url.startswith(("https://", "http://", "tg://")):
                raise HTTPException(
                    status_code=400, detail=f"Ссылка у кнопки «{text}» должна начинаться с https://"
                )
            entry["url"] = url or None
        elif item.kind == "stop":
            # Отписка от напоминаний: под другими сообщениями ей не место
            if not bot_blocks.is_reminder(key):
                raise HTTPException(status_code=400, detail="Такая кнопка бывает только в напоминаниях.")
        elif item.kind == "pay":
            code = item.target or None
            if code is not None and not await session.scalar(
                select(Tariff.id).where(Tariff.code == code)
            ):
                raise HTTPException(status_code=400, detail=f"Тариф кнопки «{text}» не найден.")
            entry["target"] = code
        elif item.kind == "block":
            target = item.target or None
            if target is not None and target not in targetable:
                raise HTTPException(
                    status_code=400, detail=f"Кнопка «{text}» ведёт в блок, куда кнопкой попасть нельзя."
                )
            if target == key:
                raise HTTPException(status_code=400, detail="Кнопка не может вести в свой же блок.")
            entry["target"] = target
        else:
            raise HTTPException(status_code=400, detail="Неизвестный вид кнопки.")
        result.append(entry)

    if custom > bot_blocks.CUSTOM_BUTTONS_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"Не больше {bot_blocks.CUSTOM_BUTTONS_LIMIT} своих кнопок под одним сообщением.",
        )
    # Системные кнопки не пропадают, даже если панель их не прислала
    for sid, sb in system_ids.items():
        if sid not in seen_system:
            result.insert(0, {"id": sid, "kind": "system", "text": sb.default})
    return result


# ---------------------------------------------------------------------------
#  Создание, удаление, место на холсте
# ---------------------------------------------------------------------------


class BlockCreate(BaseModel):
    title: str = ""
    x: float | None = None
    y: float | None = None
    # Сразу подключить: кнопка из блока source ведёт в новый
    source: str | None = None


async def _free_title(session) -> str:
    """«Сообщение 2», «Сообщение 3»… Одинаковые названия путали кнопки."""
    taken = set((await session.scalars(select(BotBlock.title))).all())
    number = 1
    while f"Сообщение {number}" in taken:
        number += 1
    return f"Сообщение {number}"


@router.post("/blocks", status_code=201)
async def block_create(body: BlockCreate, session: DbSession, user: CurrentUser):
    key = bot_blocks.new_key()
    title = (body.title or "").strip()[:80] or await _free_title(session)
    session.add(
        BotBlock(
            key=key,
            system=False,
            title=title,
            text="Текст нового сообщения. Нажмите на блок, чтобы его изменить.",
            buttons=[],
            fragments={},
            x=body.x,
            y=body.y,
        )
    )
    await session.flush()

    if body.source:
        source = await _row(session, body.source)
        spec = bot_blocks.BY_KEY.get(body.source)
        if spec and not spec.custom_buttons:
            raise HTTPException(status_code=400, detail="Под этим сообщением свои кнопки не ставятся.")
        source.buttons = [
            *list(source.buttons or []),
            {"id": bot_blocks.new_button_id(), "text": title[:40], "kind": "block", "target": key},
        ]

    await session.commit()
    bot_blocks.invalidate()
    return {"key": key, "message": "Блок добавлен."}


@router.post("/blocks/{key}/duplicate", status_code=201)
async def block_duplicate(key: str, session: DbSession, user: CurrentUser):
    """Копия своего блока. Команда не копируется: она должна быть уникальной."""
    if key in bot_blocks.BY_KEY:
        raise HTTPException(status_code=400, detail="Копировать можно только свои блоки.")
    row = await _row(session, key)

    media_id = None
    if row.media_id:
        media = await session.get(BotMedia, row.media_id)
        if media is not None:
            await session.refresh(media, ["data"])
            # Отдельная запись: удаление копии не должно убрать файл у оригинала
            twin = BotMedia(
                kind=media.kind, filename=media.filename, mime=media.mime,
                size=media.size, data=media.data, file_id=media.file_id,
            )
            session.add(twin)
            await session.flush()
            media_id = twin.id

    new = bot_blocks.new_key()
    session.add(
        BotBlock(
            key=new,
            system=False,
            title=f"{row.title} (копия)"[:80],
            text=row.text,
            buttons=[{**b, "id": bot_blocks.new_button_id()} for b in (row.buttons or [])],
            fragments={},
            media_id=media_id,
            x=(row.x + 40) if row.x is not None else None,
            y=(row.y + 40) if row.y is not None else None,
        )
    )
    await session.commit()
    bot_blocks.invalidate()
    return {"key": new, "message": "Копия блока создана."}


@router.delete("/blocks/{key}")
async def block_delete(key: str, session: DbSession, user: CurrentUser):
    if key in bot_blocks.BY_KEY:
        raise HTTPException(
            status_code=400,
            detail="Системный блок удалить нельзя: без него боту нечего сказать. "
            "Можно вернуть исходный текст.",
        )
    if bot_blocks.is_reminder(key):
        raise HTTPException(status_code=400, detail="Напоминание удаляется на его листе.")
    row = await _row(session, key)

    # Кнопки, которые вели сюда, остаются, но неподключёнными: бот их
    # не показывает, а в панели видно, что их нужно куда-то направить.
    for other in (await session.scalars(select(BotBlock))).all():
        # Новые словари, а не правка старых на месте: изменение внутри
        # JSONB база не замечает, и отвязка молча не сохранилась бы.
        old = list(other.buttons or [])
        if any(b.get("target") == key for b in old):
            other.buttons = [
                {**b, "target": None} if b.get("target") == key else dict(b) for b in old
            ]

    title = row.title
    if row.published is None:
        await bot_blocks.erase(session, row)
        message = f"Блок «{title}» удалён."
    else:
        # Подписчики ещё ходят по старой воронке, уберёт его публикация
        row.removed = True
        row.command = None
        message = f"Блок «{title}» удалён из черновика. Из бота пропадёт после публикации."
    await session.commit()
    bot_blocks.invalidate()
    return {"message": message}


# ---------------------------------------------------------------------------
#  Проверка на себе и публикация
# ---------------------------------------------------------------------------


@router.post("/blocks/{key}/test")
async def block_test(key: str, session: DbSession, user: CurrentUser):
    """Прислать черновик тому, кто нажал. Кнопки в нём ведут по черновику."""
    await _row(session, key)
    if not preview.testable(key):
        raise HTTPException(
            status_code=400,
            detail="Это сообщение бот собирает сам в нужный момент, отдельно его не отправить.",
        )
    try:
        await preview.send(session, user.telegram_id, key)
    except preview.NotSent as problem:
        raise HTTPException(status_code=400, detail=str(problem)) from None
    return {"message": "Отправили вам в Telegram. Подписчики этого не видят."}


@router.post("/publish")
async def funnel_publish(session: DbSession, user: CurrentUser):
    count = await bot_blocks.publish(session)
    await events.log_event(
        session, EventKind.admin_action, None,
        {"action": "funnel_publish", "changes": count, "by": user.username},
    )
    await session.commit()
    bot_blocks.invalidate()
    log.info("%s опубликовал сообщения бота, изменений: %s", user.username, count)
    return {"message": "Опубликовано. Бот отвечает по-новому в течение 10 секунд."}


@router.post("/discard")
async def funnel_discard(session: DbSession, user: CurrentUser):
    await bot_blocks.discard(session)
    await session.commit()
    return {"message": "Правки отменены, черновик снова как в боте."}


class PositionIn(BaseModel):
    x: float
    y: float


@router.post("/blocks/{key}/position")
async def block_move(key: str, body: PositionIn, session: DbSession, user: CurrentUser):
    row = await _row(session, key)
    row.x, row.y = round(body.x, 1), round(body.y, 1)
    await session.commit()
    return {}


@router.post("/layout/reset")
async def layout_reset(session: DbSession, user: CurrentUser):
    await session.execute(update(BotBlock).values(x=None, y=None))
    await session.commit()
    return {"message": "Карточки расставлены заново."}


@router.post("/blocks/{key}/reset")
async def block_reset(key: str, session: DbSession, user: CurrentUser):
    spec = bot_blocks.BY_KEY.get(key)
    if spec is None:
        raise HTTPException(status_code=400, detail="Исходный текст есть только у системных блоков.")
    row = await _row(session, key)
    row.title = spec.title
    row.text = spec.text
    row.fragments = {f.key: f.default for f in spec.fragments}
    custom = [b for b in (row.buttons or []) if b.get("kind") != "system"]
    row.buttons = [
        *({"id": b.id, "kind": "system", "text": b.default} for b in spec.buttons),
        *custom,
    ]
    await session.commit()
    bot_blocks.invalidate()
    return {"message": f"«{spec.title}»: исходный текст возвращён."}


# ---------------------------------------------------------------------------
#  Вложение
# ---------------------------------------------------------------------------


def _kind_of(mime: str, filename: str) -> str:
    mime = (mime or "").lower()
    name = (filename or "").lower()
    if mime in ("image/jpeg", "image/png", "image/webp") or name.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return "photo"
    if mime.startswith("video/") or name.endswith((".mp4", ".mov")):
        return "video"
    if mime.startswith("audio/") or name.endswith((".mp3", ".m4a", ".ogg", ".wav")):
        return "audio"
    return "document"


@router.post("/blocks/{key}/media")
async def block_media(
    key: str,
    session: DbSession,
    user: CurrentUser,
    file: UploadFile = File(...),
    kind: str | None = None,
):
    if not _media_allowed(key):
        raise HTTPException(status_code=400, detail="К этому сообщению файл не прикладывается.")
    row = await _row(session, key)

    data = await file.read(MEDIA_LIMIT + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Файл пустой.")
    if len(data) > MEDIA_LIMIT:
        raise HTTPException(status_code=400, detail="Файл больше 20 МБ. Сожмите его или загрузите ссылкой.")

    filename = (file.filename or "file").replace("/", "_").replace("\\", "_")[:200]
    media_kind = kind if kind in MEDIA_KINDS else _kind_of(file.content_type or "", filename)
    # Фото больше 10 МБ Telegram не примет как фото — пусть уходит документом
    if media_kind == "photo" and len(data) > 10 * 1024 * 1024:
        media_kind = "document"

    old = row.media_id
    media = BotMedia(
        kind=media_kind,
        filename=filename,
        mime=(file.content_type or "")[:100],
        size=len(data),
        data=data,
    )
    session.add(media)
    await session.flush()
    row.media_id = media.id
    await bot_blocks.drop_media(session, old)
    await session.commit()
    bot_blocks.invalidate()
    return {"message": f"{MEDIA_KINDS[media_kind]} прикреплено к сообщению."}


@router.delete("/blocks/{key}/media")
async def block_media_delete(key: str, session: DbSession, user: CurrentUser):
    row = await _row(session, key)
    old = row.media_id
    row.media_id = None
    await bot_blocks.drop_media(session, old)
    await session.commit()
    bot_blocks.invalidate()
    return {"message": "Вложение убрано."}
