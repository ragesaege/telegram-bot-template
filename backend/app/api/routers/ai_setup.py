"""Карточка «Нейросеть»: ключ fal.ai, лимиты и сценарии.

Ключ проверяется бесплатно. Деньги тратит только проба сценария: владелец
видит цену в панели, соглашается и присылает боту своё фото.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app import crypto, scenarios
from app.admin_auth.deps import owner_only
from app.api.deps import CurrentUser, DbSession
from app.api.routers.integrations import _need_key, _refuse, _running
from app.api.routers.serializers import moment
from app.config import settings
from app.enums import EventKind
from app.models import BotBlock
from app.scenarios import Scenario
from app.services import ai, bot_blocks, events, fal_api, preview, runtime, tariffs
from app.services import settings_service as cfg

log = logging.getLogger(__name__)
router = APIRouter(
    prefix="/integrations/ai", tags=["Подключения"], dependencies=[Depends(owner_only)]
)

LIMIT_MAX = 10_000


@router.get("")
async def overview(session: DbSession) -> dict:
    await runtime.load(session)
    status = await runtime.get_status(session, ai.STATUS)
    today = cfg.now_local().replace(hour=0, minute=0, second=0, microsecond=0)
    start = await session.get(BotBlock, "start")
    selling = [item for item in await tariffs.active(session) if item.tokens]
    rows = [await _row(session, item, start) for item in scenarios.ALL.values()]
    paid = any(row["enabled"] and row["tokens"] for row in rows)
    return {
        **await ai.state(session),
        "connected": bool(settings.fal_api_key),
        "key_mask": crypto.mask(settings.fal_api_key),
        "proxy": _host(settings.fal_proxy),
        "user_limit": settings.ai_user_limit,
        "total_limit": settings.ai_total_limit,
        "checked_at": moment(status.checked_at) if status else None,
        "today": await ai.spending(session, today),
        "month": await ai.spending(session, today.replace(day=1)),
        "scenarios": rows,
        # Свои файлы сценариев, которые не загрузились
        "broken": [{"file": name, "error": error} for name, error in scenarios.BROKEN.items()],
        # Сценарий стоит токенов, а купить их негде
        "nothing_to_buy": paid and not selling,
    }


async def _row(session, scenario: Scenario, start: BotBlock | None) -> dict:
    setup = await ai.setup_of(session, scenario)
    test = await ai.last_test(session, scenario)
    return {
        "key": scenario.key, "title": scenario.title, "about": scenario.about,
        "result": scenario.result, "price_usd": float(scenario.price_usd),
        "options": [option.title for option in scenario.options],
        "enabled": setup.enabled, "tokens": setup.tokens, "free": setup.free,
        "prompt": setup.prompt, "default_prompt": scenario.prompt,
        "has_button": bool(start and _leads_to(start.buttons, scenario)),
        "test": {
            "status": test.status.value, "error": test.error or "", "at": moment(test.created_at),
        } if test else None,
    }


def _leads_to(buttons: list[dict], scenario: Scenario) -> bool:
    block = scenarios.block_of(scenario.key)
    return any(button.get("target") == block for button in buttons or [])


def _host(proxy: str) -> str:
    """Прокси без логина и пароля."""
    if not proxy:
        return ""
    parts = urlsplit(proxy)
    return f"{parts.hostname}:{parts.port}"


def _clean_proxy(raw: str) -> str:
    """http://логин:пароль@адрес:порт. Продавцы прокси дают и другой вид:
    адрес:порт:логин:пароль — его приводим к первому."""
    value = raw.strip()
    if not value:
        return ""
    listed = re.fullmatch(r"([A-Za-z0-9.-]+):(\d{2,5}):([^:@\s]+):([^@\s]+)", value)
    if listed:
        host, port, login, password = listed.groups()
        value = f"{quote(login, safe='')}:{quote(password, safe='')}@{host}:{port}"
    if "://" not in value:
        value = f"http://{value}"
    try:
        parts = urlsplit(value)
        good = parts.scheme == "http" and parts.hostname and parts.port
    except ValueError:
        good = False
    if not good or re.search(r"\s", value):
        raise _refuse(
            "Прокси нужен HTTP, в виде логин:пароль@адрес:порт или адрес:порт:логин:пароль."
        )
    return value


class Connect(BaseModel):
    # Пустой ключ — оставить сохранённый
    key: str = ""
    # None — не трогать, пустая строка — работать без прокси
    proxy: str | None = None
    user_limit: int
    total_limit: int


@router.post("")
async def connect(body: Connect, session: DbSession, user: CurrentUser) -> dict:
    _need_key()
    await runtime.load(session)
    key = body.key.strip() or settings.fal_api_key
    if not key:
        raise _refuse("Вставьте ключ fal.ai.")
    if not re.fullmatch(r"[\x21-\x7e]{20,300}", key):
        raise _refuse("Не похоже на ключ fal.ai. Скопируйте его целиком: fal.ai → API Keys.")
    if not (1 <= body.user_limit <= LIMIT_MAX and 1 <= body.total_limit <= LIMIT_MAX):
        raise _refuse("Лимит — это число просьб в сутки, от 1.")
    proxy = settings.fal_proxy if body.proxy is None else _clean_proxy(body.proxy)

    account = (key, proxy) != (settings.fal_api_key, settings.fal_proxy)
    if account:
        try:
            await fal_api.check_key(key, proxy)
        except fal_api.FalError as error:
            tail = " Прежние настройки не изменились." if settings.fal_api_key else ""
            raise _refuse(f"{error}{tail}") from None

    await runtime.save(
        session, fal_api_key=key, fal_proxy=proxy,
        ai_user_limit=body.user_limit, ai_total_limit=body.total_limit,
    )
    if account:
        # Прежняя проба о новом ключе ничего не говорит
        await runtime.set_status(session, ai.STATUS, ok=True, data={})
    await session.commit()
    await runtime.load(session)
    log.info("%s настроил нейросеть", user.username)
    return {"message": "Ключ проверен, настройки сохранены." if account else "Сохранено."}


async def _forgive(session, kinds: tuple[str, ...]) -> bool:
    """Снять ошибку, если она из тех, что эта проверка опровергает."""
    status = await runtime.get_status(session, ai.STATUS)
    if status is None or status.ok:
        return True
    if (status.data or {}).get("kind") not in kinds:
        return False
    await runtime.set_status(session, ai.STATUS, ok=True, data={})
    return True


@router.post("/check")
async def check(session: DbSession) -> dict:
    """Бесплатная проверка: ключ и связь."""
    await runtime.load(session)
    if not settings.fal_api_key:
        raise _refuse("Нейросеть не подключена.")
    try:
        await fal_api.check_key(settings.fal_api_key, settings.fal_proxy)
    except fal_api.FalError as error:
        await runtime.set_status(
            session, ai.STATUS, ok=False, detail=str(error), data={"kind": error.kind}
        )
        await session.commit()
        raise _refuse(str(error)) from None
    cleared = await _forgive(session, ("key", "geo", "proxy", "network", "busy", "other"))
    await session.commit()
    if not cleared:
        return {
            "message": "Ключ действует. Работает ли всё целиком, покажет только проба сценария."
        }
    return {"message": "fal.ai на связи, ключ действует."}


@router.post("/off")
async def disconnect(session: DbSession, user: CurrentUser) -> dict:
    """Убрать ключ с сервера."""
    await runtime.load(session)
    await runtime.save(session, fal_api_key="", fal_proxy="")
    await session.commit()
    await runtime.load(session)
    log.info("%s отключил нейросеть", user.username)
    return {"message": "Нейросеть отключена, ключ удалён с сервера."}


# ---------------------------------------------------------------------------
#  Сценарии
# ---------------------------------------------------------------------------


def _scenario(key: str) -> Scenario:
    scenario = scenarios.get(key)
    if scenario is None:
        raise _refuse("Такого сценария нет. Обновите страницу.")
    return scenario


class ScenarioIn(BaseModel):
    enabled: bool | None = None
    tokens: int | None = Field(default=None, ge=0, le=10_000)
    free: int | None = Field(default=None, ge=0, le=100)
    # Пустое — вернуть задание из шаблона
    prompt: str | None = Field(default=None, max_length=4000)


@router.post("/scenarios/{key}")
async def save_scenario(key: str, body: ScenarioIn, session: DbSession, user: CurrentUser) -> dict:
    scenario = _scenario(key)
    await runtime.load(session)
    if body.enabled and not ai.connected():
        raise _refuse("Сначала подключите ключ fal.ai.")
    old = await ai.setup_of(session, scenario)
    new = ai.Setup(
        enabled=old.enabled if body.enabled is None else body.enabled,
        tokens=old.tokens if body.tokens is None else body.tokens,
        free=old.free if body.free is None else body.free,
        prompt=old.prompt if body.prompt is None else body.prompt.strip() or scenario.prompt,
    )
    await ai.save_setup(session, scenario, new)
    await events.log_event(
        session, EventKind.admin_action, None,
        {"action": "scenario", "code": key, "is_active": new.enabled, "tokens": new.tokens,
         "by": user.username},
    )
    await session.commit()
    if new.enabled == old.enabled:
        return {"message": "Сохранено."}
    return {
        "message": f"«{scenario.title}»: включено для подписчиков."
        if new.enabled else f"«{scenario.title}»: выключено, кнопка в боте пропадёт сама."
    }


class Agree(BaseModel):
    confirm: bool = False


@router.post("/scenarios/{key}/try")
async def try_scenario(key: str, body: Agree, session: DbSession, user: CurrentUser) -> dict:
    """Позвать владельца попробовать в боте. Платно, поэтому сначала цена."""
    scenario = _scenario(key)
    await runtime.load(session)
    if not ai.connected():
        raise _refuse("Нейросеть не подключена.")
    if not await _running(session):
        raise _refuse("Бот сейчас не работает, а результат присылает он. Проверьте подключение бота.")
    if not body.confirm:
        return {
            "needs_confirm": True,
            "warnings": [
                f"Бот попросит прислать всё нужное в Telegram, как у обычного подписчика. За каждую "
                f"пробу fal.ai спишет с вашего счёта примерно ${scenario.price_usd:f}. "
                "Токены не тратятся."
            ],
        }
    try:
        await preview.invite(session, user.telegram_id, scenario)
    except preview.NotSent as problem:
        raise _refuse(str(problem)) from None
    return {"message": "Откройте бота: он прислал сообщение с кнопкой."}


@router.post("/scenarios/{key}/button")
async def add_button(key: str, session: DbSession, user: CurrentUser) -> dict:
    """Кнопка под приветствием. В черновик: публикует владелец сам."""
    scenario = _scenario(key)
    await bot_blocks.ensure_defaults(session)
    start = await session.get(BotBlock, "start")
    own = [item for item in start.buttons or [] if item.get("kind") != "system"]
    if _leads_to(start.buttons, scenario):
        return {"message": "Кнопка уже есть."}
    if len(own) >= bot_blocks.CUSTOM_BUTTONS_LIMIT:
        raise _refuse("Под приветствием уже слишком много кнопок. Уберите лишнюю в «Сообщениях бота».")
    start.buttons = [
        *(start.buttons or []),
        {"id": bot_blocks.new_button_id(), "text": scenario.button, "kind": "block",
         "target": scenarios.block_of(key)},
    ]
    await session.commit()
    bot_blocks.invalidate()
    return {"message": "Кнопка добавлена в черновик. Нажмите «Опубликовать» в «Сообщениях бота»."}
