"""Read-only local link checker for THIS audit directory Markdown, not repository production docs."""
import os, pathlib,re,sys,json
a=pathlib.Path(__file__).resolve().parent.parent; bad=[]; total=0; files=[]
for p in sorted(a.rglob("*.md")):
    if "_work" in p.parts or "audits" not in p.parts: continue
    # Only this audit directory; nested _work excluded.
    files.append(p)
for p in files:
    txt=p.read_text(encoding="utf-8")
    for m in re.finditer(r"\]\(([^\n)]+)\)",txt):
        total+=1; target=m.group(1).strip().strip("<>").split("#",1)[0].strip()
        if not target or target.startswith(("http://","https://","mailto:")): continue
        if not (p.parent/target.replace("/",os.sep)).exists():
            bad.append({"source":p.relative_to(a).as_posix(),"target":m.group(1)[:250]})
print("files scanned",len(files),"markdown local refs",total,"missing",len(bad))
for x in bad[:65]: print(x["source"],"->",x["target"])
sys.exit(1 if bad else 0)