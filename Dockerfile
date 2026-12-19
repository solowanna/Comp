FROM python:3.13-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app
RUN useradd --create-home --uid 1000 bot

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini pyproject.toml ./
COPY migrations ./migrations
COPY src ./src


# Dev/test image: adds pytest + ruff. Used by the `test` compose service.
FROM base AS dev
COPY requirements-website.txt requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY tests ./tests
USER bot
CMD ["pytest"]


# Website image: the `website` compose service. Migrations are run by the bot, not here.
FROM base AS website
COPY requirements-website.txt .
RUN pip install -r requirements-website.txt
USER bot
CMD ["uvicorn", "website.app:app", "--host", "0.0.0.0", "--port", "8000"]


# Production image (default target): run migrations, then start the bot.
FROM base AS prod
USER bot
CMD ["sh", "-c", "alembic upgrade head && exec python -m bot"]
