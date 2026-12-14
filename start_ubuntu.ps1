<#
  从 Windows 打开 Ubuntu 上运行的 QuantDesk 工作台。

  Ubuntu 端先执行（只监听 Tailscale 网卡，不暴露到局域网）：
      HOST=$(tailscale ip -4) bash start_web.sh

  用法：
      .\start_ubuntu.ps1              # 自动识别 tailnet 里唯一的 Linux 设备
      .\start_ubuntu.ps1 yz-gl502vml  # 显式指定主机名或 Tailscale IP
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Target,
    [ValidateRange(1, 65535)]
    [int]$Port = 7860,
    [switch]$NoOpen
)

$ErrorActionPreference = 'Stop'

function Find-TailscaleExe {
    $cmd = Get-Command tailscale.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $fallback = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
    if (Test-Path $fallback) { return $fallback }
    return $null
}

function Resolve-UbuntuHost {
    $exe = Find-TailscaleExe
    if (-not $exe) { return $null }
    $status = & $exe status 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $linux = @(foreach ($line in $status) {
        $fields = $line -split '\s+'
        if ($fields.Count -ge 4 -and $fields[3] -eq 'linux') { $fields[1] }
    })
    if ($linux.Count -eq 1) { return $linux[0] }
    return $null
}

if (-not $Target) {
    $Target = Resolve-UbuntuHost
    if (-not $Target) {
        Write-Host '无法自动确定 Ubuntu 主机：tailnet 里可能有多台 Linux 设备，或尚未登录 Tailscale。'
        Write-Host '用法: .\start_ubuntu.ps1 <主机名或 Tailscale IP>'
        exit 1
    }
}

$url = "http://${Target}:${Port}/"

# 用 curl 而不是 Invoke-RestMethod：后者会走系统代理，
# 本机若有 127.0.0.1:xxxx 的代理客户端，tailnet 地址会被判成 502。
$curl = Get-Command curl.exe -ErrorAction SilentlyContinue
if (-not $curl) {
    Write-Host '找不到 curl.exe，无法探测服务状态。'
    exit 1
}

# curl 失败时往 stderr 写错误，PS 5.1 在 Stop 模式下会把它当成终止错误。
$curlEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$out = & $curl.Source --noproxy '*' -sS -m 8 -w "`n%{http_code}" "${url}api/health" 2>$null
$curlExit = $LASTEXITCODE
$ErrorActionPreference = $curlEap
$lines = @($out -split "`n")
$code = if ($curlExit -eq 0 -and $lines.Count -ge 2) { $lines[-1].Trim() } else { '000' }
$health = $null
if ($code -eq '200') {
    try { $health = ($lines[0..($lines.Count - 2)] -join "`n") | ConvertFrom-Json } catch { $health = $null }
}

if (-not $health -or $health.status -ne 'ok') {
    Write-Host "连不上 ${url}api/health (HTTP $code)"
    Write-Host ''
    Write-Host '请确认 Ubuntu 已在项目目录执行：'
    Write-Host '    HOST=$(tailscale ip -4) bash start_web.sh'
    exit 1
}

Write-Host "已连接 Ubuntu 工作台: $url (v$($health.version))"
if (-not $NoOpen) { Start-Process $url }
