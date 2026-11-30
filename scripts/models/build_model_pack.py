"""把模型目录打成「内容寻址」的模型包（zip）+ 更新清单 models.json。

为什么要有模型包（2026-11-30 设计 §1.2）：
  安装包不再携带 90.9MB 的内置模型，模型改为独立产物 —— 应用本体更新时
  不必重复下载模型；模型本身也可以单独升级。包名就是内容 sha256，
  天然不可变、可缓存、可断点续传。

产物（与 OSS 目录结构一致，方便直接 sync 上去）：

    <out-dir>/models/<name>/<sha256>.zip
    <out-dir>/models/models.json

可复现：zip 条目按路径排序、时间戳固定为 1980-01-01，同样的输入产出同样的 sha256。

用法：

    python scripts/models/build_model_pack.py \
        --model-dir "C:/Tools/models/bge-small-zh-v1.5" --out-dir dist

自检：构建完会重新打开 zip 逐文件核对 sha256；对不上直接非零退出。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

SKIP_NAMES = {".ready"}
SKIP_SUFFIXES = {".tmp", ".part"}
FIXED_DATE_TIME = (1980, 1, 1, 0, 0, 0)
CHUNK = 1 << 20


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def collect(model_dir: Path) -> list[tuple[str, Path]]:
    """按相对路径排序收集要打包的文件（跳过指纹与临时文件）。"""
    entries: list[tuple[str, Path]] = []
    for path in sorted(model_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(model_dir).as_posix()
        if path.name in SKIP_NAMES or path.suffix in SKIP_SUFFIXES:
            continue
        entries.append((rel, path))
    if not entries:
        raise SystemExit(f"模型目录是空的：{model_dir}")
    return entries


def build_zip(entries: list[tuple[str, Path]], zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = zip_path.with_suffix(zip_path.suffix + ".part")
    with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for rel, path in entries:
            info = zipfile.ZipInfo(rel, date_time=FIXED_DATE_TIME)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    shutil.move(str(temp_path), str(zip_path))


def verify_zip(zip_path: Path, entries: list[tuple[str, Path]]) -> None:
    """重新打开 zip，逐文件核对：条目集合一致、每个文件 sha256 一致。"""
    expected = {rel: sha256_of(path) for rel, path in entries}
    with zipfile.ZipFile(zip_path) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        if sorted(names) != sorted(expected):
            missing = sorted(set(expected) - set(names))
            extra = sorted(set(names) - set(expected))
            raise SystemExit(f"zip 条目与模型目录不一致：缺少 {missing}，多出 {extra}")
        for name in names:
            digest = hashlib.sha256()
            with archive.open(name) as handle:
                while True:
                    block = handle.read(CHUNK)
                    if not block:
                        break
                    digest.update(block)
            if digest.hexdigest() != expected[name]:
                raise SystemExit(f"zip 内文件 sha256 不符：{name}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", required=True, help="模型目录（含 model_manifest.json）")
    ap.add_argument("--out-dir", required=True, help="产物根目录（通常是 dist）")
    ap.add_argument("--name", default="bge-small-zh-v1.5")
    ap.add_argument("--base-url", default="https://qio-dl.oss-cn-beijing.aliyuncs.com",
                    help="下载前缀（不含 /models）；留空则只写相对路径")
    ap.add_argument("--github-repo", default="HebiIsHere/QIO", help="兜底源仓库；留空不写兜底 URL")
    args = ap.parse_args()

    model_dir = Path(args.model_dir)
    if not model_dir.is_dir():
        raise SystemExit(f"模型目录不存在：{model_dir}")

    manifest_path = model_dir / "model_manifest.json"
    manifest = {}
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        print(f"[warn] 没有 model_manifest.json：{manifest_path}（继续打包，但不校验默认档）")

    entries = collect(model_dir)
    out_root = Path(args.out_dir) / "models"
    pack_dir = out_root / args.name
    hash_tmp = hashlib.sha256()
    print(f"模型目录：{model_dir}")
    print(f"文件数：{len(entries)}")

    # 先写临时 zip 取 sha256，再按内容寻址改名（包名即内容哈希）
    staging = pack_dir / "_building.zip"
    build_zip(entries, staging)
    with staging.open("rb") as handle:
        while True:
            block = handle.read(CHUNK)
            if not block:
                break
            hash_tmp.update(block)
    digest = hash_tmp.hexdigest()
    size = staging.stat().st_size
    final_zip = pack_dir / f"{digest}.zip"
    if final_zip.exists():
        staging.unlink()
        print(f"已存在同内容模型包，复用：{final_zip}")
    else:
        shutil.move(str(staging), str(final_zip))
        print(f"模型包：{final_zip}（{size} 字节）")
    print(f"sha256：{digest}")

    verify_zip(final_zip, entries)
    print("自检：zip 内文件与源目录逐一对上")

    files = [
        {"path": rel, "size": path.stat().st_size, "sha256": sha256_of(path)}
        for rel, path in entries
    ]
    if manifest.get("default"):
        names = {item["path"] for item in files}
        if manifest["default"] not in names:
            raise SystemExit(f"model_manifest.json 的默认档 {manifest['default']} 不在包里")

    urls: list[str] = []
    if args.base_url:
        urls.append(f"{args.base_url.rstrip('/')}/models/{args.name}/{digest}.zip")
    version = digest[:12]
    if args.github_repo:
        urls.append(
            f"https://github.com/{args.github_repo}/releases/download/models-{version}/{args.name}.zip"
        )

    manifest_out = {
        "schema": 1,
        "name": args.name,
        "variant": "fp32",
        "version": version,
        "sha256": digest,
        "size": size,
        "urls": urls,
        "files": files,
    }
    manifest_file = out_root / "models.json"
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(
        json.dumps(manifest_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"清单：{manifest_file}")
    for url in urls:
        print(f"  url: {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
