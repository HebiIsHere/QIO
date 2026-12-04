# QIO 0.3.6：#14 第二轮 —— 交互卸载在关闭实例前确认（2026-12-05）

- 分支：`fix/qio036-uninstall-confirm-20261205`；基线 `origin/main` = `0b1aacef`（PR #8 合入后的 0.3.6 main）。
- 独立工作树：`D:\qio-dev\r26-uninstall`（未动 `D:\qio-dev\qio` 与其它工作树；本轮未 push、未触发 CI）。
- 改动：`frontend/src-tauri/nsis/installer-hooks.nsh` 的 `NSIS_HOOK_PREUNINSTALL`，
  `scripts/tests/test_nsis_ownership_flow.py` 的控制流测试。**未**动版本号、标签、签名、发布产物。

## 缺陷（已确认）

Tauri 生成的 `Section Uninstall` 顺序是固定的（2026-12-04 生成模板逐行核对）：

    !insertmacro NSIS_HOOK_PREUNINSTALL      ; 钩子先跑
    !insertmacro QIO_CloseMainExeIfOwned     ; 构建期补丁换进去的所有权守卫
    ; Delete the app directory …              ; 才开始删文件

旧钩子第一件事就是 `qio-uninstall-helper --close-installation`，静默把目标实例收掉；
等守卫执行时 `--check-only` 已经找不到活着的实例（返回 3），走 skip 分支 ——
真实安装包里那句 `MessageBox MB_OKCANCEL` **从未出现过**（上一轮的
`docs/qio036-port-uninstall-20261204.md` 已在「未验证 / 边界」里如实记过这一点）。

## 修法

把交互确认前移到钩子里、前移到**任何关闭动作之前**（守卫、模板补丁机制原样保留）：

1. `--check-only`（只读，一个进程都不碰）：非 0（没在跑 / 无法确认 / 助手缺失）→
   不弹框、什么都不做，继续卸载。**绝不**回退成按可执行文件名杀。
2. 在跑 → 交互卸载先弹 `MB_OKCANCEL`「QIO 正在运行，是否关闭并继续卸载？」。
   取消 → `Abort`，**一次 close 都不调**（实例继续运行、安装文件全部保留）。
   静默（`/S`）与被动模式（`/P`）没有交互界面：不弹框，直接进关闭分支。
3. `--close-installation --allow-main-exe`（与守卫同一套所有权规则；只带
   `--install-dir "$INSTDIR"`，同一安装目录的其它实例按 helper 既有规则一并收，
   别的安装目录一个都不碰）：0 → 继续卸载；非 0 / `error` / `timeout` → 显示原因并
   `Abort`（此时一个文件都还没删，安装文件原样保留）。静默失败同样 `Abort`，
   原因经 `AttachConsole` + `FileWrite` 写进控制台。
4. 正常路径上实例这里已经收干净，守卫的 check 返回 3 → 走它的 skip 分支：
   同一次卸载**只有一个确认框**，不会重复询问、也不会重复关闭。

`nsExec::ExecToStack` 的两项弹栈契约保持不变：check 用 `$9`/`$8`，close 用 `$6`/`$5`。

## 顺带核对到的事实（影响文案写法）

`$R1`/`$R2`/`$R3` 是模板 `utils.nsh` 的 `CheckIfAppIsRunning` 宏填的，而那一处调用
已经被构建期补丁替换成守卫；`un.onInit` 里没有任何地方初始化它们 —— 所以守卫在真实
安装包里拿到的这三个寄存器是**空串**（确认框会没有文字）。本轮钩子的文案因此用编译期
`!define` 字面量，不复用这三个寄存器；守卫本身本轮未改动。

## 验证

- `python -m pytest scripts/tests/test_nsis_ownership_flow.py -q` → 全绿（基线 22 项 → 本轮 42 项）。
- `python -m pytest scripts/tests -q` → 全绿（`scripts/tests` 目前只有这一个测试文件）。
- 变异验证（改坏实现确认测试会红，然后原样恢复）：
  取消按钮指向 close / `StrCmp $6 "0" 0 failed`（原始 #14 缺陷）/ 删掉 `IfSilent` 短路，
  分别只让对应用例失败；恢复后重新全绿。
- `cargo test --bin qio-uninstall-helper`（`CARGO_TARGET_DIR=D:\qio-dev\_cargo-target-r23`，
  占位资源）→ 2 passed / 0 failed，exit 0。帮助程序本次未改动，这是回归确认。
- 模板级：用最小 Tauri 形状模板验证补丁后顺序仍是「钩子 → 守卫 → 删文件」。

## 真实安装包验收（2026-12-05）

用 `build_nsis_with_patch.py` 在 `r26-uninstall` 上真实编译 NSIS
（`status=patched`、`installer_nsi_has_guard_call=true`、构建 exit 0），产物
`QIO_0.3.6_x64-setup-u14.exe`（75,405,941 字节，SHA256
`0186ab7b50f3c133cecc38b7fb151ebf8e5d750394523e5fe03ef7ade3a456c6`），
静默安装到 `D:\qio-dev\_u14-install`。生成模板里顺序确认为
`NSIS_HOOK_PREUNINSTALL`（759 行）在 `QIO_CloseMainExeIfOwned`（762 行）之前。

| 场景 | 操作 | 结果 |
|---|---|---|
| 交互卸载先确认 | 应用运行中，运行 uninstall.exe → 首页 Uninstall | 出现「QIO 正在运行，是否关闭并继续卸载？」+ 确定/取消；UIA 读到的中文文案完整 |
| 取消 | 在确认框点取消 | 卸载器退出；qio.exe 仍运行；qio.exe/qio-backend.exe/两份 lease 全部保留 |
| 确定成功 | 重新卸载并点确定 | 应用关闭（helper 在 8s 内收掉，必要时按 pid 兜底），安装目录删除 |
| 关闭失败 | 把 helper 换成 check=0 / close=3 的替身，点确定 | 出现「无法关闭 QIO，卸载已停止（安装文件已保留）」+ 诊断 JSON、exit=3；点确定后卸载器退出；应用仍运行、安装文件全部保留 |
| 静默卸载 | 应用运行中执行 `uninstall.exe /S` | 不弹框；应用关闭；已登记的安装文件删除（目录里只剩测试时额外放的 helper.real.exe） |
| 另一实例持续运行 | 同时安装 C/D 两份，启动 D，静默卸载 C | C 删除；D 的 qio.exe 与 sidecar.lease.* 原样保留 |

验收后已移除测试安装目录与临时替身。

## 仍未验证 / 风险（诚实边界）

- 没有做**提权卸载**、只读安装目录、旧归属记录恢复与 PID 复用矩阵 —— 那些属于
  #14「进程归属记录迁移」批次，不在本轮的 NSIS 接线范围。
- 关闭失败的交互提示用裸 `Abort`（原因已在前一个 `MessageBox` 里说清），
  与守卫的 `Abort $R3` 写法不同 —— 守卫本轮按要求未改。
- 中文文案确实在本次真实产物中正常显示；但未覆盖非中文 Windows 语言/字体回退。
