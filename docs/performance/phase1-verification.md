# QIO 0.3.8 第一阶段 · 独立验证与性能测量报告（verify / 子智能体 6）

生成时间：2026-12-14（本机）。所有产物都在仓库外：D:/qio-dev/_qio038-phase1/verify/。

## 0. 结论摘要

1. **待答问题（s5）：功能与计数目标全部达成**。B 的重复读取入口真实存在并已量化：
   单条 QUESTIONS_CHANGED B=2 次 pending GET，C=1；RESYNC 缓冲重放 B=2→C=1；
   恢复缓冲 >500 条淘汰早期问题变化时 **B=0 且丢失待答状态（最终无组、门禁失效）**，
   C=1 且最终组正确（qgrp_new/可见/门禁生效）；读取失败恢复 B=4→C=2；收起同组刷新 B=4→C=2。
   11 个场景最大并发恒为 1，最终组/显示/门禁除 B 缺陷导致的淘汰场景外全部一致。
2. **画布（s4）：逐卡分组计算被真实移除，计数层面证据确凿**。独立组件级探针：
   B 每父级渲染 1000 卡/0 组时 1000 个逐卡 groups 候选数组、250 卡/50 组时 250 个数组 +
   **12,500 次成员查找/渲染**；C 两者均为 **0**（仅剩合法 computed 侧 3 次/选择步）。
   但 s1000x0（0 组）的**帧时间收益很小且被机器负载噪声淹没**：帧 P95 504.7→482.5ms（-4.4%），
   >33.3ms 慢帧比例 0.38→0.38（无变化），CDP 脚本耗时 round 591.1→549.8ms（-7.0%），
   首屏同步挂载 JS 687.3→662.8ms（-3.6%），堆/节点数相同。绝对毫秒不可用于对外宣称提速。
3. **后端（s2/s3）由主智能体在同一安静窗口实测**：1000 话题 3 条主要路径 SQL 8001/8001/9003 →
   3/3/2（-99.96%/-99.96%/-99.98%），中位 882.3/956.6/930.6 → 48.5/37.9/8.4ms，
   12 组 edges（weighted/rewrite/expand/both/after_edit 等）digest 全部相同。本报告只做
   独立校验（环境一致、digest 一致、退出码 0），不重复计时。
4. **功能等价性/越界**：s1–s5 产品改动未触碰禁改项（权重/召回/提示词/工具策略/版本号/
   历史迁移/全量测试配置/依赖锁）；R25 断言是收紧（≤4→==3 且禁止第 4 次），
   唯一既有断言弱化是把迁移版本断言从 ==90 改为 latest==COMPENSATION_VERSION 且 >=90
   （版本号前进的必要调整）。主要待观察点见第 5 节（topics 同时间排序、迁移 92 补偿）。

## 1. 版本与环境

| 项 | B（基线） | C（候选） |
|---|---|---|
| worktree | D:/qio-dev/worktrees/qio-p1-B | D:/qio-dev/worktrees/qio-p1-C |
| git SHA | a38594138cf043bfa043b7a9300ef6060af8fc84 | b4915067b399947e74caa710fd159f1f05aca1ed |
| target.json git.sha | 同上（prepare 记录） | 同上 |
| 构建总字节 | perf 5,074,748 / probe 8,922,542 | perf 5,075,075 / probe 8,923,721 |
| 测量时 worktree 状态 | 干净（0 dirty） | 干净（0 dirty） |

画布 harness 源码 SHA-256（B/C 同一模板）：
- index.html 21ffad36870a53660b2e59894232bab04b9111c0bceca1ebd1e49c38101054a7
- vite.config.mjs c04ef9d936f3c00b27e708c26c6d0b5ea76e53f1df02d2e33273baa3a1896115
- src/main.ts 6effd255d1d85b185fb967f4038ffc6333e6b23315712788ae1258964a058fdd
- src/boardData.ts b16103b65bf800a96d086499b3c7cb0bea43187d96f050995275a2981414645d

浏览器/机器：Edge 159.0.4402.55（headless=new），UA HeadlessChrome/159，
DPR=1，窗口/视口 1600×900（Emulation.setDeviceMetricsOverride），
GPU ANGLE Intel Arc 140T D3D11，16 逻辑核，Node v24.11.1，Windows 10.0.26200。
后端环境（主智能体探针）：Python 3.11.16 / SQLite 3.53.1 / repeat=7 / probe hash 3a48f3a3。

**背景负载（必须与数字一起读）**：测量窗口内本机并非空闲（HnPCAIService、AskLink、
遗留 msedge、以及主智能体全量测试）。各阶段快照（out/env/）：
- 画布 pair1：B 前 5% → 后 59%；C 前 10% → 后 1%。
- 画布 pair2（复测）：B 前 4% → 后 99%；C 前 96% → 后 73%。
- 提问探针：B/C 前后均 100%（全量测试同时在跑）；计数不受影响，耗时只作参考。
因此画布绝对毫秒不可信，只能看 B/C 同轮相对值与计数；本报告如实列出两种配对。

## 2. 画布 B/C（s1000x0：1000 卡 / 0 组 / 200 连线）

协议：独立 Vite 生产构建 → 静态服务器 → Edge headless CDP；每场景预热 1 次 + 正式 5 轮；
每轮从空白页重新挂载；固定交互路径：拖卡 →（无组跳过拖组）→ 连续缩放 → 空格框选 + 多选拖动；
初始视野固定缓存 scale=1；B/C 参数完全一致（steps=1，--no-trace，profiler 单独采样）。

主表（pair1，5 轮中位数；降幅=(B-C)/B，负数表示 C 更大）：

| metric | 单位 | B | C | delta(C-B) | 降幅 |
|---|---:|---:|---:|---:|---:|
| 首屏同步挂载（app.mount 返回）mountRenderSyncMs | ms | 687.3 | 662.8 | -24.5 | +3.6% |
| 首屏到稳定可见帧 mountStableMs | ms | 1113.8 | 1281.2 | +167.4 | -15.0% |
| mount 脚本（CDP） | ms | 22.6 | 22.5 | -0.1 | +0.4% |
| 拖卡脚本（CDP） | ms | 297.8 | 263.9 | -33.9 | +11.4% |
| 框选+多选脚本（CDP） | ms | 268.3 | 253.7 | -14.6 | +5.4% |
| 整轮脚本（CDP） | ms | 591.1 | 549.8 | -41.3 | +7.0% |
| 拖卡帧间隔 P95 | ms | 1088.7 | 1011.1 | -77.6 | +7.1% |
| 框选帧间隔 P95 | ms | 732.8 | 706.5 | -26.3 | +3.6% |
| 全轮帧间隔 P95 | ms | 504.7 | 482.5 | -22.2 | +4.4% |
| 全轮最大帧 | ms | 1088.7 | 1011.1 | -77.6 | +7.1% |
| >33.3ms 慢帧比例（全轮） | ratio | 0.38 | 0.38 | 0.00 | 0% |
| >33.3ms 慢帧比例（拖卡） | ratio | 0.87 | 0.87 | 0.00 | 0% |
| 长任务总时长 | ms | 19728 | 19211 | -517 | +2.6% |
| 堆已用 JSHeapUsed | MB | 57.94 | 57.89 | -0.05 | +0.1% |
| 堆总量 JSHeapTotal | MB | 261.66 | 240.66 | -21.0 | +8.0% |
| DOM 节点数 | count | 48450 | 48450 | 0 | 0% |
| console.error | count | 0 | 0 | 0 | n/a |

补充 1（独立 Profiler 采样，每阶段单独一次运行，含 profiler 开销，只作同口径对照）：
mount JS 830→731ms（-11.9%）、拖卡 6209→4315ms（-30.5%）、缩放 3759→3831ms（+1.9%）、
框选 5720→5176ms（-9.5%）。单次运行、噪声大，不能当稳定收益。

补充 2（pair2 复测，负载更高）：B mountStable 976.1ms / C 1458.1ms；B allP95 576.1ms /
C 622.2ms。与 pair1 方向相反（C 更大），说明该规模下差异完全被后台负载淹没。

判读：s1000x0 是 0 组场景，被删除的逐卡绑定在 B 上只是「每卡每渲染创建一次空数组 +
一次空数组扫描」，单次成本极低（真正昂贵的 250 卡×50 组 = 12,500 次成员查找/渲染在分组
场景才会出现）。因此该规模没有可宣称的帧率收益；C 的计数收益为已归零（第 2.1 节），
帧时间上的 -3%~-11% 落在负载噪声内（pair2 反向），不能上报为提速。

### 2.1 模板计数（单独采样，不计入计时）

方法：probe 模式（未压缩构建）在真实 store 的 groups 数组上装 Proxy，统计「对 groups 调
filter 的次数」（逐卡候选数组）与「filter 回调执行次数」（被删除绑定里的成员查找），按调用栈
归组；再通过一次选择更新强制父级重渲染。B/C 同一脚本、同一夹具。

| target | scenario | 逐卡绑定存在 | 逐卡候选数组/渲染 | 逐卡成员查找/渲染 | 选择步合法 computed 调用 | 合法 computed 回调 | mount filter 总数 | mount 回调总数 |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| B | s1000x0 | 是 | 1000 | 0（0 组，回调不执行） | 3 | 0 | 2001（2 渲染+1 computed） | 0 |
| B | s250x50 | 是 | 250 | 12,500 | 3 | 150 | 501 | 25,050 |
| C | s1000x0 | 否 | 0 | 0 | 3 | 0 | 1 | 0 |
| C | s250x50 | 否 | 0 | 0 | 3 | 150 | 1 | 50 |

结论：B 实测值不是理论值代入——s250x50 的 12,500 次/渲染、s1000x0 的 1000 个数组/渲染
均为探针实测；C 上逐卡绑定与成员查找均为 0，残余 3 次是 displayGroups 等各种 computed
的合法重算（每次 50 组时 50 次回调），与卡片数量无关。原始 JSON：
out/canvas/{b,c}/probe-s1000x0.json、probe-s250x50.json。

## 3. 待答问题 B/C（真实 App + 真实 Pinia，repeat=5）

方法：s5 探针；只替换事件传输与外部 HTTP（0 延迟可控 Promise 替身）。B 上从 C 最终提交
（b4915067，含 s5 tip fa438163）用 git show 复制 3 个探针文件（untracked），跑完
git reset --hard a3859413 并校验 status 恢复（statusRestored=true，B/C 均 0 dirty）。
计数是真实 pending GET 调用数；stableMs 是真实 performance.now 计时（不含网络 RTT）。

| 场景 | B GET | C GET | B 并发 | C 并发 | B 稳定 ms | C 稳定 ms | 最终组 B/C | 显示 B/C | 最终状态 |
|---|---:|---:|---:|---:|---:|---:|---|---|---|
| 单条 QUESTIONS_CHANGED | 2 | 1 | 1 | 1 | 0.4 | 0.3 | qgrp_new / qgrp_new | true/true | 一致 |
| 已有 300 条展示事件后再变化 | 1 | 1 | 1 | 1 | 1.0 | 2.8 | qgrp_new / qgrp_new | true/true | 一致 |
| 普通无关事件 | 0 | 0 | 0 | 0 | 0 | 0 | (无)/(无) | false/false | 一致 |
| 首读未完成又变化 | 2 | 2 | 1 | 1 | 215.9 | 186.6 | qgrp_new / qgrp_new | true/true | 一致 |
| RESYNC 缓冲重放 | 2 | 1 | 1 | 1 | 97.3 | 90.2 | qgrp_new / qgrp_new | true/true | 一致 |
| 断线重连 | 1 | 1 | 1 | 1 | 0.6 | 0.4 | qgrp_new / qgrp_new | true/true | 一致 |
| >500 缓冲淘汰早期问题变化 | 0 | 1 | 0 | 1 | 0 | 215.3 | (无) / qgrp_new | false / true | B 丢失（缺陷），C 修复 |
| 读取失败后恢复 | 4 | 2 | 1 | 1 | 144.4 | 136.8 | qgrp_new / qgrp_new | true/true | 一致 |
| 恢复失败保留已有问题（C 新增场景） | 0 | 0 | 0 | 0 | 0 | 0 | qgrp_keep / qgrp_keep | true/true | 一致 |
| 收起后同组刷新不重开 | 4 | 2 | 1 | 1 | 102.0 | 91.4 | qgrp_new / qgrp_new | true/true | 一致 |
| 只接事件层（App 外对照） | 1 | 1 | 1 | 1 | 4.9 | 5.4 | qgrp_new / qgrp_new | false/false | 一致 |

判读：B 的双入口（App 展示列表 watch + events 分发处）在单条变化实测 2 次 GET，C 收敛为 1；
B 在恢复缓冲淘汰场景直接丢状态（0 次读取、无组），C 跨内部轮次保留标记并在快照+重放后补读
1 次并恢复正确状态。最大并发全程 1（串行补读保持）。稳定耗时受 100% CPU 负载影响只能参考，
但 C 不劣于 B。原始 JSON：out/questions/{b,c}/probe-*-repeat5.json 与 .log。

## 4. 后端探针（主智能体实测，本报告独立校验）

来源：_qio038-phase1/evidence/lead/before-B-final.json、after-C-final.json。
已校验：两文件可解析、environment（Python 3.11.16/SQLite 3.53.1/repeat 7/sizes/probe hash）
逐字段相同、全部 digestSame=true、比较退出码 0。摘录（完整见 out/compare/backend.csv）：

| 规模 | 路径 | B SQL | C SQL | SQL 降幅 | B ms | C ms | 耗时降幅 | digest 同 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| 1000 | fingerprints | 8001 | 3 | 99.96% | 882.309 | 48.507 | 94.50% | true |
| 1000 | prediction_rules | 8001 | 3 | 99.96% | 956.595 | 37.927 | 96.04% | true |
| 1000 | default | 9003 | 2 | 99.98% | 930.634 | 8.446 | 99.09% | true |
| 500 | fingerprints | 4001 | 3 | 99.93% | 242.650 | 14.688 | 93.95% | true |
| 100 | default | 903 | 2 | 99.78% | 19.538 | 0.665 | 96.60% | true |
| 10 | default | 93 | 2 | 97.85% | 1.007 | 0.218 | 78.35% | true |
| edges | weighted | 89 | 5 | 94.38% | 1.249 | 1.007 | 19.38% | true |
| edges | rewrite | 192 | 5 | 97.40% | 2.590 | 0.990 | 61.78% | true |
| edges | both | 192 | 5 | 97.40% | 3.040 | 1.906 | 37.30% | true |
| edges | after_edit | 75 | 3 | 96.00% | 0.827 | 0.455 | 44.98% | true |

（edges = 12 话题小库 + 开放片段/缺索引/多索引/已结束/同时间等边界组合；全部 digest 相同，
含 recent_1/3/7、expand、explicit、after_edit。）

## 5. 只读审查（s1–s5，A..C 全部提交）

已核对：A= a682b826 → 集成 tip；产品改动仅 8 个文件（interactive.ts、topics.py、retrieval.py、
schema.py、migrate.py、BoardCanvas.vue、BoardCard.vue、App.vue/events.ts/restore.ts/questions.ts 注释）
+ 测试/夹具；未改：package.json/三套锁文件/CI/提示词/工具策略/模型选择/检索权重与召回规模/
SCHEMA 历史迁移/全量测试配置/版本号。迁移只追加 91/92（91 建索引，92=补偿 90 + 新 DDL），
COMPENSATION_VERSION=92，REQUIRED_OBJECTS 登记新索引。

| 提交 | 结论 | 说明 |
|---|---|---|
| 659cf471 + a3859413（s1） | 最小变更、测试收紧 | 生产 diff 与任务书指定补丁逐字一致（failed 且已被覆盖时不提前 return，走统一结算）；R25 断言由「≤4 次」改为「恰好 3 次 + 3 秒后不得第 4 次」（更强）；新增 qio038-board-late-failure.test.ts 先红后绿。 |
| 62973eda + cee792ed + 903cc14a（s2） | 等价性设计合理，有两点风险 | 批量 3 条 SQL、_assemble 单/批共用、空话题保留、缺索引片段占名额、last_activity 仅在选中已关闭片段时填；迁移只追加。风险见下。 |
| f407107f + 621ce9f8（s3） | 未改排序/权重/召回 | 亲和权重==0 时完全跳过指纹计算（按实例 config，不写死）；非零时同一份批量分数复用；改写优先用已加载项、显式提示少量时仍走单话题轻量入口；结束话题改读 Node.meta，记忆仍可召回。生产路径未退回逐话题 list。 |
| fc90dda5 + 734672ac + 643a12fd（s4） | 只删两项绑定 + props + groupNameOf | groupIdOf 复用 groupIdByCard；映射改为「跳过删除组、首个有效成员」，与 groupOfCard 一致；保留 displayGroups/工具栏/入组退组菜单/线段/锚点；未做虚拟化、DOM 简化、动画禁用。 |
| 9d105757 + 258bbbf4 + 049ad1bd + 429eff28（s5） | 单入口 + 跨轮标记；实测验证 | App 的唯一扫描 watch 删除，普通事件只由 events 分发处刷新；恢复期设置 resyncQuestionsChanged/Dropped/Replayed，跨 do/while 轮次保留，仅在「有效快照 + 按序重放完成且变化未被重放覆盖」时补读 1 次；恢复失败不清空已有问题（C 探针场景验证）；refreshInFlight/refreshAgain 串行保持。 |

风险/待观察（不阻塞验收，但建议主智能体知悉）：
1. topics.py：单话题路径 SQL 由「无显式次序」改为 ORDER BY created_at DESC, rowid ASC，
   索引行读取加 ORDER BY rowid。仅同一 created_at 的截断次序可能变化；s2 用 golden fixture +
   证据（probe_tie_order_A.json）声称与 A 实测一致。建议后端全量时保留 topics_fingerprint
   等价性用例（含 recent_n=-1/0/1/3/5/7 与同时间截断）作为守门。
2. 迁移 92 依赖 _dedupe_statements 汇总迁移 90 的补偿语句；若历史 90 语句集合以后变化会影响 92，
   但历史迁移禁改规则下可接受。版本已登记但索引缺失的自愈由 REQUIRED_OBJECTS 覆盖，迁移测试已加。
3. test_questions_recovery.py 把固定 ==90 改成 latest==COMPENSATION_VERSION 且 >=90：
   版本前进的必要调整，不是把失败改通过；但它让「未来版本号」不再被该用例钉死，属可接受的弱化。
4. s5 恢复补读在 connect / RESYNC 等任何恢复入口都可能多 1 次 GET（仅当恢复期间发生过待答
   变化且被缓冲淘汰）——设计如此，探针场景验证唯一性；若担心重连抖动放大请求，可后续观察。
5. 未发现「改测试来掩盖产品失败」：新增测试均先在基线跑红（s1/s4 自述 + 我们探针独立复现计数），
   既有 R25 是收紧；唯一修改的既有断言见上。

## 6. 未完成项 / 局限（如实）

- 画布只完成 s1000x0（B/C 各 5 轮）；s500x100/s1000x200 未完成（原步数下单场景 15-40 分钟，
  时间窗口不足，只归档了部分/异常轮：out/canvas/_anomalous/ 下 b-20261214T0220、
  s1000x0-pair1、s1000x0-pair2、b-s500x100-partial）。分组场景（真正体现逐卡成员查找收益）没有
  B/C 帧时间数据，模板计数已用独立探针证明 B=12,500 次/渲染 → C=0。
- 画布绝对毫秒受后台负载污染（100% CPU、HnPCAIService、全量测试），两配对方向相反；
  本报告不把任何帧时间差异当收益。可复现的收益是「计数归零」而不是「FPS 提升」。
- 模板计数用未压缩构建（为拿到可读调用栈），绝对值与生产构建不同，只用于计数，不参与计时。
- 提问探针 stableMs 是 0 延迟 HTTP 替身下的真实调度耗时，不含网络 RTT/真实模型响应；
  测量时 CPU 100%，只能作为同环境对照，不能当用户感知延迟。
- 只验证了 Edge headless Chromium，未验证 Windows 桌面 Tauri WebView2 的绝对性能。
- 内存只报告 JS 堆已用/总量与 DOM 节点数（CDP Performance 指标），不是分配总量。

## 7. 产物与复跑

- 原始数据：out/canvas/{b,c}/（raw/summary/profile/environment/截图/probe-*.json）、
  out/questions/{b,c}/（probe-*-repeat5.json + .log）、out/env/（每次负载快照 + 后台采样 CSV）、
  out/canvas/_anomalous/（异常轮，未丢弃）、out/compare/（compare.md/json + canvas.csv/
  questions.csv/template-counts.csv/backend.csv）。
- 可提交工具 bundle：verify/commit-tools/（canvas-harness 模板 + cdp/run-canvas/run-probe/
  run-questions/compare + env-snapshot + README，路径已参数化，无机器私有绝对路径）。
- 复跑：见 commit-tools/README.md；画布单目标入口 verify/driver/run-canvas-target.ps1，
  B→C 背靠背入口 verify/driver/run-bc-canvas.ps1，提问入口 verify/driver/run-questions.mjs。
