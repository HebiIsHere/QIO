/* QIO 0.3.8 Phase 4A3 · Agent C 交互性能探针（独立初始化脚本，不依赖被测应用代码）。
 *
 * 用法：Lead 通过 Playwright 的 addInitScript 注入本文件（或首帧前 evaluate 一次）；之后只用 page.evaluate 调用
 * window.__A3_INTERACTION.startSegment(label) / endSegment(label) / mark(name, data) / getSummary() / export() / reset()。
 *
 * 口径与边界（以下为测量工具事实，不是被测应用性能结论）：
 * - 所有时间来自 performance.now()、rAF 回调时间戳与 PerformanceObserver 条目；同一 timeOrigin，单位毫秒。
 * - 每个分段丢弃首帧：startSegment 之后的第一次 rAF 间隔有一端在分段开始之前，不计入该分段统计。
 * - 只采样 document.visibilityState === 'visible' 的帧；隐藏时自动结束运行中的分段并标 ok=false。
 * - 阈值计数严格大于：16.7 / 33.3 / 50 / 100 / 250 ms（相互独立；33.3 不是 32）。
 * - P50/P95/P99 用排序后线性插值；空样本的分位数为 null，不把 0 当测量值。
 * - rAF 间隔只描述主线程事件循环交付帧的节奏，不能拆出绘制、样式、布局、脚本、GC 各自耗时。
 * - 探针只做内存记录；不写 localStorage、不发网络请求、不改业务状态。新增提交由 Lead 的输入操作产生。
 * - fetch 包装：原参数调用原 fetch，原样返回原 Promise 对象/响应/异常；只额外挂一个旁路观测反应，不读响应体。
 * - 资源时间线只保留 URL 的 origin + pathname，不保留 query/hash，避免把临时 token 带进导出。
 * - 缓冲区均有上限并按最旧项丢弃；长时间运行的尾部数据可能被截断（本文件常量 LIMITS）。
 */
(function () {
  'use strict';
  var VERSION = 'qio.phase4a3.interaction-probe.v1';
  var w = window;
  var d = document;
  if (w.__A3_INTERACTION && w.__A3_INTERACTION.installed === true && w.__A3_INTERACTION.version === VERSION) return;

  var perf = w.performance;
  var THRESHOLDS = [16.7, 33.3, 50, 100, 250];
  var LIMITS = { timeline: 6000, longtasks: 10000, resources: 6000, fetchCalls: 2000, markers: 2000, idleDeltas: 120000, idleSplice: 30000, visibilityLog: 500 };
  var segments = [];
  var running = [];
  var longtasks = [];
  var longtaskSeen = [];
  var resources = [];
  var fetchCalls = [];
  var markers = [];
  var visibilityLog = [];
  var idleDeltas = [];
  var segmentSeq = 0;
  var frameSeq = 0;
  var fetchSeq = 0;
  var closed = false;
  var rafId = null;
  var lastFrameTs = null;
  var lastVisibleFrameTs = null;
  var visibilityEvents = 0;
  var longtaskBufferedDuplicates = 0;
  var longtaskBufferedRequested = false;
  var observerSupported = typeof w.PerformanceObserver === 'function';
  var longtaskObserver = null;
  var longtaskError = null;
  var resourceObserver = null;
  var resourceError = null;
  var fetchWrap = { installed: false, reason: 'not attempted' };

  function finiteNumber(v, fallback) { var n = typeof v === 'number' ? v : Number(v); return Number.isFinite(n) ? n : fallback; }
  function round(v, digits) {
    if (v === null || v === undefined) return null;
    if (typeof v !== 'number' || !Number.isFinite(v)) return v;
    var k = Math.pow(10, digits === undefined ? 3 : digits);
    return Math.round(v * k) / k;
  }
  function trimTail(arr, softLimit, dropCount) { if (arr.length > softLimit) arr.splice(0, dropCount); }
  function clone(value) { return JSON.parse(JSON.stringify(value)); }
  function safeUrl(raw) {
    try { var u = new URL(String(raw), w.location.href); return u.origin + u.pathname; }
    catch (e) { return String(raw).split('?')[0].split('#')[0].slice(0, 300); }
  }
  function now() { return perf.now(); }
  function isHidden() { return d.hidden === true || d.visibilityState !== 'visible'; }
  function stateName() { return d.visibilityState || 'unknown'; }

  /* ================= 统计 ================= */
  function percentile(sorted, p) {
    var n = sorted.length;
    if (!n) return null;
    if (n === 1) return sorted[0];
    var pos = (n - 1) * p;
    var lo = Math.floor(pos);
    var hi = Math.ceil(pos);
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
  }
  function statsFor(deltas) {
    var n = deltas.length;
    var sorted = deltas.slice().sort(function (a, b) { return a - b; });
    var counts = { over16_7: 0, over33_3: 0, over50: 0, over100: 0, over250: 0 };
    var sum = 0;
    for (var i = 0; i < n; i += 1) {
      var v = sorted[i];
      sum += v;
      if (v > 16.7) counts.over16_7 += 1;
      if (v > 33.3) counts.over33_3 += 1;
      if (v > 50) counts.over50 += 1;
      if (v > 100) counts.over100 += 1;
      if (v > 250) counts.over250 += 1;
    }
    function ratio(c) { return n ? round(c / n, 6) : null; }
    return {
      samples: n, unit: 'ms',
      p50: round(percentile(sorted, 0.5)), p95: round(percentile(sorted, 0.95)),
      p99: round(percentile(sorted, 0.99)), max: n ? round(sorted[n - 1]) : null,
      min: n ? round(sorted[0]) : null, mean: n ? round(sum / n) : null,
      over16_7: counts.over16_7, over33_3: counts.over33_3, over50: counts.over50, over100: counts.over100, over250: counts.over250,
      ratios: { over16_7: ratio(counts.over16_7), over33_3: ratio(counts.over33_3), over50: ratio(counts.over50), over100: ratio(counts.over100), over250: ratio(counts.over250) },
      thresholdsMs: THRESHOLDS.slice(), thresholdComparison: 'strictly-greater-than'
    };
  }
  function idleSummary() {
    var st = statsFor(idleDeltas);
    st.median = st.p50;
    st.effectiveCeilingHz = st.p50 !== null && st.p50 > 0 ? round(1000 / st.p50, 2) : null;
    st.note = '空闲基线来自没有运行分段且页面可见的 rAF 回调；只作有效采样频率上限参考，不是应用性能结论。';
    return st;
  }

  /* ================= 长任务 ================= */
  function rememberLongtask(e) {
    var startTime = finiteNumber(e.startTime, NaN);
    var duration = finiteNumber(e.duration, NaN);
    if (!Number.isFinite(startTime) || !Number.isFinite(duration) || duration <= 0) return;
    var name = typeof e.name === 'string' ? e.name : 'unknown';
    for (var i = 0; i < longtaskSeen.length; i += 1) {
      var p = longtaskSeen[i];
      if (p.startTime === startTime && p.duration === duration && p.name === name) { longtaskBufferedDuplicates += 1; return; }
    }
    longtasks.push({ startTime: round(startTime), duration: round(duration), endTime: round(startTime + duration), name: name });
    longtaskSeen.push({ startTime: startTime, duration: duration, name: name });
    trimTail(longtasks, LIMITS.longtasks, 2000);
    trimTail(longtaskSeen, LIMITS.longtasks, 2000);
  }
  function startLongtaskObserver() {
    if (!observerSupported || longtaskObserver) return;
    try {
      longtaskObserver = new w.PerformanceObserver(function (list) {
        var entries = list.getEntries ? list.getEntries() : [];
        for (var i = 0; i < entries.length; i += 1) rememberLongtask(entries[i]);
      });
      try { longtaskObserver.observe({ type: 'longtask', buffered: true }); longtaskBufferedRequested = true; }
      catch (e1) {
        try { longtaskObserver.observe({ entryTypes: ['longtask'] }); longtaskBufferedRequested = false; }
        catch (e2) { longtaskError = String(e2 && e2.message ? e2.message : e2); longtaskObserver = null; }
      }
    } catch (err) { longtaskError = String(err && err.message ? err.message : err); longtaskObserver = null; }
  }

  /* ================= 资源时间线（只读旁路） ================= */
  function rememberResource(e) {
    var st = finiteNumber(e.startTime, NaN);
    if (!Number.isFinite(st)) return;
    var dur = finiteNumber(e.duration, 0);
    resources.push({
      startTime: round(st), duration: round(dur), endTime: round(st + dur),
      initiatorType: typeof e.initiatorType === 'string' ? e.initiatorType : '',
      url: safeUrl(e.name || ''),
      transferSize: typeof e.transferSize === 'number' ? e.transferSize : null,
      encodedBodySize: typeof e.encodedBodySize === 'number' ? e.encodedBodySize : null,
      decodedBodySize: typeof e.decodedBodySize === 'number' ? e.decodedBodySize : null
    });
    trimTail(resources, LIMITS.resources, 1500);
  }
  function startResourceObserver() {
    if (observerSupported && !resourceObserver) {
      try {
        resourceObserver = new w.PerformanceObserver(function (list) {
          var entries = list.getEntries ? list.getEntries() : [];
          for (var i = 0; i < entries.length; i += 1) rememberResource(entries[i]);
        });
        try { resourceObserver.observe({ type: 'resource', buffered: true }); }
        catch (e1) {
          try { resourceObserver.observe({ entryTypes: ['resource'] }); }
          catch (e2) { resourceError = String(e2 && e2.message ? e2.message : e2); resourceObserver = null; }
        }
      } catch (err) { resourceError = String(err && err.message ? err.message : err); resourceObserver = null; }
    }
    if (!resourceObserver && typeof perf.getEntriesByType === 'function' && resources.length === 0) {
      try {
        var old = perf.getEntriesByType('resource') || [];
        for (var j = 0; j < old.length; j += 1) rememberResource(old[j]);
      } catch (e2) { /* 仅性能记录，忽略 */ }
    }
  }

  /* ================= fetch 包装：返回原 Promise，仅旁路记录 ================= */
  function startFetchWrap() {
    if (typeof w.fetch !== 'function') { fetchWrap = { installed: false, reason: 'window.fetch unavailable' }; return; }
    if (w.fetch.__a3ProbeWrapped === true) { fetchWrap = { installed: false, reason: 'fetch already wrapped by this probe' }; return; }
    var originalFetch = w.fetch;
    function describe(input) {
      try {
        if (typeof input === 'string' || (typeof w.URL === 'function' && input instanceof w.URL)) return { method: 'GET', url: safeUrl(String(input)) };
        if (input && typeof input === 'object') return { method: String(input.method || 'GET').toUpperCase(), url: safeUrl(String(input.url || '')) };
      } catch (e) { /* describe 失败不影响调用 */ }
      return { method: 'UNKNOWN', url: '' };
    }
    var wrappedFetch = function (input, init) {
      var info = describe(input);
      var method = init && init.method ? String(init.method).toUpperCase() : info.method;
      var row = { seq: ++fetchSeq, startedAt: round(now()), endedAt: null, elapsedMs: null, method: method, url: info.url, ok: null, status: null, error: null, aborted: false };
      fetchCalls.push(row);
      trimTail(fetchCalls, LIMITS.fetchCalls, 500);
      var returned;
      try { returned = originalFetch.apply(this, arguments); }
      catch (err) {
        row.endedAt = round(now()); row.elapsedMs = round(row.endedAt - row.startedAt); row.ok = false;
        row.error = String(err && err.name ? err.name : err);
        throw err;
      }
      if (!returned || typeof returned.then !== 'function') return returned;
      /* 旁路反应：只观测，不改变原 Promise 的结果或身份。 */
      returned.then(function (response) {
        try {
          row.endedAt = round(now()); row.elapsedMs = round(row.endedAt - row.startedAt);
          row.status = response && typeof response.status === 'number' ? response.status : null;
          row.ok = Boolean(response && response.ok);
        } catch (e) { /* 记录失败不影响调用 */ }
      }, function (err) {
        try {
          row.endedAt = round(now()); row.elapsedMs = round(row.endedAt - row.startedAt);
          row.ok = false; row.aborted = Boolean(err && err.name === 'AbortError');
          row.error = String(err && err.name ? err.name : err);
        } catch (e) { /* ignore */ }
      });
      return returned;
    };
    try {
      Object.defineProperty(wrappedFetch, '__a3ProbeWrapped', { value: true });
      w.fetch = wrappedFetch;
      fetchWrap = { installed: w.fetch === wrappedFetch, reason: w.fetch === wrappedFetch ? null : 'assignment did not take effect' };
    } catch (err) { fetchWrap = { installed: false, reason: String(err && err.message ? err.message : err) }; }
  }

  /* ================= 页面可见性 ================= */
  function pushVisibility(reason) {
    visibilityLog.push({ at: round(now()), hidden: !!d.hidden, visibilityState: stateName(), reason: reason });
    trimTail(visibilityLog, LIMITS.visibilityLog, 200);
  }
  function onVisibilityEvent() {
    visibilityEvents += 1;
    pushVisibility('visibilitychange');
    if (isHidden()) finalizeRunning('page-hidden', now());
    lastVisibleFrameTs = null;
  }
  if (typeof d.addEventListener === 'function') d.addEventListener('visibilitychange', onVisibilityEvent);

  /* ================= 分段存储/汇总 ================= */
  function createSegment(label) {
    return {
      id: 'S' + String(++segmentSeq).padStart(4, '0'),
      label: typeof label === 'string' && label ? label : ('segment-' + segmentSeq),
      state: 'running', startedAt: round(now()), endedAt: null, durationMs: null, ok: true,
      flags: { hiddenDetected: false, visibilityHiddenAtStart: false, visibilityHiddenAtStop: false, zeroRafSamples: false },
      visibilityAtStart: stateName(), visibilityAtStop: null,
      firstAcceptedFrameAt: null, lastAcceptedFrameAt: null, deltas: [],
      discarded: { firstFrames: 0, hiddenFrames: 0, nonPositiveIntervals: 0 },
      maxRafsWithSameTimestamp: 0, endReason: null
    };
  }
  function longtasksFor(seg) {
    var end = seg.endedAt !== null ? seg.endedAt : now();
    var overlapCount = 0, overlapTotal = 0, overlapMax = 0, startedCount = 0, startedTotal = 0;
    for (var i = 0; i < longtasks.length; i += 1) {
      var lt = longtasks[i];
      var ltEnd = lt.startTime + lt.duration;
      if (lt.startTime < end && ltEnd > seg.startedAt) {
        overlapCount += 1; overlapTotal += lt.duration;
        if (lt.duration > overlapMax) overlapMax = lt.duration;
      }
      if (lt.startTime >= seg.startedAt && lt.startTime < end) { startedCount += 1; startedTotal += lt.duration; }
    }
    return {
      overlapCount: overlapCount, overlapTotalMs: round(overlapTotal), overlapMaxMs: round(overlapMax),
      startedInSegmentCount: startedCount, startedInSegmentTotalMs: round(startedTotal),
      observerSupported: observerSupported, bufferedRequested: longtaskBufferedRequested, observerError: longtaskError
    };
  }
  function summaryOf(seg) {
    var st = statsFor(seg.deltas);
    return {
      id: seg.id, label: seg.label, state: seg.state, startedAt: seg.startedAt, endedAt: seg.endedAt, durationMs: seg.durationMs,
      ok: seg.ok, flags: seg.flags, visibilityAtStart: seg.visibilityAtStart, visibilityAtStop: seg.visibilityAtStop,
      firstAcceptedFrameAt: seg.firstAcceptedFrameAt, lastAcceptedFrameAt: seg.lastAcceptedFrameAt,
      raf: st,
      meanAcceptedSamplesPerSecond: seg.durationMs !== null && seg.durationMs > 0 && st.samples ? round(st.samples / (seg.durationMs / 1000), 3) : null,
      discarded: seg.discarded, maxRafsWithSameTimestamp: seg.maxRafsWithSameTimestamp,
      longtasks: longtasksFor(seg), endReason: seg.endReason, isFinal: seg.state !== 'running'
    };
  }
  function finalizeSegment(seg, endAt, reason) {
    if (!seg || seg.state !== 'running') return null;
    seg.endedAt = round(endAt);
    seg.durationMs = round(endAt - seg.startedAt);
    seg.endReason = reason || 'stop';
    seg.visibilityAtStop = stateName();
    if (isHidden()) { seg.flags.visibilityHiddenAtStop = true; seg.ok = false; }
    if (seg.flags.hiddenDetected) seg.ok = false;
    if (seg.deltas.length === 0) seg.flags.zeroRafSamples = true;
    seg.state = seg.ok ? 'stopped' : 'invalid';
    var idx = running.indexOf(seg);
    if (idx >= 0) running.splice(idx, 1);
    return summaryOf(seg);
  }
  function finalizeRunning(reason, endAt) {
    var t = endAt === undefined ? now() : endAt;
    var list = running.slice();
    running.length = 0;
    for (var i = 0; i < list.length; i += 1) finalizeSegment(list[i], t, reason);
    return list;
  }
  function startSegment(label) {
    if (closed) return null;
    if (isHidden()) {
      var bad = createSegment(label);
      bad.ok = false; bad.flags.visibilityHiddenAtStart = true;
      segments.push(bad);
      return finalizeSegment(bad, now(), 'page-hidden-at-start');
    }
    var seg = createSegment(label);
    seg._awaitFirst = true; seg._prevTs = null; seg._burstTs = null; seg._burstCount = 0;
    segments.push(seg); running.push(seg);
    return { id: seg.id, label: seg.label, startedAt: seg.startedAt, state: seg.state };
  }
  function endSegment(label) {
    var t = now();
    var seg = null;
    if (label === undefined || label === null) seg = running.length ? running[running.length - 1] : null;
    else for (var i = running.length - 1; i >= 0; i -= 1) if (running[i].label === label || running[i].id === label) { seg = running[i]; break; }
    if (!seg) return null;
    return finalizeSegment(seg, t, 'stop');
  }
  function stopAll(reason) { return finalizeRunning(reason || 'stop-all', now()).map(function (s) { return summaryOf(s); }); }

  /* ================= rAF 帧循环 ================= */
  function scheduleFrame() {
    if (closed || rafId !== null) return;
    try {
      rafId = w.requestAnimationFrame(function (ts) { rafId = null; onFrame(ts); });
    } catch (err) { rafId = null; }
  }
  function onFrame(ts) {
    if (closed) return;
    scheduleFrame();
    frameSeq += 1;
    lastFrameTs = ts;
    if (isHidden()) {
      for (var h = 0; h < running.length; h += 1) running[h].discarded.hiddenFrames += 1;
      finalizeRunning('page-hidden-detected-in-frame', now());
      lastVisibleFrameTs = null;
      return;
    }
    /* 多分段并行时各自保留上帧时间；同分段每个 rAF 回调最多产生一个样本。 */
    var active = running.slice();
    if (active.length > 0) {
      for (var i = 0; i < active.length; i += 1) {
        var seg = active[i];
        if (seg._awaitFirst === true) {
          seg._awaitFirst = false; seg._prevTs = ts; seg._burstTs = ts; seg._burstCount = 1;
          seg.discarded.firstFrames += 1;
          continue;
        }
        var delta = ts - seg._prevTs;
        if (delta <= 0) { seg.discarded.nonPositiveIntervals += 1; continue; }
        seg.deltas.push(delta);
        seg._prevTs = ts;
        if (seg.firstAcceptedFrameAt === null) seg.firstAcceptedFrameAt = round(ts);
        seg.lastAcceptedFrameAt = round(ts);
        if (seg._burstTs === ts) seg._burstCount += 1; else { seg._burstTs = ts; seg._burstCount = 1; }
        if (seg._burstCount > seg.maxRafsWithSameTimestamp) seg.maxRafsWithSameTimestamp = seg._burstCount;
      }
      lastVisibleFrameTs = ts;
      return;
    }
    /* 空闲基线：没有运行分段且连续可见的帧间隔。 */
    if (lastVisibleFrameTs !== null) {
      var idleDelta = ts - lastVisibleFrameTs;
      if (idleDelta > 0) {
        idleDeltas.push(idleDelta);
        if (idleDeltas.length > LIMITS.idleDeltas) idleDeltas.splice(0, LIMITS.idleSplice);
      }
    }
    lastVisibleFrameTs = ts;
  }

  /* ================= 标记 / 汇总 / 导出 / 重置 ================= */
  function mark(name, data) {
    markers.push({ at: round(now()), name: typeof name === 'string' ? name : 'mark', data: data === undefined ? null : data });
    trimTail(markers, LIMITS.markers, 500);
  }
  function reset() {
    if (running.length) finalizeRunning('reset', now());
    segments.length = 0; longtasks.length = 0; longtaskSeen.length = 0; longtaskBufferedDuplicates = 0;
    resources.length = 0; fetchCalls.length = 0; markers.length = 0; idleDeltas.length = 0;
    segmentSeq = 0;
    lastVisibleFrameTs = null;
    pushVisibility('reset');
    return { ok: true, resetAt: round(now()) };
  }
  function segmentsView() {
    var out = [];
    for (var i = 0; i < segments.length; i += 1) {
      var s = segments[i];
      /* 每次读取时重算 longtask 归属：观察者回调与明细可能晚于 endSegment 到达。 */
      out.push(summaryOf(s));
    }
    return clone(out);
  }
  function getSummary() {
    var total = 0, max = 0;
    for (var j = 0; j < longtasks.length; j += 1) { total += longtasks[j].duration; if (longtasks[j].duration > max) max = longtasks[j].duration; }
    return {
      schema: VERSION, generatedAt: round(now()),
      clock: 'performance.now / rAF timestamp / PerformanceObserver (same timeOrigin, ms)',
      timeOrigin: typeof perf.timeOrigin === 'number' ? perf.timeOrigin : null,
      env: { innerWidth: w.innerWidth, innerHeight: w.innerHeight, devicePixelRatio: finiteNumber(w.devicePixelRatio, 1), visibilityState: stateName(), hidden: !!d.hidden },
      sampler: { frameCallbacksSeen: frameSeq, lastFrameTimestamp: lastFrameTs, closed: closed, segments: segments.length, running: running.map(function (s) { return s.id; }) },
      segments: segmentsView(),
      idle: idleSummary(),
      longtasks: { supported: observerSupported, observerActive: longtaskObserver !== null, bufferedRequested: longtaskBufferedRequested, error: longtaskError, count: longtasks.length, totalDurationMs: round(total), maxDurationMs: round(max), bufferedDuplicatesDeduped: longtaskBufferedDuplicates },
      timeline: { resources: resources.length, fetchCalls: fetchCalls.length, markers: markers.length, resourceObserverError: resourceError, fetchWrap: clone(fetchWrap) },
      visibility: { events: visibilityEvents, hiddenNow: !!d.hidden, visibilityStateNow: stateName(), lastLogEntry: visibilityLog.length ? visibilityLog[visibilityLog.length - 1] : null },
      thresholdsMs: THRESHOLDS.slice()
    };
  }
  function exportAll() {
    var rawSegments = [];
    for (var i = 0; i < segments.length; i += 1) {
      var s = segments[i];
      var copy = {};
      for (var k in s) if (Object.prototype.hasOwnProperty.call(s, k) && k.charAt(0) !== '_') copy[k] = (k === 'deltas' || k === 'flags' || k === 'discarded') ? clone(s[k]) : s[k];
      rawSegments.push(copy);
    }
    return clone({
      schema: VERSION, summary: getSummary(), segments: rawSegments,
      longtasks: longtasks, resources: resources, fetchCalls: fetchCalls, markers: markers, visibilityLog: visibilityLog
    });
  }

  var api = {
    version: VERSION, installed: true,
    start: startSegment, startSegment: startSegment,
    stop: endSegment, endSegment: endSegment, stopAll: stopAll,
    mark: mark, reset: reset, getSummary: getSummary, export: exportAll, getSegments: segmentsView,
    getState: function () { return clone({ summary: getSummary(), segments: segmentsView(), running: running.map(function (s) { return s.id; }) }); },
    /* 导出完整分段明细（含 deltas）；summary 里只有统计与丢弃计数。 */
    getDeltas: function (label) {
      var out = [];
      for (var i = 0; i < segments.length; i += 1) {
        var s = segments[i];
        if (label === undefined || label === null || s.label === label || s.id === label) {
          out.push({ id: s.id, label: s.label, state: s.state, startedAt: s.startedAt, endedAt: s.endedAt, durationMs: s.durationMs, deltas: s.deltas.slice() });
        }
      }
      return out;
    },
    getDebug: function () { return { frameCallbacksSeen: frameSeq, lastFrameTimestamp: lastFrameTs, rafPending: rafId !== null, running: running.map(function (s) { return { id: s.id, label: s.label, awaitFirst: s._awaitFirst === true, prevTs: s._prevTs, accepted: s.deltas.length }; }), observerSupported: observerSupported, longtaskObserverActive: longtaskObserver !== null, resourceObserverActive: resourceObserver !== null, fetchWrap: clone(fetchWrap) }; }
  };
  Object.defineProperties(api, {
    summary: { enumerable: true, get: function () { return getSummary(); } },
    /* 注意：api.longtasks 是字段（缓存数组快照，读取不重算）；api.summary 是每次调用 getSummary() 的新快照。 */
    segments: { enumerable: true, get: function () { return segmentsView(); } },
    longtasks: { enumerable: true, get: function () { return clone(longtasks); } },
    resources: { enumerable: true, get: function () { return clone(resources); } },
    fetchCalls: { enumerable: true, get: function () { return clone(fetchCalls); } },
    markers: { enumerable: true, get: function () { return clone(markers); } },
    timeline: { enumerable: true, get: function () { return clone({ markers: markers, fetchCalls: fetchCalls, resources: resources }); } },
    visibility: { enumerable: true, get: function () { return clone({ log: visibilityLog, events: visibilityEvents, hiddenNow: !!d.hidden, visibilityStateNow: stateName() }); } }
  });
  try { Object.defineProperty(w, '__A3_INTERACTION', { value: api, configurable: true, enumerable: true, writable: false }); }
  catch (err) { w.__A3_INTERACTION = api; }

  pushVisibility('init');
  startLongtaskObserver();
  startResourceObserver();
  startFetchWrap();
  scheduleFrame();
})();
