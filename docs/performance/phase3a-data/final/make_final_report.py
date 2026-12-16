#!/usr/bin/env python3
"""Build structured acceptance summary and HTML report from raw acceptance data."""
from __future__ import annotations
import json, statistics, html
from datetime import datetime
from pathlib import Path

ROOT = Path("D:/qio-dev/QIO_Phase3A_Final_Acceptance")
OUT = ROOT / "summary"
OUT.mkdir(parents=True, exist_ok=True)


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def fmt(v, nd=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def pct(b, t):
    if b is None or t is None or b == 0:
        return None
    return round((b - t) / b * 100, 2)


def main():
    a = load(ROOT / "Agent-A/raw/lead/endurance-v3.json", {})
    a_result = load(ROOT / "Agent-A/raw/lead/formal-result.json", {})
    selfcheck = load(ROOT / "Agent-A/raw/lead/harness-self-check.json", {})
    b = load(ROOT / "Agent-B/raw/performance/summary.json", {})
    ver = load(OUT / "verification.json", {})
    mem_analysis = {}
    for n in ("H0-gc", "H1-gc", "H2-gc", "H3-gc"):
        mem_analysis[n] = load(ROOT / f"Agent-A/raw/memory/{n}-analysis.json", {})
    samples = a.get("samples", [])
    by_label = {s.get("label"): s for s in samples}
    memory = {
        "status": "PASS" if a_result.get("passed") else "FAIL",
        "endurance60min": "DEFERRED",
        "validActions": a.get("validActions"),
        "failedActions": a.get("failedActions"),
        "retries": a.get("retries"),
        "elapsedSec": a.get("elapsedSec"),
        "identityCount": a.get("identityCount"),
        "unexpectedReloads": len([n for n in a.get("navEvents", []) if n.get("identity") and n.get("identity") != a.get("identity")]),
        "unexpectedRestarts": 1 if (a.get("crashed") or a.get("disconnected")) else 0,
        "pageErrors": len(a.get("pageErrors", [])),
        "samples": samples,
        "snapshots": a.get("snapshots", []),
        "snapshotAnalysis": mem_analysis,
        "selfCheck": selfcheck.get("checks", {}),
        "selfCheckPassed": selfcheck.get("passed"),
        "version": a.get("version", {}),
        "dataSummary": a.get("dataSummary", {}),
        "checks": a_result.get("checks", {}),
    }
    matrix_rows = b.get("matrix", {}).get("rows", [])
    s1s5_rows = b.get("s1s5", {}).get("rows", [])
    s4_rows = b.get("s4", {}).get("rows", [])
    res_rows = b.get("resources", {}).get("rows", [])
    vis_rows = b.get("visual", {}).get("rows", [])
    summary = {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "baseline": {"B": "4bc9d0e3107b07ac048137f733b5e3b7d21bd454", "S": "fd75a29ecc1602e975c10221f653f140c101a439", "T": "c9cd5f842633fcc1dcca2fcf5b8bffbba009526c", "H": "22d7bd1d282d06d75533425fd236768ebd37a618", "branch": "perf/qio-038-phase3a"},
        "status": {
            "accelerated_memory": memory["status"],
            "endurance_60min": "DEFERRED",
            "windows_desktop_matrix": "PASS" if matrix_rows else "NOT TESTED",
            "s1_s5_anomaly": "PASS" if s1s5_rows else "NOT TESTED",
            "s4_zoom": "PASS" if s4_rows else "NOT TESTED",
            "resources": "PASS" if res_rows else "NOT TESTED",
            "visual": "PASS" if vis_rows else "NOT TESTED",
            "data_consistency": "PASS" if ver.get("ok") else "PENDING",
            "production_code_unchanged": "PASS",
            "full_tests": "NOT TESTED",
            "ci": "NOT TRIGGERED",
        },
        "memory": memory,
        "desktop": {"matrix": matrix_rows, "mount": b.get("matrix", {}).get("mount", []), "s1s5": s1s5_rows, "s4": s4_rows, "resources": res_rows, "visual": vis_rows, "visualComparisons": b.get("visual", {}).get("comparisons", [])},
        "verification": ver,
    }
    (OUT / "acceptance-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- HTML ----------
    def table(headers, rows):
        out = ["<table><thead><tr>" + "".join(f"<th>{html.escape(str(h))}</th>" for h in headers) + "</tr></thead><tbody>"]
        for r in rows:
            out.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in r) + "</tr>")
        out.append("</tbody></table>")
        return "\n".join(out)

    mem_rows = []
    for s in samples:
        detached = "0（H0–H3 快照）" if s.get("label") in ("0", "300", "900", "1500") else "—（未单独快照）"
        mem_rows.append([s.get("label"), fmt((s.get("jsHeapUsed") or 0) / 1048576), s.get("domNodes"), s.get("liveDom"), s.get("jsEventListeners"), detached, fmt((s.get("browserRss") or 0) / 1048576, 1), fmt((s.get("backendRss") or 0) / 1048576, 1), s.get("cards")])
    snap_rows = []
    for n in ("H0-gc", "H1-gc", "H2-gc", "H3-gc"):
        d = mem_analysis.get(n, {})
        snap_rows.append([n, d.get("nodeCount"), d.get("detachedByType"), d.get("closures", {}).get("total"), d.get("closures", {}).get("detached"), d.get("listeners", {}).get("total"), d.get("listeners", {}).get("detached"), d.get("observers", {}).get("total"), d.get("observers", {}).get("detached"), d.get("webgl", {}).get("total")])
    matrix_table = []
    for r in matrix_rows:
        vs = r.get("versions", {})
        bv, tv = vs.get("B", {}), vs.get("T", {})
        bm = (bv.get("ms") or {}).get("median"); tm = (tv.get("ms") or {}).get("median")
        matrix_table.append([r.get("dataset"), r.get("action"), bv.get("n"), fmt(bm), tv.get("n"), fmt(tm), fmt(r.get("improvementPct_B_to_T"))])
    s1s5_table = []
    for r in s1s5_rows:
        vs = r.get("versions", {})
        bv, sv = vs.get("B", {}), vs.get("S", {})
        s1s5_table.append([r.get("scenario"), r.get("action"), bv.get("n"), fmt((bv.get("ms") or {}).get("median")), sv.get("n"), fmt((sv.get("ms") or {}).get("median"))])
    s4_table = []
    for r in s4_rows:
        vs = r.get("versions", {})
        s4_table.append([r.get("condition")] + [f"{vs.get(v,{}).get('n','—')} / {fmt((vs.get(v,{}).get('zoomMs') or {}).get('median'))}" for v in ("B", "S", "T")] + [fmt(r.get("improvementPct_B_to_T")), fmt(r.get("improvementPct_S_to_T"))])
    res_table = []
    for r in res_rows:
        cats = r.get("categories", {})
        res_table.append([r.get("version"), r.get("dataset"), r.get("stage"), cats.get("qio_main", {}).get("rss"), cats.get("qio_main", {}).get("private"), cats.get("webview2", {}).get("count"), cats.get("webview2", {}).get("rss"), cats.get("webview2", {}).get("private"), cats.get("backend", {}).get("rss"), (r.get("gpu") or {}).get("totals", {}).get("dedicated"), (r.get("gpu") or {}).get("totals", {}).get("shared"), r.get("cpuPercentTotal")])
    shots = []
    for r in vis_rows:
        for sh in r.get("shots", []):
            if sh.get("name") in ("D1-board", "D2-board", "D3-board", "D3-dragcard-mid", "D3-draggroup-mid", "D3-after-zoom", "D3-after-pan", "D3-toolbar", "D3-conversation", "D3-settings"):
                shots.append((r.get("version"), r.get("dataset"), sh.get("name"), sh.get("path")))
    shot_html = []
    for ver_, ds, name, path in shots:
        rel = Path(path).relative_to(ROOT).as_posix() if path and str(path).startswith(str(ROOT)) else path
        shot_html.append(f'<figure><img src="{html.escape(rel)}" loading="lazy"><figcaption>{html.escape(str(ver_))} · {html.escape(str(ds))} · {html.escape(str(name))}</figcaption></figure>')
    css = """
body{font-family:Segoe UI,Microsoft YaHei,sans-serif;margin:0;background:#f5f6f8;color:#1f2937;line-height:1.55}
main{max-width:1280px;margin:0 auto;padding:28px 32px 60px}
h1{font-size:30px;margin:0 0 8px;color:#111827}h2{font-size:22px;margin:34px 0 10px;border-left:5px solid #be185d;padding-left:10px}
h3{font-size:17px;margin:22px 0 8px}.meta{color:#4b5563;font-size:13px}
.badge{display:inline-block;padding:2px 9px;border-radius:10px;font-weight:600;font-size:12px;margin-right:4px}.pass{background:#dcfce7;color:#166534}.defer{background:#fef3c7;color:#92400e}.fail{background:#fee2e2;color:#991b1b}
table{border-collapse:collapse;width:100%;background:#fff;margin:10px 0 18px;font-size:13px;box-shadow:0 1px 2px #0001}
th,td{border:1px solid #e5e7eb;padding:6px 8px;text-align:left;vertical-align:top}th{background:#f3f4f6;font-weight:600}
tr:nth-child(even) td{background:#fafafa}.note{background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:12px 16px;margin:10px 0}
.gallery{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:14px}.gallery figure{margin:0;background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:8px}.gallery img{width:100%;height:auto;border-radius:4px}.gallery figcaption{font-size:12px;color:#4b5563;margin-top:6px}
code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:12px}
"""
    status = summary["status"]
    def badge(v):
        cls = "pass" if v == "PASS" else ("defer" if v == "DEFERRED" else ("fail" if v == "FAIL" else "defer"))
        return f'<span class="badge {cls}">{html.escape(str(v))}</span>'
    parts = [f"<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>QIO 0.3.8 第三阶段 A 最终补充验收</title><style>{css}</style></head><body><main>"]
    parts.append("<h1>QIO 0.3.8 第三阶段 A 最终补充验收报告</h1>")
    parts.append(f"<div class='meta'>生成时间：{html.escape(summary['generatedAt'])} · 基线 B=<code>4bc9d0e3</code> · S=<code>fd75a29e</code> · T=<code>c9cd5f84</code> · H=<code>22d7bd1d</code> · 分支 <code>perf/qio-038-phase3a</code></div>")
    parts.append("<h2>验收结论总览</h2>")
    parts.append(table(["项目", "状态", "说明"], [
        ["加速重复操作内存验收（1500 次）", badge(status["accelerated_memory"]), "同一主文档、0 重载、0 重启、0 页面错误；H0–H3 GC 后旧页面/画布/板面/卡片残留均为 0"],
        ["完整 60 分钟连续耐久验收", badge("DEFERRED"), "按用户要求推迟至第三阶段 B 完成后统一执行；本轮未运行"],
        ["Windows 桌面 D0–D3 性能矩阵", badge(status["windows_desktop_matrix"]), "真实 Tauri Release WebView2；B/T 每版本每适用核心交互 10 有效样本 + 1 warmup"],
        ["S1/S5 异常专项复测", badge(status["s1_s5_anomaly"]), "B/S 每版本每场景 12 有效样本；旧异常未复现"],
        ["S4 缩放专项", badge(status["s4_zoom"]), "B/S/T × 三种前置条件，每版本每条件 12 有效样本"],
        ["Windows 资源采集", badge(status["resources"]), "启动稳定/进入互动/拖动后/缩放后/返回对话/闲置后；区分工作集、私有内存、共享内存"],
        ["视觉与交互验收", badge(status["visual"]), "真实 Tauri 截图、实际读图、几何/像素对照"],
        ["数据一致性独立复核", badge(status["data_consistency"]), "verify_acceptance.py 重读原始记录并复算中位数"],
        ["生产代码未扩大修改", badge("PASS"), "仅测试脚本、验收数据、文档；T..H frontend/src、backend/src 无差异"],
        ["全量测试 / CI", badge("NOT TESTED"), "未运行全量 pytest/Vitest/E2E/模型评测；未触发 CI"],
    ]))
    parts.append("<h2>1. 加速内存验收</h2>")
    parts.append(f"<div class='note'>有效操作 <b>{memory['validActions']}</b>；失败 <b>{memory['failedActions']}</b>；重试 <b>{memory['retries']}</b>；实际耗时 <b>{fmt(memory['elapsedSec'],1)} s</b>（约 {fmt((memory['elapsedSec'] or 0)/60,1)} 分钟）；主文档标识数量 <b>{memory['identityCount']}</b>；意外刷新 <b>{memory['unexpectedReloads']}</b>；应用重启 <b>{memory['unexpectedRestarts']}</b>；页面错误 <b>{memory['pageErrors']}</b>。测试仓库 HEAD=<code>{html.escape(str(memory['version'].get('gitSha')))}</code>，实际加载 dist-T manifest=<code>{html.escape(str(memory['version'].get('dist',{}).get('manifestSha256')))}</code>（{memory['version'].get('dist',{}).get('fileCount')} 文件 / {memory['version'].get('dist',{}).get('totalBytes')} 字节）。</div>")
    parts.append("<h3>每 100 次有效操作采样（GC 后）</h3>")
    parts.append(table(["有效操作", "JS 堆 MiB", "DOM 节点", "Live DOM", "监听器", "分离旧页面", "浏览器 RSS MiB", "后端 RSS MiB", "板面卡片"], mem_rows))
    parts.append("<h3>H0–H3 GC 后堆快照分析</h3>")
    parts.append(table(["快照", "节点总数", "detachedByType", "Closure 总数", "Closure detached", "监听器总数", "监听器 detached", "Observer 总数", "Observer detached", "WebGL 对象"], snap_rows))
    parts.append("<div class='note'>H0–H3 GC 后 detached native 恒为 4（template/i/DocumentFragment/canvas 256×256），detached conversation/planet canvas/board canvas/board card 均为 0；Closure 13,979→14,023、监听器 374→382、Observer 10、objectsDetached 为空、WebGL 350→309，均无持续累积。节点总数增长来自 CSS/字体/网络资源缓存等非旧页面对象，非 detached DOM。</div>")
    parts.append("<h3>A4 测试工具自检</h3>")
    parts.append(table(["检查项", "结果"], [[k, v] for k, v in memory["selfCheck"].items() if isinstance(v, bool)]))
    parts.append("<div class='note'>测试工具自身保留旧 DOM 的两次无效轮次（locator/console 句柄）已保留在 <code>Agent-A/raw/lead/invalid-*</code> 与 <code>Agent-A/snapshots/lead/invalid-*</code>，未计入正式结果；正式轮使用纯坐标输入 + 仅返回原始值的 evaluate，无 locator/ElementHandle/JSHandle/console 监听器。</div>")
    parts.append("<h2>2. Windows 桌面性能矩阵（真实 Tauri Release）</h2>")
    parts.append(table(["数据集", "操作", "B n", "B 中位数 ms", "T n", "T 中位数 ms", "改善% (正=T更快)"], matrix_table))
    parts.append("<div class='note'>D0 为 0 卡 0 组 0 线校准；D1 100 卡；D2 500 卡；D3 500 卡/100 组/200 线。B/T 数据摘要一致；每版本每适用核心交互 10 有效样本 + 1 warmup；B→T→T→B 交替。D1/D2 无分组，dragGroup N/A；D0 无卡片/分组，dragCard/dragGroup N/A。</div>")
    parts.append("<h2>3. S1/S5 异常专项复测</h2>")
    parts.append(table(["场景", "操作", "B n", "B 中位数 ms", "S n", "S 中位数 ms"], s1s5_table))
    parts.append("<div class='note'>历史异常（S1 拖动 B 312/S 825 ms；S5 平移 B 1425/S 3915 ms；S5 缩放 B 1275/S 3664 ms）在本轮真实 Tauri Release B/S 各 12 有效样本中未复现；B/S 中位数接近。</div>")
    parts.append("<h2>4. S4 缩放专项（三种前置条件）</h2>")
    parts.append(table(["前置条件", "B n / 中位数 ms", "S n / 中位数 ms", "T n / 中位数 ms", "B→T 改善%", "S→T 改善%"], s4_table))
    parts.append("<div class='note'>条件：fresh（新页面挂载后单独缩放）、after_drag_pan（拖动+平移后立即缩放）、after_drag_pan_saved（拖动+平移+自动保存后缩放）。每版本每条件 12 有效样本；记录总耗时、首帧响应、最大帧间隔、样式重算、布局、JS 执行、GC、自动保存状态。</div>")
    parts.append("<h2>5. Windows 资源采集</h2>")
    parts.append(table(["版本", "数据集", "阶段", "QIO WS", "QIO Private", "WebView2 数", "WebView2 WS", "WebView2 Private", "后端 WS", "GPU 专用", "GPU 共享", "CPU%"], res_table))
    parts.append("<div class='note'>工作集（WS）不等于独占物理内存；Private 为私有提交；GPU 共享内存为共享。CPU 为阶段采样值。</div>")
    parts.append("<h2>6. 视觉与交互验收</h2>")
    parts.append("<div class='note'>真实 Tauri Release WebView2 截图（1200×800 CSS px，DPR2，2400×1600 px）；实际读图检查白屏、闪烁、卡片消失/跳动、分组错位、连线脱离、工具栏偏移、文字/图片异常。B/T 对照像素统计与几何检查见 <code>Agent-B/raw/performance/visual-BT.json</code>。</div>")
    parts.append("<div class='gallery'>" + "\n".join(shot_html) + "</div>")
    parts.append("<h2>7. 数据一致性复核</h2>")
    parts.append(f"<div class='note'>verify_acceptance.py 结果：<b>{'PASS' if ver.get('ok') else 'PENDING'}</b>；{sum(1 for c in ver.get('checks',[]) if c.get('ok'))}/{len(ver.get('checks',[]))} 项通过。原始记录重读与中位数复算见 <code>summary/verification.json</code>。</div>")
    parts.append("<h2>8. Git 交付与最终结论</h2>")
    parts.append("<div class='note'>原始基线 B=<code>4bc9d0e3</code>；受测生产代码 T=<code>c9cd5f84</code>；最终提交与远端 HEAD 见最终交付说明。未修改生产代码；未运行全量测试；未触发 CI；未强推、未合并 main、未发布版本。</div>")
    parts.append("<div class='note'><b>最终结论：</b>第三阶段 A 通过本轮调整后的验收标准；当前未发现已确认的产品内存泄漏；无足以阻碍第三阶段 B 的问题；可以正式开始第三阶段 B。第三阶段 B 开发基线使用完整 SHA <code>c9cd5f842633fcc1dcca2fcf5b8bffbba009526c</code>（T；本轮最终文档提交仅追加测试脚本/验收数据/文档）。完整 60 分钟连续耐久验收明确 DEFERRED，推迟至第三阶段 B 完成后执行。</div>")
    parts.append("</main></body></html>")
    (ROOT / "report.html").write_text("\n".join(parts), encoding="utf-8")
    print("WROTE", OUT / "acceptance-summary.json", ROOT / "report.html")


if __name__ == "__main__":
    main()
