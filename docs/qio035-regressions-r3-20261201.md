# QIO 0.3.5 验收返修第三轮（#12 / #14）

- 开工基线：`origin/fix/pm-qio035-regressions` = `a403f5c043085bbcd796fc24964c5a9e9409f0aa`（fetch 核对）
- 修复分支：`fix/pm-qio035-regressions`
- 最终受测 SHA：见本轮交付报告（推送后记录）
- 未 push main、未创建 PR、未打标签、未修改工作流、未派发/重跑任何 CI

## 两组提交

| 项 | 分支 | 提交 |
|---|---|---|
| #12 迟到的旧关闭事件吞掉新请求 | `fix/pm-qio035-r3-12` | `b4145b3e` |
| #14 运行中卸载跳过关闭主进程 | `fix/pm-qio035-r3-14` | `8ffc0c03` |

## #12 迟到的旧关闭事件会吞掉有效的新请求

- 代码位置：`frontend/src/components/WindowChrome.vue` 的 `onShellCloseRequested()`；
  测试 `frontend/src/components/__tests__/pm035-window-chrome-close-id.test.ts`。
- 根因：旧实现按**到达顺序**写 `latestCloseRequestId`。壳端旧请求 `4242-1` 已超时但事件仍在路上；
  新请求 `4242-2` 先到并 ACK，旧事件随后到又把 latest 改成 `4242-1`；壳接受 `4242-2` 的有效回执
  因 latest 不匹配被丢弃，壳已把 `4242-2` 标成 dialog-shown、停止 1.8 秒兜底 → 新请求被吞。
- 修复：解析 `<进程 PID>-<递增序号>`，同一前缀按**数值序号**记录只增不减的最高代次
  （`highestCloseRequest`）；低代次事件仍 ACK，但不覆盖最高代次、不改 `currentCloseRequestId`、
  不弹框、不抢焦点。ACK 返回后重新校验：未结束 → 仍是最高代次 → `accepted === true` →
  `result.request_id === requestId`，全部通过才更新当前 ID / 开框 / 聚焦。最高代次被拒绝时
  不回退到低代次，也不清排序状态；同 ID 重复仍每次 ACK、最多一个框；无 ID 旧壳路径不参与代次。
- 基线红：新用例 **3 failed / 14 passed**（有效回执被丢弃、9→10 字符串排序、拒绝后回退补框）。
- 修复后：`pm035-window-chrome-close-id.test.ts` **17 passed**；关闭 ID + 相邻 WindowChrome
  / 布局 / 原生外框 5 文件 **61 passed**；`vue-tsc` exit 0。
- 未验证：未在真实 Tauri 壳回放事件/IPC 时序；不同前缀=壳重启按最新为推断；未跑全量。

## #14 运行中卸载跳过关闭主进程

- 代码位置：`frontend/src-tauri/nsis/qio-ownership.nsh` 的 `QIO_CloseMainExeIfOwned`；
  `frontend/src-tauri/nsis/installer-hooks.nsh` 的 `NSIS_HOOK_PREUNINSTALL`；测试
  `scripts/tests/test_nsis_ownership_flow.py`。
- 根因：`nsExec::ExecToStack` 只压两项：第一次 Pop 是退出状态（0 / 3 / `error` / `timeout`），
  第二次是捕获输出。旧代码两处各 Pop 三次，把 JSON 输出放进退出码寄存器，再用它和 `"0"` 比较：
  check 永远不相等 → 跳过 `--close-installation`；close 永远不相等 → Abort。
- 修复：check-only 改为 `Pop $9`（状态）/ `Pop $8`（输出），用 `$9` 比较；close 改为
  `Pop $6`（状态）/ `Pop $5`（输出），用 `$6` 比较。保留成功显式跳转：check 0 进入确认/关闭，
  close 0 跳到继续卸载；close 非 0 / `error` / `timeout` 走失败；IDCANCEL 仍 Abort；
  check 未确认仍 skip。`installer-hooks.nsh` 的 close / forget 也改为两次 Pop，DetailPrint
  打印真实退出状态与输出。安装路径、PID、启动时间、归属校验未改。
- 基线红：按真实两项格式的新测试 **18 failed / 4 passed**（栈为空、Pop 多于压栈等）。
- 修复后：`test_nsis_ownership_flow.py` **22 passed**；+ build_installer 静态契约 **26 passed**。
- 未验证：本机无 makensis，未编译/安装候选包；Windows 实机「QIO 运行中交互卸载 / 静默卸载」
  **UNVERIFIED**；nsExec 两项语义按 NSIS 官方文档与仓库同款调用建模，未在 makensis 产物上观测。

## 主智能体集成检查（受测树）

| 检查 | 结果 |
|---|---|
| `npx vitest run pm035-window-chrome-close-id / pm035-chrome-layout / WindowChrome / uf-window-chrome-close / windowFrameChrome` | **61 passed / 5 files** |
| `pytest scripts/tests/test_nsis_ownership_flow.py scripts/tests/test_build_installer_contract.py` | **26 passed** |
| `npx vue-tsc --noEmit` | exit 0 |
| `git diff --check` | 干净 |

## 零 CI

基线 `.github/workflows/ci.yml` 的 push 过滤含 `!fix/pm-*`；`targeted-verify.yml` 仅手动触发。
最终提交带 `[skip ci]`，未创建 PR、未派发/重跑、未推标签、未发布、未强推。推送后按分支与
SHA 只读查询 Actions，结果见本轮交付报告。
