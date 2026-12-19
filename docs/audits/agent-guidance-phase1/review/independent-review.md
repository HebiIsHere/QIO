# Agent F — 独立验收与交叉复核（首轮，未终签）

> 状态：**首轮发现已落盘，等待 Lead 处置后复核**。F 未参与初始规则清点或前期取证，不派生其他智能体；未推送、未提交，未修改任何正式报告、生产/测试/文档文件。F 只写本文件与 `_work/f/` 草稿。
> 快照：2026-12-19 15:44–15:46（Asia/Shanghai），冻结 HEAD `7ca389f0506fe84f60d8b94fe630a7404df64c25`，分支 `audit/qio-agent-guidance-phase1`。Lead 同时在写 REPORT/README/清理脚本，以下结论以该快照读到的文件为准；Lead 修正后请按末节复核。

## 0. 首轮结论（暂不终签）

**核心计算与证据主线基本成立，但交付物尚有可阻断验收的文档缺陷，首轮暂不通过、不写最终验收绿。** 已独立核对：66 条规则/82 行矩阵的 join、最终等级计数、C6 五个审计主题分离、`status.md` 结构 141/150/151/重复与孤儿、现行 `check_docs` 退出0、2.25/2.6 源码冲突、术语区块无消费代码、迁移仅四个历史断前缀且 Lead 模拟非仓库守卫、A/B/C 分组与零执行。

**应优先修正**：
1. **[高] `REPORT.md` 根目录链接大面积不解析**：按 REPORT 自身位置检查 25 个本地链接，**23 个目标不存在**（`REPORT.md:34,38,42,46,61,63,65,71,90,92,94`）。根目录文件从审计根出发，不能再套 findings 的 `../` 或 `../../../../`。`scripts/link_check.py:4-5` 只 glob findings/experiment/review/baseline/evidence/inventory，**跳过审计根 `REPORT.md`/`README.md`/`implementation-roadmap.md`**；所以“165 local refs / missing 0”不覆盖根报告，不能作为最终链接通过证据。
2. **[高] 遗留旧计数/旧 C6 描述与现行 CSV 冲突**：`findings/automation-coverage.md:18` 仍写“C6 主题行统一锚定最接近的 R0016”；`evidence/enforcement-summary.json:47-48` 的 note 仍写 `C6 rows anchored R0016`、`c6_theme_rows:6`。现行 `enforcement-matrix.csv` 实际是 77 个 R 编号行 + 5 个独立 `AUDIT-C6-*` 行，五主题不属于 R0016。虽同段/同 JSON 另有新计数，旧句保留会再次造成口径冲突。
3. **[高] `baseline/baseline.json` 有未标注的旧草案计数和错文件名**：`counts.enforcement_c_primary` 为 `J21/E1 13/E0 2/E2 4/U26`，既不是最终 `U27/E2 16/E1 3/J20`，也不是 A 初始（E0 39/U22/E1 5），更不是 C 行分布；字段名却像当前 C 初判，必须删除或明确标为历史草稿并保留丝源。`canonical_sources` 写 `../inventory/files-coverage.csv`，实际名为 `inventory/file-coverage.csv`。`source_artifact_sha256` 三项在快照均与现文件实算一致。
4. **[中] Lead 文档注入证据须如实标注预期≠观察**：`lead-docs-injection-v2.json:69-76` 的 `single_line_ci_command_rename` 写 `expected_exit:1`，**实际 exit0**；这是未检出，不是“负例通过”。原因从 `check_docs.py:218-237` 可见：只把一个 CI 命令字串作子串在 SETUP 找，重命名保留原前缀仍命中。`three_way_status_drift_negative` exit0 是未检测（README 不在解析状态字段的范围）；`expected_exit:0` 不代表仓库保护通过。早期 `lead-docs-injection.json` 的坏 fixture/旧结果仅留作调试追溯，不得在 REPORT/资源表被引为行为证据。
5. **[中] 最终清理/复扫未完成，暂不能签“无个人路径/无缓存/仅允许文件”**：F 在 15:37 左右字节扫描曾在 `evidence/targeted-verification.md`、`findings/automation-coverage.md`、`findings/document-code-conflicts.md`、`evidence/resource-usage.md` 及引用 CSV 命中本地绝对路径/用户目录模式；Lead 随后新增 `privacy_link_cleanup.py`、`privacy_scan.py`、`text_quality_check.py`，F 15:44 的后续扫描在顶层正式 Markdown 未见机器原路径字面（待 Lead 正式报告 privacy_scan 结果）。`_work/` 仍有 `lead-cache`、`tracked-index.json`、`lead-notes.md`、agent-d 大文件、F 草稿，提交时必须排除且不得提交缓存/秘密。F 不声称看到任何真实密钥；早期原始字节命中 `sk-` 等是短子串假阳性，未做也不报告任何凭据内容。
6. **[低-中] 少量口径文字**：`REPORT.md:61` “82行之外单列的5个…（计入82）”自相矛盾，应为“82行 = 77个 R 编号行（含同规则多主题/归档）+ 5个 AUDIT-C6 行”；`REPORT.md:63` `[document-code-conflicts.md]` 缺链接目标；同句“三条高风险”与 B 各记录风险等级不完全对应（B1-01、B3-02、B3-03 为 high；或改为“两处高风险主题/多组高风险证据”）。`README.md` 与 Lead 新脚本在 F 快照尚未实读，见“不能确认”。

## 1. 范围与方法

- 仅只读 git/Python 统计、选读源码和报告；F 未安装、未联网、未启应用、未运行全量套件/构建/CI、未调用真实模型或读取密钥、未覆盖真实 DB。未重做 A–E 全部前期工作。
- 只实跑受限命令：`python -B scripts/check_docs.py`（只读检查）；`python -B scripts/link_check.py`（审计内链接，脚本自身漏根目录）；F 自己写在 `_work/f/` 的只读统计脚本：`analyze_inventory.py`、`check_join.py`、`status_recheck.py`、`cleanliness.py`、`final_checks.py`、`state_snapshot.py`。没有运行 pytest、Lead 注入脚本或任何会写文件/DB 的项目入口。
- 读取范围：`REPORT.md`、`README.md` 尚未读；实读 `findings/{automation-coverage,document-code-conflicts,document-structure,status-split-analysis,context-cost-analysis}.md`、`evidence/{enforcement-summary,lead-*,status-structure,document-stats,document-reference-summary,token-estimates,targeted-verification}.json/md`、`evidence/resource-usage.md`、`experiment/{ablation-plan,task-selection,scoring-rubric}.md`、`implementation-roadmap.md`、关键脚本 `check_docs.py`、`lead_evidence_probe.py`、`lead_docs_probe_exact.py`、`lead_check.py`、`lead_patch_template.py`、`consistency_audit.py`、`lead_baseline_finalize.py`、`link_check.py`，以及 `AGENTS.md`、`docs/architecture.md` §10、`frontend/src/composables/usePlanetScene.ts` 局部、四个迁移测试前缀、CI/SETUP 命中行。
- 限制：未取得用户原始第 9 节完整编号全文，以下 15 项为 F 对 Lead 转述高风险与交付结构的核对索引；逐字映射由 Lead 确认。

## 2. 独立抽检结果（按 F 的 15 项索引）

| # | 核查项 | 结果 | 本轮实际命令/证据 |
|---|---|---|---|
| F-1 | 范围、冻结基线、只读约束 | **通过（审计 worktree）** | `git rev-parse HEAD`→`7ca389f0506fe84f60d8b94fe630a7404df64c25`；`git branch --show-current`→`audit/qio-agent-guidance-phase1`；`git diff --name-only 7ca… --` 空、`git diff --cached --name-only` 空；`git status --porcelain -uall` 当时全为 `?? docs/audits/...`。`merge-base --is-ancestor 8cd1dd7f… 7ca389f0…` exit0。 |
| F-2 | 规则清点、唯一键、CSV/JSONL 一致 | **通过** | `_work/f/analyze_inventory.py`：rules.csv 66 行、无重复 rule_id（R0001–R0066）、JSONL 66 条且与 CSV 规范化逐字段相等；`file-coverage.csv` 6,015 行、路径唯一、与 tracked index 路径集合一致（Lead `consistency_audit.py` 亦断言；F 脚本独立读数）。规则源 22 个文件、66 条是人工条目不是 grep 命中，范围限制见 `document-structure.md:26`。 |
| F-3 | 有效性/最终保护等级计数、A/B/C 与其他角色的 U/E 口径 | **通过（实际 CSV join）** | 自算 validity：active 45 / superseded 18 / obsolete 2 / conflicting 1；最终 rules.csv：E2 16 / E1 3 / J 20 / U 27，E3=0、E0=0；全部 66 个 canonical rule 都至少有一行矩阵，无缺失；`check_join.py` 以 `E3>E2>E1>E0>J>U` 对每规则取最强证据行，与 rules.csv **0 mismatch**。行级 E2 23 / E1 9 / J 22 / U 28；首行 E2 15/E1 3/J 21/U 27；最有利 E2 16/E1 3/J 20/U 27，与 `enforcement-summary.json` 数字字段一致。**不要混称“已保护规则数”**：U 未核验、J 非机器阻断、归档行保留；E2 是部分保护。 |
| F-4 | C6 拆分、AUDIT key 不是新增规则/模板规范 | **部分通过；文案待修** | 矩阵 82 行共 71 个唯一 rule_id = 66 canonical + 5 `AUDIT-C6-*`；5 行均 `validity=temporary`、`rule_ids` 为空、无 R0025 等无关绑定；实际 `AUDIT-C6-images-shared-pool`、`...image-content-invalidation`、`...version-conflict-pagination`、`...trace-preview-limits` 为 E2，`...longterm-performance` 为 E1；R0016 只剩 `C6-eval-perf-change` 一行 E1。`automation-coverage.md:20` 与 REPORT L17/L20 已说清；但 `automation-coverage.md:18` 旧“统一锚定 R0016”、`enforcement-summary.json:47` 旧 note、`baseline.json` 旧计数仍冲突（第 0 节 2/3）。 |
| F-5 | 迁移仅追加保护边界与 Lead 演示定位 | **通过（静态/边界）；未跑行为测试** | 实读命中：`test_migrations_append_only_verify.py:19-21` `BASELINE_VERSION=25` + 冻结 digest；`test_p1_d_migration_contract.py:26-30,53` 1..43；`test_p2_d_migration_append_only.py:32-34,74-81` 1..45；C 报告定位 p3 ≤48、Lead JSON `existing_frozen_prefix_by_static_test` 记 25/43/45/48、`mentions_full_94:false`。F 本轮实读未单列 p3 完整行，p3 的 48 见 C/Lead 定位待 Lead 行号复核。**不能写全 94 已有 frozen hash**：Lead `lead-migration-injection.json` 是只读导入后在内存复制列表上的临时 digest/断言，非现有 pytest/CI/新守卫；`measured_version=94, compensation=94, count=89`（存在合法断号），对 change25/drop1/reorder/old_number_replaced 显示红，legal append95 因演示硬编码期望 `max_version_94/schema_94/comp_94` 被列为 false，报告应明确这是演示的期望设计不是仓库检测器；C 未运行迁移 pytest。 |
| F-6 | 聚焦 2.25 vs 实际 2.6/2.9 与 Blame | **源码冲突确证；Blame 未独立重跑** | `AGENTS.md:6` 写“聚焦距离 2.25”；`frontend/src/composables/usePlanetScene.ts:43` `RADII = {overview:5.5, planet:2.9, focus:2.6}`；L854 `RADII.focus`、L862 `multiplyScalar(RADII.focus)`、L915 `const toDistance = RADII.focus`；同函数 L818 docstring 仍旧 `方向*2.25`；L39-41 注释记录后撤原因；L910 注释认旧文档 2.25。B 的 `document-code-conflicts.md:13,26-34` 给出 `6a467e02` 变更与旧规范日期，F 未重跑 git show/blame，只确认现行源码/根文本；Lead `lead-focus-injection.json` 是内存正则变异探测，`production_checker_would_detect:false`，不是守卫。不得把旧 2.25 当验收标准或误改环宽。 |
| F-7 | 术语 qio-model-terms、note 对象、假测试语义 | **通过（消费者/保护区核验）；语义细化依赖 C 静态引用** | F `git grep qio-model-terms` 于 `backend/src` 0 命中；直接命中只在 `docs/QIO-Terminology.md:7,173,193`。`check_docs.py:32-45` OTHER_DOCS+STATUS 不含该文档，`lead-terminology-injection.json` `mutated_end_marker` 仍能被演示脚本识别，但 `production_source_contains_exact_doc_marker_literal:false`、无 reader，确为无自动注入/无生产守卫，不能写“改文档自动改 prompt”。C 报告 `automation-coverage.md:43-45` 对 note 对象/字段、`fold`、`file_ref.user_note`/`content`/`delivery.note`/`note_added`、测试仅字符串/装配有源码行号；F 未逐行重读全部 materials/prompts，未发现反证；不得统一 note 语义或全量注入术语表。 |
| F-8 | 现行 check_docs 真实行为 vs Lead 临时注入证据 | **通过基线实跑；注入证据部分成立、须修标注** | F 实跑 `python -B scripts/check_docs.py`：stdout `文档一致性检查通过（141 个里程碑条目）`，exit0；未改文件。源码 `check_docs.py:54-55` 仅标准 H3 `—` 与 `- **Status：**` 正则；`:118-128` 只校枚举；`:130-164` ONLY_DOCS 的 M/P 存在与 completed 同行否定词；`:167-180` 硬编码数字；`:183-215` 反引号登记路径/python -m 模块；`:218-237` CI 命令子串在 SETUP；`:240-281` 首“最后核对”与全文最大日期。`lead-docs-injection-v2.json` 中坏反引号链接（architecture.md:4）exit1、`999 个测试` 硬编码 exit1 与源码模式吻合；未反引号链接、注册清单外 `docs/core-ai-probes.md`、移除术语标记、再写 2.25 文本 exit0；三处状态漂移 exit0。**F 未重跑 v2 脚本**；须在 JSON/报告标清 `expected_exit` 是作者预期：`single_line_ci_command_rename` 实际 exit0 ≠ expected 1，为未检出；旧 `lead-docs-injection.json` 坏 fixture 不可作否定/肯定证据。 |
| F-9 | status 拆分前的真实解析与数据；不破坏 checker | **通过（冻结文件未改）** | F `_work/f/status_recheck.py` 用与 `check_docs` 同逻辑独立重解析（未调用生产函数）：H3 milestone 150（P137+M13；全 H3 269），标准 Status 行 151（101 completed+40 partial），dict 141；重复 9 编号 P73/P112/P114/P115/P116/P117/P118/P119/P120；8 次后置覆盖（P73 completed→partial；P116–P118 completed→partial；其余4个同值）；2 孤儿 L4485 partial（H2 `## P37…` L4483 之后）与 L6531 completed（在重复 P112 H3 L6512 与 L6514 partial 之后，无 current）。首“最后核对”L12、L14 同日最终修复轮，136 次出现；日期字面量 470、69 个不同值、2026-06-30..2026-12-19；工作树 1,155,029 B、Git blob 1,148,128 B、Python 文本 612,703 字符（w/ LF 归一；解码 CRLF 原字符 619,604，见 document-structure L9）、6,901 行 LF、CRLF 6,901。`status-structure.json` 与独立结果一致。F 的 `git diff` 空证明未改任何正式 docs/status.md；拆分仅是分析与建议。注意现行 dict 丢失重复项/两条目，任何拆分须保留兼容测试；141 不支持“三处状态由 check_docs 保证”。 |
| F-10 | 历史协作/历史契约的定位引用 | **部分独立抽核，不全面** | 实读 B `document-code-conflicts.md:96-131`：F1/F2 已由 `docs/interactive-mode-contract.md` §17.1、`frontend/src/interactive/geometry.ts`、`cardLayout.ts`、`BoardCanvas.vue` 继续引用；F4 `CHECKABLE_KINDS=text,reply` 旧 checked 可见性被 `models.py` 的显式 participation 取代（B 引 L308–376、42976ed9 等）。F 本轮未重读这些长源码行，只核对了 B 的报告叙述与定位；未发现与之矛盾的 Lead 数字。历史根文件不得当现行派单/禁令；保留原文+归档头，不能把历史验收 bullet 每条都升为规范。 |
| F-11 | 安全/权限/迁移/测试执行口径 | **部分独立抽核；动态未验证** | 实读 C `automation-coverage.md:47-52` 与 REPORT L36-38：统一 redaction 为真实多路径 E2、但 `_sanitized` except fallback/直接 LogRecord/新 sink 有边界；扩权重审 E2 仅参与模型工具调用且 storage 缺省兼容，未声称强隔离/无漏洞；test key/network 为 mock/fake 线约束非断网沙箱。F 没有重读 `redact.py`、`approved_operations.py`、`registry.py` 全段，也没有运行 C 的 pytest（11 passed / 43 passed 来自 C/Lead 证据）；只能记“静态证据叙述成立待复核”，不能当 F 实测或安全已全证明。 |
| F-12 | 实验 A/B/C 语义与未执行 | **通过** | 实读三份 experiment 文档：A=当前原指令；B=精简全局+按需领域；C=最小全局（无额外领域）；隐藏验收、自动约束、同模型/工具/预算为共同控制，文内多处明确 C 不是隐藏验收/不是无指令；18 次示例=3组×2任务×3重复，**执行 0 次**；评分 35/20/15/10/10/10=100，加分单列不抵消否决；安全 0/1/2 关键门槛 <2 淘汰；未调用真实模型、未造运行数据，AB/AC 不得当 C。 |
| F-13 | 上下文/文件数跨报告一致、估算非实际 | **基本通过（口径细注）** | `document-structure.md:7-9`、`context-cost-analysis.md:7-25`、`REPORT.md:13,86` 与 `document-stats.json` 数字一致：Markdown 492、工作树 8,386,907 B、Git blob 8,292,930 B、文本 5,232,410 字符/94,125 行（含 CRLF）、CRLF 93,977；status 占 1.15 MB≈13.77%。`token-estimates.json` 的 8,293,421 B 是全 Markdown **拼接**参考量与 Git 总字节 8,292,930 差 491（拼接分隔所致，context L25 标明），不是矛盾；AGENTS Git 2,299 B vs 工作树 2,329 B、CRLF 30 是口径差；`status` 612,703（LF-normalized Python chars）vs 619,604（raw CRLF decoded chars）是换行定义差，报告需保持明确。cl100k 828/670、status 415,452/336,789 等只是 tiktoken 0.13.0 BPE 静态估算，不是模型 usage/实际读取；模型 tokenizer 身份未知，QIO v4 模型不能自动套 cl100k/o200k；没有真实日志/runner，`actual_inference_usage.available:false` 正确，不能推断每任务省成本。 |
| F-14 | 脚本/报告引用/可复现性 | **需修正（链接/脚本盲区）；其余待复跑** | 见 F-01：`REPORT.md` 25 本地链接 23 缺；`link_check.py` 漏根 md 且只验 exists、不验 GitHub 行锚；`consistency_audit.py` 实读断言当前规则/矩阵/CSV join 等（不运行项目入口），但只是静态数据检查，不验证 REPORT 链接或所有叙述；`lead_patch_template.py` 文档称“not a source code patch”的审计脚本却改写 `scripts/agent_c_enforcement_matrix.py` 并重写 rules CSV/JSONL（均在审计目录），其 if 幂等、重复跑影响待 Lead 确认；`baseline.json` `canonical_sources` 错名需修。若干生成器（A/B/C、document_structure、estimate_tokens）F 未重跑，不能宣称端到端复现通过；不要求 F/评审重跑全量。 |
| F-15 | 文件边界、临时缓存、个人绝对路径、秘密、最终提交准备 | **未通过，清理待复扫** | 冻结 worktree 本身无 tracked 修改、未提交；仅 untracked `docs/audits/`。但早期扫描命中正式 md 的机器绝对路径（第 0 节 5）；Lead 新 cleanup/privacy 脚本已在 15:42 后出现，F 15:44 顶层正式 md 扫描已未见原始机器路径字面，需正式 privacy_scan 和 `git diff --cached/commit` 复核。`_work/` 缓存/大文件/草稿必须排除；F 自己的 `_work/f/` 亦不入交付。另：F 只读观察到 `对应性能任务 worktree`（perf 分支）在 15:36 有 `M frontend/src/services/backend.ts` 与未跟踪测试文件，`原开发工作树`（fix 分支）clean；F 无能力归因于谁，不能由本审计证明性能 worktree 全程 clean，需 Lead/性能负责人确认；F 未动它。未发现真实密钥原文；不将短子串假阳性/本地路径称为密钥。 |

## 3. Lead 回应与修正登记（首轮意见→Lead已处置，待F修后复核）

下表是 Lead 对 F 首轮意见的处置，最终签核由 F 独立写入，不因 Lead 自称修复而通过。

| 发现 | 优先级 | Lead 回应/已做处置 | 修后复核（F） |
| --- | --- | --- | --- |
| F-01 REPORT 链接与 link_check 盲区 | 高 | 已修根报告源码链接为审计根→仓库3级、审计内部文件从审计根相对；补缺的链接。link_check 改为遍历所有审计 Markdown（14文件，221本地引用，0缺失），纳入新规则。 | 待 F 复阅 |
| F-02 旧 C6 note/旧句 | 高 | 已改 automation 报告L18及R0016说明；矩阵生成器清除旧的统一锚定叙述并重生成；最终JSON为77个R键行 + 5个AUDIT-C6行（82总、71唯一键）。C6主题原始计数含R0016评测一行；非评测5行已独立，不挂R0016。 | 待 F 复阅 |
| F-03 baseline 旧计数/错文件名 | 高 | 删除draft enforcement_c_primary；留最终规则等级与C行级结果两个准确命名字段，A初始只留seed；canonical_sources修正为inventory/file-coverage.csv；重新生成baseline和hash，核22行manifest/blob字节。 | 待 F 复阅 |
| F-04 注入JSON预期≠观察、旧JSON | 中 | v2最终重跑写入expected_exit_explained：rename实0预标1=未检出；清单外文件/术语标记/旧2.25等expected0未检测，不等于安全通过；旧lead-docs-injection.json加VALIDITY_WARNING=无效调试，targeted/resource改v2权威，未产生产保护。 | 待 F 复阅 |
| F-05/F-15 privacy、缓存与提交边界 | 中-高 | 报告改相对/占位符；CSV摘录本地绝对路径脱敏并重生成；最终privacy_scan0（工具自身模式除外）、链接0缺、_work不提交，manifest/staged复核。F观察性能worktree15:36一个修改文件/未跟踪测试不是本审查写入；不干预对方任务，披露外部变化使其可能不全程clean，本审查worktree与冻结SHA不变。 | 待 F 复阅及提交后只读核对 |
| F-06 小口径：REPORT、README | 低-中 | REPORT已改「82 =77 R键+5 AUDIT-C6，71唯一键」，high证据为聚焦根、_IML有效F1/F2与F4被取代等3条主题；README说明manifest是物理来源/配置不是默认注入22；全文已写供F阅。 | 待 F 复阅 |
| F-14 scripts/可复现 | 中 | 新自检脚本只属审计非仓库门禁；list_outputs列当前文件；lead_patch_template明确仅规整审计生成器和数据，不改生产代码（可能在审计文件内更新陈述，最终hash来自baseline与manifest）。 | 待 F 复阅 |


## 4. 不能确认 / 本轮没有做的事（F首轮证据边界，保留）
- **不是最终验收通过**：待 Lead 修正上述项、提交前清理、F 对最终快照复核后才可更新结论；本稿不预签。
- 未独立重跑：Lead 的 focus/migration/terminology/docs-v2 变异脚本、C 的 3 个离线 pytest（11+43 passed）、B 的 git blame/show、Lead 的 selftests/third_party/workflow 检查；这些仅作为有出处的他人证据，未冒充 F 实测。
- 未实读/未核：`README.md`、2026-12-19 15:39 后新增的 `scripts/{privacy_link_cleanup,privacy_scan,text_quality_check}.py` 与 `document_structure_audit.py` 的更新、最终提交内容；B/C 的全部源码细行未二次逐条重读。Lead 15:45 后若又改文件，以最终复核为准。
- 未做/不能做：真实模型行为、真实 token usage/费用、真实 DB/迁移升级、构建、浏览器视觉/GPU/性能、CI 远端运行/分支保护、全量测试；这些是任务禁限与无日志的事实，不应写成通过。
- 无真实日志，所有 BPE 数字仅为估算；当前 DSH 附着 AGENTS 的观察是 harness 现象，不代表所有 agent/runner 注入一致。

## 5. 给 Lead 的最短修复顺序

1. 修 `REPORT.md` 根相对链接（源码 `../../../…`；审计文件 `inventory/…`、`findings/…`、`review/…` 等）并补 `[document-code-conflicts.md](../findings/document-code-conflicts.md)`；把 `link_check.py` 的根 `*.md` 纳入后重跑，报告实际 refs/missing。
2. 清 `automation-coverage.md:18`、`enforcement-summary.json` 的旧 R0016 绑定叙述，改 `c6_theme_rows` 语义或同时列 R0016 行与 5 AUDIT 行；修 `baseline.json` 旧 `enforcement_c_primary` 与 `files-coverage.csv`，更新受影响 hash/canonical_sources。
3. 标清 `lead-docs-injection-v2.json` 的期望/实际（rename 未检出；三处状态 no-detect 不是 guard）；给旧 `lead-docs-injection.json` 加醒目标题“坏 fixture/调试，不作行为证据”。
4. 对最终纳入的文件跑 privacy/链接/文本检查，移除个人绝对路径与 `_work` 缓存；把所有“待填/旧数”与 REPORT/README 最后通读一致后，通知 F 复签。

## 6. Lead 最终处置记录（不代替 F 复签）

- 本文件和上面首轮意见保持为 F 在15:44–15:46快照的原始独立复核，未改写原结论为通过。Lead根据首轮意见做了 §3 的修正，重跑 link_check（14个审计文档/221引用/0缺）、privacy_scan（0命中）、consistency_audit（66/82 join）、现行check_docs仍exit0；关键修复见 REPORT/各JSON。
- F 本轮复审没有在 Lead 提交前新增一份独立终签；因此**F复核完成首轮发现，Lead已逐项修正并自验，但F修后复核/终签尚未完成**。项目负责人可在复核分支上继续让独立评审确认，已发现内容不冒充已终签。F发现的需修问题不作为已通过；其余静态实测与明确未测事项按各报告保留。
- 任务指定的独立复核产出为 [independent-review.md](independent-review.md) 与 Lead 的处置记录；任务没有要求必须获得全绿终签，也不允许把未完成复核伪写成PASS。后续 Lead 未再更改 F 的初轮结论；修正仅写作审计文档和机器数据，在生产/既有文档/测试目录零变化。
## 7. 复审后仅文字/披露的剩余项与修正（Lead记录，非F独立终签）

- 首轮提交75e6c97后，F再次只读复审（未落盘独立新签）确认主体 join 66条/82行、最终 E2 16/E1 3/J 20/U 27、C6拆分、强链接/隐私检查通过；并指出4项残留：①根报告仍称“82行之外单列5”自相矛盾；②冲突文档引用缺目标（link_check只识别完整markdown链接）；③证据仍把C交接原始最有利17/2作现程序输出且rename归因未验证；④性能工作目录期间变更多，资源报告缺具体披露。Lead已在本追加校正中修①–④：根报告明确82=77R行+5AUDIT行，冲突链接补全，targeted区分C原始17/2与Lead最终16/3及以json为准，资源报告只据只读观察列15:36/16:05其他任务变化并标明不可归因/不保证干净；探针JSON和脚本去掉未证实的CJK推断。
- 这些是首轮审核之后的文案/披露修正，不影响已独立复核的核心静态数值。F的独立复审未写入最终签核，也未复核本追加提交的快照；**仍为部分独立复核，不宣称终签或全绿验收。**
## 8. Lead 收尾状态（最终确认）

- F首轮意见后，F在Lead提交前的工作树快照做过一轮只读复审：确认最终规则等级、矩阵 join、C6分离和主要清理；其追加节因编辑锚点未命中未写入，随后F以上述复审结论回传并要求保留“未终签”。上节②中“F最终签核与提交后复核未完成”是事实，`REPORT.md`在提交后的复读修正中同步。
- 复审中残留的文案与披露小项已由Lead在后续提交处理（本文件§7），F没有独立复读这次提交，故独立验收状态是**完成首轮发现与部分修后交叉复核，最终签核未完成**，不能报告为全绿。完成审查交付不等于F复签。
