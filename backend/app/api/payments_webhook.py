"""Приём уведомлений об оплате от ЮKassa и Продамуса.

Оба адреса работают всегда, какая бы система ни была выбрана сейчас: по
счетам прежней уведомления приходят и после смены.

Маршрут открытый: ЮKassa не умеет входить в панель по паролю. Защита —
секрет в самом адресе (см. `settings.webhook_path`) плюс, и это главное,
перепроверка состояния платежа через API ЮKassa. Тело уведомления здесь ни
на что не влияет, кроме идентификатора платежа: подписи у него нет, и
доверять ему нельзя.

Правило этого файла: отвечать 200 почти всегда. Любой другой код заставит
ЮKassa повторять уведомление сутки, а наши внутренние сбои — не её дело.
Пропущенный платёж догонит проверка `payments.recheck_pending`.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app.api.deps import DbSession
from app.config import settings
from app.enums import PaymentStatus
from app.models import Payment
from app.services import alerts, payment_setup, payments

log = logging.getLogger(__name__)

router = APIRouter(tags=["payments"])


def _client_ip(request: Request) -> str | None:
    """Настоящий адрес отправителя.

    Приложение стоит за Traefik, поэтому в `request.client` попадает адрес
    прокси. Uvicorn запущен с `--proxy-headers`, и он уже разобрал
    X-Forwarded-For — но заголовок читаем и сами, на случай другой схемы
    развёртывания.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _unsigned_payment(session, data: dict) -> None:
    """Подпись не сошлась, а заказ наш и ждёт оплаты.

    Доступ не открываем, но и не молчим: чаще всего это ошибка в секретном
    ключе, и тогда человек уже заплатил, а доступа не получит.
    """
    from app.services import prodamus_api

    number = prodamus_api.order_number(data)
    payment = await session.get(Payment, number) if number is not None else None
    if (
        payment is None
        or not prodamus_api.is_ours(data, payment)
        or payment.provider != "prodamus"
        or payment.status is not PaymentStatus.pending
    ):
        return
    await payment_setup.notice_rejected(session, "prodamus")
    await session.commit()
    await alerts.notify(
        f"Пришло уведомление об оплате заказа №{payment.id}, но подпись не сошлась. "
        "Доступ не открыт.\n\nПроверьте заказ в кабинете Prodamus. Если он оплачен, "
        "скопируйте оттуда секретный ключ заново: в панели «Подключения», «Приём платежей». "
        "Доступ покупателю можно открыть в его карточке.",
        key="prodamus-signature",
        owners=True,
    )


@router.post("/payments/prodamus", include_in_schema=False)
async def prodamus_notification(request: Request, session: DbSession) -> PlainTextResponse:
    """Уведомление Продамуса. Спросить его о платеже нельзя, поэтому:
    подпись обязательна, а при сбое у нас отвечаем ошибкой, чтобы он повторил."""
    from app.services import prodamus_api

    secret = settings.prodamus_secret_key.strip()
    if not secret:
        return PlainTextResponse("error: not configured", status_code=404)

    # Документация называет то обычную форму, то multipart: принимаем обе
    kind = request.headers.get("content-type", "")
    try:
        if "multipart/form-data" in kind:
            form = await request.form()
            fields = [(name, value) for name, value in form.multi_items() if isinstance(value, str)]
            data = prodamus_api.parse_form(urlencode(fields))
        else:
            raw = (await request.body()).decode("utf-8", errors="replace")
            data = json.loads(raw) if "json" in kind else prodamus_api.parse_form(raw)
    except (ValueError, TypeError, AttributeError, HTTPException):
        return PlainTextResponse("error: bad body", status_code=400)

    if not isinstance(data, dict) or not prodamus_api.verify(
        data, request.headers.get("sign", ""), secret
    ):
        log.warning("Уведомление Продамуса с неверной подписью от %s", _client_ip(request))
        if isinstance(data, dict):
            await _unsigned_payment(session, data)
        return PlainTextResponse("error: bad signature", status_code=400)

    try:
        result = await payments.handle_prodamus(session, data)
        await payment_setup.notice_received(session, "prodamus")
        await session.commit()
        log.info("Уведомление Продамуса: %s", result)
    except Exception as exc:  # noqa: BLE001
        await session.rollback()
        log.exception("Не удалось обработать уведомление Продамуса")
        await alerts.failure(
            "приём уведомления об оплате",
            exc,
            detail=f"Продамус, заказ {data.get('order_num') or 'не определён'}",
        )
        return PlainTextResponse("error: internal", status_code=500)

    return PlainTextResponse("success")


@router.post(settings.webhook_path, include_in_schema=False)
async def yookassa_notification(
    request: Request, session: DbSession
) -> PlainTextResponse:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        log.warning("Уведомление ЮKassa пришло не в JSON")
        return PlainTextResponse("ok")

    if not isinstance(body, dict):
        log.warning("Уведомление ЮKassa не является объектом: %r", type(body))
        return PlainTextResponse("ok")

    from app.services.yookassa_api import YooKassaError

    try:
        result = await payments.handle_notification(
            session, body, client_ip=_client_ip(request)
        )
        await session.commit()
        log.info("Уведомление ЮKassa: %s", result)
    except YooKassaError:
        # Возврат, который не удалось проверить: единственный случай, когда
        # повтор нужен нам самим (см. payments.handle_notification).
        await session.rollback()
        return PlainTextResponse("retry", status_code=500)
    except Exception as exc:  # noqa: BLE001
        # Сюда попадаем только при поломке у нас. Кричим в лог, но 200 всё
        # равно отдаём: сутки повторов ситуацию не исправят, а вот забить
        # журнал ЮKassa успеют.
        await session.rollback()
        log.exception("Не удалось обработать уведомление ЮKassa")

        # Деньги уже списаны, а доступ мог не выдаться. Это та самая
        # поломка, о которой нельзя узнавать от покупателя.
        await alerts.failure(
            "приём уведомления об оплате",
            exc,
            detail=(
                "Деньги у ЮKassa приняты, а выдача доступа могла не "
                f"запуститься. Платёж: "
                f"{(body.get('object') or {}).get('id') or 'не определён'}"
            ),
        )

    return PlainTextResponse("ok")
