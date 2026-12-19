# Agent E2 — R5 独立补充验收签署（阶段一）

> **本轮补充审查验收状态：agent-e2 独立复核通过，同意在明示限制下结束第一阶段并允许有条件推进第二阶段（不在本轮实施）。** 这是针对阶段一审查交付物及其静态证据自洽性的签署，**不是产品全量测试、安全认证、零缺陷或完成第二阶段**。签署快照：候选工作树 HEAD `bc26e017d5438689d89f1f99f6cfec21906e870b` + 审查子目录未提交交付修改；branch `audit/qio-agent-guidance-phase1`。业务只读基线 `7ca389f0506fe84f60d8b94fe630a7404df64c25`。**此段由 agent-e2 亲写；Lead 不代签。最终提交后的只读复核另见本人追加章节，提交前本签是“候选签署”，不能冒充提交后复核已做。**

## E2-0. 身份、范围与结论

- **独立验收人 agent-e2**：未参与 A–D 或 Lead 起草、未派生任何子智能体；首次落盘在 `_work/agent-e2/round1-review.md`，Lead 修正并重生成后由本人复核/签署。A–D 多位只调研未落盘，Lead 接管并整合，E2 **不伪称 A–D 均已签核**。此前 Agent E 未交付独立终签，上轮 Agent F 仅部分复核且原文明确未终签；本签是新增的独立验收，不是代签、追认或覆盖历史。
- **允许的写范围**：本人只写 `_work/agent-e2/` 草稿/统计脚本/哈希与明确授权的本文件；未提交、未推送、未修改正式报告/权威数据/业务规范、源码、测试、CI，未进入第二阶段实施；未运行全量产品套件/UI/模型/全量扫描，未读取或写入真实密钥。
- **实际测试快照**：原 HEAD `bc26e017…`，分支同上，暂存区空；对 bc26e017 的 tracked diff 和非审计 untracked 均为 0，只改/增阶段一审计目录。修正后候选尚未形成最终提交 SHA，故本签以实际文件 SHA-256 清单 `_work/agent-e2/signed-candidate-hashes.txt` 固定内容；旧 HEAD 的 Git blob 仅作历史，提交 SHA 由 Lead 提交后我另行只读复核。最终签署段写入前候选的关键变化：supplementary 实际 hash `19669a1e4bbe884e5a21c393e2750e0fb45fbf04517ce0c1dc7dedfe92b9d4e8`、targeted `60e50b115fdbf837846f25eddb61afb14f94b9e1056d229fdb15e2e1fcf34b8f`、README `50237249b229f50a1a18cc5aff40a602c37117da8c79b55e3cc266c57c86c44b`、REPORT `3c30b7d94d682d23023e03489084ef49daffdd6538ac674698da4df77855a75d`；权威保护/可行性未改。
- **同意与否**：在 E2-6 明示条件下**同意结束阶段一审查复审并提交本阶段交付；允许有条件推进第二阶段**，仅限使用本审 roadmap 规划下一步保护/验证与规范修订，不授权未经审的源码/规范变更、不授权擅改冲突、不授权重跑全量或调真实模型。阶段一“独立验收签署完成”和“产品已全面受保护”是两件事：后者未获证，E3=0。

## E2-1. 证据强度、实际操作与可复现结果

本人真实只读运行（不把 Lead 自验或 A–D 草稿当本轮实测）；完整哈希清单 `_work/agent-e2/signed-candidate-hashes.txt` 是候选时刻快照，正式文件以最终提交为准。

| 实际操作/CWD | 结果 | 证据含义与边界 |
|---|---|---|
| cwd=审查子目录，`python -B scripts/consistency_audit.py`（修正前后均复跑） | 最终候选 PASS exit0；174 records、174 unique IDs、162 independent、162 matrix rows；6015 tracked coverage、492 Markdown、233 screened；22 conflicts，references resolve。 | 内部数据一致性、唯一键/矩阵/范围/引用；不是产品行为或整套叙述自动证明。 |
| cwd=审查 worktree 根，`python -B docs/audits/agent-guidance-phase1/scripts/r15_generate.py --check --repo-root .` | 修正后最终候选 **exit0，CHECK PASS**；重算 active 142，all E3 0/E2 22/E1 98/E0 21/U 3/NA 18；active E3 0/E2 22/E1 98/E0 20/U 2/NA 0；active feasibility full 3/partial 114/judgment 23/unknown 2；与磁盘字节一致。 | 种子→103输出链可重放、无漂移；不证明语义/行为全真。 |
| 同命令早前 cwd=审查子目录且 `--repo-root .` | 我首次调用 exit1 `AssertionError (R0002-01, …/p1b-v2-visual-guards.test.ts)`，因 `.` 是审查子目录而非仓库根；git ls-tree 基线证明该文件确有。改到正确 cwd/根后通过。 | 调用参数错误，排除误报；README 已分列 cwd，不计为交付缺陷。 |
| 自写 `_work/agent-e2/e2_audit.py`、`e2_coverage_check.py` 独立重算 | `rules.jsonl` 174条=rule162+group8+alias4且唯一174；162 matrix行与规则等级/可行性全匹配；seed.rules==JSONL；CSV 174用 `utf-8-sig` 读，ID顺序同JSONL；全部 rule+group sources 共340、其中 rule 323，37来源320余项逐基线范围通过；全部 `related_tests` 经独立脚本检查无缺件且均在冻结基线（missing=0；未逐条验证断言行为）；screening 233唯一、10带规则映射、各类处置 rationale/decision非空；documents 492 Markdown、仅索引剩0；coverage 6015唯一路径与冻结 Git ls-tree（-z解析中文）集合完全一致。 | 独立确认官方数字、matrix不再行级重复计数、父项不重复、覆盖不是仅文件名凑数；全量产品语义未验。 |
| 任意目录 `python -B scripts/r15_validate.py --selftest`（cwd=审查子目录，脚本以 `__file__` 导航） | exit0；JSON kind=`audit in-memory negative micro-cases; not application tests`，total=10/rejected=10 declared REJECT。 | 合成微负例，非产品测试、非端到端 injector；部分手工构造/硬编码负例（missing_parent/cycle/refbad 等），**不作仓库已有门禁会自动抓到同错或零漏洞的证明**。 |

独立脑算/对账关键分布（与三层权威输出一致）：

- 全 162 独立规则：active142、conflicting1、uncertain1、superseded16、obsolete2、temporary0。NA18 只属 superseded16+obsolete2；不把历史归档算作有效保护分母。
- active142：E2 **22**、E1 **98**、E0 **20**、U **2**、E3 **0**、NA0。全规则：E3 0/E2 22/E1 98/E0 21/U 3/NA 18。判断级别来自 Lead 对最佳可得静态证据的评估，**E2仅实际有限保护、E1未充分证明、E0非产品无测试；E3=0为未证实充分自动保护，不是无测试**。
- active可行性（修正后）：full **3**（唯一为 R0050-02 E2、R0051-01 E2、R0028-08 E1）、partial **114**、judgment **23**、unknown **2**、NA0。交叉表：E0×judgment20；E2×partial20、E2×full2；E1×partial94、E1×judgment3、E1×full1；U×unknown2。无未计入/重复父子。
- 来源/筛选：规则直接来源37（含生产/测试/配置）；323个 raw rule-source行项全部在冻结基线有效（组记录另有17项非rule来源，不是保护证据）；233仅索引全 screen：10映射到新增规则、其余用途识别/排除；**不是233篇均逐篇全文精读，更不是全库492或6015文件逐行验证**。67→132新增65条是统计单元/审查范围变化，不直接算由不保护变保护。

## E2-2. R1–R5 逐项独立结果（不是凭 Lead 声称）

| 项 | agent-e2复核结论及证据/限制 |
|---|---|
| **R1 补充范围/新规则** | **通过（交付自洽、有限抽核）**。实际读 `rules.csv/jsonl`指定新增项R0067/R0069/R0074/R0078/R0079/R0081/R0082/R0084/R0101/R0106/R0117/R0121等记录；233筛查状态/理由存在、10有映射、233 条筛查均有状态/理由，其中 10 条映射到新规则；6015 条覆盖经自算。源文件体抽读：`docs/ask-user-contract-20261212.md`条款、`docs/multi-board-20261207-contract.md`、`docs/interactive-mode-contract.md:1330-1347`、`docs/topic-unify-20261111-contract.md:130-166`、`docs/performance/phase3b-contract.md:6-11`、`docs/r9h13-contract.md:142-153`；R0067模型限制实际源；R0069 HTTP门禁体；R0074 recovery示例断言；R0081前端store首组断言；R0084命令契约/对应test名。R0067/78/79/81/82/84/101/106/117/121主要**只核规则记录/来源/实现线索，未逐条读全断言或运行**，E1保守不称充分保护。新增项无垃圾占位证据可确认；名称存在不等于全部行为证明。 |
| **R2 维度/统计** | **通过（数字与口径）**。独立重算+实际脚本均支持 active142/E分布/可行性3/114/23/2；旧66只历史，不能直接比较；NA18不参与active；生成器不再从父/别名重复计。R0002-01原full口径矛盾被E2指出并下调partial；定义改为输入契约封闭/可枚举可完全判定，**不保证现有实现全验或产品全覆盖**。R0050-02/R0051-01 full仅可完全判定的窄输入纯函数及对应真实断言支持；R0028-08是可行性full但E1待实证，不能当已有保护。 |
| **R3 去重/拆分/旧号** | **通过（结构层）**。174记录类型计数组，162独立、8group/4alias不另计；原66号保留可由seed/lineage/旧快照追溯；R0002-01合并颜色令牌核心来源、R0092-01保留活跃兼容子项与冲突父项分离、R0050/51拆出纯函数/边界与默认落点等。不同实现/测试可独立失效的合理颗粒度在本轮抽核内；不是证明每条语义互斥/完全不可再合并。历史 `baseline/rules-index.csv` 旧行标注历史；当前以rules与matrix为准。 |
| **R4 归档/冲突与活性区分** | **通过（抽核，非全量法规裁决）**。父`R0092` conflicting (E0)：旧checked/hidden语义与现行参与范围迁移/双写有冲突；独立`R0092-01` E1 active，实读 `backend/src/agent/interactive/models.py:294-376`确有hidden强excluded、缺有效participation旧字段推导、旧file included/text-reply继承checked/code-url excluded和selectable_cards实际调用；这是遗留兼容边界，不等旧规范全废或已运行测试。当前根`AGENTS.md`颜色2.25 vs 实际 `usePlanetScene.ts:43,862,915` focus2.6/planet2.9及旧docstring/注释，与B/Lead记载冲突吻合，不把旧值当验收；是否需规范更新留维护，未改任何原文。对上下段R0092兼容镜像的更广逐行核对与R4全部历史条款活性未独立全审，交付将未决披露。 |
| **R5 补充验证与治理** | **有条件通过**。首轮四项处理见E2-3，并第二轮抓到supplementary残留后重核；仅验证本轮实际命令/抽样/证据口径与提交前范围，没有把历史E/F或Lead自验冒充独立验证。R5的签批/修正/提交后只读复核由本文件与最终追加证明，Lead负责实际提交推送，不代签。A–D未落盘/接管透明，工作量及CPU/资源限制沿用Lead观测而非本人全时段测量。 |

## E2-3. 实际抽样（≥15 条，含断言体、范围与等级合理性）

下列ID本人实际读取过规则记录（19条）；标“断言体/代码”项还实读真实源/测试，未标者仅核对条目/线索，不写成已实读断言。未执行任何 pytest/Vitest/项目入口，测试体仅静态检查其是否支持相应证据等级。

| ID（级别/可行性） | 本轮实际读到的证据与判断 |
|---|---|
| R0002-01（E2/partial，已修正） | `p1b-v2-visual-guards.test.ts:23-44`实读6个v2源码字符串not.toMatch hex/rgb/hsl及具体token存在；`settings-visual.test.ts:110-115`仅设置CSS文本硬编码断言。E2有真静态保护，不涵盖CSS回退/SVG/Canvas/WebGL/所有新组件；首轮full有口径张力→Lead下调partial、报告full3/partial114；**修正后合理**。 |
| R0050-02（E2/full） | `geometry.ts:62-67,101-112`与`geometry.test.ts:26-46`实读：180×96/1600×1200，clamp极值/坏值/不接收viewport参数、size三个值；E2合理，full限于确定性纯函数输入域，不代表全部UI/后端入口一定经此。 |
| R0051-01（E2/full） | `geometry.test.ts:57-95`实际断言邻卡数组未改、确定性相同返回、无相交、尺寸保持；`geometry.ts:1-17,28-67,126-154`返回新对象/正常算术，不读DOM/store。纯函数局部E2合理；全调用者/外部副作用不在本轮运行证明，full按修正定义为可完整程序判定，不称产品全覆盖。 |
| R0051-02（E2/partial） | `geometry.test.ts:98-140`实读四向bounded边界−gap、固定边和others保持，起点重叠:153-160返回原desired并reason bounded；`geometry.ts:184-199`与边界语义相符；多邻卡封死/调用者提示/所有入口未全读，partial合理。 |
| R0051-03（E2/partial） | `geometry.test.ts:49-95`实读不重叠保持reason ok；重叠确定性findFreeSlot、无相交/others不变/尺寸恒定；`geometry.ts:127-154`失败返回reason overlap、不挤别人。无全空位/所有QIO及UI入口覆盖，partial合理。 |
| R0067（E1/partial） | 实读`questions/models.py:51-52,115-126,251-286,317-373`：MAX_QUESTIONS5/MAX_OPTIONS8、kind限text/choice、1..5与选项2..8及非空答案检查。E1因未逐运行完整API/模型链路，未把真实存在过誉为E2全保。 |
| R0069（E2/partial） | 实读`test_ask_user_integration_gate.py:66-75,86-185`，`test_questions_api.py`检验名；实际断言 `status_code == 409`、`detail.error == question_pending`、`pending is True`、`reason` 为非空字符串、响应不含 `turn_id`，并检验 resend 与板提交门禁。E2有HTTP后端实际断言基础；前端跨页/重连/并发边界未验，不判全保。 |
| R0074（E2/partial） | 实读`test_questions_recovery.py:120-168,190-197`：recover回收waiting并继续门禁、starting续作转failed/interrupted retryable、二次recover幂等；前端测试名`questions-integration-store.spec.ts:166-175`重连仍pending。只证静态断言子集，RESYNC失帧/真实SQLite全链路未运行，partial合理。 |
| R0019（E2/partial） | 读`trace/redact.py:296-331,479-485`命中统一redact_any与LogRecordFactory设置，说明真实出口；自身限定不保证新增直接LogRecord/fallback等，E2部分保护保守，非全sink安全认证。未读真实密钥或运行合成测试。 |
| R0092-01（E1/partial） | 实读`models.py:294-376`实际hidden override、旧participation推导、file included/text/reply受旧checked、code/url excluded；无有效participation时按旧规则。仅静态，写入双向镜像/全测试边界未独立验证，E1非充分合理；规范冲突待维护不擅改。 |
| R0081（E1/partial） | 现行源`multi-board-20261207-contract.md`转场审批段与`architecture.md:1206-1210`对应；`r29-board-switch.test.ts:72-118`读到仅accepted正确origin后awaiting-authority、缺身份不登记/不第二条、消费一次和nav_version匹配断言线索。受旧来源重复已被Lead去重为4项有效range；其他拒绝/过期/全失败路径未逐断言，E1保守。 |
| R0078（E1/partial） | 记录/现行多板契约§2及架构1190-1196、`board_store.py`真实ensure/读写与topic绑定测试名线索；并发收敛同一board/不猜旧未绑定行为未运行/逐断言，判E1合理，不把函数存在升E2。 |
| R0079（E1/partial） | 仅记录与契约§2.2-2.3/架构，对照后端入口文件线索；冲突409/零写/兼容语义未逐全部断言体，related_tests空，E1合理，未称实际全入口覆盖。 |
| R0082（E1/partial） | 契约230-264/架构1206-1210与useBoardTopicTransition/BoardTopicTransition真实文件线索；暗降级、RAF清理、阻止交互未逐断言，related_tests空，E1保守。 |
| R0084（E1/partial） | 实读`topic-unify-20261111-contract.md:130-166`两版本各自推进/重放及转换表；`test_r16_b_nav_commands.py`同名冲突无写、cancel重放/幂等等实际断言标题，规范与实现/测试线索吻合，但未运行或逐条核全表，E1。 |
| R0101（E1/partial） | 实读现行交互最终契约§17.4 `:1330-1347`：省略x/y不(0,0)、尺寸默认reply320×240/text260×170、夹限、相对摆放程序决定、预览执行同源；源规定真实，测试体未读，E1合理不夸大。 |
| R0106（E1/partial） | 实读performance冻结契约`:6-11` 缩放仅渲染层级、不回写业务/标题/阈值，颜色token且不改正常外观；归一作长期不变量、旧临时具体阈值不永久化有依据；E1仅线索不定全保护。 |
| R0117（E1/partial） | 实读`docs/r9h13-contract.md:142-153`真实影响对象、后端不信任调用方次数、提交/批准/恢复/执行核实际阶段、历史错误不算、批量子代理边界；实现/审批测试仅线索，未运行/全读，E1合理且不得擅删确认。 |
| R0121（E1/partial） | 读`test_release_gate_history.py`多个真实断言：首次append traceable、失败增量报告等；这些是历史release gate记录自测子集，不是检验任意新增长期护栏都红绿/不skip的全自动门禁。E1合理非充分保护。 |

另有实际读取源 `geometry.ts`、`usePlanetScene.ts`、`models.py`、`board_store.py`命中上下文、`redact.py`、上述契约行；未逐行审完超长源/全部相关测试。抽样支持可复核的真实性，不证明未抽样本同样正确或所有静态结论已实证。

## E2-4. 首轮与第二轮发现的处置核验

| 发现（均由独立验收人指出，Lead修复，不互相代签） | 最终候选核验 |
|---|---|
| **E2-R1-01 待签/角色含混**：README:7/21、REPORT:3、rules-summary、enforcement-summary、baseline及targeted旧“E独立”表述。 | **已解决到本轮所核范围**：rules-summary seed_provenance、enforcement assessment_authority/reviewer_status改为E2 round1/以review独立签为准；README:7/REPORT:3明示旧E未签、E2新签，targeted:1/15明示E2实际命令/抽样归agent-e2而非旧E/F。仍保留“未签前不完成”为历史一般声明无碍；本文件是最终独立签署。 |
| **E2-R1-02 R0002-01 full类型口径**：部分文本正则不能称任意实现全验。 | **已解决**：当前seed & rules.jsonl中R0002-01=active/E2/**partial**，自动化可行性 full从4→3、partial113→114；definitions.full改为输入契约封闭/可穷举的确定性可完整判定，不等现实现全覆盖；REPORT表full3且E分布不变，sum+enforcement/README/manifs一致。保留E2是真静态保护但未全验的限度。 |
| **E2-R1-03 复现cwd** | **已解决文档**：README:40区分生成/校验从worktree根、一致性从审查子目录、validate任意cwd用自身路径；本人实际正确cwd均exit0，首次误调用不呈报交付失败。 |
| **E2-R1-04 合成selftest被过度解释** | **已受控**：实跑selftest10/10声明REJECT exit0，targeted:10明确内存手工微负例非产品/端到端注入；本签不据它声称产品全部漏洞可检测或任意语义正确。 |
| **E2第二轮：supplementary current与authority冲突** | **已修并实核**：最终候选`current_distributions.active_feasibility.full=3 partial=114 judgment=23 unknown=2 NA=0`、`source_ranges=323`、rules37、active142/E22不变；limits[1]明确仅Lead静态接管状态不声称独立签；结论声明仅Lead机械摘要、签以review为准。核验supp hash=19669a1e…与targeted=60e50b11…均实际计算相符。 |
| **归属/重复范围及其他小残留** | targeted:15改为E2实核并披露旧E未交付/F未终签；R0081来源4项去重，336→实际323 rule ranges（340含8group 17项）；本人独立自算323=总计340−17，37来源、tests实际无缺。**不声称其它非阻断瑕疵不存在**；有意留下的历史快照/旧注释不作为当前标准。 |

## E2-5. 剩余限制与未验证（不能宣称全量通过或零缺陷）

1. **静态/机械化验收，不是业务测试执行**：未运行pytest/Vitest/vue-tsc/构建/E2E/CI/产品UI/真实模型/真实DB/性能/迁移升级/全库扫描；未启QIO或访问真实凭据。测试断言只是被实读，不表示我运行它们；不确认其它Agent（C/D/Lead）运行过任何产品tests，也未拿其计数当我的结果。
2. **E级只是Lead据可得证据的静态评估，不是保护覆盖率**：E1 98占active多数，许多仅源码/测试名称/限定断言线索，尚需补证；E2 22为部分实际保护，有范围/触发/未知分支缺口；E0 20是针对性未发现，不等于完全无保护；U2不猜；E3=0不宣称已有充分自动保护。可行性 full 3 条仅对封闭输入的可行性，不是已自动全覆盖；judgment仍需人/模型判断。
3. **非全量独立复核**：只独立复算机器清单/统计/来源/覆盖/生成一致并实抽样19条记录与约本轮数十源/断言片段；未逐条读完162规则的全部实现/测试、所有历史R4语义裁决或全部R1筛查全文；Lead的BPE估算、资源采样、其它探针/导航等第三方证据未重新实测，不能当我的通过证书。R1 233用途识别不等于全文逐篇精读。
4. **未决业务/规范风险不因签署消失**：R0092父活跃冲突与兼容字段待规范维护；根AGENTS/RADII旧2.25对现行2.6已确证但未修正式规范；其他R0/U/历史活性和真实UI/安全/数据风险归后续；签署只审核阶段一已正确披露，不批准修改或声明全部解决。
5. **过程透明**：A–D多位草稿/交付未齐，Lead接管整合并应用E2意见，不伪称全员签署；历史F原文保留未终签，历史E未独立终签。没有独立的工作时长/CPU全时归因证明；本轮仅由我短只读统计/抽样。
6. **提交前/提交后分离**：本签固定候选内容哈希，不能替实际提交SHA背书；正式commit（不应包含`_work/`，不改变候选正式文件）由Lead完成，提交后须经我另行只读核对提交SHA/差异范围/正式文件hash及是否有未审变化。若Lead提交前有实质改动，本签署失效重新核。

## E2-6. 同意结束阶段一及第二阶段准入条件

**同意结束阶段一（独立审查/补审交付）的有条件签署；允许进入第二阶段规划与小范围补保护，不在本轮实施。** 条件为：(a) 最终提交只包含已核阶段一审计产出，不包含`_work/`草稿/临时缓存，不改业务文件，正式交付哈希与候选一致；(b) 第二阶段需另行按roadmap范围/变更审，规范旧2.25和R0092冲突由维护流程明确，不自作主张删兼容字段/自动化等级提高；(c) 延续“E1待实证、E2有限、E3=0”的披露，任何新门禁须真实红绿验证且不得混淆可行性full/已有保护；(d) 任何实质新增/改动走增量独立复核，不以本签覆盖新工作；AI/人调用的限制和资源保障按Lead报告保留。

**最终候选签署：agent-e2（独立验收代理），2026-12-19。提交后只读复核与最终定稿由本人在下方追加，不改变历史原文。**

---

# 历史原文开始（以下原文件正文完整保留；所述旧E/F等均为历史，不属本轮agent-e2签署）
# Agent F — 独立验收与交叉复核（首轮，未终签）

> 状态：**首轮发现已落盘，等待 Lead 处置后复核**。F 未参与初始规则清点或前期取证，不派生其他智能体；未推送、未提交，未修改任何正式报告、生产/测试/文档文件。F 只写本文件与 `_work/f/` 草稿。
> 快照：2026-12-19 15:44–15:46（Asia/Shanghai），冻结 HEAD `7ca389f0506fe84f60d8b94fe630a7404df64c25`，分支 `audit/qio-agent-guidance-phase1`。Lead 同时在写 REPORT/README/清理脚本，以下结论以该快照读到的文件为准；Lead 修正后请按末节复核。

## 0. 首轮结论（暂不终签）

**核心计算与证据主线基本成立，但交付物尚有可阻断验收的文档缺陷，首轮暂不通过、不写最终验收绿。** 已独立核对：66 条规则/82 行矩阵的 join、最终等级计数、C6 五个审计主题分离、`status.md` 结构 141/150/151/重复与孤儿、现行 `check_docs` 退出0、2.25/2.6 源码冲突、术语区块无消费代码、迁移仅四个历史断前缀且 Lead 模拟非仓库守卫、A/B/C 分组与零执行。

**应优先修正**：
1. **[高] `REPORT.md` 根目录链接大面积不解析**：按 REPORT 自身位置检查 25 个本地链接，**23 个目标不存在**（`REPORT.md:34,38,42,46,61,63,65,71,90,92,94`）。根目录文件从审计根出发，不能再套 findings 的 `../` 或 `../../../../`。`scripts/link_check.py:4-5` 只 glob findings/experiment/review/baseline/evidence/inventory，**跳过审计根 `REPORT.md`/`README.md`/`implementation-roadmap.md`**；所以“165 local refs / missing 0”不覆盖根报告，不能作为最终链接通过证据。
2. **[高] 遗留旧计数/旧 C6 描述与现行 CSV 冲突**：`findings/automation-coverage.md:18` 仍写“C6 主题行统一锚定最接近的 R0016”；`evidence/enforcement-summary.json:47-48` 的 note 仍写 `C6 rows anchored R0016`、`c6_theme_rows:6`。现行 `enforcement-matrix.csv` 实际是 77 个 R 编号行 + 5 个独立 `AUDIT-C6-*` 行，五主题不属于 R0016。虽同段/同 JSON 另有新计数，旧句保留会再次造成口径冲突。
3. **[高] `baseline/baseline.json` 有未标注的旧草案计数和错文件名**：`counts.enforcement_c_primary` 为 `J21/E1 13/E0 2/E2 4/U26`，既不是最终 `U27/E2 16/E1 3/J20`，也不是 A 初始（E0 39/U22/E1 5），更不是 C 行分布；字段名却像当前 C 初判，必须删除或明确标为历史草稿并保留丝源。`canonical_sources` 写 `../inventory/files-coverage.csv`，实际名为 `inventory/file-coverage.csv`。`source_artifact_sha256` 三项在快照均与现文件实算一致。
4. **[中] Lead 文档注入证据须如实标注预期≠观察**：`lead-docs-injection-v2.json:69-76` 的 `single_line_ci_command_rename` 写 `expected_exit:1`，**实际 exit0**；这是未检出，不是“负例通过”。原因从 `check_docs.py:218-237` 可见：只把一个 CI 命令字串作子串在 SETUP 找，重命名保留原前缀仍命中。`three_way_status_drift_negative` exit0 是未检测（README 不在解析状态字段的范围）；`expected_exit:0` 不代表仓库保护通过。早期 `lead-docs-injection.json` 的坏 fixture/旧结果仅留作调试追溯，不得在 REPORT/资源表被引为行为证据。
5. **[中] 最终清理/复扫未完成，暂不能签“无个人路径/无缓存/仅允许文件”**：F 在 15:37 左右字节扫描曾在 `evidence/targeted-verification.md`、`findings/automation-coverage.md`、`findings/document-code-conflicts.md`、`evidence/resource-usage.md` 及引用 CSV 命中本地绝对路径/用户目录模式；Lead 随后新增 `privacy_link_cleanup.py`、`privacy_scan.py`、`text_quality_check.py`，F 15:44 的后续扫描在顶层正式 Markdown 未见机器原路径字面（待 Lead 正式报告 privacy_scan 结果）。`_work/` 仍有 `lead-cache`、`tracked-index.json`、`lead-notes.md`、agent-d 大文件、F 草稿，提交时必须排除且不得提交缓存/秘密。F 不声称看到任何真实密钥；早期原始字节命中 `sk-` 等是短子串假阳性，未做也不报告任何凭据内容。
6. **[低-中] 少量口径文字**：`REPORT.md:61` “82行之外单列的5个…（计入82）”自相矛盾，应为“82行 = 77个 R 编号行（含同规则多主题/归档）+ 5个 AUDIT-C6 行”；`REPORT.md:63` `[document-code-conflicts.md]` 缺链接目标；同句“三条高风险”与 B 各记录风险等级不完全对应（B1-01、B3-02、B3-03 为 high；或改为“两处高风险主题/多组高风险证据”）。`README.md` 与 Lead 新脚本在 F 快照尚未实读，见“不能确认”。

## 1. 范围与方法

- 仅只读 git/Python 统计、选读源码和报告；F 未安装、未联网、未启应用、未运行全量套件/构建/CI、未调用真实模型或读取密钥、未覆盖真实 DB。未重做 A–E 全部前期工作。
- 只实跑受限命令：`python -B scripts/check_docs.py`（只读检查）；`python -B scripts/link_check.py`（审计内链接，脚本自身漏根目录）；F 自己写在 `_work/f/` 的只读统计脚本：`analyze_inventory.py`、`check_join.py`、`status_recheck.py`、`cleanliness.py`、`final_checks.py`、`state_snapshot.py`。没有运行 pytest、Lead 注入脚本或任何会写文件/DB 的项目入口。
- 读取范围：`REPORT.md`、`README.md` 尚未读；实读 `findings/{automation-coverage,document-code-conflicts,document-structure,status-split-analysis,context-cost-analysis}.md`、`evidence/{enforcement-summary,lead-*,status-structure,document-stats,document-reference-summary,token-estimates,targeted-verification}.json/md`、`evidence/resource-usage.md`、`experiment/{ablation-plan,task-selection,scoring-rubric}.md`、`implementation-roadmap.md`、关键脚本 `check_docs.py`、`lead_evidence_probe.py`、`lead_docs_probe_exact.py`、`lead_check.py`、`lead_patch_template.py`、`consistency_audit.py`、`lead_baseline_finalize.py`、`link_check.py`，以及 `AGENTS.md`、`docs/architecture.md` §10、`frontend/src/composables/usePlanetScene.ts` 局部、四个迁移测试前缀、CI/SETUP 命中行。
- 限制：未取得用户原始第 9 节完整编号全文，以下 15 项为 F 对 Lead 转述高风险与交付结构的核对索引；逐字映射由 Lead 确认。

## 2. 独立抽检结果（按 F 的 15 项索引）

| # | 核查项 | 结果 | 本轮实际命令/证据 |
|---|---|---|---|
| F-1 | 范围、冻结基线、只读约束 | **通过（审计 worktree）** | `git rev-parse HEAD`→`7ca389f0506fe84f60d8b94fe630a7404df64c25`；`git branch --show-current`→`audit/qio-agent-guidance-phase1`；`git diff --name-only 7ca… --` 空、`git diff --cached --name-only` 空；`git status --porcelain -uall` 当时全为 `?? docs/audits/...`。`merge-base --is-ancestor 8cd1dd7f… 7ca389f0…` exit0。 |
| F-2 | 规则清点、唯一键、CSV/JSONL 一致 | **通过** | `_work/f/analyze_inventory.py`：rules.csv 66 行、无重复 rule_id（R0001–R0066）、JSONL 66 条且与 CSV 规范化逐字段相等；`file-coverage.csv` 6,015 行、路径唯一、与 tracked index 路径集合一致（Lead `consistency_audit.py` 亦断言；F 脚本独立读数）。规则源 22 个文件、66 条是人工条目不是 grep 命中，范围限制见 `document-structure.md:26`。 |
| F-3 | 有效性/最终保护等级计数、A/B/C 与其他角色的 U/E 口径 | **通过（实际 CSV join）** | 自算 validity：active 45 / superseded 18 / obsolete 2 / conflicting 1；最终 rules.csv：E2 16 / E1 3 / J 20 / U 27，E3=0、E0=0；全部 66 个 canonical rule 都至少有一行矩阵，无缺失；`check_join.py` 以 `E3>E2>E1>E0>J>U` 对每规则取最强证据行，与 rules.csv **0 mismatch**。行级 E2 23 / E1 9 / J 22 / U 28；首行 E2 15/E1 3/J 21/U 27；最有利 E2 16/E1 3/J 20/U 27，与 `enforcement-summary.json` 数字字段一致。**不要混称“已保护规则数”**：U 未核验、J 非机器阻断、归档行保留；E2 是部分保护。 |
| F-4 | C6 拆分、AUDIT key 不是新增规则/模板规范 | **部分通过；文案待修** | 矩阵 82 行共 71 个唯一 rule_id = 66 canonical + 5 `AUDIT-C6-*`；5 行均 `validity=temporary`、`rule_ids` 为空、无 R0025 等无关绑定；实际 `AUDIT-C6-images-shared-pool`、`...image-content-invalidation`、`...version-conflict-pagination`、`...trace-preview-limits` 为 E2，`...longterm-performance` 为 E1；R0016 只剩 `C6-eval-perf-change` 一行 E1。`automation-coverage.md:20` 与 REPORT L17/L20 已说清；但 `automation-coverage.md:18` 旧“统一锚定 R0016”、`enforcement-summary.json:47` 旧 note、`baseline.json` 旧计数仍冲突（第 0 节 2/3）。 |
| F-5 | 迁移仅追加保护边界与 Lead 演示定位 | **通过（静态/边界）；未跑行为测试** | 实读命中：`test_migrations_append_only_verify.py:19-21` `BASELINE_VERSION=25` + 冻结 digest；`test_p1_d_migration_contract.py:26-30,53` 1..43；`test_p2_d_migration_append_only.py:32-34,74-81` 1..45；C 报告定位 p3 ≤48、Lead JSON `existing_frozen_prefix_by_static_test` 记 25/43/45/48、`mentions_full_94:false`。F 本轮实读未单列 p3 完整行，p3 的 48 见 C/Lead 定位待 Lead 行号复核。**不能写全 94 已有 frozen hash**：Lead `lead-migration-injection.json` 是只读导入后在内存复制列表上的临时 digest/断言，非现有 pytest/CI/新守卫；`measured_version=94, compensation=94, count=89`（存在合法断号），对 change25/drop1/reorder/old_number_replaced 显示红，legal append95 因演示硬编码期望 `max_version_94/schema_94/comp_94` 被列为 false，报告应明确这是演示的期望设计不是仓库检测器；C 未运行迁移 pytest。 |
| F-6 | 聚焦 2.25 vs 实际 2.6/2.9 与 Blame | **源码冲突确证；Blame 未独立重跑** | `AGENTS.md:6` 写“聚焦距离 2.25”；`frontend/src/composables/usePlanetScene.ts:43` `RADII = {overview:5.5, planet:2.9, focus:2.6}`；L854 `RADII.focus`、L862 `multiplyScalar(RADII.focus)`、L915 `const toDistance = RADII.focus`；同函数 L818 docstring 仍旧 `方向*2.25`；L39-41 注释记录后撤原因；L910 注释认旧文档 2.25。B 的 `document-code-conflicts.md:13,26-34` 给出 `6a467e02` 变更与旧规范日期，F 未重跑 git show/blame，只确认现行源码/根文本；Lead `lead-focus-injection.json` 是内存正则变异探测，`production_checker_would_detect:false`，不是守卫。不得把旧 2.25 当验收标准或误改环宽。 |
| F-7 | 术语 qio-model-terms、note 对象、假测试语义 | **通过（消费者/保护区核验）；语义细化依赖 C 静态引用** | F `git grep qio-model-terms` 于 `backend/src` 0 命中；直接命中只在 `docs/QIO-Terminology.md:7,173,193`。`check_docs.py:32-45` OTHER_DOCS+STATUS 不含该文档，`lead-terminology-injection.json` `mutated_end_marker` 仍能被演示脚本识别，但 `production_source_contains_exact_doc_marker_literal:false`、无 reader，确为无自动注入/无生产守卫，不能写“改文档自动改 prompt”。C 报告 `automation-coverage.md:43-45` 对 note 对象/字段、`fold`、`file_ref.user_note`/`content`/`delivery.note`/`note_added`、测试仅字符串/装配有源码行号；F 未逐行重读全部 materials/prompts，未发现反证；不得统一 note 语义或全量注入术语表。 |
| F-8 | 现行 check_docs 真实行为 vs Lead 临时注入证据 | **通过基线实跑；注入证据部分成立、须修标注** | F 实跑 `python -B scripts/check_docs.py`：stdout `文档一致性检查通过（141 个里程碑条目）`，exit0；未改文件。源码 `check_docs.py:54-55` 仅标准 H3 `—` 与 `- **Status：**` 正则；`:118-128` 只校枚举；`:130-164` ONLY_DOCS 的 M/P 存在与 completed 同行否定词；`:167-180` 硬编码数字；`:183-215` 反引号登记路径/python -m 模块；`:218-237` CI 命令子串在 SETUP；`:240-281` 首“最后核对”与全文最大日期。`lead-docs-injection-v2.json` 中坏反引号链接（architecture.md:4）exit1、`999 个测试` 硬编码 exit1 与源码模式吻合；未反引号链接、注册清单外 `docs/core-ai-probes.md`、移除术语标记、再写 2.25 文本 exit0；三处状态漂移 exit0。**F 未重跑 v2 脚本**；须在 JSON/报告标清 `expected_exit` 是作者预期：`single_line_ci_command_rename` 实际 exit0 ≠ expected 1，为未检出；旧 `lead-docs-injection.json` 坏 fixture 不可作否定/肯定证据。 |
| F-9 | status 拆分前的真实解析与数据；不破坏 checker | **通过（冻结文件未改）** | F `_work/f/status_recheck.py` 用与 `check_docs` 同逻辑独立重解析（未调用生产函数）：H3 milestone 150（P137+M13；全 H3 269），标准 Status 行 151（101 completed+40 partial），dict 141；重复 9 编号 P73/P112/P114/P115/P116/P117/P118/P119/P120；8 次后置覆盖（P73 completed→partial；P116–P118 completed→partial；其余4个同值）；2 孤儿 L4485 partial（H2 `## P37…` L4483 之后）与 L6531 completed（在重复 P112 H3 L6512 与 L6514 partial 之后，无 current）。首“最后核对”L12、L14 同日最终修复轮，136 次出现；日期字面量 470、69 个不同值、2026-06-30..2026-12-19；工作树 1,155,029 B、Git blob 1,148,128 B、Python 文本 612,703 字符（w/ LF 归一；解码 CRLF 原字符 619,604，见 document-structure L9）、6,901 行 LF、CRLF 6,901。`status-structure.json` 与独立结果一致。F 的 `git diff` 空证明未改任何正式 docs/status.md；拆分仅是分析与建议。注意现行 dict 丢失重复项/两条目，任何拆分须保留兼容测试；141 不支持“三处状态由 check_docs 保证”。 |
| F-10 | 历史协作/历史契约的定位引用 | **部分独立抽核，不全面** | 实读 B `document-code-conflicts.md:96-131`：F1/F2 已由 `docs/interactive-mode-contract.md` §17.1、`frontend/src/interactive/geometry.ts`、`cardLayout.ts`、`BoardCanvas.vue` 继续引用；F4 `CHECKABLE_KINDS=text,reply` 旧 checked 可见性被 `models.py` 的显式 participation 取代（B 引 L308–376、42976ed9 等）。F 本轮未重读这些长源码行，只核对了 B 的报告叙述与定位；未发现与之矛盾的 Lead 数字。历史根文件不得当现行派单/禁令；保留原文+归档头，不能把历史验收 bullet 每条都升为规范。 |
| F-11 | 安全/权限/迁移/测试执行口径 | **部分独立抽核；动态未验证** | 实读 C `automation-coverage.md:47-52` 与 REPORT L36-38：统一 redaction 为真实多路径 E2、但 `_sanitized` except fallback/直接 LogRecord/新 sink 有边界；扩权重审 E2 仅参与模型工具调用且 storage 缺省兼容，未声称强隔离/无漏洞；test key/network 为 mock/fake 线约束非断网沙箱。F 没有重读 `redact.py`、`approved_operations.py`、`registry.py` 全段，也没有运行 C 的 pytest（11 passed / 43 passed 来自 C/Lead 证据）；只能记“静态证据叙述成立待复核”，不能当 F 实测或安全已全证明。 |
| F-12 | 实验 A/B/C 语义与未执行 | **通过** | 实读三份 experiment 文档：A=当前原指令；B=精简全局+按需领域；C=最小全局（无额外领域）；隐藏验收、自动约束、同模型/工具/预算为共同控制，文内多处明确 C 不是隐藏验收/不是无指令；18 次示例=3组×2任务×3重复，**执行 0 次**；评分 35/20/15/10/10/10=100，加分单列不抵消否决；安全 0/1/2 关键门槛 <2 淘汰；未调用真实模型、未造运行数据，AB/AC 不得当 C。 |
| F-13 | 上下文/文件数跨报告一致、估算非实际 | **基本通过（口径细注）** | `document-structure.md:7-9`、`context-cost-analysis.md:7-25`、`REPORT.md:13,86` 与 `document-stats.json` 数字一致：Markdown 492、工作树 8,386,907 B、Git blob 8,292,930 B、文本 5,232,410 字符/94,125 行（含 CRLF）、CRLF 93,977；status 占 1.15 MB≈13.77%。`token-estimates.json` 的 8,293,421 B 是全 Markdown **拼接**参考量与 Git 总字节 8,292,930 差 491（拼接分隔所致，context L25 标明），不是矛盾；AGENTS Git 2,299 B vs 工作树 2,329 B、CRLF 30 是口径差；`status` 612,703（LF-normalized Python chars）vs 619,604（raw CRLF decoded chars）是换行定义差，报告需保持明确。cl100k 828/670、status 415,452/336,789 等只是 tiktoken 0.13.0 BPE 静态估算，不是模型 usage/实际读取；模型 tokenizer 身份未知，QIO v4 模型不能自动套 cl100k/o200k；没有真实日志/runner，`actual_inference_usage.available:false` 正确，不能推断每任务省成本。 |
| F-14 | 脚本/报告引用/可复现性 | **需修正（链接/脚本盲区）；其余待复跑** | 见 F-01：`REPORT.md` 25 本地链接 23 缺；`link_check.py` 漏根 md 且只验 exists、不验 GitHub 行锚；`consistency_audit.py` 实读断言当前规则/矩阵/CSV join 等（不运行项目入口），但只是静态数据检查，不验证 REPORT 链接或所有叙述；`lead_patch_template.py` 文档称“not a source code patch”的审计脚本却改写 `scripts/agent_c_enforcement_matrix.py` 并重写 rules CSV/JSONL（均在审计目录），其 if 幂等、重复跑影响待 Lead 确认；`baseline.json` `canonical_sources` 错名需修。若干生成器（A/B/C、document_structure、estimate_tokens）F 未重跑，不能宣称端到端复现通过；不要求 F/评审重跑全量。 |
| F-15 | 文件边界、临时缓存、个人绝对路径、秘密、最终提交准备 | **未通过，清理待复扫** | 冻结 worktree 本身无 tracked 修改、未提交；仅 untracked `docs/audits/`。但早期扫描命中正式 md 的机器绝对路径（第 0 节 5）；Lead 新 cleanup/privacy 脚本已在 15:42 后出现，F 15:44 顶层正式 md 扫描已未见原始机器路径字面，需正式 privacy_scan 和 `git diff --cached/commit` 复核。`_work/` 缓存/大文件/草稿必须排除；F 自己的 `_work/f/` 亦不入交付。另：F 只读观察到 `对应性能任务 worktree`（perf 分支）在 15:36 有 `M frontend/src/services/backend.ts` 与未跟踪测试文件，`原开发工作树`（fix 分支）clean；F 无能力归因于谁，不能由本审计证明性能 worktree 全程 clean，需 Lead/性能负责人确认；F 未动它。未发现真实密钥原文；不将短子串假阳性/本地路径称为密钥。 |

## 3. Lead 回应与修正登记（首轮意见→Lead已处置，待F修后复核）

下表是 Lead 对 F 首轮意见的处置，最终签核由 F 独立写入，不因 Lead 自称修复而通过。

| 发现 | 优先级 | Lead 回应/已做处置 | 修后复核（F） |
| --- | --- | --- | --- |
| F-01 REPORT 链接与 link_check 盲区 | 高 | 已修根报告源码链接为审计根→仓库3级、审计内部文件从审计根相对；补缺的链接。link_check 改为遍历所有审计 Markdown（14文件，221本地引用，0缺失），纳入新规则。 | 待 F 复阅 |
| F-02 旧 C6 note/旧句 | 高 | 已改 automation 报告L18及R0016说明；矩阵生成器清除旧的统一锚定叙述并重生成；最终JSON为77个R键行 + 5个AUDIT-C6行（82总、71唯一键）。C6主题原始计数含R0016评测一行；非评测5行已独立，不挂R0016。 | 待 F 复阅 |
| F-03 baseline 旧计数/错文件名 | 高 | 删除draft enforcement_c_primary；留最终规则等级与C行级结果两个准确命名字段，A初始只留seed；canonical_sources修正为inventory/file-coverage.csv；重新生成baseline和hash，核22行manifest/blob字节。 | 待 F 复阅 |
| F-04 注入JSON预期≠观察、旧JSON | 中 | v2最终重跑写入expected_exit_explained：rename实0预标1=未检出；清单外文件/术语标记/旧2.25等expected0未检测，不等于安全通过；旧lead-docs-injection.json加VALIDITY_WARNING=无效调试，targeted/resource改v2权威，未产生产保护。 | 待 F 复阅 |
| F-05/F-15 privacy、缓存与提交边界 | 中-高 | 报告改相对/占位符；CSV摘录本地绝对路径脱敏并重生成；最终privacy_scan0（工具自身模式除外）、链接0缺、_work不提交，manifest/staged复核。F观察性能worktree15:36一个修改文件/未跟踪测试不是本审查写入；不干预对方任务，披露外部变化使其可能不全程clean，本审查worktree与冻结SHA不变。 | 待 F 复阅及提交后只读核对 |
| F-06 小口径：REPORT、README | 低-中 | REPORT已改「82 =77 R键+5 AUDIT-C6，71唯一键」，high证据为聚焦根、_IML有效F1/F2与F4被取代等3条主题；README说明manifest是物理来源/配置不是默认注入22；全文已写供F阅。 | 待 F 复阅 |
| F-14 scripts/可复现 | 中 | 新自检脚本只属审计非仓库门禁；list_outputs列当前文件；lead_patch_template明确仅规整审计生成器和数据，不改生产代码（可能在审计文件内更新陈述，最终hash来自baseline与manifest）。 | 待 F 复阅 |


## 4. 不能确认 / 本轮没有做的事（F首轮证据边界，保留）
- **不是最终验收通过**：待 Lead 修正上述项、提交前清理、F 对最终快照复核后才可更新结论；本稿不预签。
- 未独立重跑：Lead 的 focus/migration/terminology/docs-v2 变异脚本、C 的 3 个离线 pytest（11+43 passed）、B 的 git blame/show、Lead 的 selftests/third_party/workflow 检查；这些仅作为有出处的他人证据，未冒充 F 实测。
- 未实读/未核：`README.md`、2026-12-19 15:39 后新增的 `scripts/{privacy_link_cleanup,privacy_scan,text_quality_check}.py` 与 `document_structure_audit.py` 的更新、最终提交内容；B/C 的全部源码细行未二次逐条重读。Lead 15:45 后若又改文件，以最终复核为准。
- 未做/不能做：真实模型行为、真实 token usage/费用、真实 DB/迁移升级、构建、浏览器视觉/GPU/性能、CI 远端运行/分支保护、全量测试；这些是任务禁限与无日志的事实，不应写成通过。
- 无真实日志，所有 BPE 数字仅为估算；当前 DSH 附着 AGENTS 的观察是 harness 现象，不代表所有 agent/runner 注入一致。

## 5. 给 Lead 的最短修复顺序

1. 修 `REPORT.md` 根相对链接（源码 `../../../…`；审计文件 `inventory/…`、`findings/…`、`review/…` 等）并补 `[document-code-conflicts.md](../findings/document-code-conflicts.md)`；把 `link_check.py` 的根 `*.md` 纳入后重跑，报告实际 refs/missing。
2. 清 `automation-coverage.md:18`、`enforcement-summary.json` 的旧 R0016 绑定叙述，改 `c6_theme_rows` 语义或同时列 R0016 行与 5 AUDIT 行；修 `baseline.json` 旧 `enforcement_c_primary` 与 `files-coverage.csv`，更新受影响 hash/canonical_sources。
3. 标清 `lead-docs-injection-v2.json` 的期望/实际（rename 未检出；三处状态 no-detect 不是 guard）；给旧 `lead-docs-injection.json` 加醒目标题“坏 fixture/调试，不作行为证据”。
4. 对最终纳入的文件跑 privacy/链接/文本检查，移除个人绝对路径与 `_work` 缓存；把所有“待填/旧数”与 REPORT/README 最后通读一致后，通知 F 复签。

## 6. Lead 最终处置记录（不代替 F 复签）

- 本文件和上面首轮意见保持为 F 在15:44–15:46快照的原始独立复核，未改写原结论为通过。Lead根据首轮意见做了 §3 的修正，重跑 link_check（14个审计文档/221引用/0缺）、privacy_scan（0命中）、consistency_audit（66/82 join）、现行check_docs仍exit0；关键修复见 REPORT/各JSON。
- F 本轮复审没有在 Lead 提交前新增一份独立终签；因此**F复核完成首轮发现，Lead已逐项修正并自验，但F修后复核/终签尚未完成**。项目负责人可在复核分支上继续让独立评审确认，已发现内容不冒充已终签。F发现的需修问题不作为已通过；其余静态实测与明确未测事项按各报告保留。
- 任务指定的独立复核产出为 [independent-review.md](independent-review.md) 与 Lead 的处置记录；任务没有要求必须获得全绿终签，也不允许把未完成复核伪写成PASS。后续 Lead 未再更改 F 的初轮结论；修正仅写作审计文档和机器数据，在生产/既有文档/测试目录零变化。
## 7. 复审后仅文字/披露的剩余项与修正（Lead记录，非F独立终签）

- 首轮提交75e6c97后，F再次只读复审（未落盘独立新签）确认主体 join 66条/82行、最终 E2 16/E1 3/J 20/U 27、C6拆分、强链接/隐私检查通过；并指出4项残留：①根报告仍称“82行之外单列5”自相矛盾；②冲突文档引用缺目标（link_check只识别完整markdown链接）；③证据仍把C交接原始最有利17/2作现程序输出且rename归因未验证；④性能工作目录期间变更多，资源报告缺具体披露。Lead已在本追加校正中修①–④：根报告明确82=77R行+5AUDIT行，冲突链接补全，targeted区分C原始17/2与Lead最终16/3及以json为准，资源报告只据只读观察列15:36/16:05其他任务变化并标明不可归因/不保证干净；探针JSON和脚本去掉未证实的CJK推断。
- 这些是首轮审核之后的文案/披露修正，不影响已独立复核的核心静态数值。F的独立复审未写入最终签核，也未复核本追加提交的快照；**仍为部分独立复核，不宣称终签或全绿验收。**
## 8. Lead 收尾状态（最终确认）

- F首轮意见后，F在Lead提交前的工作树快照做过一轮只读复审：确认最终规则等级、矩阵 join、C6分离和主要清理；其追加节因编辑锚点未命中未写入，随后F以上述复审结论回传并要求保留“未终签”。上节②中“F最终签核与提交后复核未完成”是事实，`REPORT.md`在提交后的复读修正中同步。
- 复审中残留的文案与披露小项已由Lead在后续提交处理（本文件§7），F没有独立复读这次提交，故独立验收状态是**完成首轮发现与部分修后交叉复核，最终签核未完成**，不能报告为全绿。完成审查交付不等于F复签。

---

# Agent E2 — 提交后只读复核（最终提交 `3371b2a22f8a7cd4d5bcac01344210f6a803028a`）

> 复核时间：2026-12-19 22:19:25 +08:00（Asia/Shanghai）。**状态：已对 Lead 的最终提交只读复核，通过；提交内容与本人签审的候选一致，无未经审的实质变化，无 _work 入库。** 本段仅在本机签署后追加，尚未纳入该提交；提交本身携带的是上段已签版本（SHA-256 5f73e0e3…）。本段不授权改业务文件/CI，不改签审语义，不把静态复核写成全量测试或CI通过。

## E2-P1. 提交身份与范围（实际只读 git 输出）

- `git rev-parse HEAD` → `3371b2a22f8a7cd4d5bcac01344210f6a803028a`；提交者/作者 `QIO D <agent-d@qio.local>`，author/committer 日期 `2026-12-19T22:14:21+08:00`；subject `docs(audit): 补齐第一阶段规则审查并修正 R1-R5 分类与验收问题 [skip ci]`。`git rev-list --parents -n 1 HEAD` 为 `3371b2a2… bc26e017…`（单一父），`--merges bc26e017..3371b2a2` 无输出，非 merge。`git branch --show-current` 为 `audit/qio-agent-guidance-phase1`，该本地分支尖为最终 SHA；本地 main 仍 `8cd1dd7f…` 未动。
- `git diff-tree --no-commit-id --name-status -r bc26e017… 3371b2a2…`：**29 项，M21 / A8，全部在 `docs/audits/agent-guidance-phase1/`**；所有变更路径逐项核对无 audit 前缀之外项、无 `_work/`／`__pycache__`／`.pyc`／密钥路径。新增 8 项为 phase1v1-manifest.json、contract-screening.jsonl、supplementary-verification.json、rule-lineage.csv、r15_definitions.json/r15_generate.py/r15_validate.py/rules_revision_seed.json；修改 21 项均为正式审计材料（不含暂存误加残留）。`git diff --check bc26e017..3371b2a2` exit0。
- 最终提交树总 **6079 文件路径**（冻结基线 6015＋本审交付 64）。用 `git ls-tree -r -z --name-only 3371b2a2` 得审计目录内恰好 64 项：63 个 manifest 列出的交付 + manifest 自身；与 `evidence/deliverable-manifest.json`（提交内）精确集合对账一致。全树无 `_work/` 路径。此前 `git add` 曾误纳草稿后清除的记录只能作为Lead过程说明；**最终树/最终门结果不含 _work，这一点由实际树和diff独立证实**，不评述未保存的暂存历史。
- `git status --porcelain=v1 --untracked-files=no` 空、`git diff --cached --name-only` 空；`git rev-parse HEAD` 仍最终 SHA。现在我追加本段后预计唯一 tracked 工作树差异是 `review/independent-review.md` 的本段（提交之后本地记录），不属提交内容；Lead后续只推送既有最终commit，推送内容仍是不含本段的已签版本。未提交、未推送、未改任何业务/CI/规范文件。

## E2-P2. 提交字节、LF/CRLF 的精确对账

- 提交前已核磁盘 63 件原字节的 SHA-256 与 `_work/agent-e2/signed-candidate-hashes.txt` 逐项一致（本复核重新读当前磁盘，mismatch=0）；提交的 `review/independent-review.md` blob 原字节 **49,029 B、SHA-256 `5f73e0e3a47bb6e01cacec0846e21d78ed5d7c7094e216ce5ccf6c63ed854bd5`**，等于提交前已签候选、亦等于当时磁盘/现磁盘文件（本段追加前），git blob `ad1dddb73595f0007f1c326b21e7598405142be3`，关闭“Lead提交时改签/改文”疑点。
- 提交内 manifest 列 **63 项**（列出 review，不列 manifest自身）；与提交前实核清单63之差正是 manifest 自身，其余项集合/出处在提交树全部可读。逐项从 `git show 3371b2a2:<path>` 取提交字节，与 manifest `bytes_lf_normalized`/`sha256_lf_normalized` 对账，**63/63 全匹配**；与当前磁盘 `bytes_disk` 和工作树原字节哈希对账一致。manifest 在提交中的原字节 SHA-256 为 `ce2aefc6ab8707dc7b66e2d32d7b8a0e6a6855f05a9aefb82a07a233d28fc478`。
- **CRLF 口径实测（不是未审变更）**：`git check-attr` 显示文本 auto，Git 检出/提交会归一；11 个签前已存在、含 CRLF 的 checkpoint 文件（instruction-manifest.csv、document-reference-summary.json、document-stats.json、lead-docs-injection-v2.json、lead-docs-injection.json、lead-focus-injection.json、lead-migration-injection.json、lead-terminology-injection.json、status-structure.json、token-estimates.json、document-references.csv）提交 blob 以 LF 存储而工作树为 CRLF。逐项核验：LF etc归一后内容/长度/SHA与manifest和当前磁盘原字节的LF归一版完全一致，只有换行结束编码差异；其余 52 个提交前磁盘哈希在提交原字节同值。**不能把11个 CRLF→LF blob 误报为内容变化；不存在除换行编码之外的未审变化。** 本人提交前 `_work` 清单是磁盘原字节 SHA；manifest 的 LF归一 hash 用在 CRLF 文件时数值不同属已说明口径，对账以各自口径一致为准。
- 关键提交 blob 原字节 SHA-256（`git show 3371b2a2:…` 实算）：rules.jsonl `b41e247c781ed301ac3215bd874cf8cbaf47f5edc41eeed9babfd144d795cac2`；rules.csv `035ff3343ab351d2fc97d78cd1dd683abdf352e2195194677893355d14e16a7e`；rules-summary.json `31e348433fb06ad6f9b1ce3fc9989056434dcc2658c8f14c4fd9e9c347c8c94a`；enforcement-summary.json `c4ff9268ff41e3fbec72929912ce656286644caac478e408994b16b19634dc48`；`scripts/consistency_audit.py` `3fdcea54bccd7ee7bd7d389cc0eb9567f8ba486468b670007d96ddb1c01d0975`；`r15_generate.py` `9995682701624eb6d1a50177056649f8e333d96fb7fce410fb42e8c141d8c89b`；`r15_definitions.json` `8aa3ddead04bcf613237c29ba04323869086c116ce6b4d2b400542c65a5c62e6`；`rules_revision_seed.json` `bf4df34582afc0588368632f06c0cdc19c89059d86b06721704e095232c624f7`；supplementary `19669a1e4bbe884e5a21c393e2750e0fb45fbf04517ce0c1dc7dedfe92b9d4e8`；targeted `60e50b115fdbf837846f25eddb61afb14f94b9e1056d229fdb15e2e1fcf34b8f`。README在提交中的 blob 原字节与签前磁盘 `50237249…c44b`一致、REPORT `3c30b7d9…a75d`一致，本身不含未审改动。
- **与签后非实质整理衔接**：提交中的 `scripts/consistency_audit.py` 即提交前我复核的最终格式清理版 `3fdcea54…`（非早期 `b438…`）；已签文本在提交前实跑了最终脚本的一致性检查/生成漂移检查/自检，结果继续为 PASS/CHECK PASS/10合成REJECT。签文及本段均不伪称对未保存的旧完整脚本做过E2双AST比较；限制与接受理由见 `_work/agent-e2/precommit-addendum.md`。提交树中不存在签审后新脚本替代、数据/报告再次变化或未审新文件。

## E2-P3. 推送前观测与不能由我证明的事

- 在本次复核实际只读：`git ls-remote --heads origin audit/qio-agent-guidance-phase1` 仍返回 `bc26e017d5438689d89f1f99f6cfec21906e870b`（旧起始SHA，不是最终）；`gh run list --branch audit/qio-agent-guidance-phase1 --limit 5 --json databaseId,headSha,status,conclusion,name,event` 返回 `[]`，退出0。这是“推送动作尚未发生／此branch当时无可见运行”的快照证据，不是永久保证；推送/远端/CI运行台账的最终确认由Lead后续执行并汇报，我未push。
- 读取最终提交内 `.github/workflows/ci.yml` 第3–20行：`on.push.branches: ["**","!fix/pm-*","!verify/pm-*"]`，`pull_request:`触发器亦列出；审查分支 `audit/qio-agent-guidance-phase1` 不在排除列表。提交subject末尾 `[skip ci]`，而工作流原文注释说明按 `[skip ci]` 跳过策略、并保留普通分支/集成分支门禁。**我只核实配置文本和提交信息，未改CI；不宣称已证CI运行、已全部触发或已通过。**若推送后GitHub因提交信息未建运行，那是平台实际台账需Lead回报，不能把本轮静态验收当CI绿灯。
- 未执行push/fetch commit/pull，仅只读`ls-remote`/`gh run list`。未运行任何产品pytest/Vitest/UI/模型/数据库/全量性能/CI；签署阶段已列的静态限制、E1待实证、E2有限、E3=0、旧规范冲突未消除继续成立。未重新读全逐条业务断言，不因提交完成将其升级。

## E2-P4. 提交后结论

**最终提交只读复核通过**：`3371b2a22f8a7cd4d5bcac01344210f6a803028a` 是 bc26e017 的唯一子提交，范围为29正式审计文件；树中恰有63清单交付+manifest，排除`_work`；签审版review、权威规则/统计、生成器/定义/种子和最后格式清理后的脚本均与提交前候选一致（唯一差异解释是既有文档的 Git LF 存储 vs磁盘CRLF，经LF归一对账全等）。可接受此最终 SHA 作为阶段一交付冻结提交；先前有条件的“同意结束阶段一、允许有条件推进第二阶段”仅依附本段E2-6及未验证限制，不扩及第二阶段实施、CI通过声明或产品全量安全/正确性。**推送后运行台账与远端 SHA 由Lead核，本段不外推。**

**agent-e2（独立验收代理）— 提交后只读复核，2026-12-19 22:19:25 +08:00。**
