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
	uv run ruff check --fix

format:
	uv run ruff format
type-check :
	uv run pyright

format-check : format lint type-check 

migrate:
	uv run python manage.py migrate
