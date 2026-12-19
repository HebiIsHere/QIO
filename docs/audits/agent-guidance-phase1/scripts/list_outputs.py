"""Print audit deliverables (not _work) sorted by mtime; optional --json."""
import argparse, datetime, json, os, pathlib, sys
p = argparse.ArgumentParser()
p.add_argument("--root", default=str(pathlib.Path(__file__).resolve().parents[1]))
p.add_argument("--all", action="store_true")
p.add_argument("--json", action="store_true")
a = p.parse_args()
root = pathlib.Path(a.root).resolve()
rows = []
for path in root.rglob("*"):
    rel = path.relative_to(root).as_posix()
    if not path.is_file() or (rel.startswith("_work/") and not a.all) or "__pycache__" in rel:
        continue
    st = path.stat()
    rows.append({"path": rel, "bytes": st.st_size, "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S")})
rows.sort(key=lambda r: (r["mtime"], r["path"]), reverse=True)
if a.json:
    print(json.dumps(rows, ensure_ascii=False, indent=2))
else:
    for r in rows: print(str(r["bytes"]).rjust(9), r["mtime"], r["path"])
print(datetime.datetime.now().strftime("TIME %H:%M:%S"), file=sys.stderr)
