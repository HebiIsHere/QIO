/**
 * Run the QIO 0.38 question-refresh probe on one target worktree.
 *
 *   node run-questions.mjs --target b --worktree D:\\qio-dev\\worktrees\\qio-p1-B --repeat 5 [--from-ref 049ad1bd]
 *
 * If the probe files are not yet in the worktree (B has no s5 commits), they are
 * extracted from --from-ref (default 049ad1bd) as untracked files, the probe runs,
 * and the worktree is restored with git reset --hard to the recorded SHA.
 * C already contains the files, so nothing is written there.
 *
 * Output: verify/out/questions/<target>/probe-<target>-repeat<N>.json + .log
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const here = path.dirname(fileURLToPath(import.meta.url));
const verifyRoot = path.dirname(here);
const args = process.argv.slice(2);
function arg(name, fallback = "") {
  const index = args.indexOf("--" + name);
  return index >= 0 ? args[index + 1] : fallback;
}
const target = arg("target");
const worktree = arg("worktree");
const repeat = Number(arg("repeat", "5"));
const fromRef = arg("from-ref", "049ad1bd");
if (!target || !worktree) {
  console.error("usage: node run-questions.mjs --target <b|c> --worktree <path> [--repeat 5] [--from-ref 049ad1bd]");
  process.exit(2);
}
const frontend = path.join(worktree, "frontend");
const probeRel = "src/__tests__/qio038-questions-refresh-probe.spec.ts";
const helperRels = [
  "src/__tests__/helpers/qio038QuestionsHarness.ts",
  "src/__tests__/helpers/qio038QuestionsScenarios.ts",
];
const allRels = [probeRel, ...helperRels];
const outDir = path.join(verifyRoot, "out", "questions", target);
fs.mkdirSync(outDir, { recursive: true });
const sha256 = (buffer) => crypto.createHash("sha256").update(buffer).digest("hex");

function git(args2, cwd) {
  const result = spawnSync("git", ["-C", cwd, ...args2], { encoding: "utf8" });
  return { code: result.status, stdout: (result.stdout || "").trim(), stderr: (result.stderr || "").trim() };
}

const shaBefore = git(["rev-parse", "HEAD"], worktree).stdout;
const statusBefore = git(["status", "--porcelain"], worktree).stdout;
const startedAt = Date.now();

// 1) make sure every probe file exists; extract missing ones from fromRef as untracked files
const copied = [];
for (const rel of allRels) {
  const destination = path.join(frontend, rel);
  if (fs.existsSync(destination)) continue;
  const shown = git(["show", fromRef + ":" + "frontend/" + rel], worktree);
  if (shown.code !== 0) throw new Error("cannot extract " + rel + " from " + fromRef + ": " + shown.stderr);
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.writeFileSync(destination, shown.stdout + "\n", "utf8");
  copied.push(rel);
}

const fileInfos = allRels.map((rel) => {
  const full = path.join(frontend, rel);
  return { path: rel, sha256: sha256(fs.readFileSync(full)), bytes: fs.statSync(full).size };
});

// 2) run vitest (repeat => QIO_PROBE_REPEAT)
const vitestBin = path.join(frontend, "node_modules", "vitest", "vitest.mjs");
if (!fs.existsSync(vitestBin)) throw new Error("vitest not found: " + vitestBin);
const logPath = path.join(outDir, "probe-" + target + "-repeat" + repeat + ".log");
const run = spawnSync(process.execPath, [vitestBin, "run", probeRel], {
  cwd: frontend,
  env: { ...process.env, QIO_PROBE_REPEAT: String(repeat), CI: "1", NO_COLOR: "1" },
  encoding: "utf8",
  maxBuffer: 128 * 1024 * 1024,
  timeout: 15 * 60 * 1000,
});
const output = (run.stdout || "") + (run.stderr || "");
fs.writeFileSync(logPath, output, "utf8");
const exitCode = run.status;

// 3) parse the probe JSON line
const marker = "[QIO038-QUESTIONS-PROBE] ";
let probe = null;
for (const line of output.split(/\r?\n/)) {
  const index = line.indexOf(marker);
  if (index < 0) continue;
  const jsonText = line.slice(index + marker.length).trim();
  try {
    probe = JSON.parse(jsonText);
  } catch (err) {
    throw new Error("cannot parse probe JSON: " + String(err));
  }
}

// 4) restore the worktree if we added files
for (const rel of copied) fs.rmSync(path.join(frontend, rel), { force: true });
if (copied.length) {
  const reset = git(["reset", "--hard", shaBefore], worktree);
  if (reset.code !== 0) console.error("git reset failed: " + reset.stderr);
}
const statusAfter = git(["status", "--porcelain"], worktree).stdout;
const shaAfter = git(["rev-parse", "HEAD"], worktree).stdout;

const record = {
  target,
  worktree,
  shaBefore,
  shaAfter,
  repeat,
  fromRef: copied.length ? fromRef : null,
  copiedFiles: copied,
  files: fileInfos,
  exitCode,
  probeParsed: Boolean(probe),
  probe,
  statusBefore,
  statusAfter,
  statusRestored: statusBefore === statusAfter,
  durationMs: Date.now() - startedAt,
  logPath: path.relative(verifyRoot, logPath),
  capturedAt: new Date().toISOString(),
};
const outPath = path.join(outDir, "probe-" + target + "-repeat" + repeat + ".json");
fs.writeFileSync(outPath, JSON.stringify(record, null, 2), "utf8");
if (!probe) {
  console.error("probe output not found; see " + logPath);
  process.exit(1);
}
console.log(JSON.stringify({ target, sha: shaBefore, repeat, scenarios: probe.rows.length, rows: probe.rows.map((row) => ({ scenario: row.scenario, delta: row.pendingGetDelta, concurrency: row.maxConcurrentPendingGets, stableMs: row.medianEventToStableMs, group: row.finalGroupId, visible: row.visible, blocked: row.blocked })), outPath: path.relative(verifyRoot, outPath), statusRestored: record.statusRestored }, null, 2));
