#!/usr/bin/env node
/**
 * Recompute the canvas timing medians directly from the raw measurement archives.
 *
 *   node recompute-canvas.mjs [--dir <closeout-data/canvas>] [--out <dir>]
 *                             [--cross-check <canvas-check.txt>]
 *                             [--before b] [--after t]
 *
 * Why this exists: the committed summary.json files are derived data, and an earlier
 * report read metrics.round.taskMs as if it were the whole-round wall clock. This tool
 * reads only raw-*.json.gz, drops the warmup rounds, and reports three distinct fields:
 *
 *   wallMs        rounds[].wallMs                    whole-round elapsed time
 *   roundTaskMs   rounds[].metrics.round.taskMs      browser task execution time
 *   roundScriptMs rounds[].metrics.round.scriptMs    browser script execution time
 *
 * It also checks the archive metadata (40-hex SHA, SHA recorded in env, scenario name,
 * effective round count) and the interaction records (drag card / drag group / zoom /
 * box select) rather than trusting the summary. No expected measurement value is
 * hard-coded: the expected sample count comes from env.measurement.measuredRounds in
 * the same archive, and the optional --cross-check file is produced by canvas-check.py.
 *
 * Missing values stay null and are never turned into 0. The exit code is 1 when an
 * archive fails a check or the cross-check disagrees, but all outputs are still written.
 */
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const phaseRoot = path.dirname(path.dirname(here));
const argv = process.argv.slice(2);
function argValue(name, fallback = "") {
  const index = argv.indexOf("--" + name);
  return index >= 0 ? argv[index + 1] : fallback;
}
const sourceDir = path.resolve(argValue("dir", path.join(phaseRoot, "closeout-data", "canvas")));
const outDir = path.resolve(argValue("out", path.join(here, "recompute")));
const crossCheckFile = argValue("cross-check", "");
const beforeName = argValue("before", "b");
const afterName = argValue("after", "t");
const displayPath = (value) => path.relative(process.cwd(), value).replaceAll("\\", "/") || ".";

function median(values) {
  const clean = values.filter((value) => typeof value === "number" && Number.isFinite(value));
  if (!clean.length) return null;
  const sorted = [...clean].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}
function numberOrNull(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}
function round(value, digits = 3) {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  const factor = Math.pow(10, digits);
  return Math.round(value * factor) / factor;
}
function reductionPercent(before, after) {
  if (typeof before !== "number" || typeof after !== "number" || !Number.isFinite(before) || !Number.isFinite(after) || before === 0) return null;
  return Math.round(((before - after) / before) * 10000) / 100;
}
function fmt(value) {
  if (value === null || value === undefined) return "null";
  if (Number.isInteger(value)) return String(value);
  return String(Number(value.toFixed(6)));
}
function samePair(left, right) {
  return Boolean(left && right && left.dx === right.dx && left.dy === right.dy);
}
function pairText(value) {
  return value ? value.dx + "," + value.dy : "null";
}
function readTextFile(file) {
  const buffer = fs.readFileSync(file);
  if (buffer.length >= 2 && buffer[0] === 0xff && buffer[1] === 0xfe) return buffer.subarray(2).toString("utf16le");
  if (buffer.length >= 2 && buffer[0] === 0xfe && buffer[1] === 0xff) return buffer.subarray(2).swap16().toString("utf16le");
  return buffer.toString("utf8").replace(/^\uFEFF/, "");
}
function addCheck(list, name, ok, detail) {
  list.push({ name, ok: Boolean(ok), detail: detail || "" });
}

function findRawFiles(root) {
  const found = [];
  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/^raw-(.+)\.json\.gz$/.test(entry.name)) found.push(full);
    }
  }
  if (!fs.existsSync(root) || !fs.statSync(root).isDirectory()) {
    console.error("[recompute] source directory not found: " + root);
    process.exit(2);
  }
  walk(root);
  return found.sort((a, b) => a.localeCompare(b));
}

const files = findRawFiles(sourceDir);
if (!files.length) {
  console.error("[recompute] no raw-*.json.gz under " + sourceDir);
  process.exit(2);
}

const records = [];
for (const file of files) {
  const fileName = path.basename(file);
  const fileScenario = fileName.replace(/^raw-/, "").replace(/\.json\.gz$/, "");
  const targetName = path.basename(path.dirname(file));
  const raw = JSON.parse(zlib.gunzipSync(fs.readFileSync(file)).toString("utf8"));
  const rounds = Array.isArray(raw.rounds) ? raw.rounds : [];
  const formalRounds = rounds.filter((entry) => entry.warmup !== true);
  // run-canvas keeps the warmup round as a separate top-level raw.warmup object; older
  // archives may instead carry warmup:true entries inside rounds[]. Both are excluded
  // from the medians and both are counted here so the evidence says 1 warmup + 5 formal.
  const warmupInRounds = rounds.filter((entry) => entry.warmup === true);
  const topLevelWarmup = raw.warmup && typeof raw.warmup === "object" ? 1 : 0;
  const expectedSamples = numberOrNull(raw.env && raw.env.measurement && raw.env.measurement.measuredRounds);
  const wallValues = formalRounds.map((entry) => numberOrNull(entry.wallMs));
  const taskValues = formalRounds.map((entry) => numberOrNull(entry.metrics && entry.metrics.round && entry.metrics.round.taskMs));
  const scriptValues = formalRounds.map((entry) => numberOrNull(entry.metrics && entry.metrics.round && entry.metrics.round.scriptMs));
  const checks = [];
  const notes = [];

  addCheck(checks, "sha-40-hex", typeof raw.sha === "string" && /^[0-9a-f]{40}$/.test(raw.sha), "sha=" + (raw.sha || "null"));
  addCheck(checks, "sha-matches-env", !raw.env || !raw.env.target || !raw.env.target.git || raw.env.target.git.sha === raw.sha,
    "archive=" + (raw.sha || "null") + " env=" + (raw.env && raw.env.target && raw.env.target.git && raw.env.target.git.sha || "null"));
  addCheck(checks, "target-name-matches-dir", !raw.target || raw.target === targetName, "archive=" + (raw.target || "null") + " dir=" + targetName);
  addCheck(checks, "scenario-matches-file", raw.scenario === fileScenario, "archive=" + (raw.scenario || "null") + " file=" + fileScenario);
  addCheck(checks, "scenario-matches-rounds", formalRounds.every((entry) => entry.scenario === raw.scenario),
    formalRounds.filter((entry) => entry.scenario !== raw.scenario).length + " mismatch(es)");
  addCheck(checks, "effective-rounds", expectedSamples === null || formalRounds.length === expectedSamples,
    "formal=" + formalRounds.length + " expected=" + (expectedSamples === null ? "null" : expectedSamples));
  addCheck(checks, "wall-and-task-present", wallValues.every((value) => value !== null) && taskValues.every((value) => value !== null),
    "wall=" + wallValues.filter((value) => value !== null).length + "/" + formalRounds.length + " task=" + taskValues.filter((value) => value !== null).length + "/" + formalRounds.length);
  addCheck(checks, "script-present", scriptValues.every((value) => value !== null),
    "script=" + scriptValues.filter((value) => value !== null).length + "/" + formalRounds.length);

  let interactionFailures = 0;
  for (const entry of formalRounds) {
    const phases = entry.phases || {};
    const label = "round " + (entry.round === undefined ? "?" : entry.round);

    const dragCard = phases.dragCard;
    if (!dragCard || dragCard.skipped || dragCard.ok !== true) {
      interactionFailures += 1;
      notes.push(label + ": dragCard missing/not ok");
    } else {
      if (!samePair(dragCard.moved, dragCard.expected) || !samePair(dragCard.moved, dragCard.domMoved)) {
        interactionFailures += 1;
        notes.push(label + ": dragCard moved=" + JSON.stringify(dragCard.moved) + " expected=" + JSON.stringify(dragCard.expected) + " dom=" + JSON.stringify(dragCard.domMoved));
      }
      if (dragCard.directionMatchesRequested !== true) {
        interactionFailures += 1;
        notes.push(label + ": dragCard directionMatchesRequested=" + dragCard.directionMatchesRequested);
      }
    }

    const groups = entry.prep ? entry.prep.groups : null;
    const dragGroup = phases.dragGroup;
    if (groups === 0) {
      if (!dragGroup || dragGroup.skipped !== true) {
        interactionFailures += 1;
        notes.push(label + ": zero-group scenario did not skip dragGroup");
      }
    } else if (!dragGroup || dragGroup.skipped || dragGroup.ok !== true) {
      interactionFailures += 1;
      notes.push(label + ": dragGroup missing/not ok");
    } else {
      if (dragGroup.membersFollow !== true || !samePair(dragGroup.moved, dragGroup.domMoved)) {
        interactionFailures += 1;
        notes.push(label + ": dragGroup membersFollow=" + dragGroup.membersFollow + " moved=" + JSON.stringify(dragGroup.moved) + " dom=" + JSON.stringify(dragGroup.domMoved));
      }
      if (dragGroup.directionMatchesRequested !== true) {
        interactionFailures += 1;
        notes.push(label + ": dragGroup directionMatchesRequested=" + dragGroup.directionMatchesRequested);
      }
    }

    const zoom = phases.zoom;
    const zoomStart = zoom && zoom.before ? zoom.before.scale : null;
    const zoomPeak = zoom ? zoom.maxScale : null;
    if (!zoom || zoom.skipped || zoom.ok !== true || !(zoomPeak > zoomStart) || !(zoom.samples > 0)) {
      interactionFailures += 1;
      notes.push(label + ": zoom ok=" + (zoom && zoom.ok) + " start=" + zoomStart + " peak=" + zoomPeak + " samples=" + (zoom && zoom.samples));
    }

    const boxSelect = phases.boxSelect;
    const selected = boxSelect && Array.isArray(boxSelect.selection) ? boxSelect.selection.length : null;
    if (!boxSelect || boxSelect.skipped || boxSelect.ok !== true || !(selected > 0) || !(boxSelect.selectionStepCount > 0) || !(boxSelect.selectedDom > 0)) {
      interactionFailures += 1;
      notes.push(label + ": boxSelect ok=" + (boxSelect && boxSelect.ok) + " selected=" + selected + " steps=" + (boxSelect && boxSelect.selectionStepCount) + " dom=" + (boxSelect && boxSelect.selectedDom));
    }
    const multi = boxSelect && boxSelect.multi;
    if (multi) {
      if (multi.ok !== true) {
        interactionFailures += 1;
        notes.push(label + ": boxSelect.multi ok=" + multi.ok);
      }
      if (multi.directionMatchesRequested !== true) {
        notes.push(label + ": documented multi-select collapse (semantics=" + (multi.semantics || "null") + ", directionMatchesRequested=" + multi.directionMatchesRequested + ", membersReflowed=" + multi.membersReflowed + "); recorded as product behavior, not counted as a measurement failure");
      }
    }
    const mountExtra = entry.mount && entry.mount.extra;
    if (!mountExtra || mountExtra.domCards !== mountExtra.expectCards) {
      interactionFailures += 1;
      notes.push(label + ": mounted cards dom=" + (mountExtra && mountExtra.domCards) + " expected=" + (mountExtra && mountExtra.expectCards));
    }
    if (entry.page && entry.page.consoleErrorCount > 0) {
      interactionFailures += 1;
      notes.push(label + ": console errors=" + entry.page.consoleErrorCount);
    }
  }
  addCheck(checks, "interactions", interactionFailures === 0, interactionFailures + " failed round check(s)");

  // Collapse the per-round notes to one line per distinct observation; the same
  // product behavior repeated over five rounds is evidence, not five separate issues.
  const groupedNotes = new Map();
  for (const note of notes) {
    const match = /^round ([^:]+): (.*)$/.exec(note);
    const key = match ? match[2] : note;
    const entry = groupedNotes.get(key) || { rounds: [], text: key };
    if (match) entry.rounds.push(match[1]);
    groupedNotes.set(key, entry);
  }
  const noteGroups = [...groupedNotes.values()].map((entry) => (entry.rounds.length ? "rounds " + entry.rounds.join(",") + ": " : "") + entry.text);

  const medians = {
    wallMs: median(wallValues),
    roundTaskMs: median(taskValues),
    roundScriptMs: median(scriptValues),
  };
  records.push({
    target: targetName,
    scenario: raw.scenario || fileScenario,
    sha: raw.sha || null,
    file: displayPath(file),
    samples: formalRounds.length,
    expectedSamples,
    warmupRounds: warmupInRounds.length + topLevelWarmup,
    warmupWallMs: numberOrNull(raw.warmup && raw.warmup.wallMs),
    medians,
    metricSamples: {
      wallMs: wallValues.filter((value) => value !== null).length,
      roundTaskMs: taskValues.filter((value) => value !== null).length,
      roundScriptMs: scriptValues.filter((value) => value !== null).length,
    },
    rounds: formalRounds.map((entry) => {
      const phases = entry.phases || {};
      const dragCard = phases.dragCard || null;
      const dragGroup = phases.dragGroup || null;
      const zoom = phases.zoom || null;
      const boxSelect = phases.boxSelect || null;
      const multi = boxSelect && boxSelect.multi ? boxSelect.multi : null;
      return {
        round: entry.round,
        wallMs: numberOrNull(entry.wallMs),
        roundTaskMs: numberOrNull(entry.metrics && entry.metrics.round && entry.metrics.round.taskMs),
        roundScriptMs: numberOrNull(entry.metrics && entry.metrics.round && entry.metrics.round.scriptMs),
        phases: {
          dragCard: dragCard ? { ok: dragCard.ok, skipped: dragCard.skipped, moved: dragCard.moved || null, expected: dragCard.expected || null, domMoved: dragCard.domMoved || null, directionMatchesRequested: dragCard.directionMatchesRequested } : null,
          dragGroup: dragGroup ? { ok: dragGroup.ok, skipped: dragGroup.skipped, reason: dragGroup.reason || null, moved: dragGroup.moved || null, expected: dragGroup.expected || null, domMoved: dragGroup.domMoved || null, membersFollow: dragGroup.membersFollow, directionMatchesRequested: dragGroup.directionMatchesRequested } : null,
          zoom: zoom ? { ok: zoom.ok, skipped: zoom.skipped, beforeScale: zoom.before ? zoom.before.scale : null, afterScale: zoom.after ? zoom.after.scale : null, maxScale: zoom.maxScale, samples: zoom.samples } : null,
          boxSelect: boxSelect ? { ok: boxSelect.ok, skipped: boxSelect.skipped, selected: Array.isArray(boxSelect.selection) ? boxSelect.selection.length : null, expectedCardsInRect: boxSelect.expectedCardsInRect, selectedDom: boxSelect.selectedDom, selectionStepCount: boxSelect.selectionStepCount, multi: multi ? { ok: multi.ok, semantics: multi.semantics || null, moved: multi.moved || null, requested: multi.requested || null, directionMatchesRequested: multi.directionMatchesRequested, membersReflowed: multi.membersReflowed, note: multi.note || null } : null } : null,
        },
      };
    }),
    interactions: { ok: interactionFailures === 0, failures: interactionFailures },
    notes: noteGroups,
    rawNotes: notes,
    checks,
    failedChecks: checks.filter((entry) => !entry.ok),
  });
}

// Pair the scenarios across the two requested targets; reductions use the unrounded medians.
const pairs = [];
const scenarios = [...new Set(records.map((entry) => entry.scenario))].sort();
for (const scenario of scenarios) {
  const before = records.find((entry) => entry.target === beforeName && entry.scenario === scenario) || null;
  const after = records.find((entry) => entry.target === afterName && entry.scenario === scenario) || null;
  const rows = [
    ["wallMs", "ms"],
    ["roundTaskMs", "ms"],
    ["roundScriptMs", "ms"],
  ].map(([metric, unit]) => {
    const b = before ? before.medians[metric] : null;
    const a = after ? after.medians[metric] : null;
    return {
      metric,
      unit,
      before: b,
      after: a,
      delta: typeof b === "number" && typeof a === "number" ? round(a - b, 3) : null,
      reductionPercent: reductionPercent(b, a),
    };
  });
  pairs.push({ scenario, before: beforeName, after: afterName, samples: before ? before.samples : null, afterSamples: after ? after.samples : null, rows });
}

// Optional cross-check against the bundled Python helper, which prints wallMs/taskMs only.
let crossCheck = null;
if (crossCheckFile) {
  const full = path.resolve(crossCheckFile);
  crossCheck = { file: displayPath(full), present: fs.existsSync(full), printedLines: 0, matched: 0, mismatches: [] };
  if (!crossCheck.present) {
    crossCheck.mismatches.push("file not found: " + full);
  } else {
    const lines = readTextFile(full).split(/\r?\n/).filter((line) => line.trim());
    crossCheck.printedLines = lines.length;
    const pattern = /^([0-9a-f]{40})\s+(\S+)\s+samples\s+(\d+)\s+wallMs\s+(-?[\d.]+)\s+taskMs\s+(-?[\d.]+)\s*$/;
    for (const line of lines) {
      const match = pattern.exec(line.trim());
      if (!match) {
        crossCheck.mismatches.push("unparseable line: " + line);
        continue;
      }
      const [, sha, scenario, samplesText, wallText, taskText] = match;
      const record = records.find((entry) => entry.sha === sha && entry.scenario === scenario);
      if (!record) {
        crossCheck.mismatches.push("no recomputed record for " + sha + " " + scenario);
        continue;
      }
      const problems = [];
      if (record.samples !== Number(samplesText)) problems.push("samples " + record.samples + " != " + samplesText);
      if (Math.abs(record.medians.wallMs - Number(wallText)) > 1e-6) problems.push("wallMs " + fmt(record.medians.wallMs) + " != " + wallText);
      if (Math.abs(record.medians.roundTaskMs - Number(taskText)) > 1e-6) problems.push("roundTaskMs " + fmt(record.medians.roundTaskMs) + " != " + taskText);
      if (problems.length) crossCheck.mismatches.push(sha + " " + scenario + ": " + problems.join(", "));
      else crossCheck.matched += 1;
    }
    if (crossCheck.matched !== records.length) crossCheck.mismatches.push("matched " + crossCheck.matched + " of " + records.length + " recomputed records");
  }
}

const failedChecks = records.filter((entry) => entry.failedChecks.length > 0);
const result = {
  tool: "recompute-canvas.mjs",
  method: {
    warmup: "the top-level raw.warmup round and any warmup === true entries in rounds[] are excluded from the medians",
    samples: "effective formal rounds; expected count comes from env.measurement.measuredRounds",
    medians: "statistics.median over finite per-round values; missing stays null",
    reduction: "reductionPercent = (before - after) / before * 100, from unrounded medians",
    fields: {
      wallMs: "rounds[].wallMs (whole-round elapsed time)",
      roundTaskMs: "rounds[].metrics.round.taskMs (browser task execution time)",
      roundScriptMs: "rounds[].metrics.round.scriptMs (browser script execution time)",
    },
  },
  sourceDir: displayPath(sourceDir),
  targets: { before: beforeName, after: afterName },
  records,
  pairs,
  crossCheck,
  checks: {
    passed: failedChecks.length === 0 && (!crossCheck || crossCheck.mismatches.length === 0),
    failedRecords: failedChecks.map((entry) => entry.target + "/" + entry.scenario),
    failedChecks: failedChecks.flatMap((entry) => entry.failedChecks.map((checkEntry) => entry.target + "/" + entry.scenario + " " + checkEntry.name + ": " + checkEntry.detail)),
    crossCheckMismatches: crossCheck ? crossCheck.mismatches : [],
  },
};

fs.mkdirSync(outDir, { recursive: true });
fs.writeFileSync(path.join(outDir, "recompute-canvas.json"), JSON.stringify(result, null, 2) + "\n", "utf8");

function csvEscape(value) {
  const text = value === null || value === undefined ? "null" : String(value);
  return '"' + text.replaceAll('"', '""') + '"';
}
const csvLines = [["target", "scenario", "sha", "samples", "warmup", "wallMs", "roundTaskMs", "roundScriptMs", "interactions", "failedChecks"].map(csvEscape).join(",")];
for (const entry of records) {
  csvLines.push([
    entry.target,
    entry.scenario,
    entry.sha,
    entry.samples,
    entry.warmupRounds,
    fmt(entry.medians.wallMs),
    fmt(entry.medians.roundTaskMs),
    fmt(entry.medians.roundScriptMs),
    entry.interactions.ok ? "OK" : "FAIL",
    entry.failedChecks.length,
  ].map(csvEscape).join(","));
}
fs.writeFileSync(path.join(outDir, "recompute-canvas.csv"), csvLines.join("\n") + "\n", "utf8");

const lines = [];
lines.push("# Canvas timing recompute (raw archives)");
lines.push("");
lines.push("- Source: " + displayPath(sourceDir));
lines.push("- Warmup rounds excluded (the top-level raw.warmup round and any warmup:true entries in rounds[]); medians are statistics.median over the effective formal rounds.");
lines.push("- wallMs = rounds[].wallMs (whole-round elapsed time); roundTaskMs = rounds[].metrics.round.taskMs (browser task execution time, NOT wall clock); roundScriptMs = rounds[].metrics.round.scriptMs (browser script execution time).");
lines.push("- Missing values are written as null, never as 0.");
lines.push("");
lines.push("## Per archive");
lines.push("");
lines.push("| target | scenario | samples | warmup | wallMs | roundTaskMs | roundScriptMs | interactions | SHA (40) |");
lines.push("|---|---|---:|---:|---:|---:|---:|---|---|");
for (const entry of records) {
  lines.push("| " + entry.target + " | " + entry.scenario + " | " + entry.samples + " | " + entry.warmupRounds + " | " + fmt(entry.medians.wallMs) + " | " + fmt(entry.medians.roundTaskMs) + " | " + fmt(entry.medians.roundScriptMs) + " | " + (entry.interactions.ok ? "OK" : "FAIL") + " | " + (entry.sha || "null") + " |");
}
lines.push("");
lines.push("## Paired comparison (reduction = (B-T)/B from unrounded medians)");
lines.push("");
lines.push("| scenario | metric | unit | B | T | delta (T-B) | reduction |");
lines.push("|---|---|---|---:|---:|---:|---:|");
for (const pair of pairs) {
  for (const row of pair.rows) {
    lines.push("| " + pair.scenario + " | " + row.metric + " | " + row.unit + " | " + fmt(row.before) + " | " + fmt(row.after) + " | " + fmt(row.delta) + " | " + (row.reductionPercent === null ? "null" : row.reductionPercent.toFixed(2) + "%") + " |");
  }
}
lines.push("");
lines.push("## Interaction records");
lines.push("");
lines.push("| target | scenario | result | notes |");
lines.push("|---|---|---|---|");
for (const entry of records) {
  const noteText = entry.notes.length ? entry.notes.join("; ") : "none";
  lines.push("| " + entry.target + " | " + entry.scenario + " | " + (entry.interactions.ok ? "OK" : "FAIL") + " | " + noteText + " |");
}
lines.push("");
lines.push("## Interaction field detail (first formal round)");
lines.push("");
lines.push("The same assertions are checked on every formal round; these are the recorded fields of the first one, so a clamped drag or a peak zoom is not hidden by a rounded summary.");
lines.push("");
lines.push("| target | scenario | dragCard moved/expected/dom | dragGroup moved/expected/dom; membersFollow | zoom start -> peak -> after (samples) | boxSelect selected/expectedInRect/steps/dom; multi semantics/dir/reflow |");
lines.push("|---|---|---|---|---|---|");
for (const entry of records) {
  const first = entry.rounds[0];
  const phases = first ? first.phases : {};
  const dragCard = phases.dragCard;
  const dragGroup = phases.dragGroup;
  const zoom = phases.zoom;
  const boxSelect = phases.boxSelect;
  const cardText = dragCard ? pairText(dragCard.moved) + " / " + pairText(dragCard.expected) + " / " + pairText(dragCard.domMoved) : "null";
  const groupText = dragGroup
    ? (dragGroup.skipped ? "skipped (" + (dragGroup.reason || "") + ")" : pairText(dragGroup.moved) + " / " + pairText(dragGroup.expected) + " / " + pairText(dragGroup.domMoved) + "; " + dragGroup.membersFollow)
    : "null";
  const zoomText = zoom ? zoom.beforeScale + " -> " + zoom.maxScale + " -> " + zoom.afterScale + " (" + zoom.samples + ")" : "null";
  const multi = boxSelect && boxSelect.multi;
  const boxText = boxSelect
    ? boxSelect.selected + "/" + boxSelect.expectedCardsInRect + "/" + boxSelect.selectionStepCount + "/" + boxSelect.selectedDom + (multi ? "; " + (multi.semantics || "null") + "/" + multi.directionMatchesRequested + "/" + multi.membersReflowed : "; multi=null")
    : "null";
  lines.push("| " + entry.target + " | " + entry.scenario + " | " + cardText + " | " + groupText + " | " + zoomText + " | " + boxText + " |");
}
lines.push("");
lines.push("## Checks");
lines.push("");
lines.push("| target | scenario | check | result | detail |");
lines.push("|---|---|---|---|---|");
for (const entry of records) {
  for (const checkEntry of entry.checks) {
    lines.push("| " + entry.target + " | " + entry.scenario + " | " + checkEntry.name + " | " + (checkEntry.ok ? "PASS" : "FAIL") + " | " + (checkEntry.detail || "") + " |");
  }
}
if (crossCheck) {
  lines.push("");
  lines.push("## Cross-check against canvas-check.py");
  lines.push("");
  lines.push("- File: " + crossCheck.file);
  lines.push("- Printed lines: " + crossCheck.printedLines + "; matched: " + crossCheck.matched + " / " + records.length);
  lines.push("- Mismatches: " + (crossCheck.mismatches.length ? crossCheck.mismatches.join("; ") : "none"));
}
lines.push("");
fs.writeFileSync(path.join(outDir, "recompute-canvas.md"), lines.join("\n"), "utf8");

for (const entry of records) {
  console.log(entry.sha + " " + entry.scenario + " samples " + entry.samples + " wallMs " + fmt(entry.medians.wallMs) + " roundTaskMs " + fmt(entry.medians.roundTaskMs) + " roundScriptMs " + fmt(entry.medians.roundScriptMs) + " interactions " + (entry.interactions.ok ? "OK" : "FAIL"));
}
console.log("[recompute] wrote " + displayPath(path.join(outDir, "recompute-canvas.md")) + ", recompute-canvas.csv, recompute-canvas.json");
if (!result.checks.passed) {
  console.error("[recompute] FAILED: " + JSON.stringify(result.checks, null, 2));
  process.exit(1);
}
