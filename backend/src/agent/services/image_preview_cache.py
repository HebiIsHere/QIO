"""Phase 4A2：图片多档预览的派生磁盘/内存缓存（契约 §3.3）。

只缓存**派生预览字节**：不碰 SQLite、不读原附件、不复制原图、不写入 stored_path。
目录：<data_dir>/cache/image-previews/
  * 数据文件：sha256("<attachment_id>|<content_version>|<recipe_version>|<tier>|<media_type>").hexdigest() + ".bin"
  * 索引：manifest.json（轻量 JSON，临时文件 + os.replace 原子写）
  * 临时文件：.tmp-*（写入中/崩溃遗留；启动清理与失败收尾都会删掉）

关键不变量：
  1. 键只由附件 id、不透明内容版本、recipe、档位、输出 media_type 决定；不含原始文件名/路径/令牌。
  2. get() 只看内存索引，不 stat/不读盘；read_payload() 才读盘并校验大小，损坏即删条目+文件。
  3. store() 先写临时文件再 os.replace；任何失败都清理临时文件且不污染索引。
  4. 上限默认 256 MiB；超出按 LRU 淘汰（旧 recipe 优先淘汰，逐步收敛），不会因为一次写入而无限增长。
  5. touch() 只更新内存 last_used_ns 并标记脏；按时间/次数阈值轻量落盘，避免每次命中写盘。
  6. 索引失效/损坏可安全删除重建：坏 manifest 当空索引，清理阶段把未引用 .bin 当孤儿删除，
     下一次显式请求会重新生成。

线程安全：所有状态变化在 RLock 内；允许事件循环调用 get/touch/invalidate/stats，允许
to_thread 工作线程调用 store/read_payload/cleanup，允许线程池回调线程调用 invalidate。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

IMAGE_PREVIEW_CACHE_DIRNAME = "image-previews"
IMAGE_PREVIEW_CACHE_SUBDIR = ("cache", IMAGE_PREVIEW_CACHE_DIRNAME)
IMAGE_PREVIEW_CACHE_MANIFEST = "manifest.json"
IMAGE_PREVIEW_CACHE_MANIFEST_VERSION = 1
DEFAULT_IMAGE_PREVIEW_CACHE_MAX_BYTES = 256 * 1024 * 1024
TEMP_PREFIX = ".tmp-"

_FILE_RE = re.compile(r"^[0-9a-f]{64}\.bin$")
_MEDIA_TYPE_RE = re.compile(r"^image/[a-z0-9][a-z0-9.+-]{0,60}$")
_PERSIST_INTERVAL_NS = 30_000_000_000
_PERSIST_TOUCH_OPS = 64


def default_image_preview_recipe_version() -> str:
    """当前 recipe（来自 Agent A 的 image_preview；缺席时给同形状兜底，便于独立测试）。"""
    try:
        from agent.services.image_preview import IMAGE_PREVIEW_RECIPE_VERSION

        return str(IMAGE_PREVIEW_RECIPE_VERSION)
    except Exception:  # noqa: BLE001 - A 未落盘/导入失败时用兜底常量，不改变缓存机制
        return "pil-jpeg85-png-opt-exif-v1"


def default_image_preview_max_payload_bytes() -> int:
    try:
        from agent.services.image_preview import IMAGE_PREVIEW_MAX_PAYLOAD_BYTES

        return int(IMAGE_PREVIEW_MAX_PAYLOAD_BYTES)
    except Exception:  # noqa: BLE001
        return 24_000_000


def normalize_preview_media_type(value: Any) -> str:
    """输出 media_type 只接受纯 image/* 类型令牌（不带参数/换行）；否则降为 octet-stream。"""
    raw = str(value or "").strip().lower()
    if ";" in raw:
        raw = raw.split(";", 1)[0].strip()
    if _MEDIA_TYPE_RE.match(raw):
        return raw
    return "application/octet-stream"


def preview_cache_filename(
    attachment_id: str,
    content_version: str,
    recipe_version: str,
    tier: int,
    media_type: str,
) -> str:
    """契约 §3.3 冻结的键：sha256(attachment_id|content_version|recipe_version|tier|media_type).hexdigest()+'.bin'。"""
    material = "|".join(
        [
            str(attachment_id),
            str(content_version),
            str(recipe_version),
            str(int(tier)),
            normalize_preview_media_type(media_type),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest() + ".bin"


def _int_field(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if isinstance(value, float) and not float(value).is_integer():
        return None
    return number


@dataclass(frozen=True)
class ImagePreviewCacheEntry:
    """内存索引里的一条预览条目（冻结；只读；不含原图路径）。

    file 只是缓存目录内的哈希文件名（basename），不是绝对路径。
    同时支持属性访问与 mapping 风格（entry["content_version"]）。
    """

    file: str
    attachment_id: str
    content_version: str
    recipe_version: str
    tier: int
    media_type: str
    original_width: int
    original_height: int
    original_bytes: int
    preview_width: int
    preview_height: int
    size: int
    last_used_ns: int

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "attachment_id": self.attachment_id,
            "content_version": self.content_version,
            "recipe_version": self.recipe_version,
            "tier": int(self.tier),
            "media_type": self.media_type,
            "original_width": int(self.original_width),
            "original_height": int(self.original_height),
            "original_bytes": int(self.original_bytes),
            "preview_width": int(self.preview_width),
            "preview_height": int(self.preview_height),
            "size": int(self.size),
            "last_used_ns": int(self.last_used_ns),
        }

    # 兼容 mapping 风格读取；未知名返回 None 而不是抛错（诊断/测试友好）
    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


def _entry_from_dict(raw: Any) -> ImagePreviewCacheEntry | None:
    if not isinstance(raw, dict):
        return None
    attachment_id = str(raw.get("attachment_id") or "")
    content_version = str(raw.get("content_version") or "")
    recipe_version = str(raw.get("recipe_version") or "")
    media_type = normalize_preview_media_type(raw.get("media_type"))
    tier = _int_field(raw.get("tier"))
    if not attachment_id or not content_version or not recipe_version or tier is None or tier <= 0:
        return None
    # media_type 必须本来就是合法 image/*（不能靠归一化把坏数据洗成有效）
    raw_media = str(raw.get("media_type") or "").strip().lower()
    if raw_media != media_type and not (raw_media.startswith(media_type + ";")):
        return None
    filename = str(raw.get("file") or "")
    expected = preview_cache_filename(
        attachment_id, content_version, recipe_version, tier, media_type
    )
    if filename != expected:
        # 清单里的文件名必须能由字段重算出来：防路径注入/防错配
        return None
    numeric: dict[str, int] = {}
    for name in (
        "original_width",
        "original_height",
        "original_bytes",
        "preview_width",
        "preview_height",
        "size",
        "last_used_ns",
    ):
        value = _int_field(raw.get(name))
        if value is None or value < 0:
            return None
        numeric[name] = value
    if numeric["size"] <= 0 or numeric["original_width"] <= 0 or numeric["original_height"] <= 0:
        return None
    return ImagePreviewCacheEntry(
        file=filename,
        attachment_id=attachment_id,
        content_version=content_version,
        recipe_version=recipe_version,
        tier=tier,
        media_type=media_type,
        original_width=numeric["original_width"],
        original_height=numeric["original_height"],
        original_bytes=numeric["original_bytes"],
        preview_width=numeric["preview_width"],
        preview_height=numeric["preview_height"],
        size=numeric["size"],
        last_used_ns=numeric["last_used_ns"],
    )


class ImagePreviewCache:
    """派生预览缓存：磁盘 + 内存索引，线程安全，LRU 有界。"""

    def __init__(
        self,
        data_dir: str | os.PathLike[str],
        *,
        max_bytes: int = DEFAULT_IMAGE_PREVIEW_CACHE_MAX_BYTES,
        clock: Callable[[], int | float] | None = None,
        recipe_version: str | None = None,
        max_payload_bytes: int | None = None,
        persist_interval_ns: int = _PERSIST_INTERVAL_NS,
        persist_touch_ops: int = _PERSIST_TOUCH_OPS,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.cache_dir = self.data_dir / "cache" / IMAGE_PREVIEW_CACHE_DIRNAME
        self.max_bytes = max(1, int(max_bytes))
        self._max_payload_bytes = max(
            1,
            int(
                max_payload_bytes
                if max_payload_bytes is not None
                else default_image_preview_max_payload_bytes()
            ),
        )
        self._clock: Callable[[], int | float] = clock or time.time_ns
        self._recipe_version = str(
            recipe_version if recipe_version is not None else default_image_preview_recipe_version()
        )
        self._persist_interval_ns = max(0, int(persist_interval_ns))
        self._persist_touch_ops = max(1, int(persist_touch_ops))
        self._lock = threading.RLock()
        # store/invalidate 的磁盘+索引复合操作串行化（避免同键并发写在同一路径上互相覆盖文件/丢索引）
        self._store_lock = threading.RLock()
        # (attachment_id, recipe_version, tier) -> entry
        self._entries: dict[tuple[str, str, int], ImagePreviewCacheEntry] = {}
        self._bytes = 0
        self._dirty = False
        self._touch_ops = 0
        self._last_persist_ns = self._now_ns()
        self._counters: dict[str, int] = {
            "hits": 0,
            "misses": 0,
            "evictions": 0,
            "invalidations": 0,
            "invalidate_calls": 0,
            "temp_cleaned": 0,
            "stores": 0,
            "store_failures": 0,
            "read_errors": 0,
            "corrupt_removed": 0,
            "cleanup_removed": 0,
            "orphans_removed": 0,
            "missing_files_removed": 0,
            "manifest_writes": 0,
            "manifest_write_failures": 0,
            "manifest_corrupt": 0,
            "touches": 0,
            "replaced": 0,
            "replaced_bytes": 0,
        }
        self._io_failures = 0
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._load_manifest_locked()

    # ------------------------------------------------------------------ 时间/路径

    def _now_ns(self) -> int:
        """时钟单位：纳秒整数（与 time.time_ns 一致）。返回 float 秒（<1e15）时才换算为纳秒。

        注意必须是真正的浮点数才当作「秒」：不能把 int 转 float（大整数会丢精度）。
        """
        value = self._clock()
        if isinstance(value, bool):
            return int(time.time_ns())
        if isinstance(value, int):
            return int(value)
        if isinstance(value, float):
            if value < 1e15:
                return int(round(value * 1_000_000_000))
            return int(value)
        try:
            return int(value)
        except (TypeError, ValueError):
            return int(time.time_ns())

    @property
    def manifest_path(self) -> Path:
        return self.cache_dir / IMAGE_PREVIEW_CACHE_MANIFEST

    def _path_for(self, filename: Any) -> Path | None:
        name = str(filename or "")
        if not _FILE_RE.match(name):
            return None
        return self.cache_dir / name

    @staticmethod
    def _unlink_quiet(path: Path | None) -> bool:
        if path is None:
            return False
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    @staticmethod
    def _tmp_name(suffix: str = ".part") -> str:
        return f"{TEMP_PREFIX}{uuid.uuid4().hex}{suffix}"

    # ------------------------------------------------------------------ 清单读写

    def _load_manifest_locked(self) -> None:
        path = self.manifest_path
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            self._counters["manifest_corrupt"] += 1
            return
        loaded: dict[tuple[str, str, int], ImagePreviewCacheEntry] = {}
        bad = False
        rejected = False
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("manifest root is not object")
            if _int_field(parsed.get("version")) != IMAGE_PREVIEW_CACHE_MANIFEST_VERSION:
                raise ValueError("unsupported manifest version")
            items = parsed.get("entries")
            if not isinstance(items, list):
                raise ValueError("manifest entries is not list")
            for item in items:
                entry = _entry_from_dict(item)
                if entry is None:
                    bad = True
                    rejected = True
                    continue
                loaded[(entry.attachment_id, entry.recipe_version, entry.tier)] = entry
        except (ValueError, TypeError, OSError):
            # 索引失效：安全删除当空索引；.bin 在 cleanup_on_startup 里作为孤儿清掉，
            # 之后由显式请求重新生成（不在这里盲目删数据文件）。
            loaded = {}
            bad = True
            self._counters["manifest_corrupt"] += 1
            self._unlink_quiet(path)
            logger.warning("image preview cache manifest invalid; rebuilding index lazily")
        self._entries = loaded
        self._recompute_bytes_locked()
        if bad:
            if rejected:
                # 结构合法但有坏条目：丢掉坏条目，把清理后的索引写回（有效条目保留）。
                self._counters["manifest_corrupt"] += 1
                logger.warning(
                    "image preview cache manifest had invalid entries; rebuilt cleaned index"
                )
            if loaded or rejected:
                # 结构合法但有坏条目（有效条目保留）：把清理后的索引写回；
                # 坏 JSON 时 path 已删，这里只在有可保留内容时写干净 manifest，空索引留待下次写入。
                self._dirty = True
                self._persist_locked()

    def _manifest_payload_locked(self) -> dict:
        ordered = sorted(
            self._entries.values(),
            key=lambda e: (e.attachment_id, e.recipe_version, e.tier),
        )
        return {
            "version": IMAGE_PREVIEW_CACHE_MANIFEST_VERSION,
            "recipe_version": self._recipe_version,
            "entries": [entry.to_dict() for entry in ordered],
        }

    def _persist_locked(self) -> bool:
        """原子写 manifest：临时文件（.tmp-*）+ flush/fsync + os.replace；失败清理 temp。"""
        tmp_path: Path | None = None
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_dir / self._tmp_name(".manifest.part")
            body = json.dumps(
                self._manifest_payload_locked(),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            with open(tmp_path, "wb") as handle:
                handle.write(body)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, self.manifest_path)
            tmp_path = None
            self._dirty = False
            self._touch_ops = 0
            self._last_persist_ns = self._now_ns()
            self._counters["manifest_writes"] += 1
            return True
        except (OSError, TypeError, ValueError):
            self._counters["manifest_write_failures"] += 1
            logger.warning("image preview cache manifest write failed; will retry lazily")
            return False
        finally:
            if tmp_path is not None:
                self._unlink_quiet(tmp_path)

    def flush(self) -> bool:
        """显式落盘脏索引（幂等；没有改动时不写盘）。"""
        with self._lock:
            if not self._dirty:
                return True
            return self._persist_locked()

    def _maybe_persist_locked(self, now_ns: int) -> None:
        if not self._dirty:
            return
        if self._touch_ops >= self._persist_touch_ops or (
            self._persist_interval_ns >= 0
            and now_ns - self._last_persist_ns >= self._persist_interval_ns
        ):
            self._persist_locked()

    # ------------------------------------------------------------------ 索引工具

    def _recompute_bytes_locked(self) -> None:
        self._bytes = sum(int(e.size) for e in self._entries.values())

    def _drop_locked(self, key: tuple[str, str, int], *, delete_file: bool = True) -> ImagePreviewCacheEntry | None:
        entry = self._entries.pop(key, None)
        if entry is None:
            return None
        if delete_file:
            self._unlink_quiet(self._path_for(entry.file))
        self._recompute_bytes_locked()
        return entry

    def _evict_to_fit_locked(self, *, protect: set[tuple[str, str, int]] | None = None) -> int:
        """LRU 淘汰到上限以内：旧 recipe 优先，其次 last_used_ns 最小；protect 是本次新写入条目（尽量不淘汰）。"""
        protect = protect or set()
        evicted = 0
        while self._bytes > self.max_bytes and self._entries:
            candidates = [key for key in self._entries if key not in protect]
            if not candidates:
                # 只剩本次新写入的条目：若它本身就超上限（size<=max 已在 store 校验），
                # 再把它自己淘汰以守住硬上限。
                candidates = list(self._entries.keys())
            def _rank(key: tuple[str, str, int]) -> tuple[int, int, str, str, int]:
                entry = self._entries[key]
                stale = 0 if entry.recipe_version != self._recipe_version else 1
                return (stale, int(entry.last_used_ns), entry.attachment_id, entry.recipe_version, entry.tier)

            victim_key = min(candidates, key=_rank)
            victim = self._drop_locked(victim_key)
            if victim is None:
                break
            evicted += 1
            self._counters["evictions"] += 1
        return evicted

    # ------------------------------------------------------------------ 公开接口

    def get(self, attachment_id: str, tier: int, *, recipe_version: str | None = None) -> ImagePreviewCacheEntry | None:
        """只查内存索引（不读盘/不 stat）。只返回当前 recipe 的条目；旧 recipe 不对外服务。"""
        aid = str(attachment_id or "")
        tier_value = _int_field(tier)
        recipe = str(recipe_version if recipe_version is not None else self._recipe_version)
        with self._lock:
            if not aid or tier_value is None:
                self._counters["misses"] += 1
                return None
            entry = self._entries.get((aid, recipe, tier_value))
            if entry is None:
                self._counters["misses"] += 1
                return None
            self._counters["hits"] += 1
            return entry

    def verify_current(
        self,
        attachment_id: str,
        tier: int,
        content_version: str,
        *,
        recipe_version: str | None = None,
    ) -> bool:
        """索引里的候选是否绑定给定内容版本（只查内存；空版本永不匹配）。"""
        aid = str(attachment_id or "")
        tier_value = _int_field(tier)
        version = str(content_version or "")
        recipe = str(recipe_version if recipe_version is not None else self._recipe_version)
        if not aid or tier_value is None or not version:
            return False
        with self._lock:
            entry = self._entries.get((aid, recipe, tier_value))
            return bool(entry is not None and entry.content_version == version)

    def read_payload(self, entry: ImagePreviewCacheEntry | dict | None) -> bytes | None:
        """读取并校验条目字节：大小不符/缺失（损坏）→ 删条目+文件，返回 None（可重建）。"""
        if entry is None:
            return None
        filename = getattr(entry, "file", None)
        expected_size = getattr(entry, "size", None)
        if filename is None and isinstance(entry, dict):
            filename = entry.get("file")
            expected_size = entry.get("size")
        path = self._path_for(filename)
        size_int = _int_field(expected_size)
        # 锁顺序固定为 _store_lock → _lock（与 store/cleanup/invalidate 一致），避免与并发
        # store 交叉时死锁或误删同键刚写入的新文件。
        if path is None or size_int is None or size_int <= 0 or size_int > self._max_payload_bytes:
            with self._store_lock, self._lock:
                self._counters["read_errors"] += 1
                self._drop_by_file_locked(str(filename or ""))
            return None
        try:
            data = path.read_bytes()
        except OSError:
            with self._store_lock, self._lock:
                self._counters["read_errors"] += 1
                self._drop_by_file_locked(str(filename))
            return None
        if len(data) != size_int or size_int > self._max_payload_bytes:
            with self._store_lock, self._lock:
                self._counters["read_errors"] += 1
                self._counters["corrupt_removed"] += 1
                self._drop_by_file_locked(str(filename))
                self._persist_locked()
            logger.warning("image preview cache payload corrupt; entry removed for rebuild")
            return None
        return data

    def _drop_by_file_locked(self, filename: str) -> int:
        with self._store_lock:
            keys = [key for key, entry in self._entries.items() if entry.file == filename]
            removed = 0
            for key in keys:
                if self._drop_locked(key, delete_file=True) is not None:
                    removed += 1
            if removed:
                self._dirty = True
                self._persist_locked()
            elif filename:
                # 索引里没有但文件还在（孤儿/损坏）：删掉它（同名文件刚被并发写入时
                # 索引已有新条目 → keys 非空，不会走到这里误删新文件）。
                self._unlink_quiet(self._path_for(filename))
            return removed

    def store(self, key: Any, result: Any) -> ImagePreviewCacheEntry | None:
        """原子写入一份派生预览并更新索引/LRU。失败返回 None（不留临时文件/不污染索引）。"""
        with self._store_lock:
            return self._store_locked(key, result)

    def _store_locked(self, key: Any, result: Any) -> ImagePreviewCacheEntry | None:
        try:
            attachment_id = str(getattr(key, "attachment_id", "") or "")
            content_version = str(getattr(key, "content_version", "") or "")
            recipe_version = str(getattr(key, "recipe_version", "") or "")
            tier = _int_field(getattr(key, "tier", None))
            media_type = normalize_preview_media_type(getattr(result, "media_type", ""))
            payload = getattr(result, "payload", None)
            if not isinstance(payload, (bytes, bytearray, memoryview)):
                alt = getattr(result, "payload_bytes", None)
                if isinstance(alt, (bytes, bytearray, memoryview)):
                    payload = alt
            if not attachment_id or not content_version or not recipe_version or tier is None or tier <= 0:
                raise ValueError("invalid preview cache key")
            if not isinstance(payload, (bytes, bytearray, memoryview)):
                raise ValueError("preview payload must be bytes")
            data = bytes(payload)
            size = len(data)
            if size <= 0 or size > self._max_payload_bytes or size > self.max_bytes:
                raise ValueError("preview payload size out of bounds")
            original_width = _int_field(getattr(result, "original_width", None))
            original_height = _int_field(getattr(result, "original_height", None))
            original_bytes = _int_field(getattr(result, "original_bytes", None))
            preview_width = _int_field(getattr(result, "preview_width", None))
            preview_height = _int_field(getattr(result, "preview_height", None))
            if (
                original_width is None
                or original_height is None
                or original_bytes is None
                or preview_width is None
                or preview_height is None
                or original_width <= 0
                or original_height <= 0
                or original_bytes < 0
                or preview_width <= 0
                or preview_height <= 0
            ):
                raise ValueError("invalid preview dimensions")
        except (TypeError, ValueError):
            with self._lock:
                self._counters["store_failures"] += 1
            return None

        filename = preview_cache_filename(
            attachment_id, content_version, recipe_version, tier, media_type
        )
        final_path = self.cache_dir / filename
        tmp_path: Path | None = None
        payload_written = False
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_dir / self._tmp_name(".bin.part")
            with open(tmp_path, "wb") as handle:
                handle.write(data)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, final_path)
            tmp_path = None
            payload_written = True
        except OSError:
            self._unlink_quiet(tmp_path)
            with self._lock:
                self._counters["store_failures"] += 1
            logger.warning("image preview cache payload write failed")
            return None

        try:
            with self._lock:
                key_tuple = (attachment_id, recipe_version, tier)
                previous = self._entries.get(key_tuple)
                now_ns = self._now_ns()
                entry = ImagePreviewCacheEntry(
                    file=filename,
                    attachment_id=attachment_id,
                    content_version=content_version,
                    recipe_version=recipe_version,
                    tier=tier,
                    media_type=media_type,
                    original_width=original_width,
                    original_height=original_height,
                    original_bytes=original_bytes,
                    preview_width=preview_width,
                    preview_height=preview_height,
                    size=size,
                    last_used_ns=now_ns,
                )
                if previous is not None and previous.file != filename:
                    # 同 (附件, recipe, tier) 的新版本替换旧版本：删旧文件、不占双份空间
                    self._unlink_quiet(self._path_for(previous.file))
                    self._counters["replaced"] += 1
                    self._counters["replaced_bytes"] += int(previous.size)
                self._entries[key_tuple] = entry
                self._recompute_bytes_locked()
                if self._bytes > self.max_bytes:
                    self._evict_to_fit_locked(protect={key_tuple})
                self._counters["stores"] += 1
                self._dirty = True
                self._persist_locked()
                return entry
        except Exception:  # noqa: BLE001 - 索引更新绝不让调用方带着半写状态返回
            if payload_written:
                self._unlink_quiet(final_path)
            with self._lock:
                self._counters["store_failures"] += 1
            logger.warning("image preview cache index update failed")
            return None

    def touch(self, attachment_id: str, tier: int, *, recipe_version: str | None = None) -> ImagePreviewCacheEntry | None:
        """命中后更新内存 LRU 时间；不逐次写盘（按阈值轻量落盘）。"""
        aid = str(attachment_id or "")
        tier_value = _int_field(tier)
        recipe = str(recipe_version if recipe_version is not None else self._recipe_version)
        if not aid or tier_value is None:
            return None
        with self._lock:
            entry = self._entries.get((aid, recipe, tier_value))
            if entry is None:
                return None
            now_ns = self._now_ns()
            updated = ImagePreviewCacheEntry(
                file=entry.file,
                attachment_id=entry.attachment_id,
                content_version=entry.content_version,
                recipe_version=entry.recipe_version,
                tier=entry.tier,
                media_type=entry.media_type,
                original_width=entry.original_width,
                original_height=entry.original_height,
                original_bytes=entry.original_bytes,
                preview_width=entry.preview_width,
                preview_height=entry.preview_height,
                size=entry.size,
                last_used_ns=now_ns,
            )
            self._entries[(aid, recipe, tier_value)] = updated
            self._counters["touches"] += 1
            self._touch_ops += 1
            self._dirty = True
            self._maybe_persist_locked(now_ns)
            return updated

    def invalidate_attachment(self, attachment_id: str) -> int:
        """删除该附件的全部 recipe/档位条目与磁盘文件；返回删除条目数。"""
        aid = str(attachment_id or "")
        with self._store_lock, self._lock:
            self._counters["invalidate_calls"] += 1
            if not aid:
                return 0
            keys = [key for key in self._entries if key[0] == aid]
            removed = 0
            for key in keys:
                if self._drop_locked(key, delete_file=True) is not None:
                    removed += 1
            if removed:
                self._counters["invalidations"] += removed
                self._dirty = True
                self._persist_locked()
            return removed

    def cleanup_on_startup(self, existing_ids: Iterable[str] | set[str]) -> dict:
        """启动清理：仅缓存目录。清 .tmp-*、旧 recipe、无附件条目、孤儿 .bin、超限 LRU。

        existing_ids 是当前数据库里存在的附件 id 集合；不读取任何原始材料、不扫描历史附件生成。
        返回本次清理的计数摘要（不含路径/令牌）。
        """
        ids = {str(item) for item in (existing_ids or ()) if str(item)}
        with self._store_lock, self._lock:
            removed_old_recipe = 0
            removed_no_attachment = 0
            removed_missing = 0
            temp_removed = 0
            orphans_removed = 0
            evicted = 0
            try:
                children = list(self.cache_dir.iterdir())
            except OSError:
                children = []
            # 1) 临时文件（写入中崩溃遗留 / manifest 临时）
            for child in children:
                try:
                    is_file = child.is_file()
                except OSError:
                    is_file = False
                if is_file and child.name.startswith(TEMP_PREFIX):
                    if self._unlink_quiet(child):
                        temp_removed += 1
            # 2) 旧 recipe / 无附件 / 文件已丢失条目
            for key, entry in list(self._entries.items()):
                if entry.recipe_version != self._recipe_version:
                    self._entries.pop(key, None)
                    self._unlink_quiet(self._path_for(entry.file))
                    removed_old_recipe += 1
                    continue
                if entry.attachment_id not in ids:
                    self._entries.pop(key, None)
                    self._unlink_quiet(self._path_for(entry.file))
                    removed_no_attachment += 1
                    continue
                path = self._path_for(entry.file)
                if path is None or not path.is_file():
                    self._entries.pop(key, None)
                    removed_missing += 1
            self._recompute_bytes_locked()
            # 3) 孤儿 .bin（索引里没有引用：坏 manifest/崩溃/旧版本遗留）
            referenced = {entry.file for entry in self._entries.values()}
            for child in children:
                try:
                    is_file = child.is_file()
                except OSError:
                    is_file = False
                if is_file and child.name.endswith(".bin") and child.name not in referenced:
                    if self._unlink_quiet(child):
                        orphans_removed += 1
            # 4) 上限
            if self._bytes > self.max_bytes:
                evicted = self._evict_to_fit_locked()
            changed = bool(
                removed_old_recipe
                or removed_no_attachment
                or removed_missing
                or temp_removed
                or orphans_removed
                or evicted
                or self._dirty
            )
            self._counters["temp_cleaned"] += temp_removed
            self._counters["cleanup_removed"] += (
                removed_old_recipe + removed_no_attachment + removed_missing
            )
            self._counters["orphans_removed"] += orphans_removed
            self._counters["missing_files_removed"] += removed_missing
            if changed:
                self._dirty = True
                self._persist_locked()
            summary = {
                "entries": len(self._entries),
                "bytes": int(self._bytes),
                "temp_cleaned": temp_removed,
                "old_recipe_removed": removed_old_recipe,
                "no_attachment_removed": removed_no_attachment,
                "missing_files_removed": removed_missing,
                "orphans_removed": orphans_removed,
                "evicted": evicted,
            }
            return summary

    def stats(self) -> dict:
        """只读统计快照（不含路径/令牌/文件名）。"""
        with self._lock:
            out: dict[str, Any] = {
                "entries": len(self._entries),
                "bytes": int(self._bytes),
                "max_bytes": int(self.max_bytes),
                "recipe_version": self._recipe_version,
                "dirty": bool(self._dirty),
            }
            out.update({key: int(value) for key, value in self._counters.items()})
            return out

    def snapshot(self) -> dict:
        """诊断快照：stats + 安全条目列表（file 仅为缓存目录内哈希 basename）。"""
        with self._lock:
            stats = {
                "entries": len(self._entries),
                "bytes": int(self._bytes),
                "max_bytes": int(self.max_bytes),
                "recipe_version": self._recipe_version,
                "dirty": bool(self._dirty),
            }
            stats.update({key: int(value) for key, value in self._counters.items()})
            entries = [
                entry.to_dict()
                for entry in sorted(
                    self._entries.values(),
                    key=lambda e: (e.attachment_id, e.recipe_version, e.tier),
                )
            ]
            return {"stats": stats, "entries": entries}

    def close(self) -> None:
        """收尾：把内存里延迟的 touch 落盘（幂等；不删除缓存数据）。"""
        with self._lock:
            if self._dirty:
                self._persist_locked()
