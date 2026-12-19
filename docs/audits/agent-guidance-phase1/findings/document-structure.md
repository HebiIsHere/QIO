# 文档结构、规则来源与二次筛选（R1–R4补审后）

冻结业务基线 7ca389f0506fe84f60d8b94fe630a7404df64c25；原审查起始 bc26e017。原仓库6015跟踪文件、492篇Markdown为固定Git历史规模，**本轮修改/新增审计文档不计入原仓库规模**。来源：[documents.csv](../inventory/documents.csv)、[file-coverage.csv](../inventory/file-coverage.csv)、[contract-screening.jsonl](../evidence/contract-screening.jsonl)、[rules-summary.json](../inventory/rules-summary.json)。字节口径：Git blob规范LF，原worktree Windows CRLF字节较大（8,386,907 vs Git8,292,930 B）；哈希/生成统一LF字节，原始Git行号用冻结内容。旧规模/引用数量统计保持已有物理口径，不等于规则。

## 1. 规则来源当前口径

- S1–S4收尾后189 records = 175 rule独立计数＋10 group parent＋4 alias，不合计父/子/别名为独立规则。原始66号全可追溯；R0067–R0132共65个根号拆分后为64个独立叶规则（R0046由1条按业务域拆为8条，R0078由1条按行为拆为7条；原R0046/R0078保留group不计数）。当前独立rule来源343个range、37个去重直接来源文件（含现行设计/架构/代码/测试证据/历史任务文档，**并非全是常驻模型指令**）；active来源32文件。历史174/162/65与324口径保留于提交3371b2a2。旧22入口/来源快照仍存[instruction-manifest.csv](../baseline/instruction-manifest.csv)，不作注入指南或完整业务规则数。旧号/旧档/来源链接见rules.jsonl / rule-lineage.csv / baseline/rules-index.csv。生成器按实际Git内容校验每个来源range并检查测试文件存在，不仅比拼固定计数。
- R3拆分/同义去重派生父子/别名：R0002旧R0031核心同义合到R0002-01并保留各来源；R0031父项额外令牌治理R0031-02与R0106、旧R0004-06并R0006；几何R0050/R0051父不计数，其子按有效与否逐条判定。旧R0051-05提案和R0101统一保留alias。汇总按record_type和显式标记程序复算，不靠固定66/82维持旧结果。S1另拆分R0046/R0078并为子项独立评级，不重新开展其他拆分。

## 2. 此前233“仅索引”Markdown全部处置（R1）

R1起点是[documents.csv](../inventory/documents.csv)旧 bc26e017的233行indexed-not-reviewed（3,609,088 B；旧清单原样由Git可查）。本轮 [contract-screening.jsonl](../evidence/contract-screening.jsonl) 每路径一条，含用途、decision、来源效力分类、rationale、映射rule_ids/existing_rule_ids、实际阅读范围。**233全处结；documents.csv当前review_status不作为仍indexed-not-reviewed的处置层级（原始历史coverage_review_status保留以便对照）；不是233逐篇全文精读。**S3收尾从bc26e017恢复documents.csv原始15字段，保留当前筛选覆盖层（效力/审阅/用途/筛选理由/范围），git_blob_bytes总和8,292,930 B不变。documents.csv 29列（older 12列+补回15+两层兼容别名），不以首行字段漏扩展列。指定12份文件实读全文/关键章节（A实际以冻结Git读，Lead核对其中关键条文）；其他约221篇使用冻结内容的真实标题/首段完整预览作用途识别、按当前合同/责任与引用抽查（Lead接管逐段深读未做）。排除依据为内容用途和当前法源，不只看名/日期。历史验收、旧计划/设计稿、开发笔记、失败通过记录、代码local README等不直接升规则；未发现另需独立登记的未覆盖现行规范（仍可能漏深层例外，E应记录）。

| 机器决策类别 | 内容与处理 |
|---|---|
| 现行主合同/当前任务仍有效数据规则/历史轮内仍有效规则已抽取 | 指定12中现行主契约、qio-038当前任务事件/数据、H13年代安全协议等有真实条款映射到R1新规则或旧号/R4现行拆分；历史文件部分失效不牵连同文档内有效产品规则。 |
| 指定12之外映射新规则的10份文件 | 例：docs/r9h13-contract.md → R0113–R0120（旧H12被改断言不继承）；docs/qio-refactor-contract.md、docs/topic-application-p1r-contract-20261110.md、docs/r9h12-contract.md、docs/r9h11/h12根因/合并等旧产品规则映射；旧R0113等最终来源不以旧名误写，可查 documents.rule_ids。 |
| 同一口径，旧源无新增条款等 | 保留old rule_ids；去重/活性不按文件状态整批换。 |
| 历史轮/设计稿/计划、（验收/截图/失败复现/合并/发布/余额反馈/事后复盘）、代码本地说明、许可用途 | 其余约200余记录给具体排除/用途理由；有效原则由现行规则/源文件状态承接，不把整篇当现时派单。不因纯历史记录名字就删其内在仍有效规则：其已被实际指定12/L6新规则提取或映射为NA/迁移。 |

完整每行与准确计数动态以机器JSONL/汇总为准；不虚构未做的逐篇细分类计数。新增规则65条编号R0067–R0132与旧66号无冲突。映射关系还查documents.csv.rule_ids；纯文件用途识别对广义未来方案/未落地性能阈值不作现行。仍长期生效的真实模型fake、只追加迁移、诚实安全等已有/已新映射。

## 3. 结构建议（本轮不改）

[状态拆分分析](status-split-analysis.md)与[上下文成本](context-cost-analysis.md)保留旧物理量与估算，不能从MB推token usage。[上下文成本注意](context-cost-analysis.md)仍含极早D结论，本轮正式统计不采用它；未真实模型调用。历史合同归档需留原全文/引用/行号出处，用标题/索引/迁移映射；新增证据属审计资源不纳生产规模。后续精简按roadmap，先保可靠性再文字；未执行。
