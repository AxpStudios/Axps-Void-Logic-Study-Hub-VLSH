# PowerShell 5.1+ / 7：只停止占用本机 8921 的 Python 服务进程。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File .关闭端口.ps1
# 先查看：.\.关闭端口.ps1 -WhatIf
[CmdletBinding(SupportsShouldProcess = $true)]
param([int]$Port = 8921)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$target = [string]$Port
$listening = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique)
if ($listening.Count -eq 0) {
    Write-Host "[VLSH] 端口 $target 当前没有监听进程。"
    exit 0
}

$failed = $false
foreach ($processId in $listening) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
    if (-not $proc) { continue }
    # 不假定 PID 永远对应同一个程序；端口被其他软件复用时本次不改动。
    $cmd = [string]$proc.CommandLine
    $norm = $cmd.Replace('\', '/')
    if ($proc.Name -ine 'python.exe' -or $norm -notmatch '(?i)/VLSH/(?:serve|launch)\.py(?:$|\s)' -or $norm -match '(?i)/(?:pytest|unittest|cleanup_test_data|test_)' -or $cmd -match '(?i)\s-(?:c|m|Command)\s') {
        Write-Warning "端口 $target 的 PID $processId 不是 VLSH 的 Python 启动器或服务，跳过。"
        continue
    }
    if ($PSCmdlet.ShouldProcess("PID $processId ($($proc.Name)) on port $target", '结束 VLSH 进程')) {
        try {
            Stop-Process -Id $processId -Force -ErrorAction Stop
        } catch {
            Write-Warning "结束 PID $processId 时报告：$($_.Exception.Message)"
        }
    }
}

if ($WhatIfPreference) { exit 0 }
$left = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
if ($left.Count -gt 0) {
    Write-Warning "端口 $target 仍有监听，请确认进程权限或其是否为其他程序。"
    exit 1
}
# 只报告，不结束关联进程；比如 frpc 不属于 Python 服务。
$tunnels = @(Get-CimInstance Win32_Process -Filter "Name='frpc.exe' OR Name='frpc'.exe" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($target) })
if ($tunnels.Count -gt 0) { Write-Host '[VLSH] 端口已释放；frpc 仍在运行，未停止。' }
else { Write-Host "[VLSH] 端口 $target 已释放。" }
exit 0
