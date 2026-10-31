.PHONY: integration-test unit-test test lint format format-check migrate

integration-test:
	uv run python -m pytest -vv -m integration

unit-test:
	uv run python -m pytest -vv -m unit

test:
	uv run python -m pytest -vv

lint:
	uv run ruff check .

format:
	uv run ruff format .

format-check:
	uv run ruff format --check .
	uv run ruff check .

migrate:
	uv run python manage.py migrate
