<!--
历史归档 A18 — interactive-tail-and-model-split-P114-to-P124.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 6557–6813 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="ev-p114-ci-regression"></a>

### P114 — v0.3.3 CI 回归修复（首屏板面规范化 / 陈旧断言 / Linux 窗口层隔离）（2026-11-16）

- **Status：** completed
- 触发：v0.3.3 发布 run 的 \`frontend\`（页面级验收 + windowFramePlacement）与 \`rust (ubuntu-24.04)\` 失败（归因见 P113 与 \`docs/releases/v0.3.3.md\`）。
- 修复：**(a)** \`frontend/src/stores/interactive.ts\` 的 \`load()\`：首次加载默认板面允许服务端规范化 id —— 板面读取落定后把 \`contextBoardId\` 更新为服务端 id，并用它读取可见范围 / 任务清单 / 意图视图；不再把「服务端规范化」误判成切板。新增 store 回归 \`q46-r11-load-board-normalization\`（旧代码红：可见范围 0 次；新代码绿）。**(b)** \`windowFramePlacement\` 旧调用断言：fixture 去掉无效 top/bottom（0 视为未提供），期望 \`top=30\` 与实现一致。**(c)** \`frontend/src-tauri/src/main.rs\`：\`window_frame\` 模块 \`#[cfg(windows)]\` 隔离；托盘窗口事件与窗口初始化/退出按平台分派；非 Windows 只建普通主窗口；窗口 IPC 经 \`window_ipc\` 门面（Windows 真实命令 / 非 Windows 可编译占位）。Linux \`cargo check\` 从 39 个错误降到 0。
- 验证：前端定向回归（q46-r7/r8、页面级验收、e2、windowFrame、ImpactConfirm、n8 与新增回归）全绿；\`vue-tsc --noEmit\` 0；\`cargo test --bin qio\` 58 passed、单实例跨进程契约 3 passed；\`cargo check\` 0。CI run \`43872314668\`（main push，受测提交 \`fb56335a\`）：\`frontend\` / \`rust (ubuntu-24.04)\` / \`backend (py3.11)\` 均通过（py3.11 前一次失败为计时敏感用例，按既有口径复跑通过）。
- 边界：本轮只修 CI 回归，不重新构建/不发布安装包（v0.3.3 已发布资产不变，这些修复进入后续版本）；backend (windows-latest) 结论以 Actions 完整 run 为准。
- 证据：\`_lead-logs/qio032-46/r11/\`（红/绿日志、定向回归日志）；提交 \`e32b4756\`（frontend + window layer）、\`fb56335a\`（Linux IPC 引用收口）。

<a id="ev-p115-credential-billing"></a>

### P115 — 凭据厂商新增 Command Code / OpenCode，区分套餐与 API 调用（2026-11-17）

- **Status：** completed
- 需求：凭据可选厂商增加 **Command Code** 与 **OpenCode**，并区分「套餐（订阅额度）」与「API 调用（按量计费）」两种接入方式，避免用户拿订阅 Key 往按量地址发、或反过来。
- 实现：\`backend/src/agent/credentials/providers.py\` 的 \`ProviderPreset\` 增加 \`billing\`/\`billing_label\`（\`plan\`→套餐、\`api\`→API 调用，随 \`/api/credentials/providers\` 下发）；新增四条预设：
  - \`commandcode\`「Command Code（套餐）」：\`https://api.commandcode.ai/provider/v1\`，默认 \`deepseek/deepseek-v4-flash\`；说明 GOAT/Pro/Max/Team 套餐的 API Key 计入套餐用量，**Go 套餐不含 API 访问**；Claude 系列在高级设置改用 Anthropic 协议（同一地址）。
  - \`commandcode-api\`「Command Code（API 调用）」：同一地址，Provider 按量套餐按实际调用计费。
  - \`opencode-go\`「OpenCode Go（套餐）」：\`https://opencode.ai/inference/go/openai/v1\`，Go / Go Plus / Go Teams 订阅含固定月额度。
  - \`opencode\`「OpenCode（API 调用）」：\`https://opencode.ai/inference/openai/v1\`，OpenCode Console 充值按量计费；免费模型仅 OpenCode 客户端可用。
  前端 \`ProviderPreset\` 类型补 \`billing\`/\`billing_label\` 可选字段；预设名称直接带「（套餐）/（API 调用）」后缀，下拉与说明沿用现有厂商提示，不新增硬编码列表。
- 验证：后端 \`pytest tests/test_model_catalog.py tests/test_identify.py tests/test_credentials.py tests/test_credential_endpoint_api.py\` 全部通过（新增预设字段/地址/计费方式断言）；前端凭据表单与模型设置定向 vitest 通过；\`vue-tsc --noEmit\` 0；\`check_docs.py\` 通过。
- 边界：未发版；「能否调用/额度」仍由保存后的一次真实请求验证，预设只给默认值；OpenCode Go 的 \`x-opencode-session\` 会话头当时被当成建议项、QIO 未发送，**这个判断已于 2026-12-03 更正**：网关自 2026-09-06 起对缺头请求直接 400，见 P125；Command Code 的 Provider 按量档位与模型可用性以服务端账单/目录为准，界面不写死价格。
- 证据：\`backend/src/agent/credentials/providers.py\`、\`backend/tests/test_model_catalog.py\`、\`frontend/src/services/api.ts\`；提交见本轮 git log。

<a id="ev-p116-release-v034"></a>

### P116 — v0.3.4 发布（2026-11-17）

- **Status：** completed
- 基线：\`main\` @ \`6241783e\`（0.3.3 + 板面规范化/上传超时修复 + Command Code / OpenCode 厂商）→ release commit \`d4670bd3\`。tag \`v0.3.4\`（annotated \`00c77ec0\`）指向该提交；GitHub Release v0.3.4 已发布（exe / .sig / latest.json）。
- 构建：\`scripts/build_installer.ps1 -DistDir D:\qio-dev\dist-0.3.4-release\`（模型 + 自带 Python 运行时 + sidecar + 卸载助手 + tauri build + NSIS 补丁 + minisign 签名 + latest.json），产出 \`QIO_0.3.4_x64-setup.exe\` 129,200,744 字节 / SHA256 \`f3c1fbb986507d2d9564b72e90a7bafdeb52dc92223dbe2f2bfc9462bdabffb9\`。
- 发布闸门：18 PASS / 0 FAIL / 0 SKIP（受测 commit=\`d4670bd3\`、安装包哈希与 SHA256SUMS、latest.json 版本/无 BOM/签名 key id、NSIS 载荷 0.3.4、sidecar 与 release 构建逐字节一致、模型清单、构建 manifest \`signing=signed\`）；结果写入 \`docs/releases/release-history.jsonl\`。
- CI：push main 触发 run \`44037155678\`，**10/10 job 全部 success**（frontend、backend py3.11/py3.12/windows、rust windows/ubuntu、install e2e、docs、frozen worker、preflight）。
- 发布验证：公开 latest.json（\`https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json\`）HTTP 200、\`version=0.3.4\`，内容与本地 latest.json SHA256 一致；Release 资产 exe / .sig / latest.json 均已上传；下载 URL 走 \`ghfast.top\` 加速。
- 未验证边界：真实签名更新链路端到端、跨 Windows 账号/会话、安装版 GUI 真机矩阵、Windows Authenticode（沿用 0.3.3 口径）。
- 证据：\`docs/releases/v0.3.4.md\`、\`dist-0.3.4-release/\`、\`_lead-logs/qio032-46/r11/build-0.3.4.log\` 与 \`publish-0.3.4.log\`。

<a id="ev-p117-interactive-action-area"></a>

### P117 — 互动模式底部操作区重做（常驻把手 / 线框弧长揭示 / 玻璃面板 / 工具栏 rail）（2026-11-17）

- **Status：** completed
- 需求：按用户确认的互动预览重做互动页底部操作区（形态与动效参考 `C:\Users\zxy\Downloads\QIO_Animated_Chat_Preview.html`，实现以仓库真实组件、主题令牌与真实数据为准）：收起＝轻量操作行（左模式切换 / 中常驻把手 / 右板面工具）+ 独立胶囊输入；展开＝消息区在操作行上方长出，同一根把手固定在面板顶边，顶边由把手与左右两段细线接成，两侧线包住左右操作按钮、到输入胶囊实测水平中线处完全淡出；线框按弧长揭示（两条镜像 SVG 开放路径），高度与揭示在同一时间步临界阻尼补间（展开 11 s⁻¹ / 常规收起 21 s⁻¹ / 拖动跟手 45 s⁻¹）；玻璃材质集中在聊天面板、按真实面板范围裁剪；减少动画直接落最终几何。
- 实现：
  - 新建 `frontend/src/components/interactive/v2/conversationMotion.ts`：临界阻尼轴（dt 夹取 / 吸附）、解析进度与反解、镜像路径 + 解析弧长 + dasharray 揭示 + 玻璃裁剪/渐显 + 渐变色端点；纯函数可离线单测。
  - 重写 `frontend/src/components/interactive/v2/InteractiveConversation.vue`：消息区 / 操作行 / 事项行 / 胶囊结构；`#mode-switch` / `#toolbar` 槽；同一根把手（点击开合、展开态拖动、↑/↓/Home/End、Esc 层级先取消拖动再收起，点击与超过阈值的拖动分开）；点击或聚焦输入区自动展开；开合 / 拖动只改显示并保持草稿、附件、排队、生成与阅读位置；chatFrameState 继续发布真实可见矩形（收起 / 卸载 null）；减少动画直接落位。
  - `frontend/src/views/InteractiveView.vue`：模式切换移入操作行左侧、工具栏走 rail 形态、浮层宽度与消息列/胶囊同轴（860）；删除旧收起条与整条胶囊工具栏覆盖。
  - `frontend/src/components/interactive/BoardToolbar.vue`：`rail` prop（默认关闭时 dock 行为不变）——透明单行、独立按钮、按自有实测宽度 full→icons→more 三档降级（撤销 / 重做 / 书签 / 提交详情收进「更多」，更多面板 Esc / 外点 / 焦点回位）；`AddMenu.vue` 增 `iconOnly`；`SubmitCluster.vue` 增 `hideDetails` 与 `openDetails()`；`frontend/src/interactive/toolbarLayout.ts` 增 `railToolbarMode`（阈值按真实渲染实测校准）。
  - 测试：新增动效 / 线框几何单测、底部操作区布局守卫、rail 工具栏与三档降级单测；更新对话区 / 几何桥 / 页面壳守卫；删除随旧布局失效的输入区模式入口用例。
- 验证：`npx vue-tsc --noEmit` exit 0；前端全量 vitest 与定向回归通过（日志见证据）；系统 Edge + CDP 实机（隔离数据域 + 本机 fake provider）：1000×600 点击→两侧横线首次到角 229.7ms（帧量化 231.1ms；预览同尺寸基准 218.4ms；验收窗 190–250ms），左右同步且起点 = 把手端点、竖边接续、SVG 高 = 胶囊中线 245、同帧更新 49/0/0；展开高度 50%/90% = 172.4/372.8ms、settle 847.2ms，收起 settle 462.9ms；线框离屏渲染像素确证可见；工具栏三档（1000/1440=full、900=icons、800/720=more）与更多菜单、暗/亮主题、1440/1000/900/800/720 视口、排队（「正在回复 · 已排队 1 条」）与待确认入口、键盘 / 拖动 / 拖动中 Esc / 减少动画 / 窗口变化、chatFrameState（展开矩形、收起 / 卸载 null）、草稿 / 附件 / 滚动 / 发送 / 提交 / 模式切换不变量均通过；实机取证 PASS 50 / FAIL 0 / UNVERIFIED 0，无页面 console error。
- 边界：未做 Tauri 安装版真机验收；fake provider 只证明 QIO 自身链路，不证明真实厂商 / Tauri 原生窗口 / Windows 原生拖放；触屏 / 触控笔手势未覆盖。动画「到角」时刻位于上一帧与首个满足帧之间（报告同时给出线性插值与帧量化值）。
- 证据：`_lead-logs/interactive-action/final/{summary.json,report.md,shots/}`（逐项结果与截图）、`_lead-logs/interactive-action/preview-baseline.json`（预览基准）、`scripts/verify-interactive-action/run.ps1`（一键复跑）；改动文件见本轮提交。

<a id="ev-p118-bottom-area-motion"></a>

### P118 — 互动底部操作区动效修订：线框出现/消失同速非线性 + 消息随把手同步/下沉虚化（2026-11-22）

- **Status：** completed
- 需求（用户 2026-11-17 演示修订，2026-11-22 确认实现）：问题三实际是「边框线消失明显快于出现」——出现与消失必须同速，且两个方向都使用非线性动画；消息内容的下降/消失速度要和扁长把手同步，把手永远在消息上方、不遮住上升/下降中的消息；在此基础上再叠加消息虚化。
- 实现：
  - `frontend/src/components/interactive/v2/conversationMotion.ts`：移除「展开 11 / 收起 21」两条临界阻尼轴，改为单条 **650ms、`easeInOutCubic`（慢-快-慢）时间轴**（中途反向按剩余距离等比缩短）；新增 `conversationContentMist(progress)` 纯函数（进度 ≥0.5 不虚化、≤0.15 完全消失：opacity 1→0 + blur 0→6px，smoothstep）。
  - `frontend/src/components/interactive/v2/InteractiveConversation.vue`：高度 / 线框揭示 / 内容虚化共用同一个归一化 `progress`；点击开合 650ms 同速非线性，拖动保持直接跟手、线框保持全揭示，减少动画直接落位；空态覆盖层固定在面板顶边下方 40px（`--ic-empty-top`），随把手同速升降；消息流关闭浏览器滚动锚定（`overflow-anchor: none`），否则浏览器 scrollTop 修正会吃掉消息区随把手的位移；`.empty` 的绝对定位包含块改为 `.ic-stream`，空态不再随 scrollTop 滚动/跑到把手上方。
  - 测试：`conversationMotion.test.ts` 重写（时间轴对称 / 非线性 / 虚化映射 / 几何口径不变）；`bottom-action-area-layout.test.ts` 守卫更新（同速非线性、消息跟随、虚化、overflow-anchor、空态偏移）；MessageStream 无产品改动。
  - 取证 harness：`scripts/verify-interactive-action/frames.mjs` 口径改为 650ms 慢-快-慢（到角窗口 0.28–0.62s），新增「出现/消失 settle 差 ≤120ms」「25/50/75% 进度符合 easeInOutCubic」两项断言；反向 / 拖动场景抓取时机按新时间轴调整。
- 验证：`npx vue-tsc --noEmit` exit 0；定向 vitest（动效 / 布局 / 对话区 / 几何桥 / MessageStream）全绿；系统 Edge + CDP 实机（隔离数据域 + fake provider，1000×600）：
  - 线框：点击→到角 386.6ms（帧量化 391.9ms）；展开 settle 675.4ms、收起 settle 657.6ms（同速差 17.8ms）；展开归一化进度 25%/50%/75% = 0.056/0.492/0.940，收起 = 0.055/0.489/0.940（时间镜像）；高度与揭示同帧更新 37 同帧 / 1 reveal-only / 0 height-only。
  - 消息同步：空态内容顶 = 面板顶 +40px 恒定、与把手底间距 20.5px、0 重叠帧、逐帧位移误差 0；有消息时消息区与面板逐帧同步误差 0（scrollTop 不变）；收起时 opacity 单调 1→0、blur 0→6px，把手全程在消息上方。
  - 不变量：拖动跟手（抓握 255 → 253/273/280）与松手保留、快速反向连续、减少动画落位、草稿 / 附件 / 排队 / 滚动位置 / 发送 / 模式切换 / chatFrameState 均通过；实机取证 **PASS 52 / FAIL 0 / UNVERIFIED 0**，无页面 console error。
- 边界：未做 Tauri 安装版真机验收；fake provider 只证明 QIO 自身链路；虚化半径 6px、虚化窗口 0.5→0.15 进度为演示确认口径，后续可调；旧预览 216ms 到角口径已失效，仅作历史参照。
- 证据：`_lead-logs/interactive-action/{summary.json,report.md,shots/}`、`_lead-logs/impl-verify/final/{result.json,shots/}`、`_lead-logs/impl-verify/rec/{real-open-close.gif,real-close-slow.gif,real-open-close-montage.png}`、`_lead-logs/demo/`（确认用演示页）；改动文件见本轮提交。

<a id="ev-p119-bottom-area-overflow"></a>

### P119 — 互动底部操作区：消息/滚动条溢到边框外修复 + 操作行左右对齐与右侧按钮统一（2026-11-22）

- **Status：** completed
- 来源：用户实机截图反馈——滚动会话时消息与 QIO 滚动指示条出现在面板顶边线以上、滚动条穿过边框；以及之前的问题一（模式切换与输入胶囊未左对齐、右侧按钮样式不一致）。
- 修复 1（溢出）：
  - `InteractiveConversation.vue` 的消息区 `.ic-stream` 增加顶部裁切 `clip-path: inset(var(--ic-frame-top, 17px) 0 0 0)`，`--ic-frame-top` 由 `drawFrame` 按实测把手中心写入：滚动消息与 QIO 滚动指示条只在顶边线以下绘制，不再溢到边框/把手上方。
  - 撤销上一版把 `.stream` 改成 `position: static` 的做法：QIO 滚动指示条依赖滚动容器做滚动偏移补偿，改成 static 后指示条会随 scrollTop 漂出面板；恢复 MessageStream 自己的 `position: relative` 后滚动条重新贴住面板内缘。
  - 空态：用 `data-ic-empty` 隐藏滚动指示条（贴底 settle 早期会把空态算成可滚动），并继续保证空态距面板顶边 40px；顶部裁切作为兜底，不再依赖与 MessageStream 抢写 scrollTop。
- 修复 2（问题一对齐）：`.ic-rail` 左右内边距 8px → 12px，与输入胶囊同边界；模式切换高度 30px → 32px、字号与右侧工具一致。实测（1000×600）：模式按钮左缘 82 = 胶囊左缘 82，右侧工具组/提交按钮右缘 918 = 胶囊右缘 918，行内按钮全部 32px（2026-11-23 用户要求再向内收，P120 已改为 24px 内边距，见 P120）。
- 修复 3（问题一右侧按钮统一，`BoardToolbar.vue` rail 样式）：添加 / 撤销 / 重做 / 书签 / 详情 / 提交统一 32px 高、14px 圆角、`--sp-2` 内边距、同一描边 / 底色 / 字号；「＋」改为继承文字色；提交按钮补透明描边以与禁用态同尺寸；所有禁用态统一为 `--text-faint` + `--bg-inset` + `--border-subtle`（不再有的半透明、有的换底）。
- 验证：`npx vue-tsc --noEmit` exit 0；定向 vitest 33 passed；实机 1000×600 隔离数据域截图与量值：滚动消息 + 滚动条时内容顶边被裁在 271+17px 的顶边线以下、滚动条右缘 927 < 面板右缘 930、顶边线以上无可见消息像素；空态 offset 恒 40px、`data-ic-empty` 时指示条 `display: none`；取证 harness 仍 **PASS 52 / FAIL 0 / UNVERIFIED 0**；前端全量 `npm test` 全绿。
- 边界：顶部裁切只作用于消息区的视觉绘制，不改变滚动位置 / 元素测量（chatFrameState 与消息同步测量仍用未裁切矩形）；窄窗口三档工具栏由 harness 多视口检查覆盖。
- 证据：`_lead-logs/fix-20261122/{rail-metrics.json,metrics.json,shots/}`（操作行前后对照、溢出修复前后截图）；harness 见 `_lead-logs/interactive-action/`；改动文件见本轮提交。

<a id="ev-p120-bottom-area-inset"></a>

### P120 — 互动底部操作区：左右按钮组再向内收，外缘落进输入胶囊两端半圆（2026-11-23）

- **Status：** completed
- 来源：用户反馈「按钮再往里收，尽可能保证在输入框的左右两侧半圆里面」——上一版把按钮外缘对齐到胶囊最外侧直边端点，视觉上仍顶在胶囊两端。
- 实现：`.ic-rail` 左右内边距 12px → **24px（`--sp-6`）**。输入胶囊高 54px（border-radius 999 → 端部半圆半径 27px）；操作行最外侧按钮 32px 高、圆角 14px，外移 24px 后其外侧圆角端正好落在胶囊两端 27px 的半圆水平范围内。
- 验证（实机 Edge + CDP，收起态）：
  - 1000×600：胶囊 82–918，模式按钮 94–173（外侧圆角 94–108 在左半圆 82–109 内），提交按钮 822.8–906（外侧圆角 892–906 在右半圆 891–918 内）。
  - 800×600：胶囊 61–739，最右「更多」按钮 695–727（圆角端 713–727 在右半圆 712–739 内）；720×600 同理。
  - 1440 / 1000 / 900 / 800 / 720 五档：把手 / 模式 / 最外侧按钮命中全部为 true、面板无溢出、line-height 不变；视觉对照见 `rail-inset-compare.png`。
- 验证：`npx vue-tsc --noEmit` exit 0；布局守卫更新为 `padding: 1px var(--sp-6)`；前端全量 `npm test` 全绿。
- 边界：24px 是「按钮外侧圆角端全部落进 27px 半圆区」的最大公约位置；再往里收会让模式文字/工具组离开胶囊对应端，需要改胶囊半径或按钮尺寸。
- 证据：`_lead-logs/fix-20261122/shots/{rail-inset-compare.png,40-collapsed-1000.png,40-collapsed-800.png,41-inset-*.png,zoom-42-inset-*.png}`；改动文件见本轮提交。

<a id="ev-p121"></a>

### P121 — 互动底部操作区：左右按钮统一为 28px 同款样式，按钮缩小换来与输入胶囊的间距（2026-11-24）

- **Status：** completed
- 来源：用户反馈「左侧和右侧的按钮在样式和与输入框的间距都会有些问题，按钮应该用统一的样式且通过按钮的缩小来增加和输入框的间距」。
- 样式统一：
  - 左侧模式切换从「透明胶囊 + 圆点文字」改为与右侧工具按钮完全同款：**28px 高、`--qio-ui-radius`（14px）圆角、`--bg-surface` 白底、`--border-subtle` 中性描边、`--fs-sm` 字号**，hover 时 `--bg-inset` + `--border-strong`；强调圆点保留。
  - 右侧添加 / 撤销 / 重做 / 书签 / 详情 / 提交全部 32px → **28px**；图标按钮 28×28；提交/详情同高同 padding，禁用态规则沿用 P119。
- 间距：操作行 `min-height` 36 → **30px**（28px 按钮上下各 1px），`.ic-dock` 顶部新增 **6px** padding；按钮底到胶囊顶从 **2px → 7px**。总 chrome 高度仍为 98px（收起态总高不变，不引起面板几何跳变）。
- 验证（实机 Edge + CDP，收起态）：
  - 1000×600：root 453–551（h=98 不变）；rail 453–483（h=30）；胶囊 82–918（top 489）；模式按钮 94–173、提交 822.8–906，均 h=28；按钮底 482 → 胶囊顶 489，间距 7px。
  - 800×600 / 720×600：右侧最外「更多」按钮 28×28（800 下 699–727，胶囊右缘 739），无溢出；模式按钮样式实测 `h=28px / bg=rgb(255,255,255) / border=rgb(231,231,228) / radius=14px / fs=12.5px`，左右完全一致。
- 验证：`npx vue-tsc --noEmit` exit 0；定向 vitest（布局守卫 + rail 源码守卫 + 可读性守卫）33 passed；前端全量 `npm test` 全绿。
- 边界：28px 是为桌面鼠标/触控板留出的紧凑尺寸，仍高于常见 24px 最小点击区；若后续要更强调「小而密」，可再降到 26px（行高 28px）并把间距拉到 9px，需要同步改布局守卫。
- 证据：`_lead-logs/fix-20261124/shots/{50-collapsed-1000.png,50-collapsed-800.png,50-collapsed-720.png,zoom-51-*.png}`；改动文件见本轮提交。

<a id="ev-p122"></a>

### P122 — 对话页间距 v1：卡片/区块统一 12px、消息上下 12px、composer 两侧 gap 相等（2026-11-24）

- **Status：** completed
- 来源：用户看完对话页间距检查报告后确认先做一版试试（本轮不改互动页）。
- 实现：
  - `ChatColumn.vue` 的 `.chat-column` 增加 `gap: var(--conversation-card-gap, 12px)` 作为卡片/区块纵向间距的**唯一来源**；删除 `.topic-bar` margin-bottom 与 `.chat-box` margin-top（话题→聊天 24 → **12px**）；`.topic-details` 是 chat-column 的子项，margin 归零（原先与 gap 叠加成 18/24 → **12px**）；`.status-zone` 只保留 `margin: 0 12px`。
  - `MessageStream.vue` 的 `.stream` 上下内边距 20/12 → **12/12**；轮次间 26px 保留为「消息节奏」；`.topic-main` 横向内边距 16 → **12px**（话题标记 / 消息 / 输入区左缘统一 353px）。
  - `ComposerDock.vue`：保持原三列 `auto | minmax(0,860px) | 54px`，两侧 gap 统一 12px（≤700 为 8px）：mode 左贴、星球右贴、两端贴齐；胶囊宽度回到原值（1000 下 441）。取舍：mode(79) 比星球(54)宽，胶囊中心比卡片中心右移 12.5px；居中版对照见证据 `variants/`。
  - `ComposerEntries.vue` 的 `.entry-row` padding 9/9 → `0 0 12px`：消息内容→入口 12、入口→胶囊 12、胶囊→卡片底 13（浏览器注入模拟实测）。
  - `.input-pill` 内边距 6/7/6/8 → 6/8 对称。
  - 测试：`chat-box-layout.test.ts` / `design-guards.test.ts` 更新（卡片 gap 单源、composer 两侧 gap 12、消息 12/12 守卫）；rail 与可读性守卫保持。
- 实测（实机 Edge + CDP，滚动到顶）：
  - 1000×600：话题→聊天 **12**；mode→胶囊 / 胶囊→星球 **12 / 12**；两端贴齐（mode 左 353、星球右 951）；胶囊中心 664.5 vs 卡片中心 652（+12.5）；胶囊宽 441；话题标记 / 消息 / 输入左缘均 353；详情展开 12/12。
  - 1440×600：gaps 12/12；胶囊宽 860；胶囊中心 884.5 vs 卡片中心 872（+12.5）；mode/星球两侧各内缩 10.5px（整组居中）。
  - 800×600：gaps 12/12；胶囊宽 261；中心 +12.5。700×600：gaps 8/8；胶囊宽 446；中心 366 vs 卡片 380（−14）。
  - 已知取舍：左侧 mode 实际宽 79px、右侧星球 54px；**「两侧 gap 相等 + 两端贴齐」与「胶囊严格居中」不能同时满足**。本版选前者（视觉等距），居中版（gaps 12/37、胶囊中心=卡片中心、宽 416/856）对照截图在 `variants/`；**用户 2026-11-24 确认按等距版走**（见 P123）。
- 验证：`npx vue-tsc --noEmit` exit 0；定点 vitest（chat-box / ChatColumn / design-guards / scroll-fit）47 passed；前端全量 `npm test` **636 files / 5615 tests 全绿**；互动页 harness 不受本次改动影响。
- 证据：`_lead-logs/fix-20261124-conversation-spacing/shots/{before-after-1000.png,final-equal-1000x600.png,final-equal-1440x600.png,final-equal-800x600.png,final-equal-700x600.png,final-equal-1000-details.png}`、`variants/`（居中版对照）；改动文件见本轮提交。

<a id="ev-p123"></a>

### P123 — 记忆星球页背景与对话页同色；互动把手改为默认洋红 / 选中白底洋红边（2026-11-24）

- **Status：** completed
- 来源：用户确认 P122 按等距版走；并要求「记忆星球界面背景色换成同 QIO 对话模式背景相同的颜色；互动模式扁长把手未选中为主题洋红色，选中为白色、边框主题洋红色」。
- 实现：
  - `tokens.css` 新增全应用页面铺底令牌 `--app-backdrop`（暗/亮两套）= 对话页原有的「左上洋红径向渐变 + `--bg-base`」。
  - `ConversationView.vue` 的整窗 `::before` 改用 `var(--app-backdrop)`；`PlanetView.vue` 的星球铺底 `::before` 由 `var(--planet-void)` 改为同一个 `var(--app-backdrop)`，两页背景完全同源。
  - `InteractiveConversation.vue` 的 `.ic-lever-bar`：默认 `background: var(--accent)` + `border: 1px solid var(--accent)`；`hover / focus-visible / data-ic-expanded="true" / data-ic-dragging="true"` 时 `background: var(--on-accent)`（QIO 的 on-accent 白）+ `border-color: var(--accent)`；移除旧的 `color-mix` 悬停色与拖动强调色规则。
  - `bottom-action-area-layout.test.ts` 增加把手配色守卫（默认洋红、选中白底洋红边）。
- 验证（实机 Edge + CDP，light 主题）：
  - 把手默认 `rgb(197,27,125)` / 边框同色；悬停与展开（选中）`rgb(255,238,248)` / 边框 `rgb(197,27,125)`；条高仍 5px（含 1px 边框）。
  - 对话页与星球页 `::before` 计算值一致：`radial-gradient(at 0% 0%, rgba(197,27,125,.12) 0, transparent 46%)` + 底色 `rgb(252,252,251)`；截图见证据。
  - `npx vue-tsc --noEmit` exit 0；定向 vitest（InteractiveConversation / PlanetView / mp-a-layout / design-guards / 布局守卫）113 passed；前端全量 `npm test` **636 files / 5615 tests 全绿**。
- 边界："白色"使用 QIO 语义令牌 `--on-accent`（#ffeef8，暗/亮主题一致），不是硬编码纯白；`--planet-void` 保留给既有 WebGL 虚空语义，本次只改页面铺底。
- 证据：`_lead-logs/fix-20261124-colors/shots/{lever-states.png,background-match.png,01-lever-collapsed.png,02-lever-hover.png,03-lever-expanded.png,04-planet.png}`；改动文件见本轮提交。

<a id="ev-p124"></a>

### P124 — 星球页四项修复：打开不再弹「全局搜索」、管理态收起补左侧回归、窄窗模式按钮保持完整、开关稍慢（2026-11-24）

- **Status：** completed
- 来源：用户反馈「每次从对话页点记忆星球都会出现『全局搜索』」「记忆星球动画少了从左侧直接回归到对话模式小球的动画」「互动模式变窄时模式切换按钮不用再变短」「星球打开/关闭速度有些过快」。
- 1) 打开星球不再冒出「全局搜索」：
  - 它本来是页面工具行**搜索按钮的用途说明**（`v-qio-tip`），只应在悬停搜索图标或键盘 Tab 到它时出现；
  - 根因：打开星球时 `focusInitialPlanetControl` 把焦点移入第一个可用控件（正是搜索按钮），tooltip 的 `focusin` 规则对**程序性聚焦**也立即显示；
  - 修复：`focusInitialPlanetControl` 在本次 `focus()` 前后用 `suppressTip(first, true)` 临时停用该锚点，下一帧恢复；真实悬停 / 键盘聚焦仍会出现。新增 `planet-dialog-a11y` 用例守卫 `tipState.open === false`。
- 2) 管理态收起补回「从左侧回到入口小球」的连续动画：
  - 根因：`close()` 开头 `manage.applyProgress(0)` 把管理展开进度一帧归零，星球会从左侧管理位瞬移回中央，再走原有收缩；
  - 修复：管理态下改为 `manage.setExpanded(false)`，管理进度沿自己的收起曲线与退出**同刻**归零；尾段结束再 `applyProgress(0)` 兜底，保证小球落在入口正中。普通浏览态（progress=0）不触发；
  - 实机逐帧：画布中心约 28 → 474 → 678 → 833 → 906 → 923px，画布宽约 944 → 830 → 530 → 278 → 187 → 143 → 63 → 54px，轨迹连续、无中央瞬移。
- 3) 互动模式窄窗模式按钮不再缩短：
  - 删除 `InteractiveView.vue` 里 `@media (max-width: 640px)` 的「只留圆点 / 缩 padding」规则；
  - 430 / 500 / 560 / 640px 实测完整「互动模式」均显示（按钮 79×28），右侧工具不溢出；`bottom-action-area-layout.test.ts` 增加守卫。
- 4) 星球打开/关闭稍慢：
  - `tokens.css` 低频令牌：`--mo-3-prepare` 180→210ms、`--mo-3-expand` 520→600ms、`--mo-3-settle` 220→250ms、`--mo-3-collapse` 420→500ms；
  - `PlanetView.vue` 脚本 fallback（`OPEN_MS/SETTLE_MS/FADE_MS`）与 `?planetdemo` 覆盖值同步到新基准；`PlanetView.test.ts` 的固定等待按新时长调整。
- 验证：`npx vue-tsc --noEmit` exit 0；定向 vitest（PlanetView / a11y / mp-a-layout / tokens / PlanetDock / 布局守卫）107 passed；前端全量 `npm test` **636 files / 5616 tests 全绿**；实机 CDP 复核 tooltip、关闭轨迹、窄窗排版与开合时长。
- 边界：初始焦点仍按 #38 落在第一个可用控件，只抑制本次说明浮层；速度调整只改星球低频令牌，不改变缓动曲线与其他高频动效。
- 证据：`_lead-logs/fix-20261124-planet-close/{manage/montage.png,manage/frames/,mode/interactive-{640,500,430}x600.png}`、`_lead-logs/fix-20261124-colors/shots/07-planet-open-no-tooltip.png`；改动文件见本轮提交。

<a id="ev-p114-model-split-m1"></a>

### P114 — 模型拆分 M1：安装包去模型 + 内容寻址模型包（2026-11-30）

- **Status：** completed（仅 M1；客户端下载与增量更新未开始）
- 目标：模型不再随安装包分发，改为可独立更新的产物；应用本体更新时不再重复下载 90.9MB 模型。
- 已实现：
  - `scripts/models/build_model_pack.py`：把模型目录打成 `models/<name>/<sha256>.zip`（zip 条目按路径排序、时间戳固定 → 同输入同哈希）+ `models.json`（体积、逐文件 sha256、OSS 主源与 GitHub 兜底 URL）；构建完重新打开 zip 逐文件核对 sha256，不符即非零退出。
  - `frontend/src-tauri/tauri.conf.json`：`bundle.resources` 移除 `resources/models`。
  - `scripts/build_installer.ps1`：第 1 步改为「取模型 → `.build-tmp/models` → 打模型包到 dist」，不再往 Tauri 资源目录塞模型。
  - `scripts/release_gate.py`：`check_models` → `check_model_pack`（清单与 zip 自洽、逐文件 sha256、拒绝第三方加速节点地址）；`bundle.config` 反过来要求 resources 里**没有** models；自检新增三个反例。
  - `scripts/models/fetch_model.py` 文案、`docs/SETUP.md` 模型章节同步。
- 验证：`python scripts/release_gate.py --selftest` 14/14 通过（含「缺模型包」「模型包被改」「下载地址用第三方加速节点」三个新反例）；模型包连跑两次 sha256 相同（`9e1a582d…`，55,370,028 字节）；`model.onnx` 的 sha256 与 `fetch_model.py` 钉死的 fp32 值一致；`build_installer.ps1` 与改动脚本语法解析 0 错误；`fetch_model.py --dest` + `build_model_pack.py` 串跑产出同哈希。
- 未验证边界：**没有跑完整 `tauri build`**（缺更新签名口令），所以「安装包实际体积」与「安装目录里没有 models」仍是估算与配置推断；客户端首启下载（M2）未实现，本分支新装机器暂时只有 BM25；`licenses/third-party.json` 与 `THIRD-PARTY-NOTICES.md` 里「随安装包分发 / 见 resources/models」的措辞尚未随模型包重新生成（合规事实不变：许可证与 NOTICE 已打进模型包内）。
- 证据：分支 `feat/model-split-and-delta-20261130`（worktree `D:\qio-dev\qio-msd`）；设计 `docs/superpowers/specs/2026-11-29-model-split-and-delta-update.md`；计划 `docs/superpowers/plans/2026-11-30-model-split-and-delta-update.md`。

<a id="ev-p115-model-pack-m2"></a>

### P115 — 模型包下载器与首启安装（2026-12-01）

- **Status：** completed（M2 全部：壳侧下载 + 前端设置入口）
- 已实现：
  - `frontend/src-tauri/src/model_pack.rs`：下载（多源依次尝试、Range 续传、失败保留断点）→ 整包 sha256 校验 → 解包（只写清单列出的文件，逐文件边写边校验，路径一律过 `safe_join`）→ 原子发布（旧目录先挪开再改名）→ 写 `.ready` 指纹。
  - 安装目录迁移：0.3.x 升级上来的机器如果安装目录里还留着 `models/`，先按清单校验再复制，**不重新下载**。
  - 命令 `qio_model_pack_status`、`qio_model_pack_install`；启动时后台装包（不阻塞启动），成功后发 `qio://model-pack-ready` 事件；下载过程每 200ms 发一次 `qio://model-pack-progress`（带已下载/总大小）。
  - 前端：设置页「模型与服务 → 语义检索模型」卡片（状态 / 下载按钮 / 百分比进度 / 失败原文 / 重启后生效提示），服务层 `frontend/src/services/modelPack.ts`，设置搜索索引新增 `models.pack`。
  - `Cargo.toml` 增加 `reqwest`(blocking/rustls)、`zip`(deflate-flate2)、`flate2`(rust_backend)：三者本就在 `Cargo.lock` 里，第三方声明不变。
- 验证：`cargo test --bin qio` 71 passed（新增解包 deflate、篡改内容、未列出条目被忽略、发布替换旧目录、`verify_dir` 双分支等用例）；`cargo check` 0 warning；**真实联调**：模型包 55,370,028 字节上传到 OSS 后，`real_download_from_oss`（`--ignored`）32.9 秒跑通：下载 → 整包校验 → 解包 → 发布 → `.ready`，落盘逐文件与清单一致。
- 未验证边界：**没有做真机视觉检查**（前端只跑了 `vue-tsc` 与定向 vitest，没有起应用截图）；下载完成后的「重启后端生效」只写了日志与事件，没有自动重启；多实例并发安装没做锁（依赖单实例互斥）；进度事件只按大小节流，没有做「已完成」终态事件。
- 证据：分支 `feat/model-split-and-delta-20261130`；设计 `docs/superpowers/specs/2026-11-29-model-split-and-delta-update.md`。

<a id="ev-p116-incremental-m3a1"></a>

### P116 — 增量更新 M3a-1：清单 v2、验签与 staging 下载（2026-12-01）

- **Status：** partial（协议 / 验签 / 下载完成；补丁还原、helper 替换、回滚未做）
- 已实现：
  - `update_manifest.rs`：`qio-update.json`（schema 2）解析与校验（路径安全、路径唯一、sha256 格式、只接受 http(s)）；`plan_update` 按本地 sha256 产出「跳过 / 走补丁 / 整文件」三态与预计下载字节数，补丁只在 `base_sha256` 与本地完全一致时启用。
  - `verify_signature`：与 tauri-plugin-updater 同一套流程（base64 → `PublicKey::decode` → `Signature::decode` → `verify(data, sig, allow_legacy=true)`），公钥用 tauri.conf 内嵌的那把。
  - `update_fetch.rs`：按计划把文件抓到 staging，逐文件 sha256 校验，**校验失败删断点**（防止坏字节被续传）；`model_pack::http_get_to_file` 抽成共享的续传下载，模型包与更新共用一份。
- 验证：`cargo test --bin qio` **80 passed**（新增清单 6 条 + 下载 3 条）；`cargo check` **0 warning**；`Cargo.lock` **新增 0 个 crate**（minisign-verify / base64 本就在依赖树里）；**真实产物验签**：0.3.5 安装包 + 它的 .sig + 内嵌公钥通过，改一个字节必须失败。
- 未完成：补丁生成与还原（FastCDC）、helper 进程替换已安装文件、注册表 `DisplayVersion` 同步、失败回滚、与现有 Tauri 更新通道的合流。
- 边界：`update_fetch` 与 `update_manifest` 目前只被测试覆盖，还没有接到任何命令或启动路径（接入前不会改变任何真实文件）。
- 证据：分支 `feat/model-split-and-delta-20261130`；设计 §2.3–2.4。

<a id="ev-p117-incremental-m3a2"></a>

### P117 — 增量更新 M3a-2：替换/回滚/自愈 + qio-update-helper（2026-12-01）

- **Status：** partial（替换链路与壳侧命令已跑通；补丁还原、前端接线、助手入包未做）
- 已实现：
  - `qio_core::update_swap`：`swap_in`（写 `.qio-new-<token>` 并校验 → `ReplaceFileW` 原子替换 + 留 `.qio-old` 备份；ReplaceFileW 不可用退回两次 rename，第二次失败立刻还原）、`rollback`、`recover`（目标缺失时把 `.qio-old` 改回去，清理未完成的 `.qio-new`）、`set_display_version_in`（键不存在返回 `KeyMissing`，不算失败）。
  - `src/bin/qio-update-helper.rs`：读 job JSON → 等父进程退出（超时可配）→ 自愈 → 逐文件替换 → 写 `DisplayVersion` → 可选重启；任何一步失败先回滚再退出 3；结果同时写 stdout(JSON) 与 `result_path`。
  - 壳启动最前面调用 `recover()`：上次更新中途失败留下的残留，启动时先自愈。
  - `update_apply.rs` + 两条命令：`qio_update_prepare`（取清单 → 验签 → 差分 → 下载到 staging，**不动已安装文件**，进度走 `qio://update-progress`）与 `qio_update_apply`（重新验签 → 写 job → 拉起 helper，随后由调用方走既有 `request_close(quit)` 退出）。helper 缺失或任何一步失败都返回错误，交给前端回退整包。
  - `Cargo.toml` 增加 bin target 与 windows-sys 的 `Win32_Storage_FileSystem` / `Win32_System_Registry` feature（只加 feature，不新增 crate）。
- 验证：
  - 单测：`cargo test --bin qio` 80 passed；`cargo test --lib update_swap` 5 passed（新建、替换并留备份、哈希不符不动旧文件、回滚、自愈两种残留）；`cargo check --all-targets` 0 warning。
  - **真机 E2E**（`D:\qio-dev\_e2e-helper`）：① 父进程存活 2 秒后退出 → 文件替换成功、旧文件成为备份、注册表 `DisplayVersion` 写成 9.9.9-test、退出码 0；② 安装登记键不存在 → 只告警、文件照样替换、退出码 0；③ 第二个文件哈希故意写错 → 第一个已替换的文件被**回滚**回旧内容、无残留、退出码 3、结果 JSON 记录 `rolled_back`。
- 前端接线：`services/updater.ts` 的 `downloadAndInstall` 先调 `qio_update_prepare` —— 成功则 `qio_update_apply` 后走 `request_close(quit)` 退出；**任何一步失败自动回退** Tauri 整包路径。`apply` 成功之后不再回退（避免两套安装机制并发）。
- 未完成：补丁生成与还原（FastCDC）；整包 NSIS 兜底路径的分流（现在增量失败即整包，已经是兜底）。
- 打包：`scripts/build_update_helper.ps1` 产出 `resources/qio-update-helper.exe`（release 384KB），`build_installer.ps1` 增加 4b 步骤与「非空占位」校验，`tauri.conf.json` 把它列为资源、`build.rs` 补占位 —— 安装后 `<安装目录>\qio-update-helper.exe` 就位。
- 边界：`update_swap` 只处理安装目录**顶层**文件（qio.exe / qio-backend.exe）；带子目录的运行时文件仍走整包。

<a id="ev-p118-incremental-publish"></a>

### P118 — 增量更新发布流水线：清单 v2 生成、独立签名与上传（2026-12-01）

- **Status：** partial（生成与签名链路已实现并本地验证；**未执行任何发布**）
- 协议修正：清单签名改为**独立文件** `qio-update.json.sig`（与安装包 .sig 同一形式），不再写进清单字段 —— 否则是"签名覆盖包含签名自己的文件"。
- 已实现：
  - `scripts/build_update_manifest.ps1`：从发布树（qio.exe / qio-backend.exe / 两个 helper / python-runtime）逐文件算 size+sha256，生成 `updates/qio-update.json`（无 BOM），再用 `npx tauri signer sign` 以**同一把私钥**签名，产物 `updates/qio-update.json.sig`。
  - `scripts/publish_release.ps1`：闸门之后调用清单生成；OSS 上传阶段把 `.update-tree/<版本>/` 逐个文件传成 `app/<版本>/<相对路径>`，并上传清单与签名；探活阶段 HEAD 清单与签名。
  - 壳侧：`update_apply.prepare/apply` 改为取 `<url>.sig` 验签、并把签名一并存进 staging（apply 时再验一次）。
- 验证：用假树生成清单（4 个文件、无 BOM、路径与 URL 正确），再由 Rust 侧 `parse_manifest` 真实解析通过；两个脚本语法解析 0 错误；`cargo test --bin qio` 82 passed。
- **未执行**：没有跑 `publish_release.ps1`、没有上传任何文件、没有签名真实清单（缺私钥口令）。因此线上仍无 v2 清单，客户端继续走整包。
- 下一步：M3b（FastCDC 补丁）或先做一次真机端到端（发测试版 → 走增量 → 回滚演练）。

<a id="ev-p119-incremental-m3b-fastcdc"></a>

### P119 — 增量更新 M3b：FastCDC 补丁的生成与应用（2026-12-01）

- **Status：** completed（生成器 / 应用端 / 流水线接线都完成并本地联调；**未执行任何发布**）
- 补丁格式（自有，小端）：`QIODELTA1` + u32 ops_len + ops（`COPY offset,len` / `LIT len` / `END`）+ 全部字面量的原始 deflate 流。应用端只需顺序执行指令，还原后由调用方按清单 sha256 校验。
- 生成端 `scripts/update_delta.py`：FastCDC（min 2KB / avg 4KB / max 16KB，gear 散列）+ 旧文件分块索引 + 字节级比对确认命中；`make` 会自检「应用补丁后与目标逐字节一致」。
- 应用端 `src/update_patch.rs`：引用越界、字面量不足、ops 截断、magic 不符都明确失败；不在这里验 sha256（由 `update_fetch` 按清单验）。
- 客户端接线 `update_fetch`：`ApplyPatch` 分支 → 下补丁 → 校验补丁 size+sha256 → 对安装目录里的旧文件应用 → **校验新文件 sha256** → 落 staging；补丁被删/坏掉不会污染 staging。
- 流水线：`build_update_manifest.ps1 -PreviousTree <上一版树>` 只对「两边都有且内容不同」的文件生成补丁，并挂到清单的 `patches[]`；**补丁体积 ≥ 整文件 90% 时直接跳过**（小文件/高熵文件补丁不划算）；`publish_release.ps1` 会把 `patches/<版本>/` 一并上传。
- 验证：
  - 真实文件联调：后端 `0.3.4 → 0.3.5`（63,353,344 → 63,355,170 字节），**补丁 606,962 字节 = 1.0%**；Python 生成、Rust 应用，还原结果与目标文件 sha256 一致。
  - 单测：补丁应用 4 条（COPY+LIT 还原、越界拒绝、字面量不足拒绝、magic 不符）、`update_fetch` 补丁集成 1 条（真实 HTTP 下载 → 应用 → 校验 → staging）；`cargo test --bin qio` **87 passed**，`cargo check --all-targets` **0 warning**。
  - 流水线：假树 + 上一版树生成，清单正确挂上 `patches`（并验证「补丁不划算就跳过」）。
- 未执行：没有签名真实清单、没有上传、没有发版。线上仍无 v2 清单，客户端继续走整包。
- 下一步：受控真机端到端（发测试版 → 增量 → 回滚演练）。

<a id="ev-p120-incremental-e2e-controlled"></a>

### P120 — 增量更新受控端到端（本地 HTTP + 一次性密钥，未发布）（2026-12-01）

- **Status：** completed（**没有碰线上**：本地 http.server + 临时 minisign 密钥 + 临时安装目录）
- 目的：在真正发版之前，把「清单 → 验签 → 差分 → 补丁 → staging → helper 替换 → 注册表」整条链路跑一遍。
- 做法：造两版假应用（334KB，两处内容变化 + 一个新目录），`build_update_manifest.ps1 -PreviousTree` 生成清单与补丁并签名（临时密钥），用 `python -m http.server` 模拟 OSS，再由真实 `update_apply::prepare` 抓取，最后用真实 `qio-update-helper.exe` 应用。
- 结果：`prepare` 通过（清单 2,963 字节 / 签名 400 字节；两个改动文件走补丁，补丁体积 2.6% / 2.8%），helper 返回 `ok:true`，4 个文件（含新建的 `python-runtime/`）与目标版本**逐字节一致**，注册表 `DisplayVersion` 写成 `0.3.6-test`，安装目录**零残留**。
- 过程中修掉一个真问题：helper 成功替换后不清理备份，等于每次更新都在安装目录里留一份与安装包同样大的旧文件（60MB 级）。新增 `update_swap::cleanup_backups`，全部成功后才清理；失败路径仍然保留备份供回滚。补了一条单测。
- 未验证：跨版本（N-2）回退、断网中断续传在真实网络下的表现、真实签名密钥（未使用生产私钥）。
- 证据：`D:\qio-dev\_e2e-delta`（跑完已清理）；`cargo test --bin qio` 87 passed / `--lib update_swap` 6 passed / `cargo check --all-targets` 0 warning。
