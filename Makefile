.PHONY: setup lint format typecheck test check

setup:
	uv sync --frozen

lint:
	uv run ruff check . && uv run ruff format --check .

format:
	uv run ruff check --fix . && uv run ruff format .

typecheck:
	uv run mypy src tests

test:
	uv run pytest --cov=panoptes

check: lint typecheck test
