"""build_update_manifest.ps1 的旧客户端兼容过滤。

0.3.6/0.3.7 不写 plan.json，apply 会把清单里的全部文件交给助手；清单若包含它们本地
未变化的文件，prepare 会跳过，退出应用后助手 swap-failed。因此恢复增量清单时，
`-CompatibilityTrees` 只留下相对每棵旧式基线都变化了的文件，遇到「部分基线已一致、
部分不一致」的无法同时满足状态要明确失败。这里只跑 -SkipSign（不接触私钥/口令）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "build_update_manifest.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="本机没有 PowerShell")


def _tree(tmp_path: Path, name: str, files: dict[str, bytes]) -> Path:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def _run(tmp_path: Path, *extra: str) -> subprocess.CompletedProcess:
    out = tmp_path / "dist"
    out.mkdir(exist_ok=True)
    args = [
        POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(SCRIPT), "-Version", "9.9.9", "-OutDir", str(out), "-SkipSign",
        *extra,
    ]
    return subprocess.run(args, cwd=str(ROOT), capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")


def test_keeps_only_files_changed_against_every_legacy_baseline(tmp_path: Path):
    shape = {
        "qio.exe": b"new-main",
        "qio-backend.exe": b"new-backend",
        "python-runtime/BUILD": b"same-runtime",
        "python-runtime/python.exe": b"same-interpreter",
    }
    target = _tree(tmp_path, "target", shape)
    old_a = _tree(tmp_path, "old-a", {
        "qio.exe": b"a-main", "qio-backend.exe": b"a-backend",
        "python-runtime/BUILD": b"same-runtime", "python-runtime/python.exe": b"same-interpreter",
    })
    old_b = _tree(tmp_path, "old-b", {
        "qio.exe": b"b-main", "qio-backend.exe": b"b-backend",
        "python-runtime/BUILD": b"same-runtime", "python-runtime/python.exe": b"same-interpreter",
    })
    proc = _run(tmp_path, "-TreeDir", str(target), "-CompatibilityTrees", f"{old_a};{old_b}")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    manifest = json.loads((tmp_path / "dist" / "updates" / "qio-update.json").read_text(encoding="utf-8"))
    paths = sorted(f["path"] for f in manifest["files"])
    # BUILD/python.exe 两棵旧式基线都相同 → 剔除；两个顶层 exe 相对两棵基线都不同 → 保留。
    assert paths == ["qio-backend.exe", "qio.exe"]
    assert "兼容过滤" in proc.stdout


def test_rejects_a_file_that_is_already_current_in_one_legacy_baseline(tmp_path: Path):
    target = _tree(tmp_path, "target", {"qio.exe": b"new", "qio-backend.exe": b"new-backend"})
    old_a = _tree(tmp_path, "old-a", {"qio.exe": b"old", "qio-backend.exe": b"new-backend"})
    old_b = _tree(tmp_path, "old-b", {"qio.exe": b"older", "qio-backend.exe": b"old-backend"})
    proc = _run(tmp_path, "-TreeDir", str(target), "-CompatibilityTrees", f"{old_a};{old_b}")
    assert proc.returncode != 0, (proc.stdout, proc.stderr)
    assert "兼容清单冲突" in (proc.stdout + proc.stderr)
    assert "qio-backend.exe" in (proc.stdout + proc.stderr)


def test_without_compatibility_trees_keeps_full_target_tree(tmp_path: Path):
    target = _tree(tmp_path, "target", {"qio.exe": b"new", "python-runtime/BUILD": b"same"})
    proc = _run(tmp_path, "-TreeDir", str(target))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    manifest = json.loads((tmp_path / "dist" / "updates" / "qio-update.json").read_text(encoding="utf-8"))
    assert sorted(f["path"] for f in manifest["files"]) == ["python-runtime/BUILD", "qio.exe"]


def test_missing_compatibility_baseline_fails_loudly(tmp_path: Path):
    target = _tree(tmp_path, "target", {"qio.exe": b"new"})
    proc = _run(tmp_path, "-TreeDir", str(target), "-CompatibilityTrees", str(tmp_path / "absent"))
    assert proc.returncode != 0
    assert "兼容基线树目录不存在" in (proc.stdout + proc.stderr)


def test_previous_tree_only_creates_patches_not_a_narrowed_manifest(tmp_path: Path):
    # 旧行为：只有 -PreviousTree（0.3.8）时仍保留完整清单、只给变化文件挂补丁。
    target = _tree(tmp_path, "target", {"qio.exe": b"new-data", "python-runtime/BUILD": b"same"})
    prev = _tree(tmp_path, "prev", {"qio.exe": b"old-data", "python-runtime/BUILD": b"same"})
    proc = _run(tmp_path, "-TreeDir", str(target), "-PreviousTree", str(prev))
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    manifest = json.loads((tmp_path / "dist" / "updates" / "qio-update.json").read_text(encoding="utf-8"))
    by_path = {f["path"]: f for f in manifest["files"]}
    assert sorted(by_path) == ["python-runtime/BUILD", "qio.exe"]
    # 小样本不划算时补丁会被丢弃，所以只要求清单结构与挂载来源字段可用（有补丁时）。
    if by_path["qio.exe"].get("patches"):
        assert by_path["qio.exe"]["patches"][0]["base_sha256"]
