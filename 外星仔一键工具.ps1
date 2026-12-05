# 外星仔加速器 · 一键工具（控制台菜单）
# 放在仓库根目录，双击或右键「使用 PowerShell 运行」即可；也可带参数：run / state / guard / diag
#
# 注意：本文件必须保存为 UTF-8 with BOM，否则 Windows PowerShell 5.1 会按 GBK 解析导致乱码报错。

[CmdletBinding()]
param([string]$Action = "")

[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

$Root = $PSScriptRoot
if (-not $Root) { $Root = (Get-Location).Path }

# 优先用仓库里的 .venv，其次退回系统 python
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) {
        Write-Host "找不到 Python：既没有 .venv\Scripts\python.exe，PATH 里也没有 python。" -ForegroundColor Red
        Write-Host "先按 README 的「安装」一节创建虚拟环境并装依赖。"
        if (-not $Action) { Read-Host "按回车退出" }
        exit 1
    }
    $Py = $cmd.Source
}

Set-Location $Root

function Show-Header {
    param([string]$Text)
    Write-Host ""
    Write-Host ("=" * 46) -ForegroundColor DarkGray
    Write-Host "  $Text" -ForegroundColor Cyan
    Write-Host ("=" * 46) -ForegroundColor DarkGray
}

function Do-Run {
    Show-Header "开始刷今天的加速时长"
    Write-Host "自动完成：启动模拟器 → 进 App → 看广告 → 关浮层/落地页 → 点跳过 → 核对时长"
    Write-Host "全程会持续打印进度（每几秒一行），停住不动就是真卡了。"
    Write-Host "结束后模拟器保持运行。按 Ctrl+C 可随时中止。"
    Write-Host ""
    $t0 = Get-Date
    & $Py "src\scripts\adwatch.py" --keep-emulator --manual
    $code = $LASTEXITCODE
    Write-Host ""
    Write-Host ("用时 {0:N0} 秒，退出码 {1}" -f ((Get-Date) - $t0).TotalSeconds, $code) -ForegroundColor DarkGray
    if ($code -ne 0) {
        Write-Host "这次没跑通 —— 按 4「诊断」看现场，或把上面的文字贴到 issue 里。" -ForegroundColor Yellow
    }
    Write-Host "日志：$Root\output\adwatch.log" -ForegroundColor DarkGray
}

function Do-State {
    Show-Header "今日进度"
    & $Py "src\scripts\adwatch.py" --state
    Write-Host ""
    & $Py "src\tools\etapi.py" duration
}

function Do-Guard {
    Show-Header "PC 端守护状态"
    & $Py "src\scripts\guard.py" --status
}

function Do-Diag {
    Show-Header "诊断（只读，不会点任何东西）"
    & $Py "src\scripts\adwatch.py" --diagnose
}

function Do-Log {
    $log = Join-Path $Root "output\adwatch.log"
    if (Test-Path $log) { Start-Process notepad.exe $log }
    else { Write-Host "还没有日志，先跑一次「1」。" -ForegroundColor Yellow }
}

switch ($Action.ToLower()) {
    "run"   { Do-Run;   exit 0 }
    "state" { Do-State; exit 0 }
    "guard" { Do-Guard; exit 0 }
    "diag"  { Do-Diag;  exit 0 }
}

while ($true) {
    Clear-Host
    Write-Host ""
    Write-Host "  外星仔加速器 · 一键工具" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "   1  刷今天的加速时长（自动看广告，无人值守）"
    Write-Host "   2  查看今天的进度和剩余时长"
    Write-Host "   3  查看 PC 端「退出自动暂停」守护状态"
    Write-Host "   4  诊断（卡住 / 连不上 / 报错时先跑这个）"
    Write-Host "   5  打开运行日志"
    Write-Host "   6  退出"
    Write-Host ""
    $c = Read-Host "   请选择 [1-6]"

    switch ($c) {
        "1" { Clear-Host; Do-Run;   Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "2" { Clear-Host; Do-State; Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "3" { Clear-Host; Do-Guard; Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "4" { Clear-Host; Do-Diag;  Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "5" { Do-Log }
        "6" { exit 0 }
        default { }
    }
}