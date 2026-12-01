"""publish_release.ps1：正式发布必须用 release_gate.py --formal，闸门失败不得调用 gh。

这里不联网、不发布：把假的 python.cmd / gh.cmd 放进 PATH 前面，观察脚本到底先跑了
什么、失败时有没有停手。真实发布路径由 --formal 闸门把守（见 test_release_gate_signing.py）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "publish_release.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="本机没有 PowerShell")

VERSION = "9.9.9"


def _write_fake(bin_dir: Path, name: str, *, exit_env: str, log_env: str) -> None:
    script = bin_dir / f"{name}.cmd"
    script.write_text(
        "\r\n".join(
            [
                "@echo off",
                f'echo %*>>"%{log_env}%"',
                f"exit /b %{exit_env}%",
                "",
            ]
        ),
        encoding="ascii",
    )


def _prepare(tmp_path: Path, *, python_exit: int) -> tuple[Path, Path, Path, Path, Path]:
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    _write_fake(bin_dir, "python", exit_env="QIO_TEST_PY_EXIT", log_env="QIO_TEST_PY_LOG")
    _write_fake(bin_dir, "gh", exit_env="QIO_TEST_GH_EXIT", log_env="QIO_TEST_GH_LOG")

    dist = tmp_path / "dist"
    dist.mkdir()
    exe = dist / f"QIO_{VERSION}_x64-setup.exe"
    exe.write_bytes(b"fake installer")
    exe.with_name(exe.name + ".sig").write_text("fake sig", encoding="utf-8")
    (dist / "latest.json").write_text(
        json.dumps(
            {
                "version": VERSION,
                "platforms": {
                    "windows-x86_64": {
                        "url": "https://example.invalid/QIO_9.9.9_x64-setup.exe",
                        "signature": "fake sig",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    notes = tmp_path / "notes.md"
    notes.write_text("notes", encoding="utf-8")
    py_log = tmp_path / "python-args.log"
    gh_log = tmp_path / "gh-args.log"
    return bin_dir, dist, notes, py_log, gh_log


def _run_publish(
    tmp_path: Path,
    *,
    python_exit: int,
    gh_exit: int = 0,
) -> tuple[subprocess.CompletedProcess, Path, Path]:
    bin_dir, dist, notes, py_log, gh_log = _prepare(tmp_path, python_exit=python_exit)
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["QIO_TEST_PY_EXIT"] = str(python_exit)
    env["QIO_TEST_GH_EXIT"] = str(gh_exit)
    env["QIO_TEST_PY_LOG"] = str(py_log)
    env["QIO_TEST_GH_LOG"] = str(gh_log)
    proc = subprocess.run(
        [
            POWERSHELL,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SCRIPT),
            "-Version",
            VERSION,
            "-DistDir",
            str(dist),
            "-NotesFile",
            str(notes),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
    )
    return proc, py_log, gh_log


def _log(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


def test_publish_script_runs_gate_in_formal_mode_before_gh():
    text = SCRIPT.read_text(encoding="utf-8")
    gate_line = next(
        line for line in text.splitlines() if "release_gate.py" in line and "python" in line
    )
    assert "--formal" in gate_line, gate_line
    # 明确绑定本次要上传的安装包，而不是 dist 里 mtime 最新的任意一个。
    assert "--installer" in gate_line, gate_line
    assert text.index("release_gate.py") < text.index("gh release create")


def test_failed_formal_gate_stops_before_gh(tmp_path: Path):
    proc, py_log, gh_log = _run_publish(tmp_path, python_exit=1)
    assert proc.returncode != 0
    assert "--formal" in _log(py_log)
    assert f"QIO_{VERSION}_x64-setup.exe" in _log(py_log)
    assert not gh_log.exists(), "闸门失败后绝不能再调用 gh release create"
    assert "gh release create" not in (proc.stdout + proc.stderr)


def test_successful_gate_reaches_gh(tmp_path: Path):
    proc, py_log, gh_log = _run_publish(tmp_path, python_exit=0, gh_exit=0)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "--formal" in _log(py_log)
    gh_argv = _log(gh_log)
    assert "release create v" + VERSION in gh_argv
    assert f"QIO_{VERSION}_x64-setup.exe" in gh_argv
    assert f"QIO_{VERSION}_x64-setup.exe.sig" in gh_argv
    assert "latest.json" in gh_argv
