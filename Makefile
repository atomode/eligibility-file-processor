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

.PHONY: hris-demo hris-mock hris-sync
hris-demo:     ## a simulated month of HR changes, nightly syncs, faults; drops and rebuilds schemas
	hris demo --db $(DB) --reset --out out/hris-demo
hris-mock:     ## run the mock HRIS API on :8834
	hris mock-server --port 8834 --rate-429 0.03 --rate-503 0.05
hris-sync:     ## sync from the API at $$HRIS_BASE_URL (default the mock on :8834) and build dw.*
	hris sync --db $(DB) --as-of $(AS_OF)
