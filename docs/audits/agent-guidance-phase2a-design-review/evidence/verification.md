# 定向验证与资源记录（原轮历史＋2026-12-20收尾）

> **历史记录：** 原轮验证/评审资料保留作追溯；除明确标注“2026-12-20收尾”的内容，均可作原轮当时事实，不代表新稿当前机器枚举、全文数量或验收结果。原轮校验stdout已明确更名为 [validation-2026-12-20-before-closeout.txt](validation-2026-12-20-before-closeout.txt)。当前收尾校验输出见 [validation.out.txt](validation.out.txt)，仅由validate.py产生；脚本为 [validate.py](validate.py)（标准库，只读、位于允许目录）。管理说明：下面旧段落的输出只能对原轮当时版本有效，绝不可作当前收尾的通过证明。

## 原轮已执行/计划的轻量验证（历史，非本轮执行记录）

| 类别 | 实际命令或检查 | 结果/边界 |
|---|---|---|
| 开工状态 | `git rev-parse HEAD/branch/status`、`git remote -v`、`git status --short --branch` 原目录、`git worktree list --porcelain`、`git rev-parse --show-toplevel` | 原目录干净基线正确；不碰其它工作树内容。见 [baseline.md](baseline.md) |
| 远程核对 | `git ls-remote origin refs/heads/docs/qio-agent-guidance-phase2a refs/heads/perf/qio-038-phase4a1 refs/heads/audit/qio-agent-guidance-phase1` | 本分支=6877b7cb…；未 fetch/合并/rebase；开工核对，推送前重查、提交后另记。 |
| 工作流/跳过 | 读ci.yml L1–70/targeted L1–60、grep相关CI skip行、SETUP L412 | CI全分支push除二前缀；PR自动；targeted仅手动；[skip ci] GitHub提交消息层级，无证据测试/本地不运行。 |
| 资源快照 | 一次Get-CimInstance Win32_OperatingSystem/Win32_Processor、Get-Process排序前十、Get-Process $PID优先类别尝试 | 16逻辑CPU；32254 MiB总/13737MiB空闲；不是持续测量，不宣称整机额外CPU≤5%已实测。 |
| 路径/符号核验 | tools.glob/read/grep定位设计规范、当前实现、旧组件、少量测试；PS Test-Path全 cited paths（临时读取） | ChatDock不在tracked/docs指path；存在视觉/实现路径多次纠正。非全仓字节级检查。 |
| 单一校验进程 | Start-Process python -B审计validate.py先前尝试；之后直接 `python -B docs/audits/.../evidence/validate.py` | **先前校验失败后已修**（复合测试路径/枚举零计数）。最终记录在本文件/validation.out.txt。非BelowNormal确认过程有启动后退出导致无法设优先；后直接短命令未再次成功限制，仍不虚报“已经实测BelowNormal”。 |
| Git空白/范围 | 提交前 `git status --short`/`git diff --stat`/`git diff --check`；`git add -- docs/audits/agent-guidance-phase2a-design-review/` 后 staged名单/stat/check | 见最终提交记录/verification追加；不把未执行当通过。 |
| 提交后 | `git rev-parse HEAD`、`git ls-remote origin refs/heads/docs/qio-agent-guidance-phase2a`、`git status --short`、只读gh查询（若可用） | 最终结果写 主报告末尾提交记录（本文件下方追加） 与主答；不启动任何CI/PR。 |

## 原轮已修正的校验记录（历史，保留诚实状态）

1. 首次 validate.py 将 T12/D相关复合字符串当单一路径，报 missing，exit1。已拆成真实三路径并在 JSONL/matrix/test CSV 结构一致；再校验路径通过。
2. 第二次校验曾将I3/混用描述导致稿I3=4/stat undefined，G发现；已修 report/stat 为机器I3=0，并将D0030从I4改为I7（G B2）；计数当前 V1=21/V2=14/V3=2/V4=7/V5=8/V6=1/V7=10/V8=3、I1=11/I2=21/I3=0/I4=0/I5=9/I6=2/I7=17/I8=6。
3. 零计数修复后输出 DOCUMENT_VALIDATION_OK；review/verification此前未建，G B1指出死链，现已在本目录补真实文件，最终重跑通过：85条证据路径（含测试族通配单独核）未缺，14份本审Markdown相对链接未缺，枚举及计数断言通过。
4. 历史编辑文字草稿歧义只在本审查目录改；不更改源规范/实现。

## 原轮未执行的验证/禁止范围（历史；本轮范围亦同并见下节）

未跑后端或前端全量/局部pytest/Vitest、类型检查、构建、Tauri、打包、E2E、Playwright/CDP、浏览器自动化、产品服务、重启旧服务、数据库迁移、真实模型/付费API、性能基准/实验/A-B-C、批量安装依赖、实际启动。未调用CI（本地或远程）、未派发workflow、未创建PR、未修改工作流/共享设置、未执行任何生产整改或测试编辑。未运行check_docs（不覆盖本新审计目录）。

## 原轮资源控制与测量限制（历史）

- 预算：最多2个活跃子智能体（A+B→C+D→E+F→G顺序；实际同时2、后1）；无子代理衍生；Lead收集时只1个进程。密集读取一次只一个工具；子代理只小范围推理/read/grep，未执行任何脚本、测试、构建、性能或服务。无新增常驻进程、浏览器、应用、数据库/搜索服务。
- 本轮临时文件仅审计清单/脚本/输出（远低于30MiB），无大型索引/向量库；Git只目标路径/关键词有限查询，没有全仓历史遍历或全历史diff/fetch；其他任务worktree仅开工列表与第一阶段只读清单，未写入。
- CPU：Lead基线一次快照，无持续CPU审计；只有一短校验，优先类别试图失败，之后没有假装成功。未测整个机器新增CPU≤5%证明；没有启动持续性能测量。无法可靠计量时替代：单进程、短查询、无轮询、无运行服务。
- 内存：不声称实际全轮峰值已测；不加载产品进程；唯一审计脚本仅读JSON/CSV/MD数十k bytes，实际Python峰值未测，不能把512MiB预算写成结果。
- 未主动接触/调整性能任务进程、端口、数据库、缓存、worktree或其他文件；不知道后台性能任务是否正采样，本审尽量不用CPU。不声称对其它任务绝对零影响。

## 原轮子代理/独立评审状态（历史：A–G为原审角色，勿与本轮A–D混）

- A 全局视觉/组件（visual-a）；B 页面布局/导航（layout-b）；C 卡片/互动工具（cards-c）；D 动画/星球/渲染（motion-d）；E 产品交互/用户控制（semantics-e）；F测试历史引用（history-f）；G（independent-g）初评不通过并提出B1–B5阻断，已修后独立重读并答复**通过**；G明示仅本审查交付/证据表述，不是产品验收。
- 各子代理返回归档见 [reviewer-returns.md](reviewer-returns.md)、[source-ledger.md](source-ledger.md)。不声称全部实际读完用户原任务书；工作转录以Lead原消息为准。
- G初评暂不可提交，经Lead修后复签通过；全文及逐项B1–B5见 [independent-review.md](../review/independent-review.md)。

## 原轮最终校验摘要（2026-12-20收尾前脚本输出，非本轮）

- `evidence paths checked: 85 missing: []`；单独确认测试族 `frontend/src/interactive/render/__tests__/phase3b-*.test.ts` 存在匹配文件。
- V1=21 / V2=14 / V3=2 / V4=7 / V5=8 / V6=1 / V7=10 / V8=3；I1=11 / I2=21 / I5=9 / I6=2 / I7=17 / I8=6；显式 I3=0、I4=0。P0=1 / P1=17 / P2=42 / P3=6。
- 12 测试组、11 冲突项、负责人21、动态46、性能10；`audit markdown documents checked: 14 missing relative links: []`；`DOCUMENT_VALIDATION_OK`，exit0。完整stdout [原轮历史输出 validation-2026-12-20-before-closeout.txt](validation-2026-12-20-before-closeout.txt)（非本轮结果）。
- 范围检查 git 未跟踪的全部路径均在 `docs/audits/agent-guidance-phase2a-design-review/`，没有修改/暂存其它路径；`git diff --check` exit0（暂存检查将在提交前另做）。

## 2026-12-20收尾（Lead，R1–R5限定；实际机器校验为当前唯一交付判定）

- **基线与范围：** 原HEAD/远程均ea6b3548fb8ad746b6a6af111f07d11a126a150d，原目录开工时干净；原审查基线6877b7cb…。仅写docs/audits/agent-guidance-phase2a-design-review/，其它工作树/生产/正式规范/测试/工作流/依赖未动；未fetch/merge/rebase/重启性能任务。收尾Lead为root，三批依次：A(R1/R3)+B(R2)并行→C(R4/R5)→D独立验收；A/B均退出后才启动C，D开始时A/B/C全部退出，同时活跃子智能体最高2。各维修后均只读first Set，除C按批准原样落盘owner-decisions.md及D按批准写review记录，无其它写入。未派生下级。
- **工具与预算说明：** Lead以单进程 `python -B docs/audits/agent-guidance-phase2a-design-review/evidence/validate.py`（或同解释器的短时stdlib JSON/CSV只读核对）串行运行；子代理authorize read-only/工具不跑产品命令。对较长或需先设置的计划未冒称实测BelowNormal；本轮短Python无OS优先级、CPU新增≤5%证明或峰值内存/临时峰值实测。可核对的是预算：Lead1/活跃子代理≤2/新增分析脚本并发1/无新增常驻进程或服务/不碰性能任务/无全仓扫描、无大型索引或全历史遍历。开工与复核前各一次Win32_OperatingSystem.Get-CimInstance/process只读内存快照：领先后可见约10.3GiB、重试前约5.3GiB空闲均高于4GiB门槛；不是持续采样，不把预算写成实测。临时 _ops.py/_closeout_ops.json 只在本审查目录用于文本更新，已删除，无其它临时文件或产品API/数据库调用。
- **脚本初跑至最终通过（诚实保留校验器自身修订）：** 收尾校验脚本重写中位数多次AssertionError，均仅在evidence/validate.py内修正断言/字段：旧list读空问题、R4上下文仅背景注释允许、summary文本匹配、owner decision_scope实际补齐、冲突bundle背景/decision分离、FULL范围接受L1–N与named路径、0行来源段/中文题面cue等。stdout早期核心数字检出但流程exit1，不能当通过。期间发现原机器两处引用行号不合实际文件（D0018误把status5746/5769归对话纪要path；D0031误把BoardCanvas L3380调用归overlay文件）：按R2/V4证据一致性仅改引用与note，不改其原分类或重审，读取实际status/BoardCanvas/overlay附近确认为5746/5769与3380仍正确、已保留于原相邻正确引用。源码/测试未改。这些是审核目录自校，不是产品测试。
- **最终实际命令：** `git ls-remote origin refs/heads/docs/qio-agent-guidance-phase2a`（最终本地和远程修正基线ea6b3548…一致）、`git status --short`/`git diff --stat`/`git diff --check`（提交前见D独立记录及下节），`python -B docs/audits/.../evidence/validate.py`。最终通过的真实stdout在 [validation.out.txt](validation.out.txt)（非手填汇总）。

### 收尾机器结果（最终JSONL/CSV生成，不手改数字）

- 独立设计条款70（原D0001–D0066保持，追加D0067–69源自D0037、D0070源自D0054）；V1–V8=25/14/2/11/5/1/9/3；I1=14、I2=21、I3=0、I4=0、I5=9、I6=2、I7=18、I8=6；P0–P3=2/17/45/6。
- 需负责人决定规则9（D0001、D0013、D0014、D0023、D0026、D0034、D0057、D0062、D0070）；独立决策Q001–Q012共12；背景条款不触发owner；需要动态验证51条；性能依赖10条。13条测试约束线索T01–T13；12条冲突C001–C012。
- evidence paths checked=92、missing=[]；测试族通配frontend/src/interactive/render/__tests__/phase3b-*.test.ts真实匹配；57个审查视角记录21 FULL+36非全文（14 SECTION、16 TARGETED、6 KEYWORD_ONLY、0 PATH_ONLY）。所有FULL行的1..实际BASE长度通过；三核心实际/实读505、1401、1271，另frontend-requirements 88、closure-followup 66、tokens实际205不为FULL。未将哈希/行数当独立内容重读。
- 审核Markdown检查数见validation.out.txt；相对链接无缺，git diff --check通过，所有tracked改动/新增未跟踪文件在允许审查目录内（脚本实际检查）。未运行check_docs/产品/全量测试/类型/构建/E2E/浏览器/权限实测/数据库迁移/基准/模型/A-B-C/CI；未创建PR/合并。此轮仅标准库只读一致性与已读静态证据核对，不能作为产品运行通过。

### 收尾独立验收与修后复签

- Agent D初评：R1/R3/R5实质无阻断；R2/R4有3项交付一致性阻断（REPORT非全文计数44误应36；旧validation.out.txt仍原轮85路径/21 owner/17 I7等被verification称当前；Q007标题末句重问已确认自动化fake/mock是否保留）。Lead仅修三项：REPORT 36非全文=57−21并核对；原旧输出更名为validation-before-closeout历史，当前validation.out.txt由修复后实跑；Q007标题/注册表scope只问实际生产获批范围，已确认离线测试继续fake/mock不提交审批。未改实质R1/R3/R5结论、不改产品/测试。
- Agent D修后复签记录/最终结论见 [review/closeout-review.md](../review/closeout-review.md)；其真实初评不通过与修后核对分别保留，最终提交SHA/remote/CI只读查询见该记录与最终报告。原G记录限历史，不代本轮D签核。

## 提交与推送记录（Lead）

- 实际最终校验（提交前）：`python -B docs/audits/agent-guidance-phase2a-design-review/evidence/validate.py`，真实stdout已保存在当前 [validation.out.txt](validation.out.txt)：92证据路径missing=[]；V1–V8=25/14/2/11/5/1/9/3；I1=14、I2=21、I5=9、I6=2、I7=18、I8=6（I3/I4未打印，statistics零行及断言已保留）；P0–P3=2/17/45/6；57视角记录21 FULL/36非全文（14 SECTION、16 TARGETED、6 KEYWORD_ONLY），FULL 1..n全部匹配；audit markdown documents checked=15 missing relative links=[]；写范围tracked/untracked仅允许目录；输出CLOSEOUT_VALIDATION_OK，exit code 0。当前validation.out只读捕获本轮实际stdout/RLF规范化，未手填数字。该退出发生在本轮记录落盘后，修后复签手续另由D只读确认实际提交。