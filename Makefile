DB ?= postgresql://elig:elig@localhost:5432/eligibility
AS_OF ?= 2026-12-01

.PHONY: install db data demo test lint
install:
	python -m pip install -e ".[dev]"
db:
	docker compose up -d --wait
data:
	elig generate --out sample_data --as-of $(AS_OF)
demo:
	elig run --census sample_data/census.csv --carrier sample_data/carrier_roster.csv \
	  --as-of $(AS_OF) --out out/demo --db $(DB) --force
test:
	DATABASE_URL=$(DB) pytest -q
lint:
	ruff check src tests
