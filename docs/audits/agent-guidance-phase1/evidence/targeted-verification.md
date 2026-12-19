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
