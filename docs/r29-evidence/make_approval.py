# -*- coding: utf-8 -*-
"""创建一次真实的 topic_switch 待审批（假厂商，但走真实后端链路）。"""
import json
import time
import urllib.request

API = "http://127.0.0.1:8755"
FAKE = "http://127.0.0.1:8796"


def call(base, method, path, body=None, timeout=60):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:800]


def stable_script(steps):
    """设置脚本并等任何迟到的模型 ping 先过去（ping 会吃掉一步脚本）。"""
    for _ in range(10):
        call(FAKE, "POST", "/__reset", {})
        call(FAKE, "POST", "/__script", {"steps": steps,
                                         "default": {"text": "（假厂商默认回复）"}})
        time.sleep(0.8)
        log = call(FAKE, "GET", "/__log")[1].get("requests", [])
        if not log:
            return True
    return False


def main() -> int:
    facts = json.load(open("docs/r29-evidence/seed-facts.json", encoding="utf-8"))
    st, runtime = call(API, "GET", "/api/runtime/state")
    current = (runtime.get("anchor") or {}).get("topic_id")
    target = facts["topics"]["A"]["id"] if current == facts["topics"]["B"]["id"] else facts["topics"]["B"]["id"]
    target_name = "R29 验收话题甲" if target == facts["topics"]["A"]["id"] else "R29 验收话题乙"
    # 先确保历史遗留 pending 被清理（重启后中断的审批不会恢复等待）
    st, pending = call(API, "GET", "/api/approvals/pending")
    for item in pending.get("approvals") or []:
        call(API, "POST", "/api/approvals/%s/decide" % item["approval_id"], {"decision": "reject"})
    ok = stable_script([
        {"tool": "switch_topic",
         "args": {"topic_id": target, "reason": "验收：切换到" + target_name, "intent": "suggestion"},
         "text": "好的，我来切换话题。"},
        {"text": "已切换到话题乙，这是本轮回答。"},
    ])
    st, turn = call(API, "POST", "/api/turns",
                    {"message": "请把讨论切换到话题乙，我需要对照另一块板。"})
    turn_id = turn.get("turn_id")
    approval = None
    for _ in range(25):
        time.sleep(0.6)
        st, pending = call(API, "GET", "/api/approvals/pending")
        items = pending.get("approvals") or []
        if items:
            approval = items[0]
            break
    print(json.dumps({"stable": ok, "turnId": turn_id,
                      "approval": approval}, ensure_ascii=False)[:3000])
    return 0 if approval else 1


if __name__ == "__main__":
    raise SystemExit(main())