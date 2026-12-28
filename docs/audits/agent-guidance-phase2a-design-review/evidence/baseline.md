# 审查基线与开工前核对（Lead，2026-12-20）

- 正式审查工作目录：`D:\qio-dev\qio-agent-guidance-phase2a`；分支 `docs/qio-agent-guidance-phase2a`；工作树干净。
- 本地 HEAD 与 `git ls-remote origin refs/heads/docs/qio-agent-guidance-phase2a` 均为 `6877b7cb1f7297b160963172c78ddcfbba97e47a`（第二阶段 A 已知最终提交）。开工时无远程新增提交。
- 仓库远程为 `git@github.com:HebiIsHere/QIO.git`。
- 检查时当前主目录 `D:\qio-dev\qio` 为 `fix/qio-038-ui-review`，HEAD `4bc9d0e3107b07ac048137f733b5e3b7d21bd454`；不是本轮基线，未改动。
- 第一阶段审查工作树 `D:\qio-dev\qio-agent-guidance-audit` 为 `audit/qio-agent-guidance-phase1` / `c31c3a6c6f7b4ebbccb915128475ab2f5a930dec`，只读复用。
- 性能任务工作树存在多组 `D:\qio-dev\worktrees\...`；其中 `qio-p4a1-lead` 为 `perf/qio-038-phase4a1` / `5996e4a4c6e5c5c5e58ca2aa56c0d7c32329fb9f`，`qio-p4a2-lead` 为 `perf/qio-038-phase4a2` / `e96bb8c336c53ffaa3dcfeec5f5f144f9744de8f`，首阶段 `qio-p3b-lead` 为 `perf/qio-038-phase3b` / `6cf0415ed1be449a15841e0572394e5133f96cc9`。未访问其他任务未提交源码，也未将其分支用作本轮正式依据。
- 本机静态资源：Intel Core Ultra 9 285H，16 个逻辑处理器；物理内存 32253.4 MiB，检查时可用 13736.7 MiB。资源为一次只读查询，不是持续测量。
- 工作流：`.github/workflows/ci.yml` 对 push 全部 `**`（排除 `fix/pm-*`、`verify/pm-*` 的 push）和 pull_request 自动触发完整矩阵；另有 workflow_dispatch 完整矩阵和仅 workflow_dispatch 的 `targeted-verify.yml`。本轮不修改工作流，不派发 CI。
- `docs/SETUP.md:412` 说明 `[skip ci]` 是单次约定跳过机制（已有带该标记的推送未产生运行的记录），不是全体提交默认。CI 正文不识别提交标记；GitHub 对 push 的提交信息可跳过由 GitHub 处理；若推送被处理/跳过，用只读 gh 查询核实；不假定 PR 也跳过。本轮仅推送原 docs 分支，不创建 PR。
- 资源控制：Lead 用单进程只定位索引和摘录；历史 Git 查询限定路径或关键词；不启动产品、测试、构建、服务、浏览器或性能实验。子智能体不运行本地重任务，优先在共享文本上推理；定向读取只由 Lead 串行执行。
