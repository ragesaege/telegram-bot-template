"""Ключи подключений, первый вход и смена бота.

Telegram здесь подменён: настоящих токенов и запросов в сеть нет.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from app import crypto, logs
from app.admin_auth import config as auth_config
from app.admin_auth import oidc
from app.admin_auth import service as auth
from app.admin_auth.models import AdminAccount, AdminRole, AdminSession
from app.config import settings
from app.models import AppSetting, BotMedia, Channel, IntegrationSecret
from app.services import bot_connection, first_run, runtime
from app.services.bot_connection import BotInfo, ConnectionProblem
from tests.test_panel import PANEL, _login

pytestmark = pytest.mark.anyio

FIRST = "1111111111:AAHfirst-token-for-tests-only-not-real1"
SECOND = "2222222222:AAHsecond-token-for-tests-only-not-rea2"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """Свой ключ шифрования и нетронутые настройки после каждого теста."""
    from app.admin_auth import ratelimit

    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    monkeypatch.setattr(settings, "secrets_key_file", "")
    monkeypatch.setitem(runtime._base, "bot_token", "")
    before = {name: getattr(settings, name) for name in (*runtime.FIELDS, "owner_ids_raw")}
    settings.bot_token = ""
    ratelimit._hits.clear()
    yield
    for name, value in before.items():
        setattr(settings, name, value)
    runtime.problems.clear()
    ratelimit._hits.clear()


@pytest.fixture
def telegram(monkeypatch):
    """Telegram, который знает два токена."""
    state = {"webhook": "", "down": False, "released": []}

    async def probe(token, api_url=None):
        if state["down"]:
            raise ConnectionProblem("Сервер не смог связаться с Telegram")
        known = {FIRST: ("first_bot", 1111111111), SECOND: ("second_bot", 2222222222)}
        if token not in known:
            raise ConnectionProblem("Telegram не принял токен")
        name, number = known[token]
        return BotInfo(number, name.title(), name, state["webhook"])

    async def release(token, api_url=None):
        state["released"].append(token)

    monkeypatch.setattr(bot_connection, "probe", probe)
    monkeypatch.setattr(bot_connection, "release", release)
    return state


# ---------------------------------------------------------------------------
#  Шифрование
# ---------------------------------------------------------------------------


def test_cipher_hides_value_and_notices_tampering():
    sealed = crypto.encrypt("bot_token", FIRST)
    assert FIRST not in sealed and FIRST.split(":")[1] not in sealed
    assert crypto.decrypt("bot_token", sealed) == FIRST
    # Одно и то же значение каждый раз шифруется по-разному
    assert crypto.encrypt("bot_token", FIRST) != sealed
    # Переставить запись на место другого поля нельзя
    with pytest.raises(crypto.SecretsError):
        crypto.decrypt("yookassa_secret_key", sealed)
    broken = sealed[:-6] + ("A" if sealed[-6] != "A" else "B") + sealed[-5:]
    with pytest.raises(crypto.SecretsError):
        crypto.decrypt("bot_token", broken)


def test_key_can_be_replaced_without_losing_data(monkeypatch):
    old = settings.secrets_key
    sealed = crypto.encrypt("bot_token", FIRST)
    fresh = crypto.new_key_line()
    monkeypatch.setattr(settings, "secrets_key", f"{fresh}\n{old}")
    assert crypto.decrypt("bot_token", sealed) == FIRST
    assert not crypto.is_current(sealed)
    assert crypto.is_current(crypto.encrypt("bot_token", FIRST))
    # Чужая установка со своим ключом ничего не прочтёт
    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    with pytest.raises(crypto.SecretsError):
        crypto.decrypt("bot_token", sealed)


def test_mask_shows_only_the_tail():
    assert crypto.mask(FIRST) == "••••eal1"
    assert crypto.mask("short") == "••••"
    assert crypto.mask("") == ""


def test_journal_has_no_secrets(monkeypatch):
    monkeypatch.setattr(settings, "prodamus_secret_key", "prodamus-secret-value")
    record = logging.LogRecord(
        "x", logging.ERROR, "f", 1,
        "https://api.telegram.org/bot%s/getMe и prodamus-secret-value", (FIRST,), None,
    )
    line = logs._Redacting("%(message)s").format(record)
    assert "AAHfirst" not in line and "prodamus-secret-value" not in line


# ---------------------------------------------------------------------------
#  Вход
# ---------------------------------------------------------------------------


async def _telegram_returns(client, monkeypatch, telegram_id):
    async def finish(session, *, code, state):
        return {"id": telegram_id, "name": "Анна", "preferred_username": "anna"}

    monkeypatch.setattr(oidc, "finish", finish)
    monkeypatch.setattr(oidc, "telegram_id", lambda claims: claims["id"])
    return await client.get("/api/auth/oidc/callback?code=c&state=s", follow_redirects=False)


async def test_first_owner_is_the_id_from_server(client, session, monkeypatch):
    """Ученик назвал свой ID при установке: он входит владельцем, а
    посторонний, открывший панель первым, не входит никак."""
    monkeypatch.setattr(settings, "owner_ids_raw", "700")
    refused = await _telegram_returns(client, monkeypatch, 701)
    assert "login_error" in refused.headers["location"]
    assert (await client.get("/api/auth/me")).status_code == 401
    assert await session.scalar(select(func.count()).select_from(AdminAccount)) == 0

    entered = await _telegram_returns(client, monkeypatch, 700)
    assert entered.headers["location"] == "/"
    assert (await client.get("/api/auth/me")).json()["role"] == "owner"


async def test_nobody_is_owner_without_id_on_server(client, session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids_raw", "")
    await _telegram_returns(client, monkeypatch, 700)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_first_run_opens_only_bot_and_login(client, session, telegram, monkeypatch):
    """Сразу после установки бота подключают без входа. Остальное закрыто."""
    monkeypatch.setattr(auth_config, "PANEL_URL", "https://p.example.ru")
    monkeypatch.setattr(settings, "owner_ids_raw", "700")
    bot, secret = {"token": FIRST}, {"secret": "Abcdefgh12345678_x"}
    assert (await client.get("/api/auth/options")).json()["setup"] is False
    assert (await client.get("/api/integrations")).status_code == 401
    assert (await client.post("/api/integrations/bot", json=bot, headers=PANEL)).status_code == 401

    await first_run.open_for_owner(session)
    await session.commit()
    options = (await client.get("/api/auth/options")).json()
    assert options["setup"] is True and options["telegram"] is False
    assert (await client.post("/api/integrations/bot", json=bot)).status_code == 403  # не из панели
    assert (await client.post("/api/integrations/bot", json=bot, headers=PANEL)).status_code == 200
    assert (await client.post("/api/integrations/login", json=secret, headers=PANEL)).status_code == 200
    seen = await client.get("/api/integrations")
    assert seen.json()["login"]["ready"] is True and FIRST not in seen.text
    assert (await client.get("/api/auth/options")).json()["telegram"] is True

    # Через чужой переходник ушёл бы токен, а остальное и вовсе не про вход
    relay = await client.post("/api/integrations/relay", json={"url": "https://a.b.ru"}, headers=PANEL)
    assert relay.status_code == 401
    for path in ("/api/integrations/payments", "/api/integrations/ai", "/api/users", "/api/onboarding"):
        assert (await client.get(path)).status_code == 401

    # Посторонний не войдёт и сейчас, а вход владельца вкладку закрывает
    await _telegram_returns(client, monkeypatch, 701)
    assert (await client.get("/api/auth/options")).json()["setup"] is True
    await _telegram_returns(client, monkeypatch, 700)
    assert (await client.get("/api/integrations")).status_code == 200
    client.cookies.clear()
    assert (await client.get("/api/integrations")).status_code == 401
    assert await first_run.was_login(session)


async def test_first_run_ends_by_itself_and_limits_attempts(client, session, telegram):
    await first_run.open_for_owner(session)
    await session.commit()
    wrong = {"token": "12345:zzz"}
    codes = [
        (await client.post("/api/integrations/bot", json=wrong, headers=PANEL)).status_code
        for _ in range(auth_config.LOGIN_ATTEMPTS + 1)
    ]
    assert codes == [400] * auth_config.LOGIN_ATTEMPTS + [429]
    assert await session.scalar(select(func.count()).select_from(IntegrationSecret)) == 0

    past = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    await session.execute(update(AppSetting).where(AppSetting.key == first_run.KEY).values(value=past))
    await session.commit()
    assert (await client.get("/api/integrations")).status_code == 401


async def test_administrator_does_not_see_keys(client, session):
    await _login(client, session, role=AdminRole.admin)
    await first_run.open_for_owner(session)
    await session.commit()
    assert (await client.get("/api/integrations")).status_code == 403


async def test_invite_does_not_demote_owner(session):
    owner = AdminAccount(role=AdminRole.owner, telegram_id=11)
    session.add(owner)
    await session.commit()
    link = await auth.create_invite(session, AdminRole.viewer, actor=await auth.resolve(session, 11))
    token = link.split(auth.INVITE_PREFIX, 1)[1]
    with pytest.raises(auth.AccessError):
        await auth.accept_invite(session, token, telegram_id=11, name="", nick=None)
    assert owner.role == AdminRole.owner


async def test_disabled_person_is_signed_out(client, session):
    await _login(client, session, role=AdminRole.admin)
    await session.execute(update(AdminAccount).values(is_active=False))
    await session.commit()
    assert (await client.get("/api/auth/me")).status_code == 401
    assert await session.scalar(select(AdminSession.revoked_at)) is not None


# ---------------------------------------------------------------------------
#  Подключение бота
# ---------------------------------------------------------------------------


async def test_token_is_checked_then_stored_encrypted(client, session, telegram):
    await _login(client, session)
    wrong = await client.post("/api/integrations/bot", json={"token": "12345:zzz"}, headers=PANEL)
    assert wrong.status_code == 400
    assert await session.scalar(select(func.count()).select_from(IntegrationSecret)) == 0

    done = await client.post("/api/integrations/bot", json={"token": f" {FIRST}\n"}, headers=PANEL)
    assert done.status_code == 200, done.text
    assert settings.bot_token == FIRST and settings.bot_username == "first_bot"

    stored = (await session.scalars(select(IntegrationSecret.value))).all()
    assert stored and not any("AAHfirst" in value for value in stored)

    page = await client.get("/api/integrations")
    assert "AAHfirst" not in page.text
    bot = page.json()["bot"]
    assert (bot["connected"], bot["username"], bot["token_mask"]) == (True, "first_bot", "••••eal1")
    # Токен сохранён, но процесс бота ещё не отметился: «работает» говорить рано
    assert bot["running"] is False


async def test_running_means_running_with_this_token(client, session, telegram):
    await _login(client, session)
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    await runtime.set_status(
        session, bot_connection.ALIVE, ok=True, data={"fingerprint": runtime.bot_fingerprint()}
    )
    await session.commit()
    assert (await client.get("/api/integrations")).json()["bot"]["running"] is True

    await runtime.set_status(session, bot_connection.ALIVE, ok=True, data={"fingerprint": "old"})
    await session.commit()
    assert (await client.get("/api/integrations")).json()["bot"]["running"] is False


async def test_other_bot_needs_confirmation(client, session, telegram):
    await _login(client, session)
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    await runtime.save(session, telegram_login_client_secret="login-secret-of-first")
    session.add_all([
        BotMedia(kind="photo", filename="a.png", data=b"1", file_id="from-first"),
        Channel(chat_id=-1001, title="К", bot_is_admin=True, invite_url="https://t.me/+a"),
    ])
    await session.commit()

    asked = (await client.post("/api/integrations/bot", json={"token": SECOND}, headers=PANEL)).json()
    assert asked["needs_confirm"] and "first_bot" in asked["warnings"][0]
    assert settings.bot_token == FIRST

    await client.post(
        "/api/integrations/bot", json={"token": SECOND, "confirm": True}, headers=PANEL
    )
    assert settings.bot_username == "second_bot"
    assert settings.telegram_login_client_secret == ""
    assert telegram["released"] == [FIRST]
    assert await session.scalar(select(BotMedia.file_id)) is None
    channel = await session.scalar(select(Channel).execution_options(populate_existing=True))
    assert (channel.bot_is_admin, channel.invite_url) == (False, None)


async def test_bot_used_elsewhere_is_noticed(client, session, telegram):
    telegram["webhook"] = "https://other.example.ru/hook"
    await _login(client, session)
    asked = (await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)).json()
    assert asked["needs_confirm"] and "другой программе" in asked["warnings"][0]
    assert settings.bot_token == ""


async def test_failed_replacement_keeps_working_bot(client, session, telegram):
    await _login(client, session)
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    telegram["down"] = True
    failed = await client.post(
        "/api/integrations/bot", json={"token": SECOND, "confirm": True}, headers=PANEL
    )
    assert failed.status_code == 400
    relay = await client.post(
        "/api/integrations/relay", json={"url": "https://a.workers.dev"}, headers=PANEL
    )
    assert relay.status_code == 400
    await runtime.load(session)
    assert settings.bot_token == FIRST and settings.telegram_api_url == ""


async def test_only_owner_sees_connections(client, session):
    await _login(client, session, role=AdminRole.admin)
    assert (await client.get("/api/integrations")).status_code == 403


async def test_nothing_is_saved_without_encryption_key(client, session, telegram, monkeypatch):
    monkeypatch.setattr(settings, "secrets_key", "")
    await _login(client, session)
    answer = await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    assert answer.status_code == 500
    assert await session.scalar(select(func.count()).select_from(IntegrationSecret)) == 0


async def test_foreign_key_is_explained_not_crashed(client, session, telegram, monkeypatch):
    await _login(client, session)
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    page = (await client.get("/api/integrations")).json()
    assert page["bot"]["connected"] is False
    assert "Введите его заново" in page["bot"]["problem"]


async def test_login_secret_is_not_confused_with_token(client, session, telegram):
    await _login(client, session)
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    wrong = await client.post("/api/integrations/login", json={"secret": FIRST}, headers=PANEL)
    assert wrong.status_code == 400 and "токен" in wrong.json()["detail"]
    good = await client.post(
        "/api/integrations/login", json={"secret": "Abcdefgh12345678_x"}, headers=PANEL
    )
    assert good.status_code == 200
    assert auth_config.oidc_client_secret() == "Abcdefgh12345678_x"


async def test_qr_code_is_drawn(client, session, telegram):
    await _login(client, session)
    await client.post("/api/integrations/bot", json={"token": FIRST}, headers=PANEL)
    picture = await client.get("/api/sources/vk/qr.svg", headers=PANEL)
    assert picture.status_code == 200 and "<svg" in picture.text
