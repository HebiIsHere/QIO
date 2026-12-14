/** Run the template-count probe (mode=probe, unminified bundle) for one target. */
import fs from "node:fs";
import path from "node:path";
import http from "node:http";
import net from "node:net";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { CDPConnection, launchEdge, newPageTarget, killEdge } from "./cdp.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const verifyRoot = path.dirname(here);
const args = process.argv.slice(2);
function arg(name, fallback = "") { const i = args.indexOf("--" + name); return i >= 0 ? args[i + 1] : fallback; }
const target = arg("target");
const scenariosArg = arg("scenarios", "s1000x0,s250x50,s1000x200");
const scenarioList = scenariosArg.split(",").map((s) => s.trim()).filter(Boolean);
if (!target) { console.error("usage: node run-probe.mjs --target <a|b|c> [--scenarios ...]"); process.exit(2); }
const targetDir = path.join(verifyRoot, "canvas", "targets", target);
const distDir = path.join(targetDir, "dist-probe");
if (!fs.existsSync(distDir)) { console.error("missing dist-probe; run prepare.mjs first"); process.exit(2); }
const metadata = JSON.parse(fs.readFileSync(path.join(targetDir, "target.json"), "utf8"));
const outDir = path.join(verifyRoot, "out", "canvas", target);
fs.mkdirSync(outDir, { recursive: true });

const MIME = { ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".woff": "font/woff", ".png": "image/png" };
const server = http.createServer((req, res) => {
  const urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
  let filePath = path.join(distDir, urlPath === "/" ? "index.html" : urlPath);
  if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) filePath = path.join(distDir, "index.html");
  res.writeHead(200, { "Content-Type": MIME[path.extname(filePath)] || "application/octet-stream", "Cache-Control": "no-cache" });
  res.end(fs.readFileSync(filePath));
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = server.address().port;
const debugPort = await new Promise((resolve) => { const s = net.createServer(); s.listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => resolve(p)); }); });
const profile = path.join(verifyRoot, "out", "edge-profile", "probe-" + target + "-" + Date.now());
fs.mkdirSync(profile, { recursive: true });
const edge = await launchEdge({ edgePath: "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe", port: debugPort, profileDir: profile, headless: true });
const results = [];
try {
  const page = await newPageTarget(debugPort, "about:blank");
  const cdp = new CDPConnection(page.webSocketDebuggerUrl);
  await cdp.connect();
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1600, height: 900, deviceScaleFactor: 1, mobile: false });
  const evalFn = async (expression) => {
    const r = await cdp.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }, 180000);
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result?.value;
  };
  for (const scenario of scenarioList) {
    const url = "http://127.0.0.1:" + port + "/index.html?scenario=" + scenario + "&mode=probe&t=" + Date.now();
    await cdp.send("Page.navigate", { url });
    for (let i = 0; i < 150; i += 1) {
      const ok = await evalFn("Boolean(window.__harness && window.__harness.ready)").catch(() => false);
      if (ok) break;
      await delay(100);
    }
    const prep = await evalFn("window.__harness.prepare()");
    const probe = await evalFn("window.__harness.probe()");
    const record = { scenario, target, prep, probe, capturedAt: new Date().toISOString() };
    results.push(record);
    fs.writeFileSync(path.join(outDir, "probe-" + scenario + ".json"), JSON.stringify(record, null, 2));
    const mount = probe.snapshots.afterMount;
    const sel = probe.snapshots.afterSelection;
    console.log("[probe] " + target + " " + scenario + ": mount filterCalls=" + mount.filterCalls + " callbackRuns=" + mount.callbackRuns + " | afterSelection filterCalls=" + sel.filterCalls + " callbackRuns=" + sel.callbackRuns + " | domCards=" + probe.domCards);
  }
  fs.writeFileSync(path.join(outDir, "probe-summary.json"), JSON.stringify({ target, metadata, results, capturedAt: new Date().toISOString() }, null, 2));
} finally {
  killEdge(edge.child);
  server.close();
}
