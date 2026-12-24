"""Разговор с fal.ai по сети: вместо fal отвечает маленький сервер рядом."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer, unused_port

from app.config import settings
from app.services import ai, fal_api


class Fal:
    """`answer` решает, что ответить; все запросы запоминаются."""

    def __init__(self):
        self.seen: list[web.Request] = []
        self.bodies: list[dict] = []
        self.base = ""
        self.answer = None

    async def handle(self, request: web.Request):
        self.seen.append(request)
        self.bodies.append(await request.json() if request.method == "POST" else {})
        return await self.answer(request)


@pytest.fixture
async def fal(monkeypatch):
    fal = Fal()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", fal.handle)
    server = TestServer(app)
    await server.start_server()
    fal.base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(fal_api, "QUEUE", fal.base)
    monkeypatch.setattr(fal_api, "PRICING", f"{fal.base}/pricing")
    monkeypatch.setattr(settings, "fal_api_key", "not-a-real-key")
    monkeypatch.setattr(settings, "fal_proxy", "")
    yield fal
    await server.close()


def _says(status: int, text: str, kind: str = "application/json"):
    async def answer(_request):
        return web.Response(status=status, text=text, content_type=kind)

    return answer


async def test_submit_sends_key_and_only_the_prompt(fal):
    async def answer(_request):
        urls = {name: f"{fal.base}/r/1/{name}" for name in ("status_url", "response_url", "cancel_url")}
        return web.json_response({"request_id": "1", **urls})

    fal.answer = answer
    found = await fal_api.submit("fal-ai/flux-2/flash", {"prompt": "кот"})
    assert found["request_id"] == "1"
    request, body = fal.seen[0], fal.bodies[0]
    assert request.path == "/fal-ai/flux-2/flash"
    assert request.headers["Authorization"] == "Key not-a-real-key"
    assert request.headers["X-Fal-Request-Start-Timeout"] == "120"
    assert body == {"prompt": "кот"}


async def test_foreign_address_never_gets_the_key(fal):
    async def answer(_request):
        return web.json_response({
            "request_id": "1", "status_url": "https://example.com/s",
            "response_url": f"{fal.base}/r", "cancel_url": f"{fal.base}/c",
        })

    fal.answer = answer
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.submit("fal-ai/flux-2/flash", {"prompt": "кот"})
    assert error.value.sent


async def test_broken_connection_is_not_sent_twice(fal):
    """Связь оборвалась после отправки: запрос мог быть принят и оплачен."""

    async def answer(request):
        request.transport.close()
        return web.Response()

    fal.answer = answer
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.submit("fal-ai/flux-2/flash", {"prompt": "кот"})
    assert (error.value.kind, error.value.sent, len(fal.seen)) == ("network", True, 1)


async def test_silence_ends_with_timeout(fal, monkeypatch):
    monkeypatch.setattr(fal_api, "REQUEST_SECONDS", 0.2)

    async def answer(_request):
        await asyncio.sleep(1)
        return web.Response()

    fal.answer = answer
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.submit("fal-ai/flux-2/flash", {"prompt": "кот"})
    assert (error.value.kind, error.value.sent, len(fal.seen)) == ("network", True, 1)


async def test_no_connection_is_retried_and_free(fal, monkeypatch):
    monkeypatch.setattr(fal_api, "QUEUE", f"http://127.0.0.1:{unused_port()}")
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    monkeypatch.setattr(fal_api.asyncio, "sleep", sleep)
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.submit("fal-ai/flux-2/flash", {"prompt": "кот"})
    assert (error.value.kind, error.value.sent) == ("network", False)
    assert pauses == [1.5]


@pytest.mark.parametrize(
    ("status", "text", "content_type", "kind"),
    [
        (403, "<html><style>x{}</style><h1>This request was blocked</h1></html>", "text/html", "geo"),
        (401, '{"detail": "No user found for Key ID and Secret"}', "application/json", "key"),
        (403, '{"detail": "User is locked. Reason: Exhausted balance."}', "application/json", "balance"),
        (503, "<html>upstream</html>", "text/html", "busy"),
        (200, "<html>ok</html>", "text/html", "other"),
    ],
)
async def test_refusals_over_the_wire(fal, status, text, content_type, kind):
    fal.answer = _says(status, text, content_type)
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.check_key("another-key", "")
    assert error.value.kind == kind
    assert "another-key" not in str(error.value)
    assert fal.seen[0].headers["Authorization"] == "Key another-key"


async def test_key_check_is_only_a_price_question(fal):
    fal.answer = _says(200, '{"prices": [{"endpoint_id": "fal-ai/flux-2/flash", "unit_price": 0.005}]}')
    await fal_api.check_key("another-key", "")
    assert [(r.method, r.path) for r in fal.seen] == [("GET", "/pricing")]


async def test_dead_proxy_is_named(fal):
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.check_key("k", f"http://127.0.0.1:{unused_port()}")
    assert error.value.kind == "proxy" and fal.seen == []


async def test_status_answers(fal):
    fal.answer = _says(200, '{"status": "IN_PROGRESS"}')
    assert await fal_api.finished(f"{fal.base}/s") is False
    fal.answer = _says(200, '{"status": "COMPLETED"}')
    assert await fal_api.finished(f"{fal.base}/s") is True
    fal.answer = _says(200, '{"status": "COMPLETED", "error": "x", "error_type": "request_timeout"}')
    with pytest.raises(fal_api.FalError) as error:
        await fal_api.finished(f"{fal.base}/s")
    assert (error.value.kind, error.value.sent) == ("timeout", True)


async def test_photo_goes_to_storage_and_the_key_does_not(fal, monkeypatch):
    """Порядок официального клиента: спросить адрес с ключом, положить файл без него."""
    place, link = "https://cdn.example/put", "https://cdn.example/me.png"
    put = fal_api._put

    async def answer(request):
        if request.method == "PUT":
            fal.body = await request.read()
            return web.Response()
        return web.json_response({"upload_url": place, "file_url": link})

    async def locally(url, body, content_type):
        assert url == place
        await put(f"{fal.base}/put", body, content_type)

    fal.answer = answer
    monkeypatch.setattr(fal_api, "STORAGE", f"{fal.base}/initiate")
    monkeypatch.setattr(fal_api, "_put", locally)
    assert await fal_api.upload(b"photo", "image/png") == link
    asked, sent = fal.seen
    assert fal.bodies[0] == {"content_type": "image/png", "file_name": "photo.png"}
    assert asked.headers["Authorization"] and "3600" in asked.headers["X-Fal-Object-Lifecycle"]
    assert "Authorization" not in sent.headers and sent.headers["Content-Type"] == "image/png"
    assert fal.body == b"photo"


async def test_results_of_every_kind(fal):
    cases = [
        ("image", '{"images": [{"url": "https://a/1.jpg"}]}', ("https://a/1.jpg", None)),
        ("video", '{"video": {"url": "https://a/1.mp4"}}', ("https://a/1.mp4", None)),
        ("text", '{"output": "ответ", "usage": null}', ("ответ", None)),
    ]
    for kind, body, expected in cases:
        fal.answer = _says(200, body)
        assert await fal_api.result(f"{fal.base}/r", kind) == expected
    for kind in ("image", "video", "text"):
        fal.answer = _says(200, '{"images": [], "output": "", "error": "нет"}')
        with pytest.raises(fal_api.FalError) as error:
            await fal_api.result(f"{fal.base}/r", kind)
        assert error.value.sent


async def test_download_goes_without_the_key(fal):
    fal.answer = _says(200, "x" * 1000)
    assert await fal_api.download(f"{fal.base}/file.jpg", 1000) == b"x" * 1000
    assert "Authorization" not in fal.seen[0].headers
    with pytest.raises(fal_api.FalError):
        await fal_api.download(f"{fal.base}/file.jpg", 100)


async def test_worker_survives_failures_and_stops_cleanly(monkeypatch):
    """Сбой одной просьбы не останавливает остальные, а остановка бота не
    оставляет брошенных задач."""
    started, failed, stopped = [], [], []
    calls = {"recover": 0}

    async def recover(*_args):
        calls["recover"] += 1
        if calls["recover"] == 1:
            raise RuntimeError("база моргнула")

    async def due(_factory, busy, _room):
        return [key for key in (1, 2) if key not in busy and key not in started]

    async def run(_factory, _bot, _sender, key):
        started.append(key)
        if key == 1:
            raise RuntimeError("сбой")
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(key)

    async def fail(_factory, _bot, _sender, key, error):
        failed.append((key, error.sent))

    real_sleep = asyncio.sleep
    monkeypatch.setattr(ai.asyncio, "sleep", lambda _seconds: real_sleep(0.01))
    for name, fake in {"recover": recover, "_due": due, "run": run, "_fail": fail}.items():
        monkeypatch.setattr(ai, name, fake)
    task = asyncio.create_task(ai.worker(None, None, None))
    while len(started) < 2 or not failed:
        await real_sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls["recover"] == 2 and failed == [(1, True)] and stopped == [2]
