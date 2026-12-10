DB ?= postgresql://elig:elig@localhost:5432/eligibility
MSSQL ?= mssql://sa:Elig_Pass123!@localhost:1433/eligibility
AS_OF ?= 2026-12-01

.PHONY: install db db-mssql data demo demo-mssql test lint
install:
	python -m pip install -e ".[dev]"
db:
	docker compose up -d --wait db
db-mssql:      ## SQL Server 2022 Developer edition in Docker
	docker compose --profile mssql up -d --wait mssql
data:
	elig generate --out sample_data --as-of $(AS_OF)
demo:
	elig run --census sample_data/census.csv --carrier sample_data/carrier_roster.csv \
	  --as-of $(AS_OF) --out out/demo --db $(DB) --force
demo-mssql:
	elig run --census sample_data/census.csv --carrier sample_data/carrier_roster.csv \
	  --as-of $(AS_OF) --out out/demo-mssql --db '$(MSSQL)' --force
test:          ## set MSSQL_URL too to include the SQL Server integration tests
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
