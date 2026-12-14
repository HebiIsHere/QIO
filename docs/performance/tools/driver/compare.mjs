/**
 * Build the B/T comparison tables from the raw measurement JSON (historical B/C layouts
 * are still readable through the automatic after-target detection).
 *
 *   node compare.mjs --out-root <out> [--phase-root <repo>/docs/performance]
 *                    [--before-target b] [--after-target t|c]
 *                    [--backend-before <json>] [--backend-after <json>]
 *                    [--questions-repeat 5] [--allow-missing]
 *
 * Reads:
 *   <out-root>/canvas/<before>/summary.json + probe-<scenario>.json
 *   <out-root>/canvas/<after>/summary.json + probe-<scenario>.json
 *   <out-root>/questions/<before|after>/probe-<target>-repeat<N>.json
 *   <out-root>/probe/<before>/before.json + probe/<after>/after.json
 *     (or <phase-root>/evidence/lead/before-B-final.json / after-C-final.json,
 *      or explicit --backend-before / --backend-after)
 *
 * <before> defaults to b. <after> defaults to the first of t, c whose
 * canvas/<name>/summary.json exists, so the committed b/t data needs no directory
 * rename (historical b/c layouts still work). The comparison is always before -> after.
 *
 * Writes <out-root>/compare/compare.json + compare.md + canvas.csv, questions.csv,
 * template-counts.csv, backend.csv. Metric rows carry an explicit unit in JSON, CSV
 * and Markdown; canvas.csv columns are scenario,metric,unit,b,c,delta,deltaPct.
 *
 * Canvas timing fields are kept distinct: wallMs is the whole-round elapsed time,
 * roundTaskMs is the browser task execution time (metrics.round.taskMs) and must not
 * be reported as wall clock, and roundScriptMs is the browser script execution time.
 *
 * A metric that is missing on either side is written as null and never as 0. Missing
 * input groups are reported; unless --allow-missing is given the process exits
 * non-zero, so a half-filled comparison cannot pass for a measurement.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const argv = process.argv.slice(2);
function argValue(name, fallback) {
  const index = argv.indexOf("--" + name);
  return index >= 0 ? argv[index + 1] : fallback;
}
const hasFlag = (name) => argv.includes("--" + name);
const here = path.dirname(fileURLToPath(import.meta.url));
const verifyRoot = path.dirname(here);
const outRoot = path.resolve(argValue("out-root", path.join(verifyRoot, "out")));
const phaseRoot = path.resolve(argValue("phase-root", path.dirname(verifyRoot)));
const questionsRepeat = Number(argValue("questions-repeat", "5"));
const allowMissing = hasFlag("allow-missing");
const beforeTarget = argValue("before-target", "b");
function detectAfterTarget(root, requested) {
  if (requested) return requested;
  for (const name of ["t", "c"]) {
    if (fs.existsSync(path.join(root, "canvas", name, "summary.json"))) return name;
  }
  return "c";
}
const afterTarget = detectAfterTarget(outRoot, argValue("after-target", ""));
const targetNames = [beforeTarget, afterTarget];
if (!Number.isInteger(questionsRepeat) || questionsRepeat < 1) {
  console.error("[compare] --questions-repeat must be an integer >= 1");
  process.exit(2);
}
const compareDir = path.join(outRoot, "compare");
fs.mkdirSync(compareDir, { recursive: true });

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8").replace(/^\uFEFF/, ""));
  } catch {
    return null;
  }
}
function pct(b, c) {
  if (typeof b !== "number" || typeof c !== "number" || !Number.isFinite(b) || !Number.isFinite(c) || b === 0) return null;
  return Math.round(((b - c) / b) * 10000) / 100;
}
function round(value, digits = 2) {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  const factor = Math.pow(10, digits);
  return Math.round(value * factor) / factor;
}
/** A row never turns a missing side into 0: the delta is null unless both sides exist. */
function numberOrNull(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}
function row(label, unit, b, c, digits = 2) {
  const bRaw = numberOrNull(b);
  const cRaw = numberOrNull(c);
  const both = bRaw !== null && cRaw !== null;
  // Display values are rounded, but the delta and the reduction come from the raw
  // medians: (B-T)/B must not be computed from already-rounded numbers.
  return {
    label,
    unit,
    b: round(bRaw, digits),
    c: round(cRaw, digits),
    delta: both ? round(cRaw - bRaw, digits) : null,
    reductionPercent: pct(bRaw, cRaw),
  };
}

const missing = [];

// ------------------------------------------------------------------ canvas
const canvas = { targets: { before: beforeTarget, after: afterTarget }, target: {}, metricList: [], tables: [], missing: [] };
const canvasScenarios = ["s1000x0", "s250x50", "s500x100", "s1000x200"];
for (const target of targetNames) {
  const summary = readJson(path.join(outRoot, "canvas", target, "summary.json"));
  if (!summary) {
    canvas.missing.push("canvas/" + target);
    missing.push("canvas/" + target);
    continue;
  }
  const sha = summary.sha || (summary.metadata && summary.metadata.git ? summary.metadata.git.sha : null);
  canvas.target[target] = { sha, env: summary.env, measuredRounds: summary.measuredRounds, stepsScale: summary.stepsScale, scenarios: {} };
  for (const entry of summary.scenarios || []) {
    canvas.target[target].scenarios[entry.summary.scenario] = entry.summary;
  }
}
if (canvas.target[beforeTarget] && canvas.target[afterTarget]) {
  const metricList = [
    // Whole-round elapsed time first, then the two browser-time budgets it contains.
    // metrics.round.taskMs is NOT the wall clock, so it is named roundTaskMs here.
    ["wallMs", "ms"], ["roundTaskMs", "ms"], ["roundScriptMs", "ms"],
    ["mountStableMs", "ms"], ["mountRenderSyncMs", "ms"], ["mountScriptMs", "ms"], ["mountLayoutMs", "ms"],
    ["dragCardScriptMs", "ms"], ["dragGroupScriptMs", "ms"], ["zoomScriptMs", "ms"], ["boxSelectScriptMs", "ms"],
    ["dragCardP95", "ms"], ["dragGroupP95", "ms"], ["zoomP95", "ms"], ["boxSelectP95", "ms"],
    ["allP95", "ms"], ["allMaxFrameMs", "ms"], ["dragCardSlow33", "ratio"], ["dragGroupSlow33", "ratio"],
    ["zoomSlow33", "ratio"], ["boxSelectSlow33", "ratio"], ["allSlow33", "ratio"],
    ["longTaskTotalMs", "ms"], ["heapUsedMB", "MB"], ["heapTotalMB", "MB"], ["nodes", "count"], ["consoleErrors", "count"],
  ];
  canvas.metricList = metricList.map(([label, unit]) => ({ label, unit }));
  // A scenario measured on one side only is a missing input, not a row to skip silently.
  for (const scenario of canvasScenarios) {
    const inBefore = Boolean(canvas.target[beforeTarget].scenarios[scenario]);
    const inAfter = Boolean(canvas.target[afterTarget].scenarios[scenario]);
    if (inBefore !== inAfter) missing.push("canvas/" + scenario + (inBefore ? " (only in " + beforeTarget + ")" : " (only in " + afterTarget + ")"));
  }
  for (const scenario of canvasScenarios) {
    const bSummary = canvas.target[beforeTarget].scenarios[scenario];
    const cSummary = canvas.target[afterTarget].scenarios[scenario];
    if (!bSummary || !cSummary) continue;
    const rows = metricList.map(([key, unit]) => {
      // Timing medians keep three decimals so 8015.031 is not flattened to 8015.03.
      const digits = key === "wallMs" || key === "roundTaskMs" || key === "roundScriptMs" ? 3 : 2;
      return row(key, unit, bSummary.metrics[key] ? bSummary.metrics[key].median : null, cSummary.metrics[key] ? cSummary.metrics[key].median : null, digits);
    });
    const traceB = bSummary.trace || null;
    const traceC = cSummary.trace || null;
    const traceRows = [];
    if (traceB && traceC && traceB.scriptingMs !== undefined && traceC.scriptingMs !== undefined) {
      traceRows.push(row("trace.scriptingMs", "ms", traceB.scriptingMs, traceC.scriptingMs));
      traceRows.push(row("trace.layoutPaintMs", "ms", traceB.layoutPaintMs, traceC.layoutPaintMs));
      traceRows.push(row("trace.busyMs", "ms", traceB.busyMs, traceC.busyMs));
    }
    canvas.tables.push({
      scenario,
      b: { target: beforeTarget, sha: canvas.target[beforeTarget].sha, rounds: canvas.target[beforeTarget].measuredRounds, stepsScale: canvas.target[beforeTarget].stepsScale },
      c: { target: afterTarget, sha: canvas.target[afterTarget].sha, rounds: canvas.target[afterTarget].measuredRounds, stepsScale: canvas.target[afterTarget].stepsScale },
      rows,
      traceRows,
    });
  }
  // Both sides have a summary but no scenario was measured on both: nothing is comparable.
  if (!canvas.tables.length) {
    const bHasAny = Object.keys(canvas.target[beforeTarget].scenarios).length > 0;
    const cHasAny = Object.keys(canvas.target[afterTarget].scenarios).length > 0;
    if (bHasAny && cHasAny) missing.push("canvas/scenarios (no scenario measured by both targets)");
  }
}

// ------------------------------------------------------------- template counts
const templateCounts = { note: "per-render values derived from the delta between afterMount and afterSelection snapshots; the per-card binding site is the one with the highest callback delta." };
for (const target of targetNames) {
  templateCounts[target] = {};
  for (const scenario of ["s1000x0", "s250x50", "s500x100", "s1000x200"]) {
    const file = path.join(outRoot, "canvas", target, "probe-" + scenario + ".json");
    const record = readJson(file);
    if (!record || !record.probe || !record.probe.snapshots) continue;
    const mount = record.probe.snapshots.afterMount;
    const after = record.probe.snapshots.afterSelection;
    const cards = record.probe.expectedCards;
    const groups = record.probe.groups;
    const filterDelta = after.filterCalls - mount.filterCalls;
    const callbackDelta = after.callbackRuns - mount.callbackRuns;
    const siteDeltas = [];
    const keys = new Set([...Object.keys(mount.sites || {}), ...Object.keys(after.sites || {})]);
    for (const key of keys) {
      const before = (mount.sites || {})[key] || { calls: 0, callbacks: 0 };
      const afterSite = (after.sites || {})[key] || { calls: 0, callbacks: 0 };
      siteDeltas.push({ site: key.slice(0, 260), callsDelta: afterSite.calls - before.calls, callbacksDelta: afterSite.callbacks - before.callbacks });
    }
    siteDeltas.sort((left, right) => right.callsDelta - left.callsDelta);
    const perCardSites = siteDeltas.filter((entry) => entry.callsDelta >= cards);
    const perCardCallsDelta = perCardSites.reduce((acc, entry) => acc + entry.callsDelta, 0);
    const perCardCallbackDelta = perCardSites.reduce((acc, entry) => acc + entry.callbacksDelta, 0);
    const renders = perCardCallsDelta > 0 ? Math.max(1, Math.round(perCardCallsDelta / cards)) : 0;
    const perRenderFilterCalls = renders > 0 ? Math.round(perCardCallsDelta / renders) : 0;
    const perRenderLookups = renders > 0 ? Math.round(perCardCallbackDelta / renders) : 0;
    const residualSites = siteDeltas.filter((entry) => !perCardSites.includes(entry));
    templateCounts[target][scenario] = {
      sha: record.sha || null,
      expectedCards: typeof cards === "number" ? cards : null,
      expectedGroups: typeof groups === "number" ? groups : null,
      perCardBindingPresent: perCardSites.length > 0,
      perCardFilterCallsPerRender: renders > 0 ? perRenderFilterCalls : 0,
      perCardMemberLookupsPerRender: renders > 0 ? perRenderLookups : 0,
      selectionStepFilterDelta: filterDelta,
      selectionStepCallbackDelta: callbackDelta,
      residualComputedFilterCalls: residualSites.reduce((acc, entry) => acc + entry.callsDelta, 0),
      residualComputedCallbacks: residualSites.reduce((acc, entry) => acc + entry.callbacksDelta, 0),
      mountFilterCalls: mount.filterCalls,
      mountCallbackRuns: mount.callbackRuns,
      dominantSites: siteDeltas.slice(0, 3),
      consoleErrors: record.probe.consoleErrorCount,
    };
  }
}

// ------------------------------------------------------------------ questions
const questions = { target: {}, rows: [], missing: [] };
for (const target of targetNames) {
  const file = path.join(outRoot, "questions", target, "probe-" + target + "-repeat" + questionsRepeat + ".json");
  const record = readJson(file);
  if (!record || !record.probe) {
    questions.missing.push("questions/" + target + " (probe-" + target + "-repeat" + questionsRepeat + ".json)");
    missing.push("questions/" + target);
    continue;
  }
  questions.target[target] = { sha: record.shaBefore, repeat: record.repeat, files: record.files, statusRestored: record.statusRestored, isolatedCopy: record.isolatedCopy || null };
  questions.rows.push({ target, rows: record.probe.rows });
}
if (questions.target[beforeTarget] && questions.target[afterTarget]) {
  const bRows = questions.rows.find((entry) => entry.target === beforeTarget).rows;
  const cRows = questions.rows.find((entry) => entry.target === afterTarget).rows;
  const scenarios = bRows.map((entry) => entry.scenario);
  // Some fields are printed per sample rather than per scenario row; read the last sample.
  const lastSample = (row, key) => {
    if (row && typeof row === "object" && key in row) return row[key];
    const samples = row && Array.isArray(row.samples) ? row.samples : [];
    const last = samples.length ? samples[samples.length - 1] : null;
    return last && key in last ? last[key] : null;
  };
  questions.table = scenarios.map((scenario) => {
    const b = bRows.find((entry) => entry.scenario === scenario);
    const c = cRows.find((entry) => entry.scenario === scenario);
    return {
      scenario,
      description: b ? b.description : c ? c.description : "",
      pendingGetDelta: { b: b ? b.pendingGetDelta : null, c: c ? c.pendingGetDelta : null, expectedC: c ? c.expected.pendingGetDelta : null },
      maxConcurrent: { b: b ? b.maxConcurrentPendingGets : null, c: c ? c.maxConcurrentPendingGets : null },
      stableMs: { b: b ? b.medianEventToStableMs : null, c: c ? c.medianEventToStableMs : null },
      finalGroup: { b: b ? b.finalGroupId : null, c: c ? c.finalGroupId : null },
      visible: { b: b ? lastSample(b, "visible") : null, c: c ? lastSample(c, "visible") : null },
      blocked: { b: b ? lastSample(b, "blocked") : null, c: c ? lastSample(c, "blocked") : null },
      equivalentFinalState: Boolean(
        b && c
        && b.finalGroupId === c.finalGroupId
        && lastSample(b, "visible") === lastSample(c, "visible")
        && lastSample(b, "blocked") === lastSample(c, "blocked"),
      ),
    };
  });
}

// ------------------------------------------------------------------- backend
const backend = { rows: [], environment: {}, digests: [], before: null, after: null };
const beforeFile = argValue("backend-before", "");
const afterFile = argValue("backend-after", "");
const before = beforeFile
  ? readJson(path.resolve(beforeFile))
  : readJson(path.join(outRoot, "probe", beforeTarget, "before.json")) || readJson(path.join(phaseRoot, "evidence", "lead", "before-B-final.json"));
const after = afterFile
  ? readJson(path.resolve(afterFile))
  : readJson(path.join(outRoot, "probe", afterTarget, "after.json")) || readJson(path.join(phaseRoot, "evidence", "lead", "after-C-final.json"));
if (!before || !after) {
  backend.missing = true;
  missing.push("backend");
} else {
  backend.before = { file: beforeFile || null, environment: before.environment || null };
  backend.after = { file: afterFile || null, environment: after.environment || null };
  backend.environment = { before: before.environment, after: after.environment, same: JSON.stringify(before.environment) === JSON.stringify(after.environment) };
  const sizes = Object.keys(before.backend || {});
  for (const size of sizes) {
    const bChecks = before.backend[size] || {};
    const cChecks = after.backend[size] || {};
    for (const name of Object.keys(bChecks)) {
      const bValue = bChecks[name];
      const cValue = cChecks[name];
      if (!cValue) continue;
      backend.rows.push({
        size,
        path: name,
        unit: "sql/ms",
        sql: { b: bValue.sql, c: cValue.sql, reductionPercent: pct(bValue.sql, cValue.sql) },
        medianMs: { b: bValue.median_ms, c: cValue.median_ms, reductionPercent: pct(bValue.median_ms, cValue.median_ms) },
        digestSame: bValue.digest === cValue.digest,
      });
    }
  }
  backend.digests = backend.rows.map((entry) => ({ size: entry.size, path: entry.path, digestSame: entry.digestSame }));
}

// --------------------------------------------------------------------- write
const result = { generatedAt: new Date().toISOString(), outRoot, phaseRoot, targets: { before: beforeTarget, after: afterTarget }, missing, canvas, templateCounts, questions, backend };
fs.writeFileSync(path.join(compareDir, "compare.json"), JSON.stringify(result, null, 2), "utf8");

function csvEscape(value) {
  // Missing stays null in every representation; it is never turned into 0 or implied by an empty cell.
  const text = value === null || value === undefined ? "null" : String(value);
  return '"' + text.replaceAll('"', '""') + '"';
}
function writeCsv(name, header, rows) {
  const lines = [header.map(csvEscape).join(",")].concat(rows.map((cells) => cells.map(csvEscape).join(",")));
  fs.writeFileSync(path.join(compareDir, name), lines.join("\n"), "utf8");
}
const canvasCsv = [];
for (const table of canvas.tables) {
  for (const entry of table.rows.concat(table.traceRows)) {
    canvasCsv.push([table.scenario, entry.label, entry.unit, entry.b, entry.c, entry.delta, entry.reductionPercent]);
  }
}
writeCsv("canvas.csv", ["scenario", "metric", "unit", "b", "c", "delta", "deltaPct"], canvasCsv);
const questionCsv = [];
for (const entry of questions.table || []) {
  const getDelta = (b, c) => (typeof b === "number" && typeof c === "number" ? c - b : null);
  questionCsv.push([entry.scenario, "pendingGetDelta", entry.pendingGetDelta.b, entry.pendingGetDelta.c, getDelta(entry.pendingGetDelta.b, entry.pendingGetDelta.c), pct(entry.pendingGetDelta.b, entry.pendingGetDelta.c)]);
  questionCsv.push([entry.scenario, "maxConcurrent", entry.maxConcurrent.b, entry.maxConcurrent.c, getDelta(entry.maxConcurrent.b, entry.maxConcurrent.c), pct(entry.maxConcurrent.b, entry.maxConcurrent.c)]);
  questionCsv.push([entry.scenario, "eventToStableMs", entry.stableMs.b, entry.stableMs.c, typeof entry.stableMs.b === "number" && typeof entry.stableMs.c === "number" ? round(entry.stableMs.c - entry.stableMs.b, 1) : null, pct(entry.stableMs.b, entry.stableMs.c)]);
}
writeCsv("questions.csv", ["scenario", "metric", "b", "c", "delta", "deltaPct"], questionCsv);
const templateCsv = [];
for (const target of targetNames) {
  for (const scenario of Object.keys(templateCounts[target])) {
    const entry = templateCounts[target][scenario];
    templateCsv.push([
      target,
      scenario,
      entry.expectedCards,
      entry.perCardBindingPresent ? entry.perCardFilterCallsPerRender : null,
      entry.perCardMemberLookupsPerRender,
      entry.mountFilterCalls,
      entry.mountCallbackRuns,
      entry.residualComputedFilterCalls,
    ]);
  }
}
writeCsv("template-counts.csv", ["target", "scenario", "expectedCards", "perCardFilterCallsPerRender", "perCardMemberLookupsPerRender", "mountFilterCalls", "mountCallbackRuns", "residualComputedFilterCalls"], templateCsv);
const backendCsv = [];
for (const entry of backend.rows) {
  const getDelta = (b, c) => (typeof b === "number" && typeof c === "number" ? c - b : null);
  backendCsv.push([entry.size + "/" + entry.path, "sql", entry.sql.b, entry.sql.c, getDelta(entry.sql.b, entry.sql.c), entry.sql.reductionPercent]);
  backendCsv.push([entry.size + "/" + entry.path, "medianMs", entry.medianMs.b, entry.medianMs.c, getDelta(entry.medianMs.b, entry.medianMs.c), entry.medianMs.reductionPercent]);
}
writeCsv("backend.csv", ["scenario", "metric", "b", "c", "delta", "deltaPct"], backendCsv);

const beforeLabel = beforeTarget.toUpperCase();
const afterLabel = afterTarget.toUpperCase();
const lines = [];
lines.push("# QIO 0.3.8 Phase-1 " + beforeLabel + "/" + afterLabel + " comparison (generated " + result.generatedAt + ")");
lines.push("");
lines.push("Targets: before=" + beforeTarget + " after=" + afterTarget);
lines.push("");
lines.push("Missing inputs: " + (missing.length ? missing.join(", ") : "none"));
lines.push("");
lines.push("## Canvas (median over measured rounds; reduction = (" + beforeLabel + "-" + afterLabel + ")/" + beforeLabel + " from unrounded medians)");
lines.push("");
lines.push("wallMs = rounds[].wallMs (whole-round elapsed time). roundTaskMs = rounds[].metrics.round.taskMs (browser task execution time, NOT wall clock). roundScriptMs = rounds[].metrics.round.scriptMs (browser script execution time).");
for (const table of canvas.tables) {
  lines.push("");
  lines.push("### " + table.scenario + "  " + beforeLabel + "(" + table.b.target + ")=" + (table.b.sha || "null") + "  " + afterLabel + "(" + table.c.target + ")=" + (table.c.sha || "null") + "  rounds=" + table.b.rounds + "/" + table.c.rounds + "  steps=" + table.b.stepsScale + "/" + table.c.stepsScale);
  lines.push("");
  lines.push("| metric | unit | " + beforeLabel + " | " + afterLabel + " | delta (" + afterLabel + "-" + beforeLabel + ") | reduction |");
  lines.push("|---|---|---:|---:|---:|---:|");
  for (const entry of table.rows.concat(table.traceRows)) {
    lines.push("| " + entry.label + " | " + entry.unit + " | " + (entry.b === null ? "null" : entry.b) + " | " + (entry.c === null ? "null" : entry.c) + " | " + (entry.delta === null ? "null" : entry.delta) + " | " + (entry.reductionPercent === null ? "null" : entry.reductionPercent.toFixed(2) + "%") + " |");
  }
}
lines.push("");
lines.push("## Template counts (per parent render; separately sampled)");
lines.push("");
lines.push("| target | scenario | cards | per-card binding present | per-card filter calls / render | per-card member lookups / render | residual computed calls (selection step) | residual computed callbacks | mount filter calls | mount callbacks |");
lines.push("|---|---|---|---|---:|---:|---:|---:|---:|---:|");
for (const target of targetNames) {
  for (const scenario of Object.keys(templateCounts[target])) {
    const entry = templateCounts[target][scenario];
    lines.push("| " + target + " | " + scenario + " | " + (entry.expectedCards === null ? "null" : entry.expectedCards) + " | " + entry.perCardBindingPresent + " | " + entry.perCardFilterCallsPerRender + " | " + entry.perCardMemberLookupsPerRender + " | " + entry.residualComputedFilterCalls + " | " + entry.residualComputedCallbacks + " | " + entry.mountFilterCalls + " | " + entry.mountCallbackRuns + " |");
  }
}
lines.push("");
lines.push("## Questions (pending GET delta / max concurrency / event-to-stable)");
lines.push("");
lines.push("| scenario | " + beforeLabel + " GET | " + afterLabel + " GET | " + beforeLabel + " maxConc | " + afterLabel + " maxConc | " + beforeLabel + " stable ms | " + afterLabel + " stable ms | " + beforeLabel + " group | " + afterLabel + " group | " + beforeLabel + " visible | " + afterLabel + " visible | final state equal |");
lines.push("|---|---:|---:|---:|---:|---:|---:|---|---|---|---|---|");
for (const entry of questions.table || []) {
  const show = (value) => (value === null || value === undefined ? "null" : value);
  lines.push("| " + entry.scenario + " | " + show(entry.pendingGetDelta.b) + " | " + show(entry.pendingGetDelta.c) + " | " + show(entry.maxConcurrent.b) + " | " + show(entry.maxConcurrent.c) + " | " + show(entry.stableMs.b) + " | " + show(entry.stableMs.c) + " | " + (entry.finalGroup.b || "(none)") + " | " + (entry.finalGroup.c || "(none)") + " | " + show(entry.visible.b) + " | " + show(entry.visible.c) + " | " + (entry.equivalentFinalState ? "yes" : "NO") + " |");
}
lines.push("");
lines.push("## Backend (same probe, same environment; reduction = (" + beforeLabel + "-" + afterLabel + ")/" + beforeLabel + ")");
lines.push("");
lines.push("| size | path | " + beforeLabel + " SQL | " + afterLabel + " SQL | SQL reduction | " + beforeLabel + " median ms | " + afterLabel + " median ms | ms reduction | digest same |");
lines.push("|---|---|---:|---:|---:|---:|---:|---:|---|");
for (const entry of backend.rows) {
  const show = (value) => (value === null || value === undefined ? "null" : value);
  lines.push("| " + entry.size + " | " + entry.path + " | " + show(entry.sql.b) + " | " + show(entry.sql.c) + " | " + (entry.sql.reductionPercent === null ? "null" : entry.sql.reductionPercent + "%") + " | " + show(entry.medianMs.b) + " | " + show(entry.medianMs.c) + " | " + (entry.medianMs.reductionPercent === null ? "null" : entry.medianMs.reductionPercent + "%") + " | " + entry.digestSame + " |");
}
lines.push("");
fs.writeFileSync(path.join(compareDir, "compare.md"), lines.join("\n"), "utf8");
console.log(lines.join("\n"));
if (missing.length && !allowMissing) {
  console.error("[compare] FAILED: missing inputs -> " + missing.join(", ") + " (pass --allow-missing to write a partial comparison on purpose)");
  process.exit(1);
}
