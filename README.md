# QIO

QIO 是一个面向长对话、不会随着会话增长而简单丢失上下文的本地优先 Agent。

普通聊天应用把历史当成一条越拉越长的线：要么全文塞进上下文，要么粗暴滚动截断。QIO 换一种组织方式——对话按**话题**组织成网状结构，并显式区分「对话记忆」和「稳定知识」，每一轮只把当前真正需要的那部分放进模型上下文。

## 它解决什么

**话题图（Topic Graph）**
对话不是一条线，而是一张图。话题、实体、用户三类节点通过边连接；当前所在位置是一个锚点，切换话题时历史位置被保留而不是丢弃。你可以从任意话题重新进入长对话，而不是从头翻记录。

**记忆域（Memory）**
对话原文按片段组织，封块时生成摘要与机械索引（关键词、实体、token 估算）。注入时优先保证最近的对话连续性，再按相关性、新鲜度与话题亲和度挑选更早的内容。

**知识域（Knowledge）**
跨对话稳定成立的信息（偏好、决定、事实）走独立的状态机与版本链：新结论会替代旧结论，而不是两条并存。低影响条目可自动生效，高影响的（用户画像、目标、Agent 自我认知）需要你确认。

**工具（Tools）**
Agent 可以在对话中创建自己的工具，与内置工具并列注册，重启后自动恢复。创建需要人工审批，并且审批界面会写清楚这个工具「能访问什么」。新建工具默认拿到最小能力：**QIO 默认不授予它网络访问、也不向它提供你的文件**，它只能在自己受控的临时目录里运行；要扩大能力必须重新审批。

上面说的是**能力策略**（QIO 允许 / 提供什么），不等于操作系统层面的强制边界。当前的受限子进程**不是安全沙箱**：**读取与网络都没有隔离** —— 工具如果知道路径，仍然能读到用户文件与数据目录；出网请求也不会被拦住。已经有内核级强制的只有资源与进程树（Job Object）。写边界（低完整性）默认关闭。完整的能力矩阵与实测证据见 [生成工具执行隔离](docs/security/tool-execution-isolation.md)。

**BYOK（自带模型 Key）**
模型全部由你自己提供，没有系统自有 Key。Key 存放在本机系统凭据库，元数据存 SQLite；界面永远显示掩码。没有配置 Key 时应用不会假装可用，而是直接告诉你。

## 设计取向

- **本地优先**：数据留在本机（SQLite + 系统凭据库），后端独占管理数据，前端只通过 API 访问。
- **可替换模型**：核心层只依赖 QIO 自己的模型协议，不绑定任何单一厂商的 SDK 结构；同一个主循环可以跑在不同 provider 上。
- **能力显式**：工具能做什么写进策略并在审批时展示给你看，而不是隐含在实现里。
- **边界诚实**：受限子进程不是安全沙箱；当前版本的主 Agent 也不是并发多轮的。这些边界写在架构文档里，而不是靠措辞模糊掉。

## 文档

| 想了解 | 看这里 |
| --- | --- |
| 现在真的做到哪了、有哪些已知限制 | [`docs/status.md`](docs/status.md) |
| 分层结构、并发契约、沙箱安全契约 | [`docs/architecture.md`](docs/architecture.md) |
| 最近一次验收结果与遗留问题 | [`docs/release-qualification.md`](docs/release-qualification.md) |
| 安装与运行 | [`docs/SETUP.md`](docs/SETUP.md) |
| 现行产品规范与设计决策 | [产品规范入口](docs/product/README.md)、[负责人决策记录](docs/product/decisions.md)、[设计原则](docs/product/design-principles.md) |
| 前端设计的历史资料（现行星球维护见设计原则所指章节） | [`docs/frontend-design.md`](docs/frontend-design.md)、[`docs/frontend-components.md`](docs/frontend-components.md) |
| 设置保存、互动板授权与历史材料边界 | [设置保存](docs/product/settings-behavior.md)、[授权](docs/product/board-access-and-authorization.md)、[历史材料与记忆](docs/product/historical-materials-and-memory.md) |
| 协作约定（含 AI 助手约定） | [`AGENTS.md`](AGENTS.md) |

## 运行

前置：安装 [uv](https://docs.astral.sh/uv/)（`python -m pip install uv`）。后端依赖由
`backend/uv.lock` 锁定，CI 与本地使用同一条命令安装，避免「本地任意解析、CI 另一组版本」。

后端（开发）：

```
cd backend
uv sync --frozen --extra dev
uv run --frozen uvicorn agent.main:create_app --factory --port 8734
```

SSE 冒烟验证：

```
cd backend
uv run --frozen python scripts/verify_sse.py
```

前端（开发，需 Rust 工具链）：

```
cd frontend
npm ci
npm run tauri dev
```

本地验证按影响选范围，以下四类互不替代：**本地定向验证**是直接相关的用例或相邻回归；**后端完整测试**的现行统一入口是 `scripts/run_backend_suite.py`，由它编排并行组与串行组并汇总结果；**离线评估**在涉及话题判断、检索、锚点延续及其运行逻辑、预算或工具策略变更时执行，普通界面、纯样式、文档或无关局部修改无需重跑；**GitHub Actions** 是按自身触发条件运行的远程矩阵，本地执行不表示远程已运行。各入口的实际命令、参数、worker 约束、JUnit 约定与离线评估的对照要求、基线文件及写入副作用，只在 [SETUP 的验证章节](docs/SETUP.md#8-验证) 维护，不在此重复，也不把本地定向验证当作发布或完整验收。

此前 README 列出的裸 `pytest` 示例不是现行后端完整入口：它只是一次 pytest 调用，没有入口脚本的并行组与串行组两阶段编排；用于定向时仅覆盖传入的文件或 nodeid，不加筛选时是按 `backend/pyproject.toml` 的 `testpaths` 收集的一次调用，不能当作完整入口或 CI 结果。

本地联调参考：`python scripts/e2e_up.py`（关闭用 `scripts/e2e_down.py`）；实际启动前查 SETUP 及当前任务的隔离要求，不擅重启其他任务实例。

CI（`.github/workflows/ci.yml`）在 push / PR 上跑：后端 Python 3.11 与 3.12 全量测试、
前端类型检查 + 测试 + 构建、Rust `cargo check`；不需要任何真实 API Key。常规自动化与默认回归使用模拟模型；用户正常使用时按真实配置调用，经授权的专项真实实测另按 [模型调用与验证边界](docs/SETUP.md#模型调用与验证边界) 执行。

## 技术栈

- 后端：Python 3.11+ / FastAPI，本地 HTTP + SSE 服务（作为 sidecar 运行）
- 前端：Tauri 2 壳 + Vue 3 + Vite + TypeScript + Pinia
- 存储：SQLite（WAL）+ 顺序迁移；数据目录默认 `%APPDATA%\qio`

更细的技术说明见 `docs/architecture.md`。

## 许可证与第三方声明

QIO 以 **MIT 许可证**开源：可自由使用、修改、分发（含商用），只需保留版权声明与许可声明，
完整条款见根目录的 `LICENSE`。安装包与前端产物里分发的第三方开源组件（Python 依赖、
npm 包、Rust crate、内置 CPython 运行时、内置嵌入模型与中文字体）的完整声明见
`THIRD-PARTY-NOTICES.md`，机器可读清单与各许可证全文在 `licenses/` 下。

这些文本同时内联在应用内（**设置 → 关于**），无需联网即可查阅。合规口径、生成与覆盖率校验命令、
以及**已知边界**（例如安装向导没有许可证页、过覆盖了其它平台的依赖）见 `docs/compliance.md`。
