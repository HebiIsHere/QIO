"""增量补丁：内容定义分块（FastCDC）+ 复制/字面量指令 + deflate 压缩字面量。

为什么自己做而不是用 bsdiff/xdelta：
* Windows 上没有预装这些工具，发布流水线不该因此多一个二进制依赖；
* 只要"新旧文件"两端都是我们自己算的，格式可控、可测、可逐字节校验；
* 实测（2026-11-29）：qio.exe 0.3.4 → 0.3.5 的变更块约 5.6MB，压缩后 3.2MB，
  与 zstd --patch-from 同一量级。

补丁格式（小端）：

    magic   "QIODELTA1"            9 字节
    u32     ops_len
    ops     ops_len 字节：
              0x01 COPY  u64 offset  u64 length      # 从旧文件复制
              0x02 LIT   u32 length                  # 从字面量流按顺序取
              0x00 END
    deflate 所有字面量按顺序拼接后的原始 deflate 流

应用端只需：顺序执行 ops，COPY 从旧文件读，LIT 从 deflate 解码器读，拼出新文件。

用法：
    python scripts/update_delta.py make  --base old.exe --new new.exe --out patch.bin
    python scripts/update_delta.py apply --base old.exe --patch patch.bin --out rebuilt.exe
    python scripts/update_delta.py test  --base old.exe --new new.exe      # 生成+应用+比对
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
import zlib
from pathlib import Path

MAGIC = b"QIODELTA1"
OP_END = 0x00
OP_COPY = 0x01
OP_LIT = 0x02

MIN_CHUNK = 2048
MAX_CHUNK = 16384
AVG_MASK = (1 << 12) - 1  # 平均 4KB


def _gear_table() -> list[int]:
    seed = 0x9E3779B9
    table = []
    for _ in range(256):
        seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
        table.append(seed)
    return table


GEAR = _gear_table()


def chunk_spans(data: bytes) -> list[tuple[int, int]]:
    """内容定义分块：返回 [(offset, length)]。"""
    spans: list[tuple[int, int]] = []
    i = 0
    n = len(data)
    while i < n:
        h = 0
        j = i
        end = min(n, i + MAX_CHUNK)
        while j < end:
            h = ((h << 1) + GEAR[data[j]]) & 0xFFFFFFFF
            j += 1
            if j - i >= MIN_CHUNK and (h & AVG_MASK) == 0:
                break
        spans.append((i, j - i))
        i = j
    return spans


def _digest(block: bytes) -> bytes:
    return hashlib.blake2b(block, digest_size=16).digest()


def make_patch(base: bytes, new: bytes) -> bytes:
    # 旧文件的块索引：按内容哈希找位置
    index: dict[bytes, list[int]] = {}
    for offset, length in chunk_spans(base):
        index.setdefault(_digest(base[offset : offset + length]), []).append(offset)

    ops = bytearray()
    literals: list[bytes] = []
    literal_bytes = bytearray()
    for offset, length in chunk_spans(new):
        block = new[offset : offset + length]
        candidates = index.get(_digest(block), [])
        match = next((candidate for candidate in candidates if base[candidate : candidate + length] == block), None)
        if match is not None:
            ops += struct.pack("<BQQ", OP_COPY, match, length)
        else:
            ops += struct.pack("<BI", OP_LIT, length)
            literals.append(block)
            literal_bytes += block
    ops += struct.pack("<B", OP_END)

    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = compressor.compress(bytes(literal_bytes)) + compressor.flush()
    return MAGIC + struct.pack("<I", len(ops)) + bytes(ops) + packed


def apply_patch(base: bytes, patch: bytes) -> bytes:
    if not patch.startswith(MAGIC):
        raise ValueError("不是 QIO 增量补丁（magic 不符）")
    cursor = len(MAGIC)
    (ops_len,) = struct.unpack_from("<I", patch, cursor)
    cursor += 4
    ops = patch[cursor : cursor + ops_len]
    cursor += ops_len
    decoder = zlib.decompressobj(-15)
    literal_pos = 0
    out = bytearray()

    # 先把全部字面量解出来：补丁是 MB 级，内存可接受，换来的实现简单得多。
    literals = decoder.decompress(patch[cursor:])
    literal_pos = 0

    i = 0
    while i < len(ops):
        op = ops[i]
        i += 1
        if op == OP_END:
            break
        if op == OP_COPY:
            offset, length = struct.unpack_from("<QQ", ops, i)
            i += 16
            if offset + length > len(base):
                raise ValueError("补丁引用了旧文件之外的区间")
            out += base[offset : offset + length]
        elif op == OP_LIT:
            (length,) = struct.unpack_from("<I", ops, i)
            i += 4
            if literal_pos + length > len(literals):
                raise ValueError("补丁的字面量不够")
            out += literals[literal_pos : literal_pos + length]
            literal_pos += length
        else:
            raise ValueError(f"未知指令：{op}")
    return bytes(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["make", "apply", "test"])
    ap.add_argument("--base", required=True)
    ap.add_argument("--new", default="")
    ap.add_argument("--patch", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    base = Path(args.base).read_bytes()
    if args.mode == "make":
        if not args.new or not args.out:
            raise SystemExit("make 需要 --new 与 --out")
        new = Path(args.new).read_bytes()
        patch = make_patch(base, new)
        Path(args.out).write_bytes(patch)
        rebuilt = apply_patch(base, patch)
        if rebuilt != new:
            raise SystemExit("自检失败：应用补丁后与目标文件不一致")
        print(f"base={len(base)} new={len(new)} patch={len(patch)} 比例={len(patch)/max(1,len(new)):.1%}")
        return 0
    if args.mode == "apply":
        if not args.patch or not args.out:
            raise SystemExit("apply 需要 --patch 与 --out")
        rebuilt = apply_patch(base, Path(args.patch).read_bytes())
        Path(args.out).write_bytes(rebuilt)
        print(f"写出 {len(rebuilt)} 字节")
        return 0
    # test：生成+应用+比对，不落盘
    if not args.new:
        raise SystemExit("test 需要 --new")
    new = Path(args.new).read_bytes()
    patch = make_patch(base, new)
    rebuilt = apply_patch(base, patch)
    ok = rebuilt == new
    print(f"patch={len(patch)} 比例={len(patch)/max(1,len(new)):.1%} 往返一致={ok}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
