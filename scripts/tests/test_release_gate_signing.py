"""发布闸门的签名检查：合成 PE + 真实 Ed25519 测试签名 + 假信任验证器。

#11 返修（第二轮）的口径：正式发布必须证明**候选安装包内部**的
qio.exe / qio-backend.exe / qio-uninstall-helper.exe 都带可信 Authenticode。
旧的 check_authenticode() 只验证"找到的文件"，构建目录里恰好存在的同名文件就能
让 authenticode.payloads PASS —— 这里逐条钉住新的失败形状。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import release_gate
import release_signing as rs

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "scripts" / "release_gate.py"
REQUIRED = release_gate.REQUIRED_PAYLOADS


def _conf(root: Path) -> dict:
    return json.loads(
        (root / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )


def _fixture_extractor(installer: Path, dest: Path):
    """合成安装包内嵌 ZIP：证据必须来自安装包文件本身（仅供测试/自检注入）。"""
    return release_gate._fixture_installer_extractor(installer, dest)


def _empty_extractor(_installer: Path, dest: Path):
    """只关心安装器本体的用例：包内 payload 列表为空（authenticode.payloads 必然红）。"""
    return release_gate.ExtractedPayloads({name: [] for name in REQUIRED}, Path(dest))


def _states(gate: "release_gate.Gate") -> dict[str, str]:
    return {r.name: r.state for r in gate.results}


def _detail(gate: "release_gate.Gate", name: str) -> str:
    return next(r.detail for r in gate.results if r.name == name)


@pytest.fixture()
def restore_repo():
    original = release_gate.REPO
    try:
        yield
    finally:
        release_gate.set_repo(original)


# ---------------------------------------------------------------------------
# 安装器本体
# ---------------------------------------------------------------------------


def test_authenticode_check_fails_on_zero_certificate_directory(tmp_path: Path):
    installer = tmp_path / "unsigned.exe"
    installer.write_bytes(release_gate._fake_pe(signed=False))
    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate, installer, trust_verifier=lambda _p: (0, "ok"), payload_extractor=_empty_extractor
    )
    assert _states(gate)["authenticode.installer"] == "FAIL"
    assert "offset=0, size=0" in _detail(gate, "authenticode.installer")


def test_authenticode_trust_failure_on_installer_turns_red(tmp_path: Path):
    installer = tmp_path / "signed.exe"
    installer.write_bytes(release_gate._fake_pe(signed=True))
    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate,
        installer,
        trust_verifier=lambda _p: (1, "chain invalid"),
        payload_extractor=_empty_extractor,
    )
    assert gate.failed[0].name == "authenticode.installer"
    assert "chain invalid" in gate.failed[0].detail


# ---------------------------------------------------------------------------
# 包内三个随包程序：必须逐个从安装包内部提取并验签
# ---------------------------------------------------------------------------


def test_payloads_are_extracted_from_installer_and_verified(tmp_path: Path, restore_repo):
    root = tmp_path / "healthy"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"

    seen: list[Path] = []

    def verifier(path: Path):
        seen.append(Path(path))
        return 0, "fake trust ok"

    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate, installer, trust_verifier=verifier, payload_extractor=_fixture_extractor
    )
    assert _states(gate)["authenticode.payloads"] == "PASS", gate.report()
    # 安装器本体 + 三个包内文件，一个都不能少。
    assert {path.name for path in seen} == {
        "QIO_9.9.9_x64-setup.exe",
        "qio.exe",
        "qio-backend.exe",
        "qio-uninstall-helper.exe",
    }


def test_missing_payload_inside_installer_fails_even_if_build_tree_has_it(
    tmp_path: Path, restore_repo
):
    root = tmp_path / "missing-helper"
    dist = release_gate.build_fixture(root, missing_payloads=("qio-uninstall-helper.exe",))
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"

    # 构建目录里恰好有一份已签名的同名文件 —— 旧的检查就是被它骗过的。
    source_helper = release_gate.RESOURCES / "qio-uninstall-helper.exe"
    assert source_helper.exists()
    assert rs.pe_security_directory(source_helper)["signed"] is True

    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate, installer, trust_verifier=lambda _p: (0, "ok"), payload_extractor=_fixture_extractor
    )
    assert _states(gate)["authenticode.payloads"] == "FAIL"
    assert "qio-uninstall-helper.exe" in _detail(gate, "authenticode.payloads")


def test_only_sidecar_inside_installer_does_not_pass(tmp_path: Path, restore_repo):
    """#11 原复现：包内只剩 sidecar 时，基线仍然给 authenticode.payloads PASS。"""
    root = tmp_path / "only-sidecar"
    dist = release_gate.build_fixture(
        root, missing_payloads=("qio.exe", "qio-uninstall-helper.exe")
    )
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"

    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate, installer, trust_verifier=lambda _p: (0, "ok"), payload_extractor=_fixture_extractor
    )
    states = _states(gate)
    assert states["authenticode.payloads"] == "FAIL"
    detail = _detail(gate, "authenticode.payloads")
    assert "qio.exe" in detail
    assert "qio-uninstall-helper.exe" in detail
    assert "qio-backend.exe" not in detail  # sidecar 在包里，不该被算作缺失


def test_any_payload_trust_failure_turns_red(tmp_path: Path, restore_repo):
    root = tmp_path / "trust-fail"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"

    def verifier(path: Path):
        # 只让包内的卸载助手信任链失败（其余都通过）。
        if b"QIO-HELPER" in Path(path).read_bytes():
            return 1, "helper chain invalid"
        return 0, "ok"

    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate, installer, trust_verifier=verifier, payload_extractor=_fixture_extractor
    )
    assert _states(gate)["authenticode.payloads"] == "FAIL"
    assert "qio-uninstall-helper.exe" in _detail(gate, "authenticode.payloads")
    assert "helper chain invalid" in _detail(gate, "authenticode.payloads")


def test_build_tree_signed_but_packaged_copy_unsigned_fails(tmp_path: Path, restore_repo):
    """构建目录里的 qio.exe 已签名，但安装包里那份没签 —— 必须红。"""
    root = tmp_path / "packaged-unsigned"
    dist = release_gate.build_fixture(root, payload_unsigned="qio.exe")
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"

    source_main = release_gate.RELEASE_DIR / "qio.exe"
    assert rs.pe_security_directory(source_main)["signed"] is True

    gate = release_gate.Gate()
    release_gate.check_authenticode(
        gate, installer, trust_verifier=lambda _p: (0, "ok"), payload_extractor=_fixture_extractor
    )
    assert _states(gate)["authenticode.payloads"] == "FAIL"
    assert "qio.exe" in _detail(gate, "authenticode.payloads")
    assert "没有 Authenticode 签名" in _detail(gate, "authenticode.payloads")


def test_complete_signed_artifact_passes_formal(tmp_path: Path, restore_repo):
    root = tmp_path / "formal-green"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"

    gate = release_gate.Gate()
    release_gate.run_checks(
        gate,
        dist,
        installer,
        _conf(root),
        with_repo_identity=False,
        trust_verifier=lambda _p: (0, "fake trust ok"),
        formal=True,
        payload_extractor=_fixture_extractor,
    )
    assert gate.failed == [], gate.report()
    assert _states(gate)["authenticode.payloads"] == "PASS"


# ---------------------------------------------------------------------------
# 正式模式：能力不足也必须 FAIL；诊断模式可以 SKIP（但绝不冒充 PASS）
# ---------------------------------------------------------------------------


def test_missing_signtool_formal_fails_diagnostic_skips(
    tmp_path: Path, restore_repo, monkeypatch
):
    root = tmp_path / "no-signtool"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"
    monkeypatch.setattr(release_gate, "_gate_signtool", lambda: None)

    diagnostic = release_gate.Gate()
    release_gate.check_authenticode(
        diagnostic, installer, payload_extractor=_fixture_extractor
    )
    assert _states(diagnostic)["authenticode.installer"] == "SKIP"
    assert _states(diagnostic)["authenticode.payloads"] == "SKIP"

    formal = release_gate.Gate()
    release_gate.check_authenticode(
        formal, installer, payload_extractor=_fixture_extractor, formal=True
    )
    assert _states(formal)["authenticode.installer"] == "FAIL"
    assert _states(formal)["authenticode.payloads"] == "FAIL"
    assert "正式模式" in _detail(formal, "authenticode.installer")
    assert "正式模式" in _detail(formal, "authenticode.payloads")
    assert formal.failed


def test_missing_extractor_formal_fails_diagnostic_skips(
    tmp_path: Path, restore_repo, monkeypatch
):
    """没有 7-Zip 时不得拿构建目录里的同名文件充数：诊断 SKIP，正式 FAIL。"""
    root = tmp_path / "no-7zip"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"
    monkeypatch.setattr(release_gate, "find_7zip", lambda env=None: None)

    # 构建目录里的三个文件都在、也都"签名"了 —— 这不是证据。
    assert (release_gate.RELEASE_DIR / "qio.exe").exists()

    diagnostic = release_gate.Gate()
    release_gate.check_authenticode(
        diagnostic, installer, trust_verifier=lambda _p: (0, "ok")
    )
    assert _states(diagnostic)["authenticode.installer"] == "PASS"
    assert _states(diagnostic)["authenticode.payloads"] == "SKIP"
    assert "7-Zip" in _detail(diagnostic, "authenticode.payloads")

    formal = release_gate.Gate()
    release_gate.check_authenticode(
        formal, installer, trust_verifier=lambda _p: (0, "ok"), formal=True
    )
    assert _states(formal)["authenticode.payloads"] == "FAIL"
    assert "7-Zip" in _detail(formal, "authenticode.payloads")
    assert "构建目录" in _detail(formal, "authenticode.payloads")


def test_extract_payloads_invokes_7zip_and_collects_required_files(tmp_path: Path):
    installer = tmp_path / "candidate.exe"
    installer.write_bytes(b"MZ fake installer")
    dest = tmp_path / "unpacked"
    calls: list[list[str]] = []

    def runner(cmd: list[str]):
        calls.append(list(cmd))
        out = Path(next(part[2:] for part in cmd if part.startswith("-o")))
        out.mkdir(parents=True, exist_ok=True)
        (out / "app").mkdir(exist_ok=True)
        (out / "app" / "qio.exe").write_bytes(release_gate._fake_pe(signed=True))
        (out / "qio-backend.exe").write_bytes(release_gate._fake_pe(signed=True))
        (out / "resources").mkdir(exist_ok=True)
        (out / "resources" / "qio-uninstall-helper.exe").write_bytes(
            release_gate._fake_pe(signed=True)
        )

        class Proc:
            returncode = 0
            stdout = "Everything is Ok"
            stderr = ""

        return Proc()

    extracted = release_gate.extract_payloads_from_installer(
        installer, dest, seven_zip="7z-test", runner=runner
    )
    assert calls == [["7z-test", "x", "-y", f"-o{dest}", str(installer)]]
    assert extracted.missing == []
    assert {name: [p.name for p in paths] for name, paths in extracted.files.items()} == {
        "qio.exe": ["qio.exe"],
        "qio-backend.exe": ["qio-backend.exe"],
        "qio-uninstall-helper.exe": ["qio-uninstall-helper.exe"],
    }


def test_extract_payloads_reports_missing_and_failure(tmp_path: Path):
    installer = tmp_path / "candidate.exe"
    installer.write_bytes(b"MZ fake installer")

    def runner_missing(cmd: list[str]):
        out = Path(next(part[2:] for part in cmd if part.startswith("-o")))
        out.mkdir(parents=True, exist_ok=True)
        (out / "qio.exe").write_bytes(b"x")

        class Proc:
            returncode = 0
            stdout = ""
            stderr = ""

        return Proc()

    extracted = release_gate.extract_payloads_from_installer(
        installer, tmp_path / "one", seven_zip="7z-test", runner=runner_missing
    )
    assert set(extracted.missing) == {"qio-backend.exe", "qio-uninstall-helper.exe"}

    def runner_fail(cmd: list[str]):
        class Proc:
            returncode = 2
            stdout = "ERROR: Can not open the file as archive"
            stderr = ""

        return Proc()

    with pytest.raises(release_gate.PayloadExtractionError) as excinfo:
        release_gate.extract_payloads_from_installer(
            installer, tmp_path / "two", seven_zip="7z-test", runner=runner_fail
        )
    message = str(excinfo.value)
    assert "7-Zip" in message
    assert "candidate.exe" in message
    assert "Can not open the file as archive" in message
    assert excinfo.value.capability_missing is False


def test_qio_7z_pointing_to_missing_tool_is_explicit(monkeypatch):
    monkeypatch.setenv("QIO_7Z", str(Path("does-not-exist") / "7z.exe"))
    with pytest.raises(release_gate.PayloadExtractionError) as excinfo:
        release_gate.find_7zip()
    assert "QIO_7Z" in str(excinfo.value)
    assert excinfo.value.capability_missing is False


# ---------------------------------------------------------------------------
# CLI：正式模式与合成夹具互斥
# ---------------------------------------------------------------------------


def test_formal_and_synthetic_fixture_are_mutually_exclusive():
    proc = subprocess.run(
        [sys.executable, str(GATE), "--formal", "--synthetic-fixture"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
        timeout=120,
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "not allowed with argument" in (proc.stdout + proc.stderr) or "互斥" in (
        proc.stdout + proc.stderr
    )


def test_synthetic_fixture_cli_keeps_healthy_fixture_green(tmp_path: Path):
    root = tmp_path / "cli-synthetic"
    dist = release_gate.build_fixture(root)
    proc = subprocess.run(
        [
            sys.executable,
            str(GATE),
            "--repo",
            str(root),
            "--dist",
            str(dist),
            "--installer",
            str(dist / "QIO_9.9.9_x64-setup.exe"),
            "--synthetic-fixture",
            "--no-history",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    line = next(
        item for item in proc.stdout.splitlines() if item.startswith("authenticode.payloads")
    )
    assert "PASS" in line


# ---------------------------------------------------------------------------
# 既有签名/清单检查（保持原语义）
# ---------------------------------------------------------------------------


def test_updater_signature_must_cover_final_bytes(tmp_path: Path, restore_repo):
    healthy_root = tmp_path / "healthy"
    dist = release_gate.build_fixture(healthy_root)
    release_gate.set_repo(healthy_root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"
    conf = _conf(healthy_root)

    gate = release_gate.Gate()
    release_gate.check_updater_signature_verified(gate, dist, installer, conf)
    states = {r.name: r.state for r in gate.results}
    assert states["installer.sig.verified"] == "PASS"
    assert states["latest.json.signature.verified"] == "PASS"

    stale_root = tmp_path / "stale"
    stale_dist = release_gate.build_fixture(stale_root, stale_sig=True)
    release_gate.set_repo(stale_root)
    stale_installer = stale_dist / "QIO_9.9.9_x64-setup.exe"
    gate = release_gate.Gate()
    release_gate.check_updater_signature_verified(gate, stale_dist, stale_installer, _conf(stale_root))
    states = {r.name: r.state for r in gate.results}
    assert states["installer.sig.verified"] == "FAIL"
    assert states["latest.json.signature.verified"] == "FAIL"


def test_manifest_updater_signature_hash_mismatch_fails(tmp_path: Path, restore_repo):
    root = tmp_path / "manifest"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"
    manifest_path = dist / (installer.name + ".build.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["updater_signature_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    gate = release_gate.Gate()
    release_gate.check_build_manifest(
        gate, installer, release_gate.sha256_of(installer), _conf(root)
    )
    assert gate.failed[0].name == "build.manifest"
    assert "updater_signature_sha256" in gate.failed[0].detail or ".sig sha256" in gate.failed[0].detail


def test_unsigned_test_artifact_is_distinguishable(tmp_path: Path, restore_repo):
    root = tmp_path / "unsigned"
    dist = release_gate.build_fixture(root, unsigned=True)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup-UNSIGNED-TEST.exe"
    gate = release_gate.Gate()
    release_gate.run_checks(
        gate,
        dist,
        installer,
        _conf(root),
        with_repo_identity=False,
        trust_verifier=lambda _p: (0, "unused for unsigned"),
        payload_extractor=_fixture_extractor,
    )
    states = {r.name: r.state for r in gate.results}
    assert states["authenticode.installer"] == "FAIL"
    assert states["authenticode.payloads"] == "FAIL"
    assert states["installer.sig"] == "FAIL"
    assert states["latest.json"] == "FAIL"
    assert states["updater.artifacts"] == "WARN"


def test_formal_cli_is_nonzero_where_diagnostic_skips(
    tmp_path: Path, restore_repo, monkeypatch
):
    """正式模式的 CLI 退出码：同样是"本机没工具"，诊断 0、正式 1。"""
    root = tmp_path / "cli-formal"
    dist = release_gate.build_fixture(root)
    release_gate.set_repo(root)
    installer = dist / "QIO_9.9.9_x64-setup.exe"
    monkeypatch.setattr(release_gate, "_gate_signtool", lambda: None)
    monkeypatch.setattr(release_gate, "find_7zip", lambda env=None: None)

    base = [
        "release_gate.py",
        "--repo",
        str(root),
        "--dist",
        str(dist),
        "--installer",
        str(installer),
    ]
    monkeypatch.setattr(sys, "argv", base + ["--no-history"])
    assert release_gate.main() == 0

    monkeypatch.setattr(sys, "argv", base + ["--formal", "--no-history"])
    assert release_gate.main() == 1


def test_gate_selftest_passes(capsys):
    assert release_gate._selftest() == 0
    output = capsys.readouterr().out
    assert "安装器签后又被改" in output
    assert "[PASS]" in output
