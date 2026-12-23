# Default: list recipes (avoids accidentally invoking dev-link)
default:
    @just --list

# Install dev dependencies. --inexact keeps the DSE wheels `just dse` installed.
setup:
    uv sync --inexact

# Install the Keysight DSE wheels beside the package, from wheels/requirements.txt
# (list the wheel files Keysight provided there). The full suite needs them; `test-no-dse` does not.
dse:
    uv pip install -r wheels/requirements.txt

# Ruff lint
lint *args='':
    uv run ruff check fabricgym_kaidcb/ tests/ scripts/ {{ args }}

# Ruff lint with autofix
lint-fix:
    uv run ruff check --fix fabricgym_kaidcb/ tests/ scripts/

# Ruff format
fmt:
    uv run ruff format fabricgym_kaidcb/ tests/ scripts/

# Ruff format check (no writes)
fmt-check:
    uv run ruff format --check fabricgym_kaidcb/ tests/ scripts/

# Type-check with mypy.
typecheck:
    uv run mypy fabricgym_kaidcb scripts

# Unit tests, with the branch-coverage gate
test *args='':
    uv run pytest tests/ --cov=fabricgym_kaidcb --cov-branch --cov-report=term-missing:skip-covered --cov-fail-under=90 {{ args }}

# The wheel-free tier, for a venv without the Keysight DSE wheels (what any
# checkout outside Keysight has; CI's test:no-dse). Allows only their skip.
# Coverage leaves out the modules that need the wheels: see .coveragerc-no-dse.
test-no-dse *args='':
    KAIDCB_DSE_ABSENT_OK=1 uv run pytest tests/ --cov=fabricgym_kaidcb --cov-branch --cov-config=.coveragerc-no-dse --cov-report=term-missing:skip-covered --cov-fail-under=90 {{ args }}

# Fail loudly if pyproject.toml is in dev-link mode (committing this state
# would yank fabricgym's editable install in anyone else's venv).
check-dev-state:
    @if grep -q '^fabricgym = { path = ' pyproject.toml; then \
        echo "ERROR: pyproject.toml is in dev-link mode (fabricgym resolves from sibling path)."; \
        echo "       Run 'just unlink' before committing."; \
        exit 1; \
    fi

# Lint + format-check + tests + dev-state assertion
check: lint fmt-check test check-dev-state

# Rewrite [tool.uv.sources].fabricgym to resolve from ../fabricgym (sibling
# editable) so local edits to fabricgym take effect immediately and cross-repo
# `uv pip install -e ../fabricgym-kaidcb` from a fabricgym venv doesn't yank
# the editable fabricgym. Reverse with `just unlink` before committing.
dev-link:
    python3 scripts/_toggle_source.py dev
    uv sync --inexact

# Back to the committed form: FabricGym from PyPI.
unlink:
    python3 scripts/_toggle_source.py release
    uv sync --inexact
