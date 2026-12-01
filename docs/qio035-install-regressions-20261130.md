# QIO 0.3.5 安装版回归修复（15 项）

> 2026-12-01 验收返修（#3/#5/#11/#12/#14）见 [qio035-regressions-r2-20261201.md](qio035-regressions-r2-20261201.md)。

- 发布基线：`v0.3.5` = `4c2751eb391109063d5cdfd05d64b15ba72f6922`
- 开工基线：`origin/main` = `861768192473227d55fd033d7a683a91c3316c9e`（比发布标签只多发布文档）
- 修复分支：`fix/pm-qio035-regressions`
- 最终受测 SHA：见本轮交付报告（推送后记录）
- 集成方式：五个独立 worktree / 本地分支，主智能体合并、解决冲突并统一验证
- 推送：一次 `git -c push.followTags=false push origin HEAD:refs/heads/fix/pm-qio035-regressions`；未创建 PR、未合并 main、未打标签、未派发/重跑任何 CI

## 五组提交

| 组 | 分支 | 本地提交 | 范围 |
|---|---|---|---|
| A 窗口与顶栏 | `fix/pm-qio035-a` | `bf0825ce` | #1 #6 #8 #15 + #12 前端接线 |
| B 引导与设置 | `fix/pm-qio035-b` | `7a0ac3fd` | #2 #3 #4 #5 |
| C 互动板 | `fix/pm-qio035-c` | `a5a13475` | #7 #9 #10 |
| D 桌面进程 | `fix/pm-qio035-d` | `d39607a9` | #12 #13 #14 |
| E 安装包签名 | `fix/pm-qio035-e` | `167fe5a6` | #11 |

## 逐项验收

| # | 问题 | 改动入口 | 本地验证 | 证据 | 待验/边界 |
|---|---|---|---|---|---|
| 1 | 设置页关闭按钮悬停底色越过窗口圆角 | `WindowChrome.vue`：普通 css 自绘态上/右内缩 6px、按钮 40x24/r10、--wc-reserve 轨道 | A 组 23 条新用例 + 相邻 97 条；Chrome 探针：圆弧外 5x5 像素块在静止/悬停/按下/键盘焦点四种状态逐字节相同；恢复旧几何后同区域像素变化 | `D:/qio-dev/r20-evidence/a/shots/a1-*.png` | WebView2 真机截图未做；Windows 安装版待验 |
| 2 | 小窗口关闭引导命中应用关闭 | `OnboardingWizard.vue` 消费 `chromeContentBounds()`，顶部从标题栏底边开始；卡片限高 + 正文内部滚动 | 856x656 实测 .onboarding top=98（标题条底 87），关闭键 y=141..169，中心/四边 elementFromPoint 全部命中关闭引导；点击后无「关闭 QIO 主窗口？」；`--synthetic` 单测 129 条前端通过 | `shots-final/final-closable-credential.png`、`final-credential-discard-ask.png` | 真实 Tauri 指针/Alt+F4 未在安装版复验 |
| 3 | 空库被误判已有内容、允许跳过模型配置 | `nodes.create_topic(meta=)`、`_ensure_default_topic` 写 `origin=system_default`；`onboarding.status()` 排除自动空话题/空用户根、旧库按可证实历史；新增 required_setup_complete/can_skip_credential；submit/complete 服务端门禁 | 后端 onboarding/目标 72 条 + 相邻 87 条；空库无跳过、无关闭；保存凭据后首次回复由 fake provider 收到 | `D:/qio-dev/r20-evidence/b/`、`shots-final/final-first-reply.png` | 真实厂商未验证；旧库用测试构造形状，未用真实用户库演练 |
| 4 | 关闭引导无提示丢掉 API Key | `CredentialForm.vue` expose `hasUnsavedChanges`；`OnboardingWizard.vue` 关闭/上一步/跳过统一 QConfirm，取消保留挂载/输入/焦点 | 输入假 Key 后点关闭出现「关闭引导？已填写的内容不会保存」；取消后 input 值保留、焦点回到 Key 输入；确认后关闭且无应用关闭框；前端 95+65 条通过 | `shots-final/final-credential-discard-ask.png` | 真实安装版未复验；Key 为假值 |
| 5 | 「打开凭据设置」跳到常规 | 旧 section cred/model 归一 models；动作带 `revealKey=models.key.create`；SettingsView 统一切类→展开→等 DOM→滚动高亮；KeyAccessSection 添加 Key 带 data-settings-key；文案改「设置 → 模型与服务 / 添加 Key」 | 真实界面：无 Key 发送 → 问题面板「打开凭据设置」→ `#/settings`、section=models、`[data-settings-key="models.key.create"]` 存在且可见；首次进入与重复请求路径由 4 条单测覆盖 | `shots-final/final-settings-revealed2.png`、`final-issue-panel2.png` | 未在真实安装版逐点验证；互动页返回原板面由既有 return path 保证 |
| 6 | 「受限模式」命中拖动面 | `PermissionModeText.vue` pointer-events:auto；WindowChrome 命中洞按按钮实际矩形上报 | Chrome 探针：856x656 互动页按钮中心 elementFromPoint 为 BUTTON.perm-mode-text（不是 .drag-surface）；点击进入设置 tools；A 组布局用例覆盖 | `D:/qio-dev/r20-evidence/a/probe-focus.log` | 真实 WebView2 命中未复验 |
| 7 | 双击建卡不能直接打字、编辑区仅 5px | BoardCanvas 一次性 pendingFocusCardId + BoardCard.openEditor/startEdit + TextCardEditor.focusLine；格式栏一行 + 更多格式菜单；is-fill 最小 112px | C 组新增 45 条 + 相邻 306 + 冲突 39；真实 856x656 双击 (777,483) 后 textarea 聚焦、输入中文成功、正文可见高度约 81px（卡片 260x170） | `shots/r20-board-typing.png`（已含集成后复核） | 真实安装版未复验；多行滚动由 jsdom/几何推导 |
| 8 | 互动页「问题」按钮盖住搜索框 | WindowChrome 全局栏改一条 flex 行；chrome-extra min-width:0、搜索可收缩、保存说明截断；命中洞只收真实控件 | Chrome 探针 856x656+问题：搜索框 right=473.94、问题 left=478、overlap=0；搜索框两端可输入、问题可打开、设置/三键可点；修复前同视口 overlap 84px | `shots-final/final-demo-interactive-issue.png`、A 组 `a8-*.png` | 真实 WebView2 未复验 |
| 9 | 右下边缘双击新卡大半在视口外 | `cardLayout.planNewCardAtPoint()` + usableScreenBox/boardRegion + planNewCardSlot + revealDeltaInArea；提交前只算一次 | C 组 8 条组件用例；真实 856x656 在 (777,483) 双击：新卡 x=568..828、y=349..519，完整落在可用区；四边/四角/负坐标/缩放/聊天展开用例通过 | `shots/r20-board-after-dblclick.png` | 真实安装版未复验 |
| 10 | 「查看全部」把两张远卡移出视口 | `fitViewToBounds(exact)` 真实比例；viewAll 提交前投影复核；低于可辨认下限保留视野并提示；缓存恢复走 safeScale | C 组新增 45 条（50,000 距离约 1.4% 两卡均入视口、<1%、极端兜底、空板、单卡、折叠组、滚轮、重开）；操作前后卡片/连线快照不变 | `D:/qio-dev/r20-evidence/c/REPORT.md` | 真实安装版未复验 |
| 11 | 安装包/主程序缺 Authenticode | build_installer.ps1：sidecar/helper 入包前签、tauri signCommand 签主程序、NSIS 后签安装器、最终字节重建 updater .sig、再写 latest/SHA/manifest；release_signing.py/minisign_verify.py；release_gate 新增 Authenticode + 最终字节验签 | 35 条脚本测试；gate selftest；真实 0.3.5 安装包 PE 证书目录 offset=0,size=0 FAIL（修复前事实）；缺材料 dry-run exit 2；未签名 dry-run 通过；假 signtool 顺序测试 | `D:/qio-dev/r20-evidence/e/`、`docs/release-code-signing-035.md` | **真实证书签名未执行**；完整 Tauri/NSIS 构建、时间戳/信任链/SmartScreen、旧版→新版覆盖升级、应用内更新下载均 UNVERIFIED |
| 12 | 关闭确认已打开时第二次关闭误收托盘 | D：close_request 状态机 + request_id 事件/回执/取消/超时；A：WindowChrome 记录 ID、每次到达 ACK、同 ID 聚焦不重开、取消显式结束 | Rust 9 条 close_request + 2 条 restore_plan；A 9 条前端接线；真实 Chrome 事件无法模拟 Tauri 关闭（源码/单测） | `D:/qio-dev/r20-evidence/d/REPORT.md`、A 组测试 | 原生连续 X/Alt+F4、1.8s 后是否藏托盘、托盘/退出真实执行 UNVERIFIED（需安装版） |
| 13 | 启动后台已退出，重试只再等一次 | App.vue 独立 retryBackend：qio_restore_backend → resetBackend → 健康检查；单飞/退出互斥；壳侧复用 restore_backend | Rust restore_plan 2 条；前端 bootRetry 4 + appBootRetry 5；进程存活但 503 不标 ready | `D:/qio-dev/r20-evidence/d/` | 真实结束后台进程后的 PID 恢复需安装版真机 UNVERIFIED |
| 14 | 安装目录不可写时写归属记录失败终止启动 | ownership.rs `LeaseStore`：安装身份与记录目录分离；权威记录写 %LOCALAPPDATA%/QIO/ownership/<hash>；旧位置兼容读取/去重；镜像/指针 best-effort；helper --records-dir/--forget-installation；NSIS hook 清理 | Rust lib 串行 39/39（含 write_instance_survives_an_unwritable_install_dir、跨目录拒绝、PID 重用）；helper CLI 5/5 | `D:/qio-dev/r20-evidence/d/14-*.log` | Windows 普通用户 Program Files/UAC 提权 helper/NSIS 实际编译运行 UNVERIFIED |
| 15 | 高缩放下窗口最小尺寸超过屏幕 | wndproc.rs 工作区钳制 minTrack（1366x768@125% → 1070x728）；fit_to_work 首显/还原/DPI；mod.rs 在 show 前、托盘/系统还原、DPI 后调用 | Rust bin 77 条（其中 window_frame 32 条）；100/125/200%、极小工作区、无效工作区、首显居中、还原拉回、跨屏 DPI、pending DPI 目标断言 | `cargo-bin.log`、A 组报告 | 1366x768@125% 首启/跨屏拖动/最大化贴靠真机 UNVERIFIED |

## 两条完整路径

1. **空库首启 → 连接模型 → 第一条有效回复**：隔离数据目录 + 真实后端 + Vite + 本机假厂商。欢迎页 → 连接模型（自定义服务，假 Key、fake-model、127.0.0.1:8799）→ 保存验证通过 → 关闭引导 → 发送中文消息 → 收到「（假模型默认回复）」，界面显示完整轮次与结束状态。证据：`D:/qio-dev/r20-evidence/lead/shots-final/final-onboarding-welcome.png`、`final-onboarding-credential.png`、`final-first-reply.png`。
2. **窄窗互动板 → 边缘建卡 → 直接输入 → 保存 → 查看全部**：856x656、真实互动页，双击 (777,483) → 新卡完整可见并自动聚焦正文 → 输入中文 → 完成编辑 → 查看全部 → 卡片仍在可用区。证据：`shots/r20-board-*.png`。

## 本地检查

- 后端：`python scripts/run_backend_suite.py --workers 4` 两阶段全绿（并行 6848 项：6809 passed / 39 skipped / 0 failed；串行 116 项：104 passed / 12 skipped / 0 failed；合计 6964 项）
- 前端：`npx vue-tsc --noEmit` exit 0；`npm test`：651 files / 5746 tests passed（0 failed）
- Rust：`cargo test --bin qio` 77 passed；`cargo test --lib -- --test-threads=1` 39 passed；`cargo check --bin qio --lib` exit 0
- 文档：`python scripts/check_docs.py` 通过
- 第三方声明：`python scripts/licenses/check_third_party.py` 通过
- 发布脚本：`pytest scripts/tests` 35 passed；`release_gate.py --selftest` PASS
- 未跑：真实厂商、真实证书签名、Windows 安装版真机矩阵、完整 Tauri/NSIS 正式构建、CI

## CI 边界

基线 `.github/workflows/ci.yml` 的 push 分支过滤包含 `!fix/pm-*`，本分支 `fix/pm-qio035-regressions` 不自动触发完整矩阵；`targeted-verify.yml` 仅 `workflow_dispatch`。推送使用一次显式 refspec，最终提交带 `[skip ci]`；未修改任何工作流。推送后以只读方式按分支/SHA 查询 Actions，结果见最终交付说明。
