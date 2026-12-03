.PHONY: sync fmt lint typecheck test check install

sync:
	uv sync

fmt:
	uv run ruff format .
	uv run ruff check --fix .

lint:
	uv run ruff format --check .
	uv run ruff check .

typecheck:
	uv run ty check src

test:
	uv run pytest

check: lint typecheck test

install:
	uv tool install --editable .
