<!--
历史归档 A08 — log-2026-09-21-to-10-02-reliability.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 2173–2938 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="log-fragment-redesign-20260921"></a>

## 本轮变更：Fragment 重设计（2026-09-21 起）

> 任务书：`docs/superpowers/specs/2026-09-21-fragment-redesign-spec.md`
> 实施计划与逐条清单：`docs/superpowers/plans/2026-09-21-fragment-redesign.md`
> 配套笔记：写入入口清单、分段边界评测报告（`docs/superpowers/notes/`）

这一轮把「一轮对话属于哪个 Topic / Fragment」从「写入时临时看 Anchor」改成**持久绑定**，
并把封存、派生数据、历史路径、分段边界逐层拆开。按阶段记状态（口径同上表）：

| 阶段 | Status | 说明 |
| --- | --- | --- |
| 1 固定轮次归属 + 安全接续 | completed | 绑定与接续意图两张表；点击历史只登记、执行时才原子交接；队列顺序与幂等有测试；接续提示与取消已上界面。**工具自己换话题是唯一受控例外**：`create_topic` / `switch_topic` 整轮跟着走，用户导航仍一步不动 |
| 2 封存与派生分开 | completed | 派生任务表（退避、重启恢复、幂等）；封存不等模型；摘要失败不影响对话；索引失败不再回滚封存 |
| 3 历史关系与路径上下文 | completed | 祖先链（深度/环保护）、路径前提与「仅参考」标注、知识与其他话题实体卡的范围标注、旧数据迁移 16 |
| 4 边界策略与容量 | partial | 确定性规则（容量 / 明确开工 / 短确认 / 同阶段修正）可运行、三档模式（off/shadow/enabled，默认 shadow）、离线评测；**Embedding 语义信号只做到「有模型就观察」**，尚未校准 |
| 5 界面适配 | partial | 接续提示与取消、设置页分段文案与单段长度已完成；生成中改选等状态有实现但视觉重检未全部覆盖 |

**阶段 1 的缺口与修复（2026-09-22 · 工具导航归属）**：阶段 1 把「本轮归属在轮前
固定」落到绑定上时，把「模型自己用 `create_topic` / `switch_topic` 换话题」和
「用户在本轮跑着的时候改导航」一起排除了 —— 于是建话题的那一轮（用户提问 +
助手回答）留在**上一个**话题里：新话题的历史从第二轮才开始，追问看不到前提，
`memory_search` 也搜不到（索引在片段封存时才生成）。现在把两者按来源分开：

- 工具在 turn 派生的 task 里执行，能读到本轮的 `turn_id`；另一个请求（用户导航）
  读不到，所以登记不上 —— 判定不靠 trace（trace 可关闭，靠它会静默退化）。
- 工具换话题登记在 `services/navigation.py`（`note_tool_navigation`），由
  `services/turn_orchestrator.py::persist` 在写回答前落实：先把「本轮自己的工具
  换过话题」当成一次受控改向（`TurnBindingService.rebind_topic_from_tool_nav`，
  只允许 `write_state='open'`），再把用户消息搬进新话题的开放片段
  （`MemoryWriter.move_message`，两个片段的 `start/end_message_id` 都按实际消息
  重算）。两个前提缺一不可：Anchor 仍停在那个话题、本轮绑定还没收尾；任何一条
  不成立都退回原绑定（目标片段由 `get_or_create_open` 懒创建）。
- 用户导航、失败/取消、`continue_from_fragment`（只影响后续提交）行为不变。
- Tests：`backend/tests/test_tool_nav_rebind.py`（工具建话题 / 工具切话题 / 本轮内
  用户导航三条），并同步更新了 `test_turn_short_term.py`、
  `test_p7_message_uniqueness.py` 里原先把旧行为写死的断言。

**向量模型（2026-11-30 起为独立模型包）**：只用 **fp32** ONNX（`model.onnx`，90.5MB），不做档位切换。
构建前用 `scripts/models/fetch_model.py` 把模型（含清单、许可证、声明）落到 `.build-tmp/models/`，
再由 `scripts/models/build_model_pack.py` 打成内容寻址的模型包（`models.json` + `<sha256>.zip`，
产物目录结构与 OSS 一致）；安装包**不再内置模型**（`bundle.resources` 已无 `resources/models`），
体积因此从约 123MB 降到约 73MB。客户端「首启下载模型包」属于 M2，尚未落地 ——
在此之前从本分支构建的新装机器会退回 BM25，已有安装（数据目录里已有模型）不受影响。
桌面壳仍按内容指纹把模型就位到数据目录并注入 `QIO_MODELS_DIR`，失败不阻塞启动（退回 BM25 并写日志）。
向量缓存按「身份 + 维度」过滤。清单生成：`scripts/models/write_manifest.py`；
自检与 fp32/int8 对比：`scripts/models/onnx_ab.py`。

**已知限制（不粉饰）**

- 语义阶段切分没有经过校准，默认不实际切分；Embedding 只做观察与降级；
- 进程重启后**排队中的消息**不会自动恢复（队列未持久化）；
- 旧数据里 `relation_type='unknown'` 的片段没有路径隔离能力；
- 打包时需附模型许可证与 NOTICE（上游 BAAI/bge-small-zh-v1.5 为 MIT）。

---

<a id="log-tool-call-history-20260924"></a>

## 本轮变更：工具调用历史（2026-09-24）

> 设计：`docs/superpowers/specs/2026-09-24-tool-record-history-design.md`
> 计划：`docs/superpowers/plans/2026-09-24-tool-record-history.md`

**问题**：工具卡只活在实时事件流里。刷新、重开应用、切话题之后，那一轮"调了哪些工具、
各自成功还是失败、为什么失败"在对话里就没了；而且实时卡片的展开内容来自
`TOOL_END.content_preview`（后端只给 200 字），**实时与历史都看不到完整输出**。

**改法**：新增一张专用表 `tool_records`（迁移 20）+ 一个按 id 取全文的接口，
写入挂在工具的权威终态上，历史与实时两种卡片共用同一条取全文的路径。

| 部分 | 实现 | Tests |
| --- | --- | --- |
| 存储 | 迁移 20 建 `tool_records`（打码后的参数与输出全文、状态、一行错误、耗时、截断与"输出不在库里"的原因）；`storage/tool_records.py` 集中写入 / 查询 / 清理 | `test_tool_records.py` |
| 写入 | `tool/result` 暂存 call 与 result，`tool/end` 拿权威终态后落库（取消与失败要分开）；`AppContext._record_tool_call` 同时写轨迹审计行与历史行，返回记录 id | `test_tool_record_wiring.py`、`test_tool_call_audit.py` |
| 读取 | 历史接口按 `turn_id` 附带 400 字预览；`GET /api/tool-records/{id}` 取参数与输出全文（记录不存在 404，输出被清理时 `output_missing=1`） | `test_tool_record_api.py` |
| 设置 | `GET/PUT /api/settings/tools`：`tools.record_outputs`（默认开）与 `tools.output_retention_days`（默认 90，0 = 永久）；启动、后台维护、保存设置三处清理 | `test_settings_tools_api.py` |
| 前端 | 历史加载把记录按时间插进对应轮次（跨页按 id 去重）；卡片展开时才取全文，显示「参数」与「输出」两段；未保存 / 已清理 / 截断各有文案 | `toolRecordHistory.test.ts`、`MessageItem.test.ts`、`SettingsView.test.ts` |

**保留期口径**：到期只清空**输出全文**（`missing_reason='retention'`），参数、状态、
失败原因、耗时继续保留 —— 三个月后仍能查到"当时哪个工具失败、为什么失败"。

**边界（与用户确认过的产品决定）**：这些记录**只给人看** —— 不进上下文、不进片段摘要、
不进检索索引，模型检索不到；子任务内部的工具调用不入表（与"子任务不进主对话"一致）。

**实拍证据**：隔离实例里写两条真实记录后刷新，历史卡片展开可见参数、
密钥已打码为 `***redacted***`、输出为全文（含第 25 行）；窄窗口（820px）下卡片
横向不溢出。脚本 `scripts/ui-catalog/tool-history.mjs`，图在
`frontend/e2e-shots/ui-catalog/toolhist/`。

**已知限制（不粉饰）**

- 打码是规则匹配（`trace/redact.py`）：规则之外的密钥形态仍可能落库；
  关掉「保存输出全文」是唯一彻底的做法。
- 库会随时间增长。默认 90 天只清输出；参数与错误永远保留（体积很小），
  目前没有"整条记录自动删除"的规则。
- 本功能上线前的历史调用没有记录，不做回填。
- 单条参数与输出上限 4 万字（与工具自身的输出上限对齐），超出会截断并标注。

---

<a id="log-borderless-window-20261013"></a>

## 本轮变更：无边框窗口与自定义标题条（2026-10-13）

**要解决的问题**：窗口一直带着系统标题栏（那条写着 QIO、带 − □ ✕ 的页眉）。
去掉它之后，窗口既没有可拖拽的区域、也没有最小化/最大化/关闭按钮 —— 这两件事必须由前端补上，
否则用户只能靠 Alt+F4 关窗口。

| 改法 | 实现 | Tests |
| --- | --- | --- |
| 窗口无边框 | `frontend/src-tauri/tauri.conf.json`：窗口 `decorations: false`；`shadow: true` 保留（Windows 上它给无边框窗口 1px 边线与 Win11 圆角） | 「无边框窗口契约」逐条点名配置与权限 |
| 自绘标题条 = 拖拽面 + 三个按钮 | 新增 `frontend/src/components/WindowChrome.vue`：满宽拖拽面（`data-tauri-drag-region`，双击由 Tauri 内置逻辑转成最大化/还原）+ 右侧最小化/最大化/关闭；按钮只在壳里渲染（浏览器预览里画了也点不动），最大化状态跟着系统的 resize 事件走 | `frontend/src/components/__tests__/WindowChrome.test.ts` |
| 按钮真的调得动壳 | `frontend/src-tauri/capabilities/default.json` 补 `core:window:allow-start-dragging` / `allow-minimize` / `allow-toggle-maximize` / `allow-close` / `allow-is-maximized`：少一个按钮就静默失灵（调用被权限挡掉），所以契约测试逐个点名 | `frontend/src/design-guards.test.ts` |
| 顶部让出条高：贴顶控件不许被压住 | 高度只在 `frontend/src/styles/tokens.css` 定义一次（`--titlebar-height`），JS 侧经 `frontend/src/utils/titlebar.ts` 读同一个值；`App.vue` 用 `padding-top` 让出这一段；原本贴顶的控件（设置齿轮、待确认入口、设置页 toast、星球页「收起星球」与两条顶部状态条）各下移一个条高 | `frontend/src/utils/__tests__/titlebar.test.ts`、frontend/src/components/__tests__/SettingsFloat.test.ts（2026-10-26 已删除，设置入口由 WindowChrome 全局栏承接） |

**实拍与命中证据**（`frontend/scripts/window_chrome_shots.mjs`，图与结果在 `frontend/e2e-shots/window-chrome/`）：
脚本自己判红绿，不靠人读图 —— 标题条 32px、整条除按钮外都是拖拽面、页面内容从 y=32 起、
三个按钮打到壳命令 `plugin:window|minimize` / `toggle_maximize` / `close`、点齿轮能进设置页、
星球页「收起星球」可命中。

**真机核对（Windows，无边框这件事只能在真窗口上量）**：窗口矩形 1216×809，客户区 1200×800 @ 偏移 (8,1) ——
非客户区只剩缩放宽边，**顶部没有标题栏那一条**（带系统标题栏时顶部非客户区是 20px 以上）。
注意 `WS_CAPTION` 样式位仍然保留：tao 靠它保住拖边缩放与系统贴靠，标题栏是靠收掉非客户区实现的，
所以**别拿样式位判断有没有页眉**，要看客户区与窗口矩形的差。

**已知限制（不粉饰）**

- Win11 的「贴靠布局」面板（鼠标悬停在最大化按钮上弹出的那个）没有：它由系统画在原生最大化按钮上，
  自绘按钮拿不到。Win+方向键与拖到屏幕边缘是否仍然贴靠，本轮没有实测。
- 标题条上没有原生标题栏右键那份系统菜单；标题文字也不再由系统显示（条里刻意不放文字）。
- 全屏模态（审批 / 凭据弹窗）之上仍然保留标题条：这是故意的 —— 模态开着也应该能拖窗口、能关窗口。
- **真机核对到哪一步**（Windows 11，1600×852 工作区）：最小化按钮 → 系统报告窗口已最小化且能还原；
  最大化 → 客户区 1600×852 正好等于工作区，按钮自己变成「向下还原」，再点回到 1216×809；
  关闭 → 进程退出。**拖拽只核到结构**（真窗口里 `data-tauri-drag-region` 在位、权限与上面三个同批生效），
  没有再用系统级合成鼠标去拖窗口 —— 本机前台被别的应用占着，合成点击会落到那个应用上（实测踩过一次）。

---

<a id="log-windows-rounded-window-20261112"></a>

## 本轮变更：Windows 20px 自绘圆角窗口（0.3.2，2026-11-12）

**要解决的问题**：0.3.1 的窗口四角由 DWM 按系统半径裁切（本机实测约 14 物理 px @200%，≈7 CSS px），无法得到产品要求的 20 CSS px 圆角，四角外也没有统一的网页层阴影；同时最大化按钮没有 Win11 贴靠布局面板。0.3.2 改为「透明窗口 + 网页层留白 28 CSS px + 圆角 20 CSS px + CSS 阴影」：四角与阴影由 WebView 合成，DWM 只负责不裁切（`DWMWCP_DONOTROUND` + 边框色 none）。

| 改法 | 实现 | 验证 |
| --- | --- | --- |
| 窗口透明与三模式建窗 | `frontend/src-tauri/src/window_frame/`（建窗/`QIO_WINDOW_FRAME` 分流）、`frontend/src-tauri/tauri.conf.json` 的 `app.windows: []`；native/dwm 均可回退 | 本机集成门禁 + 安装包构建；真机外观待补测 |
| 命中（Snap/缩放/拖动） | overlay 原生透明子窗（`QioWindowOverlay`）：maxButton=`HTMAXBUTTON`、titlebar 段=`HTCAPTION`、可见内容边内侧八方向 resize 环；interactive 控件（设置入口/权限模式/异常入口/互动挂载点）挖洞保持 DOM 可点；press 期间 defer 重排 | 待安装版 B 组真机 |
| 穿透 | css 模式默认 `poll`（8ms 轮询）：阴影带/圆角外加 `WS_EX_LAYERED|WS_EX_TRANSPARENT`，WebView2 子窗递归同步；进内容区/拖动/最小化/隐藏恢复交互；`QIO_PASSTHROUGH=none` 可关 | 待安装版 B/F 组真机 |
| 网页层 | `.window-frame`/`.window-frame__surface`（`frontend/src/App.vue`）、窗口令牌（`frontend/src/styles/tokens.css`）、全窗 fixed 层内缩与内容视口（`frontend/src/styles/base.css`、`frontend/src/composables/useWindowFrame.ts`、`frontend/src/utils/windowFrame.ts`）、浮层 clamp | 前端全量测试；真机三态待补测 |
| 状态与按钮 | `qio://window-state`（normal/maximized/snapped）三态归零、`qio://caption-hover` 补 hover、`WindowChrome` 保留关闭协议与三按钮路径 | 待安装版 B/C 组真机 |

**已完成的工程验证**：本机集成门禁全部通过（`cargo check` 0 warning、`cargo test --bin qio`、前端全量 `npm test`、`vue-tsc`）；带签名安装包 `QIO_0.3.2_x64-setup.exe`（129,277,488 字节 / SHA256 `2a09e5f9…25776`，构建 12 分 14 秒）通过发布闸门 18 PASS / 0 FAIL / 0 WARN；更新签名 Ed25519 真实验签 PASS；0.3.1→0.3.2 静默覆盖升级文件级校验 PASS（U1–U8/U10、用户数据与设置保留，U9/U11 SKIP 待安静桌面）。

**已知限制（不粉饰）**

- 安装版真机矩阵 A–G（外观/DPI、交互、QIO 回归、三模式与回退、干净安装/卸载/应用内更新）本轮按用户决定**未执行** → UNVERIFIED；补测顺序见 `D:\qio-dev\qio-032-evidence\acceptance\runbook-quiet-desktop.md`。
- Win10（`build < 22000` 自动 native）、RDP、混合 DPI 双屏无环境 → UNVERIFIED；100%/125% 缩放未验证（本机仅 200%）。
- overlay 已知「窗口 move/resize/状态变化后左上 resize strip 1px 命中迟滞（右下正常）」的待修复问题，接入与补测时必须用真实光标逐点扫描，不能只信 `SendMessage`/布局 JSON。
- poll 动态改 `WS_EX_LAYERED` 会改变 DWM 合成路径，透明窗 + CSS 阴影 + WebView2 重绘的长期影响以真机为准；`forward_click` 0.3.2 不接（poll 是唯一已验证穿透路径）。
- 关闭协议（ask/tray/quit）、托盘、更新、卸载与本轮窗口改造解耦，但回归仍需在安装版补测。

**证据**：`docs/releases/v0.3.2.md`、`docs/qio-window-frame-integration-032.md`、`D:\qio-dev\dist-0.3.2-release\`（安装包/签名/latest.json/gate-result.json）、`D:\qio-dev\qio-032-evidence\REPORT-032.md` 与 `D:\qio-dev\qio-032-evidence\`（acceptance/install/release）。

---

<a id="log-startup-hardening-20260925"></a>

## 本轮变更：启动加固（2026-09-25）

**问题（真机事故）**：0.1.8 首次启动时窗口一片空白，旁边弹出 `reg.exe` 的
「应用程序无法正常启动(0xc0000142)」。核对证据：外壳 15:05:41 启动，日志里第一条记录
出现在 15:07:23（**启动被拖住 1 分 42 秒**），后端 15:07:23 才被拉起；同一错误码
（`ExitStatus(3221225794)`）也出现在外壳更新前调用的 `taskkill.exe` 上。也就是说：
白窗是"启动被拖住"的等待状态，而拖住它的是**系统级**的子进程初始化失败
（`reg.exe` 报错后会留一个必须先点掉的模态框，外壳在等它退出）。

| 改法 | 实现 | Tests |
| --- | --- | --- |
| 跑系统命令带**硬超时**：超时杀子进程（模态框随之关闭）并按"拿不到"处理 | `frontend/src-tauri/src/main.rs` 新增 `run_command_with_timeout`；`reg query`（读系统代理）3 秒、`taskkill`（更新前结束后端）5 秒 | `hanging_command_is_killed_after_the_timeout`、`fast_command_still_returns_its_output` |
| 探测失败即直连，不再等待 | `system_proxy()` 拿不到就返回 None → 更新按直连走（原本就有直连兜底），并写一条 WARN | 同上（超时返回 None 就是这条路径） |
| 启动耗时进日志，下次能直接归因 | setup 里记录并打印「代理探测 / 内置模型 / 拉起后端 / 合计」四段耗时 | 随应用启动实测 |
| 后端没应答时**不再白屏** | 新增 `services/boot.ts::waitForBackend`（解析连接信息 + 轮询 `/api/health`，单次探测带超时）；`App.vue` 增加启动状态：等待时显示「正在启动 QIO 后端…（已等 N 秒）」，超过 60 秒显示原因、日志位置与「重试」，后端应答后才渲染主界面并建立事件流 | `frontend/src/__tests__/appBoot.test.ts`、`frontend/src/services/__tests__/boot.test.ts` |

**实拍证据**（`scripts/ui-catalog/boot-gate.mjs`，图在 `frontend/e2e-shots/ui-catalog/bootgate/`）：

- 后端故意不起来：界面显示「正在启动 QIO 后端… 已等 N 秒」；
- 等满 60 秒：「QIO 后端没有应答（已经等了 60 秒）／后端没有应答（最后一条错误：Failed to fetch）／
  也可能只是启动很慢：点「重试」会接着等。日志：…QIO.log／重试」；
- 后端起来后：同一套代码自己渲染出主界面（不靠刷新）。

**已知限制（不粉饰）**

- `0xC0000142` 本身是系统级故障（同一台机器上 `reg.exe`、`taskkill.exe` 都中过），
  应用只能做到"不因为它卡死"，不能修好本机环境。
- 代理探测仍在启动路径上（它决定后端继承的代理环境变量），现在最坏 3 秒/次；
  启动日志会如实写出这一段花了多久。
- 启动等待的默认上限是 60 秒：超过就显示可重试的失败说明（后端只是很慢时，重试会接着等）。

---

<a id="log-tool-failures-20260924"></a>

## 本轮变更：工具失败与静默失败加固（2026-09-24）

> 规格：`docs/superpowers/specs/2026-09-24-tool-failure-hardening-spec.md`
> 计划：`docs/superpowers/plans/2026-09-24-tool-failure-hardening.md`

起因是一次真实安装实例的运行数据核对：工具调用失败里，一批是设备自身没准备好
（默认工作区目录不存在、开发工作区重启后不认），一批是等待方式不对（审批窗口被
工具超时截断、审批结局只有一句「未获批准」），还有一批是原因说不清（抓取把脚本
渲染的页面报成登录墙、底层异常没有文本时只剩半句）。另有两轮以**空白回答**结束，
用户在界面上看不到任何解释。逐条修法如下。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 默认工作区根目录不存在 → 相对路径的文件工具全报路径错误 | `ensure_dirs` 一起建工作区目录；沙箱新增 `ensure_root()`，启动与保存设置时各建一次（建不出来只记日志，工具照实报错） | `config.py`、`services/computer.py`、`services/app.py`、`api/server.py` | `test_workspace_root.py` |
| 应用重启后 `dev_*` 报「找不到工作区」 | `DevWorkspace` 构造时扫盘回填 `ws_*` 工作区（需求正文从 `request.md` 读回） | `tools/dev_workspace.py` | `test_dev_tools.py` |
| `run_shell` 的审批窗口被 45 秒工具超时截断 | 工具级超时改为「审批窗口 + 执行窗口」；超时/拒绝/取消用 `refusal_reason` 分别表述 | `tools/cmd_tools.py`、`tools/fs_tools.py`、`tools/approval.py`、`tools/registry.py` | `test_cmd_tools.py`、`test_fs_tools.py` |
| 抓取把脚本渲染的页面报成「需要登录或验证」；异常无文本时错误只有半句 | 登录墙只认明确短语；新增「正文由 JavaScript 生成」这一类；连接失败带地址与原因；异常兜底补 cause 说明 | `tools/web_fetch.py`、`tools/registry.py` | `test_web_fetch_tool.py`、`test_tool_pipeline.py` |
| 护栏终止 / 预算停止后回答是空串 | 循环结束前若没有任何最终文本，写出一句说明（哪个工具、失败几次、最后一次原因）；取消轮不补 | `core/loop.py` | `test_loop_continue.py` |
| 失败原因不在轨迹表里 | 迁移 19 给 `tool_calls` 加 `error` 列；循环把失败原因交给审计回调 | `storage/schema.py`、`services/app.py`、`core/loop.py` | `test_tool_call_audit.py` |
| 工具卡把真正的原因折叠成笼统文案 | 失败结论上限从 60 字放到 120 字，超出才截断并提示展开 | `frontend/src/components/MessageItem.vue` | `MessageItem.test.ts` |

**已知限制（不粉饰）**

- 外部站点仍然会抓不到：站点下架、反爬、必须浏览器渲染的页面依旧失败，改动只让
  原因准确。
- 工具调用历史受打码与保留期约束（见文末「工具调用历史」一节）：本功能上线前的
  历史没有记录，不做回填。
- 用户主动取消的轮次不补收尾文本（界面已有「已停止」状态行）。
- `import agent.tools.*` 必须在 `agent.core` 之后：单独导入会触发既有的循环导入
  错误，因此只有 `agent.tools.*` 作为首个模块的单文件测试无法单独收集（整目录运行
  不受影响）。本轮未改这条链路。

---

<a id="log-secret-confirm-overflow-20260929"></a>

## 本轮变更：确认之前不外发已存的 Key 与摘要超限（2026-09-29）

> 计划：`docs/superpowers/plans/2026-09-29-credential-key-leak-and-summary-limit.md`

起因是 2026-09-29 的代码评审。两条高危问题的共同形态是「自动动作跑在用户确认之前」。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 编辑已有凭据时改了服务地址，界面会自动去新地址取模型列表 —— 用户还没点「保存」、也还没勾「确认发送到新地址」，**原来保存的 Key 已经被发到新地址** | 已存的 Key 只回答**它自己那个地址**：地址/协议变了又没有新 Key 时根本不取列表，提示保存后再取 | `frontend/src/services/credentials.ts` | `CredentialForm.test.ts`（改地址后一次都不发 / 地址没变仍然用 `keyId`） |
| 同一件事的另一半：`GET /api/credentials/models` 只要拿到 `key_id` 就解密并向任意 `endpoint` 发请求，前端漏改就直接变成外发 | 请求地址与这条凭据落库地址不一致（忽略大小写与结尾斜杠）时不解密、不外发，返回空列表加一句说明 | `backend/src/agent/api/server.py` | `test_credential_endpoint_api.py` |
| 摘要的实体/关键词超过上限（实测出现过 79 项）被判成 schema 违规 → 整个派生任务失败：这个片段没有摘要、没有检索记录、没有实体卡、没有知识条目 | 本地先「去空白 + 去重 + 保序 + 截断」再交给 pydantic 校验；上限同时写进提示词；校验只负责挡真正的结构错误 | `backend/src/agent/memory/summary.py` | `test_memory.py`、`test_fault_injection.py`（超出上限时摘要与索引照常落库） |

**已知限制（不粉饰）**

- 两条都只做到「源码 + 自动化测试」：**没有用真实 Key 实测**，改地址的完整点击路径也没有真机走查。
- 摘要的同类风险没有一次收完：`title` / `summary` 文本超长、知识提炼的 `candidates` 超上限仍会让那一项失败
  （文本超长会丢掉整条摘要，候选超上限只丢知识条目）。本轮只改了实体与关键词。
- 「已存的 Key 只能问它自己那个地址」是精确匹配（去尾斜杠、忽略大小写）：给同一个地址补一段路径也会被
  当成换了目标，需要保存之后才重新取候选模型列表。

---

<a id="log-windows-check-usage-cancel-20260929"></a>

## 本轮变更：Windows 检查、用量累计与「停止」真取消（2026-09-29）

接上一节的评审，处理剩下的三条：Windows 路径没有自动检查、用量上限不累计、按停止不掐请求。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 发布平台是 Windows，但 CI 只有 Linux；壳的单元测试（含 `#[cfg(windows)]` 的启动超时用例）**在哪都没跑过** | CI 新增 `backend-windows`（同一套后端测试）与 `rust-windows`（`cargo test`，不再只 `cargo check`）；两条命令同步进 SETUP | `.github/workflows/ci.yml`、`docs/SETUP.md` | 本机等价命令实跑：`cargo test` 八个用例全过（含 `hanging_command_is_killed_after_the_timeout`） |
| 「用量上限」从来不随真实调用累计（`record_usage` 只有测试调用），已用量永远停在 0，上限也就不可能生效 | 建 adapter 时记住自己的 `key_id`；每次模型调用把「进 / 出」报给归因 sink 并写进这条凭据；主循环、子 agent、后台维护共用同一份归因 | 迁移 22（`usage_input` / `usage_output`）、`credentials/store.py`、`credentials/usage.py`、`core/loop.py`、`services/app.py` | `test_usage_accounting.py`、`test_credentials.py`、`CredentialCard.test.ts`（进 / 出 / 合计与上限比较） |
| 按「停止」只是不再用结果，已经发出的模型请求照跑 | 请求放进自己的 task，与取消事件竞速；取消时立刻取消它（连接随之中断），turn 仍按 `cancelled` 语义收尾 | `core/loop.py`（`_await_completion`、`cancel`） | `test_cancel_and_rapid_turns.py`（请求被真正中断、排队消息不再被堵住） |
| 附带修掉的既有缺陷：通知在「最后一次 planning 之后」到达时会被**静默丢掉** | 这一轮的 loop 把没读到的通知交还给上层，由它变成自己的一轮 | `core/loop.py`（`TurnResult.unread_notices`）、`services/turn_orchestrator.py` | `test_p7_subagent_race.py`（迟到的子任务结果仍成为独立一轮） |

**已知限制（不粉饰）**

- 新增的两个 CI 任务**还没在 GitHub 上真跑过**（本机等价命令通过）：Windows runner 是全新环境，
  第一次跑可能要按它的情况再调一轮（占位文件命名、个别依赖本机状态的用例）。
- 计量口径是「进 + 出」合计：注入的 system prompt / 记忆上下文都算在「进」里，所以进度条会比直觉更快接近上限。
  换上限＝三个数字一起归零（重新计数）。
- 取消掐的是客户端等待；服务端是否立刻停止生成、停止计费，由供应商决定。
- 用量只在主循环 / 子 agent / 后台维护三条路径归因；其它直接调用适配器的实验代码不计入。
- 第 6 条（真实界面与 Planet 手感验收）**没有做**：那需要真机人工验收，自动化替代不了。

---

<a id="log-tool-dev-reliability-phase1-20260929"></a>

## 本轮变更：工具开发规范与可靠性修复 · 第一阶段（2026-09-29）

计划：`docs/superpowers/plans/2026-09-29-tool-dev-spec-phase1.md`。目标不是改提示词，而是让「失败被如实、结构化地反馈」以及「开发任务有权威状态」进入代码。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 工具失败且 `content` 为空时，模型收到空正文，随后声称成功也被接受 | 公共执行层新增唯一的结果→模型消息构造点：失败至少带状态、错误类别、简短原因、是否可重试、`call_id` 与脱敏限长的诊断；成功且正文非空时保持原样 | `core/tool_feedback.py`、`core/loop.py`、`tools/base.py`（`ToolResult.category/recoverable`） | `test_tool_feedback.py`（含主循环集成：失败且空正文仍回填事实） |
| 沙箱捕获的 `stderr` 没传到上层，模型只看到「exit code 1」 | `SandboxResult` 增加错误类别与 `diagnostic()`（stderr 优先、脱敏限长）；tester 与 CodeTool 把诊断一并交给模型 | `tools/sandbox.py`、`tools/tester.py`、`tools/runtime_tools.py` | `test_tool_feedback.py`（已知异常 / 缺依赖两类 stderr 与类别） |
| 子进程用 `sys.executable -c`，冻结后指向后端 exe（入口只启动服务） | 改为统一执行协议：开发态 `python tool_worker.py`、正式态 `后端 exe --tool-worker`（见下一节）。本轮先做「解析出可执行命令 + 明确报环境问题」，旧接口随后被 worker 取代 | `tools/executor_env.py`、`tools/sandbox.py` | `test_executor_env.py` |
| `dev_submit_tool` 要求模型再传完整 `definition`，容易与工作区文件/测试对象不一致 | 提交以工作区 `tool.json` 为唯一权威：省略 `definition` 即可提交；传了则必须与工作区一致，否则拒绝；提交时绑定工作区内容摘要 | `tools/dev_tools.py`、`prompts.py` | `test_dev_tools.py`（工作区为准的提交路径 + 不一致拒绝） |
| 开发任务只有内存态，缺少可枚举的权威状态 | `DevWorkspace` 增加 `state.json` 落盘（阶段 / 测试通过与否 / 摘要 / 次数 / 提交摘要）、`list_tasks()`、`status()`、`content_digest()`；新增 `dev_list_tasks` 工具 | `tools/dev_workspace.py`、`tools/dev_tools.py`、`tools/display.py`、`services/app.py` | `test_dev_tools.py`（重启回填、删 `state.json` 后标未知、摘要随内容变化、任务枚举） |

**已验证**：后端全量 `uv run --frozen pytest`（通过），新增用例覆盖上表每一行；`scripts/check_docs.py` 通过。

**仍未验证 / 留到后续阶段（NOT RUN，不宣称完成）**

- **冻结产物的真实执行链**：已由下一节「工具 worker 模式」补齐（后端 exe 自带 `--tool-worker`），本节的这项缺口作废。
- **开发规范落地为单一权威、分节注入**：本阶段只更新了 `DEV_GUIDE` / 工具描述文案；尚未建立结构化的规范模块与按步骤注入。仍属 planned。
- **模型谎报成功时的状态校正**：只修了「失败被如实反馈」，尚未实现「最终答复涉及验证/可用结论时按后端状态校验并纠正」。仍属 planned。
- **所有已保存对话的原文检索**：已补齐（见文末「已保存对话的原文检索」）；原判「未实现」作废。
- **前端界面**：任务卡、未完成任务提示、恢复入口都没动。未验证。

---

<a id="log-tool-worker-mode-20260929"></a>

## 本轮变更：工具 worker 模式（2026-09-29）

目标：让冻结产物在没有系统 Python、没有 Docker 的 Windows 上也能跑生成工具，同时不把后端主进程当作执行器、不把独立子进程说成安全沙箱。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 冻结后 `sys.executable` 是后端 exe，入口只启动服务，工具子进程测试与运行必然失败 | 后端 exe 增加 `--tool-worker` 模式；`agent/main.py` 顶层只留标准库，`main()` 第一件事按 argv 分流，worker 分支在加载 uvicorn / FastAPI / 数据库 / 凭据**之前**返回 | `src/agent/main.py`、`src/agent/tool_worker.py` | `test_entrypoint_split.py`（真子进程：import 入口不加载服务栈；worker 模式不建 app.db） |
| 开发与正式运行的执行协议不一致（`-c` 拼脚本 vs 冻结 exe） | 统一的 worker 协议：stdin 传结构化 JSON 请求，stdout 只回一行 JSON 结果；工具自身的打印与异常栈收进结果的 `stdout`/`stderr` 字段 | `src/agent/tool_worker.py`、`src/agent/tools/executor_env.py`、`src/agent/tools/sandbox.py` | `test_tool_worker.py`（真子进程跑协议：成功/异常类型/输出捕获/非法结果/畸形请求）、`test_sandbox_worker.py` |
| 超时只 `kill()` 直接子进程，工具自己起的子进程会残留；按名称清理会误伤别的进程 | 新增 `_kill_process_tree`：Windows 用 `taskkill /PID <pid> /T /F`（按 PID 遍历子树），POSIX 用独立进程组；取消路径同样清理后再传递取消语义 | `src/agent/tools/sandbox.py` | `test_sandbox_worker.py`（超时/取消各清理一次且 pid 正确；Windows 断言命令行是 `/PID` 而非镜像名） |

**已验证（本机实跑）**

- 后端全量 `uv run --frozen pytest`（退出码 0），含上表所有新用例。
- **真实冻结产物**：用 `uv run --with pyinstaller` 按 `scripts/build_sidecar.ps1` 的参数打包出 `qio-backend.exe`，然后：
  - `qio-backend.exe --tool-worker`（stdin 传请求、PATH 里已剔除所有真实 Python，只剩 Microsoft Store 的 `python.exe` 占位符）返回 `{"ok": true, "value": {"sum": 42}}`，退出码 0，**没有**创建数据目录与 `app.db`（证明 worker 模式不连库、不跑迁移）。
  - 同一 exe 正常启动：创建 `app.db`、HTTP 端口应答（`/api/tools` 返回 404 = 服务在听）、按 PID 停止成功（证明正常启动路径没有退化）。

**仍未验证 / 未实现（如实标注）**

- **完整安装包（`tauri build` 产物）的人工安装验收**：NOT RUN。上面跑的是 PyInstaller 冻结 exe，不是装完的安装包。
- ~~**「没有 Docker」的对照实验**：NOT RUN。~~ **已由 2026-10-02 一节作废**（用进程边界桩复现了「守护进程可用 → auto 选容器 → 注入被覆盖」这条路径）。
- ~~**Docker 执行器的协议统一**：Docker 分支仍用容器内 `python -c` 的旧协议。~~ **已由 2026-10-02 一节作废**：容器路径现在跑同一份 worker 源码与同一个 `_parse_worker_result`。
- ~~**额外依赖的项目级隔离**：未实现。~~ **已由 2026-10-02 一节作废**：专用环境 + 锁定清单 + 清理入口已实现；容器执行路径下的依赖准备有准备侧实现、执行侧待 ubuntu CI 验证。
- 「测试也执行实际权限检查」这条只覆盖了既有 `policy` 能力分级与审批路径，**测试数据隔离**（临时库/临时目录/模拟服务）没有在本轮补。

> 上面两条与 worker 协议可信度、输出保护相关的缺口，已由下一节「第一阶段收尾」补齐；安装包人工验收仍是 NOT RUN。

---

<a id="log-phase1-closeout-trust-protocol-20260930"></a>

## 本轮变更：第一阶段收尾 · 可信状态与执行协议（2026-09-30）

计划：`docs/superpowers/plans/2026-09-30-tool-dev-spec-phase1-completion.md`。范围是复核报告里指出的五个会**掩盖真实状态**的缺陷：测试证据不绑定版本、`state.json` 可被伪造、提交后项目被删、注册与落库失败不回滚、worker 的假成功被采信。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 测试通过后把代码改成错的，任务列表仍显示「测试通过」 | 测试证据绑定被测内容的 sha256 摘要；内容一变（含越权直接改磁盘）立即标为 `stale`，任务列表照实说「证据失效，需重跑」 | `tools/dev_workspace.py`、`tools/dev_tools.py` | `test_dev_tools.py`（内容变更即失效、重启后仍失效、任务列表不谎报） |
| agent 能用 `dev_write_file` 写 `state.json` 伪造「测试通过 / 99 次测试」 | `state.json` 与 `request.md` 列为后端保留名，文件工具写入即拒绝；`state.json` 带 `schema` 与 `source`，恢复时必须对上才认，否则按「未知」处理 | `tools/dev_workspace.py` | `test_dev_tools.py`（伪造被拒、无 schema 的 state 不被采信） |
| 提交成功后工作区被删除，工具注册了但任务再也枚举不到 | 完成后保留项目：标记已提交 + 复制一份不可变快照到 `dev-workspaces/archive/<id>/` | `tools/dev_workspace.py`、`tools/dev_tools.py` | `test_dev_tools.py`、`test_dev_workflow_integration.py` |
| 提交时的交叉复测失败，持久状态仍是「测试通过」 | 复测结论经 `test_sink` 在**任何对外事件之前**写回同一个任务 | `tools/lifecycle.py`、`tools/dev_tools.py` | `test_dev_tools.py`（复测写回同一任务） |
| `ToolStore.save` 抛磁盘错误时，提交报失败但工具已在内存注册表里可调用 | 改为「先持久化、后注册」；失败回滚：撤销本次注册 + 写回上一可用版本 | `tools/lifecycle.py`、`storage/tool_store.py`（新增 `load`） | `test_tool_lifecycle.py`（落库失败不留注册、注册失败恢复上一版本） |
| worker 直接吐一行形似成功的结果再以退出码 17 退出，沙箱仍报 `ok=True` | 成功必须同时满足：退出码 0、结果通道恰好一行 JSON、`ok` 是布尔、成功时 `value` 是对象 | `tools/sandbox.py` | `test_sandbox_worker.py`（伪造成功 / 多余行 / 非布尔 ok / 非对象 value 全部拒绝） |
| Windows 上工具子进程环境缺 `SystemRoot` 等系统变量 | 环境改为显式白名单（`SystemRoot`、`SystemDrive`、`WINDIR`、`COMSPEC`、`PATHEXT`、`TEMP`、`TMP`、`TMPDIR`、`PATH`、`LANG`），白名单外一律不传 | `tools/sandbox.py` | `test_sandbox_worker.py`（系统变量可见、非白名单变量不可见） |
| 输出限制发生得太晚：worker 先全写进 StringIO，父进程再 `communicate` 全部读回 | 两侧都加界：worker 端捕获缓冲封顶并标注截断，父进程边读边计数（stdout 2 MiB / stderr 512 KiB），超限即终止进程树并如实报错 | `tool_worker.py`、`tools/sandbox.py` | `test_sandbox_worker.py`（工具狂打印仍可用且标注截断；坏 worker 无限输出被截断） |

**已验证（本机 Windows，源码运行）**：受影响的工具 / 沙箱 / 开发工作区相关测试文件全绿（`tests/test_tool_feedback.py`、`test_tool_worker.py`、`test_sandbox_worker.py`、`test_entrypoint_split.py`、`test_executor_env.py`、`test_dev_tools.py`、`test_tool_lifecycle.py`，以及 `test_tool_store.py`、`test_tool_restore.py`、`test_tool_recovery.py`、`test_tool_registry_reversible.py`、`test_tool_policy.py`、`test_tool_pipeline.py`、`test_active_tools.py`）；`python scripts/check_docs.py` 通过。

**仍未实现 / 仍是 NOT RUN（不宣称完成）**

- **模型谎报成功时的最终结论校正**：后端部分已实现（见文末「最终结论的事实校正」一节）；前端「已核对」标记仍未做。
- **测试前授权与真实能力策略**：`dev_run_tests` 仍在审批之前就执行生成代码；测试数据隔离（临时库 / 临时目录 / 模拟服务）没有补。
- **所有已保存对话的原文检索**：已补齐（见文末「已保存对话的原文检索」）。
- **开发规范分节注入**：仍是单一长文 `DEV_GUIDE`，没有按当前步骤注入。
- **多文件项目与项目级依赖隔离**：未实现，文件工具仍只接受单层文件名。
- **前端**：未完成任务入口已由 2026-09-30 的「未完成任务入口 · 前端」一节补齐；
  独立任务的运行卡片沿用既有实现，本轮没动。
- **真实冻结产物与安装包验收**：本轮只跑源码测试，未重跑 PyInstaller 冻结 exe，也未做安装包人工验收 —— NOT RUN。

---

<a id="log-final-conclusion-fact-correction-20260930"></a>

## 本轮变更：最终结论的事实校正（2026-09-30）

规格：`docs/superpowers/specs/2026-09-30-final-answer-fact-check-design.md`；计划：`docs/superpowers/plans/2026-09-30-final-answer-fact-check.md`。

要解决的问题：工具失败的结果**已经**如实回填给模型（`core/tool_feedback.py`），模型随后仍然说
「测试全部通过，已提交审批」，而这句话照样成为最终答复 —— 因为「本轮到底做了什么」没有任何
地方记得住，最终答复也不经过任何核对。明确不采用的做法是「扫关键词改话」。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 本轮的失败与开发任务状态没有任何地方记得住 | 新增每轮事实台账（工具终态 + 开发工具上报的任务状态）；`ToolResult` 增加机器可读的 `facts` 通道，开发类工具在**操作之后**上报「任务 / 版本摘要 / 测试证据 / 是否提交」 | `core/turn_facts.py`、`tools/base.py`、`tools/dev_tools.py`、`tools/dev_workspace.py` | `test_turn_facts.py`、`test_dev_tools.py` |
| 「测试通过 / 已注册 / 可以使用」可以被模型自己宣布 | 新增只读工具 `declare_completion`：按工作区状态、注册表与持久层逐条核对 `test_passed` / `registered` / `usable`（版本必须等于当前内容摘要，`subagent` 型不要求测试证据）；对不上就逐条说清缺什么 | `tools/declare_completion.py`、`services/app.py`、`prompts.py`、`tools/display.py` | `test_declare_completion.py`、`test_dev_workflow_integration.py` |
| 最终答复不经过任何核对 | 主循环收尾：本轮有未解决失败（工具最后一次结局是失败、任务测试失败/证据失效/还没有测试证据）且没有被接受的声明时，在答复**末尾追加**一段后端事实说明。不重写模型正文；取消不算失败；先脱敏再限长；文案不含花括号 | `core/loop.py` | `test_final_answer_fact_check.py` |

**已验证**：本机 Windows 源码运行，`tests/test_turn_facts.py`、`test_dev_tools.py`、`test_declare_completion.py`、`test_final_answer_fact_check.py`、
`test_tool_feedback.py`、`test_loop.py`、`test_dev_workflow_integration.py`、`test_app_integration.py`、`test_settings_tools_api.py` 全绿；后端全量测试见本次提交说明。

**仍未做（不宣称完成）**

- **前端「已核对」标记**：已由下一节补齐（复用 `messages.raw`，未加迁移）。
- **声明面只覆盖开发类结论**：网页 / 桌面操作类结论要核对时，沿用同一张台账与同一套 claim 协议扩展，本次不做。

---

<a id="log-conclusion-marks-created-wording-20260930"></a>

## 本轮变更：结论标记与「已创建」文案（2026-09-30）

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 「已核对」这件事在后端没有留痕，用户看不到哪句话是后端核对过的 | 被接受的 `declare_completion` 结论随那条 assistant 消息落库（复用已有的 `messages.raw`，**不加迁移**），并随 `TURN_END` 发给前端；界面在回答里显示一行「后端已核对：版本 … ；测试 … 」 | `core/turn_facts.py`、`core/loop.py`、`core/turn.py`、`services/turn_orchestrator.py`、`services/app.py`、`frontend/src/stores/session.ts`、`frontend/src/stores/events.ts`、`frontend/src/components/MessageItem.vue` | 后端 `test_turn_facts.py`、`test_final_answer_fact_check.py`；前端 `finalAnswer.test.ts`、`MessageItem.test.ts` |
| 「已创建」卡片写死「现在可以使用」，把「注册成功」说成「验证过」 | 文案按实际拿到的证据写：「已注册，可以调用（1/1 tests passed）」；引用凭据的工具再加一句「真实服务未验证（测试不注入凭据）」 | `tools/dev_tools.py`（`ready_detail`）、`tools/lifecycle.py` | `test_dev_tools.py`、`test_tool_create_events.py` |

**已验证**：后端全量 `pytest` 退出码 0；前端 `npx vitest run` 全绿、`npx vue-tsc --noEmit` 通过；`scripts/check_docs.py` 通过。

**仍未做（不宣称完成）**

- **真机界面验收**：只有组件级渲染测试（`.verified-note` 存在/不存在），没有在真实应用里看着这条标记出现。
- **未完成任务入口与审批跨重启语义**：已补齐（见文末「审批跨重启」与「未完成任务入口 · 前端」两节）。

---

<a id="log-approval-across-restart-20260930"></a>

## 本轮变更：审批跨重启（2026-09-30，B 批前半）

语义（已定）：**重启后不恢复等待** —— 等待中的那次工具调用随进程一起没了，恢复一个「等你回答」的授权是假的。要做的是把它变成一条明确记录：「那一次操作没有执行」。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 等待中的审批只活在进程内存里，重启后既不会执行、也没人告诉用户「那件事没做」 | 新增迁移 23 的 `pending_approvals`：每次 `ApprovalService.request` 落一行；应答 / 超时 / 取消时收口；**构造新实例时**把仍是 `pending` 的行标成 `interrupted`（新进程不可能有自己的等待项，此刻还 pending 的都是上一个进程留下的） | `storage/schema.py`（迁移 23）、`tools/approval.py` | `test_approval_persistence.py` |
| 「那次没执行」只在库里，界面看不到 | `/api/runtime/state` 增加 `interrupted_approvals`（只有 kind / 描述 / 时间 / `outcome: not_executed`，不回传完整载荷） | `api/server.py` | `test_approval_persistence.py`（装配级：真装配后能读出来） |
| 应用装配没把连接交给审批服务，记录永远是空的 | `AppContext` 用 `ApprovalService(bus, conn=conn)`；没有连接时（老装配 / 单测）行为与以前完全一致 | `services/app.py` | `test_approval_persistence.py` |

**已验证**：涉及审批、API、库不变量的测试文件全绿；后端全量测试见提交说明。

**仍未做**：前端还没显示这条记录，也还没有「未完成任务」入口 —— 那是 B 批的后半，跟着一起做。

**B 批后半（界面，2026-09-30 同日）**

- 前端在 RESYNC 时读 `/api/runtime/state` 的 `interrupted_approvals`，在审批入口上方显示一句事实：
  「上次有一项操作没有执行：…」（多项时写「上次有 N 项操作没有执行（例如 …）」）。
  它**不是待办、也点不动** —— 那次调用随进程没了，恢复一个「等你回答」的授权是假的。
- 实现：`frontend/src/stores/session.ts`（`interruptedOperations` + RESYNC 时填充）、
  frontend/src/components/ApprovalEntry.vue（2026-10-26 已删除，非聊天路由入口由 NonChatApprovalEntry 承接）（只读的一行）、`frontend/src/services/api.ts`（类型）。
- 已验证：前端 `npx vitest run` 全绿、`npx vue-tsc --noEmit` 通过。
- 下一步：**「未完成任务」入口**（把开发任务列表带进界面）——已由紧接着的这一节做完。
- 仍未做：`ApprovalEntry` 那一行只有 store 级测试，没有组件级渲染测试；真机界面验收仍未做。

**未完成任务入口 · 后端（2026-09-30 同日）**

- 新增 `GET /api/dev/tasks`：返回开发任务的权威状态（id / 需求 / 阶段 / 是否已提交 /
  测试结论 / **证据是否还对应当前内容** / 更新时间）。状态来自工作区本身，刷新、重启、
  断线之后都查得到 —— 以前任务只存在于工具调用里，模型不说，界面就再也找不到它。
- 实现：`api/server.py`；测试 `tests/test_dev_tasks_api.py`。注意：这些用例显式清掉
  `QIO_DATA_DIR`，否则本机开发用的真实数据目录会漏进来（与 `test_workspace_root.py`
  那条既有环境敏感用例同源）。

**未完成任务入口 · 前端（2026-09-30 同日）**

- 对话页顶部多一行浅色文字「有 N 个工具开发任务没做完」（`N` 是真实条数，一条都没有就
  不出现）。它不自动弹窗、不抢焦点；点开是一份**只读**清单：需求、阶段、测试结论、
  更新时间，每条一个「继续开发」——把那句话（含任务 id 与当前状态）交给模型接着做，
  而不是从头重写。
- **测试结论按证据说，不按记忆说**：结论对应**当前**文件内容时写「测试通过」；通过之后
  又改过文件就写「测试通过，但文件后来改过，结论不算数」；从没跑过写「还没跑过测试」。
  这正是后端 `test_evidence_current` 的用途。
- 「未完成」只有一个判据：任务**还没提交**（提交成功 = 工具已注册，界面不再把它当待办）。
  界面不推断阶段、不写本地缓存；数据只来自 `GET /api/dev/tasks`。
- 刷新时机：连接建立、RESYNC、以及**每一轮结束之后**各拉一次 —— 一轮里刚创建或刚提交的
  改动不用刷新页面就能看到。
- 顺带修掉一处真实重叠：顶部原来有三个各自 `position: fixed` 的提示（审批入口 /
  「上次那项操作没有执行」/ 新增的这一行），同时出现时会互相盖住；现在由 `App.vue` 的
  `.top-notes` 容器统一堆叠，容器本身不接收点击。
- 实现：`frontend/src/components/DevTaskEntry.vue`、`frontend/src/stores/session.ts`
  （`devTasks` / `unfinishedDevTasks` / `refreshDevTasks`）、`frontend/src/stores/events.ts`
  （三处刷新时机）、`frontend/src/services/api.ts`（`getDevTasks` 与 `DevTaskRow`）、
  frontend/src/components/ApprovalEntry.vue（2026-10-26 已删除，非聊天路由入口由 NonChatApprovalEntry 承接） 与 `frontend/src/App.vue`（顶部容器）。
- 测试：`frontend/src/components/__tests__/DevTaskEntry.test.ts`（没有任务不显示 / 有任务只亮
  一行 / 已提交不算未完成 / 点开才展开且说清证据过期 / 「继续开发」把 id 与状态交给模型 /
  交不出去时如实说明且不收起）、`frontend/src/stores/__tests__/devTasks.test.ts`（取数、
  已提交不算未完成、拉不到时保留旧值、TURN_END 与 RESYNC 都刷新）。
- 已验证：`npx vitest run` 全绿、`npx vue-tsc --noEmit` 通过。
- 仍未做：**真机界面验收**（没有在真实应用里点过这一行）；打开清单的**无障碍细节**（例如
  Esc 收起、焦点回到那一行）没做。

---

<a id="log-test-preauthorization-20260930"></a>

## 本轮变更：测试前授权（2026-09-30）

补的是第一阶段里那条顺序错误：`dev_run_tests` 会把模型刚写出来的代码**真的跑起来**，
而以前这条路径没有任何授权 —— 审批只发生在注册之后，等于「先执行、后确认」。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 执行 AI 生成代码之前没有任何授权 | 新增执行前闸门：第一次在某个任务上执行生成代码之前必须拿到用户确认；确认按（能力策略指纹 + 实际执行环境）记在工作区状态里，同一任务之后不再重复打扰 | `tools/dev_auth.py`、`tools/dev_workspace.py` | `test_dev_test_authorization.py`（首次询问、二次放行、换环境/换策略重新确认、重启后仍有效） |
| 拒绝 / 超时之后仍可能被执行 | 拒绝 / 超时 / 拿不到审批服务 → **不执行**，返回类别为 `permission` 的失败；测试记录也不会留下 | `tools/dev_auth.py`、`tools/dev_tools.py` | 同上（断言沙箱执行次数为 0） |
| 审批说明可能说不准「到底在哪儿执行」 | 说明用运行路径同一份策略（`policy.default_policy_for`），写明执行环境（Docker 容器 / **受限子进程，不是安全沙箱**）、一次性临时目录、超时、不注入凭据 | `tools/dev_auth.py` | `test_dev_test_authorization.py`（子进程与凭据两种边界的文案断言） |
| 提交时的复测同样在执行生成代码，却没被授权约束 | `dev_submit_tool` 在 function 型工具提交前走同一道闸门 | `tools/dev_tools.py`、`services/app.py` | `test_dev_test_authorization.py`（未授权时提交被拦下且不进入审批） |
| 「测试通过」容易被当成「真实链路验过」 | 引用凭据的工具，测试结果正文与审批说明都写明「凭据是模拟的，未注入真实凭据」 | `tools/dev_tools.py`、`tools/dev_auth.py` | `test_dev_test_authorization.py`、`test_dev_tools.py` |

顺带收敛：应用启动时只建一份 `SandboxExecutor`，开发测试、提交复测与注册后的真实执行共用它（超时 / 环境 / 输出上限同一套）。

**仍未做（不宣称完成）**

- ~~**项目级依赖隔离**仍未实现。~~ **已由 2026-10-02 一节补齐**（专用环境 + 锁定清单 + 清理入口）。
- ~~**真实外部服务模拟**没有做。~~ **已由 2026-10-02 一节补齐**（`qio-mocks.json` 显式模拟服务夹具；默认断网、假凭据、结论写明「不等于真实服务已验证」）。
- ~~**旧的传统创建路径** `ToolLifecycle.create_from_request` …… 但确实还留着。~~ **已删除**（2026-10-02）。
  复现证据：调用它时即使用户拒绝，沙箱仍执行了 2 次 AI 生成的代码；生产代码里只有定义、没有调用点（6 处调用全在测试里）。
  现在由 `tests/test_tool_creation_entrypoints.py` 的源码守卫锁住它不会复活（AST 断言 + 「执行生成代码只允许两个位置」扫描）。

---

<a id="log-saved-conversation-fulltext-search-20260930"></a>

## 本轮变更：已保存对话的原文检索（2026-09-30）

补的是第一阶段里那条「找到的只是摘要，说过的话查不到」：`memory_search` 只检索
`memory_index`（**封存并摘要成功**的片段）。一条还在开放片段里的消息、或者摘要失败的内容，
在索引里根本不存在 —— 用户明明说过，Agent 却回「未找到相关记忆」（已复现）。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 开放片段 / 摘要失败的内容搜不到 | 在摘要通道之外补一条**原文通道**：直接读 `messages` 表（当前行，不是摘要） | `services/retrieval.py`（`MessageHit` / `search_messages`） | `test_message_search.py`（开放片段命中并读回原文） |
| 中文查不到 | 复用 BM25 那套 CJK 1/2-gram 分词；匹配只用 2 字以上的词元（单字会命中一切） | `services/retrieval.py`、`selector/tokenize.py` | 同上（「青瓷松树」这类二字词命中） |
| 给了 `topic_id` 只是「偏向」，不是过滤 | 原文通道按 `f.topic_id` 真过滤；工具层同时过滤摘要命中（实体卡没有话题归属，保留） | `services/retrieval.py`、`tools/memory_search.py` | `test_message_search.py`（两个话题同样命中时，指定话题只回该话题） |
| 结果看不出「这是原话还是摘要」 | 工具输出单列一段「（以下来自**保存的对话原文**…）」，每行带 Fragment / Topic / 时间 / 说话人 / Text | `tools/memory_search.py`、`prompts.py` | `test_message_search.py`（来源标注、同一片段不重复列） |
| 删除之后旧内容还会被答出来 | 原文通道**故意不缓存**（缓存会与进程同寿），每次读当前行 | `services/retrieval.py` | `test_message_search.py`（删除后不再命中 —— 第一版加了缓存，被这条用例抓住） |

边界（说清不夸大）：这条通道是**子串匹配**（词元命中率排序），不是语义检索；一次最多扫最近
的若干条候选、单条原文最多回固定字数 —— 超过的部分没有读，是「够看清说了什么」而不是全文导出。
界面上还没有独立的「搜对话」入口：本次补的是 Agent 的检索路径（第一阶段要求的「可搜索并读取
命中原文」）。

**已验证**：`tests/test_message_search.py` 全绿；用到 `memory_search` 的相关测试文件
（`test_services.py`、`test_anchor_lifecycle.py`、`test_continue_fragment.py`、`test_tool_display.py`、
`test_tool_recovery.py`、`test_tool_router*.py`、`test_topic_ended.py`、`test_memory.py`、
`test_service_injection.py`、`test_injection_short_term.py`、`test_decay.py`、`test_focus.py`）全绿；
后端全量测试与 `scripts/check_docs.py` 见本次提交说明。

---

<a id="log-multi-file-project-dependency-contract-20260930"></a>

## 本轮变更：多文件项目与依赖契约（2026-09-30）

补的是第一阶段里那条「文件工具仍禁止路径、定义与运行仍以 code 字符串为主」：模型写不出
`pkg/util.py`，沙箱也只接收一段代码 —— 稍微拆分的项目一跑就是 ModuleNotFoundError。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 文件工具只接受单层文件名 | 改成工作区内的**相对路径**：按需建子目录、枚举返回相对路径；绝对路径 / `..` / `.` / 空段 / 非法字符 / 过深目录一律拒绝，保留名（`state.json`、`request.md`）在**任意深度**都不可写 | `tools/project_files.py`（路径规则唯一一份）、`tools/dev_workspace.py` | `test_dev_workspace_multifile.py` |
| 沙箱只执行一段代码，import 不到自己的模块 | `execute(..., files=..., entry=...)`：项目文件写进**这次调用的一次性临时目录**，worker 把工作目录放进 `sys.path`；`entry`（`pkg.main:run`）走 importlib，包内相对 import（`from .util import x`）也成立；容器分支同语义（写进容器 `/tmp/project`） | `tools/sandbox.py`、`agent/tool_worker.py` | `test_tool_project_execution.py` |
| 注册后的工具带不走项目文件 | 定义新增 `files` / `entry`，随定义 JSON 一起落库（**无新迁移**）；提交时后端从工作区收集项目文件（清单与保留文件不算），测试与运行都用**完整定义** | `tools/spec.py`、`tools/dev_workspace.py`（`project_files` / `collect_definition`）、`tools/dev_tools.py`、`tools/tester.py`、`tools/runtime_tools.py` | `test_dev_multifile_submit.py`（提交收集 / 重启后仍能 import 自己的模块 / 越界与超限被拒 / 只有 entry 也合法） |
| 依赖只有「缺了才知道」，而且不知道缺的是谁 | 定义新增 `requirements`（≤10 条，工具可声明）；缺依赖时按 `No module named 'x'` 点名，并说清「声明过没有、本机不会自动安装」；测试与运行两处都把这句话放在诊断最前面 | `tools/spec.py`（`dependency_hint`）、`tools/tester.py`、`tools/runtime_tools.py` | `test_dev_multifile_submit.py` |
| 用户批准时不知道要跑的是什么项目 | 执行前审批的说明补上「项目文件：N 个」与「声明的依赖：…（不会自动安装）」 | `tools/dev_auth.py` | `test_dev_test_authorization.py` |
| 模型不知道能这么做 | `DEV_GUIDE` 第 3 条写明多文件项目与依赖声明；`dev_write_file` / `dev_list_files` 的描述改成相对路径口径 | `prompts.py`、`tools/dev_tools.py` | —（文案） |

边界（说清不夸大）：**没有受管依赖环境** —— 声明了不等于会装上，缺依赖仍然明确失败；
项目体积上限 40 个文件 / 单文件 200 KB / 合计 400 KB；一次调用一个临时目录，不落工作区。

**已验证**：`test_dev_workspace_multifile.py`、`test_tool_project_execution.py`、
`test_dev_multifile_submit.py`、`test_dev_tools.py`、`test_dev_workflow_integration.py`、
`test_dev_test_authorization.py`、`test_tool_lifecycle.py`、`test_tool_credentials.py`、
`test_sandbox_worker.py`、`test_tool_worker.py` 全绿；后端全量测试与 `scripts/check_docs.py` 见本次提交说明。

**仍未做**：项目级隔离依赖（QIO 管理的专用 Python 环境）；把工作区里的**二进制**文件带进定义
（现在只带能按 UTF-8 读回的文本文件）。

---

<a id="log-dev-conventions-injection-20260930"></a>

## 本轮变更：开发规范分节注入（2026-09-30）

补的是第一阶段第 5 条：规范原来是一份长文 `DEV_GUIDE`，创建任务时一次性灌给模型 ——
之后模型在写代码、排错、提交时，该看的口径已经不在眼前，而开头那份里大半内容当下还用不到。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 规范只有一整份长文 | 拆成 7 个分节（流程 / 需求规格 / 契约 / 测试与授权 / 提交 / 结论 / 恢复），并声明「每个步骤该拿哪几节」；**文本仍只有这一份来源** | `prompts.py`（`DEV_GUIDE_SECTIONS`、`DEV_GUIDE_BY_STEP`、`dev_guide`） | `test_dev_guide_sections.py`（每步只拿自己的那一节、没有孤儿分节、任何一步都不超过全文的六成） |
| 规范只在创建时出现一次，后面再也看不到 | 按步骤注入到对应的工具结果里：创建任务给「流程 + 需求规格 + 契约」；跑测试给「测试与授权」（通过与失败都给）；提交成功给「提交 + 结论」；`dev_list_tasks` 给「恢复口径」 | `tools/dev_tools.py`（`_with_guide`） | `test_dev_guide_sections.py`（创建结果含需求规格、不含提交口径；测试结果含执行授权与「不等于真实链路」） |

**已验证**：`test_dev_guide_sections.py` 全绿；`test_dev_tools.py`、`test_dev_workflow_integration.py`、
`test_dev_test_authorization.py`、`test_dev_multifile_submit.py`、`test_tool_lifecycle.py`、
`test_tool_create_events.py`、`test_tool_display.py`、`test_turn_facts.py`、
`test_final_answer_fact_check.py` 全绿；后端全量测试与 `scripts/check_docs.py` 见本次提交说明。

**仍未做**：规范分节仍写在代码里的长字符串，没有独立文件与版本号；用户可见的「开发规范」页面没有做。

---

<a id="log-scope-auth-query-revoke-20260930"></a>

## 本轮变更：范围授权的查询与撤销（2026-09-30）

补的是第一阶段里那条「查询/撤销的范围授权」：用户批准过一次「可以在这个环境里跑这个任务的
生成代码」之后，既看不到**授权范围**（在哪儿跑、能碰什么、用哪个凭据），也没有任何办法
收回 —— 只能一直有效。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 授权只是一句「已允许」，没有范围 | 批准时构造一份范围（能力 / 目录 / 网络与允许的主机 / 凭据引用 / 执行环境），**审批说明、落盘记录、之后查到的范围是同一份数据** | `tools/dev_auth.py`、`tools/dev_workspace.py` | `test_dev_authorization_scope.py`、`test_dev_test_authorization.py` |
| 授权查不到 | 新增 `GET /api/dev/authorizations`：列出仍然有效的授权与范围（任务、工具名、执行环境、能力、目录、网络、凭据、授权时间） | `api/server.py`、`tools/dev_workspace.py`（`authorizations()`） | `test_dev_authorization_scope.py` |
| 授权收不回 | 新增 `POST /api/dev/authorizations/{task_id}/revoke`：清掉这条授权并落盘，下一次测试（或提交复测）重新征求确认 | `api/server.py`、`tools/dev_workspace.py`（`revoke_test_authorization`） | 同上（撤销后 `test_authorized` 为假、重启后仍然为假、未知任务不报假成功） |
| 界面看不到、点不到 | 任务清单里展开时查一次授权范围，写着「已授权在本机受限子进程里跑它的测试；使用凭据：…」，并给一个「撤销授权」；撤销失败如实说「仍然有效」 | `frontend/src/components/DevTaskEntry.vue`、`stores/session.ts`、`services/api.ts` | `frontend .../DevTaskEntry.test.ts`（展开时查询、显示范围、撤销后提示消失、撤销失败不假装收回） |
| 任务列表看不到「这个任务授权过没有」 | `GET /api/dev/tasks` 每行补 `authorized` | `api/server.py` | `test_dev_authorization_scope.py` |

边界：这次收回的是**测试执行授权**；已经注册的工具走注册审批，不受这条撤销影响。

**已验证**：后端 `test_dev_authorization_scope.py`、`test_dev_test_authorization.py`、`test_dev_tasks_api.py` 全绿；
前端 `npx vitest run` 79 文件全绿、`npx vue-tsc --noEmit` 通过；后端全量测试与 `scripts/check_docs.py` 见本次提交说明。

**仍未做**：真机界面验收（撤销按钮只在组件测试里点过）；授权的**过期时间**没有做（现在一直有效到被撤销）。

---

<a id="log-evidence-progress-no-progress-pause-20260930"></a>

## 本轮变更：有证据的进展判断与无进展暂停（2026-09-30）

补的是第一阶段里那条「有证据的进展判断、无进展暂停」：原来的护栏只看**失败次数**
（同一工具 15 次告警 / 30 次停），一个「成功但毫无信息增量」的循环（反复读同一个文件、
反复查同一个状态）永远触不到阈值，只能把迭代预算和 token 烧完 —— 用户最后看到的
只是一句「预算用完」，不知道其实什么都没发生。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 「有没有进展」只按失败次数判断 | 新增按**证据**判断的 `ProgressTracker`：指纹 =（工具 + 规范化参数 + 成败 + 结果正文摘要）；连续 3 次拿到完全相同的指纹 = 这一轮没有新信息。结果变了（文件改过、状态变了）就不算重复 | `core/progress.py` | `test_progress_tracker.py`（同调用同结果三次即判、结果变化算进展、参数变化不算、失败反复也算、中间穿插别的调用会清零、阈值可配） |
| 预算被烧完才发现「一直在原地」 | 主循环每批工具调用后按**调用顺序**喂给进展判断；命中就**暂停**：有审批通道 → 走既有「继续/停止」通道问用户（用户选继续则计数清零接着跑）；没有通道 → 停下并写明原因 | `core/loop.py` | `test_loop_no_progress.py`（同样的调用提前停下且远没用完预算、发出 code=no_progress 的 WARNING、结果每次不同则照常跑完、用户选继续→跑完、用户选停止→停下并说明） |
| 预算这条兜底被顺带掩盖 | 三个预算用例改成「参数每次不同」：预算仍然是**兜底**，而「无进展」不该靠它来兜 | `tests/test_loop.py` | 同上 |

边界：判定的是「这几次调用拿到的东西完全一样」，不猜测模型意图；暂停不删任何东西，
用户可以选继续，也可以换一个方向重新说。真正的语义（`recoverable`、类别等）不参与判定 ——
那是自述，不是证据。

分工（第一次全量测试抓出来的）：**反复失败仍归 `RunawayGuard`**（15 次告警 / 30 次询问，
用户 2026-09-22 专门调过），进展判断只管「成功却没有信息增量」这一类护栏看不见的循环 ——
否则会把用户调过的失败保护悄悄提前到第 3 次。相应地，护栏与预算那几条用例改成
「参数每轮不同」，它们考的仍然是护栏/预算本身。

**已验证**：`test_progress_tracker.py`、`test_loop_no_progress.py`、`test_loop.py`、
`test_turn_facts.py` 全绿；后端全量测试与 `scripts/check_docs.py` 见本次提交说明。

**仍未做**：真机界面验收（「无进展暂停」在真实应用里的继续/停止条没点过）。

---

<a id="log-project-python-env-20260930"></a>

## 本轮变更：项目级依赖环境（按需受管的 Python）（2026-09-30）

补的是第一阶段里那条「隔离依赖、按需受管 Python 环境」：以前声明了第三方依赖也
没有任何地方能把它装上 —— 工具永远跑不起来，用户还得自己猜要装什么、装到哪。

| 问题 | 修法 | Implementation | Tests |
| --- | --- | --- | --- |
| 声明的依赖没人装 | 新增 `ToolEnvManager`：为每个**依赖集合**准备一个 QIO 管理的专用虚拟环境（目录在数据目录的 `tool-envs/` 下，按依赖集合指纹复用） | `tools/tool_envs.py` | `test_tool_envs.py`（无依赖不建环境、未准备时明确不 ok、按依赖集合去重、失败不记成「已就绪」） |
| 装依赖是一次网络 + 磁盘动作 | 必须先拿到用户确认（新增审批 kind `dependency_install`，列出要装的包）；拒绝或超时 → **不建环境、不跑测试**，并说明「没有同意」 | `tools/tool_envs.py`、`tools/dev_tools.py` | `test_tool_envs.py`、`test_tool_env_integration.py` |
| 测试与运行可能偷偷用错解释器 | 声明了依赖的工具：测试用专用环境的 Python；注册后的调用也用它，环境没准备好就**明确失败**（不静默回落随包环境） | `tools/tester.py`、`tools/runtime_tools.py`、`tools/executor_env.py`、`tools/sandbox.py` | `test_tool_env_integration.py`（测试跑在专用环境里 / 拒绝安装则不执行 / 无依赖工具不受影响 / 注册工具缺环境时拒绝执行） |
| 容器执行时依赖环境会被忽略 | 容器隔离执行 + 需要专用环境 → 直接说明「容器里不会装这套依赖」，请改用受限子进程或去掉依赖声明 | `tools/sandbox.py` | `test_tool_project_execution.py` |
| 界面看到安装请求会显示英文枚举名 | 审批标题加「安装依赖」；payload 里的包列表与说明沿用既有渲染 | frontend/src/components/ApprovalModal.vue（2026-10-26 已删除，统一审批由 UnifiedApprovalModal 承接） | `frontend .../ApprovalModal.test.ts` |

**真实链路验证（不是替身）**：本机用默认安装器实跑过一遍 —— 真建 venv、真从 PyPI 装
`six`、拿到专用解释器；第二次调用直接复用同一个环境（`reused=true`），没有重复安装。

**已验证**：`test_tool_envs.py`、`test_tool_env_integration.py`、`test_tool_project_execution.py`、
`test_dev_tools.py`、`test_dev_test_authorization.py`、`test_dev_guide_sections.py`、
`test_app_integration.py`、`test_tool_lifecycle.py`、`test_tool_restore.py` 全绿；
前端 `npx vitest run` 与 `npx vue-tsc --noEmit` 见本次提交说明；后端全量测试与 `scripts/check_docs.py` 见提交说明。

**仍未做**：依赖版本锁定（装的是声明里的约束，不是哈希锁定）；卸载 / 清理专用环境的入口；
容器执行路径下的依赖安装。

---

<a id="log-real-ui-acceptance-20261002"></a>

## 真机界面验收（2026-10-02）

第一次把这一批界面改动放进**真实运行的应用**里点了一遍（后端 `127.0.0.1:8734` +
Vite `127.0.0.1:5199`，独立数据目录，不碰用户的真实数据）。做法：按 `docs/status.md`
的已知形状在磁盘上准备一个未完成开发任务（含一条执行授权范围），启动服务，然后在应用内
浏览器里操作。

**看到的（验收通过）**

1. 对话页顶部出现「有 1 个工具开发任务没做完」——**不自动展开**；
2. 点开后是只读清单：「做一个把 Markdown 表格转成 CSV 的小工具 / 正在写代码 /
   还没跑过测试 / 更新于 2026-10-02 00:40」，下面一行是**授权范围**：
   「已授权在本机受限子进程（同一用户权限，不是安全沙箱）里跑它的测试；使用凭据：weather_key」，
   以及「撤销授权」「继续开发」两个动作；
3. 点「撤销授权」后，那一行授权说明与按钮**当场消失**；后端 `GET /api/dev/authorizations`
   返回空、`GET /api/dev/tasks` 的该任务 `authorized=false` —— 界面说法与后端事实一致；
4. 把授权写回 `state.json` 并**重启后端**后重新加载页面，授权与任务都还在（恢复路径有效）。

**验收中发现并修掉的真实缺陷**

- 顶部提示条（fixed、顶部居中）与对话页的「还没设置完 QIO」横幅**叠在一起**，
  横幅文字被压住（见本节验收截图之前的状态）。修法：横幅可见时给浮层一个偏移
  （`ConversationView` 设置 `--qio-top-notes-offset`，`App.vue` 的 `.top-notes` 读取它），
  横幅收起后自动回到 12px。修完在真实应用里复核：两行互不遮挡。
- 测试：`frontend/src/views/__tests__/ConversationViewNotices.test.ts`（横幅在→偏移存在、
  横幅收起→偏移清空）。

**仍未做**：这一批之外的老界面（星球、设置、审批弹窗）没有重跑人工验收；「继续开发」
按钮没有真点过（它需要真实模型凭据，本次环境没有）。

---

<a id="log-frozen-artifact-check-20261002"></a>

## 冻结产物验证（2026-10-02）

第一阶段里「真实冻结产物执行链」与「CI 用冻结产物验证」原来都是 NOT RUN。这次在本机
真的走了一遍：

1. `pwsh -File scripts/build_sidecar.ps1` → 打出 `qio-backend.exe`（56.9 MB，
   写入 `frontend/src-tauri/binaries/`）。本机 venv 没有 PyInstaller，脚本按既有设计用
   `uv run --frozen --with pyinstaller` 临时提供，不改动任何环境。
2. 对着这个 exe 跑 `scripts/frozen_worker_smoke.py`（新增，stdlib only），三项全过：
   - 单文件代码 → 恰好一行 JSON、值正确；
   - **多文件项目 + 入口 + 包内相对 import** → 值正确（这是本轮新加的「按项目执行」在
     冻结产物里的验证，不再是只跑源码）；
   - 先打印一行形似成功的结果、再以 17 退出 → 没有结果输出、不被当成成功。
3. CI 新增 `frozen-worker` 任务（windows-latest）：装依赖 → `scripts/build_sidecar.ps1`
   → `scripts/frozen_worker_smoke.py`；`docs/SETUP.md` 补上同一条本地路径。

**诚实边界**：上面第 3 步的**工作流文件本身没有在本机执行过**（没有 CI 运行环境），
它只是把已经在本机验证过的两条命令串起来；`frozen_worker_smoke.py` 与
`build_sidecar.ps1` 是实跑过的。安装包（Tauri NSIS）**仍未做端到端人工验收** ——
本轮只验到「后端冻结产物能按协议跑工具」。

---

<a id="log-reliability-convergence-20261002"></a>

## 本轮变更：可靠性收敛（2026-10-02）

这一轮没有加产品功能，只做「把已经发现且仍然成立的问题修到根因，并把修不了的边界写清楚」。
所有条目都带真实执行证据；没有用 skip / xfail / 放宽断言 / 平台特判换取绿灯。

<a id="h3-2868"></a>

### 执行链与 worker 协议（P0）

| 问题（复现） | 根因 | 修法 | 证据 |
| --- | --- | --- | --- |
| Windows 上 `tests/test_tool_worker.py` 3 条红：结果通道 stdout 全空、错误通道是字面 `\u5de5\u5177…` | worker 从不钉自己的 I/O 编码：结果用 `json.dumps(ensure_ascii=False)` 写 `sys.stdout`，cp1252 机器上只要有中文就 `UnicodeEncodeError` 死在结果通道；`sys.stderr` 默认 `backslashreplace` 把中文写成转义 | 协议通道钉死 UTF-8（字节层读写 + `reconfigure` 兜底），编不出去时降级成 ASCII 转义行（同一个 JSON 值）；结果行加字节上限，超限给**合法**的协议失败 | 显式 `PYTHONIOENCODING=cp1252` 子进程复现改前/改后；`tests/test_tool_worker.py` 新增 8 条在 cp936 与 cp1252 下都跑 |
| Linux CI 上 `tests/test_sandbox_worker.py` 10 条红，错误信息里是 `docker exit code 1` | ubuntu runner 的 docker 守护进程可用 → `auto` 选了容器路径；而测试的 fake worker 是 monkeypatch 内部 resolver，**只有受限子进程路径会读它**，注入被静默覆盖；容器分支还是第二套实现（只认最后一行、不校验 ok/value、不限长、超时只杀客户端） | 正常依赖注入 `SandboxExecutor(tool_executor=…)`，显式注入后 `auto` 不再探测 docker；容器路径跑**同一份 worker 源码**，协议判定收敛为唯一 `_parse_worker_result`；容器补齐 `docker rm -f <本次唯一名字>`、有界读取与取消语义 | 修前用进程边界桩复现出与 CI 逐字相同的 `error='docker exit code 1'`；CI run `36908760127`：backend py3.11 / py3.12 / windows-latest / frozen worker 全绿 |
| 冻结产物冒烟在 CI 第一条打印就 `UnicodeEncodeError`，冒烟本体结论未知 | 报告层没钉编码（cp1252 控制台） | 报告层按「tty 保留控制台编码 + `backslashreplace`，重定向写 UTF-8」处理，永不抛异常；新增 `--script` 源码模式 | CI 上真 onefile 产物 3/3 通过；本机 onedir 3/3 通过；`PYTHONIOENCODING=cp1252` 下源码模式 3/3 通过 |

- **环境变量白名单**保持逐项列出，绝不整体继承 `os.environ`；调用方显式注入的 `extra_env` 是受信通道，在白名单之后合并（有回归用例断言它进得去、而主机上的 `QIO_SECRET_MARKER` 进不去）。
- **进程树清理**的上层语义在 Windows 与 POSIX 上一致，断言完全相同（真子进程 + 存活标记 + 正对照）。

<a id="h3-2879"></a>

### 记忆派生：模型输出统一可修正层

| 问题（复现） | 根因 | 修法 | 证据 |
| --- | --- | --- | --- |
| `title` 120 字 / `summary` 4000 字 → 摘要、索引、实体卡、知识**全部归零**；`candidates` 50 条 → 知识静默为 0 | 硬上限直接压在 pydantic 契约上，调用方把任何 `ValidationError` 当成整条派生失败；旧归一化只补了 entities/keywords 两个字段 | 新增 `memory/model_output.py` 统一可修正层（声明式字段规则：类型/数量/长度/去重/空白/坏条目逐条丢弃），只有「无法解析 / 类型完全错误 / 必需结构缺失 / 无法安全恢复」才算失败；实体卡提炼也接入该层 | `tests/test_derivation_recovery.py`（45 条，含 8 类故障注入与「不可修复必须进 trace」） |
| 知识提炼失败只有 `logger.info`，没有状态行 | 摘要是派生任务、知识是内联的，两者不对齐 | 知识成为独立派生任务（与摘要同构：状态 / attempts / 可读 last_error / 可重试 / 幂等） | `tests/test_derivation_recovery.py`、`test_fault_injection.py` |
| 摘要被截断在数据里不可见 | 只有 trace note | `fragments.meta.summary_truncated` + `summary_repairs`（封块摘要与滚动摘要同口径），不改摘要正文 | 同上 |

<a id="h3-2887"></a>

### 检索与话题判定：阈值/权重来自真实 eval，不再来自历史常量

- 话题判定**由一条绝对余弦阈值管三种决定**（延续 / 切换 / 新建）改为 owner-first 三门槛；默认值来自 104 条真实 ONNX 语料（`bge-small-zh-v1.5:fp32`）。旧实现在同一语料上 `acc 0.279 / 延续召回 0.056 / 假新话题 0.926`，新实现 `acc 0.885 / 延续 0.930 / 真新话题 0.826 / 假新 0.074`。
  **诚实口径必须一起读**：分层 5 折「折内选参」的泛化估计只有 `acc 0.731 / 真新话题 0.696`；900 组网格里没有任何组合能把真新话题召回推到 0.80（分数带天然重叠）。两个数都写在代码注释与 `backend/evals/EXPERIMENTS.md` 里。
- 检索排序**由两层收敛为单层唯一入口**（`services/retrieval.py`）：候选阶段只产出底层相关度，规则分项作为信号带出；同一维度不再算两遍，第一层不再提前截断。默认权重由实验决定：`relevance=1.0 / rule=0.25`，**时效与话题亲和为 0**（权重扫描与 5 折里从未被选中）。臂对比：两层 `R@1 0.597 / MRR 0.664`，单层纯相关性 `0.792 / 0.840`，生产默认 `0.847 / 0.873`。
- 12 条旧话题评测里有 4 条用的是 `topic_eval` 的假几何体（同一条消息假值 0.2946 vs 真实 0.5259）——**测的不是产品路径**。已换成带模型身份的真实余弦快照（缺快照大声失败，不静默回落）；`backend/evals/baseline.json` 一个字节未改，六项指标全部不劣于基线。
  ＊其中 3 条标签（「好」「ok」「继续刚才那个」被标成新话题）是从**当时的实现回落行为**推出来的，不是语义地面真值，已按语义修正并在 `note` 写明理由；12 条旧集仍作护栏。
- Fragment 语义切分**保持 shadow**：44 条七类边界数据上规则臂 `acc 0.8182 / 误切 0`，规则+语义最好只多 1 例，而阈值从 0.35 挪到 0.45 误切就从 0 涨到 6 —— 这是数据支持的「先不启用」，不是没做完。
- 旧数据 `relation_type='unknown'`：只做可确认的推断，不编造关系；隔离实际由来源链与话题校验承担，实测无法扩大上下文。

<a id="h3-2897"></a>

### 授权、安全与打码

- **删掉旧创建路径** `ToolLifecycle.create_from_request`（审批之前就执行 AI 生成代码，复现：用户拒绝后沙箱仍执行 2 次）；新增源码守卫测试锁住它不会复活。
- **授权有明确生命周期**：本次执行 / 当前开发任务 / 长期授权（**没有**硬编码时长）；身份逐字段绑定 task、能力指纹、执行环境、目录、网络、凭据、内容摘要；范围只允许收窄，环境变化即失效。
- **隔离文案与策略同源**：`isolation` 由真实执行器推导并进指纹；「受限子进程」不再被称为安全沙箱。威胁模型与分阶段方案见 `docs/security/tool-execution-isolation.md`。**强制隔离未实现**。
- **打码补上「已知密钥登记表」与全局日志过滤**：登记表精确匹配（有界 64 条、只在内存、只在读路径喂入）+ 结构化 JSON（只动字符串叶子）+ 形状正则兜底；日志层覆盖 `msg` / `args` / `exc_info` 栈文本 / `stack_info`。真实渗透实验（工具回显 `QIO_KEY_*`）修前有 2 条出口把密钥原文交给模型，修后 5 条出口全部不含原文。
- **工具历史 `error` 通道**（第三条通道，docstring 只写了参数与输出）以前不打码也不截断，已与 `output` 同构。

<a id="h3-2905"></a>

### 运行时可靠性与可观测性

- **turn 时间账本**：新增 `trace/phases.py`，顶层阶段铺满时间轴（缺口变成显式的 `other`，嵌套只作细分不重复计）；阶段覆盖凭据/能力探测、上下文装配、检索、模型等待、工具等待、审批等待、落库、收尾记忆处理。真实一轮：`duration_ms=1699 = sum_ms 1699 / residual 0`，其中 `approval_wait 910ms` —— 这就是「模型 1.7 秒、turn 51.5 秒」的形状，现在有名字。
  ＊那次 51498 的**原始 Trace 不在本机**（两个数据目录都是空库），所以「那一次具体是不是审批等待」无法反查；修的是「不可解释」本身。
- **队列持久化**：迁移 25 `turn_journal`。受理即落 `queued`，worker 取到 → `running`，重启时 `queued`/`running` → `interrupted`（**不自动执行**）；`/api/runtime/state.interrupted_turns` 如实给出，`resend`（一次性 claim）或 `dismiss`。前端尚未接这两个入口。
- **import 边界**：新增每模块单独起进程的导入冒烟（对当前全部模块逐个新解释器导入）。已记录的循环导入**在当前 main 上不复现**；红绿对照证明旧的三入口测试抓不到它、新测试能抓到。
- **工具历史保留**：整条保留 / 单条删除 / 清空历史，**默认行为不变**（默认永久保留）。
- **取消语义**只做回归验证：queue 不被堵、HTTP client task 被取消、turn 正确 `cancelled`、不保存假 final。**供应商是否停止服务端生成与计费，QIO 无法保证。**
- **测试计时断言**：`test_trace_store` 的「200 次写入 < 1.0s」改成自校准相对口径（同进程同形状原生基线，实测 0.95–1.12x，阈值 3.0x）。原来那个绝对常数在这台机器上贴着原生基线本身，负载一高必红，会让「全绿」失去意义。

<a id="h3-2915"></a>

### 依赖与环境

- **依赖可复现**：安装时向 pip 要 `--report`，落成锁定清单（package / 精确版本 / 下载来源 / sha256 / Python 版本与平台 / 环境指纹）；重建按锁定版本装（全有哈希时进哈希校验模式），锁定版本装不上时如实标 `re-resolved`。环境身份 = 依赖集合 + Python 主次版本 + 平台。锁定清单两份存放，**删环境不丢**。
- **环境清理**：`inventory` / `cleanup_candidates` / `remove` / `cleanup` + 运维 CLI；删除三道闸（显式确认 / 仍被已注册工具引用则拒绝 / 无引用信息时保守拒绝），删除后工具侧明确提示「需要重新准备 + 重建会用哪批版本」。
- **容器依赖**：准备侧按锁定清单构建指纹 tag 镜像（本机有就离线复用，没有则一次审批后构建）；执行侧接上依赖镜像，**镜像缺失不回退**到受限子进程（回退等于用没有依赖的解释器跑一遍）。**容器执行路径本身未在本机真实验证**（本机无 Docker 守护进程），真跑在 ubuntu CI。
- **外部服务测试**：`qio-mocks.json` 显式模拟服务夹具 —— 默认断网（未声明 host 连 DNS 都不做）、只把声明过的 host 接到本机桩服务器、凭据只注入明显假值、结论固定写明「没有访问真实服务，不等于真实服务已验证」。

<a id="h3-2922"></a>

### 前端与发布

- 「继续/停止」条不再猜原因：无进展暂停不再显示「已达迭代上限 3/128」；预算耗尽的两种形状（迭代次数 / 输出 token）由后端给 `reason` + `budget_kind` + 人话说明，界面照说。
- 无障碍：凭据弹窗补 Tab 焦点循环；星球话题列表补 `listbox` 祖先；暂停条文案与 `aria-label` 同源。
- **发布闸门** `scripts/release_gate.py`（离线、不联网、不安装）：真实跑 `dist/` 得到 12 项 PASS + **1 项 FAIL** —— 安装包（2026-09-29）比 sidecar（2026-10-02）旧，**重打包前不要发布**。`--selftest` 会注入两种缺陷验证闸门自己会红，并已加进 CI 的 `docs consistency` 任务。
- **完整 NSIS 安装包端到端验收：未执行**（一步都没跑）。本会话环境拒绝工作树外与 HKCU 写入，安装器 `/S /D=` 8 秒后退出码 2、目标目录与注册表项均未产生。可离线完成的部分（发布闸门 + 人工清单）已交付，见 `docs/e2e-qualification-agent-g.md`；**该文档里所有通过的结论都不覆盖安装包**。
- 旧报告里的 favicon 404 与「assistant 数据到达前短暂 `tok 0`」经代码路径与真实启动采样核对，**均不再存在**（obsolete）。

<a id="h3-2930"></a>

### 本轮明确没有做的事（边界，不是 bug）

- ~~**真实强制隔离未实现**~~ **部分推进（第二阶段）**：工具子进程现在有两项**真实的内核强制** —— Job Object（内存/活动进程上限 + KILL_ON_JOB_CLOSE 收整棵树）与低完整性降级（写边界）。**网络与读仍未隔离**，AppContainer 在本机被拒（需要提权）。见下一节与 `docs/security/tool-execution-isolation.md`。
- **供应商侧停止生成 / 停止计费**：取消只能保证客户端 HTTP task 被取消。
- **非 Windows 平台**：Linux/macOS 仍未完整产品化验证。
- **Planet 手感**：`getContext('webgl2')` 约 101 ms、点开到星球视图约 101 ms，本轮**未复现** 1.5–3.4 秒的说法；没有为启动速度改动任何东西。真机 GPU / 高刷新率 / 触控板 / 冷启动仍需人工。

---
