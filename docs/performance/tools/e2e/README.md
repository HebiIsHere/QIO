# 真实应用 e2e 驱动（P2-3：M4 成果卡 / R1 失败轮重试 / R2 续作重试入口）

> 结论边界：本目录所有流程都用**本机假厂商**（本地 OpenAI 兼容 HTTP 端点）+ 真实后端 /
> 真实前端（vite dev）/ 真实事件流（SSE）/ 真实浏览器（系统 Edge，CDP）。它证明「QIO 自己的
> 链路对」，**不是真实模型、真实厂商或联网验证**；不使用真实 API Key，不写真实用户数据目录。
> 本机没有 Playwright，浏览器层是 `lib/cdp.mjs`（Node 24 自带 WebSocket + fetch 直接说 CDP）。

## 1. 资产

| 文件 | 作用 |
|---|---|
| `run_e2e.py` | 一键：清端口（只清自己记录过的进程）→ 起假厂商 → 起隔离数据域的后端 + vite → 建凭据/onboarding → 跑 `flow.mjs` → 归档证据 → 停服务；另含「测试控制面」（故障注入 + 只读数据库事实） |
| `flow.mjs` | Edge CDP 真实操作流程：互动板建卡/成组/连线/草稿 → 板面提交/意图/执行轮提问 → 回答 → 成果卡自动出现（M4）→ 失败轮重试（R1）→ 续作重试入口（R2） |
| `lib/fake_provider.py` | 假厂商（沿用 `scripts/e2e_fake_provider.py` 的控制面与脱敏口径；内容驱动剧本，避免内部调用打乱 FIFO）；自检：`python lib/fake_provider.py --selftest` |
| `lib/cdp.mjs` | 最小 CDP 驱动（真实鼠标/键盘/截图/网络事件；不是 Playwright 的替代品） |
| `make_report.py` | 由 `flow-result.json` 生成 `PASS-FAIL.md`（检查表 + `/state` 读取时序 + 关键 POST + SSE 事件表） |
| `.gitignore` | 默认输出目录不提交；证据写仓库外 |

## 2. 前置

- Windows + Edge（默认 `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`；可用 `QIO_EDGE` 指定）
- Node（默认 `C:\Program Files\nodejs\node.exe`；可用 `QIO_NODE` 指定）
- 后端解释器：worktree 的 `backend/.venv`（本仓库里是指向主检出的 junction），或 `QIO_PYTHON`
  —— 只有能 `import fastapi, uvicorn, keyring` 的解释器会被采用；**不要** `uv sync` / `npm ci`
- 默认端口（都可用参数覆盖）：假厂商 8817 / 后端 8756 / vite 5188 / Edge CDP 9497 / 测试控制面 8827；
  **同一台机器上并行跑两份时**（例如验收方另起一份），第二份必须换一组端口，否则启动前的占用检查会
  如实报错并拒绝强杀（这是故意的，避免误杀别人的运行）。
- 脚本启动前只清理**自己**记录过的进程与命令行里带本次证据目录的残留；端口被别的进程占用时
  报出占用者并拒绝强杀（避免误杀别的智能体）。

## 3. 复跑命令

```powershell
$PY = 'D:\qio-dev\qio\backend\.venv\Scripts\python.exe'
$E2E = '<worktree>\docs\performance\tools\e2e\run_e2e.py'
$OUT = 'D:\qio-dev\_qio038-closeout\evidence\c5\final-S'   # 证据目录（仓库外）

# 0) 假厂商自检（不需要起服务）
& $PY $E2E selftest

# 1) 一次跑完：起服务 + 真实流程 + 归档 + 清理
& $PY $E2E all --out $OUT --label S

# 2) 分步（调试用；重复跑 flow 时加 --reuse-data 复用已迁移的数据域，省掉首次建库时间）
& $PY $E2E up    --out $OUT --label S
& $PY $E2E flow  --out $OUT --label S
& $PY $E2E down  --out $OUT --label S

# 3) 出 PASS/FAIL 报告（all 结束后也可单独跑）
& $PY $E2E report --out $OUT
```

默认 worktree 取本文件所在仓库（`--worktree` 可指向别的干净副本/分支）。
`--backend-port/--vite-port/--provider-port/--edge-port/--control-port` 可避开别的进程；
`--backend-timeout` 默认 300 秒（全新数据域第一次启动要跑完全部迁移，本机实测约 90 秒）。

## 4. 每次运行的目录（`--out` 下）

```
run.log                 驱动日志（每个阶段/检查一行）
backend.log / vite.log  后端与前端启动日志
provider.log            假厂商 stdout
provider-log.json       假厂商收到的每个请求（脱敏：密钥只留 sha256/长度/末四位）
flow-result.json        checks / network（请求开始与响应完成分开记）/ events / providerLog / screenshots / facts
PASS-FAIL.md            make_report.py 生成的检查表与请求/事件表
db-facts.json           question_groups / turn_journal / 表计数（只读快照，验证「答案没被重写」）
control-actions.json    控制面动作（故障注入开/关及 trigger 真实存在性）
pids.json / summary.json
screenshots/            关键前后状态、正常窗/窄窗、失败现场
data/                   本次隔离的 QIO_DATA_DIR（app.db），保留作证据，不影响真实用户数据目录
temp/                   子进程 TEMP/TMP（vite/后端日志等）
```

确认清理：`Get-NetTCPConnection -LocalPort 8817,8756,5188,9497,8827 -State Listen` 应为空。

## 5. 断言口径（与任务书第七节对应）

### M4　回答后成果卡自动出现

- 点击「提交回答」**之前**网络/SSE/导航监听已经注册（网络捕获自页面创建起常开；这里再取 mark）。
- 按 `boardId` / `submissionId` / 续作 `turnId` / 目标卡 ID / `board_version` 关联：
  - `POST /api/questions/{id}/answers` 200 且 `continuation.ok=true`、返回续作 turnId；
  - SSE 收到**同一板面**的 `INTERACTIVE_INTENTS_CHANGED(reason=board_changed, cards_changed=true, board_version)`；
  - 该事件之后**才开始**的 `GET .../state` 响应里出现 `kind=reply` 卡，正文等于假厂商脚本内容，且同一 id/同一正文只有一张；
  - 事件 `board_version <= 本次补读采用的 seq`，补读后实时 `/state` 的 seq 与采用的 seq 一致；
  - DOM 用 `[data-im=card][data-card-id=<目标卡 id>]` 找到目标卡、正文正确；`performance.getEntriesByType('navigation').length`、
    `performance.timeOrigin` 与页面标记未变（**没有手动刷新/重新导航**）；
  - 原未发送草稿（服务器 `drafts`）仍在、卡片正文未被草稿污染、组/连线各 1、组框可见、「相关对话」入口可见；
  - 门禁解除：`pending=null`、发送按钮可用、板面提交按钮可用。
- 附加 `GET /state` 次数**只作诊断**写进报告，不作为通过条件（旧检查 19→19 判失败是计数窗口问题）。

### R1　原失败场景：问题 answered → 续作 TURN_START → 假厂商 500 → TURN_END failed

- 用失败 `turnId` 定位真实可见消息区里的本轮：`[data-test=turn-process][data-turn=<失败 turnId>]`，
  其内 `[data-test=turn-process-action-retry]` 必须**唯一、可见、命中自身、未禁用**（不全局点同名按钮）；
- 服务端事实：失败轮有 `TURN_START` 与 `TURN_END failed`；其用户消息 `content_type=question_resume`、
  正文是程序指令；台账 `status=failed`；页面上程序消息渲染为 `internal-program-message`，
  `user-bubble` 里没有内部指令；
- 点击一次后：恰好 1 个 `POST /api/turns`，`retry_of_turn_id` 等于失败 turnId、正文等于原轮程序消息、
  话题一致；没有再次 `POST /answers` 或 `/continuation`；新 turn `TURN_END completed` 且成功正文可见；
- 问题组答案 JSON 与 `answer_request_id` 前后一致（没重写答案）；板面 `kind=reply` 卡仍只有 1 张（无重复卡）；
- 门禁恢复（`pending=null`、发送可用）；模型请求（假厂商日志）含原请求与已保存答案。

### R2　答案已保存但续作未启动（另一条路径，不顶替 R1）

用测试控制面在本次运行的**临时数据库**上注入一次故障：`turn_journal` 的 BEFORE INSERT 触发器对
包含「【问答续作】」的受理写入 `RAISE(ABORT)`，于是真实的 `start_question_continuation` → `turns.reserve()`
失败，`POST /answers` 返回 200 + `continuation.ok=false / state=failed / retryable=true`，数据库里答案已保存。
这是**构造服务端返回 retryable 且无 waiting** 的故障注入，不是产品行为变更；注入与撤销都记在
`control-actions.json`，且触发器的真实存在性由控制面核验。流程随后：

- 检查 `AskUserModal` 的 `[data-test=ask-user-saved]` 与 `[data-test=ask-user-retry]`（唯一、可见、可点、未禁用），
  已保存答案列在弹窗里；正常窗与窄窗各检查一次；
- 点击重试后恰好 1 个 `POST /api/questions/{id}/continuation`，body `requestId` 非空且与 `/answers` 的
  `requestId` 不同；没有再次 `POST /answers`；响应 `continuation.ok/state=started`，新 turn `completed`；
- 数据库 `answers` JSON 与 `answer_request_id` 前后一致；`continuation_state=started`、`continuation_turn_id=重试轮`；
- 弹窗关闭、`pending/retryable` 清空、发送可用。

## 6. 已知限制（如实）

- **不是真实模型/厂商**：假厂商按内容返回固定文本/工具调用/500；不能代表真实厂商兼容性或网络行为。
- 浏览器是 headless Edge + CDP（无 Playwright）；点击/输入走真实浏览器命中测试，但等待是轮询式。
- 全新数据域第一次启动要跑迁移（本机实测后端约 90 秒才 ready，`--backend-timeout` 默认 300 秒）。
- 本驱动只覆盖任务书第七节的 M4/R1/R2 与相关门禁；不是全量回归（R1–R25 等请求数锁定由仓库内既有前端测试负责）。
- 测试控制面只绑 127.0.0.1、只读写本次运行目录下的临时数据库；`--fault` 之外的接口都是只读事实查询。
