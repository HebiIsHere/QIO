# 上下文成本：已测、估算、未知

基线 `7ca389f0506fe84f60d8b94fe630a7404df64c25`。数值分为物理存储、常驻候选、按需文件与真实调用，不得相互换算成“每个任务消耗”。数据源：[documents.csv](../inventory/documents.csv)、[document-stats.json](../evidence/document-stats.json)、[token-estimates.json](../evidence/token-estimates.json)。

| 口径 | 本轮实际/估算 | 解释 |
|---|---|---|
| 仓库全文档物理大小 | 492 个 Markdown 工作树 8,386,907 B / Git blob 8,292,930 B；含法律声明、证据、归档、报告。 | 仅是磁盘规模；不是默认注入、上下文或单次计费。 |
| 可能默认注入的指令 | 仓库跟踪的 `AGENTS.md` 2,299 B规范化（工作树 2,329 B）；本次 DSH 会话工具确附着其内容，见下方 BPE 估算 | 不能把 8 MB 文档或 docs/status 1.15 MB 当默认注入。没有拿到本会话准确 system 注入字节或隐藏提示。其他 harness 的加载策略待测。 |
| 按需可读的文件 | 单个 status 1,148,128 Git B；architecture 110,026；SETUP 24,870；QIO-Terminology 24,599 B（这些为规范化 Git B）。术语只读整本不等于注入到模型，更不等于模型行为。 | 是否实际打开、读取范围、压缩和截断没有真实 Coding Agent 调用轨迹可证；不读取用户私人日志来伪造。 |
| 实际进入模型上下文 | 未测。无可用受测任务真实请求、tokenizer 身份及 body 序列化记录；本次仅静态审查/合成自测。 | 物理字节、读取数量均不等同最终 messages/tool output tokens；提示、附件、重试等须另量。 |
| 真实调用 Token/费用 | 未测，0 次任务调用；未调用付费模型。 | 无推理服务记录可填，不能由文本估算当 usage。 |

## 离线估算

本机 Python 3.10.7 已有 tiktoken **0.13.0**、`cl100k_base`/`o200k_base` 可离线编码；只将编码器缓存写在本轮 `_work/lead-cache`，已读缓存不会提交。估算器见 [estimate_tokens.py](../scripts/estimate_tokens.py)，原始 BPE 值见 [token-estimates.json](../evidence/token-estimates.json)。**tiktoken 编码不是已证实的 QIO 受测模型 tokenizer**；模型实际系列/词表不明，不使用这些数值作 billing 或实验主结论。

| 静态文本 | bytes (Git/工作树口径按读文件源) | cl100k_base tokens | o200k_base tokens |
|---|---:|---:|---:|
| AGENTS.md | 2,299 | 828 | 670 |
| README.md | 5,685 | 2,003 | 1,563 |
| docs/status.md | 1,148,128 | 415,452 | 336,789 |
| docs/architecture.md | 110,026 | 38,757 | 31,023 |
| docs/SETUP.md | 24,870 | 8,658 | 7,223 |
| docs/QIO-Terminology.md | 24,599 | 8,523 | 6,532 |
| 全部 Markdown 拼接（仅说明物理量） | 8,293,421 UTF-8 bytes | 2,925,672 | 2,461,253 |

这些是单段实际编码的计数，非范围或精确预测值；不当作真实 token usage。即使把整仓库拼接值粗暴用作“容量”假设（2.46M–2.93M 估），一轮上下文（甚至某模型 30M token 预算）也不等于“能无代价放全库”，还需预留上下文/工具输出、排队与有效回答预算。题面 3000 万为参考数字，并非本轮已证实模型容量或消耗。

测了可观察的当前 DSH 会话自动附着根 AGENTS：四媒体内容中文本 2,299 B，大约 0.67–0.83K BPE tokens；它是**当前 harness 现象**不是所有 agent 的规范。本会话前面工具截图与系统指令等的真实总输入不能由文件导出；无 usage 字段/未记录推理服务，未测量。`explicit_global_agents_observation` 未捕获，不能把本次看到的全局内容和 QIO 文件重复计。后续实验要求 runner 记录 system/user/工具读取/输出分项与 tokenizer，不能仅凭几何大小推断。

## 可理论计算的缩减与不可下的结论

例如全文档大小中 [status.md] 占 13.8%，挪出大部分历史不会按比例减少每任务消耗，因为多数任务未读它；从全文缺省指南中的 24 条可拆为按范围读取（视觉、迁移、安全等）也未测得实际按需命中。已实际改进的直接证据仅是**信息设计/查错**：核对 2.25/2.6 错、移除/归档假指派/临时禁止会减少误解；成本或质量收益只能由后续配对盲测、主动读文件日志、调用 tokens、返工/测试/时间等检验。本报告不预测节省多少时间/Token/CPU，不将冗余估计当减耗成果。
