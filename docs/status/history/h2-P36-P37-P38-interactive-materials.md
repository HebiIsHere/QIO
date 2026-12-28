<!--
历史归档 A11 — h2-P36-P37-P38-interactive-materials.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 4304–4639 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="h2-p36-materials"></a>

## P36 — 互动模式可用性修复：材料解析、草稿提升与附件预览（2026-10-12）

来源：用户在本机安装版 **v0.2.0**（`D:\QIO`，数据 `D:\QIO-data`）上报告的三个问题，分支
`fix/interactive-materials-drafts-preview`。三条问题各自有独立根因，**不是同一个 bug 的三种表现**。

<a id="h3-4309"></a>

### 一、冻结产物缺材料解析模块（问题：图片/文件"加不上、读不到"）

**现象（用户库中的原话，不是推断）**：`D:\QIO-data\app.db` 的 `board_understanding.context`
里，`honesty.materialsError = "材料解析模块不可用：No module named 'agent.interactive.materials'"`，
`materialsResolved = false`、`materials = []`；模型据此输出 `no_action`，并如实说"我无法读到图片内容"。

**根因**：`backend/src/agent/interactive/understanding.py` 用
`importlib.import_module("agent.interactive.materials")` 动态导入；PyInstaller 静态分析看不到动态
导入，`scripts/build_sidecar.ps1` 与 `backend/qio-backend.spec` 也没有该 `hidden-import`。
对已安装在 `D:\QIO\qio-backend.exe` 的产物逐字符串核对：
`agent.interactive.board_store / submission / understanding / execution` 都在，
**`agent.interactive.materials` 完全不存在**（`resolve_materials`、`image_unsupported`
等标识符也一并缺失）。结果：每次理解都静默降级成"没有材料"——文件卡片的正文读取
（`materials.py::_attachment_entry`）整条链路在安装版里从未生效。

**实现（两道保险）**：① `understanding.py` 增加一条**字面** `import agent.interactive.materials`
（`try/except ImportError` 兜底，只为让静态分析看见；`_materials_module()` 的 importlib 兜底与
材料错误的诚实语义不变）；② `scripts/build_sidecar.ps1` 与 `backend/qio-backend.spec` 显式声明
`--hidden-import agent.interactive.materials`。另有 `scripts/check_frozen_materials.py`（冻结产物自证：
解析 PYZ 模块清单 + 临时数据目录起真链路提交）与 `backend/tests/test_frozen_materials_packaging.py`（回归）。

**验证（对着三类真产物跑，不是只跑单测）**：

| 产物 | 模块清单 | 静态 | 真链路 |
| --- | --- | --- | --- |
| 现状安装包 `D:\QIO\qio-backend.exe`（0.2.0） | 3616 条，**无** materials | FAIL | FAIL：`materialsResolved=false`、`materialsError=材料解析模块不可用…`（与用户库原话逐字一致） |
| 修复后正式构建 `frontend/src-tauri/binaries/qio-backend-x86_64-pc-windows-msvc.exe` | 3617 条，含 materials | PASS | PASS：`materialsResolved=true`、材料 1 项 `source=inline` 正文读到 |

**真机端到端（修复构建 + 用户真实库副本 `D:\QIO-data\app.db`，真实模型 deepseek-v4.1-flash）**：

- 图片卡（已关联附件）→ `source=image_unsupported`，原因句「当前模型链路没有视觉能力……」；
  0.2.0 坏包在这里是 `materials=[]` 且整条解析模块缺失。
- 文件卡（挂用户真实 `简报_2026-06-30.docx`）→ `source=attachment_text`、`chars=4000`、`truncated=true`，
  正文首段真的被读出来（此前安装版这条链路从未生效）。
- 勾选的注释（正文已确认）→ `requirement.text` 就是那张卡的文字；0.2.0 里是 `""` 与「（无文字）」。

<a id="h3-4345"></a>

### 二、勾选的注释 QIO 看不到（问题三）

**现象**：用户写下的文字停在编辑草稿里（`board_drafts` 有 `card:c_mv4io4hf1uuka = "为什么链路不可用？"`），
而卡片正文 `content` 是空串；快照时间线为 `选择卡片 → 勾选注释 → 清空选择 → submitted`。
提交后的理解上下文 `requirement.text = ""`、卡片 label 是「（无文字）」，模型输出 `no_action`。

**根因**：卡片编辑框的输入只进草稿（`BoardCard.saveDraftInput`），只有点「完成编辑」才把正文写进卡片；
而 `store.submit()` 只调 `saveNow()`（保存板面），**不提升草稿**。后端只读 `card.content`
（`models.selectable_cards` / `materials.py`），因此"已勾选"的卡片在提交载荷里是空正文。
对照实验（用真实模型）：把同样文字确认进正文后再勾选提交，上下文里 `requirement.text` 与
`materials[].source="inline"` 都正常——**勾选语义没问题，断点在未确认草稿**。

**实现（策略由用户拍板：提交时把草稿提升为正文）**：`store.submit()` 在 `saveNow()` 之前把未确认草稿
写进该卡 `content` 形成候选板面，再走既有「保存 → 版本门 → 影响确认 → 提交」链路（`promoteDraftsBeforeSubmit`）。
边界与口径：

- 只提升**这次会进提交快照**的卡片；**未勾选的注释草稿一律不提升**（越过「勾选才允许 QIO 查看」= 越权）；
- 存在未决草稿冲突 / 正文内容冲突的卡片**不提也不提交**，给出可读原因，两份内容都留着；
- 旧草稿只通过既有 `requestDraftClear` 登记，真正的清除仍由 `saveNow` 按登记版本执行（没有第二套清理，
  用户随后又输入的新版本不会被误删）；
- 提交**结果未知**（没有拿到回执）时不声称「已生效」，并用既有 `setDraft` 把草稿候选放回；
- 计数只认「回执里的本次快照与提升后的正文逐字一致」的卡片，不谎报；
- 副作用（如实记）：影响确认未完成时，提升已经写进候选并保存成功，但本次提交被拦下 —— 用户会看到
  正文已是那段文字、提交未发生，可重新提交。

<a id="h3-4370"></a>

### 三、图片/文件卡片无法预览（问题二）

**事实**：互动板面**完全没有**附件打开/预览接线——全仓库 `openAttachment()` 只在
`Composer.vue` 与 `MessageItem.vue` 调用；`BoardCard.vue` 在关闭态只渲染一行
「还没有关联已保存的附件」文字，从不渲染图片内容，也没有可点的打开入口。能力本身是现成的
（`fetchAttachmentContent` / `openPlanFor` / `openBlobInNewTab` / 桌面壳的
`open_attachment_path` 与 `reveal_attachment_path`），缺的只是接线。

**实现**：卡片增加"查看/打开"入口（桌面走系统默认程序、可执行类只"在文件夹中显示"、浏览器走带认证
fetch 的 blob 新标签页），图片有关联附件时显示缩略图；没有 `attachmentId` 时保持既有诚实文案。

<a id="h3-4381"></a>

### 四、图片视觉能力（已接入，见第八节）

v0.2.0 里图片只能是 `image_unsupported`（"只登记元数据，不声称看懂内容"）：`ChatMessage.content`
是 `str`、`native.to_openai_messages` 只发字符串，凭据体系虽有 `vision` 用途标签却没有多模态通道。
本轮把这条通道补齐了 —— 契约见 `docs/interactive-vision-contract.md`，落地见第八节。

<a id="h3-4387"></a>

### 五、窗口审计与闪现修复（用户单独要求）

完整清单（37 条，含触发操作、代码位置、会开出什么、是否本意、无窗口标志、最小复现）见
`docs/window-audit-report.md`。结论摘要：

- **C 档（用户没做任何事也会闪）**：`reg query` 系统代理探测（`updater_net.rs:321`，每次启动 + 启动后 10 秒 +
  每 24 小时 + 点「检查更新」）与 `taskkill`（`ownership.rs`）都经 `run_command_with_timeout` 用
  `std::process::Command` 拉起且无创建标志；release 壳是 GUI 子系统（PE subsystem=2），于是每次都新分配
  并显示一个控制台窗口。实测：启动头 13 秒 4 次可见窗口（各 194–394ms），taskkill 约 1.17 秒；
  对照组只加 `CREATE_NO_WINDOW` → 0 次。
- **A 档（本意）**：原生文件选择器（两条入口：`attachment_picker.rs` 的 `GetOpenFileNameW` 与 WebView2 的
  `input[type=file]`）、系统默认程序打开附件、`explorer /select`、外链交给浏览器、安装器、第二个实例。
- **B 档（需确认/需批准）**：启动失败对话框（`QIO_STARTUP_ERROR_DIALOG=0` 可关）、agent 执行任意程序、
  以及后端子进程「靠继承隐藏控制台」这一结构脆弱点（后端自身 0 处 creationflags）。

**修复**：`ownership.rs` 的 `run_command_with_timeout()` 统一按 `CREATE_NO_WINDOW` 创建子进程
（`reg` 与 `taskkill` 两条路径共用这一个函数，一处改动全覆盖；`explorer.exe` 是 GUI 程序，不走这里、
无需改动）。

**实测（同一采样器、各自独立启动，只统计控制台/终端类可见窗口）：**

| 壳 | 启动全过程控制台类窗口事件 | 说明 |
| --- | --- | --- |
| 旧安装版 `D:\QIO\qio.exe`（0.2.0） | **10 条** | QIO 主窗口 2 条 + `reg.exe` 拉起的 WindowsTerminal 窗口 8 条（启动头 2 秒内） |
| 新构建 `target/release/qio.exe`（本次修复） | **2 条** | 只剩 QIO 主窗口自身；`reg` 的终端窗口归零 |

**未修（如实记）**：后端子进程的创建标志仍靠继承（结构脆弱点，见审计报告 B-3）；
`BoardCard` 的 url 卡片 `target="_blank"` 被 wry 默认吞掉（点了没反应）——属 UX 缺陷，非窗口问题，本轮未改。

<a id="h3-4416"></a>

### 六、验证与未验证项（P36）

- 前端：`npx vue-tsc --noEmit` 无诊断；全量 `npm test` **319 文件 / 2529 用例全绿**。
- Rust：`cargo test --lib` **31 passed**（含 `run_command_with_timeout` 的超时与输出用例）；
  `cargo check --all-targets`、`cargo test --no-run` 通过（无 error / unused 警告）。
- 后端：材料与互动区域定向全绿；`tests/test_docs_check.py` 在本轮修正「最后核对」日期后通过；
  受影响的附件 / 轮次 / 克隆回滚 / 互动共 10 个用例文件全绿（`test_r7_disconnect_cancel_verify` 多次重跑稳定通过）。

- **未验证（不粉饰）**：
  1. 窗口闪现修复是 Rust 代码改动，本轮只重建了后端 sidecar、**没有重建/重装 Tauri 壳**，
     所以「用户不再看到控制台闪现」尚无实机运行证据（代码级 + 对照实验证据在审计报告里）；
  2. 安装包（NSIS）本轮未重建，安装器的实机流程未跑；
  3. 草稿提升与附件预览没有真实界面走查（本环境不启动 Tauri）；组件/状态层有自动化覆盖；
  4. 视觉能力本轮**未做真实凭据的实机验收**（见第八节「未验证」）。

<a id="h3-4431"></a>

### 七、两条既有红的处置（本轮一并修掉）

**① `test_r7_disconnect_cancel_verify.py::test_disconnect_does_not_start_the_turn_after_gate_release`**
（契约 §1.1「准备期间的断连也是取消」）。根因不是断连没送到 —— 用 ASGI 层探针实测：
`http.disconnect` 在客户端 FIN 之后 0ms 就到达（日志：`receive#2 -> http.disconnect`），
而 `asyncio.wait(FIRST_COMPLETED)` 在 bind（磁盘拷贝在线程池里完成）先就绪时**立刻返回**，
监听任务虽然被唤醒却还没被事件循环跑到 → `any(w.done())` 为假 → 本轮被放行并调用模型。
对照实验：改动前 6/6 次都调用模型；给取消证据一个有界调度窗口后 6/6 次都判为取消、0 次调用。
第二段证据（观察窗实验）：断连与闸门释放间隔 0–2ms 时取消仍会漏（留下无人认领的克隆），
≥5ms 就干净 —— 说明还有一条「取消落在提交边界之后」的路径必须显式补偿。

修法（三处，都在既有语义上收口，不新增协议）：

1. `api/server.py::_prepare_with_cancel`：bind 完成后再让出**有界次数的任务切换**
   （`_CANCEL_EVIDENCE_TICKS`，只让出调度、不引入时间延迟、不轮询网络），再看取消证据；
   两条取消路径合并为同一条收尾（bind 必须真的被取消并等到它结束 —— 附件侧的整轮补偿挂在
   `CancelledError` 上，只取消不等待会留下无人认领的克隆）。
2. `services/attachments.py::bind_for_turn` 新增 `should_abort`（同步判据）与 `created_ids`：
   接受边界前再问一次「这一轮还要不要」，要取消就整轮补偿并返回空绑定；新建的克隆 id 如实
   暴露给调用方。
3. `api/server.py`：`/api/turns` 与 `/api/turns/resend` 都传同步判据；取消落在「已提交、未放行」
   的窗口里时，按 `created_ids` 回收这次新建的副本（只删自己新建的行，不碰既有行与别人的绑定）。

**② `test_interactive_during_heavy_work.py::test_maintenance_does_not_block_the_loop`**：
该用例写死 `100ms` 阈值，而同一文件其它用例已经改成「随刺激时长缩放」的预算；
执行器线程被 CPU 抢占造成的调度延迟（实测 116ms）会被误判成回归。改为同一口径
（`loop_stall_budget_ms(12 × 50ms)`，即 300ms 预算）：修复前 600ms 级的同步重活仍然抓得住，
环境地板不再造成假红。同文件的取消延迟断言一并统一。
<a id="h3-4459"></a>

### 八、视觉能力：图片真的交给模型看（2026-10-12 追加）

契约：`docs/interactive-vision-contract.md`（材料来源四种事实、唯一交付闸门、凭据选择、交付边界、
消息形状、测试清单）。落地：

* 消息形状：`agent/adapters/base.py` 新增 `ImagePart` 与 `ChatMessage.images`；
  `native.to_openai_messages` 把带图消息发成多模态数组（文本在前、`[图片] <标签>` 与 `image_url` 紧随），
  **没有图片时逐字保持字符串形状**（兼容只认字符串的端点）。native 适配器声明 `supports_images=True`。
* 材料层：`materials.resolve_images()` 是**能力无关**的读取层（只回答「字节读得出来吗」）；
  `resolve_materials(..., vision=...)` 在视觉可用时把图片记成 `image_delivered`（read=true），
  不可用时维持 `image_unsupported` 并写清原因（没有附件 / 取不到 / 状态不是 ready / 格式不在交付集合 /
  超过 8 MiB 上限 —— 超限**不截断**，因为半张图会给出错的画面）。
* 交付闸门只有一处：`understanding.build_context(..., vision=...)`；`vision=False` 时 `context["imageParts"]`
  必为空、材料必为 `image_unsupported`。`image_parts_from_context()` 只做形状转换，
  于是「这次交付了哪些图片」可从落库上下文重建。
* 凭据选择：带图时优先 `vision` 用途凭据（`AppContext.build_vision_adapter`），没有就如实回落主循环；
  回落之后能否交付图片仍由适配器声明决定，**回落不等于假装看得见**。
* 自动修复那一轮同样带图（否则等于让模型在看不见图的状态下重出 JSON）。

**测试**：`backend/tests/test_interactive_vision.py`（真实 PNG 字节、data URL 与原字节一致、无视觉时如实降级、
没有/取不到附件与超限各自的原因、不可见卡片不交付、纯文本形状不变、上下文闸门、上下文可重建内容块）。

**未验证（不粉饰）**：本轮没有真实视觉凭据，所以「某个具体模型看图的效果」没有实机验收 ——
协议形状、降级路径、交付边界与闸门都有自动化覆盖，但「模型判断质量」不在本轮证据范围内。


---

<a id="h2-p37-unified-cards-media"></a>

## P37 — 统一文字卡 · 持续许可 · 卡片内真实预览 · 多媒体对话（2026-10-12）

- **Status：** partial
- **基线：** 标签 `v0.2.1` = `65cdd7e3759fe44e12c6802a0cf41777bfc2e086`（远端与本地 SHA 一致，未改用 main）。集成分支 `feat/unified-cards-media-preview-021`；契约基提交 `dacc7cb`。五路并行（共享内容模型 / 统一文字卡与迁移与持续许可 / 真实文件预览 / 多媒体聊天 / 临时布局），各自独立 worktree 与分支，主智能体负责契约冻结、公共文件、顺序集成与最终验证。没有合并 main、没有发布版本、**只追加迁移 41/42/43**（历史迁移一字未改）。
- **契约：** `docs/superpowers/plans/2026-10-12-unified-cards-media-preview-contract.md`（冻结接口与数据形状）、`docs/superpowers/plans/2026-10-12-unified-cards-media-preview-plan.md`（方案 / 分工 / 验证清单）；互动语义见 `docs/interactive-mode-contract.md` §1.4 与新增 §1.4.1；多模态事实见 `docs/interactive-vision-contract.md`（新增 §8 音频与视频）；架构见 `docs/architecture.md` §15。

<a id="h3-4493"></a>

### 一、统一文字卡

- **只有一种字符卡**：文字卡。`backend/src/agent/interactive/text_card.py` 与 `frontend/src/interactive/textCard.ts` 是同一套规则的两侧实现，契约测试锁死三条性质（代码逐字保真、`serialize(parse(t)) === t`、块序稳定）。
- **一个连续编辑区**：编辑面是单个文本域，工具栏对选中文字或段落设置格式（加粗 / 斜体 / 行内代码 / 删除线 / 标题 / 列表 / 引用 / 链接 / 代码块），格式动作只改文本并把选区还给用户；在文字、链接与代码之间继续输入、移动光标、选择、撤销重做都由文本域自身承担。
- **卡片显示**：块各自渲染；代码块显示语言并可复制；链接显示地址、可编辑、可打开（沿用既有外链白名单）。
- **添加菜单与识别**：新建字符内容只有「文字卡」，默认未许可；代码文件仍属于文件材料（只读预览），与卡内代码块不是一回事。

<a id="h3-4500"></a>

### 二、历史卡片逐张迁移

- 旧 code 卡 → 一个代码块（正文逐字、语言保留）；旧 url 卡 → 一个链接块（地址与标题保留）；旧文字注释卡补齐块结构。**逐卡迁移，绝不合并**；id / 位置 / 分组 / 关系 / 书签 / 折叠 / 草稿键 / 任务引用全部保留。
- 迁移在板面状态的加载 / 保存层执行一次（`text_card_migration`，seq+1），**幂等**；历史快照表按原样可读。
- **可见范围不变**：旧注释保留原许可；旧代码 / 网址卡迁移后 `checked=true`（它们过去默认在材料范围内）。迁移不会让任何原本不可见的内容变成可见。

<a id="h3-4506"></a>

### 三、许可持续有效

- 一张文字卡只有一个整卡许可，覆盖卡内文字、链接与代码；未许可时**整体不交付**（链接地址、代码正文与派生文本都不进入提交载荷、材料解析与模型请求）。
- **提交不再取消勾选**：`checkedCleared` 恒为空数组（字段保留以兼容旧前端），直接路径与幂等重放路径一致；只有用户手动取消（或隐藏卡片）才失效。
- 遗留 code / url 卡在迁移完成前一律不可见。

<a id="h3-4512"></a>

### 四、卡片内真实预览

- 点卡片上的「展开预览」，这张卡片本身扩大阅读区域；「收起预览」收回；收起时仍显示文件名、类型与状态。
- 支持范围：图片（等比 + 放大 / 缩小 / 适应）、PDF（前端 pdf.js 逐页、保留原页面外观）、Word / Excel / PowerPoint（后端结构化转换 + 原卡片渲染）、代码 / 文本（行号 + 语言，只读）。**旧版 .doc / .xls / .ppt 不支持内嵌预览**，界面给可读原因并保留打开 / 另存入口。
- 转换与缓存：`attachment_previews` 按（附件, 版本, 配方）缓存，版本变化重新转换、旧结果绝不复用；转换在工作线程执行、可取消；超限标注截断；损坏 / 加密 / 未支持分别给不同原因，**不返回 500**。
- 阅读位置（页码 / 幻灯片 / 工作表 / 行 / 缩放）按附件 id + 版本落库，版本不符回默认。
- **预览 ≠ 模型已读**：`backend/tests/test_preview_real_files.py` 用同一份真实 .docx 同时给出「预览可用」与「材料是否读到正文」两条链路的结论对照。

<a id="h3-4520"></a>

### 五、临时布局（展开与让位）

- `frontend/src/interactive/cardLayout.ts` 是纯函数：展开卡原位放大，相交的未展开卡按最短方向让开（最多 8 轮，仍相交记为 `displaced`，不隐藏也不硬推）；多个展开卡之间互不让位。
- **只影响显示**：展开 / 让位 / 收起前后板面坐标与版本号逐字节不变，不产生表达，不触发模型理解或任务暂停；展开期间用户手动移动过的卡片，收起后停在新位置。
- 减少动画下完全不做过渡动画；展开状态下按 Esc 只收起预览。

<a id="h3-4526"></a>

### 六、多媒体对话

- 两处入口（对话模式聊天 + 互动悬浮聊天）共用同一套会话、附件与多媒体处理；悬浮聊天只发送当前消息与明确选定的附件。
- **能力以本次真实链路为准**：适配器声明 `supports_images` / `supports_audio` / `supports_video` / `audio_transcription`；没有能力就如实降级，绝不静默改用用户未配置的外部服务。
- 事实口径（八种 `source`，见 vision 契约 §8）：图片字节已交付 / 音频字节已交付 / 音频经派生转写（带时段与提供方）/ 视频字节已交付 / 视频按时间点抽样帧（带时间位置，明确「不是逐帧」）/ 各自对应的不支持与不可读原因。
- 派生处理需要本机可用的 ffmpeg，查找顺序与随包方式见 `docs/SETUP.md` §2.1；找不到时如实说明「这台机器上没有可用的转换程序，也没有随包提供」。
- 材料依据进入本轮回答以及需要再次调用模型的后续步骤（用记录请求的假适配器断言每一次调用都带着依据）。
- 互动板面提交本轮只完成图片：按提交时冻结的可见范围、材料身份与版本取图；隐藏 / 删除 / 未许可不通过派生结果绕过范围判断；视频与音频不在板面提交理解范围内。

<a id="h3-4535"></a>

### 七、数据库与接口

- 迁移 **41** `attachment_previews`、**42** `board_preview_state`、**43** 补偿入口（40 的全部语句 + 41 + 42）。文字卡内容不新增列（存在板面状态的卡片 meta.doc）。
- 接口：`GET /api/attachments/{id}/preview`、`GET/PUT/DELETE /api/interactive/boards/{boardId}/preview[/{cardId}]`；`GET /api/attachments/{id}/content` 的 Range 行为沿框架自带实现。
- `backend/src/agent/api/server.py` 只做两件事：挂载预览路由（一行）+ 补齐内联安全后缀（代码 / 文本一律 `text/plain`）。

<a id="h3-4541"></a>

### 八、验证

- 开发期定向：内容模型前后端契约测试；P1 后端（迁移 / 许可 / 材料）；P2 预览转换与真实文件端到端（六类格式 + 旧版 Office + 损坏文件 + 预览与模型读取分开）；P3 媒体服务与会话链路；P4 临时布局纯函数与接线。命令与结果记录在 `docs/superpowers/plans/2026-10-12-uc-ledger.md`。
- 全量本地验证与 CI：各执行一次，运行号与 SHA 回填在台账与交付报告里。

<a id="h3-4546"></a>

### 九、已知限制（不粉饰）

- Word / Excel / PowerPoint 的卡片内预览是结构化正文与表格预览，不是逐页原版面渲染；PDF 与图片保留原外观。
- 旧版 Office（.doc / .xls / .ppt）不支持内嵌预览。
- 音频转写与视频抽样依赖本机可用的转换程序与所选链路的真实能力；缺失或链路不支持时只给诚实结论（派生转写的实际交付范围以交付报告为准）。
- 「已交付模型」是请求侧的事实，不等于「模型理解正确」；抽样帧不等于逐帧读取；转写文字不代表理解了语气、音乐与全部环境声音。
- 真实模型 API 的联网验收不在自动化范围内：多模态链路的协议形状、降级路径与交付事实由 fake / mock provider 覆盖。

<a id="h2-p38-image-delivery"></a>

## P38 — 会话模式的图片交付缺口修复（2026-10-13）

<a id="h3-4556"></a>

### 一、问题（真实故障，用户侧观感是「无法识图」）

- 桌面端 0.2.2 里，在**对话模式**（含互动悬浮聊天）附一张 .jpeg，模型拿不到画面：
  它只收到「本轮附加了哪些文件对象」的通知，再通过 `read_attachment` 拿到尺寸/大小这类元数据，
  于是如实回答「我看不到画面」。
- 证据（真机数据）：附件 `state=ready`、`turn_id` 已绑定；该轮 `input_tokens` 只有一万出头
  （一张 65KB 图的 base64 远不止这些 token）→ **字节从未进入请求**；trace 的 `warnings` 为空。

<a id="h3-4564"></a>

### 二、根因（四处，缺一处都不成立）

1. 会话轮的媒体候选清单 `collected_media_candidates` 用 `classify_media_kind` 归类，
   而它按设计**只认音频 / 视频** → 图片归类为空 → 候选为空 → 没有内容块。
2. 媒体分派 `_media_candidate_entry` 没有图片分支：非音频的候选会**落到视频分支**去 ffmpeg 抽帧，
   回执写成 `video_unsupported`「没有抽到任何一帧」（实测）。
3. `media_facts_note` 没有 `image_delivered` 这一条，即使交付了也不会写进提示词。
4. 主循环 `core/loop.py` 本就能消费 `media_parts` 里的 `ImagePart`，但**对话路径没有生产者**：
   图片内容块只在互动（板面）路径构造，视觉凭据选择也只发生在互动 API。

<a id="h3-4574"></a>

### 三、修复

- `services/attachments.py`：`classify_media_kind(name, *, include_images=False)` —— 默认语义不变，
  只有会话媒体清单显式传 `include_images=True`；图片交付格式与上限沿用既有交付集合（png/jpg/jpeg/gif/webp，8MiB）。
- `interactive/materials.py`：收集器传 `include_images=True`；`_media_candidate_entry` 新增**图片分支**
  （有能力位就交付真实字节并记 `image_delivered` + `ImagePart`；没有能力位 / 格式不支持 / 超限一律 `image_unsupported`
  并给可读原因、不截断、不猜画面）；新增**显式 video 分支**，其余类型如实记 `unreadable`
  （历史反例：非媒体曾被当成视频抽帧）。
- `services/turn_orchestrator.py`：`media_facts_note` 增 `image_delivered` 一行（「真实字节已交给本次链路，由模型自己看」）。

<a id="h3-4584"></a>

### 四、边界（不粉饰）

- 对话轮**不**因为「有 vision 标签的凭据」而切换链路：凭据策略明确主循环优先 `main-loop`
  （`credentials/policy.py` 的注释记录了「专项凭据被主循环悄悄拿去用」这个历史问题）。
  能力位以**本次真实链路**为准；没有视觉能力就如实降级。
- 「已交付」是请求侧事实，**不等于**所选模型一定能看懂：这条仍由使用者的模型决定。
- 本轮只修「对话模式的图片」这一格；音频 / 视频原有行为不变。

<a id="h3-4592"></a>

### 五、第二个坑（用线上那张 65KB .jpeg 实测才发现）

- 候选拿到之后，交付又被拒了一次：回执 `image_unsupported`「不把无法确认媒体类型的字节当图片发给模型」。
- 原因：展示标签 `_label` → `_snippet` **只留 24 字符**，而 QIO 的附件副本名是「哈希 + 原名」（线上那张 52 字符），
  于是标签被截成「…」、**扩展名跟着丢**，按标签判断媒体类型必然判不出来。
  音频 / 视频之所以没暴露，是因为它们有 `audio/*` / `video/*` 通配兜底；图片按设计**不允许**猜 MIME。
- 修法：`_media_candidate_entry` 把候选里的**真实文件名**传给三个 builder 做媒体类型判断（`media_name`），
  展示文本仍用 `shown`。新增两条回归：长哈希名图片仍交付、长名音频拿到真实 MIME 而不是通配。
- 线上数据复核（拿真附件真轮次跑修复后的代码）：候选 `image` / 65138 字节 → `image_delivered` / `read=True`，
  内容块 `ImagePart(image/jpeg)`，解码后 **65138 字节与文件逐字节一致**，提示词里出现「图片「…」的真实字节已交给本次链路」。

<a id="h3-4603"></a>

### 六、第三个缺口（独立复审发现：读不到字节时静默丢弃）

- 复审用 100MB+ 的**引用型** .jpeg 实测：这类附件（`kind=reference`，>100MB 不复制副本）
  在 `content_target` 上必然报错，而收集器当时是 `except: continue` → **候选为空、连一句说明都没有**，
  模型完全不知道有这张图。这违反本项目「要么交付、要么如实说明」的口径。
- 修法：收集器取不到路径时**不再丢弃**，而是带 `path=None` + `unreadable_reason`（直接用服务端那句可读原因）
  继续走到 `resolve_media`，由它产出一条 `image_unsupported`（音频 / 视频同理）；
  `_media_candidate_entry` 优先采用候选带来的具体原因；同时修掉自己引入的一处 `Path(None).stat()` 崩溃。
- 新增回归：引用型大图 → 有 1 条候选（`path is None`、带原因）→ `image_unsupported` 且不交付内容块。
- **同一类静默丢弃还有一处**（复审用「删掉副本」实测）：`state != "ready"` 的附件原来也是直接 `continue`
  → 候选为空、没有任何说明。现在一并改成带可读原因（「这个附件当前不可用（…）」）继续走交付判定。
- 新增回归两条：引用型大图、副本丢失（`state` 非 ready）都必须给出带原因的 `image_unsupported`。
- 记进契约：`unreadable` 作为合法的 `source` 值写进 vision 契约 §8.2（原表只列了音视频与图片）。
- 仍未覆盖（如实记）：同一入口另有 `limit=50` 的截断（第 51 个附件会被静默略过，与 `read_attachment` 同源上限）；
  前端 `components/mediaFacts.ts` 对未知 `source` 会渲染成「尚未识别的来源取值」，未在本轮补 —— 它不在会话媒体链路上。

<a id="h3-4619"></a>

### 七、第四个缺口（复审指出：互动板面「文件」卡里的图片）

- 现象：在板面用**「文件」入口**加一张 .jpeg → 走 `_attachment_entry` 的 `mode == "image"` 分支，
  那里**硬编码**「当前模型链路没有视觉能力」且从不读字节 —— 链路其实有视觉能力时，这句话是假的，
  用户也永远拿不到画面。图片卡（`kind="image"`）没有这个问题，只有文件卡走了这条老路。
- 修法（两处必须同时改，否则会出现「标了已交付却没有内容块」的假账）：
  1. 把图片的交付事实拆成共用核心 `_image_fact`（图片卡与文件卡共用同一份判断与措辞），
     `vision` 从 `_resolve_card` → `_file_entry` → `_attachment_entry` 一路传下去；
  2. `resolve_images` 也接受 `kind="file"` 的卡片 —— `_deliverable_image` 只认可交付图片类型，
     所以 docx / pdf / txt 这类文件卡天然返回 None，不会误交付。
- 新增 4 条回归：文件卡图片在有 / 无视觉能力下的两种事实（有视觉能力时不许出现「没有视觉能力」）、
  非图片文件卡不许标成 `image_*`、以及上下文档（`build_context`）里真的带上 `imageParts` 并可重建内容块。

<a id="h3-4632"></a>

### 八、验证

- 新增 `backend/tests/test_chat_image_delivery.py`（17 条，**不需要 ffmpeg**：图片夹具是内嵌的真实 JPEG/PNG 字节）：
  候选清单认图片（根因回归）、交付字节与文件**逐字节一致**、无能力位如实降级、超限不截断、
  格式不支持点明格式、非媒体不被当视频抽帧、事实文案、以及真实流水线的两条端到端
  （每次模型调用都带着图片 / 没有能力位时在提示词里如实说明）。
- 受影响套件（媒体族 + 互动材料 + 视觉 + 冻结产物打包 + 新用例）共 96 条全过。
- 尚未在真机安装版上复验（需要出 0.2.3 并走发布闸门）。
