"""Minisign (Ed25519) 验签：只依赖标准库。

为什么需要它
------------
发布闸门原先只核对 .sig 的**结构**与 key id（见 release_gate.py 的历史说明），
因为当时环境里没有 cryptography。但只做结构核对发现不了本轮 #11 的关键顺序错误：
安装器在 NSIS 编译完成后又被 Authenticode 签名，字节变了，而 updater .sig 还是
签名前生成的 —— 结构仍然合法、key id 仍然一致，客户端却会拒绝更新。

这里实现 minisign 的主签名校验（Ed25519），用途只有一个：核对「这份 .sig 确实
签的是这份最终字节」。它不替代 Tauri/minisign 官方实现做密钥管理，也不处理
trusted comment 的全局签名（见 verify() 的说明）。

格式（与 Tauri updater / release_gate 现有口径一致）：
  * 公钥 / 签名都是**两层** base64：外层解出 minisign 文本，文本里的第一行
    payload base64 再解出 42 字节公钥或 74 字节签名；
  * 公钥 blob = b"Ed" + 8 字节 key id + 32 字节 Ed25519 公钥；
  * 签名 blob = alg(2 字节) + 8 字节 key id + 64 字节 Ed25519 签名；
  * alg == b"ED"：先对文件做 BLAKE2b-512，再对 64 字节摘要做 Ed25519
    （Tauri 使用的 prehashed 模式）；
  * alg == b"Ed"：legacy 模式，直接把文件内容作为 Ed25519 消息。

诚实边界：minisign 的 trusted comment / 全局签名（第 3、4 行）这里不验证。
Tauri updater 只用主签名校验安装包，主签名已验证即可覆盖「.sig 对应最终字节」。
"""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

# Ed25519 参数（RFC 8032）
_Q = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)


class MinisignError(ValueError):
    """minisign 载荷不合法或验签失败。"""


# ---------------------------------------------------------------------------
# Ed25519（纯 Python；只做验签，以及供测试构造真实签名的 sign）
# ---------------------------------------------------------------------------


def _inv(x: int) -> int:
    return pow(x, _Q - 2, _Q)


def _recover_x(y: int, sign: int) -> int:
    if y >= _Q:
        raise MinisignError("公钥 y 坐标不是规范编码")
    xx = (y * y - 1) * _inv(_D * y * y + 1) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = x * _I % _Q
    if (x * x - xx) % _Q != 0:
        raise MinisignError("公钥不在 Ed25519 曲线上")
    if x & 1 != sign:
        x = _Q - x
    return x


def _base_point() -> tuple[int, int, int, int]:
    by = 4 * _inv(5) % _Q
    bx = _recover_x(by, 0)
    return (bx % _Q, by % _Q, 1, bx * by % _Q)


_B = _base_point()


def _add(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _Q
    b = (y1 + x1) * (y2 + x2) % _Q
    c = t1 * 2 * _D % _Q * t2 % _Q
    dd = z1 * 2 * z2 % _Q
    e = (b - a) % _Q
    f = (dd - c) % _Q
    g = (dd + c) % _Q
    h = (b + a) % _Q
    return (e * f % _Q, g * h % _Q, f * g % _Q, e * h % _Q)


def _mul(point: tuple[int, int, int, int], scalar: int) -> tuple[int, int, int, int]:
    result = (0, 1, 1, 0)
    addend = point
    while scalar:
        if scalar & 1:
            result = _add(result, addend)
        addend = _add(addend, addend)
        scalar >>= 1
    return result


def _encode_point(point: tuple[int, int, int, int]) -> bytes:
    x, y, z, _t = point
    zinv = _inv(z)
    x = x * zinv % _Q
    y = y * zinv % _Q
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode_point(data: bytes) -> tuple[int, int, int, int]:
    if len(data) != 32:
        raise MinisignError(f"Ed25519 点长度异常：{len(data)}（应为 32）")
    raw = int.from_bytes(data, "little")
    sign = raw >> 255
    y = raw & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return (x, y, 1, x * y % _Q)


def _points_equal(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> bool:
    x1, y1, z1, _ = p
    x2, y2, z2, _ = q
    return (x1 * z2 - x2 * z1) % _Q == 0 and (y1 * z2 - y2 * z1) % _Q == 0


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """RFC 8032 Ed25519 验签；只返回 bool（调用方负责给出可读原因）。"""
    if len(public_key) != 32:
        raise MinisignError(f"Ed25519 公钥长度异常：{len(public_key)}（应为 32）")
    if len(signature) != 64:
        raise MinisignError(f"Ed25519 签名长度异常：{len(signature)}（应为 64）")
    try:
        a = _decode_point(public_key)
        r = _decode_point(signature[:32])
    except MinisignError:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _L
    return _points_equal(_mul(_B, s), _add(r, _mul(a, h)))


def _ed25519_sign(seed: bytes, message: bytes) -> bytes:
    """测试辅助：从 32 字节 seed 生成签名（生产路径只验签）。"""
    if len(seed) != 32:
        raise MinisignError("Ed25519 seed 必须是 32 字节")
    digest = hashlib.sha512(seed).digest()
    a = int.from_bytes(digest[:32], "little")
    a &= ~7
    a &= ~(1 << 255)
    a |= 1 << 254
    public = _encode_point(_mul(_B, a))
    prefix = digest[32:]
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_enc = _encode_point(_mul(_B, r))
    k = int.from_bytes(hashlib.sha512(r_enc + public + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_enc + s.to_bytes(32, "little")


def ed25519_public_key(seed: bytes) -> bytes:
    """测试辅助：从 seed 推导 32 字节公钥。"""
    if len(seed) != 32:
        raise MinisignError("Ed25519 seed 必须是 32 字节")
    digest = hashlib.sha512(seed).digest()
    a = int.from_bytes(digest[:32], "little")
    a &= ~7
    a &= ~(1 << 255)
    a |= 1 << 254
    return _encode_point(_mul(_B, a))


# ---------------------------------------------------------------------------
# minisign 容器解析
# ---------------------------------------------------------------------------


def _minisign_text(text: str) -> str:
    """把 .sig / 公钥还原成 minisign 文本。

    既接受 minisign 文本本身，也接受 Tauri 使用的「整段文本再 base64」外层。
    """
    raw = (text or "").strip()
    if not raw:
        raise MinisignError("空载荷")
    if raw.startswith("untrusted comment") or "\n" in raw:
        return raw
    try:
        decoded = base64.b64decode(raw.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise MinisignError(f"base64 解码失败：{exc}") from exc
    try:
        as_text = decoded.decode("utf-8")
    except UnicodeDecodeError:
        # 也可能是「裸 blob 的 base64」：交给调用方按长度识别
        if len(decoded) in (42, 74):
            return "payload\n" + raw + "\n"
        raise MinisignError("base64 解出的内容既不是 minisign 文本，也不是 42/74 字节载荷")
    if as_text.startswith("untrusted comment") or "\n" in as_text:
        return as_text
    if len(decoded) in (42, 74):
        return "payload\n" + raw + "\n"
    raise MinisignError("minisign 文本缺少 untrusted comment / 载荷行")


def _first_payload(text: str, expected_len: int) -> bytes:
    body = _minisign_text(text)
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith(("untrusted comment", "trusted comment")):
            continue
        try:
            blob = base64.b64decode(line.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError):
            continue
        if len(blob) == expected_len:
            return blob
    raise MinisignError(f"没有找到长度为 {expected_len} 的 base64 载荷")


def parse_public_key(public_key_b64: str) -> tuple[str, bytes, bytes]:
    """返回 (key_id_hex, key_id_bytes, ed25519_pubkey)。"""
    blob = _first_payload(public_key_b64, 42)
    alg = blob[:2].decode("ascii", errors="replace")
    if alg not in ("Ed", "ED"):
        raise MinisignError(f"公钥算法不是 Ed（实际 {alg!r}）")
    return blob[2:10].hex(), blob[2:10], blob[10:42]


def parse_signature(signature_text: str) -> tuple[str, str, bytes, bytes]:
    """返回 (alg, key_id_hex, key_id_bytes, ed25519_signature)。"""
    blob = _first_payload(signature_text, 74)
    alg = blob[:2].decode("ascii", errors="replace")
    if alg not in ("ED", "Ed"):
        raise MinisignError(f"签名算法不是 ED/Ed（实际 {alg!r}）")
    return alg, blob[2:10].hex(), blob[2:10], blob[10:74]


def _hash_file(path: Path) -> bytes:
    digest = hashlib.blake2b(digest_size=64)
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.digest()


def verify_bytes(public_key_b64: str, signature_text: str, message: bytes) -> dict:
    """对内存中的最终字节验签。返回 {"alg","key_id","prehashed"}。"""
    pub_id_hex, pub_id, public_key = parse_public_key(public_key_b64)
    alg, sig_id_hex, sig_id, signature = parse_signature(signature_text)
    if sig_id != pub_id:
        raise MinisignError(
            f"签名 key id {sig_id_hex} 与公钥 key id {pub_id_hex} 不一致："
            "这个签名不是应用信任的钥匙签的"
        )
    payload = hashlib.blake2b(message, digest_size=64).digest() if alg == "ED" else message
    if not ed25519_verify(public_key, payload, signature):
        raise MinisignError(
            "Ed25519 验签失败：签名与这份字节不匹配"
            + ("（prehashed BLAKE2b-512）" if alg == "ED" else "（legacy 直接签名）")
        )
    return {"alg": alg, "key_id": pub_id_hex, "prehashed": alg == "ED"}


def verify_file(public_key_b64: str, signature_text: str, path: str | Path) -> dict:
    """对磁盘上的最终文件验签。返回 {"alg","key_id","prehashed","file_sha256"}。"""
    path = Path(path)
    alg, _, _, _ = parse_signature(signature_text)
    public_key_b64 = public_key_b64.strip()
    if alg == "ED":
        # 大文件走流式 BLAKE2b，不把 100MB 安装包读进内存
        pub_id_hex, pub_id, public_key = parse_public_key(public_key_b64)
        sig_alg, sig_id_hex, sig_id, signature = parse_signature(signature_text)
        if sig_id != pub_id:
            raise MinisignError(
                f"签名 key id {sig_id_hex} 与公钥 key id {pub_id_hex} 不一致："
                "这个签名不是应用信任的钥匙签的"
            )
        digest = _hash_file(path)
        if not ed25519_verify(public_key, digest, signature):
            raise MinisignError(
                "Ed25519 验签失败：签名与这份字节不匹配（prehashed BLAKE2b-512）"
            )
    else:
        # legacy 模式的消息是文件本身；Ed25519 内部会 SHA-512 整个消息
        message = path.read_bytes()
        result = verify_bytes(public_key_b64, signature_text, message)
        return {**result, "file_sha256": hashlib.sha256(message).hexdigest()}
    return {
        "alg": sig_alg,
        "key_id": pub_id_hex,
        "prehashed": True,
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


# ---------------------------------------------------------------------------
# 测试辅助：生成 minisign 格式的真实签名（只用于 fake/mock 测试）
# ---------------------------------------------------------------------------


def generate_test_keypair(
    seed: bytes | None = None, key_id: bytes = b"\x01\x02\x03\x04\x05\x06\x07\x08"
) -> dict:
    """生成确定性的测试密钥对；输出格式与实际 minisign 公钥一致。"""
    seed = seed or bytes(range(32))
    if len(key_id) != 8:
        raise MinisignError("key id 必须是 8 字节")
    public = ed25519_public_key(seed)
    pub_blob = b"Ed" + key_id + public
    inner = (
        "untrusted comment: minisign public key: " + key_id.hex().upper() + "\n"
        + base64.b64encode(pub_blob).decode("ascii")
        + "\n"
    )
    outer = base64.b64encode(inner.encode("utf-8")).decode("ascii")
    return {"seed": seed, "key_id": key_id, "public_key": outer}


def sign_bytes_for_tests(keypair: dict, message: bytes, prehashed: bool = True) -> str:
    """用测试密钥对签一段内存字节，返回 Tauri 风格的 .sig 文本。"""
    payload = hashlib.blake2b(message, digest_size=64).digest() if prehashed else message
    signature = _ed25519_sign(keypair["seed"], payload)
    blob = (b"ED" if prehashed else b"Ed") + keypair["key_id"] + signature
    inner = (
        "untrusted comment: signature from test secret key\n"
        + base64.b64encode(blob).decode("ascii")
        + "\n"
    )
    return base64.b64encode(inner.encode("utf-8")).decode("ascii")
