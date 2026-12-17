#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
PYTHON="${FIELD_DEPLOY_PYTHON:-python3.11}"
PLATFORM="$("$PYTHON" -c 'import sys,platform; assert sys.version_info[:2] == (3,11), "Offline wheels require Python 3.11"; print(sys.platform + "-" + platform.machine().lower())')"
case "$PLATFORM" in
  linux-x86_64|linux-amd64) PLATFORM=linux-x86_64 ;;
  darwin-arm64|darwin-aarch64) PLATFORM=darwin-arm64 ;;
  darwin-x86_64|darwin-amd64) PLATFORM=darwin-x86_64 ;;
  *) printf '%s\n' "Unsupported offline platform: $PLATFORM" >&2; exit 2 ;;
esac
WHEELS="${FIELD_DEPLOY_WHEELHOUSE:-wheelhouse/$PLATFORM}"
if [[ -z "${FIELD_DEPLOY_WHEELHOUSE:-}" && "$PLATFORM" == linux-x86_64 && ! -d "$WHEELS" ]]; then
  WHEELS=wheelhouse
fi
if [[ ! -d "$WHEELS" ]] || ! compgen -G "$WHEELS/*.whl" >/dev/null; then
  printf '%s\n' "No offline dependencies for $PLATFORM. Provide FIELD_DEPLOY_WHEELHOUSE with matching Python 3.11 wheels, or FIELD_DEPLOY_PYTHON with installed dependencies." >&2
  exit 2
fi
"$PYTHON" -m venv .venv
.venv/bin/python -m pip install --no-index --find-links "$WHEELS" -r requirements.lock
printf '%s\n' "Installed offline for $PLATFORM. CLI: .venv/bin/python -m field_deploy --help"
