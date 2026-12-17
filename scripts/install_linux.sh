#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
PYTHON="${FIELD_DEPLOY_PYTHON:-python3.11}"
"$PYTHON" -c 'import sys,platform; assert sys.version_info[:2] == (3,11), "This offline wheelhouse requires Python 3.11"; assert platform.machine() in ("x86_64","AMD64"), "This bundle targets Linux x86_64"'
"$PYTHON" -m venv .venv
.venv/bin/python -m pip install --no-index --find-links wheelhouse -r requirements.lock
printf '%s\n' 'Installed offline. Start: bash scripts/start_linux.sh' 'CLI: .venv/bin/python -m field_deploy --help'
