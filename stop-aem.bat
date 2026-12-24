@echo off
chcp 65001 >nul
setlocal EnableExtensions

echo ==================================================
echo   Stopping AEM Services ^(Backend:8000 / Frontend:5173^)
echo ==================================================

powershell -NoProfile -Command ^
  "$ports = @(8000, 5173);" ^
  "$pidsToKill = New-Object System.Collections.Generic.HashSet[int];" ^
  "foreach ($p in $ports) {" ^
  "  $conns = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue;" ^
  "  foreach ($c in $conns) { if ($c.OwningProcess -gt 0) { [void]$pidsToKill.Add([int]$c.OwningProcess) } }" ^
  "}" ^
  "if ($pidsToKill.Count -eq 0) {" ^
  "  Write-Host 'No listening processes found on ports 8000 or 5173.';" ^
  "} else {" ^
  "  foreach ($procId in $pidsToKill) {" ^
  "    Write-Host ('Stopping process tree PID ' + $procId + ' ...');" ^
  "    & taskkill /PID $procId /T /F | Out-Null;" ^
  "  }" ^
  "}"

taskkill /FI "WINDOWTITLE eq AEM-Backend*" /T /F >nul 2>nul
taskkill /FI "WINDOWTITLE eq AEM-Frontend*" /T /F >nul 2>nul

powershell -NoProfile -Command ^
  "Start-Sleep -Milliseconds 500;" ^
  "foreach ($p in @(8000, 5173)) {" ^
  "  $still = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue;" ^
  "  if ($still) { Write-Host ('[WARN] Port ' + $p + ' is still in use.') } else { Write-Host ('  Released port ' + $p) }" ^
  "}"

echo ==================================================
echo   AEM services stopped.
echo ==================================================
exit /b 0
