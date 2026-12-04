# PR #8 Windows 安装版验收（2026-12-05）

本文记录 `integrate/qio036-onboarding-reset-20261204` 在同步 `origin/main` 后的 Windows 安装候选上完成的验收。
版本号、标签、GitHub Release、生产 OSS 与更新源均未改动；产物是**未签名测试包**。

## 候选

| 项 | 值 |
|---|---|
| 集成分支 | `integrate/qio036-onboarding-reset-20261204` |
| 同步前 HEAD | `cfc49ee8b869fbceef9ae7f7b14cabc175112960` |
| 同步的 main | `584412fd86cfc9c89cc4e009ae156b1df0ad4e60` |
| 修复提交 | `138cc7d9`（凭据子进程输出）、`bf9da5fb`（Windows 8.3 路径守卫） |
| 受测候选 | `f3ffa66a57a0c17a4f614eb4e206436b1e43409b`（merge main 后） |
| 安装包 | `QIO_0.3.6_x64-setup-UNSIGNED-TEST.exe` |
| 安装包 SHA256 | `310ed3ae37afe9124c45c5517a2cdd76af30a245e6363e03b1865bfe9b691f05`（86,214,712 字节） |
| sidecar SHA256 | `cdcc8cfc72e2dc0a39513986140379a920e1917b0e37e74c15db2913ffee349a`（63,370,946 字节） |
| 隔离安装目录 | `D:\qio-dev\_pr8-install`（静默安装 exit 0） |
| 隔离数据域 | `D:\qio-dev\_pr8-acceptance\data`（`QIO_DATA_DIR`；目标机器用本地假数据，不碰真实用户数据目录） |

## 阻断 1：Windows 凭据清理子进程协议

失败：CI run `47355321167` 的 `backend (windows-latest)` 在
`tests/test_reset_credentials_minimal.py::test_reset_credentials_mode_exits_without_starting_the_service`
以 `UnicodeEncodeError: 'charmap' codec ... position 79-93` 失败。
根因：`_run_reset_credentials()` 用 `json.dumps(result, ensure_ascii=False)` 写 stdout；Windows 管道子进程仍按控制台代码页（cp1252）编码，中文无法写出，进程以 1 退出。

修复：输出固定为单行 ASCII JSON（`ensure_ascii=True`，中文转义成 `\uXXXX`），成功/业务失败退出码仍为 0/2；接收端 `serde_json` 解析后得到完整中文。范围只限这条子进程协议。

验证（**安装包内的最终 sidecar**，不是源码树）：

| 场景 | 结果 |
|---|---|
| `PYTHONIOENCODING=cp1252` + 不存在的旧库 | 退出码 0；stdout 190 字节、恰好 1 行、纯 ASCII；解析后 `detail` = “旧数据库不存在，没有需要清理的 QIO 凭据”；未创建 app.db |
| `PYTHONIOENCODING=cp1252` + 损坏的 app.db | 退出码 2；单行 ASCII JSON；`ok=false`；中文原因完整；旧库字节未被改写 |

源码定向：`backend/tests/test_reset_credentials_minimal.py` 5 passed（新增 cp1252 成功/业务失败两例），`test_reset_credentials.py` 6 passed。

## 阻断 2：Windows Rust 单测

CI 失败用例（run `47355321167`，`rust (windows-latest)` 的 `Unit tests`）：

- `reset::tests::preflight_rejects_a_database_under_a_reparse_ancestor`
- `reset::tests::preflight_rejects_a_target_inside_the_user_workspace`
- `reset::tests::targets_reject_overlapping_install_dir_and_outside_overrides`

根因：GitHub Windows runner 的 `TEMP` 是 8.3 短名（`C:\Users\RUNNER~1\...`）。数据目录存在时被 `fs::canonicalize` 成长名，而尚未存在的目标/覆盖路径退回短名词法路径；`is_within` 只做字符串边界比较，于是安装目录重叠、用户工作区保护与 `QIO_DB` 联接预检都误判。Linux 没有这种别名，所以同代码通过。

修复：
1. `resolve_targets()` 同时保留词法根与真实根；安装目录/WebView 的重叠检查对两种身份都做；
2. 新增 `anchor_under()`：只把词法根前缀换成真实根，**不** canonicalize 整条路径，目录联接仍留给 `preflight_targets()` 明确拒绝；
3. `ensure_cleanable()` 同时接受词法/真实路径的归属证明，用户工作区仍拒绝。

复验（与 CI 同形状）：独立工作树 `r26-pr8-ci` @ `f3ffa66a`，空 sidecar 占位 + 空模型目录，`TEMP` 指向 8.3 短名目录，工作目录 `frontend/src-tauri`：

```
cargo test
40 passed; 111 passed / 5 ignored; 2 passed; 3 passed; 5 passed
0 failed
```

修复前同环境 3 项失败（上列名称），修复后全绿；断言未删减。

## 安装版重置验收

窗口为真实 Tauri 窗口（1200×800 / 800×700）。设置入口、三步确认与清理路径全部通过界面操作；数据域由 `QIO_DATA_DIR` 隔离。

### 搜索与确认安全

- 搜索「重置」与「初始化」均出现「常规 → 数据管理 → 重置应用」，点击结果后该行 `.is-revealed` 包含「重置 QIO」；截图 `evidence/a1-search-reset.png`、`a2-reset-located.png`、`a3-search-init.png`。
- 范围页/输入页点「取消」：弹窗关闭，未写重置记录，后端 pid 不变。
- 最终页默认焦点为「取消」；连续按 Enter 三次后弹窗仍在、没有写重置记录、后端 pid 不变；随后取消成功。截图 `a5-dialog-final.png`、`a6-after-enter.png`。

### 正式重置的清理范围

确认三步（范围 → 输入「重置 QIO」→ 永久重置）后自动重启并进入首次引导。逐项断言：

| 断言 | 结果 |
|---|---|
| 旧系统凭据（真实 Windows 凭据存储，service `qio`）删除并复核不存在 | 通过 |
| `logs/cache/attachments/archive/tmp` 托管标记、`config.toml` 删除 | 通过 |
| `workspace/original.md` 保留 | 通过 |
| 数据目录之外的外部文件保留 | 通过 |
| 安装目录（qio.exe / qio-backend.exe）保留 | 通过 |
| WebView 目录删除（预先放置 marker）并在新进程重建 | 通过 |
| 新数据库建立、旧凭据行不存在 | 通过 |
| 重置记录清除、新后端运行、首次引导出现 | 通过 |

截图：`b1-final-confirm.png`、`b2-onboarding-after-reset.png`。

### 清理中断与重开续做

用独占句柄锁住 `data/tmp/locked-accept.bin` 触发文件阶段失败：

- 界面显示「重置尚未完成 / 正在清理本机数据 / …locked-accept.bin（文件被其它进程占用）」，进度文件写入 `failed`、保留已确认 scope 与后端身份；截图 `c1-interrupted.png`。
- 强杀外壳后重开：显示同一失败原因与「继续重置」；**等待期间没有 qio-backend 进程**；工作区与外部文件仍在；截图 `c2-reopen-pending.png`、`c3-before-resume.png`。
- 释放占用后点「继续重置」：完成清理、重启并进入首次引导；锁文件/托管文件删除，工作区/外部/安装目录保留；截图 `c4-onboarding-after-resume.png`。

### 暂停路径

- **WebView 范围变化**：写一份 stage=webview、scope.webviewDir 指向另一目录的未完成记录后启动；点「继续重置」显示“WebView 数据目录与确认时不同，请恢复原配置后继续”，真实与错误两个目录的 marker 都未删，**后端未启动**；截图 `d1-webview-scope-paused.png`。
- **旧后端身份无法核验**：记录里给一个存活但缺少创建时间/映像路径的 pid；点「继续重置」显示“旧后端…身份不完整…无法核验；已暂停清理”，该无关进程仍存活，**后端未启动**；截图 `d2-identity-unverifiable-paused.png`。

### 追问答案：保存、复用、改答版本

通过**安装包内的 sidecar** 与实际数据目录提交三次（假数据）：

1. 首次提交：创建 `kn_be9484100cf2`，version 1；
2. 同题同答（问题加空格/半角标点变体）：复用同一 ID，version 仍 1，没有新增行；
3. 同题改答：旧行 `revoked`，新增 `kn_8f162e647849` version 2、`supersedes` 指向旧行，active 恰好一条。

重启 sidecar 后 `GET /api/knowledge?category=user_profile` 仍能读到两次答案；随后启动安装版界面，数据目录里的知识行仍在，截图 `e1-after-followup-restart.png`。

## #7/#9 真实桌面 800px 板面（随 main 合入）

在同一安装候选上（窗口 800×700）用隔离板面数据验收：

- 两张卡片坐标 `(0,0)` 与 `(50000,0)`、一条连线；点「查看全部」后 `board-surface` 为 `scale(0.0128981)`，两张卡片矩形均完整落在 `.board-viewport`（744×574）内；卡片与连线 JSON 与操作前逐字段一致。
- 在板面视口左侧边缘空白处双击：生成一张新卡并**直接聚焦**编辑 `textarea.editor`；输入中文「边缘中文卡片」后点击空白提交，数据库新增一张 `content=边缘中文卡片` 的卡片，已有两张卡片与连线逐字段未变。
- 新建后再点「查看全部」，三张卡片（含 50,000 距离）全部完整入框，数据库卡片/连线仍未变化。

截图：`f3-board-with-cards.png`、`f4-view-all-50000.png`、`f5-edge-new-card-editing.png`、`f6-edge-new-card-saved.png`、`f7-view-all-after-create.png`。

## 诚实边界

- 安装包是 **unsigned test artifact**，只用于本轮验收；没有更新签名、没有写 `latest.json`、没有上传 OSS/Release。
- 本机真实 `%LOCALAPPDATA%\com.qio.app` 在验收前整目录备份，重置路径确实删除该目录属于被测行为；验收结束后恢复备份。隔离的是 QIO 数据域，不是 Windows 已知文件夹本身。
- 板面验收使用直接写入的隔离板面状态（两张卡片相距 50,000），不是通过长时间拖拽产生；建卡/输入/查看全部是真实界面事件。
- 没有在真实厂商模型上验收；没有验证生产签名、更新链路或跨账号 OSS。
