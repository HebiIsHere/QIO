# 第三阶段 A 收尾：星球展开卸载泄漏与 Windows 复验

日期：2026-12-16。基线 B=`4bc9d0e3107b07ac048137f733b5e3b7d21bd454`，第一轮交付 S=`fd75a29ecc1602e975c10221f653f140c101a439`，本轮最终受测生产代码 T=`c9cd5f842633fcc1dcca2fcf5b8bffbba009526c`。

## F-01 修复

展开过程中切页的残留不是 OrbitControls 文档监听器，而是 PlanetView 的递归 rAF 回调：`revealRamp`/`trackRingWidth` 未在卸载时取消，旧回调继续调用 `planet.setReveal()`；`usePlanetScene` 的 `requestFrame/startLoop/animate` 没有 disposed 守卫，释放后重新启动渲染循环，`animate()` 在 renderer 为空时仍每帧调度自身，永久持有旧组件闭包与 DOM。

修复：新增 `frontend/src/planet/planetAnimationScope.ts`，统一登记可取消的 rAF、定时器和等待 Promise；`PlanetView.vue` 的展开/收起/球态跟随/预挂载动画改走该作用域，`onBeforeUnmount` 释放，跨 await 续行检查 `isAlive(epoch)`/disposed。`usePlanetScene.ts` 增加 disposed/retired 守卫，保存注册时的实际 canvas 用于解绑，显式释放场景 geometry/material/texture；手动 dispose 后仍允许 init，组件作用域永久释放后禁止 init。

实测：S 纯坐标 mid_expand 5 次 DOM 430→1062、监听器 247→387，闲置不回落；T 同一脚本稳定 269 节点/213 监听器，堆快照 detached conversation=0、detached planet=0。新增 8 个回归测试；S 上 3 个场景生命周期测试失败，T 上 8 个新增测试与相关定向套件 87/87 通过。

## F-06 归因

上一轮 60 分钟耐久脚本使用 Playwright Python `page.wait_for_selector`/`page.wait_for_function` 返回的 ElementHandle/JSHandle 但未显式 dispose，测试句柄在 DevTools console 保留旧 DOM。旧脚本 1 分钟 S 复现 GC 后 4847 节点/384 监听器/16.11 MiB，快照可见 DevTools console → 旧 planet-canvas → 旧 planet-view → 旧 conversation-workspace。改用只返回原始数字的 `page.evaluate` 轮询、坐标鼠标键盘输入、无未释放句柄的 `endurance_v2.py` 后，同一 S 构建 1 分钟 GC 后 2601 节点/290 监听器/14.45 MiB，快照 detached conversation=0、planet=0。F-06 旧数据归因于测试工具，不是产品泄漏。

## 性能与桌面复验

B/T 核心矩阵 S4–S8 每场景每版本 10 个有效样本（预热 1，B,T,T,B 交替），0 错误。S4 单卡拖动 2445.7→1122.0 ms（+54.1%）、分组拖动 2013.45→656.75 ms（+67.4%）；S5 单卡 10823.1→5315.1 ms（+50.9%）、分组 7563.6→2587.55 ms（+65.8%）；S6 单卡 4996.6→3007.0 ms（+39.8%）；S7 单卡 8243.45→4556.7 ms（+44.7%）；S8 单卡 14649.8→5984.9 ms（+59.1%）、分组 10899.75→3071.3 ms（+71.8%）。S4 zoom B→T −11.3% 是基线到 S 的差异；T/S 互动板代码相同，S/T S1/S5 交替复测无稳定 >10% 退化（S1 拖动 204.6→211.0 ms，S5 平移 2481.5→2455.75 ms、缩放 2204.35→2140.55 ms）。

Windows Tauri Release B/T 使用真实 `cargo build --release --features custom-protocol`、对应前端生产构建、同一 Python sidecar、同一 WebView2 Runtime/GPU/1200×800 DPR2 与隔离数据。B/T 均完成真实桌面 UI 场景（发送消息、互动板建卡/缩放/平移、设置、星球展开/旋转/收起），0 错误。B/T 互动板截图逐像素一致；启动/回复/设置/星球差异仅来自时间戳/动态旋转。CUA `getApp` 在本会话对 Tauri 窗口超时，桌面操作使用 WebView2 CDP 与 Windows 屏幕捕获完成。

## 证据位置

完整报告、HTML 可视化报告、原始数据、脚本、截图、堆快照与 ZIP 位于 `D:\qio-dev\QIO_Phase3A_Closeout\`。仓库内只提交脚本/摘要/文档，不提交堆快照、构建产物、测试数据库或截图。
