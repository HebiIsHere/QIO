# 交叉检查 PASS/FAIL 表 · C=b4915067 全栈交叉检查（本机假厂商）

> 本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP 真实操作；**不是真实模型、真实厂商或联网验证**；未使用真实 API Key，未写真实用户数据目录。

- 流程脚本：e2e/flow.mjs（Edge CDP，无 Playwright）
- 驱动脚本：e2e/run_e2e.py；假厂商：e2e/lib/fake_provider.py
- 板面：tb_a3d0230c8ab153a7；问题组：g_mxmsfi803pya2；成果卡：c_d127f761a8dd
- 总体结果：**FAIL**（21/22 项通过）

| # | 场景 / 检查项 | 期望 | 实测 | 结果 |
|---|---|---|---|---|
| 1 | 应用可加载（真实 Vite + 后端，onboarding 不遮挡） | 对话页可用、模式切换到互动模式 | {"title": "QIO", "mode": "conversation", "target": "interactive", "stream": 1, "onboarding": false, "body": "默认话题\n受限模式\n任务\n当前任务\n历史记录\n\n当前没有任务\n\n跳到输入框\n今天想聊点什么？\n对话模式\n 收起星球"} | PASS |
| 2 | 进入互动板面（真实路由切换 + 板面加载） | 互动板面出现且能读到 boardId/板面状态 | {"boardId": "tb_a3d0230c8ab153a7", "seq": 0, "cards": 0} | PASS |
| 3 | 两张文字卡创建并保存 | 板面状态里有两张已保存正文的文字卡 | {"cards": ["第一张文字卡：需求说明（E2E 基座）", "第二张文字卡：验收清单（E2E 基座）"]} | PASS |
| 4 | 分组创建（两张卡） | 板面状态里有 1 个未删除组且成员 2 张 | {"groups": [{"id": "g_mxmsfi803pya2", "name": "默认组名", "members": ["c_mxmsfclt1a21r", "c_mxmsfezh2yh3x"]}]} | PASS |
| 5 | 连线创建 | 板面状态里有 1 条未删除关系 | {"links": [{"id": "l_mxmsfkn34t2hv", "src": "c_mxmsfclt1a21r", "dst": "c_mxmsfezh2yh3x"}]} | PASS |
| 6 | 待答问题出现（弹窗 + QUESTIONS_CHANGED） | 弹窗可见、pending=waiting、收到 QUESTIONS_CHANGED 事件 | {"groupId": "qgrp_dc64d9474dff", "questions": [{"id": "q1", "kind": "text", "prompt": "这次整理主要覆盖哪类材料？"}, {"id": "q2", "kind": "choice", "prompt": "成果希望以什么形式给出？"}], "questionsChangedEvents": 1, "pendingRevision": 1} | PASS |
| 7 | 待答期间输入框发送被禁用 | 发送按钮禁用；直接 POST /api/turns 返回 409 question_pending | {"sendState": {"disabled": true, "ready": "false", "mode": "send"}, "uiBlocked409": 0, "httpStatus": 409, "error": "question_pending"} | PASS |
| 8 | 板面提交被 409 拒绝（真实 HTTP） | POST submissions → 409 question_pending；板面提交按钮禁用；草稿 PUT 仍 200 | {"httpStatus": 409, "error": "question_pending", "submitDisabled": true, "draftPutStatus": 200} | PASS |
| 9 | 提问入口唯一 | 页面上只有 1 个「回答问题」入口（互动页提交区） | {"entries": [{"id": "", "text": "回答问题"}], "count": 1} | PASS |
| 10 | 收起后同组刷新不自行重开 | 收起后服务端仍 waiting、提问入口仍在，重放 QUESTIONS_CHANGED 不自动重开弹窗 | {"pendingState": "waiting", "entryVisible": true, "reopenedAfterReplay": false, "replayedEvents": 1} | PASS |
| 11 | 拒答后限制解除 | pending=null、提问入口消失、POST /api/turns 返回 200 | {"pending": null, "entry": false, "turnStatus": 200, "turnId": "turn_c3523e815c79"} | PASS |
| 12 | 新增卡片形成可提交改动 | 板面出现第 3 张文字卡并保存 | {"cards": ["第一张文字卡：需求说明（E2E 基座）", "第二张文字卡：验收清单（E2E 基座）", "第三张文字卡：会议记录摘要（E2E 基座）"]} | PASS |
| 13 | 编辑出未保存草稿 | 卡片进入编辑、草稿已保存到服务器，卡片正文仍未改变 | {"draftKey": "card:c_mxmsfclt1a21r", "draft": "未保存草稿：板面整理中的临时想法（E2E）", "cardContent": "第一张文字卡：需求说明（E2E 基座）", "baseCardContent": "第一张文字卡：需求说明（E2E 基座）"} | PASS |
| 14 | 板面提交 → 待确认意图卡（board_propose_intents 真实执行） | 提交 succeeded、意图清单出现 1 条待确认意图、板上出现虚线意图卡 | {"submission": {"id": "sub_d8228101d9f7", "seq": 2, "status": "succeeded", "visible": {"cards": [{"id": "c_mxmsfclt1a21r", "kind": "text", "content": "未保存草稿：板面整理中的临时想法（E2E）", "meta": {"doc": {"schema": "qio.textcard/1", "blocks": [{"id": "b_0002b2cebf51", "kind": "paragraph", "text": "第一张文字卡：需求说明（E2E 基座）"}]}, "docText": "第一张文字卡：需求说明（E2E 基座）\n"}, "x": 0, "y": 0, "w": 260, "h": 136, "participation": "included", "versi… | PASS |
| 15 | 执行轮待答：门禁保持一致 | 弹窗 + QUESTIONS_CHANGED；发送禁用；板面提交 409；POST /api/turns 409；提问入口唯一 | {"groupId": "qgrp_5960890387e2", "questionsChangedEvents": 1, "sendDisabled": true, "submissionsStatus": 409, "turnsStatus": 409, "entries": [{"id": "", "text": "回答问题"}]} | PASS |
| 16 | 待答期间可编辑板面草稿，重开弹窗后草稿仍在 | 等待回答时收起弹窗后能编辑出草稿（服务器已存）、重开同一组弹窗后草稿仍在、卡片正文未被草稿污染 | {"pendingState": "waiting", "draftKey": "card:c_mxmsfezh2yh3x", "draft": "待答期间写下的草稿：等补充信息时先整理（E2E）", "card2Content": "第二张文字卡：验收清单（E2E 基座）", "gateReopened": true, "draftAfterReopen": "待答期间写下的草稿：等补充信息时先整理（E2E）"} | PASS |
| 17 | 成果卡无需手动刷新自动出现 | 执行续作真实写入 kind=reply 卡；界面无导航/刷新即出现；收到带 cards_changed/board_version 的实时事件 | {"replyCardId": "c_d127f761a8dd", "replyContent": "成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。", "domCards": 1, "navigationEntries": 1, "stateGets": {"before": 19, "after": 19}, "realtimeEvent": [{"reason": "board_changed", "cards_changed": true, "board_version": 11}, {"reason": "finished"}]} | **FAIL** |
| 18 | 原草稿还在 / 正文未被草稿污染 | 续作完成后服务器草稿仍在（等待回答时写的那份）、卡片正文仍是草稿之前的已保存内容 | {"draftKey": "card:c_mxmsfezh2yh3x", "serverDraft": "待答期间写下的草稿：等补充信息时先整理（E2E）", "editorStillOpenText": null, "card2Content": "第二张文字卡：验收清单（E2E 基座）", "expectedCard2Content": "第二张文字卡：验收清单（E2E 基座）"} | PASS |
| 19 | 原草稿在界面上可恢复 | 编辑区（原编辑态或重新打开）能看到等待回答期间写下的草稿文本 | {"editorText": "待答期间写下的草稿：等补充信息时先整理（E2E）"} | PASS |
| 20 | 分组 / 连线 / 相关对话入口保留 | 组与关系仍在板面状态里、组框可见、卡片工具栏上的「相关对话」入口存在且可见 | {"groups": 1, "groupDom": 1, "links": 1, "panelState": {"referenceEntries": 1, "visibleReferenceEntries": 1, "anchorLayer": true}} | PASS |
| 21 | 续作完成后限制解除 | pending=null、弹窗消失、POST /api/turns 200、发送按钮可用 | {"pending": null, "modal": false, "turnsStatus": 200, "send": {"disabled": false, "ready": "true", "mode": "send"}} | PASS |
| 22 | 聊天轮可发送（门禁已解除后的真实发送） | 发送按钮就绪并成功发出消息 | {"disabled": false, "ready": "true", "mode": "send"} | PASS |

## 未捕获异常

Error: 等待超时（续作失败后的重试入口），最后值=false
    at waitUntil (file:///D:/qio-dev/_qio038-phase1/e2e/flow.mjs:69:9)
    at async file:///D:/qio-dev/_qio038-phase1/e2e/flow.mjs:591:3

## 证据文件

- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-00-app-ready.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-01-interactive.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-02-cards.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-03-group.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-04-link.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-06-question-waiting.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-07-gate-send-disabled.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-08-collapsed.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-09-declined.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-05-draft.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-10-intent-card.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-11-exec-gate.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-11b-gate-draft.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-12-reply-card.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-13-draft-restored.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-14-board-preserved.png
- 截图：D:\qio-dev\_qio038-phase1\e2e\out\C-verify/screenshots/C-99-fatal.png
- 原始结果 JSON：flow-result.json（含逐项 checks、浏览器网络状态、SSE 事件、假厂商请求记录）
- 后端 / Vite 日志：backend.log、vite.log；运行日志：run.log；假厂商日志：provider.log、provider-log.json
