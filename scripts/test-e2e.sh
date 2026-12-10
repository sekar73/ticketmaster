#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

venv_dir=".venv-e2e"
if [[ ! -x "$venv_dir/bin/pytest" ]]; then
  python3 -m venv "$venv_dir"
  "$venv_dir/bin/pip" install -q -r tests/e2e/requirements.txt
  "$venv_dir/bin/playwright" install chromium
fi

exec "$venv_dir/bin/pytest" -c tests/e2e/pytest.ini "$@"
