# 资源使用与验证边界

基线 `7ca389f0506fe84f60d8b94fe630a7404df64c25`。这是点采样及工具回传耗时，不是受控 benchmark、连续 CPU%或占用归因。没有为本轮启动应用、浏览器、服务、CI runner、模型或安装。

## 1. 实际测量

| 时间（2026-12-19 本地时区） | 可用物理内存 | 采样信息 |
|---|---:|---|
| 开始前 14:21（Start-Sampled） | 15,582.1 MB，总32,253.4 MB，16逻辑核 | WMI LoadPercentage=18%；按WorkingSet排序主要进程为 HnPCAIService（1,504.1 MB）、Memory Compression、chrome、Weixin、DeepSeek Harness 等。未查到活动的 python/node/cargo/pytest/qio 进程，其他任务的工作目录状态干净。不是证明系统绝对空闲：服务/浏览器已有负载。 |
| 中途 14:31 / 14:38 / 14:46 / 14:55等 | 13,461.4 / 14,594.3 / 16,378.4 MB 点采样 | LoadPercentage有的采样24–26%，不能当本轮贡献，也不作CPU达标证明。 |
| 收尾 15:35:56 | 16,378.4 MB可用，LoadPercentage=26 | 历史高CPU进程是既有服务等，无活动 python/node/cargo/pytest/qio 进程；没有测持续整机增量或每子智能体RSS，未能证明“本轮<20%整机CPU/小于2GB新增”全时达标。资源主要通过单进程、只读、限制范围控制。 |

这些 LoadPercentage、FreePhysicalMemory 是操作系统瞬时字段；采样本轮的不确定频率。未测本轮进程的独立峰值、CPU秒、模型实际用量或性能指标。

## 2. 并发及调整

- Lead 统一调度，无子智能体再派生。A/B/C 第一轮并行，但资源上限3个/CPU密集1个/测试1个/worker1个；A最终inactive后D/E也被同时唤醒，出现短暂4个子智能体活跃，超出默认3并发上限，Lead随后要求二者暂停并压缩。D后来只读不落盘（主因脚本编写失败），其任务Lead接管；E先只交部分基线与manifest，经重新唤醒续交实验方案。必须如实记录协调超限/未全完成阶段，而不是说每个阶段都严格达标。未启动构建或应用。
- 观测边界：性能工作树开审约14:21 clean；并行任务使该工作树在15:36仅观察到一个修改文件+未跟踪测试，16:05只读看到三个修改文件（含 `frontend/src/interactive/render/boardImageResourcePool.ts`、`frontend/src/services/attachments.ts`、`frontend/src/services/backend.ts`）及新增未跟踪的 `phase4a1-fix-r6-late-terminal.test.ts`（后续数可能变），是别的任务活动，非本审查写入、不可归因；本审查不读其未提交内容、不改它或停它进程，不代表它全程clean，冻结的origin HEAD在最后查询仍为7ca389f0。
- 全部生产/现有跟踪文件只读：目标独立 worktree 冻结审查工作树（git status仅?? docs/audits/），不改原开发检出或性能任务 worktree。性能/记录进程仅检查状态，不停止外部进程；Lead只终止自己启动的过久聚焦探针（命令没有有效结果，随后轻量扫描替代；此是自己启动的审查进程，不是其他任务进程）。
- 多条工具重试为命令/脚本语法/错误路径；没有安装或修改全局环境；只对子进程设置 OMP_NUM_THREADS=1、OPENBLAS_NUM_THREADS=1、MKL_NUM_THREADS=1、NUMEXPR_NUM_THREADS=1、PYTHONDONTWRITEBYTECODE=1。系统的Python312/已有pytest被用于C合成测试；未复用其他分支venv。Python3.10环境离线tokenizers可用（本地已有）；tokenizer缓存仅写审计_work并从提交去除。

## 3. 实际运行（主要原始证据见 targeted-verification.md 与 evidence JSON）

| 项目 | 结果 | 限制 |
|---|---|---|
| check_docs / --selftest | exit0；141 milestones dict / 6日期合成 | 当前检查保真的范围窄；不是全历史控制验证 |
| licenses check_third_party / --selftest | exit0；916锁组件、920声明、42许可；7/7隔离场景 | 声明/清单覆盖断言有范围；未证明全部依赖合规/完整notice正文，自测仅隔离fixture |
| verify_workflow_contract / --selftest | exit0；171断言；30checks/0failed | 只验证YAML契约，不执行CI或业务 |
| C授权Python离线pytest：test_terminology_prompts.py | 11 passed（pytest 5.88s，外层6.77s）；先前错workdir exit4 | 只字符串/常量/装配；不证明模型语义 |
| C授权Python离线pytest：test_trace_redact.py + test_log_redaction_forms.py | 43 passed（pytest 0.84s，外层1.48s） | 合成键/日志；真实路径/网络不测 |
| Lead只读 import agent.storage.schema和内存copy mutation | SCHEMA_VERSION=94, COMPENSATION_VERSION=94，89条；合法追加95比较基线通过、篡改/删除/重排示例被临时断言发现 | 本轮临时校验，未运行现有pytest的迁移行为；不写DB，不是新增生产保护 |
| Lead隔离check_docs mutation（v2最终） | 对照exit0；反引号坏链接、999个测试两个负例exit1（预期1）；未反引号链接、清单外新文档、术语标记移除、重复旧2.25、非标准三文档状态文本=exit0（预期0）；单行CI命令同前缀改名 exit0 但预期1 **未检出**；参见v2 JSON的expected_exit_explained | 不是完整规则、未接入CI；不能把exit0或“预期未命中”写成保护通过；旧 `lead-docs-injection.json`是坏fixture调试无效，不用于结论。 |
| 资源实际采样/offline BPE估计 | 见context报告/JSON | 不产生真实推理使用量 |

未执行全量pytest/Vitest/E2E/构建、未触发CI或PR、未调用付费/真实模型。GitHub Actions实际运行台账已在最终提交后使用已有登录会话只读查询：`gh run list --repo HebiIsHere/QIO --branch audit/qio-agent-guidance-phase1 --limit 20 --json …` 返回 `[]`、exit0；`gh api repos/HebiIsHere/QIO/actions/runs?branch=audit%2Fqio-agent-guidance-phase1&per_page=100` 返回 `total_count=0`，并对 `75e6c979…`、`b63f9c69…` 两次 `gh run list --commit …` 各返回 `[]`。这是对运行记录的观察，不证明分支保护/以后不跑；没触发CI、PR或改配置。

## 4. 审查产物清理规则

最终提交仅明确选定的新审计目录文档/CSV/JSONL/可复现无联网脚本；排除 `_work/`（临时索引/缓存/底稿）、大临时JSON/report全文重复、任何本地用户路径秘密等。结论引用相对冻结worktree路径或Git命令，无需本地绝对路径。基线统计脚本可重算；生成这些脚本不等于修改仓库生产。