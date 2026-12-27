# -*- coding: utf-8 -*-
"""Phase 3C lightweight performance provider (local fake, OpenAI-compatible SSE).

Local only, no network. Deterministic scripts:
  long      P1: one declared formal answer (~3600 chars), fixed small chunks.
  segments  P3: declared text A -> memory_search -> text B -> fs_read -> text C.
  markdown  P2 fallback: declared long markdown answer for the real page.
Every response is streamed as SSE chat.completion.chunk events with fixed pacing.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MARKER = "[[QIO:ANSWER]]"


def long_body() -> str:
    units = [
        "这是一段用于衡量首段正式正文交付节奏的长回答。模型先给出可以立即阅读的结论，再逐步补充细节。",
        "第一步已经确认：当前路径能够把正式回答的声明与执行循环的结束分开。声明只表示后文可以交付，不代表任务结束。",
        "当后续工具返回新的证据时，模型应继续补充说明，而不是撤回已经交付的文字；修正必须写成新的正文段落。",
        "为了便于比较，本段文字在基线和候选中完全相同，分块大小与输出间隔也保持一致，避免节奏差异影响结论。",
        "In this paragraph the model mixes English words with Chinese text to keep the stream realistic for tokenization.",
        "A second bilingual line checks that multibyte characters, punctuation and numbers survive every transport layer intact.",
    ]
    out: list[str] = []
    i = 0
    while sum(len(x) for x in out) < 3600:
        unit = units[i % len(units)]
        out.append(unit if i < len(units) else "续写第%d段：%s" % (i + 1, unit))
        i += 1
    text = "\n\n".join(out)
    return text[:3600]


def segments_plan(fixture_path: str) -> list[dict]:
    body_a = "先说第一步的结论：我已经查到上周有 3 项常规任务完成。为了核对完整记录，我会继续检索记忆，并读取原始文件后再补充。"
    body_b = "检索记忆后补充：刚才的统计遗漏了两项临时任务。接下来我会读取文件核对原始记录，再给出最终结论。"
    body_c = "结合完整记录，上周实际完成了五项任务：三项常规任务，加上两项临时任务。以上结论已依据真实工具结果修正。"
    return [
        {"kind": "text_then_tool", "text": body_a, "tool": {"name": "memory_search", "arguments": {"query": "上周 完成任务 记录", "top_k": 3}}},
        {"kind": "text_then_tool", "text": body_b, "tool": {"name": "fs_read", "arguments": {"path": fixture_path}}},
        {"kind": "text_only", "text": body_c},
    ]


def markdown_body() -> str:
    parts: list[str] = []
    parts.append("## 长回复渲染样本\n")
    parts.append("下面是一段中英文混合的 Markdown，包含列表、代码块、表格与链接，用于衡量流式正文增长期间的渲染节奏。The quick brown fox jumps over the lazy dog. 0123456789.\n\n")
    parts.append("- 第一项：说明目标、身份与节奏保持一致。\n- Second item: structured content with **bold**, *emphasis* and inline code \`agent_loop\`.\n- 第三项：最终结果必须与一次性渲染一致。\n\n")
    parts.append("> 引用块：已交付的文字只能追加，不能静默改写。\n\n")
    parts.append("\`\`\`python\ndef join_segments(parts):\n    # 保留每段原文，只调整段之间的换行\n    out = ''\n    for part in parts:\n        out = (out + '\n\n' + part) if out else part\n    return out\n\`\`\`\n\n")
    parts.append("| 指标 | 基线 | 候选 |\n|---|---:|---:|\n| 传输字节 | 12345 | 6789 |\n| 解析次数 | 100 | 26 |\n| 最终一致 | 是 | 是 |\n\n")
    parts.append("参考链接：[示例文档](https://example.invalid/docs) 与普通文本。\n\n")
    i = 0
    while sum(len(x) for x in parts) < 9600:
        i += 1
        parts.append("### 补充段落 %d\n\n" % i)
        parts.append("第 %d 组段落：流式正文在持续增长时，解析调度把多次到达合并到同一批次；中英文混排、数字 2026 和标点都应逐字保留。" % i)
        parts.append("Group %d keeps English phrases such as incremental transport and authoritative snapshot in the same paragraph.\n\n" % i)
        parts.append("\`\`\`js\nconst step = %d;\nexport const value = step * 2;\n\`\`\`\n\n" % i)
        parts.append("| 序号 | 名称 | 备注 |\n|---:|---|---|\n| %d | 条目%d | 表格中的中文与 English 混排 |\n\n" % (i, i))
    text = "".join(parts)
    return text[:9600]


def message_text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, str):
        return c
    return json.dumps(c, ensure_ascii=False)


def last_user_and_tool_count(body: dict) -> tuple[str, int]:
    msgs = body.get("messages") or []
    idx = -1
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("role") == "user":
            idx = i
            break
    tools = 0
    for m in msgs[idx + 1:] if idx >= 0 else []:
        if m.get("role") == "tool":
            tools += 1
    return (message_text(msgs[idx]) if idx >= 0 else ""), tools


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.scenario = "long"
        self.fixture = ""
        self.log: list[dict] = []
        self.counter = 0
        self.chunk_chars = 36
        self.interval_ms = 40
        self.markdown_chunk_chars = 80
        self.markdown_interval_ms = 60


class Provider(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    server_version = "QIOFakeStream/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 8 * 1024 * 1024:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            return {}

    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        st: State = self.server.state
        if path == "/__health":
            self._json({"ok": True, "port": self.server.server_port})
        elif path == "/__log":
            with st.lock:
                self._json({"requests": list(st.log), "scenario": st.scenario})
        else:
            self._json({"error": "unknown path"}, 404)

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        st: State = self.server.state
        body = self._read_body()
        if path == "/__reset":
            with st.lock:
                st.log.clear()
                st.counter = 0
            self._json({"ok": True})
            return
        if path == "/__scenario":
            with st.lock:
                st.scenario = str(body.get("name") or "long")
                st.fixture = str(body.get("fixture") or st.fixture)
                st.chunk_chars = int(body.get("chunk_chars") or 36)
                st.interval_ms = int(body.get("interval_ms") or 40)
                st.markdown_chunk_chars = int(body.get("markdown_chunk_chars") or 80)
                st.markdown_interval_ms = int(body.get("markdown_interval_ms") or 60)
                st.counter = 0
                st.log.clear()
            self._json({"ok": True, "scenario": st.scenario})
            return
        if path != "/v1/chat/completions":
            self._json({"error": "unknown path"}, 404)
            return
        received = time.time() * 1000.0
        msgs = body.get("messages") or []
        tools = [((t.get("function") or {}).get("name")) for t in (body.get("tools") or [])]
        user_text, tool_count = last_user_and_tool_count(body)
        with st.lock:
            st.counter += 1
            seq = st.counter
            scenario = st.scenario
            entry = {
                "seq": seq, "received_at": received, "scenario": scenario,
                "stream": bool(body.get("stream")), "tools": tools, "tool_count_available": len(tools),
                "tool_results_since_user": tool_count, "last_user": user_text[:200],
                "messages": [{"role": m.get("role"), "head": message_text(m)[:160]} for m in msgs],
                "model": body.get("model"),
            }
            st.log.append(entry)
        internal = (not tools) and any(("用户要求解析器" in message_text(m)) for m in msgs if m.get("role") == "system")
        if internal:
            entry["kind"] = "auxiliary_nonstream"
            raw = {
                "id": "chatcmpl-fake-aux-%d" % seq, "object": "chat.completion", "created": int(time.time()),
                "model": body.get("model") or "fake-model",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps({"relation": "new", "target_requirement_id": None, "corrections": [], "limits": [], "reason": "fake"}, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 8, "total_tokens": 16},
            }
            self._json(raw)
            return
        if not body.get("stream"):
            entry["kind"] = "nonstream"
            self._json(self._nonstream(seq, body.get("model") or "fake-model"))
            return
        self._stream(st, entry, seq, scenario, body.get("model") or "fake-model", tool_count)

    def _nonstream(self, seq, model):
        return {
            "id": "chatcmpl-fake-ns-%d" % seq, "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": MARKER + "\n（假厂商：非流式应答）"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
        }

    def _stream(self, st: State, entry: dict, seq: int, scenario: str, model: str, tool_count: int):
        chunks: list[dict] = []   # {"delta": {...}, "delay_ms": int, "role": "body"|"tool"|...}
        finish = "stop"
        if scenario == "segments":
            plan = segments_plan(st.fixture)
            step = plan[min(tool_count, len(plan) - 1)]
            entry["kind"] = "segments_step_%d" % (tool_count + 1)
            entry["tool_count_since_user"] = tool_count
            entry["expected_text"] = step["text"]
            entry["step_tool_count"] = tool_count
            chunks.append({"delta": {"role": "assistant", "content": MARKER + "\n"}, "role": "marker"})
            text = step["text"]
            for i in range(0, len(text), 12):
                chunks.append({"delta": {"content": text[i:i + 12]}, "delay_ms": 35, "role": "body"})
            if step["kind"] == "text_then_tool":
                tc = step["tool"]
                args = json.dumps(tc["arguments"], ensure_ascii=False)
                call_id = "call_p3c_%d_%d" % (seq, 1)
                entry["planned_tool"] = tc["name"]
                entry["planned_tool_arguments"] = tc["arguments"]
                entry["planned_tool_call_id"] = call_id
                chunks.append({"delta": {"tool_calls": [{"index": 0, "id": call_id, "type": "function", "function": {"name": tc["name"], "arguments": ""}}]}, "delay_ms": 30, "role": "tool"})
                for i in range(0, len(args), 14):
                    chunks.append({"delta": {"tool_calls": [{"index": 0, "function": {"arguments": args[i:i + 14]}}]}, "delay_ms": 20, "role": "tool_args"})
                finish = "tool_calls"
        else:
            entry["kind"] = "declared_text"
            chunks.append({"delta": {"role": "assistant", "content": MARKER + "\n"}, "role": "marker"})
            if scenario == "markdown":
                text = markdown_body()
                size = st.markdown_chunk_chars
                delay = st.markdown_interval_ms
            else:
                text = long_body()
                size = st.chunk_chars
                delay = st.interval_ms
            entry["expected_text"] = text
            for i in range(0, len(text), size):
                chunks.append({"delta": {"content": text[i:i + size]}, "delay_ms": delay, "role": "body"})
            entry["text_chars"] = len(text)
            entry["planned_chunks"] = len(chunks)
        raw_id = "chatcmpl-fake-%d" % seq
        created = int(time.time())
        body_bytes = b""
        first = True
        chunks_out: list[dict] = []
        first_body_at = None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        sent_any_body = False
        try:
            for item in chunks:
                delay = item.get("delay_ms")
                if delay:
                    time.sleep(delay / 1000.0)
                delta = dict(item["delta"])
                if first:
                    delta.setdefault("role", "assistant")
                    first = False
                payload = {"id": raw_id, "object": "chat.completion.chunk", "created": created, "model": model,
                           "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
                frame = ("data: %s\n\n" % json.dumps(payload, ensure_ascii=False)).encode("utf-8")
                self.wfile.write(frame)
                self.wfile.flush()
                body_bytes += frame
                now = time.time() * 1000.0
                chunks_out.append({"at": now, "role": item.get("role"), "chars": len(str(delta.get("content") or ""))})
                if item.get("role") == "body":
                    if not sent_any_body:
                        first_body_at = now
                        entry["first_body_at"] = first_body_at
                    sent_any_body = True
            final = {"id": raw_id, "object": "chat.completion.chunk", "created": created, "model": model,
                     "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
            frame = ("data: %s\n\n" % json.dumps(final, ensure_ascii=False)).encode("utf-8")
            self.wfile.write(frame); self.wfile.flush(); body_bytes += frame
            usage = {"id": raw_id, "object": "chat.completion.chunk", "created": created, "model": model,
                     "choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180}}
            frame = ("data: %s\n\n" % json.dumps(usage, ensure_ascii=False)).encode("utf-8")
            self.wfile.write(frame); self.wfile.flush(); body_bytes += frame
            self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            entry["aborted"] = True
        finally:
            now = time.time() * 1000.0
            entry["completed_at"] = now
            entry["finish_reason"] = finish
            entry["chunks"] = chunks_out
            entry["bytes"] = len(body_bytes)
            if first_body_at is not None:
                entry["first_body_marker_to_now_ms"] = now - first_body_at


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8847)
    args = ap.parse_args()
    server = Provider(("127.0.0.1", args.port), Handler)
    server.state = State()
    print("p3c fake stream provider listening on http://127.0.0.1:%d/v1" % server.server_port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
