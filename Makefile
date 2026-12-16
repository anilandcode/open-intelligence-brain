.PHONY: install dev-api dev-web test lint build wheel

PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

install:
	python3 -m venv .venv
	.venv/bin/pip install -e './api[dev,identity]'
	.venv/bin/pip install -e sdks/python
	npm --prefix web install
	npm --prefix sdks/typescript install

dev-api:
	.venv/bin/uvicorn brain.main:app --app-dir api --reload --port 8000

dev-web:
	npm --prefix web run dev

test:
	.venv/bin/pytest api/tests
	.venv/bin/python benchmarks/run_provenance_benchmark.py
	npm --prefix web run test
	npm --prefix sdks/typescript test

lint:
	.venv/bin/ruff check api sdks/python benchmarks
	.venv/bin/ruff format --check api sdks/python benchmarks
	npm --prefix web run lint

build:
	npm --prefix sdks/typescript run build
	npm --prefix web run build

wheel:
	npm --prefix web ci
	VITE_API_URL= VITE_API_TOKEN= VITE_GOOGLE_CLIENT_ID= VITE_SITE_URL= VITE_SHOW_LANDING=false npm --prefix web run build
	@set -eu; temp_dir=$$(mktemp -d); trap 'rm -rf "$$temp_dir"' EXIT; \
		mkdir "$$temp_dir/api"; \
		tar -C api --exclude=.venv --exclude=.pytest_cache --exclude='*/__pycache__' --exclude=__pycache__ --exclude=brain/_console -cf - . | tar -C "$$temp_dir/api" -xf -; \
		mkdir -p "$$temp_dir/api/brain/_console"; \
		cp -a web/dist/. "$$temp_dir/api/brain/_console/"; \
		$(PYTHON) -m pip wheel --no-deps --wheel-dir dist "$$temp_dir/api"
