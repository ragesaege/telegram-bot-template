"""Страница оплаты на сайте (/pay). Сама страница — frontend/admin/src/pay.

Сюда ведёт кнопка «Оплатить» из карточки тарифа (services/pay_links.py).
Без входа и пароля: ссылка личная, при открытии она меняется на cookie,
чтобы человек вернулся со страницы оплаты под тем же именем.

Доступ открывает не эта страница, а уведомление платёжной системы или
проверка состояния: вернуться с оплаты можно и не заплатив.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, StrictBool

from app.admin_auth import ratelimit
from app.api.deps import DbSession, require_panel_header
from app.config import settings
from app.enums import ConsentKind, PaymentStatus
from app.models import BotUser, Payment, Tariff
from app.services import (
    consents,
    entitlements,
    pay_links,
    payment_setup,
    payments,
    tariffs,
    tokens,
    users,
)
from app.services import settings_service as cfg

router = APIRouter(
    prefix="/api/pay", tags=["Оплата"], dependencies=[Depends(require_panel_header)]
)

COOKIE = "pay_link"
# Хватает, чтобы уйти в приложение банка и вернуться
COOKIE_SECONDS = 24 * 3600


def _refuse(status: int, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"message": message, **extra})


def _old_link() -> HTTPException:
    return _refuse(
        401, "Ссылка устарела. Откройте тариф в боте ещё раз и нажмите «Оплатить».",
        bot_link=settings.bot_link(),
    )


async def _buyer(session: DbSession, pay_link: Annotated[str, Cookie()] = "") -> BotUser:
    link = pay_links.read(pay_link)
    user = await session.get(BotUser, link.user_id) if link else None
    if user is None:
        raise _old_link()
    return user


Buyer = Annotated[BotUser, Depends(_buyer)]


def _hide(email: str | None) -> str:
    """Ссылку могли переслать: почту целиком не показываем."""
    name, at, domain = (email or "").partition("@")
    return f"{name[:2]}•••@{domain}" if at else ""


def _plan(tariff: Tariff) -> dict:
    return {
        "id": tariff.id, "title": tariff.title, "subtitle": tokens.subtitle(tariff),
        "price": payments.price_label(tariff.price),
    }


async def _page(session, user: BotUser, tariff_id: int) -> dict:
    items = [item for item in await tariffs.active(session)]
    have = await entitlements.active_features(session, user.id)
    problem = ""
    if await payment_setup.sale_problem(session):
        problem = f"Приём оплаты сейчас настраивается. Напишите нам: {await cfg.support_contact(session)}"
    chosen = next((item for item in items if item.id == tariff_id), None)
    return {
        "project_name": await cfg.project_name(session),
        "bot_link": settings.bot_link(),
        "account": user.display_name,
        "tariff_id": chosen.id if chosen else None,
        "owned": bool(chosen and entitlements.owns(chosen, have)),
        # Купленное второй раз не предлагаем
        "tariffs": [_plan(item) for item in items if not entitlements.owns(item, have)],
        "asks_email": payments.asks_email(),
        "email": _hide(user.email),
        "offer": await consents.document_url(session, ConsentKind.offer),
        "privacy": await consents.document_url(session, ConsentKind.privacy),
        "problem": problem,
    }


class OpenIn(BaseModel):
    code: str


@router.post("/open")
async def open_page(body: OpenIn, session: DbSession, response: Response) -> dict:
    """Обменять ссылку из бота на cookie и отдать всё, что нужно странице."""
    link = pay_links.read(body.code)
    user = await session.get(BotUser, link.user_id) if link else None
    if user is None:
        raise _old_link()
    response.set_cookie(
        COOKIE, body.code, max_age=COOKIE_SECONDS, path="/api/pay",
        httponly=True, secure=settings.cookies_secure, samesite="lax",
    )
    return await _page(session, user, link.tariff_id)


@router.get("")
async def reload_page(
    session: DbSession, user: Buyer, pay_link: Annotated[str, Cookie()] = ""
) -> dict:
    """То же после обновления страницы и возврата к тарифу."""
    return await _page(session, user, pay_links.read(pay_link).tariff_id)


class CheckoutIn(BaseModel):
    tariff_id: int
    email: str = ""
    offer_accepted: StrictBool = False
    privacy_accepted: StrictBool = False
    # Какие редакции человек видел на странице
    offer: str = ""
    privacy: str = ""


@router.post("/checkout")
async def checkout(body: CheckoutIn, session: DbSession, user: Buyer) -> dict:
    if not ratelimit.allow(f"pay:{user.id}", limit=10, window_seconds=60):
        raise _refuse(429, "Слишком много попыток. Подождите минуту.")
    tariff = await session.get(Tariff, body.tariff_id)
    if tariff is None or not tariff.is_active or tariff.price <= 0:
        raise _refuse(409, "Этот тариф больше не продаётся. Обновите страницу.")
    if entitlements.owns(tariff, await entitlements.active_features(session, user.id)):
        raise _refuse(409, "Этот тариф у вас уже оплачен, доступ открыт в боте.")

    shown = {ConsentKind.offer: body.offer, ConsentKind.privacy: body.privacy}
    accepted = {
        ConsentKind.offer: body.offer_accepted, ConsentKind.privacy: body.privacy_accepted
    }
    current = {kind: await consents.document_url(session, kind) for kind in shown}
    if shown != current:
        raise _refuse(409, "Документы изменились. Обновите страницу и прочитайте их заново.")
    if any(current[kind] and not accepted[kind] for kind in current):
        raise _refuse(400, "Подтвердите согласие с документами.")

    if payments.asks_email():
        if body.email.strip():
            if not await users.save_email(session, user, body.email):
                raise _refuse(400, "Проверьте почту: на неё придёт чек.")
        elif not user.email:
            raise _refuse(400, "Введите почту, на неё придёт чек.")

    payment = await payments.reusable(session, user, tariff)
    if payment is None:
        try:
            payment = await payments.create(session, user, tariff)
        except payments.PaymentError as problem:
            await session.rollback()
            raise _refuse(502, str(problem)) from None
        # Акцепт пишем на каждый новый счёт: при споре спрашивают, какую
        # редакцию человек видел перед этим платежом
        for kind, url in current.items():
            if url:
                await consents.record(session, user, kind, context=f"payment:{payment.id}")
    await session.commit()
    return {"payment_id": payment.id, "url": payment.confirmation_url}


@router.get("/orders/{payment_id}")
async def order_state(payment_id: int, session: DbSession, user: Buyer) -> dict:
    """Экран ожидания спрашивает раз в три секунды.

    Пока ответа нет, сами уточняем у ЮKassa, но не чаще раза в восемь
    секунд на платёж: брошенная вкладка не должна засыпать её запросами.
    """
    payment = await session.get(Payment, payment_id)
    if payment is None or payment.user_id != user.id:
        raise _refuse(404, "Заказ не найден.", bot_link=settings.bot_link())
    waiting = payment.granted_at is None and payment.status is PaymentStatus.pending
    if waiting and ratelimit.allow(f"pay-state:{payment.id}", limit=1, window_seconds=8):
        await payments.recheck_pending(session, payment_ids=[payment.id])
        await session.commit()
        await session.refresh(payment)
    return {
        "status": payment.status.value,
        "granted": payment.granted_at is not None,
        "title": payment.tariff_title or "",
        "bot_link": settings.bot_link(),
    }
