"""release_gate.check_update_manifest：增量清单必须与本次发布同版本、可验签、条目完整。

背景：0.3.6 的发布链把这份清单的生成/签名/上传都放在闸门之后，产物不一致只能
在发布完成后才发现。这条用例锁住「它在闸门里会被判红」的每一个具体原因。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import minisign_verify as mv  # noqa: E402
import release_gate as rg  # noqa: E402

VERSION = "9.9.9"


def _conf(pubkey: str) -> dict:
    return {"version": VERSION, "plugins": {"updater": {"pubkey": pubkey}}}


def _manifest(version: str = VERSION, **overrides) -> dict:
    payload = {
        "schema": 2,
        "version": version,
        "min_from": "",
        "notes_url": "https://example.invalid/notes",
        "files": [
            {
                "path": "qio.exe",
                "size": 10,
                "sha256": "a" * 64,
                "urls": ["https://example.invalid/qio.exe"],
            }
        ],
    }
    payload.update(overrides)
    return payload


def _write(dist: Path, manifest: dict, keypair: dict | None, *, sign: bool = True) -> None:
    updates = dist / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    (updates / "qio-update.json").write_bytes(data)
    if sign and keypair is not None:
        (updates / "qio-update.json.sig").write_text(
            mv.sign_bytes_for_tests(keypair, data), encoding="utf-8"
        )


@pytest.fixture()
def keypair() -> dict:
    return mv.generate_test_keypair()


def _state(gate: rg.Gate) -> str:
    assert len(gate.results) == 1
    return gate.results[0].state


def test_accepts_manifest_signed_with_embedded_key(tmp_path: Path, keypair: dict) -> None:
    _write(tmp_path, _manifest(), keypair)
    gate = rg.Gate()

    rg.check_update_manifest(gate, tmp_path, _conf(keypair["public_key"]))

    assert _state(gate) == rg.PASS
    assert "9.9.9" in gate.results[0].detail


def test_missing_manifest_is_warn_when_incremental_skipped(tmp_path: Path, keypair: dict) -> None:
    """应急只发整包：没有 v2 清单是**有意为之**，记 WARN，不判失败。"""
    gate = rg.Gate()

    rg.check_update_manifest(gate, tmp_path, _conf(keypair["public_key"]), required=False)

    assert _state(gate) == rg.WARN


def test_rejects_version_mismatch(tmp_path: Path, keypair: dict) -> None:
    _write(tmp_path, _manifest(version="9.9.8"), keypair)
    gate = rg.Gate()

    rg.check_update_manifest(gate, tmp_path, _conf(keypair["public_key"]))

    assert _state(gate) == rg.FAIL
    assert "清单版本" in gate.results[0].detail


def test_rejects_missing_signature(tmp_path: Path, keypair: dict) -> None:
    _write(tmp_path, _manifest(), keypair, sign=False)
    gate = rg.Gate()

    rg.check_update_manifest(gate, tmp_path, _conf(keypair["public_key"]))

    assert _state(gate) == rg.FAIL
    assert "qio-update.json.sig" in gate.results[0].detail


def test_rejects_tampered_manifest(tmp_path: Path, keypair: dict) -> None:
    _write(tmp_path, _manifest(), keypair)
    # 签名之后改内容：客户端会拒绝，闸门必须比客户端更早发现
    path = tmp_path / "updates" / "qio-update.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["files"][0]["sha256"] = "b" * 64
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    gate = rg.Gate()

    rg.check_update_manifest(gate, tmp_path, _conf(keypair["public_key"]))

    assert _state(gate) == rg.FAIL
    assert "签名" in gate.results[0].detail


def test_rejects_entries_without_urls_or_hash(tmp_path: Path, keypair: dict) -> None:
    manifest = _manifest()
    manifest["files"][0]["urls"] = []
    manifest["files"][0]["sha256"] = "not-a-hash"
    _write(tmp_path, manifest, keypair)
    gate = rg.Gate()

    rg.check_update_manifest(gate, tmp_path, _conf(keypair["public_key"]))

    assert _state(gate) == rg.FAIL
    assert "缺下载地址或哈希" in gate.results[0].detail
