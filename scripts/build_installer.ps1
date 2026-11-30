# 一条命令产出「内置 fp32 模型」的 Windows 安装包（含 Authenticode 与应用内更新签名）。
#
# 顺序是有意的，每一步失败就停：
#   1) fetch_model.py        —— 取模型（校验 sha256）放进 Tauri 资源目录；
#                               没有它 'tauri build' 会直接失败（这是想要的行为：宁可构建失败，
#                               也不要静默出一个没有模型的安装包）
#   2) build_runtime         —— 生成安装包自带的 Python 运行时（resources/python-runtime）；
#                               冻结后端不能拿 sys.executable 当解释器，依赖型工具靠它建环境。
#                               缺失即构建失败：否则会出一个「依赖工具用不了」的包
#   3) build_sidecar         —— 重建后端 sidecar；**必须**在打包前跑，否则打进包的是旧后端；
#                               也必须排在卸载助手之前：助手的 cargo 构建会在同一个 Tauri
#                               工作区里解析 bundle.resources，里面列了 sidecar 这个文件，
#                               干净检出上不存在就会 'resource path ... doesn't exist'（CI 靠
#                               「Provide sidecar placeholder」绕过，本机没有那一步）
#                               -> 构建完成后立刻做 Authenticode 签名（签后字节才进安装包）
#   4) build_uninstall_helper —— 编译卸载帮助程序（所有权判定，只按 pid 收 sidecar）放进资源目录
#                               -> 同样在入包前做 Authenticode 签名
#   5) 打包前校验            —— 运行时与帮助程序必须是**真产物**（build.rs 会在干净检出上补占位，
#                               占位绝不能被打进安装包）
#   6) tauri build           —— 编译壳并产出安装包。主程序 qio.exe 通过 Tauri
#                               bundle.windows.signCommand（临时 --config override）在 NSIS 打包前签名；
#                               NSIS 模板所有权补丁仍由 build_nsis_with_patch.py 夹在
#                               「生成 installer.nsi」与「makensis 编译」之间。
#   7) 签名安装器 + 重建更新签名 —— **等所有安装器修改（NSIS 补丁、Authenticode）完成后**，
#                               才对最终安装器做 Authenticode，然后重新生成 updater .sig，
#                               再写 latest.json / SHA256SUMS.txt / 构建 manifest。
#                               绝不能复用 tauri build 时生成的 .sig：那个签名早于 Authenticode，
#                               签名后 exe 字节已变，客户端会拒绝更新（#11）。
#
# 代码签名材料（正式模式必须齐全，缺任何一项都**构建失败**，绝不静默出未签名包）：
#   Authenticode（二选一）：
#     $env:QIO_SIGN_CERT_THUMBPRINT = "<证书存储里的 SHA-1 指纹>"
#     或 $env:QIO_SIGN_PFX_PATH = "…\publisher.pfx"; $env:QIO_SIGN_PFX_PASSWORD = "<口令>"
#   可选：QIO_SIGN_TIMESTAMP_URL（默认 http://timestamp.digicert.com）、
#         QIO_SIGN_TIMESTAMP_MODE=rfc3161|legacy、QIO_SIGN_DIGEST=sha256、QIO_SIGNTOOL=<path>
#   应用内更新签名（与 Authenticode 是两套东西）：
#     $env:TAURI_SIGNING_PRIVATE_KEY_PATH   = "…\qio-updater.key"
#     $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = "<你的口令>"
#   证书/私钥/口令只从环境读取，不写进仓库、不写进日志。
#
# 用法：
#   powershell -File scripts\build_installer.ps1                  # 默认从本机模型目录复制
#   powershell -File scripts\build_installer.ps1 -FromModelScope   # 改为从 ModelScope 下载
#   powershell -File scripts\build_installer.ps1 -ModelSource "D:\models\bge-small-zh-v1.5"
#   powershell -File scripts\build_installer.ps1 -DryRun           # 只输出签名顺序计划（不构建、不改产物）
#   powershell -File scripts\build_installer.ps1 -Plan             # 同 -DryRun
#   powershell -File scripts\build_installer.ps1 -UnsignedTestArtifact   # 显式产出未签名测试产物
# （装了 PowerShell 7 的话 pwsh 也行；脚本对 Windows PowerShell 5.1 同样兼容。）
#
# 关于 -UnsignedTestArtifact（**只在明确拿不到签名口令/证书时用**）：
#   它把 createUpdaterArtifacts 关掉（用 --config 覆盖，**不改**仓库里的 tauri.conf.json），
#   同时显式关闭 Tauri signCommand；产物名字强制带 -UNSIGNED-TEST 标记，并且**不会**写
#   latest.json、不会补签 .sig、不会做 Authenticode —— 目的是让「未签名测试包」在发布目录里
#   一眼可辨，绝不冒充可发布的更新产物。
#   真发布必须回到带签名的路径（Authenticode 材料 + updater 私钥/口令，且私钥必须与
#   tauri.conf.json 内嵌公钥成对）。
param(
  [string]$ModelSource = "C:\Tools\models\bge-small-zh-v1.5",
  [switch]$FromModelScope,
  [string]$Bundles = "nsis",
  # 发布产物目录（安装包与更新清单都放这里）
  [string]$DistDir = "",
  # 显式产出「未签名测试产物」：见文件头说明。签名材料缺失时唯一诚实的出路。
  [switch]$UnsignedTestArtifact,
  # 只输出签名/构建顺序计划：不跑模型、运行时、cargo、tauri，也不改 dist。
  [switch]$DryRun,
  [switch]$Plan,
  # 构建用临时目录。本机 %TEMP% 带拒绝访问的 ACL；且 D: 盘上的临时目录会让 esbuild
  # 删不掉自己的临时文件（[vite:esbuild-transpile] remove ...: Access is denied），
  # 所以默认放在检出内的 .build-tmp（C: 盘）。
  [string]$TempDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$python = "python"
$version = (Get-Content -Raw (Join-Path $root "frontend\src-tauri\tauri.conf.json") | ConvertFrom-Json).version
$mode = if ($UnsignedTestArtifact) { "unsigned-test" } else { "formal" }
$signScript = Join-Path $PSScriptRoot "release_signing.py"

# -DryRun/-Plan：在碰任何构建资源之前就返回。正式模式仍会校验签名材料 ——
# 这样「顺序正确」和「没有证书就别出包」两件事都能在 CI/本机单独验证。
if ($DryRun -or $Plan) {
  & $python $signScript plan --repo $root --mode $mode
  exit $LASTEXITCODE
}

# 先钉住可写的 TEMP：%TEMP% 在这台机器上不可用，esbuild / PyInstaller / cargo 都会因此
# 报出与代码无关的假故障（Access is denied / Could not create temporary directory / MSVC D8050）。
if (-not $TempDir) { $TempDir = Join-Path $root ".build-tmp" }
New-Item -ItemType Directory -Force -Path $TempDir | Out-Null
$env:TEMP = $TempDir
$env:TMP = $TempDir
Write-Host "TEMP = $TempDir"

# Windows PowerShell 5.1 会把原生命令写到 stderr 的正常输出当成终止性错误
# （$ErrorActionPreference="Stop" 下尤其明显）。所有外部命令统一走这个包装：
# 临时放宽、只看退出码、失败时抛出我们自己的消息。
function Invoke-External {
  param([string]$What, [scriptblock]$Command)
  $prev = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
    & $Command
    $code = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $prev
  }
  if ($code -ne 0) { throw "$What 失败（exit $code）" }
}

# 无 BOM 的 UTF-8 写入：latest.json 会被 Rust 侧的 serde_json 直接解析，
# 带 BOM 的 JSON 会让更新检查直接失败（PowerShell 5.1 的 Set-Content -Encoding UTF8 带 BOM）。
function Write-Utf8NoBom {
  param([string]$Path, [string]$Text)
  [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

# 正式模式在开始任何昂贵构建之前就解析签名材料：缺证书/缺 signtool 时立即报具体错误，
# 而不是先跑 15 分钟再在 tauri build 里失败。
if (-not $UnsignedTestArtifact) {
  Write-Host "== 0/8 校验 Windows 代码签名材料 =="
  Invoke-External "校验 Windows 代码签名材料" { & $python $signScript check-config }
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY_PATH) {
    throw "缺少更新签名私钥路径：请设置 TAURI_SIGNING_PRIVATE_KEY_PATH（finalize 要用它对最终安装包重新生成 .sig）。"
  }
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD) {
    throw "缺少更新签名口令：请设置 TAURI_SIGNING_PRIVATE_KEY_PASSWORD。"
  }
  if (-not (Test-Path $env:TAURI_SIGNING_PRIVATE_KEY_PATH)) {
    throw "找不到更新签名私钥文件：$env:TAURI_SIGNING_PRIVATE_KEY_PATH"
  }
}

Write-Host "== 1/8 准备内置模型 =="
Push-Location $root
try {
  if ($FromModelScope) {
    Invoke-External "准备内置模型" { & $python "scripts\models\fetch_model.py" --from-modelscope }
  } else {
    Invoke-External "准备内置模型" { & $python "scripts\models\fetch_model.py" --from-dir $ModelSource }
  }
} finally {
  Pop-Location
}

Write-Host "== 2/8 生成安装包自带的 Python 运行时 =="
& (Join-Path $PSScriptRoot "build_runtime.ps1")
if ($LASTEXITCODE -ne 0) { throw "自带 Python 运行时构建失败" }

# sidecar 必须排在卸载助手**之前**：助手要在同一个 Tauri 工作区里解析 bundle.resources，
# 里面列了 binaries\qio-backend-x86_64-pc-windows-msvc.exe。干净检出上它不存在，
# cargo 会直接报 'resource path ... doesn't exist' 而失败（2026-10-13 发布构建实测）。
Write-Host "== 3/8 重建后端 sidecar 并在入包前签名 =="
& (Join-Path $PSScriptRoot "build_sidecar.ps1")
if ($LASTEXITCODE -ne 0) { throw "sidecar 构建失败" }

$sidecarFile = Get-ChildItem -Path (Join-Path $root "frontend\src-tauri\binaries") -Filter "qio-backend-*.exe" -ErrorAction SilentlyContinue |
  Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $sidecarFile) { throw "在 frontend\src-tauri\binaries 里找不到 qio-backend-*.exe（build_sidecar.ps1 没产出？）" }
if ($UnsignedTestArtifact) {
  Write-Warning "未签名测试产物模式：跳过 sidecar Authenticode 签名。"
} else {
  Invoke-External "Authenticode 签名 sidecar" { & $python $signScript sign --path $sidecarFile.FullName }
}

Write-Host "== 4/8 编译卸载帮助程序并在入包前签名 =="
& (Join-Path $PSScriptRoot "build_uninstall_helper.ps1")
if ($LASTEXITCODE -ne 0) { throw "卸载帮助程序构建失败" }

$helper = Join-Path $root "frontend\src-tauri\resources\qio-uninstall-helper.exe"
if (-not (Test-Path $helper)) { throw "缺 $helper（build_uninstall_helper.ps1 没跑？）" }
if ($UnsignedTestArtifact) {
  Write-Warning "未签名测试产物模式：跳过卸载助手 Authenticode 签名。"
} else {
  Invoke-External "Authenticode 签名卸载助手" { & $python $signScript sign --path $helper }
}

# 打包前的硬校验：确认这两项是**真产物**、不是 build.rs 补的占位。
# 背景：bundle.resources 里列了构建产物，干净检出上不存在会让 tauri-build 编译期直接失败，
# 所以 frontend/src-tauri/build.rs 会先补占位（目录 / 空文件）。占位只为了让 cargo 过得去，
# **绝不能**被打进安装包 —— 所以这里按体积/结构核对一遍，不合格就让构建停下来。
Write-Host "== 5/8 打包前校验：运行时与帮助程序是真产物 =="
$runtime = Join-Path $root "frontend\src-tauri\resources\python-runtime"
$helperBytes = (Get-Item $helper).Length
if ($helperBytes -lt 100KB) {
  throw "卸载帮助程序只有 $helperBytes 字节 —— 这是 build.rs 的空占位，不是真产物。拒绝打包。"
}
if (-not (Test-Path (Join-Path $runtime "python.exe"))) { throw "缺 $runtime\python.exe（build_runtime.ps1 没跑？）" }
$runtimeFiles = (Get-ChildItem $runtime -Recurse -File).Count
if (-not (Test-Path (Join-Path $runtime "Lib\venv")) -or $runtimeFiles -lt 400) {
  throw "自带运行时不像真产物（文件数 $runtimeFiles，Lib\venv 存在=$(Test-Path (Join-Path $runtime 'Lib\venv'))）：拒绝打包。"
}
Write-Host ("   帮助程序 {0:N0} 字节；自带运行时 {1} 个文件 —— 都是真产物" -f $helperBytes, $runtimeFiles)

Write-Host "== 6/8 打包安装包（--bundles $Bundles；主程序由 signCommand 在 NSIS 前签名）=="
if (-not $UnsignedTestArtifact) {
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY_PATH) {
    throw "缺少更新签名私钥路径：请设置 TAURI_SIGNING_PRIVATE_KEY_PATH（finalize 要用它对最终安装包重新生成 .sig；见脚本头部说明）。"
  }
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD) {
    throw "缺少更新签名口令：请设置 TAURI_SIGNING_PRIVATE_KEY_PASSWORD。"
  }
  # 关键细节（实测踩过）：'tauri build' 的打包器只读 TAURI_SIGNING_PRIVATE_KEY（私钥**内容**），
  # 只有 'tauri signer sign' 子命令才认 TAURI_SIGNING_PRIVATE_KEY_PATH。
  # 这里把路径读成内容，避免出现"公钥有了、私钥没找到"从而只出安装包、不出更新签名的情况。
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY) {
    if (-not (Test-Path $env:TAURI_SIGNING_PRIVATE_KEY_PATH)) {
      throw "找不到私钥文件：$env:TAURI_SIGNING_PRIVATE_KEY_PATH"
    }
    $env:TAURI_SIGNING_PRIVATE_KEY = (Get-Content -Raw $env:TAURI_SIGNING_PRIVATE_KEY_PATH).Trim()
  }
}

# 用临时 --config override（**不改**仓库里的 tauri.conf.json）：
#   * 正式模式：bundle.windows.signCommand 调本仓库的 release_signing.py，
#     在 NSIS 打包之前签 target/release/qio.exe；
#   * 未签名测试模式：createUpdaterArtifacts=false + signCommand=null。
$tauriOverride = Join-Path $TempDir "tauri-build-override.json"
$overrideObject = $null
if ($UnsignedTestArtifact) {
  $overrideObject = [ordered]@{
    bundle = [ordered]@{
      createUpdaterArtifacts = $false
      windows               = [ordered]@{ signCommand = $null }
    }
  }
} else {
  $overrideObject = [ordered]@{
    bundle = [ordered]@{
      windows = [ordered]@{
        signCommand = [ordered]@{
          cmd  = $python
          args = @($signScript, "sign-tauri-binary", "--path", "%1")
        }
      }
    }
  }
}
Write-Utf8NoBom -Path $tauriOverride -Text ($overrideObject | ConvertTo-Json -Depth 8)

Push-Location (Join-Path $root "frontend")
try {
  # NSIS 模板补丁必须夹在「Tauri 生成 installer.nsi」与「makensis 编译」之间：
  # 模板卸载段里有一处按**可执行文件名**的主程序检查（杀当前用户所有 qio.exe → 壳死 →
  # job 关闭 → 另一份安装的 backend 也死），Tauri 的 installerHooks 只能追加宏、不能替换它。
  # scripts/build_nsis_with_patch.py 负责盯着生成文件、在编译前把补丁打进去，
  # 并在构建结束后核对"补丁真的进了 installer.nsi"；没打上就**构建失败**（绝不出无补丁的包）。
  $label = if ($UnsignedTestArtifact) { "tauri build（未签名测试产物）" } else { "tauri build" }
  Invoke-External $label {
    python (Join-Path $root "scripts\build_nsis_with_patch.py") -- npm run tauri build -- --bundles $Bundles --config $tauriOverride
  }
} finally {
  Pop-Location
}

$out = Join-Path $root "frontend\src-tauri\target\release\bundle\$Bundles"
Write-Host "安装包在：$out"
$exe = Get-ChildItem -Path $out -Filter "QIO_*_x64-setup.exe" | Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $exe) { throw "在 $out 里找不到安装包" }

if (-not $DistDir) {
  $DistDir = Join-Path (Split-Path $root -Parent) "dist"
}
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

$commit = ""
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try { $commit = ((& git -C $root rev-parse HEAD 2>$null | Select-Object -First 1) + "").Trim() } catch { $commit = "" }
$ErrorActionPreference = $prevPref

# 最终收口：签名安装器 -> 对最终字节重建 updater .sig -> latest.json / SHA / 构建 manifest。
# 这一步放在 NSIS 补丁与编译**之后**是 #11 的核心；不复用 tauri build 生成的旧 .sig。
Write-Host "== 7/8 安装器 Authenticode 签名，并对最终字节重建更新签名/清单 =="
$finalizeReport = Join-Path $DistDir "finalize-report.json"
$finalizeArgs = @(
  $signScript, "finalize",
  "--installer", $exe.FullName,
  "--dist", $DistDir,
  "--version", "$version",
  "--mode", $mode,
  "--repo", $root,
  "--commit", $commit,
  "--bundles", $Bundles,
  "--sidecar", $sidecarFile.FullName,
  "--json-out", $finalizeReport
)
if ($UnsignedTestArtifact) {
  # 未签名测试产物：finalize 只复制带标记的产物 + 写 SHA/manifest，不签名、不写 .sig/latest.json。
} else {
  $qioExe = Join-Path $root "frontend\src-tauri\target\release\qio.exe"
  if (-not (Test-Path $qioExe)) { throw "找不到主程序 $qioExe：signCommand 没有产出可签名的 qio.exe？" }
  $finalizeArgs += @(
    "--verify-artifact", "sidecar=$($sidecarFile.FullName)",
    "--verify-artifact", "helper=$helper",
    "--verify-artifact", "main_exe=$qioExe"
  )
}
Invoke-External "安装器最终签名与更新清单" { & $python @finalizeArgs }

if (-not (Test-Path $finalizeReport)) { throw "finalize 没有写出报告：$finalizeReport" }
$report = Get-Content -Raw $finalizeReport | ConvertFrom-Json
$fileName = Split-Path $report.installer -Leaf
$manifestPath = "$($report.installer).build.json"

Write-Host "== 8/8 完成 =="
Write-Host "完成。"
Write-Host "  安装包：$(Join-Path $DistDir $fileName)"
if ($UnsignedTestArtifact) {
  Write-Host "  签名：  （无 —— 未签名测试产物；没有 Authenticode、没有 .sig）"
  Write-Host "  清单：  （未更新 latest.json）"
  Write-Host "下一步：先拿到 Authenticode 证书与更新签名私钥口令，再按不带 -UnsignedTestArtifact 的方式重跑本脚本。"
} else {
  Write-Host "  签名：  $(Join-Path $DistDir "$fileName.sig")（已对最终字节重建）"
  Write-Host "  Authenticode：$(if ($report.authenticode.installer.state -eq 'PASS') { 'PASS' } else { $report.authenticode.installer.state })"
  Write-Host "  清单：  $(Join-Path $DistDir 'latest.json')"
  Write-Host "下一步：powershell -File scripts\publish_release.ps1 -Version $version"
}
Write-Host "  构建 manifest：$manifestPath（release_gate.py 用它核对构建配置身份与签名顺序）"
