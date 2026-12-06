.PHONY: integration-test unit-test test lint async-check format format-check migrate lago-up lago-down \
	build up down logs ps \
	api-build api-up temporal-worker-build temporal-worker-up voice-worker-build voice-worker-up

LAGO_COMPOSE = docker compose -f deploy/lago/docker-compose.yml

# The voice worker sits behind the `voice` Compose profile.
COMPOSE = docker compose --profile voice
APP_SERVICES = api temporal-worker voice-worker

# Builds the images and starts the API, Temporal worker and voice worker.
# Compose also starts what they depend on (Postgres, Redis, Temporal, LiveKit…).
build:
	$(COMPOSE) build $(APP_SERVICES)

up:
	$(COMPOSE) up -d --build $(APP_SERVICES)

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f $(APP_SERVICES)

ps:
	$(COMPOSE) ps

api-build:
	$(COMPOSE) build api

api-up:
	$(COMPOSE) up -d --build api

temporal-worker-build:
	$(COMPOSE) build temporal-worker

temporal-worker-up:
	$(COMPOSE) up -d --build temporal-worker

voice-worker-build:
	$(COMPOSE) build voice-worker

voice-worker-up:
	$(COMPOSE) up -d --build voice-worker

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
