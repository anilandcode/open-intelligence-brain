.PHONY: install dev-api dev-web test lint build wheel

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
	env -u VITE_API_TOKEN -u VITE_API_URL -u VITE_GOOGLE_CLIENT_ID -u VITE_SITE_URL VITE_SHOW_LANDING=false npm --prefix web run build
	rm -rf api/brain/_console
	cp -r web/dist api/brain/_console
	python -m pip wheel --no-deps --wheel-dir dist ./api
