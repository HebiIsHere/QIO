/**
 * Prepare one independent Vite harness for a target worktree.
 *
 *   node prepare.mjs --name a --worktree D:\\qio-dev\\qio --frontend frontend [--skip-build]
 *
 * Copies canvas/template into canvas/targets/<name>, links the worktree's
 * frontend/node_modules, records the git SHA, builds:
 *   dist-perf  (minified production bundle)
 *   dist-probe (unminified bundle for template-count call-site attribution)
 * The product build config is untouched; all output stays under verify/.
 */
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
function arg(name, fallback = "") {
  const index = args.indexOf("--" + name);
  return index >= 0 ? args[index + 1] : fallback;
}
const name = arg("name");
const worktree = arg("worktree");
const frontend = arg("frontend", "frontend");
const skipBuild = args.includes("--skip-build");
const gitSha = arg("git-sha");
const gitRef = arg("git-ref");
const gitBranch = arg("git-branch");
const gitNote = arg("git-note");
if (!name || !worktree) {
  console.error("usage: node prepare.mjs --name <target> --worktree <worktree-root> [--frontend frontend] [--skip-build]");
  process.exit(2);
}

const targetSrc = path.join(worktree, frontend, "src");
if (!fs.existsSync(targetSrc)) {
  console.error("target src not found: " + targetSrc);
  process.exit(2);
}
const nodeModules = path.join(worktree, frontend, "node_modules");
if (!fs.existsSync(nodeModules)) {
  console.error("node_modules not found: " + nodeModules);
  process.exit(2);
}
const viteBin = path.join(nodeModules, "vite", "bin", "vite.js");
if (!fs.existsSync(viteBin)) {
  console.error("vite not found: " + viteBin);
  process.exit(2);
}

const targetDir = path.join(here, "targets", name);
fs.rmSync(targetDir, { recursive: true, force: true });
fs.mkdirSync(targetDir, { recursive: true });
fs.cpSync(path.join(here, "template"), targetDir, { recursive: true });

const linkPath = path.join(targetDir, "node_modules");
fs.symlinkSync(nodeModules, linkPath, "junction");

function git(args2) {
  const result = spawnSync("git", ["-C", worktree, ...args2], { encoding: "utf8" });
  return (result.stdout || "").trim();
}
const sha = git(["rev-parse", "HEAD"]);
const branch = git(["rev-parse", "--abbrev-ref", "HEAD"]);
const status = git(["status", "--porcelain"]);
const headMessage = git(["log", "-1", "--oneline"]);

const metadata = {
  target: name,
  worktree,
  frontend,
  src: targetSrc,
  git: gitSha
    ? { sha: gitSha, ref: gitRef || gitSha.slice(0, 8), branch: gitBranch || "(recorded)", dirty: false, status: [], note: gitNote || "" }
    : { sha, branch, headMessage, dirty: status.length > 0, status: status.split("\n").filter(Boolean).slice(0, 40) },
  preparedAt: new Date().toISOString(),
  builds: {},
};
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
  if (result.status !== 0) {
    console.error(result.stdout || "");
    console.error(result.stderr || "");
    throw new Error("vite build failed for " + outDir + " (exit " + result.status + ")");
  }
  const files = [];
  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else files.push({ path: path.relative(outDir, full).replaceAll("\\", "/"), bytes: fs.statSync(full).size });
    }
  }
  walk(outDir);
  return { outDir, durationMs, files, totalBytes: files.reduce((acc, file) => acc + file.bytes, 0) };
}

if (!skipBuild) {
  metadata.builds.perf = runBuild(path.join(targetDir, "dist-perf"), false);
  metadata.builds.probe = runBuild(path.join(targetDir, "dist-probe"), true);
  fs.writeFileSync(path.join(targetDir, "target.json"), JSON.stringify(metadata, null, 2), "utf8");
}

console.log(JSON.stringify({ target: name, sha, branch, targetDir, builds: Object.fromEntries(Object.entries(metadata.builds).map(([k, v]) => [k, { durationMs: v.durationMs, totalBytes: v.totalBytes, files: v.files.length }])) }, null, 2));