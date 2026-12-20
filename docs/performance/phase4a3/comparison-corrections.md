# A1/A2 历史对比验证的三项更正（独立于历史分支）

> 本文件基于只读原始历史数据、历史脚本固定 SHA 的静态独立复算在本轮 A1 基线分支书写；历史数据/提交/分支未改，也未重新执行完整 A2 对比实验。
> 原报告固定引用：`perf/qio-038-phase4-a-comparison @ b821848f64bcdfd629bfdc9faf743543edacebd1`，`docs/performance/phase4a-comparison/REPORT.md`、`results-summary.json`、`scripts/_lead_run.py`、`scripts/browser_session.py`、`scripts/comparison_runtime.py`、`scripts/comparison_observer.py`、`scripts/analyze_formal.py`、`scripts/build_summary.py`。
> 复算脚本为本目录 `scripts/recompute_history.py`，原始输出 `data/history-recompute.json`（schema qio-phase4a3-history-recompute-v1；输入 30 个历史 raw JSON 的 SHA-256 列表、源码哈希、静态行号锚点在 JSON 中）。只读 A1 worktree 和历史 comparison worktree；未运行历史脚本，不联网，不启动浏览器/后端/测试。重复运行输出哈希一致。

## R1 跨场景图片请求混入（S6 高清附件混入 S1/S2/S4 的 A2 样本）

### 原始事实（只读 raw 复算）
- **目标 vs 实际附件集合**（S1 目标 10 个附件）：

  | 样本 | 目标图片数 | A2 首屏实际请求的不同附件数量 | A2 首屏完整读取次数/字节 | 超出目标字节（完整读取） | A1 同轮首屏 |
  |---|---:|---:|---:|---:|---:|
  | A2 S1-r1 | 10 | 18（多 8，均为 S6 高清附件 s3-img-001..008） | 15 次 / 13,173,998 B | 12,117,170 B（5 次） | 10 次 / 1,056,828 B |
  | A2 S1-r2 | 10 | 18（多 8） | 15 次 / 13,173,998 B | 12,117,170 B（5 次） | 10 次 / 1,056,828 B |
  | A2 S1-r3 | 10 | 18（多 8） | 14 次 / 10,758,328 B | 9,701,500 B（4 次） | 10 次 / 1,056,828 B |
  | A2 S2-r1 | 20 | 28（多 8） | 26 次/16,682,205 B 等 | S3 首 6 张（另完整读取计） | — |
  | A2 S4-r1 等 | 20 | 28（多 8） | — | S3 首 8 张中的高清字节混入 | — |

  注：A1 S1-r1 完整原图 1,056,828 B；A2 S1-r1 13,173,998 B；差 **12,117,170 B** 等于 A2 S6-r1 首屏实际完整读取原图字节总量 12,117,170 B（也等于 S3 高清图前 5 张字节和；JSON prefix_sums count5=12,117,170 B）。A2 S1-r2/r3 超出的 12,117,170 / 9,701,500 B 亦等于 S6 的前 5 / 4 张高清字节。
- **预览请求**（历史 A2 新增 /image-preview 的 512 档）：A2 S1 三轮首屏 raw 202 pending=18（10 个目标 + 8 个 S6 extra），200 次读取=0；重进 rawReads200 为 17/18/18，对应 rawBytes200 为 1,413,336/1,437,987/1,437,987 B（r1 的 8 个 extra 中 7 个被读取）；首屏 10 个目标预览之外多出 8 个 512 预览 202。A2 S2/S4 首屏 rawPending202=28 = 20 目标 + 8 extra S6 512；逐 tier 版本 `data/history-recompute.json::r1.S1_windows/S2_windows/S4_windows` 可复算。
- **元数据/内容一致性**：S1/S2/S4/S5 轮额外附件与 S6 附件的高清原始尺寸/原图内容字节、urlId 200 预览头（originalWidth/Height/Bytes）一致；不是单纯监控归因错误——A2 的 pageMemory.objectUrls 也显示额外大 JPEG Blob 创建/撤销（A2 S1 r1 首屏 active=10、created=15、createdBytes=13,173,998、revoked=5）。A1 同夹具全程正常：S1 三轮首屏 10读/1,056,828B 全为 S1 目标，S2 初窗20读/2,129,866B 均目标（初窗无extra）；S1/S2/S4/S5 的 A1 未出现额外。
- **A2 其它初窗**：S2 初窗 A2 完整读取 26/25/25 次（对应额外 S3 前若干张），S4 类似；这些在代表场景中属于目标图片之外的额外读取，受S6高清混入影响。S6 是真正 8 张高清的目标，S6 自身的5/6/6完整读取（A2）由缓存暖/部分读取导致；不是本更正把它当污染。
- **跨轮同进程尾部排除**：各历史正式轮每轮独立新浏览器/每轮新起后端 PID/不同 port（30 个样本 30 个 backend PID? JSON identity: A1 15 raw、15 distinct PIDs; A2 15 raw、15 distinct PIDs），A1/A2 每角色自己的 data dir复用但各轮后端新起；S1/S2 cacheBefore entries=0 且 A2 为冷首次，出现额外同时也在首窗，非上一场景同一进程在途尾部；但同角色数据目录未清/数据库同一持久文件，历史状态和夹具/工具错误或无法确定机制仍可能存在。

### 脚本静态审查（在历史 SHA 固定文件）
| 位置 | 行为 | 风险判定 |
|---|---|---|
| `scripts/_lead_run.py` `ROLE_DIST`, RUN/data_dir,`upload_all` | A1/A2 各自 data-{role} 数据目录不按场景 reset，所有 S1/S2/S3/S4/S5/S6 同一角色复用一个 data dir/SQLite；`upload_all` 缓存 uploads.json 复用历史附件。历史 raw asset inventory 含 S6 高清、不能用新场景 fresh DB 保证。 | 数据库历史状态或附件复用是有利污染候选；**仅复用本身不等于事实机制已证实** |
| `target_board(b)` | 取 /api/interactive/boards 中第一个 id 以 tb_ 开头的板（否则第一个）；不按当前 topic 唯一绑定 | 多板/历史板存在时会选到第一块，可能并非当前话题；历史 raw 未记读回目标板 id，不能证明它选错 |
| `write_state(b,bid,cards,note)` | seq 来自 state GET；PUT 后只返回成功；没有 GET readback / 不验证实际显示 target | 写入失败/写错板或前端仍显示旧板时无法从该记录断定，属探针弱点；不能直接归因产品 |
| 页面初始化/板选择 | 前端 history/旧交互谱系：InteractiveView 先 store.load 默认板（本轮 A1 开屏真实请求序看到 board_default 全套先读取），再可能按 topic 切目标板；历史脚本只搜第一个tb，不处理短暂默认板/topic 不一致 | 历史板或错误板面预载会造成短暂其他板面/额外请求的路径存在；历史 raw 未记录实际当前板面/请求附件标识的 URL/events，机制不能确认 |
| 预览预取 | A2 image-preview 预取与若干非当前板面预热/历史 S6 缓存可能使 /image-preview512 包含 S6 extra；A1 无预览 | 预览部分额外 202 来源也待证实；A2 全图混入不可能由预览生成解释 |
| `comparison_runtime.py` / `comparison_observer.py` 写状态与归因 | events 数组历史 raw 多为空；只需 HTTP 成功；summary 只聚合 bytes/状态，不通过附件ID集合与当前板/话题集合 assert 混入；观察者/agent probe 是否正确更新正在显示的板未证明 | 测量工具归因/身份校验不足；是“测量工具错误归因”的可能部分，不是产品自身读取其他板图片的证实 |

**归因分类**：
- **已确认（CONFIRMED by raw）**：S6 高清附件混入 A2 S1/S2/S4 等场景；A1 干净；额外为真实传输/解码，不是只有监控统计。
- **已排除作为唯一解释**：纯夹具定义错误（A1同设计清）、单是监控归因（页面对象URL/HTTP内容 bytes/headers也同）、上一轮同进程在途尾部（每轮新后端 PID且首窗即出现）。
- **HYPOTHESIS/UNVERIFIED**：数据库/板面历史残留、工具选取第一板导致写/读不一致、夹具附件历史复用、产品初始化临时读/错读别的板；证据不能确定来源。**不能直接断言产品自身错误读取其他板，也不能简单归为仅夹具/测试工具问题。**
- **结论降级**：原“A2 S1首开退化 64%、S2首开 66.4%”及受额外图片请求/预览影响的关联指标（首次打开时间、首屏完整读取次数/字节、重进预览字节、某些RSS峰值？RSS不直接受额外几MB影响但播放路径含额外解码不可单独归因）降级为受不同附件混入的观测值，不作 A2 自身精确性能退化比例。A1 原始数值不变；其后续决策基于A1已满足使用/多轮A2无稳定收益/成本，未因更正改变停止A2的结论，更无新证据恢复 A2。

## R2 高负载场景 S3 未返回初始位置

**只读 raw 复算（A1/A2 各2轮）**：
| S3 样本 | 初始 ty | 结束 ty（`zoomRestore100`/`returnAfterRestore`） | 初始可见图片 | 恢复后可见图片 | 结论 |
|---|---:|---:|---|---|---|
| A1/S3-r1、r2；A2/S3-r1、r2（四轮同） | 0 | **-1182** | 001–016（8×2 区） | **017–032** | 100% scale，但非原位置 |

- **代码复核** `scripts/_lead_run.py`：`zoom_to(target)` 用 `br.surface()` 的 CSS transform tx/ty/scale（矩阵 a[4]/a[0]）滚轮缩放，只验证缩放比例（1.0），无位置恢复。`pan_to_ty(target_ty,max_drags=12)` 用世界变换 ty 作目标，逐 drag 最大 ±360 px，限制最多12次，以当前 `sv.ty-top` 计算差（把 CSS transform ty 与 viewport 绝对 top 混减）；设定 targets=[-1400,-2800,-4200,-5600,0]，每段最多12次拖动但单次实际位移/帧限制导致未必达到目标，最后目标0没有自动收敛（实际结束时 ty=-1182 是从 -5502 返回部分）；`regionReturn` 仅记录（actualTy 从 stale region3 读取），无要求到初值；`region4` 后 `zoom_to(0.5)`/`zoom_to(0.29)`（轻量）再 `zoom_to(1.0)` 的 `zoomRestore100` 只按当前可视图片 exp_rest `wait_ready(...,30000)`，`returnAfterRestore` 又仅在`zoomRestore100` 之后 wait_frames(2) 记录 surface；没有把区域返回初始作为通过条件。`wait_ready` 的“图片就绪”包括视口交集正面积（哪怕极少量边图或新区域），使 exp_rest 是 017–032，而不是原区域 001–016。探针 30 s 超时为右侧删失：`timeout_values_ms` A1 30669/30584、A2 30348/30516 ms（均约 30.4–30.7 s），**这不是实际恢复耗时**，等待条件未证实。
- **更正原结论**：两版恢复到 100% 缩放比例；两版均未真正返回最初画布位置（ty=-1182 vs 0）；原位置恢复耗时没有得到有效验证；约 30 s 超时不能视为真实图片恢复耗时；后续任何“恢复速度/区域恢复”比较只反映在 -1182 的不同可见图区域（且新视口可能仅边缘相交）的比较，不是同区域恢复。建议未来同构测量用实际目标坐标钳位/总能收敛、验证可见集合与 view 坐标相等并用轮询实际完成；本轮 A3 另建工具已用真实CSS matrix ty、验证到0、回归到目标，未复现（S1 pan -1180→返回0；S4每轮 -1180→0，0.4 s采样）。

## R3 长帧统计阈值错误（32 ms 误标 33.3 ms）

- **历史脚本** `browser_session.py` 真值同时计算：frames 过滤 `x > 33.3`（over33_3）与 `x > 32`（over32），但 `_lead_run.py:440` 将 `'over33_3': job.get('over32')` 写入正式聚合，`over33_3Ratio`/S4 frameMedians 由它派生。
- **历史 raw 实际保留**：每轮 `frames` 仅有 avgGapMs、durationMs、maxMs、medianMs、over100、over33_3（实际写成 over32 值）、over33_3Ratio、over50、over50Ratio、p95Ms、p99Ms、samples 等聚合，rawJobKeys 只有名称（名字提到 over32 但 **无对应数值**）；无逐帧 gaps 数组，故无法回算真正 >33.3 ms 比例 → **历史真 >33.3 ms = UNVERIFIED**，不虚构。
- **依据保留值复算（S4 六样本，A1 3轮/A2 3轮)**：

  | 版本/轮 | 实际 >32 ms 帧数 | 正值帧间隔分母 | 实际 >32 ms 比例 | 原标 >33.3 ms 值保留处 |
  |---|---:|---:|---:|---|
  | A1/S4-r1 | 20 | 3017 | 0.663% | over33_3=20（实为>32） |
  | A1/S4-r2 | 8 | 3831 | 0.209% | 8 |
  | A1/S4-r3 | 33 | 3071 | 1.075% | 33 |
  | A2/S4-r1 | 27 | 3173 | 0.851% | 27 |
  | A2/S4-r2 | 29 | 3061 | 0.947% | 29 |
  | A2/S4-r3 | 18 | 3325 | 0.541% | 18 |

  A1 合并 61/9919=0.6150%；A2 合并 74/9559=0.7741%；实际 >32 ms 阈值下 A2 中位 27 vs A1 20，比例中位 0.851% vs 0.663%（A2 数值更高），此为旧字段重标不是 new 33.3；真正 >33.3、>50、>100、median/P95/P99/max 未被此别名影响（>50/>100 各另有真值），longTasks 不受影响。全部逐轮 _r3.per_round/aggregates 在 data/history-recompute.json 可复算。
- **更正**：原 S4 报告（及原 results-summary 相关 [frames].over33_3 / over33_3Ratio / frameMedians.over33_3 / ratio）名义“超过 33.3 ms 帧比例/数量”全部改称 **超过 32 ms**；不得继续用 32 ms 数据标 33.3 ms。历史真 >33.3 ms 为 UNVERIFIED，本轮新实测用真正的 >33.3 独立阈值（见 INTERACTION REPORT results-summary）；不把 32 ms 混成新值，也不能把本轮和旧 A2 数值混算。
- 备注：旧 raw only summary，history raw untouched. New report states actual value and limitation.

## 附：更正证据复跑（本轮）
`python docs/performance/phase4a3/scripts/recompute_history.py --out <tmp> [--dry-run]`（只读 history worktree）；或 `--history-worktree <历史worktree根>`/`--history-doc-dir <历史phase4a-comparison目录>`。数据输出去含原始 SHA、input hashes、每轮/窗口/集合差/结论。未启动浏览器/后端，不改历史。