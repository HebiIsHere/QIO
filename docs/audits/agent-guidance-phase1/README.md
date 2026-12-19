# QIO 开发指引与自动化约束审查：第一阶段交付索引

**基线**：`7ca389f0506fe84f60d8b94fe630a7404df64c25`（`perf/qio-038-phase4a1` 的已推送最新性能成果，`main` 为其祖先）；**审查分支**：`audit/qio-agent-guidance-phase1`，独立 worktree。本轮仅审查、统计、验证和制定方案，不实施整改、不修改已有文档/代码/测试/依赖或配置、不运行全量测试/构建/CI/模型、未启动QIO/浏览器、没有正式消融运行。

从 **[REPORT.md](REPORT.md)** 阅读最终汇报（项目负责人视图，含核心结论/删除与保留建议/成本边界/未解决事项）。其他文件为可追溯数据。

## 交付文件

- [REPORT.md](REPORT.md)：项目负责人最终报告；[implementation-roadmap.md](implementation-roadmap.md)：后续阶段 S2–S6、目标/涉及位置/验收/限制。
- **inventory/**：[rules.jsonl](inventory/rules.jsonl)与 [rules.csv](inventory/rules.csv)是66条规则权威表（R0001–R0066；有效性/实现/保护/建议分别列出）。[file-coverage.csv](inventory/file-coverage.csv)是6015条跟踪文件全覆盖；[documents.csv](inventory/documents.csv)是492篇Markdown的实际统计。[document-references.csv](inventory/document-references.csv)为按行去重的静态提及/AST字面量关系，不是运行时证明。[conflicts.jsonl](inventory/conflicts.jsonl)为19条文档—代码主题发现，其中有核对一致/限制，不等于19个产品缺陷。[enforcement-matrix.csv](inventory/enforcement-matrix.csv)82个证据行，66条canonical规则＋5个跨领域C6审计主题（AUDIT-C6-*，计入82但不增规则）；按范围读，不能按行数或U推为通过。
- **findings/**：[document-code-conflicts.md](findings/document-code-conflicts.md)、[automation-coverage.md](findings/automation-coverage.md)、[document-structure.md](findings/document-structure.md)、[status-split-analysis.md](findings/status-split-analysis.md)、[context-cost-analysis.md](findings/context-cost-analysis.md)。
- **baseline/**：[baseline.json](baseline/baseline.json)、[instruction-manifest.csv](baseline/instruction-manifest.csv)（22份实际规则来源/配置文件的物理入口与哈希，不是22份注入指南；详情另见 [rules-index.csv](baseline/rules-index.csv)）。
- **experiment/**：[ablation-plan.md](experiment/ablation-plan.md)、[task-selection.md](experiment/task-selection.md)、[scoring-rubric.md](experiment/scoring-rubric.md)。均是预注册方案，本轮执行0次、付费调用0。
- **evidence/**：[targeted-verification.md](evidence/targeted-verification.md)、[resource-usage.md](evidence/resource-usage.md)与结构统计/估计/隔离探针JSON（包括失败的早期调试记录及其解释，不混为仓库已具备的约束）。
- **review/**：[independent-review.md](review/independent-review.md)由未参与初始取证的Agent F独立复核，处置状态以该文件最后更新为准。
- **scripts/**：可审计复现脚本；全部是独立审计工具，未接入生产/测试/CI。默认仅标准库，部分明确列出已有Python环境、离线tiktoken能力；脚本不联网、不读秘密/真实DB/应用数据。以冻结SHA/索引为输入，报告内相对路径。`_work/`不属于提交内容。

## 数据口径与复现

- 基线文件以冻结提交的 Git blob 与 `git ls-files` 为准；byte/char/line按工作树读取口径区分CRLF与Git blob；tokens是本地tiktoken估算，不是实际模型消耗。数字核对由 [consistency_audit.py](scripts/consistency_audit.py)；结构和引用可运行 [document_structure_audit.py](scripts/document_structure_audit.py)重新生成（需要审计 `_work/tracked-index.json`（可由 [tracked_index.py](scripts/tracked_index.py)重新生成到 `_work/`）。如重建索引请保存至审计_work，不写仓库任何旧文件。生成脚本只写本审计目录，验证先在冻结worktree检查。

- 主要定向验证：静态脚本实际结果与隔离实验在 targeted/evidence 文档。复现可读脚本args与运行方式。Lead相关脚本的顺序：原始A seed -> `agent_a_inventory.py` -> `lead_patch_template.py`（只规整审计表，保留structured sources）-> `agent_c_enforcement_matrix.py --repo .`（复核 C 原稿和独立审计主题）-> `lead_patch_template.py` -> `lead_baseline_finalize.py`；无需按此重做即可阅读结果。不要用旧 `lead-docs-injection.json` 的初版错误fixture作为检测证据；权威隔离对照为 `lead-docs-injection-v2.json`，早期未完成的错误尝试保留只用于方法失败追溯。

- 规则统计与溯源：66条为独立核查单元（历史条款按主题分组提炼），不是搜索命中；有效性互斥计数45/18/2/1，其中active含仍需修正的revisit项；自动化按最适用证据汇总16 E2/3 E1/20 J/27 U，均不等同全仓全覆盖。按用户优先级，核心冲突/可误导回归P0–P1、冗余和文档成本P2、历史整理P3。建议删除/改写/归档仅是后续计划，**第一阶段不实施**。
