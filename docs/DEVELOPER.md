# Для разработчика

## Как это устроено

```text
Интернет → traefik (HTTPS) → admin (nginx: панель и страница оплаты)
                                └→ backend (FastAPI: API, уведомления об оплате и от Telegram)
           bot (aiogram: ответы, рассылки, напоминания, очереди)
           postgres, backup (копия раз в сутки)
```

Python 3.12, aiogram 3, FastAPI, SQLAlchemy 2, PostgreSQL 16. Панель: React 18, TypeScript, Vite 8, Tailwind 4. `backend` и `bot` — один образ с разными командами. Миграции применяет `backend` при старте.

`bot` работает строго в одном экземпляре: в его памяти очередь отправки и ограничитель частоты Telegram. Задания внутри него разбирают двое: один ведёт рассылки, второй всё остальное, поэтому большая рассылка не задерживает выдачу доступа и чеки.

## Карта проекта

| Где | Что |
|---|---|
| `backend/app/bot/handlers/` | Ответы бота на команды, кнопки, фото |
| `backend/app/services/bot_blocks.py` | Системные сообщения бота: тексты и кнопки по умолчанию |
| `backend/app/services/followups.py`, `jobs.py`, `sender.py` | Напоминания, очередь заданий, отправка с учётом лимитов |
| `backend/app/services/payments.py` | Заказы и выдача после оплаты |
| `backend/app/services/yookassa_api.py`, `prodamus_api.py` | Обращения к платёжным системам |
| `backend/app/services/payment_setup.py` | Проверка ключей и выбор системы |
| `backend/app/services/entitlements.py`, `access.py`, `channels.py` | Что открыто человеку, каналы |
| `backend/app/services/tokens.py` | Баланс и журнал токенов |
| `backend/app/services/ai.py`, `fal_api.py` | Очередь нейросети, запросы к fal.ai |
| `backend/app/scenarios/` | Сценарии нейросети. Свои — в `custom/` |
| `backend/app/services/runtime.py`, `backend/app/crypto.py` | Ключи подключений: чтение, шифрование, маски |
| `backend/app/api/routers/` | API панели, по файлу на раздел |
| `backend/app/api/pay.py`, `payments_webhook.py` | Страница оплаты и уведомления систем |
| `backend/app/admin_auth/` | Вход через Telegram, роли, сессии |
| `backend/app/models.py`, `backend/migrations/versions/` | Таблицы и миграции |
| `backend/app/samples/` | Образцы оферты и политики |
| `frontend/admin/src/pages/`, `features/` | Экраны панели |
| `frontend/admin/src/shared/ui/` | Цвета и размеры (`tokens.css`), общие кнопки, поля и таблицы. Новый экран собирают из них |
| `frontend/admin/src/pay/` | Страница оплаты |
| `frontend/admin/src/shared/guide/topics.ts` | Подсказки «?» в панели |
| `ops/server.sh`, `ops/backup.sh` | Установка и обслуживание |

## Настройки

- `.env` на сервере — домен, почта, владельцы, случайные пароли. Создаёт установщик, описание в `.env.example`.
- Токен бота, ключи оплаты, fal.ai, адрес переходника — в базе, зашифрованы AES-256-GCM. Бот и API подхватывают изменения без перезапуска.
- Ключ шифрования — `secrets/master.key`, права 400. Сменить: команды описаны в начале `backend/scripts/secrets_key.py`.
- Тексты, цены, воронка — в базе, меняются в панели.

## Библиотеки

Версии зафиксированы. Python: прямые зависимости в `backend/requirements.in`, полный список собирается из него в `requirements.txt`, команда в начале файла. Панель: `package.json` и `package-lock.json`. После обновления прогоните все тесты, включая браузерные.

## Запуск на своём компьютере

Нужны Docker, Python 3.12 и Node.js 24. На сервере это делать нельзя: тесты стирают таблицы.

```bash
cp .env.example .env          # впишите любой POSTGRES_PASSWORD, например dev
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d postgres
docker exec tgbot-postgres createdb -U tgbot tgbot_test
cd backend
python -m venv .venv          # затем включите окружение
pip install -r requirements-dev.txt
```

База отвечает на `127.0.0.1:5434`. Для тестов нужна база, имя которой заканчивается на `_test`: на другой они не запустятся.

## Тесты

```bash
cd backend
python -m pytest tests --ignore-glob="*_e2e.py"     # сервер и бот, внешние сервисы подменены
cd ../frontend/admin
npm ci
npm run typecheck
npm test
npm run build
```

Браузерные тесты (`*_e2e.py`) требуют `playwright install chromium` и `npm ci` в `frontend/admin`. Без браузера они пропускаются.

При каждой отправке в GitHub всё это запускает `.github/workflows/ci.yml`.

Настоящих платежей, рассылок и платных генераций тесты не делают.

## Изменить базу

1. Поправьте `backend/app/models.py`.
2. Создайте новый файл в `backend/migrations/versions/`. В `down_revision` укажите последнюю ревизию: её покажет `alembic heads`.
3. Напишите и `upgrade`, и `downgrade`: по `downgrade` работает откат на сервере.
4. После слияния с новой версией шаблона может стать две последние ревизии. Обновление это заметит и остановится. Объедините их: `alembic merge heads -m "merge"`.

## Добавить своё

**Сценарий нейросети.** Один файл, инструкция в `backend/app/scenarios/custom/README.md`.

**Системное сообщение бота.** Описание в `SPECS` в `bot_blocks.py`, показ в `bot/screens.py`. На холсте оно появится само.

**Раздел API и панели.** Файл в `api/routers/`, подключение в `api/routers/__init__.py`, страница в `frontend/admin/src/pages/`, маршрут в `src/app/App.tsx`, подсказка в `topics.ts`. Ошибку загрузки страница не обрабатывает: экран с причиной и кнопкой «Повторить» показывает `PageErrors`. Время для панели отдавайте через `local_iso` из `settings_service.py`. Маршруты берут `CurrentUser` из `app/api/deps.py`: без входа они закрыты.

**Платёжная система.** Обращения — новый файл рядом с `prodamus_api.py`. Затем: `TITLES`, `KEYS` и проверка ключей в `payment_setup.py`, создание счёта в `payments.py`, приём уведомлений в `payments_webhook.py`, форма в `PaymentsCard.tsx`. Обязательно проверяйте подпись, номер заказа, сумму и валюту. Старые заказы прежней системы должны закрываться и после смены.

## Обновление, откат, копии

Описаны в [OPERATIONS.md](OPERATIONS.md). Коротко: код приходит в ветку `incoming` через `git push`, `ops/server.sh update` собирает его рядом с работающей версией, снимает копию, переключает и при неудаче возвращает прежнюю.

Чтобы обновления шаблона проходили без конфликтов, меняйте готовые файлы как можно меньше, а своё складывайте в новые.
