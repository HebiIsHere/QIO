# Agent B — 文档与生产代码一致性审查（第一阶段只读）

- 冻结基线：7ca389f0506fe84f60d8b94fe630a7404df64c25；分支 audit/qio-agent-guidance-phase1；日期 2026-12-19。
- 范围：用户 B1–B4 与冲突相关处，独立静态核对文本、实际实现行号、有限提交历史；不默认最新生产代码即业务正确，不扩成全项目排错。仅针对静态核对提出资料维护建议，不是实施项或生产修复结论。
- 取证方式：专门 read 工具或 git grep/log/show/blame/ls-tree 只读查询；未启动应用/服务、未运行测试/构建/CI、未安装/未调用真实模型、未改生产/现有文档、未派生子智能体。未以文件名推断内容。
- 规则关联：inventory/conflicts.jsonl 19 条（含核对一致/范围提示，非19个实现缺陷）；每条 ref 为 Agent B 稳定主题键。rule_id 主键已回填 inventory/rules.jsonl 的正式编号，rule_ids 保留全部主题关联，unmatched_issue_note 说明无单列规则的主题。
- 可复现：人工取证的行号/事实在 _work/b/conflicts.json，叙述模板在 _work/b/report-preamble.md 与 report-closing.md；运行 scripts/agent_b_build_conflicts.py --repo <冻结worktree> 由同一底稿生成紧凑 inventory/conflicts.jsonl 与本报告逐项节（stdlib、无网络；只写这两个派生交付，可选 --check-head 校验冻结 HEAD）。缺失证据字段在正文显示‘未注明’，在JSONL省略空值；未复制原文档全文、原始大日志或秘密。

## 1. 优先结论与文本/实现分类

| 结论 | Rule IDs / REF | 证据定位（详见 JSONL） | 分类、影响与边界 |
| --- | --- | --- | --- |
| 根 AGENTS 的星球聚焦 2.25 与真实相机不符 | R0006 / REF-DOC-B1-01、B1-02、B1-03 | AGENTS.md:6；frontend/src/composables/usePlanetScene.ts:39-43,818,854-862,910-915；git show 6a467e02 -- frontend/src/composables/usePlanetScene.ts；docs/status.md:536；docs/frontend-design.md:127,159；docs/superpowers/specs/2026-08-09-qio-frontend-design.md:98,167,277,310；docs/memory-planet-redesign-20261027.md:125,215,248 | **明确过时**：6a467e02（2026-09-15）diff把{planet:2.6,focus:2.25}改为{2.9,2.6}，同文件注释说明旧值裁掉球缘，status已记后撤。新值是有因的有意替换，不是拿旧文字否实现。同一focusTopic上方 docstring仍写2.25，实际用RADII.focus；rotateToTopic注释明确称2.25为旧文档值。旧spec有当时日期不能直接当现行；10月报告只证明相对其当轮基线意图，静态无法支持对原始2.25“未改”的字面说法，不据此否定当时测量。未测屏幕球半径。 |
| 环宽与透明度没有查到相反实现 | R0004、R0005 / REF-DOC-B1-04 | AGENTS.md:6；frontend/src/planet/topicData.ts:11-15；frontend/src/planet/planetShader.ts:6,14-18,21-29,48-61,75-95；usePlanetScene.ts:590-595,850-862 | **已核对一致（静态）**：环规范10/6.5/4px是整宽，LEVEL_HW=[5.0,3.25,2.0]是半宽乘2，LEVEL_A=[.62,.44,.28]；shader按uHW*uWidthScale逐层累加。320ms基准/近对齐0.6在代码可见。未来只改错误聚焦数字，勿误改环宽；未动态测亮度、动画或渲染。 |
| 根 AGENTS 的“后端pytest必须全绿/前端npm test”是通用默认集成口径，实际操作入口有明确区别 | R0013、R0014 / REF-DOC-B2-01、B2-02、B2-03 | AGENTS.md:16-21；docs/SETUP.md:346-403（360-375全量/381-383定向/397-412前端）；scripts/run_backend_suite.py:1-17,88-137,157-187；.github/workflows/ci.yml:3-20,20,37,66-68,221-232,389-412,586+；.github/workflows/targeted-verify.yml:1-17,34-35,46-62,72,303-306,395-400,459-470,680-741；scripts/targeted-verify/verify_workflow_contract.py:111-136,175-198 | 现行后端CI用run_backend_suite.py分not serial并行和serial单进程两阶段并写JUnit；直接uv run pytest（AGENTS所写）不是该唯一入口。**自动完整CI**：普通push、PR触发完整矩阵；push仅排除fix/pm-*与verify/pm-*；完整CI含install-e2e，需按发布/大改门禁。**手动定向入口**：targeted-verify仅workflow_dispatch；不给push/PR自动触发，拒无筛选的后端/前端整套；跳过项summary列SKIPPED，不含install-e2e。其头部注释已明确不全量，但inputs.targets:47还写“all=与ci.yml等价”：局部输入措辞冲突，不能把定向all当完整认证。轻改未被任何规定自动豁免；未测成本。 |
| 按轮“只做定向/未跑全量/CI”是带日期预算，不能自动成为永久规则 | R0013、R0014、R0048、R0058 / REF-DOC-B2-03 | docs/status.md:12,14,19,37,48；docs/performance/phase3b-final.md:3,137,144；docs/performance/phase4a1-data/README.md:1-22,40+；AGENTS.md:16-21 | 状态/性能报告是各自轮次及指定harness的时间点记录，不把未测写成通过或长期保证；未发现规则明文“以后小改永不跑全量”。run_backend_suite.py实际调pytest；本轮均未运行，不能报其当前红绿。 |
| 根目录历史协作文档属于特定轮次，不能直接投射为当前派单/禁令 | R0047–R0049、R0059–R0066 / REF-DOC-B3-01、B3-04 | _AGENT-COMMON.md:1-4,16-30（v0.2.1=65cdd7e）；_QIO032-SHELL-COMMON.md:1-6,10-17,27,39-83,151-169（0.3.2 shell，基线7445170d）；NEXT-TASK.md:1-15（9月15视觉语言phase4）；COORDINATION-A.md:1-29（A路分工）；引入提交dacc7cb0、21b287b9、32b544c2、98f15e96 | 都是保留的真实历史协作文件，不是伪造当前规则；但根目录无醒目的原轮次/已归档提示，AGENTS又要求先读：误导性强制可令后续误用旧权限、禁令、worktree、owner。各文件自身已列原基线/分支或任务范围，_IML另有后续合并材料引用。需保留原版并加历史头/归档索引，专用禁令不投射到后续；通用fake/mock、不泄密、TDD、迁移追加等按当前实际规则另查。未验证旧worktree/报告仍在。 |
| _IML-COMMON F1/F2仍被实现与后续契约承认；整份F1–F8不能等同现行唯一规范 | R0050、R0051、R0030 / REF-DOC-B3-02、B3-05 | _IML-COMMON.md:1-5,27-43,62-73,145-150,183-185；docs/interactive-mode-contract.md:1096-1107,1266,1275-1294；docs/interactive-markdown-layout-merge-prep.md:20,32；frontend/src/interactive/geometry.ts:21-43,62-67,102-110,280-310；frontend/src/interactive/cardLayout.ts:6-16,145-176；BoardCanvas.vue:18,111,889,1062-1092,1902-1903；__tests__/cardLayout.test.ts:2,52-74,99-135,147-149 | **仍在实现/后续明确承认**：F1正式几何唯一权威、planExpandedLayout恒等映射/displaced=[]/deprecated EXPANDED_PREVIEW_SIZE；F2 CARD_MIN180×96、CARD_MAX1600×1200、resolvePlacement/clampCardSize/placeRelative。**有意替换**：早期契约§15临时让位口径被§17.1明确取代，当前注释/测试随新语义；保留历史段不是仍在执行。合并准备和源码继续引用_IML为来源，应标注哪节仍有效。未运行测试；未逐条证F5–F8或每个旧断言。 |
| _IML F4 checked可见性已被 participation唯一事实源取代 | R0053 / REF-DOC-B3-03 | _IML-COMMON.md:90-99,107-108；backend/src/agent/interactive/models.py:27-33,291,308-322,325-343,346-376（docstring:328,364-366）；docs/QIO-Terminology.md:72-73,102,190-192 | **有意语义替换**：模型档有CHECKABLE_KINDS(text,reply)，但新显式participation优先，hidden仍除，file默认included，text/reply仅缺省legacy推导依checked；selectable_cards只用participation。42976ed9（2026-10-24）引入，02dde799（2026-12-05）/4941ad8c记后续三态/修复；新术语改称成果卡/纳入提交可佐证。不能把旧F4绝对可见性验收套当前所有卡；未审全部前后端端点、迁移存量、全量测试；不裁定新业务是否更正确。 |
| 术语“等待用户补充”仍指board_wait_for_input；最新集中提示/架构首选ask_user弹窗 | R0026、R0028 / REF-DOC-B4-01 | docs/QIO-Terminology.md:3,106,191；docs/architecture.md:1212-1242（1230,1241）；backend/src/agent/prompts.py:1464-1466,1502-1505,1633,1641,1658；backend/src/agent/interactive/board_tools.py:1716；tool_models.py:567-569,581 | 架构2026-12-12写两模式可见ask_user、整组问答/待答门禁，旧board_waiting仅兼容；集中提示:1466明确不再用旧工具，:191术语本身抽象正确；但:1504旧描述/参数仍映射，旧工具定义仍在，**不能说过旧工具已删/任何情况都不再调用**。术语:106缺首选ask_user和适用历史范围，是标准对照缺同步。未读全注册筛除/未运行模型/问题流程。 |
| architecture编号冲突，新共享图片池生命周期在细节中；status P132保留过期首检查点 | R0009、R0011、R0012 / REF-DOC-B4-02、B4-03、B4-04 | docs/architecture.md:1185,1212（两个##23）,1244-1253；docs/status.md:9-14,343-345,348-353；frontend/src/interactive/render/boardImageResourcePool.ts:9-14,23-28,389-391,451+；attachmentScheduler.ts:12-17,32-48,448-463,673-717；BoardCanvas.vue:141-150,362,410-459；git log顺序2bf38241→04a25a1c→a66a6863→93252575→d49adaef→0efb1a67→7ca389f0 | architecture旧thumbnailCache/scheduler有界缓存租约仍存在，只是新增下游共享池：boardId+accessScope+attachmentId键、64MiB/128条、300ms新鲜窗口、verify权限/版本、显式重试；旧结构未整体失效，文档仍漏新生命周期和限制。重复§23让交叉引用歧义。status:12先写“T=a66，其后仅测试文档”、未跑的R1-R3；:14后写修复轮S=a66、最终生产T=0ef。首段当时真实但已被后续取代，不能把已修/新轮混成最终；不能断言实际仍测失败或历史伪造。按status:343定义completed是主路径有测试，:12/14仍披露未全量CI/60min耐久/NSIS/真实模型、raw audit exit3/harness SQLite warning等限制，不等于长期/全路径证明。 |
| 术语标准与部分当前入口基本对齐；历史钉链接/检查器边界不能误读 | R0009、R0025、R0028、R0029 / REF-DOC-B4-05、B4-06、GEN-01 | docs/QIO-Terminology.md:3-9,23-32,43-48,114-129,145-151,203-208；docs/architecture.md:266-308,723-782,1185-1210,1212-1242；backend/src/agent/storage/migration_r29_topic_boards.py:1,39-50；board_store.py:953-1018,1080-1109；api/interactive_store.py:85-105,140；AGENTS.md:11-14；scripts/check_docs.py:118-218,332-353 | **静态有限一致**：一话题一板topic_boards/按topic解析/切换后目标归属及板上下文的文本与命名入口对得上，术语历史链接钉在8cd1dd7，不当HEAD当前行号或实时测试。未逐流程实跑切换、权限、分页；未核全量源码对应。check_docs只据源码检查状态/引用/硬编码/路径/CI命令，未执行；声明+检查工具不自动覆盖每个数值或所有旧文，本轮只读模拟不代替仓库保护，不声称门禁实际红绿。 |

## 2. 逐项证据与判断（19条；机器可读见 inventory/conflicts.jsonl）

### REF-DOC-B1-01 · 根级 AGENTS 仍把星球聚焦距离写为 2.25，生产相机实际使用 RADII.focus=2.6
- **Rule IDs**：R0006；主映射 R0006；性质 `outdated-current-guidance`；风险 high；置信度 high。
- **文本证据**：AGENTS.md；6；星球渲染……聚焦距离 2.25。
- **代码/路径证据**：frontend/src/composables/usePlanetScene.ts；39-43；注释记录原 focus=2.25 裁边，RADII={overview:5.5,planet:2.9,focus:2.6}；frontend/src/composables/usePlanetScene.ts；854,862,915；alreadyFramed、focusTopic 推近、rotateToTopic 全用 RADII.focus。
- **历史**：2026-09-15 6a467e02 同文件 diff 将 {overview:5.5,planet:2.6,focus:2.25} 改为 {5.5,2.9,2.6} 并加说明。
- **判断与边界**：明确过时根指令与生产常量冲突；不是证明生产实现错误。2.6/2.9 是有记录的留白改动，不能把旧值当验收标准。
- **建议（只读审查，不实施）**：将 AGENTS.md 的 2.25 改为引用 usePlanetScene.RADII.focus/说明2.6，并标注旧2.25；同时保留语义理由与历史。
- **限制**：仅静态核读，未启动场景或测球体屏幕半径。

### REF-DOC-B1-02 · usePlanetScene 同一函数上方 docstring 写 2.25，下方实际计算用 RADII.focus
- **Rule IDs**：R0006；主映射 R0006；性质 `stale-source-comment`；风险 medium；置信度 high。
- **文本证据**：frontend/src/composables/usePlanetScene.ts；818；聚焦话题：相机 tween 到 方向*2.25。
- **代码/路径证据**：frontend/src/composables/usePlanetScene.ts；854-862；alreadyFramed 与 beginTween 目标都是 RADII.focus；:910-915 明确说仓库文档旧值2.25已在第二阶段后撤；frontend/src/composables/usePlanetScene.ts；43；focus:2.6。
- **历史**：2026-09-15 6a467e02 后撤常量但旧行内注释未改；af2a6173 新增 rotateToTopic 注释反而准确写旧值。
- **判断与边界**：局部说明与可执行代码不一致，可误导后续 agent；行为本身使用常量。
- **建议（只读审查，不实施）**：删去函数 docstring 的数值或改 RADII.focus，不在每处复制2.25/2.6。
- **限制**：注释不是行为证据；未测试动画。

### REF-DOC-B1-03 · 当前设计规范与历史验收报告仍保留 2.25；须按文件日期和测量对象区分不能一律当现行规则
- **Rule IDs**：R0006、R0030、R0001；主映射 R0006；性质 `outdated-design-doc-and-historical-scope`；风险 medium；置信度 high。
- **文本证据**：docs/frontend-design.md；127,159；v3修订（2026-09-15）仍称保留聚焦距离2.25；docs/superpowers/specs/2026-08-09-qio-frontend-design.md；98,167,277,310；8月设计规范多处2.25; :167为任务05未改当时值；docs/memory-planet-redesign-20261027.md；125,215,248；称RADII.focus=2.25且球体/相机常量未改。
- **代码/路径证据**：frontend/src/composables/usePlanetScene.ts；43；冻结基线实际focus2.6,planet2.9。
- **历史**：2026-08-09 21951bb0 透明球+SDF+聚焦原型提交，初始设计2.25曾对应实现；2026-09-15 6a467e02 第二阶段后撤；同日status:536已记focus2.25→2.6；2026-10-27 ac0a83fd,docs/memory-planet-redesign-20261027.md 该报告为对话/输入胶囊/入口布局改版；所引‘未改’只宜读为相对其当轮基线未改，不能证明对原始2.25未改。
- **判断与边界**：旧规范部分是有日期的历史事实，不应当作当前数值；docs/frontend-design.md 的现行约束和10月报告对自身基线的字面2.25至少有过期/失实风险。10月报告相对其基线未动RADII.focus的意图可成立，但应写常量名或当时实际2.6；未复跑其像素测量，不判断其验收结论。
- **建议（只读审查，不实施）**：现行规范改为引用代码常量；历史报告保留原文但加‘历史快照’范围和取代链接，避免全文删除/篡改验收记录。
- **限制**：未读取其像素证据原始数值或运行视觉比对；只判定参数文字/历史。

### REF-DOC-B1-04 · 融合环内粗外细 10/6.5/4 是整宽，与 shader 半宽数组和透明度核对一致；没有发现此项冲突
- **Rule IDs**：R0004、R0005；主映射 R0004；性质 `checked-consistent`；风险 info；置信度 high。
- **文本证据**：AGENTS.md；6；内粗外细10/6.5/4px、透明球、SDF融合环；docs/superpowers/specs/2026-08-09-qio-frontend-design.md；88-90,98-103；恒定像素、内中外透明度.62/.44/.28、320ms/近对齐0.6x、点放大1.3。
- **代码/路径证据**：frontend/src/planet/topicData.ts；11-15；LEVEL_HW=[5.0,3.25,2.0] half-width →全宽10/6.5/4；LEVEL_A=[.62,.44,.28]；frontend/src/planet/planetShader.ts；6,14-18,21-29,48-61,75-95；MAX_TOPICS16；ringAlpha按半宽uHW*uWidthScale；三层累加；frontend/src/composables/usePlanetScene.ts；590-595,850-862；环宽在几何实际缩放补偿、320ms基准与对齐0.6x存在。
- **历史**：2026-09-15 6a467e02 同类相机值改动明确在diff；环宽半宽/透明度在其前21951bb0原型已引入。未把相机改动当作环宽变更。
- **判断与边界**：可视参数中环半宽/全宽单位容易混淆，核对为一致；状态6260/10月报告‘相机参数未改’应限定为相对各自基线。
- **建议（只读审查，不实施）**：新规范保留单位（半宽 vs 全宽）与常量定位；旧聚焦数值单独纠错，勿误改环宽。
- **限制**：仅源码+文档静态对照；未运行渲染/截图，未测FOV、实际屏幕半径或每帧环宽；不把常量存在写为动态验证通过。

### REF-DOC-B2-01 · 根级 AGENTS 写后端 uv run … pytest / 前端 npm test‘必须全绿’，未限定为集成门禁也不提实际全量入口
- **Rule IDs**：R0013、R0014；主映射 R0013；性质 `normative-scope-ambiguity-and-outdated-command`；风险 medium；置信度 medium。
- **文本证据**：AGENTS.md；16-21；改动后的验证：后端 uv run --frozen pytest（必须全绿）；前端 vue-tsc+npm test；改前端要实起应用截图；改 runtime/eval要跑离线评测。
- **代码/路径证据**：scripts/run_backend_suite.py；1-17,120-137,157-187；全量统一入口分not serial并行和serial单进程两阶段；默认workers4禁auto；两阶段都完且任一失败退出1；docs/SETUP.md；346-403；:360称全量唯一入口；:363实际命令scripts/run_backend_suite.py --workers4 --junit-dir junit；:381定向单个文件/nodeid‘不要跑全量’；:397-412前端typecheck/npm test/build；.github/workflows/ci.yml；221-232,389-412；CI实际跑run_backend_suite.py --workers4 --junit-dir junit，前端typecheck、npm test、build。
- **历史**：2026-08-09 d3fe6f31 AGENTS最初项目约定；后补条目未同步为最新全量入口；2026-09-12 c047ef0c 文档单一事实源刷新；现行AGENTS与SETUP实际命令仍未对齐。
- **判断与边界**：全量成败仍是仓库公布集成门禁；不是所有较小任务必须独立付全量成本的绝对禁令，根文字面可被读成永久/每改必全量。直接pytest与当前CI唯一入口不同（分区/worker/JUnit），至少是操作性过时。
- **建议（只读审查，不实施）**：AGENTS分‘子任务/集成候选/发布’等级，明确默认定向除非大改/发布要求；指向SETUP实际全量命令与何时跑，别将历史轮次‘只定向’写成永久规则。
- **限制**：未实际跑pytest/CI，不声称这些命令失败或某轮执行过。

### REF-DOC-B2-02 · 本地全量入口、自动完整CI与手动定向入口职责可核；定向 workflow 自己一处‘all=与ci.yml等价’措辞与真实job不符
- **Rule IDs**：R0013、R0014；主映射 R0013；性质 `mostly-consistent-with-local-doc-wording-conflict`；风险 medium；置信度 high。
- **文本证据**：.github/workflows/targeted-verify.yml；1-17,34-35,46-60；dispatch only、非push/PR、独立单项；:16-17注释说all不含ci install e2e；:47 inputs.targets描述却说all = 与ci.yml等价，谨慎使用；docs/SETUP.md；360-375,397-403；全量与定向本地入口、前端命令。
- **代码/路径证据**：.github/workflows/ci.yml；3-20,20,37,66-68,586+；push branches ** 排除!fix/pm-* !verify/pm-*；PR无分支排除；workflow_dispatch完整；含install-e2e job；.github/workflows/targeted-verify.yml；34-35,62,72,303-306,395-400,459-470,680-741；仅workflow_dispatch；有Node/Python jobs与summary，无install-e2e；无backend/vitest筛选时故意error；summary打印skipped不冒充passed；scripts/targeted-verify/verify_workflow_contract.py；111-136,175-198；契约样例：普通分支push、PR全矩阵；fix/pm-*、verify/pm-* push不跑；dispatch另系。
- **判断与边界**：实际YAML/脚本清楚区分；风险是手动入口输入说明把all说成等价，容易把定向all当完整发布证明。注释已否定install e2e；无需声称整个文档鼓励冒充。
- **建议（只读审查，不实施）**：把inputs.targets的all描述改为‘本入口所有可用单项，不含ci.yml install-e2e/特定条件’，或用独立命名；统一所有摘要为partial。
- **限制**：只读workflow和contract源码；未派发CI/未核GitHub服务器状态。

### REF-DOC-B2-03 · 按轮‘只做定向、未跑全量/CI’是带日期的临时交付口径，非永久豁免；性能证据也非通用验收规则
- **Rule IDs**：R0013、R0014、R0048、R0058；主映射 R0013；性质 `temporary-process-scope-not-permanent-norm`；风险 medium；置信度 high。
- **文本证据**：docs/status.md；12,14,19,37,48；不同日期检查点写‘未运行全量/CI’或个别‘全量/CI在冻结SHA执行一次’；并非同一普遍规则；docs/performance/phase3b-final.md；3,137,144；第三轮轻量范围完成、60分钟/大量操作等OUT_OF_SCOPE、n=3描述性样本限制；docs/performance/phase4a1-data/README.md；1-22,40+；25样本等按给定harness范围；标明内存/诊断限制。
- **代码/路径证据**：scripts/run_backend_suite.py；88-101,145-170；脚本能真正触发pytest并写JUnit，未见按审计或性能轮自动豁免标记；AGENTS.md；16-21；通用根指令仍列全量必须全绿，未附轻改豁免。
- **判断与边界**：status/性能报告是时间点记录，不能自动升级为规范；status顶层大量当日口径可被断章误读。未发现仓库规则明文‘以后小改永不跑全量’。
- **建议（只读审查，不实施）**：把必须做的定向范围与仅本轮预算写入轮次报告；根规范另明确条件触发，不把未测写成通过或长期保证。
- **限制**：未测量轻改成本、未评测某轮是否真的没跑全量；不推断任何主观故意。

### REF-DOC-B3-01 · _AGENT-COMMON 是第一轮 0.2.1 统一卡的并行协作公约；‘不跑全量/不触发CI’只属当轮授权，不可作为冻结基线通用禁令
- **Rule IDs**：R0047、R0048、R0049；主映射 R0047；性质 `historical-round-contract`；风险 medium；置信度 high。
- **文本证据**：_AGENT-COMMON.md；1-4,16-22,25-30；标题及基线v0.2.1=65cdd7e；共享契约统一卡；自有worktree TDD；子任务定向；不要跑全量/构建/cargo/CI，全量由主智能体一次；不许真实Key类推。
- **代码/路径证据**：docs/superpowers/plans/2026-10-12-unified-cards-media-preview-contract.md；1-8,18,190-196；同一轮冻结统一文字卡/持续许可/卡片内预览契约；可作为历史对应；.github/workflows/ci.yml；3-20；现行自动门禁与当轮禁令不同层面。
- **历史**：2026-10-12 dacc7cb0 _AGENT-COMMON与统一卡契约同提交引入；之后未见更新。
- **判断与边界**：文件正文自身清楚是历史轮次；危险在根目录仍无标题外的‘已归档/现行无效’醒目标记且AGENTS为AI必读，可能误投射到后续所有任务。不是当前全局规则。
- **建议（只读审查，不实施）**：移动到 docs/archive/audits/… 或加显著顶部 banner（基线/轮次/已被后续替代/当前验证看AGENTS+SETUP），保留原文不篡改。
- **限制**：未检验远程分支或该轮每个执行实际命令；只读提交与文本。

### REF-DOC-B3-02 · _IML-COMMON 的 F1/F2 几何语义仍在代码与后续契约生效，但不能据此认为整份 F4 checked 规则仍现行
- **Rule IDs**：R0050、R0051；主映射 R0050；性质 `historical-contract-partially-still-implemented`；风险 high；置信度 high。
- **文本证据**：_IML-COMMON.md；1-5,27-43,62-73,183-185；冻结轮次fix/interactive-markdown-layout-continuity，origin/main29c68b7a；F1正式几何唯一权威、F2 geometry、两侧只定向；docs/interactive-mode-contract.md；1275-1294；§17.1明确‘取代§15.1/§15.2临时槽位口径’，重申恒等planExpandedLayout、deprecated EXPANDED_PREVIEW_SIZE、卡尺寸上下限；docs/interactive-markdown-layout-merge-prep.md；20,32；历史合并准备仍列_IML-COMMON F1–F8为开工契约。
- **代码/路径证据**：frontend/src/interactive/geometry.ts；21-43,62-67,102-110,280-310；GeoRect/PlacementPolicy/CARD_MIN180x96,CARD_MAX1600x1200/resolvePlacement/clampCardSize仍在；frontend/src/interactive/cardLayout.ts；6-16,145-176；planExpandedLayout注释与实现恒等映射displaced[]；frontend/src/components/interactive/BoardCanvas.vue；18,111,889,1062-1092,1902-1903；直接引用_IML F1并resolvePlacement；显示几何正式矩形；旧收尾提交口径已消失；frontend/src/interactive/__tests__/cardLayout.test.ts；2,52-74,99-135,147-149；后续测试固定恒等、视野忽略、尺寸上下限；本轮未执行测试。
- **历史**：2026-10-15 bd2ad4dc 冻结_IML-COMMON；2026-10-15 1ea425d4 A F1/F2改cardLayout与geometry；后续有多次更新；2026-11-25 0aae9931 无限点阵画布/视口变更触及这些文件；后续可见布局并非简单无改动。
- **判断与边界**：核心F1/F2与后续取代说明一致仍有效；只读表明不能将历史契约整份强制覆盖现行代码/术语。其中F4已被后续确定性替换（见REF-DOC-B3-03）。
- **建议（只读审查，不实施）**：把_IML归为历史来源并对每条标注‘仍在实现/被取代’；当前geometry入口以契约§17.1+geometry实际导出为准，保留引用解释。
- **限制**：未逐条验证F5–F8或每个旧测试/所有交互；未运行测试。

### REF-DOC-B3-03 · _IML F4 的 CHECKABLE_KINDS=text,reply 与 checked 可见性已被 participation 唯一事实源取代
- **Rule IDs**：R0053；主映射 R0053；性质 `intentional-superseded-contract`；风险 high；置信度 high。
- **文本证据**：_IML-COMMON.md；90-99,107-108；F4写CHECKABLE_KINDS text/reply，visible_except_deleted reply=bool(checked)，新结果卡默认checked false、持续有效直到手动取消/隐藏；docs/QIO-Terminology.md；72-73,102,190-192；现行术语改称成果卡旧称结果卡；统一用参与/纳入提交与程序权限，不再把单项条件当整卡可见性唯一标准。
- **代码/路径证据**：backend/src/agent/interactive/models.py；27-33,291；MATERIAL_KINDS file; CHECKABLE_KINDS = ANNOTATION_KINDS + REPLY_KIND仍存在；backend/src/agent/interactive/models.py；308-322,325-343,346-376；_legacy_participation：file直接included；text/reply依据checked；但card_participation显式participation优先，hidden仍excluded；:328,364-366明言explicit value first,checked/hidden不再决定可见性，selectable_cards只看participation。
- **历史**：2026-10-24 42976ed9 Phase2-D引入PARTICIPATION_INCLUDED后端参与状态；早于当前_IML10月15冻结后数日；2026-12-05 02dde799 status四页修订记录三态口径与未许可文字卡用例，后续再次替换；2026-12-06 4941ad8c participation相关后续修复。
- **判断与边界**：有代码与后续文档证明‘有意语义替换’，不是当前代码偶然故障；旧规则还可作缺少participation的legacy推导口径，不能把F4当对现行所有卡片的绝对可见性验收。未审前端/所有端点实现。
- **建议（只读审查，不实施）**：_IML F4顶部加被取代指针，写参与状态/后续契约/提交快照分层；不把本轮只读的结论当实施建议改schema。
- **限制**：未核所有调用方/迁移数据与全量测试；只确认唯一模型事实源和文字记录。

### REF-DOC-B3-04 · _QIO032-SHELL-COMMON、COORDINATION-A、NEXT-TASK 均为特定轮次/分支的历史协作指令，不应直接复用为现行派单或禁令
- **Rule IDs**：R0047、R0049、R0058、R0059、R0060、R0061、R0062、R0063、R0064、R0065、R0066；主映射 R0047；性质 `historical-round-contract`；风险 medium；置信度 high。
- **文本证据**：_QIO032-SHELL-COMMON.md；1-6,10-17,27,39-83,151-169；标题0.3.2 pm-qio032-shell组，基线7445170d，具名worktree与ownership；四个切片‘不要全量…不要push’；报告写父worktree _reports；COORDINATION-A.md；1-29；A路协调回复：stores/interactive.ts分工、已提交三处、BoardCard/CardDraftHint、verify反例作者标记；末句等A完工集成六题修复；NEXT-TASK.md；1-15；2026-09-15视觉语言phase4入口，要求按任务名查 .superpowers/sdd/... BRIEF；不要git写操作；文档另有人负责；_AGENT-COMMON.md；1-4,21-22；类似子agent轮次命令应以_AGENT轮次为准。
- **代码/路径证据**：未记录该项；不补造证据。
- **历史**：2026-11-12 21b287b9 新增_QIO032-SHELL-COMMON（subject本组契约）；2026-10-09 98f15e96 新增COORDINATION-A仅针对A路；后续编辑可能未更新但仅主日志显示该提交；2026-09-20 32b544c2 NEXT-TASK为9月15视觉语言phase4子agent任务指针；2026-10-12 dacc7cb0 _AGENT-COMMON引入。
- **判断与边界**：均保留有价值历史原始版本；若agent根目录通读当成当前禁止命令会不必要停工/走错worktree/回复旧owner。对未来需保留的规则（真实模型fake、不泄密、测试分级、ownership可迁移）需搬到现行AGENTS/docs，不延续具名临时路径。
- **建议（只读审查，不实施）**：统一归档和README表（文件名/原始SHA日期/当时范围/现替代），加历史快照头；从当前指令链仅链接归档，不删原版。
- **限制**：未检查本地worktree真实存在/是否被其他脚本引用；只读文本与有限git grep。NEXT-TASK指出.superpowers历史文件未读。

### REF-DOC-B3-05 · 仍被现行源码注释/合并材料引用的历史契约需附‘哪一节仍生效’，_IML旧让位已由§17.1明确取代
- **Rule IDs**：R0030、R0050、R0051；主映射 R0030；性质 `valid-reference-with-supersession`；风险 medium；置信度 high。
- **文本证据**：docs/interactive-mode-contract.md；1096-1107,1164,1266,1275-1294；早期§15临时让位口径与§17.1取代并存；§17.1指明正式几何唯一权威/恒等映射/卡尺寸。
- **代码/路径证据**：frontend/src/interactive/__tests__/cardLayout.test.ts；1-12,52-99；测试头注明_IML F1并说明旧让位被取代，断言新恒等语义；frontend/src/components/interactive/BoardCanvas.vue；889,1062,1902-1903；当前代码说明旧只提交w/h口径消失。
- **历史**：2026-10-15 1ea425d4 F1/F2 实施；后续契约§17.1保存取代说明。
- **判断与边界**：不是文档重复=冲突；历史设计被明确取代且实现/测试跟随，此为健康替换模式；旧章节缺inline pointer仅低风险阅读摩擦。
- **建议（只读审查，不实施）**：无需改历史全文；以其为范本给_IML F4/AGENTS和其他旧设计加同样明确的取代/历史头。
- **限制**：未核全量取代章节及所有后续未读章节。

### REF-DOC-B4-01 · 术语规范仍把‘等待用户补充’对应 board_wait_for_input，当前架构/集中提示改用统一 ask_user 弹窗并明确不再用该旧路径
- **Rule IDs**：R0026、R0028；主映射 R0026；性质 `current-standards-conflict-legacy-tool-still-present`；风险 medium；置信度 high。
- **文本证据**：docs/QIO-Terminology.md；3,106,191；v1.0基线main@8cd1dd7，2026-12-12；:106‘等待用户补充……互动模式对应board_wait_for_input’；:191‘需要用户补充时以现有互动提问机制继续原提交’；docs/architecture.md；1212-1242；2026-12-12统一提问ask_user与待答门禁；:1230两模式均可见；:1241旧board_waiting只读兼容。
- **代码/路径证据**：backend/src/agent/prompts.py；1464-1466,1502-1505,1633,1641,1658；集中提示：信息不足用ask_user；提问成功只呈现弹窗；不再用board_wait_for_input；同时旧工具描述还在映射中，说明保留兼容不等于推荐；backend/src/agent/interactive/board_tools.py；1716+；仍存在name=board_wait_for_input的工具定义；backend/src/agent/interactive/tool_models.py；567-569,581；board_tools.py:1716 name = board_wait_for_input；旧board_wait_for_input参数模型还在映射；READ_ONLY_TOOLS仅board_inspect/board_read_cards（不等于完整可用注册表）。
- **历史**：2026-12-12 75424127 术语规范收录为文档入口；正文称核对基线8cd1dd7且日期同日。未独立核定8cd1dd7提交日。
- **判断与边界**：文字标准与最新集中指示/架构相衔不足；旧工具仍有兼容实现且提示描述保留，不能断言它已被彻底删除或所有场景都不再调用。术语:106遗漏主ask_user路由，:191本身较新且正确只是抽象。
- **建议（只读审查，不实施）**：按实际兼容矩阵补术语：首选统一提问ask_user弹窗/整组答复及待答门禁；兼容board_wait_for_input注明历史适用范围，不凭一处映射说仍推荐。
- **限制**：未读全部工具注册/运行时筛除逻辑、未调用模型或运行问题流程；此条仅文档/集中提示一致性。

### REF-DOC-B4-02 · architecture §23 编号重复，且新结构仅在status/性能报告详细记录，§渲染层仍列旧缓存调度而未纳入图片共享池新生命周期
- **Rule IDs**：R0009、R0011；主映射 R0009；性质 `documentation-numbering-and-lag`；风险 low；置信度 high。
- **文本证据**：docs/architecture.md；1185,1212；有两个‘## 23.’标题：多板与话题转场 / 统一提问ask_user；docs/architecture.md；1244-1253；互动板渲染层写thumbnailCache与attachmentScheduler预算/租约/inflight/abort等；列R1–R5但未写板级共享图片资源池/verify内容版本生命周期；docs/status.md；9-14；P132已详细记录板级池、verify与修复。
- **代码/路径证据**：frontend/src/interactive/render/boardImageResourcePool.ts；9-14,23-28,389-391,451+；真实新池键boardId+accessScope(不透明非token)+attachmentId；预算64MiB/128、并发2/验证2、新鲜300ms、blocked终态/显式重试；frontend/src/interactive/render/attachmentScheduler.ts；12-17,32-48,448-463,673-717；旧scheduler保留缓存但缩略图可选acquireSource借池租约、解码后释放；blocked拆分；frontend/src/components/interactive/BoardCanvas.vue；141-150,362,410-459；创建pool并向scheduler传acquireSource；不使旧结构失效，是新增共享上游。
- **历史**：2026-12-19 2bf38241,04a25a1c,a66a6863,0efb1a67,93252575 池/预览缩略图共享/后端版本/修复轮/生命周期测试相继提交；status虽写T=a66而后续有0ef生产修复见B4-03。
- **判断与边界**：architecture不是逐行穷举规范，所以省略未必是错误承诺；但用户问结构契约时单独读它只能得到旧层，且重复§23让‘见§23’歧义。应补新结构/链接状态及权威测试，不用删旧描述。
- **建议（只读审查，不实施）**：第二处改§24并更新引用；架构渲染层补共享池上游、verify/lease/tombstone/fallback及限制，引用status P132/性能报告。
- **限制**：未全库检查引用§23的和未运行新池测试；仅识别结构文档遗漏和编号实际冲突。

### REF-DOC-B4-03 · status P132保留两个同日检查点：上段称T=a66且其后仅测试文档，下段最终修复T=0ef（其后确有生产修复）；不可只摘首段当最终状态
- **Rule IDs**：R0009、R0011、R0012；主映射 R0009；性质 `stale-earlier-checkpoint-preserved`；风险 medium；置信度 high。
- **文本证据**：docs/status.md；9-14；P132 completed；:12（先出现）‘基线B=6cf…生产提交T=a66…（其后仅测试与文档）’并称R1-R5后待解决 F1/F2/F3；:14（后出现）‘修复轮R1–R5…S=a66…本轮生产修复T=0ef…；F/R修复明细’。
- **代码/路径证据**：未记录该项；不补造证据。
- **历史**：2026-12-19 a66a6863 feat(attachments) image content version；当时其后曾仅测试/文档；2026-12-19 0efb1a67 fix(board) repair Phase4A1 shared image lifecycle and content versions；使其后不止测试/文档，并替换最终生产T。
- **判断与边界**：带日期的检查点当时可真实；文件没有把旧首段标‘已被后文更新’，按自上而下阅读易把已修F1-F3当仍未完成或拿a66当最终修复版。不据此判产品仍有F1-F3缺陷或伪造历史。
- **建议（只读审查，不实施）**：整合唯一最新状态头：最终T 0ef/最终文档由最终提交记录（不预写H），旧a66检查点标‘初次验收，后被R1–R5修复轮取代’；引用回归摘要/修复轮报告。
- **限制**：只静态看status/git；未重跑其性能/回归验证，不断言最终测试全绿。

### REF-DOC-B4-04 · P132标completed但明确未跑全量CI/长期耐久；按status自己的completed定义不等于全路径生产认证
- **Rule IDs**：R0011、R0013、R0014；主映射 R0011；性质 `limited-status-not-contradiction`；风险 info；置信度 high。
- **文本证据**：docs/status.md；12,14,339-353；completed定义实现+主路径自动化后续可依赖；partial是主路径可用但有已知限制；P132写未全量CI/60分钟耐久/NSIS真实模型；最新修复轮留raw audit exit3与harness setup SQLite warning限制。
- **代码/路径证据**：backend/src/agent/api/server.py；2296-2332；verify为同一授权流程后的JSON确认/version字段；不构成端到端耐久证明；frontend/src/interactive/render/boardImageResourcePool.ts；12-14,23-28；源码存在缓存/终态block规则，不证明长期无泄漏或全路径。
- **历史**：2026-12-19 0efb1a67 最终修复与新增大量单测；status明确未跑全量/CI。
- **判断与边界**：按文档定义‘主路径有测试’可支持completed表述；长耐久/未覆盖后端raw证据是已披露残余，不是被自动证明通过。用户/Agent不得据此声称全量绿或生产全路径无问题。
- **建议（只读审查，不实施）**：引用时保留验证口径与残余清单；若产品定义要求全量才complete，应改status定义或P132措辞，二者取其一不自相矛盾升级。
- **限制**：无法独立验证测试数量/通过率/真机截图；本审查也不运行它们。

### REF-DOC-B4-05 · 一话题一板、模式命名与记忆/知识/实体域在现行术语/架构与命名代码入口大体对齐；未据此声称全运行时已独立验证
- **Rule IDs**：R0009、R0025、R0028；主映射 R0009；性质 `checked-aligned-limited`；风险 info；置信度 medium。
- **文本证据**：docs/QIO-Terminology.md；7,23-32,43-48,114-129,145-151；术语不替代架构/状态；对话模式/互动模式、互动板、当前话题/讨论位置/讨论片段、记忆域/知识域/实体域；切换标准三步回答依据。
- **代码/路径证据**：docs/architecture.md；266-308,723-782,1185-1210,1212-1242；结构与日期：Planet浏览、主模型话题判断/申请/phase、一话题一板、ask_user；:1190明确topic_boards一话题一板；backend/src/agent/storage/migration_r29_topic_boards.py；1,39-50；migration85建topic_boards,topic_id PK,board_id索引；只建对象不回填；backend/src/agent/interactive/board_store.py；953-1018,1080-1109；确定性id/INSERT OR IGNORE后重查、按topic_id/board_id互相查找绑定存在；backend/src/agent/api/interactive_store.py；85-105,140；topicId不一致409 board_topic_mismatch；按topic解析板路由。
- **历史**：2026-12-19 0efb1a67 最新改池不改术语结构；2026-09-20 32b544c2 部分旧docs仍为历史快照，不作为术语替代。
- **判断与边界**：所核术语与公开入口相符；术语本轮没发现根本性代号冲突。未逐流程实跑切换、计划/执行、分页、全部读卡权限，不把对齐写成功能证明。
- **建议（只读审查，不实施）**：继续以术语为命名、architecture为结构/status为日期状态；发现实现差异按status要求记录并实测，不凭文档宣称运行时保证。
- **限制**：标题/入口/若干实现锚点静态核对；未独立核每工具名字/所有前端部件/实际全流程、记忆/知识存储类。

### REF-DOC-B4-06 · QIO-Terminology 的源码核对链接钉在自报历史基线 8cd1dd7 而非冻结HEAD；是历史出处定位，不应误当当前链接死链或用旧行号定位当前
- **Rule IDs**：R0029、R0025；主映射 R0029；性质 `checked-scope-intrinsic`；风险 info；置信度 high。
- **文本证据**：docs/QIO-Terminology.md；3-9,203-208；版本1.0核对基线main@8cd1dd7；源码核对用blob/8cd1dd7链；明确只命名/对照，完成标准仍需运行产品验证。
- **代码/路径证据**：frontend/src/components/interactive/v2/InteractiveConversation.vue；路径存在性；术语核对链接对应路径在冻结树中存在；frontend/src/components/interactive/FileCardMaterialPanel.vue亦存在；未逐链接联网，未断言旧源GitHub可达或全部源码对应。
- **历史**：2026-12-12 75424127 术语入仓。
- **判断与边界**：有明确钉SHA范围，避免当当前行号引用；但模型可见摘要里的源代码名称不是自动读取源码，需要长期同步。未验证GitHub链接HTTP或全部对应。
- **建议（只读审查，不实施）**：引用条款同时给基线/日期；现行实现定位另用HEAD实际文件行号，必要时另起版本修订，历史出处链接保留。
- **限制**：未联网读链接/核全量203+文件，仅抽核路径、源码与条款。

### REF-DOC-GEN-01 · 仓库规定‘状态与代码冲突代码为准并立刻改文’但没有自动门禁证明2.25等过时规则已同步；本次仅模拟，不是实际仓库保护
- **Rule IDs**：R0006、R0009、R0011；主映射 R0006；性质 `governance-gap-review-process`；风险 medium；置信度 medium。
- **文本证据**：AGENTS.md；11-14；列事实来源、硬编码数字、check_docs三处里程碑;未列聚焦数值/自动同步；docs/status.md；348-353；规则写status与代码冲突代码为准并立刻修文；仅里程碑一致等由check_docs检查；:343-345 completed/active语义。
- **代码/路径证据**：scripts/check_docs.py；118-218,332-353；函数检查状态值、引用、硬编码数字、路径、命令对齐CI；没有可据本次输出证明数值常量/全部文档同步；AGENTS.md；6；仍2.25对RADII.focus2.6是可直接由源码证实的失同步实例。
- **历史**：2026-09-12 c047ef0c 文档单一事实源/一致性刷新引入；后续仍留下失同步；2026-09-15 6a467e02 生产常量变更但根AGENTS未随之更新。
- **判断与边界**：按用户要求不把文字、实现、自动化保护混同：此处有声明有检查函数但无执行门禁证据；静态冲突本身存在不等同于自动保护存在或失效。没有运行check_docs，不报告通过/失败。
- **建议（只读审查，不实施）**：人工迁移时统一根规则；如后续获准可加文档常量来源测试/派生渲染（本审查不实施、不运行）。
- **限制**：未运行check_docs或CI，不能声称其当前结果；未覆盖其全部规则。

## 3. 口径、未完成项、范围遵守

1. **计数口径**：19 条 findings，包括过时文本/注释、操作入口措辞风险、历史协作适用/有意替换、当前术语/架构/状态同步风险及核对一致/范围提示。风险粗分级：high 3、medium 11、low 1、info 4；**不是生产缺陷计数**，不是本轮修复台账。同一规则可按多证据重复关联；R0006/13/14等为A已标冲突。B2-02无A单列规则，关联既有验证规则，不擅改A清单。B3-04、B4-03的JSONL没有代码证据字段：前者仅有文本与历史对照，后者以提交历史与文本记录核准生产序列，不补造代码行号。
2. **未完成/无法判断**：未运行 pytest、vitest、vue-tsc、check_docs、workflow/release契约自测、任何测试或 CI；未启动应用/浏览器/WebGL、真实或假模型；未做像素/帧率/内存/网络实测，也未核所有历史运行报告真伪。不报告测试绿/红，不测2.6的屏幕球半径，不判10月当时验收像素测量可靠，不逐条验证F1–F8全部行为或长期无泄漏。未读大型二进制、图片、日志/依赖/锁文件全文、用户数据、_secrets、无关记录或环境密钥。大文档只按边界读取/搜索；只查争议文件必要提交历史，未全库排错。
3. **保留和解释边界**：旧2.25/历史协作原件是证据，勿删除或改写其历史日期；后续显式取代按范围处理，不凭最新代码就判旧业务错误。文档一致不是运行时保障，静态矛盾不自动证明实现有bug。登记中'完成/未全量'保留状态自己的口径，绝不写成实测通过。
4. **写入范围**：仅 docs/audits/agent-guidance-phase1/inventory/conflicts.jsonl、findings/document-code-conflicts.md、_work/b/conflicts.json、scripts/agent_b_build_conflicts.py（及工具自动创建父目录）。未修改任何生产/现有文档或git配置/对象/分支，无checkout/commit/push/PR、安装依赖、启动应用、真实模型、全量测试/构建/CI。复现脚本只写允许目录派生JSONL，无硬编码个人目录，--repo可给不同冻结worktree。
5. **交付位置**：docs/audits/agent-guidance-phase1/inventory/conflicts.jsonl；同根 findings/document-code-conflicts.md；同根 scripts/agent_b_build_conflicts.py；同根 _work/b/conflicts.json。仅含紧凑自有证据，无原始大日志/秘密/原文档全文。
