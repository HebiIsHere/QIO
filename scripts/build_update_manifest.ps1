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
  [switch]$SkipSign,
  # 上一版的安装树（可选）：给了就为「两边都有、内容不同」的文件生成增量补丁
  [string]$PreviousTree = "",
  # 兼容旧客户端的基线树（可选，分号分隔多个目录）：只把「相对每一棵旧式基线都真的变了」
  # 的文件写进清单。0.3.6/0.3.7 的 apply 会把清单里的全部文件交给助手替换（它们不写
  # plan.json）；若清单列了它们本地未变的文件，prepare 会跳过该文件、staging 里没有它，
  # 退出应用后助手就会 swap-failed。因此恢复增量清单时必须用 -CompatibilityTrees 指定
  # 仍在支持的「旧式」基线（当前为 0.3.6;0.3.7；0.3.8 已写 plan.json，可按计划安全跳过
  # 未变文件，不要把它列进来）。不传时保持原行为：清单列出完整目标文件树。
  [string]$CompatibilityTrees = ""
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

# ---------------------------------------------------------------- 旧客户端兼容过滤（可选）
# 规则：目标文件必须相对每一棵旧式基线都发生了变化（基线里没有这个文件也算变化）。
# 只要它在某一棵旧式基线里哈希相同，那个版本的客户端就会把该项判为 Skip，而旧版 apply
# 仍会按清单全量构造 job，退出后找不到 staging 文件 —— 这是 0.3.6 → 0.3.8 的事故形态。
$compatDirs = @()
if ($CompatibilityTrees -and $CompatibilityTrees.Trim()) {
  $compatDirs = @($CompatibilityTrees.Split(';') | ForEach-Object { $_.Trim() } | Where-Object { $_ })
  foreach ($dir in $compatDirs) {
    if (-not (Test-Path -LiteralPath $dir -PathType Container)) { throw "兼容基线树目录不存在：$dir" }
  }
}
if ($compatDirs.Count -gt 0) {
  $fullCount = $files.Count
  $compatFiles = New-Object System.Collections.Generic.List[object]
  $dropped = 0
  foreach ($entry in $files) {
    $rel = ([string]$entry.path) -replace '/', '\'
    $baseCount = 0
    $sameCount = 0
    $sameIn = @()
    foreach ($dir in $compatDirs) {
      $basePath = Join-Path $dir $rel
      if (Test-Path -LiteralPath $basePath -PathType Leaf) {
        $baseCount++
        if ((Get-Sha256 $basePath) -eq $entry.sha256) {
          $sameCount++
          $sameIn += (Split-Path $dir -Leaf)
        }
      }
    }
    if ($baseCount -eq $compatDirs.Count -and $sameCount -eq $compatDirs.Count) {
      # 所有旧式基线里都是同一份内容：谁都不用换这个文件。
      $dropped++
      continue
    }
    if ($sameCount -gt 0) {
      # 某棵旧式基线里已经是新内容、另一棵却不是：旧版 apply 会把清单全部交给助手，
      # 这一项在“已一致”的旧版上会被 Skip、staging 里没有它，退出后必定 swap-failed；
      # 不列它又会让另一棵旧基线留下旧文件。没有一条清单能同时安全满足，拒绝生成。
      $labels = $sameIn -join ', '
      throw ("兼容清单冲突：{0} 与旧基线 [{1}] 内容相同，但与其它旧基线不同；" -f $entry.path, $labels +
        "无法让旧式客户端都安全通过（把冲突基线移出 -CompatibilityTrees 或先统一基线内容）")
    }
    # 相对每一棵旧式基线都不同（缺失也算不同）：列入清单，旧版会整文件下载到 staging。
    $compatFiles.Add($entry)
  }
  if ($compatFiles.Count -eq 0) {
    throw "兼容清单没留下任何文件（目标文件相对所有旧基线都未变化）：拒绝生成空清单"
  }
  $files = $compatFiles
  $totalBytes = 0
  foreach ($entry in $files) { $totalBytes += [long]$entry.size }
  Write-Host ("  旧客户端兼容过滤：{0} 棵基线，完整树 {1} 个文件 → 清单 {2} 个文件（剔除各基线一致的 {3} 个）" -f $compatDirs.Count, $fullCount, $files.Count, $dropped)
}

# ---------------------------------------------------------------- 增量补丁（可选）
# 只对「上一版也有、但内容变了」的文件生成补丁。客户端只有本地哈希等于 base_sha256 时才会用，
# 对不上就退回整文件 —— 所以这里宁可少生成，也不要把不同基线的补丁挂上去。
if ($PreviousTree) {
  if (-not (Test-Path $PreviousTree)) { throw "上一版树目录不存在：$PreviousTree" }
  $deltaScript = Join-Path $PSScriptRoot "update_delta.py"
  $patchDir = Join-Path $OutDir "patches\$Version"
  New-Item -ItemType Directory -Force $patchDir | Out-Null
  $made = 0
  $skipped = 0
  foreach ($entry in $files) {
    $prevPath = Join-Path $PreviousTree ($entry.path -replace '/', '\')
    if (-not (Test-Path $prevPath)) { continue }
    $prevSha = Get-Sha256 $prevPath
    if ($prevSha -eq $entry.sha256) { continue }
    $patchName = (($entry.path -replace '[\\/]', '_') + "." + $prevSha.Substring(0, 12) + ".qio-delta")
    $patchPath = Join-Path $patchDir $patchName
    $currentPath = Join-Path $TreeDir ($entry.path -replace '/', '\')
    & python $deltaScript make --base $prevPath --new $currentPath --out $patchPath 2>&1 | Out-Host
    if ($LASTEXITCODE -ne 0) {
      Write-Warning ("补丁生成失败，跳过（客户端会走整文件）：{0}" -f $entry.path)
      $skipped++
      continue
    }
    # 补丁不比整文件小就别挂了：小文件/高熵文件的补丁会更大，白占带宽。
    if ((Get-Item $patchPath).Length -ge ($entry.size * 0.9)) {
      Write-Host ("  补丁不划算，改用整文件：{0}" -f $entry.path)
      Remove-Item $patchPath -Force -ErrorAction SilentlyContinue
      $skipped++
      continue
    }
    $entry.patches = @([ordered]@{
      base_sha256 = $prevSha
      url = ("{0}/patches/{1}/{2}" -f $BaseUrl.TrimEnd('/'), $Version, $patchName)
      size = (Get-Item $patchPath).Length
      sha256 = Get-Sha256 $patchPath
    })
    $made++
  }
  Write-Host ("  增量补丁：{0} 个（跳过 {1}）" -f $made, $skipped)
}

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
