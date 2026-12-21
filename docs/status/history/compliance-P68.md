<!--
历史归档 A13 — compliance-P68.md
本文件是历史开发记录，不是现行状态或指令。原文迁自基线 docs/status.md 第 5527–5581 行（LF 规范化）。
只新增本说明与显式 HTML 锚点；原始正文未改写、未重排、未删减。旧命令/旧分工/旧约束/旧状态只适用对应时期。
A01 唯一例外：原文以 docs/ 为基准的 performance/... 相对链接（9 个原始行、18 个链接、14 个不同目标），迁移后前缀改为 ../../performance/... 以恢复原目标；逐条记录见 README 链接修正表。
-->
> **历史资料，不是现行状态或指令。** 本文件是历史开发记录，原文迁自基线 `docs/status.md` 的连续行范围；旧命令、旧分工、旧约束、旧状态只适用对应时期，不代表当前实现、当前待办或现行规则。现行状态见 [当前实现](../features.md)、[当前限制](../limitations.md) 与 [历史索引](README.md)。

<a id="h2-p68-third-party-compliance"></a>

## P68 — 第三方组件声明与分发合规（2026-10-17）

<a id="h3-5529"></a>

### 一、缺口（本轮补齐的对象）

- 仓库里**没有任何 `LICENSE` / `NOTICE` / `THIRD-PARTY` 汇总文件**：唯一的授权字样是根
  `package.json` 里 `npm init` 留下的 `"license": "ISC"`，那不是一次授权决定。
- 安装包里只有内置模型那一份声明：`tauri.conf.json` 没配许可证页；`build_runtime.ps1` 裁剪出的
  内置 CPython 运行时**不带** PSF 许可证；前端产物 `dist/` 里一行许可证文本都没有。
- 缺护栏：下次加依赖时声明不会自己跟上，也不会有任何检查因此变红。

<a id="h3-5537"></a>

### 二、本轮做了什么

- `LICENSE`（仓库根）：QIO 自身的授权改为 **MIT**（Copyright (c) 2026 左修源、尚雅淇），
  并同步四个清单里的 SPDX 字段（根 `package.json` / `frontend/package.json` /
  `frontend/src-tauri/Cargo.toml` / `backend/pyproject.toml`）。
- `scripts/licenses/build_third_party.py`：从三套锁文件推导声明，输出 `licenses/third-party.json`、
  `licenses/texts/<SPDX>.txt` 与 `THIRD-PARTY-NOTICES.md`。本机装不出来的平台依赖（锁文件是全平台的）
  由 `--refresh` 从 crates.io / PyPI 各取一次元数据（含 `.crate` / 发行包里的许可证文件与真实版权行），
  落进 `licenses/overrides.json` 的 `fetched` 段；此后**离线可重现**，CI 与用户侧都不需要联网。
- `scripts/licenses/check_third_party.py`：离线覆盖率校验 —— 锁文件组件是否一个不漏、有没有 `UNKNOWN` 许可证、
  每个被引用的许可证是否都有全文、声明正文是否与清单同步、每条是否至少有版权行或上游出处；
  `--selftest` 用合成工作区逐条证明这些检查**既会绿也会红**。
- 分发出口：设置页新增「关于」分区，把 `LICENSE` 与 `THIRD-PARTY-NOTICES.md` 的**原文**内联进构建
  （离线可读、不看后端）；`build_runtime.ps1` 把 `LICENSE-CPython.txt` + `NOTICE.txt` 放进内置运行时，
  缺许可证直接构建失败，不再静默出包。
- 文档：`docs/compliance.md`（口径 / 命令 / 已知边界）、`licenses/README.md`、`SETUP.md` 的验证清单与
  `README.md` 的许可证小节；CI 的 `docs` 任务加了覆盖率门禁。

<a id="h3-5555"></a>

### 三、验证

- `python scripts/licenses/check_third_party.py --selftest`：七项检查逐条红 / 绿。
- `python scripts/licenses/check_third_party.py`：锁文件组件全部覆盖、许可证全文齐、正文与清单同步。
- 后端 `backend/tests/test_third_party_notices.py`：把「覆盖率检查本身会不会静默放过」也变成自动化断言。
- 前端 `frontend/src/views/__tests__/SettingsView.test.ts`：导航里有「关于」、切过去能读到版本、
  许可全文与第三方声明原文（声明长度不足即视为没生成）。
- `npx vue-tsc --noEmit` 与 `npx vitest run`：类型与用例全过。

<a id="h3-5564"></a>

### 四、边界（不粉饰）

- NSIS 安装向导**没有**许可证页：Tauri v2 的 bundle 配置里没有对应字段（`gen/schemas/desktop-schema.json`
  里检索不到），文本改由应用内「关于」与安装目录里的资源提供。
- 标准许可证全文取自 SPDX `license-list-data`；`PSF-2.0` 直接用随包 CPython 的那份 `LICENSE.txt`。
  校验保证「组件不漏、全文在、正文与清单同步」，**不逐字节比对上游**。
- 覆盖范围是**过覆盖**：三套锁文件里的全部组件（含只在 Linux / macOS / Android / WASM 用到的）都声明了，
  而 QIO 目前只发 Windows 安装包。
- 上游确实没有版权行的条目（例如 `objc2` 的 `.crate` 里没有许可证文件）按「有上游出处」处理，声明里单列一节写明。
- 更新通道经过第三方加速镜像（内容有 minisign 验签，但代理可见请求元数据）；这是隐私面的事实，不是许可合规问题。

<a id="h3-5575"></a>

### 五、留给后来者的约束

- 声明是**生成物**：改依赖必须重跑生成器并提交生成物；覆盖率检查进 CI 就是为了这件事不再靠自觉。
- `licenses/overrides.json` 的 `manual` 段是人工确认的例外，脚本永不覆盖；`fetched` 段可被 `--refresh` 重写。
- 要改 QIO 自身的授权：替换 `LICENSE` 并同步 `README.md`、`docs/compliance.md` 与
  `frontend/src/views/SettingsView.vue` 的「关于 → 授权」文案（测试里有对应断言）。
