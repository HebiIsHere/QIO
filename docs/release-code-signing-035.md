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
- authenticode.payloads：源码树里的 qio.exe / sidecar / 卸载助手的同一套检查。
- installer.sig.verified：用 tauri.conf.json 内嵌 updater 公钥，对**最终安装包**
  做 Ed25519 主签名验签（prehashed BLAKE2b-512）。
- latest.json.signature.verified：latest.json 里的签名同样对最终安装包验签。
- build.manifest：额外核对 updater_signature_sha256 对应的 .sig 没有被替换。

--selftest 新增「安装器签后又被改（旧 .sig 必须红）」反例，并保留未签名测试产物的
可区分性。

## 本轮实际验证

- backend\.venv\Scripts\python.exe -m pytest scripts/tests -q：34 passed
  （Ed25519 RFC 8032 向量、minisign 正/负例、假 signtool 调用顺序、finalize 最终哈希、
  签名后改字节、闸门 Authenticode/签名检查、PowerShell -DryRun 缺材料/顺序/口令脱敏）。
- backend\.venv\Scripts\python.exe scripts/release_gate.py --selftest：通过（含新反例）。
- powershell.exe -NoProfile -File scripts/build_installer.ps1 -DryRun：
  缺材料 exit 2 且报具体变量；提供测试指纹 + 假 signtool 后输出正式顺序计划；
  -UnsignedTestArtifact -DryRun 无需材料且无签名步骤。
- 真实 signtool.exe 对本机已签名第三方 PE 的 verify /pa 路径：
  证书目录解析正确，state=PASS。

## 未验证边界（UNVERIFIED）

- 没有真实 Windows 发布者证书 / 签名服务授权，**未实际签出**任何正式安装包；真实
  Authenticode 信任链、时间戳服务、SmartScreen 行为未验证。
- 没有完整构建资源（模型 / 运行时 / sidecar / Tauri 工具链产物），**未跑完整的
  tauri build + NSIS + 签名 + updater .sig 重建**；顺序与哈希由假工具单测和
  -DryRun 计划覆盖。
- 未执行旧版 → 新版真机覆盖升级与应用内更新下载；release_gate.py 仍是离线可判定
  部分，不替代真机安装矩阵。
- 本机未安装 PowerShell 7，build_installer.ps1 的 dry-run 由 Windows PowerShell
  5.1 执行；pwsh 路径 UNVERIFIED。
