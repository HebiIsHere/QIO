"""minisign / Ed25519 验签的定向测试（不联网、无真实密钥）。"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

import pytest

import minisign_verify as mv


# RFC 8032 §7.1 测试向量（证明 Ed25519 数学本身正确，而不是只跟自己一致）
RFC8032_VECTORS = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


@pytest.mark.parametrize("seed_hex,pub_hex,msg_hex,sig_hex", RFC8032_VECTORS)
def test_ed25519_rfc8032_vectors(seed_hex, pub_hex, msg_hex, sig_hex):
    seed = bytes.fromhex(seed_hex)
    public = bytes.fromhex(pub_hex)
    message = bytes.fromhex(msg_hex)
    signature = bytes.fromhex(sig_hex)
    assert mv.ed25519_public_key(seed) == public
    assert mv.ed25519_verify(public, message, signature) is True
    assert mv._ed25519_sign(seed, message) == signature
    # 改一个字节就必须失败
    assert mv.ed25519_verify(public, message + b"x", signature) is False


def test_minisign_prehashed_roundtrip(tmp_path: Path):
    keypair = mv.generate_test_keypair()
    artifact = tmp_path / "QIO_9.9.9_x64-setup.exe"
    artifact.write_bytes(b"MZ" + b"fake-installer" * 1024)
    signature = mv.sign_bytes_for_tests(keypair, artifact.read_bytes())

    info = mv.verify_file(keypair["public_key"], signature, artifact)
    assert info["alg"] == "ED"
    assert info["prehashed"] is True
    assert info["key_id"] == keypair["key_id"].hex()

    # 覆盖最终字节后，旧签名必须失败（这就是 #11 的签名顺序事故）
    artifact.write_bytes(artifact.read_bytes() + b"post-sign-byte")
    with pytest.raises(mv.MinisignError, match="验签失败"):
        mv.verify_file(keypair["public_key"], signature, artifact)


def test_minisign_rejects_wrong_key_id(tmp_path: Path):
    keypair = mv.generate_test_keypair()
    other = mv.generate_test_keypair(seed=bytes([7] * 32), key_id=b"\x09" * 8)
    artifact = tmp_path / "artifact.bin"
    artifact.write_bytes(b"payload")
    signature = mv.sign_bytes_for_tests(keypair, artifact.read_bytes())
    with pytest.raises(mv.MinisignError, match="key id"):
        mv.verify_file(other["public_key"], signature, artifact)


def test_minisign_accepts_legacy_algorithm(tmp_path: Path):
    keypair = mv.generate_test_keypair()
    artifact = tmp_path / "artifact.bin"
    artifact.write_bytes(b"legacy payload")
    signature = mv.sign_bytes_for_tests(keypair, artifact.read_bytes(), prehashed=False)
    info = mv.verify_file(keypair["public_key"], signature, artifact)
    assert info["alg"] == "Ed"
    assert info["prehashed"] is False


def test_minisign_rejects_garbage():
    with pytest.raises(mv.MinisignError):
        mv.parse_public_key("not-base64!!")
    keypair = mv.generate_test_keypair()
    with pytest.raises(mv.MinisignError):
        mv.verify_bytes(keypair["public_key"], "garbage", b"data")


def test_public_key_parser_matches_embedded_key_format():
    # 只核对结构：不把生产公钥写死在测试里，避免它一换就 unittest 红。
    blob = b"Ed" + b"\x01\x02\x03\x04\x05\x06\x07\x08" + bytes(range(32))
    inner = "untrusted comment: minisign public key: 0102030405060708\n" + base64.b64encode(blob).decode() + "\n"
    outer = base64.b64encode(inner.encode()).decode()
    key_id, _raw_id, public = mv.parse_public_key(outer)
    assert key_id == "0102030405060708"
    assert public == bytes(range(32))
