"""Оплата: создание платежа, приём уведомлений, выдача доступов.

Продаём разовую покупку доступа: каналы и файлы в любом наборе. Ни
подписок, ни сохранённых карт, ни автосписаний — значит, нет и всей той
сложности, которую они тянут.

--------------------------------------------------------------------------
ПОЧЕМУ ТЕЛУ УВЕДОМЛЕНИЯ ЗДЕСЬ НЕ ВЕРЯТ

ЮKassa не подписывает HTTP-уведомления. Ни HMAC, ни цифровой подписи —
проверить по самому телу, что уведомление действительно от неё, нельзя.
Документация предлагает два способа убедиться: посмотреть на IP-адрес
отправителя и запросить состояние платежа через API.

Первый ненадёжен: списки адресов меняются, а за обратным прокси исходный
IP ещё надо не потерять. Поэтому он используется только для записи в лог.

Работает второй: пришло уведомление — идём в API и спрашиваем, что там с
этим платежом на самом деле. Доступ выдаём только по ответу API. При таком
порядке поддельное уведомление бесполезно: чтобы получить доступ даром,
подделывать пришлось бы ответ самой ЮKassa.

--------------------------------------------------------------------------
ЧЕТЫРЕ УРОВНЯ ЗАЩИТЫ ОТ ДВОЙНОЙ ВЫДАЧИ

Уведомление приходит повторно, пока ЮKassa не получит ответ 200, и может
прийти дважды даже после успешного ответа. Это норма, а не сбой.

  1. `Idempotence-Key` при создании — повтор не заводит второй платёж
     на стороне ЮKassa;
  2. уникальный `provider_payment_id` — одно уведомление не заведёт
     двух записей у нас;
  3. `granted_at` — выдача помечается условным UPDATE «поставь время,
     если его ещё нет». Кто выиграл, тот и выдаёт; второй обработчик
     уходит ни с чем. Проверка «если пусто, то выдать» на двух
     одновременных уведомлениях не спасает;
  4. уникальный индекс активных прав — даже если первые три уровня
     обойдут, второго права на один и тот же продукт не появится.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import timedelta
from decimal import Decimal
from ipaddress import ip_address, ip_network
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as env
from app import access_codes
from app.enums import EventKind, JobStatus, JobType, PaymentStatus
from app.models import BotUser, Entitlement, Job, Payment, Tariff
from app.services import alerts, channels, entitlements, events, tokens
from app.services import settings_service as cfg

log = logging.getLogger(__name__)


# Адреса, с которых ЮKassa шлёт уведомления. Только для лога: см. шапку.
TRUSTED_NETWORKS = tuple(
    ip_network(item)
    for item in (
        "185.71.76.0/27",
        "185.71.77.0/27",
        "77.75.153.0/25",
        "77.75.156.11/32",
        "77.75.156.35/32",
        "77.75.154.128/25",
        "2a02:5180::/32",
    )
)


class PaymentError(Exception):
    """Ошибка, текст которой можно показать человеку в боте."""


def is_trusted_ip(raw: str | None) -> bool:
    if not raw:
        return False
    try:
        address = ip_address(raw.strip())
    except ValueError:
        return False
    return any(address in network for network in TRUSTED_NETWORKS)


def _status_from(raw: str | None) -> PaymentStatus:
    try:
        return PaymentStatus(str(raw or "").strip())
    except ValueError:
        log.warning("Неизвестный статус платежа от ЮKassa: %r", raw)
        return PaymentStatus.pending


# ---------------------------------------------------------------------------
#  Чек по 54-ФЗ
# ---------------------------------------------------------------------------


async def _build_receipt(
    session: AsyncSession, user: BotUser, tariff: Tariff
) -> dict[str, Any] | None:
    """Данные фискального чека — или None, если чеки выключены.

    Кто формирует чеки, владелец выбирает при подключении ЮKassa. Выбор
    обязан совпадать с кабинетом: магазину без чеков лишний блок в запросе —
    ошибка, и оплата не создастся вообще.

    Без адреса почты чек отправить некуда: телефон Telegram боту не
    отдаёт. Почту спрашивает страница оплаты (asks_email), а здесь последняя
    проверка: лучше отказать, чем взять деньги и не выдать чек.
    """
    if env.yookassa_receipts != "provider":
        return None

    if not user.email:
        raise PaymentError("Чтобы прислать чек, нужна ваша почта. Укажите её на странице оплаты.")

    from app.services import yookassa_api

    return {
        "customer": {"email": user.email},
        "items": [
            {
                "description": tariff.title[:128],
                "quantity": "1.00",
                "amount": {
                    "value": yookassa_api.money(tariff.price),
                    "currency": "RUB",
                },
                "vat_code": env.yookassa_vat_code or 1,
                # Доступ к обучающим материалам: услуга, оплаченная целиком
                # и оказанная в момент оплаты.
                "payment_subject": "service",
                "payment_mode": "full_payment",
            }
        ],
    }


def asks_email() -> bool:
    """Нужна ли почта на странице оплаты: на неё ЮKassa пришлёт чек."""
    return env.uses_yookassa and env.yookassa_receipts == "provider"


def price_label(value: Any) -> str:
    amount = Decimal(str(value))
    text = f"{amount:,.0f}" if amount == amount.to_integral() else f"{amount:,.2f}"
    return text.replace(",", "\u202f").replace(".", ",") + " ₽"


def _return_url(payment: Payment) -> str:
    """Куда вернуть человека: страница ждёт подтверждения и ведёт в бот."""
    if env.admin_public_url:
        return f"{env.admin_public_url}/pay/{payment.id}"
    return env.bot_link() or "https://t.me"


# ---------------------------------------------------------------------------
#  Создание платежа
# ---------------------------------------------------------------------------

# Сколько живёт неоплаченный счёт, который можно показать повторно.
# ЮKassa держит ссылку оплаты около часа, поэтому берём с запасом меньше:
# просроченная ссылка открывает страницу с ошибкой, и это хуже, чем
# лишний платёж в списке. Человек должен успеть ввести карту.
REUSE_MINUTES = 5


def _receipt_by() -> str:
    # Чеки по своим оплатам Продамус формирует сам
    return "provider" if env.uses_prodamus else env.yookassa_receipts


async def reusable(
    session: AsyncSession, user: BotUser, tariff: Tariff
) -> Payment | None:
    """Свежий неоплаченный счёт за тот же тариф — или None.

    Человек уходит на страницу оплаты, жмёт «назад» и «Оплатить» ещё раз.
    Без переиспользования за ним оставался бы хвост неоплаченных счетов.
    Для нас это мусор в отчётах, для него — несколько писем «вы не
    завершили оплату».

    Счёт со сменившейся почтой не переиспользуется: в нём уехал чек на
    прежний адрес, и оплата по нему отправила бы чек не туда.
    """
    since = cfg.now_local() - timedelta(minutes=REUSE_MINUTES)

    payment = await session.scalar(
        select(Payment)
        .where(
            Payment.user_id == user.id,
            Payment.tariff_id == tariff.id,
            Payment.provider == env.payment_provider,
            Payment.receipt_by == _receipt_by(),
            Payment.status == PaymentStatus.pending,
            Payment.granted_at.is_(None),
            Payment.confirmation_url.is_not(None),
            Payment.amount == Decimal(str(tariff.price or 0)),
            Payment.tokens == tariff.tokens,
            Payment.created_at >= since,
        )
        .order_by(Payment.created_at.desc())
        .limit(1)
    )

    if payment is None:
        return None
    if (payment.customer_email or None) != (user.email or None):
        return None
    return payment


async def create(session: AsyncSession, user: BotUser, tariff: Tariff) -> Payment:
    """Создать платёж и вернуть запись со ссылкой на оплату.

    Не получилось — вызывающий откатывает запись. Терять тут нечего: ссылка
    на оплату приходит только в ответе, без неё человек заплатить не мог.
    """
    # Импорт внутри функции: клиент ЮKassa тянет aiohttp, а этот модуль
    # импортируется приложением при старте, когда сеть ещё не нужна.
    from app.services import payment_setup, yookassa_api

    if await payment_setup.sale_problem(session):
        contact = await cfg.support_contact(session)
        raise PaymentError(
            f"Приём оплаты сейчас настраивается. Напишите нам: {contact}"
        )

    price = Decimal(str(tariff.price or 0))
    if price <= 0 or not tariff.is_active:
        # Выключенный тариф и нулевая цена — одно и то же состояние:
        # «ещё не запустили». Сид заводит тарифы именно такими, чтобы
        # нельзя было случайно продать доступ за ноль рублей.
        raise PaymentError("Этот тариф сейчас недоступен.")

    # Чек собираем ДО записи платежа: если почты не хватает, человек
    # получит понятное объяснение, а лишней заготовки в базе не будет.
    receipt = None if env.uses_prodamus else await _build_receipt(session, user, tariff)

    payment = Payment(
        user_id=user.id,
        provider=env.payment_provider,
        receipt_by=_receipt_by(),
        idempotence_key=str(uuid.uuid4()),
        amount=price,
        currency="RUB",
        status=PaymentStatus.pending,
        tariff_id=tariff.id,
        tariff_code=tariff.code,
        tariff_title=tariff.title,
        tokens=tariff.tokens,
        customer_email=user.email,
    )
    session.add(payment)
    await session.flush()

    if env.uses_prodamus:
        return await _create_prodamus(session, payment, user, tariff, price)

    try:
        answer = await yookassa_api.create_payment(
            idempotence_key=payment.idempotence_key,
            amount=price,
            description=tariff.title,
            return_url=_return_url(payment),
            # По этим полям покупатель опознаётся в кабинете ЮKassa.
            # Почты мы не спрашиваем, и она для опознания не нужна:
            # платёж и так привязан к конкретному человеку в Telegram,
            # а поддержка ищет его по username или id.
            metadata={
                "payment_id": payment.id,
                "user_id": user.id,
                "username": user.username or "",
                "tariff_code": tariff.code,
            },
            receipt=receipt,
        )
    except yookassa_api.YooKassaError as exc:
        log.error("Не удалось создать платёж %s: %s", payment.id, exc)
        raise PaymentError(
            "Не получилось создать ссылку на оплату. Попробуйте ещё раз "
            "через минуту."
        ) from exc

    payment.provider_payment_id = answer.get("id")
    payment.status = _status_from(answer.get("status"))
    payment.confirmation_url = (answer.get("confirmation") or {}).get(
        "confirmation_url"
    )
    payment.raw = answer
    await session.flush()

    await events.log_event(
        session,
        EventKind.payment_created,
        user.id,
        {"payment_id": payment.id, "tariff": tariff.code, "amount": str(price)},
    )

    if not payment.confirmation_url:
        # Платёж в ЮKassa уже создан — значит, запись о нём обязана
        # остаться у нас. Если бросить ошибку и откатить транзакцию,
        # человек всё равно сможет оплатить (ссылку он получит из письма
        # или из истории ЮKassa), а мы про этот платёж знать не будем
        # и не сможем сопоставить уведомление.
        await session.commit()
        log.error(
            "ЮKassa не вернула ссылку оплаты для платежа %s: %s", payment.id, answer
        )
        contact = await cfg.support_contact(session)
        raise PaymentError(
            f"ЮKassa не вернула ссылку на оплату. Напишите нам: {contact}"
        )

    return payment


async def _create_prodamus(
    session: AsyncSession, payment: Payment, user: BotUser, tariff: Tariff, price: Decimal
) -> Payment:
    """Получить ссылку на форму Продамуса."""
    from app.services import prodamus_api

    try:
        payment.confirmation_url = await prodamus_api.create_link(
            payment_id=payment.id,
            title=tariff.title,
            amount=price,
            return_url=_return_url(payment),
            notification_url=env.prodamus_webhook_url,
        )
    except prodamus_api.ProdamusError as exc:
        log.error("Не удалось создать ссылку Продамуса для платежа %s: %s", payment.id, exc)
        raise PaymentError(
            "Не получилось создать ссылку на оплату. Попробуйте ещё раз через минуту."
        ) from exc

    await session.flush()
    await events.log_event(
        session,
        EventKind.payment_created,
        user.id,
        {"payment_id": payment.id, "tariff": tariff.code, "amount": str(price)},
    )
    return payment


# ---------------------------------------------------------------------------
#  Сверка суммы
# ---------------------------------------------------------------------------

_RUB = {"RUB", "RUR", "643"}


def _money(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value).strip())
    except ArithmeticError:
        return None
    return amount if amount.is_finite() else None


def _mismatch(payment: Payment, value: Any, currency: Any) -> str | None:
    """Почему пришедшие деньги не закрывают счёт. None — всё в порядке.

    Больше выставленного — не проблема: система могла добавить свою
    комиссию сверху. Меньше — доступ сам не открывается.
    """
    code = str(currency or payment.currency).strip().upper()
    if code != payment.currency and not {code, payment.currency} <= _RUB:
        return f"Валюта {code[:8]} вместо {payment.currency}"
    paid = _money(value)
    if paid is None:
        return f"Непонятная сумма: {str(value)[:40] or 'пусто'}"
    if paid < Decimal(str(payment.amount)):
        return f"Пришло {paid} вместо {payment.amount}"
    return None


async def _hold(session: AsyncSession, payment: Payment, reason: str) -> str:
    """Деньги есть, но не те: доступ ждёт решения владельца.

    Отказать молча нельзя: скидку мог дать промокод на стороне платёжной
    системы. Открыть молча тоже: тогда доступ продаётся за любую сумму.
    """
    first = payment.cancellation_reason != reason
    payment.status = PaymentStatus.waiting_for_capture
    payment.cancellation_reason = reason[:200]
    await session.flush()
    log.warning("Платёж %s придержан: %s", payment.id, reason)
    if first:
        # Сначала фиксируем, потом пишем: Telegram отвечает не всегда
        await session.commit()
        await alerts.notify(
            f"Заказ №{payment.id} ждёт вашего решения.\n\n{reason}. Доступ не открыт.\n\n"
            "Если всё верно, откройте в панели «Заказы» и нажмите «Открыть доступ».",
            key=f"payment-hold-{payment.id}",
            owners=True,
        )
    return f"платёж {payment.id}: придержан, {reason}"


async def confirm_held(session: AsyncSession, payment: Payment) -> str:
    """Владелец согласился с суммой: открыть доступ.

    В записи остаётся то, что пришло на самом деле, иначе выручка в сводке
    разойдётся с кабинетом платёжной системы.
    """
    raw = payment.raw or {}
    value = raw.get("sum") if payment.provider == "prodamus" else (raw.get("amount") or {}).get("value")
    paid = _money(value)
    same_currency = not str(payment.cancellation_reason or "").startswith("Валюта")
    if paid is not None and paid > 0 and same_currency:
        payment.amount = paid
    payment.status = PaymentStatus.succeeded
    payment.cancellation_reason = None
    await session.flush()
    return await _grant(session, payment)


# ---------------------------------------------------------------------------
#  Возврат денег
# ---------------------------------------------------------------------------


async def mark_refunded(session: AsyncSession, payment: Payment) -> str:
    """Владелец вернул деньги в кабинете Продамуса и отметил это в панели.

    Сам Продамус о возврате боту не сообщает, поэтому иначе доступ остался
    бы открытым, а сумма — в выручке.
    """
    return await _apply_refund(session, payment, Decimal(str(payment.amount)))


async def _apply_refund(session: AsyncSession, payment: Payment, total: Decimal) -> str:
    """Учесть возврат. Полный закрывает доступ, частичный только виден владельцу.

    `total` — сколько вернули всего. Кто первым поднял учтённую сумму, тот
    и обрабатывает: повторное уведомление уходит ни с чем.
    """
    await session.flush()
    won = await session.scalar(
        update(Payment)
        .where(Payment.id == payment.id, Payment.refunded_amount < total)
        .values(refunded_amount=total)
        .returning(Payment.id)
        .execution_options(synchronize_session=False)
    )
    if won is None:
        return f"платёж {payment.id}: возврат уже учтён"
    await session.refresh(payment, ["refunded_amount"])

    full = total >= Decimal(str(payment.amount))
    closed: list[str] = []
    taken = 0
    if full:
        payment.status = PaymentStatus.refunded
        await session.flush()
        closed = await _close_refunded(session, payment)
        taken = await tokens.take_back(session, payment)

    await events.log_event(
        session,
        EventKind.payment_refunded,
        payment.user_id,
        {"payment_id": payment.id, "refunded": str(total), "full": full, "features": closed,
         "tokens": -taken or None},
    )
    await session.commit()
    done = ["Доступ закрыт."] if closed else []
    if full and payment.tokens:
        spent = "" if taken == payment.tokens else ", остальные уже потрачены"
        done.append(f"С баланса списано {tokens.label(taken)} из {payment.tokens}{spent}.")
    await alerts.notify(
        f"Возврат по заказу №{payment.id}: {total} из {payment.amount} ₽.\n\n"
        + (
            " ".join(done)
            if done
            else "Закрывать нечего: доступ не выдавался или оплачен другим заказом."
            if full
            else "Возврат частичный, доступ остался открытым. Если нужно, закройте его в карточке человека."
        ),
        key=f"payment-refund-{payment.id}-{total}",
        owners=True,
    )
    return f"платёж {payment.id}: возврат {total}, закрыто {', '.join(closed) or 'ничего'}, токенов {taken}"


async def _close_refunded(session: AsyncSession, payment: Payment) -> list[str]:
    """Закрыть права этого платежа, кроме оплаченных ещё раз другим."""
    others = await session.scalars(
        select(Payment).where(
            Payment.user_id == payment.user_id,
            Payment.id != payment.id,
            Payment.status == PaymentStatus.succeeded,
            Payment.granted_at.is_not(None),
        )
    )
    covered: dict[str, int] = {}
    for other in others.all():
        for feature in await entitlements.features_of_tariff(
            session, other.tariff_id, other.tariff_code
        ):
            covered[feature] = other.id

    rights = await session.scalars(
        select(Entitlement).where(
            Entitlement.payment_id == payment.id, Entitlement.revoked_at.is_(None)
        )
    )
    closed: list[str] = []
    for right in rights.all():
        if right.feature in covered:
            # Право держится на втором заказе: его возврат закроет и право
            right.payment_id = covered[right.feature]
            continue
        await entitlements.revoke(
            session, payment.user_id, right.feature, reason=f"возврат денег, заказ №{payment.id}"
        )
        channels.queue_removal(session, payment.user_id, right.feature)
        closed.append(right.feature)
    await session.flush()
    return closed


async def handle_prodamus(session: AsyncSession, data: dict[str, Any]) -> str:
    """Применить уведомление Продамуса. Подпись уже проверена."""
    from app.services import prodamus_api

    provider_id = str(data.get("order_id") or "").strip()[:64]
    number = prodamus_api.order_number(data)
    payment = None
    if number is not None:
        payment = await session.scalar(
            select(Payment).where(Payment.id == number, Payment.provider == "prodamus")
        )
    if payment is not None and not prodamus_api.is_ours(data, payment):
        log.warning("Продамус: заказ №%s с этой же формы, но не из бота", number)
        if not data.get("_param_sign") and data.get("payment_status") == "success":
            # Метки нет вовсе: чужое это или наше, решит человек
            await alerts.notify(
                f"На форме Prodamus оплачен заказ №{number}, но товар в нём не тот, что "
                "продавал бот. Доступ не открыт.\n\nЕсли это покупатель из бота, откройте "
                "ему доступ в его карточке.",
                key=f"prodamus-alien-{number}",
                owners=True,
            )
        return "заказ не из этого бота"
    if payment is None:
        log.warning("Продамус: платёж не найден: %s", provider_id or data.get("order_num"))
        return "платёж неизвестен"

    await session.refresh(payment, ["granted_at", "status"])
    if payment.granted_at is not None:
        return f"платёж {payment.id}: уже выдан, повтор пропущен"

    if provider_id:
        payment.provider_payment_id = provider_id
    payment.raw = data
    status = str(data.get("payment_status") or "")

    if status == "success":
        problem = _mismatch(payment, data.get("sum") or "", data.get("currency"))
        if problem:
            return await _hold(session, payment, problem)
        payment.status = PaymentStatus.succeeded
        payment.cancellation_reason = None
        return await _grant(session, payment)

    if status in ("order_canceled", "order_denied"):
        if payment.status is not PaymentStatus.canceled:
            payment.status = PaymentStatus.canceled
            payment.canceled_at = func.now()
            payment.cancellation_reason = str(data.get("payment_status_description") or status)[:200]
            await events.log_event(
                session,
                EventKind.payment_canceled,
                payment.user_id,
                {"payment_id": payment.id, "tariff": payment.tariff_code},
            )
        await session.flush()
        return f"платёж {payment.id}: {status}"

    log.warning("Продамус: неизвестный статус %r у платежа %s", status, payment.id)
    return f"платёж {payment.id}: статус {status!r} пропущен"


# ---------------------------------------------------------------------------
#  Приём уведомления
# ---------------------------------------------------------------------------


async def handle_notification(
    session: AsyncSession, body: dict[str, Any], *, client_ip: str | None = None
) -> str:
    """Разобрать уведомление ЮKassa. Возвращает короткое описание для лога.

    Никогда не бросает наружу: на любое уведомление вебхук обязан ответить
    кодом 200, иначе ЮKassa будет ломиться сутки. Ошибки пишутся в лог, а
    платёж всё равно догонит следующая проверка.
    """
    from app.services import yookassa_api

    if not is_trusted_ip(client_ip):
        # Не отказ: списки адресов меняются, а настоящая защита ниже —
        # состояние платежа мы всё равно спрашиваем у API.
        log.warning("Уведомление ЮKassa с постороннего адреса %s", client_ip)

    event = str(body.get("event") or "")
    obj = body.get("object") or {}
    refund = event.startswith("refund.")
    # В уведомлении о возврате объект — сам возврат, платёж лежит внутри
    provider_id = str(obj.get("payment_id" if refund else "id") or "").strip()

    if not provider_id:
        return f"уведомление без идентификатора платежа ({event})"

    # Единственный источник правды. Телу уведомления не верим.
    try:
        actual = await yookassa_api.get_payment(provider_id)
    except yookassa_api.YooKassaError as exc:
        log.error("Не удалось проверить платёж %s в ЮKassa: %s", provider_id, exc)
        if refund:
            # Оплаченные счета догоняющая проверка не смотрит: ответь мы 200,
            # о возврате никто больше не напомнит. Пусть ЮKassa повторит.
            raise
        # 200 всё равно отдадим: ЮKassa повторит уведомление сама,
        # и к тому моменту связь, скорее всего, восстановится.
        return f"платёж {provider_id} не проверен: {exc}"

    from app.services import payment_setup

    result = await apply_state(session, actual)
    # Платёж настоящий, значит адрес уведомлений в кабинете вписан верно
    await payment_setup.notice_received(session, "yookassa")
    return result


async def apply_state(session: AsyncSession, actual: dict[str, Any]) -> str:
    """Привести нашу запись в соответствие с тем, что говорит ЮKassa."""
    provider_id = str(actual.get("id") or "").strip()
    status = _status_from(actual.get("status"))

    payment = await session.scalar(
        select(Payment).where(
            Payment.provider_payment_id == provider_id, Payment.provider == "yookassa"
        )
    )
    if payment is None:
        # Наша запись есть, а номера ЮKassa в ней ещё нет: ищем по metadata.
        # Запись с другим номером не подходит: к одному магазину могут быть
        # подключены два бота, и заказ №5 есть у обоих.
        metadata = actual.get("metadata") or {}
        number, person = (str(metadata.get(name) or "") for name in ("payment_id", "user_id"))
        if re.fullmatch(r"[0-9]{1,9}", number):
            found = await session.scalar(
                select(Payment).where(
                    Payment.id == int(number),
                    Payment.provider == "yookassa",
                    Payment.provider_payment_id.is_(None),
                )
            )
            if found is not None and str(found.user_id) == person:
                payment = found
                payment.provider_payment_id = provider_id

    if payment is None:
        log.warning("Платёж %s не найден в базе, выдавать нечего", provider_id)
        return f"платёж {provider_id} неизвестен"

    await session.refresh(payment, ["granted_at", "status", "refunded_amount"])
    payment.raw = actual
    refunded = _money((actual.get("refunded_amount") or {}).get("value") or 0) or Decimal(0)
    amount = actual.get("amount") or {}

    if payment.granted_at is not None:
        # Выданный платёж назад не откатывается, у него бывает только возврат
        if refunded > 0:
            return await _apply_refund(session, payment, refunded)
        await session.flush()
        return f"платёж {payment.id}: уже выдан, повтор пропущен"

    was = payment.status
    if status is PaymentStatus.succeeded:
        if refunded >= Decimal(str(payment.amount)):
            # Вернули раньше, чем мы узнали об оплате: открывать нечего
            return await _apply_refund(session, payment, refunded)
        problem = _mismatch(payment, amount.get("value"), amount.get("currency")) if amount else None
        if problem:
            return await _hold(session, payment, problem)
        payment.cancellation_reason = None
    payment.status = status

    if status is not PaymentStatus.succeeded:
        if status is PaymentStatus.canceled and was is not PaymentStatus.canceled:
            payment.canceled_at = func.now()
            payment.cancellation_reason = str(
                (actual.get("cancellation_details") or {}).get("reason") or ""
            )[:200]
            # Пишем в журнал, но человеку не сообщаем: отменённый платёж —
            # это чаще всего «передумал» или «истекло время», и сообщение
            # «у вас не получилось заплатить» выглядит как упрёк. Тем, кто
            # начал и не закончил, напишет цепочка напоминаний.
            await events.log_event(
                session,
                EventKind.payment_canceled,
                payment.user_id,
                {"payment_id": payment.id, "tariff": payment.tariff_code},
            )
        await session.flush()
        return f"платёж {payment.id}: статус {status.value}"

    note = await _grant(session, payment)
    if refunded > 0:
        note += "; " + await _apply_refund(session, payment, refunded)
    return note


async def _grant(session: AsyncSession, payment: Payment) -> str:
    """Выдать то, за что заплачено. Ровно один раз.

    Право на выдачу разыгрывается условным UPDATE: время выдачи ставится
    только если его ещё нет. Если строк изменилось ноль — выдал кто-то
    другой, и повторять нельзя.

    Сообщение человеку отправляет не этот код, а фоновая задача:
    уведомление приходит в приложение, а слать в Telegram должен один
    процесс — тот, у которого ограничитель скорости отправки.
    """
    won = await session.scalar(
        update(Payment)
        .where(Payment.id == payment.id, Payment.granted_at.is_(None))
        .values(granted_at=func.now(), paid_at=func.now())
        .returning(Payment.id)
        .execution_options(synchronize_session=False)
    )
    if won is None:
        return f"платёж {payment.id}: уже выдан, повтор пропущен"

    user = await session.get(BotUser, payment.user_id)
    if user is None:
        log.error(
            "Платёж %s оплачен, но пользователь %s исчез",
            payment.id,
            payment.user_id,
        )
        return f"платёж {payment.id}: пользователь не найден"

    features = await entitlements.features_of_tariff(
        session, payment.tariff_id, payment.tariff_code
    )
    if not features and not payment.tokens:
        # Деньги получены, а что выдавать — неизвестно: тариф удалили
        # вместе с кодом. Это случай для оператора, и молчать о нём нельзя.
        log.error(
            "Платёж %s оплачен, но тариф %r не найден — доступ не выдан",
            payment.id,
            payment.tariff_code,
        )
        await session.flush()
        return f"платёж {payment.id}: тариф не найден, нужен оператор"

    granted = await entitlements.grant_many(
        session, user.id, features, payment_id=payment.id
    )
    await tokens.credit_payment(session, payment)

    # Отметка о покупке. По ней отбирается аудитория напоминаний: купивший
    # больше не получает предложений купить, и это первое, что замечает
    # человек, если сломать.
    if user.purchased_at is None:
        user.purchased_at = cfg.now_local()

    await events.log_event(
        session,
        EventKind.payment_succeeded,
        user.id,
        {
            "payment_id": payment.id,
            "amount": str(payment.amount),
            "tariff": payment.tariff_code,
            "features": list(features),
            "tokens": payment.tokens or None,
        },
    )

    session.add(
        Job(
            type=JobType.notify_payment,
            status=JobStatus.queued,
            payload={"payment_id": payment.id},
        )
    )

    # Доступ в канал выдаётся отдельной задачей: ссылку с заявкой нужно
    # выпустить у Telegram, а это сетевой вызов, которому не место
    # в обработчике платёжного уведомления.
    if any(access_codes.is_channel(code) for code in features):
        session.add(
            Job(
                type=JobType.channel_invite,
                status=JobStatus.queued,
                payload={"user_id": user.id, "payment_id": payment.id},
            )
        )

    await session.flush()
    what = [*features, *([tokens.label(payment.tokens)] if payment.tokens else [])]
    log.info(
        "Платёж %s на %s ₽ проведён: пользователю %s выдано %s",
        payment.id,
        payment.amount,
        user.id,
        ", ".join(what) or "ничего нового",
    )
    return (
        f"платёж {payment.id}: оплачен, выдано "
        f"{', '.join(what if payment.tokens else granted) or 'ранее выданное'}"
    )


# ---------------------------------------------------------------------------
#  Догоняющая проверка
# ---------------------------------------------------------------------------


async def recheck_pending(
    session: AsyncSession,
    *,
    max_age_days: int = 7,
    since_minutes: int | None = None,
    payment_ids: list[int] | None = None,
) -> int:
    """Проверить платежи, о которых уведомление так и не дошло.

    Вебхук — не гарантия. Сервер мог лежать ровно те сутки, что ЮKassa
    повторяла уведомление, и тогда человек заплатил, а доступа нет. Эта
    проверка закрывает такую дыру: она идёт от нашей базы к API, а не
    ждёт, пока к нам постучатся.

    Окно — неделя, а не сутки, и это важно. Сутки — ровно тот срок, в
    течение которого ЮKassa повторяет уведомление; платёж, потерянный
    из-за суточного простоя сервера, вышел бы за границу окна ровно
    к моменту, когда проверка наконец заработала. Проверка, не видящая
    тех, ради кого написана, бесполезна.
    """
    # Спрашивать состояние умеет только ЮKassa: старые её счета проверяем
    # и после перехода на Продамус, пока заданы её ключи.
    if not env.yookassa_configured:
        return 0

    # Проверка конкретных платежей: так панель спрашивает ЮKassa по
    # кнопке «проверить». Отбор идёт только по номеру, без окна и без
    # условий на состояние: оператор нажимает её именно тогда, когда
    # общие правила платёж уже не захватывают.
    if payment_ids is not None:
        if not payment_ids:
            return 0
        chosen = await session.scalars(
            select(Payment).where(
                Payment.id.in_(payment_ids),
                Payment.provider == "yookassa",
                Payment.provider_payment_id.is_not(None),
            )
        )
        return await _refresh(session, list(chosen.all()))

    # Узкое окно — для частой проверки сразу после оплаты: платежей за
    # последний час единицы, и спрашивать о них ЮKassa можно хоть каждую
    # минуту. Широкое — для догоняющей, раз в четверть часа.
    since = (
        cfg.now_local() - timedelta(minutes=since_minutes)
        if since_minutes is not None
        else cfg.now_local() - timedelta(days=max_age_days)
    )
    rows = await session.scalars(
        select(Payment)
        .where(
            Payment.provider == "yookassa",
            Payment.provider_payment_id.is_not(None),
            Payment.granted_at.is_(None),
            Payment.status.in_(
                [PaymentStatus.pending, PaymentStatus.waiting_for_capture]
            ),
            Payment.created_at >= since,
        )
        # Вперемешку: иначе при большой очереди хвост не проверялся бы никогда
        .order_by(func.random())
        .limit(50)
    )

    return await _refresh(session, list(rows.all()))


async def _refresh(session: AsyncSession, rows: list[Payment]) -> int:
    """Спросить ЮKassa о каждом платеже и применить ответ.

    Возвращает число платежей, у которых состояние изменилось. Ошибка по
    одному платежу не останавливает остальные: ЮKassa отвечает не всегда,
    а оставшиеся проверить всё равно надо.
    """
    from app.services import yookassa_api

    changed = 0
    for payment in rows:
        try:
            actual = await yookassa_api.get_payment(payment.provider_payment_id or "")
        except yookassa_api.YooKassaError as exc:
            log.warning(
                "Догоняющая проверка платежа %s не удалась: %s", payment.id, exc
            )
            continue

        before = payment.status
        await apply_state(session, actual)
        if payment.status is not before:
            changed += 1

    return changed
