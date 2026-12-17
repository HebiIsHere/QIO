# Phase 3B Closeout — R4 测试修改说明表与证据（Agent D）

基线 S：`50278e5b69d0ca56e035ae296d02fbb998797732`。修复提交：`cfca5ed59f4f06b5d4c66a3f3362152f9a807df9`（已由 Lead 集成）。
本表逐文件/逐用例记录：原始测试目的、原始失败原因、生产代码是否存在缺陷、是否属于测试契约错误、修改后保留了哪些行为检查。**生产代码零改动**；仅修改 3 个测试文件。
未删除失败用例、未 skip 任何用例、未降低断言精度、未提高 Node 堆上限；禁止的 `NODE_OPTIONS=--max-old-space-size` 未使用（复现时显式 `NODE_OPTIONS=''`）。

## 1. 已在 S 实际复现的失败（原始证据见本地 `D:\qio-dev\_logs\p3b-closeout-d\S-*.log`，摘录见 `r4-evidence-excerpts.md`）

| # | 文件 / 用例 | S 上实际结果 |
|---|---|---|
| 1 | `phase3b-a-renderPlan.test.ts` › `createBoardRenderPlan creates independent empty sets with overrides`（line 58） | FAIL：`TypeError: BoardRenderPlan sets are read-only`（renderPlan.ts readonlySet deny） |
| 2 | `phase3b-a-renderPlan.test.ts` › `returns independent Sets: caller mutations and caller inputs never change tracked state`（line 443） | FAIL：`TypeError: BoardRenderPlan sets are read-only` |
| 3 | `phase3b-e-composables.test.ts` 整个文件（S 原版） | worker `FATAL ERROR: JavaScript heap out of memory`（约 27–29s，`Worker exited unexpectedly`，无测试完成）。逐用例过滤原版 S 测试时又单独复现： |
| 3a | ↳ `依赖变化同步反映…`（原 line 37/38，`gb` 贴边期望） | FAIL：`expected true to be false`（OOM 修复前该文件无法跑完；过滤运行可见） |
| 3b | ↳ `scope 自动清理：scope.stop 后依赖变化不再触发更新`（原 line 78） | FAIL：`expected { visibleCardIds: Set{}, …(6) } to be { …(7) }`（dispose 后生产清空，旧测试期望保持最后计划） |
| 3c | ↳ `初次挂载量一次…ResizeObserver…`（原 line 143） | FAIL：`expected [ { clientWidth: 800, …(2) } ] to include { clientWidth: 800, …(2) }`（observed 中是响应式代理，不是 `h.el`） |
| 3d | ↳ `visibilitychange 仅 visible 才排；DPR matchMedia change 排…`（原 line 177） | `FATAL ERROR: … JavaScript heap out of memory`（DPR 事件 live Set 遍历无限新增监听） |
| 3e | ↳ 原 `refresh 同步重测…` | 过滤运行单独 PASS（该用例不触发 dispose 后保持值/DPR/RO 断言） |
| 4 | `phase3b-e-culling-plan.test.ts` 两处 `try { (set as Set).add/delete(...) } catch {}` | S 上 PASS（因为 try/catch 吞掉了只读抛错，未能严格验证只读保护是正式契约） |

S 基线完整运行的原始结果摘录：
```
phase3b-a-renderPlan.test.ts  → Test Files 1 failed (1); Tests 2 failed | 17 passed (19); Duration 2.37s
phase3b-e-composables.test.ts → FATAL ERROR: Ineffective mark-compacts near heap limit Allocation failed - JavaScript heap out of memory
                               → Worker exited unexpectedly; Test Files (1); Tests (6); Duration 29.41s
```

## 2. 修改说明表（按 R4 小节）

### R4-1 只读集合契约不一致（`phase3b-a-renderPlan.test.ts`、`phase3b-e-culling-plan.test.ts`）

| 项 | 说明 |
|---|---|
| 原始测试目的 | 验证 `createBoardRenderPlan` 返回独立集合（不共享、不污染模板/外部输入）；验证 tracker 每次 update 返回独立集合，调用方修改返回集合或修改外部输入不改变 tracker 状态/后续计算。 |
| 原始失败原因 | 测试假设返回集合是普通可变 `Set`：`(a.visibleCardIds as Set).add("x")` 期望成功并返回自身；tracker 用例 `expect((set as Set).add("hacker")).toBe(set)` 期望成功。但 S 生产 `renderPlan.ts` 的 `readonlySet()` 已用 `Object.defineProperties(set,{add/delete/clear: deny})` 冻结为运行时只读（抛 `TypeError("BoardRenderPlan sets are read-only")`），`instanceof Set` 仍为 true。 |
| 生产代码是否存在缺陷 | 否。只读保护是冻结契约 §renderPlan“返回 Set 不让调用方修改内部状态”的正式实现；BoardCanvas 只读取/迭代计划，不 mutate；生产只读保护不得移除。 |
| 是否属于测试契约错误 | 是（旧测试按普通可变副本断言，与冻结只读契约冲突）。 |
| 修改内容 | `createBoardRenderPlan` 用例：7 个集合逐个 `expect(()=>set.add/delete/clear()).toThrow(TypeError)`；验证篡改后集合仍空/原内容不变、7 个集合互不共享、`a` 与 `b` 不共享、overrides 拷贝（不与输入同对象，输入 `add('late')` 后旧计划不变）；强调生产仍 `instanceof Set` 且只读。tracker 用例：7 个集合逐个显式 `toThrow(TypeError)`（add/delete/clear）；删除旧“mutating must be allowed”断言；保留并加强输入隔离（`linkIds.add('late')`/`pinned.add('late-pin')` 后旧计划 first 不变、新计划 fourth 拷贝当前输入；之后 `later/later-pin` 不入 fourth）、旧计划不被后续 update 回写、各次 update 的集合引用不复用、篡改旧计划不影响下一次计算（`fifth` 仍正确）、调用方原始输入不被反向污染。 |
| `phase3b-e-culling-plan.test.ts` | 原两处 `try { (leaked... ).add/delete(...) } catch { /* frozen 亦可 */ }` 把任意异常都吞掉；改为显式 `expect(()=>...add/delete/clear).toThrow(TypeError)`（对 `lightweightCardIds`/`visibleCardIds`/`fullCardIds`/`visibleLinkIds`/`visibleGroupIds`），并保留“篡改后 has 为 false/true、后续 update 正确”的检查。该文件其余 18 用例未改动。 |
| 修改后保留的行为检查 | 只读保护（TypeError、状态不变）、外部输入被改旧计划不受影响、返回集合不可篡改、不同计划/不同集合之间不共享可变状态、旧计划不影响下一次计算、不同 boardId 隔离与切板清历史（原有 boardId/switch 用例保留且全部通过）、tracker 内部 retention/hysteresis 等全部旧断言保留。 |

### R4-2 视口贴边判断不一致（`phase3b-e-composables.test.ts` 第一个用例的 gb 期望）

| 项 | 说明 |
|---|---|
| 原始测试目的 | 验证 `useBoardRenderPlan` 的 `plan.visibleGroupIds` 只含与实际视口正面积相交的分组；gb `{id:'gb', x:900,y:0,w:100,h:100}` 是“贴边”分组，期望 `visibleGroupIds.has('gb')===false`；同时 `bufferedGroupIds.has('gb')===true`（enter 160px 预留区）、`gfar` 均 false；验证 boardId 变化清空 tier 记忆、pinned/links 同步。 |
| 原始失败原因 | 用例设置 `view={scale:0.6,x:0,y:0}`、`size={w:900,h:600}`。`visibleWorldRect` 世界宽 = `size.w / scale = 900 / 0.6 = 1500`，gb 在 [900,1000] 完全落在世界可见范围 [0,1500] 内，所以生产返回 `visibleGroupIds.has('gb')===true` 是**正确**的。原测试把 CSS 宽度 900 误当成世界宽度；S 上因该文件先 OOM 未暴露，修 OOM 后暴露。 |
| 生产代码是否存在缺陷 | 否。`worldRectsIntersect` 已是正面积交集（`a.x < b.x+b.w && ...` 严格不等号），贴边对象 visible=false；`visibleWorldRect` 用 CSS 宽/scale 也是契约。 |
| 是否属于测试契约错误 | 是（测试几何设置与期望不匹配）。Lead 裁决：保留生产，改测试使可见世界宽=900。 |
| 修改内容 | 将第一个用例的 `size` 改为 `{w:540,h:360}`：世界可见宽 = 540/0.6 = 900；世界可见高 360/0.6=600。于是 gb [900,1000] 与可见世界 [0,900]×[0,600] 仅边缘接触，正面积交集 false → `visibleGroupIds.has('gb')===false` 恢复原意；gb 仍在 enter 160 CSS px（160/0.6≈266.7 世界px）预留区 → `bufferedGroupIds.has('gb')===true`。`gv` 仍 visible；`gfar` 不在 visible/buffered。 |
| 修改后保留的行为检查 | 原测试所有业务断言全部保留：依赖同步、scale 0.6→0.3→0.5 的 full/lite 滞回（初态 .6>=.45 full；.3<.45 lite；.5 带内保持 lite）、切板 b2→b1 清空 tier 初态 full、pinned far 进 buffered/full 但不 visible、links 更新同步、dispose 幂等（见 R4-3）、scope.stop（见 R4-3）。另在文件头注释写明 900 CSS/0.6=1500 世界的原委，避免再次误设。 |
| 边界口径统一 | 生产 `worldRectsIntersect`（正面积）与测试 `phase3b-e-culling-plan.test.ts` 已有 `overlaps` 参照一致；`visible`=正面积交集，`buffered`=enter 预留 + 旧 retained 在 exit 内 + pins，`full/lite` 只从 buffered 中按滞回决定，`pinnedCardIds` 单独保留，`visibleGroupIds` 仅实际视口交集；组挂载 (`bufferedGroupIds` / cullGroupsByViewport buffered) 与 actual visible 分离。R6 侧 `phase3b_e_expected.py` 已统一同为正面积 + retained 语义（见 R6 报告）。 |

### R4-3 dispose 后状态不一致（`phase3b-e-composables.test.ts` 第一用例结尾、scope 用例、新增补充用例）

| 项 | 说明 |
|---|---|
| 原始测试目的 | 验证 `useBoardRenderPlan` 手动 `dispose()` 幂等、后续依赖变化不再更新；验证 caller `effectScope().stop()` 自动清理后依赖变化不再触发更新。 |
| 原始失败原因 | 原 S 测试第一用例在 `api.dispose()` 后期望 `plan.value.fullCardIds.has('a')===true`（保持最后值）；scope 用例期望 `scope.stop()` 后 `api.plan.value === before`（保留最后计划）。但生产 `useBoardRenderPlan.ts` 的 dispose 主动清空：`plan.value = createBoardRenderPlan()`（全空且只读集合）、`bufferedGroups.value = new Set()`、`tracker.dispose()`、`retainedGroups` 清空、`stop()` 停止 watchEffect。因此旧测试契约与生产释放行为冲突（S 上 scope 用例实际报 `expected {visibleCardIds: Set{}, …(6)} to be {…(7)}`）。 |
| 生产代码是否存在缺陷 | 否。释放时清空引用/计划/缓冲组是正确生命周期行为（避免持有旧卡/旧组引用泄漏），board 变空后渲染集合也应清空。按任务书“建议保持生产代码释放行为，修改对应测试”。 |
| 是否属于测试契约错误 | 是（旧测试期望保留最后计划，与已冻结的释放语义不一致）。 |
| 修改内容 | (a) 第一用例：dispose 后断言 7 个 plan 集合 size 全 0、`bufferedGroupIds` size 0；保留旧快照 `firstPlan` 作不可变历史断言（不被清空回写）；`api.plan.value !== firstPlan`；随后改 view/依赖后 `api.plan.value === disposedPlan`（不重新产生新计划）且 full/visible 不恢复旧卡、`bufferedGroupIds` 仍空；再次 dispose 不抛；最后 scope.stop 安全。(b) scope 用例：改为 `scope.stop()` 后 `api.plan.value !== before`，7 个关键集合/缓冲组全空，旧 `before` 作为历史仍含 `a`；改 view 不重建计划不恢复卡。(c) 新增独立用例 `R4-3：手动 dispose 与 scope.stop 一致清空全部计划集合/缓冲组、不保留旧卡引用、重复释放不报错且后续不重建`：覆盖 7 集合、bufferedGroupIds、旧卡 `a`/`b`、`l1`/`g` 引用；手动 dispose 3 次 + scope.stop 2 次均安全；两个独立实例均清空且新依赖变化（cards/view/groups/pins/links 改）不产生新计划；旧 live 快照仍保持原值。 |
| 修改后保留的行为检查 | 原用例全部其余断言保留（初始/依赖同步/切板/滞回/pinned/links）；dispose 幂等强度提升为 3 次 + scope.stop 后重复；scope.stop 与手动 dispose 结果一致；旧快照不被更新回写；释放后无旧卡/旧组引用可读；后续依赖变化不重建计划。 |

### R4-4 模拟元素身份错误（`phase3b-e-composables.test.ts` 的 `useBoardViewportSize` 夹具）

| 项 | 说明 |
|---|---|
| 原始测试目的 | 验证 `useBoardViewportSize` 初次挂载即同步量一次并缓存 `size`/`rect`，`ResizeObserver` 观察真实目标元素；RO/window resize 通过 rAF 合并只量一次；refresh/scheduleMeasure/dispose 行为；换元素 ref 时观察目标切换、旧 RO disconnect。 |
| 原始失败原因 | 夹具用普通对象 `{clientWidth, clientHeight, getBoundingClientRect}` 冒充 HTMLElement，并放入 `ref(el)`；Vue 对普通对象做响应式代理，`element.value` 是 Proxy，RO.observe 记录到 Proxy，`expect(ro.observed).toContain(h.el)` 比较原始对象失败（实际报错 `expected [ { clientWidth: 800, …(2) } ] to include { clientWidth: 800, …(2) }`）。 |
| 生产代码是否存在缺陷 | 否。真实 Vue 模板/组件中 ref 持真实 DOM 元素（Vue 不会把 DOM 节点代理，identity 保持）；生产 `useBoardViewportSize` 的 observe/measure/dispose 正确。 |
| 是否属于测试契约错误 | 是（测试夹具身份不等同真实 DOM 元素）。 |
| 修改内容 | 新增 `makeRealBoardElement()`：`document.createElement('div')` + `document.body.appendChild`，`Object.defineProperty(el,'clientWidth'/'clientHeight',{get})` 模拟尺寸，`el.getBoundingClientRect = vi.fn(...)` spy 模拟 bounds；仍用 `ref<HTMLElement|null>(el)`（不改为 `as unknown as HTMLElement`，未改 `markRaw`）。原普通对象 `el2` 也换为第二个真实 `div`。每个用例结束移除真实 DOM 节点。 |
| 修改后保留的行为检查 | `expect(h.el instanceof HTMLElement).toBe(true)`；RO `observed` 含且首项 `toBe(h.el)`（真实节点，不是 Proxy）；初始只量一次（rectSpy 计数 1）；RO + window resize 合并到 1 个 rAF（`pending` 1）、重复 window resize 快照分发不重入/不重复排队；flush 后 rectSpy 1 次；hidden 不排/visible 排；DPR 变化见 R4-5；换 el2 后 RO 新建且观察新节点、旧 RO `disconnected===1`；dispose 后 RO disconnect 1 次、window/visibility/DPR listeners 清零、无 pending rAF、迟到事件不排 rAF。未删除任何 RO 目标检查。 |

### R4-5 模拟 DPR 事件导致无限遍历（`phase3b-e-composables.test.ts` 的 `fakeWindow` 与 DPR 用例）

| 项 | 说明 |
|---|---|
| 原始测试目的 | 验证 DPR `matchMedia` change 触发重新测量；`window.resize`、`visibilitychange`、element ref 变化走 rAF 合并；wheel/scroll 不监听；dispose 清理所有监听器/Observer/rAF。 |
| 原始失败原因 | 旧夹具 `fakeWindow()` 中所有 `matchMedia(query)` 返回同一个 `mq` 对象、共用同一个 `mqListeners` Set；用例用 `h.w.mqListeners.forEach((fn)=>fn())` 直接 live 遍历。生产 `attachDpr()` 在旧查询的 change listener 回调里 `detachDpr()`（从同一个 Set 删除旧 listener）再 `attachDpr()`（向同一个 Set 添加新的 listener），对 live Set forEach 来说遍历期间新增元素会被继续访问 → 无限重入 → worker OOM（S 基线和原版过滤用例均复现）。另 window/document 模拟事件也是 live Set forEach，存在同类隐患。生产 listener 逻辑符合真实 `MediaQueryList` 对象身份（每个查询对象独立监听集合；旧查询 change 后重新按当前 DPR 挂新查询）。 |
| 生产代码是否存在缺陷 | 否。真实浏览器中旧 mq 与新 mq 是不同对象，移除旧监听/新增新监听不会无限；生产 `detachDpr/attachDpr` 是必要的 DPR 重挂逻辑。缺陷在测试夹具（共用 Set + 非快照遍历）。 |
| 是否属于测试契约错误 | 是（模拟对象未保持真实 MediaQueryList/EventTarget 的监听器身份与快照分发语义）。 |
| 修改内容 | (a) `fakeWindow()` 改为每次 `matchMedia(query)` `createQuery(query)` 返回独立对象，每对象独立 `listeners: Set`；`emit()` 用 `Array.from(q.listeners)` 快照分发并统计 `mqDispatches`。(b) window/doc 事件的 `emit(type)` 也用 `Array.from(listeners.get(type) ?? [])` 快照分发；原用例中直接 forEach 的调用改为 `h.w.emit('resize')` 等。(c) 原 `visibilitychange…` 用例：DPR 段改为验证旧 query 仅 1 个 listener、`devicePixelRatio=1.5` 后旧 query emit → 旧 listeners 0、新 query `(resolution: 1.5dppx)` 1 个 listener、分发次数 1、rAF 只多 1；随后 element ref 换真实 DOM 节点并验证 RO 切换。(d) 新增用例 `R4-5：连续 DPR 变化只保留一个有效 listener，不累积，dispose 后清零且没有未取消 rAF`：连续 6 次 DPR 1→1.25→1.5→1.75→2→1.25→1，每步旧 query 的 1 个 listener 触发后清零 + 新 query 1 个 listener + 只排 1 个 rAF（`pending===1`，flush 后 0）；累计 7 个查询但仅 1 个有 listener；`mqDispatches===6` 不无限触发；留 1 个 pending rAF 后 dispose → `pending===0`、`caf` 调用 1 次、所有 query listener 0、window resize listener 0；dispose 后 emit resize/旧 query emit 不再排 rAF（`raf` 调用数不变）。 |
| 修改后保留的行为检查 | 原用例全部行为断言保留：whell/scroll 不量、hidden 不排/visible 排、rAF 合并（多个通知同帧只量 1 次、flush 后 size/rect 更新）、RO 合并、refresh 同步丢弃排队帧、scheduleMeasure 幂等、dispose 幂等/RO disconnect/listener 清零/无迟到测量、量不到返回 0 不抛。另新增 `h.r.pending` 检查无未取消 rAF。 |

## 3. 复跑命令与结果（定向，非全量 Vitest）

```powershell
# 工作树 D:\qio-dev\worktrees\p3b-closeout-d\frontend ；node_modules 为 junction 未重装
.\node_modules\.bin\vitest.cmd run `
  src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts `
  src/interactive/render/__tests__/phase3b-e-culling-plan.test.ts `
  src/composables/__tests__/phase3b-e-composables.test.ts `
  src/composables/__tests__/phase3b-a-useBoardRenderPlan.test.ts `
  src/composables/__tests__/phase3b-d2-boardViewportSize.test.ts `
  --maxWorkers=2 --reporter=verbose
```

结果（提交 `cfca5ed5` 与集成树实测一致；本次为整理报告再做的最新一轮实测日志 `D-R4-final.log`）：

```
✓ src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts (19 tests)
✓ src/composables/__tests__/phase3b-a-useBoardRenderPlan.test.ts (11 tests)
✓ src/composables/__tests__/phase3b-d2-boardViewportSize.test.ts (9 tests)
✓ src/composables/__tests__/phase3b-e-composables.test.ts (8 tests)
✓ src/interactive/render/__tests__/phase3b-e-culling-plan.test.ts (20 tests)
Test Files  5 passed (5)
Tests  67 passed (67)
Duration  4.15s
```

另：`phase3b-e-composables.test.ts` 单独连续跑 3 次均 `8 passed (8)`，Duration 1.26–1.41s，无 OOM；S 原版整文件耗时 29.41s 后 OOM。Lead 集成树实测 R4 相关 47/47（其余相邻文件未改）。

## 4. 未改动/边界
- 未改生产 `renderPlan.ts` / `viewportCulling.ts` / `useBoardRenderPlan.ts` / `useBoardViewportSize.ts` / BoardCanvas 等任何生产文件。
- 其余已读基线相关测试文件（`phase3b-e-links-pins-wheel` 12/12、`phase3b-e-lod-painter` 16/16、`phase3b-e-attachments` 12/12、`phase3b-b2-painter` 11/11、`phase3b-b2-layer` 7/7、`phase3b-a-useBoardRenderPlan` 11/11、`phase3b-d2-boardViewportSize` 9/9 在 S 上均已 PASS）未修改；本次为最新复跑其中 3 个（a-useBoardRenderPlan、d2-boardViewportSize 加上 3 个受影响文件）合计 67。
- 未运行全量 Vitest、全量 pytest、完整 CI、付费模型、真实用户数据；未改 `.github/workflows`、依赖锁、后端、数据库/迁移、提示词等禁止项。
