"""Read-only scan for machine-local paths in deliverables; no secrets involved."""
import pathlib, sys
a=pathlib.Path(__file__).resolve().parent.parent
pats=["D:/qio-dev","D:" + chr(92) + "qio-dev","C:/Users/","C:"+chr(92)+"Users"+chr(92),"/home/zxy"]
hits=[]
for p in a.rglob("*"):
    if not p.is_file() or "_work" in p.parts or p.name=="privacy_scan.py": continue
    if p.suffix not in (".json",".jsonl",".csv",".md",".py",".txt"): continue
    txt=p.read_bytes().decode("utf-8",errors="replace")
    for t in pats:
        i=txt.find(t)
        if i>=0: hits.append((str(p.relative_to(a)),t,txt[max(0,i-70):i+130]))
print("absolute path hits",len(hits))
for x in hits[:80]: print(x[0],x[1],repr(x[2]))
sys.exit(1 if hits else 0)