"""Read-only text checks for audit reports: stale stats, local paths, unverified patch marks."""
import pathlib,re,sys
a=pathlib.Path(__file__).resolve().parent.parent
for p in sorted(a.glob("*.md"))+sorted(a.glob("findings/*.md"))+sorted(a.glob("experiment/*.md"))+sorted(a.glob("baseline/*.md"))+sorted(a.glob("evidence/*.md"))+sorted(a.glob("review/*.md")):
    if p.name=="text_quality_check.py": continue
    txt=p.read_text(encoding="utf-8")
    pats={"stale67":"R006[7-9]", "old81":"81\s*(?:个|数据)?行", "badword":"photos\?|质量30\?|仅deploy\?|146\?"}
    for name,pat in pats.items():
        try: m=re.search(pat,txt,re.I)
        except Exception as exc: print("pattern error",name,repr(pat)); continue
        if m: print(p.relative_to(a).as_posix(),name,repr(txt[max(m.start()-45,0):m.end()+60]))
    if len(re.findall(r"(?<!\[)(?<!\w)#+\w+\(",txt)): print(p.relative_to(a).as_posix(),"nonlink maybe")
for p in sorted(a.rglob("*.json*")):
    if "_work" in p.parts: continue
    if p.suffix in (".json",".jsonl"):
        txt=p.read_text(encoding="utf-8")
        if any(x in txt for x in ("D:/q", "D:\\q")): print(p.relative_to(a).as_posix(),"possible local path in JSON")