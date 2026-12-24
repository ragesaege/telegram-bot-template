"""Сценарии бота целиком: от /start до ссылки на оплату.

Апдейты скармливаются настоящему диспетчеру — с настоящими роутерами,
фильтрами, middleware и состояниями диалога. Подменён только транспорт
к Telegram: вместо сети запросы складываются в список. Так проверяется
то, что ломается на самом деле, — порядок роутеров, фильтр состояния,
снятие диалога командой, — а не отдельно взятая функция.

"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from sqlalchemy import select

from app.config import settings
from app.models import BotUser, Entitlement, Payment, Tariff
from app.services import yookassa_api

MASTER = 90001
TOKEN = "42:AAHtest-token-for-tests-only-not-real"


# ---------------------------------------------------------------------------
#  Поддельный Telegram
# ---------------------------------------------------------------------------


class FakeBot(Bot):
    """Бот без сети: запросы записываются, ответы подделываются.

    Перехват стоит на самом низком уровне — на вызове метода API.
    Поэтому всё, что выше (повторы при обрыве связи, откат разметки,
    гашение «часиков»), работает ровно как в бою.
    """

    def __init__(self) -> None:
        super().__init__(token=TOKEN)
        self.calls: list = []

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


def _user(user_id: int = MASTER) -> User:
    return User(id=user_id, is_bot=False, first_name="Мастер", username="master")


def _message(text: str, user_id: int = MASTER, message_id: int | None = None, **extra) -> Message:
    return Message(
        message_id=message_id or _next_id(),
        date=datetime.now(timezone.utc),
        chat=Chat(id=user_id, type="private"),
        from_user=_user(user_id),
        text=text or None,
        **extra,
    )


def incoming(text: str, **extra) -> Update:
    return Update(update_id=_next_id(), message=_message(text, **extra))


def pressed(data: str, user_id: int = MASTER) -> Update:
    return Update(
        update_id=_next_id(),
        callback_query=CallbackQuery(
            id=str(_next_id()),
            from_user=_user(user_id),
            chat_instance="test",
            data=data,
            message=_message("экран", user_id),
        ),
    )


async def state_of(dispatcher, bot: FakeBot):
    context = dispatcher.fsm.get_context(bot, chat_id=MASTER, user_id=MASTER)
    return await context.get_state()


# ---------------------------------------------------------------------------
#  Данные
# ---------------------------------------------------------------------------


async def _tariff(session, **kwargs) -> Tariff:
    defaults = dict(
        code="full",
        title="Полный доступ",
        price=Decimal("2490"),
        grants=["file:1"],
        is_active=True,
        sort_order=1,
    )
    tariff = Tariff(**{**defaults, **kwargs})
    session.add(tariff)
    await session.commit()
    return tariff


async def buy(session, code: str = "full") -> Payment:
    """Счёт, как его создаёт страница оплаты (сама она — test_web_checkout)."""
    from app.services import payments, tariffs, users

    user, _is_new = await users.get_or_create_user(session, _user())
    payment = await payments.create(session, user, await tariffs.by_code(session, code))
    await session.commit()
    return payment


@pytest.fixture
def paid_yookassa(monkeypatch, offer):
    """ЮKassa, которая отвечает успехом и запоминает, что ей прислали."""
    captured: dict = {}

    calls: list[dict] = []
    captured["calls"] = calls

    async def fake_create_payment(**kwargs):
        captured.update(kwargs)
        calls.append(kwargs)
        # Идентификатор у каждого платежа свой — так отвечает и настоящая
        # ЮKassa, а у нас на это поле стоит уникальный индекс.
        return {
            "id": f"2d9a1b00-000f-5000-9000-1f0e0a0b{len(calls):04x}",
            "status": "pending",
            "confirmation": {"confirmation_url": "https://yoomoney.test/pay/1"},
        }

    monkeypatch.setattr(yookassa_api, "create_payment", fake_create_payment)
    monkeypatch.setattr(settings, "payment_provider", "yookassa")
    monkeypatch.setattr(settings, "yookassa_shop_id", "123456")
    monkeypatch.setattr(settings, "yookassa_secret_key", "test_secret")
    return captured


# ============================================================================
#  Вход
# ============================================================================


async def test_start_shows_tariffs(session, dispatcher, bot):
    await _tariff(session)

    await dispatcher.feed_update(bot, incoming("/start"))

    # Названия тарифов живут на кнопках, в тексте — приветствие из панели
    assert "buy:full" in bot.last_buttons

    user = await session.get(BotUser, MASTER)
    assert user is not None


# ============================================================================
#  Оплата
# ============================================================================


async def test_access_arrives_without_any_button(
    session, dispatcher, bot, paid_yookassa, monkeypatch
):
    """Человек оплатил и ничего не нажимает — доступ всё равно приходит.

    Это и есть замена кнопке «Я оплатил»: слежение за свежими счетами
    спрашивает у ЮKassa статус само. Проверяем именно выдачу права, а не
    то, что запрос ушёл: без права вся затея бессмысленна.
    """
    await _tariff(session)
    session.add(BotUser(id=MASTER, first_name="Мастер", email="buyer@example.ru"))
    await session.commit()

    await buy(session)
    payment = (await session.scalars(select(Payment))).one()

    # ЮKassa отвечает, что счёт оплачен
    async def fake_get_payment(payment_id: str):
        return {
            "id": payment_id,
            "status": "succeeded",
            "paid": True,
            "amount": {"value": "2490.00", "currency": "RUB"},
        }

    monkeypatch.setattr(yookassa_api, "get_payment", fake_get_payment)

    from app.services import payments as payments_service

    changed = await payments_service.recheck_pending(session, since_minutes=30)
    await session.commit()

    assert changed == 1
    await session.refresh(payment)
    assert payment.granted_at is not None

    granted = (await session.scalars(select(Entitlement))).all()
    assert {row.feature for row in granted} == {"file:1"}


async def test_receipt_reaches_the_buyer(session, dispatcher, bot, paid_yookassa):
    """Чек из «Моего налога» уходит покупателю в тот же чат.

    Продавец на НПД обязан вручить чек, а ЮKassa за самозанятых их
    больше не пробивает. Проверяем и отправку, и отметку: без отметки
    платёж навсегда остался бы в списке «чек не отправлен».
    """
    from app.enums import JobStatus, JobType, PaymentStatus
    from app.models import Job
    from app.services import jobs
    from app.services.sender import Sender

    await _tariff(session)
    await buy(session)

    payment = (await session.scalars(select(Payment))).one()
    payment.status = PaymentStatus.succeeded
    session.add(
        Job(
            type=JobType.send_receipt,
            status=JobStatus.queued,
            payload={"payment_id": payment.id, "url": "https://npd.nalog.ru/check/1"},
        )
    )
    await session.commit()

    # Задачу исполняет настоящий воркер: его же код работает в бою
    from app.db import session_factory

    assert await jobs.run_once(session_factory, bot, Sender(bot)) is True

    await session.refresh(payment)
    assert payment.receipt_sent_at is not None
    assert "https://npd.nalog.ru/check/1" in bot.last_text
    assert "Мой налог" in bot.last_text


async def test_menu_offers_only_what_is_not_owned(session, dispatcher, bot):
    """В меню предлагается докупить только то, чего нет целиком.

    У человека оплачен канал. «Дополнение» предложить можно, а «Полный
    доступ» нельзя: он включает канал, и это вторая оплата за то же
    самое. Такая покупка заканчивается возвратом денег, и правильно
    заканчивается.
    """
    await _tariff(session, code="course", title="Обучение", price=Decimal("2490"),
                  grants=["channel:-1001"], sort_order=1)
    await _tariff(session, code="extra", title="Дополнение", price=Decimal("1990"),
                  grants=["file:1"], sort_order=2)
    await _tariff(session, code="full", title="Полный доступ", price=Decimal("3490"),
                  grants=["channel:-1001", "file:1"], sort_order=3)

    session.add(BotUser(id=MASTER, first_name="Мастер"))
    session.add(Entitlement(user_id=MASTER, feature="channel:-1001"))
    await session.commit()

    await dispatcher.feed_update(bot, incoming("/menu"))

    offers = [b for b in bot.last_buttons if b.startswith("buy:")]
    assert offers == ["buy:extra"]
    assert "Можно добавить:" in bot.last_text


# ============================================================================
#  Группы
# ============================================================================


def _group_message(text: str, chat_type: str = "supergroup") -> Update:
    return Update(
        update_id=_next_id(),
        message=Message(
            message_id=_next_id(),
            date=datetime.now(timezone.utc),
            chat=Chat(id=-100777, type=chat_type, title="Группа курса"),
            from_user=_user(),
            text=text,
        ),
    )


async def test_bot_is_silent_in_groups(session, dispatcher, bot):
    """В группе бот не отвечает ни на текст, ни на команды."""
    await _tariff(session)

    for text in ("привет всем", "/start", "/menu", "/help", "сколько стоит?"):
        await dispatcher.feed_update(bot, _group_message(text))
        await dispatcher.feed_update(bot, _group_message(text, chat_type="group"))

    assert bot.calls == []


async def test_bot_still_answers_in_private(session, dispatcher, bot):
    """Запрет на группы не задел личку."""
    await _tariff(session)
    await dispatcher.feed_update(bot, incoming("/help"))
    assert bot.texts


async def test_bot_ignores_free_text_in_private(session, dispatcher, bot):
    """В личке бот отвечает только на команды, на слова — молчит."""
    await _tariff(session)
    for text in ("привет", "сколько стоит?", "спасибо"):
        await dispatcher.feed_update(bot, incoming(text))
    assert bot.texts == []


def test_tariff_buttons_fit_phone_width():
    """Кнопка тарифа влезает в телефон, и цена при обрезке не теряется."""
    from decimal import Decimal

    from app.bot.keyboards import BUTTON_LIMIT, _tariff_button

    short = Tariff(code="second", title="Второй курс с очень длинным названием",
                   button_title="Второй курс", price=Decimal("1990"), grants=["channel:-1002"])
    assert _tariff_button(short) == "Второй курс · 1990 ₽"

    # Короткого имени нет — режется полное, а цена остаётся
    long = Tariff(code="x", title="Очень длинное название курса про всё на свете",
                  price=Decimal("12490"), grants=["channel:-1001"])
    label = _tariff_button(long)
    assert len(label) <= BUTTON_LIMIT
    assert label.endswith("· 12490 ₽")
    # Копейки пишутся двумя знаками, как в панели и на странице оплаты
    long.price = Decimal("4990.50")
    assert _tariff_button(long).endswith("· 4990,50 ₽")
    assert "…" in label


def test_channel_button_is_short():
    """На кнопке канала короткое имя, а не полное название канала."""
    from app.models import Channel

    channel = Channel(chat_id=-1, title="Закрытый канал курса «Первый курс» от Анны")
    assert channel.button_label == "Вступить в канал"

    channel.button_title = "Уроки курса"
    assert channel.button_label == "Уроки курса"
