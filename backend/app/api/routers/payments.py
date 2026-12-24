"""Заказы: кто что купил, открылся ли доступ и вручён ли чек.

Раздел существует ради одного разговора: «я оплатил, а доступа нет».
На этот вопрос кабинет ЮKassa ответить не может — он знает только,
что деньги пришли, но не знает, открылся ли доступ.

Бухгалтерией этот раздел намеренно не притворяется: комиссии и сверка
живут в кабинете платёжной системы. О возврате ЮKassa сообщает сама
(событие refund.succeeded): полный закрывает доступ, частичный только
виден владельцу. Продамус о возвратах боту не сообщает: вернув деньги
в его кабинете, владелец отмечает это здесь.

Чек вручную нужен одному случаю: самозанятый принимает оплату через
ЮKassa. С 29.12.2025 она за самозанятых чеки не пробивает, а вручить их
обязательно (ст. 14 закона 422-ФЗ), поэтому ссылка из «Моего налога»
уходит в тот же чат, где человек платил. Отправляет его бот через очередь: ограничитель
частоты Telegram живёт в его процессе.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import DbSession, CurrentUser
from app.api.routers.serializers import payment_row
from app.config import settings as env
from app.enums import EventKind, JobType, PaymentStatus
from app.models import Payment
from app.services import events, jobs, payment_setup
from app.services import payments as payment_service

log = logging.getLogger(__name__)
router = APIRouter(prefix="/payments", tags=["Заказы"])

PAGE_SIZE = 50

@router.get("")
async def payment_list(
    session: DbSession,
    user: CurrentUser,
    status: str = Query(""),
    page: int = Query(1, ge=1),
):
    query = select(Payment).order_by(Payment.created_at.desc())
    count_query = select(func.count(Payment.id))

    waiting_receipt = (
        Payment.status == PaymentStatus.succeeded,
        Payment.receipt_sent_at.is_(None),
        Payment.receipt_by == "manual",
    )

    if status == "no_receipt":
        query = query.where(*waiting_receipt)
        count_query = count_query.where(*waiting_receipt)
    elif status:
        try:
            wanted = PaymentStatus(status)
        except ValueError:
            wanted = None
        if wanted is not None:
            query = query.where(Payment.status == wanted)
            count_query = count_query.where(Payment.status == wanted)

    total = int(await session.scalar(count_query) or 0)
    rows = await session.scalars(query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))

    # Счётчики у фильтров одним запросом, а не по одному на статус:
    # фильтр без числа заставляет щёлкать по всем подряд, чтобы понять,
    # где вообще что-то есть.
    counts_rows = (
        await session.execute(
            select(Payment.status, func.count(Payment.id)).group_by(Payment.status)
        )
    ).all()
    counts = {item.value: 0 for item in PaymentStatus}
    for item, count in counts_rows:
        counts[item.value] = int(count or 0)

    return {
        "payments": [payment_row(item) for item in rows.all()],
        "status": status,
        "statuses": [
            {"value": item.value, "label": item.label, "count": counts[item.value]}
            for item in PaymentStatus
        ],
        "counts_all": sum(counts.values()),
        # Сколько оплат ждёт чека — долг продавца, а не справка
        "no_receipt": int(
            await session.scalar(select(func.count(Payment.id)).where(*waiting_receipt)) or 0
        ),
        "page": page,
        "pages": max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE),
        "total": total,
        # Почему сейчас нельзя купить. Пусто — всё в порядке
        "problem": await payment_setup.sale_problem(session),
    }


@router.post("/{payment_id}/recheck")
async def payment_recheck(payment_id: int, session: DbSession, user: CurrentUser):
    """Спросить у ЮKassa настоящее состояние платежа.

    Нужна, когда уведомление не дошло: сервер лежал, сеть моргнула,
    адрес уведомлений был указан неверно. Кнопка делает то же самое,
    что делает догоняющая проверка, но прямо сейчас и по одному платежу.
    """
    from app.services import yookassa_api

    payment = await session.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Платёж не найден.")

    if payment.provider != "yookassa" or not payment.provider_payment_id:
        raise HTTPException(
            status_code=400,
            detail="У этого платежа нет номера в ЮKassa — проверять нечего.",
        )
    if not (env.yookassa_shop_id and env.yookassa_secret_key):
        raise HTTPException(
            status_code=400,
            detail="ЮKassa сейчас не подключена, спросить не у кого. Посмотрите заказ в её кабинете.",
        )

    try:
        actual = await yookassa_api.get_payment(payment.provider_payment_id)
        result = await payment_service.apply_state(session, actual)
        await session.commit()
    except yookassa_api.YooKassaError as exc:
        await session.rollback()
        log.warning("Проверка платежа %s не удалась: %s", payment_id, exc)
        reasons = {
            401: "ЮKassa не приняла ключи. Владелец может подключить её заново.",
            404: "ЮKassa не нашла этот платёж. Возможно, он создан в другом магазине.",
        }
        detail = reasons.get(exc.status, "ЮKassa не ответила. Попробуйте позже.")
        raise HTTPException(status_code=502, detail=detail) from exc

    log.info("%s проверил платёж %s: %s", user.username, payment_id, result)
    await session.refresh(payment)
    return {"message": f"Заказ №{payment.id} проверен: {payment.status.label.lower()}."}


@router.post("/{payment_id}/confirm")
async def payment_confirm(payment_id: int, session: DbSession, user: CurrentUser):
    """Открыть доступ по заказу, где пришла не та сумма.

    Такой заказ бот придерживает сам (payments._hold): решить, скидка это
    или ошибка, может только владелец.
    """
    payment = await session.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Платёж не найден.")
    if payment.status is not PaymentStatus.waiting_for_capture or not payment.cancellation_reason:
        raise HTTPException(status_code=400, detail="Этот заказ не ждёт вашего решения.")

    reason = payment.cancellation_reason
    result = await payment_service.confirm_held(session, payment)
    await events.log_event(
        session,
        EventKind.admin_action,
        payment.user_id,
        {"action": "confirm_payment", "payment_id": payment.id, "reason": reason, "by": user.username},
    )
    await session.commit()
    log.info("%s подтвердил платёж %s: %s", user.username, payment_id, result)
    return {"message": "Доступ открыт, покупателю уходит сообщение."}


@router.post("/{payment_id}/refunded")
async def payment_refunded(payment_id: int, session: DbSession, user: CurrentUser):
    """Отметить возврат, сделанный в кабинете Продамуса. Деньги не двигает."""
    payment = await session.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Платёж не найден.")
    if payment.provider != "prodamus" or payment.status is not PaymentStatus.succeeded:
        raise HTTPException(
            status_code=400, detail="Отметить возврат можно только у оплаченного заказа Prodamus."
        )
    await events.log_event(
        session,
        EventKind.admin_action,
        payment.user_id,
        {"action": "refund", "payment_id": payment.id, "by": user.username},
    )
    result = await payment_service.mark_refunded(session, payment)
    await session.commit()
    log.info("%s отметил возврат: %s", user.username, result)
    return {"message": "Возврат отмечен, доступ по этому заказу закрыт."}


class ReceiptRequest(BaseModel):
    url: str


@router.post("/{payment_id}/receipt", status_code=202)
async def payment_receipt(
    payment_id: int, body: ReceiptRequest, session: DbSession, user: CurrentUser
):
    """Отправить покупателю ссылку на чек из «Моего налога».

    Отметка «чек отправлен» ставится ботом после того, как сообщение
    действительно ушло, а не здесь: заблокировавший бота человек чек не
    получит, и платёж должен остаться в списке ждущих.
    """
    payment = await session.get(Payment, payment_id)
    if payment is None:
        raise HTTPException(status_code=404, detail="Платёж не найден.")
    if payment.status != PaymentStatus.succeeded:
        raise HTTPException(status_code=400, detail="Чек отправляется только по оплаченной покупке.")
    # Вручную чек отправляет только самозанятый с ЮKassa. Второй чек по той
    # же продаже хуже, чем ни одного: налоговая посчитает доход дважды.
    if payment.receipt_by != "manual":
        raise HTTPException(status_code=400, detail="Чек по этому заказу уходит без вас.")

    url = (body.url or "").strip()
    if not url.startswith("https://"):
        raise HTTPException(
            status_code=400,
            detail="Ссылка на чек должна начинаться с https:// — скопируйте её в «Моём налоге» целиком.",
        )

    await events.log_event(
        session,
        EventKind.admin_action,
        payment.user_id,
        {"action": "receipt", "payment_id": payment.id, "by": user.username},
    )
    await session.commit()
    await jobs.enqueue(
        session,
        JobType.send_receipt,
        {"payment_id": payment.id, "url": url},
        created_by=user.username,
    )
    log.info("%s отправил чек по платежу %s", user.username, payment.id)
    return {"message": "Чек уходит покупателю, через несколько секунд он будет в чате."}
