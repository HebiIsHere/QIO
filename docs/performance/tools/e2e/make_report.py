# -*- coding: utf-8 -*-
"""把 flow-result.json 生成可读的 PASS/FAIL 与请求/事件表（证据用）。

    python docs/performance/tools/e2e/make_report.py <证据目录>
    python docs/performance/tools/e2e/run_e2e.py report --out <证据目录>

只读 flow-result.json（不存在时报错退出，不伪造数据）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _fmt(value) -> str:
    if value is None:
        return ""
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return text.replace("|", "\\|").replace("\n", " ")


def write_report(out: Path) -> int:
    result_path = out / "flow-result.json"
    if not result_path.exists():
        print("[FAIL] 没有 flow-result.json：%s" % result_path)
        return 2
    result = json.loads(result_path.read_text(encoding="utf-8"))
    checks = result.get("checks") or []
    failed = [item for item in checks if not item.get("pass")]
    lines: list[str] = []
    lines.append("# P2-3 真实应用流程 PASS/FAIL（本机假厂商）")
    lines.append("")
    lines.append("> 本机假厂商（本地 OpenAI 兼容端点）+ 真实后端 / 真实前端 / Edge CDP 真实操作；")
    lines.append("> **不是真实模型、真实厂商或联网验证**；不使用真实 API Key，不写真实用户数据目录。")
    lines.append("")
    facts = result.get("facts") or {}
    lines.append("- 运行标签：%s" % result.get("label"))
    lines.append("- 开始 / 结束：%s / %s" % (result.get("startedAt"), result.get("finishedAt")))
    lines.append("- 总体结果：**%s**（%d 项检查，失败 %d）" % (
        "PASS" if result.get("ok") else "FAIL", len(checks), len(failed)))
    lines.append("- 板面：%s；主问题组：%s；成果卡：%s；失败轮：%s；重试轮：%s；续作重试组：%s" % (
        facts.get("boardId"), facts.get("mainQuestionGroupId"), facts.get("m4ReplyCardId"),
        facts.get("r1FailedTurnId"), facts.get("r1RetriedTurnId"), facts.get("r2QuestionGroupId")))
    if result.get("fatal"):
        lines.append("")
        lines.append("**fatal**：")
        lines.append("")
        lines.append("    " + str(result["fatal"]).replace("\n", "\n    ")[:4000])
    lines.append("")
    lines.append("| # | 检查 | 期望 | 实测 | 结果 |")
    lines.append("|---|---|---|---|---|")
    for index, item in enumerate(checks, 1):
        lines.append("| %d | %s | %s | %s | %s |" % (
            index, _fmt(item.get("title")), _fmt(item.get("expected")),
            _fmt(item.get("actual"))[:900], "PASS" if item.get("pass") else "**FAIL**"))
    lines.append("")

    network = result.get("network") or []
    state_reads = [
        item for item in network
        if item.get("method") == "GET" and "/state" in str(item.get("url", ""))
    ]
    lines.append("## 板面 /state 读取（请求开始与响应完成分开记录）")
    lines.append("")
    lines.append("| 请求开始(ms) | 响应完成(ms) | HTTP | seq | reply 卡数 |")
    lines.append("|---|---|---|---|---|")
    for item in state_reads[-30:]:
        body = item.get("responseBody") if isinstance(item.get("responseBody"), dict) else {}
        cards = (body.get("state") or {}).get("cards") or []
        replies = [card for card in cards if card.get("kind") == "reply"]
        lines.append("| %s | %s | %s | %s | %s |" % (
            item.get("startedAt"), item.get("finishedAt"), item.get("status"),
            body.get("seq"), len(replies)))
    lines.append("")

    key_posts = [
        item for item in network
        if item.get("method") == "POST" and any(
            key in str(item.get("url", "")) for key in ("/api/turns", "/answers", "/continuation"))
    ]
    lines.append("## 关键 POST（一次点击是否只启动一次）")
    lines.append("")
    lines.append("| 请求开始(ms) | URL | HTTP | postData |")
    lines.append("|---|---|---|---|")
    for item in key_posts:
        lines.append("| %s | %s | %s | %s |" % (
            item.get("startedAt"), _fmt(item.get("url")), item.get("status"),
            _fmt(item.get("postData"))[:600]))
    lines.append("")

    events = result.get("events") or []
    lines.append("## SSE 事件（关键类型）")
    lines.append("")
    lines.append("| 收到(ms) | 类型 | 摘要 |")
    lines.append("|---|---|---|")
    for item in events:
        if item.get("type") in ("TURN_START", "TURN_END", "QUESTIONS_CHANGED",
                                "INTERACTIVE_INTENTS_CHANGED", "NAVIGATION", "RESYNC"):
            data = item.get("data") or {}
            summary = {key: data.get(key) for key in (
                "turn_id", "status", "reason", "actions", "delivery", "board_version",
                "cards_changed", "board_id") if data.get(key) is not None}
            lines.append("| %s | %s | %s |" % (item.get("at"), item.get("type"), _fmt(summary)[:400]))
    lines.append("")
    shots = result.get("screenshots") or []
    lines.append("## 截图")
    lines.append("")
    for shot in shots:
        lines.append("- " + str(shot))
    lines.append("")
    (out / "PASS-FAIL.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("[PASS] 报告已写入 %s" % (out / "PASS-FAIL.md"))
    return 0 if result.get("ok") else 1


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    return write_report(Path(sys.argv[1]))


if __name__ == "__main__":
    raise SystemExit(main())
