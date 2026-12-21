# Phase 4A3 轻量收尾更正记录（R1–R4）

本轮在既有分支 `perf/qio-038-phase4a3` 进行单智能体工具/文档修正，没有生产代码、正式测试、依赖或配置修改。收尾前完整 SHA：`f339ef2cd65b7fab2904625aebd59e83a0b62ffc`；受测生产基线：`5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`（固定 A1，未重建）。**本轮不重新运行 S0–S4 完整实验、A1/A2 对比或 S5；不恢复/实施 A2、B1、B2、B3。**

## R1｜请求完成时间记录错误与历史数据复算

**根因与修正。** `scripts/opening_probe.js` 的 `markOnce` 原只接收 3 个参数，T2/T3 递增时传入的第 4 个时间戳被丢弃，`addMark` 使用当前 rAF 的 `now()`。修正为 `markOnce(name, detail, source, at)`，仅在 `typeof at === "number" && Number.isFinite(at)` 时使用显式值（`0` 合法），否则取 `now()`；`autoFired` 保护保留。T2 使用目标请求的原始发起 `rec.t0`（或由已观察阶段 boardId 推导的同一 `firstTargetReq.t0`）；T3 使用 T2 同一 `requestId` 的同一目标请求 `tDone`；无在途默认板混入。探针版本 `4a3-opening-2`，原始快照 schema `qio-a3-opening-probe/2`。

**历史证据不变。** `data/S0/r*/opening.json`、`S1`、`S2`、`S3` 共 10 份 original raw 字节未改；原 `round.json` 的旧 marks 和 `results-summary.json` 的 `T2/T3` 仍保留为历史探针“发现时刻”，不可当请求耗时。用 `scripts/closeout_r1_recompute.py` 逐轮自原始 `requests[].t0/tDone`、同一 `T0` 与 T4 重算；逐项核对请求 ID、boardId、处于 pending/完成、同一请求。每轮证据见 `data/closeout/r1-opening-recompute.json`。

| 场景 | 旧误报 T2mark→T3mark（逐轮 ms；中位） | 真实请求 tDone−t0（逐轮；中位） | 修正 T3 = tDone−T0（逐轮；中位） | 请求完成→T4 画布挂载（逐轮；中位，待归因） |
|---|---:|---:|---:|---:|
| S0 | 48.3 / 66.0；57.15 | 7.5 / 6.6；**7.05** | 480.4 / 399.6；**440.0** | 40.9 / 59.4；**50.15** |
| S1 | 248.2 / 243.1 / 218.9；243.1 | 7.7 / 8.3 / 7.5；**7.7** | 438.8 / 476.6 / 572.0；**476.6** | 240.6 / 234.9 / 211.5；**234.9** |
| S2 | 255.1 / 297.4 / 231.9；255.1 | 12.2 / 17.0 / 12.1；**12.2** | 473.9 / 581.2 / 499.1；**499.1** | 242.9 / 280.5 / 219.9；**242.9** |
| S3 | 190.1 / 144.2；167.15 | 22.0 / 12.5；**17.25** | 506.6 / 514.3；**510.45** | 168.3 / 131.7；**150.0** |

独立验收表 S3 请求中位 17.25 复现；S0–S3 原场景逐轮如上。原 T3 mark 是更晚 rAF 抓取 T4 的时刻，其延迟 S0–S3 中位分别 50.15 / 234.9 / 242.9 / 149.9 ms，计入请求耗时就是不成立。**请求完成后至首次采样到画布挂载的 234.9/242.9 ms 仅标为待归因**，不得命名为 Vue 渲染、后端耗时或可消除损失。历史窗口中主动解码测量也有调用风险（R2），所以不能拿该段推定任何单一根因。**目标请求读取速度当前未显示几百毫秒级问题：4 场景逐轮为 6.6–22.0 ms。** 不将 tDone 归为后端 CPU 独占；它是同一浏览器时钟内从发起到正文消费完成的观察值，包含本地后端/序列化/HTTP/浏览器解析，本次未作逐项拆分。

**验证。** 轻量 Node `vm` 假 DOM/fetch/Promise 测试 `scripts/closeout_opening_probe_sim_test.js`：原始 f0 版本在 T3 应等于真实 tDone 的断言失败（如 76 vs 73）；修正版通过 T2 请求发起时刻、T3 同一请求原始 tDone、相同 ID/boardId、显式时间戳 0、`markOnce` 重复保护、其他调用未传错误时间戳的静态检查。无新浏览器后端实测用于 R1 验证；历史数据独立复算。探针对正式测量日志仍保留原始，无重写。

## R2｜图片解码观测风险及正式/诊断分离

**根因与修正。** `decodedStateFor(img, touch)` 在 `complete && natural* > 0` 即按 rAF 重复调用 `img.decode()`，pending 状态没有单元素在途去重；这是测量工具的主动调用。修正：正式默认 `diagnosticDecode:false`，T7/T8 只用 `isImagePassivelyReady`（connected、complete、naturalWidth/Height 正、渲染 rect 两维正）叠加卡片/视图正面积交叉、样式可见、detail-ready、隐藏/inert／透明/占位与错误图排除，3 个稳定 rAF；**不再在该路径调用 `decode()`、`createImageBitmap()`、drawImage 或读完整像素**。T7/T8 定义为“图片加载完成并满足被动可见条件”，不证明浏览器最终解码、光栅化、合成或屏幕呈现完成。

主动解码仅在 `diagnosticDecode:true` 独立诊断中：`getDecodeState` 以 WeakMap 保存 `{src,state,promise,superseded}`；同一元素同一来源 pending 或已结算都只发起一次；更换元素或来源创建新条目、标记旧条目，且以 `decodeStates.get(img) === entry && entry.src === src` 拒绝旧 Promise 迟到改写新状态。同步抛异常/非 Promise/拒绝均有终态；`reset` 清除旧条目，普通配置不继承诊断开关。诊断在 R4 同一打开页面的正式 raw 冻结后独立 reset/start；正式 T7/T8 前置为 0 次主动解码，诊断阶段同一 S1 页观察到 8 次主动调用、8 个条目、Promise ready，约 0.64 s 仍为 8；**诊断不对应任何正式 T0–T9 或 T6 性能值**。

**历史 T7/T8 保留与限制。** `data/S1`、`S2` 历史每轮 `resource-M2-first-prompt.json` 等探针计数（S1 22/20/26；S2 22/22/16）包含包装器记录到的全部原生 `decode()`，既可能有生产调用（mock 中的调用者不能直接归为生产卡封面），也包含测量器反复调用。真实浏览器可能合并相同解码工作，**不能将全部次数归因生产、也不能将其回推为等量完整解码或用户损失**。旧 T7/T8 是主动观测时的历史结果，不能与新被动判据直接混算或宣称提升；旧历史统计仅作为经 R1/R2 限定后的参考。

**验证。** `scripts/closeout_opening_probe_sim_test.js` 的轻量模拟：正式零调用 decode/createImageBitmap 且正确排除断开、complete=false、naturalWidth/Height=0、零渲染 rect、display:none/visibility:hidden/opacity:0、屏外／卡外、错误或缺失目标附件身份；诊断同元素同来源连续检查 1 次、换来源允许每来源 1 次、旧成功/拒绝不污染新条目、同步抛异常仅一次尝试不循环。实际浏览器共用 R4 场景：有效最终选择原始 T7/T8 `activeDecode=false`、0 次主动解码；冻结后同页诊断见 8 个条目/8 次调用，但 UA 可合并 native 工作，不能当作每帧乘数或完整解码工作量测量。

## R3｜资源监控从建议到执行器真正暂停/退出

**实现。** 新增 `scripts/resource_guard.py`（`ResourceGuard`/`GuardedPage`），在 `scripts/resource_monitor.py` 现有 `MonitorThread` 加 `on_sample` 回调（不启动第二监控线程，参数采样默认 0.4 s）；将 `scripts/phase4a3_run.py` 在启动前准入、每轮轮阶段留有一个守卫、自有 MonitorThread 回调直通状态；`scripts/phase4a3_runner_core.py` 和 `scripts/phase4a3_actions.py` 的等待/输入循环按检查点读取同一状态并抛 `ResourceLimitAbort`。没有通过负载制造来完成实测验收。

- **启动前：** 默认可用内存下限 6 GiB 再加 3 GiB 启动预留（共 9 GiB）；3 个连续健康采样才准入；整机 CPU 连续 5 次 >80% 阻止，内存不足即阻止；资源冲突时用跨进程租约阻止第二高资源轮，未满足不启动/不准备夹具；失败写独立 `invalid-resource-limit/.../round.json`，`valid:false`，不进正常 `r*`。正常前检查通过后租约保留到轮结束，恢复重新取得租约，未关闭的自有资源阻止恢复。
- **轮中：** `before_round` 准入后对现有监控各 raw sample 计算，内存连续 3 次低于 6 GiB、整机 CPU 连续 5 次 >80%、own进程 working-set 合计即时超本轮 3 GiB 硬上限或总物理 25%、任务 CPU 连续 5 次超整机 25% 等真资源/owned 硬条件触发；一次波动或仅采样迟到不停止。前两项要连续，后两项真超限无需等整轮结束。**纯采样迟到只作 `lagAdvisories`，不单独作为真实资源超限 / 中止条件。** 每次 `GuardedPage.wait_for_timeout/evaluate/wait_for_function`、ready 轮询切片及手势循环检查最新 latch，触发后抛错停止该轮于最近动作/安全边界并释放指针；不会等待整轮完成再读 abort 文件。
- **恢复/隔离：** `shutdown_owned_processes` 仅关闭并回收本轮登记进程身份/后代（page/context/browser、自有后端、驱动、监控），PID 与创建时间联合核对，其他用户 Chrome 等不按名称终止；不纳入未登记应用的所有进程。已中止尝试搬到 `data/closeout/invalid-resource-limit/...`，写 `INVALID_RESOURCE_LIMIT` 与 `sampleValid:false`，不进入正常打开/T6统计。恢复连续 3 健康且低于阈值，最多等 30 s（76 次采样）且只允许一次对必要受影响的尝试；失败标 `UNVERIFIED`，不无限等待/反复开。主机内存/CPU 资源结果同时保留原始 `monitor.jsonl`/summary 与 `resource-guard.json`；未生产压力测试。

**模拟验证。** `scripts/closeout_resource_guard_sim_test.py` 12 项 tests passed：正常、低内存/预留前阻止、单次低/高波动不误中止、持续内存/整机 CPU/任务 CPU/owned RSS 确实中止、恢复连续健康、有限重试/超时 UNVERIFIED、INVALID 隔离不进入统计、清理仅登记自有进程且保留未登记无关进程、现有单 MonitorThread 回调 wiring、runner 启动前阻止不调用重负载launcher、纯迟到诊断不误报。小规模真实回调试验（仅运行已有 MonitorThread 2.4 s 左右 3 个样本并正常停止）证明 on_sample 回调实际接 ResourceGuard；不是性能样本。

**历史问题披露。** 旧监控的建议 `recommend_halt:true` 只写 `monitor-abort.json`，旧执行器没有在等待中自动读取/停止；因此旧 S0r1、S1 三轮、S2r1/r2、S4 的 `available_memory_below_minimum` 等硬建议不是实际已执行的中止。历史可用内存低于 6 GiB 的 hard flag 样本比例须保留：S0/r1 44/44、S1/r1 99/108、S1/r3 96/111、S2/r1 198/216、S4 215/343；旧 summary 的 `hard_exceedance_count` 是每类 episode 首次触发计数，不能当低于下限的次数。历史受超限影响的样本没有 R3 当前标记机制，**只能在更正文档中追溯标为资源受限观察、可信度受限，不能声称当时执行器已隔离/恢复或本轮改写历史 raw**。该违规没有因新守卫而抹去，6 GiB 原则未严格维持问题当时依然存在；旧 raw 保留适用于历史。

R4 试测实情：早期以单次/连续采样迟到触发 4 个 `INVALID_RESOURCE_LIMIT`（平移 2 次、选择 2 次），这些是新增守卫过宽的规则造成的假中止而非实际内存/CPU不足（可用内存仍约 9.6 GiB以上、整机 CPU 峰值不超过 52%）。仅迟到诊断不停止；这 4 个失效记录原样留在 `data/closeout/invalid-resource-limit/` 不纳入统计。也有 6 次观测驱动自身错误（字段读取、DOM 选择器、诊断后处理等，`invalid-tooling-attempts`）和 1 轮仅有可用原始但包装元数据错误的被动观察（同样不进普通正常 stats，原始内容仅作审计复算）；它们不是成功样本也不是生产错误。已严格在最终轮结束后确认无遗留本轮受控服务。

## R4｜真实可操作时间 T6，与 B2 重新判断

<a id="t6pan"></a>

### T6Pan 单独补测（2026-12-21，Linux，S1 一次）

在 A1 源码 `5996e4a4` 的 Linux 构建上，**进入互动板后 1,517.8 ms 已观察到平移**。这一轮的首次位移发生在首张图片达到 T7 后 221.3 ms，比 8 张图片连续 3 帧满足加载及可见条件的 T8 早 705.8 ms。只能确认这一次的可操作时间上界。没有测出理论最早时刻，也不能推断 Windows 桌面表现。原 Windows 轮次的平移仍未验证，不与选择轮合并，不调整 B1、B2 的优先级。

| 同页事件 | 页面时钟 ms | 相对 T0 ms |
|---|---:|---:|
| 进入互动板 T0 | 2847.1 | 0.0 |
| 可信左键按下 T6Input | 4262.8 | 1415.7 |
| 首次按住移动 | 4337.4 | 1490.3 |
| 首次确认向右移动 5 px，T6Pan | 4364.9 | 1517.8 |
| 图片满足 T8 | 5070.7 | 2223.6 |
| 完成 40 px 位移 | 5147.5 | 2300.4 |
| 初始化稳定 T9 | 5462.6 | 2615.5 |
| 复查位置仍为 40 px | 6021.9 | 3174.8 |
| 反向拖动后回到原点 | 6609.9 | 3762.8 |

按下到首次位移为 102.1 ms，其中等待第一次移动输入占 74.6 ms，移动输入到观察到变换用时 27.5 ms。计时包含驱动调度和观察开销。T8 落在拖动期间，不能当作静置首开数据。正式探针主动解码 0 次，未运行额外解码诊断。

**修正方法。** `BoardCanvas.vue` 的世界层 `.board-surface` 按设计宽高为零。改由目标话题与板面的可用视口、可解析的世界层变换和空白点命中决定准入。按下位置 (1436, 548) 命中视口。仅在可信左键按下并右移后记录首次同方向变换。保持检查改用松开后的终点，稳定后再等至少 400 ms 复查。重新命中空白区后以真实反向拖动复位。全程纵向偏移为零、缩放为 1。

**环境及资源。** Linux x86_64、无头 Chromium 158.0.8127.0、1656×1026、DPR 1、板面 1600×900。复用已有依赖，重建 A1 前端。真实隔离后端配本地模拟服务。S1 共 25 卡，生成器 seed 4310，仅重建所用的 10 张图片，合计 27,819,969 字节，历史对应 27,856,414 字节，文件哈希均不同。启动准备中先后遇到系统凭据库不可用、浏览器启动器缺失二进制，均未打开页面。使用进程内 MemoryKeyring 保存模拟凭据，改用已安装的 Chromium 包。一次准入因可用内存低于 9 GiB 被阻止，恢复并重新通过准入后仅打开一个测试页一次。进程限制在 9 个逻辑核中的 2 个。16 次采样中，受测进程组 RSS 合计峰值 0.926 GiB，测量进程另计约 38 MiB，系统可用内存最低 8.49 GiB，受测组占整机 CPU 峰值 21.12%。未触发运行中止。

**复核材料。** [原始打开记录](data/t6pan/opening.json)与[输入、变换和资源摘录](data/t6pan/pan.json)独立保存。离线检查使用 `python -B scripts/closeout_t6pan_sim_test.py`。实测入口为 `scripts/closeout_r4_t6_lean.py --round 2`，传入独立的 dist、src、run-dir、result-dir，可通过 `QIO_A3_CHROME` 和 `QIO_A3_BACKEND_PYTHON` 指定环境。原始 Windows 记录均未改动。

### 原 Windows 轮次（历史记录）

**补测复用/限制。** 既有冻结 `dist-B-5996e4a4`（429 files/20,155,181 bytes）、固定 A1 `backend/src`、S1 布局 25卡（10图/10文字/5普通文件）、首屏 8 目标附件、1656×1026 CSS视口、DPR1、隔离真实uvicorn+headless Chromium；没有重启完整 S0–S4、A1/A2 或 S5，也没有新建大型夹具设计。原历史临时运行目录已不在原路径；用已提交单一确定性 `phase4a3_fixtures.py`（seed 4310、3200×2400 quality86）在工作库外重建 20 张；**20/20 与原 `data/S1/uploads-progress.json` 的 sha256+字节数相同**（非引用旧接受输出或硬编码新性能）。最终有效普通统计只有 1 轮 `S1/r3`（选择），每轮均使用新隔离服务/数据。原理由计划是三轮（被动首开/最早平移/最早选择）；资源守卫观察与工具错误轮的记录全保留，**T6Pan/R4 真实平移 UNVERIFIED**。未对 S2–S4 重新执行。

**新增数据（同一浏览器 performance.now；milliseconds from T0；各列不是同一轮，不直接平均或做差成新指标）**

| 轮/用途 | T2 | T3（同请求正文完成） | T4 | T5 | T7被动 | T8被动 | T8−T4 |
|---|---:|---:|---:|---:|---:|---:|---:|
| S1/r1 被动正式测量原始（audit-only raw，包装工具错误、不进入正常统计） | 315.5 | 325.0 | 607.5 | 608.8 | 609.2 | 851.9 | 244.4 |
| S1/r3 最早真实选择（唯一普通统计中 VALID_RESOURCE_GUARD_OK） | 341.2 | 350.8 | 669.1 | 670.3 | 670.6 | 826.0 | 156.9 |

- 被动 r1：原始只读 `opening.json` 的 `measurementMode=formal-passive-load-and-visibility`、`diagnosticDecode:{enabled:false,calls:0,entries:[]}`，8/8 目标状态 `ready`、T7/T8 `activeDecode=false`、T8 稳定3帧。T2→t0匹配同一 target state 请求；`tDone−t0=9.5 ms`、`T3=325.0`、`T7/T8` 都是“加载/可见条件”，不是精确呈现。r1 `round.json` 原件因工具读取局部变量失败为 `INVALID_OTHER_ERROR`，不能当正常有效性通过；在原状下保留可读原始并复算，未抹去错误改变分类，不将其数字冒充 S1 修正后的正式有效中位。无执行后置 diagnostic-decode 的完整成功文件，该诊断 r1 UNVERIFIED。
- **有效选择 S1/r3：** `T0=3004.8 ms`、T1=175.0、T2=341.2、T3=350.8、T4=669.1、T5=670.3、T7=670.6、T8=826.0、T9=1112.7（相对T0）。同 target state 请求 `tDone−t0=9.6`；T4−请求完成 `318.3` ms仍待归因。`T6Input=3638.2 ms`（页面捕获到 `isTrusted:true` pointerdown；CDP `Input.dispatchMouseEvent mousePressed` 真实浏览器输入）、`T6Select=3670.3 ms`（Native DOM MutationObserver 首次看到目标 `s1-text-01` 的 `.selected` 集合 `[]→['s1-text-01']`）；T6Select−T0=**665.5 ms**；T6Select−T6Input=**32.1 ms**；T7−T6Select=**5.1 ms**；T8−T6Select=**160.5 ms**。实际点击前只读 DOM hit-test 是 owned text paragraph，visible/card positive；输入后 T5 中目标存在、初始化后 500 ms 再次确认 selected 仍为 `s1-text-01`，无 editing 卡、pageErrors=[]。没有编辑正文/提交板面。选择状态已确认早于 T7/T8 被动条件；可信 `pointerdown` 到 mutation 的实际证据说明在约665.5 ms时真实选择已生效；**不能把该实测时间当天生理论最小可操作时间，也不能说完整 press/release/click 在T8前已完成**（在 T9 附近观察到该轮 mouseup/click 事件滞后）。结果证明存在一条在 T8 前成功的真实输入路径，不是全体用户或所有操作类型都可更早的证明。
- **T6Pan 无已验证轮次：** 历史有 T8后平移/选中成功；首次与后续真实平移尝试未产生可核验证据（受前置准入/观测驱动错误及临时错误中止规则影响；没有成功平移样本）；最终不给数值，T6Pan−T0/T6Pan−T6Input/T8−T6Pan 均 `UNVERIFIED`。没有 API内部状态/CSS 改写假平移；不把未成功尝试写成有效交互。
- 有效 r3 的冻结后主动诊断：正式 raw sha256（pretty file）`87f61e0c7368e959be2fc84dcb08b3d2cdc8198b2df77dd85ba295efadc621a1`，`diagnostic-decode.json` 记录 8 次调用 / 8 条目 ready、无 superseded、无 formal metrics混算；导出字符串 hash 与诊断核对一致（pretty文件hash不同仅格式化）。冻结前 formal active decode=0；因此不声称单纯测到精确 decode/raster，不声称被动 T7/T8准确等浏览器最终呈现。
- 其他信息：R4 最终有效轮的 S1/r3 `/api/interactive/boards/board_default/state` raw `t0=3246.5, tDone=3268.7`，目标 state `t0=3346.0, tDone=3355.6`；默认板前置的历史独立复算见下表。均非 S0–S4历史原始数据的改写。

**B2 重新判断。** 当前仅凭修正后的 target state 读取 6.6–22.0 ms，不能把 200–300 ms 说是读取问题；以 B2 `预期收益 0.12–0.33s/10%–30%` 删除，不再作为收益报价。默认板前置全链历史 S0–S3 中位约 70–76 ms（6个 default=board GET 求完整 issue→done，不是可节省值）；更早 T1→T2 是 149.5–161.8 ms，含实际 scheduler/建模/列表/目标解析，不全是默认板成本。可用 R4 原始大量前置从 T1 到 T2 响应/页面的好几段为未归因，任一改善上限不可直接推出。默认打开环节对当前目标板等待虽存在确定业务条件：当前话题身份在截获 click/路由进入时尚未由实时 `subscribeTopicSession` 确认（onMounted A1源码 `store.load().then(... subscribeTopicSession())`），默认板读取还可能承担首次加载的界面与保存上下文初始化；是否每一项都必需或可延后尚未证实。卡片 T5 是可见；**真实操作最早证实由选择在665.5 ms可用，早于T7（5.1ms）和T8（160.5ms），但不能排除图片完成前更早（同轮尚未发其它输入失败探测）**；图片不阻塞至少这个文字选择在被动全部8张条件达到之前成功。默认板/请求完成到画布等待来源未确定，不归因 Vue/raw/可消除。**B1仍 P1候选、B2降为 RESEARCH（证据不足以立项开发，也不优先）/不实施，B3维持 RESEARCH，B4只记录待归因；完整A2继续停止，简化A2继续暂缓**。

**B2 前置实际占时（原始 10份 S0–S3，逐轮见 `data/closeout/r4-closeout-recompute.json::historicalContext.preTargetDefaultPrefix`）**

| 场景 | T1→T2 span（ms 中位） | T1到默认板state发出（ms中位） | 默认板6项全链（issue→executions done，ms中位） | T1→T2 的其余未拆分跨度 |
|---|---:|---:|---:|---:|
| S0 | 149.5 | 60.15 | 69.7 | 包含调度等待、topic解析及list；不可逐项视为可省 |
| S1 | 159.8 | 66.9 | 71.0 | 同上 |
| S2 | 150.1 | 62.3 | 70.1 | 同上 |
| S3 | 161.8 | 65.35 | 75.7 | 同上 |

## 本轮交付与验证索引

- 更正后的文档：`REPORT.md`、`opening-performance.md`、`resource-lifecycle.md`、`phase4b-recommendations.md`、`independent-review.md`（仅追加本轮单智能体修订说明，非冒充独立复核）；`results-summary.json` 保留原始历史上报字段，追加 `closeoutCorrections` 指向修正复算。`docs/status.md` 同步更正受影响总结。
- 原始 new R4 raw 且不可变：`data/closeout/S1/r3/opening.json`（唯一正常统计有效轮 r3）与 `data/closeout/invalid-tooling-attempts/r1-passive-post-measure-driver-error/opening.json`（仅审计待归因）；它们没有与旧数据混淆。复算：`data/closeout/r1-opening-recompute.json`、`data/closeout/r4-closeout-recompute.json`；脚本 `closeout_r1_recompute.py`、`closeout_recompute_r4.py`、`closeout_r4_t6_lean.py`（正式运行的原试测 `closeout_r4_s1_t6.py` 保留，不把多轮尝试充当三轮统计）。
- 本轮有效定向验证：opening probe 模拟 Node 测试 1组（旧版失败、修正后通过）、guard Python tests 12 passed、真实 MonitorThread 回调短自检（3采样）1 次、历史 R1/R4 只读复算脚本执行、一组轻量 S1 真实浏览器/后端调试探测（仅最终 `S1/r3` 通过正常资源有效统计；**没有新的有效平移/完整3轮统计**）。无全量测试、无CI、无构建/安装包、无生产修改。未验证 Windows桌面Tauri/WebView2、精确浏览器最终解码/光栅/合成/显示、R4 T6Pan、S2 新被动中位、所有跨用户硬件延迟。
