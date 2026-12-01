# Windows 安装包 Authenticode 与 updater 签名顺序（0.3.5 · #11）

## 问题

正式发布的 QIO_0.3.5_x64-setup.exe 与解包后的 qio.exe，PE 可选头里的
IMAGE_DIRECTORY_ENTRY_SECURITY（证书目录）是 offset=0, size=0：安装器、主程序、
sidecar、卸载助手都没有内嵌 Authenticode 签名。发布附带的 .sig 只服务于应用内
更新的 minisign 校验，不能替代 Windows 发布者信任。

## 实现（顺序是契约）

scripts/build_installer.ps1 的正式路径现在是：

1. 准备模型、自带 Python 运行时；
2. 构建 sidecar，**入包前**对它做 Authenticode 签名并 signtool verify /pa；
3. 构建卸载助手，**入包前**对它做 Authenticode 签名并验签；
4. 打包前真产物校验（保持原有 100KB / 400 文件门槛，不放宽）；
5. tauri build：通过临时 --config override 设置 bundle.windows.signCommand，
   让 Tauri 在 NSIS 打包前调用 release_signing.py sign-tauri-binary --path %1
   签主程序 qio.exe；NSIS 所有权模板补丁仍由 scripts/build_nsis_with_patch.py
   夹在「生成 installer.nsi」与「makensis 编译」之间；
6. **等 NSIS 编译完成之后**，对最终 QIO_*_x64-setup.exe 做 Authenticode + 时间戳；
7. 在**签名后的最终字节**上重新生成 updater .sig（不再复用 Tauri 打包时生成的、
   早于 Authenticode 的 .sig）；
8. 用最终 .sig 写 latest.json，再按最终字节写 SHA256SUMS.txt 与 *.build.json
   （含 signing_order、authenticode、updater_signature_sha256）。

顺序错误的后果很具体：Authenticode 会改 exe 字节，签名前的 .sig 结构仍然合法、
key id 也仍然一致，但 Ed25519 验签不会通过，应用内更新会被客户端拒绝。

## 配置（只经环境变量，不提交证书/私钥/口令）

Authenticode 二选一：

- QIO_SIGN_CERT_THUMBPRINT：证书存储里的 SHA-1 指纹（默认 My 存储，可用
  QIO_SIGN_CERT_STORE 改）；
- QIO_SIGN_PFX_PATH + QIO_SIGN_PFX_PASSWORD：PFX 文件与口令。

可选：

- QIO_SIGN_TIMESTAMP_URL（默认 http://timestamp.digicert.com）；
- QIO_SIGN_TIMESTAMP_MODE：rfc3161（默认，/tr + /td）或 legacy（/t）；
- QIO_SIGN_DIGEST：默认 sha256；
- QIO_SIGNTOOL：显式指定 signtool；默认从 PATH / Windows SDK 查找。

应用内更新签名（与 Authenticode 是两套信任）：

- TAURI_SIGNING_PRIVATE_KEY_PATH；
- TAURI_SIGNING_PRIVATE_KEY_PASSWORD。

正式模式缺任何一项都会在构建前/构建中给出明确错误，**不会静默产出未签名安装包**。
release_signing.py plan / build_installer.ps1 -DryRun 会先校验 Authenticode 材料；
build_installer.ps1 -DryRun 不跑模型、运行时、cargo 或 tauri，只输出顺序计划。

## 本地未签名测试产物

-UnsignedTestArtifact 保持既有语义：临时关闭 createUpdaterArtifacts 与 signCommand，
产物名强制带 -UNSIGNED-TEST，不做 Authenticode，不写 .sig / latest.json。发布闸门
会把签名类检查判 FAIL、updater.artifacts 记 WARN，产物一眼可辨。

## 发布闸门新增检查

scripts/release_gate.py：

- authenticode.installer：最终安装器 PE 证书目录非零；有 signtool 时跑
  signtool verify /pa 验证信任链；没有 signtool 时明确 SKIP（只证明有证书目录）。
- authenticode.payloads：**从候选安装包内部**用 7-Zip 解包，逐个核对
  qio.exe / qio-backend.exe / qio-uninstall-helper.exe 的 PE 证书目录与信任链。
  三个文件缺一不可；构建目录（target/release、binaries、resources）里的同名文件
  **不再**作为通过证据。解包只读取安装包，不执行、不安装候选产物。
- installer.sig.verified：用 tauri.conf.json 内嵌 updater 公钥，对**最终安装包**
  做 Ed25519 主签名验签（prehashed BLAKE2b-512）。
- latest.json.signature.verified：latest.json 里的签名同样对最终安装包验签。
- build.manifest：额外核对 updater_signature_sha256 对应的 .sig 没有被替换。

解包工具查找顺序：QIO_7Z 环境变量 → PATH 里的 7z / 7za → 常见安装位置
（Program Files / Program Files (x86) / LOCALAPPDATA 下的 7-Zip 等）。解包失败会给出
可操作错误（含安装包名、7-Zip 退出码与输出片段、手动核对命令）。

--selftest 保留「安装器签后又被改（旧 .sig 必须红）」反例，并新增
「包内缺随包程序」「构建目录已签但包内主程序未签」两个反例；健康 fixture 通过注入
合成安装包内嵌 ZIP 提取器与假信任验证器保持全绿，未签名 fixture 仍然红。

## 正式模式（--formal）与发布脚本

`release_gate.py --formal` 是**发布模式**，scripts/publish_release.ps1 在调用
`gh release create` 之前必须用它跑闸门，并显式传 `--installer` 绑定本次要上传的
安装包（避免 dist 里其它产物被检查/被放行）。判定口径：

| 情况 | 普通本地诊断 | --formal |
| --- | --- | --- |
| 安装包内缺 qio.exe / qio-backend.exe / qio-uninstall-helper.exe | FAIL | FAIL |
| 没有 7-Zip，无法取得包内文件 | SKIP（明确说本机能力不足） | FAIL |
| 7-Zip 解包失败（包损坏/不是安装包） | FAIL | FAIL |
| 没有 signtool，只能证明"有证书目录" | SKIP | FAIL |
| 安装器或任一随包程序签名不可信 | FAIL | FAIL |
| 完整且信任链通过的产物 | PASS | PASS |

`--synthetic-fixture` 与 `--formal` 互斥。合成夹具没有真实 NSIS 归档与证书，
只能注入"安装包内嵌 ZIP 提取器"和"假信任验证器"；这两条注入路径只服务于自检与
离线测试，正式 CLI 路径不会走。发布脚本在闸门非零退出时立即 throw，不会调用 gh。

## 本轮实际验证（第二轮 #11 返修，2026-12-01）

- 定向 pytest（`scripts/tests/test_release_gate_signing.py` +
  `scripts/tests/test_publish_release_formal.py`）：23 passed。覆盖包内缺文件、只有
  sidecar、构建目录已签而包内未签、任一 payload 信任失败、缺 signtool（正式 FAIL /
  诊断 SKIP）、缺 7-Zip（正式 FAIL / 诊断 SKIP）、完整产物 formal 全绿、7-Zip 命令
  构造与失败信息、`--formal`/`--synthetic-fixture` 互斥、publish_release.ps1
  闸门失败不调用 gh / 成功才调用 gh。
- `scripts/release_gate.py --selftest`：14 个反例全部按预期（含"包内缺 payload"
  与"构建目录已签但包内主程序未签"两个新增反例）。
- 相邻路径 `backend/tests/test_release_gate_history.py`：7 passed（合成夹具 CLI 仍绿）。
- 真实候选安装包解包：`QIO_0.3.5_x64-setup.exe`（旧产物，129,384,366 字节）用
  `QIO_7Z` 指向本机 7z.exe 解包，5.1 秒内提取到 qio.exe / qio-backend.exe /
  qio-uninstall-helper.exe；三者 PE 证书目录均为 offset=0, size=0，`--formal`
  下 authenticode.installer 与 authenticode.payloads 均 FAIL。证据：
  `D:/qio-dev/r21-evidence/11/real-candidate-formal.txt`。
- 真实 0.3.5 候选包上跑完整 CLI：`release_gate.py --formal --no-history` 退出码 1，
  authenticode.installer / authenticode.payloads FAIL；同一份产物的 updater .sig 与
  latest.json 签名对最终字节验签均为 PASS —— 正是 #11 的形状：更新签名有了，
  Authenticode 还没有（证据：`D:/qio-dev/r21-evidence/11/real-candidate-gate-cli.txt`）。
- 复现对照：修复前"只保留签名 sidecar"时 authenticode.payloads=PASS；修复后同样
  输入 FAIL（证据：`D:/qio-dev/r21-evidence/11/repro-baseline.txt` 与用例
  `test_only_sidecar_inside_installer_does_not_pass`）。

## 未验证边界（UNVERIFIED）

- 没有真实 Windows 发布者证书 / 签名服务授权，**未实际签出**任何正式安装包；真实
  Authenticode 信任链、时间戳服务、SmartScreen 行为未验证。
- 本机没有把 7-Zip 装进 PATH 或标准安装位置：生产查找顺序里的 PATH 与常见安装位置
  未在本机实测，只实测了 `QIO_7Z` 显式路径；7-Zip 对真实 NSIS 安装包的解包已验证。
- 未产出"重新构建 + 三个 payload 已签 + 安装器已签"的完整 0.3.5 候选包，因此
  "完整真实产物在真实证书下 `--formal` 全绿"只由注入 trust_verifier /
  payload_extractor 的合成夹具覆盖；真实证书链 UNVERIFIED。
- 未执行旧版 → 新版真机覆盖升级与应用内更新下载；release_gate.py 仍是离线可判定
  部分，不替代真机安装矩阵。
- 本机未安装 PowerShell 7，publish_release.ps1 的测试由 Windows PowerShell 5.1
  执行；pwsh 路径 UNVERIFIED。
