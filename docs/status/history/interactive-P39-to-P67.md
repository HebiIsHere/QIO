<!--
历史归档 A12 — interactive-P39-to-P67.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 4640–5526 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="ev-p36"></a>

### P36 — 互动空间结构与自由尺寸调整（2026-10-13 第十一轮）

- **Status：** completed
- **Implementation：** 卡片与互动对话窗口都能自由调整尺寸（四条边 + 四个角 + 键盘 −/＋），
  尺寸调整只改布局与查看 —— 不产生表达 / 意图 / 审批 / 模型调用，不取消持续许可，不动草稿与阅读状态。
  - 公共原语：`frontend/src/interactive/resize.ts`（八向算术、最小/最大夹紧、恢复收敛、新卡落点）、
    `frontend/src/composables/useResizeGesture.ts`（指针手势；取消即恢复：指针取消 / Esc / 失焦 / 卸载）、
    frontend/src/components/interactive/ResizeHandles.vue（2026-10-26 已删除，卡片缩放热区由 BoardResizeLayer 承接）（四边四角热区 + 右下角克制标记 + 键盘可达的 −/＋）、
    `frontend/src/interactive/chatFrame.ts`（对话窗口位置/尺寸按**板面身份**绑定的本机偏好）、
    `frontend/src/interactive/chatFrameState.ts`（显示框共享桥）、
    frontend/src/interactive/overlayAvoid.ts（2026-10-26 已删除，无生产消费者）（浮层互相让开的带宽几何）。
  - **卡片常态尺寸就是板面状态的 `card.w/h`**：常态提交 `{x, y, w, h}`；展开中或被让位时只提交 `{w, h}`，
    临时槽位坐标**绝不**写回板面。后端 `submission.py` 的 `_card_meaning` 不含位置/大小，
    纯几何变化归入 `DISPLAY_ONLY_EXPRESSIONS`（`layout_only`），因此不产生意图。
  - 展开让位 / 组框 / 关系线共用**同一份显示坐标**（`frontend/src/interactive/cardLayout.ts` 的
    `planExpandedLayout` + `frontend/src/components/interactive/BoardCanvas.vue` 的
    `displayCards` / `displayGroups`）；展开卡之间互相避让，被让位的卡片之间出现的新碰撞再迭代化解。
    可用区域扣掉平移/滚动后的可视起点、缩放、自绘标题栏、底部工具栏、对话窗口
    （`chatObstacleFrame()`）与审批浮层。
  - 新卡落点改为「当前可见范围的空白位置」（`findFreeSlot` / `planNewCardSlot`），不再按固定四列 + 数量取模。
  - 对话窗口精简为「标题 + 一句运行状态 + 尺寸调整 + 帮助 + 收起 / 连续消息流 / 一个输入区」；
    「发送不提交板面」是短提示，完整可见范围、媒体读取、附件限制与快捷键进帮助面板。
  - 板面提交状态只显示**最新**事实，旧阶段进可展开历史；待审批时提交区的审批入口无需展开详情即可操作。
- **Tests：** `frontend/src/interactive/__tests__/`（resize / chatFrame / chatFrameState / overlayAvoid /
  irl-c-layout / irl-c-overlay-chat-frame / irl-verify-resize / irl-verify-chatframe）、
  `frontend/src/composables/__tests__/`（useResizeGesture / irl-verify-gesture）、
  `frontend/src/components/interactive/__tests__/`（resizeHandles / irl-lead-tray-avoid / irl-a-chatDock /
  irl-b-card-states / irl-c-canvas / irl-c-new-card / irl-d-submit-status / irl-d-approval-access /
  irl-verify-handles）、`frontend/src/stores/__tests__/irl-d-status-identity.test.ts`。
  真实应用验收脚本 `scripts/verify-irl-shots.mjs`，截图在 `docs/verification-shots/irl/`。
- **Known limitations：** 真实应用检查在 Windows 无头 Edge + dev server 上完成，
  **未在打包后的桌面窗口上复验**（0.2.3 自绘标题栏的真实高度、真实 PointerEvent / 触控、
  输入法组合跨「收起销毁 / 展开重建」都未实测）；临时显示布局（展开或被让位）里的西 / 北把手按左上角锚定，
  折叠卡片与部分 `height: auto` 状态不摆把手；对话窗口的位置与尺寸是本机偏好（按板面身份绑定），
  不做跨设备同步；假厂商端到端对话本轮未跑，审批与聊天过程只做了结构与状态复核；
  `frontend/src/components/__tests__/AttachmentActions.test.ts` 里那条 Composer chip 用例
  曾观察到失败（当时判断为「基线同样失败」）；2026-10-14 在冻结基线 `17f28f7b` 的工作树上
  单独复跑该文件为 **10/10 通过**，因此旧结论不成立（更可能是用例间本机存储残留造成的偶发），
  本轮已给该文件补上 `localStorage.clear()` 的用例隔离，并把「基线版本测试文件在集成树上同样通过」
  也复跑确认过。
- **后续依赖：** 打包桌面窗口的真实避让复验、多设备尺寸偏好同步、把尺寸偏好写进服务端用户数据，
  这三件事从 `docs/interactive-mode-contract.md` §15 的边界接手。

<a id="ev-p39"></a>

### P39 — 统一滚动体验 / 对话不横向滚动 / 表格适配（2026-10-14 第十二轮）

- **Status：** completed
- **Implementation：** 覆盖 QIO 自有界面的滚动规则收敛，权威约定见
  `docs/superpowers/specs/2026-08-09-qio-frontend-design.md` §15、`docs/interactive-mode-contract.md` §16，
  逐区域覆盖见 `docs/global-scroll-coverage.md`，合并材料见 `docs/global-scroll-merge-prep.md`。
  - **共享原语（唯一实现）**：`frontend/src/styles/scroll.css`（全局消除原生滚动条外观，不设全局
    `overflow:hidden`、不禁用滚轮）、`frontend/src/composables/useQioScrollbars.ts`（auto/hidden 两策略的
    浮动指示条引擎）、`frontend/src/composables/useQioTables.ts` + `frontend/src/utils/qioTable.ts`（表格两态）、
    `frontend/src/utils/scrollIndicator.ts`（指示条偏好）、frontend/src/components/ui/QioScrollArea.vue（2026-10-26 已删除，滚动指示条由 v-qio-scrollbar 承接）；
    令牌集中在 `frontend/src/styles/tokens.css` 的 `--scroll-*`。
  - **对话内不得横向滚动**（取代此前「代码块可以横向滚动」的写法）：消息流、消息项、气泡、正文、过程详情、
    附件、输入区、错误恢复与对话内预览都不是水平滚动容器；代码块软换行（`white-space: pre-wrap`，
    复制/下载仍是原字符序列）；输入区软换行、到上限后只纵向滚。
  - **表格适配**：`frontend/src/components/MarkdownContent.vue` 产出列身份（`th[id|scope|data-col|data-label]`、
    `td[headers|data-col|data-label]`、隐藏 caption），按**实际可用宽度 + 列结构 + 内容真实最小宽度**
    （带 88–112px 滞回）在「表格」与「纵向记录」间切换；记录模式保留原记录顺序、列顺序与表头，
    并保持辅助技术可辨认。记录模式只用于存在真实表头行的表格。
  - **区域收敛**：普通对话与互动对话各自只保留一个主要纵向滚动视口（过程、通知、附件摘要、帮助改为
    自然展开 + 展开入口）；板面滚动区用 hidden 策略（不画条但保留平移/缩放/坐标换算）；
    卡片展开阅读只保留一个纵向视口；独立材料预览的二维浏览区仍可横向并走统一指示条；
    设置页新增「QIO 滚动指示条：自动显示 / 始终显示」（默认自动，不作用于板面、不开放对话横向滚动）。
- **Tests：** `frontend/src/styles/scroll.test.ts`、`frontend/src/utils/__tests__/qioTable.test.ts`、
  `frontend/src/composables/__tests__/qioScrollbars.test.ts`、`frontend/src/composables/__tests__/useQioTables.test.ts`、
  `frontend/src/components/__tests__/gs-qio-chat-scroll-fit.test.ts`、`frontend/src/components/__tests__/gs-scroll-policy.test.ts`、
  `frontend/src/components/interactive/__tests__/scroll-board-viewport.test.ts`、
  `frontend/src/components/interactive/__tests__/scroll-horizontal-fit.test.ts`，
  以及 `MarkdownContent.test.ts`、`MarkdownStreaming.test.ts`、`Composer.test.ts`、
  `irl-b-card-states.test.ts` 等既有用例按新规则更新（旧断言「代码块可以横向滚动」被反转并写明原因）。
  真实浏览器证据在 `D:\qio-dev\_gs-verify\`（Lead 探针与独立复核，跨 1200×800 / 800×600 / 亮暗主题）。
- **Known limitations：** 滚动条占位判定在无头浏览器里是 overlay 形态，未做像素级判定；
  125% / 150% 显示缩放用 CSS 视口等价换算验证，未在真实 Windows 缩放设置下复验；
  未在打包后的 Tauri / WebView2 窗口里验收（自绘标题栏、真实 PointerEvent、输入法组合、触控板横向手势仍待验证）；
  `frontend/src/components/interactive/CardInlinePreview.vue` 的 `context="chat"` 分支当前只有单测覆盖，
  对话里还没有调用点；该轮改动已于 2026-10-14 合并进 main（`3a4f256e`）。
- **后续依赖：** 合并顺序与冲突点见 `docs/global-scroll-merge-prep.md` §7；
  合并前必须重新核对 main 差异并重跑门禁（本轮的结论只对冻结基线 `17f28f7b` 成立）。

<a id="ev-p40"></a>

### P40 — 0.2.5 互动模式两处回归修复：附件成功提示常驻 / 连接点被尺寸热区遮挡（2026-10-14）

> 编号说明：本轮原本也写成 P39，但 P39 已被先合入 main 的「统一滚动」一轮占用，
> 合并时按「先入 main 者保留编号」改成 P40；正文内容与来源分支一致，未改写。

- **Status：** completed
- **Implementation：**
  - 新增临时提示生命周期原语 `frontend/src/composables/useTransientNotice.ts`：进行中一直显示、成功约 3 秒后自动移除、
    失败不自动消失且可关闭 / 重新操作；每次 `begin()` 作废旧提示与旧计时器，迟到结果带 token 写不进来，组件卸载即失效。
  - 附件入口 `frontend/src/components/interactive/AddMenu.vue` 与卡片内关联 `frontend/src/components/interactive/BoardCard.vue`
    共用这一份原语：成功只陈述「附件已保存 + 板面关联是本地改动」，不再声称服务端已保存；
    取消文案按卡片当前是否已有附件区分；等待选择 / 上传 / 处理都是真实进度；长文件名换行并可查看完整名称；
    工具栏入口的提示与菜单放进同一悬浮列、各占一行且整层不吃指针事件，因此不会挡住「添加」与其它主要操作。
  - 连接点与尺寸热区统一进**同一份不随画布缩放的交互层**（`frontend/src/components/interactive/BoardResizeLayer.vue`，
    位置 = 显示矩形 × 缩放）：四边中点连接点有独立命中区（屏幕像素不小于 18×18）且位于边 / 角热区之上，
    视觉仍是原先的圆点尺寸与既有颜色令牌；尺寸热区（边 / 角）不缩小。卡片内部不再有连接点，
    从结构上不可能被缩放层里的热区盖住。
  - 拖线目标判定改用**当前显示矩形**（`frontend/src/components/interactive/BoardCanvas.vue` 的 `displayRect`）而不是正式保存矩形：
    展开卡片、因展开而临时让位的卡片、调整尺寸后、画布平移缩放后都按当前可见区域命中，旧位置不再命中；
    临时显示坐标只用于渲染，不写回板面。
  - 同一指针只驱动一种手势：连接点按下会清掉拖动 / 平移 / 框选 / 尺寸预览，拉伸开始后不再拖线；
    拖线取消、Esc、指针取消、失焦、组件卸载都会清理临时状态并恢复尺寸调整能力，不留半条关系。
  - 同源坐标缺陷一并修正：拖线落点 / 框选判定 / 局部工具栏定位 / 合并提示定位 / 滚轮缩放锚点原来把滚动量减了两次
    （滚动为 0 时碰巧正确），统一成「内容原点 + 平移量 0」的口径后，先平移再拖线 / 框选 / 缩放都落在正确位置。
  - 框选虚线自身的渲染也从「视口相对像素」改成与判定同一条来源的**板面矩形**：它画在带缩放的内容层里，
    原来平移后整块虚线偏「滚动量」、缩放 ≠ 1 时还会被二次放大 —— 现在虚线框与真正选中的卡片始终是同一件事。
- **Tests：** `frontend/src/composables/__tests__/useTransientNotice.test.ts`、
  `frontend/src/components/interactive/__tests__/fix025-attach-notice.test.ts`、`fix025-card-attach-notice.test.ts`、
  `fix025-connect-resize.test.ts`、`fix025-independent-verify.test.ts`；既有 `irl-verify-handles` / `resizeHandles` /
  `boardCanvas` / `irl-c-canvas` 等套件继续通过。真实应用验收用 Playwright 真实鼠标（不是 dispatchEvent）：
  四个连接点中心 `elementFromPoint` 命中连接入口、按下进入拖线、25%–250% 缩放与平移后的命中与位置、
  四边四角仍可调整尺寸、附件提示约 3 秒后移除。
- **Known limitations：** `.card-toolbar` 仍挂在带 `transform: scale()` 的 `.board-surface` 内部（工具栏自身随画布缩放，
  且行内坐标与屏幕差值的口径不一致），本轮未修改；框选虚线的边框宽度仍随画布缩放（内容层内 1px 边框在 25% 下约 0.25px，
  选区本身与位置都正确）；多指针（双指 / 多鼠标）场景只有单测级守卫，未真机复验；
  打包后的桌面窗口未复验；`frontend/src/components/__tests__/AttachmentActions.test.ts` 里那条 Composer chip 用例
  曾观察到失败并一度判断为「基线同样失败」；2026-10-14 在冻结基线 `17f28f7b` 的工作树上单独复跑为 **10/10 通过**，
  旧结论不成立（更可能是用例间本机存储残留造成的偶发），已按统一滚动一轮的做法补上用例隔离。

<a id="ev-p41"></a>

### P41 — 板面操作提示不再常驻；说明并入帮助（2026-10-14 第十三轮）

- **Status：** completed
- **Implementation：**
  - `frontend/src/components/interactive/BoardCanvas.vue` 里的 `.view-hint` 原来是**无条件渲染**的常驻提示，
    与互动空间既有规则冲突（frontend/src/components/interactive/ChatDock.vue（2026-10-26 已随旧互动展示层删除） 里写着「快捷键说明只留一处
    （帮助里），面板里不再常驻小字」）。现在改成：只在本机**还没用过查看手势**时显示一条，
    平移 / 滚轮缩放 / 空格框选任一手势**结束**后永久收起 —— 在手势结束后才收，避免拖动中途改变容器高度；
    状态记进 `localStorage` 的 `qio-board-hint-seen`，读写沿用项目既有的防御式范式
    （隐私模式 / 企业策略下连读属性都可能抛异常，抛了就退回本次会话内存）。
  - 该提示去掉 `role="status"`：它不是实时状态，而文案里嵌着实时缩放百分比，
    作为 aria-live 区域会让读屏在每一次滚轮缩放时重复播报整条提示。
  - 完整说明并入帮助：frontend/src/components/interactive/ChatDock.vue（2026-10-26 已随旧互动展示层删除） 的帮助里新增「板面手势」一段
    （`data-im="chat-help-board"`），摘要行同步改为「帮助：可见范围 · 板面手势 · 媒体读取 · 附件限制 · 快捷键」。
- **Tests：** `frontend/src/interactive/__tests__/boardCanvas.test.ts` 新增一组用例（首次进入显示且不是 aria-live、
  平移后收起并把「已看过」写进本机、缩放后收起、框选后收起、已看过时不再显示）；
  frontend/src/components/interactive/__tests__/irl-a-chatDock.test.ts（2026-10-26 已删除） 的帮助用例补上板面手势断言。
  既有「拖动空白处 = 平移查看位置」用例原先靠 `toContain("平移")` 间接依赖这条常驻提示，
  改为断言「平移不留下任何提示条」。真实浏览器（Chrome，1200×800）核对：
  首次进入有提示 → 空白处滚轮缩放后消失且本机标记写入 → 刷新后不再出现。
- **Known limitations：** 本轮只在本地 main 上提交，**未推送**（按用户要求不再触发新的全量 CI）；
  「已看过」标记按浏览器存储，换浏览器或隐私模式会各自重新显示一次。
- **后续依赖：** 排查中还定位到另一个问题：板面里除空白表面以外的按下点
  （卡片正文、底部提交区、工具栏等）没有 `preventDefault()`，浏览器会启动原生文本选择拖拽，
  指针越过滚动容器边缘时触发 Chromium 的选择自动滚动，把 `.board-viewport` 滚到底
  （实测滚动量 300 → 911，并选中 162 字符；与是否按住 Ctrl 无关）。
  本轮**未修**（当时修法待定）—— **已在 P50 按方案 A 修好**。

<a id="ev-p64"></a>

### P64 — 底部功能栏布局重构：按实际可用宽度分档 + 两行主栏 + 三类互斥展开面板（2026-10-15 第三十六轮）

- **Status：** completed（分支 `fix/interactive-bottom-toolbar-layout`，基线 `6e1d4cd4`，**尚未合并 main**）
- **Implementation：**
  - **根因（静态 CSS 链 + 真实渲染实测）：** 功能栏的行列关系原先由**视口**媒体查询决定
    （`BoardToolbar.vue` 的 `@media (max-width: 1080px)`、`SubmitCluster.vue` 的 `≤900 / ≤620`）。
    功能栏实际宽度由 `max-width: min(--im-toolbar-max-width, 100% − --im-toolbar-chat-reserve − 两侧留白)`
    决定，所以「窗口很宽、但聊天保留宽度把功能栏压到 764px」时两条断点都不触发，仍按宽档挤一行。
    提交区的长说明正文（`.u-detail`）同时具备 `flex: 1 1 18ch` + `min-width: 0` +
    `overflow-wrap: anywhere`（`anywhere` 参与固有尺寸计算，min-content 可降到「一个字」），
    而同行 `.range/.status` 是 `nowrap`、`.actions` 是 `flex:none` —— 唯一能继续缩的就是正文。
    `.u-line → .submit-cluster → .tb-submit → .tb-main → .board-toolbar` 五层都没有高度上限，
    于是「正文被压成极窄竖列」与「整条功能栏被撑高」同时发生。基线实测：764px 下功能栏 151px、
    1178px 下 106px；同一段说明在 764px 下 229px 宽（2 行），在 1178px 下反而只有 146px 宽（4 行），
    3 张卡时 80px 宽（6 行）——「越宽越窄」。
  - **分档改为实测功能栏自己的可用宽度：** 新增 `frontend/src/interactive/toolbarLayout.ts`
    （纯函数 `toolbarBand`：wide / mid / narrow 三档 + 40px 滞回；`toolbarAvailableWidth` 用两个隐形
    探测器量 `--im-toolbar-chat-reserve` 与两侧留白，再与 `--im-toolbar-max-width` 取小 —— 与 CSS 的
    `max-width` 同源；那两个令牌是 `min()/vw` 串，`getPropertyValue` 拿不到像素，必须用探测器）。
    `BoardToolbar.vue` 用 `ResizeObserver`（舞台 / 功能栏自身 / 保留宽度探测器）驱动 `data-tb-band`。
  - **两行主栏：** `.tb-submit` 与 `.submit-cluster` 都是 `display: contents`，
    `.sc-history / .sc-stats / .sc-notes / .actions` 各自声明 `grid-area`，由 `BoardToolbar` 的
    `grid-template-areas` 决定每一档的行列关系（wide：编辑 | 上次提交、统计 | 操作；
    mid：上次提交整组独占一行；narrow：提交操作组独占一行并右对齐）。
    「上次提交」与「说明区」两块都是按状态出现的，不出现时用 `:has()` 收掉那一行 ——
    写死的网格行即使没有网格项也会白占一条 `row-gap`（实测 0 高行仍让主栏多 4px）。
  - **三类互斥展开面板：** 原来的单一 `detailsOpen` 被 `openPanel` 取代，
    「上次提交结果 / 本次提交范围与改动 / 上次提交过程」各有自己的面板与 `aria-controls`，
    同一时间只开一个、同一入口再点收起、Esc 收起。面板 `position:absolute; left/right:0;
    bottom:calc(100% + …)`：宽度 = 功能栏完整宽度、不参与主栏高度，限高 + 唯一一层纵向滚动
    （`v-qio-scrollbar` + `data-qio-fit`）、横向 `clip`。三块数据分家：结果面板只取提交 / 理解记录
    （`understanding-no-action` 优先显示服务端真实 `summary`），详情只有本次范围与未提交改动，
    过程面板只读渲染 `understandingHistory / pastNotes`。
  - **视觉与可达：** 撤销 / 重做改图标按钮（保留 `title` 与 `aria-label`，禁用态更清晰）；
    功能栏左侧与底部留白同源（`--im-toolbar-left` / `--im-toolbar-bottom`）；
    功能栏宽度改为取满可用宽度（参考图里宽档就是撑满、两组内容各贴左右两侧）；
    面板过渡用动效令牌（`--dur-menu` / `--ease-1`，reduced-motion 由令牌归零）。
- **Tests：** 新增 `frontend/src/interactive/__tests__/toolbarLayout.test.ts`（三档 + 滞回 + 量不到不误判）、
  `frontend/src/components/interactive/__tests__/boardToolbarBands.test.ts`（栅格契约 / 空行收口 /
  面板定位）、`submitClusterPanels.test.ts`（三类面板互斥、aria 指向、数据不串用、默认无第三行）；
  更新 `closure-c-visual-guards.test.ts`（不再要求靠 `-webkit-line-clamp` 收窄正文，改为钉
  「不用省略号隐藏唯一可读正文」）、`irm-d-status-ui.test.ts` 与 `irl-d-submit-status.test.ts`
  里锁定旧界面形状的断言。
- **验证：** `npx vue-tsc --noEmit` 0 错误；前端全量 `vitest run` 全绿。真实渲染（1600×900，
  独立后端 8803 / 前端 5303 + 全新数据目录，`scripts/visual_probe.mjs`）：
  764px 可用宽 → `data-tb-band=mid`、功能栏 764×91、`.tb-main` 高 73 且只有 2 条网格轨道；
  1178px → `band=wide`、功能栏 1178×91、`.tb-main` 高 73、2 条轨道；
  两档主栏与页面横向溢出均为 0，控制台错误 0、失败请求 0；
  两档点开「详情」面板时功能栏 rect **完全不变**（764×91 / 1178×91），面板宽 762 / 1176
  （= 功能栏完整宽度）、面板横向溢出 0、高度受上限约束；再点收起回到同一 rect。
- **Known limitations：** 本轮只在分支上提交，**未合并 main、未打包发布**；
  narrow 档的视觉顺序与 DOM 顺序不一致，Tab 顺序按宽档的视觉顺序走；
  两档阈值（900 / 560 + 40 滞回）来自 764px 与 1178px 的真实渲染实测，
  遇到明显更长的真实文案应重新量一次。

<a id="ev-p63"></a>

### P63 — 卡片表面收敛（文字卡 / 文件卡）+ 西·北把手拉不动修复（2026-10-14 第三十五轮）

- **Status：** completed
- **Implementation：**
  - **「向左 / 向上拉伸没反应」的根因（真实浏览器复现，不是注释推断）：** `BoardCanvas.vue` 的 `planCards`
    为了「拖动中展开底衬跟手」调了 `displayRect`，而 `displayRect` 的槽位来自 `layoutPlan` —— 两者成环，
    槽位恒慢一帧。西 / 北把手的**预览框位置**因此取到上一帧的槽位：向左拉时左边界不动、右边界反而向右
    （向上拉时下边界向下）。提交本身一直是对的（松手后位置正确），错的只有拖动过程中的预览。
    改为 `planCards` 只认这一帧的实时值（拖动坐标 / 尺寸预览框），不再回调 `displayRect`，环断开。
  - **文字卡编辑面收敛**：卡片正文区里只有「格式工具栏 + 输入框」，输入框吃满卡片 ——
    `TextCardEditor.vue` 新增 `fill` 档（`flex: 1 1 0%` / `overflow: auto` / `resize: none`，
    非 fill 的独立挂载行为不变），`BoardCard.vue` 正文区在文字卡编辑态加 `card-body-editing-text`（flex 列）。
    删掉 markdown 语法说明与「输入过程只保存草稿」两段常驻文字。
  - **完成编辑 = 退出选中 / 再点一次编辑按钮**：工具栏的编辑按钮在编辑态变成「完成编辑」；点板面空白或
    点别的卡片（`selected` 变 false）同样收尾。没有真实改动时不产生板面变更；未决冲突仍保留选择入口，
    退出编辑不替用户做选择。
  - **换行修复**：`inlineHtml` 把段落 / 引用块里的 `\n` 渲染成 `<br />`（此前被 HTML 折叠成一行）。
  - **文件卡只显示文件名**：卡片本身只留文件名（标题；`meta.name` 缺失时退回附件名），去掉「待补充文件说明」
    输入框、附件信息行、卡片内预览与完成 / 取消按钮行；「完成编辑 / 重新关联附件 / 查看」全部收进卡片工具栏，
    「查看」走既有 `openAttachment`，结果如实显示在工具栏状态行（打不开就说打不开）。图片卡（含封面）不受影响。
- **Tests：** 新增 `frontend/src/components/interactive/__tests__/card-minimal-surfaces.test.ts`（8 条：文字卡极简
  编辑面 / 完成编辑两条路径 / 无改动不产生变更 / 换行渲染 / 文件卡关闭态与编辑态 / 工具栏查看成功与失败）；
  更新 `irl-verify-size-semantics`、`n6-incomplete-input-fields`、`irl-b-card-states`、`fix025-card-attach-notice`、
  `image-cover-card`、`p1-closed-card-shows-promoted`、`final-a3-01`、`final-a3-05`、`d4CardDraftRace`、
  `recovery-a-integration-n6-store-input`、`recovery-a-n6-board-card-restore`、`scroll-board-viewport`、
  `textCardEditor` 里锁定旧界面的断言。
- **验证：** `npx vue-tsc --noEmit` 0 错误；`npx vitest run` 全绿。真实浏览器（Playwright + 本机 Edge，
  指向运行中的 5396 实例）：西把手向左拖 60px → 左边界 −60、右边界不动（改前：左边界 −10、右边界 +50）；
  北把手向上拖 60px → 上边界 −60、下边界不动；文字卡编辑态输入框底边与卡片正文区底边对齐、无任何说明文字；
  文件卡关闭态只有文件名，编辑态只有名称输入框，工具栏为「完成编辑 / 重新关联附件 / 查看 / 折成标题 / 更多」。
- **删除「不是原版面」说明行（2026-10-14 用户要求）：** 卡片内预览不再显示
  「结构化正文预览，不是原版面：按正文顺序给出段落、标题、列表与表格的文字」（docx / xlsx / pptx 三处一并删除）。
  `CardInlinePreview.vue` 去掉 `noticeText` 与 `cip-notice` / `cip-xlsx-facts` / `cip-pptx-facts` 三行，
  三个渲染器去掉对应的 `*_NOTICE` 常量与 `notice` 视图字段（渲染结果本身不变，只是不再在界面上写这句话）。
- **Markdown 文件卡片做解析（2026-10-14 用户要求）：** `.md / .markdown` 附件不再按纯文本逐行显示，
  改为渲染成正文（标题 / 列表 / 引用 / 表格 / 代码块 / 行内格式）。后端分类与载荷一个字没改（仍按 `code`
  类别给文本行）：`previewPlan.rendererFor` 按扩展名把它分到新的 `markdown` 渲染器，
  `renderers/markdown.ts` 直接复用 `code` 的视图解析（只有一处实现），真正的解析由组件用
  `MarkdownContent`（remark-gfm 管线，链接白名单、代码高亮）完成。Markdown 没有页码 / 缩放 / 工作表 /
  幻灯片这类阅读位置，因此不写阅读位置记录。
- **对话输入框下方的帮助整块删除（2026-10-14 用户要求）：** 互动模式对话面板里，输入框下方那条
  「文字发送不会提交板面 / 帮助：可见范围 · 板面手势 · 媒体读取 · 附件限制 · 快捷键」不再渲染
  （`chat-scope` 摘要与 details 正文一起删掉），标题栏的「帮助」按钮一并删除 —— 它已经没有任何可打开的内容。
  `helpOpen` / `onHelpToggle` / `SHORTCUT_TEXT` / `scopeText` / `hintText` 与 `.help*` / `.panel-hint` /
  `.panel-icon` 死样式一起清掉；输入区（附件入口 / 输入框 / 发送）与短窗口下的让位规则一个字没动。
- **Known limitations：** 文件卡的收敛只覆盖 `kind="file"`；图片卡（含封面变体）按原样保留。真机 Tauri 壳内
  未验证（本轮只在浏览器实例上验证）；`content` 字段仍在数据模型里，只是文件卡不再编辑 / 显示它。

<a id="ev-p62"></a>

### P62 — 局部工具栏与卡片不再分离：独立不缩放浮层 + 真实 DOM 外框锚点（2026-10-14 第三十四轮）

- **Status：** completed
- **Implementation：**
  - **根因（三条，全部由真实浏览器几何证实，不是注释推断）**：
    ① `.card-toolbar` 由 `frontend/src/components/interactive/BoardCard.vue` 的片段根渲染，DOM 上落在
    `.board-surface`（`position: relative` + `transform: scale()`）内部；定位写入的是**客户端像素差值**，
    被祖先再乘一次 —— 实测 250% 时行内 `left: 1997.5`、屏幕 `left: 4787.75`（= −1081 + 1997.5 × 2.5），
    工具栏自身也被放大（宽 337.59 → 843.98、高 35.25 → 88.13）。
    ② 刷新定位用的是**正式板面坐标**，而卡片本体与交互层走 `displayRect()`（拖动实时坐标 / 尺寸预览 / 展开槽位）；
    展开、让位、拖动、尺寸预览之后两套位置不一致 —— 这就是「拖动中正确、松手后又偏」。基线还算出了可见性却从未
    传给卡片，完全离屏也不隐藏。
    ③ 旧的落点纯函数会竖向翻转、横向夹取、必要时侧移，与「固定相对位置」直接冲突。
  - **唯一一套位置规则**：工具栏左边缘 = 所属卡片**实际渲染外框**的左边缘（0 偏差）；底边在卡片顶边上方
    **10 屏幕像素**；删除夹取 / 翻转 / 侧移 —— 任何视口边缘都不改变相对位置。工具栏字号 / 按钮尺寸 / 间距
    不随板面缩放。
  - `frontend/src/interactive/overlayPlacement.ts`：删除 `placeCardOverlay` 与其边缘常量（改后无调用方，
    且避让语义与新规则冲突），新增 `placeToolbarRelativeToCard()`（屏幕坐标 → 宿主定位原点；宿主确有缩放祖先时
    按实测比例逆变换）与 `rectsIntersect()`（可见性）。合并提示的避让在 `BoardCanvas.vue` 的 `mergeHintStyle`
    里自成一套，未动。
  - `frontend/src/components/interactive/BoardCanvas.vue`：`.board-main` 内与 `.board-viewport` 并列新增
    独立浮层宿主 `.card-toolbar-host`（`inset: 0`、`pointer-events: none`、`z-index: 50`、
    `overflow: hidden` 裁切到板面可视区），工具栏因此脱离 `.board-surface` 的缩放与滚动。锚点按卡片 id 注册
    `BoardCard` 实例（`defineExpose` 暴露只读 DOM 元素），只读该卡真实 `getBoundingClientRect()`，
    不回写卡片坐标、布局计划或视图状态（jsdom 没有真实布局时才退回数学兜底，注释写明）。
  - **单帧合并调度**：选择与所有者切换、view 与真实 scroll、展开集合、store 提交 / 撤销重做、窗口 resize、
    宿主 / 锚点 / 工具栏三个 `ResizeObserver`、拖动 `pointermove`、尺寸预览与提交、挂载恢复全部走
    `requestPlacement()`，同一帧最多一次有效测量与一次位置写入；卡片有 left / top / width / height 过渡时
    `startFollow()` 逐帧测量，连续若干帧静止或超过安全时限后做最后一次定位并停止（`transitionrun` 重新触发，
    减少动画时直接不进循环），空闲不跑 rAF；卸载 / 切板取消待执行帧、断开全部观察器与过渡监听。
  - `BoardCard.vue`：`<Teleport :to="toolbarHost" :disabled="!toolbarHost">` 把工具栏送进宿主（宿主未挂载时
    就地渲染，不会出现在 (0,0)）；新增 `toolbarHost` / `toolbarVisible` 可选 prop 与
    `getCardElement()` / `getToolbarElement()`；菜单展开方向不再混算两套坐标（原来拿「宿主像素」比「板面单位」），
    改为按实测屏幕矩形 + 面板真实高度决定；切换所有者时收起「更多」面板。
  - **可见性（状态诚实）**：卡片与板面可视区相交**且**工具栏屏幕外框与板面可视区相交（都严格相交）才显示；
    完全不相交时隐藏（`v-show`），重新相交后恢复；部分相交仍按固定位置显示（允许被宿主裁切）。
    隐藏只影响显隐，`left / top` 照常写入、不因隐藏改变。
- **Tests：** 新增 `frontend/src/components/interactive/__tests__/cardToolbarLayoutHarness.ts`（jsdom 布局桩：
  按浏览器语义算 containing block、祖先 scale 与真实 scroll）、
  `frontend/src/components/interactive/__tests__/cardToolbarAnchor.test.ts`（渲染后几何断言：选中与恢复、
  缩放 25–250%、平移、拖动中与松手、拉伸、展开收起、让位、撤销重做、容器尺寸变化、工具栏换行变高、切换所有者、
  部分与完全离屏）、`frontend/src/components/interactive/__tests__/cardToolbarLayoutHarness.test.ts`
  （桩自检 + 反证：基线结构会报出 dx > 100、宿主原点漏减会报出 dx ≈ 40，证明断言不是恒真）；
  改写 `frontend/src/interactive/__tests__/overlayPlacement.test.ts`；更新 `fix025-connect-resize.test.ts`
  里一条过时的「相对 surface」断言。守卫口径：`abs(工具栏.left − 卡片.left) ≤ 1px`、
  `abs((卡片.top − 工具栏.bottom) − 10px) ≤ 1px`。
- **验证：** 真实浏览器（Playwright 驱动本机 Chrome，真鼠标 / 滚轮 / 连续手势采样）：可见采样最大
  `|dx| = 0.02px`、最大 `|gap − 10| = 0.16px`，违反 0 条；工具栏从不落在 `.board-surface` 内；
  可见性不变式（显示 ⇔ 卡片 ∩ 可视区 ∧ 工具栏外框 ∩ 可视区）在连续缩放 / 平移 / 拖动穿越边界时无一次不符、
  无边界闪烁；边界恰在「工具栏底边 = 可视区上沿」处切换。菜单、许可说明、连接点拖线与尺寸把手都在真实鼠标下命中，
  操作期间板面 scroll / scale / selection 不变。基线对照：同一探针在改动前实测最大 `dx = 2996.25px`、
  `gap` 偏差 `1416.02px`。前端全量 `npm test` 全绿（2026-10-14）。
- **Known limitations：** 真实浏览器里工具栏在各验证宽度下始终单行（换行变高只有 jsdom 用模拟高度覆盖）；
  「边贴边」严格相等那一档由组件级探针覆盖，浏览器扫描落在边界两侧；只在 headless Chrome +
  `deviceScaleFactor = 1` 下验证，Windows 125% / 150% 显示缩放与其它内核未覆盖；撤销 / 重做只在 jsdom 覆盖；
  动画与连续手势采样间隔 60–120ms（逐帧跟随由 jsdom 的逐帧断言覆盖）；验证使用共享的 e2e 板面数据
  （探针会拖动 / 拉伸 / 建关系），不是干净数据域。
- **后续依赖：** 与 main 的合并说明、冲突清单与验证证据见交付说明；本轮未合并、未打包、未发布。

<a id="ev-p61"></a>

### P61 — 画布向左上也无限：原点重定位（方案 B 第二步）（2026-10-14 第三十三轮）

- **Status：** completed
- **Implementation：**
  - `board.ts`：`clampCardRect` 去掉**左下边界**（坐标允许为负，只留 ±1e6 哨兵）；
    新增两个纯函数 —— `rebaseToFit(state, pad)`（算出"内容全部 ≥ pad"需要整体平移多少）
    与 `rebaseOrigin(state, dx, dy)`（卡片与组框一起平移）。
  - `BoardCanvas.vue`：拖放提交前先算重定位；需要时**整块板面整体平移**并把滚动量补上同样的量
    —— 卡片在屏幕上原地不动，用户察觉不到坐标系换了原点。阈值取 0（只有真拖到负坐标才触发）。
  - **为什么用整体平移而不是让坐标长期为负**：卡片的 x/y 会被渲染、连线、组框、工具栏换算、
    板面可用区发布各自读一遍；整体平移把这些地方一次性免掉，语义上也没有损失（位置只是位置）。
- **Tests：** 更新 `boardSurfaceBounds.test.ts`（原来断言"负坐标被夹回 0"，现在断言
  "纯函数层允许负坐标 + 重定位后回到 ≥0"）与 `boardNoOverlap` 的占满用例；
  `vue-tsc` 0 错误；前端全量 378 文件 / 3338 用例全绿。
- **Known limitations：** 「回到内容」（一键把视图框到所有卡片）仍未做；
  重定位会整体改写卡片坐标（位置不构成意图依据，后端按 layout_only 处理，不会产生工作请求）。
- **后续依赖：** 用户同轮还要求「再次尝试解决工具栏偏移」，仍未做（见 P59 的线索）。

<a id="ev-p60"></a>

### P60 — 板面改为「随内容增长的画布」（方案 B 第一步）（2026-10-14 第三十二轮）

- **Status：** completed（方案 B 的**第一步**；第二步见 Known limitations）
- **Implementation：**
  - 需求（用户在选项 A/B/C 中选定 B）：板面要「无限」。
  - `frontend/src/interactive/board.ts`：`clampCardRect` **去掉右上边界** —— 不再夹到 2400×1600，
    只保留 `BOARD_COORD_LIMIT`（1e6）这个"离谱值哨兵"，保证坐标始终是有限数；
    **左上仍以 0 为界**（坐标原点不漂，理由见下）。
  - `frontend/src/components/interactive/BoardCanvas.vue`：新增 `surfaceSize` computed
    = `max(最小画布 2400×1600, 内容包围盒 + 400px 留白)`；滚动内容尺寸、`clampScroll` 上界、
    容器兜底尺寸与两处 SVG 的 width/height 全部改用它 —— 卡片往右下拖多远，画布就长多大。
- **Tests：** 更新 `boardSurfaceBounds.test.ts` 的两条旧断言（原来断言"夹到画布 − 卡片尺寸"，
  现在断言"不再夹回旧画布、数值仍然有限"）；`vue-tsc` 0 错误；相关用例全绿。
- **Known limitations（第二步待做）：** 目前是**半无限** —— 右下方向无边界，**左上仍以 0 为界**。
  要连左上一起无限，必须让**坐标原点随内容漂移**（卡片 x/y 会出现负数），
  那样渲染、连线、组框、工具栏换算、板面可用区发布都要跟着改一遍 —— 代价明显更大，
  建议先按当前形态用一段时间，确有必要再上第二步。另外「回到内容」（一键把视图框到所有卡片）
  也还没做，无限画布通常需要它。
- **后续依赖：** 用户同轮还要求「再次尝试解决工具栏偏移」，见 P61。

<a id="ev-p59"></a>

### P59 — 工具栏准确跟随卡片（拖动中 / 恢复选中都不再漂移）（2026-10-14 第三十一轮）

- **Status：** completed
- **Implementation：** 用户报「工具栏漂移出去，拖动时应准确跟随卡片、相对位置不变」。实测两组证据：
  1. **拖动中**：卡片到 x=1288 时工具栏停在 1121（dx 从 0 变 **−166**）—— 根因是
     `placeCardOverlay` 的**横向夹取**：卡片一靠近视口边缘，工具栏就被夹到视口边。
     修法：卡片**没有完全在视口内**时不做横向夹取（跟着卡片走）；完全可见时才夹（保持原行为）。
  2. **刷新页面后**：恢复出来的选中卡片让工具栏停在 (0,84)（dx **−1303**）—— 根因是
     `refreshOverlay()` 只在点击 / 拖放结束 / 窗口尺寸变化 / 视图变化时调用，
     **恢复选中**这条路径不经过任何点击。修法：新增对 `primarySelectedCard` 的 watch，
     并在挂载后补一帧刷新。
- **Tests：** `vue-tsc` 0 错误；前端全量 378 文件 / 3338 用例全绿。
- **验证：** 真实浏览器四态实测：初始 / 选中后 / 拖动中 / 松手后 **dx 全部为 0**（相对位置恒定）。
- **后续依赖：** 与 P53–P58 同一轮。

<a id="ev-p58"></a>

### P58 — 宽高按钮不再出现；提示条浮在板面上；对话按钮固定右下角（2026-10-14 第三十轮）

- **Status：** completed
- **Implementation：**
  - **宽 / 高按钮不再出现**（用户附截图要求）：板面卡片与对话窗口标题栏里的那一对按钮
    **仍在 DOM 里**（组件契约与既有用例不变），只在**板面 / 面板这一层**用 `display: none` 视觉隐藏
    （`BoardResizeLayer` 的 `.resize-host :deep(.rz-keys)`、`ChatDock` 的 `.panel-head :deep(.rz-keys)`）。
    实测：板面 DOM 里 1 个、对话打开后 2 个，**可见的都是 0**。八向拖动热区保留。
  - **提示条浮在板面上**：`.banner` 原来排在 flex 列里占一行 —— 一出现就把板面与所有卡片整体下移。
    改成 `position: absolute; top: 0` + 半透明底 + `pointer-events: none`。
    实测：提示条出现与消失时板面 `top/height` 完全一致（84 / 816），不再跳动。
  - **对话按钮固定右下角**：`.toggle` 改 `position: fixed`，并删掉 `.chat-dock.open .toggle` 的
    `top: calc(100% + …)`（配合 fixed 会把按钮推到视口下方 43px）。实测收起 / 缩放中 / 展开三态都是 16 / 16。
  - **纯位置拖动不再提示**（补 P57）：拖动中的实时提示（`dragHint`）在纯位置变化时返回空串，
    横幅改成 `v-if="dragging && dragHint"` —— 用户两次反馈的那条粉边栏（拖动过程中出现、松手即消失）
    才真正消失；进组 / 成组 / 移出组的提示保留。
- **Tests：** `vue-tsc` 0 错误；前端全量 378 文件 / 3338 用例全绿（按钮改走 CSS 隐藏后，
  既有"键盘 −/＋"用例与组件契约用例都不需要改）。
- **验证：** 真实浏览器逐项核对（按钮可见数 0、提示条出现前后板面几何不变、按钮三态固定右下角、
  拖动中不再出现那条横幅）。
- **后续依赖：** 与 P53–P57 同一轮；缩放不变性经实测已正确（未发现缺陷，待用户给出具体场景）。

<a id="ev-p57"></a>

### P57 — 只移动位置不再弹提示（2026-10-14 第二十九轮）

- **Status：** completed
- **Implementation：** 用户要求删掉拖动后那条「松手后只移动位置：位置不构成意图依据。」
  （附截图）。`BoardCanvas.vue` 的拖放收尾只在**结果成组 / 合并**时提示；
  纯位置变化不再弹提示 —— 位置不构成意图依据这件事已经写在提交区与操作说明里，每次拖动都弹属于噪音。
  `dragLabel` 里那句仍然保留（它是**撤回栈的标签**，不是界面提示）。
- **Tests：** `vue-tsc` 0 错误；互动面 101 文件 / 1233 用例全绿；前端全量见下。
- **验证：** 真实浏览器核对：拖动一张卡片后，页面文本里不再出现「只移动位置」与「位置不构成意图依据」。
- **后续依赖：** 与 P53–P56 同一轮。

<a id="ev-p56"></a>

### P56 — 展开卡片拖动时白框归零；工具栏在平移/缩放后跟随（2026-10-14 第二十八轮）

- **Status：** completed
- **Implementation：**
  - **② 白框归零（收口 P54）**：拖动中的卡片本体走**实时矩形**，而展开底衬走计划槽位 ——
    两者差一个「展开抬升」（P54 时是 46px）。修法：`expandedSlots` 对**正在拖动**的那张卡
    直接给实时矩形（`displayRect`），计划本身不动，所以展开收敛那条路径不受影响。
    实测偏移 122px → 46px → **0**（底衬与卡片逐像素对齐）。
  - **④ 工具栏跟随**：`refreshOverlay()` 原来只在点选 / 拖放结束 / 窗口尺寸变化 / 挂载时调用，
    **平移或缩放板面之后不刷新**（实测卡片已到 x=840、工具栏还停在 996）。
    修法：新增对「视图（缩放 / 平移 / 滚动）+ 展开集合」的 watch。
- **Known limitations：** 展开**中**的卡片，工具栏仍按正式坐标定位（与展开槽位差一截）——
  把 `slotOf` 接进 `refreshOverlay` 会让展开收敛用例变红（读布局计划在这里有副作用），
  所以这一小块留到下一轮用不读计划的方式解决。普通卡片的工具栏在平移 / 缩放后已完全跟随。
- **Tests：** `vue-tsc` 0 错误；`irl-c-canvas` / `boardCanvas` 等既有用例全绿；前端全量见下。

<a id="ev-p55"></a>

### P55 — 卡片不允许叠放（2026-10-14 第二十七轮）

- **Status：** completed
- **Implementation：**
  - 需求（用户确认按方案 A 做）：拖动卡片时若落点被别的卡片占住，**自动挪到最近的空位**，
    不再直接压上去；不自动整理板面上**已有**的重叠。
  - `frontend/src/interactive/board.ts` 新增纯函数 `freeDropSpot`：以落点为中心一圈圈向外
    （步长 16px、最多 40 圈）找第一个与别的卡片都不相交的位置；找不到就**如实返回原落点**
    （不假装让开了），越界仍由 `clampCardRect` 兜住。
  - `dropCard` 在**不会成组**时用它。成组有**两条**路径必须都排除：
    `resolved.target`（落点明确指向某张卡）与 `bestMergeTarget`（两张未分组卡片明确重叠 → 自动成组）
    —— 只看前者会让「重叠自动成组」的卡片先被推开再成组（既有用例抓到过）。
- **Tests：** 新增 `boardNoOverlap.test.ts`：落点被占时自动让开且不动别的卡片、
  落点为空时一个像素都不改、`freeDropSpot` 是纯函数、整个画布被占满时如实返回原落点。
- **验证：** `vue-tsc` 0 错误；相关用例全绿；前端全量见下。
- **Known limitations：** 只在**新落点**上生效，板面上已经存在的重叠不会自动整理（用户未要求）；
  让位是「就近找空位」，不是全局最优排布。
- **后续依赖：** 与 P53/P54 同一轮。

<a id="ev-p54"></a>

### P54 — 展开卡片拖动时不再留下白色底框（进行中：偏移已缩小，未归零）（2026-10-14 第二十六轮）

- **Status：** completed（**部分修复**，见 Known limitations）
- **Implementation：**
  - 现象（用户报「卡片在拖动时原地出现了白色底框」）：把一张**展开预览**的卡片拖动时，
    展开面板停在原地，露出它的白色底衬 —— 看起来像卡片掉下一个白框。
  - 根因：布局计划（`planExpandedLayout`）的入参是 `liveCards`（**正式坐标**），
    而卡片本体走 `displayRect`（**拖动中的实时坐标**）—— 拖动期间板面状态不变（只预演），
    于是展开槽位停在原地。不能直接复用 `displayCards`：它依赖 `layoutPlan`，会形成循环依赖。
  - 改动：`BoardCanvas.vue` 新增只依赖 `dragging` / `resizing` 的 `planCards`（把拖动中卡片的
    实时矩形替换进计划入参），布局计划改用它。
- **Tests：** `vue-tsc` 0 错误。真实浏览器核对：拖动展开卡片时，展开底衬的纵向偏移从 122px
  缩小到 **46px**。
- **Known limitations（未修完）：** 仍有约 46px 纵向偏移 —— 展开槽位与卡片本体的
  「展开抬升」口径还不一致（计划里带抬升、拖动预览里没带）。下一步要把两处口径统一到同一个来源。
- **后续依赖：** 与 P53 同一轮；用户同轮报的另外两项（禁止叠放 / 工具栏跟随）另起里程碑。

<a id="ev-p53"></a>

### P53 — 修回归：文件与图片合并后，图片预览整块消失（2026-10-14 第二十五轮）

- **Status：** completed
- **Implementation：**
  - 现象（用户报「原先的图片预览效果在点击一下后就完全消失了」）：图片卡在**第一次客户端写入**之后
    就再也不显示图片 —— 封面没了，`<img>` 也没了。
  - 根因：**P48 的回归**。`frontend/src/interactive/materials.ts` 的附件可用性判定里写着
    `const isImage = kind === "image"`，而 P48 把遗留的 `kind="image"` 迁移成 `file` ——
    迁移一发生，`imagePreviewable` 就永远是 false，封面与缩略图同时消失
    （单测实测：`kind=image` → true；`kind=file` + `meta.file` → false）。
  - 修法：能不能当图片预览**只看附件扩展名**（`isPreviewableImageName`），与 kind 无关；
    同时 `cardAttachmentBlock` 在 `meta[kind]` 缺失时回退读另一个键
    （与后端 `_attachment_id(meta,"file") or _attachment_id(meta,"image")` 同一口径），
    这样「kind 已迁移、meta 还是老键」的中间状态也读得到。
- **Tests：** `materialType.test.ts` 增加回归用例（先 RED）：`file`+`meta.file` 的图片附件必须可预览、
  遗留形状仍可预览、半迁移形状（kind=file + meta.image）也要读得到、非图片扩展名不许当图片预览。
- **验证：** `vue-tsc` 0 错误；相关用例全绿。真实浏览器核对：图片卡恢复
  `data-cover="1"` + `.card-cover` + `<img>`（blob，自然宽 945），图片作为卡片背景显示。
- **后续依赖：** 与 P41–P52 同一轮测试中发现；用户同轮报的另外三项（禁止叠放 / 拖动时的白框 /
  工具栏不跟随）待处理。

<a id="ev-p52"></a>

### P52 — 按用户要求删除一批界面解释文案（2026-10-14 第二十四轮）

- **Status：** completed
- **Implementation：**（用户逐项点名，全部按字面执行）
  - **02 添加菜单**：删掉每个入口下的说明与菜单底部那句「只加到本地板面…」（只留入口名）。
  - **04 板内搜索**：删掉面板里的两段说明（「这不等于交给 QIO」与旧卡片迁移说明）。
  - **05 提交区**：删掉失败块下方那行红色保留说明（「重试只会从这次提交保存的快照恢复…」）。
  - **06 提交区详情**：**只留**「本次有效改动」这一块；保存状态、可见范围、材料读取状态、
    理解过程历史、草稿规则等说明全部不再渲染。
  - **07 操作说明**：整个入口（按钮 + 浮层）删除。
  - **11 对话帮助**：删掉其中的板面手势段（可见范围 / 媒体 / 附件 / 快捷键仍在）。
  - **12 对话流空态**：删掉「还没有消息。这里发送的文字会进入当前 QIO 会话…」。
  - **13 卡片元信息层**：删掉许可说明与「在组「…」」（只留状态与时间）；
    许可状态仍由卡片上的 `card-license` 徽章（未允许查看 / 允许 QIO 查看）与卡片工具栏承载。
  - **17 任务状态浮层**：删掉「待审批…运行中」那段说明。
- **Tests：** 受影响的断言按新界面更新（每条都注明是本次删除带来的口径变化）；
  其中三条**保证并未减弱**，只是换了承载处：失败原因仍在折叠区之外、
  许可状态仍可辨认（`card-license`）、旧阶段仍不与当前状态并列。
- **Known limitations（如实记录）**：本次删除移除了几处**如实说明类**文案 ——
  受理来源（「精确查证」）、可见范围与材料读取状态、详情里的较长诊断、理解过程历史。
  这些是用户明确要求删除的；如需恢复，改动集中在 SubmitCluster / ChatDock / AddMenu /
  BoardSearchPanel / BoardToolbar / BoardCard / IntentStatusPopover，可直接回退对应片段。
- **后续依赖：** 与 P41–P51 同一轮测试中发现。

<a id="ev-p51"></a>

### P51 — 窄窗口下工具栏不再被压塌（「详情压住查看过程」）（2026-10-14 第二十三轮）

- **Status：** completed
- **Implementation：**
  - 现象（用户报，附截图）：「详情」按钮压住「查看过程」按钮。
  - 根因：**P47 的回归**。P47 把工具栏上限改成「扣掉几何计划里的聊天宽度」，
    窄窗口下这个 420px 仍然被整块扣掉 —— 480 宽时上限只剩约 12px，
    工具栏塌成 18px、**提交区宽度变成 0**、高度 1318px，按钮在塌陷布局里互相压住。
  - 修法：新增 `--im-toolbar-chat-reserve`：宽窗口 = `min(--im-geo-chat-max-w, 40vw)`（P47 的意图不变），
    窄窗口（≤1024）= `--im-chat-reserve`（104 / 88px）。工具栏上限改用它。
- **Tests：** 新增 `frontend/src/interactive/__tests__/boardToolbarNarrow.test.ts`（源码契约守卫）：
  工具栏上限必须用 `--im-toolbar-chat-reserve`、不许直接扣 `--im-geo-chat-max-w`，窄窗口必须有换算。
  真实浏览器核对：提交区宽度 620 → 466、560 → 406、**480 → 326（原来 0）**、420 → 266（原来 0）；
  1400×900 工具栏仍是 16–948（P47 的效果没有被破坏）；480×600 截图确认按钮不再互相压住。
- **Known limitations：** 480 宽下失败原因文字列较窄（每个词一行），但不再互相遮挡；
  要更宽松的可读性需要用户手动放大窗口。
- **后续依赖：** 与 P41–P50 同一轮测试中发现。

<a id="ev-p50"></a>

### P50 — 板面 chrome 不再启动原生选择拖拽（画布不再被「Ctrl+拖拽」滚走）（2026-10-14 第二十二轮）

- **Status：** completed
- **Implementation：**
  - 现象（P41 记录、用户在测试中再次点名）：在板面上按住 Ctrl 拖动时，画布会一路向下滚。
  - 根因：**与 Ctrl 无关**。在非画布表面的板面 chrome（提交区 / 徽章 / 工具栏文字）上按下并拖动
    会启动浏览器**原生文本选择拖拽**，指针越过滚动容器边缘时 Chromium 触发选择自动滚动，
    把最近的滚动容器 `.board-viewport` 滚走 —— 实测从提交区拖到窗口底，
    `scrollTop` 从 0 跳到 **811**（卡片正文不会：卡片自己有 `preventDefault`）。
  - 修法（方案 A）：frontend/src/styles/interactive-shell.css（2026-10-26 已删除，新版公共层变量迁到 frontend/src/styles/layers.css） 里给互动舞台
    `main.im-stage` 加 `user-select: none`；需要选文字 / 复制的地方**显式开回来**：
    卡片正文（`[data-im="card-body"]`）、对话面板（`[data-im="chat-panel"]`）、
    `textarea` / `input` / `[contenteditable="true"]`（选择不是继承锁，子元素可以重新打开）。
    比逐区域 `preventDefault` 更彻底：新增 chrome 不会重新引入这个 bug。
- **Tests：** 新增 `frontend/src/interactive/__tests__/boardNoTextSelection.test.ts`（源码契约守卫）：
  舞台必须 `user-select: none`、卡片正文与对话面板必须开回 `text`、输入框 / 可编辑区必须 `text`。
  真实浏览器（Chrome 1400×900）核对：从提交区 / 工具栏 / 对话面板顶部 Ctrl+拖到窗口底，
  `scrollTop` 全部保持 0（修复前提交区那次是 0 → 811）；
  计算样式：舞台 / 提交区 / 工具栏 = `none`，卡片正文 / 对话面板 / 输入框 = `text`。
- **Known limitations：** 板面 chrome 上的文字不再能直接划选复制（卡片正文、对话、输入框不受影响）；
  需要复制 chrome 文案时用「操作说明」面板或卡片正文。
- **后续依赖：** 与 P41–P49 同一轮测试中发现；这是 P41 记录的那条未修问题的收口，至此十个问题全部完成。

<a id="ev-p42"></a>

### P42 — 对话窗口在短窗口下不再把输入框裁掉（2026-10-14 第十四轮）

- **Status：** completed
- **Implementation：**
  - 现象：窗口变矮（实测 1200×560）时，对话窗口的默认框被收敛到 238px，输入行被推到面板底边之外，
    再由 `.panel` 的 `overflow: clip` 裁掉 —— 发送键完全看不见，也没有任何入口能滚到它。
  - 根因两层：① frontend/src/components/interactive/ChatDock.vue（2026-10-26 已随旧互动展示层删除） 的 `.composer` 是 `min-height: 0`，
    面板一矮先压输入区；② `frontend/src/interactive/chatFrame.ts` 的 `CHAT_FRAME_MIN.h = 220` 是按
    「标题栏 44 + 输入区 92 + 阅读区 72」估的，实测这三段分别是 52 / 147 / 72，最小值本身就偏小。
  - 修法：`.composer` 给出必需的最小高度 96px（附件行 31 + gap 4 + 输入行 57 ≈ 92，留一点余量），
    面板变矮时**先让阅读区、再让帮助摘要**（帮助另有顶部入口，不会失去访问路径）；
    `CHAT_FRAME_MIN` 按实测分解抬到 260（内边距 24 + 标题栏 52 + gap 16 + 阅读区 72 + 输入区必需 92 ≈ 256）。
- **Tests：** frontend/src/interactive/__tests__/chatFrame.test.ts（2026-10-26 已删除，chatFrameState 发布语义测试保留） 的最小值用例改成按实测分解断言；
  frontend/src/components/interactive/__tests__/irl-a-chatDock.test.ts（2026-10-26 已删除） 增加源码守卫
  （`.composer` 必须声明不小于 92px 的最小高度）；`frontend/src/interactive/__tests__/irl-verify-chatframe.test.ts`
  里那条写死 580 的断言改为按 `CHAT_FRAME_MIN.h` 推导，避免数字过期。
  真实浏览器核对（Chrome）：1200×800 / 1024×768 / 1440×900 与修复前一致；
  **1200×560 面板仍是 238px，但输入行与发送键完整可见**（修复前两者都不可见）；
  800×600（文档规定的桌面最小窗口）与 1024×600 通过。
- **Known limitations：** 浏览器窗口矮到 480px 以下（低于文档规定的 800×600 桌面最小窗口）时面板只剩 158px，
  输入行仍会被裁掉约 16px；要再往下撑住，需要「按高度折叠附件行」这类布局规则，本轮未做。
- **后续依赖：** 与 P41 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p43"></a>

### P43 — 卡片局部工具栏不再压住卡片（2026-10-14 第十五轮）

- **Status：** completed
- **Implementation：**
  - 现象：卡片被选中后，局部工具栏会**整块落在卡片内部**（实测 1200×500 窗口：卡片 104–508、
    可视区 111–500，工具栏落在 442–478），用户报告「他不应该在下面的时候挡住卡片」。
  - 根因：`frontend/src/components/interactive/BoardCanvas.vue` 的 `placeOverlay` 用
    `viewRect.bottom − 30` 夹下方位置 —— 既没算工具栏自身高度，也看不见「落在卡片下半部分」，
    而当时的判定只检查「是否碰到卡片顶边」，于是这种重叠一路放行。
  - 修法：把落点决策抽成纯函数 `frontend/src/interactive/overlayPlacement.ts`（先上方、后下方，
    两者都要求整个工具栏在可视区内；竖向两边都放不下时挪到卡片横向之外，右侧优先），
    组件只负责把结果换算到 offsetParent 坐标。契约 §8.1 补上这条落点规则。
- **Tests：** 新增 `frontend/src/interactive/__tests__/overlayPlacement.test.ts`：上方放得下 / 顶到上沿放下方 /
  底边贴近下缘不许被夹回卡片 / 卡片高于可视区时挪到横向之外 / 横向也没地方时保底可见。
  真实浏览器核对（Chrome）：1200×800 仍在上方（与修复前一致）；**1200×500 与 1000×430 从「压住卡片」
  变为「卡片右侧、完全不相交」**，且工具栏完整落在可视区内。
- **Known limitations：** 卡片横向也占满可视区（几乎没有这种卡片）时只能夹进可视区保底，此时压住卡片无法避免；
  工具栏仍挂在带 `transform: scale()` 的 `.board-surface` 内（P40 记录的已知限制：画布缩放 ≠ 1 时
  工具栏自身随画布缩放、行内坐标口径不一致），本轮未改。
- **后续依赖：** 与 P41 / P42 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p44"></a>

### P44 — 星球不再为空槽画融合环（2026-10-14 第十六轮）

- **Status：** completed
- **Implementation：**
  - 现象：星球上出现一圈圈「里面什么都没有」的融合环（用户报告「星球这里多了三圈圆环」）。
  - 根因：`frontend/src/composables/usePlanetScene.ts` 把展示窗口的**槽位**直接当成环锚点
    （`slotDirs.map(... w: 1)`），空槽既没有圆点也没有标签，却带着权重 1 参与 smooth-min 融合；
    而空槽的占位方向都是 `(0,1,0)`，多个空槽的环因此叠在同一处，看起来就是一组很实的环。
  - 修法：新增纯函数 `ringAnchorsForSlots`（`frontend/src/planet/topicData.ts`）——只有真的有话题的槽位
    权重为 1，空槽用与「未使用 uniform 槽」同一个哨兵 `EMPTY_SLOT_WEIGHT = -100` 中和
    （场项变成 `ang + 100·rL`，比三层环半径 0.14 / 0.22 / 0.34 大两个数量级，任何方向都不与环层相交）；
    整窗同步与单槽替换（槽位变空）都走同一条规则。设计规范 §4.3 补上「环属于话题，不属于窗口槽位」。
- **Tests：** 新增 `frontend/src/planet/__tests__/ringAnchors.test.ts`：空槽权重被中和且下标仍对应槽位；
  环所在方向上「有话题时正好落在环上、空槽中和后远离所有环」；中和的空槽不会把真实话题的环推开。
  真实浏览器 A/B（Chrome，1536×1145，开启「减少动画」以固定画面）：
  旧实现 vs 修复后 —— 环像素总数 12273 → 6328，空槽占位方向所在的上半部 8534 → 2589，
  **真实话题所在的下半部 3739 → 3739（完全不变）**。
- **Known limitations：** 本轮只修「空槽画环」；话题本身为空（`fragment_count = 0`）但仍在展示窗口里时，
  它依然有自己的环与圆点（这是「话题存在」的表达，未改）。
- **后续依赖：** 与 P41–P43 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p45"></a>

### P45 — 图片卡改为「以图为主」的封面式呈现（2026-10-14 第十七轮）

- **Status：** completed
- **Implementation：**
  - 需求（用户在测试中提出并逐项确认）：图片卡应当把**图片作为卡片背景**，而不是「标题 + 说明 +
  140px 缩略图 + 查看按钮 + 一段解释」的文字卡；图片在卡片里的视觉占比必须成为主体。
  - 范围：`kind="image"` 的卡片，以及**附件是可显示图片**的 `kind="file"` 卡片（判定用与预览组件
    同一个 `attachmentPreviewPlan`，两边不会各说各话）。
  - 常态与折叠态：`frontend/src/components/interactive/CardAttachmentPreview.vue` 新增
    `variant="cover"` —— 图片 `object-fit: cover` 铺满整张卡（`position: absolute; inset: 0` +
    `border-radius: inherit`），上下两条 `--bg-surface` 派生蒙版保证文字对比度；卡片上只保留
    标题 + 一行补充说明 + 右下角「查看」浮层按钮，附件信息行与缩略图让位（阅读态仍完整显示）。
  - **编辑态与阅读态不铺封面**：那两个状态的主体分别是表单与真实预览。
  - 封面层 `pointer-events: none`（只有「查看」自己接事件）：卡片拖动 / 选中 / 双击手势照旧；
    背景图是装饰（`aria-hidden` + 空 alt），卡片可访问名称与阅读态预览的替代文本不变。
  - 契约 §16.3 补上这条规则；blob 通道与生命周期与默认变体完全共用，没有第二条取字节路径。
- **Tests：** 新增 `frontend/src/components/interactive/__tests__/image-cover-card.test.ts`：
  常态封面 + 标题 + 一行说明 + 「查看」、不再出现附件信息行与缩略图；封面图 `aria-hidden` + 空 alt；
  非图片附件的文件卡不铺封面；折叠态保留封面带；编辑态与阅读态不铺封面；模板完整性守卫
  （属性被挤成文本节点时立刻失败）。真实浏览器核对（Chrome 1400×900）：封面 385×402 铺满
  387×404 的卡片、「查看」51×25 完整落在卡内且可见、说明与卡片状态行互不重叠。
- **Known limitations：** 封面按 `object-fit: cover` 裁切（可能裁掉图片边缘）；没有给「按比例完整显示」
  的切换入口。卡片极小时（`is-compact`）标题与说明按既有规则让位，封面仍在。
- **后续依赖：** 与 P41–P44 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p46"></a>

### P46 — 卡片坐标夹在画布范围内（页眉不再「吃掉」卡片顶部）（2026-10-14 第十八轮）

- **Status：** completed
- **Implementation：**
  - 现象：卡片可以被拖到板面**顶边之外**（实测某张卡 `y = −63.84`），它的顶部落在滚动区外，
    被页眉那一带遮住、既看不见也够不到；用户报告「页眉挡住板面上方，一部分卡片被截断，
    有些卡片还能放进被遮住的地方」。
  - 根因：板面**没有任何一处**把卡片坐标约束在画布内 —— `dropCard` 直接写 `card.x / card.y`，
    `addCard` 直接收调用方给的坐标，`updateCard` 也不夹取；而滚动范围被 `clampScroll` 限制在
    `[0, 内容 − 视口]`，画布原点之外的内容**永远滚不到**。
  - 修法：`frontend/src/interactive/board.ts` 导出 `BOARD_SURFACE_W/H`（画布尺寸的唯一事实源，
    BoardCanvas 改为引用同一对常量）与 `clampCardRect`（尺寸先收敛到画布内，再夹左上角）；
    新建 / 拖动落下 / `updateCard` 都走它，`normalizeCard` 也走它 —— 于是**已经存成负坐标的卡片
    在下次加载时自动回到画布内**，不会一直卡在「被遮住」的状态。契约 §8.2 补上这条不变量。
- **Tests：** 新增 `frontend/src/interactive/__tests__/boardSurfaceBounds.test.ts`：
  拖到左上之外夹回原点、拖到右下之外夹到「画布 − 卡片尺寸」、范围内一个像素都不改、
  新建卡片的负坐标同样被夹、`updateCard` 既不能挪出画布也不能把尺寸撑出画布。
  真实浏览器核对（Chrome 1400×900）：加载后 `minY = 0` 且**没有任何卡片在视口之上**
  （修复前那张卡是 `−63.84`）；把一张卡从可见处往窗口顶拖，落下后 `y = 0`（不是负数）。
- **Known limitations：** 只约束画布边界，不改变卡片之间的重叠规则；`folded` 卡片的显示高度
  与状态高度不同，夹取用的是状态里的 `h`。
- **后续依赖：** 与 P41–P45 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p47"></a>

### P47 — 对话窗口随窗口恢复；底部工具栏左对齐让出右下角（2026-10-14 第十九轮）

- **Status：** completed
- **Implementation：**
  - 现象（用户报告）：改窗口大小 / 长宽比再恢复时，对话窗口**不跟着恢复**；而且它被下方工具栏
    「卡在上方」，右下角一直留白。用户明确希望：**工具栏尽可能向左缩小**，把右下角让出来。
  - 根因一：窗口缩小时把「收敛后的框」直接写回**当前生效框**，窗口放大回来时已经没有
    「用户原本想要的框」可恢复 —— 实测 520 → 244，窗口恢复后仍停在 260。
    修法：frontend/src/components/interactive/ChatDock.vue（2026-10-26 已随旧互动展示层删除） 把**用户框**（`preferredFrame`，
    唯一落盘的那份）与**生效框**（`frame`）分开；窗口变化只重新推导生效框
    （`convergeChatFrame(preferredFrame, area)`），只有用户拖动 / 调整尺寸才更新用户框。
  - 根因二：工具栏在「扣掉 132px 聊天保留宽度后的剩余空间里居中」并固定上限 1180px
    （`components/interactive/BoardToolbar.vue` + `styles/interactive-shell.css` 各一份），
    对话窗口的可用区又把「工具栏顶边」当**整行**边界。
    修法：工具栏改成**内容宽度 + 左对齐**，上限按几何计划的聊天宽度
    （`--im-geo-chat-max-w`）扣掉；可用区改成**只在横向真的相交时**才让位
    （`measureArea` 的 `toolbarReachesDock` + 逐框复核的 `avoidToolbar`）。
  - 契约补上这两条（工具栏布局 + 用户框/生效框分离）。
- **Tests：** 既有套件继续通过（含 `irl-c-overlay-chat-frame` 的几何计划用例、`chatFrame` 的收敛用例）。
  真实浏览器核对（Chrome，1400×900 → 900×520 → 恢复）：对话窗口 520 → 244 → **恢复 520**；
  工具栏 16–948（932 宽，内容宽度左对齐）与对话窗口 956–1376 **横向不相交**；
  对话窗口底边从 718 延伸到 **828**（右下角不再留白）。
- **Known limitations：** 工具栏宽度由内容决定，提交区文字很长时会在上限处换行（不截断）；
  窗口极窄（≤1024px）时工具栏仍会退化成接近整行，此时对话窗口按老规则让位。
- **后续依赖：** 与 P41–P46 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p48"></a>

### P48 — 文件与图片合并成同一种材料卡（2026-10-14 第二十轮）

- **Status：** completed
- **Implementation：**
  - 需求（用户在测试中提出并逐项确认）：互动模式不再区分「文件 / 图片」两种卡片，
    卡片样式**统一按文件类型**考虑。
  - `frontend/src/interactive/board.ts`：`ADDABLE_CARD_KINDS` 收敛成 `["text", "file"]`；
    `normalizeCard` 把遗留的 `kind="image"` 逐张迁移成 `file`，并把 `meta.image` 搬到 `meta.file`
    （老键保留，读老数据仍可用；与历史上 code / url → text 同一套做法）。
  - `frontend/src/interactive/previewPlan.ts` 新增 `materialTypeLabel` / `attachmentDisplayName`：
    类型标签按**附件类型**显示（图片 / PDF / 表格 / 演示文稿 / 文档 / 文本 / 代码 / 其它，
    没有附件时显示「文件」）。`BoardCard` 的类型标签改用它。
  - 样式沿用 P45 的封面式判定（"附件是可显示图片"，本来就与 kind 无关）→ 图片附件自动封面、
    其余走常规材料卡，不需要额外分支。
  - 后端无需改动：已核对 `backend/src/agent/interactive/materials.py` 明确同时处理
    `kind="image"` 与「`kind="file"` 但附件是图片」两种情况。
  - 契约 §1 的 kind 表与 §16.3 的卡片规则同步更新。
- **Tests：** 新增 `frontend/src/interactive/__tests__/materialType.test.ts`：菜单不再提供图片、
  遗留 image 迁移成 file 且 meta 搬家（幂等）、类型标签按附件类型显示。
  既有测试文件按新契约更新（断言"三类入口 / kind=image"改为两类入口与 file，
  附件断言由 `meta.image` 改为统一的 `meta.file`）。
- **Known limitations：** 迁移发生在归一化路径（新建 / 写入 / 客户端加载）；服务器直接返回的
  遗留 `image` 卡片在内存里会保持 `image` 直到下一次写入 —— 但呈现与标签都与 kind 无关，
  用户看到的完全一致（后端两种都认）。
- **后续依赖：** 与 P41–P47 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p49"></a>

### P49 — 详情默认收起；新建文字卡默认提交给 QIO（2026-10-14 第二十一轮）

- **Status：** completed
- **Implementation：**
  - 需求（用户在测试中提出）：详情默认收起；文字卡片默认提交给 QIO。
  - **详情**：`frontend/src/components/interactive/SubmitCluster.vue` 去掉「要补充 / 理解失败时
    自动展开详情」的规则（原来板面底部会常年挂着一大段过程文字）。
    失败原因（`reason`）与保留说明（`retention`）本来就在折叠区**之外**（契约 §11.2 的分层口径），
    默认仍然可见，不会藏住重要信息；过程详情只在用户点「查看过程」时展开。
  - **文字卡默认提交**：新建文字卡 `checked = true` —— `addTextCard`、`addCard` 的兜底
    与添加菜单（`AddMenu.vue` 的 `add()`，原来显式传 `checked: false`）三处统一；
    添加菜单提示文案由「默认未许可」改为「默认提交给 QIO（可取消）」。
    用户仍可在卡片工具栏取消勾选（取消后 QIO 看不到卡内文字、链接与代码，提交也不带上它）。
    **只改新建卡片的默认值**：已有卡片保持原样，不悄悄改已保存的许可意图。
    材料卡不受影响（它们本来就是「默认在本次允许查看范围内」）。
- **Tests：** 既有用例按新默认更新（新建文字卡默认值、许可徽章文案、添加菜单提示文案、
  搜索面板要显式建「未勾选」的注释、`addTextCard` 默认值、未许可语义用例显式关掉勾选）；
  「需要补充」用例改为断言详情**不**自动展开。
- **Known limitations：** 详情收起后，失败原因只在提交区首行显示（完整过程要点开「查看过程」）。
- **后续依赖：** 与 P41–P48 同一轮测试中发现；P41 记录的另一处未修问题（板面非表面区域缺 `preventDefault`
  导致原生选择自动滚动）仍未处理。

<a id="ev-p65"></a>

### P65 — 图片展示简化：图片统一为文件卡附件、常态即完整展示（2026-10-15 第三十七轮）

- **Status：** completed
- **Implementation：**
  - 需求（用户在测试中提出并逐项确认）：互动模式里的图片不再是一种卡片，而是**文件卡关联的附件**；
    图片在卡片里**常态即完整显示**（等比、不裁切、不出卡片内滚动条），
    卡片内不再有「展开预览 / 收起预览」，也不再保留旧图片卡的迁移与兼容回退。
  - **统一为文件卡附件**：`kind="image"` 从前端类型（`frontend/src/interactive/types.ts` 的 `CardKind`）、
    卡片默认值、创建 / 展示 / 编辑 / 保存 / 提交 / 状态分支里删除；卡片侧读附件**只看 `meta.file`**，
    不再回退 `meta.image`（`frontend/src/interactive/materials.ts`、`previewPlan.ts`、
    `attachmentPreview.ts`、`drafts.ts`、`submission.ts` 一并收敛）。添加菜单只剩「文字注释 / 文件」，
    附件是不是图片由**文件本身**决定；图片附件的判定只有一份口径
    `frontend/src/interactive/materials.ts` 的 `cardAttachmentIsImage`（store 与组件共用）。
  - **常态即完整展示**：`frontend/src/components/interactive/CardAttachmentPreview.vue` 的封面变体改成
    `object-fit: contain`（留白走 `--bg-inset`），去掉上下大面积蒙版与重复说明，只留一行真实说明 + 「查看原图」；
    图片层不吃指针事件、禁止浏览器原生图片拖动；卡片尺寸 / 位置仍由用户设置（`card.w/h`），
    不因图片加载、选中或查看原图而重排。
  - **图片不进卡片内展开列表**：`frontend/src/stores/interactive.ts` 的 `toggleCardPreview` 在入口拒绝图片
    （返回未展开、不假成功），`expandedCardIds` / `previewExpandedCount` 过滤图片，
    板面变化时重新判定并只移除「已变成图片」的 id（`flush: "sync"`，界面不会有一帧把图片画成阅读态）；
    `BoardCard.vue` 的图片文件卡不再渲染展开入口、不挂 `CardInlinePreview`，
    `CardInlinePreview.vue` 的图片阅读分支删除（PDF / Office / 代码 / markdown 原样保留）。
  - **「查看原图」复用既有 `openAttachment`**（带认证 fetch / 桌面原生打开）：不新增高清接口、
    不挂第二套图片查看器；解码失败（文件损坏 / 不是真图片）、取字节失败、文件丢失、超限
    都在**原图片区域**显示真实原因，并给出重试（重走既有 blob 加载）/ 查看原图 / 重新关联附件入口。
  - **后端同口径**：`backend/src/agent/interactive/models.py` 的 `CARD_KINDS` / `MATERIAL_KINDS`、
    `interactive/materials.py`（`resolve_images` / `_deliverable_image` / `_image_fact` / `_media_attachment`）、
    `api/preview_routes.py` 的 `_card_attachment_id` 全部只认 `meta.file`，无调用方的 `_image_entry` 分支删除；
    **保留** `image_delivered` / `image_unsupported` 的视觉交付契约（见 `docs/interactive-vision-contract.md`）。
  - **可达性回归修复（真实应用核对发现）**：封面模式下 `.card-body` / `.card-head` / `.card-meta` 画在封面层之上，
    `.card-body` 又是可命中的空容器，真实指针点不到「查看原图 / 重试 / 重新关联」
    （`elementFromPoint` 命中 `card-body`）；改为封面模式下正文层让开指针命中、只对真正需要交互的子树放行
    （草稿 / 冲突提示仍可见可点，不靠移动 z-index 解决），并补源码守卫。
  - **删除的旧分支**：旧图片卡迁移成 `file` / `meta.image` 搬到 `meta.file`（含老键回退）、`meta.image` 读取、
    图片的 `object-fit: cover` 裁切展示与「查看」浮层文案、图片的卡片内阅读态与 `CardInlinePreview` 图片渲染分支、
    前后端接口与状态分支里的 `kind="image"`。
  - **保留**：文件材料的附件关联 / 上传 / 重新关联 / 打开；其它材料（文字卡、PDF / Office / 代码 / 文本）
    的展开阅读、临时布局与阅读位置服务；模型视觉输入与 `image_delivered` / `image_unsupported` 事实。
- **Tests：** 前端定向用例 `frontend/src/interactive/__tests__/imageCardPreviewBlocked.test.ts`、
  `frontend/src/interactive/__tests__/board.test.ts`、`frontend/src/interactive/__tests__/materialType.test.ts`、
  `frontend/src/interactive/__tests__/attachmentPreview.test.ts`、`frontend/src/interactive/__tests__/previewPlan.test.ts`、
  `frontend/src/components/interactive/__tests__/textCardUnified.test.ts`、
  `frontend/src/interactive/__tests__/recovery-a-n6-draft-input.test.ts`、
  `frontend/src/components/interactive/__tests__/image-cover-card.test.ts`、
  `frontend/src/components/interactive/__tests__/CardAttachmentPreview.test.ts`、
  `frontend/src/components/interactive/__tests__/CardInlinePreview.test.ts`、
  `frontend/src/components/interactive/__tests__/recovery-a-n6-board-card-restore.test.ts`、
  `frontend/src/components/interactive/__tests__/recovery-a-integration-n6-store-input.test.ts`、
  `frontend/src/components/interactive/__tests__/scroll-board-viewport.test.ts`、
  `frontend/src/components/interactive/__tests__/scroll-horizontal-fit.test.ts`、
  `frontend/src/components/interactive/__tests__/image-card-simplification.test.ts`；
  后端 `backend/tests/test_interactive_materials.py`、`backend/tests/test_interactive_board.py`、
  `backend/tests/test_interactive_vision.py`、`backend/tests/test_interactive_understanding.py`、
  `backend/tests/test_preview_api.py`、`backend/tests/test_interactive_intents.py`、
  `backend/tests/test_text_license.py`、`backend/tests/test_text_migration.py`、
  `backend/tests/test_frozen_materials_packaging.py`。
  完整前端 / 后端套件与 `npx vue-tsc --noEmit` 由 Lead 本轮各跑一次。
- **验证：** 后端定向用例全部通过；前端定向用例全部通过；
  `python scripts/check_docs.py` 与 `python scripts/check_docs.py --selftest` 通过。
  真实应用核对由独立验收子任务在隔离端口执行（含封面按钮真实命中）。
- **Known limitations：**
  - 遗留 `kind="image"` 数据**不做迁移 / 自动转换 / 兼容恢复**：加载归一化时按未知 kind 的既有兜底落到文字卡，
    旧图片卡上的附件关联不再显示；需要保留旧图的板面必须手动重新关联附件。
  - 图片不再有卡片内阅读态：超长图在卡片可用空间里等比缩小后细节较小，看细节要走「查看原图」；
    这是本轮的取舍，不是缺陷。
  - 封面模式下卡片正文层不再接收指针（事件穿到封面与卡片本身），卡片正文里的交互只保留显式放行的子树
    （草稿 / 冲突提示、头部按钮）；本轮未做真机 Tauri 壳内复验。


<a id="ev-p66"></a>

### P66 — 结果卡 Markdown、几何权威化与续用协作（2026-10-15 第三十八轮）

- **Status：** completed
- **Implementation：**
  - 需求（用户在测试中确认的 P1 缺口 + 本轮集中修复）：①结果卡真正解析并显示 Markdown；
    ②放大、平移、展开阅读与浮层变化不再让卡片自动移位、跳动或新重叠；③新建 / 移动卡片有可靠落点与尺寸保护；
    ④QIO 获得获准范围内的几何信息，能提出有依据的相对布局；⑤用户许可后的结果卡可作为后续提交依据；
    ⑥同一提交批次内新生成的卡片与组可被后续已批准操作引用；⑦用户要求实际排列时排序真的改变卡片位置。
    契约见 `docs/interactive-mode-contract.md` §17（取代 §1.4 的 reply 行、§15.1 / §15.2 的临时槽位口径、§15.6 相关已知限制）。
  - **F1 正式几何唯一权威**：`frontend/src/interactive/cardLayout.ts` 的 `planExpandedLayout` 退化为**恒等映射**
    （`slots` 逐字段等于正式矩形、`displaced` 恒空）；删除 `expandedRect` 的视野夹取与
    `displaceLegacy` / `displaceEnhanced` / `pushAway` / `candidateMove` / `MAX_DISPLACE_ROUNDS` 的生产用法；
    `BoardCanvas.vue` 删除 `layoutPlan` / `expandedSlots` / `userSizedCards` / `isTemporaryDisplay` /
    `previewRectOf` / `resizeAreaFor`，`BoardPreviewLayer.vue` 删除 `expandedSlots` 输入与 `preview-expanded` 容器。
    缩放 / 平移 / 窗口变化 / 聊天窗口 / 工具栏 / 审批浮层开合不再改变卡片坐标、尺寸、组成员与成员顺序；
    展开阅读只切卡内呈现；卡片可大于视野或部分在屏外；只有用户点击「定位／完整查看」时才一次性调整视野
    （大卡只对齐左上角，不两边轮流对齐）。`EXPANDED_PREVIEW_SIZE` 标 deprecated 且无生产引用。
  - **F2 统一几何约束服务**（新 `frontend/src/interactive/geometry.ts`）：`resolvePlacement`（拉伸走 bounded：
    只把被拉伸的边停在邻卡边界 − 间距，绝不移动别的卡片；移动 / 新建走 free：确定性找附近空位）、
    `clampCardSize`（180×96 .. 1600×1200，**视野不是上限**）、`placeRelative`。
    拖动 / 拉伸期间关闭几何过渡，预览与提交共用同一入口（所见即所得）。
  - **F3 结果卡 Markdown**：`frontend/src/components/interactive/BoardCard.vue` 的 `kind="reply"` 正文本体改用既有
    `frontend/src/components/MarkdownContent.vue`（`source = card.content`，不传 reveal），支持标题 / 加粗 / 斜体 /
    删除线 / 普通与有序列表 / **任务列表** / 引用 / 链接 / 行内代码 / 代码块 / 表格；
    `card.content` 仍是 Markdown 原文，「复制原文」给完整原文，代码复制保留代码原文；历史普通文字结果照旧显示。
    表格 / 代码 / 长链接不撑宽卡片、不引入横向滚动；沿用 `markdownPipeline` 转义与 `isSafeExternalUrl` 白名单。
    结果撰写提示词明确允许用 Markdown 组织结果（`backend/src/agent/interactive/prompts.py`）。
  - **F4 结果卡续用**：`models.CHECKABLE_KINDS` 加入 `reply`，`visible_except_deleted` 对结果卡取用户的
    整卡许可（新结果卡默认未许可，许可持续有效，隐藏 / 删除 / 取消许可立即退出范围）；
    `submission.diff_states` 引入 `result_added` / `result_updated`（载荷带正文与来源）；
    `understanding.build_context` 交付可见结果卡的完整正文与 `meta.reply` 来源
    （intentId / understandingId / executionId / updatedAt）。前端 `board.ts` / `submission.ts` /
    `stores/interactive.ts` 同步许可判定、可见范围计数与勾选显示。
  - **F5 批次内类型化临时引用**（`card:<symbol>` / `group:<symbol>`，裸符号按卡片）：
    新增 / 成组操作可声明 `ref`，只能引用**同一意图内更早声明、类型正确**的符号；
    `understanding._validate_operation` 先收集声明再校验引用（拒绝不存在 / 重复 / 前向 / 自引用 / 跨意图 /
    类型错误 / 未获准）；正式对象 id 由服务端在 `execution.build_plan` 稳定分配，重复批准与重试不重复创建；
    审批预览与执行后暴露同一份符号 → 正式对象映射。
  - **F6 几何上下文**：提交载荷可带冻结视图（板面坐标的可见区域 + scale），
    `understanding.build_context` 增加 `geometry{unit, unitNote, view, cards, groups}`，
    **只覆盖本次获准范围**；量不到时如实为 `null`；纯缩放 / 平移 / 浮层变化不构成新意图、不调用模型。
    画布在 `BoardCanvas.vue` 里发布 scale（`interactive/submission.ts` 的显示态桥）。
  - **F7 新建落点与相对摆放**：新 `backend/src/agent/interactive/placement.py` 统一落点与尺寸
    （默认 reply 320×240 / text 260×170；显式 `x/y` 生效且冲突时确定性找附近空位；省略时用
    `place{relativeTo,side,gap}` 的相对摆放或冻结视图内的空白落点；**禁止默认 (0,0)**）；
    审批预览与执行共用同一函数与同一冻结视图。
  - **F8 两种排序**：`order_group` 不带 `arrange` 只改逻辑顺序（文案明确说明）；
    带 `arrange:"row" | "column"` 时真实写入成员 `x/y` 并更新组框。
- **Tests：** 前端 `frontend/src/interactive/__tests__/geometry.test.ts`（新增）、
  `frontend/src/interactive/__tests__/c-continuity.test.ts`（新增）、
  `frontend/src/components/interactive/__tests__/iml-b-reply-markdown.test.ts`（新增）、
  `cardLayout.test.ts` / `board.test.ts` / `irl-c-layout.test.ts` /
  `components/interactive/__tests__/{cardExpandLayout,irl-c-canvas,irl-verify-size-semantics,cardToolbarAnchor,fix025-connect-resize,fix025-independent-verify,irl-verify-panzoom-draft}.test.ts`
  （按 §17 改写被否定的旧行为断言：展开放大与让位、视野夹取、视野上限、展开中只提交 `{w,h}`）。
  后端 `backend/tests/test_interactive_{submission,understanding,execution,intents,board,verify}.py`、
  `backend/tests/test_text_license.py`。完整前端与后端套件由 Lead 在集成完成后各跑一次。
- **验证：** 全量前端与全量后端套件、`npx vue-tsc --noEmit`、`python scripts/check_docs.py` 由 Lead 执行；
  真实浏览器验收（headless）由独立验收子任务执行，证据见 `_iml-evidence/`。
- **Known limitations：**
  - 结果卡正文没有前端展示层长度上限，因此没有前端截断标记；后端上下文对结果卡正文有上限并带
    `textTruncated` 显式标记（前端不截断，故不会把围栏 / 列表 / 表格截成半段）。
  - 拖动落点仍由 `frontend/src/interactive/board.ts` 的既有下落策略负责（为保留「拖到卡片上自动成组」
    的显式分组语义）；`geometry.ts` 覆盖拉伸与新卡落点，QIO 移动 / 审批预览在服务端复用同口径。
  - 本轮不扩展通用工具调用、不开放删除 / 隐藏 / 改用户已有卡片正文 / 替用户改许可，不纳入其他 P2 外观功能。
  - 桌面壳（Tauri）内未复验；浏览器验收为无头 Chromium（受「不在桌面开窗」约束）。

<a id="ev-p67"></a>

### P67 — v0.2.9 打包台账（2026-10-15 第三十九轮）

- **Status：** completed
- **范围**：把第三十八轮（P66）的互动模式集中修复合并进 main、版本号升到 0.2.9、产出**带更新签名**的 Windows 安装包。
  本轮先打包、再发布：安装包产出并通过闸门后，已创建 GitHub Release `v0.2.9` 并上传安装包 / 签名 / 更新清单。
- **版本号**：`backend/pyproject.toml`、`backend/src/agent/__init__.py`、`backend/src/agent/api/server.py`、
  `backend/uv.lock`、`frontend/package.json`、`frontend/package-lock.json`、
  `frontend/src-tauri/Cargo.toml`、`frontend/src-tauri/Cargo.lock`、`frontend/src-tauri/tauri.conf.json`
  全部 0.2.8 → 0.2.9。
- **提交**：`22a4651a`（`chore(release): v0.2.9 版本号与发布说明`，内容含 `fix/interactive-markdown-layout-continuity` 的全部改动）。
- **产物**：`dist/QIO_0.2.9_x64-setup.exe`（sha256 `c732ca5b…`）、`QIO_0.2.9_x64-setup.exe.sig`、
  `latest.json`、`QIO_0.2.9_x64-setup.exe.build.json`、`SHA256SUMS.txt`；
  sidecar `qio-backend-x86_64-pc-windows-msvc.exe`（58.6 MB）。
- **发布闸门**：18 项全部 PASS —— 含 `installer.sig` / `latest.json.signature` 的 key id 与内嵌公钥一致、
  `sidecar.fresh`（与 release 后端逐字节一致）、`models`（内置模型与清单一致）、`nsis.payload`（含 0.2.9）、
  `repo.commit`。记录见 `docs/releases/release-history.jsonl`。
- **验证（本轮只跑一次全量）**：前端 `npx vitest run` 全绿；`npx vue-tsc --noEmit` 0 错误；
  `python scripts/check_docs.py` 通过；后端 `uv run --frozen --no-sync pytest -q` 全绿。
- **Known limitations：**
  - 应用内更新链路（真实签名产物 + 真实更新源）未做端到端验证；闸门输出里列出的真机人工清单
    （安装 → 首次启动 → 打包后端启动 → 内置模型就位 → … → 更新 → 卸载）仍待执行。
  - 更新清单已随 Release 上传（`latest.json` 指向 tag `v0.2.9`）；客户端能否取到更新取决于其更新源与网络，本轮未做端到端更新验证。
  - 第三十八轮自身的已知限制见 P66。
