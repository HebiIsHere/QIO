/*
 * QIO 0.3.8 Phase 4A3 — 互动板打开路径的只读浏览器探针（Agent B）。
 *
 * 这是 Playwright addInitScript 的「独立初始化脚本」：页面脚本执行前注入，只包装
 * 可观测边界，不调用应用内部 store/组件、不改生产语义、不写盘、不打日志。
 * 生产对象没有被改动：被包装的只有 window.fetch / XHR / Response 读取方法 /
 * URL.createObjectURL / history.pushState|replaceState 与捕获阶段事件监听。
 * 同页同一版本重复注入时直接返回已有的 window.__A3_OPENING。
 * 不启动浏览器、不依赖 Node；语法自测由 Lead/审查者另行执行。
 */
(function () {
  "use strict";
  var W = window;
  var VERSION = "4a3-opening-2";
  if (!W || !W.performance || typeof W.performance.now !== "function") return;
  if (W.__A3_OPENING && W.__A3_OPENING.__version === VERSION) return;

  var clock = W.performance;
  var now = function () { return Math.round(clock.now() * 1000) / 1000; };
  var MAX_MARKS = 600;
  var MAX_INPUTS = 1500;
  var MAX_REQUESTS = 1200;
  var MAX_FRAMES = 1600;
  var MAX_URLS = 4096;

  var defaults = {
    targetAttachmentIds: [],
    boardId: "",
    topicId: "",
    autoTargets: true,
    autoResetOnEntry: true,
    stableFrames: 3,
    diagnosticDecode: false,
    idleMs: 300,
    heartbeatMs: 500,
    maxDurationMs: 30000,
    maxFrames: 2400
  };
  var cfg = copyPlain(defaults);

  var marks = [];
  var inputs = [];
  var requests = [];
  var frames = [];
  var requestSeq = 0;
  var urlTagSeq = 0;

  var autoFired = Object.create(null);
  var state = freshState();
  var responseRecords = new WeakMap();
  var blobOwners = new WeakMap();
  var urlOwners = new Map();
  var decodeStates = new WeakMap();
  var decodeEntries = [];
  var diagnosticDecodeCalls = 0;
  var lastSampleSig = "";
  var lastHeartbeat = 0;
  var frameHandle = null;
  var observer = null;
  var instrumentation = {};
  var armed = false;

  function freshState() {
    return {
      phase: "idle",
      startedAt: null,
      t0: null,
      t2: null,
      t3: null,
      samples: 0,
      loopActive: false,
      t5: null,
      t7: null,
      t8: null,
      t9: null,
      timeoutReason: null,
      lastActivity: null,
      lastMutation: null,
      mutations: 0,
      observerDirty: false,
      unscopedFirstViewportAt: null,
      unscopedFirstViewport: null,
      lastObserved: null,
      targets: null,
      lastProgress: null,
      allReadySince: null,
      allReadyFrames: 0,
      loadPending: 0,
      diagnosticDecodePending: 0,
      diagnosticDecodeCalls: 0,
      lastError: null,
      storedInputsDropped: 0,
      storedFramesDropped: 0,
      requestsDropped: 0,
      lastView: null
    };
  }

  function copyPlain(value) {
    try { return JSON.parse(JSON.stringify(value)); } catch (err) { return null; }
  }

  function touchActivity() { state.lastActivity = now(); }

  function pushBounded(list, item, max) {
    if (list.length >= max) return false;
    list.push(item);
    return true;
  }

  function markOnce(name, detail, source, at) {
    if (autoFired[name]) return null;
    autoFired[name] = true;
    return addMark(name, detail, source || "auto", at);
  }

  function addMark(name, detail, source, at) {
    var safeName = typeof name === "string" ? name.slice(0, 64) : String(name).slice(0, 64);
    // Zero is a valid explicit timestamp. Only absent/non-finite timestamps use the current clock.
    var stamp = typeof at === "number" && Number.isFinite(at) ? at : now();
    var rec = { seq: marks.length + 1, t: Math.round(stamp * 1000) / 1000, name: safeName, source: source || "manual" };
    var payload = detail === undefined ? null : copyPlain(detail);
    if (payload !== null) rec.detail = payload;
    if (!pushBounded(marks, rec, MAX_MARKS)) return null;
    if (safeName === "T0") state.t0 = rec.t;
    if (safeName === "T2") state.t2 = rec.t;
    if (safeName === "T3") state.t3 = rec.t;
    if (safeName === "T5") state.t5 = rec.t;
    if (safeName === "T7") state.t7 = rec.t;
    if (safeName === "T8") state.t8 = rec.t;
    if (safeName === "T9") state.t9 = rec.t;
    return rec.t;
  }

  /* ------------------------------------------------------------------ */
  /* 捕获阶段真实输入（只存白名单标签/属性；绝不存输入值、正文、令牌）      */
  /* ------------------------------------------------------------------ */

  function escAttr(value) {
    return String(value).replace(/["\\]/g, function (ch) { return "\\" + ch; });
  }

  function shortSelector(el) {
    if (!el || !el.tagName) return null;
    var tag = String(el.tagName).toLowerCase();
    if (tag === "html" || tag === "body") return tag;
    var out = tag;
    var id = el.getAttribute && el.getAttribute("id");
    if (id) out += "#" + String(id).replace(/[^a-zA-Z0-9_-]/g, function (ch) { return String.fromCharCode(ch.charCodeAt(0)); });
    var im = el.getAttribute && el.getAttribute("data-im");
    if (im) out += '[data-im="' + escAttr(im) + '"]';
    var cid = el.getAttribute && el.getAttribute("data-card-id");
    if (cid) out += '[data-card-id="' + escAttr(cid) + '"]';
    var mode = el.getAttribute && el.getAttribute("data-target-mode");
    if (mode) out += '[data-target-mode="' + escAttr(mode) + '"]';
    var cls = el.getAttribute && el.getAttribute("class");
    if (cls && !im && !cid) {
      var firstClass = String(cls).split(/ +/).filter(Boolean).slice(0, 2).join(".");
      if (firstClass) out += "." + firstClass.replace(/[^a-zA-Z0-9_.-]/g, "");
    }
    return out;
  }

  function inputTarget(el) {
    var btn = el && el.closest ? el.closest("#composer-mode-switch button.mode-btn") : null;
    if (btn) return '#composer-mode-switch button.mode-btn[data-current-mode="' + escAttr(btn.getAttribute("data-current-mode") || "") + '"][data-target-mode="' + escAttr(btn.getAttribute("data-target-mode") || "") + '"]';
    return shortSelector(el);
  }

  function modeEntry(el) {
    if (!el || !el.closest) return null;
    var btn = el.closest("#composer-mode-switch button.mode-btn");
    if (!btn) return null;
    var target = btn.getAttribute("data-target-mode") || "";
    var label = btn.getAttribute("aria-label") || "";
    if (target === "interactive" || label.indexOf("切换到互动模式") >= 0) return btn;
    return null;
  }

  function recordInput(event) {
    var t = now();
    var type = event.type;
    var target = event.target;
    var entry = { t: t, type: type, trusted: event.isTrusted === true, target: inputTarget(target) };
    if (typeof event.clientX === "number") entry.x = Math.round(event.clientX * 100) / 100;
    if (typeof event.clientY === "number") entry.y = Math.round(event.clientY * 100) / 100;
    if (type === "keydown" || type === "keyup") {
      entry.key = typeof event.key === "string" ? event.key.slice(0, 24) : "";
      var mods = [];
      if (event.altKey) mods.push("alt");
      if (event.ctrlKey) mods.push("ctrl");
      if (event.metaKey) mods.push("meta");
      if (event.shiftKey) mods.push("shift");
      entry.mods = mods;
      entry.repeat = event.repeat === true;
    }
    if (type === "wheel") { entry.deltaY = Math.round(Number(event.deltaY || 0)); }
    return entry;
  }

  function onInputCapture(event) {
    try {
      var type = event.type;
      var modeBtn = (type === "click" || type === "pointerdown") ? modeEntry(event.target) : null;
      if (type === "click" && modeBtn) {
        if (cfg.autoResetOnEntry && !autoFired.T0) resetInternal(true);
        if (!state.loopActive && state.phase !== "opening" && state.phase !== "settled") startInternal();
        markOnce("T0", { target: inputTarget(modeBtn), trusted: event.isTrusted === true, note: "capture-phase click; actual app handler runs after this listener" });
      }
      var entry = recordInput(event);
      if (!pushBounded(inputs, entry, MAX_INPUTS)) state.storedInputsDropped += 1;
      if (type === "pointerdown" && modeBtn) markOnce("press.modeEntry", { target: inputTarget(modeBtn) });
    } catch (err) {
      state.lastError = "onInputCapture:" + String(err && err.name || "Error");
    }
  }

  var INPUT_EVENTS = ["pointerdown", "mousedown", "pointerup", "click", "dblclick", "keydown", "keyup", "wheel", "contextmenu"];
  for (var ii = 0; ii < INPUT_EVENTS.length; ii += 1) {
    W.addEventListener(INPUT_EVENTS[ii], onInputCapture, { capture: true, passive: true });
  }
  instrumentation.input = true;

  /* ------------------------------------------------------------------ */
  /* 路由：Vue Router push 的同步入口（T1 观测点）；不记录查询串值          */
  /* ------------------------------------------------------------------ */

  function routePathOf(url) {
    try {
      var u = new URL(String(url), location.href);
      if (u.hash) return u.hash.split("?")[0].slice(1, 201) || "/";
      return u.pathname.slice(0, 200);
    } catch (err) { return "<unparsed>"; }
  }

  function recordRoute(via, url) {
    var path = routePathOf(url);
    var t = now();
    if (frames.length < MAX_FRAMES) frames.push({ t: t, kind: "route", via: via, pathHashOnly: path });
    if (path === "/interactive") markOnce("T1", { via: via, path: path, note: "first observed router transition to interactive; handler entry follows T0 within the same input task" });
  }

  try {
    var h = W.history;
    var origPush = h.pushState;
    var origReplace = h.replaceState;
    h.pushState = function () { recordRoute("pushState", arguments[2]); return Reflect.apply(origPush, this, arguments); };
    h.replaceState = function () { recordRoute("replaceState", arguments[2]); return Reflect.apply(origReplace, this, arguments); };
    W.addEventListener("popstate", function () { recordRoute("popstate", location.href); });
    W.addEventListener("hashchange", function () { if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "route", via: "hashchange", pathHashOnly: routePathOf(location.href) }); });
    instrumentation.history = true;
  } catch (err) { instrumentation.history = false; }

  /* ------------------------------------------------------------------ */
  /* URL：只保留 pathname（桶内白名单 query 仅 verify 标志），丢 query 值    */
  /* ------------------------------------------------------------------ */

  function classify(path, method) {
    var seg = path.split("/").filter(Boolean);
    if (seg[0] !== "api") return "other";
    if (seg[1] === "attachments") {
      if (seg.length >= 4 && seg[3] === "content") return "attachment-content";
      if (seg.length >= 4 && seg[3] === "preview") return "attachment-preview";
      if (seg.length === 3) return "attachment-meta";
      return "other";
    }
    if (seg[1] !== "interactive") return "other";
    if (seg[2] === "topics" && seg[4] === "board") return "topic-board";
    if (seg[2] === "intents") return "intent-op";
    if (seg[2] === "drafts") return "drafts";
    if (seg[2] === "boards") {
      if (seg.length === 3 || (seg.length === 4 && !seg[3])) return method === "GET" ? "board-list" : "board-create";
      if (seg.length >= 5) {
        var leaf = seg[4];
        if (leaf === "state") return method === "GET" ? "board-state" : "board-save";
        if (leaf === "visible-range") return "visible-range";
        if (leaf === "intents") return method === "GET" ? "intents" : "intent-create";
        if (leaf === "intent-views") return "intent-views";
        if (leaf === "executions") return "executions";
        if (leaf === "understanding") return "understanding";
        if (leaf === "submissions") return seg.length >= 6 && seg[5] === "acceptance" ? "submission-acceptance" : "submission-send";
        if (leaf === "history") return "board-history";
        if (leaf === "preview") return method === "GET" ? "board-preview" : "preview-position";
        if (leaf === "ledger") return "ledger";
        if (leaf === "results") return "intent-results";
        if (leaf === "material-impact" || leaf === "impact-check") return "impact";
      }
    }
    return "other";
  }

  function describeUrl(raw, method) {
    var out = { method: String(method || "GET").toUpperCase(), path: "<invalid>", kind: "other", boardId: null, topicId: null, attachmentId: null, verify: false, sameOrigin: false };
    var text = raw === null || raw === undefined ? "" : String(raw);
    if (text.slice(0, 5) === "blob:" || text.slice(0, 5) === "data:") { out.path = "<" + text.slice(0, 5).replace(":", "") + ">"; return out; }
    var abs;
    try { abs = new URL(text, location.href); } catch (err) { return out; }
    out.path = abs.pathname.slice(0, 500);
    out.sameOrigin = abs.origin === location.origin;
    out.kind = classify(out.path, out.method);
    var seg = out.path.split("/").filter(Boolean);
    if (seg[1] === "interactive" && seg[2] === "boards" && seg[3]) {
      try { out.boardId = decodeURIComponent(seg[3]); } catch (err) { out.boardId = seg[3]; }
    }
    if (seg[1] === "interactive" && seg[2] === "topics" && seg[3]) {
      try { out.topicId = decodeURIComponent(seg[3]); } catch (err) { out.topicId = seg[3]; }
    }
    if (seg[1] === "attachments" && seg[2]) {
      try { out.attachmentId = decodeURIComponent(seg[2]); } catch (err) { out.attachmentId = seg[2]; }
    }
    if (out.kind === "attachment-content") {
      out.verify = abs.searchParams.get("verify") === "1";
      if (out.verify) out.kind = "attachment-verify";
    }
    return out;
  }

  function makeRequest(transport, method, rawUrl) {
    if (requests.length >= MAX_REQUESTS) { state.requestsDropped += 1; return null; }
    var d = describeUrl(rawUrl, method);
    var rec = { id: ++requestSeq, transport: transport, kind: d.kind, method: d.method, path: d.path, verify: d.verify, boardId: d.boardId, topicId: d.topicId, attachmentId: d.attachmentId, sameOrigin: d.sameOrigin, t0: now(), tResponse: null, tDone: null, status: null, ok: null, bytes: null, outcome: "pending", errorName: null };
    requests.push(rec);
    touchActivity();
    scheduleResponseHook(rec);
    if (cfg.boardId && d.kind === "board-state" && d.method === "GET" && d.boardId === cfg.boardId) {
      markOnce("T2", { requestId: rec.id, boardId: rec.boardId, tIssue: rec.t0, inferredFrom: "configure.boardId", note: "target board-state GET issued (request t0); T3 uses the same request body-read completion" }, "auto", rec.t0);
    }
    return rec;
  }

  // fetch() resolving 发生在原生 Promise 微任务中；响应读取的包装在 Promise 解析后才可能被挂上。
  // 用一个微任务等它（不延后/不改写返回值给应用），并在下一次采样前再次兜底包装已解析的 Response。
  function ensureResponseHooks(res) {
    try {
      if (!res || typeof res !== "object") return;
      var proto = W.Response && W.Response.prototype;
      if (!proto) return;
      var methods = ["json", "text", "arrayBuffer", "blob"];
      if (typeof proto.bytes === "function") methods.push("bytes");
      for (var i = 0; i < methods.length; i += 1) {
        if (typeof proto[methods[i]] === "function" && !proto[methods[i]].__a3Wrapped) patchResponseBody(methods[i], methods[i] === "blob" || methods[i] === "arrayBuffer" || methods[i] === "bytes");
      }
    } catch (err) {}
  }
  function scheduleResponseHook(rec) {
    // 读取器在 Response 到达时由 Promise.then 再包装一次；这里在下一微任务确保包装已完成。
    Promise.resolve().then(ensureResponseHooks).catch(function () {});
  }

  function isPendingRequest(rec) {
    if (rec.tDone !== null) return false;
    return rec.outcome === "pending";
  }

  function errorNameOf(err) { return String(err && err.name || "Error").slice(0, 40); }

  function bodyDone(rec, value) {
    if (!rec || rec.tDone !== null) return;
    rec.tDone = now();
    if (rec.outcome === "pending") rec.outcome = "done";
    if (rec.kind === "attachment-content" || rec.kind === "attachment-verify") {
      if (typeof Blob !== "undefined" && value instanceof Blob) rec.bytes = value.size;
      else if (value && typeof value.byteLength === "number") rec.bytes = value.byteLength;
    } else if (value && typeof value.byteLength === "number") rec.bytes = value.byteLength;
    else if (typeof value === "string" && (rec.kind === "attachment-content")) rec.bytes = value.length;
    touchActivity();
  }

  /* ------------------------------------------------------------------ */
  /* fetch / Response 读取完成 / XHR。不读取正文、不 clone、不改返回值语义    */
  /* ------------------------------------------------------------------ */

  function wrapFetch() {
    var nativeFetch = W.fetch;
    if (typeof nativeFetch !== "function") { instrumentation.fetch = false; return; }
    var wrapped = function fetch(input, init) {
      var method = (init && init.method) || (input && typeof input === "object" && input.method) || "GET";
      var url = typeof input === "string" ? input : input && typeof input === "object" ? (typeof input.url === "string" ? input.url : String(input)) : String(input);
      var rec = null;
      try { rec = makeRequest("fetch", method, url); } catch (err) { rec = null; }
      var promise;
      try { promise = Reflect.apply(nativeFetch, this, arguments); }
      catch (err) { if (rec) { rec.outcome = "threw"; rec.errorName = errorNameOf(err); rec.tResponse = now(); touchActivity(); } throw err; }
      return Promise.resolve(promise).then(function (res) {
        if (rec) {
          rec.tResponse = now();
          try { rec.status = Number(res.status); rec.ok = res.ok === true; } catch (err) {}
          try { responseRecords.set(res, rec); } catch (err) {}
          try { ensureResponseHooks(res); } catch (err) {}
          touchActivity();
        }
        return res;
      }, function (err) {
        if (rec) { rec.tResponse = now(); rec.outcome = "rejected"; rec.errorName = errorNameOf(err); touchActivity(); }
        throw err;
      });
    };
    try { W.fetch = wrapped; instrumentation.fetch = true; } catch (err) { instrumentation.fetch = false; }
  }

  function patchResponseBody(method, readBytes) {
    try {
      var proto = W.Response && W.Response.prototype;
      if (!proto || typeof proto[method] !== "function" || proto[method].__a3Wrapped) return;
      var orig = proto[method];
      var wrapper = function () {
        var resp = this;
        var rec = responseRecords.get(resp) || null;
        var owner = rec && rec.attachmentId ? rec.attachmentId : "";
        var raw;
        try { raw = Reflect.apply(orig, resp, arguments); } catch (err) { if (rec) { rec.tDone = now(); rec.outcome = "error"; rec.errorName = errorNameOf(err); touchActivity(); } throw err; }
        if (!rec) return raw;
        raw.then(function (value) {
          if (method === "blob" && owner && value && typeof value === "object") { try { blobOwners.set(value, owner); } catch (err) {} }
          bodyDone(rec, readBytes ? value : null);
        }, function (err) {
          if (rec.tDone !== null) return;
          rec.tDone = now();
          rec.outcome = "error";
          rec.errorName = errorNameOf(err);
          touchActivity();
        });
        return raw;
      };
      wrapper.__a3Wrapped = true;
      proto[method] = wrapper;
    } catch (err) {}
  }

  function wrapXhr() {
    try {
      var proto = W.XMLHttpRequest && W.XMLHttpRequest.prototype;
      if (!proto || typeof proto.open !== "function" || typeof proto.send !== "function") { instrumentation.xhr = false; return; }
      var origOpen = proto.open;
      var origSend = proto.send;
      proto.open = function (method, url) {
        var meta = { method: method, url: url, rec: null };
        this.__a3OpeningMeta = meta;
        if (!this.__a3OpeningHooked) {
          this.__a3OpeningHooked = true;
          var xhr = this;
          xhr.addEventListener("readystatechange", function () {
            var m = xhr.__a3OpeningMeta;
            if (!m || !m.rec) return;
            if (xhr.readyState >= 2) {
              if (m.rec.tResponse === null) { m.rec.tResponse = now(); touchActivity(); }
              if (xhr.readyState === 4) m.rec.status = Number(xhr.status) || 0;
            }
          });
          xhr.addEventListener("loadend", function () {
            var m = xhr.__a3OpeningMeta;
            if (!m || !m.rec || m.rec.tDone !== null) return;
            if (m.rec.tResponse === null) m.rec.tResponse = now();
            m.rec.tDone = now();
            m.rec.status = Number(xhr.status) || 0;
            m.rec.ok = m.rec.status >= 200 && m.rec.status < 300;
            m.rec.outcome = m.rec.status > 0 ? "done" : "error";
            touchActivity();
          });
        }
        return Reflect.apply(origOpen, this, arguments);
      };
      proto.send = function () {
        try {
          var meta = this.__a3OpeningMeta;
          if (meta && !meta.rec) { meta.rec = makeRequest("xhr", meta.method, meta.url); }
        } catch (err) {}
        return Reflect.apply(origSend, this, arguments);
      };
      instrumentation.xhr = true;
    } catch (err) { instrumentation.xhr = false; }
  }

  function wrapObjectUrls() {
    try {
      var Url = W.URL;
      var origCreate = Url && Url.createObjectURL;
      if (typeof origCreate !== "function") { instrumentation.objectUrl = false; return; }
      Url.createObjectURL = function (obj) {
        var url = Reflect.apply(origCreate, this, arguments);
        try {
          var owner = obj && typeof obj === "object" ? blobOwners.get(obj) || "" : "";
          if (urlOwners.size >= MAX_URLS) urlOwners.clear();
          urlOwners.set(url, { tag: "b" + (++urlTagSeq), attachmentId: owner || null });
        } catch (err) {}
        return url;
      };
      instrumentation.objectUrl = true;
    } catch (err) { instrumentation.objectUrl = false; }
  }

  wrapFetch();
  patchResponseBody("json", false);
  patchResponseBody("text", false);
  patchResponseBody("arrayBuffer", true);
  patchResponseBody("blob", true);
  if (W.Response && W.Response.prototype && typeof W.Response.prototype.bytes === "function") patchResponseBody("bytes", true);
  wrapXhr();
  wrapObjectUrls();

  /* ------------------------------------------------------------------ */
  /* MutationObserver + 仅活跃时的 rAF：DOM 观察、被动加载、可见性判定       */
  /* ------------------------------------------------------------------ */

  try {
    if (typeof W.MutationObserver === "function") {
      observer = new W.MutationObserver(function () { state.mutations += 1; state.observerDirty = true; state.lastMutation = now(); });
      observer.observe(document.documentElement || document, { childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style", "src", "data-card-id", "data-card-state", "data-cover", "data-image-detail", "data-preview-state", "data-image-state", "data-topic-id", "data-board-id", "data-switch-phase", "inert", "data-li-card-count"] });
      instrumentation.mutationObserver = true;
    }
  } catch (err) { instrumentation.mutationObserver = false; }

  W.addEventListener("qio:interactive:view-all", function () { if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "qio-event", name: "view-all" }); });
  W.addEventListener("qio:interactive:locate-card", function () { if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "qio-event", name: "locate-card" }); });
  W.addEventListener("qio:interactive:pan-view", function () { if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "qio-event", name: "pan-view" }); });

  function rectOf(el) {
    var r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
  }
  function roundRect(r) {
    return { left: Math.round(r.left * 100) / 100, top: Math.round(r.top * 100) / 100, width: Math.round(r.width * 100) / 100, height: Math.round(r.height * 100) / 100 };
  }
  function overlapArea(a, b) {
    var w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    var h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return w > 0 && h > 0 ? w * h : 0;
  }
  function styleAllows(el) {
    try {
      var s = W.getComputedStyle(el);
      return !!s && s.display !== "none" && s.visibility !== "hidden" && Number(s.opacity) !== 0;
    } catch (err) { return true; }
  }
  // FORMAL measurement is purely passive: no decode(), createImageBitmap(), drawImage or pixel read.
  // complete + natural dimensions + positive rendered rect is a load/visibility floor, not proof of
  // final decode/raster/composition or an on-screen paint.
  function isImagePassivelyReady(img) {
    if (!img || !img.isConnected) return false;
    if (!img.complete) return false;
    if (img.naturalWidth <= 0) return false;
    if (img.naturalHeight <= 0) return false;
    var rect = img.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function passiveImagePhase(img) {
    if (!img) return "no-element";
    if (!img.isConnected) return "disconnected";
    if (!img.complete) return "loading";
    if (img.naturalWidth <= 0 || img.naturalHeight <= 0) return "invalid-or-failed";
    var rect = rectOf(img);
    if (!(rect.width > 0 && rect.height > 0)) return "zero-image-rect";
    return "loaded-passive-visibility";
  }

  // Active decode is an explicitly opt-in DIAGNOSTIC, never enabled by the formal defaults.
  // getDecodeState allows at most one in-flight decode Promise per element and current source.
  // A source switch replaces the entry; late old Promise settlement cannot touch the new entry.
  function getDecodeState(img) {
    if (!cfg.diagnosticDecode) return { src: "", state: "disabled-formal-passive", promise: null, superseded: false };
    var src = img.currentSrc || img.src || "";
    if (!src) return { src: "", state: "missing-src", promise: null, superseded: false };
    var previous = decodeStates.get(img);
    if (previous && previous.src === src) return previous;
    if (previous) previous.superseded = true;
    var entry = { src: src, state: "pending", promise: null, superseded: false };
    decodeStates.set(img, entry);
    decodeEntries.push(entry);
    if (typeof img.decode !== "function") { entry.state = "unsupported"; return entry; }
    var raw;
    diagnosticDecodeCalls += 1;
    try { raw = img.decode(); } catch (err) { entry.state = "failed"; return entry; }
    if (!raw || typeof raw.then !== "function") { entry.state = "ready"; return entry; }
    try {
      entry.promise = raw.then(function () {
        if (decodeStates.get(img) === entry && entry.src === src) entry.state = "ready";
      }, function () {
        if (decodeStates.get(img) === entry && entry.src === src) entry.state = "failed";
      });
    } catch (err) { entry.state = "failed"; }
    return entry;
  }

  function imageStateOfCard(el, cardRect, viewportRect) {
    var stateName = el.getAttribute("data-card-state") || "";
    var cover = el.getAttribute("data-cover") === "1";
    var isImage = cover || stateName === "image-detail";
    if (!isImage) return { image: false, ready: false, reason: "non-image-or-editing", stateName: stateName };
    var img = null;
    var selector = "";
    if (stateName === "image-detail") { img = el.querySelector('img[data-im="card-image-detail-img"]'); selector = 'article[data-im="card"] img[data-im="card-image-detail-img"]'; }
    else { img = el.querySelector('img[data-im="card-cover-img"]'); selector = 'article[data-im="card"] img[data-im="card-cover-img"]'; }
    if (!img) {
      var shared = el.querySelector('canvas[data-im="card-cover-img"]');
      return { image: true, ready: false, imgSelector: selector, srcKind: "none", attachmentId: null, decoded: "no-element", complete: false, naturalWidth: 0, naturalHeight: 0, visible: false, reason: shared ? "canvas-cover-route-unsupported" : "image-element-not-mounted", stateName: stateName };
    }
    var src = img.getAttribute("src") || "";
    var srcKind = src.indexOf("blob:") === 0 ? "blob" : src.indexOf("data:") === 0 ? "data" : src ? "url" : "none";
    var owner = srcKind === "blob" ? urlOwners.get(src) || null : null;
    var complete = img.complete === true;
    var nw = Number(img.naturalWidth) || 0;
    var nh = Number(img.naturalHeight) || 0;
    var ir = rectOf(img);
    var styleVisible = styleAllows(img);
    var passiveReady = isImagePassivelyReady(img);
    var visible = styleVisible && ir.width > 0 && ir.height > 0 && overlapArea(cardRect, viewportRect) > 0 && overlapArea(ir, viewportRect) > 0 && overlapArea(ir, cardRect) > 0;
    var detailReady = stateName !== "image-detail" || Boolean(el.querySelector('[data-im="card-image-detail"][data-image-state="ready"]'));
    var ready = passiveReady && visible && detailReady;
    var diagnostic = "not-run-formal-passive";
    var diagnosticPending = false;
    if (cfg.diagnosticDecode && img.isConnected && complete && nw > 0 && nh > 0) {
      var diag = getDecodeState(img);
      diagnostic = diag.state;
      diagnosticPending = diag.state === "pending";
    }
    // Existing consumers look at information only. "loaded" is a passive image-element phase;
    // the optional diagnostic field records a separate explicit decode check.
    return { image: true, loaded: passiveReady, ready: ready, imgSelector: selector, srcKind: srcKind, srcTag: owner ? owner.tag : null, attachmentId: owner ? owner.attachmentId : null, loadedPhase: passiveImagePhase(img), diagnostic: diagnostic, diagnosticPending: diagnosticPending, complete: complete, naturalWidth: nw, naturalHeight: nh, visible: visible, detailReady: detailReady, reason: ready ? "passive-loaded-and-visible" : !complete ? "not-complete" : nw <= 0 || nh <= 0 ? "invalid-or-failed-image" : !passiveReady ? "zero-image-rect-or-disconnected" : !visible ? "not-visible" : "detail-not-ready", stateName: stateName };
  }

  function inspectCard(el, viewportRect) {
    var r = rectOf(el);
    var visible = styleAllows(el) && r.width > 0 && r.height > 0 && overlapArea(r, viewportRect) > 0.5;
    var info = { id: el.getAttribute("data-card-id") || "", stateName: el.getAttribute("data-card-state") || "", visible: visible, rect: roundRect(r), inert: Boolean(el.closest && el.closest("[inert]")), image: null };
    // Only interpret image state for visible cards; formal path adds no active work for off-screen cards.
    if (visible) info.image = imageStateOfCard(el, r, viewportRect);
    return info;
  }

  function compactCards(cards) {
    return cards.map(function (c) {
      var out = { cardId: c.id, state: c.stateName, visible: c.visible };
      if (c.image) { out.image = c.image.image; out.ready = c.image.ready; out.loaded = c.image.loaded; out.loadedPhase = c.image.loadedPhase; out.diagnostic = c.image.diagnostic; out.attachmentId = c.image.attachmentId; out.srcKind = c.image.srcKind; out.naturalWidth = c.image.naturalWidth; out.naturalHeight = c.image.naturalHeight; out.reason = c.image.reason; }
      return out;
    });
  }

  function stopLoop(phase) {
    if (frameHandle !== null && typeof W.cancelAnimationFrame === "function") { W.cancelAnimationFrame(frameHandle); }
    frameHandle = null;
    state.loopActive = false;
    if (phase) state.phase = phase;
  }

  function tick() {
    if (!state.loopActive) return;
    frameHandle = null;
    state.samples += 1;
    var t = now();
    try { sample(t); } catch (err) { state.lastError = "sample:" + String(err && err.name || "Error"); }
    if (!state.loopActive) return;
    var elapsed = t - (state.startedAt === null ? t : state.startedAt);
    if (elapsed > cfg.maxDurationMs || state.samples > cfg.maxFrames) {
      state.timeoutReason = state.samples > cfg.maxFrames ? "maxFrames" : "maxDurationMs";
      if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "stop", reason: "timeout", timeoutReason: state.timeoutReason, samples: state.samples });
      stopLoop("timeout");
      return;
    }
    if (typeof W.requestAnimationFrame === "function") frameHandle = W.requestAnimationFrame(tick);
  }

  function sample(t) {
    var vp = document.querySelector('[data-im="interactive-stage"] .board-viewport') || document.querySelector(".board-viewport");
    if (!vp) { state.lastProgress = { t: t, stage: "no-viewport" }; return; }
    if (state.unscopedFirstViewportAt === null) {
      state.unscopedFirstViewportAt = t;
      state.unscopedFirstViewport = { t: t, cardElementCount: document.querySelectorAll("article[data-im=card], article[data-im='card']").length };
      if (frames.length < MAX_FRAMES) frames.push({ t: t, kind: "dom.firstViewportUnscoped", rect: roundRect(rectOf(vp)), stage: true });
    }
    var vpRect = rectOf(vp);
    if (!(vpRect.width > 0 && vpRect.height > 0)) { state.lastProgress = { t: t, stage: "zero-viewport" }; return; }
    var stage = vp.closest('[data-im="interactive-stage"]') || document.querySelector('[data-im="interactive-stage"]');
    var boardId = stage ? stage.getAttribute("data-board-id") || "" : "";
    var topicId = stage ? stage.getAttribute("data-topic-id") || "" : "";
    var inert = Boolean((stage && (stage.inert === true || stage.hasAttribute("inert"))) || vp.closest("[inert]"));
    var switchPhase = stage ? stage.getAttribute("data-switch-phase") || null : null;
    var scopeOk = (!cfg.boardId || boardId === cfg.boardId) && (!cfg.topicId || topicId === cfg.topicId);
    var surface = vp.querySelector(".board-surface");
    var transform = surface ? (surface.style.transform || W.getComputedStyle(surface).transform || "") : "";
    var liteCanvas = vp.querySelector('canvas[data-im="board-lite-canvas"]');
    var litePainted = liteCanvas ? Number(liteCanvas.getAttribute("data-li-card-count")) || 0 : 0;
    var obs = { boardId: boardId, topicId: topicId, scopeOk: scopeOk, inert: inert, switchPhase: switchPhase, transform: transform.slice(0, 240), viewportRect: roundRect(vpRect) };
    var prevObs = state.lastObserved;
    if (!prevObs || prevObs.boardId !== boardId || prevObs.topicId !== topicId || prevObs.scopeOk !== scopeOk || prevObs.inert !== inert || prevObs.transform !== transform || prevObs.litePainted !== litePainted) {
      state.lastObserved = { boardId: boardId, topicId: topicId, scopeOk: scopeOk, inert: inert, transform: transform, litePainted: litePainted };
      state.lastView = { t: t, transform: transform, viewportRect: roundRect(vpRect) };
      if (frames.length < MAX_FRAMES) frames.push({ t: t, kind: "view-or-scope", boardId: boardId, topicId: topicId, scopeOk: scopeOk, inert: inert, switchPhase: switchPhase, transform: transform.slice(0, 240), litePainted: litePainted });
      if (!prevObs || prevObs.transform !== transform) touchActivity();
    }
    if (!scopeOk) { state.lastProgress = { t: t, stage: "scope-mismatch", boardId: boardId, topicId: topicId }; return; }
    if (boardId) {
      if (!autoFired.T2) {
        var firstTargetReq = null;
        for (var ri = 0; ri < requests.length; ri += 1) {
          var rr = requests[ri];
          if (rr.kind === "board-state" && rr.method === "GET" && rr.boardId === boardId && (firstTargetReq === null || rr.t0 < firstTargetReq.t0)) firstTargetReq = rr;
        }
        if (firstTargetReq) {
          state.t2 = markOnce("T2", { requestId: firstTargetReq.id, boardId: boardId, tIssue: firstTargetReq.t0, inferredFrom: cfg.boardId ? "configure.boardId" : "observed-stage-boardId", note: "first observed target board-state GET issued (request t0); earlier default-board GETs remain in requests only" }, "auto", firstTargetReq.t0);
        }
      }
      if (autoFired.T2 && !autoFired.T3) {
        var wantReqId = null;
        for (var rk = 0; rk < marks.length; rk += 1) if (marks[rk].name === "T2" && marks[rk].source === "auto" && marks[rk].detail) { wantReqId = marks[rk].detail.requestId; break; }
        for (var rq = 0; rq < requests.length; rq += 1) {
          var rr2 = requests[rq];
          if (rr2.id === wantReqId && rr2.tDone !== null) {
            state.t3 = markOnce("T3", { requestId: rr2.id, boardId: rr2.boardId, tIssue: rr2.t0, tResponse: rr2.tResponse, tBodyDone: rr2.tDone, status: rr2.status, bodyBytes: rr2.bytes, outcome: rr2.outcome, note: "target state response body consumed (browser clock); this is body-read completion, not the later rAF discovery time; Vue data landing must be checked against later view-or-scope/requests" }, "auto", rr2.tDone);
            break;
          }
        }
      }
    }
    if (!autoFired.T4) {
      markOnce("T4", { boardId: boardId, topicId: topicId, viewportRect: roundRect(vpRect), surfaceTransform: transform.slice(0, 240), litePainted: litePainted, note: "first rAF sample with mounted .board-viewport and non-zero rect; full card vs lite canvas noted" });
    }
    var cardEls = vp.querySelectorAll('article[data-im="card"][data-card-id]');
    var all = [];
    var visibleCards = [];
    for (var ci = 0; ci < cardEls.length; ci += 1) {
      var info = inspectCard(cardEls[ci], vpRect);
      all.push(info);
      if (info.visible && !info.inert) visibleCards.push(info);
    }
    var visibleIds = visibleCards.map(function (c) { return c.id; });
    if (!autoFired.T5 && !inert && visibleCards.length > 0) {
      markOnce("T5", { boardId: boardId, topicId: topicId, visibleCardIds: visibleIds, cards: compactCards(visibleCards).slice(0, 80), fullCardElementCount: all.length, litePainted: litePainted, note: "first rAF with positive-area visible full cards outside inert stage" });
      if (cfg.targetAttachmentIds.length === 0 && cfg.autoTargets) {
        var imageCards = visibleCards.filter(function (c) { return c.image && c.image.image === true; });
        var frozenAtts = [];
        for (var fa = 0; fa < imageCards.length; fa += 1) { var aid = imageCards[fa].image.attachmentId; if (aid && frozenAtts.indexOf(aid) < 0) frozenAtts.push(aid); }
        state.targets = { mode: "auto", source: "auto-first-batch", frozenAt: t, cardIds: visibleIds.slice(), imageCardIds: imageCards.map(function (c) { return c.id; }), attachmentIds: frozenAtts, mappedAttachmentByCard: Object.create(null), note: "frozen at T5; includes only full-card DOM; lite canvas cards are not attributable" };
        for (var fm = 0; fm < imageCards.length; fm += 1) state.targets.mappedAttachmentByCard[imageCards[fm].id] = imageCards[fm].image.attachmentId || null;
        if (imageCards.length === 0) { state.noImageTargets = true; state.noImageReason = "auto-first-batch-had-no-image-card"; }
      }
    }
    if (!state.targets && cfg.targetAttachmentIds.length > 0) {
      state.targets = { mode: "configured", source: "configure", frozenAt: state.startedAt, attachmentIds: cfg.targetAttachmentIds.slice(), cardIds: [], mappedAttachmentByCard: Object.create(null) };
    }
    var targets = state.targets;
    var targetApproach = { t: t, allReady: false, readyIds: [], targetImageCount: 0, statuses: [] };
    var loadStillPending = 0;
    var diagnosticPending = 0;
    if (targets) {
      if (targets.mode === "configured") {
        targetApproach.targetImageCount = targets.attachmentIds.length;
        for (var ti = 0; ti < targets.attachmentIds.length; ti += 1) {
          var want = targets.attachmentIds[ti];
          var holders = visibleCards.filter(function (c) { return c.image && c.image.image === true && c.image.attachmentId === want; });
          var readyHolder = null;
          for (var hi = 0; hi < holders.length; hi += 1) {
            if (!holders[hi].image.loaded) loadStillPending += 1;
            if (holders[hi].image.diagnostic === "pending") diagnosticPending += 1;
            if (holders[hi].image.ready) { readyHolder = holders[hi]; break; }
          }
          if (readyHolder) targetApproach.readyIds.push(want);
          var existAny = holders.length > 0;
          var unmappedVisible = visibleCards.some(function (c) { return c.image && c.image.image === true && !c.image.attachmentId; });
          targetApproach.statuses.push({ attachmentId: want, ready: Boolean(readyHolder), cardId: readyHolder ? readyHolder.id : (holders[0] ? holders[0].id : null), state: readyHolder ? "ready" : existAny ? (holders[0].image.reason || "waiting") : unmappedVisible ? "waiting-or-unmapped-cards-visible" : "not-visible-or-not-observed" });
        }
        targetApproach.allReady = targetApproach.readyIds.length === targets.attachmentIds.length;
        for (var tc = 0; tc < visibleCards.length; tc += 1) {
          var vcImg = visibleCards[tc].image;
          if (vcImg && vcImg.image === true && vcImg.attachmentId) targets.mappedAttachmentByCard[visibleCards[tc].id] = vcImg.attachmentId;
        }
      } else if (targets.mode === "auto") {
        targetApproach.targetImageCount = targets.imageCardIds.length;
        var allReady = true;
        for (var ai = 0; ai < targets.imageCardIds.length; ai += 1) {
          var cid = targets.imageCardIds[ai];
          var holder = null;
          for (var vi = 0; vi < visibleCards.length; vi += 1) if (visibleCards[vi].id === cid) { holder = visibleCards[vi]; break; }
          if (!holder) {
            // 目标卡可能仍挂载但不在视口，或已被 culling/重排卸载：检查全量已挂载卡以区分。
            var mounted = null;
            for (var ma = 0; ma < all.length; ma += 1) if (all[ma].id === cid) { mounted = all[ma]; break; }
            if (mounted && mounted.image) {
              if (!mounted.image.loaded) loadStillPending += 1;
              if (mounted.image.diagnostic === "pending") diagnosticPending += 1;
            }
            targetApproach.statuses.push({ cardId: cid, ready: false, state: mounted ? "not-visible" : "not-mounted" });
            allReady = false;
            continue;
          }
          if (holder.image && !holder.image.loaded) loadStillPending += 1;
          if (holder.image && holder.image.diagnostic === "pending") diagnosticPending += 1;
          if (holder.image && holder.image.ready) { targetApproach.readyIds.push(cid); targetApproach.statuses.push({ cardId: cid, attachmentId: holder.image.attachmentId, ready: true, state: "ready" }); }
          else { allReady = false; targetApproach.statuses.push({ cardId: cid, attachmentId: holder.image ? holder.image.attachmentId : null, ready: false, state: holder.image ? holder.image.reason : "no-image" }); }
        }
        targetApproach.allReady = allReady && targets.imageCardIds.length > 0;
        if (targets.imageCardIds.length === 0) { state.noImageTargets = true; state.noImageReason = "auto-first-batch-had-no-image-card"; }
      }
    }
    state.loadPending = loadStillPending;
    state.diagnosticDecodePending = diagnosticPending;
    state.diagnosticDecodeCalls = diagnosticDecodeCalls;
    state.lastProgress = { t: t, allReady: targetApproach.allReady, readyCount: targetApproach.readyIds.length, targetImageCount: targetApproach.targetImageCount, statuses: targetApproach.statuses, loadPending: loadStillPending, diagnosticDecodePending: diagnosticPending, diagnosticDecodeCalls: diagnosticDecodeCalls };
    if (targets && targetApproach.readyIds.length > 0 && !autoFired.T7) {
      var firstReady = compactCards(visibleCards.filter(function (c) { return (targets.mode === "auto" && targetApproach.readyIds.indexOf(c.id) >= 0) || (targets.mode === "configured" && targetApproach.readyIds.indexOf(c.image && c.image.attachmentId) >= 0 && c.image && c.image.ready); }));
      markOnce("T7", { readyCount: targetApproach.readyIds.length, firstReady: firstReady.slice(0, 12), criteria: "formal passive: HTMLImageElement connected && complete && naturalWidth>0 && naturalHeight>0 && positive rendered rect/visibility/intersection; loaded-and-visible observation only, not final decode/raster/compositing proof; native-img full cards", activeDecode: cfg.diagnosticDecode, t5WasAt: autoFired.T5 ? state.t5 : null });
    }
    if (targetApproach.allReady && targetApproach.targetImageCount > 0) {
      if (state.allReadySince === null) state.allReadySince = t;
      state.allReadyFrames += 1;
      if (!autoFired.T8 && state.allReadyFrames >= cfg.stableFrames) {
        markOnce("T8", { targetImageCount: targetApproach.targetImageCount, readyCount: targetApproach.readyIds.length, stableFrames: state.allReadyFrames, criteria: "formal passive: all target native-img cards loaded-and-visible for consecutive rAF samples; not final decode/raster/composite proof", activeDecode: cfg.diagnosticDecode, targets: copyPlain(targets.mappedAttachmentByCard || {}) });
      }
    } else if (targetApproach.targetImageCount > 0) {
      state.allReadySince = null;
      state.allReadyFrames = 0;
    } else if (state.noImageTargets && targets && !autoFired.T8) {
      markOnce("T8", { empty: true, targetImageCount: 0, reason: state.noImageReason || "no-image-target", note: "vacuous completion; verify fixture actually contains target visible images" });
      state.allReadySince = t;
    }
    var sig = JSON.stringify([boardId, topicId, inert, transform, visibleIds, targetApproach.readyIds, targetApproach.statuses, loadStillPending, diagnosticPending, litePainted]);
    if (sig !== lastSampleSig) { lastSampleSig = sig; touchActivity(); }
    var readyNow = targetApproach.readyIds.length;
    if (state.observerDirty || frames.length === 0 || t - lastHeartbeat >= cfg.heartbeatMs) {
      state.observerDirty = false;
      if (t - lastHeartbeat >= cfg.heartbeatMs || frames.length === 0) {
        lastHeartbeat = t;
        var event = { t: t, kind: "sample", boardId: boardId, topicId: topicId, scopeOk: scopeOk, inert: inert, transform: transform.slice(0, 240), visibleCount: visibleCards.length, visibleCardIds: visibleIds.slice(0, 40), targetReady: readyNow, targetImageCount: targetApproach.targetImageCount, loadPending: loadStillPending, diagnosticDecodePending: diagnosticPending, litePainted: litePainted };
        if (!pushBounded(frames, event, MAX_FRAMES)) state.storedFramesDropped += 1;
      }
    }
    // T9：初始后台工作稳定。必须有 T5，T8（或空集记录）；无在途 fetch/XHR、正式被动加载不待定、
    // 采样签名/请求进出/目标稳定后至少 idleMs 未变。
    if (autoFired.T4 && autoFired.T5 && autoFired.T8 && (targetApproach.allReady || state.noImageTargets)) {
      var pending = 0;
      for (var pi = 0; pi < requests.length; pi += 1) if (isPendingRequest(requests[pi])) pending += 1;
      if (pending === 0 && loadStillPending === 0 && diagnosticPending === 0 && state.lastActivity !== null && t - state.lastActivity >= cfg.idleMs) {
        markOnce("T9", { idleMs: cfg.idleMs, pendingRequests: pending, loadPending: loadStillPending, diagnosticDecodePending: diagnosticPending, samples: state.samples, note: "T8 stable, no pending tracked fetch/XHR, no pending formal passive image loads or opted-in diagnostic checks, sampled state quiet for idleMs" });
        if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "stop", reason: "settled" });
        stopLoop("settled");
      }
    }
  }

  function startInternal() {
    if (state.loopActive) return false;
    if (cfg.targetAttachmentIds.length > 0 && !state.targets) state.targets = { mode: "configured", source: "configure", frozenAt: now(), attachmentIds: cfg.targetAttachmentIds.slice(), cardIds: [], mappedAttachmentByCard: Object.create(null) };
    state.loopActive = true;
    state.phase = "opening";
    state.startedAt = now();
    state.lastActivity = state.startedAt;
    lastSampleSig = "";
    if (typeof W.requestAnimationFrame !== "function") { state.phase = "timeout"; state.loopActive = false; state.timeoutReason = "no-requestAnimationFrame"; return false; }
    frameHandle = W.requestAnimationFrame(tick);
    return true;
  }

  function resetInternal(keepConfig) {
    stopLoop();
    if (frameHandle !== null && typeof W.cancelAnimationFrame === "function") { try { W.cancelAnimationFrame(frameHandle); } catch (err) {} frameHandle = null; }
    marks.length = 0; inputs.length = 0; requests.length = 0; frames.length = 0;
    autoFired = Object.create(null);
    requestSeq = 0; urlTagSeq = 0; lastSampleSig = ""; lastHeartbeat = 0;
    responseRecords = new WeakMap(); blobOwners = new WeakMap(); urlOwners.clear(); decodeStates = new WeakMap(); decodeEntries = []; diagnosticDecodeCalls = 0;
    state = freshState();
    if (!keepConfig) cfg = copyPlain(defaults);
    if (cfg.targetAttachmentIds.length > 0) state.targets = { mode: "configured", source: "configure", frozenAt: null, attachmentIds: cfg.targetAttachmentIds.slice(), cardIds: [], mappedAttachmentByCard: Object.create(null) };
    return copyPlain({ ok: true, phase: state.phase, config: cfg, autoMarks: Object.keys(autoFired), targets: state.targets ? copyPlain(state.targets) : null });
  }

  function configure(patch) {
    if (!patch || typeof patch !== "object") return { ok: false, reason: "invalid_patch" };
    var running = state.loopActive || state.phase === "opening" || state.phase === "settled" || state.phase === "timeout";
    var next = copyPlain(cfg);
    if (Array.isArray(patch.targetAttachmentIds)) {
      var ids = [];
      for (var i = 0; i < patch.targetAttachmentIds.length; i += 1) {
        var raw = patch.targetAttachmentIds[i];
        if (typeof raw !== "string" && typeof raw !== "number") return { ok: false, reason: "attachment_ids_must_be_strings" };
        var id = String(raw).trim();
        if (id && ids.indexOf(id) < 0) ids.push(id.slice(0, 200));
      }
      next.targetAttachmentIds = ids;
    }
    if (patch.boardId !== undefined) next.boardId = String(patch.boardId === null ? "" : patch.boardId).trim().slice(0, 200);
    if (patch.topicId !== undefined) next.topicId = String(patch.topicId === null ? "" : patch.topicId).trim().slice(0, 200);
    var bools = ["autoTargets", "autoResetOnEntry", "diagnosticDecode"];
    for (var bi = 0; bi < bools.length; bi += 1) if (patch[bools[bi]] !== undefined) next[bools[bi]] = patch[bools[bi]] === true;
    var nums = { stableFrames: 1, idleMs: 0, heartbeatMs: 50, maxDurationMs: 500, maxFrames: 10 };
    for (var key in nums) if (Object.prototype.hasOwnProperty.call(patch, key)) {
      var n = Number(patch[key]);
      if (Number.isFinite(n) && n >= nums[key]) next[key] = Math.floor(n);
    }
    var targetChanged = JSON.stringify([next.targetAttachmentIds, next.autoTargets]) !== JSON.stringify([cfg.targetAttachmentIds, cfg.autoTargets]);
    if (running && next.diagnosticDecode !== cfg.diagnosticDecode) return { ok: false, reason: "diagnostic_mode_locked_while_running_use_reset" };
    if (running && targetChanged) return { ok: false, reason: "targets_locked_after_start_use_reset" };
    cfg = next;
    if (!running && cfg.targetAttachmentIds.length > 0) state.targets = { mode: "configured", source: "configure", frozenAt: null, attachmentIds: cfg.targetAttachmentIds.slice(), cardIds: [], mappedAttachmentByCard: Object.create(null) };
    if (!running && cfg.targetAttachmentIds.length === 0) state.targets = null;
    return { ok: true, config: copyPlain(cfg) };
  }

  function buildSnapshot() {
    var t0 = state.t0;
    var auto = copyPlain(autoFired);
    var names = Object.keys(autoFired);
    var firstMarks = {};
    for (var mi = 0; mi < marks.length; mi += 1) { var rm = marks[mi]; if (!(rm.name in firstMarks) && rm.source === "auto") firstMarks[rm.name] = rm.t; }
    var boardStateRequests = requests.filter(function (r) { return r.kind === "board-state" && r.method === "GET"; }).map(function (r) { return { id: r.id, boardId: r.boardId, tIssue: r.t0, tResponse: r.tResponse, tDone: r.tDone, status: r.status, outcome: r.outcome, bytes: r.bytes, pending: isPendingRequest(r) }; });
    var targetBoard = cfg.boardId ? boardStateRequests.filter(function (r) { return r.boardId === cfg.boardId; }) : [];
    var derived = null;
    if (t0 !== null && t0 !== undefined) {
      derived = { t0: t0, marksFromT0Ms: {} };
      for (var ni = 0; ni < marks.length; ni += 1) {
        var marker = marks[ni];
        if (marker.name === "T0") continue;
        if (Object.prototype.hasOwnProperty.call(derived.marksFromT0Ms, marker.name)) continue;
        derived.marksFromT0Ms[marker.name] = Math.round((marker.t - t0) * 1000) / 1000;
      }
      derived.boardStateRequests = boardStateRequests; derived.t2 = state.t2; derived.t3 = state.t3; derived.t2ToT3Ms = state.t2 !== null && state.t3 !== null ? Math.round((state.t3 - state.t2) * 1000) / 1000 : null;
      if (cfg.boardId) derived.configuredBoardStateRequestIds = targetBoard.map(function (r) { return r.id; });
      derived.pendingRequests = requests.filter(isPendingRequest).map(function (r) { return r.id; });
    }
    var snap = {
      schema: "qio-a3-opening-probe/2",
      version: VERSION,
      measurementMode: cfg.diagnosticDecode ? "diagnostic-active-decode" : "formal-passive-load-and-visibility",
      readinessBoundary: cfg.diagnosticDecode
        ? "Diagnostic decode() success is separate from passive visibility; it does not establish rasterization, composition or painted display either."
        : "Formal T7/T8 observe image-element load + rendered geometry/visibility. They do not call decode()/createImageBitmap() or read pixels, and do not establish exact browser decode completion, rasterization, compositing or on-screen presentation.",
      diagnosticDecode: { enabled: cfg.diagnosticDecode, calls: diagnosticDecodeCalls, entries: decodeEntries.map(function (e) { return { srcKind: e.src.indexOf("blob:") === 0 ? "blob" : e.src.indexOf("data:") === 0 ? "data" : e.src ? "url" : "none", state: e.state, superseded: e.superseded, hasPromise: Boolean(e.promise) }; }) },
      recordedAt: now(),
      clock: { base: "performance.now", unit: "ms", timeOrigin: typeof clock.timeOrigin === "number" ? clock.timeOrigin : null },
      note: "All t/t0/tResponse/tDone/recordedAt values come from the same window.performance.now clock. No disk writes or console logging.",
      config: copyPlain(cfg),
      instrumentation: copyPlain(instrumentation),
      state: copyPlain(state),
      autoMarks: names,
      marks: copyPlain(marks),
      requests: copyPlain(requests),
      inputs: copyPlain(inputs),
      frames: copyPlain(frames),
      derived: derived,
      limits: { maxMarks: MAX_MARKS, maxInputs: MAX_INPUTS, maxRequests: MAX_REQUESTS, maxFrames: MAX_FRAMES }
    };
    return snap;
  }

  var api = {
    __version: VERSION,
    mark: function (name, detail) { return addMark(name, detail, "manual"); },
    configure: configure,
    reset: function (options) { return resetInternal(!(options && options.config === false)); },
    start: function () { if (state.loopActive) return false; if (state.startedAt === null) state.startedAt = now(); state.t0 = state.t0 === null ? state.startedAt : state.t0; return startInternal(); },
    stop: function () { stopLoop("stopped"); if (frames.length < MAX_FRAMES) frames.push({ t: now(), kind: "stop", reason: "api.stop" }); return true; },
    snapshot: function () { return buildSnapshot(); },
    export: function () { return JSON.stringify(buildSnapshot()); },
    now: now,
    get phase() { return state.phase; },
    get config() { return copyPlain(cfg); },
    get marks() { return copyPlain(marks); },
    get requests() { return copyPlain(requests); },
    get frames() { return copyPlain(frames); },
    get inputs() { return copyPlain(inputs); }
  };
  W.__A3_OPENING = api;
})();
