# GuardianBot — контейнер приложения (этап 2)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Зависимости отдельным слоем для кэширования
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Код приложения и SQL-миграции (применяются при старте)
COPY app /app/app
COPY docker/postgres-init/migrations /app/docker/postgres-init/migrations

# Непривилегированный пользователь
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin guardian \
    && chown -R guardian:guardian /app
USER guardian

CMD ["python", "-m", "app.bot"]
