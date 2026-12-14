"""QIO 第一阶段，独立复测工具。用项目 Python 环境从仓库外运行。
python QIO_Phase1_Probe.py /path/to/QIO > before.json
python QIO_Phase1_Probe.py /path/to/QIO --compare before.json > after.json
默认后端 10/100/500/1000 个话题。仅创建临时数据库，不修改仓库或读取私人对话。
比较退出码 2 表示样本结果有差异，3 表示运行条件不同。前端只报告源文件线索。
"""
import argparse
import hashlib
import json
import logging
import re
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

sys.dont_write_bytecode = True
p = argparse.ArgumentParser(description=__doc__)
p.add_argument("repo", type=Path)
p.add_argument("--sizes", nargs="+", type=int, default=[10, 100, 500, 1000])
p.add_argument("--repeat", type=int, default=5)
p.add_argument("--compare", type=Path)
args = p.parse_args()
if args.repeat < 1 or min(args.sizes) < 2:
    p.error("至少两个话题，至少一次计时")
root = args.repo.resolve()
sys.path.insert(0, str(root / "backend" / "src"))
from agent.graph.topics import TopicService
from agent.services.retrieval import Retriever, RetrievalConfig
from agent.services.predict import TopicPredictor
from agent.services.params import CROSS_TOPIC
from agent.selector.base import IndexedDoc
from agent.selector.selector import Selector
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations


def git(*parts):
    try:
        return subprocess.check_output(["git", "-C", str(root), *parts], text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def measure(c, f):
    f()
    queries = []
    c.set_trace_callback(queries.append)
    try:
        reference = f()
    finally:
        c.set_trace_callback(None)
    result = [asdict(item) for item in reference] if isinstance(reference, list) else asdict(reference)
    samples = []
    for _ in range(args.repeat):
        start = time.perf_counter_ns()
        value = f()
        samples.append(round((time.perf_counter_ns() - start) / 1e6, 3))
        if value != reference:
            raise ValueError("相同输入下结果不稳定，需先核对排序或缓存")
    return {"sql": len(queries), "median_ms": statistics.median(samples),
            "samples_ms": samples, "digest": digest(result)}


def populate(c, count, edge=False):
    docs = []
    c.execute("BEGIN")
    for i in range(count):
        t = f"t{i:04d}"
        meta = '{"ended_at":"2026-01-01"}' if edge and i == 2 else '{}'
        c.execute("INSERT INTO nodes(id,type,name,created_at,updated_at,meta) VALUES(?,'topic',?,'1',?,?)",
                  (t, t, str(i//2).zfill(6), meta))
        size = ((0,1,5,6,8,10)[i%6] if edge else 5)
        for j in range(size):
            fid = f"f{i:04d}_{j}"
            stamp = str(j//2 if edge else j).zfill(4)
            closed = None if edge and i%4 == 1 and j == size-1 else "1"
            summary = "" if edge and j%2 else "材料摘要" + fid
            c.execute("INSERT INTO fragments(id,topic_id,created_at,closed_at,summary) VALUES(?,?,?,?,?)",
                      (fid,t,stamp,closed,summary))
            if not closed:
                continue
            for k in range((i+j)%3 if edge else 1):
                key = f"m{fid}_{k}"
                keywords = ["顺丁" if i%2==0 else "材料", f"词{j}", f"词组{k}"]
                c.execute("INSERT INTO memory_index(id,fragment_id,topic_id,keywords,created_at) VALUES(?,?,?,?,?)",
                          (key,fid,t,json.dumps(keywords),stamp))
                docs.append(IndexedDoc(key,"顺丁橡胶 测试",topic_id=t,keywords=keywords))
    c.execute("COMMIT")
    s = Selector()
    s.load(docs)
    return s


def sample(count, edge=False):
    with tempfile.TemporaryDirectory() as tmp, closing(connect(Path(tmp)/"probe.sqlite")) as c:
        logging.disable(logging.WARNING)
        try:
            apply_migrations(c)
        finally:
            logging.disable(logging.NOTSET)
        s = populate(c, count, edge)
        ts = TopicService(c)
        predictor = TopicPredictor(c, None, ts)
        q = "顺丁橡胶"
        current = "t0003"
        out = {"fingerprints": measure(c,ts.list_with_fingerprints),
               "prediction_rules": measure(c,lambda:predictor.predict(q,current_topic_id=current))}
        configs = {"default": (RetrievalConfig(), CROSS_TOPIC, None)}
        if edge:
            for recent in (1,3,7):
                out["recent_"+str(recent)] = measure(c,lambda:ts.list_with_fingerprints(recent_n=recent))
            configs.update({
                "weighted": (RetrievalConfig(affinity_weight=.35),CROSS_TOPIC,None),
                "rewrite": (RetrievalConfig(),replace(CROSS_TOPIC,rewrite_enabled=True),None),
                "expand": (RetrievalConfig(),replace(CROSS_TOPIC,expand_enabled=True),None),
                "explicit": (RetrievalConfig(),replace(CROSS_TOPIC,expand_enabled=True),["t0004"]),
                "both": (RetrievalConfig(affinity_weight=.35),replace(CROSS_TOPIC,expand_enabled=True,rewrite_enabled=True),None),
            })
        for name,(cfg,policy,hints) in configs.items():
            r = Retriever(s,ts,config=cfg,conn=c,cross_topic=policy)
            out[name] = measure(c,lambda:r.search(q,anchor_topic_id=current,top_k=6,topic_hints=hints))
        if edge:
            c.execute("UPDATE memory_index SET keywords='[\"更新\"]' WHERE topic_id='t0004'")
            out["after_edit"] = measure(c,ts.list_with_fingerprints)
            if out["after_edit"]["digest"] == out["fingerprints"]["digest"]:
                raise ValueError("样本更新未反映到话题指纹")
        return out


def frontend():
    src = root / "frontend/src"
    expressions = {
        "components/interactive/BoardCanvas.vue": {
            "group_name_binding": r':group-name\s*=',
            "groups_filter_binding": r':groups\s*=\s*["\x27]groups\.filter',
            "group_lookup_helper": r'function\s+groupNameOf\b',
        },
        "components/interactive/BoardCard.vue": {"group_props": r'^\s*(?:groups|groupName)\??:'},
        "App.vue": {"change_signal": r'QUESTIONS_CHANGED', "length_watch": r'eventList\.value\.length',
                    "refresh": r'questions\.refresh\('},
        "stores/events.ts": {"change_dispatch": r'case\s+["\x27]QUESTIONS_CHANGED', "pending": r'useQuestionsStore\('}
    }
    refs = {}
    for file, searches in expressions.items():
        path = src / file
        if not path.exists():
            refs[file] = "路径已变，需人工复查"
            continue
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        refs[file] = {k:[i for i,line in enumerate(lines,1) if re.search(pattern,line)]
                      for k,pattern in searches.items()}
    return refs


report = {"sha":git("rev-parse","HEAD"), "git_status":git("status","--porcelain","-uno"),
          "environment":{"python":sys.version.split()[0],"sqlite":sqlite3.sqlite_version,
                         "repeat":args.repeat, "sizes":args.sizes,
                         "probe":hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
          "backend":{str(n):sample(n) for n in args.sizes},
          "frontend_source_only":frontend()}
report["backend"]["edges"] = sample(12, True)
code = 0
if args.compare:
    old = json.loads(args.compare.read_text(encoding="utf-8-sig"))
    if report["environment"] != old["environment"]:
        code = 3
        report["comparison"] = "环境、脚本或参数不同，请使用相同条件复测"
    else:
        comparisons = {}
        for size, checks in report["backend"].items():
            for name,new in checks.items():
                prev = old["backend"][size][name]
                same = prev["digest"] == new["digest"]
                if not same:
                    code = 2
                comparisons[f"{size}/{name}"] = {"same_output":same, "sql_before_after":[prev["sql"],new["sql"]],
                    "median_ms_before_after":[prev["median_ms"],new["median_ms"]]}
        report["comparison"] = comparisons
print(json.dumps(report,indent=2,ensure_ascii=False))
sys.exit(code)
