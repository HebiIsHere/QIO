# 生成增量更新清单 qio-update.json 并签名（M3b 发布侧）。
#
# 清单里每个文件带 size + sha256 + 多源下载地址；客户端按本地 sha256 决定
# 「跳过 / 走补丁 / 整文件」。签名是**独立文件** qio-update.json.sig
# （与安装包 .sig 同一形式：minisign 文本的 base64），不写进清单本身 ——
# 否则就是"签名覆盖包含签名自己的文件"的鸡生蛋。
#
# 用法：
#   powershell -File scripts\build_update_manifest.ps1 -Version 0.3.7
#   powershell -File scripts\build_update_manifest.ps1 -Version 0.3.7 -SkipSign      # 只生成，不签名（本地验证）
#   powershell -File scripts\build_update_manifest.ps1 -Version 0.3.7 -TreeDir D:\tmp\tree
#
# 产物：
#   <OutDir>\updates\qio-update.json
#   <OutDir>\updates\qio-update.json.sig
#   <OutDir>\.update-tree\<版本>\…          发布时按这个目录结构上传到 OSS
param(
  [Parameter(Mandatory = $true)][string]$Version,
  [string]$OutDir = "",
  [string]$TreeDir = "",
  [string]$BaseUrl = "https://qio-dl.oss-cn-beijing.aliyuncs.com",
  [switch]$SkipSign
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$srcTauri = Join-Path $root "frontend\src-tauri"

if (-not $OutDir) { $OutDir = Join-Path (Split-Path $root -Parent) "dist" }
New-Item -ItemType Directory -Force $OutDir | Out-Null

# ---------------------------------------------------------------- 组装"安装目录形态"的树
$treeProvided = [bool]$TreeDir
if (-not $TreeDir) {
  $TreeDir = Join-Path $OutDir ".update-tree\$Version"
}
if (-not (Test-Path $TreeDir)) { New-Item -ItemType Directory -Force $TreeDir | Out-Null }

if ($treeProvided) {
  Write-Host ("使用外部树目录：{0}" -f $TreeDir)
} else {
  $map = @(
    @{ from = (Join-Path $srcTauri "target\release\qio.exe"); to = "qio.exe" },
    @{ from = (Join-Path $srcTauri "binaries\qio-backend-x86_64-pc-windows-msvc.exe"); to = "qio-backend.exe" },
    @{ from = (Join-Path $srcTauri "resources\qio-uninstall-helper.exe"); to = "qio-uninstall-helper.exe" },
    @{ from = (Join-Path $srcTauri "resources\qio-update-helper.exe"); to = "qio-update-helper.exe" }
  )
  foreach ($item in $map) {
    if (-not (Test-Path $item.from)) { throw "缺构建产物：$($item.from)（先跑 scripts\build_installer.ps1）" }
    Copy-Item $item.from (Join-Path $TreeDir $item.to) -Force
  }
  $runtimeSrc = Join-Path $srcTauri "resources\python-runtime"
  $runtimeDst = Join-Path $TreeDir "python-runtime"
  if (Test-Path $runtimeSrc) {
    if (Test-Path $runtimeDst) { Remove-Item $runtimeDst -Recurse -Force }
    Copy-Item $runtimeSrc $runtimeDst -Recurse -Force
  } else {
    Write-Warning "没有 python-runtime（$runtimeSrc）：本次清单不包含自带运行时"
  }
}

# ---------------------------------------------------------------- 逐文件哈希
function Get-Sha256([string]$Path) { (Get-FileHash $Path -Algorithm SHA256).Hash.ToLower() }

$files = New-Object System.Collections.Generic.List[object]
$totalBytes = 0
Get-ChildItem -Path $TreeDir -Recurse -File | Sort-Object FullName | ForEach-Object {
  $relative = $_.FullName.Substring($TreeDir.Length).TrimStart('\', '/') -replace '\\', '/'
  $sha = Get-Sha256 $_.FullName
  $totalBytes += $_.Length
  $files.Add([ordered]@{
    path = $relative
    size = $_.Length
    sha256 = $sha
    urls = @(("{0}/app/{1}/{2}" -f $BaseUrl.TrimEnd('/'), $Version, $relative))
  })
}
if ($files.Count -eq 0) { throw "树目录里没有文件：$TreeDir" }

$manifest = [ordered]@{
  schema = 2
  version = $Version
  min_from = ""
  notes_url = ("https://github.com/HebiIsHere/QIO/releases/tag/v" + $Version)
  files = $files
}

$updatesDir = Join-Path $OutDir "updates"
New-Item -ItemType Directory -Force $updatesDir | Out-Null
$manifestPath = Join-Path $updatesDir "qio-update.json"
$json = $manifest | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($manifestPath, $json, (New-Object System.Text.UTF8Encoding($false)))

Write-Host ("清单：{0}" -f $manifestPath)
Write-Host ("  版本 {0}：{1} 个文件，合计 {2:N1} MB" -f $Version, $files.Count, ($totalBytes / 1MB))

if ($SkipSign) {
  Write-Warning "已跳过签名（-SkipSign）：这份清单**不能**发布，客户端会验签失败"
  exit 0
}

# ---------------------------------------------------------------- 签名（与安装包同一把私钥）
$keyPath = $env:TAURI_SIGNING_PRIVATE_KEY_PATH
$password = $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD
if (-not $keyPath) { throw "缺少 TAURI_SIGNING_PRIVATE_KEY_PATH（更新签名私钥路径）" }
if (-not (Test-Path $keyPath)) { throw "找不到私钥：$keyPath" }
if ($null -eq $password) { throw "缺少 TAURI_SIGNING_PRIVATE_KEY_PASSWORD（私钥口令）" }

Push-Location (Join-Path $root "frontend")
try {
  & npx tauri signer sign -f $keyPath -p $password $manifestPath 2>&1 | Out-Host
  if ($LASTEXITCODE -ne 0) { throw "签名失败（exit $LASTEXITCODE）" }
} finally {
  Pop-Location
}

$sigSource = "$manifestPath.sig"
if (-not (Test-Path $sigSource)) { throw "签名器没有产出 $sigSource" }
Move-Item -Force $sigSource (Join-Path $updatesDir "qio-update.json.sig")

Write-Host ("签名：{0}" -f (Join-Path $updatesDir "qio-update.json.sig"))
Write-Host "下一步：publish_release.ps1 会把 .update-tree\ 与 updates\ 一起传到 OSS"
