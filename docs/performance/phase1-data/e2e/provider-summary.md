# 假厂商调用摘要（证据：本机假厂商，不是真实模型）

> 本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP 真实操作；**不是真实模型、真实厂商或联网验证**；未使用真实 API Key，未写真实用户数据目录。

| # | 请求 | tool_count | 场景 | 本步返回 | 解析事实 |
|---:|---|---:|---|---|---|
| 1 | POST /v1/chat/completions | 1 | fifo | {"kind": "text", "tool": null, "text": "（假模型默认回复）", "status": null} | {} |
| 2 | POST /__auto | 0 | control:auto | {} | {} |
| 3 | POST /v1/chat/completions | 1 | decline | {"kind": "text", "tool": null, "text": "（假厂商：decline 场景默认回复）", "status": null} | {} |
| 4 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 5 | POST /v1/chat/completions | 20 | decline | {"kind": "tool", "tool": "ask_user", "text": "", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_337770e138b5"} |
| 6 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 7 | POST /__auto | 0 | control:auto | {} | {} |
| 8 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 9 | POST /v1/chat/completions | 20 | main | {"kind": "tool", "tool": "board_propose_intents", "text": "", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7"} |
| 10 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 11 | POST /v1/chat/completions | 20 | main | {"kind": "tool", "tool": "ask_user", "text": "", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7", "intent_id": "i_f337f1bd2b50", "intent_ids": "i_f337f1bd2b50"} |
| 12 | POST /__auto | 0 | control:auto | {} | {} |
| 13 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 14 | POST /v1/chat/completions | 20 | main | {"kind": "tool", "tool": "board_create_card", "text": "", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7", "intent_id": "i_f337f1bd2b50", "intent_ids": "i_f337f1bd2b50"} |
| 15 | POST /v1/chat/completions | 20 | main | {"kind": "tool", "tool": "board_finish_intent", "text": "", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7", "intent_id": "i_f337f1bd2b50", "intent_ids": "i_f337f1bd2b50"} |
| 16 | POST /v1/chat/completions | 20 | main | {"kind": "text", "tool": null, "text": "（假厂商：main 场景续作完成）", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7", "intent_id": "i_f337f1bd2b50", "intent_ids": "i_f337f1bd2b50"} |
| 17 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 18 | POST /__auto | 0 | control:auto | {} | {} |
| 19 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 20 | POST /v1/chat/completions | 20 | retry | {"kind": "tool", "tool": "ask_user", "text": "", "status": null} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7", "intent_id": "i_f337f1bd2b50", "intent_ids": "i_f337f1bd2b50"} |
| 21 | POST /v1/chat/completions | 0 | requirement_resolution | {"kind": "requirement_resolution_auto"} | {} |
| 22 | POST /v1/chat/completions | 20 | retry | {"kind": "text", "tool": null, "text": "", "status": 500} | {"board_id": "tb_a3d0230c8ab153a7", "submission_id": "sub_d8228101d9f7", "intent_id": "i_f337f1bd2b50", "intent_ids": "i_f337f1bd2b50"} |

密钥只以 sha256 指纹 / 长度 / 末四位出现，日志里没有密钥原文。
