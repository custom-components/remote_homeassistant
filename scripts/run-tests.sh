#!/usr/bin/env bash
# run-tests.sh - local mirror of the CI run (.github/workflows/ci.yaml).
#
# Stages:
#   1/3 structural harness: selftest, then the real run (stdlib Python only)
#   2/3 ruff, at the CI pin
#   3/3 pytest with coverage, requirements_test.txt by default
#
# Usage:
#   bash scripts/run-tests.sh                # all stages
#   bash scripts/run-tests.sh --struct-only  # stage 1 only, no host tools
#
# Environment:
#   REQUIREMENTS   requirements file for stage 3
#                  (default requirements_test.txt; requirements_test_min.txt
#                  runs the oldest Home Assistant of the CI matrix)
#   RUFF_VERSION   ruff to look for (default 0.17.4, the CI pin)
#   TEST_ARGS      extra pytest arguments (default none)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "${REPO_ROOT}"

RUFF_VERSION="${RUFF_VERSION:-0.17.4}"
REQUIREMENTS="${REQUIREMENTS:-requirements_test.txt}"

log() { printf 'run-tests: %s\n' "$1"; }
die() { printf 'run-tests: ERROR: %s\n' "$1" >&2; exit 1; }

# Stage 1/3: structural harness, always, any host with Python 3.
log "stage 1/3: structural harness"
command -v python3 >/dev/null 2>&1 \
  || die "python3 not found: install Python 3.12 or newer (https://www.python.org/downloads/)"
python3 tools/remote_homeassistant_check/harness.py --selftest
python3 tools/remote_homeassistant_check/harness.py

if [ "${1:-}" = "--struct-only" ]; then
  log "structure only: done"
  exit 0
fi

# Stage 2/3: ruff, at the CI pin.
log "stage 2/3: ruff ${RUFF_VERSION}"
command -v ruff >/dev/null 2>&1 \
  || die "ruff not found: pipx install \"ruff==${RUFF_VERSION}\" (CI pins the same version)"
ruff --version
ruff check .

# Stage 3/3: pytest with coverage, against a real Home Assistant.
log "stage 3/3: pytest (${REQUIREMENTS})"
python3 -c "import homeassistant" >/dev/null 2>&1 \
  || die "Home Assistant for tests not installed: python3 -m venv .venv && . .venv/bin/activate && pip install -r ${REQUIREMENTS}"
python3 -m pytest --durations=10 --cov --cov-report=term-missing ${TEST_ARGS:-}

log "all stages passed"
