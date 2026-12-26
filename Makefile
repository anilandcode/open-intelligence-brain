.PHONY: install dev-api dev-web test lint build wheel memorybench e2e-launch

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
	.venv/bin/python benchmarks/run_orchestrator_benchmark.py
	npm --prefix web run test
	npm --prefix sdks/typescript test

# Live-stack Playwright E2E suite (local mock bridge + dev-api + dev-web; never targets production).
e2e-launch:
	npm --prefix web run test:e2e:launch

# Opt-in, never part of `make test`: downloads pinned public datasets at run time.
memorybench:
	.venv/bin/pytest benchmarks/tests -q
	mkdir -p benchmarks/results
	.venv/bin/python benchmarks/run_memorybench.py longmemeval --per-type 2 --json benchmarks/results/longmemeval.json
	.venv/bin/python benchmarks/run_memorybench.py locomo --conversations 1 --json benchmarks/results/locomo.json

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
