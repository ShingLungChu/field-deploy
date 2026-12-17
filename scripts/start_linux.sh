#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
exec .venv/bin/python -m field_deploy --data-dir "${FIELD_DEPLOY_DATA:-$PWD/data}" serve "$@"
