@echo off
setlocal
cd /d "%~dp0"
if not exist .env goto setup
if not exist frontend\node_modules\.bin\vite.cmd goto setup
docker info >nul 2>&1 || docker desktop start || exit /b 1
call npm.cmd --prefix frontend run build || exit /b 1
docker compose -f docker-compose.yml -f compose.console.yml --profile app up --build -d --wait api payment-worker analytics-worker || exit /b 1
if /i not "%~1"=="--no-browser" start "" http://127.0.0.1:8000/
exit /b 0
:setup
echo Run setup.bat first.
exit /b 1
