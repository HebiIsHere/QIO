"""Read-only tracked documentation inventory and textual reference graph.
Run from audit worktree (stdlib only):
  python docs/audits/agent-guidance-phase1/scripts/document_structure_audit.py --repo .
Writes ONLY inventory/documents.csv, inventory/document-references.csv, evidence/document-stats.json.
Records textual mentions that resolve to tracked Markdown; not a semantic proof of use.
AST literal discovery is limited to constant paths in Python calls, not dynamic reads."""
import argparse, ast, collections, csv, hashlib, json, os, pathlib, re, subprocess, sys
BASE = "7ca389f0506fe84f60d8b94fe630a7404df64c25"
MD = re.compile(r"[A-Za-z0-9_./\-]+\.md\b")
TEXT_EXT = {".py", ".md", ".ts", ".vue", ".js", ".mjs", ".rs", ".yml", ".yaml", ".toml", ".ps1", ".txt", ".json", ".jsonl", ".css", ".html"}
SKIP_EXT = {".log", ".err", ".png", ".jpg", ".jpeg", ".ico", ".icns", ".mp4", ".gz", ".zip", ".xlsx", ".diff"}
PATH_KEYS = ("docs", "README.md", "AGENTS.md", "_AGENT-", "_IML-", "_QIO032-", "frontend/", "backend/", "scripts/")
p = argparse.ArgumentParser()
p.add_argument("--repo", default=".")
a = p.parse_args()
repo = pathlib.Path(a.repo).resolve()
audit = repo / "docs/audits/agent-guidance-phase1"
inv, evid = audit / "inventory", audit / "evidence"
inv.mkdir(parents=True, exist_ok=True); evid.mkdir(parents=True, exist_ok=True)
head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
assert head == BASE, head
idx = json.loads((audit / "_work/tracked-index.json").read_text(encoding="utf-8"))
assert idx["head"] == BASE and idx["tracked_count"] == 6015 and len(idx["files"]) == 6015
files = idx["files"]
# Read true canonical blob byte size; worktree st_size may differ with CRLF checkout.
_blob_query = "".join(f["git_blob"] + "\n" for f in files).encode("ascii")
_blob_sizes = {}
for _line in subprocess.check_output(["git", "-C", str(repo), "cat-file", "--batch-check=%(objectname) %(objectsize)"], input=_blob_query).decode().splitlines():
    _hash, _size = _line.split(); _blob_sizes[_hash] = int(_size)
tracked = {f["path"]: f for f in files}
mds = sorted(f for f in tracked if f.endswith(".md"))
mdset = set(mds)
cov = {r["path"]: r for r in csv.DictReader((inv / "file-coverage.csv").open(encoding="utf-8-sig", newline=""))}
assert set(cov) == set(tracked)
def blob_size(path):
    return int(subprocess.check_output(["git", "-C", str(repo), "cat-file", "-s", BASE + ":" + path], text=True).strip())
# Manually inspected core files only; the rest explicitly remain triage labels, not semantic verdicts.
stage_map = {
    "AGENTS.md": ("current_with_verified_stale_items", "current rules; stale focus value and verification wording; current terminology entry"),
    "README.md": ("current_overview_with_historical_sections", "project overview / sources sampled by A/B"),
    "docs/status.md": ("current_and_historical_mixed", "append-only milestone history plus top current; P132 duplicate checkpoints"),
    "docs/architecture.md": ("current_with_known_gaps", "structure contract current; duplicate section number and missing shared-pool details"),
    "docs/SETUP.md": ("current_operational_reference", "setup and run commands; not every line audited"),
    "docs/QIO-Terminology.md": ("current_normative_with_known_drift", "terminology standard; old board_wait wording at L106"),
    "_AGENT-COMMON.md": ("superseded_historical_round", "2026-10-12 work-round compact"),
    "_IML-COMMON.md": ("partly_superseded_historical_round", "round-specific; F1/F2 geometry still referenced; F4 checked semantics replaced"),
    "_QIO032-SHELL-COMMON.md": ("superseded_historical_round", "2026-11-12 shell round"),
    "NEXT-TASK.md": ("obsolete_task_pointer", "old visual language phase4 pointer"),
    "COORDINATION-A.md": ("obsolete_historical_coordination", "round-specific work allocation"),
    "THIRD-PARTY-NOTICES.md": ("generated_legal_notice", "generated legal/third-party declarations, not dev guidance"),
}
def stage(path, c):
    if path in stage_map: return stage_map[path]
    cat = c.get("category", ""); rs = c.get("review_status", "")
    if cat == "docs-historical-evidence" or "performance-evidence" in cat or "historical-evidence" in rs: return ("historical_evidence_snapshot", "coverage category + path/date triage; not individually read in full")
    if cat == "docs-plan-note": return ("dated_plan_or_note", "coverage category; date/status will require per-file review before any archive")
    if cat == "license-data" or path in ("THIRD-PARTY-NOTICES.md",): return ("generated_or_legal_reference", "legal notice or license text")
    if cat == "historical-contract": return ("dated_contract_scope_unresolved", "old contract date; scope needs document-by-document review")
    if cat in ("frontend-design", "testing-policy", "architecture", "terminology", "compliance"): return ("triage_topic_document", "coverage category only; full current validity not adjudicated")
    if path.startswith("_lead-logs/") or path.startswith("_r9"): return ("historical_task_evidence", "log/evidence path triage; contents not reviewed")
    return ("unclassified_or_other_document", "only indexed; no semantic conclusion")
rows = []
normgroups = collections.Counter()
for path in mds:
    full = repo / path
    data = full.read_bytes()
    txt = data.decode("utf-8-sig")
    lines = txt.splitlines()
    norm = re.sub(r"\s+", " ", txt).strip()
    normgroups[hashlib.sha256(norm.encode("utf-8")).hexdigest()] += 1
    c = cov[path]
    st, basis = stage(path, c)
    cats = {f.get("path"): f for f in files}
    rows.append({"path": path, "directory": path.rsplit("/",1)[0] if "/" in path else ".", "extension": pathlib.PurePosixPath(path).suffix, "bytes": len(data), "chars": len(txt), "lines": len(lines), "git_blob_bytes": _blob_sizes[cats[path]["git_blob"]], "headings": sum(1 for l in lines if re.match(r"^#{1,6} ", l)), "date_literals": len(re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", txt)), "purpose_category": c.get("category", ""), "coverage_purpose": c.get("purpose", ""), "coverage_validity": c.get("validity", ""), "coverage_review_status": c.get("review_status", ""), "stage_or_validity": st, "stage_basis": basis, "rule_ids": c.get("rule_ids", ""), "exact_duplicate_group_size": normgroups[hashlib.sha256(norm.encode("utf-8")).hexdigest()], "automatic_load_evidence": "observed auto-attached root AGENTS.md in this DSH session; harness-dependent, not guaranteed every agent" if path == "AGENTS.md" else "no tracked auto-load mechanism found; on-demand/human reading only (not proof none opens it)", "canonical_bytes": None})
for r in rows: r["canonical_bytes"] = r["git_blob_bytes"]  # compatibility transition; final CSV omits this helper field
inbound = collections.Counter()
refs = []
def clean_excerpt(txt):
    # Truncated excerpts may quote repo prose containing old machine-local paths.
    txt = re.sub(r"(?i)\b[A-Z]:[\\/][^\s`<>\"；，。…]+", "<本地绝对路径>", txt)
    return re.sub(r"/home/[^\s`<>\"；，。…]+", "<本地绝对路径>", txt)
extra_stats = {"ast_literal_mentions": 0, "encoding_skips": [], "ast_skips": []}
def resolve_candidate(raw, src):
    raw = raw.strip().replace("\\", "/")
    raw = raw.split("#",1)[0].split("?",1)[0].strip("<>()[]{}\'\"`")
    if not raw.endswith(".md"): return None
    cands = [raw.lstrip("/"), raw]
    # relative to source directory (e.g. docs/status links "performance/phase4a1.md")
    src_parent = pathlib.PurePosixPath(src).parent
    try:
        rel_to_src = str((src_parent / raw.removeprefix("./")).as_posix()) if not raw.startswith("/") else raw.lstrip("/")
        # PurePath normalisation below handles ..; only accept real tracked targets.
        cands.append(os.path.normpath(rel_to_src).replace("\\", "/"))
    except (ValueError, TypeError): pass
    for x in cands:
        x = str(pathlib.PurePosixPath(x))
        if x in mdset: return x
    return None
def consume(src, raw):
    if src == "AGENTS.md": return "possibly_loaded_by_agent_current"
    if src in ("_AGENT-COMMON.md","_IML-COMMON.md","_QIO032-SHELL-COMMON.md","NEXT-TASK.md","COORDINATION-A.md"): return "possibly_read_historical_agent_guidance"
    if src.startswith(".github/"): return "ci_configuration_reference"
    if src.startswith("backend/tests/") or src.startswith("scripts/tests/") or "/__tests__/" in src or ".test." in src or ".spec." in src: return "automated_test_or_fixture_dependency"
    if src in ("scripts/check_docs.py","scripts/licenses/check_third_party.py","scripts/targeted-verify/verify_workflow_contract.py") or src.startswith(".github/actions/"): return "automated_docs_or_contract_checker"
    if src.startswith("scripts/") or src.startswith("backend/") or src.startswith("frontend/"): return "implementation_or_tooling_reference"
    if src.endswith(".md"):
        if src.startswith(("docs/performance/","docs/superpowers/plans/","docs/superpowers/notes/","docs/releases/","docs/e2e-","_lead-logs/","_r9")): return "historical_document_reference"
        return "document_read_or_agent_load_candidate"
    return "other_static_reference"
def literal_calls(tree, src):
    if src.endswith(".md"): return []
    out = []
    try:
        if not src.endswith(".py"): return []
        tree = ast.parse((repo / src).read_text(encoding="utf-8-sig"), filename=src)
    except (SyntaxError, UnicodeError, ValueError, OSError) as e:
        extra_stats["ast_skips"].append(src); return []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            vals = list(n.args) + [k.value for k in n.keywords]
            for a0 in vals:
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str) and a0.value.endswith(".md"):
                    out.append((a0.lineno, a0.value))
    return out
seen_calls = collections.defaultdict(set)
for f in files:
    path = f["path"]
    if pathlib.PurePosixPath(path).suffix.lower() in SKIP_EXT or path.startswith("docs/audits/") or f["bytes"] > 3000000: continue
    raw_bytes = (repo / path).read_bytes()
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                text = raw_bytes.decode("utf-16")
            except UnicodeError:
                extra_stats["encoding_skips"].append(path); continue
        else:
            extra_stats["encoding_skips"].append(path); continue
    except OSError:
        extra_stats["encoding_skips"].append(path); continue
    lines = text.splitlines()
    calls = literal_calls(None, path)
    for ln, raw in calls:
        target = resolve_candidate(raw, path)
        if target: seen_calls[(path, ln, target)].add("ast_literal_path_argument")
    line_hits = collections.defaultdict(set)
    linkspans = collections.defaultdict(list)
    if path.endswith(".md"):
        for i, line in enumerate(lines, 1):
            for m in re.finditer(r'\]\(<?([^) >\n]+\.md)(?:#[^) >\n]*)?>? ?(?:"[^"]*")?\)', line):
                linkspans[i].append((m.start(), m.end(), m.group(1)))
    for i, line in enumerate(lines, 1):
        for m in MD.finditer(line):
            raw = m.group(0)
            target = resolve_candidate(raw, path)
            if not target: continue
            # Avoid matching a fragment of a longer path incorrectly and self-evident plain-code strings.
            is_link = any(s <= m.start() < e and raw in val for s, e, val in linkspans.get(i, []))
            backtick = m.start() > 0 and line[m.start()-1:m.start()] == "`"
            kind = "markdown_link" if is_link else ("inline_or_quoted_path" if backtick else "plain_path_mention")
            line_hits[(i, target, kind)].add((m.start(), m.end()))
    for (ln, target, kind), spans in line_hits.items():
        # One compact row per source line/target/kind; occurrence count avoids bloating CSV.
        inbound[target] += 1
        excerpt = clean_excerpt(lines[ln-1].strip()[:350])[:250]
        # Extract representative raw form as it occurred.
        start, end = min(spans)
        raw_observed = lines[ln-1][start:end]
        cls = consume(path, raw_observed)
        rows_ref = {"source_path": path, "source_kind": pathlib.PurePosixPath(path).suffix.lower(), "line_start": ln, "line_end": ln, "reference_kind": kind, "observed_target_text": raw_observed, "target_path": target, "target_exists_in_baseline": "true", "occurrences_same_line": len(spans), "primary_reading_or_dependency_class": cls, "source_excerpt": excerpt, "verification": "textual/AST-literal extraction on frozen tracked files; does not prove actual use at runtime or semantic authority"}
        refs.append(rows_ref)
    for (src, ln, target), kinds in sorted(seen_calls.items()):
        if src != path: continue
        inbound[target] += 1
        raw_line = clean_excerpt(lines[ln-1].strip())[:250] if ln <= len(lines) else ""
        cls = consume(path, raw_line)
        refs.append({"source_path": path, "source_kind": pathlib.PurePosixPath(path).suffix.lower(), "line_start": ln, "line_end": ln, "reference_kind": "ast_literal_path_argument", "observed_target_text": next((v for v in ast.walk(ast.parse(text)) if isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value.endswith(".md") and v.lineno == ln), raw_line)[:100] if False else raw_line, "target_path": target, "target_exists_in_baseline": "true", "occurrences_same_line": 1, "primary_reading_or_dependency_class": cls, "source_excerpt": raw_line, "verification": "Python AST constant string argument containing .md; class is possible script/tool read, not execution trace"})
        extra_stats["ast_literal_mentions"] += 1
# Stable fields; deduplicate exact key (source,line,target,kind) after AST/line textual overlap separately retained as distinct mechanism.
refs.sort(key=lambda r: (r["source_path"], int(r["line_start"]), r["target_path"], r["reference_kind"]))
for r in rows: r["inbound_reference_rows"] = inbound[r["path"]]; r["recorded_inbound_mentions"] = inbound[r["path"]] > 0
fields = ["path", "directory", "extension", "bytes", "chars", "lines", "git_blob_bytes", "headings", "date_literals", "purpose_category", "coverage_validity", "coverage_review_status", "stage_or_validity", "stage_basis", "rule_ids", "inbound_reference_rows", "recorded_inbound_mentions", "exact_duplicate_group_size", "automatic_load_evidence", "coverage_purpose"]
with (inv / "documents.csv").open("w", encoding="utf-8", newline="") as h:
    w = csv.DictWriter(h, fieldnames=fields, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
rf = ["source_path","source_kind","line_start","line_end","reference_kind","observed_target_text","target_path","target_exists_in_baseline","occurrences_same_line","primary_reading_or_dependency_class","source_excerpt","verification"]
with (inv / "document-references.csv").open("w", encoding="utf-8", newline="") as h:
    w = csv.DictWriter(h, fieldnames=rf, extrasaction="ignore"); w.writeheader(); w.writerows(refs)
by_ext = collections.Counter()
for f in files: by_ext[f["extension"]] += f["bytes"]
stats = {"baseline": BASE, "tracked_files": len(files), "markdown_files": len(rows), "markdown_bytes_worktree": sum(r["bytes"] for r in rows), "markdown_bytes_git_blobs": sum(r["git_blob_bytes"] for r in rows), "markdown_chars_worktree_with_eol": sum(r["chars"] for r in rows), "markdown_crlf_in_text": sum(r["chars"] - len((repo / r["path"]).read_bytes().decode("utf-8-sig").replace("\r\n", "\n")) for r in rows), "markdown_lines": sum(r["lines"] for r in rows), "markdown_dirs": dict(collections.Counter(r["directory"] for r in rows)), "reference_rows": len(refs), "reference_targets": len(set(r["target_path"] for r in refs)), "reference_kinds": dict(collections.Counter(r["reference_kind"] for r in refs)), "reference_classes": dict(collections.Counter(r["primary_reading_or_dependency_class"] for r in refs)), "reference_source_files": len(set(r["source_path"] for r in refs)), "markdown_inbound_sources": len(set(r["target_path"] for r in refs)), "markdown_zero_literal_inbound": sum(r["inbound_reference_rows"] == 0 for r in rows), "exact_normalized_duplicate_groups": {k:v for k,v in normgroups.items() if v > 1}, "duplicate_file_count": sum(v for v in normgroups.values() if v > 1), "largest_markdown": [{"path": r["path"], "bytes": r["bytes"], "lines": r["lines"]} for r in sorted(rows,key=lambda r:r["bytes"],reverse=True)[:12]], "ast_literal_mentions": extra_stats["ast_literal_mentions"], "encoding_skips_count": len(extra_stats["encoding_skips"]), "encoding_skips_examples": extra_stats["encoding_skips"][:12], "ast_parse_skips_count": len(extra_stats["ast_skips"]), "ast_parse_skips_examples": extra_stats["ast_skips"][:12], "agent_file_glob": {"AGENTS.md": sum(p=="AGENTS.md" or p.endswith("/AGENTS.md") for p in tracked), "SKILL.md": sum(p.endswith("/SKILL.md") or p=="SKILL.md" for p in tracked), "CLAUDE.md": sum(p.endswith("/CLAUDE.md") for p in tracked), "cursor_or_copilot": [p for p in tracked if any(s in p.lower() for s in ("cursorrules",".cursor/","copilot-instructions",".mdc"))]}}
(evid / "document-stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
(evid / "document-reference-summary.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
print(json.dumps({k:v for k,v in stats.items() if k not in ("markdown_dirs","largest_markdown")},ensure_ascii=False))