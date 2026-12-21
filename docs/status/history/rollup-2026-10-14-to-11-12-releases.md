<!--
历史归档 A03 — rollup-2026-10-14-to-11-12-releases.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 241–342 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="rollup-241"></a>

最后核对：2026-11-12（**Windows 20px 自绘圆角窗口（0.3.2）：实现完成、带签名安装包已构建并通过发布闸门，0.3.1→0.3.2 静默覆盖升级的文件级校验 PASS；安装版真机验收按用户决定本轮未执行 → A–G 真机矩阵项 UNVERIFIED/待补测；未打标签、未发布**：分支 `feat/window-frame-032`（基线 `origin/main` @ `082f881f`），实现提交 `149ee3ea`（壳侧）+ `790c079b`（前端），发布提交 `aee56809`（版本号 7 处 + 发布说明），发布说明回填 `152525ca`。范围：窗口改为程序化建窗（`frontend/src-tauri/tauri.conf.json` 的 `app.windows: []`），css 模式透明窗 + 28 CSS px 留白 + 20 CSS px 圆角 + 亮/暗 soft·A 阴影 + overlay 原生子窗命中 + poll 穿透（默认开，`QIO_PASSTHROUGH=none` 可关）+ `qio://window-state` 三态归零；dwm=0.3.1 等价、native=系统窗框、css 初始化失败回退 native。产物：`QIO_0.3.2_x64-setup.exe` 129,277,488 字节、SHA256 `2a09e5f999669fb612607486969c4f23fa61e74743c7ea36a538e62f41925776`、构建 12 分 14 秒；发布闸门 18 PASS / 0 FAIL / 0 WARN；更新签名 Ed25519 真实验签 PASS。覆盖升级（静默 `/S /D=D:\QIO`，exit=0、14.3 秒、安装器未自动启动 QIO）：文件级 U1–U8/U10 PASS、U9 启动退出与 U11 更新检查 SKIP；用户数据保留（`D:\QIO-data\app.db` sha256 与 instance_id 不变、数据表计数与关键 settings/凭据不变；安装目录 `papers_leiwenqiang` 的 7 个文件逐字节保留；注册表 DisplayVersion=0.3.2、DbBaseline 保留；开始菜单指向 `D:\QIO\qio.exe`）。**UNVERIFIED/待补测**：安装版真机矩阵 A–G（外观/DPI 100/125/200、交互与 poll/overlay 真实命中、QIO 回归、三模式与回退、干净安装/卸载/应用内更新）本轮按用户决定未执行；Win10（build<22000 自动 native）/RDP/混合 DPI 无环境；overlay 左上 resize strip 1px 迟滞待真实光标复核。补测指针：`D:\qio-dev\qio-032-evidence\REPORT-032.md`、`D:\qio-dev\qio-032-evidence\acceptance\runbook-quiet-desktop.md`、`D:\qio-dev\qio-032-evidence\install\upgrade-result.json`、`D:\qio-dev\qio-032-evidence\release\sig-verify-0.3.2-installer.json`。）
<a id="rollup-242"></a>

最后核对：2026-11-11（**QIO 0.3.1 应用内更新 522 故障已定位并修复：第三方加速节点 `gh.llkk.cc` 返回 HTTP 522，v0.3.1 `latest.json` 下载地址已切到可用节点；安装包与签名未变、无需重装**：现象：用户电脑上的 QIO 检查 0.3.1 更新时报告 HTTP 522。定位：522 是 Cloudflare 回源超时，来自更新链路中的第三方加速节点 `gh.llkk.cc`（实测其 latest.json 与安装包 URL 均 522；`ghproxy.net` 500/连接失败；`ghfast.top` 200；GitHub 直连 200）。`gh.llkk.cc` 同时是 v0.3.1 `latest.json` 里 `windows-x86_64` 下载 URL 的主机；按 tauri-plugin-updater 2.12.0 源码，检查更新会按端点顺序继续尝试（非 2xx 只记日志、不终止），所以 522 发生在清单内**安装包下载**阶段。修复：重新上传 v0.3.1 的 `latest.json` 资产，下载 URL 改为 `https://ghfast.top/https://github.com/HebiIsHere/QIO/releases/download/v0.3.1/QIO_0.3.1_x64-setup.exe`（同一安装包与同一 minisign 签名，未重打、无需重装）；`frontend/src-tauri/tauri.conf.json` 更新端点顺序调整为 GitHub 直连优先、可用加速节点次之、失效节点留作兜底（仅影响未来构建）。验证：`https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json` 返回 HTTP 200 / version=0.3.1 / 新下载 URL；目标资产经 `ghfast.top` HEAD 200 且 Content-Length=129,224,634；`latest.json` 与 `.sig` 的签名 key id `5af7e96c8e24bf8b` 与内嵌公钥一致、未变。边界：加速节点是第三方服务，可能再次失效；若再遇 522 可直接从 GitHub Release 下载 `QIO_0.3.1_x64-setup.exe` 手动安装（签名校验仍由更新器/安装流程保证）。详见 `docs/releases/v0.3.1.md` §六。）
<a id="rollup-243"></a>

最后核对：2026-11-11（**v0.3.1 已发布：main 合并并推送、tag v0.3.1 与 GitHub Release 三个资产已上传；完整 CI 矩阵在发布候选提交上先红后绿，发布闸门 18 项 PASS**：基线 `origin/main` @ `a20f5e1f`（v0.3.0），发布候选/受测代码 SHA `fc658ebdd2c58d904f455f3b5ab7fbcfb56190a3`（main 先快进合并 `fix/topic-review-20261110` @ `878a0475`，再从 main 做 0.3.1 版本号 7 处 + 发布说明提交），tag `v0.3.1`（annotated tag object `2f4aa2cd`）指向该提交。**CI**：push main 触发 [run 42996466316](https://github.com/HebiIsHere/QIO/actions/runs/42996466316)，首跑仅 `backend (py3.12)` 失败 —— 一项计时用例 `test_interactive_during_heavy_work::test_a_cancel_request_is_served_while_slow_prediction_runs` 在 py3.12 runner 负载下 458ms 超 300ms 预算（同用例 py3.11 通过），按既有「负载敏感 flake」口径对失败 job 重跑（job `130455047486`）后通过；最终 backend py3.11/py3.12/windows、frontend、rust ubuntu/windows、frozen-worker、install-e2e、docs 全部 success，未为 flake 改产品代码。**构建/发布**：用本机更新签名私钥 + 口令（仅环境变量）经 `scripts/build_installer.ps1` 完整链路（内置 fp32 模型 / 自带 Python 3.11.16 运行时 33.9MB / 重建 sidecar 60.4MB / 卸载助手 / tauri build / NSIS 补丁 / 签名 / latest.json）产出 `QIO_0.3.1_x64-setup.exe`（129,224,634 字节，SHA256 `3be47c8141726589265dd2a4eb1c657bc61bc7633eea4a1a6b70ad2953ca9882`，更新签名 key id `5af7e96c8e24bf8b` 与内嵌公钥一致）；`scripts/release_gate.py` **18 PASS / 0 FAIL**（安装包/SHA256/latest.json 版本与签名结构/内置模型/sidecar 新鲜度与逐字节一致/NSIS 载荷/卸载契约/构建 manifest 身份），`publish_release.ps1` 先闸门后发布 `gh release create v0.3.1` 并上传 exe/exe.sig/latest.json；应用内更新源 `https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json` 实测 HTTP 200 且 version=0.3.1。**本版内容**：v0.3.0 之后的对话页 0.3.0 七项与 17 项一致性修复、统一话题判断与申请流程、话题系统结构整理（完整位置状态/导航命令身份/逻辑答案执行权与共享暂存）、复核补修 R1—R19（依据链/取消目标身份/原子导航/普通回答统一答案身份/保存失败暂存与恢复清单可见性/互动板提交依据与默认话题），详见 `docs/releases/v0.3.1.md`。**诚实边界**：本轮未执行真机安装→首次启动→覆盖升级→应用内更新→卸载的人工 E2E（CI install-e2e 与离线闸门只证明包结构与接线）；安装包未做 Windows Authenticode 代码签名（与既往一致）；真实厂商模型成功路径与浏览器端到端未验证。详见 `docs/releases/v0.3.1.md`、`docs/releases/release-history.jsonl`。）
<a id="rollup-244"></a>

最后核对：2026-11-11（**话题系统复核补修 R19（承接 9de91bb 复核确认的两个剩余缺口）：实现、集成、定向验收完成；按本轮纪律只做定向验证，未启动全量、未触发 CI，未合并 main、未打标签、未发布、未改变生产更新源**：受检分支固定为 `fix/topic-review-20261110`，基线 `9de91bb`（= origin，工作树干净）。① **首次互动板提交的默认话题**：`interactive_store.submit` 的 `accept_turn` 在受理快照无 `topic_id`（受理这一刻还没有当前位置）时，按既有兜底语义 `AppContext.current_topic()` 只读解析默认话题（必要时创建默认话题节点；不 enter_topic、不写 Anchor/cursor、不推进版本），写回同一份 `basis["topic_id"]` 并作为轮次 topic 与 `turn.board_topic_id`；位置版本沿用同一份受理快照，之后用户切到 B 时轮首补锚/轮末推进按 R17 依据链 CAS 被拒（零位置副作用零广播），提问与回答都写入默认话题、权威位置保持 B、position_version 不推进、不发布切回默认话题的 ANCHOR。② **保存失败后的恢复清单可见性**：新增 SSE 事件 `RECOVERY_INBOX_CHANGED`（`CRITICAL_EVENTS`，payload record_id/turn_id/topic_id/kind/failed_stage/action）；`turn_orchestrator.persist` 在 `save_normal_answer` 抛错路径按 `answer_key_for` 查**已提交** pending 恢复记录，查到才发布（查不到不发、通知异常不掩盖原异常、原异常照抛）；前端收到事件复用既有 `session.loadRecoveryInbox()` 刷新，同实例已有请求在途时只登记「完成后补拉一轮」，由该请求 finally 解锁后补拉，保证新记录最终可见，普通并发单飞语义不变；点击「重试回答」继续走既有补存入口。验证：集成代码受测 SHA `2059e5aa`；Lead 真实 HTTP + fake provider 集成验收 11 passed（P1 两条含无导航正常路径、P2 一条含事件 record_id 与既有入口补存）、A 相邻回归 69 passed、B/事件相邻回归 45 passed、前端定向 72 passed / 8 files、`npx vue-tsc --noEmit` exit 0；基线 `9de91bb` 上同一集成用例 2 failed / 1 passed（P1 归属 B、P2 新事件不存在；P1 无导航路径基线即通过）。A/B 各自基线红与绿证据见 `D:\qio-dev\r19-evidence\`。**本轮未运行全量 pytest / 全量 vitest / 生产构建 / CI，未做真实浏览器浏览器端到端与真实模型验证**；P1 只修互动板提交入口，P2 通知只覆盖 persist 普通回答保存失败路径；事件不是清单权威（权威仍为 GET /api/recovery/records）。详见 `docs/topic-unify-r19-20261111.md`、`docs/topic-unify-r19-contract-20261111.md`、`docs/architecture.md` §22.11。）

<a id="rollup-246"></a>

最后核对：2026-11-11（**话题系统复核补修 R18（承接 2384a0af 复核确认的两个剩余缺口）：实现、集成、定向验收完成；按本轮纪律只做定向验证，未启动全量、未触发 CI，未合并 main、未打标签、未发布、未改变生产更新源**：受检分支固定为 `fix/topic-review-20261110`，基线 `2384a0af`（核对 origin 同 SHA、工作树干净）。① **互动板提交的受理依据**：`interactive_store.submit` 的 `accept_turn` 在受理这一刻只读一次与 `/api/turns`、`/api/turns/{id}/resend` 完全相同的受理快照（`services/turn_basis.submission_basis`，`api/server.py::_submission_basis` 改为同一来源委托），轮次原话题与 `turn.board_topic_id` 取同一快照 topic，`ctx.turns.submit(..., basis=basis)`；排队中的互动板提交轮期间用户手动导航到 B 后，旧轮首补锚/轮末推进按 R17 依据链 CAS 被拒（trace 记录、零位置副作用零广播），用户消息与正式回答仍归属受理话题 A，权威位置保持 B、`position_version` 不推进，不再广播 A 为当前位置。② **普通回答保存失败可重试**：`save_normal_answer` 失败路径在**同一事务**内写共享暂存（`topic_answer_runs.staged_*`）并 upsert 一条 `failed_stage="answer"` 的 pending 恢复记录（同 answer_key 复用既有 pending 记录、已 answered 不复活、另一活跃执行者持有时不覆盖不建记录、任一步失败整体回滚、不掩盖原异常），既有 `POST /api/recovery/records/{id}/retry-answer` 入口因此可见并可补存；补存只写一条正式回答、不再调用模型、不重复写原问题，重复/并发重试返回同一 answer_id，恢复记录与执行行同事务收口为 answered。验证：集成代码受测 SHA `e3e38739`；Lead 真实 HTTP + fake provider 集成验收 15 passed（含任务书 P1/P2 两条验收）、A/B 直接相邻回归 56 + 28 passed、互动受理/续作相邻 45 passed，均 exit 0；基线 `2384a0af` 上同一集成用例 2 failed（P1 位置被改回 A；P2 无待恢复记录）。A/B 各自定向证据与基线红见 `D:\qio-dev\r18-evidence\`。**本轮未运行全量 pytest / 前端测试 / 生产构建 / CI，未验证真实模型语义与浏览器端到端**；`start_interactive_turn`/`app.run_turn`/notify 轮仍 `basis=None`（R17 已知边界延续）；独立验证子代理中途失败，P1/P2 验收由 Lead 集成用例完成并复核两处实现接缝（不宣称独立第三方评审）。详见 `docs/topic-unify-r18-20261111.md`、`docs/topic-unify-r18-contract-20261111.md`、`docs/architecture.md` §22.10。）

<a id="rollup-248"></a>

最后核对：2026-11-11（**话题系统复核补修 R17（承接 929e8d7c 复核的四项问题 + 双连接测试等待顺序）：实现、集成、定向验证与独立评审完成；按本轮纪律未启动全量、未触发 CI，原 r16 全量与 CI 台账只归属实际受测 SHA 929e8d7c，不记到补修提交；未合并 main、未打标签、未发布、未改变生产更新源**：受检分支固定为 `fix/topic-review-20261110`，基线 `929e8d7c12cf5073b32bf832b391df1ea22c2e1a`（fetch 核实 origin 同 SHA、工作树干净）。① **轮次受理依据链**：`TurnManager.submit/reserve` 冻结受理那一刻的轮次归属/接续选择/两类版本，轮首补锚、内部片段落位、轮末推进、边界/容量分段全部以依据链做 CAS，不再临时读最新 position_version 洗白旧动作；排队期间用户的新导航使旧轮位置写入被拒（零位置副作用零广播），回答仍按受理归属写回原话题/片段；本回合自己的工具导航/已获批准操作按本回合命令结果因果更新。F 独立评审发现的「未执行消息重发」同路径也已修复（resend 的 reserve 冻结同一份受理依据）。② **取消目标身份 + 取消响应整份接受**：取消命令必填 `pending_intent_id`（+可选版本），统一入口在事务内先校验目标，取消 A 不会隐式取消 B（409 `continuation_cancel_target_mismatch` / `continuation_request_inactive` 零副作用）；前端所有取消响应先经 `acceptPositionState` 整份接受，拒绝时零部分修改并触发权威恢复，正常取消仍清理提示。③ **一次点击一次导航**：「返回当前开放片段/进入话题最新位置」只发一个 `/api/anchor`，同一事务内落位并清理不再适用接续，失败整份回滚，重放零落位零广播；用户单独取消仍走既有取消入口。④ **普通正式回答统一答案身份**：普通保存与恢复入口共用 `answer_key_for(turn, user_msg)`；唯一性复用原 answer_id、同事务收口同 answer_key 恢复记录/执行行、保存失败先写共享暂存再抛（另一记录只补存不调模型）、旧库空 answer_key 仅在可靠归属时关联补写（未新增迁移）。⑤ **双连接测试**改用共享「任一执行者进入」事件 + try/finally 释放 + 确定性的 A/B 两种获胜顺序。另承接并保留 r16 全量失败项的已有后续修复（工具导航 related 边 + 快照 nav 断言），复现确认后定向通过；前端 router-aliases 两项为原批次负载敏感 flake（单独复跑 3 passed），不归因补修。验证：集成代码受测 SHA `6fac319707fdd64fc7a4a0471d4b17c135a96645`；Lead 最终定向后端 364 passed / 38 文件 + resend 修复定向 31 passed / 5 文件、前端 171 passed / 16 文件、全仓 `npx vue-tsc --noEmit` exit 0、第三方声明检查通过、保留修复 p7 定向 3 passed；F 独立后端 14 passed（基线红 8 failed/5 passed；其新增 resend 独立回归基线红 1 failed）+ 前端 7 passed（基线红 5 failed/2 passed）并做四项边界评审（其发现的 resend 入口已修复并在新集成 SHA 上独立复验）；E 双连接组合 5 轮每轮 21 passed。**本轮未运行全量 pytest / 全量 vitest / 生产构建 / CI**，原 r16 全量与 CI 结果只归属 929e8d7c。未验证：真实模型中文语义、浏览器端到端、Windows runner/安装包 E2E、真实厂商、外部模型严格 exactly-once。详见 `docs/topic-unify-r17-20261111.md`、`docs/topic-unify-r17-contract-20261111.md`、`docs/architecture.md` §22.9。）
<a id="rollup-249"></a>

最后核对：2026-11-11（**话题系统结构整理 R16：实现、集成、定向验证与独立评审完成；唯一一次全量本地批次与唯一一次完整 CI 将在冻结受测 SHA 上启动，只核验启动事实、不等待完成；未合并 main、未打标签、未发布、未改变生产更新源**：受检分支 `fix/topic-review-20261110`，起点 `390fca1f6991f7cb68d127685e71072040ee89a7`（已 fetch 核实 origin 同 SHA、工作树干净、无后续修复）。三项结构整理：① **完整位置状态与统一变更入口**：新增单行表 `position_state`（position_version + db_identity + 因果字段）与 `navigation_commands`，完整状态由既有 cursor/continuation_intents/navigation_version + open_fragment_id 同源读取；`PositionStateService.apply()` 成为唯一位置写入口（单事务完成身份/摘要校验、CAS、Anchor、pending、两类版本、命令结果），导航服务/工具/HTTP/编排内部推进全部收口；nav_version 只表达真实导航决定，position_version 表达任何真实位置状态变化（含自动分段、内部落位、接续状态）。② **所有导航请求的命令身份与幂等/失效**：request/operation/internal 三类身份；同身份同参重放零写入并返回既有结局+当前 position，同身份异参 409 冲突零副作用，依据过期 409 `navigation_command_stale`，失效旧请求 409 `continuation_request_inactive`；手动导航必填 request_id+base_nav_version；命令结果持久化、跨重启不复活旧控制权。③ **同一逻辑答案执行权与共享暂存**：`topic_answer_runs` 追加 phase 与 staged_answer/staged_at/staged_model，暂存正文按 answer_key 共享（记录 A 生成成功保存失败后，记录 B 只补存不再生成）；保存事务原子收口唯一答案与全部同 answer_key 记录，旧执行者迟到写全部 `recovery_execution_superseded` 零写入，恢复不导航。前端统一 `acceptPositionState` 整份接受（旧状态整份拒绝、同版本冲突不合并并触发权威恢复、身份/版本排序、草稿跟随独立幂等消费、快照先到不丢等待草稿、业务代码不再直接 setAnchor）。迁移只追加 83+补偿 84（SCHEMA_VERSION=COMPENSATION_VERSION=84）。验证：A—F 六条隔离分支实现与定向；E 独立参考模型（固定种子）+真实 HTTP+双连接并发+有界真实进程退出/接管+fake 模型真实事件流；C/E/F 前端 store 与事件接线；F 独立复现基线红→集成绿与实现评审；Lead 最终定向批、`npx vue-tsc --noEmit`、仓库文档/第三方/发布闸门/workflow 契约检查。未验证：真实模型中文语义准确率、浏览器端到端界面核对、外部模型严格 exactly-once。详见 `docs/topic-unify-20261111-contract.md`、`docs/topic-unify-20261111.md`、`docs/architecture.md` §22。）
<a id="rollup-250"></a>

最后核对：2026-11-11（**话题系统复核补修 R1—R4：实现、集成、定向验证与独立评审完成；按本轮纪律未启动完整矩阵，推送后仅用 targeted-verify 定向验证，真实 CI 状态与最终 SHA 以最终交付报告为准；未合并 main、未打标签、未发布、未改变生产更新源**：受检分支 `fix/topic-review-20261110`，起点 `44d92fb38338bb81a315d528abbdcad5eef79f69`（已 fetch 核实 `origin/fix/topic-review-20261110` 同 SHA、工作树干净、无后续修复）。修复四项：① **R1** 决策位置快照移到 `begin()` 之后、异步 `build_context` **之前**，新增装配后只读复核 `_verify_decision_basis`（fresh/superseded/unknown，绝不回填新版本）；装配期间用户改选历史/切走再返回/待接续变化时，旧依据的新导航被写入前 CAS 判 stale，用户浏览不取消原问题、已绑定回答仍按原归属完成，同轮工具导航只经权威结果因果更新。② **R2** 前端 ANCHOR 改为「先判定是否接受，再统一更新」：操作/轮次关联拒绝 + `nav_version` 主序（同版本仅合法细化、读不到版本时 instance+seq 兜底）+ 接受后才更新位置/待接续/草稿；被拒绝的旧事件不调用 setAnchor、不迁移草稿；ANCHOR 增加 `instance_id`，`/api/runtime/state` 增加同源 `anchor` 快照。③ **R3** 新增 `register_and_position_continuation`，把登记/有效性/Anchor 落位/版本推进放进同一事务；路由区分幂等复用（200 replay 零写入）、失效旧请求（409 `continuation_request_inactive` 零写入）、真实新选择（200 changed，版本 +1、一次 ANCHOR）、同 request_id 参数冲突（409 零写入）。④ **R4** 追加迁移 81 + 补偿 82：按 `answer_key` 收口逻辑答案执行权（`topic_answer_runs`），执行权 =（answer_key, generation, owner）；模型/装配期间心跳续租（短事务、不持写事务、不全局锁）；接管只在租约到期且 `InstanceRegistry.owner_alive` 明确 False 时发生；答案暂存/保存/成功收口/失败/释放全部校验执行权，旧执行者迟到写入返回 `recovery_execution_superseded` 且零写入。定向证据：各实现者新用例先红后绿；Lead 最终后端定向批 196 项、前端定向批 173 项、全仓 `npx vue-tsc --noEmit` 均 exit 0；F 独立用例后端 22 项/前端 12 项在只读基线副本上分别 17 failed/5 passed 与 9 failed/12 项中 9 failed 3 passed，主工作树全绿。基线 CI run `42825357813` 属于 `1abe82d7`（唯一失败是 F01 旧断言，已在 `44d92fb3` 更新），`44d92fb3` 无 CI run——不得记作本轮验证。真实模型语义准确率未验证；外部模型调用不保证 exactly-once。详见 `docs/topic-review-r1r4-20261111.md` 与 `docs/architecture.md` §21。）
<a id="rollup-251"></a>

最后核对：2026-11-10（**话题重构审查十四项修复（F01—F14）：实现完成、定向检查与独立复核通过，最终完整批次与唯一 CI run 在最终受测 SHA 上启动（结果与 SHA 以最终交付报告为准）；未合并 main、未打标签、未发布、未改变生产更新源**：审查基线 `feat/topic-application-20261110` @ `ab140e75549dea4d6593bd3593706c7e6b0cc4e4`（已 fetch 核实 `origin/feat/topic-application-20261110` 同 SHA，其 merge-base 为 `origin/main` @ `a20f5e1f`；基线 CI run 42798647336 = success），修复分支 `fix/topic-review-20261110`（隔离 worktree 开发，原工作树他人未提交改动未触碰）。本轮按契约 `docs/topic-review-20261110-contract.md` 修复审查保留的问题与 N01—N10：① F01 普通工具/过程说明不再提前关闭话题决策，只有准备发布正式答案且发布前提（无未完成操作、归属/上下文分步事实齐备）满足才进入可回答阶段；② F02 主动要求≠执行成功，决定层与执行层分开，冲突/可重试失败后同精确参数版本可合法重试原工具；③ F03/F04 恢复记录持久化（追加迁移 79+补偿 80）、原子租约、并发去重、唯一逻辑答案、答案与成功状态同事务，恢复事项独立于活动轮次（前后端）；④ F05 决策依据形成时冻结原问题/来源/接续选择/导航版本，操作继承快照、同轮自己成功导航因果更新，旧模型结果不覆盖用户后来的选择；⑤ F06 归属迁移失败/话题后置异常进入可恢复失败、零正式答案、恢复先修归属；⑥ F07 精确执行参数决定批准版本（宽松归一化只作查重证据）；⑦ F08 重复接续登记不推进导航版本；⑧ F09 拒绝证据沿 same_stage/source_fragment_id 来源链继承容量分段；⑨ F10 查重冲突确认拒绝进入统一终态；⑩ F11 新增只读 `lookup_topic` 真实话题解析（零导航副作用）；⑪ F12 ANCHOR 事件新增操作关联字段，删除草稿通配跟随，只消费本次操作权威成功结果；⑫ F13 封存后迟到答案写入原片段归属的 messages 行（唯一 answer_key/迟到标记），读取/检索/导出统一；⑬ F14 删除无生产调用的 `continue_from_history` 组合入口，改用登记+落实两阶段；⑭ 保留模板数据库/并行串行分组/CI 去重等既有测试提速成果。真实模型自然语言判断准确率**未**验证（fake/mock 只证明接线与分支衔接）；恢复的外部模型调用不保证 exactly-once（已保证唯一持久化与已暂存正文只补存）。详见 `docs/topic-review-20261110.md` 与 `docs/architecture.md` §21。）
<a id="rollup-252"></a>

最后核对：2026-11-10（**话题重构审查五项 P1 修复：实现完成、定向检查通过，首轮冻结提交的完整批次与 CI 暴露 11 项后端失败并已分类修复（2 条集成约定/清单 + 8 条 P1-02 新语义测试更新 + 1 条机器时序抖动），修复后重新冻结并重跑完整批次与 CI（运行中）；未合并 main、未打标签、未发布**：基线 `03b3eab708655976d5afb86b7a8ed58b32ffc3f5`（= `origin/feat/topic-application-20261110` 尖端，其父 `354eef36`），分支 `feat/topic-application-20261110`。五项：① P1-01 删除程序侧关键词/正则授权识别与对话轮前直切，语义判断唯一交回主循环模型（原工具参数 `intent=user_request|suggestion`，缺省安全侧；规则单源 `prompts.TOPIC_SEMANTIC_POLICY`，含否定/引用/解释/条件/改口/指代反例）；② P1-02 后端建立话题阶段门（`TopicPhase` + `TOPIC_PHASE` 事件），决策/等待/执行/上下文准备期间不发布任何正式正文，`answerable` 后恢复流式且本轮归属固定；③ P1-03 分步事实与可恢复失败：上下文装配异常/超时/空不再回落到旧上下文，保留待重建记录，`topic_context_prepare_failed` + `retry-answer` 只重做未完成步骤（不重跑话题工具、不新增用户消息）；④ P1-04 申请绑定单调导航版本（追加迁移单行表 `navigation_version`；确认前复核 + 写入前 CAS 条件更新；失效≠拒绝）；⑤ P1-05 稳定 `operation_id` 衔接改名/查重/重试（名称是带版本参数；同 operation+同参数版本合法重试可进既有冲突确认；重复确认/回调/超时/刷新幂等至多消费一次）。同时处理已发现失败：`AppContext` 关闭时解绑派生任务实例身份（并行批次两例失败的根因之一）、r9g 用例读线程纪律、Windows 分区脚本 cp1252 输出、前端时间断言按本地时区构造；附件上传 Windows 500 已补真实响应正文与服务端脱敏诊断（历史 CI 归档日志缺正文，未 100% 归因，如实保留）。文档与实现一致：`docs/architecture.md` §21 重写、旧契约标注被取代、本轮契约 `docs/topic-application-p1r-contract-20261110.md`。真实模型自然语言判断准确率**未**验证（fake/mock 只证明接线与分支衔接）。）
<a id="rollup-253"></a>

最后核对：2026-11-10（**话题判断与申请流程重构 + 全量后端测试提速：实现完成、定向检查通过，唯一全量批次与 CI 验证中；未合并 main、未打标签、未发布**：基线 `origin/main` @ `a20f5e1f` → 集成分支 `feat/topic-application-20261110`（从 `fix/conv-page-030-20261109` @ `354eef36` 切出）。① 统一判断：相似度只作证据，预测器/分类器不再发布可执行切换建议（旧 `TOPIC_SWITCH_SUGGESTED` 与 `/api/topic-switch/*` 退役），本轮主模型结合当前讨论状态与候选话题作唯一判断（延续/切换/新建/无法判断，无法判断正常回答）；证据模块 `agent/services/topic_decision.py` + `prompts.PROMPTS["TOPIC_DECISION_POLICY"]` 单源，由 `turn_orchestrator` 注入本轮 system。② 申请流程：模型调用原 `switch_topic`/`create_topic` 时程序先建申请（复用审批身份/有效期/单次消费/持久化），批准后执行原工具、把本轮提问与绑定搬到目标话题、重装目标上下文再继续正式回答；拒绝/取消在原话题回答且不标用户停止；关闭只收起；等待期可写草稿但该对话发送禁用；确认后草稿跟随。③ 校验：话题模块 30 项（判断证据 17 + 集成 13）、申请 28 项、扩展回归批与前端定向套件通过；真实前后端视觉/交互验证见 `docs/topic-application-20261110.md`。④ 测试提速：模板数据库（真实迁移生成、每 worker 一次、每用例 backup 克隆、迁移/持久化测试仍走真实迁移）+ 受控 pytest-xdist + 显式 serial 分组（113 条，逐条原因）+ 唯一入口 `scripts/run_backend_suite.py`（并行组/串行组分阶段 JUnit，两组并集=全量、交集=空）；实测 DB 准备 334ms→克隆中位 5.27ms、`test_turn_journal_facts.py` 同环境 4895→2586ms；完整前后对比与唯一全量结果**待完整结果**。⑤ CI：删除 Linux backend job 与全量重复的独立 worker 测试步骤，两个 backend job 改走同一入口、分阶段 JUnit 分别上传/注解；触发与矩阵未改；本轮只触发一次完整 workflow（推送后记录 run）。未验证边界：真实模型判断准确率、Windows runner 实际行为、完整全量耗时。详见 `docs/topic-application-20261110.md` 与 `_lead-logs/test-perf-baseline-20261110.md`。）
<a id="rollup-254"></a>

最后核对：2026-11-09（**对话页 0.3.0 开发与修复完成实现、定向验证与真实虚拟列表浏览器回归；未合并 main、未打标签、未发布、未触发 CI**：基线 `origin/main` @ `a20f5e1f7004f57758eef914d464115ce2b8cdd2`（v0.3.0 实际实现），分支 `fix/conv-page-030-20261109`，功能与测试提交 `b5e64106f221b550b6d1b87e218625f8cc46b42c`。七项：①`run_shell` / `web_search` / `web_fetch` 的单次失败默认只保留执行记录；任务栏按结构化 `code` / `category` / `turn_journal` 结束事实 / 同轮同工具尝试链判定「值不值得展示、是否需用户处理」，不按错误文本关键词猜；过滤在权威快照生成处完成，当前/历史/计数/徽标/顶部失败通知同源，执行记录与消息详情原样保留；②设置返回阅读位置改为「话题 + 轮次稳定身份 + 轮内锚点 + 文本片段 + 视口相对偏移」，按真实布局逐帧有界校正，用户接管/切话题/卸载隔离，原目标不在加载范围时按分页有界寻找并回退说明；③「回到最新」并入输入区辅助入口行固定末尾（与真实胶囊同列、强调色实底、角标区分），移除原独立浮动定位与监听，只改变阅读位置、不取消接续选择；④过程区区分「本轮回复结束 / 某次调用失败 / 用户目标完成 / 等待审批」，知识提交 `evidence_not_found` 默认显示可读结论、原始细节展开，最终答复校准不虚构提交或审批；⑤普通对话不再每轮重复话题名、工具任务折叠行不再重复来源、元信息统一 `--fs-meta` 并去掉悬停才可读；⑥Windows 原生窗口外轮廓在壳侧用 DWM 系统圆角偏好 + 去 DWM 白边（不提供任意像素半径、不在网页容器伪装），本机无 Rust 工具链故**未编译/未真机验收**；⑦定向测试全部通过；前端全量执行一次（534 files / 4605 tests，4603 passed；2 项路由用例在与后端全量并发的高负载下动态 import 超时，单独复跑 3/3 通过）；后端全量两次启动均因本机环境极慢（约 1%/分钟）未在合理时间完成，**未得到全量结论**；真实虚拟列表浏览器回归 27/27（同一段落视口偏移 180.19px → 180.19px）。证据：`docs/conversation-page-030-round-20261109.md`、`docs/verification-shots-conv030/`。未验证边界：Windows 原生四角/阴影/多 DPI、安装版视觉、真实厂商与联网、真实 shell 沙箱。）

<a id="rollup-256"></a>

最后核对：2026-10-30（**v0.3.0 发布包按用户要求换包：应用图标换为粉色轨道品牌标志**：main 与 tag `v0.3.0` 重指向 `b8e9e321e6a1fe017835700283fee6519e6e0ee7`（仅图标资源变化；按用户明确要求未跑测试、未触发 CI，直接换包）。新安装包 `QIO_0.3.0_x64-setup.exe` 128,907,469 字节，SHA256 `df0d77c344c3cbfa2f78128f3a15d7515d11ea4296b5b000c7a22ca2923093b4`；`.sig` 与 `latest.json` 同步更新（已用内嵌更新公钥对 BLAKE2b-512 预哈希做 ed25519 验签 PASS），GitHub Release 三个资产已替换并验证下载；发布闸门 18/18 PASS。图标母版 `frontend/src-tauri/app-icon.png`（1024×1024 透明底，居中约 82%）经 `npx tauri icon` 生成全平台图标；应用 exe / 快捷方式 / 托盘使用新图标，NSIS 安装器文件图标沿用默认（与换包前一致）。
<a id="rollup-257"></a>

最后核对：2026-10-30（**v0.3.0 已发布：main 已合并、标签已推送、GitHub Release 已创建并上传资产**：候选分支 `fix/release-step6-native-validation-20261029`，构建/受测代码 SHA `b9cd1ea755b590ed5787b07a1b50de7a04106ea4`（完整 CI run 40916707651 全部 job 通过：backend py3.11 / py3.12 / windows-latest、frontend、rust ubuntu / windows、frozen worker、install e2e、docs consistency；本地全量 backend pytest 与 frontend 类型检查/全量测试均通过），发布 tag `v0.3.0` 指向同一提交，main 合并提交 `3c74d07dbee115781394b0f982ee15cb366a2997`。发布产物：`QIO_0.3.0_x64-setup.exe`（128,959,882 字节，SHA256 `336f2c50c8e4c3096d318e74fad26e78c2287fe5645cd4ee389da641f2e135d2`）、`.sig`（minisign ED，已用 tauri.conf 内嵌公钥对 BLAKE2b-512 预哈希做 ed25519 验签 PASS，key id 5af7e96c8e24bf8b）、`latest.json`（880 字节，已重写为 tag 下载地址）；发布闸门 18/18 PASS；应用内更新源四个 endpoints 未改。发布页：https://github.com/HebiIsHere/QIO/releases/tag/v0.3.0 。安装包未做 Windows Authenticode 代码签名（与既往版本一致）；真实厂商成功路径仍 NOT VERIFIED（Command Code 401 / DeepSeek 402），首次引导全流程、看图、互动恢复、卸载显式删除选择等未验证项见 `docs/release-step6-native-validation-20261029.md`。发布前唯一修复是 `i2v2-a-*` 三处用例的跨用例异步残留隔离（只改测试，产品代码无改动）。
<a id="rollup-258"></a>

最后核对：2026-10-29（**发布前第六轮 Windows 候选安装包与真实服务验证完成；未合并 main、未打标签、未发布、未触发 CI**：分支 `fix/release-step6-native-validation-20261029`，基线第五轮已验收 `1e8592b5275042036a8b33ffab2199273ba4ae3f`，构建代码 SHA `f9d250cfecee4aef3f0703ced16ba331bbce844d`（0.3.0 版本同步，10 文件 +11/−11，未升级依赖）。候选为 origin/main `1b03541eedd2dcaa9b82d6102108d717c71c6fb4` 的严格后代（0 behind / 318 ahead），main 无独立新增提交，v0.3.0 标签本地/远端均不存在。用脚本既有完整链路从干净检出构建 `QIO_0.3.0_x64-setup-UNSIGNED-TEST.exe`（128,950,995 字节，SHA256 `3c323894e63acf4d4d1baf8eb4dd9edffa06d057b2aba018cb669d55cf3924f4`，构建清单 commit=f9d250c / signing=unsigned-test）；本机无更新签名口令、无 Windows 代码签名证书，未伪造 .sig/latest.json。六项：①全新安装/首启 PASS（内置 Python 3.11.15、ONNX 模型真实加载、检索实际命中；首次引导页面可达但必填项自动填充未完成，全流程 NOT VERIFIED）；②0.2.10→0.3.0 覆盖升级 PASS（话题/消息/知识/板面/凭据引用/设置保留，schema 51→74 只追加，二次重开幂等）；③托盘隐藏/恢复、直接退出自然 exit=0、无孤儿 sidecar、lease 清理 PASS（ask 弹窗点击未单独验证）；④真实厂商 NOT VERIFIED（Command Code 401、DeepSeek 402 余额不足，属真实账户/服务状态），受控假厂商下流式/停止/500 重试、同 Key 多模型与三种后台用途归属、互动主链路、附件小样本 PASS，真实看图/互动恢复/首次引导全流程 NOT VERIFIED；⑤更新失败窗口级 PASS（失败可见、不伪装已是最新、失败后可用、重启正常），真实签名验签/下载篡改拒绝 SKIP/NOT VERIFIED，生产更新源未改；⑥静默卸载默认保留数据 PASS、不影响既有安装 PASS，显式「删除应用数据」选择 NOT VERIFIED（静默模式跳过勾选页）。实际产物闸门 13 PASS / 2 预期 FAIL（latest.json、installer.sig）/ 1 WARN（updater.artifacts），exit 1；构建/装置问题均不改产品（首次构建缺 node_modules 用 npm ci 补齐；install_e2e 端口污染与 verify_install_desktop 注册表收尾属装置问题，已干净复跑/还原）；本机 D:\QIO 744 文件 sha256 与 D:\QIO-data app.db 本体未变。全部新增提交带 [skip ci]，仅版本号与文档；未跑全量测试。详见 `docs/release-step6-native-validation-20261029.md` 与 `docs/releases/v0.3.0-candidate.md`。）
<a id="rollup-259"></a>

最后核对：2026-10-29（**发布前第五轮补充：互动页直接进入时执行记录自动出现（R5b）完成；未合并 main、未打标签、未发布、未触发 CI**：基线/分支尖端 `681d610369e533ce651d71332fede11ccde87b11`，分支 `fix/release-step5-integration-validation-20261029`，修复提交（本轮受测代码 SHA）`a1531e4980c909697a470ba9942121850fd3c8c9`。根因：普通对话页负责 `history=idle` 时的首次 `loadHistory`；互动页只调用 `reloadHistoryIfStale`，而 `refreshIntentExecutionRecords` 遇 `idle` 直接返回 —— 直接进入 / 刷新互动页后确认并执行，执行记录不会自动出现，必须先切到普通对话页。修复：`InteractiveConversation.onMounted` 在 `history=idle` 时复用既有 `session.loadHistory()`（同一读取入口、既有去重与请求代号/话题归属保护），已加载则继续既有 stale 刷新；不轮询、不伪造记录、不强制跳页，不改 store 刷新逻辑、展示层与后端。先失败后通过回归：新增 `release-step5b-history-bootstrap.test.ts`（修复前 1 失败 2 通过；修复后 3 通过）；相关刷新/展示定向 vitest 12 文件 84 项 exit 0、`npx vue-tsc --noEmit` exit 0。真实前后端 + 本机扮演的受控模型服务复验：入口 A（新上下文直接 `#/interactive`，含确认前一次刷新）记录 t+514ms 自动出现「正在处理」、t+4773ms 自动更新「已完成」，结果入口保留、内部绑定文字不出现、URL 全程 `#/interactive`、console 0 错误；入口 B（先 `#/` 再 `#/interactive`）t+447ms / t+4867ms 同结果。面板在确认瞬间按既有「板面操作自动收起」收起（既有行为），真实重新展开即见记录（非切页、非刷新）。未改后端、版本号、权限规则、视觉、DB schema 与 CI 工作流；未跑全量测试、未跑前端生产构建、未重跑六项集成、未触发 CI。详见 `docs/release-step5b-interactive-history-bootstrap-20261029.md`。）
<a id="rollup-260"></a>

最后核对：2026-10-29（**发布前第五轮合并前集成验证完成；未合并 main、未打标签、未发布、未触发 CI**：候选代码 SHA `dc97b25ea3817c1ad5445959a7b758d2adf9ad61`（第四轮交付尖端），分支 `fix/release-step5-integration-validation-20261029`。main 关系：`origin/main` = `1b03541eedd2dcaa9b82d6102108d717c71c6fb4`，候选是 main 的严格后代（313 ahead / 0 behind，merge-base = main），main 无独立新增提交，完整修复链保留、无需重放或合并提交。六项清单：①启动与入口 PASS（隔离空数据完成现有 7 步引导进主页、对话/互动/设置切换、真实 main 旧数据样本 schema 70→74 升级保留与二次重开幂等）；②普通对话 PASS（流式首个正文早于假厂商结束 3.542 秒、界面停止 cancelled/user_stopped、500 失败后界面重试成功、历史重开内容与终态一致）；③模型组合 PASS（同一连接 4 个模型：主对话与三种后台用途各自命中，操作期间改配置只影响后续批次）；④互动意图：确认→执行→记录自动更新与重试/恢复 PASS，发现并**最小修复**两个集成阻塞（确认路径结果入口不可达 → 读取侧回退权威账本 `board_operations`；提交轮内部绑定文字作为普通用户消息 → 提交轮标记 `content_type=board_submission` 且前端不渲染，模型可见正文一字不改），修复提交 `d4de01a40552425a5ead9d422af5fd6a467d60d0`，只重跑第 4 项与直接受影响项后 PASS；⑤设置与凭据 PASS（保存成功/失败/连续修改显示值与实际一致、输出速度固定清单通过、凭据未改内容重试不重复建连接、获取模型失败结束等待并可单独重试、刷新重开一致）；⑥搜索与候选 PASS（同类 18 条命中、总数正确、第 9 条与最后一条可定位、无看图能力模型禁作看图候选、未接通用途只读）。定向测试：后端受影响 10 文件 142 项、前端受影响 11 文件 111 项，其余各项定向文件均 exit 0；前端生产构建在两个代码状态各一次（`dc97b25e` 与 `d4de01a4`）均 exit 0；`check_docs`、第三方声明检查与 `release_gate --selftest` 通过（自检只代表检查机制本身，不代表已有安装包验证）。真实厂商调用与 Windows 安装包/发布操作**未验证**（后续原生发布验证）；本轮提交均带 `[skip ci]`，未运行全量测试、未触发 CI。详见 `docs/release-step5-integration-validation-20261029.md`。）
<a id="rollup-261"></a>

最后核对：2026-10-29（**发布前第四轮死代码清理完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线 `04c7df1ecf2aedd45d54b0b9d06ee47a97df3538`（第三轮返修五交付尖端，前三轮成果全部保留），分支 `fix/release-step4-dead-code-cleanup-20261029`。七项已无生产入口的死代码删除：旧设置页 `CredentialCard` / `CredentialModal`（连同三个专属测试）、`KnowledgeCandidateCard`（知识候选已由统一审批层直接 ingest）、`useComposerClearance`（输入区底部让位已由 MessageStream 按共享 composerMetrics 统一处理）、`usePresence`（浮层进出场已由 QModal/QConfirm 承担）、ui store 未使用的 `settingsDraft` 与已被 `saveCps` 取代的 `setCps`；同步清理滚动策略清单、ChatColumn 旧占位引用与设置页 tab 待办里的失效指向，旧测试/mock 不保留。受保护项未动：`frontend/src/components/credentials/CredentialForm.vue`（现仅首次引导使用）、`frontend/src/services/credentials.ts`、当前模型面板（KeyForm / KeyAccessSection）、统一审批链路、前三轮保存与恢复逻辑、历史迁移/兼容/恢复重试与历史验收记录。定向验证：前端定向 vitest（51 文件 / 423 项用例）、`npx vue-tsc --noEmit`、`python scripts/check_docs.py` 全部通过；**仅完成定向验证，未运行全量测试、构建或 CI**，提交使用 `[skip ci]`。详见 `docs/release-step4-dead-code-cleanup-20261029.md`。
<a id="rollup-262"></a>

最后核对：2026-10-29（**发布前第三轮返修五完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线 `966703f53d2153aa63e8e3ebe63f79bcdb2e5095`，分支 `fix/release-step3-settings-reliability-20261029`。输出速度保存：分别维护「用户最新选择」（ui.typewriterCps）与「实际已保存值」（加载确认值 + 本次接口成功返回，不从界面读取）；新增 ui.saveCps 返回本次接口真实结果且不写界面；沿用共享串行保存（同一设置依次、不同设置独立、关闭行为保持原处理）；等待期间保持最新选择，最新失败恢复最后实际成功值并保留错误，全部失败恢复最初确认值。固定清单六项（单次失败、25 成功/75 失败、25 失败/75 成功、两次失败含非默认初值、25/75/50 等待期间不被较早请求改回、最终成功/最终失败）均通过，另核对请求依次执行。提交使用 `[skip ci]`：**仅完成定向验证（前端定向 vitest + 类型检查 + 文档一致性），未运行全量测试、构建或 CI**。详见 `docs/release-step3-settings-reliability-20261029.md`。）
<a id="rollup-263"></a>

最后核对：2026-10-29（**发布前第三轮返修四完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线 `2e902d637b4e75d3fc7fc1ec13a87ed809114a16`，分支 `fix/release-step3-settings-reliability-20261029`。① 提交顺序 ≠ 实际写入顺序：同一设置改为依次保存（后一次在前一次结算后才写入），实际写入顺序确定，回滚依据来自最后实际写入成功的响应；较新操作仍优先，不同设置独立并行；② 最终校准同步生效摘要：记录服务端返回的真实保存值，校准/失败回滚优先用 apply 同时刷新控件与 effectiveFacts（后台整理开关、间隔、对话深度同原则）；③ 免密钥开关适配共享规则：新增真实保存值与 trackSaved，回滚/校准不再用点击瞬间的界面值，并核对记忆/工具/搜索/常规全部 saveNow 调用方；开启先失败、关闭随后成功时最终显示关闭且错误保留。提交使用 `[skip ci]`：**仅完成定向验证（前端定向 vitest + 类型检查 + 定向 pytest + 文档一致性），未运行全量测试、构建或 CI**。详见 `docs/release-step3-settings-reliability-20261029.md`。）
<a id="rollup-264"></a>

最后核对：2026-10-29（**发布前第三轮返修三完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线 `15bbffb55c274cb2ec9b104f95bfdbe7b47fa330`，分支 `fix/release-step3-settings-reliability-20261029`。① 连续保存回滚：`trackSaved` 按写入序号记录真实保存值（迟到旧成功不回退更新的真实值），失败回滚读已记录真实值，并在全部在途结算、最新请求失败后执行最终校准；30、40 都成功（30 迟到）后再提交 50 失败恢复 40；30/40/50 中 50 先失败、40 成功、30 失败最终显示 40；记忆、对话深度与工具设置统一同一逻辑、不同设置独立。② 旧格式模型归属：发现状态新增模型来源签名，只有成功取回才更新，失败 / 空列表尝试不改变来源；旧格式优先用来源签名、其次用无错误的尝试签名兜底；更换地址或 Key 后新配置超时 / 空列表时，重新读取与缓存仍把旧模型列为历史，手动模型、历史记录与用途引用保留。提交使用 `[skip ci]`：**仅完成定向验证（前端定向 vitest + 类型检查 + 定向 pytest + 文档一致性），未运行全量测试、构建或 CI**。详见 `docs/release-step3-settings-reliability-20261029.md`。）
<a id="rollup-265"></a>

最后核对：2026-10-29（**发布前第三轮返修二完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线 `92438384037d609d99363c3780130fc50cf1465c`，分支 `fix/release-step3-settings-reliability-20261029`。① 连续保存回滚：每个设置记录最新请求结果与在途数，成功响应（含迟到成功）写回真实保存值，失败回滚读失败时刻的真实值；整理间隔 24→30 成功、40 失败最终显示 30（两种到达顺序），较新成功仍不会被旧成功覆盖；② 保存期间返回的初始读取：adoptBaseline 不作废在途保存、不清错误，仅更新取消基线，保存失败后取消回服务端保存值（记忆 12000 / 搜索条数 9）；③ 失败反馈不被读取清除：保存失败后迟到的初始读取不再清掉未解决错误（记忆 / 搜索两组）；④ 旧格式目录兼容：没有集合字段但已有发现来源签名时按签名区分当前 / 历史，换地址或 Key 后旧模型进入历史，历史行、手动模型与用途引用保留。提交使用 `[skip ci]`：**仅完成定向验证（前端定向 vitest + 类型检查 + 定向 pytest + 文档一致性），未运行全量测试、构建或 CI**。详见 `docs/release-step3-settings-reliability-20261029.md`。）
<a id="rollup-266"></a>

最后核对：2026-10-29（**发布前第三轮设置可靠性返修完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线 `b4c8afe868079b967090270589956cc31e9f3518`，分支 `fix/release-step3-settings-reliability-20261029`。① 失败回滚：工具记录/后台整理/对话深度分别维护已保存真值，保存失败回到真实值（90 改 30 失败仍 90、24 改 30 失败仍 24），不再拿输入值当基线；② 错误保留：按设置保留未解决失败，两个设置先后失败只修好第二个时第一个错误仍在原反馈区可见；③ 输入保护：工作区、迭代上限等入口在实际输入（update:modelValue）时就建立保护，迟到的初始读取不覆盖未提交输入；④ 取消恢复：组草稿新增 adoptBaseline / savedRevision，初始读取期间已编辑时保留输入但取消回到服务端实际保存值（记忆回 12000 而非 4096、搜索条数回 9 而非 5），并保护更新的保存结果；⑤ 模型获取归属与顺序：失败/空结果/成功在写库与写状态前统一校验「最新请求 + 当前配置」，旧配置超时与同配置较早请求都不能覆盖较新的成功结果，后端 stale=superseded/config_changed、前端静默退场；⑥ 当前目录与历史分开：记录当前配置的发现集合，获取结果/数量/缓存/重载后一致，旧地址模型进入 historical_models 保留（历史、手动模型、用途引用都不删除）。提交使用 `[skip ci]`：**仅完成定向验证（前端定向 vitest + 类型检查 + 定向 pytest + 文档一致性），未运行全量测试、构建或 CI**。详见 `docs/release-step3-settings-reliability-20261029.md`。）
<a id="rollup-267"></a>

最后核对：2026-10-29（**发布前第三轮设置可靠性修复完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：基线为已验收提交 `69c44558487aff3957140dab6a4b7f6bf36a2a92`（上一轮分支尖端，前两轮成果全部保留），工作分支 `fix/release-step3-settings-reliability-20261029`。A 独立设置保存（F08）：同一分区每个即时设置各领写序号，不同设置的保存在途互不作废；A 失败回滚自己的控件并保留错误，B 的成功不被静默覆盖；同一设置仍只认最新响应，且单字段保存只回写自己拥有的字段与生效摘要。B 初始读取不覆盖（F14）：记忆分段 / 后台整理 / 对话深度 / 联网搜索 / 工作区 / 工具记录的迟到初始读取，在用户已编辑或保存后跳过重置与生效摘要写入；组保存被作废后正确结束 saving，不再永久停在「保存中」。C 模型获取归属（F09）：表单与已保存连接按「配置签名（服务商 / 地址 / 协议 / Key）+ 请求身份」丢弃旧响应，不写模型列表、默认选择与获取状态；后端发现按配置指纹校验，重配期间的旧结果不写库、不改写发现状态，缓存按当前配置归属，手动模型 / 用途引用 / 历史保留。D 模型获取反馈（F12）：保存后的自动获取分别处理成功 / 空列表 / 业务失败 / 网络异常，全部结束「正在同步」并明确「列表未验证可用」；失败可重试获取且不重复创建连接。E Key 保存重试（F13）：未改内容的重试复用同一 request 身份、改内容才换；提交中重复点击 / 回车只发一次；后端同身份同内容幂等返回同一 key、同身份不同内容 409 且不改原记录。F 搜索完整性（F11）：话题 / 知识 / 实体显示真实命中总数，分批「查看更多」，第 9 条与最后一条都能打开定位；换词保护、失败重试与返回搜索上下文保留。本轮提交使用 `[skip ci]`：**仅完成定向验证（前端定向 vitest + 类型检查 + 定向 pytest + 文档一致性），未运行全量测试、构建或 CI**。详见 `docs/release-step3-settings-reliability-20261029.md`。）
<a id="rollup-268"></a>

最后核对：2026-10-29（**发布前第二轮返修三完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：分支 `fix/release-step2-ui-consistency-20261029`（基线 `08ac8aa3` 不变）。A 关闭行为：连续两次保存「后一次先失败并完成回读、前一次随后才写入成功」时，还有请求在途不把回读当最终结果，全部结算后补读服务端真实值作为终态，实际保存值/界面/桌面壳最终一致，不回退更早旧值，保留对较新选择的序号保护；B 执行记录更新：过程状态读取在途时收到 TURN_END 不再丢弃刷新要求，当前读取结束后自动补读最新状态（同话题才补读，话题变了丢弃以防旧响应覆盖），不轮询、不并发打同一接口。提交使用 `[skip ci]`：**本轮新提交仅完成定向验证（前端类型检查 + 定向 vitest），未运行 CI**。详见 `docs/release-step2-ui-consistency-20261029.md`。）
<a id="rollup-269"></a>

最后核对：2026-10-29（**发布前第二轮返修（验收遗漏）完成实现与定向验证；未合并 main、未打标签、未发布、未触发 CI**：分支 `fix/release-step2-ui-consistency-20261029`（基线 `cc52b150` 不变）。A 关闭行为：每次成功都采纳服务端持久值作为基线、最新失败后校准服务端真实值，连续保存「前成功后失败」不再回退更早旧值，界面/桌面壳与实际保存值一致；B 批量接口允许清除 `custom:<tag>` 历史覆盖（新增无效分配仍 422、整批仍原子）；C 用途判定读取中/失败时按用途必备能力 + 模型已声明能力本地兜底（明确缺能力仍不可选并说明、能力真正未知沿用既定规则），判定到达后以服务端为准；D 意图执行记录：确认版本进入 record_key（重新确认分开、自动重试合并）、写入确认时的名称快照、分页改为页内 head 且前端同 key 只渲染一次、确认/恢复/重试后无需手动刷新即出现并按 TURN_END 更新真实状态、板面结果入口可定位真实板面（失败有一句实话）。本轮提交使用 `[skip ci]`：**新提交仅完成定向验证（前端类型检查 + 定向 vitest + 定向 pytest），未运行 CI**。详见 `docs/release-step2-ui-consistency-20261029.md`。）
<a id="rollup-270"></a>

最后核对：2026-10-29（**发布前第二轮 UI 一致性修复完成实现与本地定向验证；未合并 main、未打标签、未发布、未开始下一轮**：基线 `fix/release-step1-model-reliability-20261028` @ `f5d0e744`（远端尖端即该提交，含第一轮已验收提交），工作分支 `fix/release-step2-ui-consistency-20261029`。A 关闭行为（F05）：`setCloseBehavior` / `load` 在真正写状态与同步桌面壳的位置领单调序号，旧响应（成功或失败）一律忽略；保存失败回到最近一次确认生效值并给出明确反馈；壳同步串行化，最后发起的那次最后到达。B 用途生效性（F06）：按真实调用点逐项核对后，code / research / video / audio / embedding / `custom:<tag>` 不再提供独立模型选择（界面只读说明 + 后端两个保存入口结构化 422 `usage_not_effective`），历史覆盖可读且标「历史配置（未生效）」、可清除；获得确认的生效用途（日常对话合并行 / 子任务 / 看图 / 记忆整理 / 知识提炼 / 实体提炼）照旧可选。C 候选按用途（F07）：catalog 按 `usage_key` 给服务端算好的 `usage_usable` / `capability_state`（supported / missing / unknown / not_required），明确缺能力禁选并说明、能力未知仍可选并标「能力未确认」、连接不可用沿用第一轮原因；保存校验复用同一 `model_usable(..., usage_key=...)`，批量仍整体成功/失败。D 意图执行记录（F10）：续作 Turn 的 user 消息落 `content_type="intent_execution"` + 程序事实（content 原样保留，模型上下文与可信绑定不动），服务端读取时派生 7 档真实状态、`record_head` 合并、attempts 时间线、逐项状态、结果入口与诊断编号；前端渲染为默认收起的「意图执行记录」，与用户消息区分，旧记录原样兼容。详见 `docs/release-step2-ui-consistency-20261029.md`。）
<a id="rollup-271"></a>

最后核对：2026-10-29（**发布前第一轮模型可靠性修复完成实现与本地验证；未合并 main、未打标签、未发布**：基线 `fix/settings-visual-20261028` @ `3fefb59e`，工作分支 `fix/release-step1-model-reliability-20261028`。四项：A 同一凭据下不同模型的 adapter 缓存不再互相关闭（按 `(key_id, model)` 分槽位；运行期不关闭仍可能被使用的连接，缓存与暂留均有界，应用退出统一释放）；B 并行后台派生工作改为任务上下文隔离（contextvars + drain 入口快照，不再共享实例可变配置），且 `build_derived_adapters` 在首次异步等待前冻结整批目标/不可用结果（准备第一种连接期间改设置只影响下一批）；C 模型目录、用途候选与真实调用对连接可用性同源（未验证、验证失败、停用、撤销、过期、预算耗尽、密钥不可读一致；legacy 与「连接已验证、模型未单独验证」不误禁）；D 「日常对话」合并行改为后端单事务原子保存，目录用与运行时同一 `resolve_shared_target` 的 `effective` 显示真实生效目标。详见 `docs/release-step1-model-reliability-20261029.md`。）
<a id="rollup-272"></a>

最后核对：2026-10-28（**设置页视觉修复（P97）完成实现与定向验证，未合并基线分支、未打包、未发布**：去掉设置页常驻灰底与药丸描边（含玫红外框、底边内阴影、单侧竖条），改为「标题 + 留白 + 对齐 + 中性细线」+ 单层轻玻璃承载面，选中态统一为品牌色文字 + 4px 圆点；开关改为线性轨道 + 滑块（保留同尺寸命中区）；下拉/候选/确认层改轻玻璃浮层。同时删除设置页「没有必要」的解释文字（安全提示、错误信息、限额/单位、状态词、许可与第三方声明全部保留），并把对话页话题详情卡的纵向节奏统一为一套固定间距。所有共享原语的覆盖都限定在 \`.qio-settings\` 作用域，其它页面不受影响；未改接口、保存与草稿机制、权限规则、搜索定位、首次引导与模型调用。详见 \`docs/settings-visual-fix-20261028.md\`。）
<a id="rollup-273"></a>

最后核对：2026-10-28（**设置页改版与模型/用途接入（P96）完成实现、集成与定向验收，未合并基线分支、未打包、未发布**：基线 `HebiIsHere/QIO` @ `ac0a83fde31f9f56edae68ca53a2a79e89a08e45`（分支 `feat/mp-20261027-integration`，开工核对该 SHA 即分支尖端，未改用更新 HEAD），集成分支 `feat/mp-20261027-settings-integration`，四条子分支各自独立 worktree 并行后由 Lead 合并。内容：设置页 8 个 tab 并为**五类**（常规 / 模型与服务 / 记忆与整理 / 工具与权限 / 关于与更新），宽窗左侧导航、窄窗顶部标签且**只换导航容器布局**（内容同一份 DOM）；去掉设置页自绘页头，保留应用全局栏；新增设置搜索（静态索引，结果给名称+分类+说明，点击切分类、展开折叠组、定位高亮、返回保留关键词与位置）；混合保存（即时 + 按组，分区独立反馈、递增 seq 丢弃迟到响应，离开页面直接丢弃草稿且不发额外写请求）；—— 模型侧改为「**一把 Key 一条连接 / 一条连接多个模型 / 用途分别分配**」（追加迁移 73/74，新增 `credential_models` 与 `model_usages`，默认模型落 `settings['model.default']`；用量账本仍只挂在连接上，不按模型复制额度）；新增模型目录发现（分页/刷新/缓存/错误分类，只有显式提交才发认证请求）、按模型验证（按连接配置指纹失效）、Key 详情四页签与引用保护；用途解析接进真实调用链（主对话/通用对话/子任务/看图/记忆整理/知识提炼/实体提炼），并把此前「只存不读」的搜索返回条数与正文字符预算真正接到工具默认值；联网搜索保持免密钥通道 + 博查 + SearXNG + 必应/百度回退顺序，新增通道状态与真实连接检查（区分「已配置」与「检查通过」）。**没有**改对话页、互动页、星球美术、权限规则、首次引导机制、后台整理算法与触发规则、更新与重启决定方式、许可证与第三方声明的离线内容来源；**没有**改其它页面圆角（设置页统一用既有 `--qio-ui-radius` = 14px）。未合并到基线分支、未打包、未发布；未接通能力与边界见 P96 与 `docs/settings-redesign-delivery-20261028.md`。）
<a id="rollup-274"></a>

最后核对：2026-10-27（**记忆星球页改版（P95）完成实现、集成与验收**：基线 `fix/ui-feedback-followup-20261027` @ `d8cdcc41`（开工核对：本地 = origin、远端无后续提交），集成分支 `feat/mp-20261027-integration`，三条子分支各自独立 worktree 并行后由 Lead 合并。内容：内容区在全局栏下方、星球默认居中、管理展开时球心移到内容区左边缘只露右半球（直径不变）；新增一套可往返的星球展开/收起过渡（独立姿态组 + 令牌曲线 + 中途反向速度衔接 + 减少动画一帧到位 + 静帧停绘）；管理区三标签 + 待处理/整理记录；记忆页话题概览与完整讨论记录；知识/实体列表详情与草稿化编辑（原子提交、409 冲突保留草稿、未保存先确认）；待处理三类真实事项；整理记录前后对比默认折叠、撤回复用中央弹窗；全局搜索覆盖三类。后端仅补实体修订的 relations 原子增删与 expected_revision CAS，无 schema / 依赖变更。美术未变：DEV 半径与基线逐位相同、结构色与环宽笔画峰相同、同姿态逐像素差 3.35%（未对齐 19.4%）、像素扫描直径 Δ-1px（基线自跑噪声地板 Δ37px）。未合并到基线分支、未打包、未发布；已知边界见 `docs/memory-planet-redesign-20261027.md`。）
<a id="rollup-275"></a>

最后核对：2026-10-27（**全应用提示/通知/弹窗统一改造完成实现与集成，未合并 main、未发布、未打包**：基线 `fix/post-merge-followups-20261026` @ `e5c80253`（远端未推进）；分支 `fix/ui-feedback-unification-20261026`，四个独立 worktree 并行完成后合入。唯一圆角令牌 14px、QIcon/QIconButton/500ms 用途说明、QModal/QConfirm 对称标题与按钮、自定义控件状态、通知调度（500ms 合并/约 5s/暂停恢复/事件身份去重/历史不重放）、全局异常单入口与根因去重、弹窗仲裁与关闭询问让位、审批输入法/失焦/覆盖层/收起不连弹/处理完回列表/真实期限、记忆星球本地处理与整批撤回中央弹窗、启动/更新/关闭真实阶段与可见失败、一次性初始设置提醒。验证：基线类型检查与定向抽样通过；全量前端轮（功能 SHA `bb3b7896`）477 文件 470 通过/7 失败，6 个为旧断言/测试隔离问题已修并定向复跑通过，1 个为基线既有并行 flaky；真实应用场景脚本、ui-catalog 71 项几何、场景展示页几何全部通过；完整 CI 在最终功能 SHA 上运行（唯一一次完成的完整运行；首个 push 的运行被最终视觉审计修复提交取代，未计为完成，详见最终交付记录）。详见 `docs/ui-feedback-unification-20261026.md`。**）
<a id="rollup-276"></a>

最后核对：2026-10-26（**后续修复轮（P91）已完成**：本地全量与完整 CI run 40257319813（9/10，唯一失败为测试跨线程 sqlite 问题，已修测试并 targeted-verify py3.12/3.11 双通过）、F 独立验收五项反例转绿与真实界面 480 证据见 docs/post-merge-followups-20261026.md；基线 `origin/fix/post-merge-integration-cleanup-20261025` = 373fda40（P90 分支 tip，未合入 main）、`origin/main` 仍为 1b03541e；本轮分支 fix/post-merge-followups-20261026（未合入 main、未打包、未发布）。范围：互动续作话题归属（原提交 binding.resumeState.topicId 优先）、旧 request 审批的 legacy 身份与恢复、/decide 拒绝 legacy 而 /respond 继续、执行结果写 approval_history 并发 APPROVAL_RESULT、预算 overrides 真实生效或显式拒绝、子任务通知持久化可靠投递（只追加迁移 71/72）、文档与第三方许可概括更正。收口：受测产品代码 8cb18828、完整 CI SHA 48b01f0c（run 40257319813，9/10；唯一失败为测试跨线程使用 sqlite，已修测试 0c47e11b 并 targeted-verify py3.12/3.11 双通过）、最终 HEAD 为本文件所在提交（docs-only 回填，见 docs/post-merge-followups-20261026.md）；未验证边界见 P91 与 `docs/post-merge-integration-cleanup-20261025.md` §12。）
<a id="rollup-277"></a>

最后核对：2026-10-26（**合并后前后端漏接修复与旧代码清理完成**：基线 origin/main 1b03541e，修复分支 fix/post-merge-integration-cleanup-20261025（未合入 main、未打包、未发布）。互动页权限模式徽标收起/展开常驻；审批最终结果与历史按 approval_id 去重持久可回看、两个聊天路由与非聊天路由均可达（0 待办也可查）；批量逐项结果、恢复失败可见可重试、480 窄窗队列可区分且键盘可达、子智能体预算旧创建路径真实生效且只读生命周期无假控件。删除 17 个已不挂载的旧前端文件及其旧测试/mock，旧浮层样式收敛为 styles/layers.css 唯一公共来源，batchOpen 死状态统一到 tasksOpen；保留 /respond、/demo/advance、历史迁移等真实消费者能力。D01/D02 更正上一轮 CI 台账与回退说明；真机桌面壳 7 场景通过。详见 docs/post-merge-integration-cleanup-20261025.md。）
<a id="rollup-278"></a>

最后核对：2026-10-25（**三分支整合（对话页 v2 / 互动页 v2 / R9-H13）完成实现、合并与验证**：冻结来源 origin/main 249a6344、feat/conversation-page-v2 13ec0935、feat/interactive-page-v2 9b236348、r9h13/main 6f56d815；开工后互动页线又交付 fix/interactive-v2-frontend-flow 28813463（F01–F10 前端操作逻辑修复），按「远端推进取最新完成交付」并入。19 个冲突文件逐一裁决（启动恢复三段并存、设置接口字段并集、WindowChrome 外观取 v2 + 关闭协议取 R9、board_tools 快照合并 display 与源文件事实）；数据库撞号解决为页面线迁移改号到 66 之后（67 task_feed / 69 P3-D，68/70 统一补偿，SCHEMA_VERSION=COMPENSATION_VERSION=70）+ 分支线前置兼容修复，五类来源库（空/main51/cv55/i2_57/r9_66）升级验证通过。整合说明与台账见 docs/integration-3way-20261025.md。**)
<a id="rollup-279"></a>

最后核对：2026-10-25（**互动页 v2 前端操作逻辑修复（F01–F10）完成并集成**：基线 `9b236348`，修复分支 `fix/interactive-v2-frontend-flow`，未合并 main、未打包、未发布。材料影响确认回到页面（真实受影响任务 / 材料 / 后果、「等待确认，尚未保存」、确认 / 取消、过期与保存失败处理，与工具审批同一时刻只有一个阻塞面）；意图视图收进 store 成为唯一维护位置（延迟理解、刷新、重试、确认 / 恢复后统一刷新，旧链重复预览让位，旧失败不覆盖新状态）；「任务」与批量入口接到真实任务面板（暂停 / 继续 / 取消、执行记录、聊天停止与任务取消分离）；恢复事项摘要独立于面板（稳定去重、失败不伪装为空、处理后立即减少、对话收起仍可打开）；意图读取失败保留旧内容并可重试；重复拖线只打开原关系、不覆盖含义 / 方向 / 曲线；菜单移出组给卡片找组外空位（不与剩余成员 / 组框重叠）；收起组内卡片定位先展开再按实际可用视野定位；关系胶囊拖动按缩放换算并支持 Esc / 中断 / 失焦取消；意图位置保存失败回到操作前位置、服务器位置优先。前端定向 / 集成测试与类型检查通过；真实页面（1440×900、700×800、480×760）逐流程验收与完整 CI 记录见 `docs/interactive-v2/frontend-flow-fixes-20261025.md` 与 `docs/interactive-v2/delivery.md` §9。）
<a id="rollup-280"></a>

最后核对：2026-10-25（**互动页 v2 交互修复第三批完成**：组内成员固定纵向排列（加入 / 重排 / 合并 / 拖出自动收拢，间距 12px，组框由排列结果重算），拖动成组不再重叠；生产局部工具栏改为卡片左上角定位，按上边容量逐个把按钮分配到上边/左边：先超过端点的按钮滑到左边，后续按钮压在上面并把前一个继续下压；其他按钮在上边向左补位；两边可同时存在按钮，按钮固定 30px、无托板。**本轮追加：端点命中区只保留卡片外侧半区（边框内不再抢点击），短条和悬停半圆都以贴边端为基准向外展开；缩小视野时短条不再以中心为基准侵入边框。组内成员按顺序显示 1..n 圆形编号；组被选中时边框与阴影高亮；组拖入时显示“插入这里”虚线占位，位置按放下后的插入下标落在两个成员之间；组内固定纵向排列、拖入热区按指针、拖组同帧、组头收紧和组表面统一均已完成。工具栏按钮位置改为按卡片实时显示宽高逐帧计算，拖动缩放时即时换边、无跳变；上边和左边容量都用尽后自动进入第二列；端口半圆的基座偏移修正，悬停前后中心误差 ≤1px。剩余：组拖入插入占位线和组视觉细节；工具栏锚点旧测试已更新为卡片左上角 + 逐按钮布局；前端全量 447 files / 4133 tests 全部通过。** 类型检查与构建通过。）
<a id="rollup-281"></a>

最后核对：2026-10-25（**互动页 v2 交互修复第二批完成**：卡片端点统一为固定 6px 外距，选中/未选中不再两套位置；选中卡片四边短条、未选中已连接空心点、悬停卡片四边短条、端口悬停向外半圆；关系线改走四边中点并停在外距后的端点中心，拖线预览同步偏移；旧 BoardResizeLayer 连接点只保留 DOM 兼容、视觉隐藏。图片重复加载、组落点按指针、组拖拽成员同帧、工具栏去托板/单卡五按钮、多选整理菜单、双击关系编辑、删除拖线横幅、组头收紧均已在上一批完成。**剩余：生产工具栏逐个按钮被端点挤出/两边分担、组内固定排列与插入占位、组缩放/拖出重排和组视觉最后细节。** 前端全量与构建通过，完整 CI 未重跑。）
<a id="rollup-282"></a>

最后核对：2026-10-25（**互动页 v2 交互修复第一批完成**：图片卡移动不再重复读取原图；组落点改为按指针位置判断，不再随拖动卡片左上角偏移；拖整组时成员卡片禁用 left/top 过渡，与组框同帧移动；卡片局部工具栏去掉白色托板，单卡只保留五个圆形按钮，多选时才显示“整理”菜单且修复面板被压成 30px 竖条；关系编辑改为双击说明打开并锚定在点击位置，单击只选中关系，编辑关系不再禁用缩放把手；删除开始拖线时的常驻提示横幅；组框改为与卡片同档圆角/边框/阴影，组头收紧。**剩余：卡片端点统一（外距/空心点/短条/半圆/连线接点）、工具栏被端点挤压后两边分担与补位、组内成员固定排列与插入占位、组成员拖出/缩放后的重排、组视觉细调。** 前端全量与构建通过，完整 CI 未重跑。）
<a id="rollup-283"></a>

最后核对：2026-10-24（**互动页 v2 卡片交互最终稿完成**：关系线为曲线，方向只用浅→深颜色表达、无箭头；拖动含义标签改变弯曲，`curve` 控制点随后端板面状态持久化，刷新 / 撤销 / 重做不丢；卡片边框为单条 SVG 环带路径（右下角 1→3px 连续加粗）；互动板矩形组件统一 14px 圆角；右下角缩放热区为贴合加粗边框的 L 形透明命中带；卡片只保留参与/不参与，许可徽章与勾选 UI 已移除；局部工具栏改为六个圆形图标，竖卡自动贴左边、宽卡贴上边；卡片端点已连接时空心点、悬停短条、悬停端口向外半圆；组端点只显示被关系使用的边缘锚点，拖到成员卡/组框分别连接卡片/组；对话输入区聚焦展开消息、右上角圆形收起。**前端全量与后端全量已通过，类型检查与构建通过；完整 CI 未重跑。**）
<a id="rollup-284"></a>

最后核对：2026-10-24（**互动页 v2 卡片交互与板面背景收口**：卡片取消四边/四角缩放热区，只在右下角用边框自身从 1px 短距离加粗到约 3px，保持圆角连续；连线改为四边外侧短条，悬停平滑变为圆点后拖出，线吸附卡片边缘；点阵移到整个视野背景，板面任意可见区域都有点阵且可平移/操作；工具栏仍为独立按钮行。**前端全量 443 文件 / 4088 项通过，类型检查与构建通过**。完整 CI 未在本轮重跑；旧组件文件仍未物理删除。细节见 docs/interactive-v2/delivery.md。）
<a id="rollup-285"></a>

最后核对：2026-10-24（**互动页 v2 第二迭代实现完成**：悬浮对话固定在底部居中，板面保持完整高度，消息向上展开、工具栏与输入区不动；工具栏去掉重复搜索，提交状态改为图标按钮并可展开详情；卡片取消“展开预览”按钮，按真实尺寸 420×280 进入、360×240 退出，图片方向/面积自动判断、极端比例保留小眼睛；板面改为白底主题色 24px/1px 点阵纸；原意图详情新增执行记录；互动页移除旧 BatchTray/StatusPopover/Workbench/ImpactConfirmDialog 挂载并删除 DemoIntentEntry。**前端全量 443 文件 / 4095 项通过，类型检查与构建通过**。旧组件文件与旧测试仍在仓库，尚未物理删除；执行记录暂只从原意图打开；完整 CI 未在本轮重跑。细节见 `docs/interactive-v2/delivery.md`。）
<a id="rollup-286"></a>

最后核对：2026-10-24（**互动页 v2 已完成四阶段开发与本地集成**：基线 `13ec0935`；共用全局栏/双向模式切换/唯一审批门控；InteractiveWorkspace 分层板面、底部工具栏与向上市聊、桌面侧栏/窄屏下侧书签；工具栏含添加/搜索/撤销/重做/标注占位/书签/提交；图片仍为文件卡附件并按原图比例与详情态渲染；参与讨论为唯一状态并与后端 visible_range 一致；组固定槽位/收起概览/拖整组/组缩放/组端点连线；虚拟意图层按 intent_id 保存 display，单条/批量显式 ids 确认；确认/恢复后服务端真实创建互动 Turn，重试系列持久化（首次失败 + 最多 3 次自动、手动一次一次、重启不重置）；固定提示词集中在 prompts.py。**前端全量 436 文件 / 4072 项通过**；后端定向 105 项通过；启动恢复与展示/重试 HTTP 接口已补测；**完整后端全量已在最新代码上通过（exit 0）**；**最终完整 CI run 40041195250 全部 job 成功（SHA 627d0670）**，包含前端、三套后端、两套 Rust、安装 e2e、文档一致性、冻结 worker 与 dedup。分支已推送至 origin/feat/interactive-page-v2；未合并 main、未打包、未发布；细节与已知边界见 `docs/interactive-v2/delivery.md`。）
<a id="rollup-287"></a>

最后核对：2026-10-22（**对话页 v6 品牌与反馈修订完成**：全局栏纵向收窄 62px → 52px（标题栏预留 80px → 70px），左侧品牌改为轨道标志 + PERSONAL AGENT；删除代码预览成功提示“已在右侧打开这段代码的只读预览”（失败原因仍保留）；logo 使用裁剪后的透明 PNG 资产，是否改 SVG 待确认。按用户要求**未跑全量测试**，只做定向测试、类型检查、构建与多宽度截图检查；未推送、未合并、未打包。）
<a id="rollup-288"></a>

最后核对：2026-10-22（**对话页 v5 视觉细节修订完成**：删除输入框下方的可见快捷键说明，并把 composer dock 118px → 104px、消息区 +14px（快捷键保留在 textarea 的 aria-label / title）；话题栏与模式切换的字体字符“⌄”改为 18px SVG 折线图标，旋转 SVG 自身并以几何中心为轴（28/24px 圆钮）；代码块“在右侧查看…代码”文字药丸改为代码预览胶囊（代码符号 + 语言 + 眼睛，文字只留 tooltip / aria-label）。按用户要求**未跑全量测试**，只做定向测试、类型检查、构建与多宽度截图检查；未推送、未合并、未打包。）
<a id="rollup-289"></a>

最后核对：2026-10-22（**对话页 v4 视觉修订完成**：背景 wash 提升为整窗 fixed 图层，覆盖全局栏四周；卡片之间统一 12px（顶栏→卡片、左栏→话题、话题→消息、左右预览；收起轨道保留同样槽位；外沿仍 8px）；全窗口预览改为与全局栏同一条 8px 卡片网格并修正 preview-panel.full 覆盖父层 inset 的问题；「回到最新消息」改为 38px 圆形下箭头按钮 + 未读 badge，中心对齐输入胶囊；附件 chip 改为单胶囊（文件符号 + 文件名/大小/状态 + 眼睛/⋯ 菜单，破坏性动作保留文字）；自绘滚动条保留。按用户要求**未跑全量测试**，只做定向测试、类型检查、构建与多宽度截图检查；未推送、未合并、未打包。）
<a id="rollup-290"></a>

最后核对：2026-10-22（**对话页 v3 视觉修订完成**：全局栏改为 8px 外缩 / 62px 高的圆角卡片（QIO + PERSONAL AGENT + 齿轮 / 窗口控制）；左栏、话题栏、消息框统一圆角并共用同一条顶线，去掉中央对话列的直角不透明底；「回到最新消息」改为锚定整个输入区外壳，不再压住入口行；输入区改三列 grid，星球槽与胶囊之间保证 ≥12px；输入胶囊去掉阴影；自绘滚动条扩大热区并支持按住轨道拖动。本轮按用户要求**未跑全量测试**，只做定向测试、类型检查、构建与多宽度截图检查；未推送、未合并、未打包。）
<a id="rollup-291"></a>

最后核对：2026-10-22（**对话页 v2（对话工作台）已完成实现、集成、本地验收与完整 CI**：顶部全局栏 / 左侧任务栏 / 中央消息流与输入区五入口 / 右侧只读多标签预览 / 统一审批与知识原子保存 / 记忆问题提醒与星球定位；任务栏有后端权威快照、分页与持久展示记录（迁移 55，号段避开并行任务的 52–54）；布局偏好走 `/api/settings/ui` 的 `conversation_layout`。**完整 CI（run 39762585293）全部 job 通过；前端全量 3745 项、后端全量 4610 通过 / 51 跳过、离线评估 sha16=d1a8ff768a8afad6、文档一致性均通过**。首轮完整 CI 曾因一个时区相关用例（本地 +08 通过、CI UTC 失败）红过一次，已修成时区无关断言后重跑全绿；细节见 P73 与 `docs/conversation-page-v2-merge-notes.md`。**未合并 main、未打包、未发布**。R9（统一授权 / 源文件引用 / 桌面退出）仍是并行任务，本任务只按共用边界对接、未重复实现。）
<a id="rollup-292"></a>

最后核对：2026-10-25（**R9-H13 审批与授权统一补修已完成实现与真实流程回归**：要求继承/恢复/去重按保存事实（A1-A3），对象判定过严纠正（B1-B3），读取先于内容（C1-C2），内容绑定与影响完整性（D1-D3），附件执行一致性与批量（E1-E3），内部维护三次确认统一强制（§8），链接语义（§10），子智能体范围（F1-F6），模式变化按当前规则（§12）；同时修正 H12 交付记录（三个绿色定向运行对应 245f76aa）。完整 CI 未新增（历史 2/2 已用尽），只做受影响测试与三平台定向 CI；未合并 main、未发布安装包。细节见 P88、docs/r9h13-report.md。）
<a id="rollup-293"></a>

最后核对：2026-10-25（**R9-H12 审批与授权补修已完成实现与真实流程回归**：冻结 UNRELATED 证据白名单（名称差异/查找失败/当前解析到别处/身份不可读/无完整绑定不再能证明无关）；保存候选优先的绑定恢复，当前 PATH 只作候选事实；限制路径身份不可读不再放行；三项原始复现（硬链接 alternate 绕过、恢复转移对象、显式路径身份不可读）修复；错误规则测试按契约修订并补可靠无关邻例。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P87、docs/r9h12-root-causes.md。）
<a id="rollup-294"></a>

最后核对：2026-10-25（**R9-H11 程序对象状态判定与跨操作一致性修复已完成实现与真实流程回归**：共同五态对象判定（有效匹配/可靠无关/绑定缺失/绑定失效/事实不足）接入读取/摘要/修改/删除/执行/审批恢复；历史无绑定不再经绝对路径执行或文件正文读取绕过；原路径替换后旧对象硬链接仍按保存身份受保护；编号复用/生命周期变化进入绑定失效或恢复；定向 CI 完成；**未合并 main、未发布安装包**。细节见 P86、docs/r9h11-root-causes.md。）
<a id="rollup-295"></a>

最后核对：2026-10-24（**R9-H10 程序限制绑定生命周期修复已完成实现与真实流程回归**：纯规范化/反序列化无绑定副作用、显式可信绑定创建、名称绑定跨文件操作、路径对象身份硬链接、绑定替换失效状态。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P85、docs/r9h10-root-causes.md。）
<a id="rollup-296"></a>

最后核对：2026-10-24（**R9-H9 共享规则修复已完成实现与真实流程回归**：目录完整性独立门禁、硬链接对象身份、程序绑定持久化、程序限制操作范围、只读固定查询共同检查。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P84、docs/r9h9-root-causes.md。）
<a id="rollup-297"></a>

最后核对：2026-10-24（**R9-H8 根因修复已完成实现与真实流程回归**：整体限制空对象语义恢复、程序名称按真实对象绑定、内部维护确认前不读正文且检测等待变化、批量禁读逐项、内部目录延迟读取、脚本摘要含义统一。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P83、docs/r9h8-root-causes.md。）
<a id="rollup-298"></a>

最后核对：2026-10-24（**R9-H7 四类审批授权补修已完成实现与真实流程回归**：程序入口与解析目标分离、内部维护确认前不读正文、删除摘要读取前核读取限制、执行前重核对先核读取权限。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P82、docs/r9h7-contracts.md。）
<a id="rollup-299"></a>

最后核对：2026-10-24（**R9-H6 五项审批授权补修已完成实现与真实流程回归**：补丁正文与前置摘要同源快照、目录逐项完整子项影响、补丁审批恢复读取限制、历史程序名称结构化恢复、普通写入读取限制前置。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P81、docs/r9h6-contracts.md。）
<a id="rollup-300"></a>

最后核对：2026-10-24（**R9-H5 六项审批授权补修已完成实现与真实流程回归**：fs_write/fs_patch 等待期间真实文件变化不覆盖、脚本审查事实绑定、patch 先读授权、批量审批逐项结果、结构化决策码替代中文 reason、程序限制只按明确路径/对象匹配。完整 CI 未新增（历史 2/2 已用尽），只做定向 CI；未合并 main、未发布安装包。细节见 P80、docs/r9h5-contracts.md。）
<a id="rollup-301"></a>

最后核对：2026-10-24（**R9-H4 审批与授权大修已完成实现、集成与定向验证**：真实操作多影响/限制继承精确解除/撤回与内容一致性/目录批量/内部身份 birth/审批并发/子智能体范围。完整 CI 未新增（累计 2/2 已用尽），最终代码只完成定向 CI；未合并 main、未发布安装包。细节见 P79、docs/r9h4-contracts.md。）
<a id="rollup-302"></a>

最后核对：2026-10-23（**R9-H3 第三轮后续补修已完成实现、集成与定向验证**：①已保存的用户限制先于模型审查/旧授权/人工批准/内部数据确认生效，命中即拒绝；②移除完全无限制模式的 targeted 独立授权审查，恢复仅受限模式审查；③正常可信写入提交后自动登记内部文件新身份，硬链接等访问路径立即延续保护。完整 CI 未新增（累计额度 2/2 已用尽）；最终代码已在 py3.11/py3.12/windows 定向 CI 通过；**未合并 main、未发布安装包**。细节见 P78、docs/r9h3-contracts.md。）
<a id="rollup-303"></a>

最后核对：2026-10-23（**R9-H2 第三轮后续补修已完成实现、集成与定向验证**：①历史 legacy 要求补充后按真实父子链重新理解完整有效限制，不再只喂补充句；②解析失败/超时/缺失/非法输出保存 unresolved，不再落成 structured/[]，旧错误记录按审计证据追加迁移纠正；③内部运行数据按真实对象身份（volume:file_id）识别硬链接/移动/改名，路径与身份双重保护。完整 CI 39958699070 最终 success（10/10 jobs）；**未合并 main、未发布安装包**。细节见 P77、docs/r9h2-contracts.md。）
<a id="rollup-304"></a>

最后核对：2026-10-23（**R9-H 审批与授权第三轮修复已完成实现与集成**：①要求解析成功后主流程从 AppliedResolution.requirement 取得真实有效绑定（new/amend 版本、withdraw 失效），原话/来源真实保存；②内容摘要/前置状态/启动规格/删除方式/条件贯通真实工具→引擎审查对象→授权记录/审批单/执行前重核对，内容变化不再复用旧授权；③名称/目录名/后缀不再直接决定权限（internal_data 与 computer 红线清理，内部数据只按真实注册路径与对象身份）；④结构化限制迁移 59/补偿 60 持久化、继承与恢复，后台/审批恢复/重启后仍生效；历史 legacy 要求由模型重新理解并记录依据。完整 CI 结果见 docs/r9h-merge-notes.md；**未合并 main、未发布安装包**。细节见 P76、docs/r9h-contracts.md。）
<a id="rollup-305"></a>

最后核对：2026-10-23（**R9-G 审批与授权机制修复已完成实现与集成**：①删除关键词/句式授权判断（关键词提取模块整体删除，审查守卫/引擎禁止表/命令删词扫描移除）；②批量操作逐项核对、逐项状态与单次合并审批；③操作绑定具体用户要求及版本（模型理解 new/amend/withdraw，后端校验，迁移 57/补偿 58），不再取「最近一条 active」；④审查/授权复用/人工批准/实际执行内容一致（独立操作摘要防篡改）；⑤每个实际操作开始前统一重核对模式/要求/授权/审批/确认/对象/内容/前置状态/条件。全量 pytest 与完整 CI 结果见 docs/r9g-merge-notes.md；**未合并 main、未发布安装包**。细节见 P75、docs/r9g-contracts.md。）
<a id="rollup-306"></a>

最后核对：2026-10-22（**R9-F 授权与执行修复 / 受限模式模型审查已完成实现与定向验证**：A 普通程序/shell/自建工具统一受控启动（spec_digest 前后核对、审批后重放重核对 payload/对象/程序，变化即 invalidated）；B 删除关键词授权、受限模式改为用户主模型单独授权审查（后端组装输入+结构/对象/操作/limits 校验+有界授权记录复用，模型不可用不默认放行）；C 文件来源持久化（迁移 55）与工作区 QIO 生成物自主；D 项目执行记录绑定 program/argv/cwd、不再靠目录命中；用户明确禁止三模式均生效。仅跑失败项/直接受影响定向测试，未跑全量 pytest/完整 CI；安装版 A-075 路径未复验。细节见 P74、`docs/r9f-contracts.md`、`docs/r9f-merge-notes.md`。**未合并 main、未发布安装包**。）
<a id="rollup-307"></a>

最后核对：2026-10-22（**R9 统一授权 / 源文件引用 / 桌面关闭与退出已完成实现、集成与定向/真机验证**：三种权限模式（只读/受限/完全无限制，默认受限）与统一 AuthorizationGateway、指令授权不跨要求继承、内部运行数据三连确认（全模式）、审批 v2（600 秒原始期限/持久化状态机/原子领取/重启恢复/非阻塞 deferred/执行前重核对）、本地附件改为源文件引用（不复制、文件身份与移动修复、旧数据迁移）、文件卡"作为互动材料"与引用信息、用户文件删除走系统回收站、桌面关闭行为（每次询问/最小化到托盘/直接退出）与有界真正退出。全量测试/完整 CI/安装版验收记录见 `docs/r9-merge-notes.md` 与 `docs/r9-acceptance-matrix.md`；**未合并 main、未发布安装包**。细节见 P73。）
<a id="rollup-308"></a>

最后核对：2026-10-21（**v0.2.10 已从 main 打包并发布：tag/release `v0.2.10` 已创建（更新签名，离线发布闸门 18/18 PASS，资产已上传）；未做真机安装验收**。**QIO 整体改造第四阶段（P72，最终阶段）已完成实现与本地集中验证；CI 崩溃根因已定位并修复，本地全量 4640 项通过，等待获准后的新一轮完整 CI 验收**：子任务保留控制字段与凭据自主选择、真实终态与原话题续作、工具开发完整版本证据与可用声明分离、放弃任务只读复用、自动化建议结构化与首次引导、旧 ToolCreator/旧理解链退出、提示词单源与显示名补齐。前三阶段 P69–P71 保持冻结。**未合并 main、未发版**；完整 CI 作为第一轮完整验收，结果以最终运行记录为准。细节见 P72、契约 §14 与台账阶段四部分。
<a id="rollup-309"></a>

最后核对：2026-10-21（**QIO 整体改造第三阶段（P71）已完成实现与定向验证**：互动模式接入完整主循环，12 个板面专属工具（意图提案/确认/创建/更新/移动/分组/排序/链接/等待/完成），授权范围与权威操作账本、版本 CAS 与幂等、提交—等待—续作持久关联与自动续作、问题一次呈现、普通模式不暴露板面工具、前端意图工作台/结果卡/局部失败与恢复。第二阶段 P70 的独立后台维护与 P69 的提示词单文件/统一组装保持冻结。本阶段仍只做定向验证与真实界面检查，**未推送、未合并 main、未启动完整 CI**；第四阶段从阶段三整合提交继续。细节见 P71、契约 §13 与台账阶段三部分。
<a id="rollup-310"></a>

最后核对：2026-10-21（**QIO 整体改造第二阶段（P70）已完成实现与定向验证**：独立后台知识维护（变化计数 / 20 条或 30 轮触发 / 快照推进 / 失败退避 / 单轮互斥）、维护动作（merge / normalize / ask，保留条件、归属、确定程度与多来源关系）、独立回答（revise / revoke / needs_clarification / deferred / no_change + 版本保护）、「记忆待确认」入口与维护记录、安全恢复（预览 / 逐条 / 整批 / 保护后续修改）、来源标签统一为「后台整理」。第一阶段（P69）的提示词单文件、统一消息组装与记忆基础保持冻结。本阶段仍只做定向验证与真实界面检查，**未推送、未合并 main、未启动完整 CI**；后续阶段从阶段二整合提交继续。细节见 P70、`docs/qio-refactor-contract.md` §12 与 `docs/qio-verification-ledger.md` 阶段二部分。
<a id="rollup-311"></a>

最后核对：2026-10-21（**QIO 整体改造第一阶段（P69）已完成实现与定向验证**：提示词统一到单文件 `backend/src/agent/prompts.py`、统一消息组装、结构化工具结果、摘要完整覆盖与滚动摘要覆盖位置（迁移 44）、知识新增审批与实体决策（`propose_knowledge` / `create_entity` / 证据目录 / 拒绝墓碑 / 稳定 ID 纠正）、`continue_from_fragment` 当轮上下文。本阶段按四阶段共同验证预算只做定向验证，**未推送、未合并 main、未启动完整 CI**；后续阶段从整合提交继续。第一阶段细节见 P69 与 `docs/qio-refactor-contract.md`、`docs/qio-verification-ledger.md`。）
<a id="rollup-312"></a>

最后核对：2026-10-17（本轮补齐**第三方组件声明与分发合规**：新增根目录 LICENSE（MIT）、THIRD-PARTY-NOTICES.md、licenses/ 与 CI 覆盖率门禁，设置页新增「关于」分区，见 P68；**v0.2.9 已打包**（提交 `22a4651a`，安装包 `QIO_0.2.9_x64-setup.exe` sha256 `c732ca5b…`，发布闸门 18/18 PASS，更新签名 key id `5af7e96c8e24bf8b`；**已发布**，tag `v0.2.9`），内容为**互动模式第三十八轮集中修复**（结果卡 Markdown、卡片几何权威化、统一落点与尺寸约束、结果卡许可续用、批次内类型化引用、几何上下文与空间排序），见 `docs/releases/v0.2.9.md` 与 P66。**v0.2.8 已发布**（tag `v0.2.8` → `a9e88a2d`，发布闸门 18/18 PASS，安装包 `QIO_0.2.8_x64-setup.exe` sha256 `60da302a…`，更新签名 key id `5af7e96c8e24bf8b`），内容为**底部功能栏布局重构**（第三十六轮，见 P64）与**图片展示简化**（第三十七轮，见 P65），见 `docs/releases/v0.2.8.md`。**v0.2.7 已发布**（tag `v0.2.7` → `2da1f5ee`，发布闸门 18/18 PASS，安装包 sha256 `2d428936…`），内容为**互动模式界面收敛与回归修复**：卡片表面收敛（文字卡编辑面 / 文件卡）、.md 文件卡做解析、西 / 北把手拉不动修复、图片卡封面回归修复，见 P63 与 `docs/releases/v0.2.7.md`；上一版 v0.2.6（tag `v0.2.6` → `18ea6e59`）是互动模式十个实机问题的修复与界面文案精简；v0.2.5（tag `fa9d0cfb`）是互动空间结构与自由尺寸调整，见 P36；更早的 v0.2.4（tag `1755c105`）是附件上传 CORS 预检热修，统一文字卡 / 持续许可 / 卡片内真实预览 / 多媒体对话见 P37）。**2026-10-14 第十二轮：统一滚动体验 / 对话不横向滚动 / 表格适配已完成（见 P39）**，并已合并进 main（`3a4f256e`，覆盖清单见 `docs/global-scroll-coverage.md`，合并材料见 `docs/global-scroll-merge-prep.md`）；同一轮还并入了 **0.2.5 互动模式两处回归修复**（附件成功提示常驻 / 连接点被尺寸热区遮挡，见 P40）。
<a id="rollup-313"></a>

**2026-10-14 第十三轮：板面操作提示不再常驻**（改为「本机没用过查看手势时显示一次」，说明并入帮助，见 P41）；
<a id="rollup-314"></a>

**第十四轮：对话窗口在短窗口下不再把输入框裁掉**（见 P42）；
<a id="rollup-315"></a>

**第十五轮：卡片局部工具栏不再压住卡片**（见 P43）；
<a id="rollup-316"></a>

**第十六轮：星球不再为空槽画融合环**（见 P44）；
<a id="rollup-317"></a>

**第十七轮：图片卡改为以图为主的封面式呈现**（见 P45）；
<a id="rollup-318"></a>

**第十八轮：卡片坐标夹在画布范围内**（页眉不再吃掉卡片顶部，见 P46）；
<a id="rollup-319"></a>

**第十九轮：对话窗口随窗口恢复 + 底部工具栏左对齐让出右下角**（见 P47）；
<a id="rollup-320"></a>

**第二十轮：文件与图片合并成同一种材料卡**（样式与标签按文件类型决定，见 P48）；
<a id="rollup-321"></a>

**第二十一轮：详情默认收起 + 新建文字卡默认提交给 QIO**（见 P49）；
<a id="rollup-322"></a>

**第二十二轮：板面 chrome 不再启动原生选择拖拽**（画布不再被「Ctrl+拖拽」滚走，见 P50）；
<a id="rollup-323"></a>

**第二十三轮：窄窗口下工具栏不再被压塌**（「详情压住查看过程」的收口，见 P51）；
<a id="rollup-324"></a>

**第二十四轮：按用户要求删除一批界面解释文案**（见 P52）；
<a id="rollup-325"></a>

**第二十五轮：修回归——合并文件/图片后图片预览消失**（见 P53）；
<a id="rollup-326"></a>

**第二十六轮：展开卡片拖动不再留白框**（偏移 122px → 46px，未归零，见 P54）；
<a id="rollup-327"></a>

**第二十七轮：卡片不允许叠放**（方案 A：落点被占就挪到最近空位，见 P55）；
<a id="rollup-328"></a>

**第二十八轮：展开卡片拖动白框归零 + 工具栏在平移/缩放后跟随**（见 P56）；
<a id="rollup-329"></a>

**第二十九轮：只移动位置不再弹提示**（见 P57）；
<a id="rollup-330"></a>

**第三十轮：宽高按钮不再出现 + 提示条浮在板面上 + 对话按钮固定右下角**（见 P58）；
<a id="rollup-331"></a>

**第三十一轮：工具栏准确跟随卡片**（拖动中与恢复选中都不再漂移，见 P59）。核对方法见文末。
<a id="rollup-332"></a>

**第三十二轮：画布随内容增长**（方案 B 第一步，见 P60）；**第三十三轮：画布向左上也无限**（原点重定位，见 P61）；
<a id="rollup-333"></a>

**第三十四轮：局部工具栏不再与卡片分离**（独立不缩放浮层 + 真实 DOM 外框锚点 + 单帧合并调度，见 P62）；
<a id="rollup-334"></a>

**第三十五轮：卡片表面收敛**（文字卡编辑面只剩工具栏 + 吃满卡片的输入框、完成编辑改为退出选中 / 再点编辑按钮、
<a id="rollup-335"></a>

换行修复、文件卡只显示文件名且按钮全在工具栏）与**西 / 北把手拉不动修复**（见 P63）。核对方法见文末。
<a id="rollup-336"></a>

**第三十六轮：底部功能栏布局重构**（长说明不再参与主栏横向分配；行列关系按功能栏**实际可用宽度**分档而不是视口宽度；「上次提交结果 / 本次提交范围与改动 / 上次提交过程」三类面板互斥展开，见 P64）。核对方法见文末。
<a id="rollup-337"></a>

**第三十七轮：图片展示简化**（图片统一为文件卡附件、常态即完整展示、取消卡片内展开预览与旧 `image` 卡片类型，
<a id="rollup-338"></a>

见 P65）。核对方法见文末。
<a id="rollup-339"></a>

**第三十八轮：结果卡 Markdown、几何权威化与续用协作**（卡片外框唯一权威、展开不再让卡片移位、统一落点与尺寸约束、结果卡 Markdown 与许可续用、批次内类型化临时引用、几何上下文、空间排序，见 P66）。核对方法见文末。

<a id="rollup-341"></a>

---
