# 外星仔加速器 · 一键工具（控制台菜单）
# 双击桌面快捷方式即可打开；也可以带参数直接跑：run / state / guard / diag

[CmdletBinding()]
param([string]$Action = "")

[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"

$Root = "D:\DSH工作区\etalien-toolkit\etalien-toolkit-main"
$Py   = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Py)) {
    Write-Host "找不到 Python 环境：$Py" -ForegroundColor Red
    Write-Host "请确认 etalien-toolkit-main\.venv 还在原位。"
    if (-not $Action) { Read-Host "按回车退出" }
    exit 1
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
    Write-Host "自动完成：启动模拟器 → 看广告 → 关掉挡路的浮层 → 点跳过 → 核对时长"
    Write-Host "中途会一直打印进度（每几秒一行），停住不动就是真卡了。"
    Write-Host "结束后模拟器会保持运行。"
    Write-Host ""
    $t0 = Get-Date
    & $Py "src\scripts\adwatch.py" --keep-emulator --manual
    $code = $LASTEXITCODE
    Write-Host ""
    Write-Host ("用时 {0:N0} 秒，退出码 {1}" -f ((Get-Date) - $t0).TotalSeconds, $code) -ForegroundColor DarkGray
    if ($code -ne 0) {
        Write-Host "这次没跑通 —— 按 4「诊断」可以把现场一次看全，或把上面的文字发给我。" -ForegroundColor Yellow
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
    Write-Host ""
    Write-Host "把整屏文字复制发给我，就能直接定位问题。" -ForegroundColor DarkGray
}

function Do-Stop {
    Show-Header "停止正在跑的「刷时长」"
    & $Py "src\scripts\adwatch.py" --stop
    if ($LASTEXITCODE -ne 0) {
        Write-Host "没停掉的话：任务管理器 → 详细信息 → 结束 python.exe。" -ForegroundColor Yellow
    }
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
    "stop"  { Do-Stop;  exit 0 }
}

while ($true) {
    Clear-Host
    Write-Host ""
    Write-Host "  ███  外星仔加速器 · 一键工具" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "   1  刷今天的加速时长（自动看广告，全程无人值守）"
    Write-Host "   2  查看今天的进度和剩余时长"
    Write-Host "   3  查看 PC 端「退出自动暂停」守护状态"
    Write-Host "   4  诊断（卡住 / 连不上 / 报错时先跑这个）"
    Write-Host "   5  打开运行日志"
    Write-Host "   6  停止正在跑的「刷时长」（不会丢已刷到的额度）"
    Write-Host "   7  退出"
    Write-Host ""
    $c = Read-Host "   请选择 [1-7]"

    switch ($c) {
        "1" { Clear-Host; Do-Run;   Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "2" { Clear-Host; Do-State; Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "3" { Clear-Host; Do-Guard; Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "4" { Clear-Host; Do-Diag;  Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "5" { Do-Log }
        "6" { Clear-Host; Do-Stop;  Write-Host ""; Read-Host "按回车返回菜单" | Out-Null }
        "7" { exit 0 }
        default { }
    }
}