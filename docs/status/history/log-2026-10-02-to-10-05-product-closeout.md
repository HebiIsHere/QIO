<!--
历史归档 A09 — log-2026-10-02-to-10-05-product-closeout.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 2939–3657 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="log-product-closeout-phase2-20261002"></a>

## 本轮变更：产品化收尾（2026-10-02 第二阶段）

第一轮把「工程能力本身」修对了；这一轮的目标是把它变成**用户可用、可发布、可持续维护**的状态。
没有重新设计已经稳定的系统（worker 协议 / sandbox 执行语义 / 记忆派生 / 检索排序核心一行未改，除非新测试证明回归）。

<a id="h3-2944"></a>

### 一、发布与安装包：安装 E2E 第一次真跑（P0）

`scripts/install_e2e.py` 在**独立安装目录 + 全新空数据目录**下跑完整链路，**43 条结果 / 40 PASS / 0 FAIL / 0 SKIP**：

安装 → 安装目录清单（8 个文件）→ 内置模型与 `model_manifest.json` 逐文件核对 →
**启动安装目录里的 sidecar**（白名单环境，不继承开发变量）→ `/api/health` 200 且回答者就是那个 exe →
离线假厂商 + 保存凭据 → 真实 turn → 工具开发全链（create_tool → dev_write_file → dev_run_tests 2/2 → dev_submit_tool）→
两次审批（tool_execution / tool_create）→ 注册 → 调用（`{"sum": 5}`）→ 工具记录 →
**重启后**任务状态 / 授权 / 已注册工具仍可用（`{"sum": 42}`）→ 重装保留用户数据 → 卸载清空安装目录且保留用户数据。

安全设计：**诱饵实验**（把「既有安装」指向诱饵目录 + 会留痕的假卸载器，跑真安装器，验证假卸载器没有被执行）；
整轮 D:\QIO 既有安装逐文件 sha256 未变，注册表已还原。完整记录见 `docs/e2e-install-2026-10-02.md`。

**上一轮「静默安装装不上」的根因不是安装器逻辑**：读上次构建真正用过的 `installer.nsi` + 现场编译最小探针证明
`INSTALLMODE=currentUser`（不弹 UAC）、传了 `/D=` 就不受既有安装影响、**静默模式下自定义页回调根本不被调用**。
真凶是参数形式：`/D=` 必须最后且**不能带引号**，而 Python 传列表会给含空格路径加引号。

<a id="h3-2961"></a>

### 二、发布闸门：现在是硬阻断，且有历史

- `scripts/publish_release.ps1` **先过闸门再发**，不过就 `throw`（有意做成硬阻断，不要改成 continue-on-error）。
- 闸门结果**落库**：每次运行追加一条 JSONL（时间 / commit / 版本 / 逐项状态 / 安装包 sha256）到
  `docs/releases/release-history.jsonl`，并与上一条比较（新通过 / 新失败 / 一直失败）；`--history` 读回。
- 当前真实状态：**共享 `dist/` 仍然停在「不要发布」** —— `sidecar.fresh` 报红（那个包是 2026-09-29 打的，
  里面是更早构建的后端）。这正是这条闸门存在的意义。

<a id="h3-2969"></a>

### 三、这一轮**没有**达到发布级别（诚实结论）

三个独立拦路项，都不在本轮可解范围内：

1. **产不出被应用信任的更新签名**：`dist/qio-updater.key` 是**口令加密**的（`tauri signer sign -p ""` →
   `incorrect updater private key password`，内层写着 `rsign encrypted secret key`），口令不在本机。
   没有伪造 `.sig` / `latest.json` —— 未签名产物走**显式标记**通道（名字带 `UNSIGNED-TEST`、不写签名、
   附 `UNSIGNED-TEST-NOTICE.txt`），闸门会如实报 `latest.json` / `installer.sig` 两项不通过。
2. **安装/卸载的注册表登记没验过**：本会话的子进程拿不到写注册表权限（`WriteRegStr` / `DeleteRegKey` 静默失败），
   「控制面板里出现/消失」这件事无法在本机验证。
3. **界面层一步没走**（Tauri WebView 没有 CDP）：图形向导、界面审批、界面卸载复选框等 6 步必须人工，
   已逐条写进文档，不当作通过。

另外：**第三方依赖安装链路**因为铁律禁止联网测试而跳过（不是通过）；**应用内更新**完全没验。

<a id="h3-2984"></a>

### 四、用户可见的两项前端能力

- **重启后的未完成消息有恢复入口**：后端早就有 `interrupted_turns` / `resend` / `dismiss`，前端以前只消费
  `interrupted_approvals`，于是用户看到的是「我说过的话不见了」。现在有常驻一行入口，展开显示原文 / 中断时间 /
  人话原因，可「继续发送这条」或「忽略」，多条时可「全部忽略」。**不自动重发**（避免重复调用模型/工具/改文件）。
  真实证据：真后端重启路径（queued/running → interrupted）、连点三次「继续」只发 **1 个**请求、
  真实 409 有可读回执、completed/cancelled/notify 不出现、出现与展开都**不抢焦点**。
- **一轮为什么等这么久，用户看得懂**：助手消息下可展开耗时分解，按**用户语义**分类
  （排队 / 准备环境 / 上下文准备 / 记忆检索 / 模型 / 工具 / 等待确认 / 保存 / 记忆整理 / 其它），
  不出现内部阶段名（未知阶段落进「其它」，原名只在开发者模式显示）；嵌套按独占时间算不重复计；
  `residual_ms` 如实并入「其它」。**真实开发库里的 7 条旧 turn 没有 phases 列**，所以降级路径不是假想：
  旧数据显示「总耗时 8.4 秒，但这次没有分阶段记录」。隐私侧做过扫描与敌意实验：`phases` 不含路径/密钥/用户原文，
  面板只消费 `phases`。

<a id="h3-2998"></a>

### 五、工具隔离：从「只有声明」到两项真实内核强制

`backend/src/agent/tools/isolation.py` + 对 `sandbox.py` 的**纯追加式**接入（worker 协议 / env 白名单 / 输出上限 /
进程树清理语义 / docker 路径一行未改）：

- **Job Object**：内存 1 GiB、活动进程 32、`KILL_ON_JOB_CLOSE`。实测：超限分配 → `MemoryError`；连拉 5 个进程 →
  4 个 `WinError 1816 配额不足`；关句柄 → worker 与孙进程都不在了。
- **低完整性（MIC）降级 —— 默认关闭（`QIO_TOOL_LOW_INTEGRITY=1` 打开）**：机制本身实测有效
  （对照组可写 `user_files` / QIO 数据目录，降级后两者 `WRITE-DENIED PermissionError`）。
  **但它在 Windows CI（普通完整性 runner）上把 8 条用例打红了**：降级一旦真正生效，
  工具连**自己的一次性 scratch 目录**与 mock 夹具目录都写不进去 —— 标签没有可核实的落地。
  因此现在默认关闭，只在显式打开时启用；打开时会先**读回核实**标签，核实不了就跳过降级（fail-safe）。
  「默认生效的真实强制」目前**只有 Job Object 这一层**。

**仍然没做到的（明确写清，不改文案假装安全）**：网络**未隔离**；读**未隔离**（知道路径就能读）；
AppContainer 本机被拒（`0x80070005`，需提权）；受限令牌启动路径需要改 sandbox 启动方式，留作下一阶段；
Job 只收容「指派之后创建」的后代（真实执行流程没有这个窗口，已用时序用例锁住）。
**受限子进程不是安全沙箱**这句话依然成立。

<a id="h3-3017"></a>

### 六、跨话题召回：三方案实测都不达标，默认保持不变

先把问题量化：语料从 10 条扩到 **46 条 / 7 子类**（每条带 note）。真实 ONNX 下跨话题
**R@1 0.065 / topic@1 0.435 / topic@5 0.804**，普通集 R@1 0.847 未变。

缺口分解（这一步改变了结论方向）：底层召回可见 31/46 → 进候选池 14/46 → 进 top-5 10/46；
即 **15/46 在召回阶段就找不到**，只有 4/46 属于「进池却没排上」。

| 方案 | 跨话题 R@1 | topic@1 | 普通集 R@1 |
| --- | --- | --- | --- |
| 现状 | 0.065 | 0.435 | 0.847 |
| A 查询改写 | 0.022 | 0.413 | **0.444**（双向变差） |
| B 话题指纹扩候选 | 0.065 | 0.435 | 0.847（等价，无收益） |
| C 关系扩展 | 0.065 | 0.413 | 0.847（无收益） |
| O oracle（直接给正确话题） | **0.065** | **0.435** | 0.847 |

oracle 那一行最有信息量：**把正确话题直接喂进去，top-5 一点没变** → 瓶颈不在候选生成，也不在排序层缺维度。
`CrossTopicPolicy` 的三个开关**默认全关**（现状行为逐位不变）。结论与两次踩坑（指纹文本召回会让普通集崩到 0.347；
指纹摘要里可能装着答案）都记在 `backend/evals/EXPERIMENTS-CROSSTOPIC.md`。

<a id="h3-3037"></a>

### 七、长期测试体系与自身回归

- **护栏做了红绿对照**（以前从没做过，等于不知道护栏是否抓得住）：话题阈值改回 0.7 → 2 条红；
  边界否定句护栏失效 → 误切从 0 变 3、2 条红；注入真循环导入 → 2 条红 + 1 条 ERROR。全部恢复后绿。
- 话题语料 104 → **118 条**（`git diff --numstat` = `14 0`，只增不改），新增多轮上下文 14 条；真实 ONNX 复算
  `acc 0.8983`（12 条旧误判逐条未变）。边界 44 条标定值与「语义切分不接线」都被钉住。
- 修掉 `scripts/check_docs.py` 一个静默缺陷：扩展名候选顺序让 `.jsonl` 被截成 `.json`，所有 `.jsonl` 路径永远误报不存在
  （并给它加了自身回归测试）。长期体系说明见 `docs/longterm-testing.md`。
- **CI 真抓到一个真缺陷**：`scripts/release_gate.py` 在 cp1252 的 Windows runner 上第一条中文 print 就 `UnicodeEncodeError`，
  闸门根本没跑完 —— 已修并加回归用例。

<a id="h3-3048"></a>

### 八、这一轮新发现的产品缺陷

- **冻结后端的访问日志被我们自己的日志打码工厂打坏（已修）**：`backend/src/agent/trace/redact.py` 为了避开
  「打码误伤消息模板」先合成消息再 `record.args = None`，而 uvicorn 的 `AccessFormatter` 要**按位置解包** `record.args` ——
  安装包里的后端每处理一个请求就往 stderr 打一条 `TypeError: cannot unpack non-iterable NoneType object`，
  访问日志整条丢失（请求仍 200，所以自动化测试没抓到）。修法：args 按叶子打码且**容器形状与简单类型不变**，
  模板只在「%-指令数量不变」时替换。验真：真 uvicorn 打 `/api/health` → 日志错误 0 条、正常访问日志 1 条。
- **卸载不清理 `HKCU\Software\qio\QIO`（未修）**：`installer.nsi` 只在勾选「删除应用数据」时才删这个键；
  下次图形安装会用 `RestorePreviousInstallLocation` 指向已删目录。属打包脚本改动，待排期。
- **onefile 子进程可能成孤儿（待确认）**：PyInstaller onefile 的服务子进程不随引导进程退出，
  壳异常结束时可能留下孤儿 sidecar 并锁住安装目录里的 exe。需要专门实验，未列入本轮结论。

---

<a id="log-product-closeout-phase3-20261003"></a>

## 本轮变更：第三阶段（2026-10-03）——把「已知但没答案」的问题变成有答案

这一阶段不新增功能，只处理第二、三阶段已经暴露、并且**现在可以明确推进**的剩余问题。
凡是实验没证明有效的方案一律不上线；凡是环境无法验证的一律不写成完成。

<a id="h3-3067"></a>

### 一、后端进程生命周期：孤儿是真的，但壳里已有修复，且它依赖时序

- **进程模型**：onefile 是 **launcher + child**，**真正监听端口的是 child**；两者 `ExecutablePath` 完全相同，
  所以按名字/路径都分不出父子（这正是「按进程名杀」会误伤的原因）。
- **孤儿真实存在**：只结束 launcher → child 仍在、端口仍开。
- **但壳里的 Job Object 是真的生效**，而且**不是竞态**：child 比 launcher 晚 **1.2~2.3 秒**才创建
  （launcher 要先解 55MB 压缩包），而 assign 在 `spawn()` 返回后毫秒级完成 → **10/10 次都赶在 child 创建之前**，
  收容成功；关掉 job 句柄后无残留、端口释放。
- **反证（重要）**：等 child 出现再 assign → child **逃逸**，关 job 后它继续监听。
  也就是说「assign 必须紧跟 spawn」是修复的一部分，已写成代码注释 + 单测钉住。
- **本轮发现的真实缺口**：job 建不出来 / assign 失败时，代码注释写着「退出仍有 taskkill 兜底」，
  但 `RunEvent::Exit` 里只有 `child.kill()`（只杀 launcher）—— 兜底当时**只存在于注释里**。
  已接上：job 未生效时按 **pid 结束整棵树**（`taskkill /PID <pid> /T /F`，5s 硬超时），
  **绝不按进程名杀**。
- **更新/卸载影响**：运行中的 `qio-backend.exe` **可以改名，但不能删除、不能原地覆盖**
  （WinError 5 / EACCES）—— 这正是安装器历史上 `Can't write` 的形状。**端口关 ≠ 文件没被锁。**
- **CI 门槛**：`--case 2`（孤儿形状）与 `--case job`（Job Object 时序，含延迟 assign 的反证）已进 CI。
  注意一个教训：**采集脚本本身不能当门槛** —— 它跑完 `return 0`，进程模型退化了照样绿；
  所以另写了一个断言检查器（非 0 退出 = 步骤红，失败时发 `::error` 注解）。

<a id="h3-3087"></a>

### 二、安装与卸载：安装信息与用户数据已经分开

- **普通卸载残留 `HKCU\Software\qio\QIO`（安装位置）已修**。修法是在新增的 NSIS 钩子
  （`frontend/src-tauri/nsis/installer-hooks.nsh`，通过 `installerHooks` 挂载）里：
  清掉安装位置与 `Installer Language`，并用 `DeleteRegKey /ifempty` **保留 `DbBaseline`（用户状态）**。
  选钩子而不是 fork 900 行的模板 —— 后者会把每次 Tauri 升级变成人工合并。
- **卸载器只收「本安装实例自己的」sidecar（2026-10-03 P4-A 修复）**：
  以前钩子写的是 `CheckIfAppIsRunning "qio-backend.exe"` —— 按**可执行文件名**找当前用户的进程，
  两份 QIO 安装并存时卸载 A 会连 B 的 sidecar 一起杀（**已用改动前产物实测复现**，见 `docs/e2e-install-2026-10-02.md` §15）。
  现在改成按**所有权记录**：
  * 外壳在安装目录写所有权记录（schema=1）：自己与后端的 `pid` + **进程创建时间**
    （Windows FILETIME，100ns）+ 映像路径。三者同时匹配才算「就是当时那个进程」→ 抗 PID 复用；
    文件名**本轮起改为按实例区分**：权威记录是 `sidecar.lease.<shell_pid>.json`，
    同时仍写一份旧的 `sidecar.lease.json` 作兼容镜像（卸载钩子与既有脚本只认旧名；
    旧名已被另一个活实例占用时不覆盖）。理由与多实例语义见文末「跨进程共享资源」；
  * 卸载钩子调同源的 `qio-uninstall-helper.exe`（`frontend/src-tauri/src/ownership.rs` 是两个二进制
    **共用的一份实现**）：记录对得上才动手（先 WM_CLOSE 让外壳自己按 job 收树，超时才 `taskkill /PID`），
    对不上就**什么都不动**（exit 3）；
  * 帮助程序缺失 / 起不来 / 判定不了 → 直接往下走，**绝不回退成按名字杀**。宁可留下删不掉的文件，
    也不误杀别人的进程（「宁可不杀」写进了契约）。
  顺带发现并修掉第二条连坐路径：模板卸载段里还有一处 `CheckIfAppIsRunning "qio.exe"`（同样是按名字，
  静默卸载直接杀当前用户**所有** qio.exe）。被杀的那个壳持有 Job Object（KILL_ON_JOB_CLOSE），
  它一死 → job 关闭 → 它那份安装的 backend 也一起死。Tauri 的 `installerHooks` 只能追加宏、
  **不能替换模板里已有的语句**，所以在构建期做一次**机械、可验证、幂等**的模板补丁：
  `scripts/patch_nsis_template.py` 把那一处换成 `!insertmacro QIO_CloseMainExeIfOwned`
  （守卫定义在 `frontend/src-tauri/nsis/qio-ownership.nsh`：先 `--check-only` 问「本实例的壳在不在」，
  在才 `--close-installation --allow-main-exe` 收自己的壳；不在就什么都不做）。补丁由
  `scripts/build_nsis_with_patch.py` 夹在「Tauri 生成 `installer.nsi`」与「makensis 编译」之间执行：
  用**原子替换**写回（就地写会让 makensis 读到写了一半的文件，实测报 `Invalid command: "!either"`），
  并且钩子里有**编译期门禁** —— `!ifndef QIO_OWNERSHIP_PATCHED` 就 `!error` 中止编译。
  于是「补丁到底进没进产物」是编译期事实：**构建成功 = 补丁一定生效**，没打上补丁的构建会直接失败
  （包装脚本还会重试几次；不看产物字符串 —— NSIS 用 LZMA 压整包，字符串搜不到，会得到假阴性）。
  发布闸门 `uninstall.contract` 会把「钩子又按名字杀」「缺守卫宏」「缺编译期门禁」都判红
  （自检里各有一条用例）。
- **CI 上现在是硬断言**（`install e2e (windows-latest)` 任务）：安装信息写入 → 普通卸载后
  卸载登记被移除、安装位置被清掉、**合成 `DbBaseline` 仍在**、安装目录清空、用户数据保留、
  运行中的 sidecar 被卸载器收掉。注册表这条路径在本机**永远无法验证**（子进程写不了注册表，
  如实记 NOT VERIFIED），由 runner 覆盖。
- **日志通道曾经是坏的（2026-10-03 本机实测并修掉）**：安装态下 tauri-plugin-log **完全初始化失败**
  （`failed to initialize plugin log: 拒绝访问 (os error 5)`），`qio.log` 一个字都没有。
  根因不是权限：`Builder::new()` 的默认 targets 是 `[Stdout, LogDir]`，而 `.target()` 是**追加** ——
  那个默认 `LogDir` target 初始化失败就把整个插件拖死，跟我们自己加的 target 成不成没关系
  （两个变体报的错一模一样）。改用 `.targets([...])` **替换**默认列表，并按
  「数据目录文件 → 插件默认日志目录 → 控制台」顺序兜底，每个失败原因都留档。
  实测：正常启动后 `$QIO_DATA_DIR\logs\qio.log` 有内容，且含 `已写 sidecar lease：shell pid … / backend pid …`。
- **归属记录写失败 = fail-closed（2026-10-03 实现并实测）**：写不下 lease 时**绝不留下后台**。
  处理顺序：留明确原因（`<QIO_DATA_DIR>\qio-startup-error.txt` → `<install_dir>\qio-startup-error.txt`
  → stderr，首行稳定标记 `QIO-LEASE-WRITE-FAILED`；同一段也进日志的 [ERROR] 行）→ 用 job
  `TerminateJobObject` 收掉**本次启动的后台** → 退出码 1。GUI 下默认弹一次错误框，
  `QIO_STARTUP_ERROR_DIALOG=0` 关掉它（无人值守/自动化环境用）。
  为什么必须 fail-closed：那条路的终点是「卸载时无法确认归属 → 宁可不杀 → 安装目录删不干净」，
  而且用户拿不到任何指向真因的线索。本机实测（把 `sidecar.lease.json` 做成目录制造真实写失败）：
  exit=1、原因文件首行 `QIO-LEASE-WRITE-FAILED`、安装目录里**没有** `qio-backend.exe` 残留。
- **卸载残留 python-runtime（2026-10-03 实测 + 已修）**：装完用一次依赖型工具再卸载，
  会残留整个 `<安装目录>\python-runtime`（33.9MB）。根因不在卸载器逻辑：
  Tauri 的卸载段只删**登记过的文件**（逐个 `Delete`），最后只做一次**非递归**的 `RMDir "$INSTDIR"`；
  而 venv 与工具用的都是安装包自带解释器，stdlib 就在 `python-runtime\Lib` 下 ——
  import 时生成的 `__pycache__` 就是"安装器没登记过的文件"，整个目录因此删不掉。
  两层修：
  * **根治**（backend）：`tools/tool_envs.py::_clean_env` 给所有 python 子进程钉
    `PYTHONDONTWRITEBYTECODE=1`，安装目录里不再长出字节码（有单测守）。
  * **兜底**（NSIS POSTUNINSTALL 钩子）：`RMDir /r "$INSTDIR\python-runtime"` +
    清掉 `sidecar.lease.json`、按实例的 `sidecar.lease.*.json` 与它们的临时文件等运行期文件，
    再重试一次非递归 `RMDir "$INSTDIR"`。
    **不做** `RMDir /r "$INSTDIR"`（用户可能把 QIO 装在别的目录旁边，整棵删会连带删别人的东西）。
- **"界面静默消失"的真因：不是产品缺陷，是"程序放在带沙箱 ACL 的工作区目录里"**（2026-10-04 定位）
  现象：窗口建出来（class `Tauri Window` / title `QIO` / visible）后 1~9 秒被销毁、进程继续活着、
  `qio.exe` 从不生成 `msedgewebview2.exe` 子进程、`EBWebView` 零文件变动，同时产生
  `msedgewebview2.exe` APPCRASH（`msedge_elf.dll`，异常码 `0x80000003`）。
  **定位过程（同一份二进制、只换目录）**：
  * `C:\qio-probe`、`C:\qio test\app`、`C:\Users\zxy\Documents\qio-probe-app`、`Desktop`、`D:\` → 窗口**全程存活**；
  * 只要放在 `C:\Users\zxy\Documents\Front agent\...`（本会话的工作区根）下面 → **1~1.5 秒就死**；
  * 复制品 `.probe-app`（内容与能跑的副本逐字节相同、只换了父目录）→ 也死；
  * 换 CWD（用工作区目录当工作目录、但 exe 在干净目录）→ 能跑 → **是 exe 所在目录，不是 CWD**。
  机制：工作区根目录带**沙箱 ACL** —— `ADMIN\CodexSandboxUsers:(OI)(CI)(M)`、
  `Mandatory Label\Low Mandatory Level:(OI)(CI)(NW)`（低完整性、禁止向上写）、
  `Everyone:(CI)(DENY)(DC)`（拒绝删除子项）。放在其下的可执行文件因此继承低完整性标签，
  WebView2 的宿主进程在这种文件上起不来（Chromium 沙箱直接崩）。
  **这与产品无关**：用户真实的 `D:\QIO` 安装、以及任何普通目录都正常（0.1.10 装在那里一直能用）。
  这也解释了为什么"重装/回滚 WebView2、`--no-sandbox`、`--disable-gpu`、换 profile、
  换 `WEBVIEW2_USER_DATA_FOLDER`、脱离我的进程树"全都无效 —— 试的方向从一开始就错了。
  教训（写给下一个在本工作区里跑桌面验证的人）：**桌面/E2E 验证必须把被测程序放到工作区之外的
  干净目录**（例如 `C:\qio-verify`），否则会得到"产品坏了"的假结论。
  **没有**在本轮加"窗口没了就报错退出"的看门狗：写好了但唯一一次正向实验被外部误杀，
  没验证过失败路径就不进发布（补丁留在 `.build-tmp/window-diagnostics-and-watchdog.patch`，下一轮再做）。
- **安装后完整使用过程：四步全过（2026-10-04 真桌面；② 在干净目录下补验）**
  §17 里那次（包 `f46ea483…`，`PASS 53 / FAIL 4`）的 4 条 FAIL 全部来自上面那条工作区沙箱假象：
  把同一份构建放到 `C:\qio-verify` 重跑，**第 ② 步也过了** ——
  窗口出现 → lease 写出（`install_dir=C:\qio-verify`，shell/backend 的 pid 与 exe 逐项一致）→
  给主窗口发 1 次 `WM_CLOSE` → **外壳自己退出（exit=0）、lease 被删除、零残留进程**。
  详见 `docs/e2e-install-2026-10-02.md` §17.8。
  * **① lease 内容：全绿** —— install_dir 对；shell/backend 的 pid + 创建时间 FILETIME + exe 与
    **独立枚举**（Toolhelp/`GetProcessTimes`/`QueryFullProcessImageNameW`）逐项一致；
    安装目录里 2 个活动进程全部能被 lease 解释；lease 不含令牌；日志里记了本次写入。
  * **② 正常退出 → lease 清理：NOT VERIFIED（本机没有时间窗）** —— 窗口存活 0.1~7.6s，
    而 lease 写出在 8.0~8.7s，**两者不重叠**；对照实验：窗口一出现（t=0.06s）就发 WM_CLOSE，
    外壳**一直没退**（启动期主线程被 WebView2 初始化挡住，消息根本没被处理）。
    按纪律**没有**用 taskkill 凑过 —— 这条要等窗口寿命问题（见上一条，机器侧 WebView2）修好后重跑。
  * **③ 保持开着直接卸载：修复后全绿** —— `S3-010 … 目录存在=False；残留=无`；本次安装的壳+后台被结束、
    用户数据目录**逐字节不变**、诱饵进程与第二份安装（进程 + lease 原文）**一个都没被动过**。
    （中间轮在旧包上残留 `python-runtime` → 见上面那条修复。）
  * **④ lease 写失败：全绿** —— exit=1、`QIO-LEASE-WRITE-FAILED` 在原因文件与日志、后台被收掉、零残留。
- **仍未验的（别读成"全绿"）**：
  * 本机：受限令牌下安装版外壳起不来（旧签名是 log 插件 panic；把日志插件改到 `.setup()` 里注册后
    不再 panic，但本机仍走不到写 lease 那一步）；
  * windows runner（CI run 37088404384 的 coinstall 步骤实测）：外壳进程起来了、120s 内没写
    `sidecar.lease.json`、也没有任何日志输出 → 断言按"不是已知沙箱签名"记 **FAIL**
    （10 PASS / 4 FAIL，原始行：`C-020-A/B 外壳没有写出 lease（exit=None）；日志尾部=（空）`）。
  * 代码层线索：Tauri 的 setup 回调是在事件循环 `RuntimeRunEvent::Ready` 时才调用
    （tauri `app.rs:1424`），Ready 之前不会有 setup 里的日志、也不会有 lease —— 所以最像
    「事件循环没到 Ready」（runner 会话/窗口站差异）或「Ready 之前的初始化卡住」，
    **不是**已证实的写 lease 逻辑错误。
  * 下一步诊断（未做）：① 在 setup 首行与写 lease 前后各留一条可外部观察的痕迹，或让 E2E 把应用日志
    （`%APPDATA%\qio\logs\qio.log` / `$QIO_DATA_DIR\logs\qio.log`）打出来，先定位卡在哪；
    ② 在一台真桌面机器上手工验「启动 → lease 出现 → 退出 → lease 消失」。
  * 因此 `coinstall` **没有**挂进 CI 门禁（挂上去只会让 main 一直红，且红的原因与被修的 Bug 无关）；
    判定逻辑与整条验收脚本仍在 `scripts/install_e2e_multi.py`（`--stages coinstall`），
    本机跑出的 31 PASS / 0 FAIL 与「改动前产物 FAIL」的对照见 `docs/e2e-install-2026-10-02.md` §15。

<a id="h3-3206"></a>

### 三、发布闸门：按实际产物判定，不再只看源码配置

以前闸门的 `bundle.config` 只读 `tauri.conf.json`，而构建期 `--config` 覆盖（例如关掉
`createUpdaterArtifacts`）它看不见 → 未签名产物在这一项上**假报 PASS**。现在：

- 新增 `updater.artifacts`（**按实际产物**判定签名）、`build.manifest`、`repo.commit`、`uninstall.contract`；
- 新增 **WARN** 状态：查到了、如实说，但不构成「不要发布」（历史比较里单列）；
- `bundle.config` 口径收窄为「只看源码配置」，不再假装能代表产物；
- 构建产出 `<installer>.build.json`（commit / version / 两个 sha256 / overrides / signing state），
  **闸门知道自己正在检查什么**；
- 自检扩到 8 个用例（缺卸载钩子、钩子删用户状态、manifest 串包……都必须变红）。
- **签名仍然 `BLOCKED BY SIGNING CREDENTIAL`**：没有口令，就不伪造 `.sig` / `latest.json`。

<a id="h3-3219"></a>

### 四、工具隔离：判据升级了，所以结论仍然是「默认关闭」

上一阶段低完整性被默认关闭，但**没有人知道为什么在某些环境失效**。本轮的答案：

- **`SetNamedSecurityInfoW` 返回 0 但标签根本没落上**（读回 `S:AINO_ACCESS_CONTROL`）——
  旧代码只信返回值就降级，这才是上一阶段 CI 8 条红的根因；`icacls /setintegritylevel` 才真的落标签。
- **判据升级**：**「标签读回 Low」只是必要不充分条件**。CI runner 的真实完整性是 **High**，
  即使标签读回 `S:AI(ML;OICI;NW;;;LW)`、令牌读回 Low，工具写自己的 scratch **仍然被拒**。
  充分条件是**一个真的 Low 进程能写那个目录** → 因此加了「真实 Low 写入探针」，探针不过就整体不降级。
- **真正执行工具的进程不是被降级的那个**：`.venv/Scripts/python.exe` 是 uv 的 **trampoline**
  （它再起一个真解释器，工具代码跑在子进程里）。只处理被 spawn 的 pid，两层强制一起逃逸。
  已改成递归枚举整棵后代、逐个降级 + 指派 job + 读回核实，**核实不到就不许声称**。
- **结论：仍然默认关闭**。可判定条件是「一个真的 Low 进程能写工具的工作目录」；
  只有探针通过的机器才生效，默认那一层 Job Object 不受写权限影响。
- **诚实缺口**：High 环境下「标签读回 Low 却写不进去」的**内核级原因没有追到底** ——
  本轮做到的是**可判定 + 自动 fail-safe**，不是解释清楚。
- **网络**：只给工程判断（容器 / AppContainer / WFP 三条可行），**未实现**；
  并且明确写了 monkeypatch / 环境变量 / 提示词**都不算**网络安全隔离。
- 文案审计：前端与文档里与隔离相关的表述**未发现越界**（仍严格区分「QIO 不给」与「OS 阻止」）。

<a id="h3-3239"></a>

### 五、安装版第三方依赖工具：一个真实的产品级缺陷（本轮最重要的发现）

**缺陷**：安装版 QIO **完全无法为带第三方依赖的工具准备环境**。根因是 `ToolEnvManager.base_python =
`sys.executable`，冻结后它就是 `qio-backend.exe`；于是执行 `qio-backend.exe -m venv <dir>` ——
后端只认 `--tool-worker`，参数被忽略，**又启动了一个后端**（真机上会悄悄跑到 600s 超时），
而 `_clean_env()` 又把 `USERPROFILE/HOMEDRIVE/HOMEPATH` 清掉，于是它死在 `Path.home()`。

**修复**：非冻结态行为不变；冻结态**绝不使用 `sys.executable`**，按 `QIO_PYTHON` → Windows `py -0p` →
`PATH` 找，并要求 major.minor 与后端一致；找不到时给出**可行动的明确失败**（「需要 Python 3.11，
可用 `QIO_PYTHON` 指定」）且**一个子进程都不起**。`_clean_env()` 保留 home 变量
（子进程不是安全边界，缺 home 只会让工具炸）。

**修好之后，在真实安装产物上跑通了完整链**：依赖审批 → 环境创建 → 安装并锁定（`six==1.17.0` + sha256）→
测试 → 注册 → 调用 → **重启后仍可调用且版本一致** → 删除环境后**明确进入「需要重新准备」而不是静默换环境** →
重建后仍是同一批锁定版本 → 离线（近似）再调用正常。**21 PASS / 0 FAIL**（1 WARN、1 NOT TESTED）。

**2026-10-03 P4-B 已把「要求用户自己装 Python」这条产品级缺陷修掉**：安装包现在**自带**一份 Python 运行时。

- **产物**：`scripts/build_runtime.ps1` 用 `uv python install <ver>` 取官方 CPython（python-build-standalone），
  裁剪掉 `tcl/`、`include/`、`libs/`、`Lib\test`、`idlelib`、`tkinter`、所有 `__pycache__`、
  `site-packages` 里的 pip/setuptools/`_distutils_hack`（以及会报错的 `distutils-precedence.pth`），
  **保留 `Lib\venv` 与 `Lib\ensurepip\_bundled`**（`-m venv` 的离线 pip 就来自这里）→ **33.9 MB / 726 个文件**。
  脚本带 4 项自检（产物解释器能跑 / `-m venv` 建得出 / venv 内 `pip --version` 可用 / major.minor 一致），
  任何一步失败就 exit 1（坏运行时绝不当成功产物）。
- **版本唯一来源**：`scripts/python-version.txt`（仓库根另有 `.python-version` 给 uv 用，两者必须一致）。
  冻结后端与自带运行时必须是**同一个 major.minor**：后端按 `sys.version_info[:2]` 记环境身份，
  `ToolEnvManager._prepare` 会拒绝不一致的环境。`build_sidecar.ps1` 现在会**先核对再打包**，不一致就明确失败。
- **解析顺序**（`tools/tool_envs.py::_resolve_base_python`）：`QIO_PYTHON`（显式，优先级最高，不匹配就明确失败）
  → **`QIO_BUNDLED_PYTHON_DIR`**（外壳在冻结态把 `resource_dir()/python-runtime` 交下来）
  → 冻结态 `py -0p` / `PATH` → 非冻结态 `sys.executable`。自带运行时存在但版本不对时**明确失败**，
  不会静默换成本机碰巧有的解释器。
- **打包**：`tauri.conf.json` 的 `bundle.resources` 增加 `resources/python-runtime → python-runtime`；
  `build_installer.ps1` 把「生成运行时」排在「打包」之前，缺运行时即构建失败（与缺模型同一口径）。
- **验收（2026-10-03，第 2 步）**：`scripts/install_dep_e2e.py --no-system-python` 已接进 CI 的
  `install e2e` 任务（静默安装之后、替身 sidecar 之前）。CI run
  [37132457659](https://github.com/HebiIsHere/QIO/actions/runs/37132457659)（commit `bedd056`）在**真安装包**上
  **34 条 32 PASS / 0 FAIL / 1 WARN / 1 NOT TESTED**：先断言"此刻系统 Python 不可用"（where 探针 + `py -0p`
  都拿不到解释器，断言不成立直接 FAIL）→ 用 `<安装目录>\python-runtime` 建 ToolEnv（`pyvenv.cfg` 的 home
  就是它，3.11.17 == 冻结后端版本）→ 装 `six==1.17.0` → **真的调用**依赖型工具，返回版本 == 锁定版本；
  缺运行时的对照（D-110）仍是「可行动的明确失败、不静默换解释器」。本机私建 sidecar 的同口径复跑
  33 条 30 PASS / 0 FAIL。原始输出与口径（含"私建 sidecar 不是安装包"）见 `docs/e2e-install-2026-10-02.md` §18。
- **仍然诚实的两条**：① 依赖工具**首次装包要联网**（D-053 冷缓存实证：pip 从 files.pythonhosted.org 取回
  six 的 wheel）——发布口径只能写「无需另装 Python，首次使用时自动安装依赖」，**不能**写"离线开箱可用"；
  ② 这一轮把 docker 从 PATH 摘掉了（`--no-docker`，模拟没装 Docker 的用户机器）：run 37131520475 实测
  runner 自带 Docker（Windows 容器模式）时产品走容器路径并失败，所以**容器路径本轮没验**（D-060 NOT TESTED）。
  顺带发现一条待定位的问题：跑过解释器之后卸载会残留 `python-runtime`（CI 的 A-090/A-096 红，见 §18.7）。

<a id="h3-3286"></a>

### 六、话题与记忆：一个负结果 + 一个数据支持的修复

- **跨话题（负结果）**：把 46 条拆成 explicit(30) / implicit(16) 分别评估。
  「把目标话题当前状态当检索上下文」看着很好（explicit R@1 1.000），但**全部来自答案泄漏**
  （状态取最新记忆时 46/46 被判泄漏）；换成不含答案的同话题记忆后 **P2 比 P0 更差**
  （R@5 0.267 → 0.067）。**不满足上线条件，生产行为未改**。
  explicit R@1 0.100 / implicit R@1 0.000（implicit 查询里没有目标话题的任何线索，
  **如实保留，没有去猜用户指哪个话题**）。
- **无 embedding 时的 Topic 判定（已修，有数据）**：规则层分数实际只落在 **0~0.22**，而门槛是 0.2 →
  **假新话题 72.8%**。按真实量纲重新标定（`rules_*` 四项 = 0.02，onnx 与规则共用的门槛不动）：
  **acc 0.4237 → 0.8305、假新 0.728 → 0.185、切换召回 0 → 0.909**；分层 5 折一致（非过拟合）；
  onnx 路径与普通检索**逐字段未变**（curve eval 0.8983 不变、普通集 R@1 0.847 不变）。
  产品取舍记一笔：选择「宁可多建话题，不要乱并」—— 乱并的损害不可见且累积。

<a id="h3-3300"></a>

### 七、工程遗留

- **迁移不是原子的（真实可靠性缺陷，已修）**：`storage/db.py` 用 autocommit（`isolation_level = None`），
  此时 `with conn:` **不会隐式开事务** → 迁移中途失败/进程死掉会留下**半截 DDL**，而 `schema_version` 不推进。
  `migration 24` 是单条 `ALTER TABLE turn_traces ADD COLUMN phases`：ALTER 生效而版本行没写就**再也起不来**
  （`duplicate column name: phases`）。现在「本迁移的全部语句 + 版本行」在一个真实事务里，
  并对**已存在的对象**做窄口径自愈（只认 duplicate column / already exists，其它错误照旧抛）。
  实测：修复前 `partial_ddl_left_behind: true`、`crash_window_restart: raises`；修复后 small/medium/large
  三档全部 ok（large = 100k turn_traces / 500k messages / 169 MB，迁移 0.07s，数据与关键字段无变化）。
  顺带确认了**真实存量库**（本机开发库的 7 条 `turn_traces` **没有 `phases` 列**）确实停在 23 版，
  说明 24/25 就是存量升级路径，不是纸面迁移。
- **容器镜像清理（F1）**：新增 inventory / 引用判定 / 清理候选 / **显式**清理 + CLI；
  三道闸（只认自家 tag → **被注册工具引用的镜像绝不删** → 必须显式确认），拿不到引用表时保守拒绝。
  测试与**定点变异验证**（拆掉任一保护分支，对应用例必须变红）见 `backend/tests/test_container_images.py`；
  真 docker 路径由 ubuntu CI 的 `requires_docker` 用例覆盖（本机无 docker，如实记）。
- **TraceStore 写放大（F2，负结论）**：benchmark 四档规模（短 / 中 / 长 / 大量事件），单次成本只涨约 1.9x，
  与**同连接同 autocommit 的裸写**同量级（1.0–1.7x）→ 开销主因是 SQLite 每条语句的提交/写盘，
  **不是 TraceStore 的形状**。**结论：不重构。**
- **CI 升级（F4）**：actions 升到 Node 24 运行时（checkout v5 / setup-python v6 / setup-node v5 / setup-uv v7），
  最小改动、无 workflow 重写；CI 保持全绿。
- **测试可靠性**：`tests/test_events_bus.py::test_parallel_waits_for_all` 的**墙钟硬断言**在高负载下会假红
  （本轮在多个 agent 并发时真的红过）。改成相对断言（并行 < 串行 × 0.75），
  并用变异验证证明它**仍有区分度**（把并行改成顺序执行 → 断言必须失败）。

<a id="log-abandon-unfinished-dev-tasks-20261004"></a>

## 本轮变更：放弃未完成的开发任务 + 未完成任务列表滚动（2026-10-04）

**版本：** 本次改动随 **0.1.13** 发布，用户可见的说明见 `docs/releases/v0.1.13.md`。
已发布：GitHub Release `v0.1.13`（安装包 + `.sig` + `latest.json` 三个资产都上传），
应用内更新源 `https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json`
实测返回 `version = 0.1.13` 且 URL/签名结构正确；发布闸门 `scripts/release_gate.py`
本地可判定的项目全部通过（18 PASS / 0 FAIL，构建清单里的 commit 与本次发布的提交一致）。
**未验证的一段**：`latest.json` 里的下载地址走公共加速前缀 `gh.llkk.cc`（与 v0.1.12 完全相同），
这台机器连不上该主机（connect timeout），所以「加速通道能否真正下到安装包」没有实测；
GitHub 直链与 `gh` 上传本身是通的。
版本位共 7 处（`backend/pyproject.toml`、`backend/src/agent/__init__.py`、
`backend/src/agent/api/server.py` 的 `FastAPI(version=…)`、`frontend/package.json`、
`frontend/src-tauri/Cargo.toml`、`frontend/src-tauri/tauri.conf.json`、
`frontend/src-tauri/Cargo.lock` 里 `name = "qio"` 那一条），逐处断言一致。
**注意 `Cargo.lock` 只能按包名定位**：历史上一次批量替换把 `winapi-util` 的版本也改成
0.1.12，导致 cargo 解析失败（`f5b16e3` 修回）；本次复核 `winapi-util` 仍是 0.1.11。
`frontend/package-lock.json` 的根版本停在 0.1.10 是既有情况（0.1.11 / 0.1.12 也未同步），
本轮沿用先例，未顺手改动。

两件事：① 用户可以**放弃**一项不再需要的未完成开发任务（此前只有「继续开发」「撤销授权」）；
② 「有 N 个工具开发任务没做完」的清单支持内部滚动，任务多、需求文字长时不再溢出窗口。

<a id="h3-3346"></a>

### 一、三个动作互不混用（语义边界）

| 动作 | 含义 | 本次范围 |
| --- | --- | --- |
| 放弃开发 | 结束一项**没做完**的开发任务：进终态、从未完成列表移除、收回该任务的执行授权 | 新增 |
| 撤销授权 | 只收回「在某个环境里跑它的测试」的授权，任务本身仍在开发中 | 保留（原有） |
| 删除已注册工具 | 把已注册、可调用的工具从注册表里去掉 | **不在本轮** |

放弃**不删**数据库记录、**不删**工作区文件、**不删**已注册工具。工作区里的代码、需求与
测试证据原样保留，作为之后的排查与修复依据。

<a id="h3-3357"></a>

### 二、终态是不可逆的（后端）

- `DevTask` 增加 `abandoned` / `abandoned_at`，落盘在 `state.json`（schema 升到 3，
  **读回同时接受 2 与 3**）：本改动之前写下的任务目录必须仍能读回测试证据 / 授权 / 提交摘要，
  不能因为升了版本号就把旧记录当成「未知」丢掉。
- **对已放弃的任务，8 个写操作一律无效**：`set_phase` / `record_test` / `mark_submitted` /
  `write_file` / `archive` / `grant_test_authorization` / `consume_test_authorization`。
  这是「迟到的执行结果不能让任务复活」的可靠落点 —— 只靠工具层拦截不够：
  任何一条迟到的调用都不能把 `abandoned` 擦回 `False`，也不能清掉它。
- `abandon_readiness()` 把前置判定说清楚（状态词即接口的一部分）：
  `not_found` / `already_abandoned`（幂等成功）/ `submitted`（拒绝：已做完的工具要走别的路径）/
  `running`（拒绝）/ `ok`。**「正在执行」与「正在等审批」必须分开**：
  `stage=executing` 时拒绝并请用户先停止当前执行；`stage=waiting_approval` 时**允许**放弃
  （等审批不等于在执行，这时不放行会让用户对着确认卡无路可走）。
- 活跃执行登记是**进程内**事实（不落盘：重启后本来就没有东西在跑）。`can_stop` 由登记里的
  `stopper` **算出来**，不是硬编码：当前架构里开发工具跑在主 turn 协程中
  （`core/loop.py` 用 `asyncio.gather` 直接 await，没有留单次工具调用的取消句柄），
  所以 `can_stop=False` —— 如实报告「没有只停止这一个任务的能力」，不假装已经停止，
  也不去调 turn 取消（那会误停用户别的任务）。

<a id="h3-3377"></a>

### 三、接口与审批边界

- `POST /api/dev/tasks/{task_id}/abandon`：成功/幂等重复返回 `200 {ok:true, …}`；
  被拒绝（正在执行 / 已做完）返回 `200 {ok:false, status, message}` 且**零状态改动**
  （不标放弃、不收回授权、不作废审批、不停任何东西）；未知任务 `404`。
- **顺序（契约 v2，不许调换）**：允许放弃时**先把放弃终态可靠落盘**
  （同目录临时文件 → `flush` + `fsync` → `os.replace` → 回读校验 `id` 与 `abandoned`；
  失败则内存与磁盘一起保持「未放弃」，并且**一个审批都不作废**），落盘成功之后才作废未决审批：
  `ApprovalService.invalidate_for_task()` 让等待方收到 `ApprovalResult(..., "cancelled")`
  （不是异常、不是静默丢弃），落库为 cancelled，并发一条 `APPROVAL_RESULT` 事件让界面上的
  确认卡自己消失。作废是**不可逆**的，所以不能先作废再保存：保存失败会留下
  「确认已作废、任务还在」的部分完成状态；反过来（先落盘）失败代价只是
  「任务仍在、卡片还在、重试收敛」。0.1.13 里这里是相反的写法，本轮按契约 v2 反转。
- 注册前的守卫挡在 `tool_store.save` 与 `_register` **之前**（创建审批载荷现在带 `workspace`）：
  即使审批刚好在放弃前通过，也不会注册出一个用户已经放弃的工具。
- `GET /api/dev/tasks` 的行增加 `abandoned` / `abandoned_at`：这是**事实清单**，
  已放弃的任务仍然列出（`abandoned: true`）；「未完成」是界面按 `!submitted && !abandoned`
  过滤出来的视图。刷新、重启、断线都不会让它重新出现。

<a id="h3-3396"></a>

### 四、界面（`frontend/src/components/DevTaskEntry.vue`）

- 每行新增「放弃开发」，确认用项目已有的 `frontend/src/components/ui/QConfirm.vue`
  （`inline` + `danger` 档）：文案说清三件事 —— 结束这项开发并从未完成列表移除、
  工作区文件与记录保留且**不删除已注册的工具**、同时收回执行授权且没回答的确认会失效，
  并**点名是哪一项**（清单长时只说「这项开发」用户对不上）。
- **以后端确认为准**：`ok === true` 才移除条目与更新数量（不做乐观移除）；失败时条目留在列表里、
  原因就地显示在**滚动容器之外**（`role="alert"`，任何滚动位置都看得见），按钮恢复可点可重试。
- 提交期间该行禁用、文案变「正在放弃…」，并有第二道防重判断：重复点击不会发出第二个请求。
- 成功移除最后一项时面板收起，入口整行随列表为空一起消失（不留空面板、不留空入口）。
- `status="running"` 时原样显示后端给的原因（说清「先停止当前执行」），不说成已放弃。

<a id="h3-3408"></a>

### 五、列表滚动

- 面板最大高度**随窗口可用高度变化**：
  `max-height: max(180px, calc(100dvh - var(--qio-top-notes-offset, 12px) - var(--dev-panel-reserve)))`
  （`--qio-top-notes-offset` 由对话页按顶部提示条 / 设置横幅的**实测高度**写入，
  见 `.top-notes`；预留项在样式注释里逐条列出，不写成一个说不清来源的常数）。
- 列表 `.dev-task-list` 自身是滚动容器：`overflow-y: auto` + `overscroll-behavior: contain`
  （滚列表不带动背后的对话，滚到底继续滚也不穿透）、`tabindex="0"` + `aria-label`
  （键盘可聚焦后用方向键 / PageDown / End 滚动）、细而安静的滚动条。
- 错误提示区与滚动容器是兄弟节点，滚到任何位置都看得见；长需求文字 `overflow-wrap: anywhere`，
  窄窗口不横向溢出、按钮不会被挤出可见区。

<a id="h3-3420"></a>

### 六、本轮实测（真实实例 + 截图）

- 命令：`cd frontend; npm test` → 全绿；`npx vue-tsc --noEmit` → exit 0；
  `cd backend; uv run --frozen pytest` → exit 0（全绿）；`python scripts/check_docs.py` → 通过。
- 隔离实例（独立数据目录 + 独立端口，播种 30 项未完成任务，含多条超长需求与一条连续无空格长串）
  上的界面采集脚本 `scripts/ui-catalog/dev-abandon.mjs` 共 49 条检查、**0 条 FAIL**，
  截图落在 `frontend/e2e-shots/ui-catalog/dev-abandon/`（该目录不进仓库）。关键实测数值：
  - 滚动：滚轮 `0 → 760`、PageDown `603`、End 到底、ArrowUp 回退；列表 `scrollHeight` 远大于
    `clientHeight`；背景对话的 `scrollTop` 在列表滚动前后**恒为 160**，滚到底继续滚也不穿透；
    两个视口下横向溢出均为 0px；滚到底后最后一项的按钮 `elementFromPoint` 命中自身；
    滚到底后顶部入口仍可见；面板高度 712px / 视口 900px。
  - 滚动条（有头窗口，列表确实占到一条经典滚动条 10px）：从滑块中心向下拖生效（`0 → 1844`）、
    拖到轨道底部到 `maxScroll`、**反向拖回 `2971 → 0`**、点轨道翻页生效、拖动时背景不动；
    对照组说明「合成鼠标事件本身能拖动滚动条」。
  - 放弃：真实后端上点确认后行数 `30 → 29`、只发出一次请求、后端那一行变 `abandoned=true`、
    刷新后不再出现；**把 uvicorn 进程真的重启**后：已放弃仍为 abandoned、已提交的行不受影响、
    页面里一条都不复活；只剩 1 项时入口显示「有 1 个」，放弃最后一项后入口 / 面板 / 容器全部消失。
- **未验证**：真实触控板手势（本机无触控板，只有滚轮小步等价与滚轮/键盘/拖动滚动条三类实测）；
  以及需要真实容器 / 真实凭据的路径（与本轮改动无关，沿用既有记录）。

<a id="h3-3440"></a>

### 七、已知限制（诚实边界）

- `can_stop` 目前恒为 `False`：这是如实报告「没有只停止这一个任务的执行能力」。
  用户看到的是一句明确的话（请先停止当前执行），而不是一个假装的「已放弃」。
- **已修复（契约 v2）**：凭据授权审批（`credential_grant`）此前载荷里没有 `workspace`，
  放弃时那一张确认卡不会消失。现在它与 `tool_create` 一样带 `workspace`，放弃会把三类未决审批
  （测试执行 / 工具创建 / 凭据授权）一起作废，等待方都收到 `cancelled`，界面上的卡片与入口条
  由 `APPROVAL_RESULT` 驱动**立即消失**（不依赖刷新或超时）；作废文案说的是
  「任务已放弃，这个确认已作废」，不写成「你拒绝了」。留下的是设计本身的性质而不是缺陷：
  审批单次使用，作废后的旧审批再批准必然无效。
- `GET /api/dev/tasks` 把 `request` 截到 200 字：界面上显示的、确认层里点名的就是这 200 字
  （CSS 对任意长无空格串都有断行防御，将来放开长度也不会横向溢出）。

<a id="log-abandon-dev-gaps-20261004"></a>

## 本轮变更：放弃开发的两个缺口（2026-10-04）

0.1.13 已经发布的是放弃功能的第一版；这一轮修它暴露出来的两个真实缺口。

**版本：** 本次改动随 **0.1.14** 发布，用户可见的说明见 `docs/releases/v0.1.14.md`。

<a id="h3-3459"></a>

### 一、保存失败不能再报告「已放弃」

缺口：`_write_state()` 捕获写入错误后直接忽略，而 `abandon()` 改完内存就返回成功 ——
用户看到条目消失，重启后任务又回来了（内存已放弃、磁盘没放弃）。

- `_write_state()` 的既有语义**没有改**（它仍是「尽力而为」：其它工具操作
  `set_phase` / `record_test` / `mark_submitted` / 授权发放收回 的失败语义不跟着变）。
  可靠保存是**放弃终态这一条路径**的要求。
- 新增严格路径：同目录临时文件 `state.json.tmp` → `flush` + `fsync` → `os.replace`
  → **回读校验**（`id` 一致且 `abandoned` 为真）；任何一步失败都抛 `StatePersistError`
  并尽力清理临时文件。`state.json` 及其临时兄弟文件从「工作区文件」视图里排除
  （`list_files` / `content_digest` / `project_files`），文件工具也不能写这类名字 ——
  否则残留的临时文件会改变内容摘要、把测试证据变成假 stale。
- `abandon()` 变成**事务式**，顺序固定：先严格收回长期授权并落盘 → 再改终态与任务级授权并严格落盘。
  失败时内存回滚到与磁盘一致（**绝不允许内存停在「已放弃而磁盘没放弃」**），接口返回
  `ok:false / status:"persist_failed" / persisted:false`，`revoked` 只报**已经落盘的那部分**
  （第 3 步成功、第 4 步失败时是 true，原因里写明「任务还没有被放弃；它的长期授权已经收回；可以重试」）。
- **顺序（接口层）**：先 `abandon()` 落盘，成功之后才 `invalidate_for_task()` 作废未决审批。
  作废不可逆，反过来会在保存失败时留下「确认已作废、任务还在」；先落盘的失败代价只是
  「任务仍在、卡片还在、重试收敛」。保存失败这一支**一个审批都不作废**
  （`invalidated_approvals: 0`）。
- 幂等与重试：`already_abandoned` 的重试会把上次没收回的授权收干净；「保存成功但响应丢失」的
  重复请求是幂等成功。

**持久化保证的边界（如实记录，不夸大）**：进程崩溃 / 被强杀安全 —— 要么是旧内容、要么是新内容，
不会出现空文件或半截（临时文件 + 原子替换 + 回读校验）；`fsync` 保证新内容已交给操作系统；
`os.replace` 在 NTFS 上原子。**掉电不宣称安全**：Windows 上无法 fsync 目录项，最后一次改名
理论上可能丢失，最坏结果是回到「放弃前」的旧状态，而不是文件损坏。掉电场景没有做实测。

<a id="h3-3488"></a>

### 二、放弃时同时作废凭据授权审批

缺口：`lifecycle.py` 创建 `credential_grant` 审批时没有任务标识，`invalidate_for_task()` 找不到它 ——
任务已经放弃，那张凭据确认卡却还挂着。

- `credential_grant` 载荷追加 `workspace`（与 `tool_create` 同一种写法），复用
  `ApprovalService._refers_to` 的既有识别规则；没有新造字段、没有给作废逻辑加 kind 特例。
- 放弃会把三类未决审批一起作废：测试执行（`tool_execution`）、工具创建（`tool_create`）、
  凭据授权（`credential_grant`）；等待方都收到明确的 `cancelled`（不是异常、不是静默丢弃），
  库里逐条落 `cancelled`，并各发一条 `APPROVAL_RESULT` —— 界面上的弹窗与待审批入口条
  **立即消失，不依赖刷新或超时**（前端本来就是按 id 收敛，这一轮先用测试证明现状，
  再用变异检查确认测试有判别力，前端生产代码因此没有改动）。
- 取消文案：`dev_auth._refusal_text("cancelled")`、以及创建 / 凭据两条审批分支的
  `label` / `detail` 都统一说「任务已放弃，这个确认已作废」，不再把系统的作废写成
  「你没有同意」或「你拒绝了」。
- 边界不变：作废是单次使用语义，作废后的旧审批再批准必然无效；其它任务的审批、
  与开发任务无关的独立凭据审批、已注册工具都不受影响。

<a id="h3-3506"></a>

### 三、本轮实测

- `cd backend; uv run --frozen pytest` 全绿（exit 0）；与放弃相关的几个测试文件
  （`backend/tests/test_dev_abandon.py`、`backend/tests/test_dev_abandon_persist.py`、
  `backend/tests/test_verify_dev_abandon.py`、`backend/tests/test_verify_dev_abandon_v2.py`、
  `backend/tests/test_verify_credential_abandon.py`、`backend/tests/test_credential_approval_task_link.py`）
  专项跑同样 exit 0。
- `cd frontend; npm test` 全绿；`npx vue-tsc --noEmit` 通过；`python scripts/check_docs.py` 通过。
- **失败注入**（临时文件写失败 / `os.replace` 失败 / 回读校验对不上 / 半截 JSON）：接口一律
  `ok=false / status=persist_failed`，内存与磁盘都仍是「未放弃」，重启后不复活，解除注入后重试成功。
- **中断点强杀**（真实子进程 `os._exit`，三个位置都覆盖）：写临时文件前 → `state.json` 一个字节没变、
  重启后未放弃；临时文件写完但 replace 前 → 正式文件仍是旧的**完整**内容、无半截、残留临时文件
  不影响内容摘要与证据；replace 与回读之后、响应之前 → 重启后已是「已放弃」且授权已收回。
- **凭据卡真实浏览器实测**：卡片出现 → 「稍后处理」收成入口条 → 在面板里放弃该任务 →
  入口条**立即消失且页面没有刷新** → 运行时状态里没有它、库里 `cancelled`、
  等待方得到 `cancelled` → 别的任务的凭据卡不受影响。把这条**作废过的**审批再打到产品自己的
  批准接口 `POST /api/approvals/{id}/respond`，得到 `404 approval not found or already answered`
  （即作废后不能再被批准）。
  说明：这一格第一次跑时报过一条 FAIL，事后定性为**验证台自身读错了登记表**
  （作废后那次「再批准」的助手去查了测试执行那张表，拿到 404 却按「仍然可以被批准」报出来），
  修好验证台后整套凭据卡检查项全部通过；产品代码没有因此改动。
- 没覆盖的中断窗口：长期授权文件自己的写入窗口、`fsync` 之后的掉电窗口（见上）。

<a id="h3-3529"></a>

### 四、仍然存在的限制

- `can_stop` 依旧恒为 `False`（没有「只停止这一个任务」的能力，如实提示先停止当前执行）。
- `GET /api/dev/tasks` 的需求文字仍截到 200 字。
- 掉电场景只做如实声明、没有实测。


<a id="log-jank-race-return-latest-20261005"></a>

## 本轮变更：卡顿竞态与「回到最新消息」按钮（2026-10-05）

启动、检查更新、准备更新与后台计算期间，窗口要一直能拖动、能响应；过时的异步结果不能覆盖当前状态；
「回到最新消息」按钮要更贴近输入区。下面按「改了什么 / 怎么验证 / 还有什么没解决」写。

**版本：** 本次改动随 **0.1.14** 发布，用户可见的说明见 `docs/releases/v0.1.14.md`。
已发布：GitHub Release `v0.1.14`（安装包 + `.sig` + `latest.json` 三个资产都上传，tag 指向构建提交 `0ac624e`），
应用内更新源 `https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json`
实测返回 `version = 0.1.14` 且 URL/签名结构正确；发布闸门 `scripts/release_gate.py`
本地可判定的项目全部通过（18 PASS / 0 FAIL，构建清单里的 commit 与本次发布的提交一致）。
公共加速前缀 `gh.llkk.cc` 实测可达（HTTP 200）。
**本轮没有在真机上做的**：安装 → 首次启动 → 内置模型就位 → 设置 provider → 保存凭据 → 对话 → 创建工具 →
测试前授权 → 依赖安装 → 提交 → 注册 → 调用 → 重启恢复 → 应用内更新 → 卸载，这条人工验收链仍未跑（闸门覆盖不到）。

<a id="h3-3550"></a>

### 一、窗口在启动与更新期间不再被同步命令挡住（外壳）

- `qio_prepare_for_update`、`qio_refresh_updater_proxy` 以前是**同步命令**，会在主线程上做系统命令等待、
  DNS、多地址连接尝试与进程结束等待。现在两条都是异步命令 + 后台线程执行；启动阶段只做日志插件与状态注册，
  代理探测、模型准备、拉起后端都在后台任务里完成。
- 启动的依赖顺序没有被打乱：仍然是**拉起后端 → 指派任务对象 → 写归属记录**，写失败仍然让启动停下（fail-closed）。
- 代理探测有**总预算**（超时即按直连处理并写明原因）；高优先级配置可用时不再启动低优先级的系统查询；
  DNS 同一时刻只允许一次解析在飞，超时不再新起任务，不留越积越多的后台任务。一次更新操作自带它的代理配置，
  不再靠修改进程级环境变量来决定连接方式。
- 结束后端返回**真实结果**：按 pid 结束整棵进程树并逐个验证真的退出；超时、权限失败、仍有幸存者一律报失败，
  不吞异常、不按进程名批量结束其它实例。下载与校验完成、真正要替换安装文件时才结束后端；
  之后任何失败都会恢复本实例后端与前端连接，恢复状态写在错误信息最前面。
- 自动检查的定时器句柄全部保存，停用、重复启动、退出时一并清理；手动检查、自动检查、安装之间只有
  一个有效操作，旧回调不再改写新状态；自动检查仍然只检查、不下载不安装。

<a id="h3-3565"></a>

### 二、过时的异步结果不再覆盖当前状态（前端）

- 完整历史与更早分页在**成功、失败、收尾**三处都校验归属（请求代次 + 发起时的话题 + 分页票据）：
  慢的旧历史不会把话题改回去，旧分页不会串进新话题、也不会解锁新分页；加载期间新到的本地消息不会被快照抹掉。
- 有桌面壳但读不到连接信息时返回可重试的「尚未就绪」，**不再退化成默认地址并被当成成功结果缓存**；
  连接信息变化（后端重启、认证明确失效）会让代次变化前发起的旧解析作废，不写回缓存。
- 请求按用途设超时；**写操作（发送、审批、工具执行、设置）永不自动重试**——超时只说明没等到响应，
  操作可能已经生效；读操作可有限重试一次。
- 事件同步缓冲有明确上限，溢出会标记「需要重新同步」并再拉一次权威快照，恢复轮失败如实报失败，
  不再静默丢事件还宣称同步成功。

<a id="h3-3576"></a>

### 三、耗时计算不再占住事件循环（后端）

- 话题预判拆成「只读输入 / 纯计算 / 结果提交」三段，计算搬进有并发上限的执行器；提交前检查取消与代次，
  取消后不写回向量、不发切换建议、不写本轮上下文。嵌入按「输入 + 模型身份」复用，缓存访问有小锁保护。
- 真实测量（真实模型 + 真实 uvicorn + 真实 HTTP，在多次冷预判组成的阻塞窗口里并发打探针）：

  | 请求 | 修复前在事件循环上 | 修复后 |
  | --- | --- | --- |
  | `GET /api/health` | 228.7 ms | 6.7 ms |
  | `POST /api/turns/cancel` | 228.0 ms | 5.0 ms |
  | `GET /api/events` 建立连接 | 227.9 ms | 5.0 ms |

- **诚实边界**：不释放 GIL 的那一小段搬不走（批量文本处理在线程里仍会让循环停顿十几毫秒），
  所以效果是「从整个推理时长降到很小一段」，不是「完全不阻塞」。要再降需要进程池，本轮不做。
- **后台整理**同样做了拆分：维护一轮的耗时几乎全在「工具候选聚类」的逐条嵌入上，
  现在按「读取（循环侧只读）→ 纯计算（执行器）→ 提交（循环侧，提交前校验代次）」重组，
  清理范围、判定阈值、dreaming 条件与「只在没有主轮次时跑」的语义一字未改。
  同一段聚类、同一份数据的对照（唯一变量是执行位置）：`wall` 481.4ms → 510.5ms（工作量没变），
  事件循环停顿 **481.6ms → 17.2ms**；整轮维护停顿 **463.7–481.8ms → 16.6–17.1ms**。
  真实 HTTP 在整轮维护（约 503ms）期间的响应：健康探测 12.6ms、取消请求 7.2ms、事件流 5.5ms。
  **维护一轮的总时长仍是约 0.5 秒**（后台任务该有的代价），变的是不再把这 0.5 秒压在事件循环上。

<a id="h3-3598"></a>

### 四、「回到最新消息」按钮的位置与滚动收口（界面）

- 位置由**真实元素边界**算出：按钮下缘距输入区面板上缘 10px，水平对齐对话内容列中心。
  按钮用固定定位，不在滚动流里，不再被「消息区底边」抬高（修复前实测高出约 148px）。
- **空着的底部内容块不再写无效内边距**：以前即使没有任何内容也留出「输入区高度 + 16px」，
  消息区底边被抬高，靠贴底定位的元素跟着飘高。
- 输入区尺寸只量一次（消息流底部缓冲、底部让位、按钮锚定三处共用），不再各量一遍、各挂一个观察器。
- 滚动相关的异步回调都有归属与句柄：切话题或卸载后不再改位置；用户一操作就作废「恢复阅读位置」；
  等输入框挂载有明确终止条件；观察器通知合并到同一帧。
- 真实浏览器实测（隔离实例 + 截图）：按钮只在上翻阅读时出现、点它才回到最新；按钮中心的命中元素就是按钮本身；
  宽窗口、窄窗口、多行输入下间距都是 10px；页面缩放 80% 与 125% 下同样是 10px；点击后最后一条消息完整可读；
  输入框与发送按钮可正常操作。

<a id="h3-3611"></a>

### 五、跨进程共享资源的核查结论

- **模型文件同步**：以前直接复制到公共数据目录、直接写 `.ready`，跳过条件只看文件是否存在 →
  多实例共享数据目录同时首次启动时，另一个实例可能读到半成品，并且之后一直跳过复制。
  本机没有安装态外壳，**未复现**（静态证据 + 复现条件写在验证报告里）；**已修**：
  逐文件「唯一临时名 → 校验临时文件 → 同目录 `rename` 原子替换」，`.ready` 最后发布（发布前先撤旧标记），
  快路径要求「指纹一致**且**逐个文件校验通过」；校验判据 = 体积完全相等，清单声明了 `sha256` 的再逐字节比对。
  失败或中断会清掉自己的临时文件、不留假 `.ready`，下次启动重做；超过一小时的过期临时文件会被清理。
  受控验证：把实现换回旧版 → 新用例红（截断文件配匹配的 `.ready` 被判成已就绪、同体积错内容同样误判、
  发布失败仍写标记、过期临时文件未清），换回新版全绿。
- **所有权记录**：以前路径固定为安装目录下的单个文件，后写的覆盖先写的，**先退出的实例会删掉后启动实例的记录**
  → **已修**：权威记录改为按实例区分的 `sidecar.lease.<shell_pid>.json`（别人覆盖不到），
  旧名单文件仍写一份兼容镜像（已被另一个活实例占用时不覆盖）；退出只删自己那份，
  镜像只在「记的正是本进程」时删；重复启动同目录会识别并列出已有实例（不阻断合法多实例——**该口径自 2026-11-16 起已被全机单实例取代**：同一台电脑只允许一个 QIO，第二份启动被拦截并退出，见文首最新一轮），
  只清理「外壳进程已不存在」的死记录。受控验证：把实现换回旧语义 → 新用例红
  （两个实例落在同一个文件里、候选数 1 对 2、清理与识别同样错），换回新版全绿；
  真实进程端到端（同一安装目录两个实例）实测：`--check-only` 能看到两个实例，
  `--close-installation` 后四个进程全灭、两份记录都清掉。
- 真实多实例并发（两个**安装态**外壳同时首启共享数据目录、同目录重复启动、掉电下的原子发布）
  **未复现/未跑**，复现条件已写明。（该多实例运行口径自 2026-11-16 起不再是产品行为：全机单实例锁已阻止同机第二套应用。）

<a id="h3-3632"></a>

### 六、本轮实测（命令与结果）

- `cd backend; uv run --frozen pytest` 全绿（exit 0）。
- `cd frontend; npm test` 全绿（exit 0）；`npx vue-tsc --noEmit` 通过。
- `cd frontend/src-tauri; cargo check` 通过；壳侧单测（含真进程的结束与验证用例）通过。
- `python scripts/check_docs.py` 通过。
- 界面：真实实例 + 截图逐条检查（`frontend/e2e-shots/ui-catalog/latest-button/`）全部通过。
- 「修复前会红、修复后转绿」的受控用例覆盖：历史竞态、连接缓存与代次、事件缓冲上限、
  更新定时器与编排顺序、后端重活期间的健康探测/取消/事件流。
- **未跑/未验证**：真实 Windows 安装态下的窗口拖动与缩放响应、真机端到端更新安装、
  真实多实例并发、后台整理的真实耗时（本机无模型凭据）——这几项在本轮报告里逐条标为 NOT RUN。

<a id="h3-3644"></a>

### 七、仍然存在的限制

- 轮末与后台派生工作仍可能在事件循环上占住约 150ms（另一条路径，本轮未改动，已记录）；
  后台整理里不释放 GIL 的那一小段仍有约 17ms 停顿。
- 后台整理一轮的总时长仍约 0.5 秒（工作量没变，只是不再压在事件循环上）；
  整理里模型调用那几步的真实耗时未测（本机没有模型凭据，那几步没有真正产出）。
- 检索整段搬进了执行器（静态核查确认是只读路径）；若以后这条路径加入写操作，需要重新评估。
- 按钮位置在页面被 CSS 缩放时用「探测参考原点 + 比例」自校准，属于测量式定位；正常窗口不受影响。
- 停止后端「杀不掉的进程」分支、真实 VPN/死代理场景没有构造条件，未测。
- 多实例共享数据目录/同目录重复启动的**真实安装态**并发未复现（复现条件已写明；自 2026-11-16 起同机重复启动被全机单实例锁拦截，不再是产品运行形态）；
  模型同步的掉电窗口未测。

---
