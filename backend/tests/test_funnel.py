"""Раздел «Сообщения бота»: блоки на холсте и то, как их видит бот.

Каждая проверка идёт насквозь: правка через API панели, потом апдейт
в настоящий диспетчер бота, и смотрим, что человек получил. Так ловится
главное, что здесь может сломаться: в панели сохранилось, а бот пишет
старое, или кнопка есть на холсте, а в Telegram её нет.

    тексты        правка доходит до бота, сломанная разметка не сохраняется
    системные     не удаляются, системные кнопки не пропадают, сброс работает
    свои блоки    создание, соединение кнопкой, удаление с отвязкой кнопок
    кнопки        ссылка, переход, ограничения на подпись и количество
    команды       /about открывает блок, занятые и кривые команды не проходят
    вложения      фото уходит с подписью, file_id запоминается
    счётчики      число людей на блоке, повторный показ не считается
    доступ        наблюдатель ничего не меняет
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from aiogram.methods import (
    EditMessageText,
    SendDocument,
    SendMessage,
    SendPhoto,
)
from aiogram.types import Chat, Document, Message, PhotoSize, User
from sqlalchemy import select

from app.admin_auth.models import AdminRole
from app.config import settings
from app.models import AppSetting, BotBlock, BotMedia, Payment, Tariff
from app.services import bot_blocks, prodamus_api
from tests.test_bot_flow import (  # noqa: F401 — фикстуры бота
    MASTER,
    FakeBot,
    dispatcher,
    incoming,
    paid_yookassa,
    pressed,
)
from tests.test_panel import PANEL, _login

pytestmark = pytest.mark.anyio


class MediaBot(FakeBot):
    """Поддельный Telegram, который умеет и файлы."""

    async def __call__(self, method, request_timeout=None):  # type: ignore[override]
        if isinstance(method, SendPhoto):
            self.calls.append(method)
            return Message(
                message_id=len(self.calls) + 1000,
                date=datetime.now(timezone.utc),
                chat=Chat(id=MASTER, type="private"),
                from_user=User(id=42, is_bot=True, first_name="bot"),
                photo=[PhotoSize(file_id="tg-photo-1", file_unique_id="u1", width=10, height=10)],
                caption=method.caption,
            )
        if isinstance(method, SendDocument):
            self.calls.append(method)
            return Message(
                message_id=len(self.calls) + 1000,
                date=datetime.now(timezone.utc),
                chat=Chat(id=MASTER, type="private"),
                from_user=User(id=42, is_bot=True, first_name="bot"),
                document=Document(file_id="tg-doc-1", file_unique_id="u2"),
                caption=method.caption,
            )
        return await super().__call__(method, request_timeout)


@pytest.fixture
async def bot():
    fake = MediaBot()
    yield fake
    await fake.session.close()


async def _tariff(session) -> Tariff:
    tariff = Tariff(
        code="full", title="Полный доступ", price=Decimal("2490"),
        grants=["file:1"], is_active=True, sort_order=1,
    )
    session.add(tariff)
    await session.commit()
    return tariff


async def _blocks(client) -> dict[str, dict]:
    response = await client.get("/api/funnel", headers=PANEL)
    assert response.status_code == 200, response.text
    return {block["key"]: block for block in response.json()["blocks"]}


async def _patch(client, key, **body):
    return await client.patch(f"/api/funnel/blocks/{key}", json=body, headers=PANEL)


async def _new_block(client, **body) -> str:
    response = await client.post("/api/funnel/blocks", json=body, headers=PANEL)
    assert response.status_code == 201, response.text
    return response.json()["key"]


def _buttons(method) -> list[tuple[str, str]]:
    markup = getattr(method, "reply_markup", None)
    if markup is None:
        return []
    return [
        (button.text, button.callback_data or button.url or "")
        for row in markup.inline_keyboard
        for button in row
    ]


async def _publish(client):
    response = await client.post("/api/funnel/publish", headers=PANEL)
    assert response.status_code == 200, response.text
    return response.json()


def _last_with_markup(bot):
    for method in reversed(bot.calls):
        if getattr(method, "reply_markup", None) is not None:
            return method
    return None


# ---------------------------------------------------------------------------
#  Холст
# ---------------------------------------------------------------------------


async def test_canvas_shows_every_system_block(client, session, monkeypatch):
    await _login(client, session)
    # Без ключа fal.ai карточки сценариев только мешали бы
    assert not [key for key in await _blocks(client) if key.split("_")[0] == "ai"]
    monkeypatch.setattr(settings, "fal_api_key", "not-a-real-key")
    blocks = await _blocks(client)

    for spec in bot_blocks.SPECS:
        assert spec.key in blocks, spec.key
        block = blocks[spec.key]
        assert block["system"] is True
        assert block["views"] == 0
        # Пока карточку не двигали, место выбирает раскладка в панели
        assert block["x"] is None and block["y"] is None
        if spec.text_editable:
            assert block["text"].strip(), spec.key

    assert blocks["start"]["entry"] == ["/start"]
    assert blocks["access"]["entry"] == ["/menu"]
    assert blocks["help"]["entry"] == ["/help"]
    # Кнопки, которые бот строит сам, видны на карточке серыми
    assert blocks["start"]["auto"][0]["target"] == "invoice"


async def test_old_greeting_from_settings_is_carried_over(client, session):
    """Приветствие, поправленное раньше в настройках, не теряется."""
    session.add(AppSetting(key="start_text", value="Старое приветствие владельца"))
    await session.commit()
    await _login(client, session)

    blocks = await _blocks(client)
    assert blocks["start"]["text"] == "Старое приветствие владельца"


async def test_help_text_layout(client, session, dispatcher, bot):
    """Справка в виде, который просила владелец: команды без пустых строк."""
    session.add(AppSetting(key="support_contact", value="@support_help"))
    await session.commit()

    await dispatcher.feed_update(bot, incoming("/help"))
    assert bot.last_text == (
        "<b>Команды:</b>\n"
        "/start  начало\n"
        "/menu  ваши доступы\n"
        "/help  эта справка\n\n"
        "Если нужна помощь: @support_help"
    )


# ---------------------------------------------------------------------------
#  Тексты доходят до бота
# ---------------------------------------------------------------------------


async def test_edited_greeting_reaches_bot(client, session, dispatcher, bot):
    await _tariff(session)
    await _login(client, session)

    response = await _patch(client, "start", text="Привет, {name}! Выберите тариф.")
    assert response.status_code == 200, response.text

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/start"))
    assert bot.last_text == "Привет, Мастер! Выберите тариф."
    # Кнопка тарифа на месте
    assert ("Полный доступ · 2490 ₽", "buy:full") in _buttons(_last_with_markup(bot))


async def test_broken_markup_is_not_saved(client, session):
    await _login(client, session)
    await _blocks(client)

    response = await _patch(client, "start", text="<b>жирный без закрытия")
    assert response.status_code == 400
    assert "оформлении" in response.json()["detail"]

    stored = await session.get(BotBlock, "start")
    await session.refresh(stored)
    assert "без закрытия" not in stored.text


async def test_empty_and_too_long_texts_rejected(client, session):
    await _login(client, session)
    key = await _new_block(client)

    assert (await _patch(client, key, text="   ")).status_code == 400
    assert (await _patch(client, key, text="а" * 4001)).status_code == 400


async def test_invoice_text_and_pay_label(client, session, dispatcher, bot, paid_yookassa):
    await _tariff(session)
    await _login(client, session)
    await _blocks(client)

    blocks = await _blocks(client)
    buttons = blocks["invoice"]["buttons"]
    response = await _patch(
        client, "invoice",
        text="<b>{title}</b>\n\nВсего {price} ₽",
        buttons=[{**buttons[0], "text": "Купить за {price} ₽"}],
    )
    assert response.status_code == 200, response.text

    await _publish(client)
    await dispatcher.feed_update(bot, pressed("buy:full"))
    text = bot.last_text
    assert text.startswith("<b>Полный доступ</b>\n\nВсего 2490 ₽")
    labels = [label for label, _ in _buttons(_last_with_markup(bot))]
    assert labels == ["Купить за 2490 ₽"]


async def test_fragments_and_reset(client, session):
    await _login(client, session)
    await _blocks(client)

    response = await _patch(client, "error", fragments={"too_fast": "Подождите"})
    assert response.status_code == 200
    blocks = await _blocks(client)
    assert blocks["error"]["fragments"][0]["value"] == "Подождите"

    # Стёртый фрагмент возвращается к исходному, а не оставляет дыру
    await _patch(client, "error", fragments={"too_fast": ""})
    blocks = await _blocks(client)
    assert blocks["error"]["fragments"][0]["value"] == bot_blocks.BY_KEY["error"].fragments[0].default

    await _patch(client, "help", text="Своя справка")
    response = await client.post("/api/funnel/blocks/help/reset", headers=PANEL)
    assert response.status_code == 200
    blocks = await _blocks(client)
    assert blocks["help"]["text"] == bot_blocks.BY_KEY["help"].text


async def test_followup_text_is_not_editable_here(client, session):
    await _login(client, session)
    await _blocks(client)
    assert (await _patch(client, "followups", text="что-то")).status_code == 400


# ---------------------------------------------------------------------------
#  Системные блоки и кнопки
# ---------------------------------------------------------------------------


async def test_system_block_cannot_be_deleted(client, session):
    await _login(client, session)
    await _blocks(client)
    for key in ("start", "access", "help", "invoice"):
        response = await client.delete(f"/api/funnel/blocks/{key}", headers=PANEL)
        assert response.status_code == 400, key


async def test_system_buttons_survive_and_can_be_renamed(client, session):
    await _login(client, session)
    await _blocks(client)

    # Панель прислала список без системных кнопок — они не пропадают
    response = await _patch(client, "followups", buttons=[])
    assert response.status_code == 200
    blocks = await _blocks(client)
    ids = [b["id"] for b in blocks["followups"]["buttons"]]
    assert ids == ["tariffs", "stop"] or set(ids) == {"tariffs", "stop"}

    stop = next(b for b in blocks["followups"]["buttons"] if b["id"] == "stop")
    response = await _patch(
        client, "followups",
        buttons=[*blocks["followups"]["buttons"][:0], {**stop, "text": "Хватит"}],
    )
    assert response.status_code == 200
    await _publish(client)
    await bot_blocks.load(session)
    assert bot_blocks.peek_label("followups", "stop") == "Хватит"
    assert bot_blocks.peek_label("followups", "tariffs") == "Посмотреть тарифы"


async def test_custom_buttons_not_allowed_after_payment(client, session):
    await _login(client, session)
    await _blocks(client)
    response = await _patch(
        client, "paid", buttons=[{"text": "Сайт", "kind": "url", "url": "https://example.com"}]
    )
    assert response.status_code == 400


# ---------------------------------------------------------------------------
#  Свои блоки
# ---------------------------------------------------------------------------


async def test_custom_block_connected_from_start(client, session, dispatcher, bot):
    await _tariff(session)
    await _login(client, session)
    await _blocks(client)

    key = await _new_block(client, title="О курсе", source="start")
    await _patch(client, key, text="Курс ведёт <b>Анна</b>.")

    blocks = await _blocks(client)
    custom = [b for b in blocks["start"]["buttons"] if b["target"] == key]
    assert custom == [
        {"id": custom[0]["id"], "text": "О курсе", "kind": "block", "target": key, "url": None}
    ]

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/start"))
    buttons = _buttons(_last_with_markup(bot))
    # Свои кнопки идут под тарифами
    assert buttons[-1] == ("О курсе", f"blk:{key}")
    assert buttons[0][1] == "buy:full"

    await dispatcher.feed_update(bot, pressed(f"blk:{key}"))
    assert bot.last_text == "Курс ведёт <b>Анна</b>."
    assert isinstance(bot.calls[-2], EditMessageText) or isinstance(bot.calls[-1], EditMessageText) \
        or any(isinstance(c, EditMessageText) for c in bot.calls)


async def test_button_kinds_and_back_link(client, session, dispatcher, bot):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client, title="Контакты")

    response = await _patch(
        client, key,
        text="Пишите нам",
        buttons=[
            {"text": "Сайт", "kind": "url", "url": "https://example.ru"},
            {"text": "Назад к тарифам", "kind": "block", "target": "start"},
            {"text": "Мои доступы", "kind": "block", "target": "access"},
            {"text": "Пока никуда", "kind": "block", "target": None},
        ],
    )
    assert response.status_code == 200, response.text

    await _publish(client)
    await dispatcher.feed_update(bot, pressed(f"blk:{key}"))
    # Неподключённая кнопка в бот не попадает
    assert _buttons(_last_with_markup(bot)) == [
        ("Сайт", "https://example.ru"),
        ("Назад к тарифам", "blk:start"),
        ("Мои доступы", "blk:access"),
    ]

    # Переход в системный блок по кнопке открывает настоящий экран
    await dispatcher.feed_update(bot, pressed("blk:access"))
    assert "Открытых доступов у вас пока нет" in bot.last_text


@pytest.mark.parametrize(
    "button, reason",
    [
        ({"text": "", "kind": "url", "url": "https://a.ru"}, "пустая подпись"),
        ({"text": "x" * 41, "kind": "url", "url": "https://a.ru"}, "длинная подпись"),
        ({"text": "Сайт", "kind": "url", "url": "javascript:alert(1)"}, "не ссылка"),
        ({"text": "Счёт", "kind": "block", "target": "invoice"}, "в счёт кнопкой нельзя"),
        ({"text": "Куда-то", "kind": "block", "target": "nope"}, "нет такого блока"),
        ({"text": "Странная", "kind": "weird"}, "неизвестный вид"),
    ],
)
async def test_bad_buttons_rejected(client, session, button, reason):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)
    response = await _patch(client, key, buttons=[button])
    assert response.status_code == 400, reason


async def test_button_to_itself_and_limit(client, session):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)

    response = await _patch(client, key, buttons=[{"text": "Я", "kind": "block", "target": key}])
    assert response.status_code == 400

    many = [{"text": f"К{i}", "kind": "block", "target": "start"} for i in range(9)]
    assert (await _patch(client, key, buttons=many)).status_code == 400
    assert (await _patch(client, key, buttons=many[:8])).status_code == 200


async def test_delete_custom_block_unlinks_buttons(client, session, dispatcher, bot):
    await _tariff(session)
    await _login(client, session)
    await _blocks(client)

    key = await _new_block(client, title="Акция", source="start")
    response = await client.delete(f"/api/funnel/blocks/{key}", headers=PANEL)
    assert response.status_code == 200

    blocks = await _blocks(client)
    assert key not in blocks
    button = next(b for b in blocks["start"]["buttons"] if b["text"] == "Акция")
    assert button["target"] is None

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/start"))
    assert all(data != f"blk:{key}" for _, data in _buttons(_last_with_markup(bot)))

    # Кнопка удалённого блока в старом сообщении ведёт к тарифам, а не в никуда
    await dispatcher.feed_update(bot, pressed(f"blk:{key}"))
    assert ("Полный доступ · 2490 ₽", "buy:full") in _buttons(_last_with_markup(bot))


async def test_system_blocks_are_not_opened_by_forged_button(client, session, dispatcher, bot):
    """blk:invoice из подделанного нажатия не показывает служебный экран."""
    await _tariff(session)
    await dispatcher.feed_update(bot, pressed("blk:invoice"))
    assert ("Полный доступ · 2490 ₽", "buy:full") in _buttons(_last_with_markup(bot))


# ---------------------------------------------------------------------------
#  Команды
# ---------------------------------------------------------------------------


async def test_custom_command_opens_block(client, session, dispatcher, bot):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client, title="О нас")
    response = await _patch(client, key, text="Мы делаем курсы", command="About")
    assert response.status_code == 200, response.text

    blocks = await _blocks(client)
    assert blocks[key]["command"] == "/about"
    assert blocks[key]["entry"] == ["/about"]

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/about"))
    assert bot.last_text == "Мы делаем курсы"

    # Чужая команда и свободный текст — молчание
    before = len(bot.texts)
    await dispatcher.feed_update(bot, incoming("/unknown"))
    await dispatcher.feed_update(bot, incoming("about"))
    assert len(bot.texts) == before


@pytest.mark.parametrize("command", ["/start", "/help", "/menu", "/при вет", "/" + "a" * 31])
async def test_bad_commands_rejected(client, session, command):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)
    assert (await _patch(client, key, command=command)).status_code == 400


async def test_command_unique_and_clearable(client, session):
    await _login(client, session)
    await _blocks(client)
    first = await _new_block(client)
    second = await _new_block(client)

    assert (await _patch(client, first, command="/promo")).status_code == 200
    assert (await _patch(client, second, command="/promo")).status_code == 400
    assert (await _patch(client, first, command="")).status_code == 200
    assert (await _patch(client, second, command="/promo")).status_code == 200
    # У системного блока своя команда
    assert (await _patch(client, "help", command="/info")).status_code == 400


# ---------------------------------------------------------------------------
#  Вложения
# ---------------------------------------------------------------------------

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01"
    b"\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


async def _upload(client, key, name="cover.png", data=PNG, mime="image/png"):
    return await client.post(
        f"/api/funnel/blocks/{key}/media",
        files={"file": (name, data, mime)},
        headers=PANEL,
    )


async def test_photo_goes_with_caption_and_file_id_is_reused(client, session, dispatcher, bot):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)
    await _patch(client, key, text="Смотрите, какая форма", command="/photo")

    response = await _upload(client, key)
    assert response.status_code == 200, response.text
    blocks = await _blocks(client)
    assert blocks[key]["media"]["kind"] == "photo"
    assert blocks[key]["media"]["filename"] == "cover.png"

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/photo"))
    sent = [c for c in bot.calls if isinstance(c, SendPhoto)]
    assert len(sent) == 1
    assert sent[0].caption == "Смотрите, какая форма"
    assert not isinstance(sent[0].photo, str)  # первый раз — сам файл

    media = (await session.scalars(select(BotMedia))).one()
    await session.refresh(media)
    assert media.file_id == "tg-photo-1"

    await dispatcher.feed_update(bot, incoming("/photo"))
    sent = [c for c in bot.calls if isinstance(c, SendPhoto)]
    assert sent[-1].photo == "tg-photo-1"  # дальше — по file_id


async def test_media_from_button_is_sent_as_new_message(client, session, dispatcher, bot):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)
    await _patch(client, key, text="Прайс")
    await _upload(client, key, name="price.pdf", data=b"%PDF-1.4 test", mime="application/pdf")

    await _publish(client)
    await dispatcher.feed_update(bot, pressed(f"blk:{key}"))
    docs = [c for c in bot.calls if isinstance(c, SendDocument)]
    assert len(docs) == 1 and docs[0].caption == "Прайс"


async def test_long_text_goes_after_file(client, session, dispatcher, bot):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)
    long_text = "Слово " * 300  # больше 1024 знаков подписи
    await _patch(
        client, key, text=long_text, command="/long",
        buttons=[{"text": "Тарифы", "kind": "block", "target": "start"}],
    )
    await _upload(client, key)

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/long"))
    photo = next(c for c in bot.calls if isinstance(c, SendPhoto))
    assert photo.caption is None
    assert isinstance(bot.calls[-1], SendMessage)
    assert bot.calls[-1].text == long_text.strip()
    assert _buttons(bot.calls[-1]) == [("Тарифы", "blk:start")]


async def test_media_rules(client, session, monkeypatch):
    await _login(client, session)
    await _blocks(client)

    # К экрану доступов файл не прикладывается: он собран из частей
    assert (await _upload(client, "access")).status_code == 400
    assert (await _upload(client, "paid")).status_code == 400
    # К приветствию — можно
    assert (await _upload(client, "start")).status_code == 200

    key = await _new_block(client)
    assert (await _upload(client, key, data=b"")).status_code == 400

    from app.api.routers import funnel

    monkeypatch.setattr(funnel, "MEDIA_LIMIT", 10)
    assert (await _upload(client, key, data=b"x" * 11)).status_code == 400


async def test_replace_and_remove_media(client, session):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)

    await _upload(client, key)
    await _upload(client, key, name="voice.mp3", data=b"ID3", mime="audio/mpeg")
    media = (await session.scalars(select(BotMedia))).all()
    assert [m.kind for m in media] == ["audio"]  # старый файл не копится

    response = await client.delete(f"/api/funnel/blocks/{key}/media", headers=PANEL)
    assert response.status_code == 200
    assert (await session.scalars(select(BotMedia))).all() == []
    blocks = await _blocks(client)
    assert blocks[key]["media"] is None


# ---------------------------------------------------------------------------
#  Счётчики и место на холсте
# ---------------------------------------------------------------------------


async def test_views_count_people_not_presses(client, session, dispatcher, bot):
    await _tariff(session)
    await _login(client, session)

    await dispatcher.feed_update(bot, incoming("/start"))
    await dispatcher.feed_update(bot, incoming("/start"))
    await dispatcher.feed_update(bot, incoming("/help"))

    blocks = await _blocks(client)
    assert blocks["start"]["views"] == 1
    assert blocks["help"]["views"] == 1
    assert blocks["access"]["views"] == 0


async def test_positions_saved_and_reset(client, session):
    await _login(client, session)
    await _blocks(client)

    response = await client.post(
        "/api/funnel/blocks/help/position", json={"x": 123.45, "y": -50}, headers=PANEL
    )
    assert response.status_code == 200
    blocks = await _blocks(client)
    assert (blocks["help"]["x"], blocks["help"]["y"]) == (123.5, -50)

    await client.post("/api/funnel/layout/reset", headers=PANEL)
    blocks = await _blocks(client)
    assert (blocks["help"]["x"], blocks["help"]["y"]) == (None, None)


# ---------------------------------------------------------------------------
#  Доступ
# ---------------------------------------------------------------------------


async def test_viewer_sees_but_cannot_change(client, session):
    await _login(client, session, role=AdminRole.viewer)
    blocks = await _blocks(client)
    assert "start" in blocks

    assert (await _patch(client, "start", text="Взлом")).status_code == 403
    assert (await client.post("/api/funnel/blocks", json={}, headers=PANEL)).status_code == 403
    assert (await _upload(client, "start")).status_code == 403


async def test_requires_login(client, session):
    response = await client.get("/api/funnel", headers=PANEL)
    assert response.status_code == 401


# ---------------------------------------------------------------------------
#  Ссылка на оплату: отдельным сообщением и только живая
# ---------------------------------------------------------------------------


@pytest.fixture
def paid_prodamus(monkeypatch, offer):
    """Продамус, который отдаёт ссылку и запоминает, что ему прислали."""
    captured: dict = {}

    async def fake_post(url, fields):
        captured["url"] = url
        captured["fields"] = fields
        return 200, "https://demo.payform.ru/pay/abc123"

    monkeypatch.setattr(prodamus_api, "_post", fake_post)
    monkeypatch.setattr(settings, "payment_provider", "prodamus")
    monkeypatch.setattr(settings, "prodamus_form_url", "https://demo.payform.ru")
    monkeypatch.setattr(settings, "prodamus_secret_key", "test_secret")
    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")
    return captured


async def test_pay_button_goes_to_tariff_card(client, session, dispatcher, bot, paid_yookassa):
    await _tariff(session)
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)

    bad = await _patch(client, key, buttons=[{"text": "Купить", "kind": "pay", "target": "нет"}])
    assert bad.status_code == 400

    good = await _patch(client, key, text="Берите", command="/deal",
                        buttons=[{"text": "Купить", "kind": "pay", "target": "full"}])
    assert good.status_code == 200, good.text
    assert (await client.get("/api/funnel", headers=PANEL)).json()["tariffs"] == [
        {"value": "full", "label": "Полный доступ"}
    ]

    await _publish(client)
    await dispatcher.feed_update(bot, incoming("/deal"))
    assert _buttons(_last_with_markup(bot)) == [("Купить", "buy:full")]

    # Платёж создаётся только дальше: ссылка не должна сгореть в этом сообщении
    await dispatcher.feed_update(bot, pressed("buy:full"))
    assert (await session.scalars(select(Payment))).all() == []


async def test_pay_button_without_tariff_is_hidden(client, session, dispatcher, bot):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client)
    await _patch(client, key, text="Т", command="/deal",
                 buttons=[{"text": "Купить", "kind": "pay", "target": None}])
    await dispatcher.feed_update(bot, incoming("/deal"))
    assert bot.last_buttons == []


async def test_video_note_has_no_caption_text_follows(client, session, dispatcher, bot):
    from aiogram.methods import SendVideoNote
    from aiogram.types import VideoNote

    original = bot.__class__.__call__

    async def answer(self, method, request_timeout=None):
        if isinstance(method, SendVideoNote):
            self.calls.append(method)
            return Message(
                message_id=len(self.calls) + 1000,
                date=datetime.now(timezone.utc),
                chat=Chat(id=MASTER, type="private"),
                from_user=User(id=42, is_bot=True, first_name="bot"),
                video_note=VideoNote(file_id="tg-note", file_unique_id="n", length=240, duration=5),
            )
        return await original(self, method, request_timeout)

    bot.__class__.__call__ = answer
    try:
        await _login(client, session)
        await _blocks(client)
        key = await _new_block(client)
        await _patch(client, key, text="Смотрите", command="/note",
                     buttons=[{"text": "Назад", "kind": "block", "target": "start"}])
        response = await client.post(
            f"/api/funnel/blocks/{key}/media?kind=video_note",
            files={"file": ("n.mp4", b"x", "video/mp4")}, headers=PANEL,
        )
        assert response.status_code == 200, response.text

        await _publish(client)
        await dispatcher.feed_update(bot, incoming("/note"))
    finally:
        bot.__class__.__call__ = original

    assert any(isinstance(c, SendVideoNote) for c in bot.calls)
    assert isinstance(bot.calls[-1], SendMessage)
    assert bot.calls[-1].text == "Смотрите"
    assert _buttons(bot.calls[-1]) == [("Назад", "blk:start")]
    media = (await session.scalars(select(BotMedia))).one()
    await session.refresh(media)
    assert media.file_id == "tg-note"


async def test_duplicate_copies_content_not_command(client, session):
    await _login(client, session)
    await _blocks(client)
    key = await _new_block(client, x=10, y=20, title="Оригинал")
    await _patch(client, key, text="Текст", command="/orig",
                 buttons=[{"text": "Тарифы", "kind": "block", "target": "start"}])
    await _upload(client, key)

    response = await client.post(f"/api/funnel/blocks/{key}/duplicate", headers=PANEL)
    assert response.status_code == 201, response.text
    new = response.json()["key"]

    blocks = await _blocks(client)
    copy, source = blocks[new], blocks[key]
    assert copy["title"] == "Оригинал (копия)" and copy["text"] == "Текст"
    assert copy["command"] is None and (copy["x"], copy["y"]) == (50, 60)
    assert copy["buttons"][0]["target"] == "start"
    assert copy["buttons"][0]["id"] != source["buttons"][0]["id"]
    assert copy["media"]["filename"] == "cover.png"
    assert copy["media"]["id"] != source["media"]["id"]

    # Удаление копии не трогает файл оригинала
    assert (await client.delete(f"/api/funnel/blocks/{new}", headers=PANEL)).status_code == 200
    assert (await _blocks(client))[key]["media"] is not None


async def test_system_block_cannot_be_duplicated(client, session):
    await _login(client, session)
    await _blocks(client)
    assert (await client.post("/api/funnel/blocks/start/duplicate", headers=PANEL)).status_code == 400


async def test_card_shows_real_buttons_bot_will_add(client, session):
    """На карточке настоящие тарифы, каналы и файлы, а не «Кнопки каналов»."""
    from app.models import Channel, ProductFile

    await _tariff(session)
    session.add_all([
        Channel(chat_id=-1001, title="Длинное имя канала", button_title="Уроки",
                invite_url="https://t.me/+a", bot_is_admin=True, is_active=True),
        Channel(chat_id=-1002, title="Выключен", invite_url="https://t.me/+b",
                bot_is_admin=True, is_active=False),
        ProductFile(title="Методичка", filename="m.pdf", data=b"x"),
    ])
    await session.commit()
    await _login(client, session)
    blocks = await _blocks(client)

    assert blocks["start"]["auto"][0]["items"] == ["Полный доступ · 2490 ₽"]
    access = {row["label"]: row for row in blocks["access"]["auto"]}
    assert access["Каналы"]["items"] == ["Уроки"]
    assert access["Файлы"]["items"] == ["Методичка"]
    assert access["Каналы"]["when"] == "только купленные"


async def test_new_blocks_get_distinct_titles(client, session):
    await _login(client, session)
    await _blocks(client)
    first = await _new_block(client, source="start")
    second = await _new_block(client, source="start")

    blocks = await _blocks(client)
    assert (blocks[first]["title"], blocks[second]["title"]) == ("Сообщение 1", "Сообщение 2")
    labels = [b["text"] for b in blocks["start"]["buttons"] if b["kind"] == "block"]
    assert labels == ["Подробнее", "Сообщение 1", "Сообщение 2"]


async def test_custom_buttons_under_tariff_card(client, session, dispatcher, bot):
    await _tariff(session)
    await _login(client, session)
    await _blocks(client)
    response = await _patch(client, "invoice",
                            buttons=[*(await _blocks(client))["invoice"]["buttons"],
                                     {"text": "Вопрос?", "kind": "block", "target": "help"}])
    assert response.status_code == 200, response.text

    await _publish(client)
    await dispatcher.feed_update(bot, pressed("buy:full"))
    # Без адреса с https страницу оплаты открыть негде: кнопка только предупредит
    assert _buttons(_last_with_markup(bot)) == [
        ("Оплатить 2490 ₽", "pay:full"),
        ("Вопрос?", "blk:help"),
    ]
    await dispatcher.feed_update(bot, pressed("pay:full"))
    assert "настраивается" in bot.alerts[-1]


async def test_more_system_blocks_accept_buttons_and_media(client, session):
    await _login(client, session)
    blocks = await _blocks(client)
    for key in ("invoice", "receipt", "followups_stopped"):
        assert blocks[key]["custom_buttons"] is True, key
    for key in ("invoice", "followups_stopped"):
        assert blocks[key]["media_allowed"] is True, key
    assert blocks["access"]["media_allowed"] is False


# ---------------------------------------------------------------------------
#  Рассылка как блок: свои кнопки, вложение, имя каждого получателя
# ---------------------------------------------------------------------------


async def _draft(client) -> str:
    response = await client.post("/api/broadcasts/draft", headers=PANEL)
    assert response.status_code == 201, response.text
    return response.json()["key"]


async def test_broadcast_draft_is_a_hidden_block(client, session):
    await _login(client, session)
    key = await _draft(client)
    assert key.startswith("bc")

    blocks = await _blocks(client)
    assert key not in blocks  # на холсте рассылок нет
    # и кнопкой в неё не попасть
    custom = await _new_block(client)
    bad = await _patch(client, custom, buttons=[{"text": "x", "kind": "block", "target": key}])
    assert bad.status_code == 400

    draft = (await client.get(f"/api/broadcasts/draft/{key}", headers=PANEL)).json()["block"]
    assert draft["buttons"][0]["target"] == "start"
    assert draft["media_allowed"] is True and draft["custom_buttons"] is True


async def test_broadcast_with_buttons_media_and_names(client, session, engine, bot):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models import BotUser, BroadcastMessage, Job
    from app.services import jobs
    from app.services.sender import Sender

    await _tariff(session)
    session.add_all([BotUser(id=MASTER, first_name="Анна"), BotUser(id=MASTER + 1, first_name="Борис")])
    await session.commit()
    await _login(client, session)
    await _blocks(client)

    key = await _draft(client)
    response = await _patch(
        client, key, text="{name}, новый урок!",
        buttons=[
            {"text": "Смотреть", "kind": "url", "url": "https://t.me/+a"},
            {"text": "Купить", "kind": "pay", "target": "full"},
        ],
    )
    assert response.status_code == 200, response.text
    assert (await _upload(client, key)).status_code == 200

    made = await client.post(
        "/api/broadcasts/send", json={"segment": "all", "draft": key, "name": "Урок"}, headers=PANEL
    )
    assert made.status_code == 202, made.text
    job = await session.get(Job, made.json()["id"])
    assert job.payload["block"] == key and job.payload["text"] == "{name}, новый урок!"

    factory = async_sessionmaker(engine, expire_on_commit=False)
    report = await jobs._run_broadcast(bot, factory, Sender(bot, rate_per_second=1000), job)
    assert report["sent"] == 2

    photos = [c for c in bot.calls if isinstance(c, SendPhoto)]
    assert sorted(p.caption for p in photos) == ["Анна, новый урок!", "Борис, новый урок!"]
    # Файл загружен один раз, второму — по file_id
    assert sum(isinstance(p.photo, str) for p in photos) == 1
    assert _buttons(photos[0]) == [("Смотреть", "https://t.me/+a"), ("Купить", "buy:full")]

    saved = (await session.scalars(select(BroadcastMessage))).all()
    assert len(saved) == 2  # отзыв рассылки найдёт оба сообщения


async def test_broadcast_draft_test_send(client, session, monkeypatch, bot):
    from app.api.routers import broadcasts
    from app.models import AppSetting, BotUser

    session.add(BotUser(id=MASTER, first_name="Анна"))
    session.add(AppSetting(key=broadcasts.TESTERS_KEY, value=str(MASTER)))
    await session.commit()
    await _login(client, session)
    key = await _draft(client)
    await _patch(client, key, text="Привет, {name}")

    import app.telegram_api as telegram_api

    monkeypatch.setattr(telegram_api, "make_bot", lambda: bot)
    response = await client.post("/api/broadcasts/test", json={"draft": key}, headers=PANEL)
    assert response.status_code == 200, response.text
    assert bot.last_text == "Привет, Анна"


async def test_empty_draft_cannot_be_sent(client, session):
    from app.models import BotUser

    session.add(BotUser(id=MASTER, first_name="Анна"))
    await session.commit()
    await _login(client, session)
    key = await _draft(client)
    response = await client.post("/api/broadcasts/send", json={"segment": "all", "draft": key},
                                 headers=PANEL)
    assert response.status_code == 400
    wrong = await client.post("/api/broadcasts/send", json={"segment": "all", "draft": "start"},
                              headers=PANEL)
    assert wrong.status_code == 400


async def test_stale_broadcast_drafts_are_dropped(client, session):
    from datetime import timedelta

    from sqlalchemy import update

    from app.models import BotBlock
    from app.services.settings_service import now_local

    await _login(client, session)
    old = await _draft(client)
    await session.execute(
        update(BotBlock).where(BotBlock.key == old).values(updated_at=now_local() - timedelta(days=8))
    )
    await session.commit()

    fresh = await _draft(client)
    keys = set((await session.scalars(select(BotBlock.key))).all())
    assert old not in keys and fresh in keys


async def test_media_preview_needs_login(client, session):
    await _login(client, session)
    key = await _new_block(client)
    await _upload(client, key)
    media_id = (await _blocks(client))[key]["media"]["id"]

    ok = await client.get(f"/api/media/{media_id}")
    assert ok.status_code == 200 and ok.content == PNG
    assert ok.headers["content-type"] == "image/png"

    client.cookies.clear()
    assert (await client.get(f"/api/media/{media_id}")).status_code == 401


async def test_provider_switch_does_not_reuse_previous_provider_link(session, paid_prodamus, monkeypatch):
    from app.services import payments, users

    tariff = await _tariff(session)
    user, _created = await users.get_or_create_user(session, User(id=MASTER, is_bot=False, first_name="Мастер"))
    monkeypatch.setattr(settings, "payment_provider", "prodamus")
    payment = await payments.create(session, user, tariff)
    await session.commit()
    assert payment.provider == "prodamus"
    monkeypatch.setattr(settings, "payment_provider", "yookassa")
    assert await payments.reusable(session, user, tariff) is None
