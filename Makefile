.PHONY: setup lint format typecheck test build check image smoke

setup:
	uv sync --frozen
	npm --prefix web ci

lint:
	uv run ruff check . && uv run ruff format --check .
	npm --prefix web run lint && npm --prefix web run format:check

format:
	uv run ruff check --fix . && uv run ruff format .
	npm --prefix web run format

typecheck:
	uv run mypy src tests
	npm --prefix web run typecheck

test:
	uv run pytest --cov=panoptes
	npm --prefix web test

build:
	npm --prefix web run build

check: lint typecheck test

image:
	docker buildx build --load -t panoptes:dev .

smoke:
	scripts/smoke.sh panoptes:dev
