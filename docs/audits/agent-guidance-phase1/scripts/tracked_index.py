"""Read-only frozen Git index for the QIO guidance audit (Python stdlib only).
Usage: python tracked_index.py --repo <worktree> --output <json/tsv>
Never walks ignored/untracked paths; binary content is not read."""
import argparse, collections, hashlib, json, os, pathlib, subprocess

def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])

p = argparse.ArgumentParser()
p.add_argument("--repo", default=str(pathlib.Path(__file__).resolve().parents[5]))
p.add_argument("--output", required=True)
a = p.parse_args()
repo = os.path.abspath(a.repo)
head = git(repo, "rev-parse", "HEAD").decode().strip()
raw = git(repo, "ls-files", "--stage", "-z").decode("utf-8").split("\0")
rows = []
for entry in raw:
    if not entry:
        continue
    meta, path = entry.split("\t", 1)
    _, blob, stage = meta.split()
    if stage != "0":
        raise RuntimeError("Index entry is not stage 0: " + entry)
    full = os.path.join(repo, *path.split("/"))
    st = os.lstat(full)
    r = {
        "path": path, "directory": path.rsplit("/",1)[0] if "/" in path else ".",
        "bytes": st.st_size, "git_blob": blob,
        "extension": pathlib.PurePosixPath(path).suffix.lower() or "(none)",
    }
    rows.append(r)
rows.sort(key=lambda row: row["path"])
out = {"head": head, "tracked_count": len(rows), "extensions": dict(collections.Counter(r["extension"] for r in rows)), "files": rows}
pathlib.Path(a.output).parent.mkdir(parents=True, exist_ok=True)
pathlib.Path(a.output).write_text(json.dumps(out, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
print(json.dumps({k:v for k,v in out.items() if k!="files"}, ensure_ascii=False))
