# QIO 开发指引与自动化约束审查：第一阶段交付索引（R1–R5 补充审查后）

**唯一现行统计**来自 [rules.jsonl](inventory/rules.jsonl) 与 [enforcement-summary.json](evidence/enforcement-summary.json)，由 [r15_generate.py](scripts/r15_generate.py) 从 [rules_revision_seed.json](scripts/rules_revision_seed.json) 生成（已含第一阶段S1–S4收尾修正）。S1–S4只改审查目录，原独立复核段是历史记录，未冒充对收尾的新签审。[S1–S4收尾验证](evidence/targeted-verification.md)记录以正式检查器实跑注入证据。旧版 b`c26e017` 的 66/82/J 分析只作为已标记历史快照（Git 可查、[baseline.json](baseline/baseline.json) 内 `phase1v1_snapshot`）；新旧口径不可直接比较。

- **冻结业务审查基线**：`7ca389f0506fe84f60d8b94fe630a7404df64c25`（`perf/qio-038-phase4a1` 已推送快照；只读知识基线，未改、未合入性能更新）。
- **原审查起始提交 / 原分支**：`bc26e017d5438689d89f1f99f6cfec21906e870b`，`audit/qio-agent-guidance-phase1`，原独立 worktree。只允许修改此目录；不进入第二阶段实施，不改生产/项目规范/测试/依赖/CI。
- **本轮结论边界**：[Agent E 独立验收](review/independent-review.md) 为准；本轮由未参与取证的 Agent E2 独立复核并签署（旧Agent E未完成签署，旧记录保留作历史）、完整保留上轮历史；最终状态与限制以该文件的追加章节为准，Lead不代签。

## 当前正式交付

| 内容 | 入口 | 口径 |
|---|---|---|
| 项目负责人报告 | [REPORT.md](REPORT.md) | R1–R5 处理、当前唯一统计、建议与未决事项 |
| 后续方案（未实施） | [implementation-roadmap.md](implementation-roadmap.md) | 第二阶段分步方案；不授权本轮改文/改代码 |
| 规则权威机器清单 | [rules.jsonl](inventory/rules.jsonl)、[rules.csv](inventory/rules.csv)、[rules-summary.json](inventory/rules-summary.json) | **189 条记录＝175 独立 rule＋10 不计数 group＋4 不计数 alias**；R0001–R0066 旧号全保留，新 R0067–R0132中R0046拆出R0046-01..08、R0078拆出R0078-01..07（旧根编号保留为group，不独立计数）。保护矩阵每独立规则一行（175）。 |
| 保护/可行性/交叉汇总 | [enforcement-summary.json](evidence/enforcement-summary.json)、[enforcement-matrix.csv](inventory/enforcement-matrix.csv) | 有效性、自动化保护、可行性三个独立维度；parent/alias不重复计数，AUDIT-C6-* 只是审查主题，不进独立统计。 |
| 来源与覆盖 | [documents.csv](inventory/documents.csv)、[file-coverage.csv](inventory/file-coverage.csv)、[contract-screening.jsonl](evidence/contract-screening.jsonl)、[rule-lineage.csv](inventory/rule-lineage.csv) | 6015 跟踪文件与 492 Markdown 为冻结原仓库；补充审查233处置/理由保留；documents.csv 恢复原始15统计字段（chars/lines/git_blob_bytes/headings/date_literals/purpose_category/coverage_validity/coverage_review_status/stage_or_validity/stage_basis/automatic_load_evidence/recorded_inbound_mentions/inbound_reference_rows/exact_duplicate_group_size/coverage_purpose），保留当前处置在效力/审阅状态/用途/有效性与筛选理由列；原始统计以bc26e017看到的冻结文件为准，规范化Markdown总8,292,930字节。 |
| 发现与有效性问题 | [document-code-conflicts.md](findings/document-code-conflicts.md)、[conflicts.jsonl](inventory/conflicts.jsonl)、[document-structure.md](findings/document-structure.md)、[automation-coverage.md](findings/automation-coverage.md)、[status-split-analysis.md](findings/status-split-analysis.md)、[context-cost-analysis.md](findings/context-cost-analysis.md) | 22 条冲突/范围记录（19旧主题更新＋3补审）；先读自动化报告：E 级并非覆盖率估计。 |
| 基线与复现 | [baseline.json](baseline/baseline.json)、[rules-index.csv](baseline/rules-index.csv)、[instruction-manifest.csv](baseline/instruction-manifest.csv)；[r15_generate.py](scripts/r15_generate.py)、[r15_definitions.json](scripts/r15_definitions.json)、[r15_validate.py](scripts/r15_validate.py)、[consistency_audit.py](scripts/consistency_audit.py) | 冻结 Git 内容 VS 工作树：Git blob 规范 LF，Windows工作树 CRLF 可按文件字节差识别；规则源行号用冻结 Git 基线。 |
| 定向证据、资源、隔离 | [targeted-verification.md](evidence/targeted-verification.md)、[supplementary-verification.json](evidence/supplementary-verification.json)、[resource-usage.md](evidence/resource-usage.md)、[deliverable-manifest.json](evidence/deliverable-manifest.json) | 本轮仅轻量格式/来源/生成回放/合成负例/范围检查；无全套业务测试运行。 |
| 独立验收 | [independent-review.md](review/independent-review.md) | 保留上轮历史；本轮首轮发现与复签见文首状态。 |
| 预注册消融方案 | [ablation-plan.md](experiment/ablation-plan.md)、[task-selection.md](experiment/task-selection.md)、[scoring-rubric.md](experiment/scoring-rubric.md) | 仅设计，未执行；未调用真实模型/付费测量；不能从审查宣称收益。 |

## 当前唯一口径

| 指标 | 数值 |
|---|---:|
| 全记录 / 独立规则 / 不计数父组 / 别名 | 189 / 175 / 10 / 4 |
| 全部独立规则有效性：active / conflicting / uncertain / superseded / obsolete / temporary | 155 / 1 / 1 / 16 / 2 / 0 |
| 独立冲突规则 / 冲突父组归属 | R0006 / R0092（R0092不独立计数，R0092-01 active） |
| 有效规则自动化保护：E2 / E1 / E0 / U / E3 / NA | **31 / 99 / 20 / 5 / 0 / 0** |
| 有效规则可行性：full / partial / judgment / unknown | 3 / 124 / 23 / 5 |
| 直接规则来源文件（含证据/代码/配置） | 37（active 来源 32；新增规则涉及 10 个筛选来源；独立规则来源区间343） |
| 原 233 仅索引 Markdown 处置 | 233 全处理；仍 indexed-not-reviewed 0；10份文件映射有新增规则；其他均用途识别/说明排除，不称逐篇全文精读 |

**解释**：E2=已有真实保护但缺口；E1=相关机制/测试线索尚未充分证明；E0=针对性检查当前未发现有效保护；U=证据不足，并非零保护；E3=0是未证实充分完整自动覆盖，不是无任何测试。旧 J 已逐条迁至可行性判断与保护等级，不再充当保护等级。可行性 partial 表示可部分自动验证但当前无足够保护，仍须人工/模型部分判断与补充验证。

## 口径、复现与范围

- 机器清单唯一 canonical 为 [rules.jsonl](inventory/rules.jsonl)，CSV为查看副本（规则表CSV携带结构化证据）；保护矩阵、汇总、基线索引由同一生成输入派生；[consistency_audit.py](scripts/consistency_audit.py) 把数据读取为AuditInputs，用正式`run_checks(inputs)`校验唯一键、父子/别名、来源范围、矩阵join、汇总、文档↔规则双向关联、旧号保留及原始文档统计值；不再用数量阈值。`r15_validate.py --selftest` 对内存副本注入20类错误（原10+回归10），与正式CLI调用同一个run_checks，要求特定原因拒绝；原数据/恢复副本正例通过。该负例与文档证据不是产品测试或真实业务运行。
- 复现目录：【生成复现】从审查worktree根运行 `python -B docs/audits/agent-guidance-phase1/scripts/r15_generate.py --check --repo-root .`；【一致性】从任意目录运行 `python -B docs/audits/agent-guidance-phase1/scripts/consistency_audit.py`；【负例/合并校验】`python -B <审查根>/scripts/r15_validate.py`（默认repo-root为审查根）或 `--selftest`。`--selftest`仅内存注入审计负例、不是产品/端到端验证；不联网/不启动QIO/pytest/Vitest/模型。种子来自历史Lead接管草稿，S1–S4为Lead定向修订；历史独立复核不冒充本次新签。
- 审查目录外零修改；`_work/` 为未提交草稿/缓存/资源采样，纳入提交范围之前排除；[deliverable-manifest.json](evidence/deliverable-manifest.json) 使用字节/文件口径哈希，不 hash自身。旧输出由 Git `bc26e017` 追溯，不覆盖历史。
- 规则来源是生产/正式文档的冻结 Git 行号，不把审查新增文件当生产证据；项目状态/历史验收/日期不直接等同规则活性。未验证的模型/UI/真DB/性能等未写成通过，实验执行0次。
- **过程透明**：第一/第二批高峰同时活跃子智能体最多2个；多位仅调研未及时落盘，Lead 停止/接管后整合，未完成 A–D 各自独立交付；E 独立复核实核；不伪称全部子代理已签署。详见资源与验收记录。
