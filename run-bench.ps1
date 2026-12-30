#Requires -Version 5.1
<#
  run-bench.ps1  —  一键跑分（Windows PowerShell 5.1 / 7 都能跑）

  它做四件事：
    1. 自动找到你的 agent 文件夹（不用知道它在哪）
    2. 检查 Python 和依赖，缺了就装
    3. 生成 / 刷新 headless 入口 run_agent.cmd
    4. 调 harness-bench 提交跑分

  用法（在项目文件夹里开 PowerShell）：
    powershell -ExecutionPolicy Bypass -File .\run-bench.ps1            # 全自动：找 → 自检 → 跑分
    powershell -ExecutionPolicy Bypass -File .\run-bench.ps1 -Test       # 只自检，不提交
    powershell -ExecutionPolicy Bypass -File .\run-bench.ps1 -Project "D:\code\bigfish-agent"
    powershell -ExecutionPolicy Bypass -File .\run-bench.ps1 -DataId websearch-bench@v1

  说明：跑分平台会把模型地址 / 凭据放进环境变量；本项目 config 优先读环境变量，
        .env 只是兜底，所以不会被本地 key 覆盖。
#>
[CmdletBinding()]
param(
    [string]$Project = "",
    [string]$DataId  = "websearch-bench@v1",
    [switch]$Test,
    [switch]$SkipTest,
    [switch]$SkipDeps
)

$ErrorActionPreference = "Stop"

# 中文 Windows 默认 GBK：不改这两行，管道里的中文题目会变成问号、回显也会乱码
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
try { $OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}

function Line([string]$text, [string]$color = "Gray") { Write-Host $text -ForegroundColor $color }
function Step([string]$n, [string]$text) { Write-Host ""; Write-Host "[$n] $text" -ForegroundColor Cyan }
function Ok([string]$text)   { Write-Host "    OK  $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "    !!  $text" -ForegroundColor Yellow }
function Die([string]$text)  { Write-Host "    XX  $text" -ForegroundColor Red; exit 1 }

# 跑外部程序：stderr 一律当普通输出，别让 $ErrorActionPreference=Stop 把它变成异常
function Run-Native([string]$exe, [string[]]$argv) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $text = (& $exe @argv 2>&1 | Out-String).Trim()
        $code = $LASTEXITCODE
    } catch {
        $text = "$($_.Exception.Message)"
        $code = 1
    } finally {
        $ErrorActionPreference = $old
    }
    return [pscustomobject]@{ Code = $code; Text = $text }
}

function Run-WithStdin([string]$exe, [string]$payload) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $text = ($payload | & $exe 2>&1 | Out-String).Trim()
        $code = $LASTEXITCODE
    } catch {
        $text = "$($_.Exception.Message)"
        $code = 1
    } finally {
        $ErrorActionPreference = $old
    }
    return [pscustomobject]@{ Code = $code; Text = $text }
}

# ---------------------------------------------------------------- 1. 找项目
function Test-AgentDir([string]$p) {
    if ([string]::IsNullOrWhiteSpace($p)) { return $false }
    if (-not (Test-Path -LiteralPath $p)) { return $false }
    $a = Join-Path $p "main.py"
    $b = Join-Path $p "core\agent.py"
    return ((Test-Path -LiteralPath $a) -and (Test-Path -LiteralPath $b))
}

function Find-AgentDir {
    $roots = New-Object System.Collections.ArrayList
    if ($PSScriptRoot) {
        [void]$roots.Add($PSScriptRoot)
        $parent = Split-Path -Path $PSScriptRoot -Parent
        if ($parent) { [void]$roots.Add($parent) }
    }
    [void]$roots.Add((Get-Location).Path)
    foreach ($n in @("Desktop", "Documents", "Downloads", "OneDrive\Desktop", "OneDrive\Documents")) {
        $cand = Join-Path $env:USERPROFILE $n
        if (Test-Path -LiteralPath $cand) { [void]$roots.Add($cand) }
    }

    $uniq = $roots | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique

    # 1) 自己 + 直接子文件夹（bigfish-agent / run-agent / RUN-agent）
    foreach ($r in $uniq) {
        foreach ($name in @("", "bigfish-agent", "run-agent", "RUN-agent", "run_agent")) {
            if ($name) { $cand = Join-Path $r $name } else { $cand = $r }
            if (Test-AgentDir $cand) { return (Resolve-Path -LiteralPath $cand).Path }
        }
    }

    # 2) 往下找 4 层，认 main.py + core\agent.py 这个组合
    foreach ($r in $uniq) {
        try {
            $hits = Get-ChildItem -LiteralPath $r -Recurse -Depth 4 -Filter "main.py" -File -ErrorAction SilentlyContinue
        } catch { continue }
        foreach ($h in $hits) {
            if (Test-AgentDir $h.DirectoryName) { return $h.DirectoryName }
        }
    }
    return ""
}

Line ""
Line "====================  Run Agent 跑分助手  ====================" "DarkCyan"

Step 1 "定位 agent 文件夹"
$dir = ""
if ($Project) {
    if (-not (Test-AgentDir $Project)) { Die "你给的 -Project 不像 agent 目录：$Project（里头要有 main.py 和 core\agent.py）" }
    $dir = (Resolve-Path -LiteralPath $Project).Path
} else {
    $dir = Find-AgentDir
}
if (-not $dir) {
    Die "没找到 agent 文件夹。把 bigfish-agent 整个文件夹放到桌面 / 下载 / 文档，或者用 -Project 指定：`n        powershell -ExecutionPolicy Bypass -File .\run-bench.ps1 -Project 'D:\路径\bigfish-agent'"
}
Ok $dir

# ---------------------------------------------------------------- 2. 找 Python
Step 2 "挑 Python 解释器"
$cands = @()
if (Get-Command py -ErrorAction SilentlyContinue)     { $cands += , @("py", "-3") }
if (Get-Command python -ErrorAction SilentlyContinue) { $cands += , @("python") }
if ($cands.Count -eq 0) { Die "没找到 Python。装一个 3.9+（安装时勾 Add python.exe to PATH）再回来。" }

$probe = @("-c", "import rich, requests, bs4")
$probeOpt = @("-c", "import lxml, asteval")
$pyExe = ""
$pyPre = @()
$depsOk = $false
$firstOk = $null

foreach ($c in $cands) {
    $exe = $c[0]
    if ($c.Count -gt 1) { $pre = $c[1..($c.Count - 1)] } else { $pre = @() }
    $v = Run-Native $exe ($pre + @("--version"))
    if ($v.Code -ne 0 -or $v.Text -notmatch "Python 3") { continue }
    if (-not $firstOk) { $firstOk = $c }
    $r = Run-Native $exe ($pre + $probe)
    if ($r.Code -eq 0) {
        $pyExe = $exe
        $pyPre = $pre
        $depsOk = $true
        Ok ("{0} {1} -> {2}（依赖齐全，就用它）" -f $exe, ($pre -join " "), $v.Text)
        break
    }
}

if (-not $depsOk -and $firstOk) {
    $pyExe = $firstOk[0]
    if ($firstOk.Count -gt 1) { $pyPre = $firstOk[1..($firstOk.Count - 1)] } else { $pyPre = @() }
    Ok ("{0} {1}（依赖不全，下一步装）" -f $pyExe, ($pyPre -join " "))
}
if (-not $pyExe) { Die "Python 装是装了，但调不起来。手动试：python --version" }

# ---------------------------------------------------------------- 3. 依赖
Step 3 "检查依赖"
if ($depsOk) {
    Ok "必需依赖齐全（rich / requests / bs4）"
} elseif ($SkipDeps) {
    Warn "依赖不全，但你指定了 -SkipDeps"
} else {
    Warn "必需依赖不全，开始安装（第一次要等一两分钟）…"
    Push-Location -LiteralPath $dir
    try { $inst = Run-Native $pyExe ($pyPre + @("-m", "pip", "install", "-r", "requirements.txt")) } finally { Pop-Location }
    if ($inst.Text) { Write-Host $inst.Text -ForegroundColor DarkGray }
    $r = Run-Native $pyExe ($pyPre + $probe)
    if ($r.Code -ne 0) { Die "依赖装失败，手动跑：python -m pip install -r requirements.txt" }
    $depsOk = $true
    Ok "依赖装好了"
}

$opt = Run-Native $pyExe ($pyPre + $probeOpt)
if ($opt.Code -eq 0) {
    Ok "lxml / asteval 也在（精读用 lxml、计算器用 asteval）"
} else {
    Warn "lxml / asteval 缺一个：解析会自动退回标准库、计算器降级，不影响跑分。想要全功能：python -m pip install -r requirements.txt"
}

# ---------------------------------------------------------------- 4. headless 入口
Step 4 "生成 headless 入口 run_agent.cmd"
$cmdPath = Join-Path $dir "run_agent.cmd"
if ($pyExe -eq "py") { $callLine = "py -3" } else { $callLine = "python" }
$cmdBody = @"
@echo off
rem Auto-generated by run-bench.ps1 -- headless entry for the benchmark runner.
rem Keep ASCII-only. No chcp: switching codepage on a piped stdin makes
rem the console host print blank lines before the answer.
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
$callLine "%~dp0main.py" --headless %*
exit /b %errorlevel%
"@
[System.IO.File]::WriteAllText($cmdPath, $cmdBody, [System.Text.Encoding]::ASCII)
Ok $cmdPath

# ---------------------------------------------------------------- 5. 本地自检
$envFile = Join-Path $dir ".env"
$hasKey = $false
if ($env:API_KEY -or $env:OPENAI_API_KEY) {
    $hasKey = $true
} elseif (Test-Path -LiteralPath $envFile) {
    $txt = Get-Content -LiteralPath $envFile -Raw -ErrorAction SilentlyContinue
    if ($txt -match "(?m)^\s*API_KEY\s*=\s*\S+") { $hasKey = $true }
}

if ($SkipTest) {
    Step 5 "跳过本地自检（-SkipTest）"
} elseif (-not $hasKey) {
    Step 5 "本地自检"
    Warn "本地没凭据（.env 里没 API_KEY，环境变量也没有），跳过自检。"
    Warn "正式跑分时平台会下发模型地址和凭据，不影响提交。"
} else {
    Step 5 "本地自检：喂一句话，看有没有答案出来"
    $q = "用一句话介绍你自己"
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $ans = ""
    Push-Location -LiteralPath $dir
    try {
        $run = Run-WithStdin $cmdPath $q
        $ans = $run.Text
    } finally {
        Pop-Location
    }
    $sw.Stop()
    if ($ans) {
        $head = $ans -replace "\s+", " "
        if ($head.Length -gt 90) { $head = $head.Substring(0, 90) + "..." }
        Ok ("{0:N1}s 返回：{1}" -f $sw.Elapsed.TotalSeconds, $head)
    } else {
        Warn "没拿到答案（这会把一道题直接判 0 分，先修好再提交）。"
        Warn "手动排错：  cd `"$dir`"  ;  echo 你好 | .\run_agent.cmd"
        exit 1
    }
}

if ($Test) {
    Line ""
    Line "自检通过，没有提交跑分。去掉 -Test 就是正式跑分。" "Yellow"
    exit 0
}

# ---------------------------------------------------------------- 6. 跑分
Step 6 "调用 harness-bench 提交跑分"
$hb = Get-Command harness-bench -ErrorAction SilentlyContinue
if (-not $hb) {
    Line ""
    Warn "没找到 harness-bench 命令。"
    Line "    按平台文档装好后再跑本脚本；或者把下面这条复制进终端手动提交：" "Gray"
    Line ("    harness-bench run --data-id {0} -- `"{1}`"" -f $DataId, $cmdPath) "White"
    exit 1
}
Ok "harness-bench -> $($hb.Source)"
Line ""
Line ("    harness-bench run --data-id {0} -- `"{1}`"" -f $DataId, $cmdPath) "DarkGray"
Line ""

$hbArgs = @("run", "--data-id", $DataId, "--", $cmdPath)
$res = Run-Native $hb.Source $hbArgs
if ($res.Text) { Write-Host $res.Text }

Line ""
if ($res.Code -eq 0) {
    Line "跑分命令正常结束。终端里那串 run_id 记下来，中断后可以用它续跑。" "Green"
} else {
    Line "harness-bench 退出码 $($res.Code) —— 把上面的报错发我，我照着改。" "Red"
}
exit $res.Code
