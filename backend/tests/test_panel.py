"""Панель администратора.

Проверяется не «отвечает ли обработчик», а то, ради чего панель
переносилась и что в ней поменялось под наш продукт:

    вход            сессия на сервере, чужая форма не проходит, наблюдатель
                    ничего не меняет
    сводка          воронка «зашли → открыли тариф → купили», предупреждения
                    про курс без канала и про неотправленные чеки
    доступы         открыть и закрыть руками, человеку уходит сообщение
    тарифы          нулевую цену не включить, пустой состав не сохранить
    каналы          найденные ботом и добавленные вручную
    чеки            уходят через очередь и только по оплаченному
    документы       /offer и /privacy открываются только после публикации
                    текста в панель
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.admin_auth import config as auth_config
from app.admin_auth import service as auth_service
from app.admin_auth.models import AdminAccount, AdminRole
from app.enums import JobType, PaymentStatus
from app.models import BotUser, Channel, Entitlement, Job, Payment, ProductFile, Tariff
from app.services import settings_service as cfg

pytestmark = pytest.mark.anyio

PANEL = {"X-Panel": "1"}


async def _login(client, session, *, role=AdminRole.owner, telegram_id=900001):
    """Войти в панель, минуя Telegram: сессия открывается так же, как
    после успешного входа через OpenID Connect."""
    session.add(AdminAccount(telegram_id=telegram_id, name="Оператор", role=role))
    await session.commit()
    token = await auth_service.open_session(session, telegram_id, ip=None, user_agent="test")
    await session.commit()
    client.cookies.set(auth_config.COOKIE_NAME, token)


async def _two_channels(session) -> None:
    session.add_all([
        Channel(chat_id=-1001, title="Первый", bot_is_admin=True),
        Channel(chat_id=-1002, title="Второй", bot_is_admin=True),
        ProductFile(id=1, title="Методичка", filename="a.pdf", mime="application/pdf",
                    size=3, data=b"%PD"),
    ])
    await session.commit()


async def _buyer(session, *, user_id=700100, paid=True, code="course",
                 grants=("channel:-1001", "file:1"), price="2490") -> tuple[BotUser, Payment, Tariff]:
    user = BotUser(id=user_id, first_name="Мастер", username=f"m{user_id}")
    tariff = await session.scalar(select(Tariff).where(Tariff.code == code))
    if tariff is None:
        tariff = Tariff(code=code, title="Первый курс", price=Decimal(price),
                        grants=list(grants), is_active=True)
        session.add(tariff)
    session.add(user)
    await session.flush()

    payment = Payment(
        user_id=user.id,
        idempotence_key=f"k-{user_id}",
        provider_payment_id=f"yk-{user_id}",
        amount=Decimal(price),
        status=PaymentStatus.succeeded if paid else PaymentStatus.pending,
        tariff_id=tariff.id,
        tariff_code=tariff.code,
        tariff_title=tariff.title,
    )
    if paid:
        from app.services.settings_service import now_local

        payment.paid_at = now_local()
    session.add(payment)
    await session.commit()
    return user, payment, tariff


# ---------------------------------------------------------------------------
#  Вход и защита
# ---------------------------------------------------------------------------


async def test_panel_closed_without_session(client, session):
    for path in ("/api/auth/me", "/api/overview", "/api/users", "/api/payments"):
        assert (await client.get(path)).status_code == 401, path


async def test_session_opens_panel(client, session):
    await _login(client, session)
    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert (await client.get("/api/overview")).status_code == 200


async def test_foreign_form_cannot_change_anything(client, session):
    """Без заголовка панели изменение не проходит: так отсекается
    подделка запроса с чужого сайта."""
    await _login(client, session)
    user, _, _ = await _buyer(session)

    response = await client.post(f"/api/users/{user.id}/grant", json={"feature": "channel:-1002"})
    assert response.status_code == 403


async def test_viewer_only_reads(client, session):
    await _login(client, session, role=AdminRole.viewer)
    user, _, _ = await _buyer(session)

    assert (await client.get("/api/users")).status_code == 200
    blocked = await client.post(
        f"/api/users/{user.id}/grant", json={"feature": "channel:-1002"}, headers=PANEL
    )
    assert blocked.status_code == 403


async def test_emergency_owner_enters_without_account(client, session, monkeypatch):
    """Telegram id из OWNER_IDS входит владельцем, даже если учётку
    отключили по ошибке: панель нельзя закрыть изнутри."""
    from app.config import settings

    monkeypatch.setattr(settings, "owner_ids_raw", "900777")
    token = await auth_service.open_session(session, 900777, ip=None, user_agent="test")
    await session.commit()
    client.cookies.set(auth_config.COOKIE_NAME, token)

    me = (await client.get("/api/auth/me")).json()
    assert me["role"] == "owner"


# ---------------------------------------------------------------------------
#  Сводка
# ---------------------------------------------------------------------------


async def test_overview_funnel_is_ours(client, session):
    await _login(client, session)
    await _buyer(session)
    await _buyer(session, user_id=700101, paid=False)
    session.add(BotUser(id=700102, first_name="Гость"))
    await session.commit()

    data = (await client.get("/api/overview?period=all")).json()
    assert data["totals"] == {"users": 3, "opened": 2, "buyers": 1}
    assert data["journey"]["steps"][0]["value"] == 3
    # Плитка и список людей, куда она ведёт, показывают одно число
    listed = (await client.get("/api/users")).json()["segments"]
    people = {item["key"]: item["count"] for item in listed}
    for tile in data["branches"]:
        assert people[tile["segment"]] == tile["value"], tile["title"]


async def test_overview_warns_about_course_without_channel(client, session):
    """Курс продаётся, а канала нет: покупатель заплатит и не получит
    ссылку. Это первое, что должна увидеть владелец."""
    await _login(client, session)
    await _buyer(session)

    texts = [item["text"] for item in (await client.get("/api/overview")).json()["warnings"]]
    assert any("продаётся, а рабочего канала" in text for text in texts)
    assert any("Чек из «Моего налога» не отправлен" in text for text in texts)


async def test_working_channel_removes_warning(client, session):
    await _login(client, session)
    await _buyer(session)
    session.add(Channel(chat_id=-1001, title="Первый",
                        invite_url="https://t.me/+g", bot_is_admin=True, is_active=True))
    await session.commit()

    texts = [item["text"] for item in (await client.get("/api/overview")).json()["warnings"]]
    assert not any("продаётся, а рабочего канала" in text for text in texts)


# ---------------------------------------------------------------------------
#  Доступы руками
# ---------------------------------------------------------------------------


async def test_grant_opens_access_and_tells_the_person(client, session):
    await _login(client, session)
    await _two_channels(session)
    user, _, _ = await _buyer(session)

    response = await client.post(
        f"/api/users/{user.id}/grant", json={"feature": "channel:-1002"}, headers=PANEL
    )
    assert response.status_code == 202

    right = await session.scalar(
        select(Entitlement).where(Entitlement.user_id == user.id,
                                  Entitlement.feature == "channel:-1002")
    )
    assert right is not None and right.granted_by == 900001

    job = await session.scalar(select(Job).where(Job.type == JobType.grant_access))
    assert job is not None and job.payload["user_id"] == user.id


async def test_revoke_needs_reason_and_keeps_history(client, session):
    await _login(client, session)
    await _two_channels(session)
    user, _, _ = await _buyer(session)
    await client.post(f"/api/users/{user.id}/grant", json={"feature": "channel:-1002"}, headers=PANEL)

    short = await client.post(f"/api/users/{user.id}/revoke",
                              json={"feature": "channel:-1002", "reason": "x"}, headers=PANEL)
    assert short.status_code == 400

    done = await client.post(f"/api/users/{user.id}/revoke",
                             json={"feature": "channel:-1002", "reason": "возврат денег"}, headers=PANEL)
    assert done.status_code == 200

    right = await session.scalar(
        select(Entitlement).where(Entitlement.user_id == user.id,
                                  Entitlement.feature == "channel:-1002")
    )
    assert right.revoked_at is not None and right.revoke_reason == "возврат денег"


async def test_user_card_lists_features_to_grant(client, session):
    await _login(client, session)
    await _two_channels(session)
    user, payment, _ = await _buyer(session)

    card = (await client.get(f"/api/users/{user.id}")).json()
    assert {item["code"] for item in card["features"]} == {"channel:-1001", "channel:-1002", "file:1"}
    assert card["payments"][0]["tariff_title"] == "Первый курс"


# ---------------------------------------------------------------------------
#  Тарифы
# ---------------------------------------------------------------------------


async def test_zero_price_tariff_cannot_go_on_sale(client, session):
    await _login(client, session)
    tariff = Tariff(code="second", title="Второй", price=Decimal("0"),
                    grants=["channel:-1002"], is_active=False)
    session.add(tariff)
    await session.commit()

    refused = await client.patch(f"/api/products/{tariff.id}", json={"is_active": True}, headers=PANEL)
    assert refused.status_code == 400

    ok = await client.patch(f"/api/products/{tariff.id}",
                            json={"price": "1990", "is_active": True}, headers=PANEL)
    assert ok.status_code == 200
    await session.refresh(tariff)
    assert tariff.is_active and str(tariff.price) == "1990.00"


async def test_tariff_must_open_something(client, session):
    await _login(client, session)
    await _two_channels(session)
    _, _, tariff = await _buyer(session)

    empty = await client.patch(f"/api/products/{tariff.id}", json={"grants": []}, headers=PANEL)
    assert empty.status_code == 400

    changed = await client.patch(f"/api/products/{tariff.id}",
                                 json={"grants": ["channel:-1001", "file:1", "channel:-1001"]}, headers=PANEL)
    assert changed.status_code == 200
    await session.refresh(tariff)
    assert tariff.grants == ["channel:-1001", "file:1"]


# ---------------------------------------------------------------------------
#  Каналы
# ---------------------------------------------------------------------------


async def test_channel_without_bot_rights_stays_off(client, session):
    await _login(client, session)
    channel = Channel(chat_id=-1002, title="Второй",
                      invite_url="https://t.me/+f", bot_is_admin=False, is_active=False)
    session.add(channel)
    await session.commit()

    refused = await client.post(f"/api/channels/{channel.id}/toggle",
                                json={"active": True}, headers=PANEL)
    assert refused.status_code == 400

    listing = (await client.get("/api/channels")).json()
    assert listing["channels"][0]["status_label"] == "бот не администратор"


async def test_channel_in_tariff_cannot_be_removed(client, session):
    await _login(client, session)
    await _two_channels(session)
    tariff = Tariff(code="one", title="Первый", price=Decimal("100"), grants=["channel:-1001"])
    session.add(tariff)
    await session.commit()

    listing = (await client.get("/api/channels")).json()["channels"]
    first = next(item for item in listing if item["chat_id"] == -1001)
    assert first["tariffs"] == ["Первый"]

    refused = await client.delete(f"/api/channels/{first['id']}", headers=PANEL)
    assert refused.status_code == 400 and "Первый" in refused.json()["detail"]

    other = next(item for item in listing if item["chat_id"] == -1002)
    assert (await client.delete(f"/api/channels/{other['id']}", headers=PANEL)).status_code == 200


# ---------------------------------------------------------------------------
#  Чеки
# ---------------------------------------------------------------------------


async def test_receipt_goes_through_the_queue(client, session):
    await _login(client, session)
    _, payment, _ = await _buyer(session)

    response = await client.post(
        f"/api/payments/{payment.id}/receipt",
        json={"url": "https://lknpd.nalog.ru/api/v1/receipt/1/print"},
        headers=PANEL,
    )
    assert response.status_code == 202

    job = await session.scalar(select(Job).where(Job.type == JobType.send_receipt))
    assert job is not None and job.payload["payment_id"] == payment.id
    await session.refresh(payment)
    assert payment.receipt_sent_at is None  # отметку ставит бот после отправки


async def test_receipt_only_for_paid_and_https(client, session):
    await _login(client, session)
    _, unpaid, _ = await _buyer(session, paid=False)
    _, paid, _ = await _buyer(session, user_id=700200)

    assert (await client.post(f"/api/payments/{unpaid.id}/receipt",
                              json={"url": "https://lknpd.nalog.ru/x"}, headers=PANEL)).status_code == 400
    assert (await client.post(f"/api/payments/{paid.id}/receipt",
                              json={"url": "lknpd.nalog.ru/x"}, headers=PANEL)).status_code == 400


async def test_waiting_receipts_filter(client, session):
    await _login(client, session)
    await _buyer(session)

    data = (await client.get("/api/payments?status=no_receipt")).json()
    assert data["no_receipt"] == 1
    assert len(data["payments"]) == 1


# ---------------------------------------------------------------------------
#  Документы
# ---------------------------------------------------------------------------


async def test_offer_page_opens_only_after_publishing(client, session):
    """Пока оферта не опубликована, страницы нет; после — текст из панели."""
    assert (await client.get("/offer")).status_code == 404

    await _login(client, session)
    saved = await client.post(
        "/api/documents/offer",
        json={"title": "Договор оферты", "body": "Новый текст оферты из панели.",
              "publish": True, "new_version": False},
        headers=PANEL,
    )
    assert saved.status_code == 200

    after = await client.get("/offer")
    assert after.status_code == 200
    assert "Новый текст оферты из панели" in after.text
    assert after.headers["cache-control"].startswith("no-store")


# ---------------------------------------------------------------------------
#  Обмен кода с Telegram
# ---------------------------------------------------------------------------


def test_oidc_server_side_address_resolves():
    """Адрес обмена кода на токен собирается без ошибок.

    Этот путь упал на живом сервере: модуль входа брал функцию из
    app.telegram_api ленивым импортом внутри функции, и обычный импорт
    модуля этого не замечал. Человек подтверждал вход в Telegram и
    получал Internal Server Error.
    """
    from app.admin_auth import oidc

    address = oidc._server_side("/token")
    assert address.endswith("/token")
    assert address.startswith("https://")


# ---------------------------------------------------------------------------
#  Тарифы: создать и удалить
# ---------------------------------------------------------------------------


async def test_new_tariff_is_created_off_with_readable_code(client, session):
    await _login(client, session)
    await _two_channels(session)

    made = await client.post(
        "/api/products",
        json={"title": "Курс по лепке цветов", "price": "2990", "grants": ["channel:-1002", "file:1"]},
        headers=PANEL,
    )
    assert made.status_code == 201

    tariff = await session.scalar(select(Tariff).where(Tariff.id == made.json()["id"]))
    assert tariff.code == "kurs_po_lepke_tsvetov"
    assert tariff.is_active is False
    assert tariff.grants == ["channel:-1002", "file:1"]

    # Второй с тем же названием получает свободный код, а не ошибку
    again = await client.post(
        "/api/products",
        json={"title": "Курс по лепке цветов", "grants": ["channel:-1002"]},
        headers=PANEL,
    )
    second = await session.scalar(select(Tariff).where(Tariff.id == again.json()["id"]))
    assert second.code == "kurs_po_lepke_tsvetov_2"


async def test_new_tariff_must_open_something(client, session):
    await _login(client, session)
    refused = await client.post("/api/products", json={"title": "Пустой", "grants": []}, headers=PANEL)
    assert refused.status_code == 400


async def test_tariff_with_payments_cannot_be_deleted(client, session):
    """По тарифу платили — удалить нельзя, только снять с продажи."""
    await _login(client, session)
    _, _, tariff = await _buyer(session)

    refused = await client.delete(f"/api/products/{tariff.id}", headers=PANEL)
    assert refused.status_code == 400
    assert await session.get(Tariff, tariff.id) is not None


async def test_unused_tariff_can_be_deleted(client, session):
    await _login(client, session)
    await _two_channels(session)
    made = await client.post("/api/products", json={"title": "Пробный", "grants": ["file:1"]}, headers=PANEL)

    gone = await client.delete(f"/api/products/{made.json()['id']}", headers=PANEL)
    assert gone.status_code == 200
    assert await session.scalar(select(Tariff).where(Tariff.code == "probnyy")) is None


# ---------------------------------------------------------------------------
#  Каналы: добавить вручную
# ---------------------------------------------------------------------------


async def test_invite_link_is_not_a_channel_reference(client, session):
    """По ссылке-приглашению канал не найти — панель объясняет, что делать."""
    await _login(client, session)
    refused = await client.post("/api/channels", json={"ref": "https://t.me/+AbCdEf"}, headers=PANEL)
    assert refused.status_code == 400
    assert "добавьте снова" in refused.json()["detail"]


async def test_channel_reference_is_parsed():
    from app.api.routers.channels import _parse_ref

    assert _parse_ref("@lepka") == "@lepka"
    assert _parse_ref("lepka") == "@lepka"
    assert _parse_ref("https://t.me/lepka") == "@lepka"
    assert _parse_ref("-1001234567890") == -1001234567890


# ---------------------------------------------------------------------------
#  Документы попадают в панель
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
#  Рассылки: отложенная отправка
# ---------------------------------------------------------------------------


async def test_broadcast_can_be_scheduled(client, session):
    from datetime import timedelta

    from app.services.settings_service import now_local

    await _login(client, session)
    session.add(BotUser(id=700900, first_name="Клиент"))
    await session.commit()

    when = (now_local() + timedelta(hours=3)).replace(tzinfo=None, second=0, microsecond=0)
    made = await client.post(
        "/api/broadcasts/send",
        json={"segment": "all", "text": "Привет", "name": "Ноябрь", "send_at": when.isoformat()},
        headers=PANEL,
    )
    assert made.status_code == 202, made.text
    assert "запланирована" in made.json()["message"]

    job = await session.get(Job, made.json()["id"])
    assert job.run_after is not None and job.payload["name"] == "Ноябрь"

    # Запланированная не мешает отправить сейчас
    now = await client.post("/api/broadcasts/send", json={"segment": "all", "text": "Сейчас"},
                            headers=PANEL)
    assert now.status_code == 202, now.text
    # А две «сейчас» подряд — мешают
    again = await client.post("/api/broadcasts/send", json={"segment": "all", "text": "Ещё"},
                              headers=PANEL)
    assert again.status_code == 409

    listing = (await client.get("/api/broadcasts", headers=PANEL)).json()
    names = {item["name"] for item in listing["history"]}
    assert "Ноябрь" in names
    scheduled = next(item for item in listing["history"] if item["name"] == "Ноябрь")
    assert scheduled["run_after"] and scheduled["segment_title"] == "Все в боте"


@pytest.mark.parametrize("shift_hours", [-1, 24 * 40])
async def test_broadcast_schedule_bounds(client, session, shift_hours):
    from datetime import timedelta

    from app.services.settings_service import now_local

    await _login(client, session)
    session.add(BotUser(id=700901, first_name="Клиент"))
    await session.commit()
    when = (now_local() + timedelta(hours=shift_hours)).replace(tzinfo=None)
    response = await client.post(
        "/api/broadcasts/send",
        json={"segment": "all", "text": "Т", "send_at": when.isoformat()},
        headers=PANEL,
    )
    assert response.status_code == 400


async def test_scheduled_broadcast_can_be_cancelled(client, session):
    from datetime import timedelta

    from app.enums import JobStatus
    from app.services.settings_service import now_local

    await _login(client, session)
    session.add(BotUser(id=700902, first_name="Клиент"))
    await session.commit()
    when = (now_local() + timedelta(days=1)).replace(tzinfo=None)
    made = await client.post("/api/broadcasts/send",
                             json={"segment": "all", "text": "Т", "send_at": when.isoformat()},
                             headers=PANEL)
    job_id = made.json()["id"]
    assert (await client.post(f"/api/broadcasts/{job_id}/cancel", headers=PANEL)).status_code == 200
    job = await session.get(Job, job_id)
    await session.refresh(job)
    assert job.status is JobStatus.cancelled


async def test_bell_gets_warnings_without_whole_overview(client, session):
    await _login(client, session)
    response = await client.get("/api/overview/warnings", headers=PANEL)
    assert response.status_code == 200
    assert isinstance(response.json()["warnings"], list)


async def test_label_metrics_match_overview(client, session):
    from datetime import datetime, timezone

    from app.models import BotBlockView
    from app.enums import PaymentStatus

    await _login(client, session)
    created = await client.post(
        "/api/sources", json={"code": "vk_post", "title": "Пост"}, headers=PANEL
    )
    assert created.status_code == 201, created.text

    session.add_all([
        BotUser(id=801, first_name="Метка", source_code="vk_post"),
        BotUser(id=802, first_name="Сам"),
    ])
    await session.flush()
    session.add(BotBlockView(block_key="invoice", user_id=801))
    session.add(Payment(
        user_id=801, idempotence_key="lbl", amount=Decimal("100"),
        status=PaymentStatus.succeeded, paid_at=datetime.now(timezone.utc),
    ))
    await session.commit()

    page = (await client.get("/api/sources?days=30")).json()
    label = page["sources"][0]["funnel"]
    assert label == {"started": 1, "opened": 1, "clicked": 1, "paid": 1, "conversion": 100.0}
    assert page["direct"] == {"started": 1, "opened": 0, "clicked": 0, "paid": 0, "conversion": 0.0}
    assert "spent" not in page["sources"][0]

    overview = (await client.get("/api/overview?period=30")).json()
    steps = {step["key"]: step["value"] for step in overview["journey"]["steps"]}
    for key in ("started", "opened", "clicked", "paid"):
        assert steps[key] == label[key] + page["direct"][key]

    saved = await client.patch(
        f"/api/sources/{page['sources'][0]['id']}", json={"title": "Новый", "note": ""}, headers=PANEL
    )
    assert saved.status_code == 200


@pytest.mark.parametrize("who", ["--5", "²", "9" * 30, "-"])
async def test_strange_numbers_are_not_a_failure(client, session, who):
    await _login(client, session)
    for path in ("/api/auth/staff", "/api/broadcasts/testers"):
        answer = await client.post(path, json={"who": who, "role": "viewer"}, headers=PANEL)
        assert answer.status_code in (400, 404, 409, 422), path
    assert (await client.get("/api/users", params={"search": who})).status_code == 200


async def test_export_keeps_names_as_text(client, session):
    """Имя человек придумывает сам: оно не станет формулой и не сорвёт выгрузку."""
    await _login(client, session)
    await _buyer(session)
    session.add(BotUser(id=700103, first_name='=HYPERLINK("http://x","Приз")'))
    session.add(BotUser(id=700104, first_name="Ан\x0bна"))
    await session.commit()

    answer = await client.get("/api/export/users")
    assert answer.status_code == 200
    book = load_workbook(BytesIO(answer.content))
    cells = [cell for row in book.active.iter_rows() for cell in row]
    assert not [cell for cell in cells if cell.data_type == "f"]
    values = {cell.value for cell in cells}
    assert '=HYPERLINK("http://x","Приз")' in values and "Анна" in values


async def test_tariff_keeps_kopecks_and_checks_markup(client, session):
    await _login(client, session)
    tariff = Tariff(code="t", title="Курс", price=Decimal("199.50"), grants=["file:1"])
    session.add(tariff)
    await session.commit()
    rows = (await client.get("/api/overview")).json()["products"]
    assert rows[0]["price_label"] == "199,50 ₽"

    url = f"/api/products/{tariff.id}"
    bad = await client.patch(url, json={"description": "<b>не закрыт"}, headers=PANEL)
    assert bad.status_code == 400 and "Описание" in bad.json()["detail"]
    good = await client.patch(url, json={"description": "<b>Да</b>"}, headers=PANEL)
    assert good.status_code == 200


def test_oidc_takes_only_the_telegram_number():
    from app.admin_auth import oidc

    assert oidc.telegram_id({"sub": "1234123412341234123", "id": 987654321}) == 987654321
    with pytest.raises(oidc.OidcError):
        oidc.telegram_id({"sub": "987654321"})


async def test_wrong_field_is_explained_in_russian(client, session):
    """FastAPI отвечает списком на английском, а панель показывает текст как есть."""
    await _login(client, session)
    long = await client.post("/api/products", json={"title": "я" * 300}, headers=PANEL)
    assert long.status_code == 422
    assert long.json()["detail"] == "Название: не длиннее 200 знаков."

    word = await client.post("/api/products", json={"title": "А", "price": "дорого"}, headers=PANEL)
    assert word.json()["detail"] == "Цена: нужно число."


async def test_card_shows_who_only_looked_at_the_price(client, session):
    from app.models import BotBlockView, BotUser

    await _login(client, session)
    session.add(BotUser(id=700900, first_name="Мария"))
    await session.commit()
    before = (await client.get("/api/users/700900")).json()["person"]
    session.add(BotBlockView(user_id=700900, block_key="invoice"))
    await session.commit()
    after = (await client.get("/api/users/700900")).json()
    assert before["opened_at"] is None
    assert after["person"]["opened_at"] and after["payments"] == []


async def test_waiting_broadcast_cannot_vanish_silently(client, session):
    """Убрать из истории можно только законченную: иначе рассылка пропала бы молча."""
    from app.enums import JobStatus, JobType
    from app.models import Job

    await _login(client, session)
    job = Job(type=JobType.broadcast, payload={"text": "привет"})
    session.add(job)
    await session.commit()
    assert (await client.delete(f"/api/broadcasts/{job.id}", headers=PANEL)).status_code == 409
    job.status = JobStatus.cancelled
    await session.commit()
    assert (await client.delete(f"/api/broadcasts/{job.id}", headers=PANEL)).status_code == 200


async def test_journal_reads_in_russian(client, session):
    """В журнале человека ни ключей базы, ни кодов: только слова."""
    from app.enums import EventKind
    from app.models import BotUser, Channel, Tariff
    from app.services import events

    await _login(client, session)
    session.add(BotUser(id=700901, first_name="Мария"))
    session.add(Tariff(code="jr1", title="Акварель", price=490, grants=["channel:-100700901"]))
    session.add(Channel(chat_id=-100700901, title="Закрытый канал"))
    await session.flush()
    for kind, payload in (
        (EventKind.start, {"source": "vk"}),
        (EventKind.payment_succeeded, {"payment_id": 7, "amount": "490.50", "tariff": "jr1",
                                       "features": [], "tokens": 20}),
        (EventKind.payment_canceled, {"payment_id": 8, "tariff": "gone"}),
        (EventKind.admin_action, {"action": "grant", "feature": "channel:-100700901", "by": "@anna"}),
        (EventKind.consent_given, {"kind": "offer", "document_url": "https://a.b/c", "context": "payment:7"}),
        (EventKind.followup_sent, {"step_id": 3, "audience": "all"}),
    ):
        await events.log_event(session, kind, 700901, payload)
    await session.commit()

    card = (await client.get("/api/users/700901")).json()
    lines = {item["kind"]: item["payload"] for item in card["timeline"]}
    assert lines == {
        "start": "метка vk",
        "payment_succeeded": "заказ №7 · Акварель · 490,50 ₽ · 20 токенов",
        "payment_canceled": "заказ №8 · тариф удалён",
        "admin_action": "открыл доступ · Канал: Закрытый канал · @anna",
        "consent_given": "Договор оферты",
        "followup_sent": "",
    }


async def test_panel_times_are_in_project_zone(client, session):
    """Время с сервера всегда со смещением проекта: панель показывает его как есть."""
    await _login(client, session)
    row = (await client.get("/api/auth/sessions")).json()["sessions"][0]
    assert row["created_at"] == datetime.fromisoformat(row["created_at"]).astimezone(cfg.tz()).isoformat()
    assert not row["created_at"].endswith("+00:00")


async def test_recheck_answers_in_plain_words(client, session, monkeypatch):
    """Кнопка «Проверить» в заказах: ни кодов, ни английского ответа ЮKassa."""
    from app.config import settings
    from app.services import yookassa_api

    await _login(client, session)
    _, payment, _ = await _buyer(session, user_id=700902, paid=False)
    payment.provider = "yookassa"
    await session.commit()
    url = f"/api/payments/{payment.id}/recheck"

    monkeypatch.setattr(settings, "yookassa_shop_id", "")
    refused = await client.post(url, headers=PANEL)
    assert refused.status_code == 400 and "не подключена" in refused.json()["detail"]

    async def bad_keys(provider_id):
        raise yookassa_api.YooKassaError("401 invalid_credentials", status=401)

    monkeypatch.setattr(settings, "yookassa_shop_id", "1")
    monkeypatch.setattr(settings, "yookassa_secret_key", "x")
    monkeypatch.setattr(yookassa_api, "get_payment", bad_keys)
    refused = await client.post(url, headers=PANEL)
    assert refused.status_code == 502
    assert refused.json()["detail"].startswith("ЮKassa не приняла ключи")

    async def still_waiting(provider_id):
        return {"id": provider_id, "status": "pending", "metadata": {}}

    monkeypatch.setattr(yookassa_api, "get_payment", still_waiting)
    answer = await client.post(url, headers=PANEL)
    assert answer.json()["message"] == f"Заказ №{payment.id} проверен: ожидает оплаты."


@pytest.mark.parametrize("provider,receipt_by", [("prodamus", "provider"), ("yookassa", "provider"),
                                                ("yookassa", "seller")])
async def test_receipt_by_hand_is_only_for_self_employed_with_yookassa(
    client, session, provider, receipt_by
):
    """У ИП с ЮKassa и у всех с Prodamus чек уходит сам: второй был бы лишним."""
    await _login(client, session)
    _, payment, _ = await _buyer(session, user_id=700903)
    payment.provider, payment.receipt_by = provider, receipt_by
    await session.commit()
    answer = await client.post(f"/api/payments/{payment.id}/receipt", headers=PANEL,
                               json={"url": "https://lknpd.nalog.ru/api/v1/receipt/1/print"})
    assert answer.status_code == 400
    waiting = (await client.get("/api/payments?status=no_receipt")).json()
    assert waiting["payments"] == [] and waiting["no_receipt"] == 0
