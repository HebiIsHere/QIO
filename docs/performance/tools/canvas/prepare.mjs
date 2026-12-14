/**
 * Prepare one independent Vite harness for a target worktree.
 *
 *   node prepare.mjs --name b --worktree D:\\qio-dev\\worktrees\\qio-p1-B [--frontend frontend]
 *                    [--target-root <dir>] [--skip-build] [--expect-sha <sha>] [--keep-on-error]
 *
 * The harness sources live in this directory itself (index.html, vite.config.mjs, src/).
 * This script copies exactly those three entries into a NEW dedicated target directory
 * <target-root>/<name> and links the target worktree's frontend/node_modules next to them.
 * It never copies a template directory, targets/, node_modules/ or the whole tool tree,
 * and it never deletes or overwrites a directory that already existed.
 *
 * The target name must be a single safe path segment ([A-Za-z0-9][A-Za-z0-9._-]*);
 * the resolved output path is validated to be a direct child of --target-root.
 *
 * Every failure exit path cleans up a directory this run created (unless --keep-on-error
 * asks to keep it for inspection); a pre-existing directory is rejected and never touched.
 *
 * Builds (unless --skip-build):
 *   dist-perf  (minified production bundle)
 *   dist-probe (unminified bundle for template-count call-site attribution)
 * The product build config is untouched; all output stays under the target directory.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
function arg(name, fallback = "") {
  const index = args.indexOf("--" + name);
  return index >= 0 ? args[index + 1] : fallback;
}
const hasFlag = (name) => args.includes("--" + name);

class PrepareFailure extends Error {}
function fail(message) {
  throw new PrepareFailure(message);
}

const USAGE =
  "usage: node prepare.mjs --name <target> --worktree <worktree-root> [--frontend frontend] [--target-root <dir>] [--skip-build] [--expect-sha <sha>] [--keep-on-error]";

function sha256File(file) {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

let createdDir = null;
let keepOnError = false;
let finalized = false;

try {
  const name = arg("name");
  const worktree = arg("worktree");
  const frontend = arg("frontend", "frontend");
  const skipBuild = hasFlag("skip-build");
  keepOnError = hasFlag("keep-on-error");
  const gitSha = arg("git-sha");
  const gitRef = arg("git-ref");
  const gitBranch = arg("git-branch");
  const gitNote = arg("git-note");
  const expectSha = arg("expect-sha").toLowerCase();
  const targetRootArg = arg("target-root");

  if (!name || !worktree) {
    console.error(USAGE);
    process.exit(2);
  }
  // Target names become a directory name; only a single, safe path segment is allowed.
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(name)) {
    console.error("[prepare] invalid --name (single path segment, [A-Za-z0-9][A-Za-z0-9._-]{0,63}): " + JSON.stringify(name));
    console.error(USAGE);
    process.exit(2);
  }

  const toolRoot = path.resolve(here);
  const sourceEntries = ["index.html", "vite.config.mjs", "src"];
  function sourcePath(entry) {
    const full = path.join(toolRoot, entry);
    if (!fs.existsSync(full)) fail("harness source missing: " + full);
    return full;
  }
  for (const entry of sourceEntries) sourcePath(entry);

  const worktreeRoot = path.resolve(worktree);
  if (!fs.existsSync(worktreeRoot) || !fs.statSync(worktreeRoot).isDirectory()) fail("worktree not found or not a directory: " + worktreeRoot);
  const targetSrc = path.join(worktreeRoot, frontend, "src");
  if (!fs.existsSync(targetSrc) || !fs.statSync(targetSrc).isDirectory()) fail("target src not found: " + targetSrc);
  const nodeModules = path.join(worktreeRoot, frontend, "node_modules");
  if (!fs.existsSync(nodeModules) || !fs.statSync(nodeModules).isDirectory()) fail("node_modules not found: " + nodeModules);
  const requiredModules = ["vite", "@vitejs/plugin-vue", "vue", "pinia"];
  for (const moduleName of requiredModules) {
    const moduleDir = path.join(nodeModules, moduleName);
    if (!fs.existsSync(moduleDir)) fail("required module not found in target frontend/node_modules: " + moduleName + " (" + moduleDir + ")");
  }
  const viteBin = path.join(nodeModules, "vite", "bin", "vite.js");
  if (!fs.existsSync(viteBin)) fail("vite not found: " + viteBin);

  const targetRoot = path.resolve(targetRootArg || path.join(toolRoot, "targets"));
  const targetDir = path.resolve(targetRoot, name);
  // The output path must be exactly one level below the declared root (never the root
  // itself, never an ancestor, never outside). Single-segment --name already guarantees
  // this; the check stays as a guard against future changes.
  const relative = path.relative(targetRoot, targetDir);
  if (!relative || relative.includes("..") || path.isAbsolute(relative) || path.dirname(relative) !== ".") {
    fail("refusing unsafe target path: " + targetDir + " (not a direct child of " + targetRoot + ")");
  }
  if (targetDir === toolRoot || toolRoot.startsWith(targetDir + path.sep)) {
    fail("refusing to use the tool directory or one of its ancestors as target: " + targetDir);
  }

  function git(gitArgs) {
    const result = spawnSync("git", ["-C", worktreeRoot, ...gitArgs], { encoding: "utf8" });
    if (result.error) return { ok: false, out: "", err: String(result.error) };
    return { ok: result.status === 0, out: (result.stdout || "").trim(), err: (result.stderr || "").trim() };
  }

  // ---------------------------------------------------------------- target dir
  // Exclusive creation: mkdirSync without recursive throws EEXIST when anything is
  // already there. prepare.mjs never deletes an existing directory.
  fs.mkdirSync(targetRoot, { recursive: true });
  try {
    fs.mkdirSync(targetDir);
  } catch (error) {
    if (error && error.code === "EEXIST") {
      fail("target directory already exists, refusing to delete or overwrite it: " + targetDir + "\n  choose another --name or remove it yourself after checking it is yours");
    }
    fail("cannot create target directory " + targetDir + ": " + String(error));
  }
  createdDir = targetDir;

  const copied = [];
  function copyEntry(entry) {
    const from = sourcePath(entry);
    const to = path.join(targetDir, entry);
    if (fs.statSync(from).isDirectory()) fs.cpSync(from, to, { recursive: true });
    else fs.copyFileSync(from, to);
  }
  for (const entry of sourceEntries) copyEntry(entry);
  function walk(dir) {
    for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, item.name);
      if (item.isDirectory()) walk(full);
      else copied.push({ path: path.relative(targetDir, full).replaceAll("\\", "/"), sha256: sha256File(full), bytes: fs.statSync(full).size });
    }
  }
  for (const entry of sourceEntries) {
    const full = path.join(targetDir, entry);
    if (fs.statSync(full).isDirectory()) walk(full);
    else copied.push({ path: entry, sha256: sha256File(full), bytes: fs.statSync(full).size });
  }

  // ------------------------------------------------------------- dependency link
  // Directory junction on Windows (no admin needed), plain directory symlink elsewhere.
  // Either way the link is verified to resolve to the target node_modules before a build.
  const linkPath = path.join(targetDir, "node_modules");
  const linkType = process.platform === "win32" ? "junction" : "dir";
  try {
    fs.symlinkSync(nodeModules, linkPath, linkType);
  } catch (error) {
    fail("cannot link node_modules (" + linkType + "): " + String(error) + "\n  on Windows a junction needs no elevation; check that " + nodeModules + " is a real directory or a junction");
  }
  const realLink = fs.realpathSync.native ? fs.realpathSync.native(linkPath) : fs.realpathSync(linkPath);
  const realModules = fs.realpathSync.native ? fs.realpathSync.native(nodeModules) : fs.realpathSync(nodeModules);
  const normalizeForCompare = (value) => (process.platform === "win32" ? value.toLowerCase() : value);
  if (normalizeForCompare(realLink) !== normalizeForCompare(realModules)) {
    fail("node_modules link does not resolve to the target: link=" + realLink + " expected=" + realModules);
  }
  if (!fs.statSync(linkPath).isDirectory()) fail("node_modules link is not a directory: " + linkPath);
  const worktreeNodeModulesIsLink = (() => { try { return fs.lstatSync(nodeModules).isSymbolicLink(); } catch { return null; } })();

  // ------------------------------------------------------------------- metadata
  const sha = git(["rev-parse", "HEAD"]);
  if (!sha.ok) fail("cannot read git HEAD of " + worktreeRoot + ": " + sha.err);
  if (expectSha && sha.out.toLowerCase() !== expectSha) {
    fail("git HEAD mismatch: worktree is at " + sha.out + " but --expect-sha is " + expectSha);
  }
  const branch = git(["rev-parse", "--abbrev-ref", "HEAD"]);
  const status = git(["status", "--porcelain"]);
  const headMessage = git(["log", "-1", "--oneline"]);
  const metadata = {
    target: name,
    worktree: worktreeRoot,
    frontend,
    src: targetSrc,
    targetDir,
    git: gitSha
      ? { sha: gitSha, ref: gitRef || gitSha.slice(0, 8), branch: gitBranch || "(recorded)", dirty: false, status: [], note: gitNote || "" }
      : { sha: sha.out, branch: branch.out, headMessage: headMessage.out, dirty: status.out.length > 0, status: status.out.split("\n").filter(Boolean).slice(0, 40) },
    dependencyLink: {
      type: linkType,
      target: nodeModules,
      resolved: realLink,
      worktreeNodeModulesIsSymlink: worktreeNodeModulesIsLink,
    },
    source: { toolRoot, entries: sourceEntries, copied },
    preparedAt: new Date().toISOString(),
    builds: {},
  };
  if (metadata.git.dirty) {
    console.error("[prepare] warning: worktree has uncommitted changes; target.json records them and the SHA is the committed HEAD");
  }
  fs.writeFileSync(path.join(targetDir, "target.json"), JSON.stringify(metadata, null, 2), "utf8");

  function runBuild(outDir, noMinify) {
    const started = Date.now();
    const env = {
      ...process.env,
      QIO_TARGET_SRC: targetSrc,
      QIO_OUT_DIR: outDir,
      ...(noMinify ? { QIO_NO_MINIFY: "1" } : {}),
    };
    const result = spawnSync(process.execPath, [viteBin, "build", "--config", path.join(targetDir, "vite.config.mjs")], {
      cwd: targetDir,
      env,
      encoding: "utf8",
      maxBuffer: 64 * 1024 * 1024,
    });
    const durationMs = Date.now() - started;
    if (result.error) fail("vite build could not start: " + String(result.error));
    if (result.status !== 0) {
      console.error(result.stdout || "");
      console.error(result.stderr || "");
      fail("vite build failed for " + outDir + " (exit " + result.status + ")");
    }
    const files = [];
    function walkOut(dir) {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) walkOut(full);
        else files.push({ path: path.relative(outDir, full).replaceAll("\\", "/"), bytes: fs.statSync(full).size });
      }
    }
    walkOut(outDir);
    return { outDir, durationMs, files, totalBytes: files.reduce((acc, file) => acc + file.bytes, 0) };
  }

  if (!skipBuild) {
    metadata.builds.perf = runBuild(path.join(targetDir, "dist-perf"), false);
    metadata.builds.probe = runBuild(path.join(targetDir, "dist-probe"), true);
    fs.writeFileSync(path.join(targetDir, "target.json"), JSON.stringify(metadata, null, 2), "utf8");
  }
  finalized = true;
  console.log(JSON.stringify({
    target: name,
    sha: metadata.git.sha,
    branch: metadata.git.branch,
    targetDir,
    dependencyLink: metadata.dependencyLink,
    copied: copied.length,
    builds: Object.fromEntries(Object.entries(metadata.builds).map(([key, value]) => [key, { durationMs: value.durationMs, totalBytes: value.totalBytes, files: value.files.length }])),
  }, null, 2));
} catch (error) {
  if (error instanceof PrepareFailure) {
    console.error("[prepare] FAILED: " + error.message);
  } else {
    console.error("[prepare] FAILED: " + (error && error.stack ? error.stack : String(error)));
  }
  process.exitCode = 1;
} finally {
  if (!finalized && createdDir && !keepOnError) {
    // Only the directory this run created is removed; an existing directory was
    // rejected above and is never touched.
    try {
      fs.rmSync(createdDir, { recursive: true, force: true });
      console.error("[prepare] removed the incomplete target directory this run created: " + createdDir);
    } catch (cleanupError) {
      console.error("[prepare] could not remove " + createdDir + ": " + String(cleanupError) + " (inspect it yourself)");
    }
  } else if (!finalized && createdDir && keepOnError) {
    console.error("[prepare] --keep-on-error: target left in place for inspection: " + createdDir);
  }
}
