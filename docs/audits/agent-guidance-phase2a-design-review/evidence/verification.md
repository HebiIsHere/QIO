# 定向验证与资源记录（Lead）

> 自审交付物一致性用，不是产品测试/CI。原始 stdout 在 [validation.out.txt](validation.out.txt)；脚本为 [validate.py](validate.py)（标准库，位于允许目录）。先有失败/修订输出在会话记录，最终保留真实结果。旧日志 validation-rerun.log 为 PowerShell 重定向二进制编码，不应当作已通过证据。

## 已执行/计划的轻量验证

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

## 已修正的校验记录（保留诚实状态）

1. 首次 validate.py 将 T12/D相关复合字符串当单一路径，报 missing，exit1。已拆成真实三路径并在 JSONL/matrix/test CSV 结构一致；再校验路径通过。
2. 第二次校验曾将I3/混用描述导致稿I3=4/stat undefined，G发现；已修 report/stat 为机器I3=0，并将D0030从I4改为I7（G B2）；计数当前 V1=21/V2=14/V3=2/V4=7/V5=8/V6=1/V7=10/V8=3、I1=11/I2=21/I3=0/I4=0/I5=9/I6=2/I7=17/I8=6。
3. 零计数修复后输出 DOCUMENT_VALIDATION_OK；review/verification此前未建，G B1指出死链，现已在本目录补真实文件，最终重跑通过：85条证据路径（含测试族通配单独核）未缺，14份本审Markdown相对链接未缺，枚举及计数断言通过。
4. 历史编辑文字草稿歧义只在本审查目录改；不更改源规范/实现。

## 未执行的验证/禁止范围

未跑后端或前端全量/局部pytest/Vitest、类型检查、构建、Tauri、打包、E2E、Playwright/CDP、浏览器自动化、产品服务、重启旧服务、数据库迁移、真实模型/付费API、性能基准/实验/A-B-C、批量安装依赖、实际启动。未调用CI（本地或远程）、未派发workflow、未创建PR、未修改工作流/共享设置、未执行任何生产整改或测试编辑。未运行check_docs（不覆盖本新审计目录）。

## 资源控制与测量限制

- 预算：最多2个活跃子智能体（A+B→C+D→E+F→G顺序；实际同时2、后1）；无子代理衍生；Lead收集时只1个进程。密集读取一次只一个工具；子代理只小范围推理/read/grep，未执行任何脚本、测试、构建、性能或服务。无新增常驻进程、浏览器、应用、数据库/搜索服务。
- 本轮临时文件仅审计清单/脚本/输出（远低于30MiB），无大型索引/向量库；Git只目标路径/关键词有限查询，没有全仓历史遍历或全历史diff/fetch；其他任务worktree仅开工列表与第一阶段只读清单，未写入。
- CPU：Lead基线一次快照，无持续CPU审计；只有一短校验，优先类别试图失败，之后没有假装成功。未测整个机器新增CPU≤5%证明；没有启动持续性能测量。无法可靠计量时替代：单进程、短查询、无轮询、无运行服务。
- 内存：不声称实际全轮峰值已测；不加载产品进程；唯一审计脚本仅读JSON/CSV/MD数十k bytes，实际Python峰值未测，不能把512MiB预算写成结果。
- 未主动接触/调整性能任务进程、端口、数据库、缓存、worktree或其他文件；不知道后台性能任务是否正采样，本审尽量不用CPU。不声称对其它任务绝对零影响。

## 子代理/独立评审状态

- A 全局视觉/组件（visual-a）；B 页面布局/导航（layout-b）；C 卡片/互动工具（cards-c）；D 动画/星球/渲染（motion-d）；E 产品交互/用户控制（semantics-e）；F测试历史引用（history-f）；G（independent-g）初评不通过并提出B1–B5阻断，已修后独立重读并答复**通过**；G明示仅本审查交付/证据表述，不是产品验收。
- 各子代理返回归档见 [reviewer-returns.md](reviewer-returns.md)、[source-ledger.md](source-ledger.md)。不声称全部实际读完用户原任务书；工作转录以Lead原消息为准。
- G初评暂不可提交，经Lead修后复签通过；全文及逐项B1–B5见 [independent-review.md](../review/independent-review.md)。

## 最终校验摘要（脚本实际输出）

- `evidence paths checked: 85 missing: []`；单独确认测试族 `frontend/src/interactive/render/__tests__/phase3b-*.test.ts` 存在匹配文件。
- V1=21 / V2=14 / V3=2 / V4=7 / V5=8 / V6=1 / V7=10 / V8=3；I1=11 / I2=21 / I5=9 / I6=2 / I7=17 / I8=6；显式 I3=0、I4=0。P0=1 / P1=17 / P2=42 / P3=6。
- 12 测试组、11 冲突项、负责人21、动态46、性能10；`audit markdown documents checked: 14 missing relative links: []`；`DOCUMENT_VALIDATION_OK`，exit0。完整stdout [validation.out.txt](validation.out.txt)。
- 范围检查 git 未跟踪的全部路径均在 `docs/audits/agent-guidance-phase2a-design-review/`，没有修改/暂存其它路径；`git diff --check` exit0（暂存检查将在提交前另做）。
