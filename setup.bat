@echo off
setlocal
cd /d "%~dp0"
where docker >nul || goto failed
where npm.cmd >nul || goto failed
docker info >nul 2>&1 || docker desktop start || goto failed
if not exist .env powershell.exe -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $b=New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $pw=[BitConverter]::ToString($b).Replace('-',''); $s=(Get-Content .env.example -Raw).Replace('replace-with-local-password',$pw); $file=New-Item .env -ItemType File; $me=[Security.Principal.WindowsIdentity]::GetCurrent().Name; icacls .env /inheritance:r /grant:r ($me+':F') 'SYSTEM:F' | Out-Null; if($LASTEXITCODE){exit 1}; Set-Content .env $s -Encoding ASCII" || goto failed
if not exist private mkdir private
powershell.exe -NoProfile -NonInteractive -Command "$me=[Security.Principal.WindowsIdentity]::GetCurrent().Name; icacls private /inheritance:r /grant:r ($me+':(OI)(CI)F') 'SYSTEM:(OI)(CI)F'; exit $LASTEXITCODE" || goto failed
call npm.cmd --prefix frontend ci || goto failed
docker compose build api || goto failed
docker compose up -d --wait postgres || goto failed
docker compose --profile app run --rm --no-deps migrate || goto failed
docker compose --profile app run --rm --no-deps -v "%CD%\private:/credentials" api python -m scripts.seed --token-file /credentials/tokens.json || goto failed
echo Setup complete. Existing tokens are unchanged. New installations use private\tokens.json.
call launch.bat %*
exit /b %errorlevel%
:failed
echo Setup failed. Check Docker Desktop, Node.js and the error above.
exit /b 1
