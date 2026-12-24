FROM python:3.12-slim

# Не писать .pyc, не буферизовать вывод (чтобы логи появлялись сразу)
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Интерфейс и логи на русском. Без явной кодировки на системах с локалью
# POSIX вывод падает с UnicodeEncodeError — и бот молча теряет логи.
ENV PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

WORKDIR /app

# Зависимости отдельным слоем — пересобираются только при изменении requirements.txt
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Работаем не от root
RUN useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app
USER appuser

# Команда по умолчанию — приложение. Бот запускается своей командой
# из docker-compose.yml, образ для обоих сервисов один и тот же.
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
