# 编译增量更新帮助程序并放进 Tauri 资源目录（随安装包落到安装目录里）。
#
# 为什么需要独立的 exe（不能复用 qio.exe）：
#   * qio.exe 正在跑时删不掉也覆盖不了（2026-12-01 实测：只能改名），
#     而"替换自己的 exe"必须在旧进程退出之后；
#   * 它要能等父进程退出、逐文件替换、写注册表版本号、按需重启。
#
# 它和主程序共用 frontend/src-tauri/src/update_swap.rs（同一份替换/回滚实现），
# 主程序启动时也用同一份做自愈 —— 不许出现第二份。
#
# 用法：powershell -File scripts\build_update_helper.ps1
# 产物：frontend/src-tauri/resources/qio-update-helper.exe（resources/ 已在 .gitignore）

$ErrorActionPreference = "Stop"

$root = Split-Path $PSScriptRoot -Parent
$srcTauri = Join-Path $root "frontend\src-tauri"
$resources = Join-Path $srcTauri "resources"
# 允许外部指定 CARGO_TARGET_DIR（本机 CI/多 worktree 共用构建缓存时会用到）
$targetDir = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $srcTauri "target" }
$built = Join-Path $targetDir "release\qio-update-helper.exe"

function Invoke-External {
  param([scriptblock]$Command)
  $prev = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    & $Command 2>&1 | Select-Object -Last 5 | Out-Host
    $code = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prev
  }
  return $code
}

Write-Host "== 编译 qio-update-helper =="
Push-Location $srcTauri
try {
  $code = Invoke-External { cargo build --release --bin qio-update-helper }
  if ($code -ne 0) { Write-Host "cargo build 失败：$code"; exit 1 }
} finally {
  Pop-Location
}

if (-not (Test-Path $built)) { Write-Host "找不到构建产物：$built"; exit 1 }
New-Item -ItemType Directory -Force -Path $resources | Out-Null
$target = Join-Path $resources "qio-update-helper.exe"
Copy-Item $built $target -Force
Write-Host "update helper written: $target ($([math]::Round((Get-Item $target).Length / 1MB, 2)) MB)"
