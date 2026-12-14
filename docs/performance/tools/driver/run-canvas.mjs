/**
 * Run the BoardCanvas production-build measurement for one prepared target.
 *
 *   node run-canvas.mjs --target a [--rounds 5] [--scenarios all] [--headful] [--no-trace]
 *
 * Writes out/canvas/<target>/raw-<scenario>.json, summary.json and screenshots.
 * Same fixture + same interaction path for every target; timing is taken from
 * CDP Performance metrics between phases, rAF samples inside the page, and one
 * tracing run per scenario (summary only).
 */
import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { CDPConnection, launchEdge, newPageTarget, killEdge } from "./cdp.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const verifyRoot = path.dirname(here);

const args = process.argv.slice(2);
function arg(name, fallback = "") {
  const index = args.indexOf("--" + name);
  return index >= 0 ? args[index + 1] : fallback;
}
const targetName = arg("target");
if (!targetName) {
  console.error("usage: node run-canvas.mjs --target <a|b|c> [--rounds 5] [--scenarios all] [--headful] [--no-trace]");
  process.exit(2);
}
const targetDir = path.join(verifyRoot, "canvas", "targets", targetName);
const metadata = JSON.parse(fs.readFileSync(path.join(targetDir, "target.json"), "utf8"));
const distDir = path.join(targetDir, "dist-perf");
if (!fs.existsSync(distDir)) {
  console.error("missing dist-perf for target " + targetName + "; run prepare.mjs first");
  process.exit(2);
}
const rounds = Number(arg("rounds", "5"));
const scenariosArg = arg("scenarios", "all");
const scenarioList = scenariosArg === "all"
  ? ["s1000x0", "s250x50", "s500x100", "s1000x200"]
  : scenariosArg.split(",").map((s) => s.trim()).filter(Boolean);
const headless = !args.includes("--headful");
const stepsScale = arg("steps", "1");
const skipProfile = args.includes("--no-profile");
const doTrace = !args.includes("--no-trace");
const outDir = path.join(verifyRoot, "out", "canvas", targetName);
fs.mkdirSync(outDir, { recursive: true });
fs.mkdirSync(path.join(outDir, "screenshots"), { recursive: true });

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".svg": "image/svg+xml",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".wasm": "application/wasm",
  ".map": "application/json",
};

function startStaticServer(rootDir) {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
      let filePath = path.join(rootDir, urlPath === "/" ? "index.html" : urlPath);
      if (!filePath.startsWith(rootDir)) {
        res.writeHead(403);
        res.end("forbidden");
        return;
      }
      if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) filePath = path.join(rootDir, "index.html");
      try {
        const data = fs.readFileSync(filePath);
        res.writeHead(200, { "Content-Type": MIME[path.extname(filePath).toLowerCase()] || "application/octet-stream", "Cache-Control": "no-cache" });
        res.end(data);
      } catch (err) {
        res.writeHead(500);
        res.end(String(err));
      }
    });
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.listen(0, "127.0.0.1", () => {
      const port = server.address().port;
      server.close(() => resolve(port));
    });
    server.on("error", reject);
  });
}

class Session {
  constructor(conn) {
    this.conn = conn;
  }

  async evaluate(expression, awaitPromise = true) {
    const result = await this.conn.send("Runtime.evaluate", {
      expression,
      awaitPromise,
      returnByValue: true,
      userGesture: true,
    }, 180000);
    if (result.exceptionDetails) {
      const detail = result.exceptionDetails;
      throw new Error("page exception: " + (detail.exception?.description || detail.text || JSON.stringify(detail)).slice(0, 1200));
    }
    return result.result?.value;
  }

  async settledMetrics() {
    await this.evaluate("new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(() => resolve(1), 120))))").catch(() => null);
    return this.metrics();
  }

  async metrics() {
    const result = await this.conn.send("Performance.getMetrics");
    const map = {};
    for (const entry of result.metrics || []) map[entry.name] = entry.value;
    return map;
  }

  async navigate(url) {
    await this.conn.send("Page.navigate", { url });
    await this.waitFor(async () => {
      const ready = await this.evaluate("document.readyState", false).catch(() => "loading");
      const flag = await this.evaluate("Boolean(window.__harness && window.__harness.ready)", false).catch(() => false);
      return ready === "complete" && flag === true;
    }, 30000, "page harness ready");
    await delay(50);
  }

  async waitFor(fn, timeoutMs, label) {
    const started = Date.now();
    while (true) {
      try {
        if (await fn()) return;
      } catch {
        /* retry */
      }
      if (Date.now() - started > timeoutMs) throw new Error("timeout waiting for " + label);
      await delay(100);
    }
  }

  async screenshot(file) {
    const result = await this.conn.send("Page.captureScreenshot", { format: "png", fromSurface: true });
    fs.writeFileSync(file, Buffer.from(result.data, "base64"));
    return file;
  }
}

function diffMetrics(a, b) {
  const out = {};
  for (const key of Object.keys(b)) {
    if (typeof b[key] === "number" && typeof a[key] === "number") out[key] = b[key] - a[key];
  }
  return out;
}

function gauges(m) {
  const out = {};
  for (const key of ["JSHeapUsedSize", "JSHeapTotalSize", "Nodes", "Documents", "LayoutCount", "RecalcStyleCount", "Frames"]) {
    if (typeof m[key] === "number") out[key] = m[key];
  }
  return out;
}

function phaseScript(metricsBefore, metricsAfter) {
  const diff = diffMetrics(metricsBefore, metricsAfter);
  return {
    scriptMs: Math.round((diff.ScriptDuration || 0) * 1000 * 1000) / 1000,
    layoutMs: Math.round((diff.LayoutDuration || 0) * 1000 * 1000) / 1000,
    styleMs: Math.round((diff.RecalcStyleDuration || 0) * 1000 * 1000) / 1000,
    taskMs: Math.round((diff.TaskDuration || 0) * 1000 * 1000) / 1000,
    layoutCount: diff.LayoutCount ?? null,
    styleCount: diff.RecalcStyleCount ?? null,
  };
}

const PAGE_ENV_EXPR = [
  "(() => {",
  "  const canvas = document.createElement('canvas');",
  "  const gl = canvas.getContext('webgl') || canvas.getContext('experimental-webgl');",
  "  let renderer = null;",
  "  let vendor = null;",
  "  if (gl) {",
  "    const ext = gl.getExtension('WEBGL_debug_renderer_info');",
  "    if (ext) {",
  "      renderer = gl.getParameter(ext.UNMASKED_RENDERER_WEBGL);",
  "      vendor = gl.getParameter(ext.UNMASKED_VENDOR_WEBGL);",
  "    }",
  "  }",
  "  return {",
  "    userAgent: navigator.userAgent,",
  "    platform: navigator.platform,",
  "    hardwareConcurrency: navigator.hardwareConcurrency,",
  "    deviceMemory: (navigator.deviceMemory === undefined ? null : navigator.deviceMemory),",
  "    dpr: window.devicePixelRatio,",
  "    innerWidth: window.innerWidth,",
  "    innerHeight: window.innerHeight,",
  "    screen: [screen.width, screen.height],",
  "    webglVendor: vendor,",
  "    webglRenderer: renderer,",
  "    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone",
  "  };",
  "})()",
].join("\n");

async function captureEnvironment(session) {
  const pageEnv = await session.evaluate(PAGE_ENV_EXPR);
  let edgeVersion = null;
  try {
    const resp = await fetch("http://127.0.0.1:" + session.port + "/json/version");
    edgeVersion = await resp.json();
  } catch {
    /* ignore */
  }
  let osInfo = null;
  try {
    osInfo = { platform: os.platform(), release: os.release(), arch: os.arch(), cpus: os.cpus().length, totalMemMB: Math.round(os.totalmem() / 1024 / 1024), hostname: os.hostname() };
  } catch {
    /* ignore */
  }
  return { edgeVersion, pageEnv, os: osInfo, headless, node: process.version };
}

// ---------------------------------------------------------------- trace utils

function parseTrace(events) {
  const threadName = new Map();
  for (const event of events) {
    if (event.name === "thread_name" && event.args?.name) threadName.set(event.pid + ":" + event.tid, event.args.name);
  }
  let mainPid = null;
  let mainTid = null;
  for (const [key, name] of threadName) {
    if (name === "CrRendererMain") {
      const parts = key.split(":").map(Number);
      mainPid = parts[0];
      mainTid = parts[1];
      break;
    }
  }
  const byName = new Map();
  let totalDur = 0;
  let count = 0;
  const draws = [];
  for (const event of events) {
    if (event.ph !== "X" || typeof event.dur !== "number") continue;
    if (mainPid !== null && (event.pid !== mainPid || event.tid !== mainTid)) continue;
    count += 1;
    totalDur += event.dur;
    const item = byName.get(event.name) || { name: event.name, count: 0, totalMs: 0, maxMs: 0 };
    item.count += 1;
    item.totalMs += event.dur / 1000;
    item.maxMs = Math.max(item.maxMs, event.dur / 1000);
    byName.set(event.name, item);
    if (event.name === "DrawFrame") draws.push(event.ts / 1000);
  }
  const list = [...byName.values()].sort((a, b) => b.totalMs - a.totalMs);
  const sumOf = (names) => list.filter((item) => names.includes(item.name)).reduce((acc, item) => acc + item.totalMs, 0);
  const SCRIPT_NAMES = ["FunctionCall", "EvaluateScript", "v8.run", "v8.callFunction", "v8.compile", "v8.profiler"];
  const scriptingMs = sumOf(SCRIPT_NAMES);
  const layoutMs = sumOf(["Layout", "UpdateLayoutTree", "Paint", "PrePaint", "Layerize", "CompositeLayers"]);

  // per-phase windows from console.timeStamp markers (name "TimeStamp", args.data.message)
  const markers = [];
  for (const event of events) {
    if (event.ph !== "I" && event.ph !== "i" && event.ph !== "X") continue;
    if (mainPid !== null && (event.pid !== mainPid || event.tid !== mainTid)) continue;
    if (event.name !== "TimeStamp") continue;
    const label = event.args && event.args.data ? event.args.data.message : undefined;
    if (typeof label === "string") markers.push({ label, ts: event.ts });
  }
  markers.sort((a, b) => a.ts - b.ts);
  const phaseWindows = {};
  const scriptSet = new Set(SCRIPT_NAMES);
  for (const marker of markers) {
    if (!marker.label.endsWith(":begin")) continue;
    const name = marker.label.slice(0, -":begin".length);
    const end = markers.find((other) => other.label === name + ":end" && other.ts >= marker.ts);
    if (!end) continue;
    let scriptUs = 0;
    let drawFrames = 0;
    let taskUs = 0;
    let layoutUs = 0;
    for (const event of events) {
      if (event.ph !== "X" || typeof event.dur !== "number") continue;
      if (mainPid !== null && (event.pid !== mainPid || event.tid !== mainTid)) continue;
      if (event.ts < marker.ts || event.ts > end.ts) continue;
      if (scriptSet.has(event.name)) scriptUs += event.dur;
      if (event.name === "DrawFrame") drawFrames += 1;
      if (event.name === "ThreadControllerImpl::RunTask" || event.name === "RunTask") taskUs += event.dur;
      if (event.name === "Layout" || event.name === "UpdateLayoutTree" || event.name === "Paint") layoutUs += event.dur;
    }
    phaseWindows[name] = {
      durationMs: (end.ts - marker.ts) / 1000,
      scriptMs: scriptUs / 1000,
      layoutMs: layoutUs / 1000,
      taskMs: taskUs / 1000,
      drawFrames,
    };
  }
  const frameDeltas = [];
  for (let i = 1; i < draws.length; i += 1) frameDeltas.push(draws[i] - draws[i - 1]);
  frameDeltas.sort((a, b) => a - b);
  return {
    mainThread: { pid: mainPid, tid: mainTid, name: mainPid !== null ? "CrRendererMain" : null },
    eventCount: events.length,
    completeEventsOnMain: count,
    busyMs: totalDur / 1000,
    scriptingMs,
    layoutPaintMs: layoutMs,
    drawFrameCount: draws.length,
    drawFrameDeltaP50: frameDeltas.length ? frameDeltas[Math.floor(frameDeltas.length / 2)] : null,
    drawFrameDeltaP95: frameDeltas.length ? frameDeltas[Math.min(frameDeltas.length - 1, Math.ceil(frameDeltas.length * 0.95) - 1)] : null,
    phaseWindows,
    topEvents: list.slice(0, 30),
  };
}

async function tracingRun(session, url, outFile) {
  const chunks = [];
  let completeResolve;
  const complete = new Promise((resolve) => {
    completeResolve = resolve;
  });
  const offData = session.conn.on("Tracing.dataCollected", (params) => {
    if (params && params.value) chunks.push(...params.value);
  });
  const offComplete = session.conn.on("Tracing.tracingComplete", () => completeResolve());
  await session.conn.send("Tracing.start", {
    categories: "devtools.timeline,disabled-by-default-devtools.timeline.frame,v8,blink.user_timing",
    options: "record-until-full",
    transferMode: "ReportEvents",
  });
  await session.navigate(url);
  await session.evaluate("window.__harness.prepare()");
  await session.evaluate("window.__harness.mount()");
  await session.evaluate("window.__harness.phaseDragCard()");
  await session.evaluate("window.__harness.phaseDragGroup()");
  await session.evaluate("window.__harness.phaseZoom()");
  await session.evaluate("window.__harness.phaseBoxSelect()");
  await session.conn.send("Tracing.end");
  await Promise.race([complete, delay(30000)]);
  offData();
  offComplete();
  const summary = parseTrace(chunks);
  fs.writeFileSync(outFile, JSON.stringify({ url, summary }, null, 2));
  return summary;
}

// ------------------------------------------------------- profiler (JS time)

function summarizeProfile(profile) {
  const nodes = new Map();
  for (const node of profile.nodes || []) nodes.set(node.id, node);
  const samples = profile.samples || [];
  const deltas = profile.timeDeltas || [];
  const selfByNode = new Map();
  let spanMs = 0;
  let jsMs = 0;
  for (let i = 0; i < samples.length; i += 1) {
    const dt = (deltas[i] || 0) / 1000;
    spanMs += dt;
    const node = nodes.get(samples[i]);
    const fn = node && node.callFrame ? node.callFrame.functionName : "";
    const idle = !fn || fn === "(idle)" || fn === "(root)" || fn === "(program)" || fn === "(garbage collector)" || fn === "(compiler)";
    if (idle) continue;
    jsMs += dt;
    selfByNode.set(samples[i], (selfByNode.get(samples[i]) || 0) + dt);
  }
  const top = [...selfByNode.entries()]
    .map(([id, ms]) => {
      const frame = nodes.get(id).callFrame || {};
      const url = String(frame.url || "");
      return { functionName: frame.functionName || "(anonymous)", file: url.split("/").pop(), line: frame.lineNumber, selfMs: Math.round(ms * 1000) / 1000 };
    })
    .sort((a, b) => b.selfMs - a.selfMs)
    .slice(0, 20);
  return { scriptMs: Math.round(jsMs * 1000) / 1000, spanMs: Math.round(spanMs * 1000) / 1000, top };
}

async function profileRun(session, url, outFile) {
  await session.navigate(url);
  await session.evaluate("window.__harness.prepare()");
  await session.conn.send("Profiler.enable");
  await session.conn.send("Profiler.setSamplingInterval", { interval: 200 });
  const phases = {};
  const runPhase = async (name, expression) => {
    const started = Date.now();
    await session.conn.send("Profiler.start");
    await session.evaluate(expression);
    const stopped = await session.conn.send("Profiler.stop");
    phases[name] = { ...summarizeProfile(stopped.profile), wallMs: Date.now() - started };
  };
  await runPhase("mount", "window.__harness.mount()");
  await runPhase("dragCard", "window.__harness.phaseDragCard()");
  await runPhase("dragGroup", "window.__harness.phaseDragGroup()");
  await runPhase("zoom", "window.__harness.phaseZoom()");
  await runPhase("boxSelect", "window.__harness.phaseBoxSelect()");
  await session.conn.send("Profiler.disable");
  fs.writeFileSync(outFile, JSON.stringify({ url, phases }, null, 2));
  return phases;
}

// -------------------------------------------------------------------- stats

function median(values) {
  const clean = values.filter((value) => typeof value === "number" && Number.isFinite(value));
  if (!clean.length) return null;
  const sorted = [...clean].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function mean(values) {
  const clean = values.filter((value) => typeof value === "number" && Number.isFinite(value));
  if (!clean.length) return null;
  return clean.reduce((acc, value) => acc + value, 0) / clean.length;
}

function summarizeRound(round) {
  const phases = round.metrics;
  const mountMetrics = round.mount || {};
  return {
    mountStableMs: mountMetrics.extra ? mountMetrics.extra.mountStableMs : null,
    mountRenderSyncMs: mountMetrics.extra ? mountMetrics.extra.mountRenderSyncMs : null,
    mountAfterRenderStableMs: mountMetrics.extra ? mountMetrics.extra.mountAfterRenderStableMs : null,
    mountScriptMs: phases.mount.scriptMs,
    mountLayoutMs: phases.mount.layoutMs,
    mountStyleMs: phases.mount.styleMs,
    dragCardScriptMs: phases.dragCard ? phases.dragCard.scriptMs : null,
    dragGroupScriptMs: phases.dragGroup ? phases.dragGroup.scriptMs : null,
    zoomScriptMs: phases.zoom ? phases.zoom.scriptMs : null,
    boxSelectScriptMs: phases.boxSelect ? phases.boxSelect.scriptMs : null,
    roundScriptMs: round.metrics.round.scriptMs,
    roundTaskMs: round.metrics.round.taskMs,
    dragCardP95: round.page.frameStats.dragCard.p95,
    dragGroupP95: round.page.frameStats.dragGroup.p95,
    zoomP95: round.page.frameStats.zoom.p95,
    boxSelectP95: round.page.frameStats.boxSelect.p95,
    allP95: round.page.frameStats.all.p95,
    dragCardSlow33: round.page.frameStats.dragCard.slow33Ratio,
    dragGroupSlow33: round.page.frameStats.dragGroup.slow33Ratio,
    zoomSlow33: round.page.frameStats.zoom.slow33Ratio,
    boxSelectSlow33: round.page.frameStats.boxSelect.slow33Ratio,
    allSlow33: round.page.frameStats.all.slow33Ratio,
    allMaxFrameMs: round.page.frameStats.all.max,
    longTaskCount: round.page.longTasks.count,
    longTaskTotalMs: round.page.longTasks.totalMs,
    heapUsedMB: round.metrics.finalHeap.JSHeapUsedSize ? round.metrics.finalHeap.JSHeapUsedSize / 1024 / 1024 : null,
    heapTotalMB: round.metrics.finalHeap.JSHeapTotalSize ? round.metrics.finalHeap.JSHeapTotalSize / 1024 / 1024 : null,
    nodes: round.metrics.finalHeap.Nodes ?? null,
    consoleErrors: round.page.consoleErrorCount,
  };
}

function summarizeScenario(scenario, measuredRounds, traceSummary) {
  const rows = measuredRounds.map(summarizeRound);
  const rowsFiltered = rows.filter(Boolean);
  const keys = rowsFiltered.length ? Object.keys(rowsFiltered[0]) : [];
  const summary = {};
  for (const key of keys) {
    const values = rowsFiltered.map((row) => row[key]).filter((value) => typeof value === "number" && Number.isFinite(value));
    summary[key] = { median: median(values), mean: mean(values), min: values.length ? Math.min(...values) : null, max: values.length ? Math.max(...values) : null, samples: values.length };
  }
  return { scenario, rounds: rowsFiltered.length, metrics: summary, trace: traceSummary };
}

// --------------------------------------------------------------------- main

async function main() {
  const serverInfo = await startStaticServer(distDir);
  const server = serverInfo.server;
  const debugPort = await freePort();
  const profileDir = path.join(verifyRoot, "out", "edge-profile", targetName + "-" + Date.now());
  fs.mkdirSync(profileDir, { recursive: true });
  const edgePath = "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
  const edge = await launchEdge({ edgePath, port: debugPort, profileDir, headless });
  let session = null;
  let cdp = null;
  try {
    const pageInfo = await newPageTarget(debugPort, "about:blank");
    cdp = new CDPConnection(pageInfo.webSocketDebuggerUrl);
    await cdp.connect();
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Performance.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 900, deviceScaleFactor: 1, mobile: false });
    session = new Session(cdp);
    session.port = debugPort;
    const baseUrl = "http://127.0.0.1:" + serverInfo.port + "/index.html";
    const environment = await captureEnvironment(session);
    environment.target = metadata;
    environment.measurement = { measuredRounds: rounds, stepsScale: Number(stepsScale), headless, trace: doTrace, profile: !skipProfile };
    environment.harness = { dist: path.relative(verifyRoot, distDir), baseUrl };
    fs.writeFileSync(path.join(outDir, "environment.json"), JSON.stringify(environment, null, 2));

    const allScenarios = [];
    for (const scenario of scenarioList) {
      const scenarioStarted = Date.now();
      const records = [];
      const urlFor = (roundIndex) => baseUrl + "?scenario=" + scenario + "&mode=perf&round=" + roundIndex + "&t=" + roundIndex + "&steps=" + stepsScale;
      const total = rounds + 1;
      for (let index = 0; index < total; index += 1) {
        const isWarmup = index === 0;
        const url = urlFor(index);
        await session.navigate(url);
        const prep = await session.evaluate("window.__harness.prepare()");
        const m0 = await session.settledMetrics();
        const mount = await session.evaluate("window.__harness.mount()");
        const m1 = await session.settledMetrics();
        let screenshot = null;
        if (isWarmup) screenshot = await session.screenshot(path.join(outDir, "screenshots", scenario + "-mount.png"));
        const dragCard = await session.evaluate("window.__harness.phaseDragCard()");
        const m2 = await session.settledMetrics();
        const dragGroup = await session.evaluate("window.__harness.phaseDragGroup()");
        const m3 = await session.settledMetrics();
        const zoom = await session.evaluate("window.__harness.phaseZoom()");
        const m4 = await session.settledMetrics();
        const boxSelect = await session.evaluate("window.__harness.phaseBoxSelect()");
        const m5 = await session.settledMetrics();
        const finish = await session.evaluate("window.__harness.finish()");
        const m6 = await session.settledMetrics();
        if (isWarmup) await session.screenshot(path.join(outDir, "screenshots", scenario + "-selected.png"));
        records.push({
          scenario,
          round: index - 1,
          warmup: isWarmup,
          prep,
          mount,
          page: finish,
          phases: { dragCard, dragGroup, zoom, boxSelect },
          metrics: {
            mount: phaseScript(m0, m1),
            dragCard: phaseScript(m1, m2),
            dragGroup: phaseScript(m2, m3),
            zoom: phaseScript(m3, m4),
            boxSelect: phaseScript(m4, m5),
            round: phaseScript(m0, m6),
            finalHeap: gauges(m6),
          },
          wallMs: Date.now() - scenarioStarted,
          screenshot,
        });
        if (isWarmup) continue;
        fs.writeFileSync(path.join(outDir, "raw-" + scenario + ".json"), JSON.stringify({ scenario, rounds: records.filter((r) => !r.warmup), warmup: records[0], env: environment, updatedAt: new Date().toISOString() }, null, 2));
      }
      const measured = records.filter((record) => !record.warmup);
      let traceSummary = null;
      if (doTrace) {
        try {
          traceSummary = await tracingRun(session, urlFor(999), path.join(outDir, "trace-" + scenario + ".json"));
        } catch (err) {
          traceSummary = { error: String(err).slice(0, 500) };
        }
      }
      let profileSummary = null;
      if (!skipProfile) {
        try {
          profileSummary = await profileRun(session, urlFor(998), path.join(outDir, "profile-" + scenario + ".json"));
        } catch (err) {
          profileSummary = { error: String(err).slice(0, 500) };
        }
      }
      const scenarioSummary = summarizeScenario(scenario, measured, traceSummary);
      fs.writeFileSync(path.join(outDir, "summary-" + scenario + ".json"), JSON.stringify(scenarioSummary, null, 2));
      allScenarios.push({ summary: scenarioSummary, profile: profileSummary, wallSeconds: Math.round((Date.now() - scenarioStarted) / 1000) });
      console.log("[canvas] " + targetName + " " + scenario + " done in " + Math.round((Date.now() - scenarioStarted) / 1000) + "s: mountStable median=" + scenarioSummary.metrics.mountStableMs?.median + "ms, allP95=" + scenarioSummary.metrics.allP95?.median + "ms");
    }
    const summaryPath = path.join(outDir, "summary.json");
    let previous = null;
    try { previous = JSON.parse(fs.readFileSync(summaryPath, "utf8")); } catch { previous = null; }
    const mergedScenarios = [];
    if (previous && Array.isArray(previous.scenarios)) {
      for (const entry of previous.scenarios) {
        if (!allScenarios.some((item) => item.summary.scenario === entry.summary.scenario)) mergedScenarios.push(entry);
      }
    }
    mergedScenarios.push(...allScenarios);
    fs.writeFileSync(summaryPath, JSON.stringify({ target: targetName, metadata, env: environment, scenarios: mergedScenarios, measuredRounds: rounds, stepsScale: Number(stepsScale), measuredAt: new Date().toISOString() }, null, 2));
    console.log("[canvas] all done -> " + outDir);
  } finally {
    try {
      if (session) await session.conn.send("Browser.close", {}, 5000).catch(() => null);
    } catch {
      /* ignore */
    }
    killEdge(edge.child);
    server.close();
  }
}

main().catch((err) => {
  console.error("[canvas] FAILED: " + (err.stack || err));
  process.exit(1);
});