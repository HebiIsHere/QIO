<!--
历史归档 A19 — terminology-P125-to-P130-and-tail.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 6814–6905 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="ev-p125"></a>

### P125 — OpenCode 网关会话头：添加模型不再被 400 MissingSessionID 拦住（2026-12-03）

- **Status：** completed（未发版；修复进入下一次构建，已发布的 0.3.4 / 0.3.5 安装包仍是旧行为）
- 现象（用户报障）：在 QIO 添加 OpenCode 模型后，保存那一下的真实请求被上游以 `400 MissingSessionID` 拒绝；界面把原因归到「请检查模型名称是否正确」，用户会去白改模型名。
- 根因：OpenCode Go 自 2026-09-06 起对缺少 `x-opencode-session` 的文本请求直接 400（官方文档要求每个会话给一个稳定会话 id，并要求客户端用自己的 user-agent，而不是通用 SDK 名）。QIO 两样都没发：`services/verify.py` 与 `services/app.py` 各自 `AsyncOpenAI(...)`，只带 Key；`adapters/anthropic.py` 的头部也只有 x-api-key / anthropic-version。
- 修复：
  - 新增 `agent/adapters/opencode.py`：只按 host 认 `opencode.ai` 与子域（`opencode.ai.example.com`、`notopencode.ai` 都不算），给出会话头与 `qio/<版本>` user-agent；
  - 新增 `agent/adapters/openai_client.py`：OpenAI 兼容客户端的唯一构造入口，验证与运行时都从这里建，避免以后只补一条链路；
  - `services/verify.py`、`services/app.py` 改走该入口；`adapters/anthropic.py` 在同一地址的 Anthropic 协议下也带这个头；
  - `services/verify.py` 的异常分类新增 `session_header_required`：缺会话头时说明「服务要求客户端会话标识」，不再提示改模型名。
- 验证（不联网）：`backend/tests/test_opencode_session_header.py` 用真实 openai / anthropic SDK + `httpx.MockTransport` 覆盖端点识别（含仿冒域）、请求真带上会话头且同一客户端内稳定、非 OpenCode 地址一个头都不加、验证链路实际发送、缺失会话头的可读分类、Anthropic 协议同地址；后端全量 `scripts/run_backend_suite.py --workers 4`（并行组 + 串行组两阶段）全绿；`python scripts/check_docs.py` 通过。
- 边界：会话粒度是「一个客户端实例 / 一次验证」，不是严格的「一个对话」——adapter 在多个对话之间共享，同一连接的多个对话共用一个会话 id；对网关稳定，只是 prompt cache 亲和粒度更粗。未用真实 OpenCode Key 联网验证（按项目规则，测试不得依赖真实 Key/联网）；`GET /models`（模型列表）不是文本请求，未加该头。
- 证据：`backend/src/agent/adapters/opencode.py`、`backend/src/agent/adapters/openai_client.py`、`backend/src/agent/services/verify.py`、`backend/src/agent/services/app.py`、`backend/src/agent/adapters/anthropic.py`、`backend/tests/test_opencode_session_header.py`。


<a id="ev-p126"></a>

### P126 — v0.3.6 准备：合并 main、版本号与发布说明（2026-12-03）

- **Status：** completed（2026-12-03 已签名构建并发布 v0.3.6；真机安装/升级/回滚仍未执行）
- 合并：`fix/opencode-go-session-20261203`（OpenCode 会话头修复）以 `--no-ff` 合入 `origin/main`（基线 `86176819`），得到 `release/0.3.6`；本次一并进入 0.3.6 的还有 `feat/model-split-and-delta-20261130`：模型拆分 M1（安装包去模型 + 内容寻址模型包）、模型包下载器 M2（多源/Range 续传/原子发布/首启安装）、增量更新 M3a-1–M3a-5 与 M3b（清单 v2 + 验签 + staging + FastCDC 补丁 + helper 替换回滚 + 前端先试增量失败回退整包）、发布流水线改用自有 OSS 主源。
- 版本号：7 处改为 0.3.6 —— `frontend/src-tauri/tauri.conf.json`、`frontend/src-tauri/Cargo.toml`、`frontend/src-tauri/Cargo.lock`（只改 `name = "qio"` 那一条）、`frontend/package.json`、`backend/pyproject.toml`、`backend/src/agent/__init__.py`、`backend/src/agent/api/server.py`（FastAPI title）。
- 发布说明：新增 `docs/releases/v0.3.6.md`（模型拆分、模型包下载、增量更新、OpenCode 会话头、升级与限制）。
- 发布结果：签名构建 `QIO_0.3.6_x64-setup.exe`（86,158,606 字节）+ `.sig`；发布闸门本地可判定项全部通过；OSS 主源与 GitHub Release v0.3.6 均已上传，公开 `latest.json` 实测 version=0.3.6 且指向的安装包 HEAD 200 / 86,158,606 字节；v2 清单 `updates/qio-update.json`（732 个文件）与 732 个应用文件已在 OSS 上可匿名下载。
- 边界：0.3.6 的增量客户端只对「之后发布的版本」有意义；0.3.5 及更早的客户端升级到 0.3.6 仍是整包。发布若走 `-SkipOss`，v2 清单不会上传，后续版本也只能整包。
- 证据：分支 `release/0.3.6`（合并提交在前）、`docs/releases/v0.3.6.md`。


<a id="ev-p127"></a>

### P127 — 安装 E2E 契约跟上模型拆分（2026-12-03）

- **Status：** completed
- 现象：`feat/model-split-and-delta-20261130` 的 CI 在 `install e2e (windows-latest)` 红：A-021 要求安装目录里有 `models/bge-small-zh-v1.5/model.onnx`，而 M1 之后模型已改为独立模型包（数据目录），安装目录按设计不再有 `models/`。
- 修复：`scripts/install_e2e.py` 的 A-021 改为核对应用本体与随包清单（`qio.exe` / `qio-backend.exe` / `uninstall.exe` / `qio-uninstall-helper.exe` / `qio-update-helper.exe` / `models.json`），并把「安装目录里仍有 models/」判为 FAIL（打包配置回退）；A-022 从「内置模型与清单一致」改为「模型包清单自洽」：核对 name / size / 整包 sha256 / 下载地址只允许自有 OSS 与 GitHub 兜底；数据目录里已有下载好的包时再按清单逐文件核对。
- 验证：用合成安装目录跑了三种情形（干净 / 仍有 models/ / 下载地址换成第三方加速节点），A-021/A-022 分别为 PASS / FAIL / FAIL（第三种只红 A-022）；脚本可导入、语法与逻辑自检通过。真实安装器 E2E 由 CI 的 install-e2e job 验证。
- 边界：本机没有跑真实安装器（需要构建产物与可写注册表）；这次只证明契约本身与反例能红，不证明 Windows runner 上全绿。
- 证据：`scripts/install_e2e.py`。


<a id="ev-p128"></a>

### P128 — 增量补丁自动接线：发布时自动找上一版树（2026-12-03）

- **Status：** completed
- 问题：`publish_release.ps1` 调 `build_update_manifest.ps1` 时没有传 `-PreviousTree`，所以每次发布的 v2 清单里 `patches` 都是空的；客户端只能整文件下载变化的文件（例如每次都变的 `qio-backend.exe`），P119 实测的 ~1% 补丁拿不到。而且 publish 会重新生成并上传清单，手工先生成补丁清单会被覆盖，等于没有手动绕过路径。
- 实现：新增 `scripts/lib/update_tree.ps1`（`Resolve-PreviousTree`）：显式 `-PreviousTree` 优先且目录不存在直接报错；否则读已发布清单（OSS `updates/qio-update.json`）的 version，找 `dist\.update-tree\<该版本>`；任何探测失败只记日志返回空，绝不让发布失败。`publish_release.ps1` 增加 `-PreviousTree` 参数、dot-source 该文件、按解析结果传参，并在生成后提示保留本次的应用树。
- 验证（本机、不联网到 OSS 也不发版）：`Resolve-PreviousTree` 四条路径 —— 显式存在返回路径、显式缺失抛错、自动探测命中（本地 http.server 提供无 BOM 清单 + 本地已有树）、清单 404 / 树缺失返回空且不抛错；`build_update_manifest.ps1 -PreviousTree` 用两棵假树验证：400KB 文件改 16 字节 → 补丁 468 字节（0.1%），未变文件与新文件都没有 patches；三个脚本解析 0 错误。
- 边界：没有跑真实 `publish_release.ps1`（需要签名产物）；自动探测依赖发布机保留 `dist\.update-tree\<版本>`，清理掉就退回文件级增量。首版（0.3.6）发布时 OSS 上还没有 v2 清单，探测会走 404 分支、不生成补丁（符合预期，0.3.6 也没有可打的基线）。
- 证据：`scripts/lib/update_tree.ps1`、`scripts/publish_release.ps1`、`docs/SETUP.md`。


<a id="ev-p129"></a>

### P129 — v0.3.6 发布完成；发布工具链两处缺陷（2026-12-03）

- **Status：** completed
- 发布：签名构建 `QIO_0.3.6_x64-setup.exe`（86,158,606 字节，sha256 `6f789555…`）+ `.sig`；发布闸门本地可判定项全部通过；CI 10/10 job 全绿（含 install e2e）；OSS 主源上传了安装包 / `updates/latest.json` / `app/0.3.6/`（732 个文件）/ `updates/qio-update.json`（v2，732 个文件）+ `.sig`；GitHub Release `v0.3.6` 已创建（tag 指向 `main`，资产 exe / .sig / latest.json）。公开探活：GitHub `latest.json` version=0.3.6，指向的 OSS 安装包 HEAD 200 / 86,158,606 字节；OSS v2 清单与首个应用文件均可匿名下载。
- 缺陷 1（闸门误判）：`release_gate.py` 用 `"models" in json.dumps(resources)` 判断「是否内置模型」，M1 把随包清单改名成 `resources/models.json` 后被误判，正确的产物报 FAIL（`bundle.config`）。改为按**路径段**判断（`bundles_models_dir`）：`resources/models/**` 才算，`resources/models.json` 不算；六组正反例验证通过。
- 缺陷 2（发布中断）：`publish_release.ps1` 的 `gh release view … 2>&1 | Out-Null` 在 `ErrorActionPreference=Stop` 下把 gh 的 "release not found" 当成终止错误，脚本在 OSS 上传完成后中止、没建 Release。已改成吞掉 stderr 只看退出码；本次先用 `gh release create` 补建了 `v0.3.6`。
- 边界：安装包在 `a0e8b082` 上构建，两处工具链修复是之后提交（脚本改动不进安装包）；真机安装 / 升级 / 回滚 / 卸载仍未执行。
- 证据：`dist\gate-0.3.6.json`、`docs\releases\v0.3.6.md`、`docs\releases\release-history.jsonl`、GitHub Release v0.3.6、OSS `updates/qio-update.json`。

<a id="ev-p130"></a>

### P130 — QIO 0.3.6 四页前端改造：互动 / 对话 / 记忆星球 / 设置（PDF 01–14）（2026-12-05）

- **Status：** partial（实现、定向回归与浏览器几何验证已完成；同一冻结 SHA 的本地全量与唯一一次 CI 结果见交付记录，本条目不预写尚未发生的结果）
- 基线与继承：开工 `origin/main` = `0b1aacef`（与提示词基线一致）；期间远端 main 前进到 `6d2a9863`（#14 卸载确认，改动 NSIS/脚本/文档，不触及本轮前端文件），已在冻结前合入。PR #11（未关联文件卡可见关联入口 + 原生 cancel 判定）与 PR #12（模式切换移入全局栏）当时仍 OPEN，按本地 merge 继承其行为，未改/未推 PR 分支，本轮不建 PR。
- 共同基线：本地集成分支 `fix/post-merge-qio-ui-redesign-20261205`，从合并后的共同基线派出 A–F 子智能体，各自独立 worktree + 本地提交，由集成负责人合入；Lead 独占 `InteractiveView.vue`、`docs/status.md` 与跨域接线。
- 互动模式（PDF 01/03/04，A/B）：
  - 新建文字卡后 `boardId + cardId` 双键握手进入编辑并聚焦正文；双击空白建卡同一通道；草稿、冲突与 Esc 退出仍走既有显式保存链。
  - 文字卡编辑面隐藏外侧悬挂工具栏；格式入口按需显形，只有非空选区出现 B/I/行内代码；格式菜单在默认 260px 卡宽下完整展开（真实浏览器实测 228×86，9 个动作全部可见）。
  - 可见性（眼睛）与「纳入提交」拆成两个事实：隐藏一定排除；恢复显示只回到「显示但不参与」；`submission.ts` 的可见范围改为唯一 `participation` 口径，修复「恢复显示后仍排除却被判已是最新、提交短路」的漏洞。
  - 关系空含义不再用文字占位冒充表达；卡中点关系图标进入编辑，已有含义双击编辑、删除仍走影响检查。
  - 材料卡卡面只保留类型/文件名/可用/参与/预览一行；全文在独立 `MaterialPreviewHost`（复用 `CardInlinePreview` 的 material/active/position/清理契约）打开，身份为 board+card+attachment，关闭回原卡焦点；聊天侧 previewBridge 不受影响。
  - 提交区（B）统一读取 `participationRange` 与服务端 pending，主栏显示「将发送 N 文字卡 · N 材料 · N 关系」，未提交对象数与详情面板同口径；无新改动时显示一次「已是最新」并由 store 权威短路；交付事实只在真实回执后说「已收到」；详情面板沿用 `placeSubmitPanel` + Esc 层 + 单层滚动，BoardChangeList 按真实对象合并并保留审计流水。
- 对话模式（PDF 06–08，C1/C2）：
  - 空态只留一句开场；ChatColumn 只留当前话题名 + 展开，详情去重复标题；续接起点唯一显示在输入框上方并可取消。
  - Composer 附件菜单只留「选择文件 / 从路径添加」，去掉复述副注与泛化媒体说明；路径验证失败保留原输入可原地重试，并加在途防重。
  - 逐文件媒体事实迁到 AttachmentChip/MessageItem：按附件真实 ID 关联，草稿只说已知准备/预览，发送后只说真实回执（是否随本轮发送/转写/抽帧），缺失 ID 的旧记录独立显示不猜归属。
  - TurnProcess 对结构化 `unavailable + credential_unavailable` 显示「未开始」+ 警示 + 「配置模型」，总耗时进详情；旧记录无错误码不猜原因。设置深链指向真实 `models` 并定位 `models.panel`；模型可用且原轮文本可恢复时由用户主动「重新发送」，保留附件与 `retryOfTurnId`。
  - 全局问题动作统一到真实设置分类；修掉旧的 `cred/model/data` 无效分区，更新失败指向「关于与更新」的 `about.update`。
- 记忆星球（PDF 09–10，D1/D2）：
  - 当前话题概览只显示一处话题名 + 「当前对话」；「回到对话」走独立 `return-to-chat`，只关闭星球、0 次导航请求、保留历史锚点与待接续；浏览其他话题才用「继续这个话题」，历史片段才用「从这里继续」，同话题停在历史位置另给显式「到最新位置」。
  - 管理区保持唯一 view/tab/搜索返回层级；待处理/整理记录子页统一「返回 + 一个页标题」，页头计数消费面板 `state`（loading/error/unavailable/total）而非再发请求；恢复继续走 preview + 显式确认 + 真实回执。
  - 搜索词只在输入框，空状态只说「没有匹配结果」，同排清除取消防抖/旧请求并回焦；WebGL 降级卡给可点的「打开话题列表」，经新 listTicket 真正回列表；关闭态渲染层 inert/不拦对话。
- 设置（PDF 11–14，E1/E2）：
  - 设置助手合成单行入口；「还原对话布局」唯一动作；关闭行为三档就地显示有效含义；记忆开关去重复「开启/关闭」，关闭定期整理保留间隔并禁用。
  - 模型与服务区分「实际在用」与「默认选择」，零连接只有一个「添加模型」，目录读取失败显示「未知」而不是「没有连接」；凭据仍只写不读，状态在密钥字段旁；用途分配单折叠 + aria-expanded。
  - 设置搜索补 `models.panel` 与 6 个模型/搜索锚点；深链在设置页已挂载/未挂载时都能切分类、等异步面板初始化后定位真实控件，等待上限对齐 15s 读超时。
  - 权限模式用共用「读取/修改/审批」列对齐三档；提权只弹 QConfirm 列新增能力与审批变化，服务端接受后才更新；Esc/取消/基线变化 0 写入。
  - 两个保留期限改为「永久保留 / 指定天数」草稿 + 显式保存 + 确认，0 只能由「永久 + 保存」产生；空/非法/取消/未加载不写；双字段各自保存回填，成功提示保留真实清理条数；当前生效参数收进按需诊断，复制已脱敏展示。
- 顶部全局栏（PDF 05，F）：`.window-chrome.conversation-bar` 改为真实三列 `auto minmax(0,1fr) auto`（左品牌+互动模式、中搜索/保存、右问题/权限/设置/窗口按钮），删除 PR #12 的绝对 left/right 让位；窄窗搜索按真实中区宽度缩成放大镜，打开沿用同一份输入/关键词/结果与 Esc 层级；命中区只上报真实控件，空的中区仍归拖拽面。800/760/640/600/560/520 浏览器几何无重叠、模式入口可命中。
- 验证（定稿前）：前端 `npx vue-tsc --noEmit` 通过；定向 vitest 覆盖互动、对话、星球、设置、顶栏与相邻 store/composable 分组全绿；真实 Edge + 本地 fake/隔离数据验证新建文字卡聚焦/输入/Esc/刷新仍在、眼睛与参与三态、格式菜单真实宽度、空对话态、800→560 顶栏几何与命中、WebGL 降级与关闭态穿透。未跑全量前端/后端/Rust，未触发 CI（留给冻结后唯一一次）。
- 已知边界：没有 Windows 安装版/Tauri 原生 overlay 环境，标题栏命中转发、原生三键与 100%/125% 缩放未实测；浏览器截图不能替代桌面证据。未使用真实模型 API/Key（按项目规则），失败恢复与交付状态由 fake/mock/组件用例覆盖。空关系的「是否算有效表达」仍由后端 `submission.py` 判定；本轮只保证界面不拿占位文字冒充含义。全量/CI 的最终结果不在本条预写。

<a id="tail-6901"></a>

最后核对：2026-12-12（**QIO 术语接入：标准中文名进入集中提示词与模型可见数据交付；消息区把手、note、切换话题三项验收有请求/工具结果证据；本地全量已跑、唯一 CI 已通过**：基线 `c7ff865a`（`integration/ask-user-20261212` 的 HEAD），集成分支 `integration/terminology-20261212`。① **提示词**：`QIO_CORE` 定义对话模式 / 互动模式 / 消息区；`TOPIC_POLICY` 定义当前话题 / 切换话题 / 话题上下文 / 跨话题参考与申请、批准、导航落实、上下文准备、完成的分阶段事实；`MEMORY_CONTEXT_RULES` 定义记忆域 / 知识域 / 实体域；`MATERIAL_POLICY` 定义消息附件及文件名、用户说明、摘要、引用、源文件正文的边界；`INTERACTIVE_POLICY` 定义互动板 / 卡片 / 分组 / 关系、文字卡 / 文件卡 / 文件卡用户说明、板面提交 / 提交快照 / 当前板面、意图 / 意图卡 / 成果卡、卡片引用 / 卡片版本，并只在互动侧定义消息区把手。工具说明与参数说明同步标准名，旧事件名 `note_added` 保留。② **数据交付**：`board_read_cards` / `_card_snapshot` 的卡片加 `content_scope`，`file_ref` 加 `user_note_scope` / `user_note_state`（provided / empty / unavailable）；材料条目加 `content_scope` 与用户说明标签；提交消息把 `delivery.note` 标为「提交备注」；`reference_board_cards` 结果加 `note_scope`；理解上下文补 `kind_label`、`text_scope`、`note_scope`。落库原值、提交去重 / 重试匹配、旧记录解析与读取边界未改。③ **话题**：沿用既有导航、轮次重绑定与上下文重装配入口；新增回归验证待确认时仍为 A、确认后导航 / 显示板面 / 轮次绑定 / 重建 system 对齐 B、B 新互动轮绑定 B、A 的独立提交仍归 A、装配失败以 `context_prepare` 上报且零正式回答。④ **定向验证**：后端术语与相邻契约面 140 passed；前端消息区把手 / 互动切换相关 43 passed；`python scripts/check_docs.py` 通过。⑤ **本地全量**（受测 `667f1336`）：后端并行 7100 项 7060 passed / 39 skipped / 1 failed，串行 116 项 104 passed / 12 skipped；唯一失败是 `test_proc_list_ok` 的进程列表在前后端全量并行时段超时，单独重跑 1 passed；前端 688 files / 6275 tests passed，`vue-tsc` exit 0。未改相关生产代码，按“失败后只做定向回归”未重跑全量。⑥ **唯一 CI**：`667f1336` 上 push 集成分支一次，run `48957242908` 为 **success（10/10 job）**，链接与 job 清单见 `docs/terminology-delivery-20261212.md`。⑦ **边界**：真实模型语义、Tauri 安装版与跨客户端并发未验证。）

<a id="tail-6903"></a>

最后核对：2026-12-12（**术语接入后续四项修复：逐卡引用说明、读卡 latest 依据、话题切换阶段、统一提问入口；只做定向回归，未跑全量、未触发 CI、未推送**：基线 `b38ad92a`。① **引用回执**：`card_references.archive_and_attach_snapshots()` 的 `items[]` 增加 `note` 与 `items[].note_scope=卡片引用说明`，按实际成功关联的 `cardId` / `cardVersion` 返回；去重、同卡多版本或复用归档时说明随原引用合并，不按输入/返回下标配对；顶层 `note` 与 `card_ids` 兼容输入保留。② **读卡说明**：`board_read_cards` 的 `latest` 改为「本轮绑定提交仍读提交快照（`basis.source=submission`），未绑定提交读当前已保存且获准的板面（`basis.source=current`）」，`submission` 仍要求有效提交身份与快照；工具说明与 `source` 参数说明同步，实际下发的 JSON Schema 已带该说明。③ **话题规则**：`TOPIC_POLICY` 区分等待批准仍在原话题、导航落实后可以说已切换、上下文准备失败时说明「已切换到目标话题，回答准备失败」并等待恢复、导航本身失败按程序报告的当前位置说明。④ **提问入口**：`INTERACTIVE_POLICY` 删除「信息不足时在对话中自然询问」，与 `submission_turn_message()` 一起把缺失关键信息的提问统一指向 `ask_user`；仍只在缺失信息会改变目标、材料范围或成果时一次收集。定向：术语四文件 30 passed，引用/提示词相邻面 66 passed，`ask_user` 问答交付节点 9 passed，话题成功/失败/规则 3 passed；`python scripts/check_docs.py` 通过。）

<a id="tail-6905"></a>

最后核对：2026-12-12（**逐卡引用回执修复：同一张卡第 1 版与第 3 版正文相同、复用同一份内容归档时，回执仍按每个读取版本各返回一条，逐卡说明不合并；只做定向回归，未跑全量，提交带 `[skip ci]` 推送**：基线 `dc388c06`。① **根因**：`archive_and_attach_snapshots()` 把「归档去重」和「回执生成」共用一张 plan，同一 content hash 的第二个读取版本被去重掉，说明被 `_merge_note()` 拼到第一条。② **修复**：归档/消息关联仍按现有规则复用；plan 只负责真实归档去重，`items[]` 改为按 `normalized` 每个读取版本逐条生成，再用实际 `archiveId` 填 `refId`/`version`；移除 `_merge_note()`。两个版本可以共用同一 `archiveId` 与 `refId`，`count` / `refs` 仍只反映实际消息关联数量。`ReferenceBoardCardsTool` 保持逐卡 `note` 原值并加 `note_scope=卡片引用说明`，`card_ids` + 顶层 `note` 兼容不变。③ **定向验证**：首次建归档与已有归档两种参数下均返回两条 `items[]`（第 1/3 版各自说明，共用一份归档与一条关联）；不同正文版本、`card_ids` 兼容旧用例通过；材料/引用相邻面 39 passed，术语四文件 32 passed；`python scripts/check_docs.py` 通过。
