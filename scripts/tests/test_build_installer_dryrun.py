"""build_installer.ps1 -DryRun / -Plan：签名顺序与缺材料分支的定点测试。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "build_installer.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

pytestmark = pytest.mark.skipif(POWERSHELL is None, reason="本机没有 PowerShell")


def _clean_env(**overrides: str) -> dict:
    env = dict(os.environ)
    for name in (
        "QIO_SIGN_CERT_THUMBPRINT",
        "QIO_SIGN_PFX_PATH",
        "QIO_SIGN_PFX_PASSWORD",
        "QIO_SIGNTOOL",
        "QIO_SIGN_TIMESTAMP_URL",
        "QIO_SIGN_DIGEST",
    ):
        env.pop(name, None)
    env.update(overrides)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run(*args: str, env: dict):
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=120,
    )


def _json_from_stdout(stdout: str) -> dict:
    start = stdout.find("{")
    end = stdout.rfind("}")
    assert start >= 0 and end > start, stdout
    return json.loads(stdout[start : end + 1])


def test_dryrun_formal_missing_material_is_explicit_error():
    result = _run("-DryRun", env=_clean_env())
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert "缺少 Windows 代码签名材料" in (result.stdout + result.stderr)
    assert "QIO_SIGN_CERT_THUMBPRINT" in (result.stdout + result.stderr)


def test_dryrun_formal_plan_order(tmp_path: Path):
    plan = _json_from_stdout(
        _run(
            "-DryRun",
            env=_clean_env(
                QIO_SIGN_CERT_THUMBPRINT="A" * 40,
                QIO_SIGNTOOL=sys.executable,
            ),
        ).stdout
    )
    assert plan["mode"] == "formal"
    assert plan["order"] == [
        "build-model",
        "build-runtime",
        "build-sidecar",
        "sign-sidecar",
        "build-uninstall-helper",
        "sign-uninstall-helper",
        "build-update-helper",
        "tauri-build",
        "sign-installer",
        "regenerate-updater-signature",
        "write-latest-json",
        "write-sha256sums",
        "write-build-manifest",
    ]
    tauri = next(step for step in plan["steps"] if step["id"] == "tauri-build")
    assert tauri["sign_main_exe"]["mechanism"] == "bundle.windows.signCommand"
    assert plan["signing"]["method"] == "store"


def test_dryrun_unsigned_requires_no_material_and_has_no_signing_steps():
    result = _run("-UnsignedTestArtifact", "-DryRun", env=_clean_env())
    assert result.returncode == 0, (result.stdout, result.stderr)
    plan = _json_from_stdout(result.stdout)
    assert plan["mode"] == "unsigned-test"
    assert plan["order"] == [
        "build-model",
        "build-runtime",
        "build-sidecar",
        "build-uninstall-helper",
        "build-update-helper",
        "tauri-build",
        "copy-unsigned-test-artifact",
        "write-sha256sums",
        "write-build-manifest",
    ]
    assert "sign-installer" not in plan["order"]
    assert plan["forbidden_in_mode"] == ["Authenticode", "updater .sig", "latest.json"]


def test_dryrun_plan_alias_and_pfx_password_redaction(tmp_path: Path):
    pfx = tmp_path / "publisher.pfx"
    pfx.write_bytes(b"fake")
    secret = "Do-Not-Leak-This-Password"
    result = _run(
        "-Plan",
        env=_clean_env(
            QIO_SIGN_PFX_PATH=str(pfx),
            QIO_SIGN_PFX_PASSWORD=secret,
            QIO_SIGNTOOL=sys.executable,
        ),
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    plan = _json_from_stdout(result.stdout)
    assert plan["signing"]["method"] == "pfx"
    assert secret not in result.stdout
    assert secret not in result.stderr
    assert secret not in json.dumps(plan, ensure_ascii=False)


def test_dryrun_rejects_bad_thumbprint():
    result = _run(
        "-DryRun",
        env=_clean_env(
            QIO_SIGN_CERT_THUMBPRINT="not-a-thumbprint",
            QIO_SIGNTOOL=sys.executable,
        ),
    )
    assert result.returncode == 2
    assert "40 位十六进制" in (result.stdout + result.stderr)
