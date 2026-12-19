"""Phase 4A2：派生图片预览缓存（契约 §3.3）定向测试。

覆盖：键身份（不同附件/内容版本/recipe/tier/media_type 文件不混；键不含原始名称/路径/令牌）、
原子写/失败清理临时、LRU 上限淘汰（含旧 recipe 优先）、损坏删除重建、启动清理（tmp-*/旧 recipe/
无附件/孤儿/超限）、invalidate_attachment、延迟落盘与 stats/snapshot、线程安全与无原图触碰。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import pytest

from agent.services.image_preview import (
    IMAGE_PREVIEW_RECIPE_VERSION,
    ImagePreviewKey,
    ImagePreviewResult,
)
from agent.services.image_preview_cache import (
    DEFAULT_IMAGE_PREVIEW_CACHE_MAX_BYTES,
    IMAGE_PREVIEW_CACHE_MANIFEST,
    ImagePreviewCache,
    ImagePreviewCacheEntry,
    normalize_preview_media_type,
    preview_cache_filename,
)

RECIPE = IMAGE_PREVIEW_RECIPE_VERSION
KEY = "att_phase4a2_cache_a"
VERSION = "ver_" + "a" * 32
MEDIA = "image/jpeg"


class FakeClock:
    def __init__(self, start_ns: int = 1_000_000_000_000) -> None:
        self.now = int(start_ns)

    def __call__(self) -> int:
        return self.now

    def advance(self, delta_ns: int) -> None:
        self.now += int(delta_ns)


def _key(attachment_id=KEY, version=VERSION, recipe=RECIPE, tier=512) -> ImagePreviewKey:
    return ImagePreviewKey(
        attachment_id=attachment_id,
        content_version=version,
        recipe_version=recipe,
        tier=int(tier),
    )


def _result(
    key: ImagePreviewKey | None = None,
    *,
    payload: bytes = b"preview-bytes-0123456789",
    media_type: str = MEDIA,
    original=(3200, 2400),
    original_bytes: int = 1_234_567,
    preview=(512, 384),
) -> ImagePreviewResult:
    key = key or _key()
    return ImagePreviewResult(
        key=key,
        original_width=original[0],
        original_height=original[1],
        original_bytes=original_bytes,
        preview_width=preview[0],
        preview_height=preview[1],
        media_type=media_type,
        payload=payload,
    )


def _cache(tmp_path: Path, **kwargs) -> ImagePreviewCache:
    kwargs.setdefault("clock", FakeClock())
    return ImagePreviewCache(tmp_path / "data", **kwargs)


def _bin_files(cache: ImagePreviewCache) -> list[str]:
    return sorted(p.name for p in cache.cache_dir.iterdir() if p.name.endswith(".bin"))


def _tmp_files(cache: ImagePreviewCache) -> list[str]:
    return sorted(p.name for p in cache.cache_dir.iterdir() if p.name.startswith(".tmp-"))


# ---------------------------------------------------------------------------
# 1. 键身份与目录布局
# ---------------------------------------------------------------------------


def test_cache_identity_matches_contract_formula_and_frozen_generation_module(tmp_path: Path):
    from agent.services.image_preview import preview_cache_identity

    expected = hashlib.sha256(
        f"{KEY}|{VERSION}|{RECIPE}|512|{MEDIA}".encode("utf-8")
    ).hexdigest() + ".bin"
    assert preview_cache_filename(KEY, VERSION, RECIPE, 512, MEDIA) == expected
    # 与 Agent A 的 preview_cache_identity 完全一致（缓存/生成两侧对同一键口径）
    key = _key()
    assert preview_cache_identity(key, media_type=MEDIA) == expected
    # 键里只有哈希；绝不含原始名称/路径/令牌
    for forbidden in ("原图", str(tmp_path), "token", "secret", "/", "\\"):
        assert forbidden not in expected
    assert normalize_preview_media_type("IMAGE/JPEG") == "image/jpeg"
    assert normalize_preview_media_type("image/png; charset=x") == "image/png"
    assert normalize_preview_media_type("text/html") == "application/octet-stream"
    assert normalize_preview_media_type("") == "application/octet-stream"


def test_cache_dir_is_data_dir_cache_image_previews(tmp_path: Path):
    cache = _cache(tmp_path)
    assert cache.cache_dir == tmp_path / "data" / "cache" / "image-previews"
    assert cache.cache_dir.is_dir()
    assert cache.max_bytes == DEFAULT_IMAGE_PREVIEW_CACHE_MAX_BYTES == 256 * 1024 * 1024
    # 缓存初始化不创建任何原附件/材料目录，也不写其它数据
    entries = sorted(p.name for p in (tmp_path / "data").iterdir())
    assert entries == ["cache"]


def test_different_identity_dimensions_never_mix_files(tmp_path: Path):
    cache = _cache(tmp_path)
    clock = FakeClock()
    cache._clock = clock
    variants = [
        _key(attachment_id=KEY, version=VERSION, recipe=RECIPE, tier=512),
        _key(attachment_id="att_other", version=VERSION, recipe=RECIPE, tier=512),
        _key(attachment_id=KEY, version=VERSION, recipe="other-recipe-v2", tier=512),
        _key(attachment_id=KEY, version=VERSION, recipe=RECIPE, tier=1024),
        _key(attachment_id="att_other_2", version="ver_other", recipe=RECIPE, tier=256),
    ]
    written = []
    for index, key in enumerate(variants):
        payload = f"variant-{index}-".encode("ascii") * 4
        entry = cache.store(key, _result(key, payload=payload))
        assert entry is not None
        written.append(entry)
        clock.advance(1_000_000)
    files = [entry.file for entry in written]
    assert len(set(files)) == len(variants) == 5, "不同附件/版本/recipe/tier 必须落在不同文件"
    for entry in written:
        payload = cache.read_payload(entry)
        assert payload is not None and payload.startswith(b"variant-")
    # 两个 media_type 也是不同缓存文件（缓存键含 media_type）
    same_key_png = _key()
    cache2 = _cache(tmp_path / "second")
    e_jpeg = cache2.store(same_key_png, _result(same_key_png, media_type="image/jpeg", payload=b"jpeg-bytes"))
    e_png = cache2.store(same_key_png, _result(same_key_png, media_type="image/png", payload=b"png-bytes"))
    assert e_jpeg is not None and e_png is not None and e_jpeg.file != e_png.file
    # 同 (附件, recipe, tier) 只保留最新版本（按 media_type 变化替换旧文件，不双份占空间）
    assert e_png.file in _bin_files(cache2)
    assert e_jpeg.file not in _bin_files(cache2)
    assert cache2.get(KEY, 512).media_type == "image/png"


def test_get_only_touches_memory_index_and_serves_only_current_recipe(tmp_path: Path):
    cache = _cache(tmp_path)
    key = _key()
    entry = cache.store(key, _result(key))
    assert entry is not None
    # 删除磁盘文件后 get 仍返回内存条目（证明不读盘/不 stat）
    (cache.cache_dir / entry.file).unlink()
    found = cache.get(KEY, 512)
    assert found is not None and found.file == entry.file
    assert cache.get(KEY, 512, recipe_version="other-recipe") is None
    assert cache.get(KEY, 1024) is None
    assert cache.get("att_unknown", 512) is None
    stats = cache.stats()
    assert stats["hits"] == 1 and stats["misses"] == 3
    # read_payload 才发现文件缺失并安全删除条目（可重建）
    assert cache.read_payload(found) is None
    assert cache.get(KEY, 512) is None
    assert cache.stats()["read_errors"] >= 1


def test_verify_current_requires_exact_nonempty_version(tmp_path: Path):
    cache = _cache(tmp_path)
    cache.store(_key(), _result())
    assert cache.verify_current(KEY, 512, VERSION) is True
    assert cache.verify_current(KEY, 512, "other") is False
    assert cache.verify_current(KEY, 512, "") is False
    assert cache.verify_current(KEY, 1024, VERSION) is False
    assert cache.verify_current("att_unknown", 512, VERSION) is False


# ---------------------------------------------------------------------------
# 2. 原子写 / 失败清理临时 / 损坏删除重建
# ---------------------------------------------------------------------------


def test_store_writes_atomically_via_os_replace_and_manifest(tmp_path: Path, monkeypatch):
    cache = _cache(tmp_path)
    replaces: list[tuple[str, str]] = []
    real_replace = __import__("os").replace

    def spy_replace(src, dst, *a, **kw):
        replaces.append((str(src), str(dst)))
        return real_replace(src, dst, *a, **kw)

    monkeypatch.setattr("agent.services.image_preview_cache.os.replace", spy_replace)
    key = _key()
    payload = bytes(range(256)) * 16
    entry = cache.store(key, _result(key, payload=payload))
    assert entry is not None
    # 两个原子替换：先 .bin、再 manifest.json；临时文件全部消失
    assert len(replaces) == 2
    assert replaces[0][1].endswith(entry.file) and replaces[0][0].endswith(".part")
    assert replaces[1][1].endswith(IMAGE_PREVIEW_CACHE_MANIFEST) and replaces[1][0].endswith(".part")
    assert _tmp_files(cache) == []
    # manifest 字段齐全且可重载
    manifest = json.loads((cache.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    assert len(manifest["entries"]) == 1
    item = manifest["entries"][0]
    for field in (
        "file", "attachment_id", "content_version", "recipe_version", "tier", "media_type",
        "original_width", "original_height", "original_bytes", "preview_width", "preview_height",
        "size", "last_used_ns",
    ):
        assert field in item, field
    assert item["size"] == len(payload) and item["original_bytes"] == 1_234_567
    assert (cache.cache_dir / entry.file).read_bytes() == payload
    # 新实例从 manifest 重建内存索引
    reloaded = ImagePreviewCache(cache.data_dir)
    restored = reloaded.get(KEY, 512)
    assert restored is not None and restored.file == entry.file and restored.content_version == VERSION
    assert reloaded.read_payload(restored) == payload
    assert reloaded.stats()["bytes"] == len(payload)


def test_store_failure_cleans_temp_and_never_pollutes_index(tmp_path: Path, monkeypatch):
    cache = _cache(tmp_path)
    key = _key()

    def failing_replace(src, dst, *a, **kw):
        if str(dst).endswith(".bin"):
            raise OSError("simulated replace failure")
        return real_replace(src, dst, *a, **kw)

    import os as _os

    real_replace = _os.replace
    monkeypatch.setattr("agent.services.image_preview_cache.os.replace", failing_replace)
    assert cache.store(key, _result(key)) is None
    assert _tmp_files(cache) == []
    assert _bin_files(cache) == []
    assert cache.get(KEY, 512) is None
    assert cache.stats()["store_failures"] == 1
    assert cache.stats()["entries"] == 0 and cache.stats()["bytes"] == 0
    # 恢复后同键可正常写入
    monkeypatch.setattr("agent.services.image_preview_cache.os.replace", real_replace)
    entry = cache.store(key, _result(key))
    assert entry is not None and cache.read_payload(entry) is not None
    assert cache.stats()["stores"] == 1


def test_store_rejects_invalid_payload_and_key_without_leftovers(tmp_path: Path):
    cache = _cache(tmp_path)
    key = _key()
    # 非 bytes payload
    assert cache.store(key, _result(key, payload="not-bytes")) is None
    # 空 payload
    assert cache.store(key, _result(key, payload=b"")) is None
    # 非法尺寸
    bad = _result(key)
    assert cache.store(key, ImagePreviewResult(key=key, original_width=0, original_height=10, original_bytes=10, preview_width=1, preview_height=1, media_type=MEDIA, payload=b"x")) is None
    # 空版本
    empty = _key(version="")
    assert cache.store(empty, _result(empty)) is None
    assert _tmp_files(cache) == [] and _bin_files(cache) == []
    assert cache.stats()["entries"] == 0 and cache.stats()["store_failures"] == 4
    # 超过 max_bytes 的单条也不写
    small = _cache(tmp_path / "smalllim", max_bytes=8)
    assert small.store(key, _result(key, payload=b"123456789")) is None
    assert small.read_payload(small.get(KEY, 512)) is None
    assert small.stats()["store_failures"] == 1
    assert _tmp_files(small) == [] and _bin_files(small) == []


def test_corrupt_payload_is_deleted_and_can_be_rebuilt(tmp_path: Path):
    cache = _cache(tmp_path)
    key = _key()
    payload = b"good-preview-bytes-" * 32
    entry = cache.store(key, _result(key, payload=payload))
    assert entry is not None
    path = cache.cache_dir / entry.file
    # 1) 同长度但内容被破坏：大小校验能读到，但这里模拟「大小不符」→ 删除
    path.write_bytes(payload[:-3])
    assert cache.read_payload(entry) is None
    assert cache.get(KEY, 512) is None
    assert not path.exists()
    assert cache.stats()["corrupt_removed"] == 1 and cache.stats()["read_errors"] == 1
    # 索引已同步删除（manifest 不再引用）
    manifest = json.loads((cache.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["entries"] == []
    # 2) 重建同键即可恢复服务
    rebuilt = cache.store(key, _result(key, payload=payload))
    assert rebuilt is not None and cache.read_payload(rebuilt) == payload
    # 3) 同长度替换（大小对但字节坏）= 读盘层只能校验大小；HTTP 层负责媒体解码校验。
    #    缓存必须如实返回条目绑定的版本/大小；篡改通过版本核对被发现（不是缓存层责任）。
    path2 = cache.cache_dir / rebuilt.file
    path2.write_bytes(b"X" * len(payload))
    assert cache.read_payload(rebuilt) == b"X" * len(payload)
    # 4) 条目 size 字段被改大到与实际不符 → 删除
    stale_entry = ImagePreviewCacheEntry(**{**rebuilt.to_dict(), "size": len(payload) + 1})
    assert cache.read_payload(stale_entry) is None
    assert cache.get(KEY, 512) is None and not path2.exists()


def test_corrupt_manifest_is_rebuilt_safely(tmp_path: Path):
    cache = _cache(tmp_path)
    key = _key()
    entry = cache.store(key, _result(key, payload=b"payload-for-manifest-corruption"))
    assert entry is not None
    manifest_path = cache.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST
    # 1) 非法 JSON：不抛错，按空索引；清理阶段把孤儿 .bin 删除
    manifest_path.write_text("{not-json", encoding="utf-8")
    reloaded = ImagePreviewCache(cache.data_dir)
    assert reloaded.stats()["entries"] == 0
    assert reloaded.stats()["manifest_corrupt"] == 1
    assert not manifest_path.exists(), "坏 manifest 应被安全删除以重建"
    summary = reloaded.cleanup_on_startup({KEY})
    assert summary["orphans_removed"] == 1
    assert _bin_files(reloaded) == []
    # 2) 合法 JSON 但条目字段被篡改（文件名字段与重算不符）：该条目丢弃，其余保留
    good = reloaded.store(key, _result(key, payload=b"good-after-corruption"))
    assert good is not None
    parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
    parsed["entries"][0]["file"] = "../../outside.bin"
    manifest_path.write_text(json.dumps(parsed), encoding="utf-8")
    reloaded2 = ImagePreviewCache(cache.data_dir)
    assert reloaded2.stats()["entries"] == 0
    assert reloaded2.stats()["manifest_corrupt"] == 1
    # 3) 合法 JSON 但未知版本号：当空索引
    manifest_path.write_text(json.dumps({"version": 999, "entries": []}), encoding="utf-8")
    reloaded3 = ImagePreviewCache(cache.data_dir)
    assert reloaded3.stats()["entries"] == 0 and reloaded3.stats()["manifest_corrupt"] == 1


# ---------------------------------------------------------------------------
# 3. LRU 上限 / 淘汰（旧 recipe 优先）/ touch 延迟落盘
# ---------------------------------------------------------------------------


def test_lru_evicts_least_recently_used_to_stay_under_max_bytes(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, max_bytes=300, clock=clock)
    keys = [_key(attachment_id=f"att_lru_{i}") for i in range(3)]
    entries = []
    for i, key in enumerate(keys):
        clock.advance(1_000)
        entries.append(cache.store(key, _result(key, payload=bytes([65 + i]) * 100)))
        assert entries[-1] is not None
    assert cache.stats()["bytes"] == 300
    # 访问 att_lru_0（最旧）→ 变成最新；写入第 4 个 100B → 应淘汰 att_lru_1（最久未用）
    clock.advance(1_000)
    touched = cache.touch("att_lru_0", 512)
    assert touched is not None and touched.last_used_ns == clock.now
    clock.advance(1_000)
    fourth = cache.store(_key(attachment_id="att_lru_3"), _result(_key(attachment_id="att_lru_3"), payload=b"D" * 100))
    assert fourth is not None
    assert cache.stats()["bytes"] <= 300
    assert cache.get("att_lru_1", 512) is None, "最久未使用的条目应被 LRU 淘汰"
    assert cache.get("att_lru_0", 512) is not None and cache.get("att_lru_3", 512) is not None
    assert cache.stats()["evictions"] == 1
    assert len(_bin_files(cache)) == 3
    # 被淘汰条目文件已从磁盘删除
    assert not (cache.cache_dir / entries[1].file).exists()
    # 单个条目大于总上限：不写入、不破坏已有条目
    huge_key = _key(attachment_id="att_huge")
    assert cache.store(huge_key, _result(huge_key, payload=b"Z" * 500)) is None
    assert cache.stats()["entries"] == 3 and cache.stats()["bytes"] <= 300


def test_old_recipe_entries_are_evicted_before_current_recipe(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, max_bytes=250, clock=clock)
    old_recipe = "old-recipe-v0"
    # 1) 当前 recipe 先写入（更旧、last_used 更小），随后写两条旧 recipe（其中 old1 比 current 新）
    clock.advance(1_000)
    cur1 = _key(attachment_id="att_current")
    cur1_entry = cache.store(cur1, _result(cur1, payload=b"C" * 100))
    assert cur1_entry is not None
    clock.advance(1_000)
    old1 = _key(attachment_id="att_old_recipe", recipe=old_recipe)
    old1_entry = cache.store(old1, _result(old1, payload=b"O" * 100))
    assert old1_entry is not None
    # 2) 再写一条「更新的」旧 recipe：超限时优先淘汰旧 recipe（即使当前 recipe 的 last_used 更小）
    clock.advance(1_000)
    old2 = _key(attachment_id="att_old_recipe_2", recipe=old_recipe)
    old2_entry = cache.store(old2, _result(old2, payload=b"P" * 100))
    assert old2_entry is not None
    stats = cache.stats()
    assert stats["bytes"] <= 250 and stats["entries"] == 2
    assert stats["evictions"] == 1
    assert cache.get("att_current", 512) is not None, "淘汰应先清旧 recipe，而不是先清更旧的当前 recipe"
    assert cache.get("att_old_recipe", 512, recipe_version=old_recipe) is None
    assert cache.get("att_old_recipe_2", 512, recipe_version=old_recipe) is not None
    assert not (cache.cache_dir / old1_entry.file).exists()
    # 3) 再写当前 recipe 的新条目：超限时剩下的旧 recipe（last_used 比 cur1 新）仍优先被淘汰
    clock.advance(1_000)
    cur2 = _key(attachment_id="att_current_2")
    cur2_entry = cache.store(cur2, _result(cur2, payload=b"N" * 100))
    assert cur2_entry is not None
    stats = cache.stats()
    assert stats["bytes"] <= 250 and stats["entries"] == 2 and stats["evictions"] == 2
    assert cache.get("att_old_recipe_2", 512, recipe_version=old_recipe) is None
    assert not (cache.cache_dir / old2_entry.file).exists()
    assert cache.get("att_current", 512) is not None and cache.get("att_current_2", 512) is not None
    # 4) 旧 recipe 不再通过公开 get/touch 提供；下一次同键写入视为替换
    assert cache.get("att_old_recipe_2", 512) is None
    assert cache.touch("att_old_recipe", 512, recipe_version=old_recipe) is None
    again = cache.store(old1, _result(old1, payload=b"Q" * 80))
    assert again is not None and cache.read_payload(again) == b"Q" * 80


def test_touch_is_memory_only_until_threshold_and_stats_persist_lazily(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, persist_touch_ops=3, persist_interval_ns=10**15, clock=clock)
    key = _key()
    entry = cache.store(key, _result(key))
    assert entry is not None
    manifest_path = cache.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST
    writes_after_store = cache.stats()["manifest_writes"]
    first_mtime = manifest_path.stat().st_mtime_ns
    clock.advance(5_000)
    # 前 2 次 touch 只改内存，不写盘
    cache.touch(KEY, 512)
    cache.touch(KEY, 512)
    assert cache.stats()["manifest_writes"] == writes_after_store
    assert cache.get(KEY, 512).last_used_ns == clock.now
    assert cache.stats()["touches"] == 2
    assert cache.stats()["dirty"] is True
    # 第 3 次触发轻量落盘
    clock.advance(5_000)
    cache.touch(KEY, 512)
    assert cache.stats()["manifest_writes"] == writes_after_store + 1
    assert cache.stats()["dirty"] is False
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["entries"][0]["last_used_ns"] == clock.now
    # 不存在的键 touch 不改变状态
    assert cache.touch("att_none", 512) is None


def test_touch_persists_on_interval_and_flush_on_close(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, persist_touch_ops=1000, persist_interval_ns=10_000, clock=clock)
    key = _key()
    assert cache.store(key, _result(key)) is not None
    writes = cache.stats()["manifest_writes"]
    clock.advance(20_000)
    cache.touch(KEY, 512)
    assert cache.stats()["manifest_writes"] == writes + 1, "超过时间间隔的 touch 应延迟落盘一次"
    clock.advance(1_000)
    cache.touch(KEY, 512)
    clock.advance(1_000)
    cache.touch(KEY, 512)
    assert cache.stats()["manifest_writes"] == writes + 1, "未到间隔/阈值不得逐次写盘"
    cache.close()
    assert cache.stats()["manifest_writes"] == writes + 2
    cache.close()  # 幂等：不脏不写
    assert cache.stats()["manifest_writes"] == writes + 2
    reloaded = ImagePreviewCache(cache.data_dir)
    assert reloaded.get(KEY, 512).last_used_ns == clock.now


# ---------------------------------------------------------------------------
# 4. invalidate_attachment / cleanup_on_startup
# ---------------------------------------------------------------------------


def test_invalidate_attachment_removes_all_tiers_recipes_and_files(tmp_path: Path):
    cache = _cache(tmp_path)
    a = _key(attachment_id="att_target", tier=512)
    b = _key(attachment_id="att_target", tier=1024)
    c = _key(attachment_id="att_target", recipe="old-recipe", tier=256)
    other = _key(attachment_id="att_keep", tier=512)
    for key, payload in ((a, b"aaa"), (b, b"bbb"), (c, b"ccc"), (other, b"ddd")):
        assert cache.store(key, _result(key, payload=payload)) is not None
    assert cache.stats()["entries"] == 4
    removed = cache.invalidate_attachment("att_target")
    assert removed == 3
    assert cache.stats()["entries"] == 1 and cache.stats()["bytes"] == 3
    assert cache.stats()["invalidations"] == 3
    assert cache.get("att_target", 512) is None and cache.get("att_target", 1024) is None
    assert cache.get("att_keep", 512) is not None
    assert len(_bin_files(cache)) == 1
    # manifest 已同步
    manifest = json.loads((cache.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST).read_text(encoding="utf-8"))
    assert [e["attachment_id"] for e in manifest["entries"]] == ["att_keep"]
    # 幂等/未知 id
    assert cache.invalidate_attachment("att_target") == 0
    assert cache.invalidate_attachment("att_unknown") == 0
    assert cache.invalidate_attachment("") == 0
    assert cache.stats()["invalidate_calls"] >= 3


def test_cleanup_on_startup_clears_tmp_old_recipe_orphans_and_unknown_attachments(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, max_bytes=400, clock=clock)
    # 当前 recipe：存在附件 att_live（两条，合计 300B）
    live1 = _key(attachment_id="att_live", tier=512)
    live2 = _key(attachment_id="att_live", tier=1024)
    assert cache.store(live1, _result(live1, payload=b"L" * 150)) is not None
    assert cache.store(live2, _result(live2, payload=b"M" * 150)) is not None
    # 旧 recipe：即使附件仍存在也必须清
    old = _key(attachment_id="att_live", recipe="old-recipe-v0", tier=256)
    assert cache.store(old, _result(old, payload=b"O" * 50)) is not None
    # 当前 recipe 但附件已不在数据库
    gone = _key(attachment_id="att_gone", tier=512)
    assert cache.store(gone, _result(gone, payload=b"G" * 50)) is not None
    # 孤儿 .bin 与 .tmp-*（模拟崩溃遗留：绕过 store 直接写盘）
    orphan_file = cache.cache_dir / ("f" * 64 + ".bin")
    orphan_file.write_bytes(b"orphan")
    (cache.cache_dir / ".tmp-abc.bin.part").write_bytes(b"partial")
    (cache.cache_dir / ".tmp-xyz.manifest.part").write_bytes(b"partial2")
    manifest_before = cache.stats()
    assert manifest_before["entries"] == 4
    summary = cache.cleanup_on_startup({"att_live"})
    assert summary["temp_cleaned"] == 2
    assert summary["old_recipe_removed"] == 1
    assert summary["no_attachment_removed"] == 1
    assert summary["orphans_removed"] == 1
    assert summary["missing_files_removed"] == 0
    stats = cache.stats()
    assert stats["entries"] == 2 and stats["bytes"] == 300
    assert stats["temp_cleaned"] == 2
    assert _tmp_files(cache) == []
    assert cache.get("att_live", 512) is not None and cache.get("att_live", 1024) is not None
    assert cache.get("att_live", 256, recipe_version="old-recipe-v0") is None
    assert cache.get("att_gone", 512) is None
    assert not orphan_file.exists()
    manifest = json.loads((cache.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST).read_text(encoding="utf-8"))
    assert len(manifest["entries"]) == 2 and all(e["attachment_id"] == "att_live" for e in manifest["entries"])
    # 再跑一次幂等：无任何可清
    again = cache.cleanup_on_startup({"att_live"})
    assert again["temp_cleaned"] == 0 and again["old_recipe_removed"] == 0 and again["no_attachment_removed"] == 0
    assert again["orphans_removed"] == 0 and again["evicted"] == 0


def test_cleanup_on_startup_removes_entries_whose_bin_vanished_and_enforces_cap(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, max_bytes=1000, clock=clock)
    gone_keys = []
    for i in range(3):
        key = _key(attachment_id="att_cap", tier=(64, 128, 256)[i])
        clock.advance(10)
        gone_keys.append(cache.store(key, _result(key, payload=bytes([65 + i]) * 100)))
    assert all(e is not None for e in gone_keys)
    # 其中最早的一条磁盘文件丢失
    (cache.cache_dir / gone_keys[0].file).unlink()
    ids = {"att_cap"}
    summary = cache.cleanup_on_startup(ids)
    assert summary["missing_files_removed"] == 1
    assert cache.stats()["entries"] == 2
    # 重新构造一个更小上限的实例（同目录/同 manifest）→ 启动清理把超限部分按 LRU 淘汰
    tight = ImagePreviewCache(cache.data_dir, max_bytes=120, clock=clock)
    assert tight.stats()["entries"] == 2 and tight.stats()["bytes"] == 200
    summary2 = tight.cleanup_on_startup({"att_cap"})
    assert summary2["evicted"] == 1
    assert tight.stats()["bytes"] <= 120 and tight.stats()["entries"] == 1
    # 剩下的必为最近使用的 tier=256
    assert tight.get("att_cap", 256) is not None and tight.get("att_cap", 128) is None
    # 空集合启动清理：所有当前 recipe 条目都视为「无附件」清掉
    summary3 = tight.cleanup_on_startup(set())
    assert summary3["no_attachment_removed"] == 1
    assert tight.stats()["entries"] == 0 and _bin_files(tight) == []


def test_cleanup_never_touches_outside_cache_directory(tmp_path: Path):
    # 在 data_dir 放「原始材料」文件与别的目录：启动清理只允许动 cache/image-previews。
    data = tmp_path / "data"
    (data / "materials").mkdir(parents=True)
    (data / "attachments").mkdir(parents=True)
    original = data / "materials" / "original.png"
    original.write_bytes(b"user-original-must-not-be-touched")
    other = data / "attachments" / "copy.bin"
    other.write_bytes(b"copy")
    cache = _cache(tmp_path)
    (cache.cache_dir / ".tmp-foreign.part").write_bytes(b"tmp")
    cache.cleanup_on_startup(set())
    assert original.exists() and original.read_bytes() == b"user-original-must-not-be-touched"
    assert other.exists()
    assert _tmp_files(cache) == []


# ---------------------------------------------------------------------------
# 5. 并发与统计安全（不含路径/令牌）
# ---------------------------------------------------------------------------


def test_concurrent_store_read_invalidate_is_thread_safe(tmp_path: Path):
    cache = _cache(tmp_path, max_bytes=10_000)
    errors: list[BaseException] = []

    def writer(worker: int) -> None:
        try:
            for i in range(15):
                key = _key(attachment_id=f"att_t{worker}_{i % 4}", tier=(64, 128, 256, 512)[i % 4])
                cache.store(key, _result(key, payload=bytes([65 + worker]) * (50 + i)))
                if i % 5 == 0:
                    cache.get(key.attachment_id, key.tier)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def invalidator() -> None:
        try:
            for i in range(30):
                cache.invalidate_attachment(f"att_t{i % 3}_{i % 4}")
                time.sleep(0.0005)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(w,)) for w in range(4)]
    threads.append(threading.Thread(target=invalidator))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert not errors, errors
    stats = cache.stats()
    assert stats["bytes"] <= 10_000
    assert stats["bytes"] == sum(e.size for e in cache._entries.values())
    # 最终索引与磁盘一致：无孤儿 .bin（每条目一个文件）且无 tmp
    assert len(_bin_files(cache)) == stats["entries"]
    assert _tmp_files(cache) == []
    # 重载后仍一致
    reloaded = ImagePreviewCache(cache.data_dir, max_bytes=10_000)
    assert reloaded.stats()["entries"] == stats["entries"]
    assert reloaded.stats()["bytes"] == stats["bytes"]
    # stats/snapshot 不含路径/令牌/文件名之外的敏感信息
    snap = cache.snapshot()
    text = json.dumps(snap, ensure_ascii=False)
    assert str(tmp_path) not in text and "secret" not in text.lower() and "token" not in text.lower()
    for entry in snap["entries"]:
        assert entry["file"].endswith(".bin") and "/" not in entry["file"] and "\\" not in entry["file"]


def test_replacing_same_identity_with_new_version_frees_old_file(tmp_path: Path):
    clock = FakeClock()
    cache = _cache(tmp_path, max_bytes=10_000, clock=clock)
    v1 = _key(version="ver_v1")
    e1 = cache.store(v1, _result(v1, payload=b"old-version" * 10))
    assert e1 is not None
    clock.advance(1000)
    v2 = _key(version="ver_v2")
    e2 = cache.store(v2, _result(v2, payload=b"new-version" * 5))
    assert e2 is not None
    assert e2.file != e1.file
    assert not (cache.cache_dir / e1.file).exists(), "同 (附件, recipe, tier) 的旧版本文件应被替换删除"
    assert _bin_files(cache) == [e2.file]
    assert cache.stats()["replaced"] == 1 and cache.stats()["bytes"] == len(b"new-version" * 5)
    assert cache.get(KEY, 512).content_version == "ver_v2"
    assert cache.verify_current(KEY, 512, "ver_v1") is False