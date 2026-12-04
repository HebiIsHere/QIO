# QIO 0.3.5 → 0.3.6 移植：#14 卸载控制流（2026-12-04）

- 源提交：`934f9c98`（失败分支显式标签）+ `8ffc0c03`（nsExec 两项语义），最终分支 `a3061e97`。
- 候选分支：`fix/qio036-port-uninstall-flow-20261204`；基线 `ac709dc5`（0.3.6 main）。
- 移植范围：`frontend/src-tauri/nsis/qio-ownership.nsh`、`installer-hooks.nsh` 的 nsExec 弹栈与控制流；归属记录迁移（`--forget-installation`、用户目录记录）**未包含**，按提示词另做。

## 修正内容

- `nsExec::ExecToStack` 只压两项：先 Pop 退出状态，再 Pop 输出。旧代码 Pop 三次，把 JSON 输出当退出码与 `"0"` 比较，永不相等。
- `--check-only`：`StrCmp $9 "0"` 判定本实例壳是否在跑。
- `--close-installation`：`StrCmp $6 "0" ok failed`；相等走显式 `ok` 标签 → `Goto continue`（回到卸载段继续删），非 0 仍走原静默/交互失败 `Abort`。
- `installer-hooks.nsh` 的 `--close-installation` 同样只 Pop 两项，`DetailPrint` 打印输出与 `exit=` 状态。

## 验证

- `python -m pytest scripts/tests/test_nsis_ownership_flow.py -q` → **22 passed**（check/close 成功、3/error/timeout 失败、取消、被动模式、栈配平、标签合法、模板补丁）。
- **NSIS 编译**：`python scripts/build_nsis_with_patch.py -- npm run tauri build -- --bundles nsis --config unsigned.json` → exit 0；`status=patched`、`compiled_artifact_has_guard=true`；产物 `QIO_0.3.6_x64-setup.exe`（未签名测试产物，86,087,060 字节）。
- **Windows 静默卸载（应用运行中）**：安装到 `D:\QIO-r25-14a`，启动壳后 `uninstall.exe /S` → 退出码 0，2s 内目录删除，qio 进程消失，未走失败 Abort。
- **Windows 交互卸载（应用运行中）**：`D:\QIO-r25-14b`，启动壳后运行卸载器 → 点「Uninstall」后完成页显示成功，应用进程关闭、目录删除。
- **其他安装实例**：`D:\QIO-r25-14c` 与 `D:\QIO-r25-14d` 同时安装，启动 D 后静默卸载 C → C 目录删除、D 进程仍存活；随后卸载 D 正常。

## 未验证 / 边界

- 真实安装包里 `NSIS_HOOK_PREUNINSTALL` 先于 `QIO_CloseMainExeIfOwned` 执行，钩子的 `--close-installation` 会先把应用收掉；因此守卫的**交互确认框**在真实安装包中未被触发（控制流正确性由 22 项测试覆盖）。
- 取消分支、close 返回非 0 的失败分支未在真实安装包中触发（需要伪造助手退出码）；仅在测试解释器中覆盖。
- 22 项控制流测试中的模板级检查使用最小 Tauri 形状模板，不等同于本次真实生成的 installer.nsi 全文。
- 未签名测试产物：没有更新签名/哈希/清单；版本号、标签、Release、OSS 未动。
