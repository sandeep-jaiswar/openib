# openib — one entry point for everything.
#
# The contract: a clean Ubuntu 24.04 box can do
#
#     git clone && make bootstrap && make daily
#
# and end up with a queryable warehouse, with no services, no credentials and
# no further input. `make check` is what CI runs.

SHELL := /bin/bash
.DEFAULT_GOAL := help

DATE ?= $(shell date -u +%F)
# The hermetic fixture run is pinned to the date its golden hashes were recorded for.
FIXTURE_DATE ?= 2026-10-09
PROFILE ?= fixture
# Interpreter for the lakehouse targets; point it at an env with the extra installed.
PY ?= python3
OB := PYTHONPATH=python $(PY) -m ob

.PHONY: help crates bootstrap daily daily-p1 daily-parquet daily-iceberg profile serve codegen daily-full run rebuild verify golden query ontology \
        sources test lint check bench clean reset

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[1m%-14s\033[0m %s\n", $$1, $$2}'

bootstrap: ## One-time machine setup (apt, rustup, uv). Idempotent.
	bash scripts/bootstrap-ubuntu.sh

daily: ## The hermetic daily run: fixture sources, then the determinism gate.
	$(OB) run --date $(FIXTURE_DATE) --profile fixture --offline
	$(OB) verify --date $(FIXTURE_DATE) --profile fixture

daily-p1: ## Hermetic run over every P1 fixture (GLEIF, Treasury, ECB, FRED, SEC), then the golden gate.
	$(OB) run --date $(FIXTURE_DATE) --profile fixture-p1 --offline
	$(OB) verify --date $(FIXTURE_DATE) --profile fixture-p1

daily-parquet: ## Hermetic fixture run written as Parquet. Needs the lakehouse extra: make daily-parquet PY=path/to/python
	PYTHONPATH=python $(PY) -m ob run --date $(FIXTURE_DATE) --profile fixture --offline --sink parquet
	PYTHONPATH=python $(PY) -m ob verify --date $(FIXTURE_DATE) --profile fixture --sink parquet

daily-iceberg: ## Hermetic fixture run into an Iceberg lakehouse (SQLite catalog). Needs the lakehouse extra.
	PYTHONPATH=python $(PY) -m ob run --date $(FIXTURE_DATE) --profile fixture --offline --sink iceberg
	PYTHONPATH=python $(PY) -m ob verify --date $(FIXTURE_DATE) --profile fixture --sink iceberg

profile: ## Memory profile of the hermetic run with memray. Needs the profiling extra: make profile PY=...
	@mkdir -p data/profiling
	PYTHONPATH=python $(PY) -m memray run --force -o data/profiling/run.bin -m ob run --date $(FIXTURE_DATE) --profile fixture --offline
	$(PY) -m memray stats data/profiling/run.bin > data/profiling/stats.txt
	@echo "memray stats written to data/profiling/stats.txt"

daily-full: ## The real daily run against live public sources (needs network).
	$(OB) run --date $(DATE) --profile full

run: ## Run one logical date: make run DATE=2026-10-09 PROFILE=full
	$(OB) run --date $(DATE) --profile $(PROFILE)

rebuild: ## Re-run every transform from the landing zone. Never re-fetches.
	$(OB) rebuild

# verify and golden default to the pinned fixture date, so a bare `make verify` checks
# the committed golden. A DATE= on the command line still wins.
verify golden: DATE = $(FIXTURE_DATE)
verify: ## Golden-hash determinism check for DATE.
	$(OB) verify --date $(DATE) --profile $(PROFILE)

golden: ## Re-record the golden hashes. Review the diff before committing.
	$(OB) verify --date $(DATE) --profile $(PROFILE) --update

query: ## Point-in-time read: make query AS_OF=2025-06-30
	$(OB) query $(if $(AS_OF),--as-of $(AS_OF),)

serve: ## Read-only JSON API over the warehouse on PORT (default 8080).
	$(OB) serve --port $(or $(PORT),8080)

codegen: ## Regenerate typed code and DDL from ontology/v1.toml.
	$(OB) codegen

ontology: ## Describe the ontology.
	$(OB) ontology

sources: ## List the source registry.
	$(OB) sources

test: ## Run the test suite (stdlib only, no network).
	python3 -m unittest discover -s tests -q

crates: ## Rust crates: fmt, clippy -D warnings, tests (toolchain pinned in rust-toolchain.toml).
	cargo fmt --all --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo test --locked

lint: ## Lint, if ruff is available.
	@if command -v ruff >/dev/null 2>&1; then ruff check python tests; \
	 else echo "ruff not installed; skipping (install with: uv tool install ruff)"; fi

check: test daily ## What CI runs: tests, then a full hermetic run and verify.

bench: ## Serving-API latency on a synthetic warehouse (bench/latency.py). Args: BENCH_FACTS=1000000
	python3 bench/latency.py --facts $(or $(BENCH_FACTS),200000) --issuers $(or $(BENCH_ISSUERS),2000)

reset: ## Delete ./data. A clean slate for `make daily`.
	$(OB) reset

clean: reset ## Remove data and build artefacts.
	rm -rf .pytest_cache .ruff_cache target
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
