# P2-3 真实应用流程 PASS/FAIL（本机假厂商）

> 本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP 真实操作；
> **不是真实模型、真实厂商或联网验证**；不使用真实 API Key，不写真实用户数据目录。

- 运行标签：T
- 开始 / 结束：2026-12-14T08:57:20.984Z / 2026-12-14T08:58:05.125Z
- 总体结果：**PASS**（32 项检查，失败 0）
- 板面：tb_f11d78e115a2b6b1；主问题组：qgrp_c925a45a7b95；成果卡：c_8efb2c5f49db；失败轮：turn_c04a5a7ad14b；重试轮：turn_cac0627a714a；续作重试组：qgrp_c59e7e5263f5

| # | 检查 | 期望 | 实测 | 结果 |
|---|---|---|---|---|
| 1 | 应用可加载（真实 Vite + 后端，onboarding 不遮挡） | 对话页可用、模式可切到互动模式 | {"title": "QIO", "mode": "conversation", "target": "interactive", "stream": 1, "onboarding": false} | PASS |
| 2 | 进入互动板面 | 板面出现且能读到 boardId/板面状态 | {"boardId": "tb_f11d78e115a2b6b1", "seq": 0, "cards": 0} | PASS |
| 3 | 两张文字卡创建并保存 | 板面状态里有两张已保存正文的文字卡 | {"cards": ["第一张文字卡：需求说明（E2E 基座）", "第二张文字卡：验收清单（E2E 基座）"]} | PASS |
| 4 | 分组创建（两张卡） | 板面状态里有 1 个未删除组且成员 2 张 | {"groups": [{"id": "g_mxn1hq403zzxz", "name": "默认组名", "members": ["c_mxn1hkik1wwuk", "c_mxn1hmvl2oqd1"]}]} | PASS |
| 5 | 连线创建 | 板面状态里有 1 条未删除关系 | {"links": [{"id": "l_mxn1hshs4322w", "src": "c_mxn1hkik1wwuk", "dst": "c_mxn1hmvl2oqd1"}]} | PASS |
| 6 | 编辑出未保存草稿 | 卡片进入编辑、草稿已保存到服务器，卡片正文仍未改变 | {"draftKey": "card:c_mxn1hkik1wwuk", "draft": "未保存草稿：板面整理中的临时想法（E2E）", "cardContent": "第一张文字卡：需求说明（E2E 基座）"} | PASS |
| 7 | 板面提交 → 待确认意图卡（board_propose_intents 真实执行） | 提交 succeeded、意图清单 1 条待确认、板上出现虚线意图卡 | {"submissionId": "sub_fe85d101b118", "intentId": "i_c63e04e61e38", "version": 1} | PASS |
| 8 | 执行轮待答：门禁成立 | 弹窗 + QUESTIONS_CHANGED；发送禁用；板面提交 409；POST /api/turns 409；提问入口唯一 | {"groupId": "qgrp_c925a45a7b95", "questionsChangedEvents": 1, "sendDisabled": true, "submissionsStatus": 409, "turnsStatus": 409, "entries": [{"id": "", "text": "回答问题"}]} | PASS |
| 9 | 待答期间收起→写草稿→重开：草稿仍在、正文未被污染 | 服务器草稿存在；重开同一组弹窗后仍在；卡片正文仍是已保存内容 | {"draftKey": "card:c_mxn1hmvl2oqd1", "draft": "待答期间写下的草稿：等补充信息时先整理（E2E）", "card2Content": "第二张文字卡：验收清单（E2E 基座）", "card2Unchanged": true, "draftAfterReopen": "待答期间写下的草稿：等补充信息时先整理（E2E）"} | PASS |
| 10 | 点击提交回答：答案保存且续作真实开始 | POST /answers 200；continuation.ok=true；返回续作 turnId | {"status": 200, "continuation": {"ok": true, "state": "started", "turnId": "turn_b23380d0c84d", "code": "", "reason": "", "retryable": false}, "answerRequestAt": 1797238668324, "continuationTurnId": "turn_b23380d0c84d"} | PASS |
| 11 | 收到同一板面 board_changed 实时事件 | cards_changed=true 且 board_version 是数字；submission_id 与本次提交一致 | {"eventAt": 1797238668658, "receivedAt": "2026-12-14T08:57:48.658Z", "boardId": "tb_f11d78e115a2b6b1", "submissionId": "sub_fe85d101b118", "boardVersion": 9, "cardsChanged": true, "intentIds": ["i_c63e04e61e38"]} | PASS |
| 12 | 服务端产生正确 kind=reply 成果卡且只有一张 | 本次自动补读的 /state 响应里 kind=reply 卡正文等于假厂商脚本内容；同一 id/同一正文只有一张 | {"replyCardId": "c_8efb2c5f49db", "content": "成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。", "serverSeenReplyCards": 1, "duplicateMatches": 1, "read": {"requestId": "14408.924", "startedAt": 1797238668781, "startedAfterAnswerClickMs": 528, "startedAfterBoardEventMs": 123, "responseAt": 1797238668824, "finishedAt": 1797238668824, "status": 200, "body": {"seq": 9, "boardId": "tb_f11d78e115a2b6b1", "cards": 3, "replyCardIds": ["c_8efb2c5f49db"], "replyContents": ["成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。"], "drafts": ["card:c_mxn1hmvl2oqd1"]}}, "stateGetsDiagnostic": {"beforeAnswerClick": 6, "duringM4Window": 2, "stateReadsCaptured": [{"requestId": "14408.924", "startedAt": 1797238668781, "startedAfterAnswerClickMs": 528, "startedAfterBoardEventMs": 123, "responseAt": 1797238668824, "finishedAt": 1797238668824, "status": 200, "body": {"seq": 9, "boardId": "tb_f11d78e115a2b6b1", "cards": 3, "replyCardIds": ["c_8efb2c5f49 | PASS |
| 13 | 事件版本与板面状态版本一致，且补读在事件之后才开始 | board_changed.board_version <= 本次补读的 seq；补读请求在 board_changed 之后开始；补读后实时 /state 的 seq 与采用的 seq 相同 | {"eventBoardVersion": 9, "adoptedSeq": 9, "liveSeq": 9, "replyCardVersion": 1, "requestStartedAt": 1797238668781, "responseFinishedAt": 1797238668824, "readStartedAfterEvent": true, "startedAfterAnswerClickMs": 528, "startedAfterBoardEventMs": 123} | PASS |
| 14 | 当前板面无需手动刷新/重新导航即显示目标正文，且无重复卡 | DOM 里以 data-card-id 找到目标卡且正文正确；同正文卡只有 1 张；导航次数/timeOrigin 未变 | {"replyCardId": "c_8efb2c5f49db", "dom": {"byId": true, "byText": 1, "text": "QIO 结果\n纳入提交\n\n成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。", "box": {"x": 656, "y": 158, "w": 260, "h": 170}}, "navigationBefore": 1, "navigationAfter": 1, "timeOriginBefore": 1797238641940.4, "timeOriginAfter": 1797238641940.4, "windowMarkerKept": true} | PASS |
| 15 | 原草稿/分组/连线/相关对话入口保留 | 服务器草稿仍在；组与连线仍各 1；组框可见；「相关对话」入口可见；卡片正文未被草稿污染 | {"draftKey": "card:c_mxn1hmvl2oqd1", "draft": "待答期间写下的草稿：等补充信息时先整理（E2E）", "groups": 1, "links": 1, "groupDom": 1, "panel": {"referenceEntries": 1, "visibleReferenceEntries": 1, "anchorLayer": true}, "card2Content": "第二张文字卡：验收清单（E2E 基座）", "expectedCard2": "第二张文字卡：验收清单（E2E 基座）"} | PASS |
| 16 | 续作完成后发送与板面提交限制解除 | pending=null、弹窗消失、发送按钮可用、板面提交按钮可用 | {"pending": null, "modal": false, "send": {"disabled": false, "ready": "true", "mode": "send"}, "submitEnabled": true} | PASS |
| 17 | 正常窗与窄窗检查 | 1440×900 与 960×640 下页面无横向溢出、成果卡可见且在窗内 | {"normal": {"innerWidth": 1440, "innerHeight": 900, "scrollWidth": 1440, "horizontalOverflow": false, "target": {"x": 656, "y": 158, "w": 260, "h": 170, "inViewport": true, "visible": true, "hitSelf": true}}, "narrow": {"innerWidth": 960, "innerHeight": 640, "scrollWidth": 960, "horizontalOverflow": false, "target": {"x": 656, "y": 158, "w": 260, "h": 170, "inViewport": true, "visible": true, "hitSelf": false}}} | PASS |
| 18 | 聊天轮可发送（门禁已解除后的真实发送） | 发送按钮就绪 | {"disabled": false, "ready": "true", "mode": "send"} | PASS |
| 19 | 回答后开始续作轮 | POST /answers 200 且 continuation.ok=true，得到续作 turnId | {"status": 200, "continuation": {"ok": true, "state": "started", "turnId": "turn_c04a5a7ad14b", "code": "", "reason": "", "retryable": false}, "answerAt": 1797238674388} | PASS |
| 20 | 失败轮的消息来源与错误状态（服务端事实） | 失败轮有 TURN_START 与 TURN_END failed；其用户消息 content_type=question_resume、正文是程序指令；台账 status=failed | {"turnId": "turn_c04a5a7ad14b", "turnEndStatus": "failed", "turnEndReason": "ProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}", "actions": ["retry"], "source": {"contentType": "question_resume", "contentHead": "【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主"}, "journal": {"status": "failed", "reason": "ProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}"}, "providerSawQuestionResume": true} | PASS |
| 21 | 按失败 turnId 在真实可见消息区定位重试入口 | TurnProcess[data-turn=失败 turnId] 存在且可见；其内 data-test=turn-process-action-retry 唯一、可见、可点（命中自身）、未禁用 | {"turnId": "turn_c04a5a7ad14b", "turnProcess": {"x": 302, "y": 542, "w": 831, "h": 136, "visible": true, "inViewport": true, "hitSelf": true, "hitTag": "p"}, "turnText": "已失败\n耗时\n\nProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}\n\n重试\n详情", "retryButton": {"x": 322, "y": 621, "w": 60, "h": 34, "visible": true, "inViewport": true, "hitSelf": true, "hitTag": "button", "turn": "turn_c04a5a7ad14b", "disabled": false, "scopeMatched": true, "text": "重试"}, "scopedRetryButtons": 1, "allRetryButtons": [{"x": 322, "y": 621, "w": 60, "h": 34, "visible": true, "inViewport": true, "hitSelf": true, "hitTag": "button", "turn": "turn_c04a5a7ad14b", "disabled": false, "scopeMatched": true, "text": "重试"}], "turns": [{"turn": "turn_a90df0d23adf", "state": "ready", "retry": 0, "text": "等待审批\n提出板面意图等待你确认\ | PASS |
| 22 | 内部程序指令没有显示成用户气泡 | 页面上存在 data-kind=question_resume 的程序消息条；user-bubble 里没有【问答续作】等内部指令 | {"programMessages": [{"kind": "board_submission", "text": "提交成果\nQIO 已收到这次板面提交，正在按提交的内容处理。"}, {"kind": "question_resume", "text": "问答续作\nQIO 正在按你的回答继续原请求。"}, {"kind": "question_resume", "text": "问答续作\nQIO 正在按你的回答继续原请求。"}], "userBubbleCount": 1, "leakedProgramBubbles": [], "bodyHasProgramText": false} | PASS |
| 23 | 窄窗下失败轮与重试入口可见 | 960×640 下页面无横向溢出，重试按钮在窗内可见 | {"innerWidth": 960, "innerHeight": 640, "scrollWidth": 960, "horizontalOverflow": false, "target": {"x": 82, "y": 361, "w": 60, "h": 34, "inViewport": true, "visible": true, "hitSelf": true}} | PASS |
| 24 | 一次点击只启动一次有效重试，且关联原轮与原上下文 | 点击后恰好 1 个 POST /api/turns；retry_of_turn_id=失败 turnId；正文是原轮 question_resume 程序消息；话题一致；没有再次 POST /answers 或 /continuation | {"turnPosts": 1, "retryOfTurnId": "turn_c04a5a7ad14b", "messageHead": "【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主", "messageMatchesOriginal": true, "topicId": "topic_5da0b70b8ee1", "clientRequestId": "9213db4a-24c4-458b-8379-98458d090340", "attachments": [], "answersPosts": 0, "continuationPosts": 0} | PASS |
| 25 | 重试轮最终成功、答案未被改写、没有重复卡 | 新 turn 有 TURN_START 与 TURN_END completed；可见消息区出现成功正文；问题组答案 JSON 与 requestId 不变；板面成果卡仍只有 1 张 | {"retriedTurnId": "turn_cac0627a714a", "completed": true, "startSeen": true, "visibleText": true, "answersUnchanged": true, "answerRequestIdUnchanged": true, "answersHead": "[{\"question_id\":\"q1\",\"text\":\"补充答案：图纸是 A3 版本，按最新版核对。\",\"option_ids\":[]},{\"question_id\":\"q2\",\"text\":null,\"option_ids\":[\"o2\"]}]", "continuationState": "started"} | PASS |
| 26 | 重试成功后门禁恢复、成果卡没有重复 | pending=null、发送按钮可用、板面 kind=reply 卡仍为 1 张（同一 id） | {"pending": null, "send": {"disabled": false, "ready": "true", "mode": "send"}, "replyCards": ["c_8efb2c5f49db"]} | PASS |
| 27 | 重试请求带给假厂商的原上下文包含原请求与已保存答案 | 重试轮的模型请求里能看到原请求（RETRY-CASE）与补充答案（A3 版本），不是空上下文 | {"lastUserHead": "【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主要覆盖哪类材料？\n   回答：补充答案：图纸是 A3 版本，按最新版核对。\n2. 成果希望以什么形式给出？\n   回答：分组清单\n已保存结果在话题历史里：已经完成的部分不要重复执行，只继续未完成的部分。\n信息仍然不足时只问剩下的关键项（新的一组 ask_user），不要重复已经回答的问题。\n板面：tb_f11d78e115a2b6b1；提交：sub_fe85", "scenario": "retry-ok", "toolCount": 20} | PASS |
| 28 | 答案先保存成功；续作开轮失败返回可重试事实 | POST /answers 200；continuation.ok=false、state=failed、retryable=true；GET pending 无 waiting 且 retryable 指向同一组；数据库 state=answered | {"status": 200, "continuation": {"ok": false, "state": "failed", "turnId": "", "code": "turn_unavailable", "reason": "主循环没有受理这次续作：TurnAcceptError: turn not accepted: turn journal accept failed: e2e-injected continuation start failure", "retryable": true}, "pendingAfterAnswer": {"pending": null, "retryableGroup": "qgrp_c59e7e5263f5"}, "group": {"state": "answered", "continuationState": "failed", "answersHead": "[{\"question_id\":\"q1\",\"text\":\"补充答案：会议记录是 2026-12-10 的评审版。\",\"option_ids\":[]},{\"question_id\":\"q2\",\"text\":null,\"option_ids\":[\"o1\"]}]"}, "answerRequestId": "f1c9ca66-3338-4401-93aa-ddda97578be4", "answerAt": 1797238680710} | PASS |
| 29 | 续作失败的弹窗给出「已保存 + 重试」入口（不重填答案） | ask-user-body 仍打开；ask-user-saved 说明答案已保存；ask-user-retry 唯一、可见、可点、未禁用；列出已保存答案 | {"savedText": "这一组问题的答案已经保存。继续原任务时没有成功，可以重试；重新回答不会改变已保存的答案。", "retryText": "重试", "disabled": false, "visible": true, "inViewport": true, "hitSelf": true, "answerRows": ["补充答案：会议记录是 2026-12-10 的评审版。", "一张汇总卡"]} | PASS |
| 30 | 窄窗下「重试」入口可见 | 960×640 下无横向溢出、ask-user-retry 在窗内且可点 | {"innerWidth": 960, "innerHeight": 640, "scrollWidth": 960, "horizontalOverflow": false, "target": {"x": 484, "y": 489, "w": 200, "h": 36, "inViewport": true, "visible": true, "hitSelf": true}} | PASS |
| 31 | 点击重试：同一份答案不重写、续作重新开始、只发一次 continuation | 点击后恰好 1 个 POST /continuation；body.requestId 非空且与 /answers 的 requestId 不同；没有再次 POST /answers；响应 continuation.ok/state=started；新 turn completed 且正文出现；弹窗关闭、pending/retryable 清空 | {"continuationPosts": 1, "answersPosts": 0, "requestId": "2ea0eb37-ed89-4198-8198-1e88e49b1da2", "answersRequestId": "f1c9ca66-3338-4401-93aa-ddda97578be4", "requestIdsDiffer": true, "responseStatus": 200, "continuation": {"ok": true, "state": "started", "turnId": "turn_6d0f9d76f551", "code": "", "reason": "", "retryable": false}, "continuationTurnId": "turn_6d0f9d76f551", "completed": true, "visibleText": true, "modalGone": true, "pending": null, "retryable": null, "send": {"disabled": false, "ready": "true", "mode": "send"}} | PASS |
| 32 | 续作重试没有重写已保存答案 | 数据库 answers JSON 与 answer_request_id 在重试前后完全一致；continuation_state=started 且 continuation_turn_id=重试轮 | {"answersUnchanged": true, "answerRequestId": "f1c9ca66-3338-4401-93aa-ddda97578be4", "answerRequestIdUnchanged": true, "continuationState": "started", "continuationTurnId": "turn_6d0f9d76f551", "answersHead": "[{\"question_id\":\"q1\",\"text\":\"补充答案：会议记录是 2026-12-10 的评审版。\",\"option_ids\":[]},{\"question_id\":\"q2\",\"text\":null,\"option_ids\":[\"o1\"]}]"} | PASS |

## 板面 /state 读取（请求开始与响应完成分开记录）

| 请求开始(ms) | 响应完成(ms) | HTTP | seq | reply 卡数 |
|---|---|---|---|---|
| 1797238642395 | 1797238642408 | 200 | None | 0 |
| 1797238646128 | 1797238646153 | 200 | None | 0 |
| 1797238646262 | 1797238646272 | 200 | None | 0 |
| 1797238662421 | 1797238662429 | 200 | None | 0 |
| 1797238663254 | 1797238663263 | 200 | None | 0 |
| 1797238664214 | 1797238664275 | 200 | None | 0 |
| 1797238664474 | 1797238664483 | 200 | None | 0 |
| 1797238668781 | 1797238668824 | 200 | 9 | 1 |
| 1797238668860 | 1797238668866 | 200 | None | 0 |
| 1797238673705 | 1797238673713 | 200 | None | 0 |
| 1797238674895 | 1797238674903 | 200 | None | 0 |
| 1797238678215 | 1797238678222 | 200 | None | 0 |
| 1797238680034 | 1797238680044 | 200 | None | 0 |
| 1797238684468 | 1797238684476 | 200 | None | 0 |

## 关键 POST（一次点击是否只启动一次）

| 请求开始(ms) | URL | HTTP | postData |
|---|---|---|---|
| 1797238668324 | http://127.0.0.1:8756/api/questions/qgrp_c925a45a7b95/answers | 200 | {"requestId":"ba39c1f2-774c-43a3-a9ce-1a396814a136","answers":[{"questionId":"q1","text":"补充答案：材料是两页会议记录，请整理成结论。"},{"questionId":"q2","optionIds":["o1"]}]} |
| 1797238673254 | http://127.0.0.1:8756/api/turns | 200 | {"message":"RETRY-CASE 请帮我核对图纸，并说明下一步。","topic_id":"topic_5da0b70b8ee1","client_request_id":"0dde5664-efcc-4062-8a92-3ecf0b62d509","attachment_ids":[],"mode":"interactive","boardId":"tb_f11d78e115a2b6b1","submissionId":"sub_fe85d101b118"} |
| 1797238674454 | http://127.0.0.1:8756/api/questions/qgrp_68d97abc67d7/answers | 200 | {"requestId":"3ac182ab-b174-48ae-a826-2808af623465","answers":[{"questionId":"q1","text":"补充答案：图纸是 A3 版本，按最新版核对。"},{"questionId":"q2","optionIds":["o2"]}]} |
| 1797238677794 | http://127.0.0.1:8756/api/turns | 200 | {"message":"【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主要覆盖哪类材料？\n   回答：补充答案：图纸是 A3 版本，按最新版核对。\n2. 成果希望以什么形式给出？\n   回答：分组清单\n已保存结果在话题历史里：已经完成的部分不要重复执行，只继续未完成的部分。\n信息仍然不足时只问剩下的关键项（新的一组 ask_user），不要重复已经回答的问题。\n板面：tb_f11d78e115a2b6b1；提交：sub_fe85d101b118\n本轮是规划交付：需要用户确认的工作用 board_propose_intents 提出，只呈现意图卡，不额外生成聊天正文。","topic_id":"topic_5da0b70b8ee1","client_request_id":"9213db4a-24c4-458b-8379-98458d090340","retry_of_turn_id":"turn_c04a5a7ad14b","attachment_ids":[]} |
| 1797238679559 | http://127.0.0.1:8756/api/turns | 200 | {"message":"RETRYABLE-CASE 请核对这份会议记录，并给出结论。","topic_id":"topic_5da0b70b8ee1","client_request_id":"fe86273b-31d7-4287-9b0c-9c1b5d753bd4","attachment_ids":[],"mode":"interactive","boardId":"tb_f11d78e115a2b6b1","submissionId":"sub_fe85d101b118"} |
| 1797238680767 | http://127.0.0.1:8756/api/questions/qgrp_c59e7e5263f5/answers | 200 | {"requestId":"f1c9ca66-3338-4401-93aa-ddda97578be4","answers":[{"questionId":"q1","text":"补充答案：会议记录是 2026-12-10 的评审版。"},{"questionId":"q2","optionIds":["o1"]}]} |
| 1797238684011 | http://127.0.0.1:8756/api/questions/qgrp_c59e7e5263f5/continuation | 200 | {"requestId":"2ea0eb37-ed89-4198-8198-1e88e49b1da2"} |

## SSE 事件（关键类型）

| 收到(ms) | 类型 | 摘要 |
|---|---|---|
| 1797238662405 | TURN_START | {"turn_id": "turn_a90df0d23adf"} |
| 1797238663112 | INTERACTIVE_INTENTS_CHANGED | {"reason": "proposed", "board_id": "tb_f11d78e115a2b6b1"} |
| 1797238663120 | TURN_END | {"turn_id": "turn_a90df0d23adf", "status": "completed", "actions": []} |
| 1797238664034 | INTERACTIVE_INTENTS_CHANGED | {"reason": "confirmed", "board_id": "tb_f11d78e115a2b6b1"} |
| 1797238664034 | TURN_START | {"turn_id": "turn_ebb3657cf468"} |
| 1797238664347 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238664349 | TURN_END | {"turn_id": "turn_ebb3657cf468", "status": "completed", "actions": []} |
| 1797238668363 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238668363 | TURN_START | {"turn_id": "turn_b23380d0c84d"} |
| 1797238668658 | INTERACTIVE_INTENTS_CHANGED | {"reason": "board_changed", "board_version": 9, "cards_changed": true, "board_id": "tb_f11d78e115a2b6b1"} |
| 1797238668746 | INTERACTIVE_INTENTS_CHANGED | {"reason": "finished", "board_id": "tb_f11d78e115a2b6b1"} |
| 1797238668816 | TURN_END | {"turn_id": "turn_b23380d0c84d", "status": "completed", "actions": []} |
| 1797238673281 | TURN_START | {"turn_id": "turn_1f75ccbff867"} |
| 1797238673569 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238673570 | TURN_END | {"turn_id": "turn_1f75ccbff867", "status": "completed", "actions": []} |
| 1797238674493 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238674494 | TURN_START | {"turn_id": "turn_c04a5a7ad14b"} |
| 1797238674765 | TURN_END | {"turn_id": "turn_c04a5a7ad14b", "status": "failed", "reason": "ProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}", "actions": ["retry"]} |
| 1797238677827 | TURN_START | {"turn_id": "turn_cac0627a714a"} |
| 1797238678080 | TURN_END | {"turn_id": "turn_cac0627a714a", "status": "completed", "actions": []} |
| 1797238679585 | TURN_START | {"turn_id": "turn_94b07abbb08e"} |
| 1797238679898 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238679901 | TURN_END | {"turn_id": "turn_94b07abbb08e", "status": "completed", "actions": []} |
| 1797238680794 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238684045 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797238684045 | TURN_START | {"turn_id": "turn_6d0f9d76f551"} |
| 1797238684326 | TURN_END | {"turn_id": "turn_6d0f9d76f551", "status": "completed", "actions": []} |

## 截图

- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-00-app-ready.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-01-interactive.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-02-cards.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-03-group.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-04-link.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-05-draft.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-10-intent-card.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-11-exec-gate.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-12-reply-card.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-12a-window-normal.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-12b-window-narrow.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-16-r1-retry-entry.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-16a-r1-retry-narrow.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-17-r1-retry-ok.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-18-r2-retryable-entry.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-18a-r2-retryable-narrow.png
- D:\qio-dev\_qio038-closeout-lead\out\e2e-T/screenshots/T-19-r2-continuation-restarted.png

