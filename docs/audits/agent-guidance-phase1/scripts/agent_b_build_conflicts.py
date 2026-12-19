"""Agent B: render independently authored document/code findings to JSONL (stdlib only, no network).
Reads _work/b/conflicts.json, validates refs and rule IDs against inventory/rules.jsonl, writes inventory/conflicts.jsonl and renders the per-finding report section from _work/b/report-preamble.md + report-closing.md + findings/document-code-conflicts.md.
Does not modify source/docs; does not run tests/build/services. Intended baseline frozen HEAD below.
Usage: python docs/audits/agent-guidance-phase1/scripts/agent_b_build_conflicts.py [--repo <checkout>]
"""
import argparse, json, re, subprocess
import sys
from pathlib import Path
EXPECTED = "7ca389f0506fe84f60d8b94fe630a7404df64c25"
p = argparse.ArgumentParser()
p.add_argument("--repo", default=str(Path(__file__).resolve().parents[5]))
p.add_argument("--check-head", action="store_true", help="require HEAD == frozen baseline")
a = p.parse_args()
repo = Path(a.repo).resolve()
if a.check_head:
    try:
        head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, stderr=subprocess.PIPE).strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit("cannot verify git HEAD: " + str(exc)) from exc
    if head != EXPECTED: raise SystemExit("unexpected HEAD: " + head)
audit = repo / "docs" / "audits" / "agent-guidance-phase1"
raw = json.loads((audit / "_work" / "b" / "conflicts.json").read_text(encoding="utf-8"))
rule_ids = {json.loads(line)["rule_id"] for line in (audit / "inventory" / "rules.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()}
order = ["ref","rule_id","rule_ids","rule_id_status","unmatched_issue_note","baseline","branch","as_of","review_scope","theme","title","kind","severity","confidence","doc_evidence","code_evidence","history","assessment","recommendation","limitations"]
assert isinstance(raw, list) and len({x["ref"] for x in raw}) == len(raw), "duplicate ref"

def clean_str(value, fallback=""):
    if isinstance(value, str):
        value = value.strip()
        if value.lower() in ("undefined", "null", "nan"): return fallback
        return value or fallback
    if value is None: return fallback
    return str(value)

def evidence(items):
    # Preserve only defined, non-empty scalar values; no "undefined"/null placeholders leak.
    if not isinstance(items, list): return []
    result = []
    for it in items:
        if not isinstance(it, dict): continue
        row = {}
        for key, value in it.items():
            if value is None or isinstance(value, (list, dict, bool)): continue
            text = clean_str(value)
            if text: row[str(key)] = text
        if row: result.append(row)
    return result

def inline_code(text):
    return "`" + text.replace("`", "\\`") + "`"

def sentence(text):
    text = clean_str(text, "未记录")
    return text if text.endswith(("。", "；", ".", "!", "！", "?", "？")) else text + "。"

def main():
    out_rows = []
    missing_refs = []
    for original in raw:
        x = dict(original)
        assert x["baseline"] == EXPECTED and x["as_of"] == "2026-12-19"
        assert x["review_scope"] == "static_read_only_agent_b"
        assert set(x["rule_ids"]) <= rule_ids and x["rule_id"] in rule_ids, x["ref"]
        for field in ("doc_evidence", "code_evidence", "history"):
            cleaned = evidence(x.get(field))
            # Omit optional evidence containers entirely when empty (no [] placeholders).
            if cleaned: x[field] = cleaned
            else:
                x.pop(field, None)
                missing_refs.append(x["ref"] + ":" + field)
        for field in order:
            if isinstance(x.get(field), str): x[field] = clean_str(x[field])
        out_rows.append({k: x[k] for k in order if k in x})
    out = audit / "inventory" / "conflicts.jsonl"
    text = "".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n" for x in out_rows)
    if re.search(r"\bundefined\b", text, re.IGNORECASE):
        raise SystemExit("undefined leaked into JSONL")
    assert all("rule_id" in x and "rule_ids" in x for x in out_rows)
    report = []
    for x in out_rows:
        report.append("### " + x["ref"] + " · " + x["title"])
        report.append("- **Rule IDs**：" + "、".join(x["rule_ids"]) + "；主映射 " + x["rule_id"] + "；性质 " + inline_code(x["kind"]) + "；风险 " + x["severity"] + "；置信度 " + x["confidence"] + "。")
        for field, label in (("doc_evidence", "文本证据"), ("code_evidence", "代码/路径证据")):
            if x.get(field):
                parts = []
                for it in x[field]:
                    title = "; ".join(k + "=" + v for k, v in it.items() if k not in ("path", "lines", "fact", "claim"))
                    parts.append("；".join(o for o in (it.get("path"), it.get("lines"), it.get("fact") or it.get("claim") or title) if o))
                report.append("- **" + label + "**：" + sentence("；".join(parts)))
            else:
                report.append("- **" + label + "**：未记录该项；不补造证据。")
        if x.get("history"):
            report.append("- **历史**：" + "；".join(" ".join(o for o in (it.get("date"), it.get("commit"), it.get("fact")) if o) for it in x["history"]) + "。")
        for field, label in (("assessment", "判断与边界"), ("recommendation", "建议（只读审查，不实施）"), ("limitations", "限制")):
            report.append("- **" + label + "**：" + sentence(x.get(field)))
        report.append("")
    body = "\n".join(report)
    if re.search(r"\bundefined\b", body, re.IGNORECASE):
        raise SystemExit("undefined leaked into report")
    narrative = (audit / "_work" / "b" / "report-preamble.md").read_text(encoding="utf-8").rstrip("\n")
    closing = (audit / "_work" / "b" / "report-closing.md").read_text(encoding="utf-8").strip()
    mark = "## 2. 逐项证据与判断（19条；机器可读见 inventory/conflicts.jsonl）"
    full = narrative + "\n\n" + mark + "\n\n" + body.rstrip("\n") + "\n\n" + closing + "\n"
    if re.search(r"\bundefined\b", full, re.IGNORECASE): raise SystemExit("undefined leaked into report")
    dest = audit / "findings" / "document-code-conflicts.md"
    dest.write_text(full, encoding="utf-8", newline="\n")
    if any(not v for v in (x.get("assessment"), x.get("title"), x.get("recommendation"))): raise SystemExit("required narrative missing")
    out.write_text(text, encoding="utf-8", newline="\n")
    print(json.dumps({"refs":len(out_rows),"linked_rule_ids":sorted({r for x in out_rows for r in x["rule_ids"]}),"optional_evidence_omitted":missing_refs,"report":str(dest),"out":str(out)},ensure_ascii=False))

if __name__ == "__main__": sys.exit(main())
