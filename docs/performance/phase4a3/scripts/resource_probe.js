/*
 * QIO Phase 4A3 资源生命周期探针（独立初始化脚本；不是 QIO 生产代码）。
 *
 * 用法（由 Lead 在启动浏览器后、进入互动板前注入；本脚本自身不启动任何东西）：
 *   await context.add_init_script(path="docs/performance/phase4a3/scripts/resource_probe.js")
 *   // 或者对已打开页面执行该文件源码（必须在 QIO 首次 createObjectURL/createImageBitmap 之前注入，才能覆盖全量）
 *
 * 只做内存统计：不输出日志、不写 DOM、不设定时器、不发网络请求、不改任何返回值/参数。
 * 暴露非枚举的 window.__A3_RESOURCES:
 *   snapshot()   返回当前只读快照（普通对象，可直接 JSON.stringify）
 *   reset()      只清累计计数器与耗时聚合；仍在活跃的 URL/开放位图估算等“当前状态”保留
 *   export()     返回 snapshot 的 JSON 字符串（不落盘；由 Lead 用 page.evaluate 取出后写文件）
 *   enableNaturalSizeGetters()  可选：包装 HTMLImageElement.prototype.naturalWidth/naturalHeight 读取计数
 *   version      探针版本
 *
 * 诚实边界（详见 resource-lifecycle.md）：
 *   - 只能看到脚本安装之后的原生调用；安装前已经存在的 URL/位图无法枚举。
 *   - URL 活跃计数 = 我们记录到的 createObjectURL 成功且尚未 revoke 的 URL 数；只反映显式释放，
 *     不代表浏览器已回收其解码位图、Blob 存储、GPU 纹理或页面内存；也未计 <a download> 等其他持有者。
 *   - 解码位图的理论字节 w*h*4 不是实际进程内存（浏览器可能使用更省/更费的像素格式、合成纹理、
 *     GPU 共享缓冲、解码器临时缓冲，且有浏览器缓存/GC；绝不能把它当 RSS 增量归因）。
 *   - 不挂钩 OffscreenCanvas/HTMLCanvasElement 创建；ThumbnailCache 与 Lite 画布快照只能按源码
 *     选择器间接观察 DOM 上存在的 canvas 与 data-li-card-count，看不到闭包里的淘汰/命中统计。
 *   - 不应急于采集或打点；reset/snapshot 只在 Lead 的 M 节点或固定低频率调用时执行。
 */
(function () {
  "use strict";

  var VERSION = "qio-a3-resource-probe/v1";
  var g = typeof globalThis !== "undefined" ? globalThis : (typeof window !== "undefined" ? window : null);
  if (!g) return;
  if (g.__A3_RESOURCES && g.__A3_RESOURCES.snapshot) return; // 幂等：重复注入不重复包装

  var MAX_GROUPS = 256;
  var MAX_SIZE_HISTOGRAM = 256;
  var OVERFLOW_KEY = "__overflow__";

  var state = {
    installedAt: (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now(),
    installErrors: [],
    wrapped: {},
    // ---- Object URL ----
    activeUrls: new Map(),         // url string -> { bytes, type, createdAt }
    urlCreatedTotal: 0,
    urlRevokedTotal: 0,
    urlCreatedBytesTotal: 0,
    urlRevokedBytesTotal: 0,
    urlCreateErrors: 0,
    urlRevokeErrors: 0,
    urlRevokedUnknown: 0,          // revoke 的 URL 不在本次安装后的活跃表（安装前创建的、或重复释放）
    urlDoubleRevoke: 0,
    urlTrackedGroups: new Map(),   // type + size 桶 -> { created, revoked, createdBytes, revokedBytes }
    urlTrackedGroupsOverflow: 0,
    // 按生命周期累计：创建后到当前仍未释放的条数，也按 type/size 桶分组
    urlActiveByGroup: new Map(),   // type + size 桶 -> { count, bytes }
    // ---- createImageBitmap ----
    bitmapsCreateCalls: 0,
    bitmapsCreatedTotal: 0,
    bitmapsFailedTotal: 0,
    bitmapsInFlight: 0,
    bitmapsOpenEstimate: 0,
    bitmapsCloseCalls: 0,
    bitmapsCloseTracked: 0,
    bitmapsCloseAlreadyClosed: 0,
    bitmapsCloseErrors: 0,
    bitmapsCloseDurationTotalMs: 0,
    bitmapsCloseDurationMaxMs: 0,
    bitmapsCreateDurationTotalMs: 0,
    bitmapsCreateDurationMaxMs: 0,
    bitmapsTheoreticalBytesTotal: 0,
    bitmapsPeakTheoreticalBytes: 0,
    bitmapsPeakOpenEstimate: 0,
    bitmapsLastCreateError: null,
    bitmapsSizeHistogram: new Map(), // "WxH" -> count（理论像素尺寸分布，不用于进程内存结论）
    bitmapsSourceTypeCounts: new Map(), // blob.type | unknown -> created count
    // ---- decode ----
    decodeCalls: 0,
    decodeSuccess: 0,
    decodeFailed: 0,
    decodeInFlight: 0,
    decodeDurationTotalMs: 0,
    decodeDurationMaxMs: 0,
    decodeLastError: null,
    // ---- 可选 naturalWidth/Height getter ----
    naturalGettersEnabled: false,
    naturalWidthReads: 0,
    naturalHeightReads: 0,
    naturalPositiveReads: 0,
    naturalUniqueElements: 0,
    naturalSizeHistogram: new Map(), // "WxH" -> 已加载且首次观察到的元素数（弱引用元素表）
    naturalSizesOverflow: 0
  };
  var trackedOpenBitmaps = new WeakSet();
  var closedTrackedBitmaps = new WeakSet();
  var naturalSeenElements = new WeakSet();

  function nowMs() {
    try { return performance.now(); } catch (e) { return Date.now() - state.installedAt; }
  }
  function addErr(phase, err) {
    if (state.installErrors.length < 16) {
      state.installErrors.push(phase + ": " + (err && err.name ? err.name : "Error") + ": " + String(err && err.message ? err.message : err).slice(0, 200));
    }
  }
  function bumpMap(map, key, delta) {
    // 有界分组：超过 MAX_GROUPS 后归入 __overflow__，避免探针自己无止境增长
    if (!map.has(key) && map.size >= MAX_GROUPS && !map.has(OVERFLOW_KEY)) {
      map.set(OVERFLOW_KEY, { count: 0, bytes: 0 });
    }
    var k = map.has(key) ? key : OVERFLOW_KEY;
    var cur = map.get(k);
    if (!cur) return;
    cur.count += delta.count || 0;
    cur.bytes += delta.bytes || 0;
  }
  // 桶宽：<64KiB 每 4KiB；<1MiB 每 16KiB；<16MiB 每 256KiB；再大每 4MiB。仅用于分组，不用于精确字节结论。
  function sizeBucket(bytes) {
    var n = Number(bytes);
    if (!isFinite(n) || n < 0) return "unknown";
    if (n < 64 * 1024) return "step4k#" + Math.floor(n / 4096);
    if (n < 1024 * 1024) return "step16k#" + Math.floor(n / (16 * 1024));
    if (n < 16 * 1024 * 1024) return "step256k#" + Math.floor(n / (256 * 1024));
    return "step4m#" + Math.floor(n / (4 * 1024 * 1024));
  }
  function safeBlobMeta(arg) {
    var bytes = null;
    var type = "unknown";
    try {
      if (arg && typeof arg === "object") {
        if (typeof arg.size === "number" && isFinite(arg.size) && arg.size >= 0) bytes = arg.size;
        if (typeof arg.type === "string") type = arg.type ? arg.type.slice(0, 80) : "empty";
        else type = "unknown";
      }
    } catch (e) { /* 不改调用；元数据读取失败按 unknown 记录 */ }
    return { bytes: bytes, type: type };
  }
  function groupKey(meta) {
    return (meta.type || "unknown") + "|" + (meta.bytes === null ? "size-unknown" : sizeBucket(meta.bytes));
  }
  var native = {};

  // ------------------------------------------------------------------ Object URL
  try {
    var U = g.URL;
    if (U && typeof U.createObjectURL === "function") {
      native.createObjectURL = U.createObjectURL;
      native.revokeObjectURL = typeof U.revokeObjectURL === "function" ? U.revokeObjectURL : null;
      var wrappedCreate = function createObjectURL(blob) {
        // 不改变参数/this/返回值：成功拿到原生 URL 后才记账，返回同一个值。
        var url = native.createObjectURL.apply(this || U, arguments);
        try {
          var meta = safeBlobMeta(blob);
          var bytes = meta.bytes === null ? 0 : meta.bytes;
          var gk = groupKey(meta);
          var agk = meta.type + "|" + (meta.bytes === null ? "size-unknown" : sizeBucket(meta.bytes));
          state.urlCreatedTotal += 1;
          state.urlCreatedBytesTotal += bytes;
          var group = state.urlTrackedGroups.get(gk);
          if (!group) {
            if (state.urlTrackedGroups.size >= MAX_GROUPS) {
              gk = OVERFLOW_KEY;
              state.urlTrackedGroupsOverflow += 1;
              group = state.urlTrackedGroups.get(gk);
            }
            if (!group) { group = { created: 0, revoked: 0, createdBytes: 0, revokedBytes: 0 }; state.urlTrackedGroups.set(gk, group); }
          }
          group.created += 1;
          group.createdBytes += bytes;
          var ag = state.urlActiveByGroup.get(agk);
          if (!ag) {
            if (state.urlActiveByGroup.size >= MAX_GROUPS) {
              agk = OVERFLOW_KEY;
              ag = state.urlActiveByGroup.get(agk);
            }
            if (!ag) { ag = { count: 0, bytes: 0 }; state.urlActiveByGroup.set(agk, ag); }
          }
          ag.count += 1;
          ag.bytes += bytes;
          var urlStr = String(url);
          state.activeUrls.set(urlStr, { bytes: bytes, type: meta.type, createdAt: nowMs(), groupKey: gk, activeGroupKey: agk });
        } catch (e) { state.urlCreateErrors += 1; }
        return url; // 原样返回，不改语义
      };
      U.createObjectURL = wrappedCreate;
      state.wrapped.createObjectURL = true;
      if (native.revokeObjectURL) {
        var wrappedRevoke = function revokeObjectURL(url) {
          // 幂等释放由原生实现；这里只统计，不阻止重复调用。
          try {
            var keyStr = String(url);
            var rec = state.activeUrls.get(keyStr);
            if (rec) {
              state.activeUrls.delete(keyStr);
              state.urlRevokedTotal += 1;
              state.urlRevokedBytesTotal += rec.bytes;
              var group = state.urlTrackedGroups.get(rec.groupKey);
              if (group) { group.revoked += 1; group.revokedBytes += rec.bytes; }
              var ag = state.urlActiveByGroup.get(rec.activeGroupKey);
              if (ag) { ag.count = Math.max(0, ag.count - 1); ag.bytes = Math.max(0, ag.bytes - rec.bytes); }
            } else {
              // 可能安装前创建 / 已经撤销过（浏览器对重复 revoke 幂等）；只记入统计，不改调用。
              state.urlRevokedUnknown += 1;
            }
          } catch (e) { state.urlRevokeErrors += 1; }
          return native.revokeObjectURL.apply(this || U, arguments);
        };
        U.revokeObjectURL = wrappedRevoke;
        state.wrapped.revokeObjectURL = true;
      } else {
        state.wrapped.revokeObjectURL = false;
      }    }
  } catch (e) { addErr("URL", e); }

  // ------------------------------------------------------------------ createImageBitmap / ImageBitmap.close
  try {
    if (typeof g.createImageBitmap === "function") {
      native.createImageBitmap = g.createImageBitmap;
      g.createImageBitmap = function createImageBitmap() {
        var start = nowMs();
        state.bitmapsCreateCalls += 1;
        state.bitmapsInFlight += 1;
        var args = arguments;
        var first = args && args.length > 0 ? args[0] : null;
        var sourceMeta = safeBlobMeta(first);
        if (!sourceMeta.bytes && first && typeof first === "object" && typeof first.width === "number") {
          sourceMeta.type = "element-or-canvas";
        }
        var result;
        try {
          result = native.createImageBitmap.apply(this, args);
        } catch (e) {
          state.bitmapsInFlight = Math.max(0, state.bitmapsInFlight - 1);
          state.bitmapsFailedTotal += 1;
          state.bitmapsLastCreateError = e && e.name ? e.name : "Error";
          throw e;
        }
        try {
          if (result && typeof result.then === "function") {
            // 只观察；返回值原封不动。拒绝观察分支吞掉自己的派生拒绝，不改调用方看到的 Promise。
            result.then(function (bitmap) {
              var elapsed = nowMs() - start;
              state.bitmapsInFlight = Math.max(0, state.bitmapsInFlight - 1);
              try {
                state.bitmapsCreatedTotal += 1;
                state.bitmapsOpenEstimate += 1;
                if (state.bitmapsOpenEstimate > state.bitmapsPeakOpenEstimate) state.bitmapsPeakOpenEstimate = state.bitmapsOpenEstimate;
                state.bitmapsCreateDurationTotalMs += elapsed;
                if (elapsed > state.bitmapsCreateDurationMaxMs) state.bitmapsCreateDurationMaxMs = elapsed;
                var w = Number(bitmap && bitmap.width) || 0;
                var h = Number(bitmap && bitmap.height) || 0;
                if (bitmap && typeof bitmap === "object") trackedOpenBitmaps.add(bitmap);
                if (w > 0 && h > 0) {
                  var bytes = w * h * 4;
                  state.bitmapsTheoreticalBytesTotal += bytes;
                  if (bytes > state.bitmapsPeakTheoreticalBytes) state.bitmapsPeakTheoreticalBytes = bytes;
                  var key = w + "x" + h;
                  if (state.bitmapsSizeHistogram.size < MAX_SIZE_HISTOGRAM || state.bitmapsSizeHistogram.has(key)) {
                    state.bitmapsSizeHistogram.set(key, (state.bitmapsSizeHistogram.get(key) || 0) + 1);
                  }
                }
                var st = sourceMeta.type || "unknown";
                state.bitmapsSourceTypeCounts.set(st, (state.bitmapsSourceTypeCounts.get(st) || 0) + 1);
              } catch (e) { /* 观察失败不影响调用方 */ }
            }, function (err) {
              state.bitmapsInFlight = Math.max(0, state.bitmapsInFlight - 1);
              state.bitmapsFailedTotal += 1;
              state.bitmapsLastCreateError = err && err.name ? err.name : "Error";
            });
          } else {
            state.bitmapsInFlight = Math.max(0, state.bitmapsInFlight - 1);
          }
        } catch (e) { /* 观察失败不影响调用方 */ }
        return result;
      };
      state.wrapped.createImageBitmap = true;
    }
    if (typeof g.ImageBitmap === "function" && g.ImageBitmap.prototype && typeof g.ImageBitmap.prototype.close === "function") {
      native.ImageBitmapClose = g.ImageBitmap.prototype.close;
      g.ImageBitmap.prototype.close = function close() {
        var start = nowMs();
        state.bitmapsCloseCalls += 1;
        var self = this;
        var isTracked = false;
        try { isTracked = !!self && typeof self === "object" && (trackedOpenBitmaps.has(self) || closedTrackedBitmaps.has(self)); } catch (e) { isTracked = false; }
        try {
          var result = native.ImageBitmapClose.apply(self, arguments);
          var elapsed = nowMs() - start;
          state.bitmapsCloseDurationTotalMs += elapsed;
          if (elapsed > state.bitmapsCloseDurationMaxMs) state.bitmapsCloseDurationMaxMs = elapsed;
          if (isTracked) {
            if (closedTrackedBitmaps.has(this)) {
              state.bitmapsCloseAlreadyClosed += 1;
            } else {
              trackedOpenBitmaps.delete(this);
              closedTrackedBitmaps.add(this);
              state.bitmapsCloseTracked += 1;
              state.bitmapsOpenEstimate = Math.max(0, state.bitmapsOpenEstimate - 1);
            }
          }
          return result;
        } catch (e) {
          state.bitmapsCloseErrors += 1;
          throw e;
        }
      };
      state.wrapped.ImageBitmapClose = true;
    }
  } catch (e) { addErr("ImageBitmap", e); }

  // ------------------------------------------------------------------ HTMLImageElement.prototype.decode
  try {
    var htmlImageProto = g.HTMLImageElement && g.HTMLImageElement.prototype;
    if (htmlImageProto && typeof htmlImageProto.decode === "function") {
      native.decode = htmlImageProto.decode;
      htmlImageProto.decode = function decode() {
        var self = this;
        var args = arguments;
        state.decodeCalls += 1;
        state.decodeInFlight += 1;
        var start = nowMs();
        var p;
        try {
          p = native.decode.apply(self, args);
        } catch (e) {
          state.decodeInFlight = Math.max(0, state.decodeInFlight - 1);
          state.decodeFailed += 1;
          state.decodeLastError = e && e.name ? e.name : "Error";
          throw e;
        }
        try {
          if (p && typeof p.then === "function") {
            p.then(function (v) {
              state.decodeInFlight = Math.max(0, state.decodeInFlight - 1);
              var elapsed = nowMs() - start;
              state.decodeSuccess += 1;
              state.decodeDurationTotalMs += elapsed;
              if (elapsed > state.decodeDurationMaxMs) state.decodeDurationMaxMs = elapsed;
              return v;
            }, function (e) {
              state.decodeInFlight = Math.max(0, state.decodeInFlight - 1);
              var elapsed = nowMs() - start;
              state.decodeFailed += 1;
              state.decodeDurationTotalMs += elapsed;
              if (elapsed > state.decodeDurationMaxMs) state.decodeDurationMaxMs = elapsed;
              state.decodeLastError = e && e.name ? e.name : "Error";
              return undefined; // 派生 Promise 被此处理吸收；原始 p 仍按原样拒绝给调用方
            });
          } else {
            state.decodeInFlight = Math.max(0, state.decodeInFlight - 1);
          }
        } catch (e) { /* 观察失败不影响调用方 */ }
        return p;
      };
      state.wrapped.decode = true;
    }
  } catch (e) { addErr("decode", e); }

  // ------------------------------------------------------------------ 可选 naturalWidth/naturalHeight getter 包装
  function ensureNaturalSizeGetterHook() {
    if (state.naturalGettersEnabled) return true;
    try {
      var proto = g.HTMLImageElement && g.HTMLImageElement.prototype;
      if (!proto) return false;
      var dW = Object.getOwnPropertyDescriptor(proto, "naturalWidth");
      var dH = Object.getOwnPropertyDescriptor(proto, "naturalHeight");
      if (!dW || !dH || typeof dW.get !== "function" || typeof dH.get !== "function") return false;
      native.naturalWidthGet = dW.get;
      native.naturalHeightGet = dH.get;
      var seenThisCall = new WeakMap();
      function note(el, which) {
        if (!el || typeof el !== "object") return;
        if (which === "w") state.naturalWidthReads += 1; else state.naturalHeightReads += 1;
        var last = seenThisCall.get(el) || { w: false, h: false };
        // 每个元素每次“只读宽度”或“只读高度”都算一次原生读取；唯一元素的已加载尺寸只累计一次。
        try {
          var w = Number(native.naturalWidthGet.call(el)) || 0;
          var h = Number(native.naturalHeightGet.call(el)) || 0;
          if (w > 0 && h > 0) {
            state.naturalPositiveReads += 1;
            if (!naturalSeenElements.has(el)) {
              naturalSeenElements.add(el);
              state.naturalUniqueElements += 1;
              var key = w + "x" + h;
              if (state.naturalSizeHistogram.size < MAX_SIZE_HISTOGRAM || state.naturalSizeHistogram.has(key)) {
                state.naturalSizeHistogram.set(key, (state.naturalSizeHistogram.get(key) || 0) + 1);
              } else {
                state.naturalSizesOverflow += 1;
              }
            }
          }
        } catch (e) { /* getter 观察失败不改读取值 */ }
      }
      Object.defineProperty(proto, "naturalWidth", {
        configurable: dW.configurable !== false,
        enumerable: dW.enumerable,
        get: function () { note(this, "w"); return native.naturalWidthGet.call(this); },
      });
      Object.defineProperty(proto, "naturalHeight", {
        configurable: dH.configurable !== false,
        enumerable: dH.enumerable,
        get: function () { note(this, "h"); return native.naturalHeightGet.call(this); },
      });
      state.naturalGettersEnabled = true;
      state.wrapped.naturalSizeGetters = true;
      return true;
    } catch (e) { addErr("naturalSizeGetters", e); return false; }
  }

  // ------------------------------------------------------------------ DOM / Canvas 只读观察
  function safeIntAttr(el, name) {
    try { var v = Number(el.getAttribute(name)); return isFinite(v) ? v : null; } catch (e) { return null; }
  }
  function srcScheme(src) {
    if (typeof src !== "string" || !src) return "empty";
    var i = src.indexOf(":");
    return i > 0 ? src.slice(0, Math.min(i, 24)) : "relative";
  }
  function readImageElement(img) {
    var w = 0, h = 0, complete = false;
    try {
      complete = !!img.complete;
      // 探针自己的 DOM 观察不应污染可选 getter 的读取计数：直接走已保存的原生 getter。
      if (native.naturalWidthGet && native.naturalHeightGet) {
        w = Number(native.naturalWidthGet.call(img)) || 0;
        h = Number(native.naturalHeightGet.call(img)) || 0;
      } else {
        w = Number(img.naturalWidth) || 0;
        h = Number(img.naturalHeight) || 0;
      }
    } catch (e) { /* 读不到按 0 计 */ }
    return {
      complete: complete,
      naturalWidth: w,
      naturalHeight: h,
      decodedOrDeclaredPixelsKnown: w > 0 && h > 0,
      theoreticalDecodedBytes: (w > 0 && h > 0) ? w * h * 4 : null,
      failedOrNotLoaded: complete && !(w > 0 && h > 0),
      srcScheme: srcScheme(img.getAttribute("src") || img.currentSrc || ""),
      renderWidth: Number(img.width) || 0,
      renderHeight: Number(img.height) || 0,
    };
  }
  function summarizeImageList(list) {
    var out = { count: list.length, complete: 0, pending: 0, failedOrNotLoaded: 0, loadedWithKnownSize: 0,
      theoreticalDecodedBytesLoaded: 0, theoreticalDecodedBytesAllNonZero: 0, bySrcScheme: {}, maxTheoreticalDecodedBytes: 0 };
    for (var i = 0; i < list.length; i++) {
      var r = list[i];
      if (r.complete) out.complete += 1; else out.pending += 1;
      if (r.failedOrNotLoaded) out.failedOrNotLoaded += 1;
      if (r.theoreticalDecodedBytes) {
        out.theoreticalDecodedBytesAllNonZero += r.theoreticalDecodedBytes;
        if (r.theoreticalDecodedBytes > out.maxTheoreticalDecodedBytes) out.maxTheoreticalDecodedBytes = r.theoreticalDecodedBytes;
        if (r.complete) { out.loadedWithKnownSize += 1; out.theoreticalDecodedBytesLoaded += r.theoreticalDecodedBytes; }
      }
      out.bySrcScheme[r.srcScheme] = (out.bySrcScheme[r.srcScheme] || 0) + 1;
    }
    return out;
  }
  function statsFromMap(map) {
    var out = {};
    try { map.forEach(function (v, k) { out[k] = typeof v === "number" ? v : { count: v.count, bytes: v.bytes }; }); } catch (e) { /* ignore */ }
    return out;
  }
  function readDom() {
    var doc = g.document;
    var out = { available: false };
    if (!doc || typeof doc.querySelectorAll !== "function") return out;
    out.available = true;
    var stage = doc.querySelector('[data-im="interactive-stage"]');
    out.boardIdentity = {
      stagePresent: !!stage,
      boardId: stage ? (stage.getAttribute("data-board-id") || null) : null,
      topicId: stage ? (stage.getAttribute("data-topic-id") || null) : null,
      switchPhase: stage ? (stage.getAttribute("data-switch-phase") || null) : null,
      boardRootPresent: !!doc.querySelector('[data-im="board"]'),
      route: (function () { try { var h = String(g.location && g.location.hash || ""); var q = h.indexOf("?"); return q >= 0 ? h.slice(0, q) : h; } catch (e) { return ""; } })(),
    };
    function qsa(sel) { try { return doc.querySelectorAll(sel); } catch (e) { return []; } }
    // 普通卡片 DOM 图片（依据 CardAttachmentPreview.vue / CardInlinePreview.vue 的 data-im）：
    // 封面图/常规缩略图/图片详情态原图。共享缩略图路径用 canvas，同 data-im 但标签是 canvas，不计入 img。
    var coverImgs = qsa('img[data-im="card-cover-img"]');
    var thumbImgs = qsa('img[data-im="card-attachment-thumb"]');
    var detailImgs = qsa('img[data-im="card-image-detail-img"]');
    var read = function (nl) { var a = []; for (var i = 0; i < nl.length; i++) a.push(readImageElement(nl[i])); return a; };
    out.cardDomImages = {
      cover: summarizeImageList(read(coverImgs)),
      thumb: summarizeImageList(read(thumbImgs)),
      imageDetail: summarizeImageList(read(detailImgs)),
    };
    var allCardImgs = [];
    try { allCardImgs = read(qsa('[data-im="board"] img')); } catch (e) { allCardImgs = []; }
    out.boardRootAllImgs = summarizeImageList(allCardImgs);
    // Lite 画布：BoardLiteLayer.vue 模板 data-im="board-lite-canvas" + :data-li-card-count="paintedCount"
    var liteNodes = qsa('canvas[data-im="board-lite-canvas"]');
    out.lite = { canvasCount: liteNodes.length, canvases: [] };
    for (var li = 0; li < liteNodes.length; li++) {
      var c = liteNodes[li];
      var lw = Number(c.width) || 0, lh = Number(c.height) || 0;
      var style = null;
      try { style = c.style; } catch (e) { style = null; }
      out.lite.canvases.push({
        width: lw, height: lh,
        dataLiCardCount: safeIntAttr(c, "data-li-card-count"),
        cssWidth: style ? style.width : null, cssHeight: style ? style.height : null,
        connected: !!c.isConnected,
        // 只是 backing store 的理论字节（w*h*4），不是进程内存，也非 GPU 实占
        backingStoreTheoreticalBytes: lw > 0 && lh > 0 ? lw * lh * 4 : null,
      });
    }
    // 卡片内共享缩略图/封面 canvas（CardAttachmentPreview sharedSource 路径：同 data-im 的 canvas）
    var cardCoverCanvases = qsa('canvas[data-im="card-cover-img"]');
    var cardThumbCanvases = qsa('canvas[data-im="card-attachment-thumb"]');
    function canvasTheory(nl) {
      var bytes = 0, dims = {};
      for (var i = 0; i < nl.length; i++) {
        var w = Number(nl[i].width) || 0, h = Number(nl[i].height) || 0;
        if (w > 0 && h > 0) bytes += w * h * 4;
        var k = w + "x" + h; dims[k] = (dims[k] || 0) + 1;
      }
      return { count: nl.length, theoreticalBackingStoreBytes: bytes, sizeHistogram: dims };
    }
    out.cardSharedCanvases = { cover: canvasTheory(cardCoverCanvases), thumb: canvasTheory(cardThumbCanvases) };
    out.boardRoot = {
      mountedCardCount: qsa('[data-im="board"] [data-im="card"]').length,
      cardImageDetailHostCount: qsa('[data-im="card-image-detail-host"]').length,
      cardPreviewHostCount: qsa('[data-im="card-preview-host"]').length,
      materialPreviewLayerPresent: !!doc.querySelector('[data-im="material-preview-layer"]'),
      materialPreviewCardDetailImages: summarizeImageList(read(qsa('[data-im="material-preview-layer"] img[data-im="card-image-detail-img"]'))),
    };
    out.documentVisibility = (function () { try { return doc.visibilityState || null; } catch (e) { return null; } })();
    return out;
  }

  function snapshot() {
    var dom = readDom();
    var activeCount = state.activeUrls.size;
    var activeBytes = 0, oldestActiveAgeMs = null, now = nowMs();
    var activeTypeBytes = {};
    state.activeUrls.forEach(function (rec) {
      activeBytes += rec.bytes;
      activeTypeBytes[rec.type] = (activeTypeBytes[rec.type] || 0) + rec.bytes;
      var age = now - rec.createdAt;
      if (oldestActiveAgeMs === null || age > oldestActiveAgeMs) oldestActiveAgeMs = age;
    });
    var urlGroups = {};
    state.urlTrackedGroups.forEach(function (g, k) {
      urlGroups[k] = { created: g.created, revoked: g.revoked, createdBytes: g.createdBytes, revokedBytes: g.revokedBytes };
    });
    var snap = {
      schema: VERSION,
      capturedAt: now,
      url: {
        wrapped: !!state.wrapped.createObjectURL && !!state.wrapped.revokeObjectURL,
        createCallsObserved: state.urlCreatedTotal,
        createdTotal: state.urlCreatedTotal,
        revokedTotal: state.urlRevokedTotal,
        createdBytesTotal: state.urlCreatedBytesTotal,
        revokedBytesTotal: state.urlRevokedBytesTotal,
        activeUrls: activeCount,
        activeBlobBytes: activeBytes,
        activeBlobBytesByType: activeTypeBytes,
        oldestActiveAgeMs: oldestActiveAgeMs,
        revokedUnknownOrRepeat: state.urlRevokedUnknown,
        createErrors: state.urlCreateErrors,
        revokeErrors: state.urlRevokeErrors,
        trackedGroupsByTypeAndSizeBucket: urlGroups,
        trackedGroupsOverflow: state.urlTrackedGroupsOverflow,
        activeByTypeAndSizeBucket: statsFromMap(state.urlActiveByGroup),
      },
      imageBitmap: {
        createImageBitmapWrapped: !!state.wrapped.createImageBitmap,
        closeWrapped: !!state.wrapped.ImageBitmapClose,
        createCalls: state.bitmapsCreateCalls,
        createdTotal: state.bitmapsCreatedTotal,
        failedTotal: state.bitmapsFailedTotal,
        inFlight: state.bitmapsInFlight,
        openEstimate: state.bitmapsOpenEstimate,
        closeCalls: state.bitmapsCloseCalls,
        closedTrackedTotal: state.bitmapsCloseTracked,
        closeAlreadyClosed: state.bitmapsCloseAlreadyClosed,
        closeErrors: state.bitmapsCloseErrors,
        peakOpenEstimate: state.bitmapsPeakOpenEstimate,
        theoreticalDecodedBytesCreatedTotal: state.bitmapsTheoreticalBytesTotal,
        peakSingleBitmapTheoreticalBytes: state.bitmapsPeakTheoreticalBytes,
        sizeHistogram: statsFromMap(state.bitmapsSizeHistogram),
        sourceTypeCounts: statsFromMap(state.bitmapsSourceTypeCounts),
        createDurationTotalMs: state.bitmapsCreateDurationTotalMs,
        createDurationMaxMs: state.bitmapsCreateDurationMaxMs,
        closeDurationTotalMs: state.bitmapsCloseDurationTotalMs,
        closeDurationMaxMs: state.bitmapsCloseDurationMaxMs,
        lastCreateError: state.bitmapsLastCreateError,
        note: "w*h*4 为理论解码字节，不是实际 RSS/Private/GPU 内存；openEstimate 只覆盖安装后本探针看到且 close 的原生位图",
      },
      decode: {
        hooked: !!state.wrapped.decode,
        calls: state.decodeCalls,
        success: state.decodeSuccess,
        failed: state.decodeFailed,
        inFlight: state.decodeInFlight,
        durationTotalMs: state.decodeDurationTotalMs,
        durationMaxMs: state.decodeDurationMaxMs,
        lastError: state.decodeLastError,
      },
      naturalSizeGetters: {
        enabled: state.naturalGettersEnabled,
        naturalWidthReads: state.naturalWidthReads,
        naturalHeightReads: state.naturalHeightReads,
        positiveReads: state.naturalPositiveReads,
        uniqueLoadedElementsWeaklyObserved: state.naturalUniqueElements,
        sizeHistogram: statsFromMap(state.naturalSizeHistogram),
        histogramOverflow: state.naturalSizesOverflow,
        note: "可选且默认关闭；打开后仅观察 getter 读取，不保存元素强引用",
      },
      dom: dom,
      probe: {
        version: VERSION,
        installedAt: state.installedAt,
        installErrors: state.installErrors.slice(),
        nestedHooksNote: "若脚本在 iframe/多页面注入，每个 realm 各有一份 window.__A3_RESOURCES；Lead 需按 main frame 采集并知道子 frame 不自动汇总",
      },
    };
    return snap;
  }

  function reset() {
    state.urlCreatedTotal = 0; state.urlRevokedTotal = 0;
    state.urlCreatedBytesTotal = 0; state.urlRevokedBytesTotal = 0;
    state.urlCreateErrors = 0; state.urlRevokeErrors = 0; state.urlRevokedUnknown = 0;
    state.urlTrackedGroups.clear(); state.urlTrackedGroupsOverflow = 0;
    // urlActiveByGroup 是当前态汇总，不随 reset 清；activeUrls 是当前活跃台账，不随 reset 清
    state.bitmapsCreateCalls = 0; state.bitmapsCreatedTotal = 0; state.bitmapsFailedTotal = 0;
    state.bitmapsCloseCalls = 0; state.bitmapsCloseTracked = 0; state.bitmapsCloseAlreadyClosed = 0; state.bitmapsCloseErrors = 0;
    state.bitmapsCloseDurationTotalMs = 0; state.bitmapsCloseDurationMaxMs = 0;
    state.bitmapsCreateDurationTotalMs = 0; state.bitmapsCreateDurationMaxMs = 0;
    state.bitmapsTheoreticalBytesTotal = 0; state.bitmapsPeakTheoreticalBytes = 0; state.bitmapsPeakOpenEstimate = state.bitmapsOpenEstimate;
    state.bitmapsLastCreateError = null;
    state.bitmapsSizeHistogram.clear(); state.bitmapsSourceTypeCounts.clear();
    state.decodeCalls = 0; state.decodeSuccess = 0; state.decodeFailed = 0; state.decodeDurationTotalMs = 0; state.decodeDurationMaxMs = 0; state.decodeLastError = null;
    // decodeInFlight 保留当前态；bitmapsInFlight 保留当前态；bitmapsOpenEstimate 保留当前态
    state.naturalWidthReads = 0; state.naturalHeightReads = 0; state.naturalPositiveReads = 0;
    // naturalSizeHistogram / naturalSeenElements 是当前观察到的元素，不随 reset 清（避免把同一元素的重复 getter 误记成新元素）
    return true;
  }

  function exportSnapshot() {
    try { return JSON.stringify(snapshot()); } catch (e) { return JSON.stringify({ schema: VERSION, error: String(e && e.message ? e.message : e) }); }
  }

  var api = {
    version: VERSION,
    snapshot: snapshot,
    reset: reset,
    export: exportSnapshot,
    enableNaturalSizeGetters: ensureNaturalSizeGetterHook,
  };
  try {
    Object.defineProperty(g, "__A3_RESOURCES", { value: api, configurable: true, enumerable: false, writable: false });
  } catch (e) {
    g.__A3_RESOURCES = api;
  }
})();
