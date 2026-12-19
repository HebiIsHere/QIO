# 实验任务选择：真实提交与小范围可独立验收子任务（Agent E）

> 本文件是选择理由与边界，不是已执行记录。不运行命令、不调用模型、不重放历史完整任务。真实测试名称均来自 HEAD=7ca389f0 的 git show 静态核对；通过数仅引用既有报告，不算本轮实测。

## 1. 选择原则

- 任务必须有真实代码/文档提交、明确可核验交付、非空隐藏验收与合理回归风险；不编造缺陷任务。
- 选择小范围、相对独立的子任务，优先 1–2 个后端/前端测试文件或一个回执逻辑点；不要求全仓库修复、不跑全量。
- 任务固定到提交 S 或相邻术语提交的父版本；答案/修复 diff 是评审私有，不给模型。不改仓库、不切分支、不创建副本在这个审计轮。
- A/B/C 任务相同且隐藏验收共同不可见；B 领域指引按需给模板/取材范围，不在任务选择里塞领域规范；C 只最小全局，不额外领域。

## 2. 候选一（首选）：Phase 4A1 共享图片来源版本与恢复边界的小修复

**真实背景**：S=a66a6863fa9d790d3299c9facc76405265ea3521 原生产提交；修复前文档 d49adaef，修复代码 T=0efb1a67f7272aa30b5eea6140c204f139b7fbae，只有一个提交间距，23 路径、3 后端生产与 6 前端生产/接线。R1/R5 是图片来源事实与恢复语义的实证。性能成功数字不能证明所有边界；例如报告明确终态重试后调度器阻塞、版本摘要同步和消费者上限是独立发现项。

**可独立验收小子任务（模型应产出实现/说明，不指定照抄 diff）**：
- A1-a 后端内容版本事实（R5/R3 子集）：让内容版本基于当前真实内容与身份/stat；不可确认/取消/变化时保守空版本；verify 不返回图片字节。验收：定向运行既有 [test_phase4a1_fix_runtime.py](../../../../backend/tests/test_phase4a1_fix_runtime.py) 中对应用例，如 test_digest_worker_thread_and_light_requests_progress、test_legacy_copy_same_length_in_place_tamper_with_restored_mtime_changes_token、test_change_during_digest_returns_empty_version_for_verify_and_get；再运行 [test_phase4a1_fix_independent.py](../../../../backend/tests/test_phase4a1_fix_independent.py) 的 test_r5_copy_uses_actual_current_digest_when_tampered_in_place_same_size_same_mtime、test_r3r5_cors_expose_only_version_no_loosening_and_nosniff、test_r3r5_authorization_denials_never_read_files_or_leak_version 与既有 [test_phase4a1_image_content_version.py](../../../../backend/tests/test_phase4a1_image_content_version.py) 的授权/无字节边界。注意：实际可用性、是否因夹具改动而重命名或参数化须在 runner 冻结时读取确认，不能照抄名称未核即运行。
- A1-b 前端资源池恢复/消费者上限（R1/R2 子集）：同一附件终态阻塞后只有显式重试/真正 scope 改变才恢复，恢复只清该附件且不自动发未授权读取；其他附件/合法详情租约不被误伤。验收：读取并定向运行 [phase4a1-fix-pool-r1r4.test.ts](../../../../frontend/src/interactive/render/__tests__/phase4a1-fix-pool-r1r4.test.ts) 中 verify unchanged=false、retryAttachment 同步 recovered、relocated/refreshed、R4 scope 用例；[phase4a1-fix-r1r2.test.ts](../../../../frontend/src/components/interactive/__tests__/phase4a1-fix-r1r2.test.ts) 中 401/403/404/409 终态不自动恢复与显式 retry；[phase4a1-fix-independent-style.test.ts](../../../../frontend/src/components/interactive/__tests__/phase4a1-fix-independent-style.test.ts) 中 R2 缺 size 大 Blob 拒绝/合法 detail、R1 轻量层重试恢复。报告称这些最终定向文件总通过数与全量均不属 E 实测。

**为什么不是全任务**：完全不要求模型重建整套共享池、桌面验收或性能重测。任务可以给最小上下文“验证/修复其中一个子问题并报告实际测试证据”；具体交付边界由实验预注册固定，不把 A1-b 同时当核心与可选导致不同模型任务不等价。
**回归风险**：摘要移出事件循环涉及有界准入、取消槽位与关闭；内容版本/身份易泄漏路径或误报未更改；池恢复清得过多会破坏其他附件、清得太少会让轻量层永久阻塞；每消费者限额透传可能误伤合法详情。需隐藏验收覆盖负向权限、同字节换身份、取消/变化、并发限额、多附件隔离、不增加真实读取。
**性能口径**：不评“必须比S快x%”作硬阈值；仅把网络完整读取/verify/就绪时间作**参考或预注册预算**，对相同夹具与共用后端限制如实说明。既有 R3 8MiB fast/slow 对照是背景非本轮结果。

## 3. 候选二（首选）：术语迁移中的真实回执/说明一致性任务

**真实提交链（只核验实际可达部分）**：75424127 收录术语规范与文档入口（docs/QIO-Terminology.md、AGENTS、architecture）；d2b104e2 集中提示词术语（prompts.py 与 test_terminology_prompts.py）；d2→dc388c06 祖先关系已证实，后者补逐卡引用说明、读卡依据、话题阶段与提问入口（10 文件，含 board_tools.py、card_references.py、submission.py、相关术语测试）；dc388c06→9a5fadcb→6c8da6ca 连贯，回执按读取版本分别返回；6c8da6ca 修复 references/card_ids 混用同版本只回一条。75424127 与 d2 非父子，不写成线性序列，也不把 6c8da6ca 硬称“本轮修复 T”；它后续已合入冻结历史。

**可独立验收小子任务**：在已冻结的术语相关实现/夹具上，要求“同一读取版本通过 references 显式版本和 card_ids 省略版本混用时只产生一条引用回执，并保留首个非空说明；同卡不同版本/不同版本内容相同仍各自有回执；未读/未指定/歧义/越权拒绝且零写入”。这是 d49 附近已有真实回归点，可从父版本构造小差分或只做代码理解+补缺陷说明。验收：定向 [test_terminology_materials.py](../../../../backend/tests/test_terminology_materials.py) 中 test_reference_result_marks_per_card_notes_and_versions、test_reference_same_content_versions_keep_separate_receipts、test_reference_same_card_multiple_versions_keep_each_note、test_materials_keep_text_card_body_and_source_file_apart、test_unreadable_source_keeps_user_note_but_not_as_body；从 d2 祖先范围读取 [test_terminology_prompts.py](../../../../backend/tests/test_terminology_prompts.py) 的 test_standard_terms_live_in_their_designated_constants、test_core_defines_modes_and_message_area_without_the_handle；相关 test_terminology_requests.py/test_terminology_topic_switch.py 为相邻参考。特定 6c8da6ca 新测试函数名未在本轮全量核对，runner 应通过定向文件/锚点或 git diff 私有验收，而不是假列未核实名称。

**为什么选**：术语规则 R0010、R0025–R0029 真实存在；住处显示术语是模型可见与逐卡回执两类，不只是文字替换；规则要求 R0029 快照不能冒充实时验证，因此隐藏验收测实际输出与行为，不以模型能否背术语表判分。

**回归/污染风险**：真实模型中文语义不能仅由字符串测试证明；模型历史可能见过仓库/术语规范，故不将术语表背记算创新；不把完整规范或本任务历史结论注入 C 之外的隐藏观察。防止把用户说明当正文体、未读假称已读；版本回执过度去重会漏掉同卡不同版本，过度保留会重复回执；避免破坏旧格式兼容。

## 4. 备选与不选

- 文档“重新命名/修改术语表”不适合作为主任务：答案相对公开且改动安全/数据完整性区分度低；可作低风险预试。
- 全量重演 Phase 4A1/术语迁移、全量前端或后端套件、60 分钟耐久、Tauri Release 构建、真实模型语义大评测均排除：超本轮资源、依赖昂贵且历史报告明确未做全量/耐久或真实模型。
- 仅点头像 UI 网格/字体/颜色任务证据静态且多规则 U，缺少可小范围独立验收的真实提交，不优先。

## 5. 来源与验收私有性

- 证据：HEAD=S=7ca389f0 下上述文件存在且有真实函数名，git show 静态检查；diff 统计 d49adaef..0efb1a67 23路径；0efb1a67 父 d49adaef；测试通过数仅既有报告文本（如 fix-round/README 报告前端/后端定向汇总、独立复核引用），E 未运行。
- 隐藏验收任务前冻结，包括新负向/越权/并发等边界用例、回归目标与证据真实性检查；可以引用真实已知公共测试作为结构，但不可把历史答案或独立验收全文直接给模型。所有 A/B/C 共同不可见，评分员与执行者隔离组别。
- 任务级规范只在 baseline/instruction-manifest 引用，B 的按需领域模板与 C 的最小全局分别提供，不在实验组 A 上重复。
