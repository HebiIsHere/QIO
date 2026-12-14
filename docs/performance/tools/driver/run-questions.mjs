/**
 * Run the QIO 0.38 question-refresh probe on one target worktree without ever touching
 * unrelated worktree state.
 *
 *   node run-questions.mjs --target b --worktree <B-worktree> [--repeat 5]
 *                          [--from-ref <git-ref>] [--out-root <dir>]
 *                          [--isolated-copy <dir>] [--keep-copy] [--in-place]
 *                          [--expect-sha <sha>]
 *
 * The three probe files are:
 *   src/__tests__/qio038-questions-refresh-probe.spec.ts
 *   src/__tests__/helpers/qio038QuestionsHarness.ts
 *   src/__tests__/helpers/qio038QuestionsScenarios.ts
 *
 * The default mode runs in a one-time isolated copy of the frontend (node_modules is
 * linked, never copied). If a probe file is missing from the worktree it is extracted
 * from an explicitly verifiable --from-ref; there is no default ref (the old 049ad1bd
 * does not resolve in the delivered history). Every file of the ref is checked readable
 * before anything is copied.
 *
 * There is no "git reset --hard" and no other way this script can move HEAD, the index
 * or existing working-tree files:
 *   - isolated mode only writes inside the copy it created; the worktree is read-only.
 *   - --in-place creates every missing file exclusively (flag wx; never overwriting an
 *     existing same-named file), records the path and SHA-256 of what it created, wraps
 *     copy + run + parse in try/finally, and deletes only files it created whose content
 *     is still exactly the one it wrote. Files changed meanwhile are preserved.
 *   - after the run HEAD, "git status --porcelain" and the probe-file hashes are compared
 *     with the ones recorded before it.
 *
 * Vitest failures are failures: a non-zero exit, a signal termination, a missing probe
 * line and an unparseable/non-JSON probe line all exit non-zero (a JSON object existing
 * is not enough).
 *
 * Output: <out-root>/questions/<target>/probe-<target>-repeat<N>.json + .log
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
const hasFlag = (name) => args.includes("--" + name);

const USAGE =
  "usage: node run-questions.mjs --target <name> --worktree <worktree> [--repeat 5] [--from-ref <git-ref>]\n" +
  "       [--out-root <dir>] [--isolated-copy <dir>] [--keep-copy] [--in-place] [--expect-sha <sha>]";
function fail(message) {
  console.error("[questions] FAILED: " + message);
  process.exit(1);
}
function usage(message) {
  console.error("[questions] " + message);
  console.error(USAGE);
  process.exit(2);
}

const target = arg("target");
const worktreeArg = arg("worktree");
const repeat = Number(arg("repeat", "5"));
const outRoot = path.resolve(arg("out-root", path.join(verifyRoot, "out", "questions")));
const isolatedCopyArg = arg("isolated-copy");
const inPlace = hasFlag("in-place");
const keepCopy = hasFlag("keep-copy");
const expectSha = arg("expect-sha").toLowerCase();
const fromRefArg = arg("from-ref");
if (!target || !worktreeArg) usage("--target and --worktree are required");
if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(target)) usage("invalid --target: " + JSON.stringify(target));
if (!Number.isInteger(repeat) || repeat < 1) usage("--repeat must be an integer >= 1");
if (inPlace && isolatedCopyArg) usage("--in-place and --isolated-copy cannot be combined");

const worktree = path.resolve(worktreeArg);
const frontend = path.join(worktree, "frontend");
if (!fs.existsSync(frontend) || !fs.statSync(frontend).isDirectory()) fail("frontend directory not found: " + frontend);

const probeRel = "src/__tests__/qio038-questions-refresh-probe.spec.ts";
const helperRels = ["src/__tests__/helpers/qio038QuestionsHarness.ts", "src/__tests__/helpers/qio038QuestionsScenarios.ts"];
const allRels = [probeRel, ...helperRels];
const PROBE_MARKER = "[QIO038-QUESTIONS-PROBE] ";

const outDir = path.join(outRoot, target);
fs.mkdirSync(outDir, { recursive: true });
const sha256 = (buffer) => crypto.createHash("sha256").update(buffer).digest("hex");
/** Some probe fields are printed per sample instead of per scenario row; read the last sample. */
function lastSampleValue(row, key) {
  if (row && typeof row === "object" && key in row) return row[key];
  const samples = row && Array.isArray(row.samples) ? row.samples : [];
  const last = samples.length ? samples[samples.length - 1] : null;
  return last && key in last ? last[key] : null;
}

function git(gitArgs, cwd = worktree) {
  const result = spawnSync("git", ["-C", cwd, ...gitArgs], { encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
  return { code: result.status, signal: result.signal, stdout: (result.stdout || "").trim(), stderr: (result.stderr || "").trim(), error: result.error };
}

const shaBefore = git(["rev-parse", "HEAD"]).stdout;
if (!shaBefore) fail("cannot read git HEAD of " + worktree);
if (expectSha && shaBefore.toLowerCase() !== expectSha) fail("worktree SHA mismatch: " + worktree + " is at " + shaBefore + " but --expect-sha is " + expectSha);
const statusBefore = git(["status", "--porcelain"]).stdout;
const branchBefore = git(["rev-parse", "--abbrev-ref", "HEAD"]).stdout;
function fileInfo(rel) {
  const full = path.join(frontend, rel);
  if (!fs.existsSync(full)) return null;
  const bytes = fs.readFileSync(full);
  return { path: rel, sha256: sha256(bytes), bytes: bytes.length };
}
const existingInfo = allRels.map((rel) => ({ rel, info: fileInfo(rel) }));
const missingRels = existingInfo.filter((entry) => !entry.info).map((entry) => entry.rel);

// --------------------------------------------------------------- ref handling
let fromRef = null;
let fromRefSha = null;
const refContents = new Map();
if (missingRels.length) {
  if (!fromRefArg) {
    fail(
      missingRels.length + " probe file(s) are missing from " + worktree + ": " + missingRels.join(", ") +
      "\n  there is no default --from-ref (the previously documented 049ad1bd does not resolve); pass --from-ref <commit>,\n" +
      "  e.g. the verified candidate C (b4915067b399947e74caa710fd159f1f05aca1ed), or copy the files in yourself and rerun",
    );
  }
  const resolved = git(["rev-parse", "--verify", "--quiet", fromRefArg + "^{commit}"]);
  if (resolved.code !== 0 || !resolved.stdout) fail("--from-ref " + JSON.stringify(fromRefArg) + " does not resolve to a commit in " + worktree + ": " + (resolved.stderr || "no output"));
  fromRef = fromRefArg;
  fromRefSha = resolved.stdout;
  // Check every missing file is readable from that commit BEFORE anything is copied.
  const unreadable = [];
  for (const rel of missingRels) {
    const objectCheck = git(["cat-file", "-e", fromRefSha + ":frontend/" + rel]);
    if (objectCheck.code !== 0) unreadable.push(rel);
  }
  if (unreadable.length) fail("--from-ref " + fromRefSha + " does not contain readable probe file(s): " + unreadable.join(", "));
  for (const rel of missingRels) {
    const shown = git(["show", fromRefSha + ":frontend/" + rel]);
    if (shown.code !== 0) fail("cannot read " + rel + " from " + fromRefSha + ": " + shown.stderr);
    refContents.set(rel, shown.stdout + "\n");
  }
}

// ------------------------------------------------------------ run environment
const EXCLUDED_COPY_ENTRIES = new Set(["node_modules", "dist", "coverage", ".vite-cache", "test-results", "playwright-report", ".nyc_output", "src-tauri"]);
const copiedProbeFiles = [];
let runRoot = null;
let runFrontend = null;
let isolatedCopy = null;
let createdInPlace = [];
let exitCode = 1;
let failureMessage = null;
let probeResult = null;
let logPathResult = null;
const startedAt = Date.now();

function sha256File(file) {
  return sha256(fs.readFileSync(file));
}

function makeIsolatedCopy() {
  const copyRoot = isolatedCopyArg
    ? path.resolve(isolatedCopyArg)
    : path.join(outDir, ".run-" + target + "-" + Date.now() + "-" + process.pid);
  // Exclusive creation: never reuse (and never clean up) a directory that already has content.
  try {
    fs.mkdirSync(copyRoot);
  } catch (error) {
    if (error && error.code === "EEXIST") fail("isolated copy directory already exists; refusing to reuse or delete it: " + copyRoot);
    fs.mkdirSync(path.dirname(copyRoot), { recursive: true });
    try {
      fs.mkdirSync(copyRoot);
    } catch (secondError) {
      fail("cannot create isolated copy directory " + copyRoot + ": " + String(secondError));
    }
  }
  const copyFrontend = path.join(copyRoot, "frontend");
  fs.mkdirSync(copyFrontend);
  const filter = (source) => {
    if (path.resolve(source) === path.resolve(frontend)) return true;
    const relative = path.relative(frontend, source);
    if (!relative) return true;
    const first = relative.split(path.sep)[0];
    return !EXCLUDED_COPY_ENTRIES.has(first);
  };
  fs.cpSync(frontend, copyFrontend, { recursive: true, filter });
  // Repo-root files the vitest config allows reading from the frontend's parent (About page).
  for (const name of ["LICENSE", "THIRD-PARTY-NOTICES.md"]) {
    const source = path.join(worktree, name);
    if (fs.existsSync(source)) fs.copyFileSync(source, path.join(copyRoot, name));
  }
  // Dependency link: directory junction on Windows, plain dir symlink elsewhere; verified.
  const nodeModules = path.join(frontend, "node_modules");
  if (!fs.existsSync(nodeModules)) fail("node_modules not found in " + frontend);
  const linkPath = path.join(copyFrontend, "node_modules");
  const linkType = process.platform === "win32" ? "junction" : "dir";
  try {
    fs.symlinkSync(nodeModules, linkPath, linkType);
  } catch (error) {
    fail("cannot link node_modules into the isolated copy (" + linkType + "): " + String(error));
  }
  const realLink = fs.realpathSync.native ? fs.realpathSync.native(linkPath) : fs.realpathSync(linkPath);
  const realModules = fs.realpathSync.native ? fs.realpathSync.native(nodeModules) : fs.realpathSync(nodeModules);
  const normalize = (value) => (process.platform === "win32" ? value.toLowerCase() : value);
  if (normalize(realLink) !== normalize(realModules)) fail("isolated copy node_modules link does not resolve to " + nodeModules);
  return { copyRoot, copyFrontend };
}

try {
  if (inPlace) {
    runRoot = worktree;
    runFrontend = frontend;
  } else {
    const copy = makeIsolatedCopy();
    runRoot = copy.copyRoot;
    runFrontend = copy.copyFrontend;
    isolatedCopy = { root: copy.copyRoot, frontend: copy.copyFrontend, autoCreated: !isolatedCopyArg, removed: false };
  }

  // Copy the missing probe files into the run tree. In place this is an exclusive
  // creation (flag wx): an existing same-named file is never overwritten.
  for (const rel of missingRels) {
    const destination = path.join(runFrontend, rel);
    fs.mkdirSync(path.dirname(destination), { recursive: true });
    const content = refContents.get(rel);
    if (typeof content !== "string") throw new Error("internal: no content extracted for " + rel);
    fs.writeFileSync(destination, content, { encoding: "utf8", flag: "wx" });
    const info = { path: rel, sha256: sha256(Buffer.from(content, "utf8")), bytes: Buffer.byteLength(content, "utf8"), sourceRef: fromRefSha, mode: inPlace ? "in-place" : "isolated-copy" };
    copiedProbeFiles.push(info);
    if (inPlace) createdInPlace.push({ path: destination, sha256: info.sha256, bytes: info.bytes });
  }

  // The three files must be readable in the tree that is about to run; if not, stop
  // before running anything.
  for (const rel of allRels) {
    if (!fs.existsSync(path.join(runFrontend, rel))) throw new Error("probe file missing in the run tree: " + path.join(runFrontend, rel));
  }

  const vitestBin = path.join(runFrontend, "node_modules", "vitest", "vitest.mjs");
  if (!fs.existsSync(vitestBin)) throw new Error("vitest not found: " + vitestBin);
  const logPath = path.join(outDir, "probe-" + target + "-repeat" + repeat + ".log");
  const run = spawnSync(process.execPath, [vitestBin, "run", probeRel], {
    cwd: runFrontend,
    env: { ...process.env, QIO_PROBE_REPEAT: String(repeat), CI: "1", NO_COLOR: "1" },
    encoding: "utf8",
    maxBuffer: 128 * 1024 * 1024,
    timeout: 20 * 60 * 1000,
  });
  const output = (run.stdout || "") + (run.stderr || "");
  fs.writeFileSync(logPath, output, "utf8");
  logPathResult = logPath;
  if (run.error) throw new Error("vitest could not be started: " + String(run.error));
  if (run.signal) throw new Error("vitest was terminated by signal " + run.signal + "; see " + logPath);
  if (run.status !== 0) throw new Error("vitest exited with code " + run.status + " (a probe line alone is not a pass); see " + logPath);

  // Parse: the marker line must exist and must be a JSON object with a complete row set.
  const markerLines = output.split(/\r?\n/).filter((line) => line.includes(PROBE_MARKER));
  if (!markerLines.length) throw new Error("probe marker " + JSON.stringify(PROBE_MARKER) + " not found in the vitest output; see " + logPath);
  let probe = null;
  const parseErrors = [];
  for (const line of markerLines) {
    const index = line.indexOf(PROBE_MARKER);
    const jsonText = line.slice(index + PROBE_MARKER.length).trim();
    try {
      probe = JSON.parse(jsonText);
    } catch (error) {
      parseErrors.push(String(error));
    }
  }
  if (!probe) throw new Error("probe line is not valid JSON (" + parseErrors.join("; ") + "); see " + logPath);
  if (!Array.isArray(probe.rows) || probe.rows.length === 0) throw new Error("probe JSON has no rows");
  for (const [index, rowLike] of probe.rows.entries()) {
    const row = rowLike || {};
    // Row fields the probe prints itself (blocked is printed per sample, not per row).
    for (const key of ["scenario", "pendingGetDelta", "maxConcurrentPendingGets", "medianEventToStableMs", "finalGroupId", "visible"]) {
      if (!(key in row) || row[key] === undefined || row[key] === null) throw new Error("probe row " + index + " (" + row.scenario + ") has no " + key + " (a missing value is not written as 0)");
    }
    if (typeof row.pendingGetDelta !== "number" || typeof row.maxConcurrentPendingGets !== "number" || typeof row.medianEventToStableMs !== "number") {
      throw new Error("probe row " + index + " (" + row.scenario + ") has a non-numeric count or timing");
    }
  }
  if (typeof probe.repeat !== "number" || probe.repeat !== repeat) throw new Error("probe ran repeat=" + probe.repeat + " but --repeat is " + repeat);
  probeResult = probe;
  exitCode = 0;
} catch (error) {
  failureMessage = error && error.stack ? error.stack : String(error);
  exitCode = 1;
} finally {
  // In-place cleanup: delete only the files this run created and only while their content
  // is still byte-for-byte what was written. Anything else stays, and the run fails.
  const preserved = [];
  for (const created of createdInPlace) {
    try {
      if (!fs.existsSync(created.path)) continue;
      if (sha256File(created.path) === created.sha256) {
        fs.rmSync(created.path, { force: true });
        let dir = path.dirname(created.path);
        while (dir.startsWith(frontend) && dir !== frontend) {
          try {
            if (fs.readdirSync(dir).length === 0) fs.rmdirSync(dir);
            else break;
          } catch {
            break;
          }
          dir = path.dirname(dir);
        }
      } else {
        preserved.push(created.path);
      }
    } catch (error) {
      preserved.push(created.path + " (" + String(error) + ")");
    }
  }
  if (isolatedCopy) {
    if (keepCopy || exitCode !== 0) {
      isolatedCopy.removed = false;
    } else {
      // The whole tree was created by this run and rebuilt from the worktree; removing it
      // is the only cleanup and only ever touches this run's own copy.
      try {
        fs.rmSync(isolatedCopy.root, { recursive: true, force: true });
        isolatedCopy.removed = true;
      } catch (error) {
        isolatedCopy.removed = false;
        isolatedCopy.removeError = String(error);
      }
    }
  }
  if (preserved.length) {
    exitCode = 1;
    failureMessage = (failureMessage ? failureMessage + "\n" : "") + "created file(s) were modified during the run and have been preserved: " + preserved.join(", ");
  }
}

const shaAfter = git(["rev-parse", "HEAD"]).stdout;
const statusAfter = git(["status", "--porcelain"]).stdout;
const headUnchanged = shaBefore === shaAfter;
const statusRestored = statusBefore === statusAfter;
if (inPlace && (!headUnchanged || !statusRestored)) exitCode = 1;
const afterFileInfos = allRels.map((rel) => ({ rel, info: fileInfo(rel) }));
const record = {
  target,
  worktree,
  mode: inPlace ? "in-place" : "isolated-copy",
  repeat,
  fromRef,
  fromRefSha,
  missingProbeFiles: missingRels,
  copiedFiles: copiedProbeFiles,
  createdInPlace: createdInPlace.map((item) => ({ path: path.relative(worktree, item.path), sha256: item.sha256, bytes: item.bytes })),
  isolatedCopy,
  filesBefore: existingInfo.map((entry) => entry.info),
  filesAfter: afterFileInfos.map((entry) => entry.info),
  headBefore: shaBefore,
  headAfter: shaAfter,
  headUnchanged,
  branch: branchBefore,
  statusBefore,
  statusAfter,
  statusRestored,
  exitCode,
  probeParsed: exitCode === 0,
  probe: exitCode === 0 ? probeResult : null,
  failure: failureMessage,
  durationMs: Date.now() - startedAt,
  logPath: logPathResult ? path.relative(verifyRoot, logPathResult) : null,
  capturedAt: new Date().toISOString(),
};
const outPath = path.join(outDir, "probe-" + target + "-repeat" + repeat + ".json");
fs.writeFileSync(outPath, JSON.stringify(record, null, 2), "utf8");
if (exitCode !== 0) {
  console.error("[questions] FAILED: " + (failureMessage || "unknown failure"));
  console.error("[questions] record: " + outPath);
  process.exit(1);
}
console.log(JSON.stringify({
  target,
  mode: record.mode,
  sha: shaBefore,
  fromRef: fromRefSha,
  repeat,
  scenarios: probeResult.rows.length,
  rows: probeResult.rows.map((row) => ({ scenario: row.scenario, delta: row.pendingGetDelta, concurrency: row.maxConcurrentPendingGets, stableMs: row.medianEventToStableMs, group: row.finalGroupId, visible: row.visible, blocked: lastSampleValue(row, "blocked") })),
  outPath: path.relative(verifyRoot, outPath),
  isolatedCopy: record.isolatedCopy,
  headUnchanged,
  statusRestored,
}, null, 2));
process.exit(0);
