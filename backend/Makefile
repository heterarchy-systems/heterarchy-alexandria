.PHONY: install-local format_check type_checking cli_smoke test ci mechanical_check

PYTHONPYCACHEPREFIX ?= $(or $(XDG_CACHE_HOME),$(HOME)/.cache)/heterarchy-alexandria/pycache
export PYTHONPYCACHEPREFIX

install-local:
	uv sync --no-editable --reinstall-package heterarchy-alexandria

format_check:
	uv run --no-editable ruff format --check .
	uv run --no-editable ruff check .

type_checking:
	uv run --no-editable pyrefly check

cli_smoke:
	rm -rf build && uv run --isolated --with . --refresh-package heterarchy-alexandria heterarchy-alexandria --help >/dev/null

test:
	./scripts/run-postgres-tests.sh

mechanical_check:
	uv run python scripts/verification/verify_contracts.py

ci: format_check type_checking cli_smoke test mechanical_check
