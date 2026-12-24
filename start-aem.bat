@echo off
chcp 65001 >nul
setlocal EnableExtensions

set "ROOT_DIR=%~dp0"
if "%ROOT_DIR:~-1%"=="\" set "ROOT_DIR=%ROOT_DIR:~0,-1%"
set "BACKEND_DIR=%ROOT_DIR%\backend"
set "FRONTEND_DIR=%ROOT_DIR%\frontend"

echo ==================================================
echo   AEM - Agent Evaluation Middleware Startup
echo ==================================================

where uv >nul 2>nul
if errorlevel 1 (
    echo [ERROR] uv not found in PATH.
    exit /b 1
)
where pnpm >nul 2>nul
if errorlevel 1 (
    echo [ERROR] pnpm not found in PATH.
    exit /b 1
)

echo [1/4] Checking MySQL and Redis connectivity from backend\.env ...
powershell -NoProfile -Command ^
  "$envFile = '%BACKEND_DIR%\.env'; if (-not (Test-Path $envFile)) { Write-Error 'backend\.env not found'; exit 1 };" ^
  "$lines = Get-Content $envFile;" ^
  "$mysqlLine = ($lines | Where-Object { $_ -match '^AEM_MYSQL_DSN=' }) -replace '^AEM_MYSQL_DSN=','';" ^
  "$redisLine = ($lines | Where-Object { $_ -match '^AEM_REDIS_URL=' }) -replace '^AEM_REDIS_URL=','';" ^
  "$targets = @();" ^
  "if ($mysqlLine -match '@([^:/]+):(\d+)/') { $targets += ,@('MySQL', $Matches[1], [int]$Matches[2]) }" ^
  "if ($redisLine -match '//(?:[^@]+@)?([^:/]+):(\d+)') { $targets += ,@('Redis', $Matches[1], [int]$Matches[2]) }" ^
  "foreach ($t in $targets) {" ^
  "  $tcp = New-Object System.Net.Sockets.TcpClient;" ^
  "  $ok = $tcp.BeginConnect($t[1], $t[2], $null, $null).AsyncWaitHandle.WaitOne(2000, $false) -and $tcp.Connected;" ^
  "  $tcp.Close();" ^
  "  if (-not $ok) { Write-Host ('[ERROR] ' + $t[0] + ' unreachable at ' + $t[1] + ':' + $t[2]); exit 1 }" ^
  "  Write-Host ('  OK: ' + $t[0] + ' (' + $t[1] + ':' + $t[2] + ')');" ^
  "}"
if errorlevel 1 (
    echo [ERROR] Please start MySQL and Redis first ^(e.g. VM docker compose up -d^).
    exit /b 1
)

echo [2/4] Running database migrations and demo seed ...
pushd "%BACKEND_DIR%"
uv run alembic upgrade head
if errorlevel 1 (
    popd
    echo [ERROR] Alembic migration failed.
    exit /b 1
)
uv run python scripts/seed_demo.py
if errorlevel 1 (
    popd
    echo [ERROR] Seed demo script failed.
    exit /b 1
)
popd

echo [3/4] Starting AEM Backend ^(http://127.0.0.1:8000^) ...
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if %errorlevel%==0 (
    echo   Backend already listening on port 8000.
) else (
    powershell -NoProfile -Command "Start-Process -FilePath 'cmd.exe' -ArgumentList '/k','title AEM-Backend && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000' -WorkingDirectory '%BACKEND_DIR%'"
)

echo [4/4] Starting AEM Frontend ^(http://localhost:5173^) ...
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if %errorlevel%==0 (
    echo   Frontend already listening on port 5173.
) else (
    powershell -NoProfile -Command "Start-Process -FilePath 'cmd.exe' -ArgumentList '/k','title AEM-Frontend && pnpm dev' -WorkingDirectory '%FRONTEND_DIR%'"
)

echo Waiting for services to become ready ...
powershell -NoProfile -Command ^
  "$okApi = $false; $okUi = $false;" ^
  "for ($i = 0; $i -lt 30; $i++) {" ^
  "  if (-not $okApi) { try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health' -TimeoutSec 2; if ($r.data.status -eq 'healthy') { $okApi = $true } } catch {} }" ^
  "  if (-not $okUi) { try { $r2 = Invoke-WebRequest -Uri 'http://localhost:5173' -UseBasicParsing -TimeoutSec 2; if ($r2.StatusCode -eq 200) { $okUi = $true } } catch {} }" ^
  "  if ($okApi -and $okUi) { break }" ^
  "  Start-Sleep -Seconds 1;" ^
  "}" ^
  "if (-not $okApi) { Write-Host '[WARN] Backend health check timed out.'; exit 1 }" ^
  "if (-not $okUi) { Write-Host '[WARN] Frontend check timed out.'; exit 1 }" ^
  "Write-Host '  Backend  : http://127.0.0.1:8000  (Health: healthy)';" ^
  "Write-Host '  API Docs : http://127.0.0.1:8000/docs';" ^
  "Write-Host '  Frontend : http://localhost:5173';"
if errorlevel 1 (
    echo [WARN] One or more services did not pass health check in time. Check the AEM-Backend / AEM-Frontend windows.
    exit /b 1
)

echo ==================================================
echo   AEM started successfully!
echo ==================================================
exit /b 0
