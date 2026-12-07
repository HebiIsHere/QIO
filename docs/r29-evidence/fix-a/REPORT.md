# R29 修复轮 A：目标板展开空白（BoardTopicTransition）

- 工作目录：`D:\qio-dev\r29-fa`（独立 worktree，只在本 worktree 工作）
- 分支：`r29/fix-a-transition`（本地 commit，不 push）
- 基线：`68b24bf4`（= `origin/r29/integrate`，已确认问题在最新代码上仍存在）
- 改动范围：只改 `frontend/src/components/interactive/v2/BoardTopicTransition.vue` 与其组件测试；未改 InteractiveView、stores/session、events、后端。
- 模型声明：浏览器验收里唯一的模型是**本地假厂商**（scripts/e2e_fake_provider.py，不联网、无真实 Key）。审批、权威 ANCHOR、板面绑定、转场全部是真实后端 + 真实前端链路；用到假厂商的结论只证明「QIO 自己的链路对」。

## 1. 复现

真实链路（隔离端口：后端 8765 / Vite 5331 / 假厂商 8797；隔离数据 `D:\qio-dev\_fa-data`）：

1. 复制 E 的 `docs/r29-evidence/seed_data.py` 造真实数据（话题甲 5 张卡 / 话题乙 1 张卡），补充隔离环境必需的 onboarding 设置；
2. `serve.py` 起三件套；用真实 `POST /api/credentials` 把假厂商端点写成默认凭据（不改产品代码）；
3. 用真实 `POST /api/anchor` 把权威位置放到话题甲；
4. `POST /api/turns` 走假厂商脚本返回 `switch_topic(topic_id=话题乙)` → 后端产生**真实 topic_switch 待审批**；
5. 浏览器打开 `/#/interactive`，点「1审批」→ 话题申请（当前=甲，目标=乙）→ 点「转到并回答」；
6. 逐帧采 `getComputedStyle` / DOM / 截图。

修复前（基线 `68b24bf4`）真实浏览器结果：

- `expanding` 阶段 `.btt-target` 的 computed opacity 已经 >0.5，目标副本 DOM 里也有 `c_b1` 卡片，但截图整块空白；
- `.btt-target` 的 `getBoundingClientRect()` 是 **2×2**（只有 1px 边框）；
- 目标副本根节点带着 `visibility: hidden`（克隆自被 hideRealSource 隐藏的真实舞台根）；
- 整个覆盖层 `.btt` 的 computed visibility 也是 `hidden`（继承自被隐藏的舞台根，覆盖层就挂在 `[data-im="interactive-stage"]` 内部）；
- 动画结束、真实舞台恢复后，B 板（c_b1）才露出来 —— 与用户复现完全一致。

E 的独立验收报告（`docs/r29-evidence/REPORT.md` §2/§1.4）与截图 `screenshots/r29-05-transition-600ms.png`、`r29-05-transition-1900ms.png` 也记录了同一条：转场阶段整屏空白、目标层恒空。

## 2. 根因（四层，缺一层都会「DOM 里有、屏幕上看不见」）

1. **祖先隐藏**：`hideRealSource()` 给**真实舞台根节点**写 `style.visibility="hidden"`；覆盖层（`.btt`/旧板副本/星球/目标副本）是舞台的子节点，`visibility` 沿 DOM 继承 → 整段转场一起被隐藏。
2. **克隆继承隐藏**：展开阶段 `buildTargetClone()` 在舞台已被隐藏后 `cloneNode(true)`，把根节点的内联 `visibility:hidden` 原样复制进目标副本；`sanitizeClone()` 只清覆盖层/交互层/id/aria，不清 visibility → 副本根显式 hidden。
3. **容器零尺寸**：`.btt-target`（以及旧板副本的 `.btt-board-crop`）只有 transform，没有 left/top/width/height；内部宿主是 `position:absolute; inset:0`，撑不开父级 → 容器 0×0，`overflow:hidden` 把副本整块裁掉。所以即使 visibility 正常，目标板也「展开成空」。
4. **目标就绪与身份**：展开时克隆的是 sourceEl **当时**的内容；`targetReady` 只保证数据侧已绑定目标话题。如果真实舞台还没换成目标板就克隆，会把旧板当目标；没有核对时应当保留底纹兜底并如实降级。

## 3. 修复（只改 BoardTopicTransition.vue）

1. `.btt { visibility: visible }`：覆盖层显式重新可见，盖住被隐藏的真实舞台；真实板面仍保持 hidden，结束时统一还原。
2. `restoreCloneRootVisibility()`：`hideRealSource()` 之前保存根节点原 inline visibility，只把**这次转场写入的值**还回目标副本根节点；不触碰任何子元素自己的 visibility。
3. `syncOverlayBoxes()`：把 `.btt-board-crop` / `.btt-target` 钉在真实源/目标矩形（left/top/width/height，视口坐标），transform 缩放才有正确的基准，副本不再被 0×0 容器裁掉。
4. 目标就绪与核对：
   - `targetReady` 门通过（composable 只在解析为 true 后才进 expanding）后，`scheduleTargetClone()` 再等 **两次 nextTick**，让父级/store 更新与 BoardCanvas 板面真正渲染完；
   - `verifyTargetStage()`：优先用 sourceEl 上的真实话题标识（`data-topic-id` / dataset topicId 等；aria-label/title/h1 文本中的 topic id 只作正向证据）；没有标识时用板面指纹（`[data-im="board"]` 内真实卡 id 集合 + `data-im="board-counts"` 文本）与转场开始时对比，必须真的变了；显式标识存在但不匹配 → 判负；
   - 核对通过才从真实目标板克隆；核对不过保留底纹兜底并置 `data-btt-target-clone="degraded"` + `data-btt-target-reason`（如 `target-not-verified` / `topic-identity-mismatch`），不把旧板克隆成目标。
5. 出口统一：`restoreRealSource()` 覆盖「新 run 覆盖旧 run / run 清空 / 完成 / 取消 / 卸载」；`clearTargetClone()` 覆盖「begin / run 清空 / outcome / idle / 卸载」，移除目标副本 DOM 并让迟到的 nextTick 失效。
6. 未动 composable：三段 800/920/800、`easeInOutCubic` 非线性、星球投影、减少动态 / 无 WebGL / 投影失败降级保持原样。

## 4. 定向测试（真实输出见 `targeted-tests.txt`）

- `npx vitest run src/components/interactive/__tests__/r29-transition-component.test.ts src/composables/__tests__/r29-board-transition.test.ts`
  → **2 files / 33 tests passed**（组件 16 + composable 17）
- `npx vue-tsc --noEmit` → **exit 0**（无输出）
- 组件新增覆盖：
  1. 真实舞台隐藏后克隆的目标副本根节点恢复可见、带真实目标卡片（`c_b1`）、旧板卡不进目标；`data-btt-target-clone="built"`；
  2. 展开中间帧目标副本 `scale` 在 (最小,1) 之间、卡片节点在 DOM、目标层 opacity 已开始显现、动画未结束；
  3. `targetReady` 通过但真实舞台没换成目标板 → 目标宿主为空（保留底纹兜底），`degraded` + `target-not-verified`，不克隆旧板；
  4. run 清空（取消）与转场中卸载：真实舞台 visibility 恢复原值、目标副本 DOM 移除；
  5. 两个克隆容器钉在真实舞台矩形上（left/top/width/height）。

## 5. 真实浏览器关键帧（`browser-transition-evidence.json` / `browser-run-summary.json`）

最终一次运行（隔离端口 8765/5331/8797，真实 approve → 权威 ANCHOR origin=topic_operation，假厂商只负责产生 switch_topic）：

- 阶段时间线：t=375 `compressing` → t=1181 `rotating` → t=2115 `expanding`（≈806 / 934 / 800ms，与 800/920/800 一致）
- 采样 388 帧；expanding 段 89 帧，目标副本 **built 89 / computed visible 89**，卡片 = `["c_b1"]`（话题乙真实板）
- 展开中间帧（动画未结束）：t=2632，`.btt-target` opacity **0.525**，scale **(0.8258, 0.8282)**，target/clone computed visibility 均 **visible**，clone 卡片 `["c_b1"]`；此时真实舞台 inline visibility 仍为 hidden（正确：副本负责可见）
- 展开后段：t=2739，opacity **0.887**，scale **(0.9586, 0.9591)**，clone 卡片 `["c_b1"]`
- 目标层 opacity>0.6 且副本可见的帧 33 帧；其中 scale 仍 <1 的 26 帧
- 结束回读：overlay=0 / targetHost=0；真实舞台 inlineVisibility=""、computed visible、pointer-events auto、无 inert/aria-busy；板面 = `["c_b1"]`（话题乙）；舞台中心 `elementFromPoint` 命中 `turn-meta`（不是覆盖层）→ 退出后可交互
- 权威事实：anchor `topic_A nav=9` → `topic_B nav=10`，pending approvals=0（审批被真实消费）；A→B 身份与 B 板内容一致
- 21/21 断言通过。唯一失败响应：`GET /api/attachments/att_ccab1c470633` 404 —— 造数里「清理后只剩标题」的文件卡附件被真实删除，前端读它必然 404，与转场无关（已按造数事实白名单）。
- 截图：`01-interactive-entry.png`（A 板 5 卡）→ `02-topic-approval.png`（真实话题审批 甲→乙）→ `03-compressing-600ms.png`（旧板副本收束）→ `04-rotating-1300ms.png`（星球转向）→ `05-expanding-2000ms.png` → **`06-expanding-keyframe.png`（动画未结束、目标板 B 卡片已可见、副本 scale≈0.83）** → `06b-expanding-late.png`（opacity≈0.89、scale≈0.96）→ `07-after-switch.png`（真实 B 板 + 可交互）。

## 6. 证据文件

- `docs/r29-evidence/fix-a/browser-transition-evidence.json`：388 帧原始采样（逐帧 transform/opacity/visibility/rect/卡片/阶段/权威）+ 21 条断言 + 截图时间点关键帧
- `docs/r29-evidence/fix-a/browser-run-summary.json`：断言、阶段时间线、关键帧、退出回读的摘要
- `docs/r29-evidence/fix-a/targeted-tests.txt`：定向 vitest 与 vue-tsc 的真实输出与退出码
- `docs/r29-evidence/fix-a/seed-facts.json`：真实造数事实（话题/板/消息/卡片 id）
- 8 张截图见上

## 7. 未验证项（不美化）

1. 减少动态、无 WebGL、投影失败降级的**真实浏览器**验收未做（composable/组件层 33 tests 覆盖；本轮真实链路是标准动效 + WebGL 可用）。
2. 转场中取消 / 卸载 / run 清空 / 缩窗 / 断线的真实浏览器实测未做（组件测试覆盖 visibility 恢复与副本移除）。
3. 目标板加载失败（targetReady 一直 false）后的浏览器实拍重试未做；组件层只有「核对不过 → 底纹兜底」的证据。
4. 模型侧是假厂商：不能证明真实厂商的兼容性；审批/权威事件/板面/转场是真实链路。
5. 按本轮指令只跑定向测试与 vue-tsc，未跑全量前后端测试、未动 CI、未触发第二次 CI。
6. 浏览器验收用 Vite dev server + 系统 Chrome（headless），未在 Tauri 桌面壳内实测。
7. compressing 段的旧板副本只做了截图确认（收束可见），未对 crop 的 computed rect 做逐帧量化断言（本轮重点是 expanding 目标副本）。
8. 验收脚本是临时脚本（按任务要求不提交）；可从 `docs/r29-evidence/` 的 E 脚本复制后改隔离端口，并额外做两件事：把 onboarding 设置写进隔离数据、用真实 `POST /api/credentials` 把假厂商端点设成默认凭据（否则 `/api/turns` 无法产生审批）。
