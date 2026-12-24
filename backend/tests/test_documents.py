"""Образцы оферты и политики: заготовка не должна уйти к покупателям."""

from __future__ import annotations

import re

import pytest

from app.api.public_docs import to_html
from app.config import settings
from app.enums import ConsentKind
from app.models import AppSetting
from app.services import documents, settings_service
from tests.test_panel import PANEL, _login


async def _sample(client, kind: str) -> str:
    rows = (await client.get("/api/documents", headers=PANEL)).json()["documents"]
    return next(row["sample"] for row in rows if row["kind"] == kind)


@pytest.mark.parametrize("kind", [kind.value for kind in ConsentKind])
async def test_sample_is_published_only_when_filled(client, session, monkeypatch, kind):
    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")
    monkeypatch.setattr(settings, "bot_username", "my_bot")
    session.add(AppSetting(key="support_contact", value="@anna_help"))
    await session.commit()
    settings_service.invalidate_cache()
    await _login(client, session)
    text = await _sample(client, kind)
    assert "@my_bot" in text and "@anna_help" in text and "{" not in text

    async def save(body: str, publish: bool = True, new_version: bool = False):
        return await client.post(
            f"/api/documents/{kind}", headers=PANEL,
            json={"title": "", "body": body, "publish": publish, "new_version": new_version},
        )

    refused = await save(text)
    assert refused.status_code == 400 and "[ВПИШИТЕ: ФИО" in refused.json()["detail"]
    assert (await client.get(f"/{kind}")).status_code == 404
    # Черновик с пропусками сохранить можно
    assert (await save(text, publish=False)).status_code == 200
    # Оборванная скобка не прячет пропуск
    assert (await save("Продавец [впишите: имя")).status_code == 400
    assert (await save("  ")).status_code == 400

    filled = re.sub(r"\[ВПИШИТЕ[^\]]*\]", "Анна", text)
    first = await save(filled)
    assert first.status_code == 200 and first.json()["url"].endswith("?v=1")
    page = await client.get(f"/{kind}")
    assert page.status_code == 200 and "ВПИШИТЕ" not in page.text
    assert (await save(filled, new_version=True)).json()["url"].endswith("?v=2")


async def test_unknown_values_become_blanks(session, monkeypatch):
    monkeypatch.setattr(settings, "admin_public_url", "")
    monkeypatch.setattr(settings, "bot_username", "")
    for kind in ConsentKind:
        text = await documents.sample(session, kind)
        assert "[ВПИШИТЕ: @имя бота]" in text and "[ВПИШИТЕ: контакт поддержки]" in text
        html = to_html(text)
        assert "##" not in html and '<span class="num">1.1.</span>' in html
    assert "<li>принимать оплату" in to_html(await documents.sample(session, ConsentKind.privacy))
