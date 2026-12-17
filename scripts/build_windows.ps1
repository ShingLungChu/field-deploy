param([string]$Python = "python")
$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $projectRoot
try {
    & $Python scripts/prepare_offline_runtime.py
    if ($LASTEXITCODE -ne 0) { throw "Offline runtime preparation failed" }
    & $Python -m PyInstaller --noconfirm --clean --onedir --name field-deploy --collect-all uvicorn --collect-all paramiko --add-data "field_deploy/static:field_deploy/static" --add-data "field_deploy/remote_agent.py:field_deploy" --add-data ".work/linux-runtime.tar.gz:field_deploy/resources" run.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }
    Copy-Item -LiteralPath "scripts/start-workbench.cmd" -Destination "dist/field-deploy/start-workbench.cmd"
    Copy-Item -LiteralPath "README.md", "dev_build.md", "LICENSE", "SECURITY.md" -Destination "dist/field-deploy/"
    Write-Output "Built: $projectRoot/dist/field-deploy"
} finally { Pop-Location }
