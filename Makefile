UV ?= uv
RUN = $(UV) run --offline --no-sync
UV_HELP = Install or upgrade uv to the version required in pyproject.toml: https://docs.astral.sh/uv/getting-started/installation/

.PHONY: setup check check-integration check-stack

setup:
	@if ! command -v "$(UV)" >/dev/null 2>&1 || ! "$(UV)" --offline version --short >/dev/null; then \
		printf '%s\n' '$(UV_HELP)' >&2; exit 1; \
	fi
	$(UV) sync --locked --managed-python
	$(RUN) python scripts/prepare_model.py

check:
	$(RUN) ruff format --check .
	$(RUN) ruff check .
	$(RUN) mypy src scripts tests
	$(RUN) pytest -q tests --ignore=tests/integration
	$(RUN) python scripts/check_decisions.py

check-integration:
	@files=$$(find tests/integration -type f \( -name 'test_*.py' -o -name '*_test.py' \) -print) || exit $$?; \
	if [ -n "$$files" ]; then \
		$(RUN) pytest -q tests/integration; \
	else \
		printf '%s\n' 'No integration test files found.'; \
	fi

check-stack:
	$(RUN) python scripts/check_stack.py
	$(RUN) python -m scripts.check_search_stack
