#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# Build on the oldest glibc Linux distribution you intend to support.
python3 scripts/prepare_offline_runtime.py
python3 -m PyInstaller --noconfirm --clean --onedir --name field-deploy --collect-all uvicorn --collect-all paramiko --add-data 'field_deploy/static:field_deploy/static' --add-data 'field_deploy/remote_agent.py:field_deploy' --add-data '.work/linux-runtime.tar.gz:field_deploy/resources' run.py
cp LICENSE README.md dev_build.md SECURITY.md dist/field-deploy/
