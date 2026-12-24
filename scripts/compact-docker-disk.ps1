#Requires -Version 7.0
<#
.SYNOPSIS
    压缩 Docker Desktop 的 WSL2 虚拟磁盘，把已删除数据占用的空间真正还给 Windows。

.DESCRIPTION
    背景：Docker 里删掉镜像/容器/缓存后，docker_data.vhdx 只增不减——被释放的块在 vhdx
    内部变成空闲块，Windows 看不到回收。必须「先 prune、再 compact」两步，宿主磁盘才会变小。

    为什么用 diskpart 而不是 Optimize-VHD：
    本机 Hyper-V 的虚拟机管理服务（vmms）为 Manual/Stopped，Optimize-VHD 会报
    VirtualizationException「请验证虚拟机管理服务是否正在运行」；而启动 vmms 需要管理员。
    diskpart 的 compact vdisk 不依赖 vmms，只需要管理员权限。

    安全性：只做 compact（回收空闲块），不改分区、不动卷内数据。
    执行期间 Docker Desktop 会被停止，结束后无论成功失败都会重新拉起。

.PARAMETER Path
    docker_data.vhdx 的路径。默认取 Docker Desktop 的标准位置。

.PARAMETER StopTimeoutSeconds
    停止 Docker Desktop 后等待文件锁释放的上限秒数，默认 60。

.EXAMPLE
    # 必须以管理员身份运行 PowerShell 7
    .\scripts\compact-docker-disk.ps1

.EXAMPLE
    .\scripts\compact-docker-disk.ps1 -Path "D:\Docker\wsl\disk\docker_data.vhdx"

.NOTES
    用法（管理员 pwsh 7）：.\scripts\compact-docker-disk.ps1 [-Path <vhdx>]
#>

param(
    [string]$Path = "C:\Users\zhuzhu\AppData\Local\Docker\wsl\disk\docker_data.vhdx",
    [int]$StopTimeoutSeconds = 60
)

$ErrorActionPreference = 'Stop'

# ==============================================================================
# 前置检查
# ==============================================================================

$isAdmin = ([Security.Principal.WindowsPrincipal] `
    [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "错误：需要管理员权限。请以管理员身份启动 PowerShell 7 后重跑本脚本。" -ForegroundColor Red
    Write-Host "  （compact vdisk 是磁盘级操作，普通权限无法执行）" -ForegroundColor DarkGray
    exit 1
}

if (-not (Test-Path -LiteralPath $Path)) {
    Write-Host "错误：找不到 vhdx 文件：$Path" -ForegroundColor Red
    exit 1
}

$before = (Get-Item -LiteralPath $Path).Length / 1GB
Write-Host ("压缩前：{0:N2} GB" -f $before) -ForegroundColor Cyan

# ==============================================================================
# 停止 Docker Desktop 并等待锁释放
# ==============================================================================

Write-Host "停止 Docker Desktop ..."
try {
    docker desktop stop | Out-Null
} catch {
    Write-Host "警告：docker desktop stop 失败（$($_.Exception.Message)），将尝试直接压缩。" -ForegroundColor Yellow
}

$elapsed = 0
$released = $false
while ($elapsed -lt $StopTimeoutSeconds) {
    try {
        # 以独占方式打开一次，能打开说明 WSL 虚拟机已放开该文件
        $fs = [System.IO.File]::Open($Path, 'Open', 'ReadWrite', 'None')
        $fs.Close()
        $released = $true
        break
    } catch {
        Start-Sleep -Seconds 5
        $elapsed += 5
        Write-Host "  等待文件锁释放 ... (${elapsed}s)"
    }
}

if (-not $released) {
    Write-Host "错误：${StopTimeoutSeconds}s 内 vhdx 仍被占用，已放弃压缩。" -ForegroundColor Red
    Write-Host "  可手动执行 'wsl --shutdown' 后再重跑本脚本。" -ForegroundColor DarkGray
    # 同上：不用 `docker desktop start`，避免提权身份污染 ~/.docker 下的配置文件
    try { Start-Process explorer.exe -ArgumentList '"C:\Program Files\Docker\Docker\Docker Desktop.exe"' } catch { }
    exit 1
}

# ==============================================================================
# 生成 diskpart 脚本并压缩
# ==============================================================================

$dpScript = Join-Path $env:TEMP "compact_docker_vhdx.txt"
$dpLines = @(
    ('select vdisk file="{0}"' -f $Path),
    'attach vdisk readonly',
    'compact vdisk',
    'detach vdisk',
    'exit'
)
# 用数组写文件，不用 here-string——here-string 的 "@ 必须顶格，多行粘贴时容易被控制台打乱
Set-Content -LiteralPath $dpScript -Value $dpLines -Encoding ASCII
Write-Host "diskpart 脚本：$dpScript" -ForegroundColor DarkGray

$exitCode = 0
try {
    diskpart /s $dpScript
    $exitCode = $LASTEXITCODE
} finally {
    # 绝对不要在这里用 `docker desktop start`：本脚本以管理员身份运行，Docker Desktop
    # 会继承提权身份去写 %USERPROFILE%\.docker\daemon.json，文件 Owner 变成
    # BUILTIN\Administrators；之后用户以普通权限启动时，rename 覆盖该文件会
    # Access denied，Docker 直接崩在 "initializing settings loader" 阶段
    # （2026-12-13 实际踩到，见 docs 里的记录）。
    # 改用 explorer.exe 以登录用户（中完整性级别）身份拉起，避开提权继承。
    Write-Host "以普通权限启动 Docker Desktop ..."
    try {
        Start-Process explorer.exe -ArgumentList '"C:\Program Files\Docker\Docker\Docker Desktop.exe"'
    } catch {
        Write-Host "自动启动失败。请手动从开始菜单启动 Docker Desktop（不要用管理员身份）。" -ForegroundColor Yellow
    }
}

# ==============================================================================
# 结果
# ==============================================================================

$after = (Get-Item -LiteralPath $Path).Length / 1GB
$freed = $before - $after

if ($exitCode -ne 0) {
    Write-Host "警告：diskpart 退出码 $exitCode，压缩可能未完成。" -ForegroundColor Yellow
}

Write-Host ("压缩后：{0:N2} GB（回收 {1:N2} GB）" -f $after, $freed) -ForegroundColor Green
