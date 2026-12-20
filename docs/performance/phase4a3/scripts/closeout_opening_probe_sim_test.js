#!/usr/bin/env node
/* QIO 4A3 closeout: simulated-only tests for opening_probe.js.
 * No real browser, backend, image codec or network is used. A tiny VM sandbox
 * provides deferred fetch bodies, promise-returning fake img.decode(), and a
 * fake DOM. Set QIO_PROBE_SOURCE to another snapshot to run the same checks
 * against a historical probe version (for example a red baseline check).
 */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const SOURCE = process.env.QIO_PROBE_SOURCE || path.join(__dirname, "opening_probe.js");
const sourceText = fs.readFileSync(SOURCE, "utf8");
const TARGET = "/api/attachments/att_test/content";

function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
}
async function flush(n = 12) { for (let i = 0; i < n; i++) await Promise.resolve(); }

function makeImg(src, o = {}) {
  const img = {
    tagName: "IMG", isConnected: o.isConnected !== false, complete: o.complete !== false,
    naturalWidth: o.naturalWidth === undefined ? 3200 : o.naturalWidth,
    naturalHeight: o.naturalHeight === undefined ? 2400 : o.naturalHeight,
    _rect: o.rect || { left: 136, top: 178, right: 356, bottom: 333, width: 220, height: 155 },
    _attrs: { src: src || "" }, src: src || "", currentSrc: src || "",
    _style: o.style || {},
    decodeCalls: 0, _pending: [], _decodeImpl: o.decode,
    getAttribute(k) { return this._attrs[k] === undefined ? null : this._attrs[k]; },
    getBoundingClientRect() { return this._rect; },
    decode() {
      img.decodeCalls++;
      if (img._decodeImpl) return img._decodeImpl(img._pending.length);
      const d = deferred(); img._pending.push(d); return d.promise;
    },
    setSource(next) { this.src = next; this.currentSrc = next; this._attrs.src = next; },
  };
  if (o.decodeSet === false) delete img.decode;
  return img;
}

function makeCard(id, img, o = {}) {
  const stateName = o.stateName || (img ? "cover" : "text");
  return {
    tagName: "ARTICLE", _id: id, _img: img, _style: o.style || {},
    getAttribute(k) {
      return ({ "data-card-id": id, "data-card-state": stateName, "data-cover": img ? "1" : "0" })[k] ?? null;
    },
    getBoundingClientRect() { return o.cardRect || { left: 120, top: 170, right: 380, bottom: 350, width: 260, height: 180 }; },
    querySelector(sel) {
      if (this._img && sel.indexOf("img") >= 0) return this._img;
      return null;
    },
    closest() { return null; },
  };
}

function load() {
  let clock = 0;
  const raf = new Map(); let rafSeq = 0;
  const counts = { createImageBitmap: 0, canvas2d: 0 };
  const state = { vp: null };
  class FakeResponse {
    constructor() { this.status = 200; this.ok = true; this._body = deferred(); this._blob = {}; }
    json() { return this._body.promise; }
    blob() { return Promise.resolve(this._blob); }
  }
  class FakeURL extends URL {}
  let objectUrlSeq = 0;
  FakeURL.createObjectURL = function (obj) { objectUrlSeq++; return "blob:mock-" + objectUrlSeq; };

  const stage = {
    inert: false, _attrs: {}, _style: {},
    getAttribute(k) { return this._attrs[k] === undefined ? null : this._attrs[k]; },
    hasAttribute() { return false; },
    closest() { return null; },
  };
  const sandbox = {
    console, performance: { now: () => clock, timeOrigin: 1000 },
    MutationObserver: class { observe() {} disconnect() {} },
    getComputedStyle(el) {
      const x = (el && el._style) || {};
      return { display: x.display || "block", visibility: x.visibility || "visible", opacity: x.opacity === undefined ? "1" : String(x.opacity) };
    },
    addEventListener() {}, removeEventListener() {},
    requestAnimationFrame(cb) { const id = ++rafSeq; raf.set(id, cb); return id; },
    cancelAnimationFrame(id) { raf.delete(id); },
    location: { href: "http://127.0.0.1:8765/#/conversation", origin: "http://127.0.0.1:8765" },
    history: { pushState() {}, replaceState() {} },
    URL: FakeURL,
    createImageBitmap() { counts.createImageBitmap++; return Promise.resolve({ close() {} }); },
    document: {},
    fetch(url, init) {
      const res = new FakeResponse();
      state.lastResponse = res;
      state.lastBlob = res._blob;
      return Promise.resolve(res);
    },
  };
  sandbox.window = sandbox;
  sandbox.Response = FakeResponse;
  sandbox.document = {
    documentElement: {},
    querySelector(sel) { return sel.indexOf("board-viewport") >= 0 ? state.vp : null; },
    querySelectorAll(sel) { return sel.indexOf("article[data-im") >= 0 && state.vp ? state.vp._cards : []; },
  };
  vm.createContext(sandbox);
  vm.runInContext(sourceText, sandbox, { filename: path.basename(SOURCE) });

  function stageAttrs(boardId, topicId) {
    stage._attrs["data-board-id"] = boardId === undefined ? "board-real" : boardId;
    stage._attrs["data-topic-id"] = topicId || "topic-real";
    stage._attrs["data-switch-phase"] = "ready";
  }
  stageAttrs();
  function setView(cards) {
    const surface = { style: { transform: "translate(0px, 0px) scale(1)" } };
    state.vp = {
      tagName: "DIV", _cards: cards || [],
      getBoundingClientRect() { return { left: 28, top: 98, right: 1628, bottom: 998, width: 1600, height: 900 }; },
      closest(sel) { return sel.indexOf("interactive-stage") >= 0 ? stage : null; },
      querySelector(sel) { return sel === ".board-surface" ? surface : null; },
      querySelectorAll(sel) { return sel.indexOf("article[data-im") >= 0 ? this._cards : []; },
      _style: {},
    };
  }
  const h = {
    sandbox, state, stage, counts, stageAttrs, setView,
    probe() { const p = sandbox.__A3_OPENING; assert.ok(p, "the injected probe initializes"); return p; },
    clock() { return clock; },
    setClock(ms) { clock = ms; },
    tick(ms) {
      clock = ms;
      const queued = [...raf.values()]; raf.clear();
      for (const cb of queued) cb(clock);
    },
    configure(patch) {
      const p = h.probe(); p.reset({ config: true });
      const cfg = Object.assign({ boardId: "board-real", topicId: "topic-real", autoTargets: false,
        autoResetOnEntry: true, stableFrames: 3, idleMs: 300, heartbeatMs: 250, maxDurationMs: 5000 }, patch || {});
      const out = p.configure(cfg);
      assert.ok(out.ok, "configure accepted: " + JSON.stringify(out));
      return out;
    },
    snapshot() { return h.probe().snapshot(); },
    autos() { return h.snapshot().marks.filter(m => m.source === "auto"); },
    once(name) {
      const a = h.autos().filter(m => m.name === name);
      assert.equal(a.length, 1, "exactly one auto " + name);
      return a[0];
    },
  };
  return h;
}

async function responseFor(h, pathName) {
  const res = await h.sandbox.fetch(pathName);
  void res.json().then(() => {}); // attach body consumer without awaiting the still-pending deferred
  await flush();
  return res;
}
function resolveBody(h, res, value) { res._body.resolve(value === undefined ? { cards: [] } : value); }

async function attachTarget(h) {
  // FakeResponse.blob resolves this._blob, tracked by the probe blobOwners wrapper.
  // Use a wrapper that exposes blob directly (not JSON) to register attachment ownership.
  const res = await responseFor(h, TARGET);
  await flush();
  let blob = res._blob;
  // Register via wrapped Response.prototype.blob on this same Response: call raw blob first?
  // The probe was injected before fetch; Response.prototype.blob is wrapped already.
  const wrappedBlobPromise = res.blob();
  await flush();
  resolveBody(h, res, { ok: true });
  await flush();
  blob = await wrappedBlobPromise;
  // FakeResponse.blob() returned this._blob; URL.createObjectURL registers that exact object.
  const url = h.sandbox.URL.createObjectURL(blob);
  return { res, blob, url };
}

function assertPassiveReady(h, img, card, expect, label) {
  const snap = h.snapshot();
  const status = snap.state.lastProgress.statuses.find(s => s.attachmentId === "att_test");
  assert.ok(status, label + ": target status exists");
  assert.equal(status.ready, expect.ready, label + ": target readiness = " + JSON.stringify(status));
  assert.equal(status.cardId || null, expect.ready ? card.getAttribute("data-card-id") : null, label + ": accepted card identity");
  if (expect.ready) {
    assert.equal(h.once("T7").detail.criteria.includes("formal passive"), true, label + ": T7 boundaries");
    assert.equal(h.once("T7").detail.activeDecode, false, label + ": activeDecode false at T7");
  }
  assert.equal(img.decodeCalls, 0, label + ": formal must not actively call img.decode");
  assert.equal(h.sandbox.URL.createObjectURL === h.sandbox.URL.createObjectURL, true);
  assert.equal(snap.diagnosticDecode.enabled, false, label + ": no diagnostic mode active");
  assert.equal(snap.diagnosticDecode.calls, 0, label + ": diagnostic calls not made in formal mode");
}

async function formalScan(o = {}) {
  const h = load();
  h.configure({ boardId: "board-real", targetAttachmentIds: ["att_test"], diagnosticDecode: false });
  h.setClock(10); h.probe().start();
  const att = await attachTarget(h);
  const img = makeImg(att.url, o.img || {});
  const card = makeCard("s1-img-01", img, o.card || {});
  h.setView([card]);
  for (let i = 1; i <= 5; i++) h.tick(100 + i * 20);
  return { h, img, card, att };
}

async function testR1() {
  // Configured board: target selection picks exactly the configured target request,
  // T2 equals its actual issue time, and T3 is the same request's awaited body tDone.
  let h = load();
  h.configure({ boardId: "board-real" });
  h.setView([]);
  // A preceding board_default GET must remain in requests only, not become T2.
  h.setClock(5); const def = await responseFor(h, "/api/interactive/boards/board_default/state"); await flush();
  h.setClock(8); resolveBody(h, def); await flush();
  h.setClock(20); h.probe().start();
  const target = await responseFor(h, "/api/interactive/boards/board-real/state"); await flush();
  // T2 should be issued even before body completion, with original issue t=20.
  let t2 = h.once("T2"); let r = h.snapshot().requests.find(x => x.boardId === "board-real");
  assert.equal(r.t0, 20, "fixture request issue raw t0");
  assert.equal(t2.t, r.t0, "T2 equals target request tIssue, not discovery rAF");
  assert.equal(t2.detail.requestId, r.id);
  assert.equal(t2.detail.boardId, r.boardId);
  assert.equal(h.snapshot().autoMarks.includes("T3"), false, "no T3 before body read settles");
  h.setClock(73); resolveBody(h, target, { cards: ["x"] }); await flush();
  r = h.snapshot().requests.find(x => x.boardId === "board-real");
  assert.equal(r.tDone, 73, "fixture body completion raw tDone");
  h.tick(76); // first microtask/rAF discovers the already-completed request
  assert.equal(h.once("T3").t, r.tDone, "T3 equals target request original tDone");
  assert.equal(h.once("T3").detail.requestId, r.id, "T2/T3 share request id");
  assert.equal(h.once("T3").detail.boardId, "board-real");
  assert.equal(h.once("T3").detail.tBodyDone, r.tDone); assert.equal(h.once("T3").detail.tIssue, r.t0);
  assert.equal(h.snapshot().derived.t2ToT3Ms, 53);
  // Later rAF discovery and repeated markOnce must not move or duplicate T2/T3.
  for (let i = 0; i < 4; i++) h.tick(300 + i * 30);
  assert.equal(h.once("T2").t, 20); assert.equal(h.once("T3").t, 73);
  assert.equal(h.snapshot().marks.filter(m => m.source === "auto" && m.name === "T3").length, 1);
  assert.equal(h.snapshot().state.t2, 20); assert.equal(h.snapshot().state.t3, 73);
  // Explicit timestamp 0 survives markOnce -> addMark; do not treat 0 as absent.
  h = load(); h.configure({ boardId: "board-zero" }); h.stageAttrs("board-zero"); h.setView([]);
  h.setClock(0); h.probe().start();
  const zero = await responseFor(h, "/api/interactive/boards/board-zero/state"); await flush();
  h.setClock(11); resolveBody(h, zero); await flush(); h.tick(12);
  const zr = h.snapshot().requests.find(x => x.boardId === "board-zero");
  assert.equal(zr.t0, 0); assert.equal(zr.tDone, 11);
  assert.equal(h.once("T2").t, 0, "explicit zero is preserved through markOnce/addMark");
  assert.equal(h.snapshot().state.t2, 0, "state.t2 records explicit zero");
  assert.equal(h.once("T3").t, 11);
  h.setClock(150); h.tick(180); assert.equal(h.once("T2").t, 0);
  // Observed-stage-boardId fallback also passes the raw request's t0 (not rAF discovery).
  h = load(); h.configure({ boardId: "" }); h.setClock(14); h.probe().start();
  const lateBoard = await responseFor(h, "/api/interactive/boards/observed-board/state"); await flush();
  h.stageAttrs("observed-board"); h.setView([]);
  h.setClock(41); resolveBody(h, lateBoard); await flush(); h.tick(130);
  const ro = h.snapshot().requests.find(x => x.boardId === "observed-board");
  assert.equal(ro.t0, 14); assert.equal(ro.tDone, 41);
  assert.equal(h.once("T2").t, 14); assert.equal(h.once("T2").t, ro.t0);
  assert.equal(h.once("T3").t, 41); assert.equal(h.once("T3").t, ro.tDone);
  assert.equal(h.once("T2").detail.requestId, h.once("T3").detail.requestId);
  // Static call audit: only T2/T3 supply explicit timestamps; all other markOnce sites use current time.
  const calls = sourceText.split("\n").filter(line => /markOnce\(\"/.test(line));
  assert.ok(calls.length > 5, "audited markOnce call sites");
  const explicit = calls.filter(c => c.includes('"auto"') && (/rec\.t0\s*\)/.test(c) || /rr2\.tDone\s*\)/.test(c) || /firstTargetReq\.t0\s*\)/.test(c)));
  assert.ok(explicit.some(c => c.includes('"T2"')) && explicit.some(c => c.includes('"T3"')), "T2/T3 explicitly supply timestamps");
  for (const c of calls) if (c.includes('"T3"')) assert.ok(c.includes('"auto", rr2.tDone'));
  for (const c of calls) if (c.includes('"T2"')) assert.ok(c.includes('"auto", rec.t0') || c.includes('"auto", firstTargetReq.t0'));
  console.log("PASS R1: target issue/body completion timestamps; explicit zero; same request+board; repeated-mark guard");
}

async function testR2Formal() {
  const { h, img } = await formalScan();
  assert.equal(img.decodeCalls, 0, "formal decode() calls = 0");
  assert.equal(h.counts.createImageBitmap, 0, "formal createImageBitmap calls = 0");
  const snap = h.snapshot();
  assert.equal(snap.measurementMode, "formal-passive-load-and-visibility");
  assert.equal(snap.autoMarks.includes("T7"), true); assert.equal(snap.autoMarks.includes("T8"), true);
  assert.equal(h.once("T7").detail.activeDecode, false); assert.equal(h.once("T8").detail.activeDecode, false);
  assert.ok(h.once("T8").detail.criteria.includes("not final decode/raster/composite proof"));
  const t7 = h.once("T7"); const t8 = h.once("T8");
  assert.equal(t7.detail.criteria.includes("not final decode/raster/compositing proof"), true);
  assert.ok(snap.state.lastProgress.statuses[0].state === "ready");
  assertEqualBoundary(snap);
  for (const i of [1,2,3,4,5]) h.tick(190 + i * 10);
  assert.equal(img.decodeCalls, 0, "repeated formal samples still do not call decode()");
  assert.equal(h.autos().filter(m => m.name === "T7").length, 1);
  assert.equal(h.autos().filter(m => m.name === "T8").length, 1);
  console.log("PASS R2 formal: zero active decode/ImageBitmap; passive positive readiness; single T7/T8");
}
function assertEqualBoundary(snap) {
  assert.ok(snap.readinessBoundary.includes("do not call decode()/createImageBitmap()"));
  assert.ok(snap.readinessBoundary.includes("do not establish exact browser decode completion, rasterization, compositing or on-screen presentation"));
}

async function testR2Invalid() {
  const variants = [
    { name: "disconnected", img: { isConnected: false, decodeSet: false } },
    { name: "incomplete", img: { complete: false, naturalWidth: 0, naturalHeight: 0 } },
    { name: "failed-load-naturalWidth-0", img: { naturalWidth: 0, naturalHeight: 0 } },
    { name: "naturalHeight-0", img: { naturalHeight: 0 } },
    { name: "zero-width-rect", img: { rect: { left: 136, top: 178, right: 136, bottom: 333, width: 0, height: 155 } } },
    { name: "zero-height-rect", img: { rect: { left: 136, top: 178, right: 356, bottom: 178, width: 220, height: 0 } } },
    { name: "display-none", img: { style: { display: "none" } } },
    { name: "visibility-hidden", img: { style: { visibility: "hidden" } } },
    { name: "transparent", img: { style: { opacity: "0" } } },
    { name: "outside-viewport", img: { rect: { left: 2000, top: 200, right: 2200, bottom: 350, width: 200, height: 150 } } },
    { name: "outside-card", img: { rect: { left: 1200, top: 700, right: 1400, bottom: 850, width: 200, height: 150 } } },
    { name: "hidden-card", card: { style: { opacity: 0 } } },
  ];
  for (const v of variants) {
    const { h, img, card } = await formalScan(v);
    const snap = h.snapshot();
    const state = snap.state.lastProgress.statuses.find(s => s.attachmentId === "att_test");
    assert.ok(state, v.name + ": image target has a status");
    assert.equal(state.ready, false, v.name + ": invalid image must not be ready");
    assert.equal(snap.autoMarks.includes("T7"), false, v.name + ": no T7 for invalid image");
    assert.equal(snap.autoMarks.includes("T8"), false, v.name + ": no T8 for invalid image");
    assert.equal(img.decodeCalls, 0, v.name + ": invalid still never decoded actively");
    assert.equal(h.counts.createImageBitmap, 0, v.name + ": no active bitmap creation");
    assert.equal(true, card !== undefined);
  }
  // Attachment identity is mandatory: correctly loaded/visible image with unknown attachment
  // (unwrapped blob URL) is excluded; wrong target attachment cannot satisfy target check.
  let h = load(); h.configure({ boardId: "board-real", targetAttachmentIds: ["att_other"] }); h.setClock(10); h.probe().start();
  const att = await attachTarget(h); const img = makeImg("blob:unknown-origin"); h.setView([makeCard("s1-img-01", img)]);
  for (let i=1;i<=5;i++) h.tick(200+i*20);
  let s = h.snapshot().state.lastProgress.statuses[0]; assert.equal(s.ready, false, "unknown blob attachment is not accepted");
  assert.equal(h.snapshot().autoMarks.includes("T7"), false);
  h = load(); h.configure({ boardId: "board-real", targetAttachmentIds: ["att_other"] }); h.setClock(10); h.probe().start();
  const att2 = await attachTarget(h); const img2 = makeImg(att2.url); h.setView([makeCard("s1-img-01", img2)]);
  for (let i=1;i<=5;i++) h.tick(200+i*20);
  s = h.snapshot().state.lastProgress.statuses[0]; assert.equal(s.attachmentId, "att_other"); assert.equal(s.ready, false, "other attachment does not satisfy desired target");
  assert.equal(s.state, "not-visible-or-not-observed", "only att_test element is mounted, not att_other");
  assert.equal(h.snapshot().state.lastProgress.readyCount, 0);
  assert.equal(img.decodeCalls, 0); assert.equal(img2.decodeCalls, 0);
  console.log("PASS R2 invalid: disconnected/incomplete/failed/zero-rect/hidden/transparent/outside/identity excluded, zero active decode");
}

async function testR2Diagnostic() {
  const h = load();
  h.configure({ boardId: "board-real", targetAttachmentIds: ["att_test"], diagnosticDecode: true });
  h.setClock(10); h.probe().start();
  const att = await attachTarget(h);
  const img = makeImg(att.url);
  const card = makeCard("s1-img-01", img);
  h.setView([card]);
  h.tick(120);
  assert.equal(img.decodeCalls, 1, "first diagnostic decode call");
  assert.equal(h.snapshot().diagnosticDecode.enabled, true);
  assert.equal(h.snapshot().diagnosticDecode.calls, 1);
  let status = h.snapshot().state.lastProgress.statuses[0];
  assert.equal(status.state, "ready", "passive load/visibility does not depend on active decode");
  assert.equal(h.snapshot().state.diagnosticDecodePending, 1, "diagnostic promise remains pending");
  assert.equal(h.once("T7").detail.activeDecode, true, "T7 boundary metadata discloses diagnostic mode");
  h.tick(140); h.tick(160);
  assert.equal(img.decodeCalls, 1, "same element+src pending: still only one decode()");
  assert.equal(img._pending.length, 1, "only one in-flight deferred decode promise");
  assert.equal(h.snapshot().diagnosticDecode.entries.length, 1);
  assert.equal(h.snapshot().state.diagnosticDecodePending, 1);
  // Switch source while old pending: immediately starts one new decode for new src.
  // Register the replacement Object URL from the same fake Blob to preserve attachment identity.
  const attachedBlob = h.state.lastBlob; const nextUrl = h.sandbox.URL.createObjectURL(attachedBlob);
  img.setSource(nextUrl);
  h.tick(180); h.tick(182);
  assert.equal(img.decodeCalls, 2, "new source permits new active diagnostic");
  assert.equal(img._pending.length, 2);
  let entries = h.snapshot().diagnosticDecode.entries;
  assert.equal(entries.length, 2); assert.equal(entries[0].superseded, true); assert.equal(entries[0].state, "pending");
  assert.equal(entries[1].superseded, false); assert.equal(entries[1].state, "pending");
  h.tick(200); h.tick(202); assert.equal(img.decodeCalls, 2, "new source pending must not re-call decode");
  // The old Promise settles late (success): new pending state is not polluted or marked ready.
  img._pending[0].resolve(); await flush(); h.tick(220); h.tick(222);
  // Use small 2 ms rAF increments here: after a decode settles, the probe's
  // allReadyFrames protects T8; sampling continues rather than the T9 timeout.
  assert.equal(img.decodeCalls, 2);
  entries = h.snapshot().diagnosticDecode.entries;
  assert.equal(entries[0].state, "pending", "superseded completion does not mutate old entry");
  assert.equal(entries[1].state, "pending", "old success does not mark the new source ready");
  assert.equal(h.snapshot().state.diagnosticDecodePending, 1, "new diagnostic is still pending");
  // Only the new current Promise settles the current entry.
  img._pending[1].resolve(); await flush(); h.tick(240); h.tick(242);
  entries = h.snapshot().diagnosticDecode.entries;
  assert.equal(entries[1].state, "ready"); assert.equal(img.decodeCalls, 2);
  assert.equal(h.snapshot().state.diagnosticDecodePending, 0);
  h.tick(260); h.tick(280); assert.equal(img.decodeCalls, 2, "ready same source still only one call");
  // Switching to another source starts exactly one new diagnostic; late old rejection cannot poison it.
  img.setSource(h.sandbox.URL.createObjectURL(attachedBlob)); h.tick(300); h.tick(302);
  assert.equal(img.decodeCalls, 3);
  img._pending[1].reject(new Error("late old failure")); await flush(); h.tick(320);
  entries = h.snapshot().diagnosticDecode.entries;
  assert.equal(entries.length, 3); assert.equal(entries[2].state, "pending", "old rejection does not poison new entry");
  img._pending[2].resolve(); await flush(); h.tick(340);
  assert.equal(h.snapshot().diagnosticDecode.entries[2].state, "ready");
  assert.equal(h.snapshot().diagnosticDecode.entries[1].state, "ready", "previous completed state is not overwritten");
  // Reset drops per-window diagnostic entries/count and restores formal default off.
  h.probe().reset({ config: true }); const r = h.snapshot();
  // reset({config:true}) intentionally keeps the configured mode for the same window but clears diagnostic observations.
  assert.equal(r.config.diagnosticDecode, true); assert.equal(r.diagnosticDecode.enabled, true); assert.equal(r.diagnosticDecode.calls, 0); assert.equal(r.diagnosticDecode.entries.length, 0);
  h.probe().reset({ config: false }); const fresh = h.snapshot();
  assert.equal(fresh.config.diagnosticDecode, false); assert.equal(fresh.diagnosticDecode.enabled, false, "default reset returns to formal passive mode");
  // Decode rejection and sync throw/synchronous thenable edge cases never spin another call.
  for (const [label, impl, expected] of [
    ["reject", () => Promise.reject(new Error("expected fake reject")), "failed"],
    ["throw", () => { throw new Error("expected fake sync throw"); }, "failed"],
    ["non-promise", () => undefined, "ready"],
  ]) {
    const x = load(); x.configure({ boardId: "board-real", targetAttachmentIds: ["att_test"], diagnosticDecode: true });
    x.setClock(10); x.probe().start(); const a = await attachTarget(x); const im = makeImg(a.url, { decode: impl }); x.setView([makeCard("s1-img-01", im)]);
    x.tick(100); x.tick(120); x.tick(140); await flush(); x.tick(142); await flush(); x.tick(144);
    assert.equal(im.decodeCalls, 1, label + ": one attempt, no retry loop");
    assert.equal(x.snapshot().diagnosticDecode.entries[0].state, expected, label + ": terminal state recorded");
  }
  console.log("PASS R2 diagnostic: one per element+source pending; source change new call; stale completion/rejection isolated; sync throw handled");
}

async function run() {
  await testR1();
  await testR2Formal();
  await testR2Invalid();
  await testR2Diagnostic();
  console.log("ALL PASS simulated opening probe checks (source: " + path.basename(SOURCE) + ")");
  process.__qioSimPassed = true;
}
run().catch(e => { console.error("FAIL", e && e.stack || e); process.exitCode = 1; });
// Keep explicit completion visible to a shell harness; unresolved fake Promises must not silently exit green.
process.on("beforeExit", () => { if (!process.__qioSimPassed) { console.error("FAIL: simulated run did not reach completion"); process.exitCode = 1; } });
