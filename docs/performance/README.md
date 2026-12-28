# QIO 性能优化报告与证据入口

> 本页只作导航、当前生效机制的概览，以及历史证据的阅读顺序；它不替代[架构文档](../architecture.md)、[当前状态](../status.md)、[功能状态](../status/features.md)、[限制](../status/limitations.md)或产品规范。报告中的数字只属于各自环境、版本、口径和样本，不代表本轮合并后的重新实测。当前代码基线是性能冻结 `6d0031ca`（`perf/qio-038-final-optimization`）与文档治理冻结 `4410afb9`（`refactor/qio-agent-guidance-phase4`）的集成结果；最终合并标识以 Git 历史为准。

## 一、当前生效机制概览（与架构章节对应）

| 领域 | 当前生效的优化 | 架构入口 | 原始报告/数据 |
| --- | --- | --- | --- |
| 应用启动与基础运行 | 保留既有恢复链与每步一次初始化；最终精简未合并安全检查/重复 stat、未新增缓存、后台服务或调度器；没有证据支持的启动提速不作为已交付能力 | [架构 §4.2、§4.3、§4.6](../architecture.md#42-turnmanager单轮边界) | [最终优化记录 §2.5/§7](final-optimization.md) |
| 互动板保存 | 保存按数据库上一份已保存板面为版本基线，显式快照与新/旧对象签名各最多一次并回写；未提交草稿重算复用刚保存 payload，不重复 load；事务成功后才更新进程内版本 | [架构 §9](../architecture.md#9-数据模型sqlite) | [Phase 2 §3/§7/§9](phase2.md) 与 [phase2-data](phase2-data/README.md) |
| 历史消息 | `MATERIALIZED` CTE 先筛 `(created_at,id)` 候选，再按 id 回表取正文；游标、`has_more/next_before` 与升序语义不变 | [架构 §9](../architecture.md#9-数据模型sqlite) | [Phase 2 §4/§11](phase2.md) 与 [phase2-data](phase2-data/README.md) |
| 执行记录与预览 | 只从本页涉及的执行关系批量读账本/消息；绑定不完整才做受限补读（JSON1 精确匹配，无 JSON1 才旧扫描）；工具列表只取预览长度，完整输出仍在详情 | [架构 §9](../architecture.md#9-数据模型sqlite) | [Phase 2 §5/§6/§11](phase2.md) |
| 画布与卡片渲染 | 视口裁剪（160/260 CSS px 缓冲）、512 单元二维空间索引、full/lite 滞回（0.45/0.55）与 pins、单 Canvas2D 轻量绘制、有界缩略缓存/调度；保留交互 hit-test、编辑/输入法/拖拽/选中保护 | [架构「互动板渲染层（第三阶段 B）」](../architecture.md#互动板渲染层第三阶段-b) | [Phase 3B 最终报告](phase3b-final.md)、[phase3b-contract](phase3b-contract.md) 与 `phase3b-data/` |
| 图片资源 | 每板一个 `boardImageResourcePool`，键 `boardId+accessScope+attachmentId`；原图 Blob 共享、同键在途合并、消费者独立 Object URL/租约与上限、64 MiB/128 条无引用 LRU、300 ms 新鲜窗口、过期 `verify`；缩略层独立有界缓存/调度，终态阻塞+显式重试，范围/连接代次隔离与释放 | [架构「互动板共享图片资源（第四阶段 A1）」](../architecture.md#互动板共享图片资源第四阶段-a1) | [Phase 4A1 报告](phase4a1.md)、[4A3 报告](phase4a3/REPORT.md) 与各自数据目录 |
| 数据库 | 追加迁移 91/92（memory_index.fragment_id 索引）、93/94（messages 分页复合索引/统一补偿）、95/96（`answer_segments` 表及按轮次/答案的身份索引）；只追加、不重写历史 SQL，缺对象由 `REQUIRED_OBJECTS`/补偿入口复核 | [架构 §9](../architecture.md#9-数据模型sqlite) 与 [§25.1](../architecture.md#251-分段正式回答) | [Phase 1 §2.1](phase1.md)、[Phase 2 §4](phase2.md)、[Phase 3C §2.3](phase3c.md) |
| 模型上下文 | 同一逻辑回答的后续模型请求保持单条完整历史；工具结果按真实顺序回填，只把集中 `SEGMENTED_CONTINUATION_NOTE`/`SEGMENTED_CONTINUATION_RESUME_NOTE` 附在后续请求；不重复注入已交付正文、工具参数或日志。跨话题续作只重建目标话题系统上下文与原请求，不携带旧历史/工具/附件 | [架构 §25.1、§25.4](../architecture.md#251-分段正式回答) | [Phase 3C §2.1–§2.4](phase3c.md)、[phase3c-contract §7](phase3c-contract.md) |
| 分段回答 | `[[QIO:ANSWER]]` 授予当前正文正式交付身份而非结束整轮；逐段授权、工具/提问/审批/换题后保留已交付段，按 reply/topic/answer/epoch 范围隔离；一条逻辑回答最终一条正式消息、一份合并正文 | [架构 §25.1、§25.4](../architecture.md#251-分段正式回答)、[§21.3](../architecture.md#213-输出边界话题阶段门p1-02) | [Phase 3C 报告](phase3c.md)、[phase3c-contract](phase3c-contract.md)、[最终优化记录](final-optimization.md) |
| 增量传输 | 总线仍保留权威累计快照；仅 `assistant_stream=v2` opt-in 连接在严格前缀增长时发送 `mode=append`（`append/base_seq/seq`），首次/重连/RESYNC/final/非前缀一律完整快照；前端按身份和 `base_seq` 拼接，断档标 gap 等快照，旧协议不变 | [架构 §25.2](../architecture.md#252-增量-sse-与完整快照) | [Phase 3C §2.5/§4](phase3c.md)、[SSE 契约 §4/§10](phase3c-contract.md) |
| 长回复渲染 | 非 reveal 流式增长按 80 ms 合并、最长等待 240 ms 后仅解析最新原文；首帧/结束立即，卸载清理定时器；最终以权威快照/`TURN_END.answers` 校准，历史仍同步渲染，视觉不变 | [架构 §25.3](../architecture.md#253-长回复渲染与最终校准) | [Phase 3C §2.6/§4](phase3c.md) |
| 异常恢复与历史持久化 | `answer_segments` 按逻辑回答轻量暂存；最终保存事务把精确字符区间/身份/顺序/工具关联元数据放入 `messages.raw.answer_segments`，不重复正文或长期记忆；取消/失败/暂停保留已交付段并按 `complete/stopped/failed/interrupted/paused` 如实收口；显式恢复只补存不调模型/不重跑工具，旧消息单段兼容 | [架构 §25.1、§25.4](../architecture.md#251-分段正式回答)、[§22.6](../architecture.md#226-逻辑答案执行权阶段共享暂存与最终保存) | [Phase 3C §2.3/§5a/§7](phase3c.md)、[最终优化记录 §2.3](final-optimization.md) |
| 最终代码精简 | 删除无消费者状态/辅助、等价重复封装、静态不可达读取分支与互动板只写不读绘制状态；暂存节流判断前移避免每次增长构造完整快照。保留恢复、会话归属、权限、图片租约与旧协议边界 | [架构 §25.1](../architecture.md#251-分段正式回答) | [最终优化记录 §2/§3/§5/§7](final-optimization.md) |

## 二、当前代码基线与已交付范围

- 共同基线为 `5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`；性能优化最终分支为 `6d0031cabcc106349fb5bdc9b21156497b25edd6`，文档治理最终分支为 `4410afb9c3236513db70c07213df2352ae9deca9`。两者已通过普通 merge 进入集成分支；集成说明见 [当前状态](../status.md) 与[历史性能分卷](../status/history/performance-P133-to-P134.md)。
- Phase 4A1 图片资源共享池、Phase 2 互动板/历史/执行记录/工具预览、Phase 3B 视口裁剪与轻量层、Phase 3C 分段正式回答/增量 SSE/长回复调度与最终精简是当前生效范围。启动优化仅按已记录实现保留，不把“只读盘点未改”当成新能力。
- 历史记录中的数字未在本轮集成后重新实测；本轮只做合并、文档同步、静态核对与定向正确性回归，不进行浏览器、桌面、真实模型、性能基准、全量测试或 CI。

## 三、报告与原始证据索引（按阶段）

| 阶段 | 最终报告/入口 | 原始数据/测量工具 |
| --- | --- | --- |
| 第一阶段（P1，2026-12-14） | [phase1.md](phase1.md)、[closeout-phase1.md](closeout-phase1.md)、[closeout-phase1-final-fix.md](closeout-phase1-final-fix.md)、[phase1-verification.md](phase1-verification.md) | `phase1-data/`、`tools/QIO_Phase1_Probe.py` |
| 第二阶段（P2，2026-12-14～15） | [phase2.md](phase2.md)（§11 收尾复测与撤回口径优先） | `phase2-data/`（含 `closeout/`）、`tools/QIO_Phase2_Probe.py` |
| 第三阶段 A（P3A） | [phase3a-final-acceptance.md](phase3a-final-acceptance.md)、[phase3a-closeout.md](phase3a-closeout.md)、[phase3a.md](phase3a.md) | `phase3a-data/final/`、其他 `phase3a-data/` |
| 第三阶段 B（P3B） | [phase3b-final.md](phase3b-final.md)（最终轻量化验收）、[phase3b-contract.md](phase3b-contract.md)、[phase3b-closeout.md](phase3b-closeout.md)、[phase3b.md](phase3b.md) | `phase3b-data/`、`phase3b-data/final/` |
| 第三阶段 C（P134） | [phase3c.md](phase3c.md)（§5a 收尾、§9 最终优化补充）、[phase3c-contract.md](phase3c-contract.md) | [final-optimization.md](final-optimization.md) 与 §5/§6 的定向证据索引；报告内列出的测量数据点 |
| 第四阶段 A1（P132） | [phase4a1.md](phase4a1.md) | `phase4a1-data/`、`phase4a1-fix-data/`（各 README/独立复核优先） |
| 第四阶段 A3（P133） | [phase4a3/REPORT.md](phase4a3/REPORT.md)、当前有效更正 [phase4a3/closeout-corrections.md](phase4a3/closeout-corrections.md)、[phase4a3/phase4a-closeout.md](phase4a3/phase4a-closeout.md)、[phase4a3/comparison-corrections.md](phase4a3/comparison-corrections.md)、[phase4a3/phase4b-recommendations.md](phase4a3/phase4b-recommendations.md) | `phase4a3/data/`（原始轮次、复算、`closeout/`、`invalid-resource-limit/` 等）、`phase4a3/independent-review.md` |
| 最终代码精简 | [final-optimization.md](final-optimization.md) | 同报告 §2/§5/§6/§9；临时对比脚本仅在仓库外，未作为正式基准报告 |

## 四、证据口径、已采用与已放弃/未验证路线

- **历史数据必须按原口径阅读**：第二阶段工具预览的旧 `63.9%` 已因不对称统计撤回，应以 §11 纯计时 `-61.3%` 为准；第三阶段 C 的 `88.6%` 仅表示同一帧序列累计全文等效量与实际传输量之比，不是相对原版实际总传输量的降幅；其测量是 fake provider + 真实后端/Vite/无头浏览器，不是真实厂商或桌面实际 SSE。阶段 4A3/最终精简的数字只适用于各自样本，不能写成整体软件性能比例或本轮重新实测。
- **历史测试计数时点**：历史分卷保留 P134 冻结时“前端 P3C 三文件 47 passed”的原记录；最终优化报告补充 R5 定向用例后的三文件计数为 49 passed（20+25+4）。两者属于不同记录时点，不互相覆盖，也不代替本轮集成后的定向验证结果。
- **当前仍保留的已知限制**：硬进程崩溃时最多丢失约 1.2 秒未暂存正文；首次原图完整传输/解码未消除；Range 请求不返回可信 `X-QIO-Content-Version` 且不能作可复用版本源；缩略复用只减少后续同键读取/解码；图片池/投票/摘要并非内存或端到端大规模实测；3C/3B 的并发、长期耐久、真实 GPU/WebView2/桌面环境、部分旧协议失败路径未完整覆盖；具体失效边界以[限制页](../status/limitations.md)为准。
- **已采用**：A1 共享原图池与现有 verify/Range 保护、第三阶段 B 视口裁剪/轻量层、第二阶段保存/历史/记录/预览、第三阶段 C 分段交付/增量 SSE/渲染合并与最终精简。
- **已停止或未采用**：完整 Phase 4A2（后端多档派生预览、Pillow 依赖、磁盘派生缓存、多档状态机/调度器等）停止维护且不在集成分支；其历史分支/数据只作历史证据，不重启、不复用于当前实现。Phase 4A3 的 B 系列均未实施：B1 仅为历史 P1 候选，B2/B3 为 RESEARCH，B4 仅记录待归因；简化版前端受控解码/驻留路线为 RESEARCH/DEFER，不恢复完整 A2，也未新增新的缓存层或后台服务。

## 五、怎样获取真实测量证据

1. 先在本页“报告与原始证据索引”定位对应阶段与数据目录 README，读报告中的基线/对照 SHA、环境、口径与限制，再按报告给出的命令在仓库外或本轮专属临时目录重跑；不要让历史测量被当前集成结果替换。
2. 需要性能对照时先确认授权、被测版本、环境、样本与指标范围；使用 fake/mock provider 或本地隔离后端，不调用真实模型、不启动桌面安装应用、不覆盖正式基线、不擅自新增全量测试/CI。3C/图片资源等性能改进只在报告适用范围成立，正确性回归不等于重测性能收益。
3. 原始数据、截图、JSON/JSONL/日志在对应 `docs/performance/*-data/` 和 `docs/performance/phase4a3/data/` 中保留，不因文档整理删除、压缩或改写；本入口不复制大段数据或逐文件索引。
