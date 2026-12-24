"""Тарифы: что продаётся, почём и что открывает покупка.

Тариф это название, цена и любой набор позиций: каналы
из раздела «Каналы», файлы (обычно PDF), загруженные здесь же, и токены.

Новый тариф создаётся выключенным: сначала цена и состав, потом продажа.
Удалить можно только тариф, по которому не было ни одного платежа —
даже незавершённого. По оплаченному тарифу история покупок должна
пережить его, а по незавершённому человек может доплатить в любую
минуту, и доступ ему надо будет выдать по этому тарифу.
"""

from __future__ import annotations

import logging
import re
from decimal import Decimal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, DbSession
from app.enums import EventKind, PaymentStatus
from app import access_codes
from app.models import Entitlement, Payment, ProductFile, Tariff
from app.services import access, events, markup, payment_setup, payments

log = logging.getLogger(__name__)
router = APIRouter(prefix="/products", tags=["Тарифы"])

TOKENS_MAX = 1_000_000


def _description(raw: str) -> str | None:
    """В описании работает оформление Telegram, поэтому проверяем его сразу."""
    text = raw.strip()
    problems = markup.validate(text)
    if problems:
        raise HTTPException(
            status_code=400, detail="Описание: ошибка в оформлении. " + " ".join(problems)
        )
    return text or None


def _row(tariff: Tariff, paid: dict, buyers: dict, names: dict) -> dict:
    return {
        "id": tariff.id,
        "code": tariff.code,
        "title": tariff.title,
        "subtitle": tariff.subtitle,
        "button_title": tariff.button_title,
        "description": tariff.description,
        "price": float(tariff.price or 0),
        "price_label": payments.price_label(tariff.price),
        "is_active": tariff.is_active,
        "sort_order": tariff.sort_order,
        "grants": tariff.features,
        "tokens": tariff.tokens,
        "grants_labels": access.contents(tariff, names),
        "paid_count": paid.get(tariff.code, 0),
        "buyers_count": buyers.get(tariff.code, 0),
    }


@router.get("")
async def product_list(session: DbSession, user: CurrentUser):
    items = (
        await session.scalars(select(Tariff).order_by(Tariff.sort_order, Tariff.id))
    ).all()

    # Продажи по снимку кода в платеже: переименованный тариф не должен
    # терять свою историю.
    rows = (
        await session.execute(
            select(
                Payment.tariff_code,
                func.count(Payment.id),
                func.count(func.distinct(Payment.user_id)),
            )
            .where(Payment.status == PaymentStatus.succeeded)
            .group_by(Payment.tariff_code)
        )
    ).all()
    paid = {code: int(count) for code, count, _ in rows}
    buyers = {code: int(people) for code, _, people in rows}

    catalog = await access.catalog(session)
    names = {item.code: item.label for item in catalog}
    files = (
        await session.execute(
            select(ProductFile.id, ProductFile.title, ProductFile.filename, ProductFile.size)
            .order_by(ProductFile.id)
        )
    ).all()
    return {
        "products": [_row(item, paid, buyers, names) for item in items],
        "options": [{"value": i.code, "label": i.title, "kind": i.kind} for i in catalog],
        "files": [
            {
                "id": file_id,
                "title": title,
                "filename": filename,
                "size": size,
                "tariffs": [t.title for t in items if access_codes.file(file_id) in t.features],
            }
            for file_id, title, filename, size in files
        ],
        # Почему сейчас нельзя купить. Пусто — всё в порядке
        "problem": await payment_setup.sale_problem(session),
    }


async def _clean_grants(session, raw: list[str], count: int) -> list[str]:
    """Состав тарифа: только то, что существует, без повторов."""
    known = {item.code for item in await access.catalog(session)}
    for code in raw:
        if code not in known:
            raise HTTPException(status_code=400, detail=f"Неизвестный доступ: {code}")
    if not raw and not count:
        # Тариф, который ничего не открывает, это деньги ни за что.
        raise HTTPException(status_code=400, detail="Отметьте, что открывает покупка.")
    return list(dict.fromkeys(raw))


class EditTariff(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    button_title: str | None = Field(default=None, max_length=32)
    subtitle: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price: Decimal | None = Field(default=None, ge=0, le=1_000_000)
    is_active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=1000)
    grants: list[str] | None = None
    tokens: int | None = Field(default=None, ge=0, le=TOKENS_MAX)


@router.patch("/{tariff_id}")
async def product_save(
    tariff_id: int, body: EditTariff, session: DbSession, user: CurrentUser
):
    tariff = await session.get(Tariff, tariff_id)
    if tariff is None:
        raise HTTPException(status_code=404, detail="Тариф не найден.")

    if body.grants is not None or body.tokens is not None:
        count = tariff.tokens if body.tokens is None else body.tokens
        grants = tariff.grants if body.grants is None else body.grants
        tariff.grants = await _clean_grants(session, grants, count)
        tariff.tokens = count

    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Название не может быть пустым.")
        tariff.title = title
    if body.subtitle is not None:
        tariff.subtitle = body.subtitle.strip() or None
    if body.button_title is not None:
        tariff.button_title = body.button_title.strip() or None
    if body.description is not None:
        tariff.description = _description(body.description)
    if body.price is not None:
        tariff.price = body.price
    if body.sort_order is not None:
        tariff.sort_order = body.sort_order

    if body.is_active is not None:
        # Включить тариф с нулевой ценой нельзя: ЮKassa откажется создавать
        # платёж, и человек увидит кнопку, которая не работает.
        if body.is_active and Decimal(str(tariff.price or 0)) <= 0:
            raise HTTPException(
                status_code=400,
                detail="Сначала поставьте цену: тариф с нулевой ценой не продать.",
            )
        if body.is_active and not tariff.features and not tariff.tokens:
            raise HTTPException(status_code=400, detail="Отметьте, что открывает покупка.")
        tariff.is_active = body.is_active

    await events.log_event(
        session,
        EventKind.admin_action,
        None,
        {
            "action": "tariff",
            "code": tariff.code,
            "price": str(tariff.price),
            "is_active": tariff.is_active,
            "by": user.username,
        },
    )
    await session.commit()
    log.info("%s сохранил тариф %s", user.username, tariff.code)
    return {"message": "Сохранено."}


# Код тарифа уходит в кнопки бота (buy:<код>) и в платёж. Только латиница,
# цифры и подчёркивание: Telegram пропускает в данные кнопки 64 байта, а
# кириллица занимает вдвое больше и выглядит в журналах как мусор.
CODE_RE = re.compile(r"^[a-z0-9_]{2,32}$")

_TRANSLIT = dict(
    zip(
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
        [
            "a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m",
            "n", "o", "p", "r", "s", "t", "u", "f", "h", "ts", "ch", "sh", "sch",
            "", "y", "", "e", "yu", "ya",
        ],
    )
)


def _code_from(title: str) -> str:
    """Читаемый код из названия: «Курс по лепке» → kurs_po_lepke."""
    latin = "".join(_TRANSLIT.get(char, char) for char in title.lower())
    words = re.findall(r"[a-z0-9]+", latin)
    return "_".join(words)[:32].strip("_") or "tariff"


class NewTariff(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    button_title: str | None = Field(default=None, max_length=32)
    price: Decimal = Field(default=Decimal("0"), ge=0, le=1_000_000)
    grants: list[str] = Field(default_factory=list)
    tokens: int = Field(default=0, ge=0, le=TOKENS_MAX)
    subtitle: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    code: str | None = Field(default=None, max_length=32)


@router.post("", status_code=201)
async def product_create(body: NewTariff, session: DbSession, user: CurrentUser):
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Назовите тариф.")

    grants = await _clean_grants(session, body.grants, body.tokens)

    wanted = (body.code or "").strip().lower()
    if wanted and not CODE_RE.match(wanted):
        raise HTTPException(
            status_code=400,
            detail="Код: латиница, цифры и подчёркивание, от 2 до 32 знаков. Можно оставить пустым.",
        )
    base = wanted or _code_from(title)

    # Свободный код: kurs, kurs_2, kurs_3 … Явно заданный код не
    # подменяется молча — если он занят, об этом надо сказать.
    code, n = base, 2
    while await session.scalar(select(Tariff.id).where(Tariff.code == code)):
        if wanted:
            raise HTTPException(status_code=400, detail=f"Код «{code}» уже занят.")
        code = f"{base[:28]}_{n}"
        n += 1

    last = await session.scalar(select(func.max(Tariff.sort_order)))
    tariff = Tariff(
        code=code,
        title=title,
        subtitle=(body.subtitle or "").strip() or None,
        button_title=(body.button_title or "").strip() or None,
        description=_description(body.description or ""),
        price=body.price,
        grants=grants,
        tokens=body.tokens,
        # Выключен: включают, когда проверили цену и состав.
        is_active=False,
        sort_order=(last or 0) + 10,
    )
    session.add(tariff)
    await events.log_event(
        session,
        EventKind.admin_action,
        None,
        {"action": "tariff_create", "code": code, "by": user.username},
    )
    await session.commit()
    log.info("%s создал тариф %s", user.username, code)
    return {"id": tariff.id, "message": "Тариф создан. Проверьте цену и включите продажу."}


@router.delete("/{tariff_id}")
async def product_delete(tariff_id: int, session: DbSession, user: CurrentUser):
    tariff = await session.get(Tariff, tariff_id)
    if tariff is None:
        raise HTTPException(status_code=404, detail="Тариф не найден.")

    used = await session.scalar(
        select(func.count(Payment.id)).where(
            (Payment.tariff_id == tariff.id) | (Payment.tariff_code == tariff.code)
        )
    )
    if used:
        raise HTTPException(
            status_code=400,
            detail="По этому тарифу уже были платежи. Его можно только снять с продажи: "
            "история покупок должна остаться.",
        )

    title = tariff.title
    await session.delete(tariff)
    await events.log_event(
        session,
        EventKind.admin_action,
        None,
        {"action": "tariff_delete", "code": tariff.code, "by": user.username},
    )
    await session.commit()
    log.info("%s удалил тариф %s", user.username, title)
    return {"message": f"Тариф «{title}» удалён."}


# ---------------------------------------------------------------------------
#  Файлы
# ---------------------------------------------------------------------------

FILE_LIMIT = 20 * 1024 * 1024
FILE_TITLE_LIMIT = 24


def _file_title(raw: str) -> str:
    title = " ".join((raw or "").split())
    if not title:
        raise HTTPException(status_code=400, detail="Назовите файл: имя стоит на кнопке в боте.")
    if len(title) > FILE_TITLE_LIMIT:
        raise HTTPException(
            status_code=400,
            detail=f"Название не длиннее {FILE_TITLE_LIMIT} знаков: оно стоит на кнопке в боте.",
        )
    return title


async def _file_bytes(upload: UploadFile) -> tuple[bytes, str, str]:
    data = await upload.read(FILE_LIMIT + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Файл пустой.")
    if len(data) > FILE_LIMIT:
        raise HTTPException(status_code=400, detail="Файл больше 20 МБ. Сожмите его.")
    name = (upload.filename or "file").replace("/", "_").replace("\\", "_")[:200]
    return data, name, (upload.content_type or "")[:100]


async def _get_file(session, file_id: int) -> ProductFile:
    item = await session.get(ProductFile, file_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Файл не найден.")
    return item


@router.post("/files", status_code=201)
async def file_add(
    session: DbSession,
    user: CurrentUser,
    title: str = Form(...),
    file: UploadFile = File(...),
):
    clean = _file_title(title)
    data, name, mime = await _file_bytes(file)
    item = ProductFile(title=clean, filename=name, mime=mime, size=len(data), data=data)
    session.add(item)
    await session.commit()
    log.info("%s загрузил файл «%s»", user.username, clean)
    return {"id": item.id, "message": f"Файл «{clean}» загружен. Отметьте его в нужном тарифе."}


class FileTitle(BaseModel):
    title: str


@router.patch("/files/{file_id}")
async def file_rename(file_id: int, body: FileTitle, session: DbSession, user: CurrentUser):
    item = await _get_file(session, file_id)
    item.title = _file_title(body.title)
    await session.commit()
    return {"message": "Название сохранено."}


@router.post("/files/{file_id}/replace")
async def file_replace(
    file_id: int, session: DbSession, user: CurrentUser, file: UploadFile = File(...)
):
    """Новая версия того же файла: кто уже купил, получит обновлённую."""
    item = await _get_file(session, file_id)
    data, name, mime = await _file_bytes(file)
    item.data, item.filename, item.mime, item.size = data, name, mime, len(data)
    # Старый file_id указывает на прежнюю версию в Telegram
    item.file_id = None
    await session.commit()
    return {"message": f"Файл «{item.title}» обновлён."}


@router.delete("/files/{file_id}")
async def file_delete(file_id: int, session: DbSession, user: CurrentUser):
    item = await _get_file(session, file_id)
    code = access_codes.file(file_id)

    used = [
        tariff.title
        for tariff in await session.scalars(select(Tariff))
        if code in tariff.features
    ]
    if used:
        raise HTTPException(
            status_code=400,
            detail="Файл входит в тариф: " + ", ".join(used) + ". Сначала уберите его оттуда.",
        )
    owners = await session.scalar(
        select(func.count(Entitlement.id)).where(
            Entitlement.feature == code, Entitlement.revoked_at.is_(None)
        )
    )
    if owners:
        raise HTTPException(
            status_code=400,
            detail=f"Этот файл уже купили ({owners} чел.), он должен остаться у них. "
            "Можно заменить его новой версией.",
        )

    title = item.title
    await session.delete(item)
    await session.commit()
    return {"message": f"Файл «{title}» удалён."}
