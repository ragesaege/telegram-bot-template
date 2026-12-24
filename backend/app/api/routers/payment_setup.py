"""Карточка «Приём платежей»: выбор системы, ключи, проверка.

Порядок везде один: сначала проверяем новые настройки, потом сохраняем.
Не прошло — прежняя система продолжает работать.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app import crypto
from app.admin_auth.deps import owner_only
from app.api.deps import CurrentUser, DbSession
from app.api.routers.integrations import _need_key, _refuse
from app.config import settings
from app.services import payment_setup, runtime
from app.services.payment_setup import TITLES, SetupProblem

log = logging.getLogger(__name__)
router = APIRouter(
    prefix="/integrations/payments", tags=["Подключения"], dependencies=[Depends(owner_only)]
)


@router.get("")
async def payments_overview(session: DbSession) -> dict:
    await runtime.load(session)
    return {
        **await payment_setup.state(session),
        "problem": await payment_setup.sale_problem(session),
        # Адрес, который вписывают в кабинете выбранной системы
        "notify_urls": {
            "yookassa": settings.webhook_url,
            "prodamus": settings.prodamus_webhook_url,
        },
        # Сохранённое раньше: ключи только маской
        "saved": {
            "yookassa": {
                "shop_id": settings.yookassa_shop_id,
                "secret_mask": crypto.mask(settings.yookassa_secret_key),
                "receipts": settings.yookassa_receipts if settings.yookassa_shop_id else "",
                "vat_code": settings.yookassa_vat_code,
            },
            "prodamus": {
                "form_url": settings.prodamus_form_url,
                "secret_mask": crypto.mask(settings.prodamus_secret_key),
            },
        },
    }


class Connect(BaseModel):
    provider: str
    # Пустой секрет — оставить сохранённый
    secret: str = ""
    shop_id: str = ""
    receipts: str = ""
    vat_code: int = 1
    form_url: str = ""
    confirm: bool = False


@router.post("")
async def connect(body: Connect, session: DbSession, user: CurrentUser) -> dict:
    _need_key()
    await runtime.load(session)
    provider = body.provider
    if provider not in TITLES:
        raise _refuse("Выберите платёжную систему.")
    if not settings.admin_public_url.startswith("https://"):
        raise _refuse(
            "У панели нет адреса с https, и уведомления об оплате некуда присылать. "
            "Попросите Codex проверить установку."
        )

    active = settings.payment_provider if settings.payments_enabled else ""
    values: dict[str, str | int]
    try:
        if provider == "yookassa":
            if body.receipts not in payment_setup.RECEIPTS:
                raise _refuse("Выберите, кто формирует чеки.")
            if body.vat_code not in payment_setup.VAT_CODES:
                raise _refuse("Выберите ставку НДС.")
            identity, old_identity = body.shop_id.strip(), settings.yookassa_shop_id
            secret = _secret(body.secret, settings.yookassa_secret_key, identity == old_identity)
            check = await payment_setup.probe_yookassa(identity, secret, body.receipts)
            values = {
                "yookassa_shop_id": identity,
                "yookassa_secret_key": secret,
                "yookassa_receipts": body.receipts,
                "yookassa_vat_code": body.vat_code,
            }
            changed = (identity, secret) != (old_identity, settings.yookassa_secret_key)
        else:
            identity = payment_setup.clean_form_url(body.form_url)
            old_identity = settings.prodamus_form_url
            secret = _secret(body.secret, settings.prodamus_secret_key, identity == old_identity)
            check = await payment_setup.probe_prodamus(identity, secret)
            values = {"prodamus_form_url": identity, "prodamus_secret_key": secret}
            changed = (identity, secret) != (old_identity, settings.prodamus_secret_key)
    except SetupProblem as problem:
        raise _refuse(f"{problem} Прежние настройки не изменились." if active else str(problem)) from None

    warnings = list(check.warnings)
    if active and active != provider:
        waiting = await payment_setup.open_orders(session, active)
        warnings.append(
            f"Новые заказы пойдут через {TITLES[provider]}. {TITLES[active]} отключится для новых "
            "оплат, но её ключи останутся: уведомления по старым заказам продолжат приходить."
            + (f" Неоплаченных счетов там сейчас: {waiting}." if waiting else "")
        )
    if old_identity and old_identity != identity and await payment_setup.has_orders(session, provider):
        warnings.append(
            f"Это другой аккаунт {TITLES[provider]}. По заказам прежнего бот больше не узнает "
            "об оплате и возврате, проверяйте их в его кабинете."
        )
    if warnings and not body.confirm:
        return {"needs_confirm": True, "warnings": warnings}

    await runtime.save(session, payment_provider=provider, **values)
    # Предупреждение проверки владелец прочитал и принял: дальше это не ошибка
    await runtime.set_status(
        session, payment_setup.STATUS, ok=True, data={"provider": provider, "test": check.test}
    )
    if changed:
        await payment_setup.forget_notices(session, provider)
    await session.commit()
    await runtime.load(session)
    log.info("%s подключил приём платежей: %s", user.username, provider)
    return {"message": f"{TITLES[provider]}: настройки проверены и сохранены."}


def _secret(given: str, saved: str, same_account: bool) -> str:
    given = given.strip()
    if given:
        return given
    if saved and same_account:
        return saved
    raise _refuse("Вставьте секретный ключ.")


@router.post("/check")
async def check(session: DbSession) -> dict:
    await runtime.load(session)
    if not settings.payments_enabled:
        raise _refuse("Платёжная система не подключена.")
    try:
        result = await payment_setup.recheck(session)
    except SetupProblem as problem:
        await session.commit()
        raise _refuse(str(problem)) from None
    await session.commit()
    if result.warnings:
        raise _refuse(" ".join(result.warnings))
    return {"message": f"{TITLES[settings.payment_provider]} на связи."}


@router.post("/off")
async def turn_off(session: DbSession, user: CurrentUser) -> dict:
    """Больше не принимать оплату. Ключи остаются ради старых заказов."""
    await runtime.load(session)
    # Пустое значение вернуло бы то, что задано в окружении
    await runtime.save(session, payment_provider="none")
    await session.commit()
    await runtime.load(session)
    log.info("%s отключил приём платежей", user.username)
    return {"message": "Приём платежей отключён. Оплата по старым счетам ещё обрабатывается."}
