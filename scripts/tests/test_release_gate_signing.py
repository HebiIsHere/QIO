"""发布闸门的签名检查：合成 PE + 真实 Ed25519 测试签名 + 假信任验证器。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import release_gate
import release_signing as rs


def _conf(root: Path) -> dict:
    return json.loads(
        (root / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )


@pytest.fixture()
def restore_repo():
    original = release_gate.REPO
    try:
        yield
    finally:
        release_gate.set_repo(original)


def test_authenticode_check_fails_on_zero_certificate_directory(tmp_path: Path):
    installer = tmp_path / "unsigned.exe"
    installer.write_bytes(release_gate._fake_pe(signed=False))
    gate = release_gate.Gate()
    release_gate.check_authenticode(gate, installer, trust_verifier=lambda _p: (0, "ok"))
    states = {r.name: r.state for r in gate.results}
    assert states["authenticode.installer"] == "FAIL"
    assert "offset=0, size=0" in next(r.detail for r in gate.results if r.name == "authenticode.installer")


def test_authenticode_check_passes_structure_and_uses_trust_verifier(tmp_path: Path):
    installer = tmp_path / "signed.exe"
    installer.write_bytes(release_gate._fake_pe(signed=True))
    called: list[Path] = []

    def verifier(path: Path):
        called.append(path)
        return 0, "fake trust ok"

    gate = release_gate.Gate()
    release_gate.check_authenticode(gate, installer, trust_verifier=verifier)
    states = {r.name: r.state for r in gate.results}
    assert states["authenticode.installer"] == "PASS"
    assert called == [installer]


def test_authenticode_trust_failure_turns_red(tmp_path: Path):
    installer = tmp_path / "signed.exe"
    installer.write_bytes(release_gate._fake_pe(signed=True))
    gate = release_gate.Gate()
    release_gate.check_authenticode(gate, installer, trust_verifier=lambda _p: (1, "chain invalid"))
    assert gate.failed[0].name == "authenticode.installer"
    assert "chain invalid" in gate.failed[0].detail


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
    )
    states = {r.name: r.state for r in gate.results}
    assert states["authenticode.installer"] == "FAIL"
    assert states["authenticode.payloads"] == "FAIL"
    assert states["installer.sig"] == "FAIL"
    assert states["latest.json"] == "FAIL"
    assert states["updater.artifacts"] == "WARN"


def test_gate_selftest_passes(capsys):
    assert release_gate._selftest() == 0
    output = capsys.readouterr().out
    assert "安装器签后又被改" in output
    assert "[PASS]" in output
