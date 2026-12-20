# -*- coding: utf-8 -*-
"""Runtime instrumentation templates for the Phase 4A2 probe (test-only, never applied to production source).

- HOOK_SITECUSTOMIZE_SRC: written by phase4a2_probe.py into its LOCAL ignored out dir as sitecustomize.py and
  injected ONLY into the isolated probe backend process via PYTHONPATH. It monkeypatches in-memory callables
  to observe real durations/bytes/concurrency (Agent A generator, A1 snapshot/digest, scheduler/cache stats).
  No production file, user data dir, DB schema or HTTP route is modified; nothing is committed from the hook dir.
- OBSERVER_INIT_JS_TEMPLATE: Playwright add_init_script installed before the app boots (isolated browser profile):
  auth transport for loopback backend (same as A1 harness), read-only observation of URL.createObjectURL/revokeObjectURL,
  createImageBitmap, HTMLImageElement.prototype.decode, img load/error, rAF frame timing, wheel->frame latency and
  requestAnimationFrame flicker transitions, plus frontend fetch metadata for /image-preview responses.
"""

HOOK_SITECUSTOMIZE_SRC = r"""# -*- coding: utf-8 -*-
# Generated at runtime into the probe local out dir and injected only into the isolated probe backend
# via PYTHONPATH/sitecustomize. It never writes to repository production source and adds no route/DB change.
import os, sys, json, time, threading

_DIR = os.environ.get("QIO_P4A2_HOOK_DIR")
_ROLE = os.environ.get("QIO_P4A2_HOOK_ROLE", "?")
if _DIR:
    _lock = threading.RLock()
    _objs = {"cache": None, "scheduler": None}
    _state = {
        "role": _ROLE, "pid": os.getpid(), "startedAt": time.time(), "python": sys.version.split()[0],
        "generateCalls": 0, "generateOk": 0, "generateFailed": 0,
        "generateActive": 0, "generatePeak": 0,
        "probeCalls": 0, "probeFailures": 0,
        "generateInProgress": [], "generateEvents": [], "probeEvents": [],
        "snapshotEvents": [], "digestEvents": [],
        "live": None,
        "peaks": {"activeGenerations": 0, "queued": 0, "cacheEntries": 0, "cacheBytes": 0},
        "wrapped": [], "errors": [],
    }
    def _write():
        try:
            dst = os.path.join(_DIR, "stats.%s.json" % _ROLE)
            tmp = dst + ".tmp.%s" % threading.get_ident()
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_state, f, ensure_ascii=False, default=str)
            os.replace(tmp, dst)
        except Exception:
            pass
    def _err(where, exc):
        try:
            with _lock:
                _state["errors"].append({"where": where, "error": type(exc).__name__, "msg": str(exc)[:240]})
                if len(_state["errors"]) > 50:
                    _state["errors"] = _state["errors"][-50:]
                _write()
        except Exception:
            pass
    def _wrap_image_preview():
        import agent.services.image_preview as ip
        orig_gen = ip.generate_image_preview
        def wrapped_gen(source, *, tier, cancel=None, recipe_version=None):
            t0 = time.time(); m0 = time.monotonic()
            rec = {"t0": t0, "tier": int(tier) if tier is not None else None,
                   "sourceBytes": len(getattr(source, "payload", b"") or b""),
                   "sourceW": getattr(source, "original_width", None), "sourceH": getattr(source, "original_height", None),
                   "sourceMedia": getattr(source, "media_type", ""),
                   "thread": threading.current_thread().name}
            with _lock:
                _state["generateActive"] += 1
                if _state["generateActive"] > _state["generatePeak"]:
                    _state["generatePeak"] = _state["generateActive"]
                _state["generateInProgress"].append(rec)
                _write()
            try:
                kw = {}
                if recipe_version is not None:
                    kw["recipe_version"] = recipe_version
                res = orig_gen(source, tier=tier, cancel=cancel, **kw)
                rec["ok"] = True
                pb = getattr(res, "payload_bytes", None)
                payload_obj = getattr(res, "payload", None)
                if isinstance(pb, int) and not isinstance(pb, bool):
                    rec["previewBytes"] = pb
                elif isinstance(payload_obj, (bytes, bytearray, memoryview)):
                    rec["previewBytes"] = len(payload_obj)
                elif pb is not None:
                    try: rec["previewBytes"] = len(pb)
                    except Exception: rec["previewBytes"] = None
                else:
                    rec["previewBytes"] = None
                rec["previewW"] = getattr(res, "preview_width", None)
                rec["previewH"] = getattr(res, "preview_height", None)
                rec["mediaType"] = getattr(res, "media_type", "")
                return res
            except BaseException as exc:
                rec["ok"] = False
                rec["error"] = type(exc).__name__
                rec["reason"] = str(getattr(exc, "reason", "") or "")
                try:
                    rec["cancelled"] = bool(cancel is not None and cancel.is_set())
                except Exception:
                    rec["cancelled"] = False
                raise
            finally:
                rec["durationMs"] = round((time.monotonic() - m0) * 1000.0, 3)
                rec["t1"] = time.time()
                with _lock:
                    _state["generateActive"] = max(0, _state["generateActive"] - 1)
                    try:
                        _state["generateInProgress"].remove(rec)
                    except ValueError:
                        pass
                    _state["generateCalls"] += 1
                    if rec.get("ok"):
                        _state["generateOk"] += 1
                    else:
                        _state["generateFailed"] += 1
                    _state["generateEvents"].append(rec)
                    _write()
        ip.generate_image_preview = wrapped_gen
        orig_probe = ip.probe_image_source
        def wrapped_probe(payload, *args, **kwargs):
            rec = {"t0": time.time(), "ok": False, "bytes": len(payload) if isinstance(payload, (bytes, bytearray)) else None}
            try:
                res = orig_probe(payload, *args, **kwargs)
                rec["ok"] = True
                return res
            except BaseException as exc:
                rec["error"] = type(exc).__name__
                rec["reason"] = str(getattr(exc, "reason", "") or "")
                raise
            finally:
                rec["t1"] = time.time()
                with _lock:
                    _state["probeCalls"] += 1
                    if not rec.get("ok"):
                        _state["probeFailures"] += 1
                    _state["probeEvents"].append(rec)
                    _write()
        ip.probe_image_source = wrapped_probe
        try:
            ip.inspect_image_source = wrapped_probe
        except Exception:
            pass
    def _wrap_attachments():
        import agent.services.attachments as att
        import agent.services.file_identity as fi
        orig_snap = att.AttachmentService.resolve_verified_image_snapshot
        async def wrapped_snap(self, attachment_id, *, path=None, capture_bytes=False, verify=False):
            origin = "other"
            try:
                f = sys._getframe(1)
                for _ in range(16):
                    fn = f.f_code.co_filename.replace("\\", "/")
                    if fn.endswith("preview_routes.py"):
                        origin = "preview-route"
                        break
                    if fn.endswith("image_preview_scheduler.py"):
                        origin = "scheduler"
                        break
                    if fn.endswith("server.py"):
                        origin = "content-route"
                        break
                    if f.f_back is None:
                        break
                    f = f.f_back
            except Exception:
                pass
            rec = {"t0": time.time(), "origin": origin, "captureBytes": bool(capture_bytes), "verify": bool(verify), "attachmentId": str(attachment_id)}
            try:
                out = await orig_snap(self, attachment_id, path=path, capture_bytes=capture_bytes, verify=verify)
                rec["outcome"] = out is not None
                if out is not None:
                    rec["versionPresent"] = bool(getattr(out, "version", ""))
                    pb = getattr(out, "payload_bytes", None)
                    rec["payloadBytes"] = len(pb) if pb is not None else None
                return out
            except BaseException as exc:
                rec["error"] = type(exc).__name__
                raise
            finally:
                rec["t1"] = time.time()
                with _lock:
                    _state["snapshotEvents"].append(rec)
                    if len(_state["snapshotEvents"]) > 6000:
                        _state["snapshotEvents"] = _state["snapshotEvents"][-4000:]
                    _write()
        att.AttachmentService.resolve_verified_image_snapshot = wrapped_snap
        orig_digest = fi.digest_open_file
        def wrapped_digest(path, *, capture_bytes=False, chunk=None):
            t0 = time.time(); m0 = time.monotonic()
            try:
                before = int(os.path.getsize(os.fspath(path)))
            except Exception:
                before = 0
            rec = {"t0": t0, "captureBytes": bool(capture_bytes), "declaredBytes": before, "thread": threading.current_thread().name}
            res = None; err = None
            try:
                if chunk is None:
                    res = orig_digest(path, capture_bytes=capture_bytes)
                else:
                    res = orig_digest(path, capture_bytes=capture_bytes, chunk=chunk)
                return res
            except BaseException as exc:
                err = type(exc).__name__
                raise
            finally:
                ok = bool(res is not None and getattr(res, "sha256", None))
                if ok:
                    data = getattr(res, "data", None)
                    ident = getattr(res, "identity", None)
                    size = len(data) if data is not None else int(getattr(ident, "size", before) or before)
                else:
                    size = 0
                rec["ok"] = ok; rec["bytes"] = size; rec["error"] = err
                rec["t1"] = time.time(); rec["durationMs"] = round((time.monotonic() - m0) * 1000.0, 3)
                with _lock:
                    _state["digestEvents"].append(rec)
                    if len(_state["digestEvents"]) > 6000:
                        _state["digestEvents"] = _state["digestEvents"][-4000:]
                    _write()
        fi.digest_open_file = wrapped_digest
        if hasattr(att, "digest_open_file"):
            att.digest_open_file = wrapped_digest
    def _wrap_scheduler():
        import agent.services.image_preview_scheduler as sched
        orig_build = sched.build_image_preview_services
        def wrapped_build(app, **kwargs):
            cache, scheduler = orig_build(app, **kwargs)
            with _lock:
                _objs["cache"] = cache
                _objs["scheduler"] = scheduler
                _write()
            return cache, scheduler
        sched.build_image_preview_services = wrapped_build
    def _sampler():
        while True:
            time.sleep(0.1)
            try:
                with _lock:
                    cache = _objs.get("cache"); scheduler = _objs.get("scheduler")
                if cache is None and scheduler is None:
                    continue
                live = {"t": time.time()}
                try:
                    if scheduler is not None:
                        live["scheduler"] = scheduler.snapshot()
                    if cache is not None:
                        live["cache"] = cache.stats()
                except Exception as exc:
                    live["error"] = type(exc).__name__ + ":" + str(exc)[:120]
                with _lock:
                    _state["live"] = live
                    peaks = _state["peaks"]; s = live.get("scheduler") or {}
                    for k, src in (("activeGenerations", "active_generations"), ("queued", "queued")):
                        peaks[k] = max(int(peaks.get(k, 0)), int(s.get(src, 0) or 0))
                    c = live.get("cache") or {}
                    peaks["cacheEntries"] = max(int(peaks.get("cacheEntries", 0)), int(c.get("entries", 0) or 0))
                    peaks["cacheBytes"] = max(int(peaks.get("cacheBytes", 0)), int(c.get("bytes", 0) or 0))
                    _write()
            except Exception as exc:
                _err("sampler", exc)
    for _name, _fn in (("image_preview", _wrap_image_preview), ("attachments", _wrap_attachments), ("scheduler", _wrap_scheduler)):
        try:
            _fn()
            with _lock:
                _state["wrapped"].append(_name)
        except Exception as _exc:
            _err("wrap:" + _name, _exc)
    threading.Thread(target=_sampler, daemon=True, name="qio-p4a2-sampler").start()
    _write()
"""

OBSERVER_INIT_JS_TEMPLATE = r"""(() => {
  var CFG = { backendPort: "__BACKEND_PORT__", token: "__TOKEN__" };
  window.__fConfig = { backendPort: CFG.backendPort };
  var port = String(CFG.backendPort);
  if (!window.__p42) {
    var S = window.__p42 = { t0: performance.now(), nextId: 1, created: 0, revoked: 0, urlSeq: 0, blobUrls: new Map(), activeUrls: new Set(), peakActive: 0,
      createBitmap: [], decodeCalls: [], elementDecodes: [], imgLoads: [], imgErrors: [], fetchPreviews: [], errors: [],
      perf: { sampling: false, rafDts: [], longFrames32: 0, longFrames50: 0, maxDt: 0, wheelToFrame: [], startedAt: 0 },
      flicker: { active: false, frames: 0, transitions: [], t0: 0 },
      _elSeq: 0, _elIds: new WeakMap(), _elemRec: new Map() };
    var shortStack = function(extra) { try { var s = (new Error()).stack || ""; return s.split("\n").slice(2 + (extra || 0), 6 + (extra || 0)).map(function(x) { return x.trim().replace(/^at\s+/, "").replace(/\(.*?:\d+:\d+\)$/, ""); }).join(" | ").slice(0, 220); } catch (e) { return ""; } };
    var P = S;
    var recUrl = function(u, obj) { try { if (obj && typeof obj.size === "number" && typeof obj.type === "string") { S.created++; S.urlSeq++; var r = { id: S.urlSeq, size: obj.size, type: obj.type, createdAt: performance.now(), revoked: false, stack: shortStack(1) }; S.blobUrls.set(u, r); S.activeUrls.add(u); if (S.activeUrls.size > S.peakActive) S.peakActive = S.activeUrls.size; } } catch (e) { S.errors.push("createObjectURL: " + String(e).slice(0, 80)); } };
    var origCreate = URL.createObjectURL;
    URL.createObjectURL = function(obj) { var u = origCreate.apply(this, arguments); recUrl(u, obj); return u; };
    var origRevoke = URL.revokeObjectURL;
    URL.revokeObjectURL = function(u) { try { S.revoked++; var r = S.blobUrls.get(u); if (r) { r.revoked = true; r.revokedAt = performance.now(); } S.activeUrls.delete(u); } catch (e) {} return origRevoke.apply(this, arguments); };
    var origCIB = window.createImageBitmap;
    if (typeof origCIB === "function") {
      window.createImageBitmap = function(input) {
        var rec = { id: S.nextId++, t: performance.now(), inputType: (input && input.type) || "", inputSize: (input && input.size) || 0, isBlob: (typeof Blob !== "undefined" && input instanceof Blob) };
        S.createBitmap.push(rec);
        var args = Array.prototype.slice.call(arguments);
        var p;
        try { p = origCIB.apply(window, args); } catch (e) { rec.ok = false; rec.error = String(e).slice(0, 120); throw e; }
        return Promise.resolve(p).then(function(b) { rec.ok = true; rec.w = b.width; rec.h = b.height; rec.tEnd = performance.now(); rec.durationMs = Math.round((rec.tEnd - rec.t) * 100) / 100; return b; }, function(e) { rec.ok = false; rec.error = String(e).slice(0, 120); rec.tEnd = performance.now(); throw e; });
      };
    }
    var elId = function(el) { var id = S._elIds.get(el); if (!id) { id = ++S._elSeq; S._elIds.set(el, id); } return id; };
    var classify = function(src) { if (!src) return "none"; if (src.indexOf("blob:") === 0) { var r = S.blobUrls.get(src); if (!r) return "blob-unknown"; return r.size >= 1000000 ? "blob-large" : "blob-small"; } return src.indexOf("data:") === 0 ? "data" : "http"; };
    var noteEl = function(el, how) { try {
      var src = String(el.currentSrc || el.src || "");
      var key = elId(el) + "|" + src;
      var r = S._elemRec.get(key);
      if (!r) { r = { elId: elId(el), srcKind: classify(src), w: 0, h: 0, first: performance.now(), how: [], loadOk: false, decodeOk: false, im: (el.getAttribute && el.getAttribute("data-im")) || "", inDom: !!(el.isConnected) }; S._elemRec.set(key, r); S.elementDecodes.push(r); }
      if (r.how.indexOf(how) < 0) r.how.push(how);
      if (how === "load") { r.loadOk = true; if (!r.tLoad) r.tLoad = performance.now(); }
      if (how === "decode") { r.decodeOk = true; if (!r.tDecode) r.tDecode = performance.now(); }
      if (how === "error") { r.error = true; }
      if (!r.w && el.naturalWidth > 0) { r.w = Number(el.naturalWidth); r.h = Number(el.naturalHeight); r.tDim = performance.now(); }
    } catch (e) {} };
    var origDecode = HTMLImageElement.prototype.decode;
    if (typeof origDecode === "function") {
      HTMLImageElement.prototype.decode = function() {
        var el = this;
        var src = String(el.currentSrc || el.src || "");
        var rec = { t: performance.now(), srcKind: classify(src), im: (el.getAttribute && el.getAttribute("data-im")) || "", inDom: !!(el.isConnected) };
        S.decodeCalls.push(rec);
        var p;
        try { p = origDecode.call(this); } catch (e) { rec.ok = false; rec.error = String(e).slice(0, 120); noteEl(el, "error"); throw e; }
        return Promise.resolve(p).then(function(v) { rec.ok = true; rec.tEnd = performance.now(); rec.w = Number(el.naturalWidth || 0); rec.h = Number(el.naturalHeight || 0); noteEl(el, "decode"); return v; }, function(e) { rec.ok = false; rec.error = String(e).slice(0, 120); rec.tEnd = performance.now(); noteEl(el, "decode"); throw e; });
      };
    }
    document.addEventListener("load", function(ev) { var el = ev.target; if (el && el.tagName === "IMG") { try { S.imgLoads.push({ t: performance.now(), srcKind: classify(String(el.currentSrc || el.src || "")), w: el.naturalWidth || 0, h: el.naturalHeight || 0, im: el.getAttribute("data-im") || "", connected: !!el.isConnected }); } catch (e) {} noteEl(el, "load"); } }, true);
    document.addEventListener("error", function(ev) { var el = ev.target; if (el && el.tagName === "IMG") { try { S.imgErrors.push({ t: performance.now(), srcKind: classify(String(el.currentSrc || el.src || "")), im: el.getAttribute("data-im") || "" }); } catch (e) {} noteEl(el, "error"); } }, true);
    S.snapshot = function() {
      try {
        var urls = []; S.blobUrls.forEach(function(v, k) { urls.push({ id: v.id, size: v.size, type: v.type, revoked: v.revoked, t: Math.round(v.createdAt * 10) / 10, stack: v.stack }); });
        var active = urls.filter(function(x) { return !x.revoked; });
        var byClass = function(arr, lo, hi) { return arr.filter(function(x) { return x.size >= lo && x.size < hi; }).length; };
        var cb = S.createBitmap;
        var sizes = cb.map(function(x) { return (x.w || 0) + "x" + (x.h || 0); });
        var ed = S.elementDecodes.map(function(r) { return { srcKind: r.srcKind, w: r.w, h: r.h, how: r.how, im: r.im, inDom: r.inDom, loadOk: !!r.loadOk, decodeOk: !!r.decodeOk }; });
        var imgs = Array.prototype.slice.call(document.querySelectorAll("img")).map(function(el) { var src = String(el.currentSrc || el.src || ""); return { im: el.getAttribute("data-im") || "", srcKind: classify(src), w: el.naturalWidth || 0, h: el.naturalHeight || 0, complete: !!el.complete, connected: !!el.isConnected }; });
        var originalsDecoded = ed.filter(function(x) { return x.w > 0 && x.h > 0; }).length;
        var maxDim = function(x) { return Math.max(x.w || 0, x.h || 0); };
        var gt1024 = ed.filter(function(x) { return x.w > 0 && maxDim(x) > 1024; }).length;
        var le1024 = ed.filter(function(x) { return x.w > 0 && maxDim(x) <= 1024; }).length;
        return { t: performance.now(), objectUrls: { created: S.created, revoked: S.revoked, active: active.length, peakActive: S.peakActive, activeBytes: active.reduce(function(a, b) { return a + b.size; }, 0), createdLargeBlobGe1MB: byClass(urls, 1000000, Infinity), createdSmallBlobLt1MB: byClass(urls, 1, 1000000), activeUrls: active.map(function(x) { return { id: x.id, size: x.size, type: x.type, stack: x.stack }; }), revokedUrls: urls.filter(function(x) { return x.revoked; }).length },
          createImageBitmap: { calls: cb.length, ok: cb.filter(function(x) { return x.ok; }).length, failed: cb.filter(function(x) { return x.ok === false; }).length, inputSizes: cb.map(function(x) { return x.inputSize; }), outputs: sizes, inputTypes: cb.map(function(x) { return x.inputType; }) },
          htmlDecodeCalls: { count: S.decodeCalls.length, ok: S.decodeCalls.filter(function(x) { return x.ok; }).length, failed: S.decodeCalls.filter(function(x) { return x.ok === false; }).length, calls: S.decodeCalls.map(function(x) { return { ok: x.ok, srcKind: x.srcKind, im: x.im, inDom: x.inDom, w: x.w, h: x.h }; }) },
          elementDecodes: ed, imgLoads: S.imgLoads.slice(-60), imgErrors: S.imgErrors, domImages: imgs, domImgCount: imgs.length, domBlobImgCount: imgs.filter(function(x) { return x.srcKind.indexOf("blob") === 0; }).length,
          decodedTotals: { elementDecodes: ed.length, elementDecodedWithDims: originalsDecoded, decodesMaxDimGt1024: gt1024, decodesMaxDimLe1024: le1024, bitmapDecodes: cb.filter(function(x) { return x.ok; }).length, imageDecodeCount: cb.filter(function(x) { return x.ok; }).length + originalsDecoded } };
      } catch (e) { return { error: String(e).slice(0, 180) }; }
    };
    S.fetchPreviews = [];
    S.resetPerf = function(target) {
      try {
        if (target && window.__fLog && Array.isArray(window.__fLog.requests)) S._prevFetchLog = window.__fLog.requests.length;
        S.fetchPreviews = [];
      } catch (e) {}
    };
    S.startPerf = function() { var p = S.perf; p.sampling = true; p.rafDts = []; p.longFrames32 = 0; p.longFrames50 = 0; p.maxDt = 0; p.wheelToFrame = []; p.startedAt = performance.now(); var last = performance.now(); var tick = function(t) { if (!p.sampling) return; var dt = t - last; last = t; p.rafDts.push(Math.round(dt * 100) / 100); if (dt > 32) p.longFrames32++; if (dt > 50) p.longFrames50++; if (dt > p.maxDt) p.maxDt = dt; requestAnimationFrame(tick); }; requestAnimationFrame(tick); };
    S.stopPerf = function() { var p = S.perf; p.sampling = false; var arr = p.rafDts.slice(); var sorted = arr.slice().sort(function(a, b) { return a - b; }); var pct = function(q) { if (!sorted.length) return 0; return sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * q))]; }; var w = p.wheelToFrame.slice().sort(function(a, b) { return a - b; }); return { samples: arr.length, avgFrameMs: arr.length ? Math.round((arr.reduce(function(a, b) { return a + b; }, 0) / arr.length) * 100) / 100 : 0, p95FrameMs: Math.round(pct(0.95) * 100) / 100, maxFrameMs: Math.round(p.maxDt * 100) / 100, longFramesOver32: p.longFrames32, longFramesOver50: p.longFrames50, wheelEvents: w.length, wheelToFrameMaxMs: w.length ? Math.round(w[w.length - 1] * 100) / 100 : 0, wheelToFrameP95Ms: w.length ? Math.round(pct(0.95) * 100) / 100 : 0, durationMs: Math.round((performance.now() - p.startedAt) * 10) / 10 }; };
    window.addEventListener("wheel", function() { var p = S.perf; if (!p.sampling) return; var t0 = performance.now(); requestAnimationFrame(function() { p.wheelToFrame.push(Math.round((performance.now() - t0) * 100) / 100); }); }, true);
    S.startFlicker = function(ids) { var f = S.flicker; f.active = true; f.ids = ids.slice(); f.transitions = []; f.t0 = performance.now(); f.frames = 0; var lastSig = null; var lastT = f.t0; var sigOf = function() { var sigs = {}; for (var i = 0; i < f.ids.length; i++) { var id = f.ids[i]; var e = document.querySelector("[data-im=\"card\"][data-card-id=\"" + id + "\"]"); if (!e) { sigs[id] = "unmounted"; continue; } var img = e.querySelector("img[data-im=\"card-cover-img\"]"); if (!img) { var c = e.querySelector("canvas[data-im=\"card-cover-img\"]"); sigs[id] = c ? "canvas" : "noimg"; continue; } var src = String(img.currentSrc || img.src || ""); var rec = S.blobUrls.get(src); if (img.complete && img.naturalWidth > 0) { sigs[id] = (rec ? "blob#" + rec.id : "blob?") + ":" + img.naturalWidth + "x" + img.naturalHeight; } else { sigs[id] = src ? "loading:" + (rec ? "blob#" + rec.id : "?") : "none"; } } return sigs; };
      var tick = function() { if (!f.active) return; var now = performance.now(); var sigs = sigOf(); var sig = JSON.stringify(sigs); if (sig !== lastSig) { f.transitions.push({ t: Math.round((now - f.t0) * 10) / 10, dt: Math.round((now - lastT) * 10) / 10, sig: sigs }); lastSig = sig; lastT = now; } f.frames++; requestAnimationFrame(tick); }; requestAnimationFrame(tick); };
    S.stopFlicker = function() { var f = S.flicker; f.active = false; return { frames: f.frames, durationMs: Math.round((performance.now() - f.t0) * 10) / 10, transitions: f.transitions.slice() }; };
  }
  var P = window.__p42;
  if (!window.__p42IoInstalled) {
  window.__p42IoInstalled = true;
  var origFetch = window.fetch.bind(window);
  var origES = window.EventSource;
  window.fetch = async function(input, opts) {
    var cfg = (window.__fConfig && window.__fConfig.backendPort) || port; var localPort = String(cfg);
    var u; try { u = new URL(typeof input === "string" ? input : ((input && input.url) || String(input)), location.href); } catch (e) { return origFetch(input, opts); }
    var local = (u.hostname === "127.0.0.1" || u.hostname === "localhost");
    if (local && (u.port === localPort || u.port === port || u.port === "8734")) {
      var o = Object.assign({}, opts || {});
      var h = new Headers(o.headers || {});
      if (!h.has("Authorization")) h.set("Authorization", "Bearer " + CFG.token);
      o.headers = h;
      var target = "http://127.0.0.1:" + localPort + u.pathname + u.search;
      var isPreview = /\/image-preview$/.test(u.pathname);
      var rec = { t: performance.now(), method: String(o.method || "GET").toUpperCase(), path: u.pathname, isPreview: isPreview, tier: isPreview ? Number(u.searchParams.get("tier")) : null, status: null };
      if (isPreview) { try { P.fetchPreviews.push(rec); } catch (e) {} }
      var r;
      try { r = await origFetch(target, o); } catch (err) { if (isPreview) { rec.status = -1; rec.tEnd = performance.now(); rec.error = String(err).slice(0, 120); } throw err; }
      if (isPreview) {
        rec.status = r.status; rec.tEnd = performance.now();
        try { rec.xTier = r.headers.get("X-QIO-Preview-Tier") || ""; rec.xWidth = r.headers.get("X-QIO-Preview-Width") || ""; rec.xHeight = r.headers.get("X-QIO-Preview-Height") || ""; rec.xOriginalW = r.headers.get("X-QIO-Original-Width") || ""; rec.xOriginalH = r.headers.get("X-QIO-Original-Height") || ""; rec.xRecipe = r.headers.get("X-QIO-Preview-Recipe") || ""; } catch (e) {}
        if (r.status === 202) { try { r.clone().text().then(function(txt) { try { var j = JSON.parse(txt); rec.bodyStatus = j.status || ""; rec.reason = j.reason || ""; } catch (e) { rec.bodyStatus = "unparseable"; } }); } catch (e) {} }
      }
      return r;
    }
    if (u.origin !== location.origin) { throw new TypeError("QIO probe blocked non-local fetch: " + u.origin); }
    return origFetch(input, opts);
  };
  if (origES) {
    window.EventSource = class extends origES { constructor(url, opt) { try { var u = new URL(String(url), location.href); var lp = String((window.__fConfig && window.__fConfig.backendPort) || port); if ((u.hostname === "127.0.0.1" || u.hostname === "localhost") && (u.port === lp || u.port === port || u.port === "8734")) url = "http://127.0.0.1:" + lp + u.pathname + u.search; } catch (e) {} super(url, opt); } };
  }
  }
})();
"""
