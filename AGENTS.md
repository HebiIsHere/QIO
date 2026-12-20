# QIO 项目开发约定

## 一、有效信息来源

- `docs/status.md`：当前进度、实现状态与已知限制；`docs/architecture.md`：结构契约与兼容边界；`docs/SETUP.md`：安装、测试入口与 CI。按任务范围读取文档和源码，不必通读；历史设计、验收、实验仅供追溯。
- 前端设计见 `docs/superpowers/specs/2026-08-09-qio-frontend-design.md` 及修订，星球连续体见 `docs/frontend-design.md`。设计颜色一律用 `var(--*)`（`frontend/src/styles/tokens.css`），禁止硬编码；保留字体三声部：标题/话题=衬线，正文=无衬线，数据/时间/密钥=等宽；保留人工设计判断。
- 产品术语以 `docs/QIO-Terminology.md` 为准；改文案、提示词、工具结果字段或验收描述前先统一名称。模型可见摘录仅为文末 `qio-model-terms` 区块，手工维护，不自动同步到生产提示词。

## 二、产品与设计原则

- 星球保持透明球体、既有交互、内粗外细的 SDF 融合环（设计全宽 10/6.5/4px，半宽 5.0/3.25/2.0px），禁止另加水波。环宽由 `frontend/src/planet/topicData.ts` 的 `LEVEL_HW`、`frontend/src/planet/planetShader.ts` 定义；`frontend/src/composables/usePlanetScene.ts`、`frontend/src/views/PlanetView.vue` 按球体屏幕尺寸补偿，设计半宽不是固定屏幕宽度。
- 聚焦后球体须完整显示并保留留白；相机距离以 `usePlanetScene.ts` 的 `RADII` 为准，不按旧设计稿回退，不擅改融合环或球体结构。
- 不写易过期的统计数字（测试数、事件数、表数）；需数字就运行命令。历史验收的真实测量、版本和实验数据保留证据用途。
- 仅在改动影响用户可见行为、架构契约、当前进度、已知限制或验收结论时同步有效文档；进度未变无需重复记状态。`python scripts/check_docs.py` 只覆盖其列出的部分文档，检查里程碑引用、部分状态矛盾、`docs/status.md` 日期及部分路径、命令和 CI 对齐；不覆盖全部文档、业务语义、全部状态字段或编号唯一性，仍须核对实现。

## 三、改动后的验证

- 按改动和受影响调用关系选范围。纯文档检查一致性与受影响引用；局部后端/前端逻辑运行直接相关测试及必要相邻回归，轻量任务不默认全量，入口见 `docs/SETUP.md`。
- 样式、动画做相关视觉检查、交互验证和必要回归。公共模块、数据结构、权限、敏感信息或跨模块改动覆盖实际依赖方与边界；数据库迁移验证追加、升级、数据保留和旧字段兼容；性能优化做正确性回归并对照前后。
- 正式发布、集成或要求完整验证时按 `docs/SETUP.md` 和发布流程执行。后端完整入口为 `scripts/run_backend_suite.py`（不是裸 pytest），命令以 SETUP 为准，不得以局部测试冒充；未执行或无法验证的部分须说明，不得写成通过。
- 明确要求定向验证时不自行启动全量测试或 CI。本地与远程 GitHub Actions 分别判断：普通 push/PR 可能按规则触发完整 CI，手动定向不等于完整 CI。禁止 CI 时在 push 前核实真实触发与已有跳过机制；不改共享工作流，不把 `[skip ci]` 设为所有提交的默认要求。
- 实际界面验证时确认浏览器/WebView 已加载本轮新资源；复用无热更新服务前确认其已加载最新代码，不擅重启其他任务实例。按影响做截图和视觉检查，覆盖窄窗、滚动、代码块溢出。
- 影响话题、检索或锚点离线评估的改动（含相关 runtime、预算、工具策略）运行 `uv run --frozen python -m agent.eval.run` 对照改动前基线；不影响该范围的局部改动无需重跑。
- 任一锁文件的依赖声明变化时运行 `python scripts/licenses/build_third_party.py` 重新生成并提交第三方声明，否则 `python scripts/licenses/check_third_party.py` 在 CI 失败；合规口径见 `docs/compliance.md`。

## 四、数据、安全与权限约束

- 改 schema 只能追加新迁移，禁止修改历史迁移。
- 任何日志、事件、Trace、错误或测试输出不得出现密钥原文；新增输出路径必须经过 `backend/src/agent/trace/redact.py`。
- 安全表述须诚实：受限子进程不是安全沙箱；工具扩大能力须重新审批，旧授权不能自动扩大权限。
- 不引入依赖真实 API Key 或联网的测试；产品模型调用一律用 fake/mock provider。
