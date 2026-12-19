# 文档结构与引用关系审查

基线 `7ca389f0506fe84f60d8b94fe630a7404df64c25`。Agent D 的框架与初测已由 Lead 接管；以下只使用 [documents.csv](../inventory/documents.csv)、[document-references.csv](../inventory/document-references.csv) 与 [document-stats.json](../evidence/document-stats.json) 的实际扫描。读取机制为静态文本/AST 常量提取，不证明实际运行时使用或某次任务真的打开。

## 1. 文档规模与组成

- Git 跟踪 **6,015** 文件；Markdown（`.md`）**492** 个，无其他 Markdown 后缀。按检出工作树的实际字节为 **8,386,907 B**，对应 Git blob 为 **8,292,930 B**；后者是跨平台可复现口径，磁盘字节含 93,977 个 CRLF 多出的换行字符。两值都含自动生成的第三方声明和验收证据，不是规则总量。Python 字符数为 5,232,410，行数 94,125，含换行符。
- `docs/` 下 390 篇：工作树 7,073,129 B，Git blob 6,994,166 B、字符 4,336,256、行 79,106。`_lead-logs` 50、`scripts` 30、根 8、`backend` 4、`frontend` 2、其它证据目录 8。按文件计数与字节分别统计，均来自同一冻结 Git 索引，不复制上次统计作为结论。
- [状态文档](<../../../../docs/status.md>) 一篇 1,155,029 B（Git blob 1,148,128 B）、619,604 个字符含 CRLF、6,901 行，约占全部 Markdown 工作树字节 13.77%；对本文做独立解析见 [拆分分析](status-split-analysis.md)。次大的 [第三方声明](<../../../../THIRD-PARTY-NOTICES.md>) 260,041 B 是法律生成物。
- 智能体专用既有入口只有 `AGENTS.md` 一处，另 5 个根历史协作/任务文件。Git 索引没有 `SKILL.md`、`CLAUDE.md`、Cursor `.mdc`/`.cursor` 或 Copilot instructions。开发契约大部分位于普通 `docs/` 的规范、设计、代码注释与测试中。工作区外的 `$DSH_HOME/AGENTS.md` 与本会话工具发出的全局信息未计入仓库文件数，也不是 QIO 仓库内容。

## 2. 全文件覆盖和分类

[file-coverage.csv](../inventory/file-coverage.csv) 为**全部 6,015 跟踪路径**逐行记录，脚本验证唯一、与共享 index 相同；[documents.csv](../inventory/documents.csv) 给出全部 492 篇的字数/行数/标题/日期、用途类别、阶段或有效性标签、引用情况、重复归一化组和自动加载可能来源。**有路径覆盖不等于每篇都已阅读或每条内容都是新规则**：覆盖表明确区分已逐条审查的规则来源、历史记录、自动生成/法律文本、非指令、仅索引/抽样待复核。仅索引、未逐文复核的活着文档不得按目录名就判可删。

| 层级 | 处理 |
|---|---|
| 现行开发入口/约束 | `AGENTS.md`（现状误述待修）；正式前端规范与后续修订；真实有效的术语、安全与迁移规则。按条件读取，不把全部开发契约入常驻提示。 |
| 现行结构、运行与术语参考 | `docs/architecture.md`、`docs/SETUP.md`、`docs/QIO-Terminology.md`。保留按文件主题拆分定位入口；有局部待修，不删整篇。 |
| 有历史范围但仍被引用的协作契约 | `_IML-COMMON.md` 的 F1/F2 几何约定仍由当前几何实现与后续文档承认，归档时必须保留原版和“哪节仍有效”；F4 checked 语义已被 participation 取代，不能整份沿用。 |
| 历史/过期协作、任务指针 | `_AGENT-COMMON.md`、`_QIO032-SHELL-COMMON.md`、`NEXT-TASK.md`、`COORDINATION-A.md`。根无醒目归档提示；建议保留原文加明确历史头/索引，移出根默认工作入口。 |
| 状态、计划、验收证据、历史契约 | `docs/status.md` 混合现状与过程；`docs/performance/`、公开验收、旧规格/计划/合并记录、`_lead-logs`、其它 `docs/*contract*/*report*/*merge-notes*` 与日志式证据。按事件归档并保留可查引用；每篇有效性未全量核验，不按大小或历史名一刀切。 |
| 自动生成法律文本 | `THIRD-PARTY-NOTICES.md` 与许可证文本保留，绝不当开发指令删改。原生法律材料只登记位置与用途。 |
| 产品模型提示词 | 位置和用途登记，是产品数据，不是 Coding Agent 开发指令；本轮不精简。 |

规则源与文档规模独立：以 [rules.jsonl](../inventory/rules.jsonl) 为准，66 条规则（R0001–R0066）实际源范围为 22 个文件（含代码/配置作为实际一致的证据；不是22个全部都是智能体指令）。`documents.csv` 的 `stage_or_validity` 对未全文复核者是分类线索；`purpose_category`、`coverage_validity` 保留 A 的索引标签，未把它们组成业务判断。归档/删除建议须先在第二阶段核验新增引用及历史价值。

## 3. 引用图：有路径不等于被加载

[document-references.csv](../inventory/document-references.csv) 记录 605 个来源文件、1,638 个按来源行/目标/机制去重的记录，关联 306 个不同 Markdown。所有解析的目标在基线存在（本轮抽取过滤后的目标均存在）；无直接命中的 186 篇仅表示没有捕获到的文本/常量入边，不代表没有保留价值或绝对没有引用。抽取含 Markdown 链接 64、反引号/引号行内路径 967、普通路径提及 606、Python AST 中常量字符串路径参数 1 个匹配；多行/动态拼接、URL 编码、自然语言名称、运行期外部工具配置需第二阶段补查。每个来源行保留至多 250 字符摘要和定位行；未复制全文。

| 依赖性质（按来源启发式，不是运行证明） | 行数 | 含义 |
|---|---:|---|
| 当前智能体可能读取（当前 AGENTS 入边） | 7 | 根 `AGENTS.md` 的指向与修改约定，根文件本会话确由 DSH 附着阅读；其它 harness 未证实 |
| 历史协作文档的相邻引用 | 6 | 历史代理可能读到，不是现行规范 |
| 文档阅读/智能体按需候选 | 872 | 含大量说明、验收摘要；未实测实际模型打开 |
| 历史事件引用 | 364 | 历史报告/计划互引 |
| 通用实现或工具说明引用 | 198 | 注释/脚本提及路径，静态扫描不证明运行期 `read_text` |
| 自动测试或夹具提及 | 160 | 不能等同断言该文档行为或所有语义 |
| 自动文档/合同检查器 | 20 | 有实际读取或常量清单；也含提示字符串、自测等，须逐条看 |
| 其他静态提及 | 11 | 仅作为提及登记 |

对被移动/归档的文档，不能只看共现次数。核心例子：

- [status.md](<../../../../docs/status.md>) 入边 220 行，按来源类是文档阅读候选 111、历史文档 86、实现注释/工具说明 12、文档检查器 5、当前 AGENTS 入口 2、历史协作 2、自动测试/夹具 1、其他 1。直接依赖：`scripts/check_docs.py:30,102-281,337-345` 读该路径，[test_docs_check.py](<../../../../backend/tests/test_docs_check.py>) 动载检查器并断言当前检查通过；文档链接与历史报告不具运行依赖，但移动必须做链接/锚点复核。
- [architecture.md](<../../../../docs/architecture.md>) 入边 88 行；是 `check_docs.py:35` 的 `OTHER_DOCS` 和多个生产注释/测试来源。`AGENTS.md:3,11-13`、`status.md:5,353` 同时也是当前入口/检查声明所在，不能仅把历史句归档而留下错误入口。
- [QIO-Terminology.md](<../../../../docs/QIO-Terminology.md>) 入边 9 行；AGENTS 正式入口 + 文档/测试说明提及。`scripts/check_docs.py` 未读取该文件，`backend/src` 未找到 `qio-model-terms` 文件读取消费者。因此移动它需重定根入口及维护说明；不能声称改术语表会自动改模型提示。
- [SETUP.md](<../../../../docs/SETUP.md>) 入边 39 行；是 `check_docs.py:218-237` 的 CI 命令文档化目标、AGENTS 入口、conftest 等引用。移动 SETUP 同时要改检查常量、单行 CI 对照与新路径，而不只是修几条链接。
- 根历史协作文件有 5 个，已经在 `file-coverage.csv` / `rules.jsonl` 中登记原轮/日期与来源；只给原样保留+归档头不够时，应先列引用及保留锚点。尤其在 [interactive-mode-contract.md](<../../../../docs/interactive-mode-contract.md>) 等现行依据、几何代码注释里的引用，需同步指向归档原节或迁出仍有效规则并维护链接。
- `README.md` 入边 25 行：含概览、链接、项目介绍与实现/工具名称，不要把每个解释句都当强制指令。

## 4. 文档结构与精简的边界

最大实际冗余风险是时点状态、历史验收、计划/复现说明混入日常入口，不是 Markdown 总物理量被一次注入。当前 `docs/status.md` 集中记录重复结果、过程描述与过期首检查点；建议优先按“单一当前摘要、带索引的历史事件记录、不可变验收证据”分层，保留原原文和 identified cause decisions。多数大型报告建议可按主题/日期加索引，保持原报告为不可变证据，不必每篇再造一份摘要。精确重复归一化本扫描没有找完全相同的 Markdown（每组为 1），因此不能按去空白完全重复项批量删；重复约束语义和历史累积需后续按全文审核。

[status-split-analysis.md](status-split-analysis.md) 给出真实解析函数兼容方案和 10–20 KB 目标评估；[context-cost-analysis.md](context-cost-analysis.md) 区分字节、BPE 估算和实际调用。建议的目录是后续实施选择，不是此轮已移动或重写任何文档。
