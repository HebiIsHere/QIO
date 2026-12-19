# Agent C — 定向验证证据 / 未执行范围

基线：`7ca389f0506fe84f60d8b94fe630a7404df64c25`；分支 `audit/qio-agent-guidance-phase1`。C 是只读审查者，无提交/推送/PR/安装/应用启动/真实模型/全量测试或 CI；下记 C 亲自运行与 Lead 回传的运行分开算。

## 1. Lead 实际执行的只读/合成检查（Lead 命令与结果回传；不是 C 执行）

| 命令 | 退出码/结果 | 本次证据能说明 | 不能说明 |
|---|---|---|---|
| `python scripts/check_docs.py` | exit 0；「文档一致性检查通过（141 个里程碑条目）」 | 基线这 11 份指定文档在现有检查项下通过 | 没读 QIO-Terminology、设计规范全集或本审计；未证明语义一致/每个数字正确 |
| `python scripts/check_docs.py --selftest` | exit 0；6 场景全部通过 | `last_checked_problem` 六种合成文本红/绿可区分 | 未当自证全部 8 个检查函数也检出违规；纯内存，无测试外的文件操作 |
| `python scripts/licenses/check_third_party.py` | exit 0；916 锁文件组件 / 920 覆盖声明 / 42 许可 | 基线锁解析→manifest→license text/notice 项当前通过 | 不证明实际安装解析、完整 notice 正文、所有合规或任何历史上限 |
| `python scripts/targeted-verify/verify_workflow_contract.py` | exit 0；171 断言 | 基线 CI/workflow YAML 契约断言通过（需要 PyYAML） | 不等于任何产品规则 TRAVIS/CI 确实运行过、分支保护已设，也不是产品功能测试 |
| `scripts/licenses/check_third_party.py --selftest` | Lead 使用同一系统 Python 3.12（不同进程，实际约14:29）执行，**exit 0；7/7 通过**（含 1 个干净仓库绿 + 6 个变异失败场景） | 用合成 fixture 检验缺声明、UNKNOWN、缺全文、声明漂移、缺出处、缺 LICENSE；所有变异均红且干净绿 | 未证明 notice 全文缺失、每个 guard 或锁解析范围全覆盖；不是 C 执行，也不改真实库。 |
| `python scripts/targeted-verify/verify_workflow_contract.py --selftest` | Lead 以同一系统 Python 3.12 独立进程实际运行，**exit 0；30 checks、0 failed** | 内存变异 workflow 契约可红/可绿（CI/workflow 自身机制） | 不是产品功能/真实远端 CI 已执行证据；C 没运行 |

Lead 的信息：第一次环境采样 16 逻辑核/32,253.4 MB/15,582.1 MB 可用，Load 18%；未查到活动 python/node/cargo/pytest/qio。它是时间点采样非性能基准，不在报告外推。Lead 的真实自测结果已在之后回传：check_third_party --selftest 含 clean 为 7/7 通过（静态正文的“6 个变异”另加干净基例，合计 7 个测试）、verify_workflow_contract --selftest 30 checks/0 failed，两命令均 exit 0；并非 C 进程执行。

## 2. C 亲自执行：被 Lead 授权的单进程离线 pytest

环境：审计 worktree `backend\.venv` 不存在（不得安装或复用别处 venv）。Lead 指定系统 Python 3.12（`%LOCALAPPDATA%\Programs\Python\Python312\python.exe`，用户名不写入证据；已有 pytest/pydantic），`PYTHONPATH=backend\src`；`-B`、`PYTHONDONTWRITEBYTECODE=1`、`PYTHONHASHSEED=0`；OMP/OPENBLAS/MKL/NUMEXPR_NUM_THREADS=1；TEMP/TMP 与 `--basetemp` 指向 `docs/audits/agent-guidance-phase1/_work/c/tmp`；`-p no:cacheprovider`、`-o addopts=`；一次只一个 pytest 进程。未导入其它 venv、无安装、无 live API、未读真实 secret；只跑 C 单文件合成测试，不跑 DB/app、全量或覆盖率。

### 2.1 test_terminology_prompts.py：通过

- 第一次尝试工作目录为工作树根，命令形式同下 `-m pytest tests/test_terminology_prompts.py`；pytest 报 `ERROR: file or directory not found: tests/test_terminology_prompts.py`、**exit 4**、外层 `1.11s`。这是路径错误，不计测试失败或通过，没有修改文件。
- 修正为 `workdir=backend` 后再执行：

```powershell
$env:PYTHONPATH='backend\src'
$env:PYTHONDONTWRITEBYTECODE='1'; $env:PYTHONHASHSEED='0'
$env:OMP_NUM_THREADS='1'; $env:OPENBLAS_NUM_THREADS='1'; $env:MKL_NUM_THREADS='1'; $env:NUMEXPR_NUM_THREADS='1'
$env:TEMP="$tmp"; $env:TMP="$tmp"  # $tmp 是工作树内上述 _work/c/tmp
& '%LOCALAPPDATA%\Programs\Python\Python312\python.exe' -B -m pytest 'tests/test_terminology_prompts.py' -q -p no:cacheprovider --basetemp="$tmp\pytest-terminology-prompts" -o addopts=''
```

- **exit 0；11 passed, 2 warnings**（`questions/models.py` 的 SyntaxWarning 无效转义，非断言失败）；pytest 报告 `5.88s`，外层 Stopwatch `6.77s`。只证明给定常量、装配字符串、工具说明等断言通过；不查 qio-model-terms 文档与 prompts 是否同步文本相同，也不查模型实际输出或话题切换/真实请求行为。

### 2.2 test_trace_redact.py + test_log_redaction_forms.py：通过

同一 workdir/环境与独立 `--basetemp="$tmp\pytest-redact"`，执行：

```powershell
& '%LOCALAPPDATA%\Programs\Python\Python312\python.exe' -B -m pytest 'tests/test_trace_redact.py' 'tests/test_log_redaction_forms.py' -q -p no:cacheprovider --basetemp="$tmp\pytest-redact" -o addopts=''
```

- **exit 0；43 passed**（两文件合计）；pytest `0.84s`，外层 `1.48s`。只输入合成假串、纯内存 redactor/logging，无真实密钥/真实日志、无网络、无外部 DB。断言文本层面的器等，不是浏览器/SSE 端到端或真实生产工具记录全链。
- 审前检查：这两文件用 pytest/caplog/StringIO/Path(redactor源码).read_text，不请求 DB、子进程或外部网络；conftest 无真实网络；pytest 默认运行可能在其 basetemp 写捕获/缓存（这里禁 cacheprovider，并限定在 _work/c/tmp），运行后发现 pytest 的第三方包 `data-gym-cache` 留于该临时根，只清了我们创建的精确路径 `...\_work\c\tmp\data-gym-cache`，未删既有源码/共享文件；`_work\c\tmp` 为空。无生产/已有文件更改，git status 仅审计目录。

## 3. C 的静态只读核验与安全审阅（不是测试运行）

- **check_docs 自测安全（C静态）与 Lead最终隔离证据**：`scripts/check_docs.py:284-357` 仅调用 `last_checked_problem` 六合成输入，stdout 文本，无 open/write/网络/subprocess。命令此前已由 Lead 实跑 exit0；selftest只6个last_checked用例。**Lead临时隔离探针v2** [lead-docs-injection-v2.json](lead-docs-injection-v2.json)：对照exit0；反引号坏链接、999个测试的负例exits均1（与预标expected 1一致）；未反引号坏链、清单外新文件、术语结束标记移除、旧2.25文本、非标准状态漂移文本实际exits=0（predeclared expected 0 = 未检出）。单行CI命令同前缀改名 **实际exit0，与预标expected 1不一致**，按未检出记录，不算通过；`expected_exit`不是仓库真值或缺省门禁，只Lead预写假设。原 `lead-docs-injection.json` 是早期不完整fixture/控制不成立的调试无效记录，不能用作保护证明。此实验没改生产检查器、未接入CI或测试。
- **check_third_party 自测安全与已执行结果**：实读 `scripts/licenses/check_third_party.py:34-47,69-223,230-415`。selftest 每个用例 `tempfile.mkdtemp(prefix='qio-lic-selftest-')` 写假锁/假 manifest/假 license/notice，run_checks 只读该临时 root；finally `shutil.rmtree(root, ignore_errors=True)` 精确删除；没有外部网络、真实锁读取、安装、生产文件写入/真实数据。Lead 随后实际执行 exit0 **7/7** = 1 clean + 6 mutation（不能只写“6例通过”）；不覆盖所有约束误报/漏报，不把绿当全保护。C 仍只做静态安全审阅，非该次执行者。
- **verify_workflow_contract 自测安全**：grep 读 [scripts/targeted-verify/verify_workflow_contract.py](../../../../scripts/targeted-verify/verify_workflow_contract.py) 的 open/write/tempfile/subprocess/网络相关标识，代码只 `Path.read_text` YAML/action、`copy.deepcopy` 克隆、`Report`；selftest [L911 onwards] 克隆 good YAML 后变异内存结构并检查 `rep.check`。它还需要真实工作树 `.github/workflows/*.yml` 与已安装 PyYAML；缺 PyYAML exit2，不静默降级。C 未执行。主要成本是单进程 YAML 解析/断言，估计非测量值：通常秒级；不安装 PyYAML、也不改环境。Lead 回传该 `--selftest` 实际执行 **exit0，30 checks/0 failed**（与上面的 171 断言主检查分开）。
- **未执行但已定位的测试清单（不作为过）**：后台 `pytest` 的 migration append-only 文件（`test_migrations_append_only_verify.py`、`test_p1_d_migration_contract.py`、`test_p2_d_migration_append_only.py`、`test_p3_d_migrations.py` 等涉及 `db_conn` 的 tests）、`tests/test_terminology_requests.py` 与 `tests/test_terminology_topic_switch.py`（用真实 FastAPI/DB temp fixture + fake provider）、`tests/test_tool_record_redaction.py`、`tests/test_acc_b_redact_stream.py`、`tests/test_acc_f_07_stream_redaction.py`、`tests/test_acc_f_25_tool_end_redaction.py`、`test_sr_c_redact.py`、后台分页/内容版本测试；前端 `npm test`（含 `design-guards`/visual-guards/tokens/phase4a1）、`npx vue-tsc --noEmit`。它们存在、可作为后续 Lead 批准单文件实验的候选；这些文件部分会落 temp SQLite，不能简单标为 C 可跑。**C 未运行也未授权别人代替执行全量**。
- **C6 性能测量**：未测量，未编写或运行性能阈值实验；仅在 findings 提议后续可复现的本地大型临时夹具/in-process 实测与夜间 vs PR 分层，不能从现在存在的小 fake 测试给数值。
- **判断边界**：只是静态代码/规则观察与小合成单元测试。工作树非干净初始（`?? docs/audits/`），根冻结 HEAD 未变；其它被引用的外部 History 如 A 的 `RADII.focus` 冲突仅作为 A 初证待复核，不称 C 已实测。

## 4. 本次 C 写入文件/复现

- [inventory/enforcement-matrix.csv](../inventory/enforcement-matrix.csv)：82 数据行（77行R键及5行AUDIT-C6；71不同键），66 个 canonical rule 全部挂接/未遗漏；每行列明 level、机制、证据 refs、范围、未核验项；C2/C4/C6 同 rule 可多主题行不重复计规则。`evidence/enforcement-summary.json` 保存**程序生成的实际计数**：按用户 v2 等级行计数 **E2 23/E1 9/E0 0/J 22/U 28，E3 0**；每规则首 C 行 E2 15/E1 3/E0 0/J 21/U 27；每规则最有利行 **C原表原始输出为 E2 17/E1 2/J 20/U27**；Lead最终把5个C6非评测成果拆为独立AUDIT-C6后，C规则行归并分布为 **E2 16/E1 3/J 20/U27**（rules表最终）。最终机器输出以 [enforcement-summary.json](enforcement-summary.json) 中levels_rule_max_positive及rules.csv为准；17/2是C原交接原始记录，不作现行最终计数。不是保护覆盖率。E3=完整保护标准下未证实任何一条全覆盖，故0；CI 执行文档检查的 E2 是因为覆盖仅为部分约束，不是因缺持续发布路径而否定 E3。
- [findings/automation-coverage.md](../findings/automation-coverage.md)：覆盖范围、E 口径、逐 C1–C6 证据/边界/未来检测方案。
- [scripts/agent_c_enforcement_matrix.py](../scripts/agent_c_enforcement_matrix.py)：C 复现 CSV/summary 的脚本；只用 stdlib + git 断言 HEAD + 读规则 JSONL；不测试、不改业务代码、不接 CI。运行 `python scripts/agent_c_enforcement_matrix.py --repo <frozen worktree>` 写上述两正式文件。初始写盘时该脚本两次调试：1) 字符串中未转义 `'` 致 SyntaxError、2) 文档字符串在两行 docstring 后 `from __future__` 顺序 SyntaxError；都修正后 **exit 0**（subprocess 调用的输出为标准 JSON，见 summary）。这两次报错是 C 生成器修正，不是仓库测试失败，没有写生产代码；最终脚本在冻结基线输出成功。收尾按 Lead 统一口径修订评级时，本地编辑曾因匹配检查报错（未写盘）、一次生成器 filler/row 中间版本报 StopIteration；恢复并重跑后 exit0，正式 CSV 为 **82 行、66 个不同 rule、无空 rule、E3=0**；这些是生成器调试不影响原仓测试。
- 只写了允许的 `docs/audits/agent-guidance-phase1/` 下 inventory/evidence/findings/scripts 的分配文件和 `_work/c/` 临时目录；未改既有源码、文档、依赖、迁移、git 配置、共享对象；没有提交/push/PR。`_work/c/tmp` 已清空（删除了本次 pytest 的 `data-gym-cache`）；未删除任何既有文件。