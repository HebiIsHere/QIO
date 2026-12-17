# Phase 3B Closeout — R6 证据摘要（Agent D）

基线 S：`50278e5b69d0ca56e035ae296d02fbb998797732`。R6 工具提交：`feaa1716ce401ce7e845d7c2a99bcd971d61594d`（[skip ci]）；R6 契约 README 由 Lead 提交 `76dd19497366781db67d5a7f5b313a2237897c97`（`docs/performance/phase3b-data/scripts/README-r6-contract.md`）。
所有脚本在 `docs/performance/phase3b-data/scripts/`；本目录 `r6-legacy-hash-audit.json` 是从旧 dist-T.manifest + dist-T 重算后落盘的小证据（4988 bytes）。

## 1. 交付的公共接口（F 可直接调用；最终签名以提交代码为准）

### `phase3b_f_core.py`（已导入 phase3b_f_core_test）
- 原有函数（`parse_transform`, `world_view`, `positive_area_intersects`, `expected_visible_ids`, `evaluate_render_accounting`, `percentile`, `summarize_values`, `compare_medians`, `delta_accounting`, `recursive_file_hashes`, `tree_manifest`, `verify_artifact`）签名不变。
- 新增：`IDENTITY_FIELDS`, `sha256_file(path)`, `legacy_manifest_formula(files)`, `legacy_dist_tree_checksum(root)`, `dist_tree_sha256(root)`, `build_identity(sourceCommit, frontendTree, dist, manifestFile, tauriExe, sidecar, harness, dataset, runtimeVersion, generatedAt)`, `audit_legacy_hashes(reported_sha, manifest_file, dist_root)`, `manifest_file_sha256(path)`。
- `build_identity` 的 dist 参数可为目录（统一 `tree_manifest` 算法）或 manifest JSON（重算磁盘树、比对 files、`distManifestVerified` 核验位，绝不信任清单宣称值）。返回字段固定：`sourceCommit, frontendTree, distTreeSha256, manifestFileSha256, tauriExeSha256, sidecarSha256, harnessSha256, datasetSha256, runtimeVersion, generatedAt`。

### `phase3b_f_contract.py`（纯逻辑，无 Playwright 依赖；已测 11 例中的坐标/校验/计时纯函数）
- `lite_card_client_point(card, view, viewport_rect, *, dpr=1.0, safe_area=None, toolbar_rects=None, exclude_rects=None, prefer=None, fraction=None)`：公式 `clientX = viewportRect.left + view.x + (card.x + card.w*0.5)*view.scale`、`clientY` 同理；返回 clientX/clientY/CSS px、devicePx、cardRectClient、valid、reasons、blockers、chosenPoint、formula；覆盖边缘/安全区/工具栏/组标题/连接点/展开消息/重叠卡排除。
- `dom_card_client_point(snapshot, card_id)`, `dom_card_rects_by_id(...)`, `parse_surface_transform(transform)`, `resolved_view_from_dom(snapshot, fallback_view)`。
- `verify_card_move`, `verify_pan_unchanged`, `verify_business_result`, `frame_stats`, `split_timestamps`, `mount_metric_breakdown`。

### `phase3b_f_measure.py`（Playwright sync wrapper）
- `prepare_probes(page_or_bp, mount=False)`, `probe_start(page_or_bp, target_id=None, target_mode='dom')`, `probe_snapshot(page_or_bp)`, `wait_frames(page_or_bp, n=2)`, `dom_geometry(page_or_bp)`, `dom_view(page_or_bp)`, `dom_card_rect(page_or_bp, card_id)`, `dom_cards(page_or_bp)`。
- `measure_drag(page_or_bp, *, target_id, start_point={'clientX','clientY'} 或 {'x','y'}, target_mode='dom'|'lite', path=[(dx,dy)...] 默认旧轨迹 10 步(-6i,-4i), view, expected_delta, state_reader, view_reader, page_errors_reader, ...)`。
  - `ok=True` 条件（`verify_drag_result`）：目标卡正式状态真实移动且与 expected_delta 一致（容差 4px）、画布 pan 未变（0.75px）、无新增/删除卡、分组成员不变、无新页面错误；`formalStateVerified` 为 True。只有 DOM 差值而无正式状态时 `formalStateVerified=False` 且 `ok=False`。
  - 返回 `driverWallMs`（含 pre-move/down 等待及 10 步 move/up 的输入轨迹墙钟；与旧轨迹同速）、`inputTrajectoryMs`（首步 move→up）、`split.*`、`perf.*`、`domBefore/domAfter`、`verification.*`。
- `measure_view_action(page_or_bp, kind='pan'|'zoom'|'viewAll', *, start_point, raw_cards, expected_visible, state_reader, view_reader, page_errors_reader, ...)`：pan 验证实际视口 x/y 变化且 scale 不变；zoom 验证实际 scale 变化；viewAll 验证 view/scale 变化 + raw+实测 viewport 有合法对象进入视野；三者都检查状态卡集合不变、无新页面错误；绝不因事件已发出置 ok=True。
- `measure_enter_board(page_or_bp, *, mode_selector='[data-target-mode="interactive"]', image_expected=False, timeout_ms=30000)`：真实 `page.mouse.move/click` 进入互动模式，页面应在 app 主页且导航前 `prepare_probes(page, mount=True)` 已装 MOUNT_JS；返回 `appStartupMs, boardEnterMs, boardFirstPaintMs, boardStableMs, boardDataReadyToPaintMs, imageReadyMs, boundaries, excludedFromTiming, observer, appStartupBoundary, boardEnterBoundary, boardFirstPaintBoundary, boardStableBoundary, boardDataReadyBoundary, imageReadyBoundary`。`imageReadyMs` 在无图 fixture 或 image_expected=False 时为 null（不伪造）。
- `board_correctness(page_or_bp, raw_cards, *, fallback_view=None)`：计时结束后的独立可见核算（raw + real DOM view）。
- `mount_metrics_from_observer(m, *, image_expected=False, click_at_ms=None)` 纯转换。

### `phase3b_f_runtime.py` / `phase3b_f_browser.py` / `phase3b_f_observer_init.js` 端口/锁隔离改动（Lead 10:1x 指令）
- `Backend(data_dir=None, port=None, allowed_origins=None)`：不传 port 时默认 `QIO_F_BACKEND_PORT`/`QIO_R6_BACKEND_PORT`（默认 8738），`port=0` 选 free_port；`start()` 前 loopback LISTEN 独占预检，若已占用直接拒绝（防止串台）。`QIO_ALLOWED_ORIGINS` 自动含 5199 与进程内所有 StaticServer ephemeral origin；`EVIDENCE` 可由 `QIO_F_EVIDENCE_DIR` 覆盖。
- `StaticServer(dist, port=None)`：默认 ephemeral 端口或 `QIO_R6_STATIC_PORT`。
- `ServedProduction(..., backend_port=None)`：注入 `window.__fConfig={backendPort}`；内建 init script 将 production dist 默认 `127.0.0.1:8734` 的 fetch / EventSource 重定向到该独占后端端口。
- `phase3b_f_observer_init.js`：不再写死 8734，从 `__fConfig.backendPort` 读取。
- 该组改动保证任何 runner 以自己独占端口运行不互串；F 的 formal/alternate/endurance 若自行 new Backend(port=8734) 需改为独占端口/env。

## 2. 哈希旧值与算法统一（已实测重算）

`phase3b_f_r6_hash_audit.py` 在 `D:/qio-dev/QIO_Phase3B_Acceptance/build/dist-T.manifest.json`（80875 bytes）+ `dist-T` 上重算并生成 `r6-legacy-hash-audit.json`：

| 值 | 算法/归属 | 重算结果 |
|---|---|---|
| `a385fb1b9abebcf8f729301e746683a46d041edd5b2c321a10c042ee5b0ee3ac` | 旧 `artifact_manifest.py` 的 manifest 内容摘要：`sha256(files 按 manifest 原顺序的 hex + '  ' + path，以 '\n' 拼接)`；files 原顺序是 `sorted(root.rglob('*'))` 的 Windows Path 排序（大小写不敏感），**不是**按 POSIX 路径再排（再排会得 b043222d…）；**不是** manifest 文件 SHA、也不是树哈希 | 重算 = a385…（manifest.files 与磁盘树逐文件一致） |
| `414f5592fc2ebd5743fef9fbdd17e0c3872a378def9f58655bef808fa3f80681` | 统一树哈希 `sha256(按 POSIX 路径排序的 path + NUL + fileHex + '\n')`（`tree_manifest`） | 重算 = 414f…；429 files / 20,095,876 bytes |
| `5e4677f32236288edb850dff18d91a4a93ed432d6b11bc3f9a4c0d296e12067b` | `dist-T.manifest.json` 文件自身字节 SHA-256（`manifestFileSha256`） | 重算 = 5e56… |

追溯与宣称：旧 dist-T 对应旧候选阶段（f-report 后期称 6c017024/superseded、memory endurance 旧版 source d5cc6d19），**不得标成新最终 T 正式结果**。新最终 T 的 `build_identity` 的 10 字段（`sourceCommit, frontendTree, distTreeSha256, manifestFileSha256, tauriExeSha256, sidecarSha256, harnessSha256, datasetSha256, runtimeVersion, generatedAt`）须在 Lead 冻结实际最终 T 源/dist/exe/sidecar/harness/dataset 后由 F/Lead 计算；`harnessSha256` / `datasetSha256` 可在 manifest 收尾时由 Lead/F 计算；`build_identity` 不自动把旧候选升为 T。

## 3. E 侧脚本口径改动（phase3b_e_*.py，实际改了 `phase3b_e_expected.py` / `phase3b_e_visual.py` / `phase3b_e_webview2_run.py`）
- `ExpectedTracker` 原先每次 `expected_view_set` 不传 retained（`retained=set()`），且 tier 记忆不随卡片被删清理；改为保留上一帧 buffered ids（含 pins）作 retained、`expected_view_set(..., retained=self.retained)`；tier 仅保留当前 frame 仍存在 id（与生产 tracker 一致）；`expected_view_set` 去重且 visible 严格正面积；新增 `verify_viewall_result(raw_cards, view_before, view_after, viewport, min_visible=1)`（view 变化 + 正面积可见对象数达标）与 `card_client_point(...)`。
- `phase3b_e_visual.py` / `phase3b_e_webview2_run.py`：View All 原 `page.locator(...).click` 改为真实 `page.mouse.move + page.mouse.click`，用 rAF `wait_for_function` 等 transform 连续 2 帧不变（替代固定 700ms sleep），并用 `verify_viewall_result` 验证并写入结果 `viewAllCheck`；不通过则追加到 errors。
- `phase3b_e_webview2_run.py`：原 `FSCRIPTS` 硬编码别人 worktree（`worktrees/qio-p3b-f/...`），改为 `Path(os.environ.get('QIO_F_SCRIPTS_DIR', str(HERE)))`。
- 注：E 脚本中 `open_page` 使用真实 dist + fixture API；`phase3b_e_visual` 的其它截图/分类逻辑未改，R6 只统一 View All 输入/保留/通过验证口径。

## 4. summarize / browser 改动
- `phase3b_f_browser.py` `frames_end`: 新增 `over100, p50, p95`（保留旧 `over33/over50/frames/timeline`）；`ServedProduction` 增加 `backend_port`、`__fConfig` 与 8734→独占端口 rewrite。
- `phase3b_f_summarize.py`: 保留旧 raw 兼容（旧 `openMs`/`eventMs`/`over33` 等键仍在）；新 raw 输出 `buildIdentity`、`scenarios.*.mount.{appStartupMs,boardEnterMs,boardFirstPaintMs,boardStableMs,boardDataReadyToPaintMs,imageReadyMs,excludedFromTiming}`、`timings.<action>.{inputTrajectoryMs,pointerEventMs,firstInputToFirstFrameChangeMs,firstInputToTargetCardMoveMs,inputEndToStableMs,maxFrameGapMs,frameIntervalP50Ms,frameIntervalP95Ms,framesOver33,framesOver50,framesOver100,longTaskTotalMs,styleRecalcMs,layoutMs,scriptMs,taskMs,paintMs(n/a),framesTotal,verificationPassCount,verificationFailCount,formalStateVerifiedCount,failedReasons}`，另 `openMsNote` 说明旧 openMs 不是 500ms 挂载指标。缺失字段 n=0，不伪造成 PASS。

## 5. 实际运行验证（仅定向，未跑全量/正式大矩阵/Tauri/60min）

| 命令（workdir scripts） | 结果 | 日志 |
|---|---|---|
| `py -3.12 -m py_compile phase3b_f_contract.py phase3b_f_measure.py phase3b_f_core.py phase3b_f_summarize.py phase3b_f_browser.py phase3b_f_runtime.py phase3b_f_r6_hash_audit.py phase3b_f_r6_smoke.py phase3b_e_expected.py phase3b_e_visual.py phase3b_e_webview2_run.py` | COMPILE=0 | local |
| `py -3.12 phase3b_f_core_test.py` | Ran 17 tests, OK（含新 4 个：sha256_file、distTree vs manifestFile vs legacy 内容摘要三算法互异且公式复算、legacy 原顺序不重排、audit 能解释旧值、manifest 篡改 fail-closed） | `D-r6-hash-audit.log`（另见） |
| `py -3.12 phase3b_f_contract_test.py` | Ran 11 tests, OK（坐标公式/DPR/负坐标/边缘/工具栏与排除区/transform/DOM 点、formal drag 校验 + 失败反例、pan/zoom/viewAll(含无合法对象 false)、frame stats、mount split、summarize 新旧 raw 兼容） | local |
| `py -3.12 phase3b_f_r6_hash_audit.py <out>` | 重算并落盘 `r6-legacy-hash-audit.json`（旧 a385→manifestContentDigest、旧 414f→distTreeSha256、distTree/manifestFile 一致、manifest.files==tree files） | `D-r6-hash-audit.log` |
| 真实浏览器 smoke（见下边界） | 开发调试已见各动作 ok=True，但未持锁/共享 8734 那次作废；独占端口重跑待 mutex 空闲/由 F 正式跑 | `D-r6-smoke*.log` local only |
| `git diff --check` | 0 | local |

## 6. 已验证 / 未验证边界（不夸大）

**已验证（可复跑）**
- 纯逻辑单测全部通过：`phase3b_f_core_test.py` 17 OK；`phase3b_f_contract_test.py` 11 OK。
- `py_compile` 全部脚本通过；Lead 集成树实测 core 17 / contract 11 OK。
- 旧哈希审计真实数据重算：a385 与 414f 均被解释（见 §2 JSON）。
- R6 工具代码审查：无生产 import、无 `pickLiteCard` 调用、无 store 输入替代、所有新鼠标路径是 `page.mouse.*`。

**开发调试（作废，不作验收证据）**
- 在收到 Lead 端口/锁隔离指令前（约 09:5x–10:1x），我在 S dist + 隔离真实后端（当时共享 8734）上跑过 `phase3b_f_r6_smoke.py` 开发调试：mount 拆分字段（appStartupMs/boardEnterMs/boardFirstPaintMs/boardStableMs/boardDataReadyToPaintMs 均有值；imageReadyMs null since no images）、真实 DOM drag（formal backend delta -60,-40 matches expected、pan unchanged、无新增/删卡/分组不变/无新 page error、ok=True）、pan（view x=0→90,y=0→55、scale 不变）、zoom（scale 1→2.5）、viewAll（scale 0.83、合法可见对象 20）、以及 lite Canvas card（scale 0.3）真实鼠标拖拽经晋升后 formal 状态验证 ok=True。但该次使用共享 8734 且未持 `qio_perf_mutex.ps1 -Name agent-d`，按 Lead 新规 **作废**；不能作为 R6 验收或最终 T 数据。
- 随后已把工具改为独占端口（Agent D 默认 8738、StaticServer ephemeral、Backend LISTEN 预检、dist 8734→独占端口 redirect、observer init 按 __fConfig）并编译通过；但 agent-e 持 mutex 至 10:50 左右，我 `acquire -WaitSeconds 100` 被 BUSY 拒绝，故独占端口重跑未完成（截至本报告打包时）。

**未验证 / 待 F 或 Lead 完成**
- 独占端口下的真实浏览器 smoke 重跑（需要 agent-d 持 mutex；或由 F 在正式前用其 8746 运行）。不能在最终报告写 PASS。
- 正式 10 轮 B/S/T 大矩阵、严格交替 fixed-visible/density、混合/附件矩阵（F 负责，Lead 冻结 T 后通知）。
- 60 分钟耐久 / 内存长期趋势（F 负责）。
- Tauri Release 构建、真实 WebView2 桌面采集（F 负责）。
- 新最终 T 的 `build_identity` 10 字段与 manifest 文件/树哈希；`harnessSha256`、`datasetSha256` 收尾计算。不能把旧 dist-T / 旧候选 d5cc6d19、6c017024 等写成新 T。
- F 的 formal/alternate/endurance 是否已全部切到新 `measure_drag/measure_view_action/measure_enter_board` 及独占端口（由其源码与最终 raw 核验；我的工具已提供接口与字段，未替其跑）。

## 7. 交接给 F 的关键点（已另发消息）
- `Backend(... port=None)` 默认走 `QIO_F_BACKEND_PORT`（建议 8746），若显式 port=8734 且已有监听，start() 会拒绝；`StaticServer(dist)` 默认 ephemeral（自动注册 CORS origin）。
- 直接调用 `phase3b_f_contract.measure_drag / measure_view_action / measure_enter_board / board_correctness` 与 `phase3b_f_core.build_identity / audit_legacy_hashes`；`phase3b_f_summarize.summarize_raw_v2` 支持新旧 raw。
- 正式 raw 里的 identity 由 F/Lead 在 T 冻结后通过 `build_identity` 写入 `meta.buildIdentity`，summarize 会原样带入；不要在旧 dist/候选上写 final T。
