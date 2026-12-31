@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "PORT=8921"
if not "%~1"=="" set "PORT=%~1"
if "%PORT%"=="" exit /b 2
for /f "delims=0123456789" %%X in ("%PORT%") do exit /b 2
if errorlevel 1 (
  echo 端口必须是数字。
  exit /b 2
)

:retry
set "OURS="
for /f "usebackq delims=" %%I in (`powershell.exe -NoProfile -NonInteractive -Command "$n=%PORT%; $x=@(Get-NetTCPConnection -State Listen -LocalPort $n -ErrorAction SilentlyContinue); foreach($p in @($x | Select-Object -ExpandProperty OwningProcess -Unique)){ $q=Get-CimInstance Win32_Process -Filter ('ProcessId='+$p) -ErrorAction SilentlyContinue; if($q -and $q.Name -eq 'python.exe' -and $q.CommandLine -and $q.CommandLine -match '(?i)VLSH' -and $q.CommandLine -match '(?i)(serve|launch)\.py' -and $q.CommandLine -notmatch '(?i)(test|cleanup)' ){Write-Output $p} }"`) do (
  set "OURS=%%I"
)
if not defined OURS goto :check
for %%P in (%OURS%) do taskkill /PID %%P /F >nul 2>&1
ping -n 2 127.0.0.1 >nul
goto :retry

:check
powershell.exe -NoProfile -NonInteractive -Command "$n=%PORT%; $l=@(Get-NetTCPConnection -State Listen -LocalPort $n -ErrorAction SilentlyContinue); if($l.Count -gt 0){exit 1} else {exit 0}" >nul 2>&1
if errorlevel 1 (
  echo [VLSH] 端口 %PORT% 仍有监听，请检查进程权限或其他程序。
  exit /b 1
)
if defined OURS echo [VLSH] 端口 %PORT% 已释放；若 frpc 还在运行，未停止它。& exit /b 0
echo [VLSH] 端口 %PORT% 当前没有监听进程。
exit /b 0
