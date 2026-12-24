"""Общие фикстуры.

Тесты, которым нужна база, идут против настоящего PostgreSQL. SQLite здесь
бесполезен: на нём нет ни JSONB, ни частичных уникальных индексов, а
именно на частичном индексе держится защита от двойной выдачи доступа —
проверять её на движке, который его не умеет, значит не проверять ничего.

Предохранитель: база обязана называться с хвостом _test. Иначе прогон
тестов однажды снесёт рабочие данные, и это случится в самый неудачный
день.
"""

from __future__ import annotations

import os

# Переменные окружения выставляются ДО импорта app.config: он читает их
# при импорте, и после него менять уже нечего.
os.environ.setdefault("BOT_TOKEN", "0:test")
os.environ.setdefault("POSTGRES_DB", "tgbot_test")
# Ключ установки: им подписана ссылка на страницу оплаты. Настоящий создаёт
# установщик, этот годится только для тестов.
os.environ.setdefault("SECRETS_KEY", "test:" + "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
os.environ.setdefault("POSTGRES_HOST", "127.0.0.1")
# Порт локальной базы из docker-compose.dev.yml. В .env стоит 5432 — это
# адрес внутри сети контейнеров, с машины разработчика он недоступен.
# Явная переменная окружения перебивает это значение (см. app/config.py).
os.environ.setdefault("POSTGRES_PORT", "5434")

import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings  # noqa: E402
from app.db import Base  # noqa: E402
import app.models  # noqa: E402,F401  импорт обязателен: без него metadata пустая
import app.admin_auth.models  # noqa: E402,F401  таблицы входа в панель


@pytest.fixture(scope="session")
async def engine():
    if not settings.postgres_db.endswith("_test"):
        pytest.skip(
            f"База {settings.postgres_db!r} не похожа на тестовую — "
            "прогон отменён, чтобы не тронуть рабочие данные"
        )

    engine = create_async_engine(settings.database_url, poolclass=None)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
    except Exception as exc:  # noqa: BLE001
        await engine.dispose()
        pytest.skip(f"PostgreSQL недоступен ({type(exc).__name__}): {exc}")

    yield engine
    await engine.dispose()


@pytest.fixture
async def client(engine):
    """HTTP-клиент к приложению без поднятия сервера.

    Запросы идут прямо в ASGI-приложение, но через весь настоящий путь:
    зависимости, проверка токена, права доступа. Подменять их в тестах
    нельзя — именно они и проверяются.
    """
    from httpx import ASGITransport, AsyncClient

    from app.api.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http


@pytest.fixture
async def session(engine) -> AsyncSession:
    """Чистая база на каждый тест.

    Таблицы не пересоздаются, а чистятся: пересоздание схемы на каждый
    тест стоит секунды, а данных между тестами всё равно быть не должно.
    """
    from app.services import bot_blocks
    from app.services import settings_service

    # Кеши текстов живут в памяти процесса: без сброса тест увидел бы
    # блоки и настройки, оставшиеся от предыдущего.
    bot_blocks.invalidate()
    bot_blocks._cache.clear()
    settings_service.invalidate_cache()

    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session
        await session.rollback()

    async with engine.begin() as connection:
        # Одной командой: по таблице за раз это занимало больше самих тестов
        names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
        await connection.exec_driver_sql(f"TRUNCATE TABLE {names} CASCADE")


@pytest.fixture
async def offer(session, monkeypatch):
    """Опубликованная оферта: без неё бот счетов не выставляет."""
    from app.enums import ConsentKind
    from app.services import documents

    monkeypatch.setattr(settings, "admin_public_url", "https://panel.example.ru")
    await documents.save(
        session, ConsentKind.offer, title="Оферта", body="Условия.", publish=True, new_version=False
    )
    await session.commit()


@pytest.fixture(scope="session")
def _dispatcher():
    """Диспетчер на весь прогон.

    Роутеры aiogram — объекты уровня модуля, и привязать их ко второму
    диспетчеру нельзя: он отвечает «Router is already attached». Поэтому
    диспетчер один, а состояние диалога чистится перед каждым тестом.

    Пауза между нажатиями нулевая: шаги сценария идут подряд, и защита
    от залипания погасила бы их как слишком частые.
    """
    from app.bot.main import build_dispatcher

    return build_dispatcher(cooldown=0)
