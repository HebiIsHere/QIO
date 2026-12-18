# QIO Phase 4A1（图片资源共享）独立验收复核

- 复核对象：`D:\qio-dev\worktrees\qio-p4a1-lead`，分支 `perf/qio-038-phase4a1`，HEAD `6cf0415ed1be449a15841e0572394e5133f96cc9`（未提交工作区）。
- 复核方式：只读审查 `git diff/status/grep`、新文件全文、冻结契约 `.tmp/phase4a1-contract.md`、探针脚本，并用 Python 对最终 `raw.json`/`performance-summary.json` 独立重算（未运行 vitest/pytest/build/浏览器，均由 Lead 串行执行；未修改生产/测试/探针）。
- 最终证据来源：**`D:\qio-dev\QIO_Phase4A1_Acceptance\probe-final2`**（`raw.json` 541,640 B，`meta.json`、`performance-summary.json`、`probe-final2.log`；`createdAt=2026-12-19T02:10:48.415+08:00`，`finishedAt=2026-12-19T02:16:40.927+08:00`，25 样本全部 `valid=true`，`errors=[]`；T 树 `fc3e0e97…`，`distBytes=20,148,966`）。其前一轮 `probe-final`（T 树 `7140c233…`）因超限构造后生产重试键修复已**被取代**，本报告不引用其数值；`probe-A/BCD/CD/C2` 为早期试跑，不引用。
- 本复核唯一写入：`docs/performance/phase4a1-data/independent-review.md`（本文件）；工作树其余新增由 Lead/其他 agent 产出，本次未改。

## 1. 结论摘要

**结论：主功能/契约验收有较强代码与单测证据；最终探针达标。建议可进入下一阶段（Phase 4B）但把 F1/F2/F3 登记为合入后优先修补项或合入前小修，不得对外宣称“所有失效/重试场景全部端到端通过”。**

| 审查项 | 结论 |
| --- | --- |
| 后端版本头/verify 授权与状态码等价、CORS | 通过（代码审查+后端测试静态审查）：allow 之后才算 version；401 middleware、403/404/409 均在 version 之前；CORS 仅 expose 一个响应头。 |
| 共享键/跨板/scope/令牌隔离 | 通过：key 只含 boardId+accessScope+attachmentId；无 cardId/几何/缩放/card.version；scope 是 base+token+generation 的单向指纹。 |
| 失效/verify/终态墓碑（blocked tombstone） | 主路径正确；发现 **F1（中）**：封面/详情显式重试只清池 blocked、未清调度器 `blockedAttachments`，Lite 路径可能一直返回 null。**F2（中低）**：池化封面的消费者 `sizeLimitBytes` 未传给池，超限真实字节不会在拒绝时从池缓存移除。**F3（中性能）**：源引用每次 GET/verify 在事件循环同步全量 sha256。 |
| 测试质量 | 较扎实（后端 11 个测试函数/参数化后 20 个节点、134 处 `assert`；前端 4 新文件 115 `it`、1,113 处 `expect`），**未执行**；少数源码文本匹配与 OR 弱断言见 §4。 |
| 最终探针 | 达标：仅计浏览器网络层。A 8→1；B 归还额外 4→0 +4 verify；C 40→8 完整读（≤12）+24 verify；D 详情 0 额外完整读、1200×6000 原始像素；基线 B 4 次额外读、40 次读均独立重算一致。 |
| 新依赖/迁移/版本/工作流/样式 | 均未发现。 |

> `valid=true` 只代表功能/视觉/板面状态有效，**不包含读次数目标断言**（§2.4）；达标由本报告独立重算得出。

## 2. 最终探针 `probe-final2` 独立审计（全部由 raw.json 重算）

### 2.1 样本顺序/数量/warmup
- raw 25 样本（D：`orderIndex=-1`）；正式 24 个 + D 1 个；`formal_schedule()`（probe:1174–1181）为每场景 `B warm, T warm, B1, T1, T2, B2, B3, T3`，warmup=round0；每版正式 n=3，D 仅 T、无 warmup。
- `performance-summary.json` 的 `n`：六组均 `formalValid=3, formalAll=3, warmupValid=1`。脚本只汇总 `valid` 样本（probe:1187），本次无 invalid 被剔除；我重算 summary 的每个 `raw`/`warmups`/`D` 字段与 raw **0 处不一致**。工作树紧凑 `performance-summary.json` 的 `acceptance` 全部为 true（`A_shared8_oneRead`、`A_bytesReductionAtLeast80`、`B_panReturnZeroExtraFullReads`、`C_targetAtMost12`、`C_ideal8`、`D_detailNoExtraFullReads`、`allFormalValid`、`allSamplesValid`），与我的 raw 重算一致；`comparison` 的减少百分比（A −87.5%、B −33.32%、C −80.0%）是描述性中位数算术，不是统计显著性结论。
- T 构建：`distTreeSha256=fc3e0e97…`、`distBytes=20,148,966`、`distFileCount=429`；B 基线：`015b13e3…`、`20,114,318`、`429`（meta）。`phase4a1_summarize.py` 于 02:20:51 生成的紧凑证据（`performance-B.json/performance-T.json/environment.json/build-identity.json/performance-summary.json`）随后出现在工作树；我核对其 `medians`、`n`、`acceptance` 与 `probe-final2` raw/summary 一致。`environment.json` 注明浏览器探针使用 `QIO_DEV_INSECURE=1` 的 harness transport，生产认证强制另由后端测试与桌面真实 sidecar 证明；`build-identity.json` 的 `productionCommit`/`finalDocsCommitH` 目前为 null。

### 2.2 最终数值（正式样本中位数；方括号 min..max；warmup 单列）

| 场景-版本 | 完整内容读(200) | 字节 | verify(200) | metadata | cancelled | failed | warmup 读/verify |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A-B | 8 [8..8] | 19,433,408 | 0 | 0 | 1,1,1 | 0 | 8 / 0 |
| A-T | **1** [1..1] | 2,429,176 | 0 | 0 | 1,1,1 | 0 | 1 / 0 |
| B-B | 12 [12..12]，归还后额外 **4** | 29,059,184 | 0 | 0 | 1,1,1 | 0 | 12（额外4）/ 0 |
| B-T | 8 [8..8]，归还后额外 **0** | 19,375,639 | **4** | 0 | 1,1,1 | 0 | 8（额外0）/ 4 |
| C-B | 40 [40..40] | 96,860,184 | 0 | 0 | 3,3,3 | 0 | 40 / 0 |
| C-T | **8** [8..8] | 19,375,639 | **24** | 0 | 1,1,1 | 0 | 8 / 24 |
| D-T（n=1） | **3**（仅 initial；详情全程 0 额外） | 2,810,497 | **4** | 0 | 1 | 0 | 无 |

独立字节核对：每样本 `contentBytes` 等于其 `contentPaths` 中附件 `meta.uploaded/attachmentInfo[*].size` 之和（25/25 一致）；A-B 8×`img01`(2,429,176)=19,433,408，A-T 1×；B/C 每次 8 张不同图=19,375,639；B-B 归还后 4 次 img01..04 合计 9,683,545；C-B 40 次=initial 8 + zoomOut1 8 + zoomIn1 12 + zoomOut2 0 + zoomIn2 12；D initial `img01`+long(41,531)+portrait(339,790)=2,810,497。`contentVersionsObserved`：A-B 仅 img01 一个版本号且 8 次相同，A-T 1 个；B/C 每次观察 8 个不同版本号；D 3 个。

### 2.3 场景逐项
- **A（8 张同附件卡）**：B 8 次全为同一附件 img01 的 `/content`，T 1 次；`contentEvents` B=8 / T=1，全部 status 200；两版 8 行均 `blob:` 源、`naturalWidth/Height=3200×2400`、mounted=8、imagesOk=true。T 的 1 次读来自浏览器网络事件（非应用 stats）；该结果同时是版本头 CORS 可读的运行时旁证（拿不到 `X-QIO-Content-Version` 时池不可复用，应出现多读）。A-B/T openToReady 中位数 6443.21 vs 2614.16 ms（仅描述性）。
- **B（平移卸载/返回）**：所有样本 `panAway` 均 `row1Unmounted=true`、`row2StillMounted=true`（mounted 共 28 个，row1 4 张移除），`return` 时 8 张 image cards `imagesOk=true`、恢复 scale=1；返回窗口 B 4 次内容读/0 verify，T 0 次内容读/4 verify（img01..04 各一，全 200）；`extraFullContentReadsAfterReturn` B 4/4/4、T 0/0/0（warm 同向）。返回就绪中位数 B 2622.18 vs T 1006.24 ms（B range 2365.08–2622.69，T 958.17–1011.47）；`returnImagesReadyFromInputEndMs` B 1384.72–1668.88 vs T 14.2–22.31 ms。
- **C（两次滚轮缩放往返）**：T 三正式样本分步均为 `reads=[8,0,0,0,0]`、`verify=[0,8,8,0,8]`，总 **8 完整读 + 24 verify（≤12）**；每阶段 verify 均 8 个不同附件、全 200。B 为 `reads=[8,8,12,0,12]`（三正式相同，总 40）；B 的 zoomOut2 总有 2 个 `status=0, aborted=True` 的 img03/img04 内容请求（`net::ERR_ABORTED`），故 cancelled=3（初始 1 + 这两次），但 `fullContentReads` 只计 200 响应，B 总仍 40。两次 zoom-out：scale=0.29、`mountedImageIds=[]`、`litePaintedCount=32`、`liteImagePaintedIds=8`、画布采样非空/多色；两次 zoom-in：scale=1、mountedImageIds=8、imagesReadyOk=true；最终 `finalImagesReady=true`。T 的 8 次读全在 initial。zoomReturn 中位数 B 5810.0（5637.75–6390.55）vs T 601.82（583.48–614.56）ms。
- **D（仅 T，1 样本）**：initial 3 读；`detailOpen1` 0 完整读 + 1 verify，detail open/ready、`src=blob:http://127.0.0.1:60753/…`、`naturalWidth=1200, naturalHeight=6000`、`shape=1200×6000 像素（原比例）`；`detailClose` 0 完整读 + 1 verify、`closed=true`、`coverImagesReady=true`；`detailOpen2` 0 完整读 + 2 分步 verify、同样 1200×6000；`restore` 0 完整读；样本总 `network` 仍 3 完整读/4 verify/0 metadata。detailReady 150.91/116.71 ms（单样本描述性）。**无 B 版 D 对照、无 warmup**：只能称 T 符合目标，不能量化相对基线收益。

### 2.4 板面状态、有效性、事件去重
- 全部 25 样本 `boardState.noExtraBoardWrite=true`、`sameBusinessStateAsReset=true`。同组终态 `seq` 等于 `afterResetSeq`：A 1/3/6/7（B）、2/4/5/8（T）；B 9/11/14/15 vs 10/12/13/16；C 17/19/22/23 vs 18/20/21/24；D 25。同场景跨版本 digest 相同（A `38bf3168…`，B `388c1ced…`，C `c5b6b6fc…`，D `a5d58a6f…`）；不同场景 digest 各异。**这是终态断言**（不代表计时窗内外没有其它写操作）。
- **D 分步窗口重复**：`detailClose` 与 `detailOpen2` 的 `network.verifyReads` 各自为 1 和 2，但两者之和 5 ≠ 样本总 4：close 的窗口起点 `t_detail_ready` 早于 verify 时间戳（1797617798.5878727），而下一阶段 `events_since(t_close)`（`t >= t_start`，probe:246–247）把这 1 条 verify 同时算入两阶段。按全导航窗口唯一事件去重为 4，D 汇总 4 正确，**分步计数不可直接求和**；C 的 `cumulative*` 取自全窗 `t_nav0`，不受此影响。
- **`valid` 不验证性能目标**：`sample_A/B/C/D` 只对图片就绪、挂载、失败请求、板面状态、Lite 画布着色等写 `invalidReasons`（probe:922–929、993–1002、1037–1038、1056–1065、1154–1168）；`sample_C` 注释明说“target check in summary only”，`summarize()`（probe:1183–1209）只汇总不断言。因此不能用 `valid=true` 代替 A 8→1、B 额外 4→0、C ≤12 的验收；且 `summarize()` 静默丢弃 invalid（本次 n 全相等，无影响）。
- **中止/失败明细缺口（低）**：raw 的 `network` 只留 `cancelledRequests` 计数，`evidence/events` 仅保留有响应的 content/verify/metadata（probe:249–268）；failed/aborted 事件未保存 URL/kind/阶段。所有正式样本都有 `cancelledRequests=1`（C-B 为 3，其中 2 个明细可见为 zoomOut2 img03/img04）；初始的 `cancelledRequests=1` 无法从 raw 得知对应哪个请求。因 `fullContentReads` 只统计 200 响应（probe:250–251），**中止的 content GET 不计入完整读/字节**；若 T 曾有发起后中止的内容读取不会体现在 0/额外读/8 里。建议 Lead 说明该 1 次取消来源或未来保留 failed 事件明细。

### 2.5 计时/内存口径边界
- 计时是 Playwright 宿主机 wall-clock：`openToReadyMs` 从点击进入互动模式的 click 到全部 image 就绪+2rAF（probe:831–833、861–863）；`returnImagesReadyMs` 从拖拽开始、`zoomReturnReadyMs` 从最终 zoom-in 首 wheel 起算；`wait_quiet_network` 至少 0.25 s 等待且静默 0.45 s（probe:839–849），不计入 `readyMsFromWheelStart` 但纳入 `elapsedMsIncludingQuietWait`。n=3，无置信区间/显著性；仅方向性。
- 内存 `snapshot_memory()`（probe:632–644）只取 CDP JS heap `usedSize/totalSize` + Performance metrics + DOM counters + 当前 DOM 中 `blob:` img src 唯一数；**不是进程 RSS/原生解码位图/GPU 内存**。正式样本 `jsHeapUsedBytes`：A-B 13.14–21.10 MB、A-T 17.33–19.60 MB、B-B 13.84–23.75 MB、B-T 17.41–23.86 MB、C-B 16.78–22.47 MB、C-T 12.09–19.85 MB；D-T 14.58 MB。区间重叠大且仅 3 点，不能宣称更省内存；`blobUrls` 快照为 8（D 为 10）仅说明此刻 DOM 绑定，不是 `revokeObjectURL` 无泄漏证明（泄漏证据来自代码/单测）。final2 raw 未记录 `process_tree_memory`；部分样本 `domCounters.documents=3` 提示同浏览器多文档仍在，不能当作干净堆对比。

## 3. 代码审查发现（按影响排序）

### F1（中风险；建议合入前小修或紧接着修）显式重试只解除池墓碑，调度器 `blockedAttachments` 仍阻塞 Lite
- 池在 401/403、404、409(pending_approval 或其它 409) 等终态时写入 `blocked` 并 `emitInvalidated`（pool:330–343、908–919、1156–1170、1236–1274）；BoardCanvas 把 `deleted/auth/missing/approval/revoked` 映射为 `thumbnailProvider.invalidateAttachment(id,{blocked:true})`（BoardCanvas:363–382）。调度器把它加入 `blockedAttachments`，`obtain()/getForCard()` 直接返回 null（scheduler:637–679、682–684、768、806、812、824）。
- cover 的 `retryPreview()` 与 detail 的 `retryImageDetail()` 只 `pool.retryAttachment(id)` 再 `forceRefresh`（CardAttachmentPreview:463–485；CardInlinePreview:469–480）；池的 `retryAttachment` 只 `blocked.delete(id)`，不发失效/已恢复事件（pool:1510–1514）。**`clearBlockedAttachment()` 在仓库中无任何生产调用方**（仅 scheduler 定义/自测；`provider.refresh()` 只在旧 `sharedImageCard` opt-in 分支与测试里，正常卡片不启用）。
- 结果：终态 403/404/409 后用户点封面/详情的“重试”，DOM 封面或原图可恢复，但同一附件的 Lite 缩略图仍永久 blocked（缩小后的 canvas 空白/不请求），直到换板/整板 reset；与“显式重试后可恢复”的半边承诺不符。探针 A/B/C/D 没有任何终态阻塞与重试样本，25 样本全绿**未覆盖**此路径。建议：让 provider 订阅池被显式重试，或由 BoardCanvas 暴露 `retryAttachment(id)`（先 `pool.retryAttachment` 再 `provider.clearBlockedAttachment(id)`/`refresh`），并补“403/404/409 → 重试 → Lite 重绘”的集成测试。

### F2（中低风险）池化封面的消费者 `sizeLimitBytes` 未传给池
- 契约/池明确支持每消费者字节上限（pool:66–77、606–627、931–938、1396–1399），但 `PreviewImageAcquireOptions` 无该字段（attachmentPreview:317–347），`startPooled()` 构造 acquire 不传（attachmentPreview:580–605），`CardAttachmentPreview.vue:289–310` 只透传 identity/purpose/priority/signal/revalidate/forceRefresh。
- 实际影响：meta.size 可信且超限时 `start()` 的预检确实在 acquire 前拦截（attachmentPreview:631–641）；但 meta.size 缺失/过期时，池会完整读取并把超限 Blob 放入可复用条目（`completeRequest` 的 retainable 只看 contentVersion、budgetBytes、maxEntries、accepted，pool:939–975、976–990），组件拿到 lease 后按真实字节拒绝并只 release 自己这一份（attachmentPreview:483–510）。界面不会显示超限图，但（a）错误文案“已停止生成缩略图并释放已读入的字节”与实际不符；（b）超限条目留在池缓存到 LRU/预算淘汰，后续相同 acquire 仍会租给同一消费者再被拒。`phase4a1-image-lifecycle.test.ts:595–628` 用假 lease 只验证“拿到后拒绝”，未断言池收到 sizeLimit 或不保留。建议透传 `sizeLimitBytes` 并 patch 池的保留判定，补测试。

### F3（中性能风险，未被探针规模覆盖）源引用每次 GET/verify 在事件循环同步全量 sha256
- `image_content_version()` 对 source ref 每次调用 `content_sha256(target)`（attachments.py:4750–4752），`attachment_content` 是 `async def` 路由却在事件循环直接同步调用（server.py:2284–2289，verify 与默认 GET 均走）；文件随后还会被 `FileResponse` 再读一遍。探针仅 2.4 MB JPEG，24 次 verify 全 200；但源引用可为 >100 MB 或网络/慢盘，单次 verify 会阻塞事件循环影响其它 API/并发 loading。`file_identity.content_sha256` 是同步 `open/read` 循环（file_identity.py:521–534）。建议用 `anyio.to_thread.run_sync`/`asyncio.to_thread` 或分块让出，并补大文件/并发 verify 基准。
- 副本分支用记录哈希+当前 stat/身份（attachments.py:4754–4756），契约明确无需重算：若副本被同身份、同 size、且 mtime 被恢复的就地篡改，token 不变；源引用不受此限（每次哈希当前字节）。`test_copy_version_reflects_current_path_stat_and_identity`（480–524）验证 mtime 改变与同字节换文件，未验证该残余场景——应在安全限制中写明，不可说“副本内容始终被验证”。

### F4（低，脚本/报告口径）与 F5（低，测试）
- F4 已见 §2.4/2.5：aborted/failed 明细未写入 raw；`valid` 不校验读次数；`summarize()` 静默只取 valid；D 分步边界重复 1 条 verify（总数正确）；D 仅 T 单样本；每样本初始 `cancelledRequests=1` 未归因。建议外部性能说明避免“零中止/零失败事件”的绝对表述。
- F5 见 §4：4 个“源码级契约”测试不挂载真实 BoardCanvas/BoardCard；两处 OR 断言几乎恒真（thumbnail-integration:924、948）；`verify unchanged=false` 联调测试接受 fetch 1 或 2 次两条分支（925–932），应视为弱路径不够强。

### 已核对无问题（供复核引用）
- **共享键**：`encodeKey(boardId,accessScope,attachmentId)` 只这三项（pool:373–376），`attachmentVersion/sourceRevision` 仅写入 lease identity 供展示，绝不入键（pool:45–53、558–571）；`resolveBoardId` 拒绝跨板/空白板（pool:1336–1346），带 `boardId` 的池拒绝其它板（140–141、1419–1443）；不鉴权即不读取（先 block/scope 再 network，1381–1382、1427–1428、1435–1443）。`resolveAttachmentAccessScope()`=base+token+generation 混合的单向 `scope:<hex>:<gen>`（backend.ts:151–163），`resetBackend` 增 generation（backend.ts:117、139–142）；scope 变化 `ensureScope()` 触发 `invalidateAllInternal('scope')`、generation++、清 blocked/在途/旧租约（pool:1327–1341、1276–1311），旧在途结果按 generation/inflight 丢弃（809–811、831–835、1092–1101、1110–1115）。
- **verify/新鲜度**：复用先查消费者 `sizeLimitBytes`；`purpose='detail'` 或 `revalidate:true` 强制 verify，否则 `now-verifiedAt <= reuseFreshMs(300 ms)` 新鲜命中；否则每条目单 `verification` 合并等待者，并发 verify ≤2（pool:1104–1220、1370–1417）。`unchanged=false` 使旧条目 retire 并通知 changed（不阻塞），等待者转去完整重读（1140–1155）；终态 verify 错误阻塞并拒绝等待者（1156–1168）；瞬时 verify 错误只拒绝等待者、保留旧条目下次重试（catch 内仅在 terminal 时 invalidate）；无 `contentVersion` 响应只 co-join 不保留（939–945、976–990）。
- **终态墓碑不被 lite 绕过**：正常路径 cover/detail/lite 都走 `pool.acquire` → `acquireLocked` 锁内先查 blocked（pool:1381–1382），并行 scope 解析前的 `earlyBlocked` 预查（1427–1428）；blocked 后再次 acquire 无网络即抛存储错误。调度器 `getForCard/obtain` 也有 blocked 拦截（但清除缺口见 F1）。
- **租约/Object URL**：池 `releaseLease` 幂等且引用计数不低于 0（pool:573–592）；`trimInternal` 只淘汰无引用且无等待 verify 的 LRU 条目（738–781）；`completeRequest` 对 accepted 逐个 consumer 判限、保留一次 Blob 共享、`grantWaiters` 按需判 sizeLimit（921–999）；`dispose` 幂等停定时器/监听/在途、拒等待者、标记 liveLease dispose、清 blocked 与 entry（1569–1612）；`invalidateAllInternal`/`invalidateAttachmentInternal` 标记旧 lease 并通知而不强制 revoke 组件 URL（1236–1311）。组件：`CardAttachmentPreview` 的池化/legacy 状态机互斥、切池/切路径先 release（331–347、371–401），`applyPooledLease` 在超限、createObjectURL 抛错、late、subscription 同步失效等所有分支 release，`onLeaseInvalidated` 退订+release+revoke+可读错误不自动重试（attachmentPreview:461–575），`onBeforeUnmount` 同时释放两路径（645–657）。`CardInlinePreview` 池化 detail 有 `imageSeq`+`imageLease`+自有 `imageObjectUrl`，`releaseImageDetail()` 始终 abort/revoke/release，迟到结果先验 `imageIdentityCurrent` 再 release，createObjectURL 后二次核对，失效回调 revoke+release 写可读原因（191–415、894–911）；`retryImageDetail` 先 `pool.retryAttachment` 再 `forceRefresh`（469–480）。
- **后端**：`/content` 默认字节、`nosniff`、`Cache-Control:no-store`、`Content-Disposition`、media_type 保持；只对 `.png/.jpg/.jpeg/.gif/.webp/.bmp` 追加 `X-QIO-Content-Version`（server.py:107–118、2280–2308），版本在 resolve_source/content_target + authorize_read **allow 之后**计算（2230–2289）；verify=1 返回 JSON `{ok:true,unchanged,content_version}` + nosniff/no-store、无图片字节（2289–2299）；`unchanged` 要求 expected 非空且与当前 token 全等；非图片/未列后缀返回 `unchanged:false, content_version:""`。401 由既有 `session_guard` middleware 在路由前拦截（818–847，测试 526–559）；403 deny、409 approve（pending_approval）、404 unknown、409 missing source/copy 与默认 `/content` 共用同一前置逻辑（2230–2279；测试 273–360、363–408 用 FakeGateway+哈希 spy 验证 deny/approve 不调用哈希、不泄漏版本）。
- **CORS/服务**：`expose_headers=["X-QIO-Content-Version"]` 仅此一处（server.py:780–813），未动 allow_origins/methods/headers/credentials；测试 563–627 覆盖受信 Origin 可读、hostile 无 allow-origin、预检白名单无通配。`fetchAttachmentImageSource` 读取版本头再 `resp.blob()`；401/403 仍 `resetBackend()` 并抛 `AttachmentRequestError(status,path,detail)`（attachments.ts:1001–1047）；verify 同样（1049–1091）。`removeAttachment` 成功后广播 deleted、`relocateAttachment` 带 source_path 成功后广播 relocated（attachments.ts:601–605、636–656）。其余可能改变副本字节的 `retryAttachment`（attachments.ts:682–689）不广播，仅能靠 300 ms 新鲜窗后的 verify 发现，属已登记小残余窗。

## 4. 测试审查（静态，未执行；运行通过数以 Lead 串行结果为准）

- **后端** `backend/tests/test_phase4a1_image_content_version.py`（633 行，11 个 `def test_`，参数化后 20 个节点，134 处 assert）：真实 legacy copy 与 source ref；同 size/恢复 mtime 的源编辑必须换 token；同字节另一文件必须换 token；verify expected 空/错/对/前缀；FakeGateway deny/approve 时 hash spy 必须为 0 且不泄漏版本；missing source/copy 的 409 与 `/content` JSON 等价；未知附件 404 等价；6 个内联图片后缀有头且 verify 可变、5 个非头后缀绝不声称有效；历史非图片 copy 无头；copy mtime/identity 变化换 token；真实 session token 下 verify 401 vs 200；CORS expose 不放松预检。授权用例替换 `ctx.authorization` 并断言网关真的被调用（effects==2），不是同义反复。
- **前端池** `phase4a1-image-resource-pool.test.ts`（1352 行，47 `it`，409 `expect`）：真实 `createBoardImageResourcePool` 注入可控 fetch/verify/resolveAccessScope/now；断言读次数、租约 count/blob、引用计数、verify 参数、blocked 后不发请求、R01 8 并发→1 读、R07 grace、R08 迟到旧结果、R13 dispose、R15 异步 scope 合并、verify 并发≤2、forceRefresh、无令牌泄露（566–577、1203+）等，属有效行为测试。
- **调度器集成** `phase4a1-thumbnail-integration.test.ts`（1164 行，28 `it`，385 `expect`）：多档位共享一次池读、解码后立即 release、取消/迟到/失败/超限单次 release、`clearBlockedAttachment`/`refresh`、真池联调只注入假 fetch/verify/decode。**弱项**：末尾 4 个 `BoardCanvas/BoardCard 池接线（源码级契约）`（1088–1164）只用 `readFileSync` 源码正则/字符串匹配，不能发现 Vue 运行时模板/响应式绑定问题；两处 OR（924、948）无论分支如何都为真，仅冒烟兜底；`verify unchanged=false` 联调接受 1 或 2 次 fetch 两条路径（925–932），说明该路径时序分叉未强断言。
- **组件测试** `phase4a1-image-lifecycle.test.ts`（845 行，25 `it`，179 `expect`）与 `phase4a1-image-sharing.test.ts`（719 行，15 `it`，140 `expect`）：真实 Vue 组件 + 假池/假 provider，覆盖卸载/换附件迟到 lease release、旧 URL revoke、relink、meta.display 只从真实 naturalWidth/Height 取、meta 超限不 acquire、真实字节超限 release、createObjectURL 抛错仍归还、失效不自动重试、detail 全分辨率/重试 forceRefresh、无池 legacy 行为不变。**未覆盖** F1 的终态→重试→Lite 恢复链路，F2 的超限条目池保留仅被间接检查；本次未运行，不能替代 pytest/vitest/vue-tsc/build/桌面验收结果。

## 5. 变更范围/合规
- 工作树 `git status`：10 个已跟踪生产文件修改（`backend/src/agent/api/server.py`、`services/attachments.py`；前端 `BoardCanvas.vue`、`BoardCard.vue`、`CardAttachmentPreview.vue`、`CardInlinePreview.vue`、`attachmentPreview.ts`、`attachmentScheduler.ts`、`services/attachments.ts`、`services/backend.ts`）；未跟踪新增 `frontend/src/interactive/render/boardImageResourcePool.ts`、`backend/tests/test_phase4a1_image_content_version.py`、4 个前端 phase4a1 测试、`docs/performance/phase4a1-data/`（含 `scripts/phase4a1_probe.py`、`phase4a1_summarize.py`、`desktop-summary.json`、`screenshots/`、`__pycache__/`）。无范围外生产改动。
- **没有新增第三方依赖**：无 package.json/lock/Cargo/requirements/pyproject 变更；`hashlib`/`JSONResponse`/`identity_of`/`content_sha256` 等均为既有导入，`backend.ts` 指纹是纯 TS 内联哈希（无 `crypto.subtle`、无新包）。**没有 DB migration/schema/版本 bump/workflow/CSS 样式或 build 配置改动**；`BoardCard.vue` 仅新增可选 `imageResourcePool` prop（166）并转发 4 个宿主（1957、1979–1980、2169、2364），旧 `sharedImageCard` opt-in 分支对正常卡未启用。
- `docs/performance/phase4a1-data/scripts/__pycache__` 是运行副产物，不应提交；`raw.json`、后端临时数据与 token 在验收目录本地（`meta.rawLargeFiles` 说明不提交），工作树只应有脱敏/紧凑证据。final2 的 T 构建 hash `fc3e0e97…` 与 B 基线的 `015b13e3…` 由 `meta.json` 记录，系新构建（重试键修复后）；工作树紧凑汇总由 final2 生成且字段核对一致。本报告未重算构建树、未核对构建产物与当前未提交源码逐字节对应，也未审 `desktop-summary.json`；需 Lead 的 build/测试/桌面验收记录闭环。

## 6. 未验证/诚实限制（写对外性能说明时沿用）
1. 探针读次数/字节来自 Playwright 浏览器网络层 `response`/`requestfailed`（按后端端口过滤，content 仅计 `status==200`，verify 按 `?verify=1` 另计，metadata 单计），**不是应用 stats**；字节按 `content-length` 并与 fixture 实际大小一致。中止/失败请求只在 `cancelledRequests` 汇总、未保留事件明细，不计入 full read；不能声称“零中止请求”。
2. 每样本 reset = 同浏览器/同 context 内 `about:blank → app` 新文档（JS realm/pool 重新创建，probe:304–313、1295–1299）；非冷启动、非新浏览器/新 context/新后端；页缓存/OS 缓存/heap 残留不保证清除。
3. 正式 n=3/版本/场景（D n=1 仅 T），warmup 不计正式中位数；wall-clock 含导航/轮询/quiet wait，无置信区间或显著性检验；仅可称方向性/描述性，不应给统计“提速 x%”结论。
4. 内存仅 CDP JS heap + DOM 计数 + DOM `blob:` 绑定快照，不是进程 RSS、原生解码位图/GPU 内存；样本少、区间重叠，不构成净节省或回归证明；`blobUrls` 数量不是 URL 回收/无泄漏证明。
5. 探针未覆盖：401/403/404/409(pending_approval/missing) 端到端处理（尤其 blocked→重试→Lite 恢复）、内容变更 verify `unchanged=false` 的真实换图、window 失效事件、跨板/跨 scope 隔离、源哈希大文件/并发、64 MiB 池预算/128 条目/读并发 2 的边界、Tauri 桌面 WebView2。它们目前只有模拟单测/代码审查；Tauri 桌面验收由 Lead 另行提供（本次未读其报告）。浏览器探针的传输层为 `QIO_DEV_INSECURE=1` harness（`environment.json`），因此探针不能证明真实生产 token/CORS 强制；该部分由后端单测与桌面真实 sidecar 独立证明。
6. 本次独立复核未运行任何测试/构建/浏览器；pytest/vitest/vue-tsc/build/probe 的通过数、构建产物与工作树对应关系由 Lead 的执行记录负责。探针使用隔离真实后端 + 合成 fixture + 本地 fake provider，不触真实模型/外网；非真实用户语料/网络/磁盘条件。
7. 探针全程约 5 分 53 秒（02:10:48→02:16:41），短时验收，不是耐力（60 min）/内存稳定性/高并发大图压力测试。
8. 本复核只依据 `probe-final2`；若 `probe-final2` 后续被重跑或替换，本报告结论必须随之重审。

## 7. 主要文件/行号索引
- 最终证据：`D:\qio-dev\QIO_Phase4A1_Acceptance\probe-final2\raw.json`、`meta.json`、`performance-summary.json`、`probe-final2.log`；探针 `docs/performance/phase4a1-data/scripts/phase4a1_probe.py`（事件观察 194–268；sample_A/B/C/D 904–1172；formal_schedule/summarize 1174–1209；主流程 1211–1330）；汇总脚本 `scripts/phase4a1_summarize.py`。
- 后端：`backend/src/agent/api/server.py:107–118, 780–813, 818–847, 2214–2308`；`backend/src/agent/services/attachments.py:4710–4768`；`backend/src/agent/services/file_identity.py:459–534`；测试 `backend/tests/test_phase4a1_image_content_version.py`。
- 前端：`frontend/src/interactive/render/boardImageResourcePool.ts`（常量 23–28；令牌/错误 313–371；acquire 1370–1444；verify 1104–1220；失效/清理 1226–1311；dispose 1569–1612）；`frontend/src/interactive/render/attachmentScheduler.ts`（取源桥 433–466、startJob 467–558；blocked/invalidate 637–679、682–690、863–927）；`BoardCanvas.vue:363–382, 395–431, 4832–4842, 5017`；`BoardCard.vue:166, 1957, 1979–1980, 2169, 2364`；`CardAttachmentPreview.vue:289–310, 319–368, 371–401, 463–485, 645–657`；`CardInlinePreview.vue:191–415, 469–480, 894–911`；`attachmentPreview.ts:317–370, 438–465, 483–605, 624–646`；`services/attachments.ts:601–605, 615–657, 1001–1091`；`services/backend.ts:117–163`。
- 契约：`.tmp/phase4a1-contract.md`（73 行）。
