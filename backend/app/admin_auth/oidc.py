"""Вход через Telegram по OpenID Connect.

https://core.telegram.org/bots/telegram-login
https://oauth.telegram.org/.well-known/openid-configuration

Серверная схема «authorization code + PKCE», без всплывающих окон:

    1. /api/auth/oidc/start     сервер заводит state, verifier и nonce
                                и уводит браузер на oauth.telegram.org;
    2. человек подтверждает вход у Telegram;
    3. /api/auth/oidc/callback  Telegram возвращает браузер с кодом;
                                сервер сам меняет код на id_token
                                (с секретом клиента и verifier),
                                проверяет подпись ключами Telegram,
                                издателя, получателя, срок и nonce.

Токен приходит серверу напрямую от Telegram, а не через браузер, —
подсунуть поддельный негде. state не даёт подсунуть чужой код,
PKCE — обменять перехваченный.

Старый Login Widget (telegram-widget.js, подпись SHA-256 от токена бота)
Telegram перенёс в архив, и подтверждение через него перестало доходить.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import aiohttp
import jwt
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_auth import config
from app.admin_auth.models import AdminOidcState

log = logging.getLogger(__name__)

ISSUER = "https://oauth.telegram.org"
# Страницу входа открывает браузер человека — она идёт напрямую,
# как и любой сайт.
AUTH_URL = f"{ISSUER}/auth"


def _server_side(path: str) -> str:
    """Адрес для запросов, которые делает САМ сервер.

    oauth.telegram.org режут на ТСПУ так же, как api.telegram.org:
    без переходника обмен кода на токен висит и вход не завершается,
    хотя человек в Telegram уже подтвердил. Переходник принимает эти
    запросы под префиксом /oauth/ (см. ops/telegram-relay.js).
    """
    from app.telegram_api import relay_base

    relay = relay_base()
    return f"{relay}/oauth{path}" if relay else f"{ISSUER}{path}"


ALGORITHMS = ["RS256", "ES256", "EdDSA", "ES256K"]
SCOPE = "openid profile"

STATE_MINUTES = 10
JWKS_TTL_SECONDS = 3600
TIMEOUT = aiohttp.ClientTimeout(total=15)


class OidcError(Exception):
    """Вход не удался. Текст можно показать человеку."""


def _now() -> datetime:
    return datetime.now(UTC)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def configured() -> str | None:
    """None — всё задано, иначе что именно не задано."""
    if not config.oidc_client_id():
        return "не задан Client ID входа Telegram"
    if not config.oidc_client_secret():
        return "не задан Client Secret входа Telegram"
    if not config.PANEL_URL:
        return "не задан адрес панели"
    return None


def redirect_uri() -> str:
    """Адрес возврата. Ровно он должен быть в Allowed URLs у @BotFather."""
    return f"{config.PANEL_URL.rstrip('/')}/api/auth/oidc/callback"


# ---------------------------------------------------------------------------
#  Начало и конец входа
# ---------------------------------------------------------------------------


async def start(session: AsyncSession, *, ip: str | None) -> str:
    """Завести вход и вернуть адрес страницы Telegram."""
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)  # 86 символов: PKCE требует 43–128
    nonce = secrets.token_urlsafe(24)
    session.add(
        AdminOidcState(
            state_hash=_hash(state),
            verifier=verifier,
            nonce=nonce,
            ip=(ip or "")[:64] or None,
            expires_at=_now() + timedelta(minutes=STATE_MINUTES),
        )
    )
    await session.flush()
    return f"{AUTH_URL}?" + urlencode(
        {
            "client_id": config.oidc_client_id(),
            # Без origin Telegram отвечает «origin required», и Referer его
            # не заменяет — проверено запросом к oauth.telegram.org/auth.
            "origin": config.PANEL_URL.rstrip("/"),
            "redirect_uri": redirect_uri(),
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": _challenge(verifier),
            "code_challenge_method": "S256",
        }
    )


async def finish(session: AsyncSession, *, code: str, state: str) -> dict:
    """Возврат от Telegram: проверить и вернуть данные токена."""
    if not code or not state:
        raise OidcError("Telegram вернул неполный ответ. Попробуйте войти ещё раз.")

    # Условный UPDATE: один state — один вход, даже при двойном возврате.
    state_id = await session.scalar(
        update(AdminOidcState)
        .where(
            AdminOidcState.state_hash == _hash(state),
            AdminOidcState.used_at.is_(None),
            AdminOidcState.expires_at > _now(),
        )
        .values(used_at=_now())
        .returning(AdminOidcState.id)
    )
    if state_id is None:
        raise OidcError("Вход устарел или уже завершён. Нажмите «Войти через Telegram» ещё раз.")
    row = await session.get(AdminOidcState, state_id)

    tokens = await _exchange(code, row.verifier)
    id_token = tokens.get("id_token")
    if not id_token:
        raise OidcError("Telegram не вернул данные входа. Попробуйте ещё раз.")
    return await _verify(id_token, nonce=row.nonce)


def telegram_id(claims: dict) -> int:
    """Telegram ID из токена: поле id. Поле sub — другой номер, не он."""
    value = str(claims.get("id") or "")
    if re.fullmatch(r"[0-9]{1,18}", value):
        return int(value)
    # Состав полей пишем в журнал без значений — чтобы понять, что прислал
    # Telegram, не сохраняя чужие данные.
    log.error("В токене Telegram нет числового ID. Поля: %s", sorted(claims))
    raise OidcError("Telegram не передал номер аккаунта. Сообщите разработчику.")


# ---------------------------------------------------------------------------
#  Обмен кода и проверка токена
# ---------------------------------------------------------------------------


async def _exchange(code: str, verifier: str) -> dict:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(),
        "client_id": str(config.oidc_client_id()),
        "code_verifier": verifier,
    }
    auth = aiohttp.BasicAuth(str(config.oidc_client_id()), config.oidc_client_secret())
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as http:
            async with http.post(_server_side("/token"), data=data, auth=auth) as response:
                body = await response.json(content_type=None)
                if response.status != 200:
                    log.warning(
                        "Telegram отказал в обмене кода: %s %s", response.status, str(body)[:300]
                    )
                    raise OidcError("Telegram не подтвердил вход. Попробуйте ещё раз.")
                return body if isinstance(body, dict) else {}
    except (aiohttp.ClientError, TimeoutError) as error:
        log.warning("Нет связи с oauth.telegram.org: %s", error)
        raise OidcError("Нет связи с Telegram. Попробуйте через минуту.") from None


_jwks: tuple[float, jwt.PyJWKSet] | None = None


async def _keys(force: bool = False) -> jwt.PyJWKSet:
    """Ключи Telegram с кешем на час. force — ключ сменили, перечитать."""
    global _jwks
    if not force and _jwks and time.monotonic() - _jwks[0] < JWKS_TTL_SECONDS:
        return _jwks[1]
    try:
        async with aiohttp.ClientSession(timeout=TIMEOUT) as http:
            async with http.get(_server_side("/.well-known/jwks.json")) as response:
                data = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as error:
        log.warning("Не удалось получить ключи Telegram: %s", error)
        raise OidcError("Нет связи с Telegram. Попробуйте через минуту.") from None
    keys = jwt.PyJWKSet.from_dict(data)
    _jwks = (time.monotonic(), keys)
    return keys


def _pick(keys: jwt.PyJWKSet, kid: str | None):
    for key in keys.keys:
        if key.key_id == kid:
            return key
    return None


async def _verify(id_token: str, *, nonce: str) -> dict:
    try:
        kid = jwt.get_unverified_header(id_token).get("kid")
    except jwt.PyJWTError:
        raise OidcError("Telegram прислал повреждённые данные входа.") from None

    key = _pick(await _keys(), kid) or _pick(await _keys(force=True), kid)
    if key is None:
        raise OidcError("Не удалось проверить подпись Telegram. Попробуйте ещё раз.")

    try:
        claims = jwt.decode(
            id_token,
            key.key,
            algorithms=ALGORITHMS,
            issuer=ISSUER,
            leeway=30,
            # Получателя сверяем сами ниже: Telegram может прислать его
            # числом, а PyJWT сравнивает строки.
            options={"verify_aud": False, "require": ["exp", "iat", "iss"]},
        )
    except jwt.ExpiredSignatureError:
        raise OidcError("Данные входа устарели. Войдите ещё раз.") from None
    except jwt.PyJWTError as error:
        log.warning("Токен Telegram не прошёл проверку: %s", error)
        raise OidcError("Не удалось проверить подпись Telegram. Попробуйте ещё раз.") from None

    audience = claims.get("aud")
    audiences = audience if isinstance(audience, list) else [audience]
    if str(config.oidc_client_id()) not in {str(item) for item in audiences}:
        raise OidcError("Данные входа выданы для другого сайта.")

    # nonce в схеме с кодом — дополнительная страховка: токен и так пришёл
    # серверу напрямую. Если Telegram его вернул — он обязан совпасть.
    if "nonce" in claims and claims["nonce"] != nonce:
        raise OidcError("Данные входа не относятся к этой попытке. Войдите ещё раз.")

    return claims
