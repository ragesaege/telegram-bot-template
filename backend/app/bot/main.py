"""Точка входа бота.

Запуск: python -m app.bot.main

По умолчанию бот работает на long polling — ни открытого порта, ни
сертификата, ни домена ему не нужно. Это не временное решение «пока нет
сервера»: домен в проекте нужен панели и уведомлениям об оплате,
а бот от него не зависит и продолжает отвечать, даже когда панель лежит.

Вебхук включается появлением TELEGRAM_WEBHOOK_SECRET в .env — тогда
Telegram приносит обновления сам, и на плохом канале это заметно
быстрее. Путь отката простой: убрать секрет и перезапустить.

Вместе с ботом поднимаются фоновые процессы:
  • воркеры очереди — отдельно выдача доступа, отдельно рассылки;
  • нейросеть — просьбы людей и готовые результаты;
  • обслуживание — догоняющая проверка платежей и ссылки на каналы.
"""

from __future__ import annotations

import asyncio
import logging
import signal

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramNotFound, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from app.bot.handlers import (
    channel,
    errors,
    ai as ai_handlers,
    payments as payment_handlers,
    start,
)
from app.bot.middlewares import (
    BroadcastClickMiddleware,
    DbSessionMiddleware,
    ThrottleMiddleware,
)
from app import logs
from app.config import settings
from app.db import dispose_engine, session_factory
from app.services import ai, bot_blocks, bot_connection, housekeeping, jobs, runtime
from app.services import settings_service as cfg
from app.services.sender import Sender

log = logging.getLogger(__name__)


def build_dispatcher(cooldown: float | None = None) -> Dispatcher:
    """Собрать диспетчер со всеми обработчиками.

    cooldown — пауза между дорогими нажатиями. В тестах ставится нулевой,
    иначе быстрые подряд идущие шаги сценария гасятся защитой.
    """
    dispatcher = Dispatcher(storage=MemoryStorage())

    # Бот разговаривает ТОЛЬКО в личке. В группах и каналах он молчит
    # всегда: ни ответа на сообщение, ни приветствия, ни справки.
    #
    # Фильтр стоит на самом диспетчере, а не на обработчиках: проверка
    # корневого фильтра идёт до любого роутера, и новый обработчик,
    # добавленный когда-нибудь потом, не сможет случайно заговорить в
    # группе. Однажды так и было: обработчик свободного текста отвечал
    # на каждое сообщение в каждой группе, куда добавили бота.
    #
    # Заявки на вступление и смена прав бота сюда не относятся — это не
    # сообщения, а события канала, и они обрабатываются как раньше.
    dispatcher.message.filter(F.chat.type == ChatType.PRIVATE)
    dispatcher.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    interval = settings.action_cooldown_seconds if cooldown is None else cooldown
    for middleware in (
        ThrottleMiddleware(interval),
        DbSessionMiddleware(session_factory),
    ):
        dispatcher.message.middleware(middleware)
        dispatcher.callback_query.middleware(middleware)
    dispatcher.callback_query.middleware(BroadcastClickMiddleware())

    # Заявкам и правам бота сессия нужна тоже, а вот пауза между
    # нажатиями — нет: это не нажатия, а события Telegram.
    db_only = DbSessionMiddleware(session_factory)
    dispatcher.chat_join_request.middleware(db_only)
    dispatcher.my_chat_member.middleware(db_only)

    # Обработчик ошибок вешаем на сам диспетчер: так он поймает сбой
    # в любом обработчике, независимо от того, в каком роутере тот лежит.
    dispatcher.errors.register(errors.handle_error)

    # Порядок важен: свободный текст ловит роутер start, и он должен
    # стоять последним, иначе перехватит всё подряд.
    # Приглашение в панель (/start adm_<ключ>) — первым: иначе ссылку
    # из приглашения перехватит обычный /start и покажет тарифы.
    from app.admin_auth.bot import router as panel_invites

    dispatcher.include_router(panel_invites)
    dispatcher.include_router(channel.router)
    dispatcher.include_router(payment_handlers.router)
    dispatcher.include_router(ai_handlers.router)
    dispatcher.include_router(start.router)

    return dispatcher


async def on_startup(bot: Bot) -> None:
    async with session_factory() as session:
        await cfg.ensure_defaults(session)
        await bot_blocks.ensure_defaults(session)
        await session.commit()

    # Ни один запрос к Telegram здесь не имеет права уронить бота. Связь
    # рвётся регулярно, а список команд — удобство, а не работа: из-за
    # него бот не должен лежать, пока кто-то не заметит.
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Тарифы и покупка"),
                BotCommand(command="menu", description="Мои доступы"),
                BotCommand(command="help", description="Помощь"),
            ]
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Список команд не обновлён (%s). Это только меню «/» в Telegram, "
            "бот работает.",
            exc,
        )

    try:
        me = await bot.get_me()
    except Exception as exc:  # noqa: BLE001
        log.warning("Telegram не ответил, кто мы (%s) — продолжаем без имени", exc)
        me = None

    # Чего не хватает для полной работы — говорим на старте, а не ждём
    # жалобы «кнопки нет» и «оплата не приходит».
    if not settings.payments_enabled:
        log.warning("Платёжная система не настроена — продажа выключена")
    if not settings.admin_public_url:
        log.warning(
            "ADMIN_PUBLIC_URL не задан — ЮKassa не сможет прислать уведомление"
        )
    log.info(
        "Бот @%s запущен",
        me.username if me else settings.bot_username or "?",
    )


async def _register_webhook(bot: Bot, dispatcher: Dispatcher) -> None:
    """Сказать Telegram, куда приносить обновления. Повторяем до успеха.

    Одна неудача на старте иначе оставила бы бота немым до перезапуска, а
    панель показывала бы «Подключён».
    """
    url = f"{settings.admin_public_url.rstrip('/')}{settings.tg_webhook_path}"
    delay = WEBHOOK_RETRY_SECONDS
    failed = False
    while True:
        try:
            await bot.set_webhook(
                url,
                secret_token=settings.telegram_webhook_secret.strip(),
                # Пока бот перезапускался, люди писали и подавали заявки в
                # канал. Выбросить это значит не пустить тех, кто заплатил.
                drop_pending_updates=False,
                allowed_updates=dispatcher.resolve_used_update_types(),
            )
        except (TelegramUnauthorizedError, TelegramNotFound):
            problem = bot_connection.TOKEN_REFUSED
        except Exception as exc:  # noqa: BLE001 — любая причина, пробуем снова
            log.warning("Telegram не принял вебхук (%s), повторю через %s c", exc, delay)
            problem = bot_connection.NO_WEBHOOK
        else:
            log.info("Telegram принял вебхук: %s", url)
            if failed:
                await _mark_bot(ok=True)
            return
        await _mark_bot(ok=False, detail=problem)
        failed = True
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)


async def _mark_bot(*, ok: bool, detail: str = "") -> None:
    try:
        async with session_factory() as session:
            await runtime.set_status(session, bot_connection.STATUS, ok=ok, detail=detail)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 — отметка не важнее работы
        log.warning("Не удалось записать состояние бота: %s", type(exc).__name__)


async def _serve_webhook(bot: Bot, dispatcher: Dispatcher) -> None:
    """Приём обновлений вебхуком: Telegram сам приносит их нам.

    Сервер поднимается ВНУТРИ процесса бота, а не в веб-приложении, и это
    принципиально: отправлять в Telegram должен один процесс — тот, у
    которого ограничитель скорости. Иначе два процесса дают двойной поток
    и ловят бан.

    Чужой запрос на этот адрес ничего не даст: Telegram присылает секрет
    в заголовке, и aiogram сверяет его сам.
    """
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
    from aiohttp import web

    path = settings.tg_webhook_path
    secret = settings.telegram_webhook_secret.strip()

    app = web.Application()
    receiver = SimpleRequestHandler(
        dispatcher=dispatcher,
        bot=bot,
        secret_token=secret,
        # Telegram получает ответ сразу, не дожидаясь обработчика. Иначе
        # он ждёт нас и при задержке присылает обновление повторно —
        # человек получает ответ дважды.
        handle_in_background=True,
    )
    receiver.register(app, path=path)
    setup_application(app, dispatcher, bot=bot)

    runner = web.AppRunner(app)
    await runner.setup()
    # 0.0.0.0, а не localhost: nginx живёт в соседнем контейнере. Наружу
    # порт не опубликован, снаружи сюда не попасть — только через nginx.
    site = web.TCPSite(runner, host="0.0.0.0", port=settings.telegram_webhook_port)
    await site.start()
    log.info("Бот слушает обновления на порту %s", settings.telegram_webhook_port)

    # Адрес регистрируем ПОСЛЕ того, как начали слушать: иначе первые
    # обновления придут в закрытую дверь.
    try:
        await _register_webhook(bot, dispatcher)
        await asyncio.Event().wait()
    finally:
        # Telegram уже считает эти сообщения доставленными и второй раз их
        # не пришлёт, поэтому начатое доделываем
        await site.stop()
        started = set(receiver._background_feed_update_tasks)
        if started:
            await asyncio.wait(started, timeout=DRAIN_SECONDS)
        await runner.cleanup()


ALIVE_SECONDS = 30
WEBHOOK_RETRY_SECONDS = 5
# Меньше, чем stop_grace_period бота в docker-compose.yml
DRAIN_SECONDS = 15


async def _wait_for_token() -> None:
    """Токен вводят в панели после установки. Ждём его, а не падаем."""
    told = False
    while True:
        try:
            async with session_factory() as session:
                await runtime.load(session)
        except Exception as exc:  # noqa: BLE001 — база ещё поднимается
            log.warning("Настройки не прочитаны (%s), пробую снова", type(exc).__name__)
        if ":" in settings.bot_token:
            return
        if not told:
            log.info("Бот ещё не подключён. Жду токен из панели, раздел «Подключения».")
            told = True
        await asyncio.sleep(runtime.POLL_SECONDS)


async def _until_changed(fingerprint: str) -> None:
    """Отмечаться живым и закончиться, когда владелец сменил бота."""
    loop = asyncio.get_running_loop()
    marked = float("-inf")
    while runtime.bot_fingerprint() == fingerprint:
        if loop.time() - marked >= ALIVE_SECONDS:
            try:
                async with session_factory() as session:
                    await runtime.set_status(
                        session, bot_connection.ALIVE, ok=True, data={"fingerprint": fingerprint}
                    )
                    await session.commit()
                marked = loop.time()
            except Exception as exc:  # noqa: BLE001 — отметка не важнее работы
                log.warning("Не удалось отметиться: %s", type(exc).__name__)
        await asyncio.sleep(1)


async def _serve(bot: Bot, dispatcher: Dispatcher) -> None:
    if settings.tg_webhook_enabled:
        await _serve_webhook(bot, dispatcher)
        return

    # Если вебхук когда-то включали, его надо снять: пока он
    # зарегистрирован, Telegram не отдаёт обновления опросом, и бот
    # молчит, хотя с виду работает.
    try:
        await bot.delete_webhook(drop_pending_updates=False)
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось снять вебхук (%s) — опрос может молчать", exc)

    # Старые обновления НЕ выбрасываем: в очереди лежат заявки в канал.
    # Выбросить их значит не пустить людей, которые уже заплатили, и
    # узнать об этом от них же.
    await dispatcher.start_polling(bot, drop_pending_updates=False)


async def main() -> None:
    logs.setup()
    # В контейнере бот — первый процесс, а такому система не передаёт
    # просьбу остановиться, пока он сам её не попросит
    task = asyncio.current_task()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    except NotImplementedError:  # Windows, только у разработчика
        pass
    try:
        await _work()
    except asyncio.CancelledError:
        log.info("Остановка по просьбе системы")


async def _work() -> None:
    await _wait_for_token()
    fingerprint = runtime.bot_fingerprint()

    from app.telegram_api import make_bot

    bot = make_bot()
    dispatcher = build_dispatcher()

    await on_startup(bot)

    sender = Sender(bot)
    background = [
        asyncio.create_task(jobs.worker(bot, session_factory, sender, long=False)),
        asyncio.create_task(jobs.worker(bot, session_factory, sender, long=True)),
        asyncio.create_task(jobs.maintenance(bot, session_factory)),
        asyncio.create_task(jobs.watch_fresh_payments(session_factory)),
        asyncio.create_task(ai.worker(bot, session_factory, sender)),
        # Напоминания и чистка
        asyncio.create_task(housekeeping.loop(bot, session_factory, sender)),
        asyncio.create_task(runtime.watch(session_factory)),
    ]

    serving = asyncio.create_task(_serve(bot, dispatcher))
    changed = asyncio.create_task(_until_changed(fingerprint))
    try:
        done, _ = await asyncio.wait({serving, changed}, return_when=asyncio.FIRST_COMPLETED)
        if serving in done:
            serving.result()  # сбой приёма обновлений должен быть виден
        else:
            # Новый токен — новый запуск: Docker поднимает контейнер сразу
            log.info("В панели сменили подключение бота, перезапускаюсь")
    finally:
        # Сначала приём сообщений: начатым ответам ещё нужна отправка
        for task in (serving, changed):
            task.cancel()
        await asyncio.wait({serving, changed})
        background += [serving, changed]
        for task in background:
            task.cancel()
        for task in background:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001 — остальных тоже надо закрыть
                log.warning("При остановке: %s", type(exc).__name__)
        await bot.session.close()
        await dispose_engine()
        log.info("Бот остановлен")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
