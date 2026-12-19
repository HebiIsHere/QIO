# Lead 执行、独立验收代理 E2 实核的定向验证证据（R1–R5）

冻结基线 7ca389f0506fe84f60d8b94fe630a7404df64c25；原审查起始 bc26e017。只做审查验证，未实施第二阶段。上轮 [targeted-verification.md] 所列不相关检查属于首轮历史证据，本轮未重复许可证全查、workflow全契约、迁移模拟、脱敏/模型旧纯测试，不作新运行。以下为本轮实际执行与限制（机械结果见[补充JSON](../evidence/supplementary-verification.json)）。

| 检查 | 实际结果 | 证明范围/限制 |

|---|---|---|
| 初始Git/范围 | Lead在原worktree audit/qio-agent-guidance-phase1起点确认HEAD原bc26e017、origin审查分支同SHA；业务冻结7ca389f0存在。未改其他目录；修改/新增仅docs/audits/agent-guidance-phase1（_work不入交付）。 | 基线/起点的原审查快照；E2独立复核后的完整冻结哈希见review |
| 机器生成/再生成 | Lead与独立验收代理E2分别运行python -B r15_generate.py --check --repo-root .（审查worktree根）：GENERATOR_CHECK PASS/exit0；Lead按E2首轮反馈修正后重生成。 | 仅候选末版映射/源range/枚举/父子与输出一致；不证明业务全部语义正确 |
| 统一交叉校验 | Lead与E2分别运行python -B scripts/consistency_audit.py（审查子目录）：PASS exit0；174 records/174 unique IDs/162 independent/162 matrix rows;6015 tracked coverage,492 Markdown,233 screened;22 conflicts all references resolve。 | JSON/CSV同步、汇总、不重复父子、分类独立等 |
| 10合成负例 --selftest | Lead与E2分别运行r15_validate.py --selftest exit0：10 declared REJECT/10返回REJECT。重复rule_id、无父、循环、父子重复计数、非法分类、有效缺原因、归档源有效规则遗漏、矩阵冲突、汇总不一致、不存在路径行。全部手工内存微负例，不是产品测试/端到端注入生成结果。 | 只证明这些合成断言会拒绝；不能代替产品验证或任意语义错误检测 |
| 提问后端gate | Lead读test_ask_user_integration_gate.py:66–150真实断言新turn/resend409/板提交/不拦drafts reads/by-request/拒答后放行；service门禁路径B静态。仅静态，未运行pytest，未启DB。 | R0069 E2仅HTTP后端范围；前端门禁只名线索，无实际通过 |
| 几何证据 | Lead读frontend/.../geometry.test.ts:26-46 clamp上下限/坏值/无viewport参数；:49-95 free不动邻/无相交/确定性；:98-129 bounded四边停邻/gap/不动固定边；geometry.ts纯对象/constants实际路径；旧C边界静态。仅静态读取，未运行Vitest/tsc。 | R0050-02、R0051-01有具断言E2；R0051-02/03 E2范围，未测真实全UI各综合入口 |
| 历史/活性源码对照 | D实读models.py294–372/760–797、board.py780–823/1161–1224、submission.py1200–1216/3219等及interactive.ts命中；Lead抽复核实际文件/旧测试名；R0092冲突及兼容子项。 | 可观察静态读写关系，不证明全产品/全测试覆盖；无迁移应用或DB |
| 契约事实核对 | Lead实际读 ask-user契约1–284，multi-board1–288，interactive-page-v2 1–139，交互最终§15–17/16相关，topic-unify§1–3/关键v2delta，H13关键产品/限制，架构§4.4/21–23、记忆/上下文、可视视觉文本；D与实代码核对。A原早期确实读指定12文件但artifact未落盘；Lead接管重读核关键条文。 | 现行规则来源及重要业务覆盖有据；非全部新增规则均逐行测试或运行；新增规则范围以canonical统计为准 |
| 独立验收代理 E2 实核 | agent-e2（本轮，不是此前未完成E/F）实际只读运行一致性/生成--check/合成负例、复算并抽读源/测试断言与源行；首轮指出R0002-01 full口径、证据残留及归属措辞，Lead修正后由E2独立复签并以review/independent-review.md为准。具体范围在review/independent-review.md。 | 旧Agent E未交付，上轮F只部分复核、未终签；本轮E2为独立验收代理，签署与提交后复核在review；非Lead代签、无全量产品测试 |

## 非测试的失败与纠正说明

命令/脚本开发中有多次SyntaxError/path/旧read展示截断导致生成器总结行不完整，均已定位改用干净短行/入口参数后运行通过成功；未把失败当产品测试失败。旧worktree/tracked-index未在文件系统留存，从已提交bc26e017 coverage与Original索引元数据重建到_work（非生产证据）。没有安装依赖、运行全量、网络/模型调用/应用启动/CI。历史旧 run exited green 不自此新证明。B/D未交付各自完整正式artifact属协作限制，不伪称独立完成。

范围检查/秘密：privacy_scan（旧自带模式）与补充绝对路径扫描仅检查交付；_work不入库。无真实secrets值读取/写入。整机样本与角色并发见resource-usage及E验收。

## 6. 第一阶段 S1–S4 收尾定向验证（当前轮）

范围：只审查 `docs/audits/agent-guidance-phase1/`；生产/文档证据冻结 `7ca389f0`；基于 `3371b2a2` 历史交付。单智能体串行，无子代理/浏览器/QIO应用/前后端服务/构建/依赖安装。实际命令均为审计标准库脚本（`-B`，BelowNormal wrapper 记账）；不是产品测试、E2E、CI或模型评估。

| 检查 | 实际结果 | 证明范围/限制 |
|---|---|---|
| S1/S2 种子修订 | 由 Lead 一次性内存/审计脚本整理 `scripts/rules_revision_seed.json`（`_work` 临时脚本不入交付）；重生成正式规则/CSV/矩阵/汇总/lineage/基线索引。 | S1只拆 R0046→R0046-01..08、R0078→R0078-01..07，父项均group不独立计数；历史R0046/R0078保留；其他规则未拆。S2为指定记录补静态断言证据；不运行产品测试。 |
| 生成复现 | `r15_generate.py` 本轮写入后最终`validate_final`内`--check --repo-root <review root>`：`CHECK PASS`/`GENERATOR_CHECK PASS` exit0。 | 交付文件字节与正式种子/冻结Git规范化生成一致；验证聚焦线范围、枚举、父子与断言证据文件/行号，不是业务全语义证明。 |
| 正式一致性 | `python -B scripts/consistency_audit.py`：`PASS formal consistency: 189 rule records, 189 unique IDs, 175 independent, 175 matrix rows; 6015 tracked coverage rows, 492 Markdown rows, 233 screened rows; 22 conflicts; all references resolve.` exit0。 | 176？不；175独立、10 group/4 alias；旧66号保留；Mapped docs/rules双向、matrix、summary、原始doc15字段/值核对通过。 |
| 真实错误注入 `--selftest` | `r15_validate.py --selftest` exit0：20注入/20以`Reject`预期原因拒绝（原10+回归10），原始正式数据通过；在deepcopy恢复正确数据再次通过。 | 所有负例从`load_inputs()`内存副本注入后调用正式`run_checks(AuditInputs)`；不是手写旁路断言或合成阈值；测试不改交付文件。仅审计数据回归，不是产品测试。 |
| R0120 关联三路径 | `documents.csv`单删、`file-coverage.csv`单删、两者同删均分别被`缺少有效规则关联 docs/r9h13-contract.md: ['R0120']`拒绝；正例有8个该历史文件现行active规则。 | 来源驱动期望集合非数量阈值；删除不同路径的实际内存dict副本后调用同一正式检查；支持Markdown与源码覆盖区分。 |
| 其他回归 | 原始规则编号删除R0066→`原始规则编号丢失`；删/改原始文档`chars`→`缺少原始文档统计字段/原始统计被改写`；R0092独立冲突归属/父级误计→`汇总独立冲突归属不符/父子记录重复计入独立统计`；历史文件+现行子规则共存正例通过。 | 20负例覆盖原10类（含预期原因）、三删R0120、旧ID、原始字段、S3归属和额外双向未解释关联；无跳过/没有用无关异常当拒绝。 |
| S1逐项结果 | R0046-01/02/03/07=U缺证；R0046-04/05/06/08=E1（后三类审批与虚拟滚动）；R0078-01/02/03/04/06/07=E2（直接断言静态读）；R0078-05=E1（共享讨论无直接断言）。 | 不继承原整条U/E1；不把静态读断言称运行。 |
| S2指定证据 | 直读冻结基线 `InteractiveConversation.test.ts:116-137`（唯一data-ic-toggle/属性/面板直接子控件）、`:139-185`（click emit/展开态）、`:166-175`（focusin→展开/再次收起）、`:273-326`（pointermove/height emit+样式、取消恢复、键盘）；`test_r29_topic_board.py:133-180,209-245,253-326,334-385,448-491`直接SQL断言保证绑定、事务并发、旧未绑定不认领/seq卡保留，`test_terminology_topic_switch.py:199-204`。 | R0028-09/10/11 E1→E2仅jsdom组件合成行为；R0028-08属性定位E1/full仅装配线索（语义理解不证）；R0078 E2分项且各有范围边界；未用话题切换替旧板保存、未用并发证共享讨论。 |
| S2 42条缺结构化字段整理 | 原42条中22条补明确测试文件路径与文件级`execution_path`（来自原有tests/名称线索，不升E1）；其余20条（另两个新增E1 R0046-08/R0078-05使当前E1缺测路径共22）无可靠测试位置不伪造；原42条中只有指标指定3升级，原42中R0078原号变成group不参与E1统计。 | 补路径不等于补读断言，原42中保留缺测试路径的20条仍受限；实现路径从未冒充测试运行路径；不新全仓搜索。 |
| S3文档恢复/冲突归属 | `documents.csv`由PH1 `bc26e017` UTF-8-SIG恢复492路径全部原始15字段并与旧值逐项0差异、blob合计8,292,930；列29（逐表字段并集）不丢扩展；233 screenings当前状态/理由保留；`independent_conflicting_rule_ids=['R0006']`, `conflicting_group_ids=['R0092']`机器字段及报告一致。 | 没有重扫492文档；原始统计以冻结旧数据为准；当前补充处置不覆盖回旧；没有改写conflicts/真实validity迁就旧文字。 |
| S4占位函数 | `assert_legacy_all_preserved`对PH1原始66rule表做真实差集与lineage/父别名解析；无效`assert_git_scope_and_generated_reproducible`移除，复用r15_generate --check，不重复运行。 | 空实现不再存在；没有额外工作流契约或CI检查；仅审计工具。 |
| Git/CI | 提交信息 `[skip ci]`；GitHub Actions `ci.yml`按提交信息跳过机制为历史复核核对的结构口径，具体运行台账与远端SHA在交付后以只读命令核实（见回复/摘要）；未改GitHub配置、未触发CI。 | 仓库现有配置没有可防止平台忽略skip文本的硬保证；若平台创建运行按只读台账如实报，不将其伪称本轮通过。 |

**资源与限制**：所有本轮新分析/生成/验证进程经临时`_work/lead/run_low.py`用 `BELOW_NORMAL_PRIORITY_CLASS`启动；每子进程串行，实际测得18个审计子进程单次峰值工作集13.4–41.7 MB（Python标准库，均远低于512MB目标），记录子进程CPU秒合计约31.7秒；此为子进程自身峰值，不是整机负载，记录见 [资源说明](resource-usage.md)。没有持续高频监控：短暂轮询仅作用于单个已启动子进程并在其退出停止；未精确测得整机本轮新增CPU占比，因此如实标记未证实整机≤5%与无硬JobObject。未访问其他worktree业务文件/分支/服务/数据库，未执行正式性能测量或干预他人进程；不保证外部任务绝对零影响。S1–S4未运行产品测试，无pytest/Vitest/vue-tsc/E2E/构建/CI/模型/真实数据库迁移/性能/消融，无新增依赖。历史独立复核不对S1–S4新改动自动复签。
