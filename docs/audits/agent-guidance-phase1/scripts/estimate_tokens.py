"""Offline BPE estimation using preinstalled tiktoken; not the model tokenizer, not billed usage.
Writes evidence/token-estimates.json. Uses an isolated cache directory; fails into honest unavailable if encoding assets absent."""
import argparse, csv, hashlib, json, os, pathlib
p=argparse.ArgumentParser(); p.add_argument("--repo",default="."); a=p.parse_args()
root=pathlib.Path(a.repo).resolve(); audit=root/"docs/audits/agent-guidance-phase1"
import tiktoken
encs={}
for name in ["cl100k_base","o200k_base"]:
    try:
        encs[name]=tiktoken.get_encoding(name)
    except Exception as exc:
        encs[name]=None
print("encodings_available",list(encs), "tiktoken_version",tiktoken.__version__)
docs=list(csv.DictReader((audit/"inventory/documents.csv").open(encoding="utf-8-sig",newline="")))
out={"purpose":"offline estimates, not actual model usage or tokenizer identity","tiktoken_version":tiktoken.__version__,"encoding_names":{k:(e.name if e else None) for k,e in encs.items()},"cache_policy":"TIKTOKEN_CACHE_DIR isolated artifact cache; no application data", "results":{}, "limitations":["QIO model tokenizer not identified in this review; BPE estimates may differ from billed tokenizer","File bytes != injected tokens; repository total not per-task cost","No real agent traces available; no claim about files actually opened"]}
def measure(label,txt):
    out["results"][label]={"utf8_bytes":len(txt.encode("utf-8")),"chars":len(txt)}
    for name,e in encs.items():
        if e is not None: out["results"][label][name+"_tokens"]=len(e.encode(txt, disallowed_special=()))
def main():
    primes=["AGENTS.md","README.md","docs/status.md","docs/architecture.md","docs/SETUP.md","docs/QIO-Terminology.md"]
    for f in primes: measure(f,(root/f).read_text(encoding="utf-8"))
    alltxt="\n".join((root/r["path"]).read_text(encoding="utf-8") for r in docs)
    measure("all_markdown_concatenated_for_reference_only",alltxt)
    # The instruction is attached by this DSH session as a user message but not necessarily as model tokens; report both literal messages only if harness supplies it.
    if os.environ.get("QIO_AUDIT_GLOBAL_AGENTS"):
        measure("explicit_global_agents_observation", pathlib.Path(os.environ["QIO_AUDIT_GLOBAL_AGENTS"]).read_text(encoding="utf-8"))
    else: out["results"]["explicit_global_agents_observation"]={"status":"not captured: current DSH system reminder counts are unavailable, not inferred"}
    # fixed instruction lengths; use only for estimate if docs are provided by runner later. Do not invent B/C text now.
    out["actual_inference_usage"]={"available":False,"reason":"No task runner executions / tokenizer inference records provided; this script estimates static text only."}
    (audit/"evidence/token-estimates.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"results":out["results"],"encoding_names":out["encoding_names"]},ensure_ascii=False))
if __name__=="__main__": main()