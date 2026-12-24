"""Сценарии нейросети. fal.ai подменён: запросов и списаний нет.

Подмена стоит на уровне HTTP-запроса, поэтому разбор ответов, адресов и
ошибок работает настоящий.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import DeleteMessage, EditMessageText, SendDocument, SendPhoto, SendVideo
from aiogram.types import PhotoSize
from sqlalchemy import select, update

from app import crypto, scenarios
from app.config import settings
from app.enums import GenerationStatus as State
from app.models import BotBlock, BotUser, Consent, Generation
from app.services import ai, bot_blocks, fal_api, runtime, tokens
from app.services.fal_api import FalError
from app.services.sender import Sender
from app.services.settings_service import now_local
from tests.test_bot_flow import MASTER, FakeBot, bot, dispatcher, incoming, pressed  # noqa: F401
from tests.test_panel import PANEL, _login
from tests.test_payments_db import _user
from tests.test_reliability import _bad, _fail_on, factory, told  # noqa: F401

KEY = "11111111-2222-3333-4444-555555555555:0123456789abcdef0123456789abcdef"
API = "/api/integrations/ai"
BASE = "https://queue.fal.run/fal-ai/nano-banana-2/requests/r1"
ROOM = scenarios.ALL["room"]


class Fal:
    """Ответы fal по документации очереди."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict | None]] = []
        self.submit: dict | Exception = {
            "request_id": "r1", "status_url": f"{BASE}/status",
            "response_url": BASE, "cancel_url": f"{BASE}/cancel", "queue_position": 0,
        }
        self.status: list[dict | Exception] = [{"status": "COMPLETED"}]
        self.result: dict | Exception = {
            "images": [{"url": "https://v3.fal.media/a.jpg"}], "has_nsfw_concepts": [False],
        }
        self.cancel: dict | Exception = {"status": "CANCELLATION_REQUESTED"}
        self.price: dict | Exception | None = None
        self.picture = b"jpeg"
        self.uploaded: list[tuple[str, bytes, str]] = []
        self.store: dict | Exception = {
            "upload_url": "https://v3.fal.media/put/1", "file_url": "https://v3.fal.media/me.jpg",
        }

    @property
    def paid(self) -> int:
        return sum(1 for method, url, _ in self.calls if method == "POST" and url != fal_api.STORAGE)

    async def request(self, method, url, *, payload=None, **kwargs):
        self.calls.append((method, url, payload))
        if url == fal_api.STORAGE:
            answer = self.store
        elif method == "POST":
            answer = self.submit
        elif url.startswith(fal_api.PRICING):
            answer = self.price or {"prices": [{"endpoint_id": url.split("=")[1], "unit_price": 1}]}
        elif url.endswith("/cancel"):
            answer = self.cancel
        elif url.endswith("/status"):
            answer = self.status.pop(0) if len(self.status) > 1 else self.status[0]
        else:
            answer = self.result
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def sent(self) -> dict:
        """Что ушло модели в последнем платном запросе."""
        return [p for m, u, p in self.calls if m == "POST" and u != fal_api.STORAGE][-1]

    async def put(self, url, body, content_type):
        self.uploaded.append((url, body, content_type))

    async def download(self, url, limit):
        assert url.startswith("https://")
        return self.picture


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """Свой ключ шифрования и нетронутые настройки после каждого теста."""
    monkeypatch.setattr(settings, "secrets_key", crypto.new_key_line())
    monkeypatch.setattr(settings, "secrets_key_file", "")
    before = {name: getattr(settings, name) for name in runtime.FIELDS}
    yield
    for name, value in before.items():
        setattr(settings, name, value)
    runtime.problems.clear()


@pytest.fixture
async def owner(client, session):
    await _login(client, session)
    return client


@pytest.fixture
def fal(monkeypatch, told):  # noqa: F811
    fake = Fal()
    original = FakeBot.__call__

    async def call(self, method, request_timeout=None):
        answer = await original(self, method, request_timeout)
        if isinstance(method, (SendPhoto, SendVideo, SendDocument)):
            return SimpleNamespace(message_id=500, photo=[], video=None, document=None)
        return answer

    async def take(self, file, destination=None, **kwargs):
        destination.write(b"my photo")

    monkeypatch.setattr(FakeBot, "__call__", call)
    monkeypatch.setattr(FakeBot, "download", take)
    monkeypatch.setattr(fal_api, "_put", fake.put)
    monkeypatch.setattr(fal_api, "_request", fake.request)
    monkeypatch.setattr(fal_api, "download", fake.download)
    monkeypatch.setattr(ai, "POLL_SECONDS", 0)
    for name, value in {"fal_api_key": KEY, "ai_user_limit": 3, "ai_total_limit": 50}.items():
        monkeypatch.setattr(settings, name, value)
    return fake


def _photo(**kwargs):
    """Фото от человека."""
    kwargs.setdefault("message_id", 60)
    size = PhotoSize(file_id="p1", file_unique_id="u1", width=900, height=1200, file_size=1000)
    return incoming("", photo=[size], **kwargs)


async def _on(session, scenario=ROOM, tokens_: int = 0, free: int = 0) -> None:
    await ai.save_setup(session, scenario, ai.Setup(True, tokens_, free, scenario.prompt))
    await session.commit()


async def _ask(session, user_id: int = MASTER, scenario=ROOM, **extra) -> Generation:
    if not (await ai.setup_of(session, scenario)).enabled:
        await _on(session, scenario)
    if await session.get(BotUser, user_id) is None:
        await _user(session, user_id)
        await session.commit()
    row = await _request(session, user_id, scenario, **extra)
    await ai.waiting_shown(session, row.id, 77)
    return row


async def _request(session, user_id: int = MASTER, scenario=ROOM, **extra):
    given = {"option": "loft", "photo": b"my photo", **extra}
    return await ai.request(session, scenario, user_id=user_id, chat_id=user_id, **given)


async def _work(factory, bot) -> None:  # noqa: F811
    for generation_id in await ai._due(factory, set(), 10):
        await ai.run(factory, bot, Sender(bot, rate_per_second=1000), generation_id)


async def _row(session) -> Generation:
    return await session.scalar(
        select(Generation).order_by(Generation.id.desc()).limit(1).execution_options(populate_existing=True)
    )


# ---------------------------------------------------------------------------
#  Разговор в боте
# ---------------------------------------------------------------------------


async def test_from_button_to_picture(session, factory, dispatcher, bot, fal):  # noqa: F811
    await _on(session, tokens_=2, free=1)
    await dispatcher.feed_update(bot, pressed("blk:ai_room"))
    assert "Выберите стиль" in bot.last_text and "Бесплатных попыток: 1" in bot.last_text
    assert "ai:go:room:loft" in bot.last_buttons

    # Перед первым фото — согласие, один раз
    await dispatcher.feed_update(bot, pressed("ai:go:room:loft"))
    assert "fal.ai" in bot.last_text and bot.last_buttons == ["ai:agree:room:loft"]
    await dispatcher.feed_update(bot, _photo())
    assert await _row(session) is None  # без согласия фото не берём
    await dispatcher.feed_update(bot, pressed("ai:agree:room:loft"))
    assert "Пришлите фото комнаты" in bot.last_text
    assert (await session.scalars(select(Consent))).one().context == "ai_photo"

    await dispatcher.feed_update(bot, _photo(caption=" Больше\nсвета "))
    assert "Готовлю" in bot.last_text
    assert fal.paid == 0  # работает фоновая петля, обработчик никого не держит

    await _work(factory, bot)
    photo = next(c for c in bot.calls if isinstance(c, SendPhoto))
    assert (photo.chat_id, photo.photo.data) == (MASTER, b"jpeg")
    assert "в новом стиле" in photo.caption
    assert photo.reply_markup.inline_keyboard[0][0].callback_data == "ai:open:room"
    assert any(isinstance(c, DeleteMessage) for c in bot.calls)  # «Готовлю…» убрано

    row = await _row(session)
    assert (row.status, row.request_id, row.words) == (State.done, "r1", "Больше света")
    assert row.photo is None and row.is_free
    assert (await ai.state(session))["state"] == "ok"
    # Наружу ушли фото, задание и слова, но не имя и не Telegram ID
    assert fal.uploaded == [("https://v3.fal.media/put/1", b"my photo", "image/jpeg")]
    assert fal.sent["image_urls"] == ["https://v3.fal.media/me.jpg"]
    assert all(part in fal.sent["prompt"] for part in ("Лофт", "Больше света", "настоящей комнаты"))
    whole = json.dumps([p for _, _, p in fal.calls], ensure_ascii=False)
    assert str(MASTER) not in whole and "Мастер" not in whole

    # Второй раз согласие не спрашиваем, а бесплатные закончились
    await dispatcher.feed_update(bot, pressed("ai:open:room"))
    assert "Стоит 2 токена. На балансе 0 токенов" in bot.last_text
    await dispatcher.feed_update(bot, pressed("ai:go:room:scandi"))
    assert "Нужно 2 токена" in bot.last_text


async def _agreed(session) -> None:
    user = await _user(session, MASTER)
    await ai.agree(session, user)
    await session.commit()


async def test_video_scenario_without_options(session, factory, dispatcher, bot, fal):  # noqa: F811
    animate = scenarios.ALL["animate"]
    await _agreed(session)
    await _on(session, animate)
    await dispatcher.feed_update(bot, pressed("blk:ai_animate"))
    assert "Пришлите снимок" in bot.last_text and "Стоит" not in bot.last_text
    await dispatcher.feed_update(bot, _photo())
    assert "несколько минут" in bot.last_text
    fal.result = {"video": {"url": "https://v3.fal.media/a.mp4"}}
    await _work(factory, bot)
    assert (await _row(session)).status is State.done
    assert next(c for c in bot.calls if isinstance(c, SendVideo)).video.data == b"jpeg"
    assert fal.sent == {
        "prompt": animate.prompt, "image_url": "https://v3.fal.media/me.jpg", "duration": 5,
        "resolution": "768P", "generate_audio": False,
    }


async def test_words_instead_of_photo(session, factory, dispatcher, bot, fal):  # noqa: F811
    await _on(session, scenarios.ALL["nutrition"])
    await dispatcher.feed_update(bot, pressed("blk:ai_nutrition"))
    await dispatcher.feed_update(bot, pressed("ai:go:nutrition:menu"))
    assert "цель, пол, возраст" in bot.last_text  # фото не будет, согласие не нужно
    await dispatcher.feed_update(bot, incoming("ок"))
    assert "Напишите ответ словами" in bot.last_text
    await dispatcher.feed_update(bot, incoming("Женщина, 35 лет, 3 раза в день"))
    fal.result = {"output": "Понедельник <завтрак> & обед\n" * 250, "usage": {"cost": 0.0123}}
    await _work(factory, bot)
    row = await _row(session)
    assert (row.status, float(row.cost_usd)) == (State.done, 0.0123)
    answers = [t for t in bot.texts if "Понедельник" in t]
    assert len(answers) > 1 and all(len(t) <= 4096 for t in answers)
    # Ни одна строка не потерялась, пояснение стоит в самом конце
    assert sum(t.count("Понедельник &lt;завтрак&gt; &amp; обед") for t in answers) == 250
    assert "не заменяет консультацию" in bot.texts[-1]
    assert fal.uploaded == [] and "врачу" in fal.sent["system_prompt"]
    assert not any(url.endswith("/vision") for _, url, _ in fal.calls)


async def test_other_messages_are_ignored_or_explained(session, dispatcher, bot, fal):  # noqa: F811
    await dispatcher.feed_update(bot, _photo())
    assert not bot.texts
    await _agreed(session)
    await _on(session)
    await dispatcher.feed_update(bot, pressed("ai:go:room:loft"))
    await dispatcher.feed_update(bot, incoming("а можно словами?"))
    assert "Пришлите фотографию" in bot.last_text and await _row(session) is None


@pytest.mark.parametrize("why", ["scenario", "key"])
async def test_switched_off(session, dispatcher, bot, fal, monkeypatch, why):  # noqa: F811
    if why == "key":
        await _on(session)
        monkeypatch.setattr(settings, "fal_api_key", "")
    for data in ("blk:ai_room", "ai:open:room", "ai:go:room:loft", "ai:go:nothing:x", "ai:open:zzz"):
        await dispatcher.feed_update(bot, pressed(data))
        assert "недоступно" in bot.alerts[-1]


async def test_button_disappears_with_the_scenario(session, bot, fal):  # noqa: F811
    session.add(BotBlock(key="m1", title="Т", text="Т", buttons=[
        {"id": "c1", "text": "Комната", "kind": "block", "target": "ai_room"}], fragments={}))
    await session.flush()
    row = await session.get(BotBlock, "m1")
    row.published = bot_blocks.snapshot(row)
    await session.commit()
    bot_blocks.invalidate()
    assert await bot_blocks.custom_rows(session, "m1") == []
    await _on(session)
    assert len(await bot_blocks.custom_rows(session, "m1")) == 1


# ---------------------------------------------------------------------------
#  Токены
# ---------------------------------------------------------------------------


async def _rich(session, count: int) -> None:
    await _user(session, MASTER)
    await tokens.adjust(session, MASTER, count, admin_id=1, note="")
    await session.commit()


async def test_free_first_then_tokens_then_offer(session, factory, dispatcher, bot, fal):  # noqa: F811
    from tests.test_bot_flow import _tariff

    await _tariff(session, code="pack", title="Пакет", grants=[], tokens=5)
    await _tariff(session, code="course", title="Курс")
    await _rich(session, 3)
    await _on(session, tokens_=2, free=1)
    left = []
    for _ in range(2):
        await _request(session)
        await session.execute(update(Generation).values(retry_at=None))
        await session.commit()
        await _work(factory, bot)
        left.append(await tokens.balance(session, MASTER))
    assert left == [3, 1]
    with pytest.raises(ai.Refusal) as refusal:
        await _request(session)
    assert refusal.value.part == "no_tokens"
    assert len((await session.scalars(select(Generation))).all()) == 2  # отказ следа не оставил
    await dispatcher.feed_update(bot, pressed("ai:go:room:loft"))
    assert "Нужно 2 токена, а на балансе 1 токен" in bot.last_text
    assert bot.last_buttons == ["buy:pack"]  # курс токенов не даёт


@pytest.mark.parametrize("trouble", ["submit", "result", "moderation", "upload", "telegram", "off"])
async def test_failure_returns_tokens(session, factory, bot, fal, monkeypatch, told, trouble):  # noqa: F811
    await _rich(session, 5)
    await _on(session, tokens_=2)
    await _ask(session)
    assert await tokens.balance(session, MASTER) == 3
    if trouble == "submit":
        fal.submit = FalError("busy", "перегружен")
    elif trouble == "result":
        fal.result = {"images": []}
    elif trouble == "moderation":
        fal.result = FalError("moderation", "нельзя", sent=True)
    elif trouble == "upload":
        fal.store = FalError("network", "обрыв", sent=True)
    elif trouble == "telegram":
        for method in (SendPhoto, SendDocument):
            _fail_on(monkeypatch, bot, method, _bad("Bad Request: wrong file"))
    else:
        await ai.save_setup(session, ROOM, ai.Setup(False, 2, 0, ROOM.prompt))
        await session.commit()
    await _work(factory, bot)
    row = await _row(session)
    assert row.status is State.failed and row.photo is None
    assert await tokens.balance(session, MASTER) == 5
    if trouble != "telegram":
        assert "Вернули на баланс: 2 токена" in bot.last_text
    if trouble in ("upload", "submit", "off"):
        assert row.submitted_at is None  # до модели не дошло, в расход не пишем


async def test_failed_free_attempt_stays_free(session, factory, bot, fal):  # noqa: F811
    await _on(session, tokens_=2, free=1)
    fal.submit = FalError("busy", "перегружен")
    await _ask(session)
    await _work(factory, bot)
    assert await ai.free_left(session, MASTER, ROOM) == 1


# ---------------------------------------------------------------------------
#  Лимиты и повтор
# ---------------------------------------------------------------------------


async def test_personal_limit(session, factory, bot, fal, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "ai_user_limit", 1)
    await _ask(session)
    await _work(factory, bot)
    with pytest.raises(ai.Refusal) as refusal:
        await _request(session)
    assert refusal.value.part == "limit" and fal.paid == 1
    # Вчерашние просьбы сегодняшний лимит не занимают
    await session.rollback()
    await session.execute(update(Generation).values(created_at=now_local() - timedelta(days=1)))
    await session.commit()
    assert await _request(session)


async def test_total_limit_stops_everyone(session, factory, bot, fal, monkeypatch, told):  # noqa: F811
    monkeypatch.setattr(settings, "ai_total_limit", 1)
    await _ask(session)
    await _user(session, MASTER + 1)
    await session.commit()
    with pytest.raises(ai.Refusal) as refusal:
        await _request(session, MASTER + 1)
    assert refusal.value.part == "limit_all"
    assert "лимит" in told[0]


async def test_provider_failure_is_not_counted_against_person(session, factory, bot, fal, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "ai_user_limit", 1)
    fal.submit = FalError("busy", "перегружен")
    await _ask(session)
    await _work(factory, bot)
    assert await _request(session)


async def test_second_photo_while_working(session, dispatcher, bot, fal):  # noqa: F811
    await _agreed(session)
    await _on(session)
    for number in (1, 2):
        await dispatcher.feed_update(bot, pressed("ai:go:room:loft"))
        await dispatcher.feed_update(bot, _photo(message_id=number))
    assert "Ещё готовлю" in bot.last_text
    assert len((await session.scalars(select(Generation))).all()) == 1


async def test_same_message_twice_is_paid_once(session, factory, bot, fal):  # noqa: F811
    """Telegram повторил обновление: сообщение то же, просьба та же."""
    await _ask(session, source_id=5)
    await _work(factory, bot)
    again = await _request(session, source_id=5)
    assert again is None and fal.paid == 1


# ---------------------------------------------------------------------------
#  Обрывы: платим не больше одного раза
# ---------------------------------------------------------------------------


async def test_restart_while_drawing_takes_the_same_picture(session, factory, bot, fal):  # noqa: F811
    row = await _ask(session)
    await session.execute(
        update(Generation).where(Generation.id == row.id).values(
            status=State.running, request_id="r1", status_url=f"{BASE}/status",
            response_url=BASE, cancel_url=f"{BASE}/cancel",
            submitted_at=now_local() - timedelta(hours=1),
        )
    )
    await session.commit()
    await ai.recover(factory, bot, Sender(bot))
    await _work(factory, bot)
    assert (await _row(session)).status is State.done
    assert fal.paid == 0


async def test_restart_during_sending_is_not_sent_again(session, factory, bot, fal):  # noqa: F811
    row = await _ask(session)
    await session.execute(
        update(Generation).where(Generation.id == row.id).values(
            status=State.sending, submitted_at=now_local()
        )
    )
    await session.commit()
    await ai.recover(factory, bot, Sender(bot))
    await _work(factory, bot)
    assert fal.paid == 0
    assert (await _row(session)).status is State.failed
    assert "Попробуйте ещё раз" in bot.last_text


async def test_telegram_outage_does_not_pay_twice(session, factory, bot, fal, monkeypatch):  # noqa: F811
    async def instant(_seconds):
        return None

    monkeypatch.setattr("app.services.sender.asyncio.sleep", instant)
    await _ask(session)
    with monkeypatch.context() as broken:
        _fail_on(broken, bot, SendPhoto, lambda m: TelegramNetworkError(method=m, message="обрыв"))
        await _work(factory, bot)
    row = await _row(session)
    assert row.status is State.running and row.retry_at > now_local()
    await session.execute(update(Generation).values(retry_at=None))
    await session.commit()
    await _work(factory, bot)
    assert (await _row(session)).status is State.done and fal.paid == 1


async def test_lost_connection_while_waiting_is_survived(session, factory, bot, fal):  # noqa: F811
    fal.status = [FalError("network", "обрыв"), {"status": "IN_PROGRESS"}, {"status": "COMPLETED"}]
    await _ask(session)
    await _work(factory, bot)
    assert (await _row(session)).status is State.done and fal.paid == 1


async def test_photo_refused_goes_as_file(session, factory, bot, fal, monkeypatch):  # noqa: F811
    _fail_on(monkeypatch, bot, SendPhoto, _bad("Bad Request: PHOTO_INVALID_DIMENSIONS"))
    await _ask(session)
    await _work(factory, bot)
    assert any(isinstance(c, SendDocument) for c in bot.calls)


# ---------------------------------------------------------------------------
#  Ошибки fal
# ---------------------------------------------------------------------------


async def test_timeout_cancels_the_request(session, factory, bot, fal, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai, "WAIT", timedelta(0))
    fal.status = [{"status": "IN_PROGRESS"}]
    await _ask(session)
    await _work(factory, bot)
    assert ("PUT", f"{BASE}/cancel", None) in fal.calls
    row = await _row(session)
    assert (row.status, row.error_kind) == (State.failed, "timeout")
    assert "Не получилось" in next(c.text for c in bot.calls if isinstance(c, EditMessageText))


async def test_finished_at_the_last_moment_is_delivered(session, factory, bot, fal, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai, "WAIT", timedelta(0))
    fal.status = [{"status": "IN_PROGRESS"}, {"status": "COMPLETED"}]
    fal.cancel = fal_api._refusal(400, '{"status": "ALREADY_COMPLETED"}')
    await _ask(session)
    await _work(factory, bot)
    assert (await _row(session)).status is State.done


async def test_empty_balance_is_told_to_the_owner(session, factory, bot, fal, told):  # noqa: F811
    fal.submit = fal_api._refusal(
        403, '{"detail": "User is locked. Reason: Exhausted balance. Top up your balance"}'
    )
    await _ask(session)
    await _work(factory, bot)
    state = await ai.state(session)
    assert state["state"] == "error" and "закончились деньги" in state["detail"]
    assert "закончились деньги" in told[0]
    assert "Не получилось" in bot.last_text and "деньги" not in bot.last_text
    row = await _row(session)
    assert row.submitted_at is None  # запрос не приняли, в расход не пишем


async def test_forbidden_picture(session, factory, bot, fal):  # noqa: F811
    fal.result = {"images": [{"url": "https://v3.fal.media/black.jpg"}], "has_nsfw_concepts": [True]}
    await _ask(session)
    await _work(factory, bot)
    assert "отклонила" in bot.last_text
    assert not any(isinstance(c, SendPhoto) for c in bot.calls)


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (401, '{"detail": "Invalid key"}', "key"),
        (403, "<html><style>x</style><body>This request was blocked</body></html>", "geo"),
        (403, '{"detail": "User is locked. Reason: Admin lock"}', "locked"),
        (402, "{}", "balance"),
        (404, '{"detail": "Application not found"}', "model"),
        (429, '{"detail": "Reached concurrent requests limit"}', "busy"),
        (503, '{"detail": "x", "error_type": "runner_disconnected"}', "busy"),
        (422, '{"detail": [{"type": "content_policy_violation", "msg": "no", "input": {}}]}', "moderation"),
        # Эхо нашего запроса причиной не считается
        (422, '{"detail": [{"type": "value_error", "msg": "bad size", "input": {"prompt": "nsfw balance"}}]}', "other"),
    ],
)
def test_refusals_are_told_apart(status, body, kind):
    assert fal_api._refusal(status, body).kind == kind


async def test_foreign_address_never_gets_the_key(fal):
    fal.submit = {**fal.submit, "status_url": "https://evil.example/status"}
    with pytest.raises(FalError):
        await fal_api.submit("fal-ai/flux-2", {"prompt": "Кот"})


async def test_only_unsent_request_is_repeated(fal, monkeypatch):
    async def instant(_seconds):
        return None

    monkeypatch.setattr(fal_api.asyncio, "sleep", instant)
    fal.submit = FalError("network", "не соединились")
    with pytest.raises(FalError):
        await fal_api.submit("fal-ai/flux-2", {"prompt": "Кот"})
    assert fal.paid == 2
    fal.calls.clear()
    fal.submit = FalError("network", "обрыв после отправки", sent=True)
    with pytest.raises(FalError):
        await fal_api.submit("fal-ai/flux-2", {"prompt": "Кот"})
    assert fal.paid == 1


# ---------------------------------------------------------------------------
#  Панель
# ---------------------------------------------------------------------------

FORM = {"key": KEY, "user_limit": 5, "total_limit": 40}


@pytest.fixture
def empty(fal, monkeypatch):
    """Нейросеть ещё не подключена."""
    monkeypatch.setattr(settings, "fal_api_key", "")
    return fal


async def test_key_is_checked_for_free_and_hidden(owner, session, empty):  # noqa: F811
    client = owner
    assert (await client.get(API, headers=PANEL)).json()["state"] == "off"
    done = await client.post(API, json=FORM, headers=PANEL)
    assert done.status_code == 200, done.text
    assert empty.paid == 0

    answer = await client.get(API, headers=PANEL)
    data = answer.json()
    assert KEY not in answer.text and data["key_mask"].endswith("cdef")
    assert (data["state"], data["user_limit"]) == ("setup", 5)
    assert "Попробуйте любой сценарий" in data["detail"]


async def test_rejected_key_keeps_the_old_one(owner, session, empty):  # noqa: F811
    await owner.post(API, json=FORM, headers=PANEL)
    empty.price = FalError("key", fal_api.ADVICE["key"])
    answer = await owner.post(API, json={**FORM, "key": "x" * 40}, headers=PANEL)
    assert answer.status_code == 400 and "не изменились" in answer.json()["detail"]
    assert settings.fal_api_key == KEY


async def test_owner_tries_before_switching_on(owner, session, factory, dispatcher, bot, empty, monkeypatch):  # noqa: F811
    async def alive(_session):
        return True

    monkeypatch.setattr("app.api.routers.ai_setup._running", alive)
    monkeypatch.setattr("app.services.preview.make_bot", lambda: SimpleNamespace(
        session=SimpleNamespace(close=alive_close), send_message=bot.send_message))
    monkeypatch.setattr(settings, "bot_token", "1:x")
    await owner.post(API, json=FORM, headers=PANEL)
    url = f"{API}/scenarios/room"
    asked = (await owner.post(f"{url}/try", json={}, headers=PANEL)).json()
    assert asked["needs_confirm"] and "$0.08" in asked["warnings"][0]
    assert not bot.texts
    done = await owner.post(f"{url}/try", json={"confirm": True}, headers=PANEL)
    assert done.status_code == 200, done.text
    assert bot.last_buttons == ["ai:try:room"] and empty.paid == 0

    # Сценарий ещё выключен, но владелец проходит путь целиком и без токенов
    me = (await owner.get("/api/auth/me", headers=PANEL)).json()["telegram_id"]
    await ai.agree(session, await _user(session, me))
    await session.commit()
    for step in (pressed("ai:try:room", user_id=me), pressed("ai:go:room:loft", user_id=me),
                 _photo(user_id=me)):
        await dispatcher.feed_update(bot, step)
    await session.execute(update(Generation).values(retry_at=None))
    await session.commit()
    await _work(factory, bot)
    assert empty.paid == 1 and (await _row(session)).is_test
    data = (await owner.get(API, headers=PANEL)).json()
    room = next(item for item in data["scenarios"] if item["key"] == "room")
    assert room["test"]["status"] == "done" and data["today"] == {"count": 1, "cost": 0.08}
    assert data["state"] == "setup" and "Включите" in data["detail"]

    await owner.post(url, json={"enabled": True, "tokens": 4, "free": 0, "prompt": "Моё"}, headers=PANEL)
    data = (await owner.get(API, headers=PANEL)).json()
    assert data["state"] == "ok" and data["nothing_to_buy"] is True
    await owner.post(url, json={"enabled": False}, headers=PANEL)
    assert await ai.setup_of(session, ROOM) == ai.Setup(False, 4, 0, "Моё")
    await owner.post(url, json={"prompt": " "}, headers=PANEL)  # пусто — задание из шаблона
    assert (await ai.setup_of(session, ROOM)).prompt == ROOM.prompt


async def alive_close():
    return None


async def test_stranger_cannot_try_for_free(session, dispatcher, bot, fal):  # noqa: F811
    await dispatcher.feed_update(bot, pressed("ai:try:room"))
    assert "недоступно" in bot.alerts[-1]


async def test_wrong_scenario_settings(owner, session, empty):  # noqa: F811
    for body in ({"tokens": -1}, {"free": 101}, {"prompt": "я" * 4001}):
        assert (await owner.post(f"{API}/scenarios/room", json=body, headers=PANEL)).status_code == 422
    # Включить без ключа и настроить несуществующий нельзя
    assert (await owner.post(f"{API}/scenarios/room", json={"enabled": True}, headers=PANEL)).status_code == 400
    assert (await owner.post(f"{API}/scenarios/zzz", json={}, headers=PANEL)).status_code == 400


async def test_free_check_does_not_hide_empty_balance(owner, session, empty):  # noqa: F811
    await owner.post(API, json=FORM, headers=PANEL)
    await runtime.set_status(session, ai.STATUS, ok=False, detail="нет денег", data={"kind": "balance"})
    await session.commit()
    answer = await owner.post(f"{API}/check", headers=PANEL)
    assert "только проба" in answer.json()["message"]
    assert (await owner.get(API, headers=PANEL)).json()["state"] == "error"


async def test_disconnect_removes_the_key(owner, session, empty):  # noqa: F811
    await owner.post(API, json=FORM, headers=PANEL)
    await owner.post(f"{API}/off", headers=PANEL)
    data = (await owner.get(API, headers=PANEL)).json()
    assert (data["state"], data["key_mask"]) == ("off", "")


@pytest.mark.parametrize(
    ("given", "saved"),
    [
        ("anna:p%40ss@1.2.3.4:8000", "http://anna:p%40ss@1.2.3.4:8000"),
        ("1.2.3.4:8000:anna:p#ss", "http://anna:p%23ss@1.2.3.4:8000"),
        ("http://proxy.example.com:3128", "http://proxy.example.com:3128"),
    ],
)
async def test_proxy_forms(owner, session, empty, given, saved):  # noqa: F811
    done = await owner.post(API, json={**FORM, "proxy": given}, headers=PANEL)
    assert done.status_code == 200, done.text
    assert settings.fal_proxy == saved
    answer = await owner.get(API, headers=PANEL)
    assert "anna" not in answer.text and answer.json()["proxy"]


@pytest.mark.parametrize("given", ["socks5://1.2.3.4:80", "просто текст", "1.2.3.4"])
async def test_wrong_proxy(owner, session, empty, given):  # noqa: F811
    assert (await owner.post(API, json={**FORM, "proxy": given}, headers=PANEL)).status_code == 400


async def test_button_goes_to_draft(owner, session, empty):  # noqa: F811
    for _ in range(2):
        await owner.post(f"{API}/scenarios/room/button", headers=PANEL)
    start = await session.scalar(
        select(BotBlock).where(BotBlock.key == "start").execution_options(populate_existing=True)
    )
    count = [sum(b.get("target") == "ai_room" for b in rows)
             for rows in (start.buttons, start.published["buttons"])]
    assert count == [1, 0]


def test_key_never_reaches_the_log(monkeypatch):
    from app.logs import redact

    monkeypatch.setattr(settings, "fal_api_key", KEY)
    monkeypatch.setattr(settings, "fal_proxy", "http://anna:secret@1.2.3.4:80")
    assert KEY not in redact(f"ключ {KEY}") and "secret" not in redact("через http://anna:secret@1.2.3.4:80")
