# HTTP 与事件日志摘要

> 本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP 真实操作；**不是真实模型、真实厂商或联网验证**；未使用真实 API Key，未写真实用户数据目录。

## 页面观察到的 API 响应（Edge Network domain，只统计本机后端）

| 路径 | 响应次数 |
|---|---:|
| /api/interactive/boards/ | 177 |
| /api/interactive/drafts/ | 14 |
| /api/questions/pending | 13 |
| /api/tasks | 12 |
| /api/memory/pending | 11 |
| /api/dev/tasks | 10 |
| /api/dev/authorizations | 10 |
| /api/session/context | 10 |
| /api/settings/ui | 4 |
| /api/planet/browse | 3 |
| /api/onboarding/status | 2 |
| /api/approvals/pending | 2 |
| /api/approvals/history | 2 |
| /api/local-model/status | 2 |
| /api/runtime/state | 2 |
| /api/recovery/records | 2 |
| /api/entities/candidates | 2 |
| /api/graph/topics | 2 |
| /api/planet/overview | 2 |
| /api/interactive/topics/topic_3640b7f25122/board | 2 |
| /api/interactive/boards | 2 |
| /api/questions/qgrp_dc64d9474dff/decline | 2 |
| /api/interactive/intents/ | 2 |
| /api/questions/qgrp_5960890387e2/answers | 2 |
| /api/turns | 2 |
| /api/questions/qgrp_4c4d63216abb/answers | 2 |
| /api/health | 1 |
| /api/security/mode | 1 |
| /api/events | 1 |

### 非 2xx 响应（门禁 409 等预期结果）

| 路径 | HTTP |
|---|---:|
| （无） | — |

### 每个路径的 HTTP 状态分布

- /api/interactive/boards/ → 200 × 177
- /api/interactive/drafts/ → 200 × 14
- /api/questions/pending → 200 × 13
- /api/tasks → 200 × 12
- /api/memory/pending → 200 × 11
- /api/dev/authorizations → 200 × 10
- /api/dev/tasks → 200 × 10
- /api/session/context → 200 × 10
- /api/settings/ui → 200 × 4
- /api/planet/browse → 200 × 3
- /api/approvals/history → 200 × 2
- /api/approvals/pending → 200 × 2
- /api/entities/candidates → 200 × 2
- /api/graph/topics → 200 × 2
- /api/interactive/boards → 200 × 2
- /api/interactive/intents/ → 200 × 2
- /api/interactive/topics/topic_3640b7f25122/board → 200 × 2
- /api/local-model/status → 200 × 2
- /api/onboarding/status → 200 × 2
- /api/planet/overview → 200 × 2
- /api/questions/qgrp_4c4d63216abb/answers → 200 × 2
- /api/questions/qgrp_5960890387e2/answers → 200 × 2
- /api/questions/qgrp_dc64d9474dff/decline → 200 × 2
- /api/recovery/records → 200 × 2
- /api/runtime/state → 200 × 2
- /api/turns → 200 × 2
- /api/events → 200 × 1
- /api/health → 200 × 1
- /api/security/mode → 200 × 1

## SSE 事件（/api/events 实时流）

| 事件类型 | 条数 |
|---|---:|
| TURN_QUEUE | 26 |
| TURN_START | 8 |
| TURN_END | 8 |
| TOPIC_PHASE | 7 |
| QUESTIONS_CHANGED | 7 |
| TOOL_START | 6 |
| TOOL_END | 6 |
| WARNING | 5 |
| USAGE | 5 |
| INTERACTIVE_INTENTS_CHANGED | 4 |
| ANCHOR | 2 |
| ERROR | 2 |
| CAPABILITY | 1 |
| ASSISTANT | 1 |

### 门禁相关事件顺序

- QUESTIONS_CHANGED {"state": "waiting", "questionGroupId": "qgrp_dc64d9474dff"}
- QUESTIONS_CHANGED {"state": "waiting", "questionGroupId": "qgrp_dc64d9474dff"}
- QUESTIONS_CHANGED {"state": "declined", "questionGroupId": "qgrp_dc64d9474dff"}
- INTERACTIVE_INTENTS_CHANGED {"reason": "proposed", "intent_ids": ["i_f337f1bd2b50"]}
- INTERACTIVE_INTENTS_CHANGED {"reason": "confirmed", "intent_ids": ["i_f337f1bd2b50"]}
- QUESTIONS_CHANGED {"state": "waiting", "questionGroupId": "qgrp_5960890387e2"}
- QUESTIONS_CHANGED {"state": "answered", "questionGroupId": "qgrp_5960890387e2"}
- INTERACTIVE_INTENTS_CHANGED {"reason": "board_changed", "board_version": 11, "cards_changed": true, "intent_ids": ["i_f337f1bd2b50"]}
- INTERACTIVE_INTENTS_CHANGED {"reason": "finished", "intent_ids": ["i_f337f1bd2b50"]}
- QUESTIONS_CHANGED {"state": "waiting", "questionGroupId": "qgrp_4c4d63216abb"}
- QUESTIONS_CHANGED {"state": "answered", "questionGroupId": "qgrp_4c4d63216abb"}
