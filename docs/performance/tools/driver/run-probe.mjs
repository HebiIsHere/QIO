/**
 * Run the template-count probe (mode=probe, unminified bundle) for one prepared target.
 *
 *   node run-probe.mjs --target b [--target-dir <dir>] [--out-dir <dir>]
 *                      [--scenarios s1000x0,s250x50,s1000x200] [--expect-sha <sha>]
 *                      [--edge-path <msedge.exe>]
 *
 * Same static server + headless Edge + CDP as run-canvas.mjs, but it loads the unminified
 * dist-probe build with mode=probe, mounts the real BoardCanvas once, then forces one full
 * parent re-render through a real reactive dependency (selection) and reads the
 * instrumented groups array counters. It is sampled separately and is not part of the
 * timing runs.
 *
 * Explicit failures (non-zero exit): missing target metadata / probe build / browser,
 * a SHA mismatch, the harness never becoming ready, the probe throwing, a mounted card
 * count that differs from the fixture, console errors, and missing counter values.
 * Missing values are never written as zeros.
 */
import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import net from "node:net";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { CDPConnection, launchEdge, newPageTarget, killEdge } from "./cdp.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const verifyRoot = path.dirname(here);
const KNOWN_SCENARIOS = ["s1000x0", "s250x50", "s500x100", "s1000x200"];

const args = process.argv.slice(2);
function arg(name, fallback = "") {
  const index = args.indexOf("--" + name);
  return index >= 0 ? args[index + 1] : fallback;
}
function hasFlag(name) {
  return args.includes("--" + name);
}
const USAGE =
  "usage: node run-probe.mjs --target <name> [--target-dir <dir>] [--out-dir <dir>]\n" +
  "       [--scenarios s1000x0,s250x50,s1000x200] [--expect-sha <sha>] [--edge-path <msedge.exe>]";

function fail(message) {
  console.error("[probe] FAILED: " + message);
  process.exit(1);
}
function usage(message) {
  console.error("[probe] " + message);
  console.error(USAGE);
  process.exit(2);
}

const target = arg("target");
if (!target) usage("--target is required");
if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(target)) usage("invalid --target: " + JSON.stringify(target));
const targetDir = path.resolve(arg("target-dir", path.join(verifyRoot, "canvas", "targets", target)));
const outDir = path.resolve(arg("out-dir", path.join(verifyRoot, "out", "canvas", target)));
const scenariosArg = arg("scenarios", "s1000x0,s250x50,s1000x200");
const expectSha = arg("expect-sha").toLowerCase();
const edgePath = arg("edge-path", process.env.QIO_EDGE_PATH || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe");
const readyTimeoutMs = Number(arg("ready-timeout-ms", "30000"));
if (!Number.isFinite(readyTimeoutMs) || readyTimeoutMs < 1000) usage("--ready-timeout-ms must be >= 1000");
const scenarioList = scenariosArg.split(",").map((item) => item.trim()).filter(Boolean);
if (!scenarioList.length) usage("--scenarios selected no scenario");
for (const scenario of scenarioList) {
  if (!KNOWN_SCENARIOS.includes(scenario)) usage("unknown scenario " + JSON.stringify(scenario) + " (known: " + KNOWN_SCENARIOS.join(", ") + ")");
}
if (!fs.existsSync(edgePath)) fail("browser executable not found: " + edgePath + " (pass --edge-path or set QIO_EDGE_PATH)");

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
if (expectSha && targetSha.toLowerCase() !== expectSha) fail("target SHA mismatch: " + targetDir + " was prepared at " + targetSha + " but --expect-sha is " + expectSha);
const distDir = path.join(targetDir, "dist-probe");
if (!fs.existsSync(path.join(distDir, "index.html"))) fail("missing dist-probe build: " + distDir + " (run canvas/prepare.mjs without --skip-build)");
fs.mkdirSync(outDir, { recursive: true });

const MIME = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".woff": "font/woff", ".png": "image/png" };
const server = http.createServer((req, res) => {
  const urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
  let filePath = path.join(distDir, urlPath === "/" ? "index.html" : urlPath);
  if (!filePath.startsWith(distDir)) {
    res.writeHead(403);
    res.end("forbidden");
    return;
  }
  if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) filePath = path.join(distDir, "index.html");
  res.writeHead(200, { "Content-Type": MIME[path.extname(filePath)] || "application/octet-stream", "Cache-Control": "no-cache" });
  res.end(fs.readFileSync(filePath));
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = server.address().port;
const debugPort = await new Promise((resolve) => {
  const probeServer = net.createServer();
  probeServer.listen(0, "127.0.0.1", () => {
    const chosen = probeServer.address().port;
    probeServer.close(() => resolve(chosen));
  });
});
// Browser profiles are scratch data: keep them under the caller's --out-dir, not in the tool directory.
const profile = path.join(outDir, ".edge-profile", "probe-" + target + "-" + Date.now());
fs.mkdirSync(profile, { recursive: true });

let exitCode = 0;
const results = [];
const edge = await launchEdge({ edgePath, port: debugPort, profileDir: profile, headless: true });
try {
  const page = await newPageTarget(debugPort, "about:blank");
  const cdp = new CDPConnection(page.webSocketDebuggerUrl);
  await cdp.connect();
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 900, deviceScaleFactor: 1, mobile: false });
  const evalFn = async (expression) => {
    const response = await cdp.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }, 180000);
    if (response.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description || response.exceptionDetails.text);
    return response.result?.value;
  };
  for (const scenario of scenarioList) {
    const url = "http://127.0.0.1:" + port + "/index.html?scenario=" + scenario + "&mode=probe&t=" + Date.now();
    await cdp.send("Page.navigate", { url });
    const readyStarted = Date.now();
    let ready = false;
    while (Date.now() - readyStarted < readyTimeoutMs) {
      ready = Boolean(await evalFn("Boolean(window.__harness && window.__harness.ready)").catch(() => false));
      if (ready) break;
      await delay(100);
    }
    if (!ready) throw new Error("harness not ready after " + readyTimeoutMs + "ms for scene " + scenario);
    const prep = await evalFn("window.__harness.prepare()");
    const probe = await evalFn("window.__harness.probe()");
    if (!probe || !probe.snapshots || !probe.snapshots.afterMount || !probe.snapshots.afterSelection) {
      throw new Error("probe returned no counter snapshots for scene " + scenario);
    }
    if (typeof probe.expectedCards !== "number" || typeof probe.domCards !== "number") {
      throw new Error("probe returned no expected/dom card counts for scene " + scenario);
    }
    if (probe.domCards !== probe.expectedCards) {
      throw new Error("scene " + scenario + ": mounted " + probe.domCards + " cards, fixture expects " + probe.expectedCards);
    }
    if (probe.consoleErrorCount > 0) {
      throw new Error("scene " + scenario + ": " + probe.consoleErrorCount + " console error(s): " + JSON.stringify((probe.consoleErrors || []).slice(0, 3)));
    }
    const mount = probe.snapshots.afterMount;
    const afterSelection = probe.snapshots.afterSelection;
    for (const [label, snapshot] of [["afterMount", mount], ["afterSelection", afterSelection]]) {
      for (const key of ["filterCalls", "callbackRuns", "mapCalls"]) {
        if (typeof snapshot[key] !== "number" || !Number.isFinite(snapshot[key])) throw new Error("scene " + scenario + ": " + label + "." + key + " is missing (not written as 0)");
      }
    }
    const record = { scenario, target, sha: targetSha, prep, probe, capturedAt: new Date().toISOString() };
    results.push(record);
    fs.writeFileSync(path.join(outDir, "probe-" + scenario + ".json"), JSON.stringify(record, null, 2));
    console.log("[probe] " + target + " " + scenario + ": mount filterCalls=" + mount.filterCalls + " callbackRuns=" + mount.callbackRuns + " | afterSelection filterCalls=" + afterSelection.filterCalls + " callbackRuns=" + afterSelection.callbackRuns + " | domCards=" + probe.domCards);
  }
  fs.writeFileSync(path.join(outDir, "probe-summary.json"), JSON.stringify({ target, sha: targetSha, metadata, results, capturedAt: new Date().toISOString() }, null, 2));
} catch (error) {
  exitCode = 1;
  console.error("[probe] FAILED: " + (error && error.stack ? error.stack : String(error)));
} finally {
  killEdge(edge.child);
  server.close();
}
if (exitCode) process.exitCode = 1;
