"""Конфигурация: то, что задаёт установка, и то, что вводят в панели.

Адреса, доступ к базе и секреты установки приходят из окружения (.env).
Токен бота, ключи оплаты и другие подключения владелец вводит в панели:
они лежат в базе зашифрованными, а app/services/runtime.py подставляет
их в этот же объект settings.

Цены тарифов, тексты бота и прочее живут в базе и правятся в панели без
перезапуска.
"""

from __future__ import annotations

import sys
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Где искать .env. В контейнере настройки приходят переменными окружения
# (env_file в docker-compose.yml), а файл внутрь образа не копируется —
# иначе токен и ключи остались бы в слоях образа навсегда.
#
# При локальном запуске файл лежит в корне проекта, рядом с
# docker-compose.yml, а процесс запускают из backend/. Если искать только
# рядом с собой, настройки молча не найдутся: бот поднимется без токена,
# а приложение — без секрета вебхука, и адрес уведомлений окажется другим.
# Такую поломку ищут долго, потому что всё «работает».
_BACKEND_DIR = Path(__file__).resolve().parent.parent
_CANDIDATES = (_BACKEND_DIR / ".env", _BACKEND_DIR.parent / ".env")
ENV_FILE = next((path for path in _CANDIDATES if path.is_file()), _CANDIDATES[0])


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---------------------------------------------------------- Telegram
    # Пусто, пока владелец не подключил бота в панели
    bot_token: str = Field(default="", alias="BOT_TOKEN")
    # Строкой, а не списком: pydantic-settings пытается разобрать поле-список
    # как JSON ещё до наших проверок, и «123,456» роняет запуск целиком.
    owner_ids_raw: str = Field(default="", alias="OWNER_IDS")
    # Кому писать о сбоях. Отдельно от владельцев намеренно: трейсбек
    # владельцу продукта бесполезен, а каждое «⚠️ Сбой» пугает и
    # обесценивает следующее. Пусто — пишем владельцам.
    alert_ids_raw: str = Field(default="", alias="ALERT_IDS")

    # Переходник к Telegram, если с сервера api.telegram.org недоступен.
    # Пусто — напрямую. См. app/telegram_api.py
    telegram_api_url: str = Field(default="", alias="TELEGRAM_API_URL")

    # Как бот получает обновления: вебхуком или опросом. Вебхук требует
    # домена с сертификатом и секрета; пустой секрет = опрос.
    telegram_webhook_secret: str = Field(default="", alias="TELEGRAM_WEBHOOK_SECRET")
    telegram_webhook_port: int = Field(default=8081, alias="TELEGRAM_WEBHOOK_PORT")

    # Имя бота без собачки — из него собираются ссылки с метками источников
    bot_username: str = Field(default="", alias="BOT_USERNAME")

    # ------------------------------------------------------ База данных
    postgres_db: str = Field(default="tgbot", alias="POSTGRES_DB")
    postgres_user: str = Field(default="tgbot", alias="POSTGRES_USER")
    postgres_password: str = Field(default="tgbot", alias="POSTGRES_PASSWORD")
    postgres_host: str = Field(default="postgres", alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, alias="POSTGRES_PORT")

    # ---------------------------------------------------------- Панель
    # Публичный адрес панели. Он же адрес, на который ЮKassa шлёт
    # уведомления об оплате.
    admin_public_url: str = Field(default="", alias="ADMIN_PUBLIC_URL")
    # Ключ, которым зашифрованы ключи подключений (app/crypto.py). На
    # сервере — путь к файлу; сама строка в окружении только для разработки.
    secrets_key_file: str = Field(default="", alias="SECRETS_KEY_FILE")
    secrets_key: str = Field(default="", alias="SECRETS_KEY")
    # Вход в панель через Telegram (OpenID Connect). Оба значения из
    # @BotFather: бот → Bot Settings → Login Widget. Client ID это номер
    # бота, число перед двоеточием в токене, задавать необязательно.
    # Client Secret обязателен: без него Telegram не обменяет код входа.
    telegram_login_client_id: str = Field(default="", alias="TELEGRAM_LOGIN_CLIENT_ID")
    telegram_login_client_secret: str = Field(
        default="", alias="TELEGRAM_LOGIN_CLIENT_SECRET"
    )

    # ------------------------------------------------- Приём оплаты
    # Через что создаются новые счета: yookassa, prodamus или пусто (без
    # оплаты). Система одна; ключи прежней остаются, чтобы доработать её счета.
    payment_provider: str = Field(default="", alias="PAYMENT_PROVIDER")
    # Адрес платёжной формы, например https://name.payform.ru
    prodamus_form_url: str = Field(default="", alias="PRODAMUS_FORM_URL")
    prodamus_secret_key: str = Field(default="", alias="PRODAMUS_SECRET_KEY")

    # ---------------------------------------------------------- ЮKassa
    yookassa_shop_id: str = Field(default="", alias="YOOKASSA_SHOP_ID")
    yookassa_secret_key: str = Field(default="", alias="YOOKASSA_SECRET_KEY")
    # Секрет в адресе уведомления. ЮKassa не подписывает вебхуки, поэтому
    # единственная доступная защита — знать адрес, который не угадать.
    yookassa_webhook_secret: str = Field(default="", alias="YOOKASSA_WEBHOOK_SECRET")

    # Кто формирует чеки при оплате через ЮKassa:
    #   provider — ЮKassa или подключённая к ней касса. Данные чека уходят
    #              вместе с платежом, и бот спрашивает у покупателя почту;
    #   seller   — касса продавца, бот к ней отношения не имеет;
    #   manual   — самозанятый сам, в «Моём налоге», ссылку шлёт из панели.
    # Выбор обязан совпадать с кабинетом: магазину без чеков лишний блок
    # в запросе — ошибка, и оплата не создастся вообще.
    yookassa_receipts: str = Field(default="manual", alias="YOOKASSA_RECEIPTS")
    # Код ставки по справочнику ЮKassa: 1 — без НДС, 2 — 0 %, 3 — 10 %,
    # 7 — 5 %, 8 — 7 %, 11 — 22 % (с 2026 года вместо 20 %).
    yookassa_vat_code: int = Field(default=1, alias="YOOKASSA_VAT_CODE")

    # ------------------------------------------------- Нейросеть fal.ai
    # Ключ и лимиты владелец задаёт в панели, раздел «Подключения»
    fal_api_key: str = Field(default="", alias="FAL_API_KEY")
    # fal.ai не отвечает серверам в некоторых странах, в том числе в России.
    # Тогда запросы идут через прокси: http://логин:пароль@адрес:порт
    fal_proxy: str = Field(default="", alias="FAL_PROXY")
    # Просьб в сутки: от одного человека и от всех вместе
    ai_user_limit: int = Field(default=10, alias="AI_USER_LIMIT")
    ai_total_limit: int = Field(default=50, alias="AI_TOTAL_LIMIT")

    # ------------------------------------------------------- Ограничения
    # Telegram режет бота примерно на 30 сообщениях в секунду.
    send_rate_per_second: float = Field(default=20.0, alias="SEND_RATE_PER_SECOND")
    # Минимальный промежуток между нажатиями одного человека, секунд
    action_cooldown_seconds: float = Field(default=0.4, alias="ACTION_COOLDOWN_SECONDS")

    # -------------------------------------------------- Фоновые процессы
    job_tick_seconds: int = Field(default=5, alias="JOB_TICK_SECONDS")
    # Как часто догонять платежи, о которых не дошло уведомление
    payment_recheck_seconds: int = Field(default=900, alias="PAYMENT_RECHECK_SECONDS")
    # Как часто спрашивать ЮKassa о только что выставленных счетах.
    #
    # Это замена кнопке «Я оплатил»: человек возвращается из формы оплаты
    # сразу, и ждать доступа четверть часа он не станет — решит, что его
    # обманули. Частота безопасна: запрос уходит, только если у кого-то
    # есть неоплаченный счёт моложе PAYMENT_WATCH_MINUTES, а таких
    # в каждый момент единицы.
    payment_watch_seconds: int = Field(default=15, alias="PAYMENT_WATCH_SECONDS")
    payment_watch_minutes: int = Field(default=30, alias="PAYMENT_WATCH_MINUTES")

    # ------------------------------------------------------------ Прочее
    tz: str = Field(default="Europe/Moscow", alias="TZ")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        return str(value).upper()

    @field_validator(
        "admin_public_url", "bot_username", mode="before"
    )
    @classmethod
    def _tidy(cls, value: str | None) -> str:
        return (value or "").strip().rstrip("/").lstrip("@")

    @property
    def owner_ids(self) -> list[int]:
        """Telegram ID владельцев: строка «123,456» превращается в список.

        Нечисловые куски молча пропускаем: опечатка в .env не должна мешать
        боту запуститься — уведомления просто не уйдут на неверный ID.
        """
        return _parse_ids(self.owner_ids_raw)

    @property
    def alert_ids(self) -> list[int]:
        """Telegram ID тех, кому уходят сообщения о сбоях."""
        return _parse_ids(self.alert_ids_raw) or self.owner_ids

    @property
    def database_url(self) -> str:
        """DSN для SQLAlchemy с асинхронным драйвером asyncpg."""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def cookies_secure(self) -> bool:
        return self.admin_public_url.startswith("https://")

    @property
    def uses_prodamus(self) -> bool:
        return self.payment_provider.strip().lower() == "prodamus"

    @property
    def uses_yookassa(self) -> bool:
        return self.payment_provider.strip().lower() == "yookassa"

    @property
    def yookassa_configured(self) -> bool:
        return bool(self.yookassa_shop_id.strip() and self.yookassa_secret_key.strip())

    @property
    def payments_enabled(self) -> bool:
        """Система выбрана и ключи на месте. Можно ли продавать, решает
        services/payment_setup.py: нужна ещё опубликованная оферта."""
        if self.uses_prodamus:
            return bool(self.prodamus_form_url.strip() and self.prodamus_secret_key.strip())
        return self.uses_yookassa and self.yookassa_configured

    @property
    def tg_webhook_enabled(self) -> bool:
        """Принимать обновления вебхуком, а не опросом.

        Включается наличием секрета: без него Telegram некому доказать,
        что запрос пришёл от него, и открытый адрес принимал бы что угодно.
        """
        return bool(self.telegram_webhook_secret.strip() and self.admin_public_url)

    @property
    def tg_webhook_path(self) -> str:
        """Путь, на который Telegram присылает обновления.

        Секрет не в адресе, а в заголовке запроса, поэтому путь
        постоянный: его проще прописать в nginx.
        """
        return "/telegram/updates"

    @property
    def webhook_path(self) -> str:
        """Путь, на который ЮKassa шлёт уведомления об оплате."""
        secret = self.yookassa_webhook_secret.strip()
        return f"/payments/yookassa/{secret}" if secret else "/payments/yookassa"

    @property
    def prodamus_webhook_url(self) -> str:
        return f"{self.admin_public_url}/payments/prodamus" if self.admin_public_url else ""

    @property
    def webhook_url(self) -> str:
        if not self.admin_public_url:
            return ""
        return f"{self.admin_public_url}{self.webhook_path}"

    def bot_link(self, source_code: str | None = None) -> str:
        """Прямая ссылка на бота, при необходимости с меткой."""
        if not self.bot_username:
            return ""
        base = f"https://t.me/{self.bot_username}"
        return f"{base}?start={source_code}" if source_code else base


def _parse_ids(raw: str) -> list[int]:
    result: list[int] = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            result.append(int(part))
    return result


def _load_settings() -> Settings:
    try:
        return Settings()
    except Exception as exc:  # noqa: BLE001
        print(
            "\n[ОШИБКА КОНФИГУРАЦИИ]\n"
            "Не удалось прочитать настройки. Проверьте файл .env "
            "(скопируйте его из .env.example, если ещё не сделали).\n\n"
            f"{exc}\n",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


settings = _load_settings()
