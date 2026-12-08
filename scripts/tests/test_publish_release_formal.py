"""publish_release.ps1：正式发布必须用 release_gate.py --formal，闸门失败不得调用 gh。

0.3.6 的发布脚本已经被重写成「OSS（国内主源）+ CDN + 增量补丁 + GitHub 兜底」，
所以这里钉住的是**顺序契约**而不是某一版脚本的细节：

* 闸门命令行必须带 `--formal` 与 `--installer <本次要发的包>`；
* 闸门必须排在 OSS 上传与 `gh release create` **之前**；
* 闸门非零退出时脚本立刻 throw：不传 OSS、不碰 gh；
* 演练（-DryRun）在闸门之后停手，同样不联网。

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


def _prepare(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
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
    gh_exit: int = 1,
    dry_run: bool = False,
) -> tuple[subprocess.CompletedProcess, Path, Path]:
    """跑发布脚本；-SkipOss 让它不需要 OSS 凭据，也从不上传。"""
    bin_dir, dist, notes, py_log, gh_log = _prepare(tmp_path)
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["QIO_TEST_PY_EXIT"] = str(python_exit)
    env["QIO_TEST_GH_EXIT"] = str(gh_exit)
    env["QIO_TEST_PY_LOG"] = str(py_log)
    env["QIO_TEST_GH_LOG"] = str(gh_log)
    args = [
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
        "-SkipOss",
    ]
    if dry_run:
        args.append("-DryRun")
    proc = subprocess.run(
        args,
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
    # 闸门必须在 OSS 上传与 GitHub Release **之前**：0.3.6 的发布链先传 OSS 再建 Release。
    assert text.index("release_gate.py") < text.index('Send-OssPut -Key ("qio/"')
    assert text.index("release_gate.py") < text.index("gh release create")
    # 增量清单必须在闸门**之前**生成：闸门要验的就是客户端会拿到的那份清单。
    assert text.index("build_update_manifest.ps1") < text.index("release_gate.py")
    # 整包入口（latest.json）最后更换：在此之前升级清单、签名、文件都必须已可下载。
    latest_upload = text.index('Send-OssPut -Key "updates/latest.json"')
    assert text.index('Send-OssPut -Key "updates/qio-update.json"') < latest_upload
    assert text.index("Assert-PublicFileMatches") < latest_upload, "先验升级清单，再换整包入口"
    # 模型包在同一段上传里、且在整包入口之前处理（重试要有可用来源）。
    assert text.index("Sync-ModelPack") < latest_upload


def test_failed_formal_gate_stops_before_any_upload(tmp_path: Path):
    proc, py_log, gh_log = _run_publish(tmp_path, python_exit=1)
    assert proc.returncode != 0
    assert "--formal" in _log(py_log)
    assert f"QIO_{VERSION}_x64-setup.exe" in _log(py_log)
    assert not gh_log.exists(), "闸门失败后绝不能再调用 gh"
    assert "gh release create" not in (proc.stdout + proc.stderr)
    # 失败发生在任何上传之前：没有 OSS 上传、也没有 Release 段落
    assert "上传 OK" not in proc.stdout
    assert "创建或更新 release" not in proc.stdout


def test_passing_gate_then_dryrun_stops_without_touching_gh(tmp_path: Path):
    """演练：闸门通过后停在发布之前（0.3.6 的 -DryRun 语义），不联网、不碰 gh。"""
    proc, py_log, gh_log = _run_publish(tmp_path, python_exit=0, dry_run=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "--formal" in _log(py_log)
    assert f"QIO_{VERSION}_x64-setup.exe" in _log(py_log)
    assert not gh_log.exists()
    assert "DryRun：到发布闸门为止" in proc.stdout
    assert "gh release create" not in (proc.stdout + proc.stderr)


def test_successful_gate_proceeds_to_github_release(tmp_path: Path):
    """闸门通过后才走到 GitHub 段落。

    把假 gh 的退出码设成非零，脚本会在 gh 之后立刻 throw（"gh release create 失败"）——
    这样既不真的建 Release，也不用等发布后探活那条 3 分钟的联网循环。
    """
    proc, py_log, gh_log = _run_publish(tmp_path, python_exit=0, gh_exit=1)
    assert "--formal" in _log(py_log)
    assert "创建或更新 release" in proc.stdout, proc.stdout + proc.stderr
    gh_argv = _log(gh_log)
    assert f"release create v{VERSION}" in gh_argv, gh_argv
    assert f"QIO_{VERSION}_x64-setup.exe" in gh_argv
    assert f"QIO_{VERSION}_x64-setup.exe.sig" in gh_argv
    assert "latest.json" in gh_argv
    # 走到 gh 说明闸门放行了；但建 Release 失败必须让脚本非零退出
    assert proc.returncode != 0
