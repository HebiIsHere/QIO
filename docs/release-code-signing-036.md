# Windows 发布代码签名与最终字节验签（0.3.6 · #11）

> 本文只讲**方法论与当前实现的口径**，不写会过期的版本号、哈希或测试计数；
> 具体数字一律用命令现跑（见文末「怎么复核」）。
> 状态与验收边界以 `docs/status.md` 为准。

## 问题（#11 的两种形态）

1. **没有 Authenticode**：正式发布的安装器与解包后的 `qio.exe` / `qio-backend.exe` /
   `qio-uninstall-helper.exe`，PE 可选头里的
   `IMAGE_DIRECTORY_ENTRY_SECURITY`（证书目录）是 `offset=0, size=0`。
   发布附带的 `.sig` 只服务于**应用内更新**的 minisign 校验，不能替代 Windows 发布者信任。
2. **顺序错**：安装器在 NSIS 编译完成之后才被 Authenticode 签名，字节会变；
   如果 updater `.sig` 在签名之前就生成并被复用，结构仍然合法、key id 也仍然一致，
   但客户端会拒绝更新。这是 #11 真正的根因——不是「没调用 signtool」。

闸门此前的两道检查都发现不了第 2 种：只核对 `.sig` 的**结构**与 key id，
对「签名是不是签的这份最终字节」完全无感。所以本项的价值一半在签名，
一半在**把顺序做成可判定的契约**。

## 实现：顺序就是契约

`scripts/release_signing.py` 把顺序固化成一条可测试的流水线，
`scripts/build_installer.ps1` 只负责按顺序调用它：

```
材料校验（check-config + updater 私钥/口令）
  -> 模型包（内容寻址的 dist/models/<name>/<sha256>.zip + models.json）
  -> 自带 Python 运行时
  -> 构建 sidecar            -> Authenticode 签 sidecar（入包前的字节）
  -> 构建卸载助手            -> Authenticode 签卸载助手
  -> 构建增量更新助手        （不在 Authenticode 契约内，见下）
  -> 打包前真产物校验
  -> tauri build（bundle.windows.signCommand 在 NSIS 打包前签 qio.exe）
  -> NSIS 模板补丁 + makensis（build_nsis_with_patch.py 夹在中间）
  -> finalize：安装器 Authenticode + 时间戳
             -> 删除 tauri 生成的旧 .sig，在**最终字节**上重新生成 updater .sig
             -> latest.json / SHA256SUMS.txt / <installer>.build.json
```

几个刻意做成硬约束的地方：

- **签后立刻验签**：`sign_path()` 签完马上 `signtool verify /pa`，不把问题留到发布之后。
- **旧 .sig 必须先删**：`regenerate_updater_signature()` 先删再签，
  绝不复用 Tauri 打包期生成的、早于 Authenticode 的那份。
- **哈希取自签后字节**：构建 manifest 里 `installer_sha256` 与 `updater_signature_sha256`
  都是签后字节；模块内部还会断言「manifest 记的哈希 == 最终字节哈希」。
- **顺序写进产物**：manifest 里的 `signing_order` 与 `authenticode` 让发布后仍能追溯
  「这次是先签安装器还是先签 .sig」。
- **口令永不出现在日志/计划**：`SigningConfig.describe()` 与 `build_plan()` 只输出凭证类型与
  指纹/PFX 路径，口令只出现在 signtool 的命令行参数里（并做一次输出脱敏）。

### 为什么 qio-update-helper.exe 不在契约里

0.3.6 起安装包里多了一个增量更新帮助程序。它随包分发，但 `REQUIRED_PAYLOADS`
仍然只有 #11 的三个随包程序（`qio.exe` / `qio-backend.exe` / `qio-uninstall-helper.exe`）。
如实记在这里，而不是顺手把它算进「已签」：它目前**没有**被签名，也**没有**被验签。
要扩这条契约，改 `release_gate.REQUIRED_PAYLOADS` 与构建脚本的签名步骤，
两边必须一起改（闸门会用「包内缺文件」把它判红）。

## 配置：只经环境变量，不提交任何证书/私钥/口令

Authenticode 二选一：

| 变量 | 含义 |
| --- | --- |
| `QIO_SIGN_CERT_THUMBPRINT` | 证书存储里的 SHA-1 指纹（默认 `My` 存储） |
| `QIO_SIGN_CERT_STORE` | 证书存储名，默认 `My` |
| `QIO_SIGN_PFX_PATH` + `QIO_SIGN_PFX_PASSWORD` | PFX 文件与口令（口令可空串但必须存在） |

可选：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `QIO_SIGN_TIMESTAMP_URL` | `http://timestamp.digicert.com` | 时间戳服务 |
| `QIO_SIGN_TIMESTAMP_MODE` | `rfc3161` | `rfc3161`（`/tr`+`/td`）或 `legacy`（`/t`） |
| `QIO_SIGN_DIGEST` | `sha256` | `sha1`/`sha256`/`sha384`/`sha512` |
| `QIO_SIGNTOOL` | 自动查找 | PATH → Windows SDK 的 `x64`/`x86` `signtool.exe` |

应用内更新签名（与 Authenticode 是两套信任）：

| 变量 | 说明 |
| --- | --- |
| `TAURI_SIGNING_PRIVATE_KEY_PATH` | minisign 私钥路径（finalize 用它重签最终字节） |
| `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | 私钥口令 |

正式模式缺任何一项都会在**构建开始前**给出具体错误，不会静默产出未签名安装包。
`build_installer.ps1 -DryRun`（同 `-Plan`）只输出计划、不跑模型/运行时/cargo/tauri，
但仍会校验材料——「顺序正确」与「没有材料就别出包」可以分开验证。

## 未签名测试产物（-UnsignedTestArtifact）

只在**明确拿不到签名材料**时使用。它用临时 `--config` 覆盖（**不改**仓库里的
`tauri.conf.json`）关掉 `createUpdaterArtifacts` 与 `bundle.windows.signCommand`，
产物名强制带 `-UNSIGNED-TEST`，**不做** Authenticode、**不写** `.sig` 与 `latest.json`。

发布闸门对它的口径是固定的：签名类检查（`installer.sig`、`latest.json`、
`authenticode.installer`、`authenticode.payloads`）判 FAIL，`updater.artifacts` 只记 WARN。
换句话说，它不会因为「文件名里有标记」就被放行，但也绝不会冒充可发布产物。

## 发布闸门新增的检查

`scripts/release_gate.py` 保留原有的十项检查（安装包 / SHA256SUMS / latest.json /
sidecar / 模型包 / 打包配置 / 更新产物 / 构建 manifest / 卸载契约 / 当前 commit），
在**不改动这些检查项名字与输出格式**的前提下追加：

| 检查项 | 判什么 | 靠什么证明 |
| --- | --- | --- |
| `authenticode.installer` | 最终安装器的 PE 证书目录非空 | 有 signtool 时跑 `verify /pa` 验证信任链 |
| `authenticode.payloads` | **候选安装包内部**三个随包程序逐个验签 | 7-Zip 解包后对解出的文件验签 |
| `installer.sig.verified` | `.sig` 密码学对应**最终字节** | 内嵌 updater 公钥做 Ed25519 验签 |
| `latest.json.signature.verified` | 清单里的签名同样对应最终字节 | 同上 |

两个关键设计：

- **构建目录不算证据**：`authenticode.payloads` 只认从安装包文件里解出来的那一份。
  构建目录里恰好存在、而且已签的同名文件，不能代替包内文件——
  这正是上一轮返修前的漏洞（只保留 sidecar 时基线仍给 PASS）。
- **SKIP 与 FAIL 分得很清**：本机没有 signtool / 没有 7-Zip 时，普通诊断模式记 SKIP
  并说明「本机能力不足，只证明有证书目录」；`--formal` 下同样的 SKIP **一律变 FAIL**。
  也就没有「因为机器没装工具，所以发布通过了」这条路。

### --formal 与 --synthetic-fixture

| 情况 | 本地诊断（默认） | `--formal` |
| --- | --- | --- |
| 包内缺 `qio.exe` / `qio-backend.exe` / `qio-uninstall-helper.exe` | FAIL | FAIL |
| 没有 7-Zip，取不到包内文件 | SKIP | FAIL |
| 7-Zip 解包失败（包损坏/不是安装包） | FAIL | FAIL |
| 没有 signtool，只能证明"有证书目录" | SKIP | FAIL |
| 安装器或任一随包程序签名不可信 | FAIL | FAIL |
| 完整且信任链通过的产物 | PASS | PASS |

`--synthetic-fixture` 与 `--formal` 互斥，只给离线合成产物用：注入「信任通过」的假验证器
与「从安装包内嵌 ZIP 取 payload」的提取器。合成夹具没有真实证书链，也没有真实 NSIS 归档；
这两条注入路径**只**服务于 `--selftest` 与测试，正式 CLI 路径不会走。

### 解包工具

查找顺序：`QIO_7Z` → PATH 里的 `7z`/`7za` → 常见安装位置
（`Program Files`、`Program Files (x86)`、`LOCALAPPDATA` 下的 7-Zip / chocolatey / scoop）。
`QIO_7Z` 指错会直接报错，不静默退回 PATH（否则「配置了却没生效」会被误读成本机没有解包能力）。
解包**只读取**安装包，不执行、不安装候选产物。

## 发布脚本

`scripts/publish_release.ps1` 在任何 OSS 上传与 `gh` 调用**之前**跑：

```
python scripts/release_gate.py --repo <检出> --dist <dist> --installer <本次要发的包> --formal
```

- `--formal`：正式发布不接受「本机没工具所以没查」；
- `--installer`：显式绑定本次要上传的那个包，不让 dist 里其它产物（旧版本、
  未签名测试包）被检查或被放行；
- 非零退出立刻 throw —— 0.3.6 的 OSS/CDN/增量补丁流程一行都不会执行。

## 怎么复核

```
python -m pytest scripts/tests -q
python scripts/release_gate.py --selftest
python scripts/release_gate.py --formal        # 没有签名材料时按设计 FAIL
python scripts/check_docs.py
```

`--formal` 在**没有** signtool 与真实签名的机器上失败是正确的：
它说明闸门不会因为「本机能力不足」而放行。要让它变绿，必须有真实的
Authenticode 材料 + 与内嵌公钥成对的 updater 私钥，并对真实候选安装包运行。

## 本轮未验证边界（UNVERIFIED）

- **没有真实 Windows 发布者证书 / 签名服务授权**，也没有更新签名私钥口令：
  本项**没有签出、也没有验过任何真实安装包**。真实 Authenticode 信任链、时间戳服务、
  SmartScreen 行为全部未验证；`--formal` 在本机的失败属**预期**。
- 没有产出「重新构建 + 三个随包程序已签 + 安装器已签」的完整候选包，
  因此「真实产物在真实证书下 `--formal` 全绿」只由注入 trust_verifier / payload_extractor
  的合成夹具覆盖。
- 7-Zip 从一个**真实 NSIS 安装包**里解出这三个程序这件事，本轮未重复实测
  （0.3.5 那轮用旧候选包实测过一次）；本机 PATH 与常见安装位置都没有 7-Zip，
  查找顺序里的这两段未实测。
- 未执行旧版 → 新版真机覆盖升级与应用内更新下载；闸门仍是离线可判定部分，
  不替代真机安装矩阵。
- `qio-update-helper.exe` 没有 Authenticode 签名（见上），也没有被闸门验签。
