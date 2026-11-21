T ?= AAPL

.PHONY: setup db migrate test demo demo-live backfill report worker fixtures judge cost label eval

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

judge:
	uv run python -m app.judge --ticker $(T)

cost:
	uv run python -m app.cost

label:
	uv run uvicorn app.label:app --port 8000

eval:
	uv run python -m eval.run

worker: migrate
	uv run python -m app.worker
