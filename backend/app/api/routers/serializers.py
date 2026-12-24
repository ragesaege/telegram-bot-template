"""Превращение записей базы в то, что уходит в панель.

Собрано в одном месте намеренно. Одни и те же сущности показываются в
нескольких разделах: платёж виден и в заказах, и на карточке человека,
и если бы каждый раздел раскладывал его сам, поля бы разъехались — в
одном месте появилось бы «оплачен», в другом осталось бы «succeeded».

--------------------------------------------------------------------------
ПОЧЕМУ ВРЕМЯ ОТДАЁТСЯ УЖЕ В ПОЯСЕ ПРОЕКТА

В базе время в UTC, и это правильно. Но браузер владельца может стоять
в любом поясе, а в панели он сверяет время с тем, что видит в кабинете
ЮKassa и в переписке с покупателем. Поэтому пересчёт делается здесь,
один раз, по настройке проекта — а не на клиенте по часам компьютера.
"""

from __future__ import annotations

from app.enums import ConsentKind, EventKind, PaymentStatus
from app.models import BotUser, Entitlement, Event, Payment
from app.services.payment_setup import TITLES
from app.services.payments import price_label
from app.services.settings_service import local_iso as moment
from app.services.tokens import label as tokens_label


def person_brief(person: BotUser) -> dict:
    return {
        "id": person.id,
        "display_name": person.display_name,
        "username": person.username,
        "source_code": person.source_code,
        "created_at": moment(person.created_at),
        "purchased_at": moment(person.purchased_at),
        "last_active_at": moment(person.last_active_at),
        "followups_enabled": person.followups_enabled,
        "is_blocked": person.is_blocked,
        "blocked_at": moment(person.blocked_at),
    }


def payment_row(payment: Payment) -> dict:
    return {
        "id": payment.id,
        "user_id": payment.user_id,
        "user_name": payment.user.display_name if payment.user else None,
        "created_at": moment(payment.created_at),
        "paid_at": moment(payment.paid_at),
        "granted_at": moment(payment.granted_at),
        # Название — снимок на момент покупки. Владелец переименует тариф
        # или поднимет цену, а в истории должно остаться то, что человек
        # покупал на самом деле.
        "tariff_title": payment.tariff_title,
        "tariff_code": payment.tariff_code,
        "tariff_id": payment.tariff_id,
        "amount": float(payment.amount),
        "status": payment.status.value,
        "status_label": payment.status.label,
        # Спросить о состоянии можно только ЮKassa
        "can_recheck": payment.provider == "yookassa" and bool(payment.provider_payment_id),
        # Пришла не та сумма: доступ ждёт решения владельца
        "hold_reason": (
            payment.cancellation_reason
            if payment.status is PaymentStatus.waiting_for_capture
            else None
        ),
        "refunded_amount": float(payment.refunded_amount or 0),
        # Чек из «Моего налога» отправляется руками из панели: самозанятым
        # ЮKassa чеки не пробивает, а вручить его покупателю обязательно.
        "receipt_sent_at": moment(payment.receipt_sent_at),
        # provider — платёжная система, seller — касса продавца, manual —
        # самозанятый вручную: только такие чеки ждут отправки из панели
        "receipt_by": payment.receipt_by,
        "provider_title": TITLES.get(payment.provider, payment.provider),
        # О возврате Продамус не сообщает, его отмечает владелец
        "can_mark_refund": (
            payment.provider == "prodamus" and payment.status is PaymentStatus.succeeded
        ),
        "is_test": bool((payment.raw or {}).get("test") is True),
    }


def entitlement_row(item: Entitlement, labels: dict[str, str]) -> dict:
    """Право доступа: что открыто, когда, чем оплачено или кем выдано."""
    return {
        "id": item.id,
        "feature": item.feature,
        "feature_label": labels.get(item.feature, item.feature),
        "granted_at": moment(item.granted_at),
        "revoked_at": moment(item.revoked_at),
        "revoke_reason": item.revoke_reason,
        "payment_id": item.payment_id,
        # Telegram id оператора, если открыто руками из панели
        "granted_by": item.granted_by,
    }


def describe_broadcast(payload: dict | None) -> str:
    """Итог рассылки по-русски.

    Только то, ради чего на строку смотрят: дошло ли сообщение и до
    скольких. Нули не пишем: «заблокировали 0» ничего не сообщает.
    """
    if not payload:
        return ""

    def count(key: str) -> int:
        value = payload.get(key)
        return value if isinstance(value, int) else 0

    delivered = count("sent")
    total = count("total") or count("planned")

    parts = [f"Доставлено {delivered} из {total}" if total else f"Доставлено {delivered}"]

    if count("blocked"):
        parts.append(f"заблокировали бота {count('blocked')}")
    if count("failed"):
        parts.append(f"не дошло {count('failed')}")

    return ", ".join(parts)


# Что сделал сотрудник. Остальные действия журнала к человеку не относятся.
_ADMIN_ACTIONS = {
    "confirm_payment": "подтвердил оплату",
    "refund": "отметил возврат",
    "receipt": "отметил чек",
    "grant": "открыл доступ",
    "revoke": "закрыл доступ",
    "tokens": "изменил баланс",
}


def describe_event(event: Event, features: dict[str, str], tariffs: dict[str, str]) -> str:
    """Подробности события журнала русскими словами, без ключей из базы."""
    data = event.payload or {}
    parts: list[str] = []

    if event.kind is EventKind.admin_action:
        parts.append(_ADMIN_ACTIONS.get(data.get("action"), ""))
    if event.kind is EventKind.start and data.get("source"):
        parts.append(f"метка {data['source']}")
    if event.kind is EventKind.consent_given:
        kinds = {item.value: item.label for item in ConsentKind}
        parts.append(kinds.get(data.get("kind"), ""))

    if data.get("payment_id"):
        parts.append(f"заказ №{data['payment_id']}")
    if data.get("tariff"):
        parts.append(tariffs.get(data["tariff"], "тариф удалён"))
    if data.get("feature"):
        parts.append(features.get(data["feature"], "позиция удалена"))
    if data.get("channel"):
        parts.append(data["channel"])
    if data.get("amount"):
        parts.append(price_label(data["amount"]))
    if data.get("refunded"):
        parts.append(f"вернули {price_label(data['refunded'])}")
    if data.get("tokens"):
        sign = "+" if event.kind is EventKind.admin_action and data["tokens"] > 0 else ""
        parts.append(sign + tokens_label(data["tokens"]))
    parts += [data[key] for key in ("reason", "note", "by") if data.get(key)]
    return " · ".join(part for part in parts if part)
