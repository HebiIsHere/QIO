"""Lead-only editorial cleanup of local machine paths in audit reports; not source or evidence alteration."""
import json,pathlib,re,sys
a=pathlib.Path(__file__).resolve().parent.parent
rootprefix=re.escape(str(a.parents[2]).replace("\\","/"))
changed=[]
for p in sorted(a.rglob("*")):
    if not p.is_file() or "_work" in p.parts: continue
    if p.parts[-2] not in ("findings","experiment","evidence","baseline","review","inventory","scripts") and p.name not in ("REPORT.md","README.md","implementation-roadmap.md"): continue
    if p.suffix.lower() not in (".md",".json",".jsonl",".csv",".py",".txt"): continue
    txt=p.read_bytes().decode("utf-8"); old=txt
    # Actual paths emitted by reviewer reports. Relative markdown links from findings => repo root (../../../).
    raw_variants=[str(a.parents[2]),str(a.parents[2]).replace("\\","/"),str(a.parents[2]).replace("/", "\\"),"冻结审查工作树"]
    prefix = "../../../../" if p.parent.name=="findings" else "../../../"
    if p.parent.name in ("findings","review") and p.suffix==".md":
        txt=re.sub(r"<[^>]+>", lambda m: "<"+m.group(0)[1:-1].removeprefix("").replace("/", "../../../../", 0) if False else "<../../../"+m.group(0).removeprefix("<")[:-1]+">",txt)
        txt=re.sub(r"([A-Za-z0-9_./-]+#L[0-9L-]+)",lambda m:"../../../"+m.group(1),txt)
    # Non hyperlink plain text of report/provenance location changes to repository-relative.
    txt=txt.replace("D:\\qio-dev\\qio-agent-guidance-audit\\","").replace("","").replace("冻结审查工作树","冻结审查工作树")
    # For code snippets quoting a literal command-line python exe path, generalize to interpreter 3.12 placeholder not secret.
    txt=txt.replace("C:\\Users\\zxy\\AppData\\Local\\Programs\\Python\\Python312\\python.exe","%LOCALAPPDATA%\\Programs\\Python\\Python312\\python.exe")
    txt=txt.replace("%LOCALAPPDATA%/Programs/Python/Python312/python.exe","%LOCALAPPDATA%/Programs/Python/Python312/python.exe")
    if txt!=old:
        p.write_bytes(txt.encode("utf-8")); changed.append(str(p.relative_to(a)))
print("changed",len(changed),changed[:60])