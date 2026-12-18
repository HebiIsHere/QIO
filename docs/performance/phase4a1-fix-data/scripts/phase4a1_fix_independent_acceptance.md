# Phase 4A1 修复轮独立验收矩阵与 Windows 轻量测量方案（Agent D，Phase 1 草案）

> 状态：设计草案，尚未执行、尚未落库任何数字；Phase 1 不运行高资源任务。实现者、Lead 的执行结果由 Lead 串行采集；D 独立审查原始数据和反算，不接受实现者口头结论。

## 1. 范围、版本与隔离（防把 T 的行为归给 B，或把共用新后端归给旧版 B）
- 唯一写入树：`D:\DeepSeek harness\qio-p4a1-fix`。B=6cf0415ed1be449a15841e0572394e5133f96cc9（旧生产+旧构建），T=本轮生产修复提交（由 Lead 记录 SHA，且构建与源码哈希可追溯）。测试-only/文档-only 提交不改生产，但要单独记作测试指纹，不冒充生产 T。
- 前端/B 探针对照必须使用**两个独立构建产物**：dist-B 由 B 的冻结源码构建并记录 tree sha；dist-T 由 T 源码构建并记录 tree sha。不得把 B 的 JS 换成 T 的 dist 或 Reading 共用一份内存/缓存。
- 后端必须分离：**全新 T 后端进程 + 独立端口 + 独立临时数据目录**。旧 probe-final2 的 B/T 是共用一个新后端且 B 旧前端只测网络；修复轮 R3（异步摘要）/R5（副本真实摘要）不能由共用旧后端证明。若要做 B 版性能对照，B 只能与 B 旧后端与旧前端成对；‘共用同一 T 后端’的 B×T 仅可记为“新前端收益”，不得写为旧后端基线。建议最小方案：T 前端 + T 后端做修复验收，速度对照引用历史 B 数据仅作趋势并注明口径不同；如 Lead 要求配对统计，才另起 B-B 与 T-T 两套进程与夹具，按固定顺序配对。
- 记录 environment.json 字段：前端 SHA/dist sha256/构建时间，后端 SHA/py 版本/OS，进程 PID 与端口（仅本机脱敏），夹具 SHA256/实际字节数，顺序 round，warmup 与正式分开，失败样本保留不静默丢弃。

## 2. 独立矩阵（REQ → 真实行为 → 观察量 → 测试/证据）
| R | 根因（S 实测/源码） | 独立 RED 行为测试（D 或 Lead 串行） | 验收证据（必须实际测量） |
| --- | --- | --- | --- |
| R1 终态阻塞恢复 | S `retryAttachment` 仅 `blocked.delete`；BoardCanvas 对整板空 id 直接 return；scheduler `blockedAttachments` 正常卡无清除入口 → cover/detail 重试成功后 Lite 仍空 | 前端 render/组件 真池+真调度器+真 BoardCanvas；403/404/409→点击封面重试→Lite `drawImage` 实际执行；detail 重试同证；错误不是致命、不自动重复 | 独立单测/挂载记录：read 次数、release/订阅次数、重绘图片数、显示 URL、错误文本；探针新增“终态→重试→Lite恢复”单独结果 |
| R2 每消费者字节上限 | S 封面组件不传 `sizeLimitBytes`，池按所有 accepted 合并保留 → 超限真实 blob 污染可复用条目 | 真实组件+真池：meta.size 缺失但真实 Blob 超限→拒/不保留；同时另一合法 detail 获得租约；lite 预算透传 | acquire 参数记录、池 stats entries/bytes、lease 成功/拒绝、Object URL 创建/撤销，组件可读提示和重试入口 |
| R3 源摘要不阻塞事件循环 | S `attachment_content` async 内同步 `content_sha256`，每 GET/verify 全量读；文件随后 FileResponse 再读 | 后端真实 AsyncClient/等价并发 ASGI：受控慢摘要 hook，心跳/轻响应延迟、并发 GET/verify、排队上限/取消/失败/变化→空保守 | 事件循环心跳 p50/p95/max stall，摘要 worker 峰值并发≤2，排队/拒绝/取消后槽位计数，digest 次数、读取字节量（摘要读取与响应读取分开） |
| R4 连接范围重置与 401/403 顺序 | S 无 `qio:backend-connection-reset` 监听；pool 只对 known 附件逐条发整板事件、空池不发；scope reset 与终态顺序导致新 scope 无法重新阻塞或旧 scope 写回 | render/组件：真实 `fetchAttachmentImageSource` + `resetBackend()` + 真池；scope 无条目/仅缩略图时重置仍单资源事件；401/403 先 reset 再抛，两 scope 均阻塞；显式 retry 只解除该附件 | 网络 fetch 事件序列（url/header/status/abort）、backend generation 前/后、pool scope 事件条数与 target、两个 scope acquire 错误、未授权请求字节数、重试后只该附件恢复 |
| R5 历史副本真实摘要 | S 副本用登记 `sha256`，同 identity 下等长同 mtime 篡改不换 token；登记 sha 不能替代实际摘要 | 后端真实/legacy copy：open→写→恢复 mtime/同路径替换/登记 sha 与实际不一致→token 变；源引用与副本同内容同身份事实 token 一致；verify changed 不返回旧 token | 独立计算实际文件 sha256，与 token 分量或要求行为比对；断言实际摘要调用/读取量，阻止“只用 mtime”恒绿 |

## 3. 测量口径（独立于生产 stats，不能混淆计数）
1. **网络层（Playwright，浏览器进程外）**：在独立后端端口的 `response` 和 `requestfailed` 事件统计，而非应用 pool.stats。对 `/api/attachments/{id}/content`：完整 GET = 无 `verify` 且 status 200；verify = `verify=1` 且（200/4xx，独立计数）；metadata `GET /api/attachments/{id}` 单列。读取字节数：完整 GET 的 `Content-Length` 之和并抽检实际下载字节==Content-Length（不把 verify JSON 长度算成内容读取）；verify 只计 JSON 体积。请求数分发起/200/4xx/abort，保留 abort/failed URL 明细（S probe 只有汇总，修本轮补）。
2. **版本匹配**：每次样本写 `frontendSha/frontendDistDigest/backendSha/backendProcessGeneration/fixtureDigest`。数据行必须带这四元组；B 行只允许 dist-B + backend-B，T 行只允许 dist-T + backend-T。共用后端数据独立标 `sharedBackend=true` 并禁止用于 R3/R5 达标。首轮样本校验 `distDigest` 未在样本间变化；构建变更需全套重跑。
3. **后端计数**：摘要 hook（位于 D 脚本/受控 backend 测试进程，不写生产代码）在文件摘要边界计数：每次启动、正在执行峰值/排队峰值、取消后仍执行数、实际读取字节/调用、失败、是否在事件循环线程（thread id）。只有完成并验证的摘要才能计入 version 采用数。读取量 = 摘要读取字节 + HTTP 响应发送字节，二者分开报。请求处理服务端计时与客户端 RTT 分开；不以日志时间替代。
4. **计时**：只作中位数/全量点方向性描述；单次慢摘要 hook 固定时延只证明隔离而非算法更快。保留每点，不报告显著性/百分比加速；warmup 不计正式中位数。
5. **内存**：JS heap/DOM/blob 绑定与 OS RSS/私有字节分开；不把进程和浏览器内存相加当应用独占。

## 4. Windows 轻量执行方案（建议 Lead 串行；D 不运行）
- 工具/预算：Windows x64 PowerShell；不装依赖、不启动 cargo/Tauri 构建、不跑长时限耐力。复用现有 A1 夹具和探针：`docs/performance/phase4a1-data/scripts/phase4a1_probe.py` 的场景/事件采集、`phase4a1_summarize.py` 的字段校验与紧凑化、`backend/tests/test_phase4a1_image_content_version.py` 的真实 fixture/Temp SQLite/legacy copy 构造方式；新脚本只做旧资产缺口（见 §5）的薄适配，不重造浏览器/夹具。
- 轻量套件分 3 条独立命令，每条 Lead 串行并在日志记版本/退出码：
  1. 前端定向（工作目录 `D:\DeepSeek harness\qio-p4a1-fix\frontend`）：`npx vitest run src/interactive/render/__tests__/phase4a1-fix-independent.test.ts src/components/interactive/__tests__/phase4a1-fix-independent-style.test.ts --maxWorkers=2`。只含 D 独立测试；不把实现者测试作为验收的前置。
  2. 后端定向（工作目录 `...\qio-p4a1-fix\backend`）：`uv run --frozen pytest tests/test_phase4a1_fix_independent.py -v --tb=short -p no:warnings`（不要用 xdist/并行，断言中延迟和 worker 观测需要串行独占）。仅用预算内的小载荷与受控 hook，不存在高强度文件扫描。
  3. 原始证据重算（只读 JSON、非浏览器、非测试）：使用本目录新增的 `phase4a1_fix_audit.py`，先对既有 raw/历史数据验证输入形状，再对修复后新 raw（必须带统一 raw event 数组、每样本 backendIdentity）重算网络次数与 bytes、窗口去重、身份配对。建议 `python docs/performance/phase4a1-fix-data/scripts/phase4a1_fix_audit.py --raw <ignored-run-directory>/raw.json --out <ignored-run-directory>/independent-audit.json --expect-backend t --require-backend-identity`。脚本不启动浏览器/后端，不从 summary 直接信 valid/次数；如果 raw 只有摘要而没有原始事件，报告必须写 unverified，不能当达标。
  4. 只有 Lead 明确资源预算足够、且实现后的真实浏览器补采需要时，才运行既有 probe 的单个最小样本（A/B/C/D 既有夹具已有约 2.4 MB 图片，不重建大流量套件）；此前由 D 独立审计原始结果。
- 产物：脚本/矩阵/README 在 `docs/performance/phase4a1-fix-data/scripts`；运行结果写仓库外忽略目录（如 Lead 的 QIO_Phase4A1_Fix_Acceptance），Lead 事后脱敏挑选写 `docs/performance/phase4a1-fix-data/*.json`，不写 token、cookie、绝对临时路径。

## 5. 复用现有探针的缺口（最小增量，由 Lead 决定是否落脚本）
| 已有资产 | 可复用 | 修复轮必须补的独立观察 |
| --- | --- | --- |
| phase4a1_probe.py 网络事件/A/B/C/D | 同一后端端口过滤、Content-Length、场景 | ① raw 保存 requestfailed URL/kind/阶段；② 每样本锁定前后端与 dist SHA；③ B/T 各自后端进程（若对照）；④ R1 终态重试、R4 scope 重置/失效事件的无隐藏读；⑤ R2 超限不保留/合法消费者（可在前端定向验证，不强塞浏览器） |
| phase4a1_summarize.py 紧凑化 | raw 重算、warmup/正式分离 | 从 raw 独立重算计数/字节，拒绝把 valid=true 当性能通过；D 复核负责，不依赖实现者报告 |
| 现有后端测试 fixture | Real SQLite/legacy copy/PNG小载荷 | 大文件（8MiB 真实内容夹具由脚本流式合成，不提交二进制）与受控慢摘要 hook；记录 worker 并发/读取字节/取消；新后端与旧后端分别跑 |

## 6. 裁决请求（Lead 最小选择）
- Q1：本轮速度数据是否只需 T-T 一组并与历史 B（旧构建/共新后端）作定性对比？若需配对 p50/p95，请确定是否分配时间用于 B-B/T-T 独立后端+构建。我的建议：先 T-T 正确性验收，另单列历史对照，不混口径。
- Q2：后端摘要受控 hook 由 D 测试通过 monkeypatch 现有 `content_sha256` 边界/未来内部摘要函数实现；实现者若迁移到新模块内私有函数导致 hook 失效，Lead 裁决要求兼容测试边界或由 C 提供可注入的纯文件摘要边界（不暴露生产可配置延迟）。RED 断言用真实行为不锁死特定私有名；Phase 2 若 API 变了由 Lead 协调。
- Q3：R1 的显式重试是“用户点击组件的封面/详情/重试入口”，还是额外要求自动重绘 Lite 无需任何重绘触发？冻结契约 25：pool.subscribeRecovered 仅 retryAttachment 实际移墓碑广播，BoardCanvas → clearBlockedAttachment 只该附件；不要求自动网络验证只该附件是否下一次画才 reacquire。请 Lead 确认不要求 retry 瞬间立即发新读（可由既有重绘调度触发）；若要求立即，需增行为断言。
- Q4：R3 入口排队上限：是全局跨两槽、每路由？契约建议并发上限 2、有界排队且取消不漏槽。现 D 的 R3 独立测试断言实际摘要线程非事件循环、事件循环可醒来/持续 tick、观测并发峰值 ≤2；未断言固定排队阈值或取消后槽位计数，请 C/Lead 用各自运行时测试补齐并给固定上限。若 Lead 要固定上限用于容量验收请给出数值。

## 7. 独立执行状态（Phase 1；由 Lead 串行运行）
- D 只写测试/脚本/方案读文件；没有运行 vitest/pytest/vue-tsc/build/浏览器/uvicorn/CI，也没有生产改动。
- Lead 的基线首轮（仅记录，不是 D 自行执行）：render 独立 10 tests → 9 failed / 1 passed，明确 RED 于 subscribeRecovered、resetBoardResources 未实现，失效事件缺 target 与空池/墓碑通知，ThumbnailSourceRequest.sizeLimitBytes undefined；R2 共享读取独立判限那条是预期 GREEN 回归守卫（verify 池现有核心仍有效）。
- 组件真实 BoardCanvas 独立旧稿的第一次运行仅见 waitFor 超时，D 审查后已重写为不抛超时的 `waitFor` 布尔观察 + 明确断言，并修复物理画布 drawImage 为 canvas 缩放后的对象观察与 409 审批 JSON 形状；旧的“超时”不作为行为 RED 证据，须由 Lead 重跑新稿记录实际断言失败。
- 后端独立 11 tests：Lead 基线 1 次 collection 因测试自身语法错，修正后 12 节点 4 failed/8 passed；R5 实际摘要两条为真 RED（篡改同 stat token 未变、登记 sha 变更改变 token），R3 两条旧稿失败为断言装置（快源缓存/同步假设）不可算实现 RED，已重写为 worker 线程身份 + 事件循环醒来/持有窗观察；其他授权/401/CORS/缺失源与源替换行为是回归/既有能力 GREEN，不能把它们笼统列 RED。
- 以上 Lead 日志原件在 `_lead-fix-evidence`；新稿重跑与最终 RED/GREEN 数由 Lead 给予。此文档是方案草案，不含验收通过或任何实测性能数字。
