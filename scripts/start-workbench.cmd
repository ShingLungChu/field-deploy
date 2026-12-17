@echo off
cd /d "%~dp0"
field-deploy.exe --data-dir "%~dp0data" serve
pause
