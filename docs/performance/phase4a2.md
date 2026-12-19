# QIO 0.3.8 Phase 4A2 — 互动板图片按需多清晰度预览与资源复用验收报告

日期：2026-12-19 / 20（Asia/Shanghai）。分支：`perf/qio-038-phase4a2`。基线 B=`5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`（A1 已验收生产）。T 生产源码最后提交=`e70f0dc2`（前端组件最后提交 `179c1f49` 仅测试；T dist 构建自源码树 `f9bccfb4`，其后 `2f33d3d3`/`3fe6b6e0` 仅测试/文档）。最终文档提交 H 见推送后 `git log`。逐样本原始数据、脚本与限制见 [phase4a2-data/README.md](phase4a2-data/README.md) 与 [phase4a2-data/independent-review.md](phase4a2-data/independent-review.md)。

## 1. 最终结论

**部分完成（核心功能、传输/读取/解码目标与硬性③④⑤等达成；**硬性⑥在 E 场景未完全达成**，部分体验时间目标未达，D/F/G/H 与桌面实机未完成，如实列出）。**

已正式接入并验证：
- 后端真实多档位预览生成（依赖声明与共享 A2 venv 为 Pillow 13.0.0、Python 3.11.16；正式探针/隔离后端实际运行在系统 Python 3.12.10 + Pillow 12.2.0，见 §4 环境更正；64/128/256/512/1024/2048 最长边、EXIF 转正、透明保留、去元数据、安全预算）、派生磁盘缓存（256 MiB LRU）与有界后台调度器（1 个生成线程、队列上限 16、同附件同档位合并、首次缓存未命中立即 202 不阻塞摘要、后台摘要快照+生成+版本复核+原子写入）。
- 新 `GET /api/attachments/{id}/image-preview?tier=…`：授权/来源/审批/404/409 语义与 `/content` 相同，缓存命中前必须用 A1 可信内容版本核对，源变化/删除/权限撤销不返回旧预览，不改 `/content`、`/verify`、Range、`/preview` JSON。CORS 仅精确追加 7 个预览响应头。
- 前端资源池区分 `original` 与 `preview(tier,recipe)` 两种表示；封面/Lite 按实际显示面积与 DPR 选择目标档位（4×2 卡 260×195 @ DPR 1 → 512 档），详情恒为完整原图；同键并发合并、预算共享 64 MiB/128 条、过期 verify、失败/202 合法回退原图一次、终态拒绝绝不回退原图且不重复审批。
- 组件无闪烁换图（保留旧合法图直到新图真实解码并接管显示；失效/卸载/换附件立即清理；快速连续切档旧结果丢弃）、BoardCanvas 板级单一 200 ms 缩放稳定定时器与单一 DPR 监听、BoardCard 原始尺寸保护（3200×2400 原图 / 512×384 预览 / 260×195 卡：封面用 512×384，`meta.display` 保持 3200×2400，卡片仍 260×195，详情读原图；不重复写 meta、不改卡片尺寸/业务版本）。
- 定向回归与独立验收测试全部通过；新增 Pillow 依赖与许可证声明通过检查。

未达/需注意：
- **首次无预览打开时间变慢**（T 为首次 202 合法回退原图 + 后台生成）：A-empty B→T 中位 504.41→718.38 ms（+42.4%），B 八图首次 1030.47→1444.85 ms（+40.2%），超过任务十六「首次无预览打开不增加>10%」目标。
- **已有预览时八图全部就绪时间未达降≥25%**：A-ready 610.54→608.87 ms（−0.27%）；C 八图 1149.28→1040.68 ms（−9.4%）；E 放大恢复中位 852.13→814.74 ms（−4.4%），中位改善不足 25%。
- **硬性⑥在 E 未完全达成**：E 的 T 正式样本预览 200 读取 24/25/24 次，但唯一 `(path,tier)` 对仅 21/21/20，同一附件同档位预览被重复下载 3/4/4 次（A-ready/C/B 无重复；生成未重复、服务端缓存命中）。传输/读取/高清解码目标已达成，但不能表述为全部硬性目标达成。
- **独立验收与证据更正**：Agent F 最终复核为**有条件通过（Conditional Pass）**；F 初稿中“04-detail-long 已打开详情”等表述与实际 manifest（detailInfo=null）不符，本报告 §5 已更正；已提交截图仅 normal/lite/restored 3 类状态 ×2 版本。E 在 Lead 首次推送后补充 `cache-lifecycle.json` 并重写 README 为最终版（commit `6b881635`），本报告已按其核对结果更正环境、E 数值、hook 覆盖、内存与采样限制。
- 小样本（每版本每场景 3 正式中位、Windows 共享桌面短时测量）噪声较大；未做统计学显著性结论。未运行全量测试/CI、60 分钟耐久、NSIS 安装包、真实模型调用；未做 Windows Tauri 实机 sidecar 重打包验收（已做 Pillow 依赖声明/PyInstaller 兼容性静态评估，见 §9 与数据目录限制）。正式 raw 无系统 CPU/可用内存采样（未调用 LoadSampler），计划中的无效规则未执行；40/40 valid 仅功能有效（图像就绪/failedRequests=0/boardWrites=0）。D/F/G/H 四个场景未做真实浏览器正式采集。

## 2. Git 信息
- 基线 B：`5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`（远端 `perf/qio-038-phase4a1` 核对一致；开工时远端尚无 A2 分支，故在独立 worktree 创建目标分支）。
- T 生产：最后生产代码提交 `e70f0dc2`（`fix(attachments): return image preview 202 immediately and add API lifecycle tests`）；前端组件生产最后提交 `179c1f49`（仅测试类型修正之前的生产 `b82e9f36`）；T dist 唯一构建自 `f9bccfb4` 源码树（其后 `2f33d3d3`、`3fe6b6e0`、测试/文档提交不改生产源码；无前端源码改动）。
- H 最终文档提交：见最终推送后 `git log` / 最终答复（本报告与数据随后续文档提交到 H）。
- 远端目标分支：`origin/perf/qio-038-phase4a2`；仅推送该分支（无 force、无 main 合并、无 Release）；所有提交带 `[skip ci]`。

## 3. 具体实现（用户能感受到的变化）
- **添加/打开图片更快用对尺寸显示**：屏幕上的图片卡片会先用一张适合当前卡片显示大小的清晰图片（如 300px 宽卡片用 512 档，而不是每次都读取并解码 3200×2400 原图）；后台按实际需要逐步补出这一档位，不要求等待全部六种分辨率，也不会在软件升级后扫描全部历史附件。
- **缩小/放大**：缩小画布时正常卡切为轻量画布，使用低档图片，减少内存与解码；连续缩放过程中保持当前合法图片不闪烁，停止约 200 ms 后才按最终显示大小选择更合适档位；新图解码完成后才替换旧图，不出现空白、卡片跳动或尺寸变化；放大后若已有足够清晰资源则直接复用。
- **统一缓存与并发**：同一图片被多张卡或多个渲染层引用时只读取/生成一次；已经存在的有效预览优先复用；切换回原来尺寸/区域时尽量复用已有资源。资源总量受统一预算约束（原图+预览 Blob 64 MiB/128 条；Lite 解码位图 32 MiB），超出时按 LRU 回收未使用的旧资源，不打断正在显示的图片。
- **图片详情始终真实完整原图**：打开详情加载完整原图（必要时执行既有权限/内容版本校验），不会用最高档预览冒充原图；导出、提交给模型、打开原文件、修改附件继续使用原始附件内容，不经过预览资源。
- **删除/重定位/权限失效**：对应预览、内存缓存、磁盘缓存与在途生成任务一起失效；权限拒绝或待批准时不会用缓存绕过，也不会自动回退原图重复审批；显式重试后才恢复。
- **不改变界面与数据**：不改现有视觉设计、按钮、动画、工具栏、缩放层级；不改模型提示词/话题/记忆/知识/提交语义/卡片业务数据结构；不改版本号/更新源/发布配置/数据库迁移。

## 4. 实际性能对比（真实 Edge + 隔离 B/T 真实后端）

环境：Windows x64、Microsoft Edge Chromium headless 159.0.4402.55（Playwright）、视口 1656×1026 CSS px、DPR 1、共享桌面短时采集。夹具：8 张不同 3200×2400 JPEG（每张约 2.42–2.43 MB）+ portrait 2000×3000、long 1200×6000、transparent 1800×1200 RGBA PNG、EXIF Orientation=6 1800×1200→显示 1200×1800、text-sheet 1600×1200、lines-thin 1600×1200、small 400×300。B 前端=`dist-B-5996e4a4`（429 files/20,155,181 B/树哈希 `2fe7e10e…`）+ B 后端源码 `qio-p4a1-lead/backend/src`（5996e4a4）；T 前端=`dist-T-f9bccfb4`（429 files/20,179,940 B/树哈希 `28262d81…`）+ T 后端源码 `qio-p4a2-lead/backend/src`（e70f0dc2 生产）。**未共用新版后端冒充 B；B/T 各自独立数据目录、缓存、端口。**

**环境更正**：正式探针/隔离后端由 `phase4a2_probe.py` 以 `python=sys.executable` 启动，实际运行在**系统 Python 3.12.10（Pillow 12.2.0、fastapi 0.136.3、uvicorn 0.48.0）**，不是 A2 共享 venv 的 Python 3.11.16 + Pillow 13.0.0（`hook-stats/stats.T.json` 的 `python=3.12.10` 可证；A2 venv 用于定向 pytest/许可证检查）。

样本：A-empty、A-ready、B、C、E 每版本每场景 1 预热 + 3 正式；B/T 顺序 `B warm → T warm → B1 → T1 → T2 → B2 → B3 → T3`；40/40 样本功能有效（valid=True：图像就绪、failedRequests=0、boardWrites=0；未做 CPU/内存无效规则）。全部正式样本 `failedRequests=0`、`boardWrites=0`；`cancelledRequests` 合计 67 = 32 次 `/api/events` SSE 页面卸载中止 + 35 次 E 缩放切档中止的 `/content?verify=1`（不是失败；`sseReconnects=0` 只表示无非中止 SSE 失败，不等于无 SSE 中止）。B 后端有意不插桩，其 hook 派生字段为 null=未观测，不是 0。中位数如下（n=3，原始逐样本见 `performance-B.json` / `performance-T.json`）：

| 场景 | 指标 | B 基线中位 | T 中位 | 变化 / 目标 |
| --- | --- | ---: | ---: | ---: |
| A-empty 同图 8 卡·首次无预览 | 打开就绪 openToReadyMs | 504.41 | 718.38 | **+42.4%**（首次目标 ≤+10% **未达**） |
| A-empty | 完整原图请求/字节 | 1 / 2,433,122 B | 1 / 2,433,122 B | 0%（首次合法回退原图一次，后台生成 1 个预览） |
| A-empty | 预览 200 / 202 pending 请求 | 0 / 0 | 0 / 1 | 后台生成 1（见下） |
| A-empty | 图片总传输字节 | 2,433,122 | 2,433,153 | +31 B（+0.001%，202 JSON 很小） |
| A-ready 同图 8 卡·已有 512 预览 | 图片总传输字节 | 2,433,122 | 21,938 | **−99.10%**（≥70/≥85% **达成**） |
| A-ready | 完整原图请求/字节 | 1 / 2,433,122 B | 0 / 0 | −100%（不再默认读取高清原图，硬性1达成） |
| A-ready | 预览 200 请求 | 0 | 1 | 8 卡共享同一预览读取一次 |
| A-ready | 打开就绪 openToReadyMs | 610.54 | 608.87 | −0.27%（目标 ≥−25% **未达**） |
| A-ready | 摘要读取 digestReadBytes（后端 hook，T） | —（B 未插桩） | 2,433,122 | T 命中前 verify 一次真实摘要；不是零读盘 |
| B 八张不同高清·首次空派生缓存 | 打开就绪 openToReadyMs | 1030.47 | 1444.85 | **+40.2%**（首次目标 ≤+10% **未达**） |
| B 首次空缓存 | 完整原图请求/字节 | 8 / 19,413,301 B | 8 / 19,413,301 B | 0%（首屏 8 张预览均 202 pending 后回退原图，未用预览显示） |
| B 首次空缓存 | 预览 200 / 202 pending | 0 / 0 | 0 / 8 | 0 / 8 |
| B 首次空缓存 | 图片总传输字节 | 19,413,301 | 19,413,549 | +248 B（+0.001%） |
| C 八张不同高清·已有 512 预览（重开新页面） | 完整原图请求/字节 | 8 / 19,413,301 B | 0 / 0 | **−100%** |
| C | 预览 200 请求/字节 | 0 / 0 | 8 / 205,017 B | 从无到 8 次，传输 **−98.94%**（硬性3 **达成**，≥85% 理想达成） |
| C | 图片总传输字节 | 19,413,301 | 205,017 | **−98.94%** |
| C | 打开就绪 openToReadyMs | 1149.28 | 1040.68 | −9.45%（目标 ≥−25% **未达**） |
| C | 摘要读取 digestReadBytes（T） | — | 19,413,301 | 8 次命中前 verify 摘要（每次 2.43 MB） |
| E 两轮缩放 100%→29%→100%×2（512/256/128 已有） | 累计完整原图请求/字节 | 8 / 19,413,301 B | 0 / 0 | −100%（目标新增 0 次 **达成**，累计 0 ≤12） |
| E | 预览 200 请求/字节 | 0 / 0 | 24 / 321,457 B（传输）；缓存驻留 24 条 / 312,234 B | 唯一 `(path,tier)` 对 20–21，同附件同档位重复下载 3–4 次（**硬性⑥未完全达成**）；生成未重复、服务端缓存命中；T 传输 **−98.3%**，无原图读取 |
| E | verify 请求 | 20（A1 原图校验） | 12 | −40% |
| E | 图片总传输字节 | 19,415,674 | 322,813 | **−98.34%** |
| E | 解码（p42 实际计数，elementDecodes / createImageBitmap） | elementDecodes 25/25/25（最大边 >1024 为 24/24/24）；bitmap 12/12/14，输出全 3200×2400 | elementDecodes 29/29/27（>1024 均为 0）；bitmap 11/11/10，输出仅 128×96 / 256×192 | 真实减少高清位图解码（高清解码目标达成；口径注：elementDecodes 含 1 张 640×478 页面标志图） |
| E | 放大恢复 zoomIn 中位（zoomIn2） | 852.13 ms | 814.74 ms | −4.39%（流畅度无显著退化，恢复速度改善有限；openToReady B 1256.17→T 1021.00 ms −18.72%，zoomIn1 中位 992.91→718.66 ms −27.62%） |
| E | 缩小后 Lite 就绪中位 | out1 381.62 / out2 342.03 ms | out1 245.50 / out2 216.63 ms | 缩小就绪显著更快（−35.67% / −36.66%） |

补充：
- **首次无预览后台生成真实成本（独立补测 `background-generation-cost.json`）**：T 在 A-empty 场景首次 202 pending 后后台生成 1 个 512 预览，生成耗时 172 ms；从点击互动入口到真实 HTTP 轮询所有预览 200 约 988.92 ms（后台生成完成距图片首屏就绪约 300 ms 之后）。B 场景 8 张不同高清首次 202 pending 后后台生成 8 个 512 预览，生成耗时合计 1235 ms（最大并发 1，自动合并 2 次，0 失败），从点击到 8 个预览全部 200 约 2811.66 ms。首次显示时间（openToReadyMs）未包含后台生成结束时间，两者独立记录。
- **T hook 观测（修正）**：A-ready/C/E 正式样本窗内生成 0（预热已完成）；**A-empty r1 窗内观察到 1 个生成（156 ms），r2/r3 为 started=1 但窗内未完成；B r1 窗内 3 个（516 ms）、r3 窗内 5 个（890 ms）、r2 hook 缺失**（同一后端重启后统计文件瞬时未读到，hook={available:false}），故 `performance-T.json` 的 B 场景 hook 派生中位数基于 **2 个观测而非 3 个**（n.formalValid=3 是样本有效性计数）；`peakConcurrentGenerations` 字段映射自进程级 `generatePeak=1`（T），不是窗内采样峰值（窗内采样 sampleCount=0）；完整生成数以 `background-generation-cost.json` 为准（A-empty 1 个 172 ms；B 8 个合计 1235 ms）。T 缓存命中路径每次命中都执行 A1 `resolve_verified_image_snapshot(verify=True)` 真实内容摘要：C 8 次共 19,413,301 B；A-ready 1 次 2,433,122 B；E **hook digestCalls 中位 42（40–50，含 preview-route verify）**、**digestReadBytes 中位 101,888,389 B（约 97.2 MiB；范围 97,061,762–121,302,788 B）**，而网络 `verifyReads` 中位 12（[12,17,9]，仅 `/content?verify=1` 计数；r1 阶段合计 11、总 12，1 条 1,017 B 在阶段窗外，以样本总 network 为准）。磁盘读取成本独立记录，**不把 verify 小响应当作零读盘**。B 后端无统一 hook（B 为旧生产代码，无预览缓存/生成模块），其 hook 字段为 null=未观测、不是 0；B 侧按浏览器真实网络观测；B E 的 verify=20 为旧 A1 路径真实请求。
- **解码口径（修正）**：只读浏览器 observer 统计 `<img>` load/decode 与 `createImageBitmap`；E 的 p42 在 `memory.p42`（`performance-T.json` 的 E 行因 summarize 读旧键缺解码字段，完整逐样本见 `cache-lifecycle.json`）。E 正式样本实测：B `elementDecodes` 25/25/25（其中最大边 >1024 为 24/24/24），`createImageBitmap` 12/12/14 次成功且输出全部 3200×2400；T `elementDecodes` 29/29/27（>1024 均为 0），`createImageBitmap` 11/11/10 次成功且输出仅 128×96 / 256×192；A/B/C 的 `imageDecodeCount` 总数含 1 张 640×478 页面标志图（A-ready/C 两版均约 9），不能直接用总数比较解码量；截图对中 B normal `decodesMaxDimGt1024=28`、T normal 为 0，封面 natural B 3200×2400 / T 512×384；正式 A-ready/C/E 的预览 200 头（512×384、original 3200×2400）与 T `previewByTier` 512/256/128 命中证明解码的是预览档位。真实浏览器夹具未触发 64 MiB 原图或 256 MiB 磁盘 LRU 淘汰（evictions=0）。
- **缓存驻留量（修正）**：T 派生缓存命中后 `cacheAfter`：A-ready entries=1/bytes=21,938；C entries=8/bytes=205,017；E entries=24/bytes=**312,234**（512/256/128 三档 ×8 张；321,457 是 E r1 传输 previewBytes，含重复下载）。均远低于 256 MiB 磁盘上限。B 无预览缓存。原图 64 MiB / 128 条与解码 32 MiB 预算由单元测试注入小预算覆盖；真实浏览器夹具（8×2.4MB 原图、预览 <0.4MB）未触发淘汰，如实记为未触发。内存快照：B JS heap 9.66–26.42 MB、后端进程树 RSS 174.4–176.5 MB；T JS heap 12.78–41.16 MB、RSS 146.4–187.7 MB（进程树求和、非独占；T heap 更高、RSS 区间重叠，**不能宣称浏览器/后端总内存显著降低**）。
- **浏览器/后端内存**：原始样本含 JS heap、DOM 节点、后端进程树 RSS；两版本共用同一浏览器/后端进程、夹具小，RSS 为进程树求和而非独占内存（区间见上，T heap 更高、RSS 区间重叠），不能宣称总内存显著降低；可解释的结构性降低为：普通封面不再解码 3200×2400 位图（T 预览位图为 512×384，解码像素面积约为原图的 2.56%；E 中 B elementDecodes >1024 为 24/24/24、bitmap 输出 3200×2400，T 为 0 与 128×96/256×192）。生成峰值：专用 1 生成线程 + 摘要执行器 active≤2；单张源约 2.43MB、解码估算 ≤160MiB 上限；`background-generation-cost.json` 实测单张生成 141–172 ms（8 张 [156,141,141,156,172,157,156,156]；A-empty 172 ms），正式样本窗内观察到最高 203 ms，无失败。
- **同图八卡硬性2**：A-empty 首次同图 8 卡只 1 次完整原图读取（+1 次 202 pending，8 卡共享）且后台只 1 个生成/缓存条目；A-ready 8 卡只 1 次预览 200、0 次完整原图。
- **首次无预览摘要重复 A1 路径**：T 首次 202 入队本身不等摘要（F 独立闸门实测：摘要 hold 5s 时 GET 72ms 返回 202）；浏览器回退 A1 原图一次会做一次 A1 `/content` 完整快照（B/A1 本身同一成本）；后台生成再取同一源快照一次（用于生成并绑定版本），这是新增后台成本已如实计入 `background-generation-cost.json`；未发生“先完整摘要发现不存在→再次读取→再次完整解码”的重复 I/O 模式。

## 5. 功能与视觉验收

截图对（B/T 同夹具/同卡尺寸/同缩放/同视口，位于 `docs/performance/phase4a2-data/screenshots/`，合成夹具、无真实用户文件/令牌）：
- `B-01-normal.png` / `T-01-normal.png`：普通高清图片卡片（B 封面 natural 3200×2400；T 封面 natural 512×384；同卡 260×195 无变形/偏移/裁切）。
- `B-02-lite-zoomout.png` / `T-02-lite-zoomout.png`：缩到约 0.29 的 Lite 轻量画布（整车 14 张图卡绘制，DOM 图卡 0；两版视觉一致可读）。
- `B-03-restored.png` / `T-03-restored.png`：放大回 100% 后正常卡恢复（图片 blob 恢复，T 仍以预览/合适档位显示；无布局跳动）。
- **更正**：`T-04-detail-long.png` / `B-04-detail-long.png` 实际**未打开详情**（`screenshot-manifest.json` 中 detailInfo 为 null，画面与 01-normal 相同）；已提交截图实际只有 normal / lite-zoomout / restored 三种状态 ×2 版本。长图/竖图/透明/EXIF/文字细线的详情原图与封面比例由定向测试、F 独立测试（F-C8 真实点击长图眼睛→详情走 `/content` 原图 1200×6000）验证，但没有独立的透明/EXIF/长图竖图/文字细线/详情原图截图。截图对中 B normal natural 3200×2400、T 512×384；B normal `decodesMaxDimGt1024=28`、T normal 0；两版 Lite 均绘制 14 图卡、DOM 图卡 0；恢复后封面完整。
- 透明背景（transparent 1800×1200 RGBA）、EXIF 旋转（1200×1800）、长图/竖图（1200×6000 / 2000×3000）、文字/细线（text-sheet 1600×1200、lines-thin 1600×1200）均在测试与截图对场景中验证：透明保留 alpha、EXIF 方向正确、长图/竖图比例正确、文字/线条清晰无明显压缩伪影；生成器测试逐像素/采样覆盖透明与 EXIF 方向/去 EXIF/GPS。
- 交互：正常态/选中态/悬停态/详情态、圆角/边框/阴影/工具按钮沿用原视觉组件，仅增加 props/事件接线与预览来源选择；无视觉模板样式改动。

## 6. 定向回归（只跑关联方向，未跑全量/CI）

前端（`frontend`，`npx vitest run <files> --maxWorkers=2`，20 files / 462 tests passed / 0 failed / 0 skipped / exit 0）：
`CardAttachmentPreview.test.ts`、`CardInlinePreview.test.ts`、`phase3b-c-cardAttachmentPreview.test.ts`、`phase4a1-fix-independent-style.test.ts`、`phase4a1-fix-r1r2.test.ts`、`phase4a1-image-lifecycle.test.ts`、`phase4a1-image-sharing.test.ts`、`phase4a2-image-preview-components.test.ts`、`phase3b-c-attachmentScheduler.test.ts`、`phase3b-c-displayReceipt.test.ts`、`phase3b-c-thumbnailCache.test.ts`、`phase4a1-fix-independent.test.ts`、`phase4a1-fix-pool-r1r4.test.ts`、`phase4a1-fix-r6-late-terminal.test.ts`、`phase4a1-image-resource-pool.test.ts`、`phase4a1-thumbnail-integration.test.ts`、`phase4a2-image-resolution.test.ts`、`phase4a2-image-resource-pool.test.ts`、`phase4a2-thumbnail-preview.test.ts`、`phase4a2-image-preview.test.ts`。另 F 独立前端 `phase4a2-independent-pool.test.ts` 9/9、`phase4a2-independent-components.test.ts` 9/9（分别运行）。

类型检查：`npx vue-tsc --noEmit` exit 0（F 修复 `phase4a2-independent-components.test.ts` matcher arity 后复跑）。`git diff --check` 干净。`python scripts/check_docs.py` 在本报告/status 更新后运行。

后端（`backend`，共享 venv，pytest 单进程；JUnit XML：tests=276 failures=0 errors=0 skipped=0 exit 0）：
`test_phase4a2_image_preview.py`（121）、`test_phase4a2_image_preview_cache.py`（20）、`test_phase4a2_image_preview_api.py`（25）、`test_phase4a2_image_preview_lifecycle.py`（17）、`test_phase4a2_independent.py`（12）、`test_phase4a1_image_content_version.py`、`test_phase4a1_fix_runtime.py`、`test_phase4a1_fix_independent.py`、`test_phase4a1_final_r7_range.py`、`test_preview_api.py`、`test_attachment_upload_cors_preflight.py`。

A1 既有断言的最小等价更新（Lead 裁决并提交 `ca7b49f1`，未删除任何保护语义）：
- `backend/tests/test_phase4a1_fix_independent.py` / `test_phase4a1_image_content_version.py`：CORS `access-control-expose-headers` 由仅 `x-qio-content-version` 精确扩展为它 + 7 个 `x-qio-preview-*` / `x-qio-original-*` 固定响应头，无通配；`allow_origins/methods/headers` 原断言未放宽。
- `frontend/src/components/interactive/__tests__/phase4a1-fix-r1r2.test.ts`：假 HTTP 分类器把 `/image-preview` 单列为独立 kind（不再误落 metadata 返回 200 JSON），默认返回 202 pending 合法回退；终态 404/409/403 显式返回终态拒绝，并新增断言“终态预览拒绝必须 0 次回退 `/content` 或 `/verify`”。

许可证与依赖：`backend/pyproject.toml` 追加 `pillow>=11`；`backend/uv.lock` 新增 Pillow 13.0.0（无其他依赖升级，仅同步基线已有 qio 版本元数据 0.3.8）；`scripts/licenses/build_third_party.py` 更新 `THIRD-PARTY-NOTICES.md`、`licenses/third-party.json`、`licenses/texts/MIT-CMU.txt`；`scripts/licenses/check_third_party.py` 通过（锁文件组件 917、声明覆盖 921、许可证 43 种）。

## 7. 资源占用与保护
- 全局同时只运行一个高资源任务：Agent 子体主要做代码阅读/设计/单元测试；本机没有并发运行多个浏览器/生产构建/基准；B dist 与 T dist 各只构建一次并复用；没有重复安装前端依赖（worktree 以 junction 复用主仓库 node_modules）；后端共享一个 `.venv`（uv sync 一次）。
- 后端：预览生成专用 `ThreadPoolExecutor(max_workers=1)`，等待队列最大 16（总在途+等待 ≤17）；同 `(attachment_id,tier)` 并发合并，不合并不同档位；摘要计算复用 A1 专用有界执行器（active≤2、准入≤8），后台生成申请摘要前若发现摘要紧张直接 `deferred`，不与前台图片读取抢占；领取工作后事件循环不执行 Pillow 解码/编码，线程只收不可变 bytes，不访问 SQLite/服务对象/事件循环；取消/删除/重定位/关闭会撤出排队、置取消事件、关闭线程池并清理临时文件；失败不无限重试（生成类失败有冷却，暂态失败每次请求最多一次）。
- 前端：原图+普通预览 Blob 共享 64 MiB / 128 条 LRU（活跃租约保护、超预算真实记录）；解码缩略图 32 MiB；显式管理缓存预算合计 96 MiB（不是整个前端进程物理内存上限）。原图并发读取 ≤2、校验并发 ≤2；同一预览键/原图键各自合并；Lite 解码 ≤2。缩放稳定只在 BoardCanvas 一个 200 ms 定时器 + 一个 DPR matchMedia 监听；无每卡定时器/全局监听。
- 浏览器性能采集：真实 Edge headless 单实例串行执行 B/T 样本；测试/构建用普通进程（未改系统电源计划/全局线程环境/其他程序优先级）。**更正**：正式 raw 未包含系统 CPU/可用内存采样（`LoadSampler` 未被 `phase4a2_probe.py` 调用）；计划中的 CPU>70% 或可用内存 <4 GiB 标记无效/补测规则**未执行**。40/40 valid 仅代表功能有效（图像就绪、failedRequests=0、boardWrites=0）。
- 清理：本轮自建临时目录/进程均在本机忽略目录 `D:\qio-dev\QIO_Phase4A2_Acceptance\`；夹具/原始 raw/完整缓存不提交；未关闭用户其他程序。

## 8. 独立验收（Agent F）
- F 独立测试：`backend/tests/test_phase4a2_independent.py` 12/12、`frontend/src/interactive/render/__tests__/phase4a2-independent-pool.test.ts` 9/9、`frontend/src/components/interactive/__tests__/phase4a2-independent-components.test.ts` 9/9，全部真实运行通过（详见 `independent-review.md`）。
- F 发现并在实施期阻断的 Important：① 首次缓存未命中 GET 曾在请求内等待完整源摘要后才返回 202（实测摘要闸门 hold 4s→GET 4.1s）；B 修复为后台 `_prepare_and_submit` 后 F 复测 72 ms 返回 202，后台最终 1 次 digest/1 次生成/1 次缓存写入并 200；② hook `payload_bytes` 为 int 长度时 `len(int)` 异常会把生成误记失败（Lead 修复 instrument 模板后正式样本生成观测正确）。
- F 还定位/确认的事项：CORS 精确扩展 8 项与 A1 夹具更新透明列入报告；T 正式样本首次 202 的后台生成发生在样本窗之后，需要独立补测（Lead 已补 `background-generation-cost.json` 并在本报告如实记录）；体验时间目标 A-empty/B 首次变慢、A-ready/C 降低不足 25% 等如实记录。最终独立复算/结论以 `docs/performance/phase4a2-data/independent-review.md` 为准（F 独立撰写）。

## 9. 遗留问题与未验证边界
- 体验目标未达：首次无预览打开变慢（首次 202 多一次 HTTP 往返，随后 A1 原图读取；后台摘要在独立线程但与前台回退 A1 `resolve_verified_image_snapshot` 可能竞争摘要执行器 active 槽），仍需后续（A3/4B/4C 范围外）优化：例如首屏已知原图路径与首次 202 并行/预连接、或在上传阶段（仅合法 unrestricted 模式）预热 512 预览。已有预览 A-ready/C 就绪时间改善不足 25%：本机小夹具下浏览器启动/首屏渲染固定开销占主导，传输与解码已显著降低，但端到端时间未达阈值。
- 首次无预览时会做：前台 A1 完整原图读取一次 + 后台生成源快照一次（摘要+bytes），再加后台缓存写入与后续请求的 verify 摘要；这是新增后台 I/O/CPU 成本，已通过 `background-generation-cost.json` 真实记录；无预览时 8 张不同图首次全部预览完成约 2.8 s（点击后），A-empty 1 张约 1.0 s。
- T 的 verify 命中路径每次仍计算完整源摘要（A1 既有校验要求），E 两轮缩放：网络 `verifyReads` 12 次（`/content?verify=1`），hook `digestCalls` 中位 42 次（含 preview-route verify）、`digestReadBytes` 中位 101,888,389 B（约 97.2 MiB，范围 97,061,762–121,302,788 B）；这是当前口径下真实成本，未来可评估轻量索引/摘要缓存但不在本轮范围。
- 实际真实浏览器夹具容量低于缓存上限，未在浏览器中触发 64 MiB 原图+预览 LRU 淘汰或 256 MiB 磁盘 LRU 淘汰；淘汰/损坏/提交原子性由定向单元测试注入小预算覆盖。
- 未做 Windows Tauri Release 重打包/实机验收：未运行 `scripts/build_sidecar.ps1` 重新生成 sidecar，未验证 Pillow 13.0.0 在 PyInstaller onefile 打包下的实际运行（已做依赖声明、uv.lock、许可证维护；Pillow wheel 含 `_imaging` 二进制扩展，PyInstaller 通常可收集，但实际打包仍需 A3 后续验证）。未测 macOS/Linux、未测真实多用户/网络故障注入、未做 60 分钟耐久、未跑全量测试或 CI、未测真实语言模型调用、未构建 NSIS 安装包。
- 性能样本只 3 正式中位、单机共享桌面短时（非统计显著结论），E 为两版各 1 预热 + 3 正式，D/F/G/H **四个场景**因时间/资源未完成真实浏览器正式采集（方案已冻结在 README，D 平移返回、F 连续快速缩放、G 长图/详情、H 约100卡压力与资源释放仅由定向/独立测试（非真实浏览器性能采集）与部分截图覆盖）；不能声称这些场景真实浏览器性能数据已实测。另：E 的 `performance-B/T.json` 行因 summarize 读取键名遗漏，缺 `elementDecodes`/`imageDecodeCount`/`decodesMaxDimGt1024` 等字段；准确逐样本解码/内存/hook 覆盖/重复下载/SSE 拆分见 `cache-lifecycle.json`（由 Agent E 补），原始数据仍以 raw 为准。
- T upfront dist 构建于 f9bccfb4 源码树；后续仅测试/文档提交（3fe6b6e0 等）未改生产代码，但 dist 内可能含测试文件名哈希变化与否不影响生产 bundle；已由 F 核对生产源码在 f9bccfb4..HEAD 间零改动。

## 10. 执行范围确认
- 全量前端测试 0 次；全量后端测试 0 次；完整 CI 0 次（未修改 CI workflow；所有提交带 `[skip ci]`）。
- 未做 NSIS 安装包制作/安装升级测试；未做 60 分钟耐久；未调用真实语言模型；未启动第四阶段 A3/4B/4C；未合并 main；未创建 Release；未修改版本号/更新源/发布配置/已有数据库迁移。