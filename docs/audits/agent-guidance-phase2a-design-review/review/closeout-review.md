# 收尾修正独立验收与修后复核记录（Agent D）

> **范围：** 仅 R1–R5 五项收尾修正及其直接必要的统计、引用、证据、报告同步，和交付一致性。不是产品视觉/输入法/权限安全/性能验收，不代替原轮 G 或未来正式规范获批。
> **角色与限制：** Agent D 独立只读复核，未派生下级代理，未修改生产代码、正式文档、测试、数据库、工作流或依赖；只按 Lead 后续明确准许写入本文件。未运行产品测试、构建、服务、Tauri/WebView、浏览器、IME/E2E、数据库、模型、CI 或性能任务。唯一运行的脚本为审查目录标准库只读校验 `evidence/validate.py`（初次一次、修后一次）。
> **基线：** 原审 `6877b7cb1f7297b160963172c78ddcfbba97e47a`；本轮修正基线 `ea6b3548fb8ad746b6a6af111f07d11a126a150d`，分支 `docs/qio-agent-guidance-phase2a`。D 初核和修后复验时读到的本地 HEAD 与 upstream 均仍为该基线；Lead 的修正在工作树未提交。实际最终提交 SHA 由 Lead 提交后提供给 D 只读核对，并以 D 的复签消息确认，本文件不预先登记、不假称已推送。

## 1. 初次复核结论

**不通过（存在 3 项交付一致性阻断，均落在 R2/R4 与其直接证据、统计同步；R1/R3/R5 的指定实质结论未发现阻断）。**

初核实读了 REPORT、design-principles、implementation-gaps、next-step-plan、obsolete-designs、owner-decisions、statistics、reviewed-files、source-ledger、documents、test-constraints、conflicts、owner-decisions.jsonl、validate.py、verification、validation.out.txt、independent-review 以及 R1/R3/R4/R5 所需窄范围源码与静态测试。逐项摘要：

- **R1 通过（只读静态）。** 生产链成立：`BoardCard.vue` 导入 `ReplyCardEditor`，`isReplyCard` 限 `kind === "reply"`，编辑态 v-else-if 分支真实挂载并绑定 `:value=editorText`、`@change=onReplyChange`；`editorText` 编辑态草稿优先否则回复原文；`onReplyChange` 写 `draft.value` 并 `saveDraftInput()` 走 store 草稿通道；`confirmEdit` 对成果卡以 `{content: draft.value}` emit patch，`finishEdit` 无真实改动不发 patch，父级 `BoardCanvas.onCardPatch` 接住 `@patch`。`ReplyCardEditor.vue` 为 contenteditable，`renderReplyDocument` 用共用 remark/GFM 解析成排版 DOM，`syncBlock` 只把当前顶层块经 `serializeReplyBlock` 序列化并 slice 替换原文、调整后续偏移、emit 完整 Markdown；同文本不重建；组合输入期间不结束编辑；粘贴纯文本；无自管 undoStack，原生撤销依赖浏览器。`replyMarkdown.ts` 的 `renderReplyDocument`/`serializeReplyBlock`/`replyPlainText` 职责与报告一致。`iml-b-reply-markdown.test.ts` 实读 L485–778 有直编、未改原文/结构保留、草稿恢复、合成组合事件 Esc、原生撤销源码约束、空卡等断言线索，DOM 赋值派发不等真实键盘；`markdownColonLiteral.test.ts` L217–245 是直接挂编辑器的 change/保留断言。均未执行，不称通过。报告将 D0037/D0067 分作已实现与保存/原样保护（V4/I1）、D0068 体验待动态（V1/I7）、D0069 文字卡/文件卡独立差异（V1/I7）；next-step 将已有成果卡直编从新增开发/K7 移出只复用，保护线索 T13 登记，没有重复开工单或把未运行写通过。
- **R2 实质补读可信，但证据同步有阻断。** D 抽查旧前端规范 L395–505：§14.2 旧 reduced 全归零“废止”、必要淡入淡出与状态保留，§14.3 晶体玻璃不铺所有消息/按钮/列表/长文/高频表单、组件视觉/反馈四级/原生弹窗替换/默认阅读按需编辑，§15 统一滚动唯一权威、三策略、单主纵向视口、对话各层无横滚（含代码块软换行原串保留）、表格真实测量/重排记录模式、显示重排不改数据；L6“其余未注明……仍有效”确实存在，AGENTS L6 仍默认链向旧稿，旧残留不等于有效。settings-visual-fix-20261028.md 实读确认设置局部去灰/去圆角药丸/选中品牌文字+4px 圆点方向。当前 reviewed-files.csv 为 57 行，validate 实打印 21 FULL + 36 非全文（14 SECTION、16 TARGETED、6 KEYWORD_ONLY）；三核心文件行数由 BASE git 内容实核 505/1401/1271。未由 D 逐行重读三份全文，Agent B 的逐行实读为其声明，D 不代签。阻断见 D1、D2。
- **R3 通过（指定五项分类合理）。** 实读 `settings-surface.css` 全部规则在 `.qio-settings` scope、只覆盖设置不动 base.css；`.qio-input:focus` 透明底线/无 box-shadow、`:focus-visible` 中性 focus-ring outline，多行 textarea 仍保留可见实边/圆角/内底，D0006 V1/I1 限已落地设置局部成立；D0012 V4/I1 去重复灰底/选中圆点/局部表面参数为当前实现约束，不升长期全站规则；主按钮 inset 高光、开关滑块阴影仍存在，D0013/Q003 为真待裁。T07 原归属失准撤回并保留真实胶囊保护，未把静态测试当通过。`overlayPlacement.ts` `legacyToolbarButtons` 仅在 `toolbarButtonLayout` 的 cardW/H 非正或 visible 无效时回退；BoardCanvas 真实调用 `toolbarButtonLayout({… count:6})`，visible 由 stage/zoom 换算可为 null；旧 overlayPlacement.test 只测宿主定位 `placeToolbarRelativeToCard` 不是锯齿回退断言；next-step L43/T02 正确列默认 5 钮/零 visible 静态断言与生产 6 钮的差距。D0032 仍 V2/I1 旧外观兼容回退 + dynamic=true，可达未验、非死码、非有效目标，不称必然发生也不谎称已移除。D0054 见 R5。
- **R4 逐题映射成立，但 Q007 标题有阻断。** 实读 owner-decisions.md 全文、owner-decisions.jsonl、机器规则与矩阵：唯一 Q001–Q012，一问一主决策；Q001→D0001，Q002→D0014，Q003→D0013，Q004→D0023（同自动收起策略 3 个体验维度），Q005→D0026，Q006→D0034，Q007→D0062，Q008–Q011→D0070（在途收尾/重新纳入再确认/多卡撤一卡/撤回反馈四个执行边界），Q012→D0057；真待决规则 9 条 D0001/D0013/D0014/D0023/D0026/D0034/D0057/D0062/D0070，每 Q 至少一真待决，背景仅 context 不触发 owner；D0026 统一 V7/I1 并只挂 Q005，D0054 不再 owner。各问前提/实际/未定问题/方案 A/B/其他/推荐理由/体验差异/暂不决定/条款/实现证据齐备，推荐未冒充用户决定；不重问圆球/平齐/卷尺/轻拖/避抖/稳定/胶囊把手/草稿/保护目标等已确认项，选项有真实取舍且不拿取消安全/删焦点/恢复旧稿凑数；D0044 仍 V6 探索未升正式。D0026 与 SettingsView 实读一致：五类 `v-show` 同 DOM 保页内输入；返回只是导航，入口文案提前写明未保存修改会丢弃；不自动保存不询问，卸载清理不保存。不是无提示也无确认弹窗，未称已证数据丢失。阻断见 D3；另实读统计/validate 输出初核均 70 条、9 owner、12 Q 等。
- **R5 通过（只读静态，未动态复现）。** D0026/Q005 与 Q004 如上。`InteractiveView` 传 `auto-collapse-on-board-action=true`，`InteractiveConversation` 仅当开关开、消息区已展开、`lastOpLabel` 变成新的非空且不同于前值才 `setExpanded(false)`；聊天发送不是板面 commit，不扩大为任何点击必收，收起只改显示，不卸载输入、不清草稿/附件/排队/回复；Q004 仅裁触发策略。授权：`models.card_participation` 为唯一事实源（hidden 优先、legacy 卡排除）；`board._card_signature` 含 participation，保存按语义签名变化推对象 version；`set_hidden` 设 excluded 并 bump，`set_participation` 改交付/清隐藏不删卡，不直接 bump，保护归属正确。`intent_service._authorization_valid` 只核意图状态/非空授权/版本相等，不查当前参与；`_validate_scope` 核提案/更新当时可见；`authorize_operation` 核状态/有效授权/动作在 scope/指纹幂等；`begin_operation` 写 running 账本；`recover_intent` 对 paused/failed/partially_completed 且旧授权有效可恢复 approved 并同步递增值与 authorization.version，未重查参与；`_authorization_gate` 只核状态/有效授权；`_run_write` 事务内 begin→CAS→complete；`BoardUpdateCardTool`/`BoardMoveCardTool` 核旧 `write_card_ids`/expected_version，allowed_actions 在 begin_operation→authorize_operation，读最新卡后未见当前参与/隐藏写前复核。`board_store.check_expected_versions` / `write_board_cas` 只比对象版本签名，不符不 mutate，是对象 CAS 不是撤权。`architecture.md:1242` 实际承认取消纳入/隐藏本身不会自动失效旧写入授权，L414 保扩权重新审批。报告 D0054 为 V1/I2 已确认目标下静态部分控制缺口、未证越权/数据损失/事故、I3=0，不把版本冲突当撤权；D0070 V7/I7 仅执行边界，用户保护目标不重问。静态强于无检查故不是无保护，不能外推全权限系统。星球 D0043/D0063 有界稳定保护与 D0044 V6 探索分别；Q006 只待裁部分离屏/空间不足正文与按钮完整取舍、比例/视觉参数留动态，不问是否采用右圆/平齐/卷尺/轻拖。

### 1.1 初核发现的问题（D1–D3，均具体到交付）

| 编号 | 初实见 | 说明与所需修正 |
|---|---|---|
| **D1 R2/统计** | `REPORT.md:38` 原写“最终57行：21 FULL、44非全文（14 SECTION、16 TARGETED、6 KEYWORD_ONLY、0 PATH_ONLY）”，而 reviewed-files.csv 实 57 行、validate 实算 21 FULL、14 SECTION、16 TARGETED、6 KEYWORD_ONLY，non-full=36。 | 21+44≠57 且与分项 14+16+6=36 自相矛盾。应改 36 非全文并保留分项和总数。 |
| **D2 R2/验证证据** | 初核工作树 `evidence/validation.out.txt` 仍为原轮输出：`evidence paths checked: 85`、V1 21/V4 7/V5 8/V7 10、I1 11/I7 17/P0 1、owner 21/dynamic 46、DOCUMENT_VALIDATION_OK；`verification.md` 称其为原始 stdout/最终校验摘要而与收尾新统计混陈。 | 当前脚本实际输出为 92 路径、70 条新枚举等，旧 85 路径输出不能充当收尾证据。应把旧输出明确降为历史并另存，本轮以修复后实际重跑 stdout 为准，原轮与收尾验证结果分开。 |
| **D3 R4/已确认前提** | 初核 `owner-decisions.md:215` 与 `owner-decisions.jsonl` Q007 title 为“‘产品模型调用一律 fake/mock’是否也禁止用户要求的真实使用？**自动化测试离线保护还要保留吗？**” | 正文已写自动化测试 fake/mock 无争议，但标题末尾把已确认的自动化离线保护再次提交为“是否保留”，违反 R4 已确认方向不重提/不误列 owner。标题、JSONL 与 scope 应只问规则是否也禁止生产获批真实使用/实测，自动化保护为已确认前提。 |

## 2. Lead 对应修正（D 修后实际读到）

- **D1 已修正：** 重读 `REPORT.md:38`，覆盖口径现为“审查视角清单最终57行：21 FULL、36非全文（14 SECTION、16 TARGETED、6 KEYWORD_ONLY、0 PATH_ONLY），21+36=57”；grep 全审查目录已无“44非全文/44 非全文”残留，分项与 reviewed-files.csv 和 validate 实算一致。
- **D2 已修正：** `evidence/validation-2026-12-20-before-closeout.txt` 现存且内容就是原旧输出（85 路径、原枚举、DOCUMENT_VALIDATION_OK），旧 `validation.out.txt` 已更名为该历史文件；`verification.md` 开头明确“原轮历史＋2026-12-20收尾”，说明旧 stdout 改名仅追诉、不可作新稿通过证明；原轮各节标题/说明标“原轮/历史”，新增“2026-12-20收尾（Lead，R1–R5限定）”实跑结果与预算/范围限制，记述脚本自身修订并保留早期校验未通过不能称通过、未测CPU≤5%/BelowNormal/内存峰值不冒称实测；当前验证输出指向新的 `validation.out.txt`，由 Lead 在本记录落盘后重跑并由实际 stdout 写入。D 的初核失败及修后实跑见下。
- **D3 已修正：** 重读 `owner-decisions.md:215–224` 与 `owner-decisions.jsonl` Q007：title 现为“自动化测试已确认 fake/mock；该规则是否也禁止用户获批的真实产品调用或实测？”，scope 明示“已确认自动化测试继续fake/mock、离线不依赖真实Key/联网；仅待负责人决定该措辞是否也把获批真实产品调用/实测视为禁止，或可在独立授权任务按费用/数据/权限/安全批准真实调用（默认关闭）”；正文前提仍写测试/回归必须 fake/mock 无争议，具体问题只问生产用途是否一律禁止或独立授权下允许。已确认离线保护不再提交负责人选择。
- **未越修范围：** Lead 告知并 D 复核只改以上三项及相关表述/证据文件，未改 R1/R3/R5 实质结论，未动生产代码测试。git status 仍只见审查目录内已跟踪改动和审查目录内新增历史验证文件/owner-decisions.jsonl；HEAD/upstream 仍 ea6b3548…。

## 3. 修后核对（Agent D 实际读取和运行）

1. 核对最终实际文件：`REPORT.md` L37–38 重读、`verification.md` L1–12 与 L38–70 重读、旧 `validation-2026-12-20-before-closeout.txt` 全读、`owner-decisions.md` 的 Q007 标题/前提/问题、`inventory/owner-decisions.jsonl` 第7行、修订后的 `validate.py`（含新增 R2/R4/输出校验）实际读取；以上与 Lead 所报修正相符，D1–D3 的交付阻断均消除。
2. 在本记录创建之前，D 再次运行唯一允许的 `python docs/audits/agent-guidance-phase2a-design-review/evidence/validate.py`（工作目录审查仓）。实际 stdout：`evidence paths checked: 92 missing: []`；`test-family patterns (not individual evidence paths): ['frontend/src/interactive/render/__tests__/phase3b-*.test.ts']`；`validity: {'V1': 25, 'V2': 14, 'V3': 2, 'V4': 11, 'V5': 5, 'V6': 1, 'V7': 9, 'V8': 3}`；`implementation: {'I1': 14, 'I2': 21, 'I5': 9, 'I6': 2, 'I7': 18, 'I8': 6}`；`priority: {'P0': 2, 'P1': 17, 'P2': 45, 'P3': 6}`；`reviewed rows: 57 classes: {'FULL': 21, 'KEYWORD_ONLY': 6, 'SECTION': 14, 'TARGETED': 16} FULL named paths: 21 non-FULL rows: 36`；`all 21 original/closeout FULL rows match 1..actual BASE n; original agent breadth claims retained as non-FULL`。**EXIT=1**：Traceback 指向 `validate.py:223` `AssertionError`，该断言要求当前 `evidence/validation.out.txt` 已存在且含 `CLOSEOUT_VALIDATION_OK` 与“修后复签：通过”；当时此当前输出尚未由 Lead 重跑生成（工作树旧文件已更名历史）。因此不能称本次脚本 exit0；L224 之后的 audit Markdown 计数、写入范围/diff 检查和 `CLOSEOUT_VALIDATION_OK` 本次未执行到，按未验证处理。该失败是记录/当前 stdout 尚待落盘的顺序条件，不是 D1–D3 残留，也不作为通过证据。
3. **初核运行记录（保留诚实历史）：** 初核同一命令实际输出 92 路径、同当前 V/I/P 枚举、57 行/21 FULL/36 non-full，随后 **EXIT=1** 在旧脚本 L227 `assert not missing_links`，缺 `REPORT.md→review/closeout-review.md`（两处）与 `review/independent-review.md→closeout-review.md`（一处），因本记录当时尚未获准落盘/尚不存在；这是接线前预期死链，不是内容不符，但初核当时不能称全脚本通过。修后待 Lead 在本记录存在后重跑并把真实 stdout 写入当前 `evidence/validation.out.txt`，D 再只读核对其实际内容/退出证据是否完成交付。
4. **待手续：** Lead 在本记录落盘后重跑 validate.py，确保 exit0 并以真实 stdout 生成新的 `evidence/validation.out.txt`（不得手填为实测），再把全部收尾修正暂存提交到原 docs 分支；D 只读核对最终 HEAD、提交差异/工作树及真实 stdout，随后在复签消息确认实际提交 SHA。该提交/推送后的操作结果不在本记录预先宣布。

### 3.1 非阻断整理（不要求为本轮通过返工修订实质）

- `verification.md` 原轮段 L47 的“完整 stdout [validation.out.txt]”仍指旧 link 名，虽然该段已冠“原轮/历史”且开头 L3 已给出重命名后的历史文件；建议 Lead 顺手把该历史链接指回 `validation-2026-12-20-before-closeout.txt`，避免误点当前输出。这是历史段旧链接残留，不影响 R1–R5 实质或本轮通过。

## 4. 最终结论

**修后复核结论：通过（限 R1–R5 审查交付与直接证据一致性，非产品运行/安全/视觉验收）。** R1 成果卡直编已有真实生产接线/保存与原样保护静态线索、体验与卡型分开、不列新增开发不重复；R2 三核心实读范围与 BASE 行数口径可信、非全文数量与旧输出已改正；R3 五项目标/已有功能/符合程度/动态体验分记合理，D0032 仅兼容回退未误称违规或移除；R4 Q001–Q012 各真实待决单问且映射不悬空，Q007 已改为只问生产获批范围、自动化保护作为已确认前提，D0026 一致；R5 保护目标与执行边界、静态部分控制与未动态复现、探索不升正式均保持。无残留 R1–R5 及直接交付阻断。

**生效边界：** 本结论是 D 对审查目录最终文本、机器清单与真实可读证据的独立复核；不把静态存在称测试通过，不把待决推荐当用户决定，不把安全控制缺口当已发生事故，不代签任何未执行的产品/视觉/权限/性能验收。最终交付手续以 Lead 后续重跑 validate.py 的真实 exit0、生成当前输出并提交原分支后，D 对实际最终提交的只读确认为准；D 不在本文件假称已观察 exit0/提交/推送。

## 5. 未验证内容

- 未执行任何产品测试/断言、Vitest/pytest、类型检查、构建、Tauri/WebView、真实键盘/IME/焦点/组合输入/原生撤销、视觉录帧/暗亮窄窗/长表格代码、真实后端保存落库/清除时序或冲突恢复；R1 的测试只作为未运行静态线索 T13，D0068/D0069 的体验仍 I7/未动态。
- 未动态核 R2 补读三份核心全文的每一行（仅 D 抽查旧规范 L395–505、架构 L410–414/L716–721/L1236–1249/1242、台账与脚本行数）；Agent B 对其余三份全文的实读为 B 声明，D 不冒称独立逐行复签；其余原标 FULL 仅行数/范围核对，未由 D 重读。
- 未动态验证权限实际写入、在途取消/撤回、重新纳入、并发、多卡、恢复续批或冻结历史副本可用性；未核全部工具/全部权限系统，静态仅证明部分检查存在与静态缺口，不证明越权已发生或不再发生。D0057/Q012 源副本状态仍未动态；未判星球真实三维/动效/低动态体验/性能、圆球卷尺轻拖落地或视觉品质，未看演示原件。
- 未运行 `python -m ...` 其他命令、check_docs、CI、Git 写操作/暂存/提交/推送/fetch/标签/PR；未实测持续 CPU≤5%、OS 优先级、内存峰值/临时文件峰值（预算非测量）。本记录落盘后当前 validation.out.txt 的实际退出码、audit Markdown 数和最终提交 SHA 的核对留待 Lead 重跑/提交后的回证，见 §3 待手续。
