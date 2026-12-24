"""Гибкий состав тарифа: любой канал, файл в любом сочетании.

Проверяется главное: человек получает ровно то, за что заплатил. Не
меньше (деньги взяты) и не больше (чужой канал или файл бесплатно).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from aiogram.methods import AnswerCallbackQuery, SendDocument
from sqlalchemy import select

from app import access_codes
from app.enums import JobType, PaymentStatus
from app.models import BotUser, Channel, Entitlement, Job, Payment, ProductFile, Tariff
from app.services import channels as channel_service
from app.services import entitlements, jobs, payments, segments
from app.services.sender import SendResult
from tests.test_bot_flow import MASTER, dispatcher, incoming, pressed  # noqa: F401
from tests.test_funnel import MediaBot, bot  # noqa: F401
from tests.test_panel import PANEL, _login

pytestmark = pytest.mark.anyio

THIRD = "channel:-1003"


async def _three_channels(session):
    rows = [
        Channel(chat_id=-1000 - n, title=f"Канал {n}", invite_url=f"https://t.me/+c{n}",
                bot_is_admin=True, is_active=True, sort_order=n)
        for n in (1, 2, 3)
    ]
    session.add_all(rows)
    await session.commit()
    return rows


async def _file(session, title="Методичка", data=b"%PDF-1.4 x") -> ProductFile:
    item = ProductFile(title=title, filename="guide.pdf", mime="application/pdf",
                       size=len(data), data=data)
    session.add(item)
    await session.commit()
    return item


async def _user(session, user_id=MASTER) -> BotUser:
    user = BotUser(id=user_id, first_name="Мастер")
    session.add(user)
    await session.commit()
    return user


async def _paid(session, user, tariff) -> Payment:
    payment = Payment(
        user_id=user.id, idempotence_key=f"k{tariff.id}", provider_payment_id=f"p{tariff.id}",
        amount=tariff.price, status=PaymentStatus.pending,
        tariff_id=tariff.id, tariff_code=tariff.code, tariff_title=tariff.title,
    )
    session.add(payment)
    await session.commit()
    return payment


# ---------------------------------------------------------------------------
#  Состав в панели
# ---------------------------------------------------------------------------


async def test_tariff_combines_anything(client, session):
    await _login(client, session)
    await _three_channels(session)
    item = await _file(session)
    code = access_codes.file(item.id)

    made = await client.post(
        "/api/products",
        json={"title": "Всё сразу", "price": "5000", "grants": [THIRD, code, THIRD]},
        headers=PANEL,
    )
    assert made.status_code == 201, made.text
    tariff = await session.get(Tariff, made.json()["id"])
    assert tariff.grants == [THIRD, code]

    data = (await client.get("/api/products")).json()
    assert {o["kind"] for o in data["options"]} == {"channel", "file"}
    row = next(p for p in data["products"] if p["id"] == tariff.id)
    assert row["grants_labels"] == ["Канал: Канал 3", "Файл: Методичка"]
    assert data["files"][0]["tariffs"] == ["Всё сразу"]


@pytest.mark.parametrize("bad", ["course", "channel:-999", "file:999", "что-то"])
async def test_unknown_position_rejected(client, session, bad):
    await _login(client, session)
    await _three_channels(session)
    made = await client.post(
        "/api/products", json={"title": "Т", "price": "10", "grants": [bad]}, headers=PANEL
    )
    assert made.status_code == 400


# ---------------------------------------------------------------------------
#  Файлы в панели
# ---------------------------------------------------------------------------


async def _upload(client, title="Прайс", data=b"%PDF-1.4 y", name="price.pdf"):
    return await client.post(
        "/api/products/files",
        data={"title": title},
        files={"file": (name, data, "application/pdf")},
        headers=PANEL,
    )


async def test_file_upload_rules(client, session, monkeypatch):
    await _login(client, session)

    made = await _upload(client)
    assert made.status_code == 201, made.text
    stored = await session.get(ProductFile, made.json()["id"])
    assert (stored.title, stored.filename, stored.size) == ("Прайс", "price.pdf", 10)

    assert (await _upload(client, title="   ")).status_code == 400
    assert (await _upload(client, title="я" * 25)).status_code == 400
    assert (await _upload(client, data=b"")).status_code == 400

    from app.api.routers import products

    monkeypatch.setattr(products, "FILE_LIMIT", 5)
    assert (await _upload(client, data=b"x" * 6)).status_code == 400


async def test_rename_and_replace_resets_telegram_copy(client, session):
    await _login(client, session)
    item = await _file(session)
    item.file_id = "old-telegram-id"
    await session.commit()

    assert (await client.patch(f"/api/products/files/{item.id}", json={"title": "Новое"},
                               headers=PANEL)).status_code == 200
    replaced = await client.post(
        f"/api/products/files/{item.id}/replace",
        files={"file": ("v2.pdf", b"%PDF-2", "application/pdf")},
        headers=PANEL,
    )
    assert replaced.status_code == 200, replaced.text

    await session.refresh(item)
    await session.refresh(item, ["data"])
    assert (item.title, item.filename, item.data, item.file_id) == ("Новое", "v2.pdf", b"%PDF-2", None)


async def test_file_in_tariff_or_bought_stays(client, session):
    await _login(client, session)
    item = await _file(session)
    code = access_codes.file(item.id)
    tariff = Tariff(code="f", title="С файлом", price=Decimal("10"), grants=[code])
    session.add(tariff)
    await session.commit()

    refused = await client.delete(f"/api/products/files/{item.id}", headers=PANEL)
    assert refused.status_code == 400 and "С файлом" in refused.json()["detail"]

    tariff.grants = ["file:1"]
    await _user(session)
    await entitlements.grant(session, MASTER, code)
    await session.commit()
    refused = await client.delete(f"/api/products/files/{item.id}", headers=PANEL)
    assert refused.status_code == 400 and "купили" in refused.json()["detail"]

    await entitlements.revoke(session, MASTER, code, reason="возврат")
    await session.commit()
    assert (await client.delete(f"/api/products/files/{item.id}", headers=PANEL)).status_code == 200


async def test_viewer_cannot_touch_files(client, session):
    from app.admin_auth.models import AdminRole

    await _login(client, session, role=AdminRole.viewer)
    assert (await _upload(client)).status_code == 403


# ---------------------------------------------------------------------------
#  Выдача после оплаты
# ---------------------------------------------------------------------------


async def test_payment_grants_exactly_the_composition(session):
    await _three_channels(session)
    item = await _file(session)
    code = access_codes.file(item.id)
    user = await _user(session)
    tariff = Tariff(code="mix", title="Набор", price=Decimal("10"), grants=[THIRD, code])
    session.add(tariff)
    await session.commit()

    await payments._grant(session, await _paid(session, user, tariff))
    await session.commit()

    assert await entitlements.active_features(session, user.id) == {THIRD, code}
    # Ссылка на канал уходит для любого канала, а не только для «первого курса»
    assert await session.scalar(select(Job).where(Job.type == JobType.channel_invite)) is not None

    only = await channel_service.active(session, await entitlements.active_features(session, user.id))
    assert [c.chat_id for c in only] == [-1003]


async def test_file_only_tariff_needs_no_channel_job(session):
    item = await _file(session)
    user = await _user(session)
    tariff = Tariff(code="pdf", title="PDF", price=Decimal("10"),
                    grants=[access_codes.file(item.id)])
    session.add(tariff)
    await session.commit()

    await payments._grant(session, await _paid(session, user, tariff))
    await session.commit()
    assert await session.scalar(select(Job).where(Job.type == JobType.channel_invite)) is None


class _Sender:
    def __init__(self):
        self.sent = []

    async def send(self, user_id, text, markup=None):
        self.sent.append((user_id, text, markup))
        return SendResult(ok=True)


async def test_file_is_delivered_right_after_payment(session, bot):
    item = await _file(session)
    code = access_codes.file(item.id)
    user = await _user(session)
    tariff = Tariff(code="pdf", title="PDF", price=Decimal("10"), grants=[code])
    session.add(tariff)
    await session.commit()
    payment = await _paid(session, user, tariff)
    await payments._grant(session, payment)
    await session.commit()

    sender = _Sender()
    await jobs._notify_payment(session, bot, sender, {"payment_id": payment.id})

    assert "Оплата прошла" in sender.sent[0][1] and "Методичка: файл" in sender.sent[0][1]
    documents = [c for c in bot.calls if isinstance(c, SendDocument)]
    assert len(documents) == 1 and documents[0].caption == "Методичка"
    await session.refresh(item)
    assert item.file_id == "tg-doc-1"


async def test_failed_file_does_not_fail_payment_notice(session):
    """Файл не ушёл: задача не падает, иначе сообщение об оплате пришло бы дважды."""

    class Broken(MediaBot):
        async def __call__(self, method, request_timeout=None):  # type: ignore[override]
            if isinstance(method, SendDocument):
                raise RuntimeError("telegram down")
            return await super().__call__(method, request_timeout)

    item = await _file(session)
    user = await _user(session)
    tariff = Tariff(code="pdf", title="PDF", price=Decimal("10"),
                    grants=[access_codes.file(item.id)])
    session.add(tariff)
    await session.commit()
    payment = await _paid(session, user, tariff)
    await payments._grant(session, payment)
    await session.commit()

    broken = Broken()
    try:
        result = await jobs._notify_payment(session, broken, _Sender(), {"payment_id": payment.id})
    finally:
        await broken.session.close()
    assert result == "сообщение об оплате отправлено"


# ---------------------------------------------------------------------------
#  Бот
# ---------------------------------------------------------------------------


async def test_menu_shows_only_owned(session, dispatcher, bot):
    await _three_channels(session)
    item = await _file(session)
    await _user(session)
    for code in (THIRD, access_codes.file(item.id)):
        await entitlements.grant(session, MASTER, code)
    await session.commit()

    await dispatcher.feed_update(bot, incoming("/menu"))

    assert "✓ Канал 3: закрытый канал" in bot.last_text
    assert "✓ Методичка: файл" in bot.last_text
    assert "Канал 1" not in bot.last_text
    assert bot.last_buttons == ["https://t.me/+c3", f"file:{item.id}"]


async def test_owner_downloads_file_and_copy_is_reused(session, dispatcher, bot):
    item = await _file(session)
    await _user(session)
    await entitlements.grant(session, MASTER, access_codes.file(item.id))
    await session.commit()

    await dispatcher.feed_update(bot, pressed(f"file:{item.id}"))
    await dispatcher.feed_update(bot, pressed(f"file:{item.id}"))

    documents = [c for c in bot.calls if isinstance(c, SendDocument)]
    assert len(documents) == 2
    assert not isinstance(documents[0].document, str)
    assert documents[1].document == "tg-doc-1"


async def test_stranger_cannot_get_file(session, dispatcher, bot):
    """Подделанное нажатие: файл не куплен, значит не отдаём."""
    item = await _file(session)
    await _user(session)

    await dispatcher.feed_update(bot, pressed(f"file:{item.id}"))

    assert not any(isinstance(c, SendDocument) for c in bot.calls)
    alerts = [c for c in bot.calls if isinstance(c, AnswerCallbackQuery)]
    assert alerts[-1].show_alert and "после покупки" in alerts[-1].text


async def test_revoked_file_is_closed(session, dispatcher, bot):
    item = await _file(session)
    code = access_codes.file(item.id)
    await _user(session)
    await entitlements.grant(session, MASTER, code)
    await entitlements.revoke(session, MASTER, code, reason="возврат")
    await session.commit()

    await dispatcher.feed_update(bot, pressed(f"file:{item.id}"))
    assert not any(isinstance(c, SendDocument) for c in bot.calls)


async def test_bad_file_press_is_harmless(session, dispatcher, bot):
    await dispatcher.feed_update(bot, pressed("file:abc"))
    await dispatcher.feed_update(bot, pressed("file:999999"))
    assert not any(isinstance(c, SendDocument) for c in bot.calls)


async def test_owned_tariff_not_offered_or_sold_twice(session, dispatcher, bot):
    item = await _file(session)
    code = access_codes.file(item.id)
    session.add(Tariff(code="pdf", title="PDF", price=Decimal("10"), grants=[code], is_active=True))
    await session.commit()
    await _user(session)
    await entitlements.grant(session, MASTER, code)
    await session.commit()

    await dispatcher.feed_update(bot, pressed("buy:pdf"))
    assert (await session.scalars(select(Payment))).all() == []
    assert f"file:{item.id}" in bot.last_buttons


async def test_channel_access_survives_relisting(session):
    """Канал убрали и добавили заново: новая строка, но купленный доступ тот же."""
    rows = await _three_channels(session)
    user = await _user(session)
    await entitlements.grant(session, user.id, THIRD)
    await session.delete(rows[2])
    await session.commit()

    session.add(Channel(chat_id=-1003, title="Канал 3", invite_url="https://t.me/+new",
                        bot_is_admin=True, is_active=True))
    await session.commit()

    owned = await entitlements.active_features(session, user.id)
    assert [c.invite_url for c in await channel_service.active(session, owned)] == ["https://t.me/+new"]


async def test_join_request_checks_exact_channel(session):
    """Купленный канал не открывает соседний."""
    rows = await _three_channels(session)
    user = await _user(session)
    await entitlements.grant(session, user.id, rows[0].access_code)
    await session.commit()

    assert await entitlements.has(session, user.id, rows[0].access_code)
    assert not await entitlements.has(session, user.id, rows[1].access_code)


# ---------------------------------------------------------------------------
#  Старые данные и сегменты
# ---------------------------------------------------------------------------


async def test_old_style_code_is_inert(session):
    user = await _user(session)
    session.add(Entitlement(user_id=user.id, feature="course"))
    await session.commit()
    assert await entitlements.active_features(session, user.id) == set()

    tariff = Tariff(code="o", title="Старый", price=Decimal("1"), grants=["course", "file:1"])
    assert tariff.features == ["file:1"]


async def test_old_card_row_is_readable(client, session):
    await _login(client, session)
    user = await _user(session)
    session.add(Entitlement(user_id=user.id, feature="course"))
    await session.commit()

    card = (await client.get(f"/api/users/{user.id}")).json()
    assert card["entitlements"][0]["feature_label"] == "Позиция удалена"


async def test_tariff_without_positions_cannot_go_on_sale(client, session):
    await _login(client, session)
    tariff = Tariff(code="o", title="Старый", price=Decimal("5"), grants=["course"], is_active=False)
    session.add(tariff)
    await session.commit()

    response = await client.patch(f"/api/products/{tariff.id}", json={"is_active": True}, headers=PANEL)
    assert response.status_code == 400


async def test_retired_segment_reaches_nobody(session):
    """Рассылка по сегменту, которого больше нет, не должна уйти всем."""
    await _user(session)
    for key in ("course", "nonsense", "owns:drop table"):
        segment = segments.get(key)
        assert segment.mailable is False
        assert await segments.count_recipients(session, segment) == 0
    # Пустой ключ — это «все»: так приходит список без фильтра
    assert await segments.count_recipients(session, segments.get("")) == 1


async def test_owner_segments_for_each_channel_and_file(client, session):
    await _login(client, session)
    await _three_channels(session)
    item = await _file(session)
    user = await _user(session)
    await entitlements.grant(session, user.id, THIRD)
    await session.commit()

    listing = {s.key: s for s in await segments.listing(session)}
    assert f"owns:{THIRD}" in listing and f"owns:{access_codes.file(item.id)}" in listing
    assert list(listing)[-1] == "blocked"

    chosen = segments.get(f"owns:{THIRD}")
    assert await segments.count_recipients(session, chosen) == 1
    assert await segments.count_recipients(session, segments.get("owns:channel:-1001")) == 0

    # Кривой код не даёт доступа ко «всем» через подстановку
    assert segments.get("owns:drop table").mailable is False

    page = (await client.get("/api/users?segment=owns:channel:-1003")).json()
    assert page["segment"] == "owns:channel:-1003" and len(page["people"]) == 1


async def test_overview_warns_about_broken_sold_channel(client, session):
    await _login(client, session)
    rows = await _three_channels(session)
    rows[2].is_active = False
    session.add(Tariff(code="t", title="Т", price=Decimal("5"), grants=[THIRD], is_active=True))
    await session.commit()

    from app.services import stats

    assert await stats.courses_without_channel(session) == [{"code": THIRD, "title": "Канал 3"}]


async def test_journey_counts_path_purchases_and_joins(client, session):
    from app.enums import ChannelMemberStatus
    from app.models import BotBlockView, ChannelMember
    from app.services import stats
    from app.services.settings_service import now_local

    rows = await _three_channels(session)
    user = await _user(session)
    other = await _user(session, user_id=MASTER + 1)
    item = await _file(session)
    tariff = Tariff(code="mix", title="Первый курс", price=Decimal("2490"),
                    grants=[rows[0].access_code, access_codes.file(item.id)])
    session.add(tariff)
    session.add_all([
        BotBlockView(block_key="invoice", user_id=user.id),
        BotBlockView(block_key="invoice", user_id=other.id),
    ])
    await session.commit()

    payment = await _paid(session, user, tariff)
    await payments._grant(session, payment)
    payment.status = PaymentStatus.succeeded
    payment.paid_at = now_local()
    session.add(ChannelMember(user_id=user.id, channel_id=rows[0].id,
                              status=ChannelMemberStatus.approved, decided_at=now_local()))
    await session.commit()

    path = await stats.journey(session)
    assert [s.value for s in path["steps"]] == [2, 2, 1, 1]
    assert path["tariffs"] == [{
        "title": "Первый курс", "buyers": 1, "amount": 2490.0,
        "includes": ["Канал: Канал 1", "Файл: Методичка"],
    }]
    by_title = {item["title"]: item for item in path["access"]}
    assert by_title["Канал: Канал 1"] == {
        "title": "Канал: Канал 1", "kind": "channel", "got": 1, "used": 1,
        "missing": 0, "segment": "notjoined:channel:-1001",
    }
    assert by_title["Файл: Методичка"]["got"] == 1 and by_title["Файл: Методичка"]["used"] is None

    await _login(client, session)
    data = (await client.get("/api/overview")).json()
    assert data["journey"]["conversion"] == 50.0
    assert data["journey"]["steps"][2]["share_of_previous"] == 50.0


async def test_paid_but_not_joined_is_visible_and_mailable(client, session):
    from app.enums import ChannelMemberStatus
    from app.models import ChannelMember
    from app.services import stats
    from app.services.settings_service import now_local

    rows = await _three_channels(session)
    inside = await _user(session)
    outside = await _user(session, user_id=MASTER + 1)
    code = rows[0].access_code
    for person in (inside, outside):
        await entitlements.grant(session, person.id, code)
    session.add(ChannelMember(user_id=inside.id, channel_id=rows[0].id,
                              status=ChannelMemberStatus.approved, decided_at=now_local()))
    await session.commit()

    path = await stats.journey(session)
    entry = next(item for item in path["access"] if item["title"] == "Канал: Канал 1")
    assert (entry["got"], entry["used"], entry["missing"]) == (2, 1, 1)

    chosen = segments.get(entry["segment"])
    assert chosen.mailable and await segments.count_recipients(session, chosen) == 1
    ids = (await session.scalars(segments.recipient_ids_query(chosen))).all()
    assert ids == [outside.id]

    await _login(client, session)
    bell = (await client.get("/api/overview/warnings", headers=PANEL)).json()["warnings"]
    assert any("ещё не вошли в канал" in w["text"] for w in bell)
    listing = (await client.get("/api/broadcasts", headers=PANEL)).json()["segments"]
    assert any(s["key"] == entry["segment"] and s["count"] == 1 for s in listing)


async def test_user_card_has_step_per_owned_channel(client, session):
    from app.enums import ChannelMemberStatus
    from app.models import ChannelMember
    from app.services.settings_service import now_local

    rows = await _three_channels(session)
    user = await _user(session)
    for row in rows[:2]:
        await entitlements.grant(session, user.id, row.access_code)
    session.add(ChannelMember(user_id=user.id, channel_id=rows[0].id,
                              status=ChannelMemberStatus.approved, decided_at=now_local()))
    await session.commit()

    await _login(client, session)
    card = (await client.get(f"/api/users/{user.id}", headers=PANEL)).json()
    steps = [(c["title"], c["joined"]) for c in card["channels"]]
    assert steps == [("Канал 1", True), ("Канал 2", False)]
