# QIO 测试体系与 CI 性能专项优化（2026-12-29）

- 开发基线：`origin/main` = `513a244dfd4be150c482cc5e131615403d536e6e`（最新远程 main，非任务描述的旧提交）。
- 分支：`perf/qio-test-ci-optimization`；最终提交见本分支 HEAD。
- 范围：`backend/tests/`、`scripts/` 测试/验证脚本、`.github/workflows/`、`frontend/package.json`、`AGENTS.md`、`docs/SETUP.md`、`_lead-logs/`。生产代码（`backend/src`、`frontend/src` 非测试、`frontend/src-tauri`）diff 为 0。
- 本机：Windows 11（10.0.26300），Python 3.11.16，pytest 9.1.1 / pytest-xdist 3.8.0，Node 24.11.1，Rust 1.99.1；后端复用已有 `D:\qio-dev\qio\backend\.venv`，前端复用同 lockfile 的现有 `node_modules`。

## 基线（最新远程 main 的 CI run 52481171867，成功）

| job | 墙钟 | 关键阶段 |
|---|---:|---|
| backend (py3.12) | 12m07s | parallel 652.7s / serial 40.6s |
| backend (py3.11) | 8m10s | parallel 429.0s / serial 35.2s |
| backend (windows-latest) | 41m34s | parallel 2366.1s（7777 testcase，8604.0s 累计）/ serial 58.3s |
| frontend | 8m15s | typecheck 21s / tests 417s / build 34s（build 内再次 vue-tsc） |
| 完整 CI | 约 56m26s | run 08:24:08Z–09:20:34Z |

Windows 上 263 个直接调用 `apply_migrations/connect` 的测试文件占总测试时间 5833s（约 68%，其中未用 `db_conn` 的 4740s），是主要瓶颈。

## 本轮落地

- **数据库/应用夹具**：新增 `app_ctx` / `app_ctx_data_dir` 与安全收尾（`AppContext.aclose` → heavy drain → 仅在确认安全时关闭连接）；普通业务 fixture 改为复用每 worker 一次真实迁移生成的只读模板克隆；真实迁移/升级/兼容/修复/持久性测试保留或显式标 `real_migrations`。`real_migrations` 出现次数 39→48；`db_conn` 事件统计新增 `duration_ms`、`DB_TEMPLATE_BUILD_MS`。
- **收集/运行器**：新增 `scripts/qio_suite_plugin.py` 与 `scripts/run_backend_suite_support.py`；运行器在正常两阶段执行中记录 all/selected/results 清单并交叉校验（跨 worker、跨阶段、marker universe 一次 collect-only、JUnit testcase 数与执行数一致），不再由自测反复全目录收集；基础设施自测改为 tmp_path 最小真实项目 + 真实 runner/xdist/JUnit 子进程。
- **异步等待**：新增 `support/async_wait.py::wait_until`；subagent/通知/实体卡/交互慢推理路径的固定短睡眠改为任务完成/可观测状态等待，保留模拟延迟、性能刺激与所有原阈值。
- **串行划分**：串行清单移到 `support/serial_registry.py`；`test_sandbox_executor.py` 23 条与 interactive 的 4 条非时序用例释放到并行组；串行注册项 14→28（精确到 nodeid），同平台串行收集 116→89（Linux）/113→86（Windows），每条保留独占原因。
- **性能统计**：`scripts/test_performance.py` 从正式运行的 worker 清单/JUnit 生成 `test-performance.json` 与 `test-performance-summary.md`（墙钟与累计测试时间分列，数据库真实迁移/模板克隆计数与耗时，慢测试 Top30、慢文件 Top20、worker 负载等）；runner 在 `GITHUB_STEP_SUMMARY` 存在时追加摘要，统计失败不覆盖测试失败。
- **CI/前端**：`frontend/package.json` 新增 `typecheck`、`build:ci`（本地 `npm run build` 不变）；CI 先 `typecheck` 再 `npm test` / `build:ci`，消除构建内重复 vue-tsc。新增 `scripts/targeted-verify/ci_plan.py` + `ci_gate.py`：PR、main、tag、release*、dispatch、测试基础设施/CI/依赖/迁移/未知/历史不可靠等一律 full；仅普通非 main/release 单提交 push 可降级：白名单纯文档→docs；纯 `frontend/src`→frontend+backend（后端跨语言测试读取前端源码）；纯 `frontend/src-tauri/src/**/*.rs`→rust+rust_windows+frontend（前端测试读取 Rust 源码）。并发按 PR 号/普通分支取消旧运行，main/tag/release*/dispatch 不取消；push 增加 tag 触发完整矩阵。

## 本地验收结果（唯一一次完整后端运行）

命令（backend）：`python ../scripts/run_backend_suite.py --workers 2 --junit-dir D:\qio-dev\_test-ci-evidence\final-local --marker "not requires_docker"`（本机无 Docker CLI，按项目 Windows 条件排除 requires_docker；其余全部执行）。

- 结果：**RESULT OK**；并行 7852 条（7813 passed / 39 skipped），串行 86 条（75 passed / 11 skipped），合计 **7938 条选中/执行，7888 passed / 50 skipped**；分区与清单校验全部通过（universe 7938）。
- 墙钟：wrapper 1257.24s（20m57s，2 workers）；parallel 1170.5s、serial 79.0s、universe collect 6.8s。累计 setup/call/teardown：parallel 568.7 / 1528.8 / 117.1s；serial 1.16 / 60.46 / 0.25s。
- 数据库统计（来自 `test-performance.json`）：`real_migrations` 70 次（45.65s），`template_clones` 4060 次（45.35s），模板构建 1.98s。
- 资源：进程树峰值 27，峰值内存约 2207.7MB，采样 CPU 累计约 1261.9s，最小可用内存 7566MB。
- 产物：`D:\qio-dev\_test-ci-evidence\final-local/`（JUnit、suite-run.json、test-performance.json/md、workers/*.json）。

### 同机小样本 A/B（20 个顶层代表用例，单进程，含 1 个 runner 嵌套用例）

| 指标 | 优化前 | 优化后 | 变化 |
|---|---:|---:|---:|
| 墙钟 | 40.57s | 26.61s | −34.4%（1.52×） |
| 峰值进程树 | 11 | 7 | −4 |
| 峰值内存 | 443.6MB | 228.6MB | −48.5% |
| 采样 CPU | 28.06s | 14.86s | −47.0% |

两边均 20 个顶层用例通过；样本含 runner 自测（优化后改为 mini 项目，减少了嵌套真实测试量），不能把全部降幅归因于数据库克隆。这是局部样本，不代表全量倍数。

### 前端与 Rust

- `npm run typecheck`：通过（21s 量级，CI 基线实测）。
- `npm test`（全量一次）：1 条前端失败 `acc_f_11_final_answer_annotation.test.ts`，根因是既有后端测试在运行时改写了受版本跟踪的 `docs/acc/acc-f-f11-events.json`，先跑后端再跑前端时读到被覆盖夹具（非本轮生产/前端改动）。恢复仓库夹具后该测试定向运行 **2 passed**。同时把后端捕获测试改为默认写 `tmp_path`，仅 `QIO_UPDATE_ACC_FIXTURES=1` 时刷新受跟踪夹具（定向后端测试 1 passed）。未再跑第二轮前端全量。
- `npm run build:ci`：通过（9.8s）。
- `cargo test`（复用现有 target 缓存）：38 passed / 2 failed；失败均为 `ownership.rs` 的进程终止/回退用例（taskkill 超时/后端进程仍存活），Rust 源码本轮无改动，属本机受限进程环境限制，未重跑；最终由唯一一次 CI 的 rust-windows job 验证。

## 覆盖与质量保护

- AST 清单：基线 793 个 Python 测试/辅助文件、7096 个 `test_*` 函数；当前 799 个文件、7172 个函数（净 +76），新增 3 个基础设施测试文件（async_wait/partition_logic/performance），assert 数净增、无 `raises` 减少、无真实测试 decorator 被移除；唯一移除函数 `test_test_infra_partition.py::test_xdist_collection_does_not_drop_or_add_tests` 的 xdist 收集一致性由 runner 每次运行交叉校验（mini 项目真实 xdist 测试 + 全量 all_nodeids 跨阶段/跨 worker 比对）替代。
- 未新增真实测试的 skip/xfail/retry；新增的 `pytest.mark.real_migrations` 仅把迁移/升级/修复类测试从模板克隆切回逐次真实迁移。未放宽性能阈值、未缩短慢推理刺激、未删除慢测试、未缩小参数规模。
- 所有数据库转换保留断言与测试函数；`QIO_TEST_REAL_MIGRATIONS` 语义保留；真实迁移/升级/持久性/缺表缺列测试保留真实迁移。独立审查（Agent F）未发现 BLOCKER；其 SHOULD-FIX 已处理（含迁移标记、跨语言 CI 依赖、并发 release 保护、清单/JUnit 容错与一致性、纯文档白名单）。

## 运行台账（远程 CI 结果在最终推送后的对话报告中）

- 优化前定向采样：1 次（20 顶层用例）。
- 优化后同小样本采样：1 次（20 顶层用例）。
- 定向回归（子智能体/Lead）：A 82、G 218+1skip、C 20、B 32（另首次 28）、D 并行 27 + 串行 9 passed/6 skipped/4 deselected、实现真实迁移标记 9、runner 小样本 3 次（含 marker 路径）、fixture 隔离后端 1、前端定向 2 tests；另静态契约/聚合器/文档检查不计业务测试。
- 本地完整后端测试：1 次（唯一一次，RESULT OK）。
- 完整 GitHub Actions CI：待最终推送触发 1 次；额外手动 workflow 0 次，rerun 0 次。
- 未运行：需要 Docker/真实安装包/真实模型的额外验证；由唯一一次 CI 对应 job 承担或如实标记未验证。

## 集成后状态（2026-12-30）

- 本分支与 `fix/pm-qio-exit-performance`（`7303df17`）在 `origin/main=513a244d` 上依次 `--no-ff` 集成；退出专项新增测试已全部进入统一全量入口，其中严格时序/真实端口 10 条登记到 `backend/tests/support/serial_registry.py`。
- 合并后只读分区校验（`--marker "not requires_docker"`）：全量 8015 / 并行 7918 / 串行 97，并集=全量、交集 0、无漏收/多收/重复；串行清单条目 38（命中 35、过滤排除 3、缺失 0、错放并行 0）。
- 本日志的本地完整运行、A/B 样本与前端/Rust 定向结果均为分支开发轮次的真实记录；合入后的最终本地全量与唯一一次完整 CI 结果以集成交付记录为准。
