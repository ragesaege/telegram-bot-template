"""Закрытый канал: права бота, пересланная ссылка, выдача и повтор."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import ApproveChatJoinRequest, DeclineChatJoinRequest, SendMessage
from sqlalchemy import select

from app.enums import ChannelMemberStatus
from app.models import ChannelMember
from app.services import channels, entitlements
from tests.test_bot_flow import MASTER, FakeBot, bot, dispatcher  # noqa: F401
from tests.test_payments_db import _user
from tests.test_reliability import CHAT, _bad, _channel, _fail_on, factory, told  # noqa: F401


def _request(user_id: int, chat_id: int = CHAT):
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=user_id, first_name="Чужой"),
        user_chat_id=user_id,
    )


async def test_stranger_with_forwarded_link_is_declined(session, bot):  # noqa: F811
    """Бота он не открывал: ссылку переслал покупатель."""
    await _channel(session)
    await session.commit()
    await channels.decide(session, bot, _request(555))
    await session.commit()
    assert not [c for c in bot.calls if isinstance(c, ApproveChatJoinRequest)]
    assert [c.user_id for c in bot.calls if isinstance(c, DeclineChatJoinRequest)] == [555]


async def test_absent_request_is_not_membership(session, bot, monkeypatch):  # noqa: F811
    """Заплатил, но заявку не подавал: в канале его ещё нет."""
    await _channel(session)
    user = await _user(session, MASTER)
    await entitlements.grant(session, user.id, f"channel:{CHAT}")
    await session.commit()
    _fail_on(monkeypatch, bot, ApproveChatJoinRequest, _bad("Bad Request: HIDE_REQUESTER_MISSING"))
    assert await channels.approve_pending(session, bot, user.id) == 0
    row = await session.scalar(select(ChannelMember))
    assert row is None or row.status is not ChannelMemberStatus.approved


# ---------------------------------------------------------------------------
#  Права бота
# ---------------------------------------------------------------------------


def _me(status="administrator", **rights):
    return SimpleNamespace(
        status=status, can_invite_users=rights.get("invite", True), can_restrict_members=rights.get("ban", True)
    )


def _telegram(monkeypatch, *, me=None, username=None, edit=None):
    """Ответы Telegram на проверку канала."""
    from aiogram.methods import CreateChatInviteLink, EditChatInviteLink, GetChat, GetChatMember

    original = FakeBot.__call__

    async def call(self, method, request_timeout=None):
        self.calls.append(method)
        if isinstance(method, GetChat):
            return SimpleNamespace(id=CHAT, title="Уроки", username=username, type="channel")
        if isinstance(method, GetChatMember):
            if isinstance(me, Exception):
                raise me
            return me or _me()
        if isinstance(method, EditChatInviteLink) and edit:
            raise TelegramBadRequest(method=method, message=edit)
        if isinstance(method, CreateChatInviteLink):
            return SimpleNamespace(invite_link="https://t.me/+new")
        self.calls.pop()
        return await original(self, method, request_timeout)

    monkeypatch.setattr(FakeBot, "__call__", call)


@pytest.mark.parametrize(
    ("me", "username", "words", "tone"),
    [
        (_me(), None, None, None),
        (_me("creator", invite=False), None, None, None),
        (_me(invite=False), None, "Добавление подписчиков", "danger"),
        (_me(ban=False), None, "удалять", "warn"),
        (_me("member"), None, "не администратор", "danger"),
        (_me("left"), None, "не администратор", "danger"),
        (_me(), "open_channel", "открытый", "warn"),
    ],
)
async def test_check_names_the_missing_right(session, bot, monkeypatch, me, username, words, tone):  # noqa: F811
    channel = await _channel(session)
    _telegram(monkeypatch, me=me, username=username)
    await channels.check(bot, session, channel)
    problem = channels.problem_of(channel)
    assert (problem is None) if words is None else (words in problem[0] and problem[2] == tone)
    assert channel.checked_at is not None


async def test_check_replaces_foreign_link(session, bot, monkeypatch):  # noqa: F811
    channel = await _channel(session)
    _telegram(monkeypatch, edit="Bad Request: INVITE_HASH_INVALID")
    await channels.check(bot, session, channel)
    assert channel.invite_url == "https://t.me/+new"


async def test_check_during_outage_changes_nothing(session, bot, monkeypatch):  # noqa: F811
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import GetChat

    channel = await _channel(session)
    _fail_on(monkeypatch, bot, GetChat, lambda m: TelegramNetworkError(method=m, message="обрыв"))
    with pytest.raises(channels.CheckFailed):
        await channels.check(bot, session, channel)
    assert channel.bot_is_admin and channel.invite_url


async def test_owner_is_told_which_right_is_missing(session, bot, told):  # noqa: F811
    from app.bot.handlers.channel import bot_rights_changed

    event = SimpleNamespace(
        bot=bot, new_chat_member=_me(invite=False),
        chat=SimpleNamespace(id=CHAT, title="Уроки <1>", username=None, type="channel"),
    )
    await bot_rights_changed(event, session)
    assert "Уроки &lt;1&gt;" in told[0] and "Добавление подписчиков" in told[0]
    channel = await channels.get_by_chat_id(session, CHAT)
    assert channel.missing_rights == ["invite"] and not channel.invite_url
    with pytest.raises(ValueError, match="Добавление подписчиков"):
        await channels.set_active(session, channel, True)


# ---------------------------------------------------------------------------
#  Пересланная ссылка
# ---------------------------------------------------------------------------


async def test_stranger_hears_why_before_the_refusal(session, bot):  # noqa: F811
    """Незнакомому боту можно писать, только пока заявка не обработана."""
    await _channel(session)
    await session.commit()
    await channels.decide(session, bot, _request(555))
    kinds = [type(c) for c in bot.calls if isinstance(c, (SendMessage, DeclineChatJoinRequest))]
    assert kinds == [SendMessage, DeclineChatJoinRequest]
    assert "«Уроки»" in bot.last_text


async def test_buyer_enters_by_the_same_link(session, bot):  # noqa: F811
    await _channel(session)
    user = await _user(session, MASTER)
    await entitlements.grant(session, user.id, f"channel:{CHAT}")
    await session.commit()
    assert await channels.decide(session, bot, _request(user.id)) == "одобрена"
    assert await channels.decide(session, bot, _request(777)) == "отклонена: не оплачено"
    assert [c.user_id for c in bot.calls if isinstance(c, ApproveChatJoinRequest)] == [user.id]


# ---------------------------------------------------------------------------
#  Выдача и повтор
# ---------------------------------------------------------------------------


async def _paid(session, **channel):
    from app.enums import JobStatus, JobType
    from app.models import Job
    from tests.test_payments_db import _payment, _tariff

    row = await _channel(session)
    for name, value in channel.items():
        setattr(row, name, value)
    user = await _user(session, MASTER)
    tariff = await _tariff(session, code="full", grants=[f"channel:{CHAT}"])
    payment = await _payment(session, user, tariff)
    await entitlements.grant(session, user.id, f"channel:{CHAT}")
    from app.services.settings_service import now_local

    payment.granted_at = now_local()
    for kind in (JobType.notify_payment, JobType.channel_invite):
        session.add(Job(type=kind, status=JobStatus.queued,
                        payload={"payment_id": payment.id, "user_id": user.id}))
    await session.commit()
    return row, user


async def _drain(factory, bot):  # noqa: F811
    from app.services import jobs
    from app.services.sender import Sender

    while await jobs.run_once(factory, bot, Sender(bot, rate_per_second=1000)):
        pass


async def test_link_comes_once_after_payment(session, factory, bot, monkeypatch):  # noqa: F811
    await _paid(session)
    _fail_on(monkeypatch, bot, ApproveChatJoinRequest, _bad("Bad Request: HIDE_REQUESTER_MISSING"))
    await _drain(factory, bot)
    assert sum("https://t.me/+a" in str(getattr(c, "reply_markup", "")) for c in bot.calls) == 1


async def test_promised_link_arrives_when_channel_is_ready(session, factory, bot, monkeypatch, told):  # noqa: F811
    channel, user = await _paid(session, is_active=False)
    _fail_on(monkeypatch, bot, ApproveChatJoinRequest, _bad("Bad Request: HIDE_REQUESTER_MISSING"))
    await _drain(factory, bot)
    assert "канал не готов" in told[0]
    assert "https://t.me/+a" not in str(bot.calls)

    await channels.set_active(session, channel, True)
    await session.commit()
    await _drain(factory, bot)
    assert "https://t.me/+a" in bot.last_buttons

    # Выключили и включили снова: второй раз не пишем
    said = len(bot.texts)
    await channels.set_active(session, channel, False)
    await channels.set_active(session, channel, True)
    await session.commit()
    await _drain(factory, bot)
    assert len(bot.texts) == said


async def test_failed_delivery_is_shown_and_retried(client, session, factory, bot, monkeypatch):  # noqa: F811
    from app.models import Payment
    from tests.test_panel import PANEL, _login

    await _login(client, session)
    await _paid(session)
    with monkeypatch.context() as broken:
        _fail_on(broken, bot, SendMessage, _bad("Bad Request: not enough rights"))
        _fail_on(broken, bot, ApproveChatJoinRequest, _bad("Bad Request: not enough rights"))
        await _drain(factory, bot)
    items = (await client.get("/api/channels", headers=PANEL)).json()["undelivered"]
    assert len(items) == 2 and "прав" in items[0]["reason"]
    card = (await client.get(f"/api/users/{MASTER}", headers=PANEL)).json()
    assert len(card["undelivered"]) == 2

    for item in items:
        done = await client.post(f"/api/channels/undelivered/{item['id']}/retry", headers=PANEL)
        assert done.status_code == 200
    await _drain(factory, bot)
    assert "https://t.me/+a" in str(bot.calls)
    assert (await client.get("/api/channels", headers=PANEL)).json()["undelivered"] == []
    # Платёж остался один
    assert len((await session.scalars(select(Payment))).all()) == 1
    gone = await client.post(f"/api/channels/undelivered/{items[0]['id']}/retry", headers=PANEL)
    assert gone.status_code == 404


async def test_repaired_channel_calls_those_who_paid(session, factory, bot, monkeypatch, told):  # noqa: F811
    """Боту вернули права: заплатившему, кого не впустили, ссылка приходит сама."""
    channel, user = await _paid(session, bot_is_admin=False, invite_url=None)
    _fail_on(monkeypatch, bot, ApproveChatJoinRequest, _bad("Bad Request: HIDE_REQUESTER_MISSING"))
    await _drain(factory, bot)
    assert "t.me/+" not in str(bot.calls)

    with monkeypatch.context() as online:
        _telegram(online)
        await channels.check(bot, session, channel)
    await session.commit()
    await _drain(factory, bot)
    assert "https://t.me/+new" in bot.last_buttons

    # Проверка исправного канала никому не пишет
    said = len(bot.texts)
    with monkeypatch.context() as online:
        _telegram(online)
        await channels.check(bot, session, channel)
    await session.commit()
    await _drain(factory, bot)
    assert len(bot.texts) == said
