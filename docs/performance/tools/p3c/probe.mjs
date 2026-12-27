// Phase 3C probe (local fake provider, real backend + vite + headless Edge CDP). Observational only.
import { writeFileSync, mkdirSync } from "node:fs";
import { CdpBrowser, Page, sleep } from "../e2e/lib/cdp.mjs";

const VITE = process.env.P3C_VITE;
const API = process.env.P3C_API;
const PROVIDER = process.env.P3C_PROVIDER;
const OUT = process.env.P3C_OUT;
const LABEL = process.env.P3C_LABEL;
const SCENARIO = process.env.P3C_SCENARIO;
const EDGE_PORT = Number(process.env.P3C_EDGE_PORT || 5394);
const PERF = process.env.P3C_PERF_PROBE === "1";
const errors = [];

const INSTRUMENT = `
(function(){
  const w = window;
  w.__QIO_PERF = { events: [], longtasks: [], md: { count: 0, totalMs: 0 }, mdHook: false, esPatched: false };
  const perf = w.__QIO_PERF;
  try { const po = new PerformanceObserver((list) => { for (const e of list.getEntries()) perf.longtasks.push({ start: e.startTime, duration: e.duration }); }); po.observe({ entryTypes: ["longtask"] }); } catch (e) { perf.longtaskUnsupported = true; }
  const NativeES = w.EventSource;
  function WrappedES(url, config) {
    const es = new NativeES(url, config);
    perf.esUrl = String(url);
    const origAdd = es.addEventListener.bind(es);
    const wrappers = {};
    es.addEventListener = function(type, listener, opts) {
      const wrapped = function(ev) {
        try {
          const data = JSON.parse(ev.data);
          const id = ev.lastEventId || (data && data.id) || "";
          const raw = ev.data || "";
          perf.events.push({ type: type, id: id, data: data, atMs: performance.now(), epochMs: Date.now(), dataBytes: new TextEncoder().encode(raw).length, frameBytes: new TextEncoder().encode("id: " + id + "\\nevent: " + type + "\\ndata: " + raw + "\\n\\n").length });
        } catch (e) {}
        return listener.call(this, ev);
      };
      wrappers[type] = wrapped;
      return origAdd(type, wrapped, opts);
    };
    return es;
  }
  WrappedES.CONNECTING = NativeES.CONNECTING; WrappedES.OPEN = NativeES.OPEN; WrappedES.CLOSED = NativeES.CLOSED;
  WrappedES.prototype = NativeES.prototype;
  w.EventSource = WrappedES;
  perf.esPatched = true;
})();
`;

function visibleTextExpr() {
  return `(function(){
    const bubbles = [...document.querySelectorAll(".assist-bubble")];
    function visibleText(root) {
      let out = "";
      function walk(node) {
        if (node.nodeType === 3) { out += node.nodeValue || ""; return; }
        if (node.nodeType !== 1) return;
        const el = node;
        if (el.classList && (el.classList.contains("tw-char") || el.classList.contains("hljs-ln-numbers"))) return;
        const cs = getComputedStyle(el);
        if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") return;
        if (el.classList && (el.classList.contains("code-copy") || el.classList.contains("qio-sr-only") || el.getAttribute("aria-hidden") === "true")) return;
        if (el.tagName === "SCRIPT" || el.tagName === "STYLE") return;
        for (const c of el.childNodes) walk(c);
      }
      walk(root);
      return out;
    }
    const items = bubbles.map((b) => { const body = b.querySelector(".markdown-body"); return { text: body ? visibleText(body) : "", html: body ? body.innerHTML : "", busy: b.getAttribute("aria-busy"), id: b.closest("[data-message-id]") ? b.closest("[data-message-id]").getAttribute("data-message-id") : null }; });
    return items;
  })`;
}

function norm(s) { return String(s || "").replace(/\s+/g, " ").trim(); }

async function main() {
  const browser = await CdpBrowser.launch({ port: EDGE_PORT, headless: true });
  console.log("browser launched");
  const page = await Page.create(browser);
  console.log("page created");
  await browser.send("Page.addScriptToEvaluateOnNewDocument", { source: INSTRUMENT }, page.sessionId);
  await browser.send("Network.setCacheDisabled", { cacheDisabled: true }).catch(() => {});
  const started = Date.now();
  await page.goto(VITE + "/");
  console.log("initial url loaded");
  await page.waitFor("!!document.querySelector('#composer-input')", { timeout: 150000, label: "应用就绪" });
  console.log("app ready");
  await sleep(1200);
  if (PERF) {
    await page.eval(`(async function(){
      try {
        const mod = await import("/src/components/MarkdownContent.vue");
        const pipe = mod.markdownPipeline;
        if (pipe && !pipe.__qioPerfHooked) {
          const orig = pipe.render;
          pipe.render = function(src) { const t0 = performance.now(); try { return orig.call(this, src); } finally { window.__QIO_PERF.md.count += 1; window.__QIO_PERF.md.totalMs += performance.now() - t0; } };
          pipe.__qioPerfHooked = true;
        }
        return !!(pipe && pipe.render);
      } catch (e) { return "ERR:" + String(e); }
    })()`);
  }
  const setup = await page.eval(`(async function(){
    const q = async (p) => (await fetch("${PROVIDER}/__scenario", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ name: "${SCENARIO === "p1" ? "long" : SCENARIO === "p2" ? "markdown" : "segments"}", fixture: "${(OUT || "").replace(/\\/g, "/")}/fixture.txt" }) })).json();
    return { now: performance.now(), epoch: Date.now(), perfHook: !!window.__QIO_PERF, mdHook: !!(window.__QIO_PERF && window.__QIO_PERF.mdHook) };
  })()`);
  const prompt = "请用中文详细说明本轮性能验证的结论与依据。";
  const conv = await page.eval(`(function(){
    const t = document.querySelector("#composer-input");
    t.focus();
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
    setter.call(t, ${JSON.stringify(prompt)});
    t.dispatchEvent(new Event("input", { bubbles: true }));
    return { value: t.value, ready: (document.querySelector(".send-btn") || {}).getAttribute ? document.querySelector(".send-btn").getAttribute("data-ready") : null, mode: (document.querySelector(".send-btn") || {}).getAttribute ? document.querySelector(".send-btn").getAttribute("data-mode") : null };
  })()`);
  await sleep(150);
  // Per-frame sampler (observational) — records visible formal text length changes.
  await page.eval(`(function(){
    const perf = window.__QIO_PERF;
    perf.samples = []; perf.sampling = true;
    perf.mutCount = 0;
    const mo = new MutationObserver(function(muts){ perf.mutCount += muts.length; });
    mo.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["class", "aria-busy"] });
    const vis = ${visibleTextExpr()};
    let lastKey = "";
    function sample(){
      if (!perf.sampling) return;
      try {
        const items = vis();
        const all = items.map(i => i.text).join("\\n");
        const key = items.length + ":" + all.length + ":" + items.map(i => i.busy).join(",");
        if (key !== lastKey) { lastKey = key; perf.samples.push({ atMs: performance.now(), epochMs: Date.now(), totalChars: all.trim().length, count: items.length, busy: items.map(i => i.busy), htmlLen: items.reduce((a, i) => a + i.html.length, 0) }); }
      } catch (e) {}
      requestAnimationFrame(sample);
    }
    requestAnimationFrame(sample);
    return true;
  })()`);
  const sendAt = await page.eval(`(function(){ const perf = window.__QIO_PERF; perf.sendEpochMs = Date.now(); perf.sendAtMs = performance.now(); return { epochMs: perf.sendEpochMs, atMs: perf.sendAtMs, ready: document.querySelector(".send-btn").getAttribute("data-ready"), disabled: document.querySelector(".send-btn").disabled }; })()`);
  await page.click(".send-btn");
  // Wait for TURN_END (with timeout).
  const deadline = Date.now() + 90000;
  let turnEnd = null;
  while (Date.now() < deadline) {
    const st = await page.eval(`(function(){ const perf = window.__QIO_PERF; const ends = perf.events.filter(e => e.type === "TURN_END"); return { ends: ends.length, lastEndAt: ends.length ? ends[ends.length-1].epochMs : 0, assistant: perf.events.filter(e => e.type === "ASSISTANT").length, brief: ends.length ? {status: ends[ends.length-1].data.data.status, answerCount: (ends[ends.length-1].data.data.answers||[]).length, finalLen: String(ends[ends.length-1].data.data.final_content||"").length} : null }; })()`);
    if (st.ends >= 1) { turnEnd = st; break; }
    await sleep(150);
  }
  await sleep(1500); // let final markdown flush + settle
  const final = await page.eval(`(function(){
    const perf = window.__QIO_PERF;
    perf.sampling = false;
    const vis = ${visibleTextExpr()};
    const items = vis();
    return { items: items, events: perf.events.filter(e => e.type === "ASSISTANT" || e.type === "TURN_END" || e.type === "TOPIC_PHASE" || e.type === "RESYNC" || e.type === "ERROR" || e.type === "WARNING"), allEventCount: perf.events.length, longtasks: perf.longtasks, md: perf.md, samples: perf.samples, mutCount: perf.mutCount, send: { epochMs: perf.sendEpochMs, atMs: perf.sendAtMs }, esUrl: perf.esUrl, consoleErrors: [] };
  })()`);
  const consoleErrors = page.consoleErrors || [];
  let providerLog = null;
  try { providerLog = await (await fetch(PROVIDER + "/__log")).json(); } catch (e) { errors.push("provider log: " + e); }
  const res = { label: LABEL, scenario: SCENARIO, perf: PERF, setup: setup, conv: conv, turnEnd: turnEnd, sendAt: sendAt, final: final, consoleErrors: consoleErrors, providerRequests: (providerLog && providerLog.requests || []).map(r => ({ seq: r.seq, kind: r.kind, tool_count_available: r.tool_count_available, planned_tool: r.planned_tool, planned_tool_arguments: r.planned_tool_arguments, expected_text: r.expected_text, received_at: r.received_at, first_body_at: r.first_body_at, completed_at: r.completed_at, chunks: r.chunks, text_chars: r.text_chars })), errors: errors, pageStartedAt: started, browserVersion: browser.version && browser.version.Browser, finishedAt: Date.now() };
  writeFileSync(OUT + "/probe-result.json", JSON.stringify(res), "utf-8");
  await page.screenshot(OUT + "/final.png").catch(() => {});
  await browser.close();
}

let activeBrowser = null;
const _origLaunch = CdpBrowser.launch.bind(CdpBrowser);
CdpBrowser.launch = async function(opts) { const b = await _origLaunch(opts); activeBrowser = b; return b; };
main().then(() => { console.log("PROBE_OK"); process.exit(0); }).catch(async (err) => { console.error("PROBE_FAIL " + String(err && err.stack || err)); try { if (activeBrowser) { await activeBrowser.close(); } } catch (e) {} process.exit(2); });
