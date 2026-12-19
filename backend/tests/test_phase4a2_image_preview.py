"""Phase 4A2 Agent A 定向测试：多档位图片预览生成（backend/src/agent/services/image_preview.py）。

覆盖任务十四 A：横/竖/长/超宽、透明（alpha 采样）、EXIF 方向/尺寸/元数据清除、
JPEG/PNG/WebP 有损无损与文字线条清晰、小图不放大/unavailable、损坏/非法尺寸/
超大像素/字节超限、动画回退、六档边界与非档位拒绝、recipe 变化 key、取消、
失败异常安全（固定原因码、无原始异常/路径/令牌泄漏）与纯函数约束（不写文件/不碰 DB）。

只使用 Pillow 构造的小夹具（几百像素），避免大图与高 CPU。
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import io
import struct
import threading
import zlib
from pathlib import Path

import pytest
from PIL import Image, ImageOps
from PIL.PngImagePlugin import PngInfo

from agent.services import image_preview as ip
from agent.services.image_preview import (
    IMAGE_PREVIEW_DEFAULT_TIER,
    IMAGE_PREVIEW_JPEG_QUALITY,
    IMAGE_PREVIEW_MAX_BYTES,
    IMAGE_PREVIEW_MAX_DECODE_BYTES,
    IMAGE_PREVIEW_MAX_PAYLOAD_BYTES,
    IMAGE_PREVIEW_MAX_SOURCE_PIXELS,
    IMAGE_PREVIEW_RECIPE_VERSION,
    IMAGE_PREVIEW_TIERS,
    ImagePreviewError,
    ImagePreviewFailure,
    ImagePreviewKey,
    ImagePreviewRequest,
    ImagePreviewResult,
    ImagePreviewSource,
    generate_image_preview,
    inspect_image_source,
    preview_cache_identity,
    preview_dimensions,
    probe_image_source,
    validate_image_preview_tier,
)

MODULE_PATH = Path(ip.__file__).resolve()


# ---------------------------------------------------------------------------
# 夹具构造（小图；PNG/JPEG/WEBP/GIF/APNG）
# ---------------------------------------------------------------------------


def _encode(img: Image.Image, fmt: str = "PNG", **kwargs) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def _photo(width: int, height: int, seed: int = 0) -> Image.Image:
    """照片状多色噪声（缩放后颜色数远大于 PNG_MAX_COLORS，走 JPEG 路径）；小噪声源上采样，开销很小。"""
    sw, sh = min(width, 320), min(height, 240)
    r = Image.effect_noise((sw, sh), 120).convert("L").resize((width, height), Image.Resampling.BICUBIC)
    g = Image.effect_noise((sw, sh), 120).convert("L").transpose(Image.Transpose.FLIP_LEFT_RIGHT).resize((width, height), Image.Resampling.BICUBIC)
    b = Image.effect_noise((sw, sh), 120).convert("L").transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((width, height), Image.Resampling.BICUBIC)
    if seed:
        r = r.point(lambda v: (v + seed * 37) % 256)
        g = g.point(lambda v: (v + seed * 63) % 256)
        b = b.point(lambda v: (v + seed * 11) % 256)
    return Image.merge("RGB", (r, g, b))


def _flat(width: int, height: int, color=(200, 30, 40), mode: str = "RGB") -> Image.Image:
    return Image.new(mode, (width, height), color)


def _solid_blocks(width: int, height: int, cell: int = 20) -> Image.Image:
    """纯色块图形：与 _cells 相同的少数颜色，但块足够大（缩放后内部像素仍精确为原色）。"""
    img = Image.new("RGB", (width, height), (255, 255, 255))
    px = img.load()
    step = max(1, cell)
    for by in range(0, height, step):
        for bx in range(0, width, step):
            color = (0, 0, 0) if (((bx // step) + (by // step)) % 2 == 0) else (230, 20, 20)
            for y in range(by, min(height, by + step)):
                for x in range(bx, min(width, bx + step)):
                    px[x, y] = color
    return img


def _cells(width: int, height: int, cell: int = 20) -> Image.Image:
    """文字/线条/图标类图形：少量纯色（黑/红/白），颜色数 < PNG_MAX_COLORS。

    色块尺寸是缩放比例的整数倍时（如 400x300 → 256x192，源/目标比 1.5625 不整除；
    因此文字清晰度用「有损/无损」性质验证，而不是要求缩放后仍是精确原色）。
    """
    img = Image.new("RGB", (width, height), (255, 255, 255))
    px = img.load()
    for y in range(0, height, max(1, cell // 2)):
        for x in range(0, width, max(1, cell // 2)):
            px[x, y] = (0, 0, 0) if ((x // cell + y // cell) % 2 == 0) else (230, 20, 20)
    return img


def _exif_with_orientation(orientation: int = 6, *, gps: bool = True) -> Image.Exif:
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = "SecretMakePhase4A2"
    exif[0x0110] = "SecretModelPhase4A2"
    exif[0x0131] = "SecretSoftwarePhase4A2"
    exif[0x013B] = "SecretArtistPhase4A2"
    exif[0x9286] = b"SECRET_USER_COMMENT_PHASE4A2"
    if gps:
        exif[0x8825] = {1: "N", 2: (31.0, 14.0, 0.0), 3: "E", 4: (121.0, 28.0, 0.0)}
    return exif


def _exif_jpeg(width: int, height: int, orientation: int = 6, *, quality: int = 90) -> bytes:
    img = _photo(width, height)
    return _encode(img, "JPEG", quality=quality, exif=_exif_with_orientation(orientation).tobytes())


def _animated_gif(frames: int = 3, size=(120, 80)) -> bytes:
    images = [_flat(size[0], size[1], (40 + i * 60, 20, 30)) for i in range(frames)]
    buf = io.BytesIO()
    images[0].save(buf, format="GIF", save_all=True, append_images=images[1:], duration=60, loop=0)
    return buf.getvalue()


def _animated_webp(frames: int = 3, size=(120, 80)) -> bytes:
    images = [_flat(size[0], size[1], (40 + i * 60, 20, 30)) for i in range(frames)]
    buf = io.BytesIO()
    images[0].save(buf, format="WEBP", save_all=True, append_images=images[1:], duration=80, loop=0)
    return buf.getvalue()


def _animated_apng(frames: int = 3, size=(120, 80)) -> bytes:
    images = [_flat(size[0], size[1], (40 + i * 60, 20, 30), "RGBA") for i in range(frames)]
    buf = io.BytesIO()
    images[0].save(buf, format="PNG", save_all=True, append_images=images[1:], duration=80, loop=0)
    return buf.getvalue()


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def _crafted_png(width: int, height: int) -> bytes:
    """只含 IHDR/IEND 的最小 PNG 头：用来在不解码任何像素的前提下验证尺寸/像素上限。"""
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _png_chunk(b"IEND", b"")
    )


def _source(raw: bytes, *, media_type: str = "", original_bytes: int | None = None) -> ImagePreviewSource:
    return probe_image_source(raw, original_bytes=(len(raw) if original_bytes is None else original_bytes), media_type=media_type)


def _open(payload: bytes, formats=("PNG", "JPEG", "WEBP", "GIF", "BMP")) -> Image.Image:
    img = Image.open(io.BytesIO(payload), formats=list(formats))
    img.load()
    return img


def _failure_reason(callable_, *args, **kwargs) -> str:
    with pytest.raises(ImagePreviewFailure) as info:
        callable_(*args, **kwargs)
    return str(info.value.reason)


# ---------------------------------------------------------------------------
# 1. 冻结常量 / 导出签名 / 纯函数模块约束
# ---------------------------------------------------------------------------


def test_frozen_constants_and_tier_table():
    assert IMAGE_PREVIEW_TIERS == (64, 128, 256, 512, 1024, 2048)
    assert IMAGE_PREVIEW_DEFAULT_TIER == 512
    assert IMAGE_PREVIEW_MAX_PAYLOAD_BYTES == 24_000_000
    assert IMAGE_PREVIEW_MAX_BYTES == 24_000_000
    assert IMAGE_PREVIEW_JPEG_QUALITY == 85
    assert isinstance(IMAGE_PREVIEW_RECIPE_VERSION, str)
    assert IMAGE_PREVIEW_RECIPE_VERSION.isascii() and IMAGE_PREVIEW_RECIPE_VERSION
    # recipe 语义自描述：编码/质量/转正/最长边都必须出现在令牌里
    for token in ("jpeg", "q85", "png", "opt", "exif", "transpose", "longest-edge"):
        assert token in IMAGE_PREVIEW_RECIPE_VERSION.lower(), token
    assert 0 < IMAGE_PREVIEW_MAX_SOURCE_PIXELS <= 89_478_485  # 不高于 Pillow 默认炸弹阈值
    assert 0 < IMAGE_PREVIEW_MAX_DECODE_BYTES <= 1024 * 1024 * 1024
    assert IMAGE_PREVIEW_MAX_DECODE_BYTES >= IMAGE_PREVIEW_MAX_SOURCE_PIXELS * 3


def test_frozen_export_signatures_and_aliases():
    req = ImagePreviewRequest("att_1", "v1", 128)
    assert (req.attachment_id, req.content_version, req.tier) == ("att_1", "v1", 128)
    assert ImagePreviewRequest("att_1", "v1").tier == IMAGE_PREVIEW_DEFAULT_TIER
    key = ImagePreviewKey("att_1", "v1", IMAGE_PREVIEW_RECIPE_VERSION, 128)
    assert (key.attachment_id, key.content_version, key.recipe_version, key.tier) == ("att_1", "v1", IMAGE_PREVIEW_RECIPE_VERSION, 128)
    assert inspect_image_source is probe_image_source
    sig_probe = inspect.signature(probe_image_source)
    assert list(sig_probe.parameters) == ["payload", "original_bytes", "media_type"]
    assert sig_probe.parameters["original_bytes"].default is None
    assert sig_probe.parameters["media_type"].default == ""
    sig_gen = inspect.signature(generate_image_preview)
    params = sig_gen.parameters
    assert list(params)[:4] == ["source", "tier", "cancel", "recipe_version"]
    assert params["tier"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["tier"].default is inspect.Parameter.empty
    assert params["cancel"].default is None
    assert params["recipe_version"].default == IMAGE_PREVIEW_RECIPE_VERSION
    assert issubclass(ImagePreviewFailure, ImagePreviewError)


def test_module_is_pure_generation_only():
    """契约 3.2：纯生成模块，无 DB/文件/线程/缓存；不得关闭 Pillow 解压保护。"""
    source_text = MODULE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source_text)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported <= {"__future__", "hashlib", "io", "re", "threading", "warnings", "dataclasses", "typing", "PIL"}
    for forbidden in ("agent.", "sqlite3", "os", "pathlib", "tempfile", "concurrent", "subprocess", "socket", "time"):
        assert not any(name == forbidden or name.startswith(forbidden) for name in imported), (forbidden, imported)
    # 不关闭/不修改 Pillow 解压保护（只读引用，不赋值）
    assert "MAX_IMAGE_PIXELS =" not in source_text and "MAX_IMAGE_PIXELS=" not in source_text
    assert "LOAD_TRUNCATED_IMAGES" not in source_text
    assert Image.MAX_IMAGE_PIXELS is not None and Image.MAX_IMAGE_PIXELS > 0
    assert callable(Image.DecompressionBombWarning)


# ---------------------------------------------------------------------------
# 2. 尺寸公式：横/竖/长/超宽、六档、不裁切/不拉伸/不放大
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("width", "height", "tier", "expected"),
    [
        (3200, 2400, 512, (512, 384)),      # 横向 4:3
        (2400, 3200, 512, (384, 512)),      # 竖向
        (1000, 200, 512, (512, 102)),       # 长图（很宽）
        (1000, 200, 128, (128, 26)),        # 长图小档
        (200, 1000, 512, (102, 512)),       # 长图（很高）
        (20000, 20, 256, (256, 1)),         # 超宽：高度触底 clamp 到 >=1
        (20, 20000, 256, (1, 256)),         # 超高
        (1001, 1001, 64, (64, 64)),         # 正方
        (513, 513, 512, (512, 512)),        # 刚超过档位
        (65, 65, 64, (64, 64)),
        (512, 512, 512, (512, 512)),        # 恰好等于档位：不放大
        (300, 200, 512, (300, 200)),        # 小图：原样返回
        (1, 2048, 64, (1, 64)),             # 1px 宽长条（宽已最小 1，只缩小高度）
        (4096, 4096, 2048, (2048, 2048)),
        (100, 250, 128, (51, 128)),         # 非 4:3 比例按公式取整
    ],
)
def test_preview_dimensions_contract_formula(width, height, tier, expected):
    assert preview_dimensions(width, height, tier) == expected
    # 复算契约公式，独立于实现
    scale = min(1.0, tier / max(width, height)) if max(width, height) > tier else 1.0
    assert expected == (max(1, round(width * scale)), max(1, round(height * scale)))
    # 最长边 <= tier；不放大小图；只做等比（不裁切/不拉伸）
    assert max(expected) <= tier
    if max(width, height) > tier:
        assert expected[0] <= width and expected[1] <= height, "缩放后两个方向都不放大（不裁切/不拉伸）"
        if width >= 2:
            assert expected[0] < width or width * scale < 1
        if height >= 2:
            assert expected[1] < height or height * scale < 1
        assert expected[0] == width if width == 1 else expected[0] < width
        assert expected[1] == height if height == 1 else expected[1] < height
    else:
        assert expected == (width, height), "小图原样返回（不放大）"


def test_preview_dimensions_preserves_aspect_for_six_tiers():
    width, height = 3200, 2400
    ratio = width / height
    for tier in IMAGE_PREVIEW_TIERS:
        w, h = preview_dimensions(width, height, tier)
        assert max(w, h) == tier
        assert abs((w / h) - ratio) <= 0.02, (tier, w, h)
        assert w <= width and h <= height, "绝不放大"
    # 小档位按比例取整（round half-even 的 Python round 语义，与契约公式一致）
    assert preview_dimensions(width, height, 64) == (64, 48)
    assert preview_dimensions(width, height, 2048) == (2048, 1536)


@pytest.mark.parametrize("tier", list(IMAGE_PREVIEW_TIERS))
def test_six_tiers_generate_bounded_preview(tier):
    raw = _encode(_photo(3200, 2400) if tier >= 1024 else _photo(700, 500, seed=3))
    source = _source(raw, media_type="image/png")
    result = generate_image_preview(source, tier=tier)
    assert result.key.tier == tier
    assert result.media_type == "image/jpeg", "多色照片源（即使 PNG 容器）走有损 JPEG"
    longest = max(result.preview_width, result.preview_height)
    assert longest == tier
    assert (result.preview_width, result.preview_height) == preview_dimensions(source.original_width, source.original_height, tier)
    out = _open(result.payload)
    try:
        assert out.format == "JPEG"
        assert out.size == (result.preview_width, result.preview_height)
        assert len(result.payload) == result.payload_bytes <= IMAGE_PREVIEW_MAX_PAYLOAD_BYTES
    finally:
        out.close()


@pytest.mark.parametrize(
    "tier",
    [-1, 0, 1, 63, 65, 100, 192, 300, 500, 513, 1000, 1023, 1025, 4096, 2047, 2049, 99.0, "512.0", "abc", "", None, True, False, [512]],
)
def test_non_tier_values_rejected(tier):
    with pytest.raises(ImagePreviewFailure) as info:
        validate_image_preview_tier(tier)
    assert info.value.reason == "invalid_tier"
    with pytest.raises(ImagePreviewFailure) as info2:
        preview_dimensions(1000, 1000, tier)
    assert info2.value.reason == "invalid_tier"
    raw = _encode(_photo(700, 500))
    assert _failure_reason(generate_image_preview, _source(raw), tier=tier) == "invalid_tier"


@pytest.mark.parametrize("tier", list(IMAGE_PREVIEW_TIERS))
def test_validate_tier_accepts_exact_six(tier):
    assert validate_image_preview_tier(tier) == tier
    assert validate_image_preview_tier(str(tier)) == tier
    assert isinstance(validate_image_preview_tier(f" {tier} "), int)
    assert type(validate_image_preview_tier(tier)) is int


# ---------------------------------------------------------------------------
# 3. 透明通道：保留 alpha（PNG），采样像素无黑底/白底
# ---------------------------------------------------------------------------


def test_transparent_png_preserves_alpha_and_keeps_pixels_directly():
    img = Image.new("RGBA", (400, 300), (0, 0, 0, 0))  # 全透明底（若丢 alpha 会变黑）
    px = img.load()
    for y in range(120):
        for x in range(200):
            px[x, y] = (20, 140, 250, 255)  # 不透明蓝块（左上）
    raw = _encode(img, "PNG")
    source = _source(raw, media_type="image/png")
    assert source.has_alpha is True
    result = generate_image_preview(source, tier=128)
    assert result.media_type == "image/png"
    assert (result.preview_width, result.preview_height) == (128, 96)
    out = _open(result.payload, formats=("PNG",))
    try:
        assert out.format == "PNG"
        assert out.mode == "RGBA"
        # 右下/透明区域必须仍透明：不能是黑底(0,0,0,255)或白底(255,255,255,255)
        transparent = out.getpixel((out.width - 4, out.height - 4))
        assert transparent[3] == 0, transparent
        # 左上不透明蓝块经 LANCZOS 缩放后中心仍是不透明蓝（不是黑/白）
        opaque = out.getpixel((out.width // 4, out.height // 4))
        assert opaque[3] == 255, opaque
        assert opaque[2] > 200 and opaque[0] < 90, opaque
        # 边界过渡像素保留半透明，而不是被压成实心/或把透明区染黑
        edge = [out.getpixel((x, out.height // 4))[3] for x in range(out.width // 2 - 6, out.width // 2 + 6)]
        assert any(0 < a < 255 for a in edge), edge
    finally:
        out.close()


def test_transparent_supported_containers_keep_alpha():
    """PNG/WebP 透明 → PNG 保留 alpha；调色板透明同样保留。"""
    rgba = _flat(300, 200, (0, 255, 0, 90), "RGBA")
    for fmt, kwargs in (("PNG", {}), ("WEBP", {"lossless": True})):
        raw = _encode(rgba, fmt, **kwargs)
        source = _source(raw)
        assert source.has_alpha is True, fmt
        result = generate_image_preview(source, tier=64)
        assert result.media_type == "image/png", fmt
        assert result.payload.startswith(b"\x89PNG\r\n\x1a\n")
        out = _open(result.payload, formats=("PNG",))
        try:
            assert out.mode == "RGBA"
            r, g, b, a = out.getpixel((out.width // 2, out.height // 2))
            assert a == 90, (fmt, r, g, b, a)
            assert g > 200 and r < 40 and b < 40, (fmt, r, g, b, a)
        finally:
            out.close()
    # palette PNG with transparency index
    pal = Image.new("P", (300, 200))
    pal.putpalette([0, 0, 0, 255, 255, 255, 255, 0, 0] + [0] * 759)
    pal.paste(2, (0, 0, 100, 100))
    raw_pal = _encode(pal, "PNG", transparency=0, optimize=True)
    source = _source(raw_pal)
    assert source.has_alpha is True
    result = generate_image_preview(source, tier=128)
    assert result.media_type == "image/png"
    out = _open(result.payload, formats=("PNG",))
    try:
        assert out.mode == "RGBA"
        assert out.getpixel((out.width - 2, out.height - 2))[3] == 0
        pixel = out.getpixel((out.width // 4, out.height // 4))
        assert pixel[3] == 255 and pixel[0] > 200 and pixel[1] < 40, pixel
    finally:
        out.close()


def test_opaque_jpeg_never_becomes_png_and_tree_has_no_alpha():
    raw = _encode(_photo(400, 300), "JPEG", quality=92)
    source = _source(raw, media_type="image/jpeg")
    assert source.has_alpha is False
    result = generate_image_preview(source, tier=128)
    assert result.media_type == "image/jpeg"
    out = _open(result.payload, formats=("JPEG",))
    try:
        assert out.format == "JPEG" and out.mode == "RGB"
    finally:
        out.close()


# ---------------------------------------------------------------------------
# 4. EXIF：转正方向/显示尺寸/无 EXIF 残留
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("orientation", "expected_size", "expected_corner"),
    [
        # 原图 320x200：红块在左上角（像素 0..100 x 0..100），其余为蓝
        (1, (320, 200), "TL-red"),
        (2, (320, 200), "TR-red"),       # 水平翻转
        (3, (320, 200), "BR-red"),       # 旋转 180
        (4, (320, 200), "BL-red"),       # 垂直翻转
        (5, (200, 320), "TL-red"),       # transpose
        (6, (200, 320), "TR-red"),       # rotate 90 CW（顺时针）
        (7, (200, 320), "BR-red"),       # transverse
        (8, (200, 320), "BL-red"),       # rotate 90 CCW
    ],
)
def test_exif_orientation_is_normalized_before_resize(orientation, expected_size, expected_corner):
    img = Image.new("RGB", (320, 200), (0, 0, 220))
    img.paste((230, 20, 20), (0, 0, 100, 100))  # 左上红块
    raw = _encode(img, "JPEG", quality=95, exif=_exif_with_orientation(orientation, gps=False).tobytes())
    source = _source(raw, media_type="image/jpeg")
    assert (source.original_width, source.original_height) == expected_size
    assert source.orientation == orientation
    result = generate_image_preview(source, tier=128)
    assert (result.original_width, result.original_height) == expected_size
    assert (result.preview_width, result.preview_height) == preview_dimensions(expected_size[0], expected_size[1], 128)
    out = _open(result.payload, formats=("JPEG",))
    try:
        assert out.size == (result.preview_width, result.preview_height)
        w, h = out.size
        probes = {
            "TL-red": out.getpixel((max(1, w // 5), max(1, h // 5))),
            "TR-red": out.getpixel((w - max(2, w // 5), max(1, h // 5))),
            "BL-red": out.getpixel((max(1, w // 5), h - max(2, h // 5))),
            "BR-red": out.getpixel((w - max(2, w // 5), h - max(2, h // 5))),
        }
        r, g, b = probes[expected_corner]
        assert r > 150 and b < 100, (orientation, expected_corner, probes)
        # 与它相反的对角位置必须是蓝色背景（证明方向真的转正了，不是只改了尺寸）
        opposite = {"TL-red": "BR-red", "TR-red": "BL-red", "BL-red": "TR-red", "BR-red": "TL-red"}[expected_corner]
        r2, g2, b2 = probes[opposite]
        assert b2 > 150 and r2 < 100, (orientation, opposite, probes)
    finally:
        out.close()


def test_exif_metadata_never_leaks_into_probe_or_output():
    raw = _exif_jpeg(480, 320, orientation=6)
    assert b"SecretMakePhase4A2" in raw, "装置：源字节必须真的带 EXIF"
    assert b"SecretSoftwarePhase4A2" in raw
    tokens = (b"SecretMakePhase4A2", b"SecretModelPhase4A2", b"SecretSoftwarePhase4A2", b"SecretArtistPhase4A2", b"SECRET_USER_COMMENT_PHASE4A2")
    source = _source(raw, media_type="image/jpeg")
    assert (source.original_width, source.original_height) == (320, 480)  # 显示尺寸 = 转正后
    for tier in (64, 256):
        result = generate_image_preview(source, tier=tier)
        assert result.media_type == "image/jpeg"
        for token in tokens:
            assert token not in result.payload, token
        assert b"Exif\x00\x00" not in result.payload
        assert b"GPS" not in result.payload
        out = _open(result.payload, formats=("JPEG",))
        try:
            assert dict(out.getexif()) == {}, dict(out.getexif())
            assert "exif" not in out.info and "comment" not in out.info and "icc_profile" not in out.info
            assert set(out.info) <= {"jfif", "jfif_version", "jfif_unit", "jfif_density", "dpi"}
        finally:
            out.close()
    # 反证：转正后确实是显示尺寸（若不转正，仍会是 480x320）
    naive = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
    try:
        assert naive.size == (320, 480)
    finally:
        naive.close()


def test_png_text_xmp_icc_and_webp_exif_do_not_leak():
    png_info = PngInfo()
    png_info.add_text("Comment", "SECRET_PNG_COMMENT")
    png_info.add_text("Author", "SECRET_AUTHOR")
    raw = _encode(_photo(360, 240), "PNG", pnginfo=png_info, dpi=(300, 300))
    assert b"SECRET_PNG_COMMENT" in raw and b"SECRET_AUTHOR" in raw
    source = _source(raw)
    result = generate_image_preview(source, tier=128)
    assert result.media_type == "image/jpeg"
    assert b"SECRET_PNG_COMMENT" not in result.payload and b"SECRET_AUTHOR" not in result.payload
    out = _open(result.payload, formats=("JPEG",))
    try:
        assert dict(out.getexif()) == {}
        assert "comment" not in out.info and "text" not in out.info
    finally:
        out.close()
    webp_raw = _encode(_photo(360, 240), "WEBP", quality=90, exif=_exif_with_orientation(1).tobytes())
    assert b"SecretMakePhase4A2" in webp_raw
    webp_source = _source(webp_raw)
    webp_result = generate_image_preview(webp_source, tier=128)
    for token in (b"SecretMakePhase4A2", b"SecretModelPhase4A2", b"SecretSoftwarePhase4A2", b"Exif\x00\x00"):
        assert token not in webp_result.payload, token
    wout = _open(webp_result.payload, formats=("JPEG", "PNG", "WEBP"))
    try:
        assert dict(wout.getexif()) == {}
    finally:
        wout.close()


# ---------------------------------------------------------------------------
# 5. 有损/无损：照片 JPEG q85；透明/图形 PNG optimize；文字线条清晰
# ---------------------------------------------------------------------------


def test_photo_outputs_lossy_jpeg_with_quality_85_and_optimize(monkeypatch):
    raw = _encode(_photo(800, 600), "PNG")
    source = _source(raw, media_type="image/png")
    calls = []
    real_save = Image.Image.save

    def spy_save(self, fp, format=None, **params):
        calls.append((format, dict(params)))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", spy_save)
    result = generate_image_preview(source, tier=256)
    assert result.media_type == "image/jpeg"
    assert len(calls) == 1, calls
    fmt, params = calls[0]
    assert fmt == "JPEG"
    assert params.get("quality") == IMAGE_PREVIEW_JPEG_QUALITY == 85
    assert params.get("optimize") is True
    assert "exif" not in params and "icc_profile" not in params and "comment" not in params and "pnginfo" not in params
    out = _open(result.payload, formats=("JPEG",))
    try:
        assert out.format == "JPEG" and out.mode == "RGB"
        assert out.size == (256, 192)
    finally:
        out.close()


def test_flat_opaque_graphic_and_text_png_stay_png_lossless(monkeypatch):
    # 少量纯色（文字/线条/图标/截图）→ PNG optimize，像素精确保留，避免 JPEG 振铃伪影
    graphic = _solid_blocks(400, 300, cell=40)
    raw_graphic = _encode(graphic, "PNG")
    source_graphic = _source(raw_graphic)
    calls = []
    real_save = Image.Image.save

    def spy_save(self, fp, format=None, **params):
        calls.append((format, dict(params)))
        return real_save(self, fp, format=format, **params)

    monkeypatch.setattr(Image.Image, "save", spy_save)
    result = generate_image_preview(source_graphic, tier=256)
    assert result.media_type == "image/png"
    assert len(calls) == 1 and calls[0][0] == "PNG" and calls[0][1].get("optimize") is True
    out = _open(result.payload, formats=("PNG",))
    try:
        assert out.format == "PNG" and out.size == (256, 192)
        # 无损：主色必须保持精确纯色（无 JPEG 噪声/伪影）；白底由纯色块与 LANCZOS 夹紧保留
        colors = out.getcolors(maxcolors=4096)
        assert colors is not None
        rgb_colors = {color for _, color in colors}
        # 无损 PNG 的像素必须与 Pillow 自身 LANCZOS 结果逐像素一致（不是有损 JPEG 的近似）
        expected_image = _solid_blocks(400, 300, cell=40).resize((256, 192), Image.Resampling.LANCZOS)
        try:
            assert out.convert("RGB").tobytes() == expected_image.tobytes(), "PNG 输出应与无损缩放逐像素一致"
        finally:
            expected_image.close()
        # 纯色块内部经 LANCZOS 后保持精确纯色；过渡色只有少数（PNG 无损、无 JPEG 振铃/块噪声）
        # 注：纯白块在 LANCZOS 夹紧下可能被邻接纯黑边缘的负瓣染成略暗；这里验证「无损」的硬性质：
        assert (0, 0, 0) in rgb_colors and (230, 20, 20) in rgb_colors, sorted(rgb_colors)[:20]
        assert len(rgb_colors) <= 256, f"无损图形应只有纯色/过渡色（无有损噪声），实际 {len(rgb_colors)}"
    finally:
        out.close()
    # 灰度/二值/调色板源同样保持 PNG（不转成有损）
    palette = Image.new("P", (300, 200), 1)
    palette.putpalette([0, 0, 0, 255, 255, 255] + [0] * 762)
    for mode, img in (("1", Image.new("1", (300, 200), 1)), ("L", Image.new("L", (300, 200), 128)), ("P", palette)):
        result = generate_image_preview(_source(_encode(img, "PNG")), tier=128)
        assert result.media_type == "image/png", mode


def test_webp_lossless_and_lossy_inputs_output_expected_format():
    photo_src = _source(_encode(_photo(400, 300), "WEBP", quality=90))
    photo = generate_image_preview(photo_src, tier=128)
    assert photo.media_type == "image/jpeg", "不透明多色 WebP 按有损照片处理"
    out = _open(photo.payload, formats=("JPEG",))
    out.close()
    # lossless WebP 的纯色图形 → PNG（保持清晰）
    graphic = _source(_encode(_solid_blocks(320, 240, 40), "WEBP", lossless=True))
    result = generate_image_preview(graphic, tier=128)
    assert result.media_type == "image/png"
    out = _open(result.payload, formats=("PNG",))
    try:
        rgb = {color for _, color in (out.getcolors(maxcolors=4096) or [])}
        assert (0, 0, 0) in rgb and (230, 20, 20) in rgb, sorted(rgb)[:20]
        assert len(rgb) <= 64, f"无损纯色图形应只有少数过渡色，实际 {len(rgb)}"
    finally:
        out.close()
    # 透明 WebP（lossy）→ PNG 保留 alpha
    raw = _encode(_flat(320, 240, (10, 200, 30, 128), "RGBA"), "WEBP", quality=90)
    transparent_src = _source(raw)
    assert transparent_src.has_alpha is True
    transparent = generate_image_preview(transparent_src, tier=128)
    assert transparent.media_type == "image/png"
    out = _open(transparent.payload, formats=("PNG",))
    try:
        px = out.getpixel((out.width // 2, out.height // 2))
        assert 100 <= px[3] <= 160, px
        assert px[1] > 150, px
    finally:
        out.close()


def test_bmp_and_gif_still_inputs_probe_and_convert():
    raw_bmp = _encode(_photo(320, 240), "BMP")
    bmp_source = _source(raw_bmp)
    assert (bmp_source.format, bmp_source.media_type, bmp_source.animated) == ("BMP", "image/bmp", False)
    result = generate_image_preview(bmp_source, tier=128)
    assert result.media_type in ("image/jpeg", "image/png")
    assert max(result.preview_width, result.preview_height) == 128
    raw_gif = _encode(_photo(320, 240).convert("P", palette=Image.Palette.ADAPTIVE, colors=128), "GIF")
    gif_source = _source(raw_gif)
    assert (gif_source.format, gif_source.animated) == ("GIF", False)
    gif_result = generate_image_preview(gif_source, tier=128)
    assert gif_result.media_type == "image/png", "调色板静态 GIF → 无损 PNG"


# ---------------------------------------------------------------------------
# 6. 小图不放大 / unavailable；未支持格式；源提示不可信
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dims,tier",
    [((64, 64), 64), ((128, 80), 128), ((512, 300), 512), ((30, 2000), 2048), ((300, 512), 512), ((2048, 2048), 2048), ((1, 1), 64)],
)
def test_small_image_never_upscaled_and_reports_unavailable(dims, tier):
    raw = _encode(_photo(*dims) if max(dims) > 4 else _flat(*dims), "PNG")
    source = _source(raw)
    assert max(source.original_width, source.original_height) <= tier
    with pytest.raises(ImagePreviewFailure) as info:
        generate_image_preview(source, tier=tier)
    assert info.value.reason == "unavailable"
    assert str(info.value) == "unavailable"
    assert preview_dimensions(source.original_width, source.original_height, tier) == dims, "尺寸查询仍不放大"


def test_smallest_tier_boundary_is_strictly_greater_than_tier():
    # 最长边恰好 == tier → unavailable；tier+1 → 生成（缩到 tier）
    raw = _encode(_photo(65, 40), "PNG")
    source = _source(raw)
    result = generate_image_preview(source, tier=64)
    assert (result.preview_width, result.preview_height) == (64, 39)
    assert result.preview_width < 65, "只缩小，不放大"
    small = _source(_encode(_photo(64, 40), "PNG"))
    assert _failure_reason(generate_image_preview, small, tier=64) == "unavailable"


def test_unsupported_formats_rejected_without_pillow_plugin_panic():
    for fmt in ("TIFF", "ICO", "PPM", "TGA"):
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (10, 20, 30)).save(buf, format=fmt)
        raw = buf.getvalue()
        assert _failure_reason(probe_image_source, raw) == "invalid_format", fmt
        assert _failure_reason(generate_image_preview, ImagePreviewSource(payload_bytes=raw), tier=64) == "invalid_format", fmt
    # SVG/文本/随机字节同样 invalid_format
    for raw in (b"<svg xmlns=\"http://www.w3.org/2000/svg\"></svg>", b"plain text" * 10, b"UNKNOWNMAGIC" + b"x" * 20, b"GIF89a\x20\x00\x20\x00" + b"x" * 10):
        assert _failure_reason(probe_image_source, raw) in ("invalid_format", "corrupt")


def test_probe_ignores_untrusted_hints_and_reports_actual_format():
    raw_png = _encode(_photo(300, 200), "PNG")
    source_hint = _source(raw_png, media_type="image/jpeg; name=evil.png")
    assert (source_hint.format, source_hint.media_type) == ("PNG", "image/png")
    source_wrong_bytes = _source(raw_png, media_type="image/jpeg", original_bytes=len(raw_png) + 77)
    # original_bytes 只是外部字节数提示；实际长度以不可变 payload 为准（缓存校验 len(payload)==size 用）
    assert source_wrong_bytes.original_bytes == len(raw_png)
    assert source_hint.original_bytes == len(raw_png)
    assert len(source_hint.payload_bytes) == source_hint.original_bytes
    result = generate_image_preview(source_hint, tier=128)
    assert result.media_type == "image/jpeg", "PNG 里是高颜色数照片 → 输出按内容决定"


# ---------------------------------------------------------------------------
# 7. 损坏 / 非法尺寸 / 超大像素 / 字节超限 / 解码预算
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("width", "height"),
    [(0, 10), (10, 0), (0, 0)],
)
def test_crafted_zero_dimensions_png_rejected_as_invalid_dimensions(width, height):
    raw = _crafted_png(width, height)
    assert _failure_reason(probe_image_source, raw) == "invalid_dimensions"
    assert _failure_reason(generate_image_preview, ImagePreviewSource(payload_bytes=raw), tier=64) == "invalid_dimensions"


def test_crafted_huge_pixel_png_rejected_before_decoding(monkeypatch):
    opened = []
    real_open = Image.open

    def spy_open(*args, **kwargs):
        opened.append(1)
        return real_open(*args, **kwargs)

    monkeypatch.setattr(Image, "open", spy_open)
    for width, height in ((8000, 7000), (65535, 65535), (100000, 100000), (50000, 1001)):  # 56M / 4.29G / 10G / 50.05M
        assert width * height > IMAGE_PREVIEW_MAX_SOURCE_PIXELS or max(width, height) > IMAGE_PREVIEW_MAX_SOURCE_PIXELS
        raw = _crafted_png(width, height)
        assert _failure_reason(probe_image_source, raw) == "too_many_pixels", (width, height)
    assert opened == [], "头部校验必须在 Pillow 打开/解码之前挡掉超大像素"
    assert Image.MAX_IMAGE_PIXELS is not None and Image.MAX_IMAGE_PIXELS > IMAGE_PREVIEW_MAX_SOURCE_PIXELS


def test_pillow_bomb_protection_still_active_for_crafted_heads():
    # 不关闭 Pillow 的 MAX_IMAGE_PIXELS；即便把自限放宽，Pillow 自身仍会拦截超过阈值的图。
    old = Image.MAX_IMAGE_PIXELS
    try:
        Image.MAX_IMAGE_PIXELS = 1_000_000
        raw = _crafted_png(2000, 2000)  # 4M > 1M, < 自限阈值
        assert _failure_reason(probe_image_source, raw) == "too_many_pixels"
    finally:
        Image.MAX_IMAGE_PIXELS = old
    assert Image.MAX_IMAGE_PIXELS == old and old is not None and old > 0
    raw_bomb = _crafted_png(10_000, 10_000)
    # 自限也挡住它（不依赖关闭保护）
    assert _failure_reason(probe_image_source, raw_bomb) == "too_many_pixels"


def test_decode_budget_rejects_before_full_decode(monkeypatch):
    raw = _encode(_photo(3000, 1400), "PNG")  # 4.2M 像素 × RGB 3 字节 = 12.6MB
    source = _source(raw)
    old = IMAGE_PREVIEW_MAX_DECODE_BYTES
    try:
        monkeypatch.setattr(ip, "IMAGE_PREVIEW_MAX_DECODE_BYTES", 1024 * 1024)
        assert _failure_reason(probe_image_source, raw) == "decode_budget"
        assert _failure_reason(generate_image_preview, source, tier=128) == "decode_budget"
    finally:
        monkeypatch.setattr(ip, "IMAGE_PREVIEW_MAX_DECODE_BYTES", old)
    # 估算器按模式计算：RGBA 比 RGB 更保守
    assert ip._estimate_decode_bytes(1000, 1000, "RGBA") == 4_000_000
    assert ip._estimate_decode_bytes(1000, 1000, "RGB") == 3_000_000
    assert ip._estimate_decode_bytes(1000, 1000, "L") == 1_000_000
    assert ip._estimate_decode_bytes(1000, 1000, "P") == 1_000_000
    assert ip._estimate_decode_bytes(1000, 1000, "1") == 1_000_000


def test_source_byte_and_original_bytes_limits():
    raw = _encode(_photo(300, 200), "PNG")
    assert _failure_reason(probe_image_source, raw, original_bytes=IMAGE_PREVIEW_MAX_BYTES + 1) == "source_too_large"
    assert _failure_reason(probe_image_source, raw, original_bytes=IMAGE_PREVIEW_MAX_BYTES + 1000) == "source_too_large"
    assert len(raw) < IMAGE_PREVIEW_MAX_BYTES
    assert _failure_reason(probe_image_source, raw, original_bytes=len(raw) - 1) == "invalid_payload"
    assert _failure_reason(probe_image_source, raw, original_bytes=-5) == "invalid_payload"
    assert _failure_reason(probe_image_source, raw, original_bytes="100") == "invalid_payload"
    assert _failure_reason(probe_image_source, raw, original_bytes=True) == "invalid_payload"
    # 实际字节超上限（在魔数/解析之前就被源字节上限挡住）
    oversized = b"\x89PNG\r\n\x1a\n" + b"0" * IMAGE_PREVIEW_MAX_BYTES
    assert len(oversized) == IMAGE_PREVIEW_MAX_BYTES + 8
    assert _failure_reason(probe_image_source, oversized) == "source_too_large"
    assert _failure_reason(generate_image_preview, ImagePreviewSource(payload_bytes=oversized), tier=128) == "source_too_large"
    # source 描述里的 original_bytes/尺寸不可信：按真实字节处理
    lying = ImagePreviewSource(payload_bytes=raw, original_width=9999, original_height=9999, original_bytes=IMAGE_PREVIEW_MAX_BYTES + 1)
    assert _failure_reason(generate_image_preview, lying, tier=128) == "source_too_large"


def test_output_larger_than_payload_cap_fails_with_too_large(monkeypatch):
    raw = _encode(_photo(900, 600), "PNG")
    source = _source(raw)
    real_result = generate_image_preview(source, tier=256)
    assert real_result.payload_bytes > 0
    old = ip.IMAGE_PREVIEW_MAX_PAYLOAD_BYTES
    try:
        monkeypatch.setattr(ip, "IMAGE_PREVIEW_MAX_PAYLOAD_BYTES", real_result.payload_bytes - 1)
        assert _failure_reason(generate_image_preview, source, tier=256) == "too_large"
    finally:
        monkeypatch.setattr(ip, "IMAGE_PREVIEW_MAX_PAYLOAD_BYTES", old)
    assert IMAGE_PREVIEW_MAX_PAYLOAD_BYTES == 24_000_000


@pytest.mark.parametrize(
    "label,make_raw,expected_reasons",
    [
        ("empty", lambda: b"", {"empty_payload"}),
        ("garbage", lambda: (b"not an image at all " * 40), {"invalid_format"}),
        ("png-header-only", lambda: _crafted_png(300, 200), {"corrupt"}),
        ("truncated-png", lambda: _encode(_photo(400, 300), "PNG")[: len(_encode(_photo(400, 300), "PNG")) // 2], {"corrupt"}),
        ("truncated-jpeg", lambda: _encode(_photo(400, 300), "JPEG")[: len(_encode(_photo(400, 300), "JPEG")) // 2], {"corrupt"}),
        ("truncated-webp", lambda: _encode(_photo(400, 300), "WEBP")[: len(_encode(_photo(400, 300), "WEBP")) // 2], {"corrupt"}),
        ("bad-png-header-length", lambda: (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 99) + b"IHDR" + b"0" * 40), {"corrupt"}),
        ("bad-jpeg-marker", lambda: (b"\xff\xd8\xff" + b"\x00" * 40), {"corrupt", "invalid_dimensions"}),
    ],
)
def test_corrupt_inputs_fail_safely_with_fixed_reason(label, make_raw, expected_reasons):
    raw = make_raw()
    got = []
    try:
        source = probe_image_source(raw)
    except ImagePreviewFailure as exc:
        got.append(str(exc.reason))
        assert str(exc) == exc.reason
    else:
        try:
            generate_image_preview(source, tier=64)
        except ImagePreviewFailure as exc:
            got.append(str(exc.reason))
            assert str(exc) == exc.reason
    assert got and got[0] in expected_reasons, (label, got, expected_reasons)


# ---------------------------------------------------------------------------
# 8. 动画 GIF / WebP / APNG → animated 回退
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("maker,label", [(_animated_gif, "gif"), (_animated_webp, "webp"), (_animated_apng, "apng")])
def test_animated_images_fallback_with_animated(maker, label):
    raw = maker()
    # probe：动画在解码前识别为 animated
    with pytest.raises(ImagePreviewFailure) as info:
        probe_image_source(raw)
    assert info.value.reason == "animated", label
    # generate：手工标记 animated 的 source → animated
    flagged = ImagePreviewSource(payload_bytes=raw, animated=True)
    assert _failure_reason(generate_image_preview, flagged, tier=64) == "animated", label
    # 即便 animated 标记为 False，也不得生成动画首帧冒充预览
    unflagged = ImagePreviewSource(payload_bytes=raw, animated=False)
    try:
        generate_image_preview(unflagged, tier=64)
    except ImagePreviewFailure as exc:
        assert exc.reason == "animated", (label, exc.reason)
    else:
        raise AssertionError(f"{label}: 动画不得静默生成预览")


def test_static_vs_animated_same_format_distinction():
    gif_static = _encode(_photo(320, 240).convert("P", palette=Image.Palette.ADAPTIVE, colors=64), "GIF")
    assert _source(gif_static).animated is False
    assert _failure_reason(probe_image_source, _animated_gif()) == "animated"
    webp_static = _encode(_photo(320, 240), "WEBP", quality=90)
    assert _source(webp_static).animated is False
    assert _failure_reason(probe_image_source, _animated_webp()) == "animated"
    png_static = _encode(_photo(320, 240), "PNG")
    assert _source(png_static).animated is False
    assert _failure_reason(probe_image_source, _animated_apng()) == "animated"


# ---------------------------------------------------------------------------
# 9. 缓存身份：附件/版本/recipe/tier/media_type 任一变化 → 文件键不同
# ---------------------------------------------------------------------------


def _expected_filename(attachment_id: str, content_version: str, recipe: str, tier: int, media_type: str) -> str:
    material = "|".join([attachment_id, content_version, recipe, str(tier), media_type])
    return hashlib.sha256(material.encode("utf-8")).hexdigest() + ".bin"


def test_cache_identity_matches_contract_formula_and_changes_with_every_component():
    key = ImagePreviewKey("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512)
    base = preview_cache_identity(key, media_type="image/jpeg")
    assert base == _expected_filename("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512, "image/jpeg")
    assert len(base) == 68 and base.endswith(".bin")
    variants = {
        "attachment": preview_cache_identity(ImagePreviewKey("att_02", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512), media_type="image/jpeg"),
        "version": preview_cache_identity(ImagePreviewKey("att_01", "ver_bbb", IMAGE_PREVIEW_RECIPE_VERSION, 512), media_type="image/jpeg"),
        "recipe": preview_cache_identity(ImagePreviewKey("att_01", "ver_aaa", "other-recipe-v2", 512), media_type="image/jpeg"),
        "tier": preview_cache_identity(ImagePreviewKey("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 1024), media_type="image/jpeg"),
        "media": preview_cache_identity(ImagePreviewKey("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512), media_type="image/png"),
    }
    assert len(set(variants.values()) | {base}) == 6, variants
    for label, value in variants.items():
        assert len(value) == 68 and value.endswith(".bin") and value != base, label
    # tier 六档两两不同
    tier_keys = {preview_cache_identity(ImagePreviewKey("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, tier), media_type="image/jpeg") for tier in IMAGE_PREVIEW_TIERS}
    assert len(tier_keys) == 6


def test_cache_identity_call_styles_and_media_normalization():
    key = ImagePreviewKey("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512)
    expected = _expected_filename("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512, "image/jpeg")
    assert preview_cache_identity(key, "image/jpeg") == expected
    assert preview_cache_identity(key, "IMAGE/JPEG") == expected
    assert preview_cache_identity(key, "image/jpeg; charset=binary") == expected
    assert preview_cache_identity(key, media_type="image/jpeg") == expected
    assert preview_cache_identity("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512, "image/jpeg") == expected
    assert preview_cache_identity(attachment_id="att_01", content_version="ver_aaa", recipe_version=IMAGE_PREVIEW_RECIPE_VERSION, tier=512, media_type="image/jpeg") == expected
    assert preview_cache_identity(attachment_id="att_01", content_version="ver_aaa", recipe=IMAGE_PREVIEW_RECIPE_VERSION, tier=512, media_type="image/jpeg") == expected
    assert preview_cache_identity(key, "image/png; charset=binary") == _expected_filename("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512, "image/png")
    # 非法/空 media 按缓存层规则降为 application/octet-stream（纯 ASCII，不注入换行）
    assert preview_cache_identity(key, "") == _expected_filename("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512, "application/octet-stream")
    assert preview_cache_identity(key, "text/html\r\nX-Evil: 1") == _expected_filename("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 512, "application/octet-stream")
    with pytest.raises(ImagePreviewFailure) as info:
        preview_cache_identity(key, "image/jpeg", tier=128)
    assert info.value.reason == "invalid_key"
    bad = ImagePreviewKey("att_01", "ver_aaa", IMAGE_PREVIEW_RECIPE_VERSION, 999)
    with pytest.raises(ImagePreviewFailure) as info2:
        preview_cache_identity(bad, media_type="image/jpeg")
    assert info2.value.reason == "invalid_tier"


def test_recipe_version_and_tier_change_cache_identity_of_generated_results():
    raw = _encode(_photo(700, 500), "PNG")
    source = _source(raw)
    result_a = generate_image_preview(source, tier=128, recipe_version="recipe-a1")
    result_b = generate_image_preview(source, tier=128, recipe_version="recipe-b2")
    result_c = generate_image_preview(source, tier=256, recipe_version="recipe-a1")
    assert result_a.key.recipe_version == "recipe-a1" and result_b.key.recipe_version == "recipe-b2"
    ids = {preview_cache_identity(result_a), preview_cache_identity(result_b), preview_cache_identity(result_c)}
    assert len(ids) == 3, "recipe 或 tier 变化必须换缓存键"
    assert preview_cache_identity(result_a) == preview_cache_identity(result_a.key, media_type=result_a.media_type)
    assert result_a.recipe_version == "recipe-a1" and result_a.tier == 128
    # 非法 recipe 拒绝（防换行/注入进响应头或缓存键）
    for bad in ("", "   ", "bad\r\nX-Evil: 1", "bad/recipe", "r" * 97, 123, None, "has space"):
        assert _failure_reason(generate_image_preview, source, tier=128, recipe_version=bad) == "invalid_recipe", repr(bad)


def test_result_and_source_are_immutable_value_objects():
    raw = _encode(_photo(400, 300), "PNG")
    source = _source(raw, media_type="image/png", original_bytes=len(raw))
    result = generate_image_preview(source, tier=128, attachment_id="att_9", content_version="ver_9")
    for obj in (source, result, result.key, ImagePreviewRequest("att_9", "ver_9", 128)):
        assert dataclasses.is_dataclass(obj)
        assert type(obj).__dataclass_params__.frozen is True
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.payload = b"tampered"
    with pytest.raises(dataclasses.FrozenInstanceError):
        source.payload_bytes = b"tampered"
    assert isinstance(result.payload, bytes) and isinstance(source.payload_bytes, bytes)
    # 输入字节不可变：生成前后源字节完全相同
    assert hashlib.sha256(raw).hexdigest() == hashlib.sha256(source.payload_bytes).hexdigest()
    # source 字段来自真实探测；Result 的 key/原始事实正确
    assert (result.key.attachment_id, result.key.content_version) == ("att_9", "ver_9")
    assert (result.key.recipe_version, result.key.tier) == (IMAGE_PREVIEW_RECIPE_VERSION, 128)
    assert (result.original_width, result.original_height, result.original_bytes) == (400, 300, len(raw))
    assert (result.preview_width, result.preview_height) == preview_dimensions(400, 300, 128)
    assert result.payload_bytes == len(result.payload)
    # 通过 source 的可选字段传 attachment_id/content_version 也可用
    src_with_ids = ImagePreviewSource(payload_bytes=raw, original_bytes=len(raw), attachment_id="att_s", content_version="ver_s")
    res2 = generate_image_preview(src_with_ids, tier=128)
    assert res2.key == ImagePreviewKey("att_s", "ver_s", IMAGE_PREVIEW_RECIPE_VERSION, 128)


# ---------------------------------------------------------------------------
# 10. 取消语义：重活前/中/后检查 cancel，抛 cancelled 而非半成品
# ---------------------------------------------------------------------------


def test_pre_cancelled_does_no_work_and_raises_cancelled(monkeypatch):
    raw = _encode(_photo(400, 300), "PNG")
    source = _source(raw)
    event = threading.Event()
    event.set()
    calls = []
    monkeypatch.setattr(ip, "probe_image_source", lambda *a, **k: calls.append("probe"))
    monkeypatch.setattr(ip, "_open_validated", lambda *a, **k: calls.append("open"))
    with pytest.raises(ImagePreviewFailure) as info:
        generate_image_preview(source, tier=128, cancel=event)
    assert info.value.reason == "cancelled"
    assert calls == [], "已取消的请求不得开始探测/打开/解码"


def test_cancel_observed_after_probe_before_decode(monkeypatch):
    raw = _encode(_photo(400, 300), "PNG")
    source = _source(raw)
    event = threading.Event()
    opened = []

    def probe_then_cancel(*args, **kwargs):
        # 不调用已被 monkeypatch 的 ip.probe_image_source（那会递归/经包装器）；返回探测好的真实源
        event.set()
        return source

    def spy_open(*args, **kwargs):
        opened.append(1)
        raise AssertionError("取消后不得打开/解码")

    monkeypatch.setattr(ip, "probe_image_source", probe_then_cancel)
    monkeypatch.setattr(ip, "_open_validated", spy_open)
    with pytest.raises(ImagePreviewFailure) as info:
        generate_image_preview(source, tier=128, cancel=event)
    assert info.value.reason == "cancelled"
    assert opened == []
    # 取消发生在首个真实探测之前也不得启动重活
    early = threading.Event(); early.set()
    calls = []
    monkeypatch.setattr(ip, "probe_image_source", lambda *a, **k: calls.append("probe"))
    with pytest.raises(ImagePreviewFailure) as info2:
        generate_image_preview(source, tier=128, cancel=early)
    assert info2.value.reason == "cancelled" and calls == []


def test_cancel_during_decode_or_before_encode_never_returns_payloads(monkeypatch):
    raw = _encode(_photo(400, 300), "PNG")
    source = _source(raw)
    # 在 encode 前被取消：不产出任何字节，cancelled
    event = threading.Event()
    real_encode = ip._encode_preview

    def encode_after_cancel(img, kind):
        event.set()
        return real_encode(img, kind)

    monkeypatch.setattr(ip, "_encode_preview", encode_after_cancel)
    with pytest.raises(ImagePreviewFailure) as info:
        generate_image_preview(source, tier=128, cancel=event)
    assert info.value.reason == "cancelled"
    # 在完整解码期间被取消：load 后检查点发现取消，不转正/不编码
    event2 = threading.Event()
    real_open = ip._open_validated

    class CancelDuringDecodeImage:
        def __init__(self, inner):
            self._inner = inner

        def load(self):
            value = self._inner.load()
            event2.set()
            return value

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()
            return False

        def close(self):
            self._inner.close()

    def open_wrapper(payload):
        return CancelDuringDecodeImage(real_open(payload))

    monkeypatch.setattr(ip, "_open_validated", open_wrapper)
    monkeypatch.setattr(ip, "_encode_preview", lambda *a, **k: (_ for _ in ()).throw(AssertionError("取消后不得编码")))
    with pytest.raises(ImagePreviewFailure) as info2:
        generate_image_preview(source, tier=128, cancel=event2)
    assert info2.value.reason == "cancelled"


def test_already_set_cancel_for_small_image_reports_cancel_not_unavailable():
    raw = _encode(_photo(64, 64), "PNG")
    source = _source(raw)
    event = threading.Event()
    event.set()
    assert _failure_reason(generate_image_preview, source, tier=64, cancel=event) == "cancelled"
    # 未取消的小图才是 unavailable
    assert _failure_reason(generate_image_preview, source, tier=64) == "unavailable"


# ---------------------------------------------------------------------------
# 11. 失败异常安全：固定原因码、无原始异常/路径/令牌、不 write 文件
# ---------------------------------------------------------------------------


def test_encode_failure_is_wrapped_without_internal_details(monkeypatch):
    raw = _encode(_photo(400, 300), "PNG")
    source = _source(raw)

    def explode(self, fp, format=None, **params):
        raise RuntimeError("D:\\secret\\path\\token=TOKEN_SHOULD_NOT_LEAK")

    monkeypatch.setattr(Image.Image, "save", explode)
    with pytest.raises(ImagePreviewFailure) as info:
        generate_image_preview(source, tier=128)
    assert info.value.reason == "encode_failed"
    text = str(info.value) + repr(info.value) + repr(info.value.args)
    assert "secret" not in text.lower() and "TOKEN_SHOULD_NOT_LEAK" not in text and "D:\\" not in text
    assert info.value.code == "encode_failed"
    assert info.value.__cause__ is None and info.value.__context__ is None


def test_decode_failure_is_wrapped_and_never_leaks_exception_text(monkeypatch):
    raw = _encode(_photo(400, 300), "PNG")
    source = _source(raw)

    def explode_open(payload):
        raise RuntimeError("D:\\secret\\path\\token=TOKEN_SHOULD_NOT_LEAK")

    monkeypatch.setattr(ip, "_open_validated", explode_open)
    with pytest.raises(ImagePreviewFailure) as info:
        generate_image_preview(source, tier=128)
    assert info.value.reason == "corrupt"
    text = str(info.value) + repr(info.value) + repr(info.value.args)
    assert "secret" not in text.lower() and "TOKEN_SHOULD_NOT_LEAK" not in text and "D:\\" not in text
    assert info.value.__cause__ is None and info.value.__context__ is None


def test_probe_failure_never_leaks_internal_exception_text(monkeypatch):
    raw = _encode(_photo(300, 200), "PNG")

    def explode(payload):
        raise RuntimeError("TOKEN_SHOULD_NOT_LEAK /home/secret/file.png")

    monkeypatch.setattr(ip, "_open_validated", explode)
    with pytest.raises(ImagePreviewFailure) as info:
        probe_image_source(raw)
    assert info.value.reason == "corrupt"
    assert "TOKEN_SHOULD_NOT_LEAK" not in str(info.value) and "/home/secret" not in str(info.value)


def test_invalid_python_inputs_and_duck_types_fail_with_fixed_reasons():
    assert _failure_reason(probe_image_source, None) == "invalid_payload"
    assert _failure_reason(probe_image_source, "text-not-bytes") == "invalid_payload"
    assert _failure_reason(probe_image_source, 123) == "invalid_payload"
    # bytes-like 输入按值和不可变 bytes 处理
    raw = _encode(_photo(300, 200), "PNG")
    source_mv = probe_image_source(memoryview(raw))
    assert isinstance(source_mv.payload_bytes, bytes)
    source_ba = probe_image_source(bytearray(raw))
    assert isinstance(source_ba.payload_bytes, bytes)
    assert _failure_reason(generate_image_preview, object(), tier=64) == "invalid_payload"
    assert _failure_reason(generate_image_preview, None, tier=64) == "invalid_payload"
    assert _failure_reason(generate_image_preview, "duck", tier=64) == "invalid_payload"
    # 手工构造的源：宽高描述不参与信任，真实字节仍是 300x200
    forged = ImagePreviewSource(payload_bytes=raw, original_width=99999, original_height=99999, original_bytes=len(raw), media_type="text/html", has_alpha=True, format="JPEG")
    result = generate_image_preview(forged, tier=128)
    assert (result.original_width, result.original_height) == (300, 200)
    assert result.preview_width == 128 and result.media_type == "image/jpeg"


def test_failures_are_fixed_reason_codes_only():
    assert {"unavailable", "animated", "cancelled", "too_large", "encode_failed", "corrupt", "invalid_format", "invalid_dimensions", "too_many_pixels", "decode_budget", "source_too_large", "invalid_tier"} <= set(ip.IMAGE_PREVIEW_REASON_CODES)
    for code in ip.IMAGE_PREVIEW_REASON_CODES:
        assert code.isascii() and code == code.lower() and " " not in code and "/" not in code and "\\" not in code
        err = ImagePreviewFailure(code)
        assert (err.reason, err.code, str(err)) == (code, code, code)
    # 默认参数与未知值仍为安全令牌
    assert str(ImagePreviewFailure()) == "generation_failed"
    assert ip.IMAGE_PREVIEW_FALLBACK_REASONS == frozenset({"unavailable", "animated"})


def test_generator_writes_no_files_creates_no_threads_and_keeps_input_immutable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    touched = []
    real_open = open

    def spy_open(*args, **kwargs):
        touched.append(args[0] if args else kwargs.get("file"))
        return real_open(*args, **kwargs)

    monkeypatch.setattr("builtins.open", spy_open)
    threads_before = threading.active_count()
    raw = _encode(_photo(640, 480), "PNG")
    digest_before = hashlib.sha256(raw).hexdigest()
    source = probe_image_source(raw, original_bytes=len(raw), media_type="image/png")
    results = [generate_image_preview(source, tier=tier) for tier in IMAGE_PREVIEW_TIERS if tier <= 512]
    assert touched == [], f"纯生成不得打开任何文件：{touched}"
    assert threading.active_count() == threads_before, "纯生成不得新建线程"
    assert list(tmp_path.iterdir()) == [], "纯生成不得写任何文件/缓存"
    assert hashlib.sha256(raw).hexdigest() == digest_before and source.payload_bytes == raw
    for result in results:
        assert len(result.payload) == result.payload_bytes > 0
        assert result.media_type in ("image/jpeg", "image/png")
        assert "\r" not in result.media_type and "\n" not in result.media_type and ";" not in result.media_type


# ---------------------------------------------------------------------------
# 12. 契约示例：3200x2400 → 512x384；输出可被浏览器标准解码器识别
# ---------------------------------------------------------------------------


def test_contract_example_3200x2400_to_512x384_and_output_headers_safe():
    raw = _encode(_photo(3200, 2400), "JPEG", quality=90)
    source = _source(raw, media_type="image/jpeg")
    result = generate_image_preview(source, tier=512, attachment_id="att_3200", content_version="v1")
    assert (result.preview_width, result.preview_height) == (512, 384)
    assert result.media_type == "image/jpeg"
    assert len(result.payload) < len(raw)
    assert result.payload[:2] == b"\xff\xd8" and result.payload[-2:] == b"\xff\xd9"
    out = _open(result.payload, formats=("JPEG",))
    try:
        assert out.size == (512, 384)
    finally:
        out.close()
    assert preview_cache_identity(result) == _expected_filename("att_3200", "v1", IMAGE_PREVIEW_RECIPE_VERSION, 512, "image/jpeg")


def test_png_output_has_no_ancillary_metadata_chunks():
    raw = _encode(_cells(400, 300), "PNG")
    result = generate_image_preview(_source(raw), tier=128)
    assert result.media_type == "image/png"
    # 逐块扫描 PNG chunk：只允许 IHDR/IDAT/IEND（可选 PLTE/tRNS 用于 alpha）
    data = result.payload
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    kinds = []
    while offset < len(data):
        length = int.from_bytes(data[offset : offset + 4], "big")
        kind = data[offset + 4 : offset + 8]
        kinds.append(kind)
        offset += 12 + length
    assert kinds[0] == b"IHDR" and kinds[-1] == b"IEND"
    assert set(kinds) <= {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}, kinds
    assert b"tEXt" not in data and b"iTXt" not in data and b"zTXt" not in data and b"eXIf" not in data and b"iCCP" not in data


# ---------------------------------------------------------------------------
# 13. 线程模型：普通线程里调用仍可重复且不改共享输入（无全局可变状态）
# ---------------------------------------------------------------------------


def test_concurrent_generation_is_pure_and_repeatable():
    raw = _encode(_photo(520, 380), "PNG")
    source = _source(raw)
    baseline = generate_image_preview(source, tier=128)
    outcomes: list = []

    def worker(tier):
        try:
            outcomes.append(generate_image_preview(source, tier=tier))
        except Exception as exc:  # noqa: BLE001
            outcomes.append(exc)

    threads = [threading.Thread(target=worker, args=(128,)) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(outcomes) == 3 and all(isinstance(item, ImagePreviewResult) for item in outcomes)
    assert all(item.payload == baseline.payload for item in outcomes), "纯函数：同样输入应得到逐字节一致输出"
    assert source.payload_bytes == raw, "并发调用不得改动共享源字节"


# ---------------------------------------------------------------------------
# 14. 输出格式矩阵与非法尺寸
# ---------------------------------------------------------------------------


def test_output_format_matrix_consistency():
    palette = Image.new("P", (400, 300))
    palette.putpalette([0, 0, 0, 255, 255, 255] + [0] * 762)
    cases = [
        ("photo JPEG", _encode(_photo(400, 300), "JPEG", quality=90), "image/jpeg"),
        ("photo PNG", _encode(_photo(400, 300), "PNG"), "image/jpeg"),
        ("photo WEBP lossy", _encode(_photo(400, 300), "WEBP", quality=90), "image/jpeg"),
        ("RGBA PNG", _encode(_flat(400, 300, (1, 2, 3, 4), "RGBA"), "PNG"), "image/png"),
        ("LA PNG", _encode(_flat(400, 300, (128, 100), "LA"), "PNG"), "image/png"),
        ("palette PNG with transparency", _encode(palette, "PNG", transparency=0), "image/png"),
        ("text-like RGB PNG", _encode(_cells(400, 300), "PNG"), "image/png"),
        ("grayscale L PNG", _encode(Image.new("L", (400, 300), 77), "PNG"), "image/png"),
    ]
    for label, raw, expected in cases:
        source = _source(raw)
        result = generate_image_preview(source, tier=128)
        assert result.media_type == expected, label
        out = _open(result.payload)
        try:
            assert out.format == ("JPEG" if expected == "image/jpeg" else "PNG"), label
            assert (out.width, out.height) == (result.preview_width, result.preview_height), label
        finally:
            out.close()


def test_preview_dimensions_invalid_inputs_rejected():
    for width, height in ((0, 100), (100, 0), (-1, 100), (100, -1), (True, 100), (100, False), (1.5, 100), ("100", 100), (None, 100)):
        with pytest.raises(ImagePreviewFailure) as info:
            preview_dimensions(width, height, 128)
        assert info.value.reason == "invalid_dimensions", (width, height)
