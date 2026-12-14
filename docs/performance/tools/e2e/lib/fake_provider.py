# -*- coding: utf-8 -*-
"""E2E 假厂商（OpenAI 兼容）—— QIO 0.3.8 第一阶段交叉检查专用副本。

基线来自仓库 scripts/e2e_fake_provider.py（同一套控制面 / 脱敏口径），本副本加三件事：

1. 内容驱动的自动剧本（auto 模式）：按请求里的程序事实决定下一步，不依赖 FIFO 顺序。
   这样不会被「要求解析 / 兜底回答 / 工具路由」等内部调用吃掉脚本步骤。
2. 占位符解析：工具参数里可写 $submission_id / $board_id / $intent_id，
   发回复时从本次请求的 messages 里按程序事实解析替换（模型是「读到消息后照写 id」）。
3. 每个请求记录 tool_count / 解析后的事实 / 本步类型，作为可断言证据。

它不是真实服务验证：用它跑出来的结论只能读成「QIO 自己的链路对」，不能证明任何真实
厂商的可用性 / 兼容性 / 网络行为。密钥只落 sha256 指纹 + 长度 + 末四位。

控制面:
    GET  /__health
    GET  /__log
    GET  /__auto            -> {"scenario": "..."}
    POST /__auto {"scenario": "main|decline|retry|retry-ok|retryable|retryable-ok", "reset": true}
    POST /__script {"steps":[...]} / POST /__reset
    GET  /v1/models ; POST /v1/chat/completions

场景（内容驱动，不依赖 FIFO —— 内部的要求解析 / 兜底调用不会打乱剧本）:
    main          板面提交 -> 提议意图；意图执行轮 -> 提问；问答续作 -> 建成果卡并完成意图
    decline       板面提交 -> 提问；续作 -> 普通文本（拒答后限制解除用）
    retry         聊天轮含 RETRY-CASE -> 提问；问答续作 -> 500（模拟续作轮执行失败）
    retry-ok      问答续作 -> 文本（点击重试之后成功）
    retryable     聊天轮含 RETRYABLE-CASE -> 提问；问答续作 -> 文本（答案已保存、续作未启动的重试成功）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MAX_BODY = 8 * 1024 * 1024

REQUIREMENT_RESOLUTION_MARKERS = ("用户要求解析器", "r9g-req-resolution")

_PLACEHOLDER_RE = re.compile(r"\$(board_id|submission_id|intent_id|intent_ids)\b")

#: 自动剧本里的两道题（text + choice，覆盖两种题型）。
QUESTIONS = [
    {
        "kind": "text",
        "prompt": "这次整理主要覆盖哪类材料？",
        "placeholder": "例如：合同 / 图纸 / 会议记录",
    },
    {
        "kind": "choice",
        "prompt": "成果希望以什么形式给出？",
        "options": [{"label": "一张汇总卡"}, {"label": "分组清单"}],
    },
]

#: 自动剧本里 propose_intents 的单条意图（模型只提目标与授权范围）。
INTENT_SPEC = {
    "client_ref": "e2e_a",
    "title": "整理板面材料",
    "goal": "把板面里的文字材料整理成一份成果",
    "expected": "互动板面上出现一张成果卡",
    "basis": [],
    "scope": {
        "read_card_ids": [],
        "write_card_ids": [],
        "group_ids": [],
        "allowed_actions": ["create_card"],
        "max_new_cards": 1,
        "max_new_groups": 0,
        "max_new_links": 0,
    },
    "depends_on": [],
    "conflicts_with": [],
}


def key_fingerprint(value: str | None) -> dict[str, Any]:
    raw = (value or "").strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()
    if not raw:
        return {"present": False}
    return {
        "present": True,
        "sha256_16": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16],
        "length": len(raw),
        "tail": raw[-4:],
    }


def _message_texts(body: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.append(json.dumps(content, ensure_ascii=False, default=str))
        for call in message.get("tool_calls") or []:
            try:
                out.append(json.dumps(call, ensure_ascii=False, default=str))
            except Exception:  # noqa: BLE001
                pass
    return out


def current_turn_tool_names(body: dict[str, Any]) -> list[str]:
    """本次轮次（最后一条 user 之后）已出现的工具调用名。"""
    names: list[str] = []
    started = False
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "user":
            names = []
            started = True
            continue
        if not started:
            continue
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                try:
                    names.append(str((call.get("function") or {}).get("name") or ""))
                except Exception:  # noqa: BLE001
                    pass
    return names


def last_user_text(body: dict[str, Any]) -> str:
    for message in reversed(body.get("messages") or []):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return json.dumps(content, ensure_ascii=False, default=str)
    return ""


def resolve_facts(body: dict[str, Any]) -> dict[str, str]:
    blob = "\n".join(_message_texts(body))

    def last(pattern: str) -> str:
        found = re.findall(pattern, blob)
        return found[-1].strip() if found else ""

    board_id = last(r"board_id=([A-Za-z0-9_.:\-]+)")
    submission_id = last(r"submission_id=([A-Za-z0-9_.:\-]+)")
    board_cn = last(r"板面：([A-Za-z0-9_.:\-]+)")
    submission_cn = last(r"提交：([A-Za-z0-9_.:\-]+)")
    intents: list[str] = []
    for match in re.findall(r"意图：([A-Za-z0-9_.:\-, ]+)", blob):
        for item in match.replace(" ", ",").split(","):
            item = item.strip()
            if item and item not in intents:
                intents.append(item)
    return {
        "board_id": board_id or board_cn,
        "submission_id": submission_id or submission_cn,
        "intent_id": intents[-1] if intents else "",
        "intent_ids": ",".join(intents),
    }


def _resolve_value(value: Any, facts: dict[str, str], unresolved: list[str]) -> Any:
    if isinstance(value, str):
        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            got = facts.get(name, "")
            if not got:
                unresolved.append(name)
            return got

        return _PLACEHOLDER_RE.sub(repl, value)
    if isinstance(value, list):
        return [_resolve_value(item, facts, unresolved) for item in value]
    if isinstance(value, dict):
        return {key: _resolve_value(item, facts, unresolved) for key, item in value.items()}
    return value


def is_requirement_resolution_request(body: dict[str, Any]) -> bool:
    blob = "\n".join(_message_texts(body))
    return any(marker in blob for marker in REQUIREMENT_RESOLUTION_MARKERS)


def requirement_resolution_response() -> str:
    return json.dumps(
        {
            "relation": "new",
            "target_requirement_id": None,
            "corrections": [],
            "limits": [],
            "reason": "假厂商：把这条消息当作新要求",
        },
        ensure_ascii=False,
    )


def ask_user_step() -> dict[str, Any]:
    return {
        "tool": "ask_user",
        "args": {
            "intro": "为了继续整理，需要你补充两点",
            "questions": QUESTIONS,
        },
    }


def auto_step(body: dict[str, Any], scenario: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """内容驱动的自动剧本：按当前轮次的用户消息与已执行工具决定下一步。

    extra 由 /__auto 下发（例如 finish_version：意图完成时用的 expected_version，
    由驱动脚本在确认意图后从真实 intent-views 读出）。
    """
    extra = extra or {}
    last_user = last_user_text(body)
    names = current_turn_tool_names(body)

    if scenario == "decline":
        if "【互动板面提交】" in last_user and "board_propose_intents" not in names:
            return ask_user_step()
        if "【问答续作】" in last_user:
            return {"text": "（假厂商：decline 场景的问答续作）"}
        return {"text": "（假厂商：decline 场景默认回复）"}

    if scenario == "main":
        if "【互动板面提交】" in last_user and "board_propose_intents" not in names:
            return {
                "tool": "board_propose_intents",
                "args": {"submission_id": "$submission_id", "intents": [INTENT_SPEC]},
            }
        # 注意顺序：问答续作消息的「原请求」里会原样带上一轮的「【互动意图续作】」全文，
        # 所以必须先判断「【问答续作】」，否则执行轮的第二次人工回答会被当成执行轮再问一遍。
        if "【问答续作】" in last_user:
            if "board_create_card" not in names:
                return {
                    "tool": "board_create_card",
                    "args": {
                        "intent_id": "$intent_id",
                        "operation_key": "op_e2e_card_1",
                        "title": "E2E 成果卡",
                        "content": "成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。",
                    },
                }
            if "board_finish_intent" not in names:
                try:
                    finish_version = int(extra.get("finish_version") or 1)
                except (TypeError, ValueError):
                    finish_version = 1
                return {
                    "tool": "board_finish_intent",
                    "args": {
                        "intent_id": "$intent_id",
                        "expected_version": finish_version,
                        "outcome": "completed",
                        "summary": "已生成成果卡并写入板面",
                        "operation_keys": ["op_e2e_card_1"],
                    },
                }
            return {"text": "（假厂商：main 场景续作完成）"}
        if "【互动意图续作】" in last_user and "ask_user" not in names:
            return ask_user_step()
        if "【问答续作】" in last_user:
            if "board_create_card" not in names:
                return {
                    "tool": "board_create_card",
                    "args": {
                        "intent_id": "$intent_id",
                        "operation_key": "op_e2e_card_1",
                        "title": "E2E 成果卡",
                        "content": "成果卡（本机假厂商生成）：两份材料已整理为一张汇总卡。",
                    },
                }
            if "board_finish_intent" not in names:
                try:
                    finish_version = int(extra.get("finish_version") or 1)
                except (TypeError, ValueError):
                    finish_version = 1
                return {
                    "tool": "board_finish_intent",
                    "args": {
                        "intent_id": "$intent_id",
                        "expected_version": finish_version,
                        "outcome": "completed",
                        "summary": "已生成成果卡并写入板面",
                        "operation_keys": ["op_e2e_card_1"],
                    },
                }
            return {"text": "（假厂商：main 场景续作完成）"}
        return {"text": "（假厂商：main 场景默认回复）"}

    if scenario == "retry":
        # 问答续作消息的「原请求」里带着触发它的问题原文（含 RETRY-CASE 标记），
        # 所以必须先判断续作：第二次人工回答应得到 500，而不是再问一遍。
        if "【问答续作】" in last_user:
            return {"status": 500, "body": "fake provider: continuation failure (E2E)"}
        if "RETRY-CASE" in last_user and "ask_user" not in names:
            return ask_user_step()
        return {"text": "（假厂商：retry 场景默认回复）"}

    if scenario == "retry-ok":
        if "【问答续作】" in last_user:
            return {"text": "续作重试成功（本机假厂商）：已按你补充的信息继续原任务。"}
        return {"text": "（假厂商：retry-ok 场景默认回复）"}

    if scenario == "retryable":
        # 第一次续作在服务端「开轮」阶段就被故障门禁挡下（不会调用模型）；
        # 点击「重试」后真正开始续作，这里给出成功文本。
        if "【问答续作】" in last_user:
            return {"text": "续作已重新开始（本机假厂商）：已按已保存的答案继续原任务。"}
        if "RETRYABLE-CASE" in last_user and "ask_user" not in names:
            return ask_user_step()
        return {"text": "（假厂商：retryable 场景默认回复）"}

    if scenario == "retryable-ok":
        if "【问答续作】" in last_user:
            return {"text": "续作已重新开始（本机假厂商）：已按已保存的答案继续原任务。"}
        return {"text": "（假厂商：retryable-ok 场景默认回复）"}

    return {"text": "（假模型默认回复）"}


class Script:
    def __init__(self, steps: list[dict[str, Any]] | None = None) -> None:
        self._steps: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.default: dict[str, Any] = {"text": "（假模型默认回复）"}
        self.set(steps or [])

    def set(self, steps: list[dict[str, Any]]) -> None:
        expanded: list[dict[str, Any]] = []
        for step in steps:
            repeat = int(step.get("repeat") or 1)
            for _ in range(max(1, repeat)):
                expanded.append({k: v for k, v in step.items() if k != "repeat"})
        with self._lock:
            self._steps = expanded

    def next(self) -> dict[str, Any]:
        with self._lock:
            if self._steps:
                return dict(self._steps.pop(0))
        return dict(self.default)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._steps)


def completion_body(step: dict[str, Any], model: str) -> dict[str, Any]:
    calls = step.get("tool_calls")
    if calls is None and step.get("tool"):
        calls = [{"name": step["tool"], "args": step.get("args") or {}}]
    message: dict[str, Any] = {"role": "assistant"}
    if calls:
        message["content"] = step.get("text") or None
        message["tool_calls"] = [
            {
                "id": "call_%d_%d" % (i, int(time.time() * 1000)),
                "type": "function",
                "function": {
                    "name": c.get("name") or c.get("tool") or "",
                    "arguments": json.dumps(c.get("args") or {}, ensure_ascii=False),
                },
            }
            for i, c in enumerate(calls)
        ]
        finish = "tool_calls"
    else:
        message["content"] = step.get("text") or ""
        finish = "stop"
    return {
        "id": "chatcmpl-fake-%d" % int(time.time() * 1000),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "QIOFakeProvider/1.2"
    protocol_version = "HTTP/1.1"

    def _json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return {}

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        if path == "/__health":
            self._json({"ok": True, "port": self.server.server_port, "served": len(self.server.log)})
        elif path == "/__log":
            self._json({"requests": list(self.server.log)})
        elif path == "/__auto":
            self._json({"scenario": self.server.auto_scenario})
        elif path == "/v1/models":
            self._record("GET", None, note="models")
            self._json(
                {
                    "object": "list",
                    "data": [
                        {"id": "fake-model", "object": "model", "owned_by": "qio-e2e"},
                        {"id": "fake-model-pro", "object": "model", "owned_by": "qio-e2e"},
                    ],
                }
            )
        elif path == "":
            self._json({"ok": True, "hint": "QIO fake provider (phase1 e2e)"})
        else:
            self._record("GET", None, note="unknown")
            self._json({"error": {"message": "unknown path %s" % path}}, status=404)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        body = self._read_body()
        if path == "/__script":
            self.server.script.set(body.get("steps") or [])
            if "default" in body:
                self.server.script.default = body["default"]
            self.server.auto_scenario = ""
            self._record("POST", body, note="control:script")
            self._json({"ok": True, "remaining": len(self.server.script.snapshot())})
            return
        if path == "/__auto":
            if body.get("scenario") is not None:
                self.server.auto_scenario = str(body.get("scenario") or "")
            if isinstance(body.get("extra"), dict):
                self.server.auto_extra = dict(body.get("extra") or {})
            if body.get("reset"):
                self.server.script.set([])
            self._record("POST", body, note="control:auto")
            self._json({"ok": True, "scenario": self.server.auto_scenario, "extra": self.server.auto_extra})
            return
        if path == "/__reset":
            self.server.script.set([])
            self.server.auto_scenario = ""
            self.server.log.clear()
            self._json({"ok": True})
            return
        if path == "/v1/chat/completions":
            entry = self._record("POST", body)
            if is_requirement_resolution_request(body):
                entry["step"] = {"kind": "requirement_resolution_auto"}
                model = str(body.get("model") or "fake-model")
                self._json(completion_body({"text": requirement_resolution_response()}, model))
                return
            scenario = self.server.auto_scenario
            if scenario:
                step = auto_step(body, scenario, self.server.auto_extra)
                entry["scenario"] = scenario
            else:
                step = self.server.script.next()
            facts = resolve_facts(body)
            unresolved: list[str] = []
            resolved_step = _resolve_value(step, facts, unresolved)
            entry["step"] = {
                "kind": "tool" if (resolved_step.get("tool") or resolved_step.get("tool_calls")) else "text",
                "tool": resolved_step.get("tool") or ([c.get("name") for c in resolved_step.get("tool_calls") or []] or None),
                "text": str(resolved_step.get("text") or "")[:120],
                "status": resolved_step.get("status"),
            }
            entry["facts"] = {k: v for k, v in facts.items() if v}
            if unresolved:
                entry["unresolved"] = unresolved
            if resolved_step.get("delay_ms"):
                time.sleep(min(30.0, float(resolved_step["delay_ms"]) / 1000.0))
            if resolved_step.get("status"):
                self._json(
                    {
                        "error": {
                            "message": str(resolved_step.get("body") or "fake failure"),
                            "type": "fake_error",
                        }
                    },
                    status=int(resolved_step["status"]),
                )
                return
            model = str(body.get("model") or "fake-model")
            self._json(completion_body(resolved_step, model))
            return
        self._record("POST", body, note="unknown")
        self._json({"error": {"message": "unknown path %s" % path}}, status=404)

    def _record(self, method: str, body: dict[str, Any] | None, *, note: str = "") -> dict[str, Any]:
        messages = list((body or {}).get("messages") or [])
        tools = [t.get("function", {}).get("name") for t in ((body or {}).get("tools") or [])]
        entry: dict[str, Any] = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "method": method,
            "path": self.path,
            "note": note,
            "key": key_fingerprint(self.headers.get("Authorization")),
            "model": (body or {}).get("model"),
            "tool_count": len(tools),
            "message_count": len(messages),
            "last_user": last_user_text(body)[:300] if body else None,
            "last_tool_result": next(
                (
                    str(m.get("content"))[:300]
                    for m in reversed(messages)
                    if isinstance(m, dict) and m.get("role") == "tool"
                ),
                None,
            ),
        }
        if body and "steps" in body:
            entry["steps_set"] = len(body.get("steps") or [])
        self.server.log.append(entry)
        return entry


class FakeProvider(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], script: Script | None = None) -> None:
        super().__init__(addr, Handler)
        self.script = script or Script()
        self.auto_scenario = ""
        self.auto_extra: dict[str, Any] = {}
        self.log: list[dict[str, Any]] = []


def _selftest() -> int:
    failures: list[str] = []
    server = FakeProvider(("127.0.0.1", 0))
    port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port

    def post(path: str, payload: dict[str, Any], key: str | None = "sk-selftest-0001") -> Any:
        request = urllib.request.Request(
            base + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        if key:
            request.add_header("Authorization", "Bearer " + key)
        with urllib.request.urlopen(request, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get(path: str) -> dict[str, Any]:
        with urllib.request.urlopen(base + path, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        # FIFO 模式
        post("/__script", {"steps": [{"text": "你好"}, {"tool": "board_propose_intents", "args": {"submission_id": "$submission_id"}}]})
        first = post("/v1/chat/completions", {"model": "fake-model", "messages": [{"role": "user", "content": "hi"}]})
        if first["choices"][0]["message"]["content"] != "你好":
            failures.append("文本回复不符")
        second = post(
            "/v1/chat/completions",
            {
                "model": "fake-model",
                "messages": [
                    {"role": "user", "content": "【互动板面提交】board_id=board_abc submission_id=sub_123"}
                ],
            },
        )
        calls = second["choices"][0]["message"].get("tool_calls") or []
        args = json.loads(calls[0]["function"]["arguments"]) if calls else {}
        if args.get("submission_id") != "sub_123":
            failures.append("占位符 $submission_id 未解析: %r" % args)
        # auto 模式
        post("/__auto", {"scenario": "decline", "reset": True})
        plan = post(
            "/v1/chat/completions",
            {"model": "fake-model", "messages": [{"role": "user", "content": "【互动板面提交】board_id=b submission_id=s"}]},
        )
        names = [c["function"]["name"] for c in plan["choices"][0]["message"].get("tool_calls") or []]
        if names != ["ask_user"]:
            failures.append("auto decline 第一步不是 ask_user: %r" % names)
        post("/__auto", {"scenario": "main", "reset": True})
        main = post(
            "/v1/chat/completions",
            {"model": "fake-model", "messages": [{"role": "user", "content": "【互动板面提交】board_id=b submission_id=s"}]},
        )
        names = [c["function"]["name"] for c in main["choices"][0]["message"].get("tool_calls") or []]
        if names != ["board_propose_intents"]:
            failures.append("auto main 第一步不是 propose: %r" % names)
        post("/__auto", {"scenario": "retryable", "reset": True})
        q = post(
            "/v1/chat/completions",
            {"model": "fake-model", "messages": [{"role": "user", "content": "RETRYABLE-CASE 请核对图纸"}]},
        )
        names = [c["function"]["name"] for c in q["choices"][0]["message"].get("tool_calls") or []]
        if names != ["ask_user"]:
            failures.append("auto retryable 第一步不是 ask_user: %r" % names)
        post("/__auto", {"scenario": "retry-ok", "reset": True})
        # 要求解析自动应答
        resolved = post(
            "/v1/chat/completions",
            {"model": "fake-model", "messages": [{"role": "system", "content": "你是 QIO 的“用户要求解析器”。"}, {"role": "user", "content": "x"}]},
        )
        if "relation" not in (resolved["choices"][0]["message"].get("content") or ""):
            failures.append("要求解析自动应答不符")
        if get("/__auto")["scenario"] != "retry-ok":
            failures.append("auto scenario 未保存")
        log = get("/__log")["requests"]
        if "sk-selftest-0001" in json.dumps(log, ensure_ascii=False):
            failures.append("日志里出现了密钥原文")
        # 500
        post("/__script", {"steps": [{"status": 500, "body": "boom"}]})
        try:
            post("/v1/chat/completions", {"model": "fake-model", "messages": []})
            failures.append("500 场景没有抛错")
        except urllib.error.HTTPError as exc:
            if exc.code != 500:
                failures.append("错误码不符: %d" % exc.code)
        if get("/__health")["ok"] is not True:
            failures.append("健康检查失败")
    finally:
        server.shutdown()
        server.server_close()

    if failures:
        print("[FAIL] 自检失败：")
        for item in failures:
            print("  -", item)
        return 1
    print("[PASS] 自检通过：FIFO/占位符/auto 剧本/要求解析/日志脱敏/500/健康检查")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="QIO 离线 E2E 假模型服务（第一阶段交叉检查副本）")
    parser.add_argument("--port", type=int, default=8807)
    parser.add_argument("--script", help="启动时加载的脚本 JSON 文件")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.selftest:
        return _selftest()
    steps: list[dict[str, Any]] = []
    if args.script:
        with open(args.script, encoding="utf-8") as fh:
            steps = json.load(fh)
    server = FakeProvider(("127.0.0.1", args.port), Script(steps))
    print("fake provider listening on http://127.0.0.1:%d/v1" % server.server_port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
