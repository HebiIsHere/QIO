<!--
历史归档 A20 — performance-P133-to-P134.md
本文件是历史开发记录，不是现行状态或指令。原文迁自性能冻结提交 6d0031cabcc106349fb5bdc9b21156497b25edd6 的 docs/status.md 第 9–22 行（相对共同基线 5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f 的新增连续块；LF 规范化）。
保留原编号、原标题、原状态、原日期与原结论；仅新增本说明、显式定位锚点，并把 5 个原文行（原行 12/14/16/20/22）的 11 个 performance/... 相对链接改为 ../../performance/...；逐条映射见 README。
R1–R5 与最终优化是 P134 的续段，不是新编号；P133 的 T6Pan 补测与 2026-12-28 最后核对同属 P133。旧命令、旧状态与旧测量只适用各自时期。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自性能冻结基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="ev-p134"></a>

### P134 — 第三阶段 C：分段正式回答与长回复增量传输 / 渲染（2026-12-27）
- **Status：** completed

第三阶段 C（3C-2 正式回答提前交付与分段 + 3C-3 增量 SSE、长回复 Markdown 调度）已交付分支 `perf/qio-038-phase3c`（基线 `origin/perf/qio-038-phase4a3` `fb9295be8d6d2ad6eb91e9d274ebb29e3a1855ad`）。`[[QIO:ANSWER]]` 只授予当前段正式交付身份；DECISION_OPEN 普通聊天走逐段交付授权（未全局设 ANSWERABLE），第一段后普通工具 / 话题工具 / ask_user / 审批按原规则；批准换题已交付正文时旧答案留旧话题并在目标话题开关联续作 epoch，未交付正文沿用旧切换机制。一个逻辑回答最终一条正式消息（同一 answer_key 唯一），新增迁移只追加 `answer_segments` 轻量暂存（迁移 95/96，旧消息兼容）；异常 / 取消保留已交付正文并如实记状态。ASSISTANT v2 仅 opt-in 连接发严格前缀 append（每连接有界状态，重连 / RESYNC / final / 改内容回 snapshot），前端按身份 / base_seq 合并、断档保守回退；TURN_END answers 逐段校准。Markdown 仅非 reveal 流式增长合并解析（约 80ms / 上限 240ms，首次与结束立即），无样式 / 排版 / 视觉改动。实测普通长回答首段页面可见约 5,079/5,075 ms → 630/754 ms（模型生成约 4.7 s 中开始）；主模型调用仍 1 次；同批 9,600 字符流式帧等效累计约 624 KB → 实际约 71 KB，81 帧合并为 28/31 次解析。定向回归（非全量、未 CI / 未打包 / 未合 main）；已知限制：硬崩溃最多丢约 1.2 s 未暂存文字，未测真实厂商 / 桌面 WebView2。详见 [阶段报告](../../performance/phase3c.md) 与 [工程契约](../../performance/phase3c-contract.md)。

<a id="ev-p134-r1-r5"></a>

**2026-12-28 收尾修正 R1–R5（已定向回归）**：以独立验收的 3C 收尾为基线（`8b9a9fa1032f45e8f83dc4b9143377c6a4a68c81`），仅修正五类范围问题：正式正文流式期间按约 1.2s 节流真实暂存、失败可追踪且后续可补存；工具信号先到时冻结正文范围并阻止收尾重新放行；保存后保留紧凑分段元数据（精确 Python 字符区间 / 身份 / 顺序 / 话题 / 工具关联 / 业务终止状态），不重复正文与记忆，旧消息仍单段兼容；通过恢复收件箱 + 既有 retry-answer 显式恢复已交付暂存为未完成，不续调模型 / 重跑工具；前端 TURN_END.answers 恢复缺失正式段（保序、幂等、不跨轮话题、不把过程说明变正式），并按 turn / answer / segment / topic / delivery_epoch / 协议 / 当前阶段统一校验正式段交付范围。定向回归：后端新增 R1/R2 9、R3 15，既有 3C 59、受流式 / 脱敏直接影响旧测试 137 通过；前端新增 R4/R5 10、既有合并 / 协议 29（合计 39）通过。未重测 P1–P3（历史数字与 88.6% 仅相对同帧序列累计全文等效口径不变），未跑全量 / CI / 构建 / 打包，未改视觉与版本号；最终提交 / 独立复核细节见 [阶段报告](../../performance/phase3c.md)。上次交付核对：2026-12-27（第三阶段 C 轻量交付；0.3.8 版本号未改）。

<a id="ev-p134-final-optimization"></a>

**2026-12-28 最终优化（独立分支 `perf/qio-038-final-optimization`，基线 `869e595b0e3119f7273c9087ed997f2f2fb55166`）**：完成 R5 收尾并做可证等价的生产代码精简。R5-1：已建立当前轮正式交付 scope 后，无 TOPIC_PHASE 的旧话题/旧代次孤立正文不再新建正式段，既有旧段原位收尾校准与同 scope 合法分段/旧协议流式继续；R5-2：旧话题校准复用与普通答案相同的 seq 接受规则，低序号迟到快照不覆盖较新正文、合法同/更高序号最终校准继续、`TURN_END.answers` 权威规则不变。前端删除无消费者的 `_formalDeliveryScopes`/`afterEpoch`，后端删除无调用辅助、只写不读状态、重复等价封装与静态不可达读取分支，并把约 1.2 秒暂存节流检查前移到完整快照构造之前；互动板仅删除空判断、无消费者索引和只写不读的绘制状态。定向回归：前端 P3C 三文件 47 passed、`vue-tsc --noEmit` exit 0、互动板 15 文件 173 passed；后端 P3C 七文件全部节点通过；额外相关旧测试有一项 3C-2 后仍保留的旧契约预期失败（未改旧测试掩盖，非本轮回退）。未跑全量/CI/E2E/真实模型/构建或打包，未改版本、依赖、迁移、提示词、模型参数或视觉。详见 [最终优化收尾记录](../../performance/final-optimization.md)。

<a id="ev-p133"></a>

### P133 — 第四阶段 4A 收尾与 4A3 实际性能瓶颈排查（2026-12-21）
- **Status：** completed

**T6Pan 补测**　Linux 无头 Chromium 的 S1 单次平移、保持与复位通过。首次观察到位移为进入后 1,517.8 ms。与 Windows 历史数据分列，生产代码和路线决策不变。[补测记录](../../performance/phase4a3/closeout-corrections.md#t6pan)

最后核对：2026-12-28（**0.3.8 Phase 4A3 轻量收尾 R1–R4 修正交付，零生产代码修改**：分支 `perf/qio-038-phase4a3`，从 A1 固定基线 `5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f` 创建；完整 A2 停止且不恢复，不合并 main。历史 S0 2轮/S1 3轮/S2 3轮/S3 2轮/S4 1组3轮是旧探针观察，原始保留但受资源门槛未实际自动暂停、旧主动 decode 干扰及 T3 计时定义限制，不能按初版口径直接采信。新增 [收尾更正与复算](../../performance/phase4a3/closeout-corrections.md)：①目标 target state 真实 tDone−t0 中位 S0–S3 **7.05/7.7/12.2/17.25 ms**，旧 T2→T3 的200–300ms是 rAF 发现延迟；请求完成→首次采样到画布挂载 S1/S2 **234.9/242.9 ms仅待归因**（新 r3 318.3ms），不得归 Vue/后端/可消除。②旧 T7/T8 主动 `decode()` 可能重复，保留观测值但加限制；新正式被动加载/可见、独立诊断按元素+来源单在途，不等于最终光栅/呈现。③资源监控已有单回调 + ResourceGuard 准入门槛/实际中止/有限恢复/INVALID隔离（12项模拟通过，含不把普通采样迟到单独当中止）；旧低6GiB轮实际未暂停、可信度受披露且原始未覆盖，未受压实测。④新 S1 真选择 T6Select−T0 **665.5 ms**（真实 CDP 输入，−T6Input 32.1ms，早于新被动 T7/T8 670.6/826.0ms约5.1/160.5ms）；这证明实际输入在图片完成前可生效，非软件理论最早或保证完整 click 在T8前结束；**T6Pan、S2新被动与理论最早 UNVERIFIED**。**B2 从 P2 降为 RESEARCH，撤回0.12–0.33s/10%–30%收益；B1历史连续操作P1候选保留、B3 RESEARCH、B4只记待归因；不实施任何B开发**。详见 [4A3报告](../../performance/phase4a3/REPORT.md)、[收尾更正](../../performance/phase4a3/closeout-corrections.md)、[4A收尾与路线](../../performance/phase4a3/phase4a-closeout.md)、[历史三项更正](../../performance/phase4a3/comparison-corrections.md)、[4B建议](../../performance/phase4a3/phase4b-recommendations.md) 与原始/复算数据 `performance/phase4a3/data/`。未修改生产源码、正式测试、依赖、锁、配置、数据库或工作流；未运行全量测试、CI、S5、对比实验或打包，未提前实施 B1/B2/B3。收尾驱动错误和 INVALID 轮均单独披露、不算正常性能样本。
