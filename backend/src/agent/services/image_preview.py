"""按需多清晰度图片预览生成（Phase 4A2 契约 3.2）。

纯生成模块：只接收不可变源字节 + 档位，返回不可变预览数据。
不读写数据库/文件、不创建线程或缓存；缓存、调度与权限由上层模块负责。
"""

from __future__ import annotations

import hashlib
import io
import re
import threading
import warnings
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageOps

# ---------------------------------------------------------------------------
# 冻结常量
# ---------------------------------------------------------------------------

IMAGE_PREVIEW_TIERS: tuple[int, ...] = (64, 128, 256, 512, 1024, 2048)
IMAGE_PREVIEW_DEFAULT_TIER: int = 512

#: recipe 版本（不透明 ASCII 令牌，可直接进缓存键与 X-QIO-Preview-Recipe 响应头）。
#: 语义：EXIF 转正（exif_transpose）→ 以最长边为上限等比缩小 → 含 alpha 或不透明图形用 PNG optimize，
#: 其余不透明位图用 JPEG quality=85 optimize → 输出去元数据。改动以上任一语义都必须升版本。
IMAGE_PREVIEW_RECIPE_VERSION: str = "pil-png-opt-jpeg-q85-exif-transpose-longest-edge-v1"

#: 解码前允许的最大源像素总数（低于 Pillow 默认解压炸弹阈值，不依赖关闭保护）。
IMAGE_PREVIEW_MAX_SOURCE_PIXELS: int = 50_000_000
#: 解码前按模式估算的源位图内存上限（RGBA 4 字节/像素 × 50M = 200MB；本上限 160 MiB 更保守）。
IMAGE_PREVIEW_MAX_DECODE_BYTES: int = 160 * 1024 * 1024  # 160 MiB
#: 源字节上限（与前端 A1 的 24,000,000 字节上限一致）。
IMAGE_PREVIEW_MAX_BYTES: int = 24_000_000
#: 预览输出字节上限（契约 3.2）。
IMAGE_PREVIEW_MAX_PAYLOAD_BYTES: int = 24_000_000
#: 不透明照片类输出 JPEG 的质量。
IMAGE_PREVIEW_JPEG_QUALITY: int = 85

#: 不透明非 JPEG 位图在源图有界采样颜色数不超过它时保持 PNG（文字/线条/图标/截图清晰无伪影），
#: 超过时按照片处理输出 JPEG。
IMAGE_PREVIEW_PNG_MAX_COLORS: int = 4096

#: 固定原因码（全部为不含路径/令牌的短 ASCII 令牌；上层只据此判定 202 unavailable / 失败）。
IMAGE_PREVIEW_REASON_CODES: frozenset[str] = frozenset(
    {
        "invalid_tier",
        "invalid_recipe",
        "invalid_payload",
        "invalid_key",
        "empty_payload",
        "source_too_large",
        "invalid_format",
        "corrupt",
        "invalid_dimensions",
        "too_many_pixels",
        "decode_budget",
        "animated",
        "unavailable",
        "cancelled",
        "encode_failed",
        "too_large",
        "generation_failed",
    }
)

#: 小图不生成冗余预览、动画不可靠处理：上层据此回退原图（202 status=unavailable）。
IMAGE_PREVIEW_FALLBACK_REASONS: frozenset[str] = frozenset({"unavailable", "animated"})

# 只接受这几种真实位图格式；不把 Pillow 的全部插件（EPS/TIFF/ICO/MPO 等）暴露给不可信字节。
_SUPPORTED_FORMATS: tuple[str, ...] = ("JPEG", "PNG", "WEBP", "GIF", "BMP")
_FORMAT_MEDIA_TYPES: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
}
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_ORIENTATION_SWAPS: tuple[int, ...] = (5, 6, 7, 8)
_RECIPE_RE = re.compile(r"^[A-Za-z0-9._+\-]{1,96}$")
_MEDIA_TYPE_RE = re.compile(r"^image/[a-z0-9][a-z0-9.+\-]{0,60}$")
_DECODABLE_MODES: frozenset[str] = frozenset({"1", "L", "P", "RGB", "RGBA", "CMYK", "YCbCr", "LAB", "HSV", "I", "F", "LA", "PA"})


# ---------------------------------------------------------------------------
# 异常：带固定原因码，不携带原始异常细节（避免路径/令牌泄漏）
# ---------------------------------------------------------------------------


class ImagePreviewError(Exception):
    """图片预览生成失败（reason/code 为固定短令牌，str() 只有该令牌）。"""

    def __init__(self, reason: str = "generation_failed") -> None:
        token = str(reason or "generation_failed").strip() or "generation_failed"
        self.reason: str = token
        self.code: str = token
        super().__init__(token)


class ImagePreviewFailure(ImagePreviewError):
    """契约 3.2 的失败类型；reason 见 IMAGE_PREVIEW_REASON_CODES。"""


def _fail(reason: str) -> ImagePreviewFailure:
    return ImagePreviewFailure(reason)


# ---------------------------------------------------------------------------
# 不可变值对象
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ImagePreviewRequest:
    """一次预览请求的身份（纯数据；不触发 IO）。tier 缺省为 512。"""

    attachment_id: str
    content_version: str
    tier: int = IMAGE_PREVIEW_DEFAULT_TIER


@dataclass(frozen=True, slots=True)
class ImagePreviewSource:
    """不可变的预览源描述（由 probe_image_source 产出，也可用等价字段手工构造）。

    original_width / original_height 是 EXIF 转正后的显示尺寸；payload_bytes 是不可变字节。
    """

    payload_bytes: bytes
    original_width: int = 0
    original_height: int = 0
    original_bytes: int = 0
    media_type: str = ""        # 探测到的源 MIME（image/png 等）
    has_alpha: bool = False
    animated: bool = False
    format: str = ""            # 探测到的源格式（PNG/JPEG/WEBP/GIF/BMP）
    frames: int = 1
    orientation: int = 1        # EXIF Orientation 1..8（已归一化；1=无需转正）
    raw_width: int = 0          # 转正前的存储宽高（0 表示未知/与显示一致）
    raw_height: int = 0
    attachment_id: str = ""     # 可选：generate 构造 Result.key 用（probe 不填）
    content_version: str = ""   # 可选：同上

    def __post_init__(self) -> None:
        payload = self.payload_bytes
        if isinstance(payload, (bytearray, memoryview)):
            object.__setattr__(self, "payload_bytes", bytes(payload))

    @property
    def payload(self) -> bytes:
        """payload_bytes 的别名（只读）。"""
        return self.payload_bytes

    @property
    def width(self) -> int:
        return self.original_width

    @property
    def height(self) -> int:
        return self.original_height


@dataclass(frozen=True, slots=True)
class ImagePreviewKey:
    """缓存键（契约 3.2/3.3）：attachment_id + content_version + recipe_version + tier。"""

    attachment_id: str
    content_version: str
    recipe_version: str
    tier: int


@dataclass(frozen=True, slots=True)
class ImagePreviewResult:
    """一份生成好的预览（不可变）。payload 是输出实际字节（media_type 对应的图像）。"""

    key: ImagePreviewKey
    original_width: int
    original_height: int
    original_bytes: int
    preview_width: int
    preview_height: int
    media_type: str
    payload: bytes

    def __post_init__(self) -> None:
        if isinstance(self.payload, (bytearray, memoryview)):
            object.__setattr__(self, "payload", bytes(self.payload))

    @property
    def payload_bytes(self) -> int:
        """输出字节数（Content-Length / 缓存校验用）。"""
        return len(self.payload)

    @property
    def size_bytes(self) -> int:
        return len(self.payload)

    @property
    def tier(self) -> int:
        return self.key.tier

    @property
    def recipe_version(self) -> str:
        return self.key.recipe_version


# ---------------------------------------------------------------------------
# 档位 / 尺寸 / 缓存身份
# ---------------------------------------------------------------------------


def validate_image_preview_tier(tier: Any) -> int:
    """只接受固定六档（整数，或查询串里等价的无符号十进制字符串）；否则抛 invalid_tier。"""
    value: int | None = None
    if isinstance(tier, bool):
        value = None
    elif isinstance(tier, int):
        value = tier
    elif isinstance(tier, str):
        text = tier.strip()
        if re.fullmatch(r"[0-9]{1,6}", text):
            value = int(text)
    if value is None or value not in IMAGE_PREVIEW_TIERS:
        raise _fail("invalid_tier")
    return int(value)


def preview_dimensions(width: int, height: int, tier: int) -> tuple[int, int]:
    """按契约公式计算预览尺寸（最长边上限，不放大/不裁切/不拉伸）。

    * 返回 (preview_w, preview_h)；原图最长边 <= tier 时原样返回（不放大）。
    * 是否应生成预览（小图抛 unavailable）由 generate_image_preview 判定。
    """
    if isinstance(width, bool) or isinstance(height, bool):
        raise _fail("invalid_dimensions")
    if not isinstance(width, int) or not isinstance(height, int):
        raise _fail("invalid_dimensions")
    if width <= 0 or height <= 0:
        raise _fail("invalid_dimensions")
    tier_value = validate_image_preview_tier(tier)
    longest = max(width, height)
    if longest <= tier_value:
        return int(width), int(height)
    scale = min(1.0, float(tier_value) / float(longest))
    preview_w = min(tier_value, max(1, int(round(width * scale))))
    preview_h = min(tier_value, max(1, int(round(height * scale))))
    return int(preview_w), int(preview_h)


def _normalize_output_media_type(value: Any) -> str:
    """输出 media_type 只取纯 image/* 令牌（与缓存层口径一致；缺失/非法降为 octet-stream）。"""
    raw = str(value or "").strip().lower()
    if ";" in raw:
        raw = raw.split(";", 1)[0].strip()
    if _MEDIA_TYPE_RE.match(raw):
        return raw
    return "application/octet-stream"


def preview_cache_identity(
    key: ImagePreviewKey | ImagePreviewResult | str | None = None,
    content_version: str | None = None,
    recipe_version: str | None = None,
    tier: int | None = None,
    media_type: str = "",
    *,
    attachment_id: str | None = None,
    recipe: str | None = None,
) -> str:
    """契约 3.3 的磁盘文件名：sha256("id|version|recipe|tier|media_type") + ".bin"。

    支持调用形式：
    preview_cache_identity(key, media_type="image/jpeg")
    preview_cache_identity(result)                      # 使用 result.key + result.media_type
    preview_cache_identity("att", "ver", recipe, 512, "image/jpeg")
    preview_cache_identity(attachment_id="att", content_version="ver",
                           recipe_version=recipe, tier=512, media_type="image/jpeg")

    media_type 按缓存层同一规则归一化（纯 image/*；空/非法 → application/octet-stream）。
    键里绝不包含原始文件名/路径/令牌（调用方只应传不透明 attachment_id 与版本）。
    """
    result_media: str | None = None
    key_obj: ImagePreviewKey | None = None
    if isinstance(key, ImagePreviewResult):
        if content_version is not None or recipe_version is not None or tier is not None:
            raise _fail("invalid_key")
        key_obj = key.key
        result_media = key.media_type
    elif isinstance(key, ImagePreviewKey):
        key_obj = key
        # 兼容 preview_cache_identity(key, "image/jpeg")：key 已自带版本，第二个位置参数只可能是 media_type
        if (
            isinstance(content_version, str)
            and recipe_version is None
            and tier is None
            and not media_type
        ):
            media_type = content_version
            content_version = None
        elif content_version is not None or recipe_version is not None or tier is not None:
            raise _fail("invalid_key")
    elif isinstance(key, str):
        attachment_id = key
    elif key is not None:
        raise _fail("invalid_key")

    if key_obj is not None:
        att = str(key_obj.attachment_id)
        version = str(key_obj.content_version)
        recipe_value = str(key_obj.recipe_version)
        tier_value_raw: Any = key_obj.tier
    else:
        att = str(attachment_id if attachment_id is not None else "")
        version = str(content_version if content_version is not None else "")
        recipe_value = str(
            recipe_version
            if recipe_version is not None
            else (recipe if recipe is not None else IMAGE_PREVIEW_RECIPE_VERSION)
        )
        tier_value_raw = tier
    tier_value = validate_image_preview_tier(tier_value_raw)
    if not media_type and result_media is not None:
        media_type = result_media
    normalized_media = _normalize_output_media_type(media_type)
    material = "|".join([att, version, recipe_value, str(tier_value), normalized_media])
    return hashlib.sha256(material.encode("utf-8")).hexdigest() + ".bin"


# ---------------------------------------------------------------------------
# 安全探测（只读头/懒打开；不做完整像素解码）
# ---------------------------------------------------------------------------


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is None:
        return
    is_set = getattr(cancel, "is_set", None)
    if callable(is_set):
        try:
            if bool(is_set()):
                raise _fail("cancelled")
        except ImagePreviewFailure:
            raise
        except Exception:  # noqa: BLE001 - 坏掉的取消对象按未取消处理，不让它变成别的错误
            return


def _sniff_format(payload: bytes) -> str | None:
    if payload.startswith(_PNG_SIGNATURE):
        return "PNG"
    if payload[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if payload[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "WEBP"
    if payload[:2] == b"BM":
        return "BMP"
    return None


def _check_dims(width: Any, height: Any) -> tuple[int, int]:
    if isinstance(width, bool) or isinstance(height, bool):
        raise _fail("invalid_dimensions")
    if not isinstance(width, int) or not isinstance(height, int):
        raise _fail("invalid_dimensions")
    if width <= 0 or height <= 0:
        raise _fail("invalid_dimensions")
    # 单个方向超过总像素预算时乘积必然超限；先按方向挡掉，避免异常大数参与后续计算
    if width > IMAGE_PREVIEW_MAX_SOURCE_PIXELS or height > IMAGE_PREVIEW_MAX_SOURCE_PIXELS:
        raise _fail("too_many_pixels")
    if width * height > IMAGE_PREVIEW_MAX_SOURCE_PIXELS:
        raise _fail("too_many_pixels")
    return width, height


def _precheck_header_dimensions(payload: bytes, fmt: str) -> None:
    """在 Pillow 打开前先从可信位图头读出宽高并校验（挡掉 0/负尺寸与超大像素炸弹）。"""
    if fmt == "PNG":
        if len(payload) < 24:
            raise _fail("corrupt")
        length = int.from_bytes(payload[8:12], "big")
        if payload[12:16] != b"IHDR" or length != 13:
            raise _fail("corrupt")
        width = int.from_bytes(payload[16:20], "big")
        height = int.from_bytes(payload[20:24], "big")
        _check_dims(int(width), int(height))
    elif fmt == "GIF":
        if len(payload) < 10:
            raise _fail("corrupt")
        width = int.from_bytes(payload[6:8], "little")
        height = int.from_bytes(payload[8:10], "little")
        _check_dims(int(width), int(height))
    elif fmt == "BMP":
        if len(payload) < 26:
            raise _fail("corrupt")
        dib_size = int.from_bytes(payload[14:18], "little")
        if dib_size == 12:
            width = int.from_bytes(payload[18:20], "little")
            height = int.from_bytes(payload[20:22], "little")
        elif dib_size >= 40:
            width = int.from_bytes(payload[18:22], "little", signed=True)
            height = int.from_bytes(payload[22:26], "little", signed=True)
        else:
            raise _fail("corrupt")
        _check_dims(int(width), abs(int(height)))
    # JPEG/WEBP 的宽高由 Pillow 解析后统一校验（见 _open_validated）


def _estimate_decode_bytes(width: int, height: int, mode: str) -> int:
    """按 Pillow 模式估算完整解码所需源位图内存（宁保守不低估）。"""
    normalized = str(mode or "").upper()
    if normalized in ("1", "L", "P"):
        per_pixel = 1
    elif normalized in ("LA", "PA", "LA;16", "I;16", "I;16L", "I;16B", "I;16N"):
        per_pixel = 2
    elif normalized in ("RGB", "YCBCR", "LAB", "HSV", "RGB;16"):
        per_pixel = 3
    else:
        # RGBA/RGBX/CMYK/I/F/RGBa 等：按 4 字节（或更多）宽松估计
        per_pixel = 4
    return int(width) * int(height) * per_pixel


def _read_orientation(img: Image.Image) -> int:
    try:
        exif = img.getexif()
        if not exif:
            return 1
        value = exif.get(0x0112, 1)
        orientation = int(value)
        return orientation if 1 <= orientation <= 8 else 1
    except Exception:  # noqa: BLE001 - 坏 EXIF 只当作无方向，不让它绕过其他检查
        return 1


def _has_alpha_channel(img: Image.Image) -> bool:
    mode = str(getattr(img, "mode", "") or "")
    if mode in ("RGBA", "RGBa", "LA", "PA", "La"):
        return True
    try:
        if bool(getattr(img, "has_transparency_data", False)):
            return True
    except Exception:  # noqa: BLE001
        pass
    info = getattr(img, "info", None)
    return isinstance(info, dict) and "transparency" in info


def _is_animated_image(img: Image.Image) -> bool:
    try:
        if bool(getattr(img, "is_animated", False)):
            return True
    except Exception:  # noqa: BLE001 - 数不清帧数时保守按动画回退
        return True
    try:
        frames = getattr(img, "n_frames", 1)
        if frames is not None and int(frames) > 1:
            return True
    except Exception:  # noqa: BLE001
        return True
    return False


def _open_validated(payload: bytes) -> Image.Image:
    """魔数/头部校验 → Pillow 懒打开（仅白名单格式）→ 宽高/像素/动画/解码内存校验。

    返回尚未完整解码的 Image；调用方负责 close()。任何失败只抛 ImagePreviewFailure。
    """
    fmt = _sniff_format(payload)
    if fmt is None:
        raise _fail("invalid_format")
    _precheck_header_dimensions(payload, fmt)
    img: Image.Image | None = None
    try:
        with warnings.catch_warnings():
            # Pillow 的解压炸弹告警升级为异常（绝不关闭保护 / 不把 MAX_IMAGE_PIXELS 设为 None）
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(io.BytesIO(payload), formats=list(_SUPPORTED_FORMATS))
        actual_format = str(img.format or "").upper()
        if actual_format not in _SUPPORTED_FORMATS:
            raise _fail("invalid_format")
        if actual_format != fmt:
            raise _fail("corrupt")
        width, height = img.size
        _check_dims(int(width), int(height))
        if _is_animated_image(img):
            raise _fail("animated")
        mode = str(img.mode or "")
        if _estimate_decode_bytes(int(width), int(height), mode) > IMAGE_PREVIEW_MAX_DECODE_BYTES:
            raise _fail("decode_budget")
        return img
    except ImagePreviewFailure:
        if img is not None:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        if img is not None:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass
        raise _fail("too_many_pixels") from None
    except MemoryError:
        if img is not None:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass
        raise _fail("decode_budget") from None
    except Exception:  # noqa: BLE001 - Pillow 各种损坏抛的 OSError/ValueError/SyntaxError/struct.error…
        if img is not None:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass
        raise _fail("corrupt") from None


def probe_image_source(
    payload: Any,
    original_bytes: int | None = None,
    media_type: str = "",
) -> ImagePreviewSource:
    """只读头部/懒打开地探测源：不完整解码，不写任何文件/缓存/DB。

    * payload：不可变源字节（bytes；bytearray/memoryview 会转成 bytes 副本）。
    * original_bytes：原始附件的完整字节数（缺省/0 = len(payload)；必须 >= len(payload) 且不得超上限）。
    * media_type：调用方的 MIME 提示（不信任；实际格式/媒体类型由魔数与 Pillow 判定）。

    动画 GIF/WebP/APNG → ImagePreviewFailure("animated")；损坏/非法格式/非法尺寸/超限/预算超限
    均抛带固定 reason 的 ImagePreviewFailure。original_width/height 是 EXIF 转正后的显示尺寸。
    """
    failure_reason: str | None = None
    try:
        return _probe_impl(payload, original_bytes=original_bytes, media_type=media_type)
    except ImagePreviewFailure as exc:
        failure_reason = str(exc.reason)
    except MemoryError:
        failure_reason = "decode_budget"
    except Exception:  # noqa: BLE001 - 探测失败绝不把原始异常/路径细节带出去
        failure_reason = "corrupt"
    # 在 except 块外重新抛出：不携带原始异常作为 __context__/__cause__，原始消息/路径不泄漏。
    raise ImagePreviewFailure(failure_reason or "corrupt")


def _probe_impl(payload: Any, *, original_bytes: int | None, media_type: str) -> ImagePreviewSource:
    if isinstance(payload, (bytearray, memoryview)):
        payload = bytes(payload)
    if not isinstance(payload, bytes):
        raise _fail("invalid_payload")
    actual = len(payload)
    if actual <= 0:
        raise _fail("empty_payload")
    if actual > IMAGE_PREVIEW_MAX_BYTES:
        raise _fail("source_too_large")
    if original_bytes is None or original_bytes == 0:
        declared = actual
    else:
        if isinstance(original_bytes, bool) or not isinstance(original_bytes, int):
            raise _fail("invalid_payload")
        if original_bytes < 0 or original_bytes < actual:
            raise _fail("invalid_payload")
        if original_bytes > IMAGE_PREVIEW_MAX_BYTES:
            raise _fail("source_too_large")
        declared = original_bytes
    img: Image.Image | None = None
    try:
        img = _open_validated(payload)
        actual_format = str(img.format or "").upper()
        raw_width, raw_height = int(img.size[0]), int(img.size[1])
        orientation = _read_orientation(img)
        if orientation in _ORIENTATION_SWAPS:
            display_width, display_height = raw_height, raw_width
        else:
            display_width, display_height = raw_width, raw_height
        has_alpha = _has_alpha_channel(img)
        return ImagePreviewSource(
            payload_bytes=payload,
            original_width=display_width,
            original_height=display_height,
            original_bytes=int(actual),
            media_type=_FORMAT_MEDIA_TYPES.get(actual_format, ""),
            has_alpha=bool(has_alpha),
            animated=False,
            format=actual_format,
            frames=1,
            orientation=int(orientation),
            raw_width=raw_width,
            raw_height=raw_height,
        )
    finally:
        if img is not None:
            try:
                img.close()
            except Exception:  # noqa: BLE001
                pass


# 契约 3.2 的等价名
inspect_image_source = probe_image_source


# ---------------------------------------------------------------------------
# 生成
# ---------------------------------------------------------------------------


def _validate_recipe_version(recipe_version: Any) -> str:
    if not isinstance(recipe_version, str):
        raise _fail("invalid_recipe")
    value = recipe_version.strip()
    if not _RECIPE_RE.match(value):
        raise _fail("invalid_recipe")
    return value


def _color_count_or_none(img: Image.Image, limit: int) -> int | None:
    """返回颜色数；超过 limit 时返回 None（getcolors 自带上限，内存/CPU 有界）。"""
    try:
        colors = img.getcolors(maxcolors=limit + 1)
    except Exception:  # noqa: BLE001 - 数不出颜色按照片处理（JPEG）
        return None
    if colors is None:
        return None
    return len(colors)


def _looks_photographic(img: Image.Image, limit: int) -> bool:
    """按源图的有界采样判断是否照片类（颜色数 > limit）。

    只看缩放后的结果会把低档位照片的 LANCZOS 平均误判成少量颜色而输出 PNG；
    因此改用源图的 NEAREST 采样（最多 256x256，纯内存、CPU 很小）。
    任何数不清/出错的情况保守按照片处理（JPEG）。
    """
    try:
        width, height = int(img.size[0]), int(img.size[1])
        sample_w, sample_h = min(width, 256), min(height, 256)
        sample = img if (sample_w, sample_h) == (width, height) else img.resize((sample_w, sample_h), Image.Resampling.NEAREST)
    except Exception:  # noqa: BLE001
        return True
    try:
        colors = sample.getcolors(maxcolors=limit + 1)
    except Exception:  # noqa: BLE001
        return True
    finally:
        if sample is not img:
            try:
                sample.close()
            except Exception:  # noqa: BLE001
                pass
    return colors is None


def _encode_preview(img: Image.Image, kind: str) -> bytes:
    """把处理好的位图编码成 PNG（optimize）或 JPEG（q=85, optimize），不带任何 info/EXIF。"""
    buf = io.BytesIO()
    failure_reason: str | None = None
    try:
        if kind == "png":
            img.save(buf, format="PNG", optimize=True)
        else:
            img.save(
                buf,
                format="JPEG",
                quality=int(IMAGE_PREVIEW_JPEG_QUALITY),
                optimize=True,
            )
    except Exception:  # noqa: BLE001 - 编码失败只给固定码，不泄漏内部消息
        failure_reason = "encode_failed"
    if failure_reason is not None:
        raise ImagePreviewFailure(failure_reason)
    return buf.getvalue()


def generate_image_preview(
    source: ImagePreviewSource,
    *,
    tier: int,
    cancel: threading.Event | None = None,
    recipe_version: str = IMAGE_PREVIEW_RECIPE_VERSION,
    attachment_id: str | None = None,
    content_version: str | None = None,
) -> ImagePreviewResult:
    """从不可变源字节生成指定档位的预览（纯函数：不碰 DB/文件/线程/缓存）。

    * 最长边 <= tier（或小图不放大）→ ImagePreviewFailure("unavailable")，由上层回退原图；
      是否回退的判定权在上层，本函数绝不返回原图充当预览。
    * EXIF 先转正再缩放；透明通道保留（输出 PNG）；不透明图形/文本优先 PNG，照片输出 JPEG q85。
    * 输出不带 EXIF/GPS/XMP/ICC/注释/文本块；输出字节 > IMAGE_PREVIEW_MAX_PAYLOAD_BYTES → too_large。
    * 取消：在任何重活之前、探测后、完整解码前后、转正/缩放后、编码后都检查 cancel；
      取消抛 ImagePreviewFailure("cancelled")。
    * 所有失败均为 ImagePreviewFailure（固定 reason；不包含原始异常消息/路径）。

    Result.key = ImagePreviewKey(attachment_id, content_version, recipe_version, tier)；
    attachment_id/content_version 可来自参数或 source 上的可选同名字段（缺省 ""），
    上层（缓存/调度器）负责用真实附件 id 与内容版本构造最终缓存键。
    """
    failure_reason: str | None = None
    try:
        return _generate_impl(
            source,
            tier=tier,
            cancel=cancel,
            recipe_version=recipe_version,
            attachment_id=attachment_id,
            content_version=content_version,
        )
    except ImagePreviewFailure as exc:
        failure_reason = str(exc.reason)
    except MemoryError:
        failure_reason = "decode_budget"
    except Exception:  # noqa: BLE001 - 任何意外都收敛成固定失败码，不泄漏原始异常文本
        failure_reason = "generation_failed"
    # 在 except 块外重新抛出：不携带原始异常作为 __context__/__cause__，原始消息/路径不泄漏。
    raise ImagePreviewFailure(failure_reason or "generation_failed")


def _generate_impl(
    source: Any,
    *,
    tier: Any,
    cancel: threading.Event | None,
    recipe_version: Any,
    attachment_id: str | None,
    content_version: str | None,
) -> ImagePreviewResult:
    _check_cancel(cancel)
    if not isinstance(source, ImagePreviewSource):
        raise _fail("invalid_payload")
    tier_value = validate_image_preview_tier(tier)
    recipe = _validate_recipe_version(recipe_version)
    if bool(getattr(source, "animated", False)):
        raise _fail("animated")
    raw_payload = source.payload_bytes
    if isinstance(raw_payload, (bytearray, memoryview)):
        raw_payload = bytes(raw_payload)
    if not isinstance(raw_payload, bytes):
        raise _fail("invalid_payload")
    declared_original = source.original_bytes
    if declared_original is None or declared_original == 0:
        declared_original = None
    _check_cancel(cancel)
    # 不信任 source 上的宽高/alpha/format 等描述：从真实字节重新探测后再用。
    probed = probe_image_source(
        raw_payload,
        original_bytes=declared_original,
        media_type=str(source.media_type or ""),
    )
    _check_cancel(cancel)
    display_width = int(probed.original_width)
    display_height = int(probed.original_height)
    if max(display_width, display_height) <= tier_value:
        # 小图不放大、不生成冗余预览：上层合法回退原图
        raise _fail("unavailable")
    preview_w, preview_h = preview_dimensions(display_width, display_height, tier_value)
    _check_cancel(cancel)

    img: Image.Image | None = None
    converted: Image.Image | None = None
    resized: Image.Image | None = None
    pixel_buffer: Image.Image | None = None
    try:
        img = _open_validated(raw_payload)
        _check_cancel(cancel)
        try:
            img.load()
        except ImagePreviewFailure:
            raise
        except MemoryError:
            raise _fail("decode_budget") from None
        except Exception:  # noqa: BLE001 - 截断/损坏的像素流
            raise _fail("corrupt") from None
        _check_cancel(cancel)

        # EXIF 方向转正（原地，避免大图复制）；转正后再缩放/编码，并清空所有原图信息。
        try:
            ImageOps.exif_transpose(img, in_place=True)
        except ImagePreviewFailure:
            raise
        except Exception:  # noqa: BLE001 - 坏 EXIF 或转正失败
            raise _fail("corrupt") from None
        _check_cancel(cancel)
        if int(img.size[0]) != display_width or int(img.size[1]) != display_height:
            raise _fail("corrupt")

        alpha = bool(_has_alpha_channel(img) or probed.has_alpha)
        original_mode = str(img.mode or "")
        if alpha:
            target_mode = "RGBA"
        elif original_mode == "L":
            target_mode = "L"
        else:
            target_mode = "RGB"

        if str(img.mode or "") == target_mode:
            converted = img
        else:
            try:
                converted = img.convert(target_mode)
            except ImagePreviewFailure:
                raise
            except Exception:  # noqa: BLE001
                raise _fail("encode_failed") from None
        # 解码器只允许产生有限的一组像素模式；其余（或 PixelAccess 才报错的坏流）按损坏处理。
        pixel_mode = str(converted.mode or "")
        if pixel_mode not in _DECODABLE_MODES:
            raise _fail("corrupt")
        allowed_target = {"L": ("L",), "RGB": ("RGB", "L"), "RGBA": ("RGBA", "RGB", "L", "LA")}[target_mode]
        if pixel_mode not in allowed_target:
            raise _fail("corrupt")
        try:
            converted.load()
        except ImagePreviewFailure:
            raise
        except MemoryError:
            raise _fail("decode_budget") from None
        except Exception:  # noqa: BLE001 - 坏像素流/截断/解码器拒绝
            raise _fail("corrupt") from None
        _check_cancel(cancel)
        pix = converted.load()
        try:
            pixel_buffer = converted
            _ = pix[0, 0]
            if converted.width <= 1 or converted.height <= 1:
                _ = pix[converted.width - 1, converted.height - 1]
            else:
                _ = pix[converted.width - 1, converted.height - 1]
        except ImagePreviewFailure:
            raise
        except MemoryError:
            raise _fail("decode_budget") from None
        except Exception:  # noqa: BLE001 - 像素访问才暴露的坏流
            raise _fail("corrupt") from None
        # 清除所有元数据（EXIF/GPS/XMP/ICC/comment/text/DPI…）：后续 resize 只复制干净 info。
        try:
            converted.info.clear()
            if hasattr(converted, "_exif"):
                converted._exif = None  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        _check_cancel(cancel)
        try:
            resized = converted.resize((preview_w, preview_h), Image.Resampling.LANCZOS)
        except ImagePreviewFailure:
            raise
        except MemoryError:
            raise _fail("decode_budget") from None
        except Exception:  # noqa: BLE001
            raise _fail("encode_failed") from None
        resized.info.clear()
        if hasattr(resized, "_exif"):
            resized._exif = None  # type: ignore[attr-defined]
        if int(resized.size[0]) != preview_w or int(resized.size[1]) != preview_h:
            raise _fail("encode_failed")
        _check_cancel(cancel)

        # 输出格式：透明 → PNG；JPEG 源（不透明）→ JPEG；调色板/灰度/颜色少的图形 → PNG；
        # 其余不透明真彩（照片）→ JPEG q85。
        if alpha:
            kind = "png"
        elif original_mode in ("1", "L", "P"):
            kind = "png"
        elif str(probed.format or "").upper() == "JPEG":
            kind = "jpeg"
        else:
            # 文字/线条/图标/截图类不透明非 JPEG 位图：源图颜色数少 → 保持 PNG 无损清晰；
            # 照片类（源图颜色数多）→ JPEG q85 optimize。
            if _looks_photographic(converted, int(IMAGE_PREVIEW_PNG_MAX_COLORS)):
                kind = "jpeg"
            else:
                kind = "png"

        if kind == "jpeg":
            if resized.mode not in ("RGB", "L"):
                try:
                    fallback = resized.convert("RGB")
                    fallback.info.clear()
                    resized.close()
                    resized = fallback
                except Exception:  # noqa: BLE001
                    raise _fail("encode_failed") from None
        elif resized.mode == "P":
            # PNG 的 P 模式若带 tRNS 会保留透明索引；统一转成 RGBA/RGB 输出，避免调色板透明度泄漏到 PNG 元数据。
            try:
                mode_for_png = "RGBA" if bool(getattr(resized, "has_transparency_data", False)) else "RGB"
                promoted = resized.convert(mode_for_png)
                promoted.info.clear()
                resized.close()
                resized = promoted
            except Exception:  # noqa: BLE001
                raise _fail("encode_failed") from None
        elif resized.mode == "1":
            try:
                promoted = resized.convert("L")
                promoted.info.clear()
                resized.close()
                resized = promoted
            except Exception:  # noqa: BLE001
                raise _fail("encode_failed") from None
        if kind == "png":
            try:
                resized.info.clear()
            except Exception:  # noqa: BLE001
                pass
        output_media_type = "image/png" if kind == "png" else "image/jpeg"
        _check_cancel(cancel)
        payload_out = _encode_preview(resized, kind)
        _check_cancel(cancel)
        if not payload_out:
            raise _fail("encode_failed")
        if len(payload_out) > IMAGE_PREVIEW_MAX_PAYLOAD_BYTES:
            raise _fail("too_large")

        key_attachment = str(attachment_id if attachment_id is not None else source.attachment_id)
        key_version = str(content_version if content_version is not None else source.content_version)
        key = ImagePreviewKey(
            attachment_id=key_attachment,
            content_version=key_version,
            recipe_version=recipe,
            tier=tier_value,
        )
        return ImagePreviewResult(
            key=key,
            original_width=display_width,
            original_height=display_height,
            original_bytes=int(len(raw_payload)),
            preview_width=preview_w,
            preview_height=preview_h,
            media_type=output_media_type,
            payload=bytes(payload_out),
        )
    finally:
        for resource in (resized, pixel_buffer, converted, img):
            if resource is not None:
                try:
                    resource.close()
                except Exception:  # noqa: BLE001
                    pass


__all__ = [
    "IMAGE_PREVIEW_TIERS",
    "IMAGE_PREVIEW_DEFAULT_TIER",
    "IMAGE_PREVIEW_RECIPE_VERSION",
    "IMAGE_PREVIEW_MAX_SOURCE_PIXELS",
    "IMAGE_PREVIEW_MAX_DECODE_BYTES",
    "IMAGE_PREVIEW_MAX_BYTES",
    "IMAGE_PREVIEW_MAX_PAYLOAD_BYTES",
    "IMAGE_PREVIEW_JPEG_QUALITY",
    "IMAGE_PREVIEW_PNG_MAX_COLORS",
    "IMAGE_PREVIEW_REASON_CODES",
    "IMAGE_PREVIEW_FALLBACK_REASONS",
    "ImagePreviewRequest",
    "ImagePreviewSource",
    "ImagePreviewKey",
    "ImagePreviewResult",
    "ImagePreviewError",
    "ImagePreviewFailure",
    "validate_image_preview_tier",
    "preview_dimensions",
    "preview_cache_identity",
    "probe_image_source",
    "inspect_image_source",
    "generate_image_preview",
]
