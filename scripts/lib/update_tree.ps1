# 解析「上一版安装树」，供 build_update_manifest.ps1 -PreviousTree 生成增量补丁。
#
# 为什么单独放一个文件：发布脚本一运行就要检查 dist 产物，没法为了验证这段逻辑去
# 造一整套发布资产。把规则抽出来，测试可以只加载这个文件。
#
# 规则：
#   1. 显式给了 -Explicit 就用它；目录不存在**直接报错**（显式指定不该静默降级）。
#   2. 否则读已发布清单（OSS 上的 updates/qio-update.json）拿 version，
#      再看本机 <DistDir>\.update-tree\<该版本> 是否存在。
#   3. 任何一步拿不到都只记日志并返回空字符串：补丁是可选的，
#      绝不能因为探测失败让发布失败（客户端本来就会回退整文件/整包）。

function Resolve-PreviousTree {
  param(
    [string]$Explicit = "",
    [string]$DistDir = "",
    [string]$ManifestUrl = ""
  )

  if ($Explicit) {
    if (-not (Test-Path $Explicit)) { throw "指定的上一版树目录不存在：$Explicit" }
    return (Resolve-Path $Explicit).Path
  }
  if (-not $ManifestUrl -or -not $DistDir) { return "" }

  $publishedVersion = ""
  try {
    $published = Invoke-RestMethod -Uri $ManifestUrl -TimeoutSec 30 -UseBasicParsing
    # Windows PowerShell 5.1 遇到带 BOM 的响应会把它当字符串返回（不解析 JSON）；
    # 生产清单由 Write-Utf8NoBom 写出，这里兜一层，避免探测静默失效。
    if ($published -is [string]) {
      $published = ($published.TrimStart([char]0xFEFF) | ConvertFrom-Json)
    }
    $publishedVersion = ([string]$published.version).Trim()
  } catch {
    Write-Host ("  上一版清单读取失败（{0}）：本次不生成补丁，文件级增量仍然可用。" -f $_.Exception.Message)
    return ""
  }
  if (-not $publishedVersion) {
    Write-Host "  上一版清单里没有 version 字段：本次不生成补丁。"
    return ""
  }

  $candidate = Join-Path $DistDir (".update-tree\" + $publishedVersion)
  if (-not (Test-Path $candidate)) {
    Write-Warning ("已发布版本是 {0}，但本机没有上一版树 {1}：本次不生成补丁（文件级增量仍然可用）。" -f $publishedVersion, $candidate)
    return ""
  }
  Write-Host ("  自动使用上一版安装树（{0}）：{1}" -f $publishedVersion, $candidate)
  return (Resolve-Path $candidate).Path
}
