"""Согласия с офертой и политикой обработки персональных данных.

Два согласия берутся в разных местах и по разным правилам, и правила эти
здесь, в одном файле, а не размазаны по обработчикам бота и по API.

ПОЛИТИКА — при первом /start.

Анкет в этом боте нет, но человек всё равно даёт согласие: предупреждение
о политике стоит в описании бота, до кнопки «Начать», и запуск бота —
это согласие с ним.

Повторно согласие спрашивается, если сменился документ. Сравнивается
адрес: вышла новая редакция — адрес изменился, старое согласие относится
к другому тексту, и оно больше не годится.

ОФЕРТА — перед каждой оплатой.

Не «один раз при первой покупке». У каждого платежа должен быть свой
акцепт с собственной датой и собственной редакцией документа: именно это
спрашивают при споре с покупателем и при проверке со стороны ЮKassa.
Лишний тап на покупку дешевле, чем невозможность доказать акцепт.

ПУСТЫЕ ССЫЛКИ.

Пока документы не опубликованы, согласие берётся без ссылки. Запись
сохраняется с пустым `document_url`, и по ней всегда видно, что читать
человеку было нечего. Панель про это предупреждает на сводке.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import ConsentKind, EventKind
from app.models import BotUser, Consent
from app.services import events

log = logging.getLogger(__name__)


async def document_url(session: AsyncSession, kind: ConsentKind) -> str:
    """Действующий адрес документа. Пустая строка — не опубликован."""
    from app.services import documents as document_service

    return await document_service.public_url(session, kind)


async def record(
    session: AsyncSession,
    user: BotUser,
    kind: ConsentKind,
    *,
    context: str | None = None,
) -> Consent:
    """Записать согласие. Коммит остаётся на вызывающем.

    Адрес документа копируется в запись, а не берётся ссылкой на настройку:
    владелец выложит новую редакцию, старый адрес исчезнет, и без снимка
    запись превратится в «согласен неизвестно с чем».
    """
    consent = Consent(
        user_id=user.id,
        kind=kind,
        document_url=(await document_url(session, kind)) or None,
        context=context,
    )
    session.add(consent)

    await events.log_event(
        session,
        EventKind.consent_given,
        user_id=user.id,
        payload={
            "kind": kind.value,
            "document_url": consent.document_url,
            "context": context,
        },
    )
    return consent
