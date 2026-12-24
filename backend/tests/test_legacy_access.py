"""Доступ за подписку: подписчик канала курса получает права тарифа по /start.

Оплата при этом не создаётся: это выдача по обещанию за прошлые продажи,
и продажами в аналитике она быть не должна.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import (
    Chat,
    ChatMemberLeft,
    ChatMemberMember,
    ChatMemberOwner,
    Message,
    Update,
    User,
)
from sqlalchemy import func, select

from app.models import BotUser, Entitlement, Payment, Tariff

MASTER = 90001
TOKEN = "42:AAHtest-token-for-tests-only-not-real"

LEGACY_CHANNEL_ID = -1001234567890
CHANNEL_ID = -100555000
CHANNEL_FEATURE = f"channel:{CHANNEL_ID}"
TARIFF_CODE = "first_course"


# ---------------------------------------------------------------------------
#  Поддельный Telegram
# ---------------------------------------------------------------------------


class FakeBot(Bot):
    """Бот без сети: ответы подделываются, get_chat_member — по сценарию теста.

    member_status: "member"/"creator" — человек в канале; "left" — был и
    вышел; None — Telegram отвечает ошибкой (нет такого участника).
    """

    def __init__(self, member_status: str | None = "member") -> None:
        super().__init__(token=TOKEN)
        self.calls: list = []
        self.member_status = member_status
        self.member_checks = 0

    async def __call__(self, method, request_timeout=None):  # type: ignore[override]
        self.calls.append(method)

        if isinstance(method, (SendMessage, EditMessageText)):
            return Message(
                message_id=len(self.calls) + 1000,
                date=datetime.now(timezone.utc),
                chat=Chat(id=MASTER, type="private"),
                from_user=User(id=42, is_bot=True, first_name="bot"),
                text=getattr(method, "text", ""),
            )
        return True

    async def get_chat_member(self, chat_id: int, user_id: int):
        self.member_checks += 1
        assert chat_id == LEGACY_CHANNEL_ID
        user = User(id=user_id, is_bot=False, first_name="Мастер")
        if self.member_status is None:
            raise RuntimeError("user not found")
        if self.member_status == "member":
            return ChatMemberMember(user=user, status="member")
        if self.member_status == "creator":
            return ChatMemberOwner(user=user, status="creator", is_anonymous=False)
        return ChatMemberLeft(user=user, status="left")

    # --- что бот сказал человеку ------------------------------------------

    @property
    def texts(self) -> list[str]:
        return [
            method.text
            for method in self.calls
            if isinstance(method, (SendMessage, EditMessageText))
        ]

    @property
    def last_text(self) -> str:
        return self.texts[-1] if self.texts else ""

    @property
    def last_buttons(self) -> list[str]:
        for method in reversed(self.calls):
            markup = getattr(method, "reply_markup", None)
            if markup is not None:
                return [
                    button.callback_data or button.url or ""
                    for row in markup.inline_keyboard
                    for button in row
                ]
        return []

    @property
    def alerts(self) -> list[str]:
        return [
            method.text or ""
            for method in self.calls
            if isinstance(method, AnswerCallbackQuery)
        ]


@pytest.fixture
async def bot() -> FakeBot:
    fake = FakeBot()
    yield fake
    await fake.session.close()


@pytest.fixture
async def dispatcher(_dispatcher, bot):
    context = _dispatcher.fsm.get_context(bot, chat_id=MASTER, user_id=MASTER)
    await context.clear()
    yield _dispatcher
    await context.clear()


# ---------------------------------------------------------------------------
#  Апдейты
# ---------------------------------------------------------------------------

_counter = [0]


def _next_id() -> int:
    _counter[0] += 1
    return _counter[0]


def _user() -> User:
    return User(id=MASTER, is_bot=False, first_name="Мастер", username="master")


def _message(text: str) -> Message:
    return Message(
        message_id=_next_id(),
        date=datetime.now(timezone.utc),
        chat=Chat(id=MASTER, type="private"),
        from_user=_user(),
        text=text,
    )


def incoming(text: str) -> Update:
    return Update(update_id=_next_id(), message=_message(text))


# ---------------------------------------------------------------------------
#  Данные
# ---------------------------------------------------------------------------


async def _tariff(session, **kwargs) -> Tariff:
    defaults = dict(
        code=TARIFF_CODE,
        title="Первый курс",
        price=Decimal("1990"),
        grants=[CHANNEL_FEATURE],
        is_active=True,
        sort_order=1,
    )
    tariff = Tariff(**{**defaults, **kwargs})
    session.add(tariff)
    await session.commit()
    return tariff


async def _enable(session, tariff_code: str = TARIFF_CODE) -> None:
    from app.services import settings_service

    await settings_service.set_value(session, "legacy_access_enabled", "1")
    await settings_service.set_value(session, "legacy_access_tariff", tariff_code)
    await settings_service.set_value(session, "legacy_access_channel_id", str(LEGACY_CHANNEL_ID))
    await session.commit()


async def _entitlement_count(session) -> int:
    return await session.scalar(select(func.count(Entitlement.id)))


# ============================================================================
#  Выдача
# ============================================================================


async def test_member_of_channel_gets_access_without_payment(
    session, dispatcher, bot
):
    await _tariff(session)
    await _enable(session)

    await dispatcher.feed_update(bot, incoming("/start"))

    rows = (await session.scalars(select(Entitlement))).all()
    assert [row.feature for row in rows] == [CHANNEL_FEATURE]
    assert rows[0].payment_id is None  # не оплата: в аналитике продаж не будет
    assert (await session.scalars(select(Payment))).all() == []
    assert "доступ «Первый курс» открыт" in bot.last_text


async def test_channel_owner_gets_access(session, dispatcher):
    bot = FakeBot(member_status="creator")
    await _tariff(session)
    await _enable(session)

    await dispatcher.feed_update(bot, incoming("/start"))

    assert await _entitlement_count(session) == 1
    await bot.session.close()


async def test_not_member_gets_usual_tariff_screen(session, dispatcher, bot):
    bot.member_status = "left"
    await _tariff(session)
    await _enable(session)

    await dispatcher.feed_update(bot, incoming("/start"))

    assert await _entitlement_count(session) == 0
    assert "buy:first_course" in bot.last_buttons


async def test_telegram_error_means_no_access(session, dispatcher, bot):
    """Отказ Telegram (нет прав, не участник) — обычный экран, без падения."""
    bot.member_status = None
    await _tariff(session)
    await _enable(session)

    await dispatcher.feed_update(bot, incoming("/start"))

    assert await _entitlement_count(session) == 0
    assert "buy:first_course" in bot.last_buttons


async def test_disabled_setting_never_asks_telegram(session, dispatcher, bot):
    """Выключенный тумблер: даже участнику канала ничего не выдаём,
    и к Telegram не обращаемся."""
    await _tariff(session)  # настройки не включали

    await dispatcher.feed_update(bot, incoming("/start"))

    assert bot.member_checks == 0
    assert await _entitlement_count(session) == 0
    assert "buy:first_course" in bot.last_buttons


async def test_unknown_tariff_code_does_nothing(session, dispatcher, bot):
    await _tariff(session)
    await _enable(session, tariff_code="нет_такого")

    await dispatcher.feed_update(bot, incoming("/start"))

    assert bot.member_checks == 0
    assert await _entitlement_count(session) == 0


async def test_second_start_does_not_duplicate(session, dispatcher, bot):
    """Повторный /start: право уже есть — экран доступов не дублируется
    и в базе по-прежнему одна строка."""
    await _tariff(session)
    await _enable(session)

    await dispatcher.feed_update(bot, incoming("/start"))
    await dispatcher.feed_update(bot, incoming("/start"))

    assert await _entitlement_count(session) == 1


async def test_bought_access_is_not_shown_as_new_grant(session, dispatcher, bot):
    """Человек уже купил доступ раньше: повторной «выдачи» и экрана
    «доступ открыт» быть не должно — обычный экран тарифов."""
    await _tariff(session)
    await _enable(session)
    session.add(BotUser(id=MASTER, first_name="Мастер"))
    session.add(Entitlement(user_id=MASTER, feature=CHANNEL_FEATURE))
    await session.commit()

    await dispatcher.feed_update(bot, incoming("/start"))

    assert await _entitlement_count(session) == 1
    assert "buy:first_course" in bot.last_buttons


async def test_menu_also_grants(session, dispatcher, bot):
    """/menu — вторая точка входа: работает так же, как /start."""
    await _tariff(session)
    await _enable(session)

    await dispatcher.feed_update(bot, incoming("/menu"))

    assert await _entitlement_count(session) == 1


async def test_revoked_access_is_not_restored_by_channel_membership(session, dispatcher, bot):
    from app.services import entitlements

    await _tariff(session)
    await _enable(session)
    await dispatcher.feed_update(bot, incoming("/start"))
    await entitlements.revoke(session, MASTER, CHANNEL_FEATURE, reason="возврат")
    await session.commit()
    await dispatcher.feed_update(bot, incoming("/menu"))
    assert not await entitlements.has(session, MASTER, CHANNEL_FEATURE)
    assert await _entitlement_count(session) == 1


async def test_inactive_tariff_does_not_grant(session, dispatcher, bot):
    await _tariff(session, is_active=False)
    await _enable(session)
    await dispatcher.feed_update(bot, incoming("/start"))
    assert await _entitlement_count(session) == 0
    assert bot.member_checks == 0


async def test_channel_membership_grants_everything_in_selected_tariff(session, dispatcher, bot):
    await _tariff(session, grants=[CHANNEL_FEATURE, "file:1"])
    await _enable(session)
    await dispatcher.feed_update(bot, incoming("/start"))
    features = set((await session.scalars(select(Entitlement.feature))).all())
    assert features == {CHANNEL_FEATURE, "file:1"}
    assert (await session.scalars(select(Payment))).all() == []


async def test_only_designated_channel_is_checked_even_without_channel_in_tariff(session, dispatcher, bot):
    await _tariff(session, grants=["file:1"])
    await _enable(session)
    await dispatcher.feed_update(bot, incoming("/start"))
    assert bot.member_checks == 1
    assert set((await session.scalars(select(Entitlement.feature))).all()) == {"file:1"}


async def test_tariff_channel_membership_is_not_enough(session, dispatcher, bot):
    # FakeBot подтверждает запрос только к LEGACY_CHANNEL_ID. В нём пользователь не состоит.
    bot.member_status = "left"
    await _tariff(session)
    await _enable(session)
    await dispatcher.feed_update(bot, incoming("/start"))
    assert bot.member_checks == 1
    assert await _entitlement_count(session) == 0


@pytest.mark.parametrize("channel", ["", "not-a-channel", "-123", "0"])
async def test_invalid_source_channel_never_falls_back_to_tariff(session, dispatcher, bot, channel):
    from app.services import settings_service

    await _tariff(session)
    await _enable(session)
    await settings_service.set_value(session, "legacy_access_channel_id", channel)
    await session.commit()
    await dispatcher.feed_update(bot, incoming("/start"))
    assert bot.member_checks == 0
    assert await _entitlement_count(session) == 0


@pytest.mark.parametrize("channel", ["1234567890", "-1001234567890"])
async def test_source_channel_id_supports_link_and_bot_api_formats(session, dispatcher, bot, channel):
    from app.services import settings_service

    await _tariff(session)
    await _enable(session)
    await settings_service.set_value(session, "legacy_access_channel_id", channel)
    await session.commit()
    await dispatcher.feed_update(bot, incoming("/start"))
    assert bot.member_checks == 1
    assert await _entitlement_count(session) == 1
