"""Summarize references to the main living docs; pure read of audit CSV."""
import collections, csv, json, pathlib, sys
base = pathlib.Path(__file__).resolve().parent.parent
rr = list(csv.DictReader((base/"inventory/document-references.csv").open(encoding="utf-8-sig", newline="")))
focus = sys.argv[1:] or ["docs/status.md","AGENTS.md","docs/architecture.md","docs/QIO-Terminology.md","README.md","docs/SETUP.md"]
g = [r for r in rr if r["target_path"] in focus]
print("target counts", collections.Counter(r["target_path"] for r in g))
for r in g:
    if r["primary_reading_or_dependency_class"] in ("automated_docs_or_contract_checker","automated_test_or_fixture_dependency","possibly_loaded_by_agent_current","possibly_read_historical_agent_guidance","implementation_or_tooling_reference"):
        print(r["target_path"], r["source_path"], r["line_start"], r["primary_reading_or_dependency_class"], r["source_excerpt"][:200])
docs = list(csv.DictReader((base/"inventory/documents.csv").open(encoding="utf-8-sig", newline="")))
for f in focus:
    d = next((x for x in docs if x["path"] == f), None)
    if d: print("MEASURED", d["path"], d["bytes"], d["chars"], d["lines"], d["stage_or_validity"], d["inbound_reference_rows"])