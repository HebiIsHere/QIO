# 内存、CPU 与图片资源生命周期（4A3 方向三）

> **收尾修订入口**：[closeout-corrections.md](closeout-corrections.md) R2/R3 说明旧主动解码干扰及旧监控只建议不实际停止。新 S1 选择实测 T6=665.5 ms（T6Pan UNVERIFIED），新正式被动判据不引旧 decode() 结果；下段旧历史数和新 R4 资源单列，不将采样迟到当真实门限。

测量在 A1 固定 5996e4a4；Chrome 159 headless Playwright + 隔离真实 A1 uvicorn。资源数据来自正式每轮 data/*/resource-*.json、data/*/monitor.jsonl/monitor-summary.json、data/S4 三轮同进程同文档；探针 scripts/resource_probe.js、resource_monitor.py。**RSS 是 owned 进程工作集求和，不是独占物理内存；理论解码字节按 w×h×4 只是理论。**

## 1. 静态路径与资源语义（A1 源码）

- **板级原图资源池** boardImageResourcePool.ts：键 boardId+accessScope+attachmentId，不含 token/cardId/几何；64 MiB 预算、128 条 LRU，只淘汰无引用条目；fresh 窗口 300 ms 内直接复用，过期先 verify=1 确认权限与内容版本，unchanged 才复用；changed 广播且消费者重取；终态 401/403/404/409(pending)写阻塞墓碑，仅显式 retry 重试；瞬时错误可恢复；dispose 中止在途/拒绝 waiter/丢弃迟到结果。池持有源图片 Blob（缓存源字节）；每个消费者 acquire 得租约（活跃引用）；每个 CardAttachmentPreview 组件持有自己的 Object URL（URL.createObjectURL）。
- **普通卡片** CardAttachmentPreview.vue → attachmentPreview.ts 池化 acquire(purpose:'cover')状态机 → 共享池；每消费者自有 URL，卸载/换附件/失效/重试时 revoke + release 恰好一次；可用 HTMLImageElement decode；**普通显示没有用 ImageBitmap**（资源探针 createCalls 只在 Lite 之后出现，约 20次/后关闭）；每卡 Object URL 不计入池缓存预算（池预算仅源Blob）。
- **Lite** BoardLiteLayer.vue：单 canvas 2D，使用 attachmentScheduler.acquireSource 从池借完整原图短租约→解码/绘制→release；**不把原图 Blob 放入 thumbnailCache 缩略池**。本轮资源探针 createImageBitmap 20 次、close 20 次、openEstimate 0（Lite 一次进入/退出），非每次普通卡都创建。缩略图缓存 thumbnailCache.ts 为已有有限缓存（内部淘汰/命中数量不是公开 API，本轮未改生产不导出：**不可从外部可靠读取的条目数/命中率 UNVERIFIED**）。Lite DOM 保留至多 1 个完整 active 卡（选中/交互 pin）与 canvas 轻量层。
- **图片详情** CardInlinePreview.vue image-detail：purpose:'detail', revalidate:true，始终完整原图（A1 能力保留）；本轮正式未打开详情（同 A1 验收历史覆盖），不把它当本轮实测；成本/一致性沿用 A1。
- **显式释放**：BoardCanvas.vue onBeforeUnmount/disposePageRuntime：先退订池失效通知、释放桥、旧 provider 先于旧池 dispose；组件自有URL revoke；租约release；dispose 中止在途请求、拒绝等待者、丢弃迟到结果。因此**退出互动板后池清空**，重进新池、必须重新完整读取（S1 重进/S4 三轮 8 次 22.27MB 即证）。这是正常语义与合法成本，不应视为泄漏。资源池跨板/跨 accessScope 不共享，防止权限/版本串用；这是正确性成本，不删。
- **不可见卡片**：视口裁剪/挂载缓冲第三阶段已交付。S2 首屏 DOM 卡只有 23（可见18 + 缓冲），远区域42张图片不在DOM/池活跃中；首次只读到8张目标图；移到远区域后DOM图20/活跃URL20/Blob53.08MB。因此没有“不可见全板都驻留”；VM 内部不可见 DOM 没调用生产 getter，不能准确数。
- **合法保留 vs 释放**：池缓存为无活跃消费者的总是保持至预算淘汰（若持续存在）；浏览器有自身图像解码、GPU纹理、堆、代码缓存、页面缓存，退出后不保证 RSS 立即回到基线；Object URL revoked 只表示显式 URL 释放，不代表浏览器立刻归还内存；未强制 GC/清池/清系统缓存；我们的探针只计数安装后的原生调用，安装前若已有URL不枚举，但 add_init_script 在页面首次 call 前安装，本轮初始计数为0/恢复合理。普通显示 imageBitmap 不创建,不从理论字节推RSS。

## 2. M0–M10 节点与实测（至少覆盖）

| 节点 | 状态（记录方式） | 实测要点 |
|---|---|---|
| M0 | 对话模式完成启动（每轮/同文档，goto conv 后 350–400 ms 稳定） | S0–S3 每轮为真正新浏览器/页面后的对话 M0；S4 仅第1次启动时 M0；JS 堆：S2三轮 17.13/17.78/17.14 MB、S0 17.71/17.53、S1 17.38…；DOM卡0、活跃URL0、Blob0；S2 owned RSS 约 1076.5/1079.2 MiB；S3约1070.6；S0 未取M0 RSS。**对话模式也不是0资源（浏览器/前端基础）。** |
| M1 | 空白互动板完成初始化（S0） | S0 M1 DOM0、活跃URL0、liCardCount0、JS堆 20.99/20.99 MB；后轻平移（tx/ty 48/32）、空闲1.7–1.8s；M1b heap21.5/21.5；S0无图片成本，故 S0 峰值1.129 GiB是页面/浏览器与布局基础开销，不是图片成本。 |
| M2 | 日常 S1 / 中等 S2 首屏可操作（T8后约 200ms） | S1 DOM23、DOM img cover8、ready8、active URL8、活跃Blob21.24MiB、理论RGBA234.4MiB、decode() 调用20–22次/轮、累计耗时1428–1983ms（异步包装累计，不是关键路径全部）；S2同8图8URL21.24、DOM23、理论234.4；JS堆 S2 14.56/25.61/25.65MB；与M3几乎同（T8 后图片已全ready）。 |
| M3 | 日常/中等 图片全部读完（T8之后，即 M2≈M3） | S1/S2 M3资源计数同M2（未更多图片），heap S1约24.03；S2 14.75/25.78/25.82；达到 T8 时此节点不需再等任何“图片完全显示”。S3 节点名 M4-first-screen-text/M4b-text-complete（纯文字、无图、0URL）。 |
| M4 | 中等 S2 首屏完成（S2 M2；首屏完成时 T8+200ms 快照） | 同 M2，作为 S2 的 M4；S3 的 M4 无图对应。 |
| M5 | 浏览多个区域后（S1/S2/S3 平移到-1180并等可见图ready；S4 同样） | S1 M5 DOM7/图2、active URL2（created10/revoked8）、Blob5.33MiB、理论58.6MiB；S2 M4b-after-region DOM25、图20、active URL20（created28/revoked8）、Blob53.08MiB、理论585.9MiB、heap15.7–16.9MB；S4每轮 M_browse同样20图活跃20；返回后按需保留（S1返回后8图活跃）。文档只对当前视口/邻域驻留DOM/活跃URL，退出全部释放；不存在全部50图/20附件全量驻留。 |
| M6 | 缩小进入Lite（S2缩放至0.29、liCardCount46、DOM1完整卡） | 活跃URL1、Blob2.66MiB、DOM img cover1；ImageBitmap createCalls20/close20 open0（S2 三轮均）；DOM cards1、Canvas1600×900、liCardCount46；JS heap 见 resource-M6（16–26MB区间波动）；S3 Lite 无图 liCardCount46、DOM0图、无ImageBitmap；Lite不是“全部释放”，源池缓存仍在（无活跃条目可保留），活跃消费者仅1完整卡；GPU/VRAM未测。 |
| M7 | 恢复普通显示（缩放回100%、wait_normal后） | 活跃URL8、Blob21.24MiB、DOM img cover8、DOM cards23、轻量liCardCount0、ImageBitmap均关闭 open0；复用原池源，本轮资源采集未显示新整图。S1/S2/S3 M7结构类似（S3无图0图/0URL）。 |
| M8 | 停止操作并等待稳定（套件结束后约0.4s；空闲窗2.6s） | S2 M8-stable DOM23、img8、active URL8、Blob21.24MiB、heap16.65–16.93MB；之后空闲2.6s owned CPU平均约1.4–4.2单核当量、rAF p50 6.9ms（上限144.9Hz）；S3 M8 无图/0URL，heap见results-summary。之后退出释放如M9。 |
| M9 | 退出互动板后（真实点对话模式返回、dom消失后约0.4–0.5s） | S1/S2 M9-after-exit DOM卡0、img0、active URL0、Blob0；累计created=revoked（如S2 r1 51/51）；JS堆17.5–20.1MB；S0 M9 0/0；S4 M9-after-exit-0.5s各轮同0（累计created/revoked 36/36、72/72、108/108）；仍在同文档/进程，未重载。 |
| M10 | 退出并等待资源自然释放后（S1/S2/S3 0.4–2.5s或S4 3.5/7.5s） | S4 第1/2轮约3.5s、第3轮7.5s：active URL0/Blob0/DOM0/images0、created=revoked不变；JS堆18.48/25.76/21.06 MB，非单调下行（浏览器保留/延迟回收）；进程组RSS退出后回落但仍1.4–1.8GiB区间，非独占，无持续单向累积；S1/S2/S3 M10-after-exit-settle 资源在 round.json，active URL0。 |

注：M2/M3/M5 等的往返摘要来自 round.json；完整 URL/decode/DOM 统计来自独立 resource-*.json；S4 三轮节点名 M1/M2/M3-initial/browse/exit 对应 cycle1/2/3（M_in=cycle初始，M_browse=cycle浏览后）。所有原始数据可直接复算。

## 3. 进程级资源（正式实际数值）

- 监控方式：0.4 s 采样，每轮（如 S4 343 样本/140.094 s）；root后端 + 显式 Playwright 浏览器/驱动 PID + 父子关系自动发现后代；owned=该集合且剔除测量 Python（约50–55MiB单列），monitor 自身也单列；每样本记录 system cpu/vm available/swap、owned CPU时间增量/avg/peak、rss/private/uss/pagefile sum、进程数、每个进程的RSS/Private/USS峰值与CPU/IO增量/句柄/线程等；IO读写增量OS计数不等于网络/实际盘IO。
- **最高占用（S4，正式）**：owned RSS峰值 **1.9085 GiB / 2,049,183,744 B**（峰值进程数14）、Private峰值 **1.9734 GiB**、USS峰值 **1.3472 GiB**；owned CPU平均30.279%（单核当量≈1.9%整机），瞬态峰值304.324%（约3.04核）；系统CPU平均35.78%、峰值72.8%、未持续>80%；可用内存最低 **5.0327 GiB**（系统已用其他进程，本轮新增 owned 约2.05 GB <4GiB且<25%物理）；测量自身 Python 峰值RSS 51.5 MiB。S4 `exceedances`：4 个 available_memory_below_min (hard 6GiB默认) + 1 个 heuristic 采样迟到。没有中止测量；见限制。
- **各正式场景中位峰值**：S0 RSS 1.129 GiB/Private1.268/USS0.663；S1 1.612/1.629/1.032；S2 1.633/1.621/1.024；S3 1.135/1.279/0.679；每进程具体峰值（Chrome renderer数百MiB、GPU进程数十MiB、后端python与node驱动等）见monitor-summary.json owned.processes。测量Python峰RSS约50–55MiB全部不计 owned。以上是工作集求和，含共享页重复计入，**不是软件独占物理内存**；CPU%跨16逻辑核，整机平均约33–38%（含其他用户进程），不把owned peak 304%当整机304%。
- **历史监控超限与执行器缺口（按收尾 R3 限定）**：8 个正式轮/组（S0r1、S1三轮、S2r1/r2、S4）出现 available_memory_below_minimum 建议（默认6GiB，hard）；S0r2/S2r3/S3两轮没有该hard样本，全部 13轮/组有 heuristic 采样迟到。**低阈值样本比例**（第一次可读精确度）：S0r1 44/44、S1r1 99/108、S1r2 36/99、S1r3 96/111、S2r1 198/216、S2r2 1/220、S4 215/343；旧 summary `hard_exceedance_count` 是每类 episode 建议次，不等于 below 次数。旧执行器只读取整轮后的摘要，未消费 `monitor-abort.json`，所以这些轮**没有真正自动中止/恢复**，也不是已确认合规；采样低于6GiB不能简化为“仅短时不影响”，旧结果可保留但资源约束可信度受披露。系统整机 CPU历史峰值最高72.8%、未持续>80%和旧owned RSS never>4GiB/25%为原始采样事实，但不能消除低内存门限问题。旧无持续换页/硬缺页证据；有迟到提示仅解释可能调度/监控自饥饿，不能据它推断没有持续资源问题。旧未关闭其他用户任务，GPU加速等未改。**R4收尾** 新 ResourceGuard 将低内存+3GiB启动预留作为准入门槛，期间内存连续3低/整机CPU持续5>80%/owned即时硬上限/长期任务CPU超预算真停止并在安全边界抛ResourceAbort，监控回调与等待轮询实际消费；同callbacks不重复采样。新R4模拟见 closeout-corrections.md R3：12 tests passed、不制造压力；故障/INVALID样本与正常分离，未按时间假称历史已被守护。
- **R4新实测资源最高（含失效审计尝试与最终有效 r3分开）**：10回有效的被监控运行历史中，全部R4 monitor summaries 峰值记录 owned RSS **1.202 GiB**（1,291,051,008 B，14进程）、Private **1.314 GiB**（1,411,366,912 B）、USS **0.728 GiB**、系统CPU峰值100%（单个有效轮r3 42.2%）；owned单核瞬时峰值427.186%（4.27核），折合整机峰值26.699%；测量Python峰值54,845,440B≈52.3MiB单列。全部R4监控内最低可用约10.382GiB。**有效 normal r3 单独**：owned RSS峰值1.2021GiB、Private1.2322GiB、USS0.6354GiB，系统CPU峰值42.2%，owned CPU峰值单核423.337%、折合整机26.459%，平均单核42.45%；**连续任务CPU超25%预算计数最多1（需5次）**，即1个高于预算样本，未声称整轮新增CPU全程≤25%；可用最低10.3799GiB，37样本/15.515s，sampleValid=true，有1次旧监控采样迟到heuristic（只诊断不中止）。R4无效资源限次由过于宽的单迟延规则造成，已撤销并保留INVALID原分配（不混普通峰值）。没有继续新场景/大量资源测试。
- **历史空闲CPU（旧原始观察；新资源自动停止未用于这些旧轮）**：S2 三轮 owned average 4.23/1.41/3.02 single-core%（约0.09–0.26%整机），对应rAF idle p50 6.9ms、144.9Hz；S3 18.69/1.88（一轮离群，不能认定稳定消耗）；S0 0.68/0.90单核当量（2样本组）；S4退出后约0–5.9%单核，无新增网络。以上 n 小，有测量自身 ~50MiB；空闲不等于无 Chrome 基础运行，rAF上限是 headless 144.9Hz不是用户显示器；无证据空闲高频后台工作持续。GPU/VRAM UNVERIFIED。

## 4. 资源释放与泄漏判断

**S4（同应用进程、同一文档/后端/浏览器，三轮正常模式切换进出）**：
- 每轮进入（M_in）DOM img8、activeURL8、Blob21.24MiB、**每轮都重新 8 次整图读取/22.272MB**（退出池dispose后重进必要重建，是合法成本）。每轮浏览到 y=-1180（3个pan_drags）后返回 y=0 验证真实ty；每轮退出点模式按钮成功（removed），全部 exit ok。
- M9退出并等0.5s：三轮 active URL0/Blob0/DOM img0、DOM卡0；累计 Object URL created/revoked：cycle1初8→浏览结束28/8→退出36/36；cycle2初44/36→浏览64/44→退出72/72；cycle3初80/72→浏览100/80→退出108/108。**累计 created=revoked 108/108、active终0，三轮无未撤销泄漏**。
- ImageBitmap仅在Lite进入退出时出现：本轮S4 没有做Lite（只平移，不做缩放），S4中始终0；S2普通轮/诊断显示 Lite时 create20/close20 open0（正式S2 M6/M7资源）；不把ImageBitmap当主要内存。
- JS堆（performance.memory.usedJSHeapSize Chrome近似，非独占、含未GC垃圾）：c1 M_in24.23→browse15.69→exit0.5 17.29→exit3.5 18.48MB；c2 in20.37→browse15.59→exit0.5 24.21→exit3.5 25.76MB；c3 in16.35→browse21.79→exit0.5 21.73→exit7.5 21.06MB。三轮进出有波动，exit堆比启动高但不一路增长；不能仅凭未下降判泄漏。
- 进程组RSS（求和上界）：data/S4/monitor.jsonl 逐样本；每轮各 M 节点 RSS 见 results-summary.scenarios.S4.cycles[].monitorWindow？实际为 process monitor summary；S4 退出后约 1.42–1.50GiB（c1）、1.77–1.79GiB（c2）、1.57–1.60GiB（c3）等区间下降，轮内峰值出现在进入/操作约 1.47–1.88 GiB；全组峰值1.9085GiB。整体无单调上升且退出后下降。**合法缓存/浏览器保留/延迟回收**可解释退出后不为0，不适用泄漏结论。GPU/VRAM/硬缺页未测；不强制GC、不trim、不修改缓存预算、不重启文档/应用。
- **历史S4** 仅3轮+末轮7.5s，未见稳定单调增长，但不足以证明长期无泄漏；收尾没有新增循环/高负载，长期更多循环 UNVERIFIED。

**历史图片资源池/消费细节（R2限制）**：旧 S1/S2/S3/S4 初始 Object URL 创建8，revoked初始0、退出全0、累计revoked=created；S2累计created51/revoked51；旧 `decode()`调用约16–26次/初始为 probe 计数器记录的全部原生动作，**不能只归因A1每消费者生产调用，也不能把全部次数解释为完整重复解码或关键路径耗时**：旧 opening 探针在 pending 状态反复主动调用，R2已改正式/诊断分离，记录见closeout-corrections。Lite时累计created40/revoked39/active1；M7 created51/revoked43/active8；对象URL总创建/撤销是每消费者持有语义，不据此说泄漏。退出资源归零说明没有活跃消费者；池内部精确缓存/活跃引用细目UNVERIFIED，源码容量64MiB/128来自历史单测/源码，不把w×h×4当实际RSS。GPU/VRAM、GC时点UNVERIFIED。

## 5. 限制与建议
- **限制**：旧资源监控有明确门限告警但旧执行器没有实际中止；S4曾在可用低于6GiB许多采样（最低5.03，215/343样本），不能以owned峰值<4GiB、CPU未持续>80%或新加的守卫替代历史实际违规结论。旧13轮/组是历史描述结果，可信度受未严格守6GiB门槛影响。R4收尾用新准入/自动中止/INVALID隔离补测，但有几次仅迟延的假中止与驱动工具错误，均标INVALID或工具错误，不等于产品错误；最终仅 S1/r3 选择轮作为新 VALID 普通统计、r1被动有 raw-only限制、T6Pan UNVERIFIED。见 closeout-corrections.md R3/R4。GPU/VRAM/浏览器GC/长时稳定性UNVERIFIED。
- 建议：不新增缓存层/后台清理，不把旧主动解码或峰值估算当生产优化收益。历史B1连续操作候选保留P1但本轮不开发；资源门槛下历史观察受限，B1若开发需重新预设同条件安全预算；简化A2继续RESEARCH/DEFER、不开发。S4三轮不见累积泄漏，更长样本才可判长期；新R3只用MonitorThread单回调+ResourceGuard真实中止/有限恢复，模拟通过，未执行新的S5或B2，
