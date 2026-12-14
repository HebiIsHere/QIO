/**
 * Run the BoardCanvas production-build measurement for one prepared target.
 *
 *   node run-canvas.mjs --target b --target-dir <verify>/canvas/targets/b --out-dir <out>/canvas/b
 *                       [--scenarios s1000x0,s250x50] [--rounds 5] [--steps 1]
 *                       [--expect-sha <sha>] [--edge-path <msedge.exe>]
 *                       [--no-trace] [--no-profile] [--headful]
 *
 * Everything the browser does is driven through the real input pipeline
 * (CDP Input.dispatchMouseEvent / Input.dispatchKeyEvent). The page side only reports
 * where to press and whether the result really changed; this driver fails (non-zero
 * exit) on a missing target/metadata, a SHA mismatch, a mount timeout, a console error,
 * an interaction that was skipped, an interaction whose effect did not happen, and on
 * metrics with no valid sample. A missing metric is written as null, never as 0.
 *
 * Writes <out-dir>/raw-<scenario>.json, summary-<scenario>.json, summary.json,
 * trace-<scenario>.json, profile-<scenario>.json, environment.json and screenshots
 * (mount / selected / <phase>-before / <phase>-after of the warm-up round).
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
const KNOWN_SCENARIOS = ["s1000x0", "s250x50", "s500x100", "s1000x200"];
const PHASE_NAMES = ["dragCard", "dragGroup", "zoom", "boxSelect"];

const args = process.argv.slice(2);
function arg(name, fallback = "") {
  const index = args.indexOf("--" + name);
  return index >= 0 ? args[index + 1] : fallback;
}
const hasFlag = (name) => args.includes("--" + name);

const USAGE =
  "usage: node run-canvas.mjs --target <name> [--target-dir <dir>] [--out-dir <dir>] [--scenarios all|s1000x0,s250x50,...]\n" +
  "       [--rounds 5] [--steps 1] [--expect-sha <sha>] [--edge-path <msedge.exe>] [--no-trace] [--no-profile] [--headful]";

function fail(message) {
  console.error("[canvas] FAILED: " + message);
  process.exit(1);
}
function usage(message) {
  console.error("[canvas] " + message);
  console.error(USAGE);
  process.exit(2);
}

const targetName = arg("target");
if (!targetName) usage("--target is required");
if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(targetName)) usage("invalid --target: " + JSON.stringify(targetName));

const targetDir = path.resolve(arg("target-dir", path.join(verifyRoot, "canvas", "targets", targetName)));
const outDir = path.resolve(arg("out-dir", path.join(verifyRoot, "out", "canvas", targetName)));
const rounds = Number(arg("rounds", "5"));
const stepsScale = Number(arg("steps", "1"));
const scenariosArg = arg("scenarios", "all");
const expectSha = arg("expect-sha").toLowerCase();
const edgePath = arg("edge-path", process.env.QIO_EDGE_PATH || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe");
const headless = !hasFlag("headful");
const skipProfile = hasFlag("no-profile");
const doTrace = !hasFlag("no-trace");

if (!Number.isInteger(rounds) || rounds < 1) usage("--rounds must be an integer >= 1 (got " + arg("rounds") + ")");
if (!Number.isFinite(stepsScale) || stepsScale <= 0) usage("--steps must be a positive number (got " + arg("steps") + ")");
if (!fs.existsSync(edgePath)) fail("browser executable not found: " + edgePath + " (pass --edge-path or set QIO_EDGE_PATH)");
if (outDir === targetDir) usage("--out-dir must differ from --target-dir");
const scenarioList = scenariosArg === "all" ? [...KNOWN_SCENARIOS] : scenariosArg.split(",").map((item) => item.trim()).filter(Boolean);
if (!scenarioList.length) usage("--scenarios selected no scenario");
for (const scenario of scenarioList) {
  if (!KNOWN_SCENARIOS.includes(scenario)) usage("unknown scenario " + JSON.stringify(scenario) + " (known: " + KNOWN_SCENARIOS.join(", ") + ")");
}
if (new Set(scenarioList).size !== scenarioList.length) usage("--scenarios contains duplicates");

// ------------------------------------------------------- target + metadata
const metadataPath = path.join(targetDir, "target.json");
if (!fs.existsSync(metadataPath)) fail("missing target metadata: " + metadataPath + " (run canvas/prepare.mjs first)");
let metadata;
try {
  metadata = JSON.parse(fs.readFileSync(metadataPath, "utf8"));
} catch (error) {
  fail("cannot parse " + metadataPath + ": " + String(error));
}
const targetSha = metadata && metadata.git ? String(metadata.git.sha || "") : "";
if (!targetSha) fail("target.json has no recorded git SHA: " + metadataPath);
if (expectSha && targetSha.toLowerCase() !== expectSha) {
  fail("target SHA mismatch: " + targetDir + " was prepared at " + targetSha + " but --expect-sha is " + expectSha);
}
const distDir = path.join(targetDir, "dist-perf");
if (!fs.existsSync(path.join(distDir, "index.html"))) fail("missing dist-perf build: " + distDir + " (run canvas/prepare.mjs without --skip-build)");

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

// --------------------------------------------------------------- real input

/** Keyboard descriptor for the box-selection modifier (space), sent through CDP. */
const SPACE_KEY = { key: " ", code: "Space", windowsVirtualKeyCode: 32, nativeVirtualKeyCode: 32 };

async function dispatchMouse(cdp, type, point, extra = {}) {
  await cdp.send("Input.dispatchMouseEvent", {
    type,
    x: Math.round(point.x),
    y: Math.round(point.y),
    button: "left",
    buttons: type === "mouseReleased" ? 0 : 1,
    clickCount: 1,
    ...extra,
  });
}

async function dragMouse(cdp, from, to, steps, stepDelayMs = 16) {
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: Math.round(from.x), y: Math.round(from.y), button: "none", buttons: 0 });
  await dispatchMouse(cdp, "mousePressed", from);
  for (let index = 1; index <= steps; index += 1) {
    await dispatchMouse(cdp, "mouseMoved", { x: from.x + ((to.x - from.x) * index) / steps, y: from.y + ((to.y - from.y) * index) / steps });
    await delay(stepDelayMs);
  }
  await dispatchMouse(cdp, "mouseReleased", to);
  await delay(60);
}

async function dispatchWheel(cdp, point, deltaY) {
  await cdp.send("Input.dispatchMouseEvent", {
    type: "mouseWheel",
    x: Math.round(point.x),
    y: Math.round(point.y),
    deltaX: 0,
    deltaY,
    button: "none",
    buttons: 0,
  });
}

async function dispatchKey(cdp, type) {
  await cdp.send("Input.dispatchKeyEvent", { type, ...SPACE_KEY });
}

// --------------------------------------------------------------- phases

function phaseSteps(base, stepsScale) {
  return Math.max(3, Math.round(base * stepsScale));
}

/**
 * locate -> (real browser input) -> complete. Throws on any explicit failure; a phase
 * that returned skipped:true is an error unless it is dragGroup in a zero-group scenario.
 */
async function executePhase(session, cdp, name, options) {
  const { warmup, outDir, scenario, stepsScale: scale } = options;
  const located = await session.evaluate("window.__harness.locate(" + JSON.stringify(name) + ")");
  if (!located || typeof located !== "object") throw new Error("phase " + name + ": locate returned nothing");
  if (!located.ok) throw new Error("phase " + name + ": " + (located.reason || "no target"));
  if (located.skipped) {
    if (name === "dragGroup" && /^0 groups/.test(String(located.reason || ""))) {
      return { skipped: true, reason: located.reason };
    }
    throw new Error("phase " + name + " was skipped: " + (located.reason || "no reason"));
  }
  const shots = { before: null, after: null };
  if (warmup) shots.before = await session.screenshot(path.join(outDir, "screenshots", scenario + "-" + name + "-before.png"));
  await session.evaluate("window.__harness.begin(" + JSON.stringify(name) + ")");
  if (name === "dragCard") {
    await dragMouse(cdp, located.point, located.end, phaseSteps(12, scale));
  } else if (name === "dragGroup") {
    await dragMouse(cdp, located.point, located.end, phaseSteps(10, scale));
  } else if (name === "zoom") {
    const steps = phaseSteps(10, scale);
    for (let index = 0; index < steps; index += 1) {
      await dispatchWheel(cdp, located.point, -120);
      await delay(16);
    }
    for (let index = 0; index < steps; index += 1) {
      await dispatchWheel(cdp, located.point, 120);
      await delay(16);
    }
  } else if (name === "boxSelect") {
    const steps = phaseSteps(12, scale);
    await dispatchKey(cdp, "rawKeyDown");
    try {
      await dragMouse(cdp, located.point, located.end, steps);
    } finally {
      await dispatchKey(cdp, "keyUp");
    }
    const multi = await session.evaluate("window.__harness.attachMultiDrag()");
    if (!multi || !multi.ok) throw new Error("phase boxSelect: no multi-select drag source: " + ((multi && multi.reason) || "none"));
    await dragMouse(cdp, multi.point, multi.end, phaseSteps(10, scale));
  } else {
    throw new Error("unknown phase " + name);
  }
  const result = await session.evaluate("window.__harness.complete(" + JSON.stringify(name) + ")");
  if (!result || typeof result !== "object") throw new Error("phase " + name + ": complete returned nothing");
  if (result.skipped) throw new Error("phase " + name + " ended skipped: " + (result.reason || "no reason"));
  if (!result.ok) throw new Error("phase " + name + " check failed: " + (result.reason || "no reason") + "\n  detail: " + JSON.stringify(result).slice(0, 4000));
  if (warmup) shots.after = await session.screenshot(path.join(outDir, "screenshots", scenario + "-" + name + "-after.png"));
  return { ...result, screenshots: shots };
}

// --------------------------------------------------------------- metrics

function diffMetrics(before, after) {
  const out = {};
  const keys = new Set([...Object.keys(before || {}), ...Object.keys(after || {})]);
  for (const key of keys) {
    const a = before ? before[key] : undefined;
    const b = after ? after[key] : undefined;
    // A metric that one side does not report is written as null; it never becomes 0.
    out[key] = typeof a === "number" && typeof b === "number" ? b - a : null;
  }
  return out;
}

function gauges(metrics) {
  const out = {};
  for (const key of ["JSHeapUsedSize", "JSHeapTotalSize", "Nodes", "Documents", "LayoutCount", "RecalcStyleCount", "Frames"]) {
    out[key] = typeof metrics[key] === "number" ? metrics[key] : null;
  }
  return out;
}

function msOrNull(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.round(value * 1000 * 1000) / 1000;
}

function phaseScript(metricsBefore, metricsAfter) {
  const diff = diffMetrics(metricsBefore, metricsAfter);
  return {
    scriptMs: msOrNull(diff.ScriptDuration),
    layoutMs: msOrNull(diff.LayoutDuration),
    styleMs: msOrNull(diff.RecalcStyleDuration),
    taskMs: msOrNull(diff.TaskDuration),
    layoutCount: typeof diff.LayoutCount === "number" ? diff.LayoutCount : null,
    styleCount: typeof diff.RecalcStyleCount === "number" ? diff.RecalcStyleCount : null,
  };
}

// --------------------------------------------------------------- environment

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
  return { edgeVersion, pageEnv, os: osInfo, headless, node: process.version, command: process.argv.slice(2) };
}

// ---------------------------------------------------------------- trace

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
  for (let index = 1; index < draws.length; index += 1) frameDeltas.push(draws[index] - draws[index - 1]);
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

async function tracingRun(session, cdp, url, outFile, scenario) {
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
  for (const phase of PHASE_NAMES) {
    const located = await session.evaluate("window.__harness.locate(" + JSON.stringify(phase) + ")");
    if (!located || !located.ok || located.skipped) continue; // trace is evidence only; per-phase checks were made in the measured rounds
    await executePhase(session, cdp, phase, { warmup: false, outDir: null, scenario, stepsScale });
  }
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
  for (let index = 0; index < samples.length; index += 1) {
    const dt = (deltas[index] || 0) / 1000;
    spanMs += dt;
    const node = nodes.get(samples[index]);
    const fn = node && node.callFrame ? node.callFrame.functionName : "";
    const idle = !fn || fn === "(idle)" || fn === "(root)" || fn === "(program)" || fn === "(garbage collector)" || fn === "(compiler)";
    if (idle) continue;
    jsMs += dt;
    selfByNode.set(samples[index], (selfByNode.get(samples[index]) || 0) + dt);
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

async function profileRun(session, cdp, url, outFile, scenario) {
  await session.navigate(url);
  await session.evaluate("window.__harness.prepare()");
  await session.conn.send("Profiler.enable");
  await session.conn.send("Profiler.setSamplingInterval", { interval: 200 });
  const phases = {};
  const runPhase = async (name, expression) => {
    await session.conn.send("Profiler.start");
    if (expression) await session.evaluate(expression);
    else await executePhase(session, cdp, name, { warmup: false, outDir: null, scenario, stepsScale });
    const stopped = await session.conn.send("Profiler.stop");
    phases[name] = summarizeProfile(stopped.profile);
  };
  await runPhase("mount", "window.__harness.mount()");
  for (const phase of PHASE_NAMES) {
    const located = await session.evaluate("window.__harness.locate(" + JSON.stringify(phase) + ")");
    if (!located || !located.ok || located.skipped) continue;
    await runPhase(phase);
  }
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

function numberOrNull(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function frameOf(page, phaseName) {
  const stats = page && page.frameStats ? page.frameStats[phaseName] : null;
  return stats || {};
}

function summarizeRound(round) {
  const phases = round.metrics || {};
  const mountMetrics = round.mount || {};
  const extra = mountMetrics.extra || {};
  const finalHeap = phases.finalHeap || {};
  const allFrames = frameOf(round.page, "all");
  return {
    mountStableMs: numberOrNull(extra.mountStableMs),
    mountRenderSyncMs: numberOrNull(extra.mountRenderSyncMs),
    mountAfterRenderStableMs: numberOrNull(extra.mountAfterRenderStableMs),
    mountScriptMs: phases.mount ? phases.mount.scriptMs : null,
    mountLayoutMs: phases.mount ? phases.mount.layoutMs : null,
    mountStyleMs: phases.mount ? phases.mount.styleMs : null,
    dragCardScriptMs: phases.dragCard ? phases.dragCard.scriptMs : null,
    // A legitimately skipped phase (dragGroup in a zero-group scenario) has no metric.
    dragGroupScriptMs: phases.dragGroup && !phases.dragGroup.skipped ? phases.dragGroup.scriptMs : null,
    zoomScriptMs: phases.zoom ? phases.zoom.scriptMs : null,
    boxSelectScriptMs: phases.boxSelect ? phases.boxSelect.scriptMs : null,
    roundScriptMs: phases.round ? phases.round.scriptMs : null,
    roundTaskMs: phases.round ? phases.round.taskMs : null,
    dragCardP95: numberOrNull(frameOf(round.page, "dragCard").p95),
    dragGroupP95: numberOrNull(frameOf(round.page, "dragGroup").p95),
    zoomP95: numberOrNull(frameOf(round.page, "zoom").p95),
    boxSelectP95: numberOrNull(frameOf(round.page, "boxSelect").p95),
    allP95: numberOrNull(allFrames.p95),
    dragCardSlow33: numberOrNull(frameOf(round.page, "dragCard").slow33Ratio),
    dragGroupSlow33: numberOrNull(frameOf(round.page, "dragGroup").slow33Ratio),
    zoomSlow33: numberOrNull(frameOf(round.page, "zoom").slow33Ratio),
    boxSelectSlow33: numberOrNull(frameOf(round.page, "boxSelect").slow33Ratio),
    allSlow33: numberOrNull(allFrames.slow33Ratio),
    allMaxFrameMs: numberOrNull(allFrames.max),
    longTaskCount: round.page && round.page.longTasks ? numberOrNull(round.page.longTasks.count) : null,
    longTaskTotalMs: round.page && round.page.longTasks ? numberOrNull(round.page.longTasks.totalMs) : null,
    heapUsedMB: typeof finalHeap.JSHeapUsedSize === "number" ? Math.round((finalHeap.JSHeapUsedSize / 1024 / 1024) * 1000) / 1000 : null,
    heapTotalMB: typeof finalHeap.JSHeapTotalSize === "number" ? Math.round((finalHeap.JSHeapTotalSize / 1024 / 1024) * 1000) / 1000 : null,
    nodes: typeof finalHeap.Nodes === "number" ? finalHeap.Nodes : null,
    consoleErrors: round.page ? numberOrNull(round.page.consoleErrorCount) : null,
    positionChanges: round.phases ? {
      dragCard: round.phases.dragCard && round.phases.dragCard.moved ? round.phases.dragCard.moved : null,
      dragGroup: round.phases.dragGroup && round.phases.dragGroup.moved ? round.phases.dragGroup.moved : null,
      zoom: round.phases.zoom ? { initial: round.phases.zoom.before ? round.phases.zoom.before.scale : null, min: round.phases.zoom.minScale, max: round.phases.zoom.maxScale } : null,
      boxSelect: round.phases.boxSelect ? { selected: round.phases.boxSelect.selectedDom, multi: round.phases.boxSelect.multi ? round.phases.boxSelect.multi.moved : null } : null,
    } : null,
    wallMs: numberOrNull(round.wallMs),
  };
}

function summarizeScenario(scenario, measuredRounds, traceSummary) {
  const rows = measuredRounds.map(summarizeRound).filter(Boolean);
  const keys = rows.length ? Object.keys(rows[0]) : [];
  const summary = {};
  for (const key of keys) {
    if (key === "positionChanges") continue;
    const values = rows.map((row) => row[key]).filter((value) => typeof value === "number" && Number.isFinite(value));
    summary[key] = { median: median(values), mean: mean(values), min: values.length ? Math.min(...values) : null, max: values.length ? Math.max(...values) : null, samples: values.length };
  }
  return { scenario, rounds: rows.length, metrics: summary, trace: traceSummary };
}

function assertScenarioSamples(scenario, summary, rounds, groups) {
  const required = ["mountStableMs", "roundScriptMs", "allP95", "dragCardScriptMs", "zoomScriptMs", "boxSelectScriptMs"];
  if (groups > 0) required.push("dragGroupScriptMs");
  for (const key of required) {
    const entry = summary.metrics[key];
    if (!entry || entry.samples < rounds) {
      throw new Error("scenario " + scenario + ": metric " + key + " has " + (entry ? entry.samples : 0) + " valid sample(s), expected " + rounds);
    }
  }
}

// --------------------------------------------------------------------- main

async function main() {
  const serverInfo = await startStaticServer(distDir);
  const server = serverInfo.server;
  const debugPort = await freePort();
  // Browser profiles are scratch data: keep them under the caller's --out-dir (which is
  // meant to live outside the repository), never inside the tool directory.
  const profileDir = path.join(outDir, ".edge-profile", targetName + "-" + Date.now());
  fs.mkdirSync(profileDir, { recursive: true });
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
    environment.targetDir = targetDir;
    environment.measurement = { requestedScenarios: scenarioList, measuredRounds: rounds, stepsScale, headless, trace: doTrace, profile: !skipProfile };
    environment.harness = { dist: path.relative(verifyRoot, distDir), baseUrl };
    fs.writeFileSync(path.join(outDir, "environment.json"), JSON.stringify(environment, null, 2));

    const allScenarios = [];
    for (const scenario of scenarioList) {
      const scenarioStarted = Date.now();
      const records = [];
      const urlFor = (roundIndex) => baseUrl + "?scenario=" + scenario + "&mode=perf&round=" + roundIndex + "&t=" + roundIndex + "&steps=" + stepsScale;
      const total = rounds + 1;
      let groups = 0;
      for (let index = 0; index < total; index += 1) {
        const isWarmup = index === 0;
        const roundStarted = Date.now();
        const url = urlFor(index);
        await session.navigate(url);
        const prep = await session.evaluate("window.__harness.prepare()");
        groups = prep && typeof prep.groups === "number" ? prep.groups : 0;
        const m0 = await session.settledMetrics();
        const mount = await session.evaluate("window.__harness.mount()");
        if (mount && mount.extra && mount.extra.stableTimedOut) throw new Error("scenario " + scenario + " round " + index + ": mount did not reach a stable frame (timed out)");
        if (mount && mount.dom && typeof mount.dom.cards === "number" && mount.dom.cards !== prep.cards) {
          throw new Error("scenario " + scenario + " round " + index + ": mounted " + mount.dom.cards + " cards but the fixture has " + prep.cards);
        }
        const m1 = await session.settledMetrics();
        let screenshot = null;
        if (isWarmup) screenshot = await session.screenshot(path.join(outDir, "screenshots", scenario + "-mount.png"));
        const phaseOptions = { warmup: isWarmup, outDir, scenario, stepsScale };
        const dragCard = await executePhase(session, cdp, "dragCard", phaseOptions);
        const m2 = await session.settledMetrics();
        const dragGroup = await executePhase(session, cdp, "dragGroup", phaseOptions);
        const m3 = await session.settledMetrics();
        const zoom = await executePhase(session, cdp, "zoom", phaseOptions);
        const m4 = await session.settledMetrics();
        const boxSelect = await executePhase(session, cdp, "boxSelect", phaseOptions);
        const m5 = await session.settledMetrics();
        const finish = await session.evaluate("window.__harness.finish()");
        const m6 = await session.settledMetrics();
        if (finish && finish.consoleErrorCount > 0) {
          throw new Error("scenario " + scenario + " round " + index + ": " + finish.consoleErrorCount + " console error(s): " + JSON.stringify((finish.consoleErrors || []).slice(0, 3)));
        }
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
          wallMs: Date.now() - roundStarted,
          screenshot,
        });
        const measured = records.filter((record) => !record.warmup);
        fs.writeFileSync(
          path.join(outDir, "raw-" + scenario + ".json"),
          JSON.stringify({ scenario, target: targetName, sha: targetSha, rounds: measured, warmup: records[0], env: environment, updatedAt: new Date().toISOString() }, null, 2),
        );
      }
      const measured = records.filter((record) => !record.warmup);
      if (measured.length !== rounds) throw new Error("scenario " + scenario + " produced " + measured.length + " measured rounds, expected " + rounds);
      let traceSummary = null;
      if (doTrace) {
        try {
          traceSummary = await tracingRun(session, cdp, urlFor(999), path.join(outDir, "trace-" + scenario + ".json"), scenario);
        } catch (err) {
          traceSummary = { error: String(err).slice(0, 500) };
        }
      }
      let profileSummary = null;
      if (!skipProfile) {
        try {
          profileSummary = await profileRun(session, cdp, urlFor(998), path.join(outDir, "profile-" + scenario + ".json"), scenario);
        } catch (err) {
          profileSummary = { error: String(err).slice(0, 500) };
        }
      }
      const scenarioSummary = summarizeScenario(scenario, measured, traceSummary);
      assertScenarioSamples(scenario, scenarioSummary, rounds, groups);
      fs.writeFileSync(path.join(outDir, "summary-" + scenario + ".json"), JSON.stringify(scenarioSummary, null, 2));
      allScenarios.push({ summary: scenarioSummary, profile: profileSummary, wallSeconds: Math.round((Date.now() - scenarioStarted) / 1000) });
      console.log("[canvas] " + targetName + " " + scenario + " done in " + Math.round((Date.now() - scenarioStarted) / 1000) + "s: mountStable median=" + scenarioSummary.metrics.mountStableMs?.median + "ms, allP95=" + scenarioSummary.metrics.allP95?.median + "ms, dragCard=" + scenarioSummary.metrics.dragCardScriptMs?.median + "ms, dragGroup=" + scenarioSummary.metrics.dragGroupScriptMs?.median + "ms, zoom=" + scenarioSummary.metrics.zoomScriptMs?.median + "ms, boxSelect=" + scenarioSummary.metrics.boxSelectScriptMs?.median + "ms");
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
    fs.writeFileSync(summaryPath, JSON.stringify({ target: targetName, sha: targetSha, metadata, env: environment, scenarios: mergedScenarios, measuredRounds: rounds, stepsScale, measuredAt: new Date().toISOString() }, null, 2));
    // Every requested scenario must have produced a complete summary in this run.
    for (const scenario of scenarioList) {
      const summaryFile = path.join(outDir, "summary-" + scenario + ".json");
      if (!fs.existsSync(summaryFile)) throw new Error("scenario " + scenario + " produced no summary file");
      const summary = JSON.parse(fs.readFileSync(summaryFile, "utf8"));
      if (summary.rounds !== rounds) throw new Error("scenario " + scenario + " summary holds " + summary.rounds + " rounds, expected " + rounds);
    }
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
  process.exitCode = 1;
});
