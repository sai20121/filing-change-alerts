T ?= AAPL

.PHONY: setup db migrate test demo demo-live backfill report worker fixtures

setup:
	uv sync --extra dev
	cp -n .env.example .env || true

db:
	docker compose up -d db

migrate:
	uv run python -m app.db

fixtures:
	uv run python tests/fixtures/make_fixtures.py

test: fixtures
	EMB_BACKEND=hash uv run pytest -q

demo: migrate fixtures
	uv run python -m app.demo

demo-live: migrate
	uv run python -m app.demo --live --ticker $(T)

backfill: migrate
	uv run python -m app.backfill --years 2 --limit-companies 10

report:
	uv run python -m app.report --sample 20 --out out/inspect.html

worker: migrate
	uv run python -m app.worker
