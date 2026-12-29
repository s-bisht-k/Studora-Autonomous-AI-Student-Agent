# Run from the repo root. Needs: make, uv, Docker. On Windows use Git Bash or PowerShell.
SHELL := bash
BACKEND := backend
UV := cd $(BACKEND) && uv run --frozen

.PHONY: backup restore-check setup up down migrate seed seed-perf perf-db lint typecheck test test-llm eval perf e2e audit import-lint check

setup:            ## create the venv from the lockfile and the .env file
	cd $(BACKEND) && uv venv --python 3.12 .venv && uv sync --frozen
	@test -f .env || cp .env.example .env

up: migrate       ## migrate, then start database, api and worker (waits until healthy)
	docker compose up -d --build --wait db api worker

down:
	docker compose down

db-up:            ## database only (used by tests)
	docker compose up -d --wait db

migrate: db-up    ## apply migrations, then (re)create the read-only reporting role
	$(UV) --env-file ../.env alembic upgrade head
	$(UV) --env-file ../.env python -m scripts.setup_roles

seed:             ## dev data (~300 students); safe to repeat, changes nothing the second time
	$(UV) --env-file ../.env python -m scripts.seed --profile dev

seed-perf:        ## reference dataset for the Part C budgets (~3,000 students, ~660k attendance rows)
	$(UV) --env-file ../.env python -m scripts.seed --profile perf
test-llm:         ## live model scoring on the golden set; exit 2 = NOT RUN (no key), never a pass
	$(UV) --env-file ../.env python -m scripts.run_eval live
e2e-live:         ## live HTTP end-to-end check against a RUNNING api + worker (real DB, real LLM); writes dev data
	$(UV) --env-file ../.env python scripts/e2e_live.py
eval:             ## golden-set validation (offline); proves the dataset, not model accuracy
	$(UV) python -m scripts.run_eval validate
PERF_DB ?= school_perf
perf-db:          ## create + migrate + seed the separate reference-dataset database (~1 min)
	docker compose exec -T db psql -U app -d postgres -c "DROP DATABASE IF EXISTS $(PERF_DB)" -c "CREATE DATABASE $(PERF_DB)"
	cd $(BACKEND) && DATABASE_URL=postgresql+asyncpg://app:change-me@localhost:15432/$(PERF_DB) uv run --frozen alembic upgrade head
	cd $(BACKEND) && DATABASE_URL=postgresql+asyncpg://app:change-me@localhost:15432/$(PERF_DB) SEED_PASSWORD=test-only-seed-password uv run --frozen python -m scripts.seed --profile perf
	docker compose exec -T db psql -U app -d $(PERF_DB) -c "ANALYZE"
perf:             ## PERF-01..04, 09 against the reference dataset; writes docs/perf/results.json
	cd $(BACKEND) && PERF_DATABASE_URL=postgresql+asyncpg://app:change-me@localhost:15432/$(PERF_DB) uv run --frozen pytest tests/perf -m perf --no-cov -s -p no:cacheprovider
test-storage:     ## RPT-09: run the POSIX file-mode tests for report storage inside a Linux container
	docker run --rm -v "$(CURDIR)/backend:/w:ro" python:3.12-slim sh -c "pip install -q pytest && mkdir -p /t && cp -r /w/app /t/app && cp /w/tests/reports/test_storage_modes.py /t/ && cd /t && python -m pytest -q -p no:cacheprovider --noconftest -o addopts= test_storage_modes.py"
FE = cd frontend && uv run --frozen
e2e:              ## FE-01/08/09/10/12: real browser (Playwright + axe) against Streamlit + backend; needs `playwright install chromium`
	$(FE) pytest tests/test_browser.py --no-header -q -p no:cacheprovider
run-frontend:     ## Streamlit app on :8501 (API_BASE_URL defaults to http://localhost:8000)
	$(FE) streamlit run streamlit_app.py
check-headers:    ## FE-12: verify the proxy's security headers (default http://localhost:8080)
	$(FE) python scripts/check_headers.py $(or $(URL),http://localhost:8080)

lint:
	$(UV) ruff check app tests scripts
	$(UV) ruff format --check app tests scripts
	$(FE) ruff check .
	$(FE) ruff format --check .

typecheck:
	$(UV) mypy
	$(FE) mypy

test: db-up
	$(UV) pytest --cov --cov-report=term-missing
	$(FE) pytest -q -p no:cacheprovider

import-lint:
	$(UV) lint-imports

audit:
	cd $(BACKEND) && uv export --frozen --no-dev --no-emit-project -o ../.audit-requirements.txt >/dev/null
	$(UV) pip-audit --no-deps --disable-pip -r ../.audit-requirements.txt
	$(UV) bandit -q -r app -c pyproject.toml
	cd frontend && uv export --frozen --no-dev --no-emit-project -o ../.audit-frontend.txt >/dev/null
	$(UV) pip-audit --no-deps --disable-pip -r ../.audit-frontend.txt
	@rc=0; gitleaks dir . --config .gitleaks.toml --no-banner --redact || rc=$$?; \
	  rm -f .audit-requirements.txt .audit-frontend.txt; exit $$rc

backup:           ## OPS-04: logical backup into backups/
	bash scripts/backup.sh
restore-check:    ## OPS-04: restore the latest backup into a scratch DB and compare every table's row count
	bash scripts/restore_check.sh

check: lint typecheck test import-lint
