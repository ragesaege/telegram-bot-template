"""Конструктор блоков в настоящем браузере: мышь, холст, запросы к серверу.

Данные настоящие (сериализатор API и реестр системных блоков), подменён
только ответ сервера. Тест проверяет то, что нельзя увидеть из кода:
карточка идёт за мышью, линия соединяет, карточки не наезжают при
настоящих размерах.

Нужны Playwright и установленные зависимости панели. Без них пропускается.
Запуск: python -m pytest tests/test_funnel_canvas_e2e.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from app.api.routers.funnel import MEDIA_KINDS, _serialize  # noqa: E402
from app.models import BotBlock  # noqa: E402
from app.services import bot_blocks  # noqa: E402

ADMIN = Path(__file__).resolve().parents[2] / "frontend" / "admin"
ME = {
    "username": "a", "display_name": "Анна", "role": "owner", "role_label": "Владелец",
    "id": 1, "can_edit": True, "is_owner": True, "telegram_id": 1,
    "project_name": "Школа рисования",
}


@pytest.fixture(scope="module")
def server():
    npx = shutil.which("npx")
    if npx is None or not (ADMIN / "node_modules").exists():
        pytest.skip("нет node_modules панели")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    process = subprocess.Popen(
        # --bypass-lock: панель может быть уже запущена рядом, npm run dev
        [npx, "vite", "--port", str(port), "--strictPort", "--host", "127.0.0.1", "--bypass-lock"],
        cwd=ADMIN, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(120):
            if process.poll() is not None:
                pytest.fail("панель не запустилась, причину покажет: npx vite")
            try:
                urllib.request.urlopen(url, timeout=1).close()
                break
            except OSError:
                time.sleep(0.5)
        else:
            pytest.fail("панель не запустилась")
        yield url
    finally:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False
            )
        else:
            process.terminate()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        try:
            launched = playwright.chromium.launch()
        except sync_api.Error:
            pytest.skip("браузер Playwright не установлен")
        yield launched
        launched.close()


def _data() -> dict:
    rows = []
    for spec in bot_blocks.SPECS:
        block = bot_blocks._from_spec(spec)
        rows.append(BotBlock(key=spec.key, system=True, title=spec.title, text=block.text,
                             buttons=block.buttons, fragments=block.fragments, x=None, y=None))
    rows.append(BotBlock(key="m1", system=False, title="Свободный", text="Текст блока",
                         buttons=[], fragments={}, x=None, y=None))
    rows.append(BotBlock(
        key="m2", system=False, title="Со стрелкой", text="Текст",
        buttons=[{"id": "c1", "text": "В справку", "kind": "block", "target": "help"}],
        fragments={}, x=None, y=None,
    ))
    for row in rows:
        row.published = bot_blocks.snapshot(row)
    return {
        "blocks": [_serialize(row, {"start": 57}, {}) for row in rows],
        "changes": 0,
        "media_kinds": [{"value": k, "label": v} for k, v in MEDIA_KINDS.items()],
        "tariffs": [{"value": "course", "label": "Первый курс"}],
    }


class Canvas:
    def __init__(self, page, base: str):
        self.page = page
        self.writes: list[tuple[str, str, dict]] = []
        self.errors: list[str] = []
        self.data = _data()
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        page.on("dialog", lambda dialog: dialog.accept())
        page.route(re.compile(re.escape(base) + "/api/"), self._answer)
        page.goto(f"{base}/funnel")
        page.wait_for_selector(".react-flow__node")
        page.wait_for_timeout(900)

    def _answer(self, route):
        request = route.request
        if "/api/auth/me" in request.url:
            return route.fulfill(json=ME)
        if request.method != "GET":
            try:
                body = json.loads(request.post_data or "{}")
            except (ValueError, UnicodeDecodeError):
                body = {}  # загрузка файла приходит формой, а не JSON
            self.writes.append((request.method, request.url.split("/api", 1)[1], body))
            answer = {"key": "new1", "message": "ок"} if request.url.endswith("/funnel/blocks") else {}
            return route.fulfill(json=answer)
        if "/api/funnel" in request.url:
            return route.fulfill(json=self.data)
        return route.fulfill(json={})

    def node(self, key: str):
        return self.page.locator(f'.react-flow__node[data-id="{key}"]')

    def handle(self, key: str, handle_id: str):
        box = self.node(key).locator(f'.react-flow__handle[data-handleid="{handle_id}"]').bounding_box()
        return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    def drag_line(self, x: float, y: float, to_x: float, to_y: float) -> None:
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(to_x, to_y, steps=12)
        self.page.wait_for_timeout(80)
        self.page.mouse.up()
        self.page.wait_for_timeout(300)

    def fit(self) -> None:
        self.page.locator(".react-flow__controls-fitview").click()
        self.page.wait_for_timeout(500)

    def empty_point(self) -> tuple[float, float]:
        """Точка холста, где нет ни карточки, ни панелей."""
        box = self.page.locator(".react-flow").bounding_box()
        return self.page.evaluate(
            """([left, top, width, height]) => {
                for (let y = top + height - 40; y > top + 40; y -= 24) {
                    for (let x = left + 40; x < left + width - 240; x += 24) {
                        const el = document.elementFromPoint(x, y)
                        if (el && el.closest('.react-flow__pane') && !el.closest('.react-flow__node')
                            && !el.closest('.react-flow__panel') && !el.closest('.react-flow__edge')) {
                            return [x, y]
                        }
                    }
                }
                return null
            }""",
            [box["x"], box["y"], box["width"], box["height"]],
        )


@pytest.fixture
def canvas(server, browser):
    page = browser.new_page(viewport={"width": 1600, "height": 950})
    yield Canvas(page, server)
    page.close()


def test_every_block_is_drawn_without_errors(canvas):
    for block in canvas.data["blocks"]:
        assert canvas.node(block["key"]).count() == 1, block["key"]
    assert canvas.errors == []


def test_views_counter_is_on_the_card(canvas):
    assert "57" in canvas.node("start").inner_text()


def test_cards_do_not_overlap_at_real_size(canvas):
    canvas.fit()
    boxes = {
        block["key"]: canvas.node(block["key"]).bounding_box() for block in canvas.data["blocks"]
    }
    keys = list(boxes)
    crossing = []
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            p, q = boxes[a], boxes[b]
            apart = (
                p["x"] + p["width"] <= q["x"] or q["x"] + q["width"] <= p["x"]
                or p["y"] + p["height"] <= q["y"] or q["y"] + q["height"] <= p["y"]
            )
            if not apart:
                crossing.append((a, b))
    assert crossing == []


def test_every_edge_has_an_arrowhead(canvas):
    edges = canvas.page.locator(".react-flow__edge path.react-flow__edge-path")
    assert edges.count() >= 5
    for index in range(edges.count()):
        assert edges.nth(index).get_attribute("marker-end")


def test_card_follows_the_mouse_on_every_step(canvas):
    canvas.fit()
    box = canvas.node("m1").bounding_box()
    x, y = box["x"] + 50, box["y"] + 10
    canvas.page.mouse.move(x, y)
    canvas.page.mouse.down()
    seen = []
    for step in range(1, 9):
        canvas.page.mouse.move(x + step * 12, y + step * 6)
        canvas.page.wait_for_timeout(25)
        seen.append(canvas.node("m1").evaluate("e => e.style.transform"))
    canvas.page.mouse.up()
    canvas.page.wait_for_timeout(200)

    assert len(set(seen)) == len(seen)  # без рывков и залипаний
    saved = [w for w in canvas.writes if w[1] == "/funnel/blocks/m1/position"]
    assert len(saved) == 1 and set(saved[0][2]) == {"x", "y"}


def test_dropping_on_a_card_creates_a_button(canvas):
    canvas.fit()
    x, y = canvas.handle("m1", "new")
    target = canvas.node("help").bounding_box()
    canvas.drag_line(x, y, target["x"] + target["width"] / 2, target["y"] + target["height"] / 2)

    assert canvas.writes[-1][:2] == ("PATCH", "/funnel/blocks/m1")
    new = canvas.writes[-1][2]["buttons"][-1]
    assert (new["kind"], new["target"]) == ("block", "help")


def test_system_only_block_refuses_connection(canvas):
    canvas.fit()
    x, y = canvas.handle("m1", "new")
    target = canvas.node("invoice").bounding_box()
    canvas.drag_line(x, y, target["x"] + target["width"] / 2, target["y"] + target["height"] / 2)

    assert [w for w in canvas.writes if w[0] == "PATCH"] == []
    assert canvas.page.get_by_text("кнопкой попасть нельзя").count() == 1


def test_block_cannot_link_to_itself(canvas):
    canvas.fit()
    x, y = canvas.handle("m1", "new")
    own = canvas.node("m1").bounding_box()
    canvas.drag_line(x, y, own["x"] + 40, own["y"] + 14)
    assert canvas.writes == []


def test_dropping_on_empty_space_creates_connected_block(canvas):
    canvas.fit()
    point = canvas.empty_point()
    assert point is not None
    x, y = canvas.handle("m1", "new")
    canvas.drag_line(x, y, point[0], point[1])

    assert canvas.writes[-1][:2] == ("POST", "/funnel/blocks")
    assert canvas.writes[-1][2]["source"] == "m1"


def test_cross_on_arrow_detaches_own_button(canvas):
    canvas.fit()
    edge = canvas.page.locator('button[aria-label="Отцепить кнопку"]')
    assert edge.count() == 1  # только у своей кнопки, у системных крестика нет
    edge.click()
    canvas.page.wait_for_timeout(300)

    assert canvas.writes[-1][:2] == ("PATCH", "/funnel/blocks/m2")
    assert canvas.writes[-1][2]["buttons"][0]["target"] is None


def test_double_click_still_detaches(canvas):
    canvas.fit()
    edge = canvas.page.locator('.react-flow__edge[data-id="btn:m2:c1"]')
    edge.locator(".react-flow__edge-interaction").dblclick(force=True)
    canvas.page.wait_for_timeout(300)
    assert canvas.writes[-1][:2] == ("PATCH", "/funnel/blocks/m2")


def test_empty_auto_groups_hidden(canvas):
    """Файлов нет — строки про файлы на карточке нет."""
    # В тестовых данных автокнопок нет совсем: ни одной группы на карточке
    assert "бот подставит сам" not in canvas.node("access").inner_text()


def test_flow_written_on_card(canvas):
    assert "Бот сам, ничего не куплено: → " in canvas.node("access").inner_text()


def test_card_opens_editor_and_saves_text(canvas):
    canvas.node("m1").click(position={"x": 50, "y": 10})
    area = canvas.page.locator("[role=dialog] textarea").first
    area.fill("Привет, {name}!")
    canvas.page.get_by_role("button", name="Сохранить").click()
    canvas.page.wait_for_timeout(300)

    method, path, body = canvas.writes[-1]
    assert (method, path, body["text"]) == ("PATCH", "/funnel/blocks/m1", "Привет, {name}!")


@pytest.mark.parametrize(
    "key", ["receipt", "invoice", "paid", "access", "help", "start"]
)
def test_name_placeholder_is_offered_everywhere(canvas, key):
    canvas.node(key).click(position={"x": 50, "y": 10})
    canvas.page.wait_for_timeout(200)
    assert canvas.page.locator("[role=dialog] button", has_text="{name}").count() == 1


def _action(canvas, label: str) -> None:
    canvas.page.locator("[role=dialog] label", has_text=label).locator("input[type=radio]").check()


def _save(canvas) -> dict:
    canvas.page.get_by_role("button", name="Сохранить").click()
    canvas.page.wait_for_timeout(300)
    return canvas.writes[-1][2]["buttons"][-1]


def test_button_actions_like_in_constructor(canvas):
    canvas.node("m1").click(position={"x": 50, "y": 10})
    canvas.page.get_by_role("button", name="Добавить кнопку").click()
    canvas.page.locator("[role=dialog] input[placeholder='Подпись кнопки']").fill("Дальше")

    _action(canvas, "Переход по ссылке")
    canvas.page.locator("[role=dialog] input[placeholder='https://…']").fill("https://a.ru")
    saved = _save(canvas)
    assert (saved["kind"], saved["url"]) == ("url", "https://a.ru")

    _action(canvas, "Переход к оплате")
    canvas.page.locator("[role=dialog]").get_by_text("Выберите тариф", exact=True).click()
    canvas.page.locator("[role=dialog]").get_by_text("Первый курс", exact=True).last.click()
    saved = _save(canvas)
    assert (saved["kind"], saved["target"]) == ("pay", "course")

    _action(canvas, "Переход к следующему блоку")
    assert canvas.page.locator("[role=dialog]").get_by_text("Выберите блок", exact=True).count() == 1


def test_toolbar_copies_block(canvas):
    canvas.fit()
    canvas.node("m1").hover(position={"x": 50, "y": 10})
    canvas.page.wait_for_timeout(200)
    canvas.page.get_by_role("button", name="Копировать блок").click()
    canvas.page.wait_for_timeout(300)
    assert canvas.writes[-1][:2] == ("POST", "/funnel/blocks/m1/duplicate")


def test_delete_asks_in_dialog(canvas):
    canvas.fit()
    canvas.node("m1").hover(position={"x": 50, "y": 10})
    canvas.page.wait_for_timeout(200)
    canvas.page.locator(".react-flow__node-toolbar").get_by_role("button", name="Удалить блок").click()
    dialog = canvas.page.get_by_role("dialog", name="Удалить блок?")
    assert "Подписчики видят его до публикации" in dialog.inner_text()

    dialog.get_by_role("button", name="Отмена").click()
    assert canvas.page.get_by_role("dialog", name="Удалить блок?").count() == 0
    assert canvas.writes == []

    canvas.page.locator(".react-flow__node-toolbar").get_by_role("button", name="Удалить блок").click()
    canvas.page.get_by_role("dialog", name="Удалить блок?").get_by_role("button", name="Удалить").click()
    canvas.page.wait_for_timeout(300)
    assert canvas.writes[-1][:2] == ("DELETE", "/funnel/blocks/m1")


def test_system_block_has_no_copy(canvas):
    canvas.node("start").click(position={"x": 50, "y": 10})
    canvas.page.wait_for_timeout(200)
    assert canvas.page.get_by_role("button", name="Копировать блок").count() == 0


def test_add_content_menu_uploads_chosen_kind(canvas):
    canvas.fit()
    node = canvas.node("m1")
    node.get_by_role("button", name="Добавить контент").click()
    for title in ("Текст и кнопки", "Изображение", "Видео", "Видео-кружок", "Аудио", "Файл"):
        assert node.get_by_text(title, exact=True).count() == 1

    with canvas.page.expect_file_chooser() as chooser:
        node.get_by_text("Видео-кружок", exact=True).click()
    uploads = []
    canvas.page.on("request", lambda r: uploads.append(r.url) if "/media" in r.url else None)
    chooser.value.set_files({"name": "note.mp4", "mimeType": "video/mp4", "buffer": b"x"})
    canvas.page.wait_for_timeout(400)
    assert uploads and uploads[0].endswith("/funnel/blocks/m1/media?kind=video_note")


def test_add_content_text_opens_editor(canvas):
    canvas.fit()
    node = canvas.node("m1")
    node.get_by_role("button", name="Добавить контент").click()
    node.get_by_text("Текст и кнопки", exact=True).click()
    canvas.page.wait_for_timeout(200)
    assert canvas.page.locator("[role=dialog] textarea").first.input_value() == "Текст блока"


def test_preview_does_not_run_scripts(canvas):
    canvas.node("m1").click(position={"x": 50, "y": 10})
    canvas.page.locator("[role=dialog] textarea").first.fill('<img src=x onerror="window.__hacked=1">')
    canvas.page.wait_for_timeout(300)
    assert canvas.page.evaluate("window.__hacked") is None
    assert canvas.page.locator("[role=dialog] .whitespace-pre-wrap img").count() == 0


def test_system_block_has_no_delete_but_custom_has(canvas):
    canvas.node("start").click(position={"x": 50, "y": 10})
    canvas.page.wait_for_timeout(200)
    assert canvas.page.locator("[role=dialog]").get_by_role("button", name="Удалить блок").count() == 0
    canvas.page.keyboard.press("Escape")
    canvas.page.wait_for_timeout(200)
    canvas.node("m1").click(position={"x": 50, "y": 10})
    canvas.page.wait_for_timeout(200)
    assert canvas.page.locator("[role=dialog]").get_by_role("button", name="Удалить блок").count() == 1


def test_typed_text_is_not_lost(canvas):
    """Выделение мышью за край окна, Escape и загрузка файла правку не стирают."""
    page = canvas.page
    canvas.node("m1").click(position={"x": 50, "y": 10})
    field = page.locator("[role=dialog] textarea").first
    field.fill("Новый текст")

    box = field.bounding_box()
    page.mouse.move(box["x"] + 60, box["y"] + 12)
    page.mouse.down()
    page.mouse.move(3, 300, steps=5)
    page.mouse.up()
    assert field.input_value() == "Новый текст"

    page.locator("[role=dialog] input[type=file]").set_input_files(
        {"name": "a.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4"}
    )
    page.wait_for_timeout(300)
    assert field.input_value() == "Новый текст"

    page.evaluate("window.confirm = (text) => { window.__asked = text; return false }")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    assert "без сохранения" in page.evaluate("window.__asked")
    assert field.input_value() == "Новый текст"


def test_relayout_resets_positions(canvas):
    canvas.page.get_by_role("button", name="Расставить").click()
    canvas.page.wait_for_timeout(300)
    assert ("POST", "/funnel/layout/reset", {}) in canvas.writes


def test_phone_width_has_no_sideways_scroll(server, browser):
    page = browser.new_page(viewport={"width": 390, "height": 844})
    try:
        Canvas(page, server)
        assert page.evaluate("document.documentElement.scrollWidth") <= 390
    finally:
        page.close()


def test_delete_icon_shows_on_hover(canvas):
    canvas.fit()
    canvas.node("m1").hover(position={"x": 60, "y": 12})
    canvas.page.wait_for_timeout(200)
    canvas.page.get_by_role("button", name="Удалить блок").click()
    assert "Удалить блок?" in canvas.page.get_by_role("dialog", name="Удалить блок?").inner_text()


def test_system_block_explains_why_no_delete(canvas):
    canvas.fit()
    canvas.node("start").hover(position={"x": 60, "y": 12})
    canvas.page.wait_for_timeout(300)
    assert canvas.page.get_by_role("button", name="Удалить блок").count() == 0
    assert canvas.page.get_by_label("Удалить нельзя: системный блок").count() == 1
    canvas.page.get_by_role("button", name="Вернуть исходный текст").click()
    canvas.page.wait_for_timeout(300)
    assert ("POST", "/funnel/blocks/start/reset", {}) in canvas.writes


# ---------------------------------------------------------------------------
#  Лист «Напоминания»
# ---------------------------------------------------------------------------

REMINDER_BLOCK = {
    "key": "rem_x", "system": False, "title": "Напоминание 1", "hint": "",
    "text": "Привет, {name}", "default_text": None, "text_editable": True, "entry": [],
    "command": None, "placeholders": [{"name": "name", "hint": ""}], "fragments": [],
    "buttons": [
        {"id": "a", "text": "Посмотреть тарифы", "kind": "block", "target": "start", "url": None},
        {"id": "s", "text": "Не напоминать", "kind": "stop", "target": None, "url": None},
    ],
    "auto": [], "flows": [], "targetable": True, "custom_buttons": True, "media_allowed": True,
    "media": None, "views": 3, "x": None, "y": None,
}
REMINDERS = {
    "steps": [
        {"id": 7, "audience": "started", "position": 1, "delay_minutes": 48 * 60,
         "is_active": True, "reached": 3, "block": REMINDER_BLOCK},
    ],
    "audiences": [
        {"value": "started", "label": "Запустил бота и не купил", "after": "после запуска бота"},
        {"value": "abandoned_pay", "label": "Начал оплату и не оплатил", "after": "после начала оплаты"},
        {"value": "not_joined:5", "label": "Купил «Курс» и не вступил в канал", "after": "после покупки"},
    ],
    "enabled": True,
    "quiet_from": 22,
    "quiet_to": 9,
}


@pytest.fixture
def reminders(server, browser):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    writes = []

    def answer(route):
        request = route.request
        if "/api/auth/me" in request.url:
            return route.fulfill(json=ME)
        if request.method != "GET":
            writes.append((request.method, request.url.split("/api", 1)[1], json.loads(request.post_data or "{}")))
            return route.fulfill(json={})
        if "/api/followups" in request.url:
            return route.fulfill(json=REMINDERS)
        if "/api/funnel" in request.url:
            return route.fulfill(json=_data())
        return route.fulfill(json={"warnings": []})

    page.route(re.compile(re.escape(server) + "/api/"), answer)
    page.goto(f"{server}/funnel?sheet=reminders")
    page.wait_for_selector(".react-flow__node")
    page.wait_for_timeout(700)
    yield page, writes
    page.close()


def test_reminders_chain_is_drawn_with_delay(reminders):
    page, _ = reminders
    assert page.locator(".react-flow__node-step").count() == 1
    assert page.get_by_text("через 2 дня после запуска бота").count() == 1
    assert page.get_by_text("Добавить напоминание").count() == 3
    assert page.get_by_text("Купил «Курс» и не вступил в канал").count() == 1


def _open_reminder(page):
    page.locator(".react-flow__node-step").click(position={"x": 60, "y": 12})
    return page.get_by_role("dialog")


def test_reminder_edits_like_a_block_and_saves_its_trigger(reminders):
    page, writes = reminders
    dialog = _open_reminder(page)
    assert "Привет, Анна" in dialog.inner_text()  # предпросмотр на телефоне
    assert dialog.get_by_text("Условие запуска").count() == 1
    assert dialog.get_by_role("button", name="Прикрепить файл").count() == 1
    dialog.locator("textarea").first.fill("Новый текст")
    dialog.get_by_role("button", name="часов").click()
    dialog.get_by_role("button", name="Сохранить").click()
    page.wait_for_timeout(400)
    block = next(w for w in writes if w[1] == "/funnel/blocks/rem_x")
    assert block[2]["text"] == "Новый текст"
    assert "command" not in block[2]
    step = next(w for w in writes if w[1] == "/followups/7")
    assert (step[0], step[2]["delay_minutes"], step[2]["audience"]) == ("PATCH", 120, "started")


def test_stop_button_can_be_removed_and_warns(reminders):
    page, writes = reminders
    dialog = _open_reminder(page)
    assert dialog.get_by_text("Нет кнопки отключения").count() == 0
    dialog.get_by_role("button", name="Удалить кнопку").nth(1).click()
    assert dialog.get_by_text("Нет кнопки отключения").count() == 1
    dialog.get_by_role("button", name="Добавить кнопку").click()
    dialog.get_by_placeholder("Подпись кнопки").last.fill("Сайт")
    dialog.get_by_text("Переход по ссылке").last.click()
    dialog.get_by_placeholder("https://…").fill("https://a.ru")
    dialog.get_by_role("button", name="Сохранить").click()
    page.wait_for_timeout(400)
    kinds = [b["kind"] for b in next(w for w in writes if w[1] == "/funnel/blocks/rem_x")[2]["buttons"]]
    assert kinds == ["block", "url"]


def test_new_reminder_goes_to_its_lane(reminders):
    page, writes = reminders
    page.get_by_text("Добавить напоминание").nth(2).click()
    page.wait_for_timeout(300)
    method, path, body = writes[-1]
    assert (method, path, body["audience"], body["delay_minutes"]) == ("POST", "/followups", "not_joined:5", 1440)


def test_old_address_leads_to_reminders(server, browser):
    page = browser.new_page()
    page.route(re.compile(re.escape(server) + "/api/"),
               lambda r: r.fulfill(json=ME if "/auth/me" in r.request.url else REMINDERS))
    try:
        page.goto(f"{server}/broadcasts?tab=followups")
        page.wait_for_timeout(1200)
        assert "sheet=reminders" in page.url
    finally:
        page.close()


# ---------------------------------------------------------------------------
#  Метки на телефоне
# ---------------------------------------------------------------------------


def test_labels_fit_a_phone(server, browser):
    numbers = {"started": 40, "opened": 20, "clicked": 13, "paid": 10, "conversion": 25}
    data = {
        "sources": [{"id": 1, "code": "vk_lepka", "title": "Группа ВК", "note": None, "is_active": True,
                     "link": "https://t.me/b?start=vk_lepka", "funnel": numbers}],
        "direct": numbers, "unknown": [], "periods": [{"value": 0, "title": "Всё время"}],
        "days": 0, "bot_username": "b",
    }
    page = browser.new_page(viewport={"width": 360, "height": 800})
    page.route(re.compile(re.escape(server) + "/api/"),
               lambda r: r.fulfill(json=ME if "/auth/me" in r.request.url else data))
    try:
        page.goto(f"{server}/sources")
        page.wait_for_selector("text=Группа ВК")
        assert page.locator("table").count() == 0
        assert page.get_by_text("Нажали «Оплатить»").first.is_visible()
        page.get_by_text("Группа ВК").click()
        page.wait_for_timeout(200)
        box = page.get_by_role("button", name="Скопировать").bounding_box()
        assert box["x"] + box["width"] <= 360
        assert page.evaluate("document.documentElement.scrollWidth") <= 360
    finally:
        page.close()
