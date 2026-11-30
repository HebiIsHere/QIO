"""签名编排的定向测试：假的 signtool / 假 updater signer，验证顺序与最终哈希。"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
from pathlib import Path

import pytest

import minisign_verify as mv
import release_signing as rs


# ---------------------------------------------------------------------------
# 合成 PE（只够解析证书目录 + 让流程能改字节；不是可执行的安装包）
# ---------------------------------------------------------------------------


def _align(value: int, alignment: int = 8) -> int:
    return (value + alignment - 1) // alignment * alignment


def make_pe(*, signed: bool = False, payload: bytes = b"") -> bytes:
    e_lfanew = 0x80
    opt_size = 0xF0
    header = bytearray(e_lfanew + 4 + 20 + opt_size)
    header[0:2] = b"MZ"
    struct.pack_into("<I", header, 0x3C, e_lfanew)
    header[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"
    coff = e_lfanew + 4
    struct.pack_into("<H", header, coff, 0x8664)
    struct.pack_into("<H", header, coff + 16, opt_size)
    opt = coff + 20
    struct.pack_into("<H", header, opt, 0x20B)
    struct.pack_into("<I", header, opt + 108, 16)
    body = bytearray(bytes(header) + payload)
    if signed:
        cert_offset = _align(len(body))
        cert = b"QIO-FAKE-AUTHENTICODE-CERT"
        blob = struct.pack("<IHH", 8 + len(cert), 0x0200, 0x0002) + cert
        body += b"\x00" * (cert_offset - len(body)) + blob
        # security dir = optional header + 112 + 4*8
        struct.pack_into("<II", body, opt + 112 + 4 * 8, cert_offset, len(blob))
    return bytes(body)


def with_certificate(data: bytes) -> bytes:
    """模拟 Authenticode：在文件尾部追加证书表并改安全目录（字节会变）。"""
    data = bytearray(data)
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    opt = e_lfanew + 4 + 20
    sec = opt + 112 + 4 * 8
    struct.pack_into("<II", data, sec, 0, 0)
    cert_offset = _align(len(data))
    cert = b"QIO-FAKE-AUTHENTICODE-CERT-" + hashlib.sha256(bytes(data)).hexdigest().encode()
    blob = struct.pack("<IHH", 8 + len(cert), 0x0200, 0x0002) + cert
    out = bytearray(data) + b"\x00" * (cert_offset - len(data)) + blob
    struct.pack_into("<II", out, sec, cert_offset, len(blob))
    return bytes(out)


class FakeRunner:
    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, cwd=None, **_kwargs):
        self.calls.append(list(cmd))
        action = cmd[1]
        path = Path(cmd[-1])
        if action == "sign":
            before = path.read_bytes()
            path.write_bytes(with_certificate(before))
            return type("P", (), {"returncode": 0, "stdout": "Successfully signed", "stderr": ""})()
        if action == "verify":
            return type("P", (), {"returncode": 0, "stdout": "Successfully verified", "stderr": ""})()
        raise AssertionError(f"unexpected command: {cmd}")


def make_config(tmp_path: Path) -> rs.SigningConfig:
    fake = tmp_path / "fake-signtool.exe"
    fake.write_bytes(b"fake-signtool")
    return rs.SigningConfig(
        method="store",
        signtool=str(fake),
        cert_thumbprint="A" * 40,
    )


def env_for(config: rs.SigningConfig, **extra: str) -> dict:
    env = {
        rs.ENV_THUMBPRINT: config.cert_thumbprint or "",
        rs.ENV_SIGNTOOL: config.signtool,
    }
    env.update(extra)
    return env


def write_conf(repo: Path, keypair: dict) -> Path:
    conf_path = repo / "frontend" / "src-tauri" / "tauri.conf.json"
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    conf_path.write_text(
        json.dumps({"plugins": {"updater": {"pubkey": keypair["public_key"]}}}),
        encoding="utf-8",
    )
    return conf_path


# ---------------------------------------------------------------------------
# 配置解析
# ---------------------------------------------------------------------------


def test_load_config_missing_material_is_explicit():
    with pytest.raises(rs.SigningError) as info:
        rs.load_config({})
    message = str(info.value)
    assert rs.ENV_THUMBPRINT in message
    assert rs.ENV_PFX_PATH in message
    assert "UnsignedTestArtifact" in message


def test_pfx_password_never_appears_in_describe_or_plan(tmp_path: Path):
    pfx = tmp_path / "test.pfx"
    pfx.write_bytes(b"fake-pfx")
    secret = "S3cret-PFX-Pass!"
    env = {
        rs.ENV_PFX_PATH: str(pfx),
        rs.ENV_PFX_PASSWORD: secret,
        rs.ENV_SIGNTOOL: sys.executable,
    }
    config = rs.load_config(env)
    assert config.method == "pfx"
    assert secret in config.sign_args("x.exe")  # signtool 需要它，但只能在命令行参数里
    assert secret not in json.dumps(config.describe(), ensure_ascii=False)
    plan = rs.build_plan(tmp_path, "formal", env=env)
    assert secret not in json.dumps(plan, ensure_ascii=False)


def test_plan_formal_order_and_unsigned_forbidden(tmp_path: Path):
    config = make_config(tmp_path)
    plan = rs.build_plan(tmp_path, "formal", env=env_for(config))
    assert plan["order"] == [
        "build-model",
        "build-runtime",
        "build-sidecar",
        "sign-sidecar",
        "build-uninstall-helper",
        "sign-uninstall-helper",
        "tauri-build",
        "sign-installer",
        "regenerate-updater-signature",
        "write-latest-json",
        "write-sha256sums",
        "write-build-manifest",
    ]
    tauri = next(step for step in plan["steps"] if step["id"] == "tauri-build")
    assert tauri["sign_main_exe"]["mechanism"] == "bundle.windows.signCommand"

    unsigned = rs.build_plan(tmp_path, "unsigned-test", env={})
    assert unsigned["order"] == [
        "build-model",
        "build-runtime",
        "build-sidecar",
        "build-uninstall-helper",
        "tauri-build",
        "copy-unsigned-test-artifact",
        "write-sha256sums",
        "write-build-manifest",
    ]
    assert "sign-installer" not in unsigned["order"]
    assert unsigned["forbidden_in_mode"] == ["Authenticode", "updater .sig", "latest.json"]


# ---------------------------------------------------------------------------
# Authenticode
# ---------------------------------------------------------------------------


def test_sign_path_changes_bytes_and_verifies(tmp_path: Path):
    runner = FakeRunner()
    config = make_config(tmp_path)
    target = tmp_path / "qio-backend.exe"
    target.write_bytes(make_pe())
    before = rs.sha256_file(target)
    result = rs.sign_path(config, target, runner=runner, log=lambda _m: None)
    assert result["sha256_before"] == before
    assert result["sha256_after"] == rs.sha256_file(target)
    assert result["sha256_before"] != result["sha256_after"]
    assert rs.pe_security_directory(target)["signed"] is True
    assert [call[1] for call in runner.calls] == ["sign", "verify"]


def test_inspect_authenticode_reports_zero_certificate_directory(tmp_path: Path):
    target = tmp_path / "unsigned.exe"
    target.write_bytes(make_pe(signed=False))
    result = rs.inspect_authenticode(target, signtool=None)
    assert result["state"] == "FAIL"
    assert "offset=0, size=0" in result["detail"]


def test_inspect_authenticode_without_verifier_is_explicit_skip(tmp_path: Path):
    target = tmp_path / "signed.exe"
    target.write_bytes(make_pe(signed=True))
    result = rs.inspect_authenticode(target, signtool=None)
    assert result["state"] == "SKIP"
    assert "没有 signtool" in result["detail"]


def test_signing_order_payloads_then_pack_then_installer_then_updater_sig(tmp_path: Path):
    """端到端顺序：sidecar/helper/qio.exe 先签 -> NSIS -> 安装器签 -> 重建 .sig。"""
    keypair = mv.generate_test_keypair()
    repo = tmp_path / "repo"
    conf_path = write_conf(repo, keypair)
    config = make_config(tmp_path)
    installer = tmp_path / "QIO_9.9.9_x64-setup.exe"
    installer.write_bytes(make_pe(payload=b"NullsoftQIO9.9.9"))
    payloads = {
        "sidecar": tmp_path / "qio-backend.exe",
        "helper": tmp_path / "qio-uninstall-helper.exe",
        "main_exe": tmp_path / "qio.exe",
    }
    for path in payloads.values():
        path.write_bytes(make_pe())

    events: list[tuple[str, str]] = []
    fake = FakeRunner()

    def runner(cmd, cwd=None, **kwargs):
        events.append(("sign" if cmd[1] == "sign" else "verify", Path(cmd[-1]).name))
        return fake(cmd, cwd=cwd, **kwargs)

    for path in payloads.values():
        rs.sign_path(config, path, runner=runner, log=lambda _m: None)
    events.append(("nsis-pack", ""))  # NSIS 编译发生在 payload 签名之后

    def updater_signer(artifact: Path, sig_path: Path):
        events.append(("updater-sign", artifact.name))
        sig_path.write_text(mv.sign_bytes_for_tests(keypair, artifact.read_bytes()), encoding="utf-8")

    rs.finalize_release(
        installer=installer,
        dist=tmp_path / "dist",
        version="9.9.9",
        mode="formal",
        repo=repo,
        verify_artifacts=payloads,
        tauri_conf=conf_path,
        env=env_for(config),
        runner=runner,
        updater_signer=updater_signer,
        log=lambda _m: None,
    )

    sign_positions = [i for i, item in enumerate(events) if item[0] == "sign"]
    pack = events.index(("nsis-pack", ""))
    updater = next(i for i, item in enumerate(events) if item[0] == "updater-sign")
    installer_sign = sign_positions[-1]
    # 三个 payload 的签名都在 NSIS 之前；安装器签名在 NSIS 之后；.sig 在安装器签名之后
    assert len(sign_positions) == 4
    assert all(index < pack for index in sign_positions[:3])
    assert pack < installer_sign < updater
    # 安装器签名在最终字节上；updater 签名者看到的文件名是最终安装器
    assert events[updater] == ("updater-sign", installer.name)


# ---------------------------------------------------------------------------
# finalize：顺序 + 最终哈希
# ---------------------------------------------------------------------------


def test_finalize_formal_signs_installer_then_rebuilds_sig_over_final_bytes(tmp_path: Path):
    keypair = mv.generate_test_keypair()
    repo = tmp_path / "repo"
    conf_path = write_conf(repo, keypair)
    config = make_config(tmp_path)
    env = env_for(config)
    dist = tmp_path / "dist"
    installer = tmp_path / "QIO_9.9.9_x64-setup.exe"
    installer.write_bytes(make_pe(payload=b"Nullsoft" + "9.9.9".encode("utf-16-le") + b"QIO" + b"x" * 128))
    # Tauri 打包时可能已生成旧 .sig；finalize 必须删掉并在最终字节上重建，不能复用。
    installer.with_name(installer.name + ".sig").write_text("stale-sig-before-authenticode", encoding="utf-8")
    payloads = {
        "sidecar": tmp_path / "qio-backend.exe",
        "helper": tmp_path / "qio-uninstall-helper.exe",
        "main_exe": tmp_path / "qio.exe",
    }
    for path in payloads.values():
        path.write_bytes(make_pe(signed=True))

    runner = FakeRunner()
    events: list[tuple[str, str]] = []
    original_call = runner.__call__

    def recording_runner(cmd, cwd=None, **kwargs):
        events.append(("runner", cmd[1]))
        return original_call(cmd, cwd=cwd, **kwargs)

    def updater_signer(artifact: Path, sig_path: Path):
        data = artifact.read_bytes()
        events.append(("updater-sign", hashlib.sha256(data).hexdigest()))
        sig_path.write_text(mv.sign_bytes_for_tests(keypair, data), encoding="utf-8")

    report = rs.finalize_release(
        installer=installer,
        dist=dist,
        version="9.9.9",
        mode="formal",
        repo=repo,
        commit="a" * 40,
        sidecar=payloads["sidecar"],
        verify_artifacts=payloads,
        tauri_conf=conf_path,
        env=env,
        runner=recording_runner,
        updater_signer=updater_signer,
        now="2026-11-30T00:00:00Z",
        log=lambda _m: None,
    )

    final_path = dist / installer.name
    final_bytes = final_path.read_bytes()
    final_hash = hashlib.sha256(final_bytes).hexdigest()
    assert report["installer_sha256"] == final_hash
    assert report["installer_before_signing_sha256"] != final_hash

    # 顺序：三个 payload 先签，安装器随后签，最后才生成 updater .sig
    actions = [(kind, value) for kind, value in events]
    updater_index = next(i for i, item in enumerate(actions) if item[0] == "updater-sign")
    installer_sign_index = max(
        i for i, item in enumerate(actions)
        if item == ("runner", "sign")
    )
    assert installer_sign_index < updater_index
    assert actions[updater_index][1] == final_hash  # signer 看到的就是最终字节

    # 最终哈希对应签后字节：SIG 对最终文件验签通过；manifest/SHA 都是同一哈希
    sig_text = (dist / (installer.name + ".sig")).read_text(encoding="utf-8")
    info = mv.verify_file(keypair["public_key"], sig_text, final_path)
    assert info["key_id"] == keypair["key_id"].hex()
    latest = json.loads((dist / "latest.json").read_text(encoding="utf-8"))
    assert latest["version"] == "9.9.9"
    assert mv.verify_file(
        keypair["public_key"],
        latest["platforms"]["windows-x86_64"]["signature"],
        final_path,
    )["key_id"] == keypair["key_id"].hex()
    manifest = json.loads((dist / (installer.name + ".build.json")).read_text(encoding="utf-8"))
    assert manifest["installer_sha256"] == final_hash
    assert manifest["signing"] == "signed"
    assert manifest["updater_artifacts"] is True
    assert manifest["authenticode"]["installer"]["state"] == "PASS"
    assert manifest["updater_signature_sha256"] == rs.sha256_file(dist / (installer.name + ".sig"))
    sums = (dist / "SHA256SUMS.txt").read_text(encoding="utf-8")
    assert f"{installer.name}  {final_hash}" in sums
    # 顺序记录也写进 manifest，发布后仍可追溯
    assert manifest["signing_order"].index("sign-installer") < manifest["signing_order"].index(
        "regenerate-updater-signature"
    )


def test_finalize_rejects_signature_over_pre_signing_bytes(tmp_path: Path):
    keypair = mv.generate_test_keypair()
    repo = tmp_path / "repo"
    conf_path = write_conf(repo, keypair)
    config = make_config(tmp_path)
    installer = tmp_path / "QIO_9.9.9_x64-setup.exe"
    installer.write_bytes(make_pe(payload=b"Nullsoft" + b"QIO" + "9.9.9".encode("utf-16-le")))
    dist = tmp_path / "dist"

    def stale_signer(artifact: Path, sig_path: Path):
        # 故意签「签名前」的字节，模拟复用 Tauri 旧 .sig 的顺序错误
        sig_path.write_text(mv.sign_bytes_for_tests(keypair, artifact.read_bytes() + b"stale"), encoding="utf-8")

    with pytest.raises(rs.SigningError, match="不匹配|验签失败"):
        rs.finalize_release(
            installer=installer,
            dist=dist,
            version="9.9.9",
            mode="formal",
            repo=repo,
            tauri_conf=conf_path,
            env=env_for(config),
            runner=FakeRunner(),
            updater_signer=stale_signer,
            log=lambda _m: None,
        )


def test_finalize_formal_missing_updater_key_fails_explicitly(tmp_path: Path):
    keypair = mv.generate_test_keypair()
    repo = tmp_path / "repo"
    conf_path = write_conf(repo, keypair)
    config = make_config(tmp_path)
    installer = tmp_path / "QIO_9.9.9_x64-setup.exe"
    installer.write_bytes(make_pe())
    with pytest.raises(rs.SigningError) as info:
        rs.finalize_release(
            installer=installer,
            dist=tmp_path / "dist",
            version="9.9.9",
            mode="formal",
            repo=repo,
            tauri_conf=conf_path,
            env=env_for(config),
            runner=FakeRunner(),
            log=lambda _m: None,
        )
    assert rs.ENV_UPDATER_KEY_PATH in str(info.value)


def test_finalize_unsigned_test_has_no_sig_or_latest(tmp_path: Path):
    installer = tmp_path / "QIO_9.9.9_x64-setup.exe"
    installer.write_bytes(make_pe())
    dist = tmp_path / "dist"
    report = rs.finalize_release(
        installer=installer,
        dist=dist,
        version="9.9.9",
        mode="unsigned-test",
        repo=tmp_path,
        log=lambda _m: None,
        now="2026-11-30T00:00:00Z",
    )
    final = Path(report["installer"])
    assert final.name == "QIO_9.9.9_x64-setup-UNSIGNED-TEST.exe"
    assert not (dist / "latest.json").exists()
    assert not (dist / (final.name + ".sig")).exists()
    manifest = json.loads((dist / (final.name + ".build.json")).read_text(encoding="utf-8"))
    assert manifest["signing"] == "unsigned-test"
    assert manifest["updater_artifacts"] is False
    assert manifest["config_overrides"] == {"bundle": {"createUpdaterArtifacts": False}}
    assert "sign-installer" not in manifest["signing_order"]
