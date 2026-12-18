# ============================================================
#  VLSH launcher -- Windows PowerShell
#
#  和 .启动论坛.bat 功能相同，但界面更友好：
#    - 彩色输出
#    - 更清楚的错误提示
#    - 支持 -Port 参数（默认 8921）
#
#  用法：
#      .\.start.ps1                  # 启动
#      .\.start.ps1 -Port 9000       # 换端口（注意：frp 指向 8921，换了就穿不出去）
#
#  如果提示「无法加载文件，因为在此系统上禁止运行脚本」，用：
#      powershell -ExecutionPolicy Bypass -File .start.ps1
#  或者改用 .启动论坛.bat（不受执行策略限制）。
# ============================================================
param(
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# ---- 找 Python --------------------------------------------------
$py = $null

# 1. 环境变量显式指定
if ($env:DSH_PYTHON -and (Test-Path -LiteralPath $env:DSH_PYTHON)) {
    $py = $env:DSH_PYTHON
}

# 2. 仓库自带的虚拟环境
if (-not $py) {
    $venv = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { $py = $venv }
}

# 3. 系统 PATH
if (-not $py) {
    foreach ($name in @('python.exe', 'py.exe')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { $py = $cmd.Source; break }
    }
}

if (-not $py) {
    Write-Host ""
    Write-Host "  [错误] 没找到 Python。" -ForegroundColor Red
    Write-Host "         去 https://www.python.org/downloads/ 装 3.9 或更新版本，"
    Write-Host "         安装时勾选 'Add Python to PATH'。"
    Write-Host ""
    exit 1
}

# ---- 版本检查 ---------------------------------------------------
$ver = & $py -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
$ok = & $py -c "import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "  [错误] Python 版本太低：$ver" -ForegroundColor Red
    Write-Host "         需要 3.9 或更新版本。"
    Write-Host ""
    exit 1
}

Write-Host ""
Write-Host "  Python: $ver" -ForegroundColor DarkGray
Write-Host "  路径  : $py" -ForegroundColor DarkGray

# ---- 交给 start.py ---------------------------------------------
# （.start.py：先自检，再调 launch.py；带 .start 前缀是因为启动脚本
#   在仓库里是隐藏文件，名字统一成 .start.*）
# 端口固定 8921 是 frp 的约定；-Port 只对本地临时调试有用。
if ($Port -gt 0) {
    Write-Host "  [提示] 换端口后 frp 就用不了了（它指向 8921）。" -ForegroundColor Yellow
    $env:ANSTUDY_PORT = "$Port"
}

# 走 .start.py：它会先把系统/Python/文件/端口自检打出来，再交给 launch.py。
# 之前直接调 launch.py，那几行自检就没了（.start.py 里才有）。
& $py (Join-Path $PSScriptRoot '.start.py')
exit $LASTEXITCODE
