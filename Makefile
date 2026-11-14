.PHONY: integration-test unit-test test lint async-check format format-check migrate lago-up lago-down

LAGO_COMPOSE = docker compose -f deploy/lago/docker-compose.yml

lago-up:
	$(LAGO_COMPOSE) up -d

lago-down:
	$(LAGO_COMPOSE) down

integration-test:
	uv run python -m pytest -vv -m integration

unit-test:
	uv run python -m pytest -vv -m unit

test:
	uv run python -m pytest -vv

lint:
	uv run ruff check .
	uv run python scripts/check_async_conventions.py

async-check:
	uv run python scripts/check_async_conventions.py

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .
	uv run ruff check .
	uv run python scripts/check_async_conventions.py

migrate:
	uv run python manage.py migrate
