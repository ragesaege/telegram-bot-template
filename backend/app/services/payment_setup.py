"""Приём платежей: проверить ключи, выбрать систему, понять, можно ли продавать.

Система одна на установку или ни одной. При смене ключи прежней остаются:
по выставленным ею счетам ещё придут уведомления, и их надо обработать.

Продажа открыта, когда выбрана система, её ключи проверены и опубликована
оферта: оплачивая, человек принимает договор, и он обязан его прочитать.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.enums import ConsentKind, PaymentStatus
from app.models import IntegrationStatus, Payment
from app.services import documents, prodamus_api, runtime, yookassa_api
from app.services import settings_service as cfg

TITLES = {"yookassa": "ЮKassa", "prodamus": "Prodamus"}
STATUS = "payments"
RECEIPTS = ("provider", "seller", "manual")
VAT_CODES = (1, 2, 3, 7, 8, 11)

# Ключи, без которых система не работает: их поломку показываем как ошибку
KEYS = {
    "yookassa": ("yookassa_shop_id", "yookassa_secret_key"),
    "prodamus": ("prodamus_form_url", "prodamus_secret_key"),
}


class SetupProblem(Exception):
    """Проверка не прошла. Текст показываем владельцу как есть."""


@dataclass(slots=True)
class Check:
    test: bool | None = None
    warnings: list[str] = field(default_factory=list)


def _good(provider: str) -> str:
    return f"notice_{provider}"


def _bad(provider: str) -> str:
    return f"badsign_{provider}"


# ---------------------------------------------------------------------------
#  Проверка ключей
# ---------------------------------------------------------------------------


async def probe_yookassa(shop_id: str, secret: str, receipts: str) -> Check:
    if not re.fullmatch(r"\d{3,20}", shop_id):
        raise SetupProblem("shopId — это число. Оно в кабинете ЮKassa: Настройки → Магазин.")
    if not re.fullmatch(r"[\x21-\x7e]{16,}", secret):
        raise SetupProblem(
            "Не похоже на секретный ключ. Скопируйте его целиком: Интеграция → Ключи API."
        )
    try:
        shop = await yookassa_api.check_keys(shop_id, secret)
    except yookassa_api.YooKassaError as error:
        if error.status == 401:
            raise SetupProblem(
                "ЮKassa не приняла ключи. Проверьте, что shopId и секретный ключ от одного "
                "магазина. Если ключ потерян, выпустите новый: Интеграция → Ключи API."
            ) from None
        if error.status is not None and error.status < 500:
            raise SetupProblem(f"ЮKassa отказала в доступе (код {error.status}).") from None
        raise SetupProblem("ЮKassa не ответила. Повторите через минуту.") from None

    check = Check(test=shop.get("test") if isinstance(shop.get("test"), bool) else None)
    if shop.get("status") == "disabled":
        check.warnings.append("Магазин в ЮKassa сейчас выключен: оплата не пройдёт.")
    fiscal = shop.get("fiscalization")
    enabled = fiscal.get("enabled") if isinstance(fiscal, dict) else None
    if enabled is True and receipts != "provider":
        check.warnings.append(
            "В этом магазине ЮKassa включены чеки, а вы выбрали, что их формирует не она. "
            "ЮKassa может отказывать в оплате без данных чека."
        )
    if enabled is False and receipts == "provider":
        check.warnings.append(
            "В этом магазине ЮKassa чеки не подключены. С такой настройкой она откажется "
            "создавать оплату. Подключите чеки в её кабинете или выберите другой вариант."
        )
    return check


def clean_form_url(value: str) -> str:
    url = value.strip().lower().split("?", 1)[0].rstrip("/")
    if url and "://" not in url:
        url = f"https://{url}"
    if not re.fullmatch(r"https://[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}", url):
        raise SetupProblem("Нужен адрес вашей платёжной страницы, например https://anna.payform.ru")
    return url


async def probe_prodamus(form_url: str, secret: str) -> Check:
    if not re.fullmatch(r"[\x21-\x7e]{8,}", secret):
        raise SetupProblem(
            "Не похоже на секретный ключ. Скопируйте его целиком в разделе «Настройки» Prodamus."
        )
    try:
        given = await prodamus_api.check_form(
            form_url, secret,
            return_url=settings.bot_link() or settings.admin_public_url or "https://t.me",
            notification_url=settings.prodamus_webhook_url,
        )
    except prodamus_api.ProdamusError:
        raise SetupProblem(
            "Платёжная страница не ответила. Проверьте адрес или повторите через минуту."
        ) from None
    check = Check()
    if not given:
        check.warnings.append(
            "Prodamus не дал ссылку на проверочный заказ. Обычно это значит, что адрес "
            "страницы или секретный ключ неверный."
        )
    return check


async def recheck(session: AsyncSession) -> Check:
    """Проверить сохранённые ключи и записать итог. Фиксирует вызывающий."""
    provider = settings.payment_provider
    try:
        if provider == "yookassa":
            check = await probe_yookassa(
                settings.yookassa_shop_id, settings.yookassa_secret_key, settings.yookassa_receipts
            )
        else:
            check = await probe_prodamus(settings.prodamus_form_url, settings.prodamus_secret_key)
    except SetupProblem as problem:
        await runtime.set_status(session, STATUS, ok=False, detail=str(problem))
        raise
    await runtime.set_status(
        session, STATUS, ok=not check.warnings, detail=" ".join(check.warnings),
        data={"provider": provider, "test": check.test},
    )
    return check


# ---------------------------------------------------------------------------
#  Уведомления
# ---------------------------------------------------------------------------


async def notice_received(session: AsyncSession, provider: str) -> None:
    """Пришло подлинное уведомление: связь с системой работает."""
    await runtime.set_status(session, _good(provider), ok=True)


async def notice_rejected(session: AsyncSession, provider: str) -> None:
    await runtime.set_status(session, _bad(provider), ok=False)


async def forget_notices(session: AsyncSession, provider: str) -> None:
    """Ключи сменились: прежние уведомления о новых ничего не говорят."""
    await session.execute(
        delete(IntegrationStatus).where(
            IntegrationStatus.name.in_((_good(provider), _bad(provider)))
        )
    )


# ---------------------------------------------------------------------------
#  Состояние
# ---------------------------------------------------------------------------


async def sale_problem(session: AsyncSession) -> dict | None:
    """Почему сейчас нельзя принять оплату. None — можно."""
    connect = {"link": "/connections?setup=payments", "action": "Открыть"}
    if not settings.payments_enabled:
        broken = any(name in runtime.problems for name in KEYS.get(settings.payment_provider, ()))
        text = (
            "Ключи платёжной системы не прочитались. Подключите её заново."
            if broken else "Приём платежей не подключён, купить тариф нельзя."
        )
        return {"text": text, **connect}
    if not await documents.public_url(session, ConsentKind.offer):
        if not documents.base_url():
            return {"text": "У панели нет адреса с https, поэтому оферту негде показать и "
                            "оплата выключена. Попросите Codex проверить установку.", **connect}
        return {
            "text": "Оплата откроется, когда вы опубликуете оферту: покупатель должен "
                    "видеть договор до оплаты.",
            "link": "/documents", "action": "К оферте",
        }
    return None


async def state(session: AsyncSession) -> dict:
    """Одной меткой: off, setup, ok или error, и что с этим делать."""
    provider = settings.payment_provider
    empty = {"provider": "", "title": "", "state": "off", "detail": "", "test": False,
             "checked_at": None, "notice_at": None}
    if provider not in TITLES:
        return empty

    status = await runtime.get_status(session, STATUS)
    good = await runtime.get_status(session, _good(provider))
    bad = await runtime.get_status(session, _bad(provider))
    problem = await sale_problem(session)

    result = {
        **empty,
        "provider": provider,
        "title": TITLES[provider],
        "test": bool(status and (status.data or {}).get("test")),
        "checked_at": cfg.local_iso(status.checked_at) if status else None,
        "notice_at": cfg.local_iso(good.checked_at) if good else None,
    }
    if not settings.payments_enabled:
        return {**result, "state": "error", "detail": problem["text"] if problem else ""}
    if status is not None and not status.ok:
        return {**result, "state": "error", "detail": status.detail}
    if bad is not None and good is None:
        return {
            **result, "state": "error",
            "detail": "Уведомление об оплате пришло, но подпись не сошлась. Скопируйте "
                      "секретный ключ в Prodamus ещё раз.",
        }
    if problem:
        return {**result, "state": "setup", "detail": problem["text"]}
    if provider == "prodamus" and good is None:
        # Ключ подтверждает только подпись уведомления
        return {
            **result, "state": "setup",
            "detail": "Сделайте проверочную оплату: пока не пришло первое уведомление, "
                      "секретный ключ не проверен.",
        }
    return {**result, "state": "ok"}


async def open_orders(session: AsyncSession, provider: str) -> int:
    """Сколько неоплаченных счетов этой системы ещё могут оплатить."""
    return int(
        await session.scalar(
            select(func.count(Payment.id)).where(
                Payment.provider == provider,
                Payment.status.in_((PaymentStatus.pending, PaymentStatus.waiting_for_capture)),
            )
        )
        or 0
    )


async def has_orders(session: AsyncSession, provider: str) -> bool:
    return bool(await session.scalar(select(Payment.id).where(Payment.provider == provider).limit(1)))
