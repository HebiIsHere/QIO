<!--
历史归档 A15 — r9-P73-to-P88-authorization.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 5837–6186 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="ev-p73-r9-auth"></a>

### P73 — R9 统一授权 / 源文件引用 / 桌面关闭与退出（2026-10-22）

- **Status：** partial（本地实现与定向验证完成；全量测试、完整 CI 与安装版真机验证在收口时记录，以实际证据为准）
- **范围与基线**：开工时重新 fetch 确认 `origin/main` = v0.2.10 = `249a63443c72b3dad011b5446ee9920f4dadf0fd`（无更新）。
  契约冻结提交 `ca95236f`（`docs/r9-contracts.md`、迁移 52–54）；主开发分支 `r9/main`；
  并行分支 `r9/w1-auth`（统一授权/审批）、`r9/w2-exec`（执行边界/脚本/自建工具/子智能体）、
  `r9/w3-attach`（源文件引用/文件身份/迁移）、`r9/w4-ui`（文件卡/上传/预览/权限 UI）、
  `r9/w5-shell`（托盘/关闭/退出）。验收矩阵见 `docs/r9-acceptance-matrix.md`，合并记录见 `docs/r9-merge-notes.md`。
- **概念纠正**：不再以 topic / turn / session_id / 工具开发任务记录或子智能体任务作为授权有效期；
  统一授权依据是"具体用户指令 + 对象 + 操作 + 目的 + 边界与例外"。turn/topic 只用于追踪与校验。
- **三种权限模式**：`read_only`（只读）/ `restricted`（受限，首次安装默认）/ `unrestricted`（完全无限制）。
  旧值 `default→restricted`、`plan→read_only`、`accept-edits→restricted`、`bypass→unrestricted`，
  读取时归一、新写入只写新值；只有用户可通过 `PUT /api/security/mode`（`user_confirmed=true`）提高模式，
  工具/模型/子智能体没有切换路径；模式常驻显示，切换严格模式不自动批准待审批项。
- **统一授权边界**：新增 `backend/src/agent/security/`（modes / effects / instructions / intent / engine /
  gateway / context / operations / internal_data / audit / tempfiles）。文件工具、命令、脚本、自建工具、
  依赖安装、子智能体、子进程都在真实执行前经同一 `AuthorizationGateway` 判定；判定以实际效果为准，
  不以工具名或工作目录代替；审批通过 `submit` 持久化为待执行操作并立即返回（不阻塞后续对话），
  批准后由执行器重核对并执行。
- **指令授权**：确定性意图提取（明确文件+动作 / 修复指定项目目录 / 明确删除具体文件）；grant 随指令结束关闭，
  不因同话题、同目录或历史许可延续到后续要求；一次批准不扩张到其他对象/服务/内容。
- **内部运行数据**：数据库、内部配置、凭据等直接以文件/脚本方式维护时，必须明确范围+警告+后端校验的
  连续三次确认（CAS 推进、任一步取消即停止、范围变化重置），适用于全部模式（含完全无限制），
  覆盖脚本、自建工具与子智能体；正常设置保存/记忆整理走各自受控接口，不要求三次确认。
- **审批 v2**：默认有效期 600 秒（原始截止时间，刷新/暂缓/重启不续期）；持久化可恢复操作与上下文
  （operation/payload/fingerprint/instruction/目的/模式）；状态机 waiting→approved→executing→
  completed/failed，rejected/cancelled/expired/invalidated/interrupted_unverified；原子领取防重复执行；
  批准后执行前重核对模式、对象身份与位置、内容与范围、批准是否仍有效、是否已执行；崩溃后 executing
  不自动重放、标待核对；退出不清除有效待审批。
- **源文件引用**：本地附件不再复制内容副本，登记真实源位置、文件身份（Windows volume+file_id / POSIX
  dev+ino）、内容摘要、来源与归属（用户原有 / 用户提供首次落盘 / QIO 生成）；读取、预览、媒体解析、
  历史附件读取与获准写回共用 `resolve_source` 单一入口；添加附件/创建文件卡只构成提供材料，不授权修改；
  无路径材料（浏览器上传、剪贴板、截图）首次落盘到工作区并记为用户材料；删除附件引用不删源文件；
  文件移动/改名后只有文件身份相同才自动修复，同名/同大小/同时间/同内容不足以认定，无法唯一确认时让用户选择。
- **文件卡片**：卡片快照/互动上下文暴露文件名、类型、源引用 id、来源、可用性、用户说明；
  「允许 QIO 查看」改为「作为互动材料」（只控制是否主动纳入互动上下文，不是操作系统文件访问权限）；
  删卡只移除卡片与引用、源文件保留；复制卡共享源引用，撤销/重做不破坏共享。
- **旧数据迁移**：先盘点附件表、真实文件、消息/卡片/预览引用；迁移 52 的审计表支持幂等与断点续跑；
  有有效原路径的核实后改源引用（原文件与历史副本不同则保留差异事实）；无原路径但保存文件仍在的登记为
  当前源文件（用户材料，不删不复制）；全部失效的保留缺失状态与重新指定入口；登记迁移与磁盘清理分开，
  清理清单经批准后才进系统回收站；首次迁移不搬动现存文件。
- **删除与系统回收站**：用户业务文件删除统一走 Windows 系统回收站（SHFileOperationW，ALLOWUNDO）；
  失败时保留文件并如实说明，不静默永久删除；卡片/引用删除与源文件删除是不同动作；不新增默认永久删除能力。
- **桌面关闭/托盘/退出**：设置 `ui.close_behavior ∈ {ask, tray, quit}`（默认每次询问）；标题条关闭、
  系统 CloseRequested 与 Alt+F4 统一处理；隐藏到托盘不触发退出收尾、可恢复窗口；直接退出与托盘退出共用
  真正退出流程：停止受理新工作（写请求 503）→ 有界收尾（`SHUTDOWN_GRACE_SECONDS`，初值 8.0 秒）→
  保存状态并保留有效待审批 → 结束本实例管理的执行与进程（按 pid/Job Object，不按进程名）→ 核验；
  壳等待 sidecar 按 pid 进程树退出，超时 `taskkill /PID <pid> /T /F` 兜底。复用既有实例归属与 Job Object。
- **验证（定向 + 真机；全量测试与完整 CI 在收口时只跑一次，见合并记录）**：
  - 后端定向矩阵：三模式与引擎、指令范围、内部数据三连、审批生命周期/重启恢复、附件源引用/身份/迁移/
    卡片引用、执行边界与子智能体范围、退出收尾与设置接口；命令与输出见 `docs/r9-merge-notes.md`。
  - Windows 真机脚本（真实运行，证据在 `_r9-evidence/`）：`scripts/verify_r9_execution_boundary.py`
    （Low IL 写 Medium 文件被拒、Job Object 收进程树、只读 argv 白名单、只读拒绝任意脚本）、
    `scripts/verify_r9_recycle_bin.py`（真实回收站条目、还原、占用失败保留）、
    `scripts/verify_r9_file_identity.py`（移动/改名/复制件/编辑）、
    `scripts/verify_r9_process_tree.py`（两棵独立进程树、只按 pid 收本实例）。
  - 前端：`npx vue-tsc --noEmit` 与定向 `npx vitest run`；设置页/关闭行为/审批卡/文件卡/上传入口覆盖。
- **已知边界（本轮如实保留）**：
  - Low IL 能阻止写入 Medium 完整性对象，但不阻止读取、不阻止网络；它降低风险，**不是安全沙箱**。
    无法可靠约束的脚本路径明确拒绝执行并报告"暂不可用"，不静默降级。
  - 脚本运行时拼接路径/间接写内部数据无法在执行前可靠识别，只能事后核验并如实上报。
  - 截图/剪贴板/浏览器上传的材料是"本机首次落盘"的源文件；若浏览器在另一台设备，不声称能修改那台设备上的原文件。
  - 安装版真机验证（NSIS 安装/卸载、真实 GUI 托盘与关闭、退出时数据状态）以收口记录为准；
    未完成的项会在 `docs/r9-acceptance-matrix.md` 标注"未验证"及原因。
  - 本轮不合并 main、不发布安装包（按流程约束）。



<a id="ev-p74"></a>

### P74 — R9-F 授权与执行修复 / 受限模式模型审查（2026-10-22）

- **Status：** partial（实现与定向验证完成；完整 pytest 与完整 CI 按本轮纪律未跑，安装版路径未复验。以实际证据为准）
- **范围与基线**：从 R9 集成树建立修复分支（基线 `37a2d26b94df113b45fbc8d0702801c2d1a06cf3`，代码父提交 `b2d9229f`），
  修复审查发现的 A/B/C/D 四个问题；保留 R9 已完成的源文件引用、审批持久化、文件卡片、系统回收站与托盘退出。
  契约见 `docs/r9f-contracts.md`，验收矩阵见 `docs/r9f-acceptance-matrix.md`，合并材料见 `docs/r9f-merge-notes.md`。
- **A 统一程序执行边界**：新增 `security/launch.py`（LaunchSpec/LaunchPermit/ControlledLauncher）；`run_program`/`run_cmd`、
  自建工具 worker、依赖安装命令统一经受控启动；执行前重算 spec_digest（程序内容/argv/cwd/脚本内容/shell 身份）与许可一致，
  执行后再核对；审批后重放先核对 payload/指纹/对象身份，不一致即 invalidated；事后核验只作补充审计（区分 QIO 自身写库/日志与越界）。
- **B 受限模式模型授权审查**：删除关键词授权（`intent.extract_grants` 永久返回空，指令不再自动产生 grant）；
  新增 `security/review.py` + `requirements.py`：受限模式需要自然语言理解的操作由用户已配置主模型单独审查
  （无工具/无文件/无设置能力），输入由后端组装（用户原话+来源、修正/限制、具体操作、后端核实对象与来源、既有授权/拒绝），
  文件/网页/工具结果只作不可信材料；输出经后端结构/对象/操作/模式/limits 校验后形成**有界授权记录**（迁移 55），
  同 fingerprint 复用不反复调用模型；模型不可用/超时/非法输出不默认允许，退回普通审批。只读与完全无限制不调用普通授权审查。
- **C 工作区文件来源**：新增 `services/file_origins.py`（迁移 55 `file_origins`，身份优先查询）；fs_write/fs_patch/fs_delete、
  附件写回/原子替换、批准后执行统一查询后端来源；创建成功后记账 qio_generated，已存在用户文件记 user_original、
  首次落盘材料记 user_saved_material；模型传入 origin 不可信；外部替换不继承生成身份；重启后来源仍可查。
- **D 项目必要执行授权**：目录/项目授权不再靠关键词放行任意程序；执行审查记录绑定具体 program/argv/cwd 与 mode
  fingerprint，同一命令复用、不反复审批；新程序/新参数/新接收方重新判断；不以目录命中放行目录写、系统变更或外发。
- **用户明确禁止**：三种模式都遵守用户原话中的“只分析/不要修改/不要删除/不要外发”等禁止（只做拒绝，不产生许可；
  受限模式下禁止优先于模型审查；完全无限制也不因跳过审查而无视明确限制）。
- **授权生命周期**：以具体用户要求（原话+来源）为生命周期，不以 topic/turn/session 为有效期；同一要求的后台工作持有必要范围；
  后续新要求不继承旧记录；用户修正/撤回/替换、对象身份变化、模式变化、过期/拒绝后失效；子智能体只取父级授权子集。
- **CI 响应性红诊断与修正**：刷新实际状态——run `39771507126` 重跑仍红（349ms/300ms）、run `39784106563` 完整重跑红
  （981ms/300ms）。W4 同机对照测量（每格 30 次）：offload 段 p50≈19ms/max≈58ms（工作线程），整轮 gap 主要来自无关同步段与
  runner 调度（CPU 压力下 p90≈304ms，栈为 selector/线程等待）；据此把 `test_a_slow_retrieval_does_not_stall_the_turn_loop`
  的测量窗口收窄到慢检索刺激段（保留 446ms 回归签名检测力，未抬高阈值）。
- **验证（本轮只跑失败项/直接受影响项，未跑全量 pytest/完整 CI）**：R9-F 新增/适配测试与受影响既有套件的定向批次
  exit 0（清单与命令见合并记录）；真实 Windows 真机执行边界证据在 `_r9f-evidence/w2-exec/`；真实链路 E2E
  使用真实 create_app/引擎/注册表/工具调用（模型审查用 FakeAdapter 是唯一 fake）。
- **已知边界（如实保留）**：受限子进程不是安全沙箱；Low IL 只阻止写、不阻止读/网络；任意脚本的间接副作用无法全部事前约束，
  无法可靠限制的路径明确拒绝/要求确认；POSIX 无 Low IL 强制，仅事后核验；真实模型审查为单模型单次固定案例评估（18 条），
  未做多模型/多次稳定性统计；安装版自建工具重启恢复（A-075 路径）与批准后执行未复验，标“未验证”。

<a id="ev-p75"></a>

### P75 — R9-G 审批与授权机制修复（2026-10-23）

- **Status：** partial（实现、集成与定向验证完成；全量 pytest 与完整 CI 结果以本轮实际运行记录为准；安装版路径未复验）
- **范围与基线**：从 R9-F 集成树（r9f/main = 9211652650e6141d1dd32dc731fad450f8df71b5）新建修复分支 r9g/main；
  契约见 docs/r9g-contracts.md，合并材料见 docs/r9g-merge-notes.md。不新增运行期沙箱/文件范围隔离/网络隔离/子进程隔离。
- **关键词授权清除**：security/intent.py 整体删除（不是恒返回空保留）；review.py 删除 deterministic_allow_guard
  及全部动作词/拒绝词/条件/问号/引号规则；engine.py 删除 _MUTATION_PROHIBITIONS/_DELETE_PROHIBITIONS/_EGRESS_PROHIBITIONS
  与 _user_prohibition；cmd_tools.py 删除命令 token 全文搜索式永久删除判断。语义由模型理解，明确事实（程序身份/argv/cwd/
  对象/内容/路径关系/身份/版本/确认次数）由固定规则核对。
- **批量逐项**：新增 security/batch.py（BatchItem/逐项状态）；fs_delete、附件回收/写回等批量入口逐项 effect、逐项 authorize；
  需要确认的项合并为一个审批操作（payload.items 列明对象/动作/内容），已允许项直接执行、被拒/失效项保留，恢复只继续未执行且仍获准项。
- **要求版本绑定**：迁移 57（user_requirements.version、审批/授权记录/审查审计的 requirement 绑定列、
  requirement_resolutions 审计表）+ 补偿 58；新增 security/resolution.py（模型理解新要求/补充修正/撤回 + 结构化限制，
  后端校验目标存在/active/版本，失败记 unavailable、不关键词兜底）；操作通过 RequirementBinding contextvar 显式绑定，
  引擎不再读「最近一条 active 要求」；违反版本/状态即失效。
- **内容一致**：审查请求、授权记录、审批单、执行器共用操作指纹与绑定字段（对象身份/程序/argv/cwd/脚本摘要/接收方/模式）；
  审批单提交时写独立 operation_digest，批准/领取/执行前重算比对，operation 被改动即 invalidated；三次确认绑定同一操作内容，
  内容变化重置确认次数。
- **执行前重核对**：新增 security/recheck.py（要求有效/版本一致 → 当前模式重走统一判定 → 指纹/对象/内容/前置状态/
  条件证据/审批有效期/确认次数/委派范围）；文件工具、命令/审批执行器、批量子项、模型审查返回、人工批准恢复、后台继续与
  重启恢复接入；只有重核对通过才真正开始，检查后不再长期排队。过期审批不得批准/执行，重启不续期。
- **模式行为**：只读（固定查询允许、业务写/删除拒绝）；受限（固定规则/有效授权直接执行；需理解时模型审查；永久删除必须
  明确人工确认，模型 ALLOW 不可替代；模型不可用不默认允许）；无限制（跳过常规审查/审批，永久删除允许，用户结构化限制仍生效）。
  内部运行数据三次确认在所有模式仍成立，且不叠加第四次；普通同名文件不误判。
- **审计**：scripts/audit_r9g_decision_paths.py 同时做静态删除核对与真实装配动态核对（固定查询/批量逐项/重核对/缺绑定审批
  不执行/判定审计落库）；W4 产出判定入口与执行点审计表（9 判定入口 + 5 批准/恢复入口 + 8 执行点）。
- **验证**：定向测试覆盖见 docs/r9g-merge-notes.md；真实 Windows 固定查询/永久删除策略证据在 _r9g-evidence/w2-exec/；
  W1 真实模型评估（审查 26 案例误授权 0；要求解析 12/12）证据在 _r9-evidence/w1/；本地全量 pytest 一次启动后中止
  （不计为有效全量）；完整 CI 两次预算已用尽：run 39899916527（失败：补偿迁移链/模型调用清单/取消计数/e2e 假厂商）与
  run 39903261628（失败项收敛为 3 个：旧验收审批绑定/POSIX npm 符号链接固定查询/工具重启恢复绑定），上述问题已在
  最终代码提交 b0eb34b3 修复；最终树在 backend-py311/backend-py312/windows 上用定向 CI 对失败文件验证通过
  （run 39905806975 / 39905686592 / 39905693250），未再跑第三次完整矩阵。
- **已知边界（如实保留）**：受限子进程不是安全沙箱；Low IL 只阻止写、不阻止读/网络，POSIX 无 Low IL；解释器内联代码/
  xargs/sudo/嵌套 shell/shell 展开等无法结构性约束，按普通审批流程；旧版纯文本限制不参与新判定（结构化 limits 跨重启持久化
  受当前 schema 限制，已记录）；历史审批/授权缺 requirement 绑定字段时不默认补成宽泛有效授权，按重新判断处理；
  真实模型评估为固定合成案例，未做多模型/多次稳定性统计；前端未改（仅只读检查文案），安装版未复验。

<a id="ev-p76"></a>

### P76 — R9-H 审批与授权第三轮修复（2026-10-23）

- **Status：** completed（实现、集成、定向验证与完整 CI 已完成；安装版未复验）
- **范围与基线**：基线 r9g/main = 60208e325679303a545f1cac47bef2f0edb56b21；分支 r9h/main；契约 docs/r9h-contracts.md；
  只修前两轮已确定功能的真实接线/一致性/限制恢复/验证缺口，不新增产品功能、不新增沙箱/隔离机制。
- **要求绑定与真实原话**：app._execute_turn 改读 AppliedResolution.requirement，new/amend 用 binding_for 取有效版本并核对版本，
  withdraw 不绑定已撤回要求；解析成功但绑定建立失败记录异常/审计并阻止沿错误依据继续（不回退最近一条 active）；
  apply_resolution 传真实原话 message、message_id/turn_id/topic_id；resolution 增加 removed_limits 与 extract_limits（历史 legacy 限制重新理解），
  模型 corrections 不替代原话。
- **内容绑定**：工具为真实操作生产 content_digest/precondition_digest/spec_digest/script_sha256/delete_mode/conditions/来源目的地；
  引擎 _review_operation 从 effect.detail 读取并进入 operation_fingerprint；授权记录/审批单/执行前重核对/模型审查与人工批准共用同一操作事实；
  同文件身份不同内容、同路径脚本不同内容、内联代码/argv/cwd/前置状态变化不复用；正确内容在有效期内正常复用。
- **名称判定清理**：internal_data 删除 SENSITIVE_* 与 is_sensitive_credential_path；computer 删除 REDLINE_NAMES/REDLINE_SUFFIXES/_is_redline；
  内部运行数据只按 AppContext 真实注册路径 + 路径规范化/对象身份识别；普通 .key/.pem/.crt、credentials/.config 同名材料按普通规则；
  改名/符号链接/相对路径不绕过真实注册范围；不新增名称词表/正则/全盘扫描。
- **结构化限制持久化与恢复**：迁移 59 增加 structured_limits/structured_limits_state/structured_limits_source；补偿 60 = 补偿 58 全部 + 59；
  security/requirement_limits.py 提供规范化/序列化/合并；requirements 增加字段与 set_structured_limits/structured_limits_for/legacy_requirements；
  new/amend/withdraw 正确继承/修改/解除/失效；legacy/NULL 不当作明确无限制，unrestricted 相关操作不自动放行；
  RecheckService 重建 AuthContext 时从台账加载限制；后台/子智能体/审批恢复/重启沿用同一要求版本。
- **固定查询**：fixed_queries 兼容 POSIX 系统 bin 目录（含 /opt/<...>/bin）与 resolve 后同族脚本入口（npm-cli.js→npm），
  真实目标必须在系统安装根内；工作区/cwd/临时目录/任意脚本/同名替身仍拒绝；Windows/POSIX 平台规则测试覆盖。
- **验证**：定向批次（R9-H 新增 + 受影响安全/审批/工具/迁移/turn 套件）通过；完整 CI 运行号/结论见 docs/r9h-merge-notes.md；
  本轮独立预算：全量 pytest 最多 2 次、完整 CI 最多 2 次。
- **完整 CI（本轮唯一完整矩阵运行，run 39930482370，SHA bb260107f61f47a2874296de84f4a29f140f7959）：** 结论 success；
  10/10 jobs 绿（docs consistency / frontend / rust×2 / frozen worker / install e2e / backend py3.11 / py3.12 / windows）。
  首次运行中 py3.12 仅 test_health_probe_stays_responsive_while_slow_prediction_runs 746ms>300ms（同一 run py3.11 通过，既有 runner 调度地板 flake），
  windows 仅 test_timing_contract_verify 排队时长断言 864<647（仓库既有负载型 flake，docs/verification-acc-phase2.md 有记录）；
  按纪律仅重跑失败 job：py3.12 通过；windows 第一次重跑出现已知 sqlite 跨线程 InterfaceError（测试线程直接读共享连接，docs/status 历史记录），
  再次仅重跑 windows 后通过。未新增完整 CI 运行、未删检查/降阈值/放宽断言。
- **定向 CI（固定查询 Linux 平台）：** run 39925645309（backend-py311）success、run 39925793535（backend-py312）success（SHA c363fa33，
  覆盖 test_r9h_fixed_queries_platform.py / test_r9g_fixed_queries.py / test_r9g_deletion.py / test_r9g_cmd_binding.py）。
- **已知边界**：受限子进程不是安全沙箱；Low IL 只阻止写、不阻止读/网络；解释器内联代码/xargs/sudo/嵌套 shell 等无法结构性约束；
  conditions 已有结构贯通但当前无产生结构化条件的真实工具；move/copy/外发工具不存在，未伪造来源/目的地；批量附件部分子项失效 E2E 未覆盖；
  安装版未复验；旧数据 legacy 重新理解依赖模型可用，失败时只对相关操作要求确认、不清空全部授权。

<a id="ev-p77"></a>

### P77 — R9-H2 第三轮后续补修（2026-10-23）

- **Status：** completed（实现、集成、定向验证与完整 CI 已完成；安装版未复验）
- **范围与基线**：基线 r9h/main = 6ee961d293ec9d06390ca36c00fa491b895b4647（代码提交 bb260107f61f47a2874296de84f4a29f140f7959，完整 CI 39930482370 success）；
  补修分支 r9h2/main；契约 docs/r9h2-contracts.md。只修三个已复现缺口，不新增产品功能、不改变既定权限政策。
- **历史要求修正链恢复**：RequirementLedger.recovery_context 按真实 parent_id 组装根->当前完整链（原话/顺序/父子/版本/状态/已知限制/来源），缺父/环/版本不连续/非 active → complete=False；
  ModelRequirementResolver.extract_limits_from_context 由模型理解目标版本完整有效限制（考虑后续补充、明确解除/替换与顺序），空数组仅在完整理解后表示明确无限制；
  app 自动恢复使用完整链上下文，写入前重读 id/version/status/parent/chain_digest，条件写回 expected_*；失败保留 known limits 与 source 并标 unresolved，不覆盖为空限制。
- **解析失败状态一致**：解析失败/超时/解析器缺失/非法输出 fallback 显式写 structured_limits_state=unresolved、source=resolution_unavailable:<类>，不再立即把失败消息重解释为 structured；
  空数组只表示成功理解后明确无限制；unresolved/legacy 在引擎中禁止复用旧 allow/delete_permanent 记录；unrestricted 对相关操作复用既有模型审查做针对性语义判断（不是普通授权审查），审查不可用退回具体确认，避免静默允许也避免全部无关工作被阻塞。
  迁移 61 只对“structured + [] + 同 turn 有 unavailable/unknown 解析失败审计”的旧记录纠正为 unresolved；无证据的空数组保持不动；补偿 62 只重放追加 DDL，不重放数据 UPDATE。
- **内部数据真实对象身份**：迁移 61 新增 internal_data_identities；InternalDataIdentityStore 以 file_identity（Windows volume+FILE_ID_128 / POSIX st_dev+st_ino）登记真实注册文件/目录（目录有界枚举），
  原子替换旧身份 retired、新身份登记；注册路径缺失/身份读失败保留历史登记；同内容复制件身份不同不保护；
  internal_data.effect_targets_internal_data 支持路径 + target.identity + 身份登记 + known_paths 保守命中；engine/app 启动同步并注入；普通同名文件仍按普通规则，不新增名称/后缀判断。
- **验证**：A 17 项、B 16 项、C 身份/内部数据、迁移 61 纠正、Lead 真实主流程 3 项（含 Windows 硬链接实际执行）、宽回归 382 项、受影响套件 345 项通过；
  Linux 定向 CI run 39958384570（backend-py311，SHA ea60595b）success，验证新测试在 POSIX 上通过。
- **完整 CI（R9-H2 最终代码，run 39958699070，SHA 8cb92eab6d9724c910ed8b7b8642c149be0c5bde）：** 结论 success；10/10 jobs 绿
  （docs consistency / frontend / rust×2 / frozen worker / install e2e / backend py3.11 / py3.12 / windows）。首次运行即通过，无失败 job 重跑。
- **预算**：R9-H + R9-H2 累计完整 CI 2/2（39930482370、39958699070），均 success；本地全量未完成（不把定向当全量）；Linux 定向 CI 39958384570 success（backend-py311）。

- **已知边界**：POSIX 硬链接/身份语义由定向 CI 验证，POSIX 符号链接能力未单独真机；文件系统不支持 file id 时只能 known_paths 保守命中（新路径不猜）；跨卷移动身份变化按新对象；
  conditions 字段无真实工具产生；无 move/copy/外发工具；批量附件部分子项失效 E2E 未覆盖；安装版未复验；真实模型链恢复效果依赖模型可用。

<a id="ev-p78"></a>

### P78 — R9-H3 第三轮后续补修（2026-10-23）

- **Status：** completed（实现、集成与定向 CI 完成；完整 CI 未新增，累计额度 2/2 已用尽；安装版未复验）
- **基线与范围**：基线 r9h2/main = 7b66092e01f57121067c48588e8c3a30237367d0（代码 8cb92eab6d9724c910ed8b7b8642c149be0c5bde；完整 CI 39958699070 success）；
  修复分支 r9h3/main；契约 docs/r9h3-contracts.md。只修三处已复现问题，不新增产品功能、不改变既定权限政策。
- **已知限制优先级**：引擎判定顺序改为先计算当前绑定要求与有效限制（含 legacy/unresolved 已保存 known limits、context resolution_limits），
  先做限制冲突核对，命中即 DENY；之后才内部数据特殊规则、子智能体范围、永久删除、固定查询、模式、未恢复部分的具体确认。
  单项/批量/审批恢复/执行前重核对共用；旧 allow、人工批准、内部数据三次确认、权限模式均不能覆盖仍有效禁止；INTERNAL_DATA 映射为 write 参与限制核对；
  用户真实补充解除限制后按原版本/语义机制恢复正常。
- **恢复完全无限制模式**：删除 ReviewRequest.targeted_limits_review 字段/参数与校验例外；删除 engine 的 unresolved 普通审查路径；
  完全无限制模式不再调用 ModelAuthorizationReviewer（普通独立授权审查仅 restricted）；限制恢复仍由专用语义流程完成，不判断具体操作授权、不生成普通授权记录；
  unresolved/legacy 在 unrestricted 对相关操作返回具体确认（APPROVE），已知限制先 DENY；恢复成功后按既定规则继续；restricted/read_only/内部数据/永久删除规则保持不变。
  迁移 63 撤销可明确识别的 targeted 例外授权记录（unrestricted + model_review），保留行/审计；补偿 64 只重放 DDL；版本 64。
- **内部文件身份自动更新**：InternalDataIdentityStore 新增 note_committed_path/note_committed_paths/retire_path；AppContext 包装真实审批执行器 operations.execute，
  在 fs.write/fs.patch 真实提交成功后按明确 payload 目标更新身份；SettingsService 真实提交成功后通知 DB 路径；失败记录 internal_data_identity_error/ExecResult.detail，不把已成功写入改报失败、不静默降级；
  普通工具、tool.invoke、proc 不猜；只针对实际变更对象有界更新；启动 sync 与显式 refresh 保留但正常保护不依赖手动刷新。
- **验证**：A 11 项、B 14 项、C 10 项真实引擎/台账/执行器测试通过；宽回归 431 项、受影响套件 330 项通过；审查清理回归 124 项通过。
- **最终代码定向 CI（SHA 7f877bf3547b85a38c6209acb91971c453d3596d）**：run 39979313725（backend-py311）success、run 39979659563（backend-py312）success、run 39979919730（backend-windows）success；
  首次定向 run 39978484989 暴露 C 测试在 POSIX 上 logs/sub/.. 未建父目录的平台假设错误，已修测试并重跑通过（未放宽产品断言）。
- **完整 CI 未新增**：累计 2/2（39930482370、39958699070）仅作基线证据；本轮最终代码没有完整矩阵结果，需要额外完整 CI 额度才能声称完整 CI 成功。
- **预算**：累计完整 CI 2/2（39930482370、39958699070）已用尽；本轮不得触发第三次完整 CI；最终代码只做定向 CI，不把定向/基线绿色写成完整 CI 成功。
- **已知边界**：凭据无独立文件未单独接线（SQLite+OS keyring）；进程外日志轮转 Python 不可感知；原子替换退休旧身份但不全盘扫描旧对象可达性；
  POSIX 只做定向 CI，Windows 本机硬链接验证；安装版/真实模型/完整矩阵未验证；完整 CI 需额外运行额度。

<a id="ev-p79"></a>

### P79 — R9-H4 审批与授权机制大修（2026-10-24）

- **Status：** completed（实现、集成、Linux/Windows 定向验证完成；完整 CI 未新增，累计 2/2 已用尽；安装版未复验）
- **基线与范围**：基线 r9h3/main = 68101d6261253bb742d01af73a458bab2e0a1c5a（代码 7f877bf3）；修复分支 r9h4/main；契约 docs/r9h4-contracts.md。
- **实际影响与限制**：effect.detail 增加多实际影响 limit_impacts（execute/program、delete/path、read、internal_operation、directory）与完整性标记；命令已解析删除对象保留 delete 影响，程序影响使用 resolve 后真实程序；INTERNAL_DATA 按 internal_operation；read/program/path_prefix/directory 从提示词/解析/持久化到引擎一致；相对路径按 workspace/cwd；已知限制先于内部数据/scope/审批/模式/审查。
- **限制继承/解除**：父 unresolved 的 known limits 在 amend 继承，恢复失败/空结果不覆盖；removed_limits 精确部分对象/部分操作，无法精确时保留原限制并 unresolved。
- **撤回/内容一致性**：绑定撤回/替换/版本变化明确拒绝；模型审查返回后重读要求/版本/状态/限制并重算指纹；内容/脚本/程序等待期变化不采用旧许可；文件/补丁/附件/程序/脚本覆盖。
- **目录/批量**：目录有界枚举子对象（含受保护/内部数据），审批与执行比较目录影响；旧 path 目录 fail-closed；批量逐项，仅受影响项失效；平台语义去重；目录内保护子对象触发三次确认。
- **内部身份/确认**：Windows 创建时间、Linux statx btime（取不到保持未知，不用 ctime 冒充）；identity+birth 匹配，编号复用 different；替换同事务、旧对象仍存在保留；启动有界回填；可信提交自动更新；目录删除有界退休子身份；执行前按当前识别复核三次确认；runtime state 暴露错误。
- **子智能体/审批并发**：三模式 scope 不足 DENY；审批 CAS/事务/审计一致；unresolved 具体批准仅本次；proc.kill 快照/pid 生命周期核对；期限/重启/重复领取保持。
- **验证**：A 22、B 27、C 10、D 13、E 24、F 19；真实交叉 2；宽回归 553；受影响 336；核心 118/150。最终代码定向 CI（SHA 76e6248bfc6694367c43ef7fab4f7f9a9907fe11）：40008364084（py311）success、40008722828（py312）success、40009077589（windows，首次 sqlite 跨线程 flake，重跑失败 job 后 success）。完整 CI 未新增（累计 2/2），不把定向写成完整 CI。
- **边界**：Linux 仅 statx 支持 btime 的文件系统可区分编号复用，不支持时未知（路径/历史保护）；POSIX ctime 不作生命周期；跨卷移动按新对象；目录影响有界上限超限明确不确定；Windows 符号链接权限不足如实记录；安装版/真实模型/完整矩阵未验证；额外完整 CI 需新增额度。

<a id="ev-p80"></a>

### P80 — R9-H5 审批与授权补修（2026-10-24）

- **Status：** completed（实现/真实流程回归/定向 CI 均完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h4/main d2403425（上轮定向代码 76e6248b）；修复分支 r9h5/main；契约 docs/r9h5-contracts.md。
- **问题一（文件等待变化）**：fs_write/fs_patch 执行前以真实磁盘核对 identity/base content/新文件 absent；RecheckService 路径不再提前返回跳过本地核对；等待期间修改/新增/删除/替换使旧方案失效；人工审批路径由执行器 base digest/identity 重核对。真实临时文件测试覆盖模型等待、人工等待、未变化、新增/删除/替换。
- **问题二（脚本替换）**：审查前 launch facts/spec/argument_files/spec_digest 作为绑定；直接模型允许、人工批准恢复执行前按当前事实比较；变化 invalidated，不把新事实替换旧依据；真实脚本替换测试证明新内容未执行，未变化正常执行，人工恢复路径同样拒绝。
- **问题三（patch 先读）**：fs_patch 在读取正文前构造真实 read effect 并执行读取授权；拒绝则不读/不算补丁/不修改/不返回正文；读写分别核对；spy 证明未读；禁读允许写/允许读禁写/读写允许及三模式覆盖。
- **问题四（批量逐项）**：approval 对多子项先 common_only 核对共同条件（要求 active/版本、期限、模式、确认基础）；整批共同失败终止；逐项用子项 effect 重核对，单项限制/内容变化只失效该项；每项结果及 partial/completed/failed 计数保留；真实工具→真实 decide→执行恢复测试覆盖单项禁止、单项内容变化、全部有效、全部失效、共同要求撤回（fake 回收，非真实系统回收站验收）。
- **问题五（结构化决策）**：AuthDecision 增加 decision_code（unresolved_limits_requires_confirmation），引擎按结构事实设置；operations 只认 code，不解析中文 reason；无 code 的旧审批不能据文字放行；仍核对 active/版本/已知限制/次数/期限；更改中文/空文字不改变行为，相同中文不能使其它 APPROVE 可执行。
- **问题六（程序限制扩大）**：程序限制只按平台规范化/真实路径/对象匹配（realpath 解析链接别名，Windows 大小写不敏感，POSIX 保留大小写），删除 basename/去后缀/统一小写回退；名称限制不支持隐式回退，历史含义不明保持保守。
- **验证**：新增 R9-H5 回归 23 项；基线 8f07f86f 上同一批测试 10 项失败（写入等待/新文件、patch 禁读三模式、脚本替换、批量、结构化、程序同名）；修复后 23 全过；宽回归 695 passed；核心/审批/迁移回归通过；agent.eval.run 通过。最终代码 SHA b5271538 的定向 CI：40065856405（py311）success、40066080217（py312）success、40066324492（Windows）success。
- **边界**：RecheckService 只在工具实际持有并调用时生效；执行前核对后到系统调用之间的竞态未消除（未新增沙箱）；真实系统回收站未验证；Linux/Windows 链接能力以平台权限为准；旧审批无结构化 code 将要求重新确认；未做完整 CI。

<a id="ev-p81"></a>

### P81 — R9-H6 审批与授权补修（2026-10-24）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h5/main b5ae83c9（代码 b5271538）；修复分支 r9h6/main；契约 docs/r9h6-contracts.md。
- **问题一（补丁双读）**：fs_patch 补丁方案与 base 摘要来自同一次正文读取；不再在补丁计算后二次读取填摘要；执行前核对使用同一文本口径，文件变化/替换/删除使旧方案失效。真实文件在读取后、摘要形成前变化测试证明用户修改不被覆盖。
- **问题二（目录逐项影响）**：approved_operations 逐项重建 DELETE effect 时携带审批快照 directory_impact 的全部子对象路径、完整性、目录/保护事实；B 内深层子文件限制命中时仅 B 整体保留，A 完成并报告 partial；目录缺失/不完整继续失效。
- **问题三（补丁恢复读取）**：fs_patch 操作事实同时记录 read+write 影响；审批恢复在读取正文前用最新要求/版本/限制核对读取 effect，读取禁止时不读正文/不计算补丁/不修改；读取允许、修改禁止仍保留原文件。
- **问题四（程序名称）**：新增明确 program_name 结构化类型；历史裸 program 名称归一为 program_name（不静默当路径忽略），路径限制仍只按平台规范化/真实路径/对象身份匹配，不回退 basename/后缀/小写；program_name 只按名称主体匹配；提示词、解析、持久化、继承/解除、恢复和执行匹配同步。
- **问题五（普通写入读取限制）**：FsWrite 覆盖已有文件时操作事实包含 read+write；读取原内容/摘要前核对最新读取限制；禁止读时 content_sha256 调用为零且不覆盖；新文件不存在不虚构读取；allowed 路径保持等待变化失效。
- **验证**：新增 H6 回归 16 项；基线 b5ae83c9 上同一批 9 项失败（补丁双读、目录子项、patch 恢复读、程序名称、写读取限制三模式）；修复后 16 全过；宽回归 711 passed；H4/H5/审批/迁移核心通过；agent.eval.run 通过。
- **边界**：快照采用工具既有 UTF-8/换行规范化文本口径，不声称保留原始换行字节；执行前核对后到系统调用仍有竞态；program_name 按名称主体匹配，不覆盖同族不同名称解释器；真实回收站、安装版、真实模型、完整矩阵未验证。最终代码 SHA 80f67283 的定向 CI：40073102261（py311）success、40073349551（py312）success、40073582301（Windows）success。

<a id="ev-p82"></a>

### P82 — R9-H7 审批与授权补修（2026-10-24）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h6/main e8cf89da（代码 80f67283）；修复分支 r9h7/main；契约 docs/r9h7-contracts.md。
- **问题一（程序名称漏拦/误拦）**：保留真实调用入口 requested_program；program_name 作为未解决来源，命中真实调用入口时进入具体确认/恢复，不由执行层直接允许或拒绝；不用解析后目标、basename、去后缀或版本号猜范围；入口 python 不静默执行，python3.11 不误拒 python3.12；路径限制仍只按真实路径/对象身份。
- **问题二（内部维护预读）**：FsWrite 对已有内部文件不再在确认前读取正文/摘要；只绑定身份/存在性并创建三次确认审批；确认前读取入口为零；确认完成后执行写入；用户明确读/写禁止仍拒绝。
- **问题三（删除摘要预读）**：FsDelete 先以元数据枚举目录并核对读取限制，再计算正文摘要/目录影响；文件/目录禁读时正文与摘要读取为零；审批恢复删除也在目录快照/内容摘要读取前核对最新读取限制。
- **问题四（重核对读取顺序）**：recheck_before_execute 先核读取权限，再读当前内容做前置/摘要核对；直接执行、模型等待、人工审批恢复共用读取优先顺序；被拒时不再为了诊断读取内容。
- **验证**：新增 H7 回归 9 项；基线 e8cf89da 上同一批 6 项失败（程序入口、内部维护、删除文件/目录/审批恢复读取、重核对顺序）；修复后 9 全过；宽回归 720 passed；agent.eval.run 通过。
- **边界**：程序名称只是来源绑定，执行层不按名称扩大范围；未绑定入口的 program_name 不直接决定权限。内部目录删除的正文快照属于既有内部维护流程，未宣称本轮改为完全延迟读取。执行前核对后到系统调用仍有竞态。真实回收站、安装版、真实模型、完整矩阵未验证。最终代码 SHA ca47d07d 的定向 CI：40084768559（py311）success、40085038728（py312）success、40085258787（Windows）success。

<a id="ev-p83"></a>

### P83 — R9-H8 根因修复（2026-10-24）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h7/main 89397527（代码 ca47d07d）；修复分支 r9h8/main；根因记录 docs/r9h8-root-causes.md。
- **共同根因**：H7 局部修复程序名称时改了共享限制匹配函数，把“objects 为空=限制全部对应操作”与“对象存在但 program_name 未绑定”混成一个 return False；同时把名称未绑定从明确禁止降为可普通批准的 APPROVE；内部维护用取消内容摘要换确认前不读取；删除读取检查在循环内整体返回；脚本摘要同一字段承载两种事实。
- **问题一**：恢复 objects 为空=全部对应操作；区分空对象、仅对象、混合未解决名称；所有执行/恢复走同一规则。真实读取/写入/删除/执行整体限制验证三模式。
- **问题二**：program_name 按平台真实程序解析/对象身份绑定；同一对象换绝对路径仍拒绝；不同版本/程序不合并；明确禁止但对象无法绑定直接拒绝，普通批准不能覆盖；路径 A 不误拒同名 B。
- **问题三**：内部维护确认前只保存身份/size/mtime 元数据，不读正文；确认后先核对元数据再写；等待期间原地编辑/替换/删除/重建使旧方案失效。
- **问题四**：批量子项读取限制失败形成独立 denied 结果并继续其他项；A 可进入审批，B 保留并说明；不改目录整体语义；审批子项集合只含有效项。
- **问题五**：内部目录维护确认前只做元数据枚举；确认后只比较元数据影响，不读正文；普通目录中的受保护对象同样识别；临时回收验证。
- **问题六**：script_sha256 只表示单一脚本来源；参数文件集合由 argument_files + spec_digest 表达；提交/直接执行/审批恢复同一事实；未变化脚本批准后真实执行成功，变化仍失效。
- **验证**：新增 H8 回归 12 项；基线 89397527 上同一批 11 项失败；修复后 12 全过；宽回归 732 passed；agent.eval.run 通过。
- **边界**：内部维护元数据无法检测同 size/mtime 伪造；执行前核对后到系统调用仍有竞态；真实回收站/安装版/真实模型/完整矩阵未验证。最终代码 SHA 967401c2 的定向 CI：40090355400（py311）success、40090608125（py312）success、40090842980（Windows）success。

<a id="ev-p84"></a>

### P84 — R9-H9 共享规则修复（2026-10-24）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h8/main 92c7688b（代码 967401c2）；修复分支 r9h9/main；根因与覆盖表 docs/r9h9-root-causes.md。
- **共同根因**：H8 把规则修在专用分支/函数内：内部目录 content_deferred 分支只比较摘要未检查完整性；program_name 专用分支只看对象相关性不看 operations；只读模式在程序检查前分支；program_name 执行时按当前 PATH 重解析且路径只比较 realpath。因此共同检查没有成为所有执行入口必经步骤。
- **问题一**：目录完整性成为独立执行前提。审批时/执行时 complete 不为 true 均 invalidated，不由三次确认/模式/无限制/摘要相同豁免；普通目录与内部元数据快照同一规则；批量子项独立。
- **问题二**：程序限制使用已有文件身份/生命周期核对真实对象；硬链接、符号链接目标按同一对象处理；同内容复制件身份不同不合并；路径限制与名称绑定共用对象身份。
- **问题三**：program_name 在保存限制时按程序查找与文件身份固化绑定，执行/重启不再用当前 PATH 重解析；环境变化不转移禁止；无法绑定按 A 状态恢复/拒绝。
- **问题四**：程序名称专用分支复用共同操作范围；write/read/delete/execute 分别核对，operations 为空=全部；禁止修改不阻止运行。
- **问题五**：明确程序禁止在三种模式共同检查，早于固定查询/只读规则；固定查询仅在不违反限制时允许；审批/模式切换不能清除限制。
- **验证**：新增 H9 回归 8 项；基线 92c7688b 上同一批 5 项失败（目录不完整、硬链接、PATH 绑定、写限制误拦、只读固定查询）；修复后 8 全过；既有宽回归 732 passed；agent.eval.run 通过。
- **边界**：对象身份依赖平台文件 ID/生命周期能力；硬链接在平台支持时验证；内部维护元数据仍无法识别同 size/mtime 伪造；执行前核对到系统调用仍有竞态；真实回收站/安装版/真实模型/完整矩阵未验证。最终代码 SHA 1f460c67 的定向 CI：40099823964（py311）success、40100043649（py312）success、40100395438（Windows）success。

<a id="ev-p85"></a>

### P85 — R9-H10 程序限制绑定生命周期修复（2026-10-24）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h9/main fec13810（代码 1f460c67）；修复分支 r9h10/main；根因与生命周期 docs/r9h10-root-causes.md。
- **问题一**：normalize/serialize/deserialize 不再查找程序、采集身份或补建绑定；历史无绑定原样保留。绑定只在要求保存/恢复流程由 attach_program_bindings 显式创建，写回记录 requirement_id/version/status/path/identity/birth/source；读取要求不刷新、不替换、不生成。
- **问题二**：program_name 在 write/read/delete/execute 文件操作中使用 program_binding.path/identity，不再把来源名称当相对路径；程序名称修改限制阻止真实文件修改，运行不受 write 限制影响。
- **问题三**：路径限制与程序对象共用路径 + 文件身份/生命周期核对；硬链接读取/执行均命中，同内容复制件身份不同不合并。
- **问题四**：区分无关对象、未绑定、有效匹配、绑定失效。原绑定路径仍在但身份/生命周期变化时进入拒绝/恢复，不自动绑定新对象，不静默放行绝对路径；旧对象硬链接仍保护。
- **验证**：新增 H10 回归 7 项；基线 fec13810 上同一批 6 项失败；修复后 7 全过；H9/H8/H7/H6/H5/H4 核心 217 passed；既有宽回归 732 项中 1 次身份复用测试环境性失败、同套件立即复跑 24 passed；agent.eval.run 通过。
- **边界**：绑定创建依赖保存时平台程序查找与文件身份读取能力；无绑定历史按未绑定恢复处理；同 size/mtime 伪造仍无法识别；执行前核对到系统调用仍有竞态；真实回收站/安装版/真实模型/完整矩阵未验证。最终代码 SHA 0a0df3a1 的定向 CI：40106770972（py311）success、40107072141（py312）success、40107409191（Windows）success。

<a id="ev-p86"></a>

### P86 — R9-H11 程序对象状态判定与跨操作一致性修复（2026-10-25）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h10/main 80b06308（代码 0a0df3a1）；修复分支 r9h11/main；共同对象判定契约 docs/r9h11-contract.md；根因 docs/r9h11-root-causes.md。
- **问题一**：历史无绑定 program_name（state=structured、保存时解析失败）进入明确 UNBOUND/UNKNOWN，不再退化成 false：名称入口相同、当前 PATH 澄清到同一对象 = 绑定缺失；当前无法澄清且候选存在 = 无法确认；只有候选不存在/不同裸入口名/澄清到别的对象等可靠依据才是无关。读取正文/摘要/修改/删除/执行/审批恢复消费同一判定；拒绝时 0 次正文读取、0 次程序启动；普通批准不能解除。structured-but-unbound 走服务层专用恢复：只用要求原话/链/版本 + 后端只读候选事实补绑定，条件写入核对 id/version/status/chain_digest，恢复期间要求修改/撤回/链变化零写入；失败保留原限制/known/来源，历史原始 JSON 不变。
- **问题二**：已绑定对象使用保存身份（identity+birth）与候选对象核对，文件操作不再把 binding.path 交给路径比较并重新取该路径当前对象身份；原路径替换/删除/移动后旧对象硬链接/符号链接目标仍命中；原路径新对象按绑定失效拒绝/恢复，不自动继承或清除禁止；不同对象其它路径可靠无关；read/write/delete/execute 与审批恢复同一结论。
- **问题三**：编号与生命周期按共同身份契约核对（同一 compare_bound_identity），编号相同生命周期不同 = 另一个生命周期对象 → 绑定失效/恢复，不视为原对象也不直接当无关；保存有生命周期但当前取不到 = 无法确认（不默认一致）；生命周期只来自文件身份，不用内容摘要/mtime/名称相似/调用方自报。
- **验证**：基线 80b06308 上 D 独立验收 18 项 3 passed/15 failed；修复后 18 全过。H11 定向 146 项全绿（object_state 91、binding_recovery 15、cross_operation 22、D 验收 18）。Lead 复现探针（临时文件）基线 3/3 失败、修复后 3/3 通过（无绑定绝对路径真实执行/正文读取/硬链接替换）；H4-H10 核心 112、合计关键 258；宽回归 71 个受影响文件 1015 项：1014 passed、1 项在基线与修复后都以同一 Windows 环境原因失败、0 skipped；docs 一致性通过（95 里程碑、--selftest 6/6）；agent.eval.run 与基线输出逐字节相同。
- **边界**：绑定创建依赖保存时平台程序查找与文件身份能力；保存失败显式 unresolved，恢复依赖当前环境候选事实；当前无法澄清名称且候选存在按无法确认失败关闭。真实 file_id 复用本机不稳定复现（身份提供器边界注入，测试标注模拟）；真实硬链接/替换/删除/移动/绝对路径/PATH 变化为真实验证。执行前核对到系统调用仍有竞态；审批预检查行只持久化 reason（执行器 detail 带结构化码）；读取/执行边界命中即拒绝不生成 AuthDecision 审计行（ToolResult.data 带 object_decisions）。真实回收站/安装版/真实模型/完整矩阵未验证。最终代码 SHA d9d806b4 的定向 CI：40114369702（py311）success、40114727713（py312）success、40114932045（Windows）success（同一 SHA；首轮 py311 因单元测试平台假设失败，修正测试后重跑）。

<a id="ev-p87"></a>

### P87 — R9-H12 审批与授权补修（2026-10-25）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h11/main 503df11a（代码 d9d806b4）；修复分支 r9h12/main；契约 docs/r9h12-contract.md；根因 docs/r9h12-root-causes.md。
- **共同契约**：五态保留；UNRELATED 只能来自 UNRELATED_BASES 白名单（operation/类别/候选不存在/前缀外/服务范围/绑定身份不同/路径不同对象/生命周期不同/入口解析到另一对象），判定工厂强制校验；入口名不同、原名称查找失败、当前解析到别处、限制路径身份不可读、无完整绑定，单独都不能证明无关，改判 UNBOUND/INVALID/UNKNOWN；聚合优先级 MATCH > INVALID/UNBOUND > UNKNOWN > UNRELATED。
- **问题一（硬链接 alternate 绕过）**：删除“入口名不同=无关”提前返回；保存候选参与判定（同路径/同身份→UNBOUND，有候选不匹配→UNKNOWN，无候选时当前解析只作候选事实）；修复后绝对路径/不同名称入口在启动前拒绝（0 启动、无 marker）。
- **问题二（恢复转移历史对象）**：新保存与历史恢复分成两个入口；recover_program_bindings 只采纳保存候选（路径存在+身份可读+路径未变+候选 identity/birth 一致），写回前复核 + id/version/status/chain_digest 条件写入；无候选/不可验证/多冲突零写入保持未解决；当前 PATH 只作审计候选。修复后恢复绑定 A（source=saved_candidate_verified），绝不绑 B，恢复前后 A 都受保护。
- **问题三（显式路径身份不可读误放行）**：_path_core 对 target_observed=None 不再判 UNRELATED（目标不存在→path_limit_target_unreadable，存在但身份不可读→path_limit_identity_unavailable，均 UNKNOWN）；候选不存在仍可靠无关；修复后读硬链接在正文/摘要读取前拒绝（0 读取）。
- **错误契约测试修订**：H11 四处“名称不同/当前解析到别处/身份不可读=UNRELATED”、H11 独立验收“不同入口名放行”、H5/H7/H8 引擎级“名称差异 ALLOW”、H11 恢复“无候选从当前 PATH 绑定”均保留原输入按契约改期望；新增可靠无关邻例（候选不存在/操作范围外/已绑定不同对象/前缀外/已绑定入口解析到可核验另一对象）；未删用例、未 skip/xfail、未放宽断言。
- **验证**：基线 503df11a 独立验收 H12 6 红→最终 27 passed（H12 8 + H11 19，0 skip）；Lead 复现探针基线 3/3 失败→修复后 3/3 通过（0 启动/0 读取；恢复采纳 A 不采纳 B）；H12 新增 97 项全绿；邻近 H11+H4-H10 核心 260 项全绿；宽回归 75 文件 1113 项：1112 passed、1 项在基线与修复后都以同一 Windows 环境原因失败、0 skipped；docs 一致性通过（95 里程碑）；agent.eval.run 与基线输出逐字节相同。
- **边界**：execute 入口在 assessment 前采集 launch facts（程序内容摘要，H5/H7 既有设计），execute 验收口径为 0 启动 + 0 正文读取；审批重放网关未透传 assessment，权威判定在审批执行器入口 authorize_started；无保存候选的历史未解决绑定不做模型侧语义恢复（保持未解决零写入）；候选只有 path 且被换成另一对象时无法区分（不猜内容/mtime/名称）；真实 file_id 复用/身份读取失败用提供器边界注入（模拟）；真实回收站/安装版/真实模型/完整矩阵未验证。最终代码 SHA 245f76aa（生产代码 e4e478b4；4594358f→0a7a430b→245f76aa 仅验收测试平台修正与证据）的定向 CI：40122111129（py311）success、40122291315（py312）success、40122468968（Windows）success（同一 SHA；首轮因测试平台假设失败，修测试后重跑，生产代码未改）。

<a id="ev-p88"></a>

### P88 — R9-H13 审批与授权统一补修（2026-10-25）

- **Status：** completed（实现/真实流程回归/定向 CI 完成；完整 CI 未新增，历史累计 2/2 已用尽；安装版未复验）
- **基线**：r9h12/main e68fb9b7（生产代码 e4e478b4）；修复分支 r9h13/main（工作流 r9h13/a-e）；契约 docs/r9h13-contract.md；报告 docs/r9h13-report.md；根因 docs/r9h13-root-causes.md。
- **H12 交付记录更正**：三个绿色定向运行 40122111129 / 40122291315 / 40122468968 实际对应提交 245f76aac153bc621e86559173b0519c6562def1（生产代码 e4e478b4），而不是 4594358f；产品实现提交、最终测试提交与文档证据提交分开记录。
- **共享契约**：冻结 12 类共享事实的唯一含义与生产者/验证者/消费者（要求 id/version/status/chain；动作-对象配对；用户指定路径；最终执行路径；身份比较路径；对象身份/生命周期；读取前内容与摘要；拟写入内容与摘要；影响集合与完整性；当前模式；委派范围与撤销；审批期限/确认阶段/单次执行）；所有真实入口只构造 Effect 并调用统一授权入口，读取先于内容，逐动作逐对象核对影响，确认次数由后端按真实影响对象决定，身份/读取前内容/拟写入内容分离，操作目标与比较路径分离，恢复只使用保存事实，子范围逐动作逐对象，模式变化按当前规则。
- **A1-A3（要求继承/恢复/去重）**：amend 只对本次新增对象建绑定，继承条目原样保留（含未解决事实/候选/来源）；恢复只采纳带保存时 identity/birth 事实且当前观测一致的候选，缺字段零写入、保持未解决并提示澄清；去重键含绑定对象/身份/生命周期/来源，精确解除只移除指定对象，多命中歧义时保留限制并标 unresolved。
- **B1-B3（对象判定过严）**：未绑定 program_name 读取限制不再拒绝普通文件读取（新注册 basis program_concept_file_read_out_of_scope；执行/写/入口名/显式路径限制仍失败关闭；未识别程序本体按路径读取的残留边界如实列明）；路径限制保存 identity/birth/exists/observed_at/source，限制路径消失后可靠无关继续、旧硬链接仍保护；同名入口解析到独立对象按对象事实继续、绑定路径替换仍 INVALID。
- **C1-C2（读取先于内容）**：RunProgramTool/附件写回在正文/摘要/shebang/补丁/重新核验前先核读取权限；拒绝时读取 0 次、程序 0 启动、文件不变；写批准不解除读取禁止。
- **D1-D3（内容与影响）**：删除 path/size/mtime 摘要缓存，每次读真实内容重算（同大小同 mtime 改写被拒、未变化正常执行）；参数脚本按解释器 argv 语义识别并入绑定，有界采集超限显式不完整并拒绝按完整方案执行；递归删除携带真实目录子对象影响，不完整不执行。
- **E1-E3（附件/批量）**：最终真实目标参与限制/路径/审批绑定核对；身份/读取前内容/拟写入内容分离，正常写回/回收不再误判；批量整批只核共同条件、逐项使用自己的 effect/确认要求，单项失效不影响独立有效项。
- **§8 内部维护三次确认**：engine.required_confirmations 按真实对象推导（提交覆盖调用方值、重核对取 max）；模型 ALLOW 不完成内部维护；提交/批准/恢复/执行前按实际 confirmed_stage 核对；历史 1 次不能当 3 次；批量内部对象非首项命中；普通对象仍 1 次、无第四次。
- **§10 链接语义**：删除/回收链接保留用户指定目录项语义（符号链接/junction/失效链接），realpath 只用于身份与审计，不改写操作目标；审批恢复按 payload.is_link_entry/requested_path 回收目录项本身。
- **F1-F6（子智能体）**：读取也检查操作权限/撤销/有效期；内部数据与 unrestricted 不绕过子范围；复合操作逐动作逐对象核对；模型审查授权形成明确可委派子集（对象/版本/用途/边界保留），请求→授予→重试→撤销结构化状态；不足先向主智能体申请、无权限再请求用户。
- **§12 模式变化**：删除三处“仅模式字符串不同即失效”；放宽后当前规则允许的操作继续且只执行一次；收紧后不允许的停止；read_only 仍一律停止；不扩大用户禁止。
- **旧期望修订**：A1/A2/A3、B1/B2/B3、C2、§12 引起的 H11/H12/H4/H2/H6 旧断言按 H13 契约修订（保留原输入与复现证据）；新增 a/b/c/d/e/lead 六个专用测试文件；未删除失败用例、未 skip/xfail、未放宽产品断言。
- **验证**：各工作流基线红→修复绿（A 9、B 10、C 8、D 22、E 13、Lead 6 项）；最终受影响集合（48 个受测文件 / 728 项 collected）pytest exit 0；审批/附件邻近套件通过；agent.eval.run 与 H12 基线输出完全一致；docs 一致性通过（97 里程碑）。已知基线既有失败 test_r9h_content_binding::test_script_content_change_prevents_reuse（Windows 环境/非本轮引入，基线与修复后均失败）。
- **边界**：专用模型语义恢复未实现（历史缺保存身份时保持未解决，支持用户澄清路径）；B1 未识别程序本体按普通路径读取的残留边界；D2 采集有界（128 候选/8MB/64MB）未做无上限流式；文件符号链接本机无权限，POSIX CI 覆盖；执行前核对到系统调用仍有竞态；真实回收站/安装版/真实模型/完整矩阵未验证；只做受影响测试与三平台定向 CI（历史完整 CI 2/2 已用尽）。最终受 CI 验证的提交 17b9775c（r9h13/main）的三平台定向 CI：py311 run 40177769502 success、py312 run 40178148732 success（首次派发 40177772125 在队列层被并发组取消、未执行任何检查，同 SHA/同筛选重派）、Windows run 40177774774 success（同一 SHA）；其后仅有回填 CI 编号的 docs/证据提交。
