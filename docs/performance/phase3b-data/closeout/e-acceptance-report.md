# Agent E 独立验收报告（第三阶段 B 收尾修复）

日期：2026-12-17。角色：Agent E 独立验收（不参与生产功能编码）。worktree：`D:\qio-dev\worktrees\p3b-closeout-e`，分支 `perf/qio-038-phase3b-closeout-e`。

> 状态：**B/S 红绿证据已实测落盘；T 待 Lead 冻结后完整复验**。本报告中标为“待 T”的单元格不得视为通过。

## 1. 被测版本与制品

| 标识 | commit | dist | manifest SHA256 |
| --- | --- | --- | --- |
| B | `940f95fd2779a7eab06fac6c712c61b68ed4c18a` | `D:\qio-dev\QIO_Phase3B_Acceptance\build\dist-B`（复用；`source-B.txt` 一致；`artifact_manifest.py` 复核） | `6b66b7d86d9c5ebd23530a5ae5102cf9abc1128db08d238bcbf3d1a5e11885c6`（429 files / 20027490 bytes） |
| S | `50278e5b69d0ca56e035ae296d02fbb998797732` | `D:\qio-dev\QIO_Phase3B_Closeout\build\S`（Agent E 从 S worktree 独立 `vite build`，日志 `raw/e-build-S.log`） | `a385fb1b9abebcf8f729301e746683a46d041edd5b2c321a10c042ee5b0ee3ac`（429 files / 20095876 bytes） |
| T | 待 Lead 冻结通知 | `D:\qio-dev\QIO_Phase3B_Closeout\build\T` | 待填 |

## 2. 验收方法（独立、真实浏览器）

- 真实生产 dist（B/S/T 各自独立构建/核验）由 Python `ThreadingHTTPServer` 在随机本地端口提供；`/api/*` 为隔离的合成 fixture（无真实后端、无真实用户数据、无付费模型）。页面 init-script 仅把生产 dist 原本发往 `127.0.0.1:8734` 的 fetch/EventSource 重写到 `location.origin`；**不占用 8734**。
- 浏览器：Edge headless（Chromium 引擎，`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`，Playwright 159.0.4402.55）；**不是** Tauri/WebView2 桌面。真实输入：`page.mouse.move/down/up/click/dblclick/wheel`、`page.keyboard`。
- 独立预期：`phase3b_e_random_expected.py` 纯 Python 按冻结契约（enter 160 / exit 260 / full .55/.45）与原始 fixture 几何 + 实测 DOM 视口/transform 计算；**不调用生产 pickLiteCard/renderPlan/spatialIndex 作为标准答案**。
- 业务数据：从隔离 fixture 服务端真实收到的 PUT/POST 载荷与页面 DOM/Canvas 像素交叉；不依赖生产内部计数器。
- 互斥：浏览器批次前 `qio_perf_mutex.ps1 -Action acquire -Name agent-e`；脚本/纯函数/报告不占锁。

## 3. §17.1 B/S/T 缺陷差分（实测）

| 问题 | B | S | T | 证据 |
| --- | --- | --- | --- | --- |
| 25% 拖动 | 正常：卡片移动，`c0001 (60,60)→(112,72)`，保存 `移动卡片`，视图未平移 | 失败：视图被平移 `(0,0)→(120,80)`，卡片仍 `(60,60)`，无保存 | 待 T | `raw/e-r1r2/B-r1r2-results.json`；`raw/e-probe/S-25-after-drag.png`、`B-25-after-drag.png`；`raw/e-r1/S-r1-probe-matrix.json` |
| 40% 单击 | 正常：`article.card.selected` 含 `c0001` | 失败：无 DOM 卡片（lite canvas `pointer-events:none`），点击落空，无选中、无保存 | 待 T | `B-r1r2-results.json`；`raw/e-probe/S-40-after-click.png`；S 探针 `click 40 selDOM=[]` |
| 25% 双击编辑 | 正常：原 `c0001` 进入 `editing`，卡片数仍 6，无新增 | 错误新增：卡片数 6→7（新 id），保存 2 次，原因 `双击空白处新建文字卡`；原卡未编辑 | 待 T | `B-r1r2-results.json`；`raw/e-probe/S-25-after-dblclick.png`、`B-25-after-dblclick-reply.png` |
| 阅读位置恢复 | 正常：scrollTop 0/100/350/mid/bottom 在 100%→25%→100% 后误差 0；pan 出/回 350→350；30 次跨阈值 350→350 | 丢失：100→0、350→0、mid(1376)→0、bottom(2752)→0；pan 出/回 350→0；30 次跨阈值 350→0；view-all 后 350→0 | 待 T | `raw/e-r1r2/B-r1r2-results.json`；`raw/e-r2/S-r2-results.json`；`raw/e-r2/S-r2-zoomin-350.png` |
| 文件名视觉保留 | 正常：低倍仍为完整 DOM 卡片，文件名文本节点完整（`c0004` 全文 389px scrollWidth；100% 时与 S 同样受既有 CSS ellipsis 约束） | 裁剪：≤44% 无 DOM 卡片，lite canvas 只画纹理条/无文件名文字；`domTitles=0`，截图 0.4/0.25 文件卡标题不可辨 | 待 T | `raw/e-r3/S-r3-results.json`、`B-r3-results.json`；`raw/e-r3/S-r3-title-0.4.png`、`B-r3-title-0.4.png`、`S-r3-title-0.25.png`、`B-r3-title-0.25.png` |
| 只读集合测试 | 不适用 | 失败：`phase3b-a-renderPlan.test.ts` 2 failed / 17 passed，`TypeError: BoardRenderPlan sets are read-only`（旧测试仍期望 `.add()` 成功） | 待 T | `raw/e-r4-S/renderPlan-S.log` |
| DPR 模拟监听器 | 不适用 | 内存耗尽：`phase3b-e-composables.test.ts` 在 `NODE_OPTIONS=--max-old-space-size=256` 下 worker `FATAL ERROR: Ineffective mark-compacts near heap limit Allocation failed - JavaScript heap out of memory`，2.83s 退出 1 | 待 T | `raw/e-r4-S/composables-S.log` |

### 3.1 R1 各档实测（B 基线 / S 红）

B 在 100/60/50/44/40/30/25/15/10/viewall 全部：单击选中 `c0001`；拖动 `c0001` 到 `(112,72)` 且视图不平移、保存 `移动卡片`；双击文字卡进入 `editing` 原卡不新增；双击成果卡 `c0003` 进入 `editing` 原卡不新增。B 在 15%/10% 直接缓存视图下双击文字卡未进入编辑（小目标诊断项；低于 25% 的正式矩阵以合法“查看全部”视口为准，见 T 复验）。

S 在 100/60/50/44/40/30/25/15/10/viewall 的实测（`raw/e-r1/S-r1-probe-matrix.json`，待本轮运行完成后回填）：

- 100%：单击选中、拖动、双击文字/成果卡编辑均正常（DOM 全量挂载）。
- 60/50%：仍为 full DOM（滞回），正常。
- 44% 及以下：`domIds=[]`，仅 lite canvas；单击无选中、拖动退化为平移、双击文字卡/成果卡均不编辑；双击空白处会新增卡片（见 25% 证据）。

### 3.2 R2 阅读位置（真实浏览器 DOM scrollTop）

测试对象：`c0002` 长正文卡（460×360，自动进入 reading；`.card-body[data-im=card-body]` scrollHeight 3050 / clientHeight 298）。真实滚轮滚动到目标值，真实滚轮 100%→25%→100%（25% 时 S 卡片卸载，B 始终挂载），再读真实 DOM `scrollTop`。

| 初始 scrollTop | B before→after | S before→after | T |
| --- | --- | --- | --- |
| 0 | 0→0 | 0→0 | 待 T |
| 100 | 100→100 | 100→0 | 待 T |
| 350 | 350→350 | 350→0 | 待 T |
| 正文中间 1376 | 1376→1376 | 1376→0 | 待 T |
| 正文底部 2752 | 2752→2752 | 2752→0 | 待 T |
| 平移出视口→回来 | 350→350 | 350→0 | 待 T |
| 连续跨越阈值 30 次 | 350→350 | 350→0 | 待 T |
| 查看全部→重新定位 | 待复跑（首轮脚本锚点落在可滚动正文内，滚轮被正文消费，结果无效） | 350→0（S 已卸载） | 待 T |

允许误差 ≤2 CSS px；B 全部 0 误差。S 的 350→0 等为真实 DOM 读数，不是状态容器数值。

### 3.3 R3 视觉（真实截图 + read_image 实际读图）

- 已实际用 `read_image` 阅读：`B-25-after-drag.png`、`S-25-after-drag.png`、`B-25-after-dblclick-reply.png`、`S-25-after-dblclick.png`、`B-r3-title-1.0.png`、`S-r3-title-1.0.png`、`B-r3-title-0.4.png`、`S-r3-title-0.4.png`、`B-r3-title-0.25.png`、`S-r3-title-0.25.png`、`S-vis-0p4.png`、`B-vis-0p44.png`。
- 100%：B/S 视觉基本一致（文件卡标题都受既有 CSS ellipsis 约束；S 的 PDF 卡出现 fixture 预览接口 `Cannot read properties of undefined (reading 'state')` 的合成 fixture 限制，非生产缺陷）。
- 40%/25%：B 仍为完整 DOM 卡片（文字/标题/图片/组/连线可见）；S 为 lite canvas：普通文字/标题/列表/引用/代码/成果卡标题等以纹理条或低细节绘制，文件卡标题在 0.4/0.25 截图中不可辨（仅短横条），即 R3 文件名视觉裁剪。
- 连续缩放 150/100/75/60/55/50/45/44/40/35/30/25/20/15/10/viewall 的 S 全套截图：`raw/e-r3/S-vis-*.png`（16 帧，实测 scale 见 `S-r3-results.json`）；B 已得 1.5..0.44 帧，低倍帧待补跑。T 全套待复验。
- 多卡类型 fixture：普通文字卡、含标题文字卡、长正文、代码块、列表、引用、Markdown 成果卡、已关联图片卡、未关联文件卡、缺失文件卡、折叠卡、已选中卡、有序分组、两条连接（含复杂曲线）。

### 3.4 R4 定向失败用例（S 红）

```
cd frontend
& .\node_modules\.bin\vitest.cmd run src/interactive/render/__tests__/phase3b-a-renderPlan.test.ts --maxWorkers=2
# S: Test Files 1 failed (1); Tests 2 failed | 17 passed (19); TypeError: BoardRenderPlan sets are read-only
$env:NODE_OPTIONS='--max-old-space-size=256'
& .\node_modules\.bin\vitest.cmd run src/composables/__tests__/phase3b-e-composables.test.ts --maxWorkers=2 --testTimeout=20000
# S: Worker exited unexpectedly; FATAL ERROR: Ineffective mark-compacts near heap limit Allocation failed - JavaScript heap out of memory
```

日志：`raw/e-r4-S/renderPlan-S.log`、`raw/e-r4-S/composables-S.log`。T 复验待做。

## 4. §17.2 随机差分（固定种子）

- 种子 `20261217`；`phase3b_e_random.py` 生成 220 组几何/视口组合（`--combos 220`），每组随机板面 8–28 卡，覆盖负坐标、极小尺寸（2/4/15/28px）、大卡（1600–2600×1100–1700）、局部入视、重叠、已删除、已折叠、有序组、收起组、已删除组、跨屏连线、复杂曲线、多选、临时拖动几何（另见 R1 拖动）。
- 独立预期：`phase3b_e_random_expected.py` 纯 Python 计算 visible（正面积交集）与允许的 exit-buffer 挂载；实际观察：真实 DOM `article[data-im=card]` 矩形 + 真实 lite canvas `getImageData` 像素支持（低倍无 DOM 时）。
- 已做 8 组冒烟：S 8/8 无 missing/unexpected/geo mismatch（校准：极小卡 CSS 最小渲染尺寸 8.8 CSS px；低倍 lite 像素证据）。220 组正式运行待回填。

## 5. §17.3 原始业务数据保护（S 实测）

`phase3b_e_bizdata.py`：真实浏览器中执行空白拖动平移 ×2、滚轮放大/缩小/继续缩小、查看全部、滚轮切到 40% lite 再回 100%；每步对服务端状态做稳定摘要（cards/groups/links/content/meta/version/participation/hidden/bookmarked/folded/正式几何 x,y,w,h + selection/state_version）。

- S：8 个纯查看步骤 `diff=[]`（全部字段摘要不变）；`savedWrites=0`、`newPosts=0`；仅页面初始加载有 1 次合法 `PUT 记录图片显示比例`（既有合法行为，单独记录）。
- 40% lite 时 `domIds=[]`（仅 canvas），回 100% 后 `domIds` 恢复 6 张；卡片尺寸/几何摘要未变。
- 待 T：同样复验 + 轻量切换不重置尺寸、恢复完整组件不重复写图片比例（核对 PUT 次数/载荷）、切板不串状态（需 UI 切板路径或 store 驱动，待补）。

## 6. 未验证边界与限制

- 浏览器为 Edge headless Chromium，不是 Windows Tauri Release/WebView2；桌面证据由 Agent F/Lead 负责。
- 合成 fixture 的 `/api/attachments/.../preview` 返回 404/占位，PDF 预览在 fixture 下报错属 fixture 限制；图片附件为合成 PNG。
- 低于 25% 的正式矩阵需通过“查看全部”合法视口进入；B 的 15%/10% 直接缓存视图仅作诊断。
- T 尚未冻结：所有 T 列待复验，不得预填 PASS。
