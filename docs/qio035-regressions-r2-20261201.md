# QIO 0.3.5 验收返修第二轮（#3 / #5 / #11 / #12 / #14）

> 2026-12-01 第三轮返修（#12/#14）见 [qio035-regressions-r3-20261201.md](qio035-regressions-r3-20261201.md)。

- 开工基线：`origin/fix/pm-qio035-regressions` = `42a8534b3ec6672801e56771180e8a1e9991b71f`（fetch 核对，远端无前进）
- 修复分支：`fix/pm-qio035-regressions`
- 最终受测 SHA：见本轮交付报告（推送后记录）
- 五组独立 worktree / 本地分支；主智能体合并、定向回归、快进推送
- 未 push main、未创建 PR、未打标签、未修改工作流、未派发/重跑任何 CI

## 五组提交

| 项 | 分支 | 提交 |
|---|---|---|
| #12 关闭事件迟到/覆盖新请求 | `fix/pm-qio035-r2-12` | `9977bb11` |
| #11 正式发布检查放行验签不完整产物 | `fix/pm-qio035-r2-11` | `651f4d90` |
| #14 卸载助手成功后 NSIS 仍失败 | `fix/pm-qio035-r2-14` | `934f9c98` |
| #5 搜索打开时外部定位找不到添加入口 | `fix/pm-qio035-r2-05` | `925694b3` |
| #3 默认话题有历史仍判空库 | `fix/pm-qio035-r2-03` | `88b2776a` |

## 逐项结果

### #12 迟到的关闭事件重新弹框 / 覆盖新请求

- 改动：`frontend/src/components/WindowChrome.vue`、`src/components/__tests__/pm035-window-chrome-close-id.test.ts`
- 行为：`onShellCloseRequested()` 先 await `ackCloseRequest`，只有壳 `accepted=true`（或旧壳无 ID 兼容路径）才写当前 ID / 开框 / 聚焦；`accepted=false` 的迟到事件不改变任何界面状态。新增有界墓碑（32）与 `latestCloseRequestId`：已取消/作答 ID 的 ACK 晚到即使 accepted=true 也不复活；不同旧 ID 的 ACK 不覆盖新请求。`cancelAsk()` 在 await 前记墓碑，只有当前 ID 未变且壳接受才关框；壳拒绝并指向另一等待请求时保留/聚焦该入口。
- 验证：修复前新增用例 3 failed / 10 passed；修复后目标文件 **13 passed**；相邻 WindowChrome 等 4 文件 **54 passed**；`vue-tsc` exit 0。日志见 `D:/qio-dev/r21-evidence/12/`。
- 待验：Windows 安装版连续 X / Alt+F4 / 1.8 秒兜底未复验；ACK IPC 失败返回 null 的降级路径无真机证据。

### #11 正式发布检查会放行验签不完整产物

- 改动：`scripts/release_gate.py`、`scripts/publish_release.ps1`、`scripts/tests/test_release_gate_signing.py`、`scripts/tests/test_publish_release_formal.py`、`docs/release-code-signing-035.md`
- 行为：正式包必需 `qio.exe` / `qio-backend.exe` / `qio-uninstall-helper.exe`，用 7-Zip 从**候选安装包内部**解到临时目录后逐个验签；安装器本身也验。`--formal`（与 `--synthetic-fixture` 互斥）下缺文件、解不开（含没有 7-Zip）、缺 signtool、任一签名不可信一律 FAIL。`publish_release.ps1` 在 `gh release create` 前调用 `--formal --installer $exe`，失败立即 throw。保留最终字节 updater `.sig` / latest / SHA 顺序。
- 验证：`pytest scripts/tests` 65 passed；gate selftest 14 个反例 PASS；原复现「构建目录只剩签名 sidecar」基线 PASS、修复后 FAIL；测试覆盖包内缺一个/只有 sidecar/缺 signtool/缺 7z/单 payload 失败/构建目录已签但包内未签/完整 formal 通过/发布脚本失败止于闸门。
- 真实候选包：`QIO_7Z` 指向本机 7z.exe，对 `D:/qio-dev/dist/QIO_0.3.5_x64-setup.exe` 真实解包 5.1 秒，三个 payload 均提取成功且 PE 证书目录 offset=0,size=0；`release_gate.py --formal --no-history` exit 1，`authenticode.installer` / `authenticode.payloads` FAIL，而 updater `.sig` 与 latest 签名对最终字节 PASS。日志 `D:/qio-dev/r21-evidence/11/real-candidate-*.txt`。
- 待验：真实 Windows 发布者证书/签名服务、时间戳/SmartScreen、正式签名后的完整候选包全绿、旧版→新版覆盖升级、应用内更新下载；本机未产出重新签名包。

### #14 卸载助手成功关闭进程，NSIS 仍进入失败分支

- 改动：`frontend/src-tauri/nsis/qio-ownership.nsh`、`scripts/tests/test_nsis_ownership_flow.py`
- 行为：`StrCmp $5 "0" qio_main_ok_<UID> qio_main_failed_<UID>`，成功显式跳 `qio_main_ok` → `Goto qio_main_continue`，在宏末尾回到卸载段继续；非零保留静默/交互失败 Abort；取消保留 `Abort $R1`；check-only 非 0 保留 skip。两次 `ExecToStack` 各 Pop 三次，退出码 `$8` / `$5` 未变；安装路径/PID/启动时间/归属校验未改。
- 验证：新增 NSIS 子集解释器 + 跳转表模型 **14 passed**；覆盖 `$5=0` 继续、静默非 0 Abort、交互非 0 `Abort $R3`、IDCANCEL `Abort $R1`、无实例 continue、被动模式仍收进程、两处 Pop 配对、成功标签在失败标签前且无 Abort；`patch_nsis_template` 模板级检查 PASS；`scripts/tests` 合计 65 passed。证据 `D:/qio-dev/r21-evidence/14/`。
- 待验：无 makensis，未编译新安装包；Windows 安装版「应用运行中交互/静默卸载」未实测；`nsExec::ExecToStack` 弹栈顺序按仓库约定建模。

### #5 设置搜索打开时「打开凭据设置」找不到添加入口

- 改动：`frontend/src/views/SettingsView.vue`、`src/views/settings/__tests__/r20-b-settings-reveal.test.ts`、`settingsTestUtils.ts`
- 行为：`applyReveal()` 先 `exitSearchForReveal()`（收起搜索、跳过延后的 scrollTop 恢复），再切目标栏目；`waitForRevealTarget()` 逐级检查目标与祖先 `display:none`，不可见不滚动/不高亮/不报成功；组件卸载立即放弃等待。保留 `models.key.create`、token、首进/已打开、返回原互动板面。
- 验证：基线新用例 3 failed / 4 passed；修复后 `r20-b-settings-reveal.test.ts` + `settings-search.test.ts` 23 passed ×3 + 提交后复跑；相邻 15 文件 154 passed；`vue-tsc` exit 0。证据 `D:/qio-dev/r21-evidence/05/`。
- 待验：未做真实浏览器像素截图；可见性只判 `display:none`，不覆盖 visibility/零尺寸/opacity。

### #3 默认话题已有历史，仍可能被判为空库

- 改动：`backend/src/agent/services/onboarding.py`、`backend/tests/test_onboarding_has_content.py`
- 行为：`_has_content()` 对 `origin=system_default` 的话题也先查 `_topic_has_provable_history()`（片段/消息/anchor/知识关联/图关联/板面），有历史即判已有内容；只有初始化空话题/空用户根/占位仍按空库。用户话题、done、可用模型规则与 `status()/submit()/complete()` 复用不变；只读、不改节点、无迁移。
- 验证：新增「system_default + 真实片段 → true（且无模型）」与「system_default + 只有占位 → false」；基线复现 1 failed / 13 passed；修复后三件套 31 passed、相邻 onboarding 14 passed。证据 `D:/qio-dev/r21-evidence/03/`。
- 待验：未用真实 0.3.5 用户库演练；前端引导展示未单独截图。

## 集成检查（主智能体，受测集成树）

| 命令 | 结果 |
|---|---|
| `pytest scripts/tests -q` | **65 passed** |
| `release_gate.py --selftest` | **PASS**（14 个反例，含包内缺 payload / 包内未签） |
| `pytest backend/tests/test_release_gate_history.py -q` | **7 passed** |
| `pytest backend/tests/test_onboarding_*.py -q` | **45 passed** |
| `npx vitest run pm035-window-chrome-close-id / r20-b-settings-reveal / settings-search / pm035-chrome-layout / uf-window-chrome-close / WindowChrome` | **77 passed / 6 files** |
| `npx vue-tsc --noEmit` | exit 0 |
| `release_gate.py --formal` 对现有 0.3.5 包（真实 7-Zip 解包） | exit 1；三个 payload + 安装器 Authenticode FAIL；updater `.sig` / latest 对最终字节 PASS |

## 本轮未验证 / 真机边界

- **真实证书签名**：没有可用的 Windows 发布者证书/签名服务授权，未签出正式包；真实 Authenticode 信任链、时间戳、SmartScreen、正式签名候选包的 `--formal` 全绿均 UNVERIFIED。
- **原生重复关闭**：未在 Windows 安装版复验连续 X / Alt+F4 / 超过 1.8 秒；本轮只做前端协议单测。
- **运行中卸载**：本机没有 makensis，未编译/安装新候选包，未执行「QIO 运行中交互/静默卸载」；只做了 NSIS 控制流模型与模板级检查。
- **7-Zip 查找**：只实测 `QIO_7Z` 显式路径与真实 NSIS 解包；PATH / 常见安装位置未实测。
- 未跑全量后端/前端/Rust；未做真实厂商模型、安装版 GUI、覆盖升级、应用内更新。

## 零 CI

基线 `.github/workflows/ci.yml` 的 push 过滤含 `!fix/pm-*`，本分支仍被排除；`targeted-verify.yml` 仅手动触发。最终提交带 `[skip ci]`；推送后按分支与 SHA 只读查询 Actions，结果 0 条。未创建 PR、未派发/重跑、未推标签、未发布、未强推。
