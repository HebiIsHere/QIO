# P2-3 真实应用流程 PASS/FAIL（本机假厂商）

> 本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP 真实操作；
> **不是真实模型、真实厂商或联网验证**；不使用真实 API Key，不写真实用户数据目录。

- 运行标签：S
- 开始 / 结束：2026-12-14T07:08:27.368Z / 2026-12-14T07:09:12.071Z
- 总体结果：**PASS**（32 项检查，失败 0）
- 板面：tb_d6fe3b81244c87d9；主问题组：qgrp_833ef9935c96；成果卡：c_dad130f1e12f；失败轮：turn_c7ba3503fdaf；重试轮：turn_beac2d55d4dd；续作重试组：qgrp_50a5b64670e4

| # | 检查 | 期望 | 实测 | 结果 |
|---|---|---|---|---|
| 1 | 应用可加载（真实 Vite + 后端，onboarding 不遮挡） | 对话页可用、模式可切到互动模式 | {"title": "QIO", "mode": "conversation", "target": "interactive", "stream": 1, "onboarding": false} | PASS |
| 2 | 进入互动板面 | 板面出现且能读到 boardId/板面状态 | {"boardId": "tb_d6fe3b81244c87d9", "seq": 0, "cards": 0} | PASS |
| 3 | 两张文字卡创建并保存 | 板面状态里有两张已保存正文的文字卡 | {"cards": ["第一张文字卡：需求说明（E2E 基座）", "第二张文字卡：验收清单（E2E 基座）"]} | PASS |
| 4 | 分组创建（两张卡） | 板面状态里有 1 个未删除组且成员 2 张 | {"groups": [{"id": "g_mxmxlpwu3qlr0", "name": "默认组名", "members": ["c_mxmxlkez1m3yq", "c_mxmxlmrf2dn2f"]}]} | PASS |
| 5 | 连线创建 | 板面状态里有 1 条未删除关系 | {"links": [{"id": "l_mxmxlsai4icus", "src": "c_mxmxlkez1m3yq", "dst": "c_mxmxlmrf2dn2f"}]} | PASS |
| 6 | 编辑出未保存草稿 | 卡片进入编辑、草稿已保存到服务器，卡片正文仍未改变 | {"draftKey": "card:c_mxmxlkez1m3yq", "draft": "未保存草稿：板面整理中的临时想法（E2E）", "cardContent": "第一张文字卡：需求说明（E2E 基座）"} | PASS |
| 7 | 板面提交 → 待确认意图卡（board_propose_intents 真实执行） | 提交 succeeded、意图清单 1 条待确认、板上出现虚线意图卡 | {"submissionId": "sub_494baeb4e3a2", "intentId": "i_5e0238cd4ac7", "version": 1} | PASS |
| 8 | 执行轮待答：门禁成立 | 弹窗 + QUESTIONS_CHANGED；发送禁用；板面提交 409；POST /api/turns 409；提问入口唯一 | {"groupId": "qgrp_833ef9935c96", "questionsChangedEvents": 1, "sendDisabled": true, "submissionsStatus": 409, "turnsStatus": 409, "entries": [{"id": "", "text": "回答问题"}]} | PASS |
| 9 | 待答期间收起→写草稿→重开：草稿仍在、正文未被污染 | 服务器草稿存在；重开同一组弹窗后仍在；卡片正文仍是已保存内容 | {"draftKey": "card:c_mxmxlmrf2dn2f", "draft": "待答期间写下的草稿：等补充信息时先整理（E2E）", "card2Content": "第二张文字卡：验收清单（E2E 基座）", "card2Unchanged": true, "draftAfterReopen": "待答期间写下的草稿：等补充信息时先整理（E2E）"} | PASS |
| 10 | 点击提交回答：答案保存且续作真实开始 | POST /answers 200；continuation.ok=true；返回续作 turnId | {"status": 200, "continuation": {"ok": true, "state": "started", "turnId": "turn_fbd0e76981da", "code": "", "reason": "", "retryable": false}, "answerRequestAt": 1797232135386, "continuationTurnId": "turn_fbd0e76981da"} | PASS |
| 11 | 收到同一板面 board_changed 实时事件 | cards_changed=true 且 board_version 是数字；submission_id 与本次提交一致 | {"eventAt": 1797232136020, "receivedAt": "2026-12-14T07:08:56.020Z", "boardId": "tb_d6fe3b81244c87d9", "submissionId": "sub_494baeb4e3a2", "boardVersion": 9, "cardsChanged": true, "intentIds": ["i_5e0238cd4ac7"]} | PASS |
| 12 | 服务端产生正确 kind=reply 成果卡且只有一张 | 本次自动补读的 /state 响应里 kind=reply 卡正文等于假厂商脚本内容；同一 id/同一正文只有一张 | {"replyCardId": "c_dad130f1e12f", "content": "成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。", "serverSeenReplyCards": 1, "duplicateMatches": 1, "read": {"requestId": "2328.923", "startedAt": 1797232136143, "startedAfterAnswerClickMs": 830, "startedAfterBoardEventMs": 123, "responseAt": 1797232136159, "finishedAt": 1797232136159, "status": 200, "body": {"seq": 9, "boardId": "tb_d6fe3b81244c87d9", "cards": 3, "replyCardIds": ["c_dad130f1e12f"], "replyContents": ["成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。"], "drafts": ["card:c_mxmxlmrf2dn2f"]}}, "stateGetsDiagnostic": {"beforeAnswerClick": 6, "duringM4Window": 2, "stateReadsCaptured": [{"requestId": "2328.923", "startedAt": 1797232136143, "startedAfterAnswerClickMs": 830, "startedAfterBoardEventMs": 123, "responseAt": 1797232136159, "finishedAt": 1797232136159, "status": 200, "body": {"seq": 9, "boardId": "tb_d6fe3b81244c87d9", "cards": 3, "replyCardIds": ["c_dad130f1e12f | PASS |
| 13 | 事件版本与板面状态版本一致，且补读在事件之后才开始 | board_changed.board_version <= 本次补读的 seq；补读请求在 board_changed 之后开始；补读后实时 /state 的 seq 与采用的 seq 相同 | {"eventBoardVersion": 9, "adoptedSeq": 9, "liveSeq": 9, "replyCardVersion": 1, "requestStartedAt": 1797232136143, "responseFinishedAt": 1797232136159, "readStartedAfterEvent": true, "startedAfterAnswerClickMs": 830, "startedAfterBoardEventMs": 123} | PASS |
| 14 | 当前板面无需手动刷新/重新导航即显示目标正文，且无重复卡 | DOM 里以 data-card-id 找到目标卡且正文正确；同正文卡只有 1 张；导航次数/timeOrigin 未变 | {"replyCardId": "c_dad130f1e12f", "dom": {"byId": true, "byText": 1, "text": "QIO 结果\n纳入提交\n\n成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。", "box": {"x": 656, "y": 158, "w": 260, "h": 170}}, "navigationBefore": 1, "navigationAfter": 1, "timeOriginBefore": 1797232108558.6, "timeOriginAfter": 1797232108558.6, "windowMarkerKept": true} | PASS |
| 15 | 原草稿/分组/连线/相关对话入口保留 | 服务器草稿仍在；组与连线仍各 1；组框可见；「相关对话」入口可见；卡片正文未被草稿污染 | {"draftKey": "card:c_mxmxlmrf2dn2f", "draft": "待答期间写下的草稿：等补充信息时先整理（E2E）", "groups": 1, "links": 1, "groupDom": 1, "panel": {"referenceEntries": 1, "visibleReferenceEntries": 1, "anchorLayer": true}, "card2Content": "第二张文字卡：验收清单（E2E 基座）", "expectedCard2": "第二张文字卡：验收清单（E2E 基座）"} | PASS |
| 16 | 续作完成后发送与板面提交限制解除 | pending=null、弹窗消失、发送按钮可用、板面提交按钮可用 | {"pending": null, "modal": false, "send": {"disabled": false, "ready": "true", "mode": "send"}, "submitEnabled": true} | PASS |
| 17 | 正常窗与窄窗检查 | 1440×900 与 960×640 下页面无横向溢出、成果卡可见且在窗内 | {"normal": {"innerWidth": 1440, "innerHeight": 900, "scrollWidth": 1440, "horizontalOverflow": false, "target": {"x": 656, "y": 158, "w": 260, "h": 170, "inViewport": true, "visible": true, "hitSelf": true}}, "narrow": {"innerWidth": 960, "innerHeight": 640, "scrollWidth": 960, "horizontalOverflow": false, "target": {"x": 656, "y": 158, "w": 260, "h": 170, "inViewport": true, "visible": true, "hitSelf": false}}} | PASS |
| 18 | 聊天轮可发送（门禁已解除后的真实发送） | 发送按钮就绪 | {"disabled": false, "ready": "true", "mode": "send"} | PASS |
| 19 | 回答后开始续作轮 | POST /answers 200 且 continuation.ok=true，得到续作 turnId | {"status": 200, "continuation": {"ok": true, "state": "started", "turnId": "turn_c7ba3503fdaf", "code": "", "reason": "", "retryable": false}, "answerAt": 1797232141497} | PASS |
| 20 | 失败轮的消息来源与错误状态（服务端事实） | 失败轮有 TURN_START 与 TURN_END failed；其用户消息 content_type=question_resume、正文是程序指令；台账 status=failed | {"turnId": "turn_c7ba3503fdaf", "turnEndStatus": "failed", "turnEndReason": "ProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}", "actions": ["retry"], "source": {"contentType": "question_resume", "contentHead": "【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主"}, "journal": {"status": "failed", "reason": "ProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}"}, "providerSawQuestionResume": true} | PASS |
| 21 | 按失败 turnId 在真实可见消息区定位重试入口 | TurnProcess[data-turn=失败 turnId] 存在且可见；其内 data-test=turn-process-action-retry 唯一、可见、可点（命中自身）、未禁用 | {"turnId": "turn_c7ba3503fdaf", "turnProcess": {"x": 302, "y": 542, "w": 831, "h": 136, "visible": true, "inViewport": true, "hitSelf": true, "hitTag": "p"}, "turnText": "已失败\n耗时\n\nProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}\n\n重试\n详情", "retryButton": {"x": 322, "y": 621, "w": 60, "h": 34, "visible": true, "inViewport": true, "hitSelf": true, "hitTag": "button", "turn": "turn_c7ba3503fdaf", "disabled": false, "scopeMatched": true, "text": "重试"}, "scopedRetryButtons": 1, "allRetryButtons": [{"x": 322, "y": 621, "w": 60, "h": 34, "visible": true, "inViewport": true, "hitSelf": true, "hitTag": "button", "turn": "turn_c7ba3503fdaf", "disabled": false, "scopeMatched": true, "text": "重试"}], "turns": [{"turn": "turn_330de2774fb1", "state": "ready", "retry": 0, "text": "等待审批\n提出板面意图等待你确认\ | PASS |
| 22 | 内部程序指令没有显示成用户气泡 | 页面上存在 data-kind=question_resume 的程序消息条；user-bubble 里没有【问答续作】等内部指令 | {"programMessages": [{"kind": "board_submission", "text": "提交成果\nQIO 已收到这次板面提交，正在按提交的内容处理。"}, {"kind": "question_resume", "text": "问答续作\nQIO 正在按你的回答继续原请求。"}, {"kind": "question_resume", "text": "问答续作\nQIO 正在按你的回答继续原请求。"}], "userBubbleCount": 1, "leakedProgramBubbles": [], "bodyHasProgramText": false} | PASS |
| 23 | 窄窗下失败轮与重试入口可见 | 960×640 下页面无横向溢出，重试按钮在窗内可见 | {"innerWidth": 960, "innerHeight": 640, "scrollWidth": 960, "horizontalOverflow": false, "target": {"x": 82, "y": 361, "w": 60, "h": 34, "inViewport": true, "visible": true, "hitSelf": true}} | PASS |
| 24 | 一次点击只启动一次有效重试，且关联原轮与原上下文 | 点击后恰好 1 个 POST /api/turns；retry_of_turn_id=失败 turnId；正文是原轮 question_resume 程序消息；话题一致；没有再次 POST /answers 或 /continuation | {"turnPosts": 1, "retryOfTurnId": "turn_c7ba3503fdaf", "messageHead": "【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主", "messageMatchesOriginal": true, "topicId": "topic_68caf15442f9", "clientRequestId": "2285c338-5f9b-4a3d-9dc4-570506fcaea4", "attachments": [], "answersPosts": 0, "continuationPosts": 0} | PASS |
| 25 | 重试轮最终成功、答案未被改写、没有重复卡 | 新 turn 有 TURN_START 与 TURN_END completed；可见消息区出现成功正文；问题组答案 JSON 与 requestId 不变；板面成果卡仍只有 1 张 | {"retriedTurnId": "turn_beac2d55d4dd", "completed": true, "startSeen": true, "visibleText": true, "answersUnchanged": true, "answerRequestIdUnchanged": true, "answersHead": "[{\"question_id\":\"q1\",\"text\":\"补充答案：图纸是 A3 版本，按最新版核对。\",\"option_ids\":[]},{\"question_id\":\"q2\",\"text\":null,\"option_ids\":[\"o2\"]}]", "continuationState": "started"} | PASS |
| 26 | 重试成功后门禁恢复、成果卡没有重复 | pending=null、发送按钮可用、板面 kind=reply 卡仍为 1 张（同一 id） | {"pending": null, "send": {"disabled": false, "ready": "true", "mode": "send"}, "replyCards": ["c_dad130f1e12f"]} | PASS |
| 27 | 重试请求带给假厂商的原上下文包含原请求与已保存答案 | 重试轮的模型请求里能看到原请求（RETRY-CASE）与补充答案（A3 版本），不是空上下文 | {"lastUserHead": "【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主要覆盖哪类材料？\n   回答：补充答案：图纸是 A3 版本，按最新版核对。\n2. 成果希望以什么形式给出？\n   回答：分组清单\n已保存结果在话题历史里：已经完成的部分不要重复执行，只继续未完成的部分。\n信息仍然不足时只问剩下的关键项（新的一组 ask_user），不要重复已经回答的问题。\n板面：tb_d6fe3b81244c87d9；提交：sub_494b", "scenario": "retry-ok", "toolCount": 20} | PASS |
| 28 | 答案先保存成功；续作开轮失败返回可重试事实 | POST /answers 200；continuation.ok=false、state=failed、retryable=true；GET pending 无 waiting 且 retryable 指向同一组；数据库 state=answered | {"status": 200, "continuation": {"ok": false, "state": "failed", "turnId": "", "code": "turn_unavailable", "reason": "主循环没有受理这次续作：TurnAcceptError: turn not accepted: turn journal accept failed: e2e-injected continuation start failure", "retryable": true}, "pendingAfterAnswer": {"pending": null, "retryableGroup": "qgrp_50a5b64670e4"}, "group": {"state": "answered", "continuationState": "failed", "answersHead": "[{\"question_id\":\"q1\",\"text\":\"补充答案：会议记录是 2026-12-10 的评审版。\",\"option_ids\":[]},{\"question_id\":\"q2\",\"text\":null,\"option_ids\":[\"o1\"]}]"}, "answerRequestId": "6587e01f-69dc-4677-b90f-0e36ce8cf2c4", "answerAt": 1797232147821} | PASS |
| 29 | 续作失败的弹窗给出「已保存 + 重试」入口（不重填答案） | ask-user-body 仍打开；ask-user-saved 说明答案已保存；ask-user-retry 唯一、可见、可点、未禁用；列出已保存答案 | {"savedText": "这一组问题的答案已经保存。继续原任务时没有成功，可以重试；重新回答不会改变已保存的答案。", "retryText": "重试", "disabled": false, "visible": true, "inViewport": true, "hitSelf": true, "answerRows": ["补充答案：会议记录是 2026-12-10 的评审版。", "一张汇总卡"]} | PASS |
| 30 | 窄窗下「重试」入口可见 | 960×640 下无横向溢出、ask-user-retry 在窗内且可点 | {"innerWidth": 960, "innerHeight": 640, "scrollWidth": 960, "horizontalOverflow": false, "target": {"x": 484, "y": 489, "w": 200, "h": 36, "inViewport": true, "visible": true, "hitSelf": true}} | PASS |
| 31 | 点击重试：同一份答案不重写、续作重新开始、只发一次 continuation | 点击后恰好 1 个 POST /continuation；body.requestId 非空且与 /answers 的 requestId 不同；没有再次 POST /answers；响应 continuation.ok/state=started；新 turn completed 且正文出现；弹窗关闭、pending/retryable 清空 | {"continuationPosts": 1, "answersPosts": 0, "requestId": "81f65abc-7a5c-41ab-9046-d9833aa6613f", "answersRequestId": "6587e01f-69dc-4677-b90f-0e36ce8cf2c4", "requestIdsDiffer": true, "responseStatus": 200, "continuation": {"ok": true, "state": "started", "turnId": "turn_3b33065e025b", "code": "", "reason": "", "retryable": false}, "continuationTurnId": "turn_3b33065e025b", "completed": true, "visibleText": true, "modalGone": true, "pending": null, "retryable": null, "send": {"disabled": false, "ready": "true", "mode": "send"}} | PASS |
| 32 | 续作重试没有重写已保存答案 | 数据库 answers JSON 与 answer_request_id 在重试前后完全一致；continuation_state=started 且 continuation_turn_id=重试轮 | {"answersUnchanged": true, "answerRequestId": "6587e01f-69dc-4677-b90f-0e36ce8cf2c4", "answerRequestIdUnchanged": true, "continuationState": "started", "continuationTurnId": "turn_3b33065e025b", "answersHead": "[{\"question_id\":\"q1\",\"text\":\"补充答案：会议记录是 2026-12-10 的评审版。\",\"option_ids\":[]},{\"question_id\":\"q2\",\"text\":null,\"option_ids\":[\"o1\"]}]"} | PASS |

## 板面 /state 读取（请求开始与响应完成分开记录）

| 请求开始(ms) | 响应完成(ms) | HTTP | seq | reply 卡数 |
|---|---|---|---|---|
| 1797232109950 | 1797232110073 | 200 | None | 0 |
| 1797232114214 | 1797232114245 | 200 | None | 0 |
| 1797232114328 | 1797232114335 | 200 | None | 0 |
| 1797232130192 | 1797232130378 | 200 | None | 0 |
| 1797232130688 | 1797232130692 | 200 | None | 0 |
| 1797232131485 | 1797232131540 | 200 | None | 0 |
| 1797232131731 | 1797232131735 | 200 | None | 0 |
| 1797232136143 | 1797232136159 | 200 | 9 | 1 |
| 1797232136190 | 1797232136191 | 200 | None | 0 |
| 1797232140924 | 1797232140934 | 200 | None | 0 |
| 1797232141981 | 1797232141985 | 200 | None | 0 |
| 1797232145431 | 1797232145436 | 200 | None | 0 |
| 1797232147225 | 1797232147230 | 200 | None | 0 |
| 1797232151429 | 1797232151434 | 200 | None | 0 |

## 关键 POST（一次点击是否只启动一次）

| 请求开始(ms) | URL | HTTP | postData |
|---|---|---|---|
| 1797232135386 | http://127.0.0.1:8756/api/questions/qgrp_833ef9935c96/answers | 200 | {"requestId":"c5e1d71f-fa10-4f36-9412-d9c5840914c4","answers":[{"questionId":"q1","text":"补充答案：材料是两页会议记录，请整理成结论。"},{"questionId":"q2","optionIds":["o1"]}]} |
| 1797232140501 | http://127.0.0.1:8756/api/turns | 200 | {"message":"RETRY-CASE 请帮我核对图纸，并说明下一步。","topic_id":"topic_68caf15442f9","client_request_id":"b4f1a150-8c2e-45f7-80d0-e8ef4ec71cf9","attachment_ids":[],"mode":"interactive","boardId":"tb_d6fe3b81244c87d9","submissionId":"sub_494baeb4e3a2"} |
| 1797232141569 | http://127.0.0.1:8756/api/questions/qgrp_be303600f6b1/answers | 200 | {"requestId":"16467dfa-9626-4eb1-bf55-0c0d59b0ab85","answers":[{"questionId":"q1","text":"补充答案：图纸是 A3 版本，按最新版核对。"},{"questionId":"q2","optionIds":["o2"]}]} |
| 1797232144911 | http://127.0.0.1:8756/api/turns | 200 | {"message":"【问答续作】用户已经提交了上一轮问题的回答。这是程序绑定的一次续作，不是新的用户消息，也不是新的提交。\n原请求：RETRY-CASE 请帮我核对图纸，并说明下一步。\n提问时的说明：为了继续整理，需要你补充两点\n问题与回答：\n1. 这次整理主要覆盖哪类材料？\n   回答：补充答案：图纸是 A3 版本，按最新版核对。\n2. 成果希望以什么形式给出？\n   回答：分组清单\n已保存结果在话题历史里：已经完成的部分不要重复执行，只继续未完成的部分。\n信息仍然不足时只问剩下的关键项（新的一组 ask_user），不要重复已经回答的问题。\n板面：tb_d6fe3b81244c87d9；提交：sub_494baeb4e3a2\n本轮是规划交付：需要用户确认的工作用 board_propose_intents 提出，只呈现意图卡，不额外生成聊天正文。","topic_id":"topic_68caf15442f9","client_request_id":"2285c338-5f9b-4a3d-9dc4-570506fcaea4","retry_of_turn_id":"turn_c7ba3503fdaf","attachment_ids":[]} |
| 1797232146860 | http://127.0.0.1:8756/api/turns | 200 | {"message":"RETRYABLE-CASE 请核对这份会议记录，并给出结论。","topic_id":"topic_68caf15442f9","client_request_id":"cbcc1342-84be-4f6c-ac37-f5db0110289b","attachment_ids":[],"mode":"interactive","boardId":"tb_d6fe3b81244c87d9","submissionId":"sub_494baeb4e3a2"} |
| 1797232147876 | http://127.0.0.1:8756/api/questions/qgrp_50a5b64670e4/answers | 200 | {"requestId":"6587e01f-69dc-4677-b90f-0e36ce8cf2c4","answers":[{"questionId":"q1","text":"补充答案：会议记录是 2026-12-10 的评审版。"},{"questionId":"q2","optionIds":["o1"]}]} |
| 1797232150971 | http://127.0.0.1:8756/api/questions/qgrp_50a5b64670e4/continuation | 200 | {"requestId":"81f65abc-7a5c-41ab-9046-d9833aa6613f"} |

## SSE 事件（关键类型）

| 收到(ms) | 类型 | 摘要 |
|---|---|---|
| 1797232130185 | TURN_START | {"turn_id": "turn_330de2774fb1"} |
| 1797232130559 | INTERACTIVE_INTENTS_CHANGED | {"reason": "proposed", "board_id": "tb_d6fe3b81244c87d9"} |
| 1797232130561 | TURN_END | {"turn_id": "turn_330de2774fb1", "status": "completed", "actions": []} |
| 1797232131342 | INTERACTIVE_INTENTS_CHANGED | {"reason": "confirmed", "board_id": "tb_d6fe3b81244c87d9"} |
| 1797232131342 | TURN_START | {"turn_id": "turn_c01f3f0d6bf5"} |
| 1797232131605 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232131605 | TURN_END | {"turn_id": "turn_c01f3f0d6bf5", "status": "completed", "actions": []} |
| 1797232135434 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232135434 | TURN_START | {"turn_id": "turn_fbd0e76981da"} |
| 1797232136020 | INTERACTIVE_INTENTS_CHANGED | {"reason": "board_changed", "board_version": 9, "cards_changed": true, "board_id": "tb_d6fe3b81244c87d9"} |
| 1797232136095 | INTERACTIVE_INTENTS_CHANGED | {"reason": "finished", "board_id": "tb_d6fe3b81244c87d9"} |
| 1797232136154 | TURN_END | {"turn_id": "turn_fbd0e76981da", "status": "completed", "actions": []} |
| 1797232140523 | TURN_START | {"turn_id": "turn_2b4b777d9681"} |
| 1797232140793 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232140793 | TURN_END | {"turn_id": "turn_2b4b777d9681", "status": "completed", "actions": []} |
| 1797232141613 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232141614 | TURN_START | {"turn_id": "turn_c7ba3503fdaf"} |
| 1797232141851 | TURN_END | {"turn_id": "turn_c7ba3503fdaf", "status": "failed", "reason": "ProviderInternalError: InternalServerError: Error code: 500 - {'error': {'message': 'fake provider: continuation failure (E2E)', 'type': 'fake_error'}}", "actions": ["retry"]} |
| 1797232144944 | TURN_START | {"turn_id": "turn_beac2d55d4dd"} |
| 1797232145290 | TURN_END | {"turn_id": "turn_beac2d55d4dd", "status": "completed", "actions": []} |
| 1797232146879 | TURN_START | {"turn_id": "turn_ade7000dbec0"} |
| 1797232147094 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232147095 | TURN_END | {"turn_id": "turn_ade7000dbec0", "status": "completed", "actions": []} |
| 1797232147892 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232151005 | QUESTIONS_CHANGED | {"delivery": "plan"} |
| 1797232151005 | TURN_START | {"turn_id": "turn_3b33065e025b"} |
| 1797232151288 | TURN_END | {"turn_id": "turn_3b33065e025b", "status": "completed", "actions": []} |

## 截图

- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-00-app-ready.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-01-interactive.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-02-cards.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-03-group.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-04-link.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-05-draft.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-10-intent-card.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-11-exec-gate.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-12-reply-card.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-12a-window-normal.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-12b-window-narrow.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-16-r1-retry-entry.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-16a-r1-retry-narrow.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-17-r1-retry-ok.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-18-r2-retryable-entry.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-18a-r2-retryable-narrow.png
- D:\qio-dev\_qio038-closeout\evidence\c5\final-S/screenshots/S-19-r2-continuation-restarted.png

