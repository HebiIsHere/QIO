# QIO 0.3.8 Phase 4A1 修复轮（R1–R5）证据说明

日期：2026-12-19（Asia/Shanghai）。分支：`perf/qio-038-phase4a1`。

- 基线 B：`6cf0415ed1be449a15841e0572394e5133f96cc9`（Phase 3B 验收尖端）。
- A1 原生产提交 S：`a66a6863fa9d790d3299c9facc76405265ea3521`。
- 本轮开工远端 HEAD：`d49adaef19534e49247862d240143b2145dd48da`（S 之后仅测试与文档）。
- 本轮生产修复提交 T：`0efb1a67f7272aa30b5eea6140c204f139b7fbae`（`fix(board): repair Phase 4A1 shared image lifecycle and content versions [skip ci]`）。
- 最终文档提交 H：见推送后 `git log` / 最终答复；本目录与报告在 H。

## 1. 修复范围

| 项 | 修复 | 关键文件 |
| --- | --- | --- |
| R1 | 池事件增加 `target`（attachment/board/scope）；显式 retry 实际移除墓碑时同步 `subscribeRecovered`；relocated/refreshed 统一走失效逻辑并始终广播；BoardCanvas 将 recovered 仅映射为 `clearBlockedAttachment(id)`，并清该附件 failures/retryAfterUnblock；真实 401/403 先 `resetBackend()` 再抛错时保留原始错误并重新阻塞；连接重置保留当前认证域已确认终态阻塞，真正 accessScope 变化仍全清 | `boardImageResourcePool.ts`、`attachmentScheduler.ts`、`BoardCanvas.vue`、`backend.ts` |
| R2 | `PreviewImageAcquireOptions.sizeLimitBytes`、`ThumbnailSourceRequest.sizeLimitBytes` 透传；封面/轻量按消费者限额拒绝且不保留超限 Blob；合法 detail 不受损；`BoardImageSizeLimitError` 映射可读超限文案并保留打开原图能力 | `attachmentPreview.ts`、`CardAttachmentPreview.vue`、`BoardCanvas.vue`、`attachmentScheduler.ts` |
| R3 | 图片版本计算移出事件循环：专用有界执行器 active≤2、准入≤8（排队≤6），超额保守空版本；普通 GET/verify 均 await；取消/失败/变化保守不复用；GET 成功用同句柄不可变 bytes 快照，verify 不返回正文 | `server.py`、`attachments.py`、`file_identity.py` |
| R4 | 原图池与缩略图缓存生命周期解耦；整板/scope 事件无条件广播；调度器 `resetBoardResources` 同 boardId 全清并 generation++，旧迟到 source/decode 不写回、lease/resource 恰好释放一次；`resetBackend()` 同步广播 `qio:backend-connection-reset`；普通 LRU 淘汰不误删合法缩略图 | `boardImageResourcePool.ts`、`attachmentScheduler.ts`、`BoardCanvas.vue`、`backend.ts` |
| R5 | 历史副本与源引用统一按当下真实内容摘要 + 当前 identity/stat 计算版本；不再用登记 sha 代替；同长度原地篡改并恢复 mtime 必换 token；计算期间变化/失败返回空版本 | `attachments.py`、`file_identity.py`、`test_phase4a1_image_content_version.py` |

## 2. 定向回归（全量测试 0 次、CI 0 次）

基线 RED 证据（d49adaef）：A 新池矩阵 15 failed/15；B 首版真实挂载 2 failed/2（R1 症状；R2 第二项为夹具 Blob 转换错误，修正后通过）；C runtime 11 failed/11；D 后端独立 4 failed/8 passed；D 前端独立 9 failed/1 passed。

最终 GREEN（T=0efb1a67）：

- 原四个 A1 前端文件：4 files / 115 tests passed（`green-original-four-final.log`）。
- A 新池/调度器矩阵 + 原池 + 原缩略图集成：3 files / 100 tests passed（`green-a-frontend-final2.log`）。
- B 真实 BoardCanvas 组件矩阵：1 file / 12 tests passed（`green-b-frontend-final6.log`）。
- D 独立前端两文件：2 files / 14 tests passed（`green-d-frontend-final.log`）。
- 后端 runtime：11 passed（`debug-runtime-timeout.log`）；D 后端独立：12 passed（`green-c-independent-final.log`）；原后端五个定向文件：56 passed（`green-backend-oldreg-final2.log`）。
- `vue-tsc --noEmit`：exit 0（`typecheck-vue-tsc-final2.log`）。
- 唯一前端定向测试合计 166 项（115+25+12+14）；后端定向 79 项（11+12+56）。未运行全量前端/后端测试、CI、60 分钟耐久、真实模型。

## 3. 性能复核（S→T 与 B→T 分开）

### 3.1 真实 Edge 前端网络/体验（共用 T 后端，不能当完整后端对比）

复用原 A1 夹具（11 个文件 SHA 全匹配）与场景定义；每版本每场景 1 预热 + 3 正式，交替采集；25/25 样本有效。

| 场景 | B→T 基线 B 中位 | B→T 候选 T 中位 | S→T 基线 S 中位 | S→T 候选 T 中位 |
| --- | --- | --- | --- | --- |
| A 同附件 8 卡 | 8 次完整读取 / 19,433,408 B / 0 verify | 1 次 / 2,429,176 B / 0 verify | 1 次 / 2,429,176 B / 0 verify | 1 次 / 2,429,176 B / 0 verify |
| B 平移离开返回 | 总 12 次 / 29,059,184 B；返回额外 4 次 | 总 8 次 / 19,375,639 B；返回额外 0 次；4 verify | 总 8 次 / 19,375,639 B；返回额外 0 次；4 verify | 总 8 次 / 19,375,639 B；返回额外 0 次；4 verify |
| C 两轮缩放往返 | 累计 41 次 / 99,301,518 B / 0 verify | 累计 8 次 / 19,375,639 B / 24 verify | 累计 8 次 / 19,375,639 B / 24 verify | 累计 8 次 / 19,375,639 B / 25 verify |

- B→T：A 完整读取 8→1、字节 −87.5%；B 返回额外完整读取 4→0；C 完整读取 41→8（≤12，目标 8）。D 详情 T：0 次额外完整读取、4 次 verify、原图 1200×6000。
- S→T：网络次数/字节不变（A 1、B 8、C 8），无额外网络退化；计时中位数在噪声范围内（A 4070→3679 ms，B 返回 1034→1035 ms，C 返回 882→906 ms）。
- 限制：两组浏览器探针的 B/S 与 T 共用同一个 T 后端，因此只用于前端网络/体验复核，不描述为完整后端性能对比；D 独立审计脚本因 raw 未记录逐样本 backend identity 返回 exit 3（identity_missing 19），该限制保留。

### 3.2 版本匹配后端摘要基准（S 源码 vs T 源码，真实 uvicorn）

同一基准脚本、8 MiB 真实文件、受控慢摘要 150 ms、并发 12；S 用 a66 快照源码，T 用 0efb 源码。

| 场景（8 MiB） | S 窗口 ms | T 窗口 ms | S 摘要线程/峰值 | T 摘要线程/峰值 | S 摘要调用 | T 摘要调用 |
| --- | --- | --- | --- | --- | --- | --- |
| get-single | 9117.33 | 8069.80 | qio-bench-uvicorn / 1 | qio-image-digest_0 / 1 | 1 | 1 |
| verify-burst（12 并发） | 4530.27 | 2301.89 | qio-bench-uvicorn / 1 | qio-image-digest_0/1 / 2 | 12 | 12 |
| get-burst（12 并发） | 52051.10 | 10080.03 | qio-bench-uvicorn / 1 | qio-image-digest_0/1 / 2 | 12 | 10（2 个按准入上限保守空版本） |

- S 的 `digest_on_server_loop_thread` 为 1/12/12；T 全部为 0。T 的 32 MiB 场景：get-single 31168.76 ms（1 摘要）、verify-burst 2350.05 ms（10 摘要，2 空版本）、get-burst 43396.40 ms（10 摘要，2 空版本）；摘要峰值均 ≤2。
- 摘要读取量估算（digestCalls × 文件字节，摘要内核完整读文件；不含 HTTP 响应读取）：8 MiB get-single S/T 各 8 MiB；verify-burst S/T 各 96 MiB；get-burst S 96 MiB、T 80 MiB。HTTP 响应字节另计（get-burst 12×8 MiB=96 MiB；verify 响应仅 1356 B，但磁盘摘要读取仍为 96 MiB）。
- 限制：S 完整基准只覆盖 8 MiB；32 MiB S 运行被外层时限截断，未作为完整数据。S/T 基准各出现一次 harness setup 的 SQLite 线程警告（脚本在主线程 seed 后启动 uvicorn），摘要 worker 不访问 SQLite；日志与 JSON 保留。

## 4. Windows 轻量验收（真实 Tauri Release + WebView2）

- 构建：T 前端 dist（tree sha `f18dc0ed…`）+ T 后端 PyInstaller sidecar（SHA `fa88392a…`）+ Tauri Release exe（SHA `04bcd80a…`）；隔离用户数据、WebView2、模型缓存、TMP 与文件基线。
- 基础验收 `desktop-summary.json`：`ok=true`、`errors=[]`、`pageErrors=[]`、`cleanup.clean=true`；普通加载、平移返回 0 额外完整读取+4 verify、缩小轻量绘制 19 卡/0 DOM 图卡、放大恢复 0 完整读取+10 verify、详情 1200×6000/0 完整读取+1 verify、删除重复引用后另一引用正常、切换对话重进状态一致；6 张截图。
- 定向验收 `targeted-desktop-summary.json`：`ok=true`、`errors=[]`、`cleanup.clean=true`；真实 409 后 3 张同附件封面均出现重试按钮，逐张显式重试后 6 张封面恢复；缩到 0.259 轻量画布绘制 6 卡/3342 非空像素/0 DOM 图卡；真实后端 relocate 后重进 6 张封面恢复，再缩到轻量绘制 6 卡/3409 非空像素；6 张截图。
- 说明：首次 Tauri 尝试因验收环境 TMP 不可写、`QIO_DB_BASELINE` 被本地 runner 过滤、带空格路径解析等夹具问题失败，均未计为产品结果；最终通过使用隔离文件基线、克隆内可写 TMP 与本地 runner 修正。未修改真实用户数据/注册表；自有进程树清理无残留。

## 5. 未验证与仍存问题

- 未运行全量前端/后端测试、CI、60 分钟耐久、NSIS 安装包/升级、真实模型调用；未合并 main、未创建 Release、未修改版本号/更新源/依赖/迁移/样式。
- 浏览器探针共用 T 后端，不能当完整后端对比；D 独立 raw 审计因缺逐样本 backend identity 未通过（exit 3），保留为限制。
- S 后端 32 MiB 基准不完整；S/T 基准有 harness setup SQLite 线程警告；T get-burst 12 并发中 2 个按准入上限保守空版本（符合设计，非失败）。
- 真实 Windows 定向场景中，一次显式重试只恢复被点击的封面；同附件其它封面保留各自重试入口，逐张点击后全部恢复（符合“仅解除对应附件阻塞、不自动刷新其它卡”的契约）。
- 未做真实多用户/网络故障注入；未做安装版升级；未做 60 分钟耐久。
- D 独立复核指出：T4 `ownedTree` 采集有 `'Process' object has no attribute 'info'` 缺口，不能宣称完整进程树/内存取证无缺口；定向桌面摘要无网络计数，只能证明真实桌面 UI 状态，不能独立证明零隐藏网络读取；B/C/D raw 为窗口汇总而非逐请求事件重放，abort/failed 明细不足；R3 基准各一条 setup SQLite 线程警告且无内存结论。详见 [independent-review.md](independent-review.md)。
