"""Оферта и политика: текст, страница и адрес для согласия.

ГДЕ ЛЕЖИТ ТЕКСТ

В базе, а не файлом на чужом хостинге. Владелец правит его в панели,
страница открывается на нашем домене. Это не про удобство: документ
на стороннем облаке однажды исчезает или подменяется, и человеку,
который скажет «я такого не читал», нечего показать.

ПОЧЕМУ В АДРЕСЕ НОМЕР РЕДАКЦИИ

Согласие хранит адрес документа снимком и считается устаревшим, когда
адрес изменился. Значит «спросить согласие заново» — это изменить адрес,
то есть увеличить номер редакции. Решение принимает человек: исправленная
запятая не повод заново спрашивать согласие у всей базы, а новая цена
в оферте — повод. Поэтому номер растёт по галочке в форме, а не сам.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.enums import ConsentKind
from app.models import LegalDocument

log = logging.getLogger(__name__)

# Заголовки по умолчанию — то, что увидит человек, пока владелец
# не переименовал документ по-своему
DEFAULT_TITLES = {
    ConsentKind.privacy: "Политика в отношении обработки персональных данных",
    ConsentKind.offer: "Договор публичной оферты",
}


SAMPLES = Path(__file__).resolve().parent.parent / "samples"
BLANK_RE = re.compile(r"\[\s*впишите[^\]]*\]?", re.IGNORECASE)


class NotReady(Exception):
    """Публиковать рано. Текст показываем владельцу как есть."""


def blanks(body: str) -> list[str]:
    """Места образца, куда владелец ещё не вписал своё."""
    return [" ".join(found.split()) for found in BLANK_RE.findall(body)]


async def sample(session: AsyncSession, kind: ConsentKind) -> str:
    """Образец документа. Что известно об установке, уже подставлено."""
    from app.services import settings_service

    site = base_url()
    known = {
        "{bot}": f"@{settings.bot_username}" if settings.bot_username else "",
        "{site}": site,
        "{privacy}": f"{site}/privacy" if site else "",
        "{contact}": (await settings_service.get(session, "support_contact")).strip(),
    }
    text = (SAMPLES / f"{kind.value}.md").read_text(encoding="utf-8")
    ask = {"{bot}": "@имя бота", "{contact}": "контакт поддержки"}
    for mark, value in known.items():
        text = text.replace(mark, value or f"[ВПИШИТЕ: {ask.get(mark, 'адрес сайта')}]")
    return text.strip()


def base_url() -> str:
    """Домен, на котором открываются страницы документов.

    В этом проекте домен один — тот же, что у панели. Отдельного сайта
    у продукта нет, и заводить его ради двух страниц незачем.

    ВНИМАНИЕ ПРИ СМЕНЕ. Этот адрес копируется снимком в каждое согласие,
    и согласие считается устаревшим, когда адрес изменился. Поменять
    домен здесь — значит спросить согласие заново у всех, кто его уже
    давал. Это не поломка, но и не то, что делают между делом.
    """
    base = (settings.admin_public_url or "").strip().rstrip("/")
    return base if base.startswith("https://") else ""


def page_path(kind: ConsentKind, version: int) -> str:
    """Путь к странице с номером редакции. Без домена.

    Путь постоянный, его можно вписать в описание бота. Номер редакции едет
    параметром — по нему согласие отличает одну редакцию от другой.
    """
    return f"/{kind.value}?v={version}"


async def get(session: AsyncSession, kind: ConsentKind) -> LegalDocument | None:
    return await session.get(LegalDocument, kind)


async def get_or_create(session: AsyncSession, kind: ConsentKind) -> LegalDocument:
    """Документ для правки. Пустая заготовка, если его ещё не заводили."""
    document = await session.get(LegalDocument, kind)
    if document is None:
        document = LegalDocument(
            kind=kind,
            title=DEFAULT_TITLES[kind],
            body="",
            version=1,
            is_published=False,
        )
        session.add(document)
        await session.flush()
    return document


async def all_documents(session: AsyncSession) -> list[LegalDocument]:
    return list((await session.scalars(select(LegalDocument))).all())


async def save(
    session: AsyncSession,
    kind: ConsentKind,
    *,
    title: str,
    body: str,
    publish: bool,
    new_version: bool,
) -> LegalDocument:
    """Сохранить текст. Коммит остаётся на вызывающем.

    `new_version` увеличивает номер редакции, а вместе с ним меняет адрес
    документа — значит все выданные согласия станут устаревшими и будут
    спрошены заново. Поэтому это отдельная галочка, а не следствие правки.
    """
    if publish and not body.strip():
        raise NotReady("Документ пустой. Вставьте текст, потом публикуйте.")
    if publish and (left := blanks(body)):
        raise NotReady(f"Впишите свои данные вместо {left[0]}. Осталось таких мест: {len(left)}.")

    document = await get_or_create(session, kind)
    document.title = title.strip() or DEFAULT_TITLES[kind]
    document.body = body.strip()
    document.is_published = publish
    if new_version:
        document.version += 1
    session.add(document)
    return document


async def public_url(session: AsyncSession, kind: ConsentKind) -> str:
    """Адрес нашей страницы документа. Пусто — показывать нечего.

    Пусто в двух случаях: документ не опубликован или домен не настроен.
    Второе не поломка: без домена бот просто не показывает кнопку
    «Читать», и это честнее ссылки в никуда.
    """
    base = base_url()
    if not base:
        return ""

    document = await get(session, kind)
    if document is not None and document.is_published and document.body:
        return f"{base}{page_path(kind, document.version)}"
    return ""
