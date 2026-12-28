# 把一版更新发布到「自有 OSS（国内主源）」+「GitHub Releases（存档与兜底源）」。
#
# 前置：
#   * 已经跑过 scripts/build_installer.ps1（dist/ 里有 exe、exe.sig、latest.json）；
#   * gh 已登录（gh auth status）；
#   * 版本号已经改过（package.json / tauri.conf.json / Cargo.toml / pyproject.toml）；
#   * OSS 写入凭据（RAM 子账号，权限只要 oss:PutObject + oss:GetObject，
#     资源 acs:oss:*:*:<bucket>/*）。
#
# 为什么清单里必须是我们自己的域名（2026-11-26 事故复盘）：
#   v0.3.5 的 latest.json 把安装包地址写成了公共加速节点 gh.llkk.cc。节点返回 HTTP 522 之后，
#   所有 0.3.4 用户「检查更新」都成功、下载却全部失败，客户端毫无办法。
#   公共加速是第三方，随时会没，不能进清单 —— 地址必须由我们自己控制：
#   源出问题就换 CDN / 改 CNAME，不用重新发版。
#
# 上传的三个资产缺一不可：
#   QIO_X.Y.Z_x64-setup.exe      安装包本体
#   QIO_X.Y.Z_x64-setup.exe.sig  更新签名（客户端用它校验，缺了更新会被拒绝）
#   latest.json                  更新清单（endpoints 指向 latest/download/latest.json）
#
# 用法：
#   powershell -File scripts\publish_release.ps1 -Version 0.3.6
#   powershell -File scripts\publish_release.ps1 -Version 0.3.6 -AssetBaseUrl https://dl.hebiishere.online
#   powershell -File scripts\publish_release.ps1 -Version 0.3.6 -SkipOss   # 应急：只发 GitHub
param(
  [Parameter(Mandatory = $true)][string]$Version,
  [string]$DistDir = "",
  [string]$NotesFile = "",
  # 安装包下载地址前缀（不带尾斜杠）。留空 = 用 OSS 公网域名拼；
  # 配好 CDN 之后传 https://dl.<域名>，清单里就会写成 CDN 地址。
  [string]$AssetBaseUrl = "",
  # OSS 配置：参数优先，其次环境变量，最后默认值（bucket 名与 endpoint 是公开信息，不是密钥）
  [string]$OssBucket = "",
  [string]$OssEndpoint = "",
  [string]$OssAccessKeyId = "",
  [string]$OssAccessKeySecret = "",
  # 应急开关：只发 GitHub、不碰 OSS（清单会退回 GitHub 原始地址）
  [switch]$SkipOss,
  # 上一版安装树：给了就为「两边都有、内容不同」的文件生成增量补丁。
  # 留空则自动探测：读已发布清单的 version，找 dist\.update-tree\<该版本>。
  [string]$PreviousTree = "",
  # 本次要发布的应用文件树（可选，通常是刚从安装包解出的真实安装目录）。
  # 留空则由 build_update_manifest.ps1 从构建输出组装 .update-tree\<版本>。
  [string]$TreeDir = "",
  # 兼容旧客户端的基线树（可选，分号分隔）：清单只保留相对这些基线都变化了的文件，
  # 避免 0.3.6/0.3.7（不写 plan.json、但 apply 按清单全量构造 job）在退出后失败。
  # 目前应传 "<0.3.6树>;<0.3.7树>"（0.3.8 已写 plan.json，可安全跳过未变文件）。
  [string]$CompatibilityTrees = "",
  # 显式「无 Authenticode 发布」：与 0.3.5/0.3.6 一致。闸门把两项签名检查记 WARN，
  # 台账里写 authenticode=unsigned；不传这个开关时，缺证书仍然阻断发布。
  [switch]$UnsignedRelease,
  # 本次不发布增量清单（客户端走整包）。用于「旧客户端的增量链路有缺陷、先让大家整包升上来」
  # 这种窗口：闸门把缺清单记 WARN，应用文件树与补丁也不上传。
  [switch]$NoIncremental,
  # 演练：只跑到发布闸门为止，不上传、不发 Release（用来确认清单会写成什么地址）
  [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$repo = "HebiIsHere/QIO"

# 上一版树解析（单独文件，便于不起整套发布资产就能验证）。
. (Join-Path $PSScriptRoot "lib\update_tree.ps1")

# latest.json 会被 Rust 侧 serde_json 直接解析：必须无 BOM
# （PowerShell 5.1 的 Set-Content -Encoding UTF8 会写 BOM）。
function Write-Utf8NoBom {
  param([string]$Path, [string]$Text)
  [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

if (-not $DistDir) { $DistDir = Join-Path (Split-Path $root -Parent) "dist" }
if (-not $NotesFile) { $NotesFile = Join-Path $root "docs\releases\v$Version.md" }

$tag = "v$Version"
$exeName = "QIO_" + $Version + "_x64-setup.exe"
$exe = Join-Path $DistDir $exeName
$sig = Join-Path $DistDir ($exeName + ".sig")
$manifest = Join-Path $DistDir "latest.json"

foreach ($file in @($exe, $sig, $manifest)) {
  if (-not (Test-Path $file)) { throw "缺少发布资产：$file（先跑 scripts/build_installer.ps1）" }
}
if (-not (Test-Path $NotesFile)) { throw "缺少发布说明：$NotesFile" }

function Resolve-Setting {
  param([string]$FromParam, [string]$FromEnv, [string]$Default)
  if ($FromParam) { return $FromParam }
  $value = [Environment]::GetEnvironmentVariable($FromEnv)
  if ($value) { return $value }
  return $Default
}

$bucket = Resolve-Setting $OssBucket "QIO_OSS_BUCKET" "qio-dl"
$endpoint = Resolve-Setting $OssEndpoint "QIO_OSS_ENDPOINT" "oss-cn-beijing.aliyuncs.com"
$ossKeyId = Resolve-Setting $OssAccessKeyId "QIO_OSS_ACCESS_KEY_ID" ""
$ossKeySecret = Resolve-Setting $OssAccessKeySecret "QIO_OSS_ACCESS_KEY_SECRET" ""
$publicBase = (Resolve-Setting "" "QIO_OSS_PUBLIC_BASE" ("https://" + $bucket + "." + $endpoint)).TrimEnd("/")

if (-not $SkipOss) {
  if (-not $ossKeyId -or -not $ossKeySecret) {
    throw "缺少 OSS 凭据：设置 QIO_OSS_ACCESS_KEY_ID / QIO_OSS_ACCESS_KEY_SECRET，或用 -SkipOss 只发 GitHub。"
  }
}

# ---------------------------------------------------------------- 更新清单
# 清单里的下载地址由**我们自己**决定：默认 OSS，配了 CDN 就传 -AssetBaseUrl。
$json = Get-Content -Raw $manifest | ConvertFrom-Json
$assetBase = if ($SkipOss) { "" } elseif ($AssetBaseUrl) { $AssetBaseUrl.TrimEnd("/") } else { $publicBase }
$assetDir = if ($assetBase) {
  $assetBase + "/qio/" + $Version
} else {
  "https://github.com/" + $repo + "/releases/download/" + $tag
}
$json.platforms.'windows-x86_64'.url = $assetDir + "/" + $exeName
Write-Utf8NoBom -Path $manifest -Text ($json | ConvertTo-Json -Depth 4)
Write-Host ("清单里的下载地址：" + $json.platforms.'windows-x86_64'.url)

# ---------------------------------------------------------------- 增量更新清单（v2）
# 先生成、再进闸门：闸门要能证明「这份清单就是客户端会拿到的清单」。
# 0.3.6 时它是闸门之后才生成、直接上传的 —— 产物不一致只能发布完才发现。
Write-Host "== 生成增量更新清单（v2） =="
if ($NoIncremental) {
  Write-Warning "本次不发布增量清单（-NoIncremental）：客户端走整包；应用文件树与补丁也不上传"
  # 清掉上一次留在 dist 里的清单，否则闸门会拿旧版本去比对本次发布。
  Remove-Item (Join-Path $DistDir "updates\qio-update.json") -Force -ErrorAction SilentlyContinue
  Remove-Item (Join-Path $DistDir "updates\qio-update.json.sig") -Force -ErrorAction SilentlyContinue
} elseif ($SkipOss) {
  Write-Warning "跳过 OSS：本次不生成/发布增量清单（客户端走整包）"
} else {
  # 增量补丁是可选项：显式 -PreviousTree，或自动用「已发布版本」的安装树。
  # 探测不到就只发文件级增量（客户端仍会跳过未变文件），绝不让发布失败。
  $prevTree = Resolve-PreviousTree -Explicit $PreviousTree -DistDir $DistDir -ManifestUrl ($publicBase + "/updates/qio-update.json")
  $manifestArgs = @{ Version = $Version; OutDir = $DistDir }
  if ($prevTree) { $manifestArgs["PreviousTree"] = $prevTree }
  if ($TreeDir) { $manifestArgs["TreeDir"] = $TreeDir }
  if ($CompatibilityTrees) { $manifestArgs["CompatibilityTrees"] = $CompatibilityTrees }
  & (Join-Path $PSScriptRoot "build_update_manifest.ps1") @manifestArgs
  if ($LASTEXITCODE -ne 0) { throw "增量更新清单生成失败" }
  $treeForThisVersion = Join-Path $DistDir (".update-tree\" + $Version)
  if ($TreeDir) {
    # 发布使用的是外部解出的真实安装树：保留到 dist\.update-tree\<版本>，
    # 让上传与校验读取同一棵树，也给下一版生成补丁留下基线。
    $resolvedTree = (Resolve-Path -LiteralPath $TreeDir).Path
    if ((Test-Path -LiteralPath $treeForThisVersion) -and ((Resolve-Path -LiteralPath $treeForThisVersion).Path -ne $resolvedTree)) {
      Remove-Item -LiteralPath $treeForThisVersion -Recurse -Force
    }
    if (-not (Test-Path -LiteralPath $treeForThisVersion)) {
      Copy-Item -LiteralPath $resolvedTree -Destination $treeForThisVersion -Recurse -Force
    }
  }
  if (Test-Path $treeForThisVersion) {
    Write-Host ("  保留这次的应用树：{0}（下一版生成补丁要用，别清理）" -f $treeForThisVersion)
  }
}

# ---------------------------------------------------------------- 发布闸门
# 先判、再发。闸门查的是「这份 dist 到底能不能被客户端信任」
# （安装包里的后端是不是这次构建的、清单版本/哈希/签名对不对得上、模型包是否自洽、
#  安装器与**包内三个随包程序**是否带可信 Authenticode、updater 签名是否真的覆盖最终字节）。
# 历史教训：包里带的是早一个多月的后端，装上去模型加载失败、静默退回 BM25，而包看起来是好的；
# #11 的顺序事故则是「.sig 结构合法、key id 也对，但签的是 Authenticode 之前的字节」。
#
# **必须用 --formal**：正式发布不允许"本机没 signtool / 没 7-Zip 所以没查"的 SKIP，
# 那种情况在 --formal 下是 FAIL。--installer 显式绑定本次要上传的那个安装包，
# 不让 dist 里其它产物（旧版本、未签名测试包）被检查或被放行。
# 不过闸门就绝不发 —— 这一条是有意做成硬阻断的，不要改成 continue-on-error：
# throw 发生在任何 OSS 上传与 gh 调用**之前**。
# 非演练运行还会往 docs/releases/release-history.jsonl 追加一条记录（--no-history 可关）。
Write-Host "== 发布闸门（--formal） =="
# 演练（-DryRun）不写台账：台账是「真的发过一版」的记录，演练不该往里塞重复条目。
$historyArgs = @()
if ($DryRun) { $historyArgs = @("--no-history") }
# 应急只发整包（-SkipOss）时本来就没有 v2 清单：让闸门把「缺清单」记为有意的 WARN，
# 而不是拿正式发布的标准把应急路径判红。
$gateArgs = @()
if ($SkipOss -or $NoIncremental) { $gateArgs += "--skip-incremental" }
if ($UnsignedRelease) {
  Write-Warning "无 Authenticode 发布：安装包会显示「未知发布者」（与 0.3.5/0.3.6 一致）；应用内更新签名不受影响。"
  $gateArgs += "--allow-unsigned-authenticode"
}
python (Join-Path $PSScriptRoot "release_gate.py") --repo $root --dist $DistDir --installer $exe --formal @gateArgs @historyArgs
if ($LASTEXITCODE -ne 0) {
  throw "发布闸门未通过（见上面逐项结果）：不要发布。修好产物后重跑 scripts\build_installer.ps1。"
}

if ($DryRun) {
  Write-Host "== DryRun：到发布闸门为止，不上传、不发 Release =="
  Write-Host ("  安装包  " + $exe)
  Write-Host ("  签名    " + $sig)
  Write-Host ("  清单    " + $manifest)
  Write-Host ("  目标    " + $json.platforms.'windows-x86_64'.url)
  $dryModel = Join-Path $DistDir "models\models.json"
  if (Test-Path $dryModel) {
    $dry = Get-Content -Raw $dryModel | ConvertFrom-Json
    Write-Host ("  模型    " + $dry.name + " " + $dry.sha256 + "（" + $dry.size + " 字节）")
    foreach ($u in @($dry.urls)) { Write-Host ("    地址  " + $u) }
  } else {
    Write-Warning ("DryRun：没有模型包清单 " + $dryModel)
  }
  return
}

# ---------------------------------------------------------------- OSS 上传
# OSS V1 签名：VERB LF 空 Content-MD5 LF Content-Type LF Date LF /bucket/key
# 不额外传 Content-MD5（校验用上传后的 ETag + 匿名 HEAD 的长度比对，少读一遍 129MB 文件）。
function Get-OssAuthorization {
  param([string]$Method, [string]$Key, [string]$ContentType, [string]$Date, [string]$BucketName, [string]$Secret)
  $nl = [string][char]10
  $stringToSign = $Method + $nl + "" + $nl + $ContentType + $nl + $Date + $nl + "/" + $BucketName + "/" + $Key
  $hmac = New-Object System.Security.Cryptography.HMACSHA1
  $hmac.Key = [System.Text.Encoding]::UTF8.GetBytes($Secret)
  return [Convert]::ToBase64String($hmac.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($stringToSign)))
}

Add-Type -AssemblyName System.Net.Http

function Send-OssPut {
  param([string]$Key, [string]$Path, [string]$ContentType)
  $date = (Get-Date).ToUniversalTime().ToString("r")
  $signature = Get-OssAuthorization -Method "PUT" -Key $Key -ContentType $ContentType -Date $date -BucketName $bucket -Secret $ossKeySecret
  $uri = "https://" + $bucket + "." + $endpoint + "/" + $Key
  $stream = [System.IO.File]::OpenRead($Path)
  try {
    $client = New-Object System.Net.Http.HttpClient
    $client.Timeout = [TimeSpan]::FromMinutes(30)
    $request = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Put, $uri)
    $request.Headers.TryAddWithoutValidation("Date", $date) | Out-Null
    $request.Headers.TryAddWithoutValidation("Authorization", ("OSS " + $ossKeyId + ":" + $signature)) | Out-Null
    $content = New-Object System.Net.Http.StreamContent($stream)
    $content.Headers.ContentType = [System.Net.Http.Headers.MediaTypeHeaderValue]::Parse($ContentType)
    $request.Content = $content
    $response = $client.SendAsync($request).Result
    $code = [int]$response.StatusCode
    if ($code -ne 200) {
      $detail = $response.Content.ReadAsStringAsync().Result
      throw ("OSS 上传失败：" + $Key + "（HTTP " + $code + "）" + $detail)
    }
  } finally {
    $stream.Dispose()
  }
  Write-Host ("  上传 OK：" + $Key)
}

function Assert-PublicObject {
  param([string]$Url, [long]$ExpectedBytes)
  $response = Invoke-WebRequest -Uri $Url -Method Head -UseBasicParsing -TimeoutSec 60
  if ([int]$response.StatusCode -ne 200) {
    throw ("下载不可用（HTTP " + [int]$response.StatusCode + "）：" + $Url)
  }
  $length = [long]($response.Headers["Content-Length"] | Select-Object -First 1)
  if ($ExpectedBytes -ge 0 -and $length -ne $ExpectedBytes) {
    throw ("文件大小不符（期望 " + $ExpectedBytes + "，实际 " + $length + "）：" + $Url)
  }
  Write-Host ("  可下载：" + $Url + "（" + $length + " 字节）")
}

function Assert-PublicJsonVersion {
  param([string]$Url, [string]$Version)
  $remote = Invoke-RestMethod -Uri $Url -TimeoutSec 60 -UseBasicParsing
  if ([string]$remote.version -ne $Version) {
    throw ("公开清单版本不符（期望 " + $Version + "，实际 " + $remote.version + "）：" + $Url)
  }
  Write-Host ("  版本正确：" + $Url + " → " + $remote.version)
  return $remote
}

# 公开的那份必须与本地过闸门的那份**逐字节一致**：只比长度挡不住被替换的内容。
function Assert-PublicFileMatches {
  param([string]$Url, [string]$Path)
  $temp = Join-Path $env:TEMP ("qio-publish-compare-" + $PID + "-" + [guid]::NewGuid().ToString("N") + ".bin")
  try {
    Invoke-WebRequest -Uri $Url -OutFile $temp -UseBasicParsing -TimeoutSec 300
    $localHash = (Get-FileHash $Path -Algorithm SHA256).Hash
    $remoteHash = (Get-FileHash $temp -Algorithm SHA256).Hash
    if ($localHash -ne $remoteHash) { throw ("公开文件与本地不一致（可能被替换）：" + $Url) }
    Write-Host ("  内容一致：" + $Url)
  } finally {
    Remove-Item $temp -Force -ErrorAction SilentlyContinue
  }
}

# 模型包：内容寻址。地址上已有同内容对象就跳过上传，但仍然要验证可下载；
# 清单里声明的备用地址如果指向 GitHub Release，缺资产就在这里补建。
function Sync-ModelPack {
  $modelsDir = Join-Path $DistDir "models"
  $manifestPath = Join-Path $modelsDir "models.json"
  if (-not (Test-Path $manifestPath)) { throw "缺模型包清单：$manifestPath" }
  $model = Get-Content -Raw $manifestPath | ConvertFrom-Json
  $zip = Join-Path (Join-Path $modelsDir $model.name) ($model.sha256 + ".zip")
  if (-not (Test-Path $zip)) { throw "缺模型包文件：$zip" }
  if ((Get-Item $zip).Length -ne [long]$model.size) { throw ("模型包体积与清单不符：" + $zip) }

  $key = "models/" + $model.name + "/" + $model.sha256 + ".zip"
  $url = $publicBase + "/" + $key
  $exists = $false
  try {
    $head = Invoke-WebRequest -Uri $url -Method Head -UseBasicParsing -TimeoutSec 30 -ErrorAction Stop
    $exists = ([int]$head.StatusCode -eq 200)
  } catch {
    $exists = $false
  }
  if ($exists) {
    Write-Host ("  模型包已在主源（内容未变），跳过上传：" + $url)
  } else {
    Send-OssPut -Key $key -Path $zip -ContentType "application/octet-stream"
  }
  Assert-PublicObject -Url $url -ExpectedBytes ([long]$model.size)

  foreach ($fallback in @($model.urls)) {
    if ([string]$fallback -eq $url) { continue }
    if ([string]$fallback -match '^https://github\.com/(?<repo>[^/]+/[^/]+)/releases/download/(?<tag>[^/]+)/(?<asset>[^/]+)$') {
      $modelTag = $Matches['tag']
      # 资产名必须是清单里写的那个（<模型名>.zip），不是内容哈希文件名 —— 否则
      # 下载地址 404（0.3.7 首次发布实测：gh 用本地文件名当资产名）。
      $uploadDir = Join-Path $env:TEMP ("qio-model-upload-" + $PID + "-" + [guid]::NewGuid().ToString("N"))
      New-Item -ItemType Directory -Force $uploadDir | Out-Null
      $assetPath = Join-Path $uploadDir ($model.name + ".zip")
      try {
        Copy-Item $zip $assetPath -Force
        $have = $false
        try { gh release view $modelTag --repo $repo --json tagName 2>$null | Out-Null; $have = ($LASTEXITCODE -eq 0) } catch { $have = $false }
        if ($have) {
          gh release upload $modelTag $assetPath --repo $repo --clobber
          if ($LASTEXITCODE -ne 0) { throw ("模型备用资产上传失败：" + $modelTag) }
        } else {
          gh release create $modelTag --title ("QIO 模型包 " + $modelTag) --notes "内容寻址的模型包（与 models.json 指向的字节一致）。" $assetPath --repo $repo
          if ($LASTEXITCODE -ne 0) { throw ("模型备用资产创建失败：" + $modelTag) }
        }
      } finally {
        Remove-Item $uploadDir -Recurse -Force -ErrorAction SilentlyContinue
      }
      # GitHub 上传完成后 CDN 需要一点时间：给它最多 30 秒，仍不行就判失败。
      $ready = $false
      for ($i = 0; $i -lt 6 -and -not $ready; $i++) {
        try {
          Assert-PublicObject -Url ([string]$fallback) -ExpectedBytes ([long]$model.size)
          $ready = $true
        } catch {
          Start-Sleep -Seconds 5
        }
      }
      if (-not $ready) { throw ("模型备用地址仍然不可下载：" + $fallback) }
    } else {
      Write-Warning ("模型清单里有一条既不是主源也不是 GitHub 的地址，未校验：" + $fallback)
    }
  }
  return $model
}

# ---------------------------------------------------------------- OSS 上传
# 顺序是契约：先让「升级要用的一切」可下载，最后才换整包入口 latest.json。
# 反过来时，入口已经是 0.3.7、升级清单还是 0.3.6 的那段时间里，老客户端会拿旧清单装。
if (-not $SkipOss) {
  Write-Host "== 上传到 OSS =="

  # 1) 模型包：地址由内容哈希决定；已有同内容对象就跳过上传，但仍然要验证可下载。
  $modelInfo = Sync-ModelPack

  # 2) 安装包与签名
  Send-OssPut -Key ("qio/" + $Version + "/" + $exeName) -Path $exe -ContentType "application/octet-stream"
  Send-OssPut -Key ("qio/" + $Version + "/" + $exeName + ".sig") -Path $sig -ContentType "application/octet-stream"

  if (-not $NoIncremental) {
    # 3) 应用文件树与增量补丁
    Write-Host "== 上传应用文件 =="
    $treeRoot = Join-Path $DistDir (".update-tree\" + $Version)
    if (-not (Test-Path $treeRoot)) { throw "缺增量更新树目录：$treeRoot" }
    $v2 = Join-Path $DistDir "updates\qio-update.json"
    if (-not (Test-Path $v2)) { throw "缺增量清单：$v2" }
    $v2Manifest = Get-Content -Raw $v2 | ConvertFrom-Json
    $manifestPaths = @($v2Manifest.files | ForEach-Object { [string]$_.path })
    if ($manifestPaths.Count -eq 0) { throw "增量清单 files 为空：$v2" }
    # 只上传清单实际引用的应用文件：兼容过滤时清单可能只含变化文件，其余未变化文件
    # 不需要重复上传，否则匿名校验的「文件数 = 已上传文件数」会失真。
    $count = 0
    foreach ($rel in $manifestPaths) {
      $src = Join-Path $treeRoot ($rel -replace '/', '\')
      if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { throw "清单引用的文件不在应用树里：$rel" }
      Send-OssPut -Key ("app/" + $Version + "/" + $rel) -Path $src -ContentType "application/octet-stream"
      $count++
    }
    Write-Host ("  应用文件：" + $count + " 个")

    $patchDir = Join-Path $DistDir ("patches\" + $Version)
    if (Test-Path $patchDir) {
      $patchCount = 0
      Get-ChildItem -Path $patchDir -File | ForEach-Object {
        Send-OssPut -Key ("patches/" + $Version + "/" + $_.Name) -Path $_.FullName -ContentType "application/octet-stream"
        $patchCount++
      }
      Write-Host ("  增量补丁：" + $patchCount + " 个")
    }

    # 4) 升级清单与签名：必须在整包入口之前
    $v2sig = Join-Path $DistDir "updates\qio-update.json.sig"
    if (-not (Test-Path $v2) -or -not (Test-Path $v2sig)) { throw "缺增量清单或签名：$v2 / $v2sig" }
    Send-OssPut -Key "updates/qio-update.json" -Path $v2 -ContentType "application/json"
    Send-OssPut -Key "updates/qio-update.json.sig" -Path $v2sig -ContentType "application/octet-stream"

    # 5) 匿名校验升级通道：版本对、字节与过闸门的那份一致、清单里的文件能下。
    Write-Host "== 校验公开升级通道（匿名） =="
    $remoteV2 = Assert-PublicJsonVersion -Url ($publicBase + "/updates/qio-update.json") -Version $Version
    Assert-PublicFileMatches -Url ($publicBase + "/updates/qio-update.json") -Path $v2
    # 清单里的每个文件都必须来自刚才那次成功上传：文件数对不上说明树与清单脱节。
    $manifestFiles = @($remoteV2.files).Count
    if ($manifestFiles -ne $count) {
      throw ("增量清单文件数（" + $manifestFiles + "）与本次上传的应用文件数（" + $count + "）不一致")
    }
    Assert-PublicObject -Url ($publicBase + "/updates/qio-update.json.sig") -ExpectedBytes (Get-Item $v2sig).Length
    $sample = @($remoteV2.files)[0]
    if ($null -eq $sample) { throw "公开增量清单里没有文件条目" }
    Assert-PublicObject -Url ([string]$sample.urls[0]) -ExpectedBytes ([long]$sample.size)
  } else {
    Write-Host "== 跳过应用文件树与增量清单（-NoIncremental） =="
  }

  # 6) 最后才换整包入口
  Write-Host "== 更新并校验整包入口（匿名） =="
  Send-OssPut -Key "updates/latest.json" -Path $manifest -ContentType "application/json"
  Assert-PublicObject -Url ($publicBase + "/qio/" + $Version + "/" + $exeName) -ExpectedBytes (Get-Item $exe).Length
  Assert-PublicObject -Url ($publicBase + "/qio/" + $Version + "/" + $exeName + ".sig") -ExpectedBytes (Get-Item $sig).Length
  Assert-PublicObject -Url ($publicBase + "/updates/latest.json") -ExpectedBytes (Get-Item $manifest).Length
}

# ---------------------------------------------------------------- GitHub Release
# GitHub 是存档与兜底源：OSS/CDN 出事时客户端还能从这儿拿。
Write-Host "== 创建或更新 release $tag =="
# gh 在「release 不存在」时把 "release not found" 写到 stderr；脚本的
# ErrorActionPreference=Stop 会把它当成终止错误（2026-12-03 发布 0.3.6 就卡在这一行，
# OSS 已传完却没建 Release）。这里吞掉 stderr，只看退出码。
$releaseExists = $false
try {
  gh release view $tag --repo $repo --json tagName 2>$null | Out-Null
  $releaseExists = ($LASTEXITCODE -eq 0)
} catch {
  $releaseExists = $false
}
if ($releaseExists) {
  Write-Host "  release $tag 已存在：覆盖上传资产"
  gh release upload $tag $exe $sig $manifest --repo $repo --clobber
  if ($LASTEXITCODE -ne 0) { throw "gh release upload 失败" }
} else {
  gh release create $tag --title ("QIO " + $tag) --notes-file $NotesFile $exe $sig $manifest --repo $repo
  if ($LASTEXITCODE -ne 0) { throw "gh release create 失败" }
}

# ---------------------------------------------------------------- 发布后探活
# 只看一件事：客户端从公开入口拿到的清单，指向的安装包**真的能下**且大小对。
# 2026-11-26 那次事故就是「发布时 HEAD 200、几小时后节点挂掉、没人发现」。
Write-Host "== 发布后探活（最多等 3 分钟，等 GitHub latest 生效） =="
$publicManifest = "https://github.com/" + $repo + "/releases/latest/download/latest.json"
$temp = Join-Path $env:TEMP ("qio-publish-check-" + $PID + ".json")
$deadline = (Get-Date).AddMinutes(3)
$lastProblem = "公开清单还没更新"
while ((Get-Date) -lt $deadline) {
  try {
    Invoke-WebRequest -Uri $publicManifest -OutFile $temp -UseBasicParsing -TimeoutSec 60
    $remote = Get-Content -Raw $temp | ConvertFrom-Json
    if ($remote.version -eq $Version) {
      Write-Host ("  公开清单 version=" + $remote.version + "，检查它指向的安装包……")
      Assert-PublicObject -Url $remote.platforms.'windows-x86_64'.url -ExpectedBytes (Get-Item $exe).Length
      $lastProblem = ""
      break
    }
    $lastProblem = "公开清单 version=" + $remote.version + "（还没变成 " + $Version + "）"
  } catch {
    $lastProblem = $_.Exception.Message
  } finally {
    Remove-Item $temp -ErrorAction SilentlyContinue
  }
  Start-Sleep -Seconds 15
}
if ($lastProblem) {
  throw ("发布后探活失败：" + $lastProblem + "。如果是草稿/预览版，公开 latest 不会指向它，可人工确认后忽略。")
}

Write-Host "完成。应用内更新源："
Write-Host ("  " + $publicManifest)
Write-Host "latest.json："
Get-Content -Raw $manifest | Write-Host
