# QIO 对话界面与设置页（01–07、09–12）验证记录

- 分支：`fix/qio036-conversation-settings-20261204`
- 基线：`origin/main` = `e7f7884253b6a8d80a52cffe177e83c8bbdb4f0d`（2026-12-04 开工 fetch 核对）
- 工作树：`D:\qio-dev\r24-conv-settings`
- 环境：隔离后端 8741 + Vite 5301；数据目录 `_lead-logs/qio036-visual/data`（不触碰 `D:\QIO-data`）；Edge headless + CDP 9335。
- 浏览器：Edge（Chromium）headless，桌面 Tauri 壳本轮未启动。

## 浏览器几何 / 交互结果

### 03/11 消息区与浮层

1440×900：

- `.stream` bottom = 797；`.input-pill` top = 797；`.composer-dock` top = 797 —— 消息可见下边界与输入框顶边一致。
- 上翻出现「回到最新」时：浮层 rect y=755 h=34，bottom=789；胶囊 top=797 —— 浮层停在输入框上方 8px。
- `.stream` 计算 padding-bottom = 54px（浮层 34 + 12 阅读节奏 + 8 呼吸），滚到底时最后一行完整落在浮层上方。
- 浮层出现 / 消失 / 展开前后 `.stream` 与 `.composer-dock` 的 rect 不变（高度稳定）。
- 浮层容器 `pointer-events:none`；只有 `.entry-btn` 与 `.panel` 为 `auto`（源码守卫 + 实测空白处滚动仍有效）。

### 09 滚动条预留区

1100×700：

- `.stream` right = 1063，padding-right = 17px（`--scroll-rail-inset 3 + --scroll-indicator-hit 14`）。
- 用户消息右侧粉色竖线 right = 1046 = 1063 − 17；滚动指示条位于预留区内，不压正文。

### 06/10 工具卡与 01/02 定位

在真实历史消息 + 两条工具记录（`read_file` 成功 1234ms、`memory_search` 成功 50ms）下：

- 收起态：`read_file` 卡宽 123px，`检索记忆` 卡宽 108px（不再铺满消息列）。
- 展开 `read_file`：卡宽 760px（消息列上限），展开后出现「调用时间 18:28:36 / 耗时 1.2s」，参数与输出在卡内换行。
- `read_file` 卡有「在任务栏查看」；点击后任务栏历史条目 `tool:tr_visual_read` 展开并出现 `highlighted`，消息卡没有任何成功文案。
- `检索记忆` 卡没有「在任务栏查看」按钮（执行记录仍可展开阅读）。

### 07 轮次时间

- 两个有用户消息的轮次：`.turn-meta .ts` 数量为 0；用户消息 `.meta .ts` 数量为 2。
- 轮次标题仍显示「第 01 轮」「第 02 轮」。

### 12 设置页全局栏与搜索

1440×900：

- 全局栏高 52px（窗口外框内），标题条令牌 70px；`设置` 标题 y=118，分类导航从 y=116 开始，未与全局栏重叠。
- 搜索输入框位于栏中部：x=585 w=288；完整输入条 x=560 w=320，品牌右缘约 232 —— 不重叠。
- 「设置」入口在设置页隐藏；品牌 / 权限状态 / 窗口区域沿用对话与互动。

800×700：

- 搜索条 x=247 w=216；品牌 x=55 w=177（right=232），权限状态 x=676；无重叠。
- 窄窗标题与分类导航移到内容顶部，搜索框仍在全局栏中部。

搜索交互：

- 点击输入框 → 输入「主题」→ 结果面板显示 1 项，命中 `regular.theme`。
- 点击结果 → 面板关闭、当前分类「常规」、`regular.theme` 行带 `is-revealed`，输入值保留为「主题」。
- 从对话进入设置：返回按钮 aria-label = 「返回对话」，返回后 hash = `#/`。
- 从互动进入设置：返回按钮 aria-label = 「返回互动」，返回后 hash = `#/interactive`。

## 命令 / 测试结果

前端：

- `npx vitest run` 定向 16 文件 → **206 passed**（测试文件 16/16）。
- 前端全量 `npx vitest run` → **639 passed / 640 files；5671 passed / 5672 tests**。唯一失败是既有交互草稿用例 `recovery-a-integration-n6-store-input.test.ts` 的 `code` 子例（全量并行下偶发，单独复跑 6/6 passed；本轮未改该文件与相关 store）。
- `npx vue-tsc --noEmit` → exit 0。
- `python scripts/check_docs.py` → 通过（138 个里程碑条目）。
- `git diff --check` → 干净。

后端（只跑相关任务栏用例，本轮未改后端代码）：

- `python -m pytest tests/test_cv_task_feed.py -q` → **8 passed**。

## 未验证 / 边界

- ~~未启动原生 Tauri 安装版：标题栏原生 overlay 下的搜索框命中 / 拖拽边界、Windows 窗口按钮间距未做真机验证（UNVERIFIED）。~~ → 2026-12-04 集成轮已补做 Tauri 开发壳原生验收（见下节）；安装版（NSIS）仍未重复。
- 未跑前后端全量（定向回归与受影响面批次为准）；未触发 CI、未合并 main、未发布。
- 设置搜索结果对折叠项的浏览器点击只验证了普通项（「主题」）；折叠项定位由 `settings-search.test.ts` 覆盖。

## Windows 原生桌面验收（Tauri 开发壳 + WebView2，2026-12-04）

- 环境：`tauri dev`（debug 构建）+ WebView2 CDP 9222；Windows 单屏 2560×1440 @96dpi；数据目录 `D:\QIO-data`；窗口 1200×800。
- 宽窄窗口：1200×800 / 800×700 / 1440×900 三种尺寸下，搜索条都在全局栏中部（1200: 440–760；800: 247–463；1440: 560–880），与品牌（right=232）、权限状态（left=944 / 544 / 1184）不重叠；全局栏高 52px，搜索条 y=48–76。
- 可输入：原生鼠标点击搜索条后 `document.activeElement` = 「搜索设置」；输入「主题」后结果 1 项。
- 可定位：点击结果 → 面板收起、当前分类「常规」、主题行 `is-revealed`、输入值保留。
- 空白标题栏可拖动：从空白处原生按下拖动 +120px，窗口 left 286→396（+110，符合按下点偏移）；从搜索输入条拖动，窗口不动。
- 窗口按钮：原生点击最小化 → `IsIconic=true`；最大化 → `IsZoomed=true`（-8,-8,2568,1400）；恢复 → 1200×800；关闭 → 进程正常退出，后端 graceful、无残留进程。
- 返回原页面：对话 → 设置 → 「返回对话」→ `#/`；互动 → 设置 → 「返回互动」→ `#/interactive`。
- 证据：`native-desktop-20261204/` 4 张截图 + `native-desktop-metrics.json`。
- 边界：安装版（NSIS）未重复本组；125% DPI、跨屏、托盘还原不在本轮分支验收范围（归窗口/全局栏移植项）。
