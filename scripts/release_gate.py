"""离线发布闸门：**不联网、不安装**，只核对已经产出的安装包与它引用的东西。

为什么需要它：完整 NSIS 安装包的真机 E2E（装 → 首次启动 → 打包后端起来 → 内置模型
就位 → … → 卸载）必须在有桌面会话、没有被沙箱限制写权限的机器上跑。那之前的
**可判定部分**不应该也一起变成"人工"——本脚本把它们做成可重复执行的绿灯/红灯：

1. 安装包本身：存在、体积合理、sha256 与发布目录里的 SHA256SUMS.txt 一致；
2. 更新清单 latest.json：版本与 frontend/src-tauri/tauri.conf.json 一致、
   指向的文件名就是安装包、签名结构合法；
3. 更新签名**是我方密钥签的、且签的是最终字节**：minisign 签名里的 key id 必须等于
   tauri.conf.json 内嵌公钥的 key id，并用内嵌公钥对**最终安装包**做 Ed25519 真实验签
   （prehashed BLAKE2b-512；#11 的顺序事故就是靠这条抓出来的）；
4. sidecar 与源码同步：frontend/src-tauri/binaries/qio-backend-*.exe 的 sha256
   必须等于最近一次 release 构建产物 target/release/qio-backend.exe 的 sha256
   （历史上出过"包里是旧后端"的事故，这条就是拦它的）；
5. 模型包：dist/models/models.json 与内容寻址的 zip 必须自洽（sha256 / 体积 / 逐文件），
   且下载地址不能指向第三方加速节点（2026-11-26 事故的根因就是它）；
   安装包本身**不得**再内置 models（见第 6 条）；
6. 打包配置自洽：externalBin / resources / createUpdaterArtifacts（**只看源码配置**）；
7. 实际产物是否带更新签名：按**产物本身**判定（.sig 在不在 + 构建 manifest 声明的 signing），
   不再按源码配置推断 —— 见下面"构建配置身份"；
8. 构建配置身份：安装包旁边那份 `<installer>.build.json`（build_installer.ps1 写出来），
   核对 installer sha256 / 版本 / commit / config overrides / signing；没有就明确记 WARN；
9. 卸载契约（静态）：`bundle.windows.nsis.installerHooks` 指向的钩子必须清掉**安装信息**
   （安装位置默认值 + Installer Language），并且**不能**删用户状态（DbBaseline）或数据目录；
10. 当前 commit：产物要能对到某一版源码；
11. Authenticode：最终安装器，以及**从候选安装包内部解包出来的** qio.exe /
    qio-backend.exe / qio-uninstall-helper.exe，都必须有 PE 证书目录；本机有 signtool
    时跑 verify /pa 验证信任链。--formal 正式模式下缺文件 / 解不开 / 没有 signtool /
    任一签名不可信一律 FAIL；普通本地诊断才允许 SKIP 说明"本机能力不足"。
    构建目录里恰好存在的同名文件**不能**当作包内文件已签名的证据。

结果状态有四种：PASS / FAIL / SKIP / **WARN**。WARN 的语义是"查到了、也如实说了，
但它本身不构成'不要发布'"（例如：显式标注的未签名测试产物）。它**不**计入失败，
历史比较里也单列，不会被读成"新失败"。

**签名验证口径**：updater 签名用纯标准库实现 Ed25519 主签名验签（脚本同目录
`scripts/minisign_verify.py`），能发现"签名不是这把钥匙签的 / 签名文件损坏 /
.sig 签的是 Authenticode 之前的旧字节"。minisign 的 trusted comment / 全局签名不在
这里验证；Authenticode 的证书链信任必须由 signtool verify /pa 证明 —— 没有 signtool
时只记 SKIP 并说明"只证明有证书目录"，不会冒充 PASS。

**结果落库（2026-10-02 追加）**：每次跑完把「时间 / commit / 版本 / 逐项 PASS-FAIL-SKIP /
安装包 sha256」追加到一份历史文件（默认 `docs/releases/release-history.jsonl`），并自动与
**上一条**比较，明确说出这次比上次多了/少了哪些通过项。放这里的理由：历史是发布决策的
一部分，应该跟 `docs/releases/v0.1.x.md` 一起进仓库、随 PR 评审、在 dist 被清掉后仍然可查；
`--history-file` 可以指到别处（CI 里想只留在产物目录就用它）。历史写失败不影响闸门判定，
只打一行警告 —— 判定必须只由真实产物决定。

用法：

    python scripts/release_gate.py                 # 自动找最新的 QIO_*_x64-setup.exe
    python scripts/release_gate.py --installer path\\to\\QIO_0.1.10_x64-setup.exe
    python scripts/release_gate.py --json out.json # 额外落一份机器可读结果
    python scripts/release_gate.py --formal        # 正式发布：缺文件/解不开/缺 signtool 一律 FAIL
    python scripts/release_gate.py --no-history    # 只判定，不写历史
    python scripts/release_gate.py --history       # 读历史：最近几条 + 最近两条的差异

解包工具：优先 QIO_7Z，其次 PATH 里的 7z/7za，最后常见安装位置。解包只读取安装包，
不会执行或安装候选产物。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

# scripts/ 不是安装包：闸门与它的测试都直接从同目录 import 这两个模块。
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
import minisign_verify  # noqa: E402
import release_signing  # noqa: E402

# 默认按脚本所在的检出算；产物不在同一个检出时用 --repo 指过去（例如 CI 里只挂了 dist）。
REPO = Path(__file__).resolve().parents[1]


def set_repo(path: Path) -> None:
    """把"从哪个检出核对 sidecar / 内置模型 / 打包配置"钉到参数上。"""
    global REPO, TAURI_CONF, BINARIES, RESOURCES, RELEASE_DIR, DEFAULT_DIST
    REPO = path
    TAURI_CONF = REPO / "frontend" / "src-tauri" / "tauri.conf.json"
    BINARIES = REPO / "frontend" / "src-tauri" / "binaries"
    RESOURCES = REPO / "frontend" / "src-tauri" / "resources"
    RELEASE_DIR = REPO / "frontend" / "src-tauri" / "target" / "release"
    DEFAULT_DIST = REPO.parent / "dist"


set_repo(REPO)
TAURI_CONF = REPO / "frontend" / "src-tauri" / "tauri.conf.json"
BINARIES = REPO / "frontend" / "src-tauri" / "binaries"
RESOURCES = REPO / "frontend" / "src-tauri" / "resources"
RELEASE_DIR = REPO / "frontend" / "src-tauri" / "target" / "release"
DEFAULT_DIST = REPO.parent / "dist"

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"
# WARN：**查到了、也如实说出来了**，但它本身不构成"不要发布"。
# 存在的理由：像"这是已知的未签名测试产物"这种事，既不是 PASS（没有签名），
# 也不是 FAIL（它没有冒充发布产物）。以前只能塞进 SKIP，读起来像"没查"。
WARN = "WARN"

# 正式安装包里必须随包分发的三个可执行程序（安装目录里的最终名字）。
# Tauri 会把 externalBin 的 target triple 后缀去掉；卸载助手来自 resources。
# 它们必须逐个从**候选安装包内部**提取后验签：构建目录里的同名文件不是证据。
REQUIRED_PAYLOADS = ("qio.exe", "qio-backend.exe", "qio-uninstall-helper.exe")
ENV_7Z = "QIO_7Z"

# 历史写在**脚本所在的检出**里（不是 --repo 指的产物目录）：发布记录要跟版本一起进仓库。
SCRIPT_REPO = Path(__file__).resolve().parents[1]
HISTORY_SCHEMA = 1
DEFAULT_HISTORY = SCRIPT_REPO / "docs" / "releases" / "release-history.jsonl"


@dataclass
class Result:
    name: str
    state: str
    detail: str


@dataclass
class Gate:
    results: list[Result] = field(default_factory=list)

    def add(self, name: str, state: str, detail: str) -> None:
        self.results.append(Result(name, state, detail))

    @property
    def failed(self) -> list[Result]:
        return [r for r in self.results if r.state == FAIL]

    @property
    def warned(self) -> list[Result]:
        return [r for r in self.results if r.state == WARN]

    def report(self) -> str:
        width = max((len(r.name) for r in self.results), default=10)
        lines = [f"{'检查项'.ljust(width)}  结果   说明"]
        for r in self.results:
            lines.append(f"{r.name.ljust(width)}  {r.state}  {r.detail}")
        return "\n".join(lines)


def _configure_output() -> None:
    """报告层必须能在任何控制台编码下工作（cp1252 的发布机 / CI runner 都不能崩）。

    回归的事故形状（2026-10-02，Windows CI 抓到）：闸门的报告全是中文，而英文 Windows
    的 stdout 是 cp1252 —— 第一条 print 就抛 UnicodeEncodeError，闸门以 traceback 收场，
    「判定」根本没能跑完。做法与 scripts/frozen_worker_smoke.py 一致：

    * 老控制台（tty）：保留它自己的编码，编不出来的字符转义，绝不抛异常；
    * 重定向 / CI：直接写 UTF-8 字节，日志按 UTF-8 解码。

    判定结果与历史记录都不受编码影响。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            is_tty = bool(getattr(stream, "isatty", lambda: False)())
        except (OSError, ValueError):
            is_tty = False
        try:
            if is_tty:
                reconfigure(errors="backslashreplace")
            else:
                reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, OSError, ValueError):
            continue


def _git_commit(repo: Path) -> str:
    """当前 commit（拿不到就空串）：历史要能对上「哪一版源码出的这个包」。"""
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def make_record(gate: "Gate", installer: Path, digest: str, version: str) -> dict:
    """把一次判定压成一条历史记录（逐项状态 + 关键标识）。"""
    import datetime

    counts = {PASS: 0, FAIL: 0, SKIP: 0}
    for r in gate.results:
        counts[r.state] = counts.get(r.state, 0) + 1
    return {
        "schema": HISTORY_SCHEMA,
        "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "commit": _git_commit(SCRIPT_REPO),
        "version": version,
        "installer": installer.name,
        "installer_sha256": digest,
        "counts": counts,
        "results": {r.name: r.state for r in gate.results},
        "failed": [r.name for r in gate.failed],
    }


def append_history(path: Path, record: dict) -> None:
    """追加一条 JSONL 记录。失败只警告：闸门判定不能被「写不了历史」左右。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as exc:
        print(f"[warn] 历史记录没写成（{path}）：{exc}", file=sys.stderr)


def load_history(path: Path) -> list[dict]:
    """读回历史；坏行跳过（历史文件不该让闸门崩）。"""
    if not path.exists():
        return []
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def compare_records(previous: dict, current: dict) -> dict:
    """这次比上次：哪些项新通过 / 新失败 / 一直失败，以及检查项本身的增减。"""
    prev = previous.get("results") or {}
    cur = current.get("results") or {}
    # 只有 FAIL 才是"失败"。WARN / SKIP 不是 —— 否则"已知未签名测试产物"这种
    # 如实记录会被历史比较读成"新失败"，把诚实标注变成噪声。
    newly_failed = sorted(k for k, v in cur.items() if v == FAIL and prev.get(k) == PASS)
    newly_warned = sorted(k for k, v in cur.items() if v == WARN and prev.get(k) == PASS)
    newly_passed = sorted(k for k, v in cur.items() if v == PASS and k in prev and prev[k] != PASS)
    still_failing = sorted(k for k, v in cur.items() if v == FAIL and prev.get(k) not in (PASS, None))
    return {
        "previous_ts": previous.get("ts"),
        "previous_version": previous.get("version"),
        "previous_commit": previous.get("commit"),
        "newly_passed": newly_passed,
        "newly_failed": newly_failed,
        "newly_warned": newly_warned,
        "still_failing": still_failing,
        "added_items": sorted(set(cur) - set(prev)),
        "removed_items": sorted(set(prev) - set(cur)),
    }


def format_comparison(diff: dict) -> list[str]:
    def names(key: str) -> str:
        values = diff[key]
        return "、".join(values) if values else "无"

    lines = [
        f"与上一条比较（{diff['previous_ts']} / v{diff['previous_version']} / "
        f"{(diff['previous_commit'] or '?')[:8]}）："
    ]
    lines.append(f"  新通过：{names('newly_passed')}")
    lines.append(f"  新失败：{names('newly_failed')}")
    lines.append(f"  新警告：{names('newly_warned')}")
    lines.append(f"  一直失败：{names('still_failing')}")
    if diff["added_items"] or diff["removed_items"]:
        lines.append(f"  检查项增减：+{names('added_items')} / -{names('removed_items')}")
    return lines


def print_history(path: Path, limit: int) -> int:
    """--history：最近几条 + 最近两条的差异。"""
    records = load_history(path)
    if not records:
        print(f"没有历史记录：{path}")
        return 0
    print(f"# 发布闸门历史 {path}（{len(records)} 条）")
    print(f"{'时间':<26} {'版本':<10} {'commit':<10} {'PASS':>5} {'WARN':>5} {'FAIL':>5} {'SKIP':>5}  安装包")
    for record in records[-limit:]:
        counts = record.get("counts") or {}
        print(
            f"{(record.get('ts') or '?')[:26]:<26} {(record.get('version') or '?')[:10]:<10} "
            f"{(record.get('commit') or '?')[:8]:<10} "
            f"{counts.get(PASS, 0):>5} {counts.get(WARN, 0):>5} {counts.get(FAIL, 0):>5} "
            f"{counts.get(SKIP, 0):>5}  "
            f"{record.get('installer')}"
        )
    if len(records) >= 2:
        print()
        print("\n".join(format_comparison(compare_records(records[-2], records[-1]))))
    return 0


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _minisign_key_id(b64: str) -> tuple[str, str]:
    """从 minisign 载荷里取 (算法, key id 十六进制)。结构不合法就抛 ValueError。

    Tauri 的 .sig / latest.json.signature / 内嵌公钥都是**两层**结构：
    外层 base64 解出来是 minisign 文本（untrusted comment 行 + 一行 base64），
    内层那行才是 42 字节公钥 / 74 字节签名。实测踩过：只解一层会得到 309 字符。
    """
    outer = base64.b64decode(b64.strip().encode("ascii"), validate=False)
    text = outer.decode("utf-8", errors="replace")
    payload = ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("untrusted comment") or line.startswith("trusted comment"):
            continue
        payload = line
        break
    if not payload:
        raise ValueError("minisign 文本里没有任何 base64 载荷")
    blob = base64.b64decode(payload.encode("ascii"), validate=False)
    if len(blob) not in (42, 74):
        raise ValueError(f"minisign 载荷长度异常：{len(blob)}（应为 42 公钥 / 74 签名）")
    alg = blob[:2].decode("ascii", errors="replace")
    return alg, blob[2:10].hex()


def check_installer(gate: Gate, installer: Path) -> str:
    if not installer.exists():
        gate.add("installer", FAIL, f"找不到安装包：{installer}")
        return ""
    size_mb = installer.stat().st_size / (1024 * 1024)
    if size_mb < 50:
        gate.add("installer", FAIL, f"{installer.name} 只有 {size_mb:.1f} MB，不像一个含模型与后端的完整包")
    else:
        gate.add("installer", PASS, f"{installer.name}（{size_mb:.1f} MB）")
    digest = sha256_of(installer)
    gate.add("installer.sha256", PASS, digest)
    return digest


def check_sums(gate: Gate, dist: Path, installer: Path, digest: str) -> None:
    sums = dist / "SHA256SUMS.txt"
    if not sums.exists():
        gate.add("sha256sums", SKIP, f"没有 {sums}（发布目录里未汇总）")
        return
    entries: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) == 2:
            entries[parts[0]] = parts[1].lower()
    recorded = entries.get(installer.name)
    if recorded is None:
        gate.add("sha256sums", FAIL, f"SHA256SUMS.txt 里没有 {installer.name}")
    elif recorded != digest:
        gate.add("sha256sums", FAIL, f"{installer.name} 哈希不一致：清单 {recorded[:16]}… vs 实际 {digest[:16]}…")
    else:
        gate.add("sha256sums", PASS, f"{installer.name} 与 SHA256SUMS.txt 一致")


def check_manifest(gate: Gate, dist: Path, installer: Path, conf: dict) -> None:
    manifest_path = dist / "latest.json"
    if not manifest_path.exists():
        gate.add("latest.json", FAIL, f"缺少更新清单：{manifest_path}")
        return
    try:
        raw = manifest_path.read_bytes()
        if raw[:3] == b"\xef\xbb\xbf":
            gate.add("latest.json.bom", FAIL, "清单带 UTF-8 BOM：Rust 侧 serde_json 会解析失败")
        else:
            gate.add("latest.json.bom", PASS, "无 BOM")
        manifest = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError) as exc:
        gate.add("latest.json", FAIL, f"解析失败：{exc}")
        return
    version = str(manifest.get("version") or "")
    conf_version = str(conf.get("version") or "")
    if not version:
        gate.add("latest.json.version", FAIL, "清单里没有 version")
    elif version != conf_version:
        gate.add("latest.json.version", FAIL, f"清单 {version} != tauri.conf.json {conf_version}")
    else:
        gate.add("latest.json.version", PASS, version)
    platforms = manifest.get("platforms") or {}
    entry = platforms.get("windows-x86_64") or {}
    url = str(entry.get("url") or "")
    if not url:
        gate.add("latest.json.url", FAIL, "缺少 windows-x86_64.url")
    elif Path(url).name != installer.name:
        gate.add("latest.json.url", FAIL, f"清单指向 {Path(url).name}，实际安装包是 {installer.name}")
    else:
        gate.add("latest.json.url", PASS, Path(url).name)
    sig = str(entry.get("signature") or "").strip()
    if not sig:
        gate.add("latest.json.signature", FAIL, "缺少签名：更新包没有签名等于没有更新保障")
        return
    try:
        alg, key_id = _minisign_key_id(sig)
    except ValueError as exc:
        gate.add("latest.json.signature", FAIL, f"签名结构不合法：{exc}")
        return
    pubkey = str(((conf.get("plugins") or {}).get("updater") or {}).get("pubkey") or "")
    if not pubkey:
        gate.add("latest.json.signature", FAIL, "tauri.conf.json 里没有内嵌 updater 公钥")
        return
    try:
        _palg, pkey_id = _minisign_key_id(pubkey)
    except ValueError as exc:
        gate.add("latest.json.signature", FAIL, f"内嵌公钥结构不合法：{exc}")
        return
    if key_id != pkey_id:
        gate.add(
            "latest.json.signature",
            FAIL,
            f"签名 key id {key_id} 与内嵌公钥 {pkey_id} 不一致：这个签名不是应用信任的钥匙签的",
        )
    else:
        gate.add(
            "latest.json.signature",
            PASS,
            f"签名结构合法（alg={alg}，key id={key_id} 与内嵌公钥一致；"
            "密码学验签见 latest.json.signature.verified）",
        )


def check_sig_file(gate: Gate, dist: Path, installer: Path) -> None:
    sig_path = installer.with_name(installer.name + ".sig")
    if not sig_path.exists():
        gate.add("installer.sig", FAIL, f"缺少 {sig_path.name}")
        return
    try:
        alg, key_id = _minisign_key_id(sig_path.read_text(encoding="utf-8", errors="replace"))
    except ValueError as exc:
        gate.add("installer.sig", FAIL, f"{sig_path.name} 结构不合法：{exc}")
        return
    gate.add("installer.sig", PASS, f"{sig_path.name} 结构合法（alg={alg}，key id={key_id}）")


class PayloadExtractionError(RuntimeError):
    """安装包解包失败 / 本机没有解包工具。消息必须可操作。"""

    def __init__(self, message: str, *, capability_missing: bool = False) -> None:
        super().__init__(message)
        # capability_missing=True 表示"本机没有解包能力"，不是产物的问题：
        # 普通诊断模式可以 SKIP，正式模式必须 FAIL。
        self.capability_missing = capability_missing


@dataclass
class ExtractedPayloads:
    """从候选安装包内部解出来的随包程序（按最终文件名归组，可能同名多份）。"""

    files: dict[str, list[Path]]
    workdir: Path

    @property
    def missing(self) -> list[str]:
        return [name for name in REQUIRED_PAYLOADS if not self.files.get(name)]


def _seven_zip_candidates(env) -> list[Path]:
    """常见 7-Zip 安装位置；只用于本机找不到 PATH 条目时的兜底。"""
    candidates: list[Path] = []
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA", "ProgramData"):
        raw = str(env.get(env_name) or "").strip()
        if not raw:
            continue
        root = Path(raw)
        candidates += [
            root / "7-Zip" / "7z.exe",
            root / "7-Zip" / "7za.exe",
            root / "Programs" / "7-Zip" / "7z.exe",
            root / "chocolatey" / "bin" / "7z.exe",
            root / "scoop" / "shims" / "7z.exe",
        ]
    return candidates


def find_7zip(env=None) -> str | None:
    """找 7z / 7za：QIO_7Z 优先，其次 PATH，最后常见安装位置。

    找不到返回 None（调用方决定 FAIL 还是 SKIP）。QIO_7Z 显式指错则直接报错，
    不静默退回 PATH —— 否则"配置了却没生效"会被误读成本机没有解包能力。
    """
    env = os.environ if env is None else env
    raw = str(env.get(ENV_7Z) or "").strip()
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(raw)
        if found:
            return found
        raise PayloadExtractionError(
            f"{ENV_7Z} 指向的 7-Zip 不存在：{raw}（应指向 7z.exe / 7za.exe）"
        )
    for name in ("7z", "7za", "7z.exe", "7za.exe"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in _seven_zip_candidates(env):
        if candidate.is_file():
            return str(candidate)
    return None


def _run_extractor(cmd: list[str], runner=None):
    try:
        if runner is not None:
            return runner(cmd)
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=900)
    except FileNotFoundError as exc:
        raise PayloadExtractionError(
            f"解包工具无法执行：{cmd[0]}（{exc}）", capability_missing=True
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise PayloadExtractionError(f"解包工具执行失败：{cmd[0]}（{exc}）") from exc


def _proc_tail(proc) -> str:
    text = ((getattr(proc, "stdout", "") or "") + "\n" + (getattr(proc, "stderr", "") or "")).strip()
    return text[-1000:]


def extract_payloads_from_installer(
    installer: Path,
    dest: Path | None = None,
    *,
    seven_zip: str | None = None,
    runner=None,
) -> ExtractedPayloads:
    """用 7-Zip 把**候选安装包**解到临时目录，再按文件名收集三个随包程序。

    只读取安装包，不执行、不安装它。返回的每个路径都必须是解包目录里的文件；
    构建目录里恰好存在的同名文件绝不能出现在这里（正式闸门的通过证据只能来自包内）。
    """
    installer = Path(installer)
    if not installer.is_file():
        raise PayloadExtractionError(f"找不到候选安装包：{installer}")
    tool = str(seven_zip) if seven_zip else find_7zip()
    if not tool:
        raise PayloadExtractionError(
            "找不到 7-Zip 解包工具（7z/7za）：无法核对安装包内的 "
            + " / ".join(REQUIRED_PAYLOADS)
            + "。请安装 7-Zip，或设置 QIO_7Z 指向 7z.exe；构建目录里的同名文件"
            "不能代替包内文件 —— 正式模式必须从候选安装包内部提取。",
            capability_missing=True,
        )
    workdir = Path(dest) if dest else Path(tempfile.mkdtemp(prefix="qio-gate-payloads-"))
    workdir.mkdir(parents=True, exist_ok=True)
    cmd = [tool, "x", "-y", f"-o{workdir}", str(installer)]
    proc = _run_extractor(cmd, runner)
    if proc.returncode != 0:
        raise PayloadExtractionError(
            f"7-Zip 解包失败（{installer.name}，exit {proc.returncode}）：{_proc_tail(proc)}。"
            f'请确认安装包完整；可手动运行 "{tool}" x -y -o<临时目录> "{installer}" 核对。'
        )
    by_lower = {name.lower(): name for name in REQUIRED_PAYLOADS}
    files: dict[str, list[Path]] = {name: [] for name in REQUIRED_PAYLOADS}
    for path in sorted(workdir.rglob("*")):
        if not path.is_file():
            continue
        canonical = by_lower.get(path.name.lower())
        if canonical is not None:
            files[canonical].append(path)
    return ExtractedPayloads(files=files, workdir=workdir)


def _fixture_installer_extractor(installer: Path, dest: Path) -> ExtractedPayloads:
    """自检/测试专用提取器：合成安装包把三个 payload 追加成 ZIP。

    只由 --synthetic-fixture 与测试注入（合成夹具没有真实 NSIS 归档）。证据仍然来自
    安装包文件本身；生产路径走 7-Zip 解包，绝不读构建目录。
    """
    import zipfile

    installer = Path(installer)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    files: dict[str, list[Path]] = {name: [] for name in REQUIRED_PAYLOADS}
    by_lower = {name.lower(): name for name in REQUIRED_PAYLOADS}
    try:
        with zipfile.ZipFile(installer) as archive:
            for member in archive.infolist():
                canonical = by_lower.get(Path(member.filename).name.lower())
                if canonical is None:
                    continue
                target = dest / canonical
                if target.exists():
                    target = dest / f"{len(files[canonical]) + 1}-{canonical}"
                target.write_bytes(archive.read(member))
                files[canonical].append(target)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PayloadExtractionError(
            f"合成安装包里读不出 ZIP payload 夹具（{installer.name}）：{exc}。"
            "该提取器只用于 --synthetic-fixture / 测试；真实发布必须用 7-Zip 解包。"
        ) from exc
    return ExtractedPayloads(files=files, workdir=dest)


def _gate_signtool() -> str | None:
    """闸门用的 signtool；没有就返回 None（检查项会明确 SKIP，不假装通过）。"""
    try:
        return release_signing.resolve_signtool(None)
    except release_signing.SigningError:
        return None


def _gate_authenticode(path: Path, trust_verifier=None, *, formal: bool = False) -> dict:
    result = release_signing.inspect_authenticode(
        path,
        signtool=None if trust_verifier else _gate_signtool(),
        verifier=trust_verifier,
    )
    if formal and result["state"] == SKIP:
        # 正式发布不允许"本机没工具所以没查"：SKIP 必须是 FAIL。
        result = dict(result)
        result["state"] = FAIL
        result["detail"] = (
            str(result["detail"])
            + "；正式模式不允许 SKIP：必须由 signtool verify /pa 证明证书链与信任策略"
        )
    return result


def _synthetic_trust(path: Path) -> tuple[int, str]:
    """合成夹具没有真实证书链：结构检查仍然执行，信任验证明确标注为未评估。

    只由 `--synthetic-fixture` 打开（离线测试夹具）；真实发布路径永远走 signtool verify /pa。
    """
    return 0, f"synthetic fixture: trust not evaluated for {Path(path).name}"


def _report_payload_authenticode(
    gate: Gate,
    installer: Path,
    extracted: ExtractedPayloads,
    trust_verifier,
    formal: bool,
) -> None:
    """逐个验**包内**三个随包程序；缺任何一个都 FAIL（构建目录同名文件不算证据）。"""
    missing = extracted.missing
    if missing:
        gate.add(
            "authenticode.payloads",
            FAIL,
            f"候选安装包 {installer.name} 里缺少随包程序：{'、'.join(missing)}"
            "（已从包内解包核对；构建目录里的同名文件不能代替包内文件）",
        )
        return

    results: list[tuple[str, dict]] = []
    for name in REQUIRED_PAYLOADS:
        paths = extracted.files[name]
        for index, path in enumerate(paths, 1):
            label = f"包内 {name}" + (f" #{index}" if len(paths) > 1 else "")
            results.append((label, _gate_authenticode(path, trust_verifier, formal=formal)))

    failures = [f"{label}: {res['detail']}" for label, res in results if res["state"] == FAIL]
    skips = [f"{label}: {res['detail']}" for label, res in results if res["state"] == SKIP]
    if failures:
        gate.add("authenticode.payloads", FAIL, "；".join(failures))
    elif skips:
        gate.add("authenticode.payloads", SKIP, "；".join(skips))
    else:
        gate.add(
            "authenticode.payloads",
            PASS,
            "候选安装包内 " + "、".join(REQUIRED_PAYLOADS)
            + " 的 Authenticode 均通过 signtool verify /pa",
        )


def check_authenticode(
    gate: Gate,
    installer: Path,
    trust_verifier=None,
    *,
    formal: bool = False,
    payload_extractor=None,
    allow_unsigned: bool = False,
) -> None:
    """Authenticode：最终安装器 + **从候选安装包内部解出来的**三个随包程序。

    单独拆成两项：
      * authenticode.installer —— 最终 setup.exe 的 PE 证书目录与信任；
      * authenticode.payloads  —— 用 7-Zip 解包后逐个核对 qio.exe / qio-backend.exe /
        qio-uninstall-helper.exe。构建目录里的同名文件**不能**作为通过证据（#11 返修）。
    普通诊断模式没有 signtool / 7-Zip 时 SKIP（明确说"本机能力不足"）；formal=True
    时同样的 SKIP 一律变 FAIL，缺文件 / 解包失败也是 FAIL。
    """
    if allow_unsigned:
        # 显式无签名发布（-UnsignedRelease）：不是"没查"，是"这一版决定不签"。
        # 两项都记 WARN 并说清后果，绝不装作通过；其余检查（更新签名/清单/模型）照旧。
        detail = (
            "本次发布显式不带 Authenticode（unsigned-release，与 0.3.5/0.3.6 一致）："
            "Windows 会显示未知发布者；应用内更新的 minisign 签名仍单独校验"
        )
        gate.add("authenticode.installer", WARN, detail)
        gate.add("authenticode.payloads", WARN, detail)
        return

    result = _gate_authenticode(installer, trust_verifier, formal=formal)
    gate.add("authenticode.installer", result["state"], result["detail"])

    if payload_extractor is None:
        workdir = Path(tempfile.mkdtemp(prefix="qio-gate-payloads-"))
        try:
            extracted = extract_payloads_from_installer(installer, workdir)
        except PayloadExtractionError as exc:
            shutil.rmtree(workdir, ignore_errors=True)
            state = FAIL if (formal or not exc.capability_missing) else SKIP
            gate.add("authenticode.payloads", state, str(exc))
            return
        try:
            _report_payload_authenticode(gate, installer, extracted, trust_verifier, formal)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return

    # 测试/自检注入：合成安装包的内嵌 ZIP 提取器；正式 CLI 永远不会走到这里。
    fixture_dir = Path(tempfile.mkdtemp(prefix="qio-gate-fixture-payloads-"))
    try:
        extracted = payload_extractor(installer, fixture_dir)
    except PayloadExtractionError as exc:
        state = FAIL if (formal or not exc.capability_missing) else SKIP
        gate.add("authenticode.payloads", state, str(exc))
        shutil.rmtree(fixture_dir, ignore_errors=True)
        return
    try:
        _report_payload_authenticode(gate, installer, extracted, trust_verifier, formal)
    finally:
        shutil.rmtree(fixture_dir, ignore_errors=True)


def _verify_minisign_file(pubkey: str, sig_text: str, artifact: Path) -> dict:
    try:
        return minisign_verify.verify_file(pubkey, sig_text, artifact)
    except minisign_verify.MinisignError as exc:
        raise ValueError(str(exc)) from exc


def check_updater_signature_verified(gate: Gate, dist: Path, installer: Path, conf: dict) -> None:
    """应用内更新签名必须**密码学**对应最终安装包字节。

    #11 的核心：安装器在 NSIS 完成后又被 Authenticode 签名，旧 .sig 结构合法但签的是
    签名前的字节。这里用内嵌 updater 公钥做 Ed25519 真实验签，旧签名会立刻红。
    """
    pubkey = str(((conf.get("plugins") or {}).get("updater") or {}).get("pubkey") or "")
    sig_path = installer.with_name(installer.name + ".sig")
    if not sig_path.exists():
        gate.add("installer.sig.verified", SKIP, f"缺 {sig_path.name}（installer.sig 已单独判 FAIL）")
    elif not pubkey:
        gate.add("installer.sig.verified", FAIL, "tauri.conf.json 里没有内嵌 updater 公钥")
    else:
        try:
            info = _verify_minisign_file(
                pubkey, sig_path.read_text(encoding="utf-8", errors="replace"), installer
            )
        except (OSError, ValueError) as exc:
            gate.add("installer.sig.verified", FAIL, f"{sig_path.name} 对最终安装包验签失败：{exc}")
        else:
            gate.add(
                "installer.sig.verified",
                PASS,
                f"{sig_path.name} 对最终安装包 Ed25519 验签通过（key id {info['key_id']}）",
            )

    latest = dist / "latest.json"
    if not latest.exists():
        gate.add("latest.json.signature.verified", SKIP, "没有 latest.json（latest.json 已单独判 FAIL）")
        return
    try:
        manifest = json.loads(latest.read_text(encoding="utf-8"))
        signature = str(
            ((manifest.get("platforms") or {}).get("windows-x86_64") or {}).get("signature") or ""
        )
    except (OSError, ValueError) as exc:
        gate.add("latest.json.signature.verified", FAIL, f"latest.json 解析失败：{exc}")
        return
    if not signature:
        gate.add("latest.json.signature.verified", FAIL, "latest.json 没有 windows-x86_64.signature")
    elif not pubkey:
        gate.add("latest.json.signature.verified", FAIL, "tauri.conf.json 里没有内嵌 updater 公钥")
    else:
        try:
            info = _verify_minisign_file(pubkey, signature, installer)
        except ValueError as exc:
            gate.add("latest.json.signature.verified", FAIL, f"latest.json 签名对最终安装包验签失败：{exc}")
        else:
            gate.add(
                "latest.json.signature.verified",
                PASS,
                f"latest.json 签名对最终安装包 Ed25519 验签通过（key id {info['key_id']}）",
            )


def _fmt_time(ts: float) -> str:
    import datetime

    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def check_sidecar(gate: Gate, installer: Path) -> None:
    """包里的后端是不是**这一版源码**构建出来的。

    这个检查存在的理由是一次真实事故：安装包里的后端比源码早一个多月，
    内置模型加载失败后静默退回 BM25，包看起来是好的。
    """
    if not BINARIES.exists():
        gate.add("sidecar", FAIL, f"没有 sidecar 目录：{BINARIES}（tauri build 会直接把包打失败）")
        return
    candidates = sorted(BINARIES.glob("qio-backend-*.exe"))
    if not candidates:
        gate.add("sidecar", FAIL, f"{BINARIES} 里没有 qio-backend-*.exe")
        return
    sidecar = candidates[-1]
    digest = sha256_of(sidecar)
    sidecar_mtime = sidecar.stat().st_mtime
    gate.add(
        "sidecar",
        PASS,
        f"{sidecar.name}（{sidecar.stat().st_size / (1024 * 1024):.1f} MB，"
        f"{_fmt_time(sidecar_mtime)}，sha256 {digest[:16]}…）",
    )

    staged = RELEASE_DIR / "qio-backend.exe"
    if installer.exists() and sidecar_mtime > installer.stat().st_mtime:
        gate.add(
            "sidecar.fresh",
            FAIL,
            f"安装包（{_fmt_time(installer.stat().st_mtime)}）比 sidecar（{_fmt_time(sidecar_mtime)}）旧："
            "dist 里这个包包含的是更早构建的后端，必须重新打包再发布",
        )
        return
    if not staged.exists():
        gate.add("sidecar.fresh", SKIP, f"没有 {staged}，无法逐字节比对打包时用的后端")
        return
    staged_digest = sha256_of(staged)
    if staged_digest != digest:
        gate.add(
            "sidecar.fresh",
            FAIL,
            "binaries 里的 sidecar 与最近一次 release 构建的后端不一致（重打包会换掉包里的后端）："
            f"binaries {digest[:12]}… @{_fmt_time(sidecar_mtime)} vs "
            f"release {staged_digest[:12]}… @{_fmt_time(staged.stat().st_mtime)}",
        )
    else:
        gate.add("sidecar.fresh", PASS, "sidecar 与 release 构建的后端逐字节一致")


ACCELERATOR_HOSTS = (
    "gh.llkk.cc",
    "ghproxy.net",
    "ghproxy.com",
    "gh-proxy.com",
    "ghfast.top",
    "ghproxy.cc",
)


def _zip_entry_digest(archive: zipfile.ZipFile, name: str, chunk: int = 1 << 20) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    with archive.open(name) as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            total += len(block)
            digest.update(block)
    return total, digest.hexdigest()


def check_model_pack(gate: Gate, dist: Path) -> None:
    """模型包：models.json 与内容寻址的 zip 必须自洽，且下载地址不能用第三方加速节点。

    2026-11-30 起模型不再打进安装包，改为独立模型包（包名就是内容 sha256）。
    这一项替代原来的「resources/models 与 model_manifest.json 对账」。
    """
    manifest_path = dist / "models" / "models.json"
    if not manifest_path.is_file():
        gate.add(
            "model_pack",
            FAIL,
            f"缺少模型包清单 {manifest_path}：安装包已不内置模型，发布必须同时带上 models.json 与模型包",
        )
        return
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        gate.add("model_pack", FAIL, f"{manifest_path} 解析失败：{exc}")
        return

    name = str(manifest.get("name") or "")
    digest = str(manifest.get("sha256") or "")
    size = int(manifest.get("size") or -1)
    files = manifest.get("files") or []
    urls = [str(url) for url in (manifest.get("urls") or [])]

    problems: list[str] = []
    if not name:
        problems.append("缺 name")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        problems.append(f"sha256 不合法：{digest!r}")
    if not files:
        problems.append("files 为空")
    if not urls:
        problems.append("urls 为空：客户端没有下载地址")
    for url in urls:
        host = (urlparse(url).hostname or "").lower()
        if any(host == bad or host.endswith("." + bad) for bad in ACCELERATOR_HOSTS):
            problems.append(f"下载地址指向第三方加速节点（2026-11-26 522 事故根因）：{url}")

    pack = dist / "models" / name / f"{digest}.zip"
    if not pack.is_file():
        problems.append(f"缺少模型包文件：{pack}")
    else:
        actual_size = pack.stat().st_size
        if size != actual_size:
            problems.append(f"模型包体积不符（清单 {size} vs 实际 {actual_size}）")
        actual_digest = sha256_of(pack)
        if actual_digest != digest:
            problems.append(
                f"模型包 sha256 不符（清单 {digest[:12]}… vs 实际 {actual_digest[:12]}…）"
            )
        try:
            with zipfile.ZipFile(pack) as archive:
                entries = {item for item in archive.namelist() if not item.endswith("/")}
                for entry in files:
                    rel = str(entry.get("path") or "")
                    if rel not in entries:
                        problems.append(f"模型包里缺 {rel}")
                        continue
                    actual_bytes, actual = _zip_entry_digest(archive, rel)
                    if int(entry.get("size") or -1) != actual_bytes:
                        problems.append(
                            f"{rel} 体积不符（清单 {entry.get('size')} vs 实际 {actual_bytes}）"
                        )
                    elif str(entry.get("sha256") or "") != actual:
                        problems.append(f"{rel} sha256 不符")
        except (OSError, zipfile.BadZipFile) as exc:
            problems.append(f"模型包无法读取：{exc}")

    if problems:
        gate.add("model_pack", FAIL, "；".join(problems))
    else:
        gate.add(
            "model_pack",
            PASS,
            f"{name} {digest[:12]}…（{size} 字节，{len(files)} 个文件，{len(urls)} 个下载地址）",
        )


def check_update_manifest(gate: Gate, dist: Path, conf: dict, *, required: bool = True) -> None:
    """增量更新清单（v2）：客户端据此决定「装哪些文件、装成哪一版」。

    latest.json 只说明「有新版本」，真正写文件的是这份清单。它在 0.3.6 的发布链里
    生成、签名、上传都排在闸门之后，产物不一致只能等发布完才发现；这里把它拉进闸门：
    版本必须等于本次发布的版本、每个文件必须有地址与哈希、签名必须能被内置公钥验证。
    """
    path = dist / "updates" / "qio-update.json"
    sig_path = dist / "updates" / "qio-update.json.sig"
    if not path.is_file():
        if required:
            gate.add(
                "update_manifest",
                FAIL,
                f"缺少增量清单：{path}（没有它客户端只能走整包；如确实要只发整包，用 --skip-incremental）",
            )
        else:
            gate.add(
                "update_manifest",
                WARN,
                "本次显式跳过增量（--skip-incremental）：没有 v2 清单，客户端走整包",
            )
        return
    try:
        raw = path.read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as exc:
        gate.add("update_manifest", FAIL, f"增量清单解析失败：{exc}")
        return

    problems: list[str] = []
    version = str(manifest.get("version") or "")
    conf_version = str(conf.get("version") or "")
    if version != conf_version:
        problems.append(f"清单版本 {version!r} != tauri.conf.json {conf_version!r}")
    if int(manifest.get("schema") or 0) != 2:
        problems.append(f"schema 不是 2：{manifest.get('schema')!r}")
    files = manifest.get("files") or []
    if not files:
        problems.append("files 为空")
    broken = [
        str(entry.get("path") or "<无路径>")
        for entry in files
        if not (entry.get("urls") or [])
        or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256") or ""))
    ]
    if broken:
        problems.append(f"{len(broken)} 个文件条目缺下载地址或哈希：{broken[:3]}")

    pubkey = str(((conf.get("plugins") or {}).get("updater") or {}).get("pubkey") or "")
    sig_text = ""
    if not sig_path.is_file():
        problems.append("缺少 qio-update.json.sig")
    else:
        sig_text = sig_path.read_text(encoding="utf-8", errors="replace")
    if not pubkey:
        problems.append("tauri.conf.json 里没有内嵌 updater 公钥")

    verified_key = ""
    if sig_path.is_file() and pubkey:
        try:
            info = _verify_minisign_file(pubkey, sig_text, path)
        except (OSError, ValueError) as exc:
            problems.append(f"清单签名验签失败：{exc}")
        else:
            verified_key = str(info.get("key_id") or "")

    if problems:
        gate.add("update_manifest", FAIL, "；".join(problems))
    else:
        gate.add(
            "update_manifest",
            PASS,
            f"{version}，{len(files)} 个文件，签名 key id {verified_key}",
        )


def _resource_entries(resources: object):
    """把 bundle.resources（映射或列表）摊平成路径字符串。"""
    if isinstance(resources, dict):
        for src, dst in resources.items():
            yield str(src)
            yield str(dst)
    elif isinstance(resources, (list, tuple)):
        for item in resources:
            yield str(item)


def bundles_models_dir(resources: object) -> bool:
    """安装包会不会带上 `models/` **目录**。

    只认目录段：`resources/models/bge…`、`resources/models/**` 算；
    `resources/models.json`（独立模型包的清单，要随包分发）不算。
    早先这里用 `"models" in json.dumps(resources)` 做子串判断，M1 把清单改名成
    models.json 后它把清单误判成内置模型，导致发布闸门在正确的产物上报红。
    """
    for raw in _resource_entries(resources):
        parts = [p for p in raw.replace("\\", "/").split("/") if p and p not in (".", "..")]
        if any(p.strip().lower() == "models" for p in parts):
            return True
    return False


def check_bundle_config(gate: Gate, conf: dict) -> None:
    bundle = conf.get("bundle") or {}
    problems: list[str] = []
    external = bundle.get("externalBin") or []
    if not any(str(x).endswith("qio-backend") for x in external):
        problems.append("externalBin 里没有 qio-backend")
    resources = bundle.get("resources") or {}
    if bundles_models_dir(resources):
        problems.append(
            "resources 里仍有 models 目录：安装包会重新带上内置模型（2026-11-30 起模型走独立模型包）"
        )
    if not bundle.get("createUpdaterArtifacts"):
        problems.append("createUpdaterArtifacts 未开启：更新包不会带签名")
    if problems:
        gate.add("bundle.config", FAIL, "；".join(problems))
    else:
        # 注意口径：这一项只看**源码配置**是否自洽。实际产物到底有没有更新签名，
        # 由 updater.artifacts 按产物判定 —— 上一阶段就是在这里漏过一次：
        # 构建用 --config 关掉了 createUpdaterArtifacts，产物没有签名，这里却报 PASS。
        gate.add(
            "bundle.config",
            PASS,
            "源码配置自洽（externalBin / 无内置 models / createUpdaterArtifacts=true）；"
            "实际产物是否带更新签名见 updater.artifacts",
        )


def check_nsis_strings(gate: Gate, installer: Path, conf: dict) -> None:
    try:
        blob = installer.read_bytes()
    except OSError as exc:
        gate.add("nsis.payload", FAIL, f"读不出安装包：{exc}")
        return
    version = str(conf.get("version") or "")
    problems: list[str] = []
    if b"Nullsoft" not in blob:
        problems.append("没有 Nullsoft 标记（不像 NSIS 安装包）")
    # PE 版本资源是 UTF-16LE，命令/资源字符串里可能有 ASCII 形式：两种都查
    version_bytes = [version.encode("ascii", errors="ignore"), version.encode("utf-16-le")]
    if version and not any(v and v in blob for v in version_bytes):
        problems.append(f"包内没有找到版本号 {version}（ASCII 与 UTF-16LE 都查过）")
    if b"QIO" not in blob:
        problems.append("包内没有产品名 QIO")
    if problems:
        gate.add("nsis.payload", FAIL, "；".join(problems))
    else:
        gate.add("nsis.payload", PASS, f"NSIS 结构标记、产品名与版本号 {version} 都在")


# ---------------------------------------------------------------------------
# 安装器契约（静态）与构建配置身份
#
# 为什么这几项是"静态"的：真机跑一次安装/卸载需要能写注册表的桌面会话。
# 本会话的沙箱给子进程的是受限令牌（WriteRegStr / DeleteRegKey 静默 ACCESS_DENIED），
# CI runner 上也没有装出来的应用。但"卸载时到底删了什么"是**源码里可判定的事实**，
# 而且恰恰是最容易在后续重构里被悄悄改坏的地方（比如有人图省事把 DeleteRegValue
# 改成 DeleteRegKey，就把用户状态一起删了）。
# ---------------------------------------------------------------------------

INSTALL_LOCATION_KEY = r"Software\qio\QIO"
# 这个键下**不属于安装信息**的值：后端写的数据库身份基线（用户状态）。
USER_STATE_VALUES = ("DbBaseline",)
# 数据目录：保留与否只能由「删除应用数据」复选框决定，卸载钩子不许碰。
APP_DATA_DIRS = (r"$APPDATA\com.qio.app", r"$LOCALAPPDATA\com.qio.app")


def nsis_hooks_path(conf: dict) -> Path | None:
    """tauri.conf.json 里 bundle.windows.nsis.installerHooks 指向的 .nsh（相对配置目录）。"""
    windows = ((conf.get("bundle") or {}).get("windows") or {})
    rel = (windows.get("nsis") or {}).get("installerHooks") or ""
    if not rel:
        return None
    return (TAURI_CONF.parent / str(rel)).resolve()


def _uninstall_hook_body(text: str) -> str | None:
    """把卸载钩子宏（PREUNINSTALL / POSTUNINSTALL）的正文拼起来；都没有就返回 None。"""
    bodies: list[str] = []
    for name in ("NSIS_HOOK_PREUNINSTALL", "NSIS_HOOK_POSTUNINSTALL"):
        bodies += re.findall(r"!macro\s+" + re.escape(name) + r"\b(.*?)!macroend", text, re.S)
    return "\n".join(bodies) if bodies else None


def _preuninstall_hook_body(text: str) -> str | None:
    """只取 NSIS_HOOK_PREUNINSTALL 的正文（sidecar 所有权判定在这一段里）。"""
    bodies = re.findall(r"!macro\s+NSIS_HOOK_PREUNINSTALL\b(.*?)!macroend", text, re.S)
    return "\n".join(bodies) if bodies else None


def check_uninstall_contract(gate: Gate, conf: dict) -> None:
    """普通卸载必须清掉**安装信息**，且**绝不能**动用户状态与数据目录。"""
    hooks = nsis_hooks_path(conf)
    if hooks is None:
        gate.add(
            "uninstall.contract",
            FAIL,
            "没有配置 bundle.windows.nsis.installerHooks：Tauri 默认的卸载段只在"
            "「删除应用数据」勾选时才清理安装位置记录，于是普通卸载会留下 "
            f"{INSTALL_LOCATION_KEY}，下一次安装会把默认目录指到一个已经被删掉的路径",
        )
        return
    if not hooks.exists():
        gate.add("uninstall.contract", FAIL, f"installerHooks 指向的文件不存在：{hooks}")
        return
    text = hooks.read_text(encoding="utf-8", errors="replace")
    body = _uninstall_hook_body(text)
    if body is None:
        gate.add(
            "uninstall.contract",
            FAIL,
            f"{hooks.name} 里没有 NSIS_HOOK_POSTUNINSTALL / NSIS_HOOK_PREUNINSTALL："
            "文件在、但什么都没挂上（Tauri 只会插入存在的宏）",
        )
        return

    problems: list[str] = []
    if not re.search(r'DeleteRegValue\s+SHCTX\s+"Software\\qio\\QIO"\s+""', body):
        problems.append("没有删除安装位置（该键的默认值）的 DeleteRegValue")
    for stmt in re.findall(r"DeleteRegKey[^\r\n]*", body):
        if "Software\\qio" in stmt and "/ifempty" not in stmt:
            problems.append(
                "对整个 Software\\qio\\QIO 用了不带 /ifempty 的 DeleteRegKey："
                "会把 DbBaseline（用户状态）一起删掉，等于改了数据保留策略"
            )
    for value in USER_STATE_VALUES:
        if re.search(r"DeleteRegValue[^\r\n]*" + re.escape(value), body):
            problems.append(f"在删用户状态值 {value}")
    for directory in APP_DATA_DIRS:
        if directory in body:
            problems.append(f"碰了数据目录 {directory}（保留策略只能由「删除应用数据」复选框决定）")
    if re.search(r"\bRMDir\b[^\r\n]*com\.qio\.app", body, re.I):
        problems.append("在卸载钩子里删数据目录")

    # --- sidecar 所有权（P4-A，2026-10-03） ---------------------------------
    # 卸载前必须**按所有权记录**收 sidecar，绝不能按可执行文件名。
    # 为什么是硬门禁：CheckIfAppIsRunning 走 nsis_tauri_utils 的
    # FindProcessCurrentUser / KillProcessCurrentUser，只认 exe 名 —— 两份 QIO 安装并存时
    # 卸载 A 会连 B 的 sidecar 一起杀（已确认 Bug）。谁把这行加回来，闸门就红。
    pre = _preuninstall_hook_body(text)
    if pre is None:
        problems.append("没有 NSIS_HOOK_PREUNINSTALL：卸载前不会收本安装实例的 sidecar")
    else:
        if re.search(r'CheckIfAppIsRunning\s+"qio-backend\.exe"', pre):
            problems.append(
                "卸载钩子又用 CheckIfAppIsRunning 按**可执行文件名**收 sidecar："
                "两份安装并存时会误杀另一份的 sidecar（已确认 Bug）"
            )
        if "qio-uninstall-helper.exe" not in pre or "--close-installation" not in pre:
            problems.append(
                "卸载钩子没有调用 qio-uninstall-helper.exe --close-installation："
                "sidecar 收不干净（运行中的 qio-backend.exe 删不掉也覆盖不了）"
            )
    guard = hooks.parent / "qio-ownership.nsh"
    if not guard.exists():
        problems.append(
            f"缺少所有权守卫宏 {guard.name}：构建期模板补丁要靠它替换掉模板里按名字杀 qio.exe 的那一处"
        )
    elif "!macro QIO_CloseMainExeIfOwned" not in guard.read_text(encoding="utf-8", errors="replace"):
        problems.append(f"{guard.name} 里没有 QIO_CloseMainExeIfOwned 宏定义")
    # SCRIPT_REPO 是脚本自己所在的检出（set_repo 会改 REPO，自检时 REPO 指向合成目录）
    # 构建期模板补丁：hook 里必须有**编译期门禁**（!ifndef QIO_OWNERSHIP_PATCHED → !error）。
    # 有它才谈得上"补丁真的进了产物"：没打补丁的编译会直接失败，构建成功即补丁生效。
    # （不要用"事后在产物里找字符串"来判定：NSIS 用 LZMA 压整包，字符串搜不到，会假阴性。）
    if "!ifndef QIO_OWNERSHIP_PATCHED" not in text:
        problems.append(
            "installer-hooks.nsh 里没有 !ifndef QIO_OWNERSHIP_PATCHED 编译期门禁："
            "没打模板补丁也能编译成功，于是可能出一个卸载会误杀另一份安装的包"
        )
    patch_script = SCRIPT_REPO / "scripts" / "patch_nsis_template.py"
    if not patch_script.exists():
        problems.append(
            "缺少 scripts/patch_nsis_template.py：没有它，模板卸载段里按名字杀 qio.exe 的那一处"
            "不会被替换，卸载 A 会杀掉另一份安装的壳（壳死 → job 关闭 → backend 也死）"
        )

    nsis_conf = (((conf.get("bundle") or {}).get("windows") or {}).get("nsis") or {})
    mode = str(nsis_conf.get("installMode") or "currentUser（未显式配置，Tauri 默认）")
    if problems:
        gate.add("uninstall.contract", FAIL, "；".join(problems))
    else:
        gate.add(
            "uninstall.contract",
            PASS,
            f"卸载钩子会清安装信息（{INSTALL_LOCATION_KEY} 的默认值与 Installer Language），"
            f"且用 /ifempty 保留 DbBaseline；installMode={mode}",
        )


def check_repo_identity(gate: Gate) -> None:
    """产物必须能对到某一版源码：把当前 commit 写进判定结果。"""
    commit = _git_commit(REPO)
    if commit:
        gate.add("repo.commit", PASS, f"{commit[:12]}（{REPO}）")
    else:
        gate.add(
            "repo.commit",
            WARN,
            f"取不到 git commit（{REPO} 不是 git 检出？）—— 这份产物无法对到某一版源码",
        )


def build_manifest_path(installer: Path) -> Path:
    """构建 manifest 与产物同名同目录：QIO_x.y.z_x64-setup.exe.build.json。"""
    return installer.with_name(installer.name + ".build.json")


def check_build_manifest(gate: Gate, installer: Path, digest: str, conf: dict) -> dict | None:
    """构建配置身份：**构建过程写下来的事实**，不是"按默认配置推断"。

    没有它的时候，闸门只能读 tauri.conf.json 猜这次构建用了什么配置 —— 上一阶段
    就因此漏过一次（--config 关掉 createUpdaterArtifacts，产物没签名却报 PASS）。
    """
    path = build_manifest_path(installer)
    if not path.exists():
        gate.add(
            "build.manifest",
            WARN,
            f"没有 {path.name}：这次构建用的配置无法核对（只能按 tauri.conf.json 推断）。"
            "用 scripts/build_installer.ps1 构建会自动写出它",
        )
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        gate.add("build.manifest", FAIL, f"{path.name} 解析失败：{exc}")
        return None
    if not isinstance(manifest, dict):
        gate.add("build.manifest", FAIL, f"{path.name} 不是一个 JSON 对象")
        return None

    problems: list[str] = []
    recorded = str(manifest.get("installer_sha256") or "").lower()
    if recorded and recorded != digest.lower():
        problems.append(
            f"manifest 记的安装包 sha256 {recorded[:16]}… 与实际 {digest[:16]}… 不一致"
            "（这份 manifest 描述的是另一个产物）"
        )
    if str(manifest.get("installer") or "") and str(manifest["installer"]) != installer.name:
        problems.append(f"manifest 记的安装包名 {manifest['installer']} 与选中的 {installer.name} 不一致")
    version = str(manifest.get("version") or "")
    conf_version = str(conf.get("version") or "")
    if version and conf_version and version != conf_version:
        problems.append(f"manifest 版本 {version} != tauri.conf.json {conf_version}")
    # 签名文件在 manifest 写完之后又被替换/损坏：记录哈希必须能抓住。
    recorded_sig = str(manifest.get("updater_signature_sha256") or "").lower()
    if recorded_sig:
        sig_path = installer.with_name(installer.name + ".sig")
        if not sig_path.exists():
            problems.append("manifest 记了 updater_signature_sha256，但 dist 里没有 .sig")
        else:
            actual_sig = sha256_of(sig_path)
            if actual_sig != recorded_sig:
                problems.append(
                    f"manifest 记的 .sig sha256 {recorded_sig[:16]}… 与实际 {actual_sig[:16]}… 不一致"
                    "（签名文件在构建后被替换）"
                )
    if problems:
        gate.add("build.manifest", FAIL, "；".join(problems))
        return manifest

    overrides = manifest.get("config_overrides") or {}
    gate.add(
        "build.manifest",
        PASS,
        f"commit={str(manifest.get('commit') or '?')[:8]} version={version or '?'} "
        f"built_at={manifest.get('built_at') or '?'} signing={manifest.get('signing') or '?'} "
        f"overrides={'无' if not overrides else json.dumps(overrides, ensure_ascii=False)}",
    )
    return manifest


def check_updater_artifacts(
    gate: Gate, installer: Path, conf: dict, manifest: dict | None
) -> None:
    """更新产物**按实际产物**判定，不按源码配置推断。"""
    sig = installer.with_name(installer.name + ".sig")
    wants = bool(((conf.get("bundle") or {}).get("createUpdaterArtifacts")))
    signing = str((manifest or {}).get("signing") or "")
    declared_unsigned = signing == "unsigned-test" or "UNSIGNED-TEST" in installer.name
    overrides = json.dumps((manifest or {}).get("config_overrides") or {}, ensure_ascii=False)

    if sig.exists():
        gate.add("updater.artifacts", PASS, f"实际产物带更新签名：{sig.name}")
        return
    if declared_unsigned:
        gate.add(
            "updater.artifacts",
            WARN,
            f"实际产物**没有**更新签名（{sig.name} 不存在），且它被显式标成未签名测试产物"
            f"（signing={signing or 'UNSIGNED-TEST 名称'}，config_overrides={overrides}）。"
            "这不是可发布产物；正式签名需要 TAURI_SIGNING_PRIVATE_KEY(_PASSWORD)",
        )
        return
    if wants:
        gate.add(
            "updater.artifacts",
            FAIL,
            f"tauri.conf.json 要求 createUpdaterArtifacts，但实际产物没有 {sig.name}"
            "（构建时被 --config 覆盖，或签名失败）—— 这正是只看源码配置会漏掉的那种不一致",
        )
    else:
        gate.add("updater.artifacts", WARN, f"源码配置没有要求更新产物，实际产物也没有 {sig.name}")


def _fake_pe(
    *, signed: bool, payload: bytes = b"", padding: int = 1024, trailing: bytes = b""
) -> bytes:
    """造一个带/不带 PE 证书目录的合成 PE，供闸门自检（不是可执行安装包）。

    trailing 追加在证书表之后：合成安装包用它带上"包内 payload" ZIP，让自检/测试
    能从安装包文件本身提取三个随包程序（而不是去读构建目录）。
    """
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
    body = bytearray(bytes(header) + payload + b"x" * padding)
    if signed:
        cert_offset = (len(body) + 7) // 8 * 8
        cert = b"QIO-SELFTEST-AUTHENTICODE-CERT"
        blob = struct.pack("<IHH", 8 + len(cert), 0x0200, 0x0002) + cert
        body += b"\x00" * (cert_offset - len(body)) + blob
        struct.pack_into("<II", body, opt + 112 + 4 * 8, cert_offset, len(blob))
    body += trailing
    return bytes(body)


def _fake_pe_payload(version: str, tag: bytes = b"") -> bytes:
    return b"Nullsoft" + version.encode("utf-16-le") + b"QIO" + tag


def _payload_archive(
    *,
    signed: bool,
    missing: tuple[str, ...] = (),
    unsigned_one: str | None = None,
    marker: bytes = b"",
) -> bytes:
    """合成安装包的"包内内容"：一个真实 ZIP（追加在 PE 之后）。

    自检/测试用 _fixture_installer_extractor 从安装包文件读回这些字节，模拟
    "从候选安装包内部提取 payload"。生产路径永远走 7-Zip，不读构建目录。
    """
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, payload in (
            ("qio.exe", b"QIO-MAIN"),
            ("qio-backend.exe", b"QIO-BACKEND"),
            ("qio-uninstall-helper.exe", b"QIO-HELPER"),
        ):
            if name in missing:
                continue
            archive.writestr(
                name,
                _fake_pe(signed=signed and name != unsigned_one, payload=payload + marker),
            )
    return buffer.getvalue()


def build_fixture(
    root: Path,
    *,
    sidecar_newer: bool = False,
    bad_hash: bool = False,
    hook: str = "good",
    unsigned: bool = False,
    stale_sig: bool = False,
    manifest_foreign: bool = False,
    no_manifest: bool = False,
    missing_payloads: tuple[str, ...] = (),
    payload_unsigned: str | None = None,
    pack: str = "good",
    update_manifest: str = "good",
) -> Path:
    """造一个最小的发布产物目录（自检与历史回归测试共用，只写合成数据）。

    * `bad_hash=True`：SHA256SUMS.txt 记一个错的哈希；
    * `sidecar_newer=True`：造出「包里是旧后端」；
    * `hook`：`good`（正常卸载钩子）/ `dangerous`（整键 DeleteRegKey，会删掉用户状态）/
      `none`（根本没配 installerHooks）；
    * `unsigned=True`：产物是显式标注的未签名测试产物（没有 .sig / latest.json，
      但 build manifest 声明 signing=unsigned-test 与 config_overrides）；
    * `stale_sig=True`：updater .sig 签的是 Authenticode/最终字节之前的安装包
      （#11 的顺序事故；SHA 与 manifest 都已更新为最终字节，只有签名过期）；
    * `manifest_foreign=True`：build manifest 描述的是另一个产物（哈希对不上）；
    * `no_manifest=True`：根本没有 build manifest（只能记 WARN）；
    * `missing_payloads=(...)`：合成安装包**内部**故意少放这些随包程序
      （构建目录里仍然存在，用来证明"构建目录同名文件不能充数"）；
    * `payload_unsigned="qio.exe"`：构建目录里已签，但**包内那一份**没签；
    * `pack`：`good` / `missing` / `corrupt` / `bad_url`，见 check_model_pack。

    返回 dist 目录。
    """
    (root / "frontend" / "src-tauri" / "binaries").mkdir(parents=True, exist_ok=True)
    (root / "frontend" / "src-tauri" / "resources").mkdir(parents=True, exist_ok=True)
    (root / "frontend" / "src-tauri" / "target" / "release").mkdir(parents=True, exist_ok=True)
    dist = root / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    # 真实的 Ed25519 测试密钥：fixture 的 .sig 不是"结构合法但验不过"的假载荷，
    # 而是**真的**签了这份最终字节（见 test_release_gate_signing.py）。
    keypair = minisign_verify.generate_test_keypair(key_id=bytes(range(8)))
    (root / "frontend" / "src-tauri" / "tauri.conf.json").write_text(
        json.dumps(
            {
                "version": "9.9.9",
                "bundle": {
                    "externalBin": ["binaries/qio-backend"],
                    "resources": {"resources/python-runtime": "python-runtime"},
                    "createUpdaterArtifacts": True,
                    **(
                        {"windows": {"nsis": {"installerHooks": "nsis/installer-hooks.nsh"}}}
                        if hook != "none"
                        else {}
                    ),
                },
                "plugins": {"updater": {"pubkey": keypair["public_key"]}},
            }
        ),
        encoding="utf-8",
    )
    name = "QIO_9.9.9_x64-setup-UNSIGNED-TEST.exe" if unsigned else "QIO_9.9.9_x64-setup.exe"
    installer_path = dist / name
    installer_bytes = _fake_pe(
        signed=not unsigned,
        payload=_fake_pe_payload("9.9.9", b"INSTALLER"),
        padding=60_000_000,
        # 包内 payload：合成安装包把它追加成 ZIP，提取器只从安装包文件里读。
        trailing=_payload_archive(
            signed=not unsigned, missing=missing_payloads, unsigned_one=payload_unsigned
        ),
    )
    installer_path.write_bytes(installer_bytes)
    sig_text = ""
    if not unsigned:
        if stale_sig:
            # 模拟 #11：.sig 签的是安装包 A，最终发布的却是安装包 B。
            # 清单/SHA/manifest 都更新到 B 的最终字节，只有 Ed25519 签名对不上。
            signed_variant = _fake_pe(
                signed=True,
                payload=_fake_pe_payload("9.9.9", b"INSTALLER"),
                padding=60_000_000,
                trailing=_payload_archive(signed=True, marker=b"SGNED"),
            )
            sig_text = minisign_verify.sign_bytes_for_tests(keypair, signed_variant)
        else:
            # 真实 Ed25519（prehashed BLAKE2b-512）签名；不是只拼结构。
            sig_text = minisign_verify.sign_bytes_for_tests(keypair, installer_bytes)
        (dist / f"{name}.sig").write_text(sig_text, encoding="utf-8")
    digest = sha256_of(installer_path)
    recorded = "0" * 64 if bad_hash else digest
    (dist / "SHA256SUMS.txt").write_text(f"{name}  {recorded}\n", encoding="utf-8")
    if not unsigned:
        (dist / "latest.json").write_text(
            json.dumps(
                {
                    "version": "9.9.9",
                    "platforms": {
                        "windows-x86_64": {
                            "signature": sig_text,
                            "url": f"https://example.invalid/{name}",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
    # 构建目录里的三份同名程序：**它们不是** authenticode.payloads 的证据，
    # 只用来证明"构建目录已签而包内那份没签"也必须红。
    sidecar_bytes = _fake_pe(signed=not unsigned, payload=b"QIO-BACKEND")
    sidecar = root / "frontend" / "src-tauri" / "binaries" / "qio-backend-x86_64-pc-windows-msvc.exe"
    sidecar.write_bytes(sidecar_bytes)
    (root / "frontend" / "src-tauri" / "target" / "release" / "qio-backend.exe").write_bytes(sidecar_bytes)
    (root / "frontend" / "src-tauri" / "target" / "release" / "qio.exe").write_bytes(
        _fake_pe(signed=not unsigned, payload=b"QIO-MAIN")
    )
    (root / "frontend" / "src-tauri" / "resources" / "qio-uninstall-helper.exe").write_bytes(
        _fake_pe(signed=not unsigned, payload=b"QIO-HELPER")
    )
    # 增量清单（v2）：正常夹具签名有效；update_manifest 用来注入两类缺陷。
    updates = dist / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    v2 = {
        "schema": 2,
        "version": "9.9.8" if update_manifest == "bad-version" else "9.9.9",
        "min_from": "",
        "notes_url": "https://example.invalid/notes",
        "files": [
            {
                "path": "qio.exe",
                "size": len(installer_bytes),
                "sha256": digest,
                "urls": ["https://example.invalid/qio.exe"],
            }
        ],
    }
    v2_bytes = json.dumps(v2, ensure_ascii=False).encode("utf-8")
    (updates / "qio-update.json").write_bytes(v2_bytes)
    (updates / "qio-update.json.sig").write_text(
        "not-a-signature" if update_manifest == "unsigned"
        else minisign_verify.sign_bytes_for_tests(keypair, v2_bytes),
        encoding="utf-8",
    )
    if pack != "missing":
        payload = b"MODEL"
        pack_dir = dist / "models" / "fake-model"
        pack_dir.mkdir(parents=True, exist_ok=True)
        staging_pack = dist / "models" / "_building.zip"
        with zipfile.ZipFile(staging_pack, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("model.onnx", payload)
        pack_digest = sha256_of(staging_pack)
        pack_path = pack_dir / f"{pack_digest}.zip"
        if pack == "corrupt":
            # 名字还是旧哈希，内容已经被改过：闸门必须报 sha256 不符
            blob = bytearray(staging_pack.read_bytes())
            blob[-8:] = b"BROKEN!!"
            pack_path.write_bytes(bytes(blob))
            staging_pack.unlink()
        else:
            staging_pack.replace(pack_path)
        pack_urls = [
            f"https://qio-dl.oss-cn-beijing.aliyuncs.com/models/fake-model/{pack_digest}.zip"
        ]
        if pack == "bad_url":
            pack_urls = ["https://gh.llkk.cc/https://github.com/HebiIsHere/QIO/releases/download/v9/QIO.exe"]
        (dist / "models" / "models.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "name": "fake-model",
                    "variant": "fp32",
                    "version": pack_digest[:12],
                    "sha256": pack_digest,
                    "size": pack_path.stat().st_size,
                    "urls": pack_urls,
                    "files": [
                        {
                            "path": "model.onnx",
                            "size": len(payload),
                            "sha256": hashlib.sha256(payload).hexdigest(),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
    # 真实构建顺序：先 build_sidecar，再 tauri build（安装包更晚）。
    # sidecar_newer=True 就反过来造出「包里是旧后端」这件事。
    import os
    import time

    now = time.time()
    if sidecar_newer:
        os.utime(installer_path, (now - 3600, now - 3600))
        os.utime(sidecar, (now, now))
    else:
        os.utime(sidecar, (now - 3600, now - 3600))
        os.utime(installer_path, (now, now))

    # 卸载钩子文件（Tauri 通过 bundle.windows.nsis.installerHooks 挂它）
    if hook != "none":
        hooks_dir = root / "frontend" / "src-tauri" / "nsis"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        if hook == "dangerous":
            body = (
                '!macro NSIS_HOOK_POSTUNINSTALL\n'
                '  DeleteRegKey SHCTX "Software\\qio\\QIO"\n'
                '!macroend\n'
            )
        else:
            # 健康钩子：清安装信息 + 按**所有权记录**收 sidecar（P4-A 的口径）。
            # 「按名字杀 sidecar」是缺陷态，单独由 hook == "by_name" 覆盖。
            kill = (
                '  !insertmacro CheckIfAppIsRunning "qio-backend.exe" "${PRODUCTNAME}"\n'
                if hook == "by_name"
                else '  nsExec::ExecToStack \'"$INSTDIR\\qio-uninstall-helper.exe" --close-installation --install-dir "$INSTDIR" --json\'\n'
            )
            gate = (
                "!ifndef QIO_OWNERSHIP_PATCHED\n"
                '  !error "NSIS 模板补丁没打上"\n'
                "!endif\n"
                if hook != "no_gate"
                else ""
            )
            body = (
                gate
                + '!macro NSIS_HOOK_POSTUNINSTALL\n'
                '  DeleteRegValue SHCTX "Software\\qio\\QIO" ""\n'
                '  DeleteRegValue SHCTX "Software\\qio\\QIO" "Installer Language"\n'
                '  DeleteRegKey /ifempty SHCTX "Software\\qio\\QIO"\n'
                '  DeleteRegKey /ifempty SHCTX "Software\\qio"\n'
                '!macroend\n'
                '!macro NSIS_HOOK_PREUNINSTALL\n'
                + kill +
                '!macroend\n'
            )
        (hooks_dir / "installer-hooks.nsh").write_text(body, encoding="utf-8")
        # 所有权守卫宏：构建期模板补丁的目标（缺了闸门要红）
        if hook == "no_guard":
            pass
        else:
            (hooks_dir / "qio-ownership.nsh").write_text(
                "!macro QIO_CloseMainExeIfOwned\n!macroend\n", encoding="utf-8"
            )

    # 构建 manifest（构建过程写下来的配置身份）
    if not no_manifest:
        manifest_digest = "0" * 64 if manifest_foreign else digest
        (dist / f"{name}.build.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "installer": name,
                    "installer_sha256": manifest_digest,
                    "version": "9.9.9",
                    "commit": "f" * 40,
                    "built_at": "2026-10-02T00:00:00+00:00",
                    "updater_artifacts": not unsigned,
                    "config_overrides": (
                        {"bundle": {"createUpdaterArtifacts": False}} if unsigned else {}
                    ),
                    "signing": "unsigned-test" if unsigned else "signed",
                    "authenticode": {
                        "installer": {
                            "state": "SKIPPED" if unsigned else "PASS",
                            "detail": "unsigned-test" if unsigned else "synthetic PE certificate present",
                        },
                        "payloads": {
                            label: {"state": "SKIPPED" if unsigned else "PASS"}
                            for label in ("sidecar", "helper", "main_exe")
                        },
                    },
                    "updater_signature_sha256": (
                        None if unsigned else sha256_of(dist / f"{name}.sig")
                    ),
                    "signing_order": (
                        [
                            "build-sidecar",
                            "build-uninstall-helper",
                            "tauri-build",
                            "copy-unsigned-test-artifact",
                            "write-sha256sums",
                            "write-build-manifest",
                        ]
                        if unsigned
                        else [
                            "sign-sidecar",
                            "sign-uninstall-helper",
                            "tauri-build",
                            "sign-installer",
                            "regenerate-updater-signature",
                            "write-latest-json",
                            "write-sha256sums",
                            "write-build-manifest",
                        ]
                    ),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return dist



def run_checks(
    gate: Gate,
    dist: Path,
    installer: Path,
    conf: dict,
    *,
    with_repo_identity: bool = True,
    trust_verifier=None,
    formal: bool = False,
    payload_extractor=None,
    skip_incremental: bool = False,
    allow_unsigned_authenticode: bool = False,
) -> str:
    """闸门的检查清单。

    **main 与 --selftest 必须共用这一份**：否则会出现"自检绿了、真跑却查了别的"，
    自检就不再证明任何事。返回安装包 sha256。

    trust_verifier / payload_extractor 只供自检与测试注入（合成 PE 没有真实证书链，
    合成安装包没有真实 NSIS 归档）；真实运行必须走 signtool verify /pa + 7-Zip 解包。
    formal=True 时能力不足（没 signtool / 没 7-Zip）与产物缺陷一样是 FAIL。
    """
    if with_repo_identity:
        check_repo_identity(gate)
    digest = check_installer(gate, installer)
    check_sums(gate, dist, installer, digest)
    if conf:
        check_manifest(gate, dist, installer, conf)
        check_bundle_config(gate, conf)
        check_uninstall_contract(gate, conf)
        if installer.exists():
            check_nsis_strings(gate, installer, conf)
    if installer.exists():
        check_sig_file(gate, dist, installer)
        check_authenticode(
            gate,
            installer,
            trust_verifier,
            formal=formal,
            payload_extractor=payload_extractor,
            allow_unsigned=allow_unsigned_authenticode,
        )
        if conf:
            check_updater_signature_verified(gate, dist, installer, conf)
    check_sidecar(gate, installer)
    check_model_pack(gate, dist)
    if conf:
        check_update_manifest(gate, dist, conf, required=not skip_incremental)
    manifest = check_build_manifest(gate, installer, digest, conf) if installer.exists() else None
    if conf:
        check_updater_artifacts(gate, installer, conf, manifest)
    return digest


def _selftest() -> int:
    """自检：造一个最小的发布目录，先要求全绿，再逐一注入缺陷要求变红。

    每个用例写清"期望哪些项红、哪些项只是警告" —— 特别是
    「未签名测试产物」：签名两项必须红，而 updater.artifacts 只能是 WARN，
    不能既不是 PASS 也不是 FAIL 地被吞掉。
    """
    import shutil
    import tempfile

    cases = (
        dict(label="健康产物", kwargs={}, expect_fail=set()),
        dict(label="哈希不符", kwargs={"bad_hash": True}, expect_fail={"sha256sums"}),
        dict(label="安装包比 sidecar 旧", kwargs={"sidecar_newer": True}, expect_fail={"sidecar.fresh"}),
        dict(label="没有卸载钩子", kwargs={"hook": "none"}, expect_fail={"uninstall.contract"}),
        dict(
            label="卸载钩子删整键（会带走 DbBaseline）",
            kwargs={"hook": "dangerous"},
            expect_fail={"uninstall.contract"},
        ),
        dict(
            label="卸载钩子又按可执行文件名收 sidecar（会误杀另一份安装）",
            kwargs={"hook": "by_name"},
            expect_fail={"uninstall.contract"},
        ),
        dict(
            label="缺少所有权守卫宏（模板补丁无处可指）",
            kwargs={"hook": "no_guard"},
            expect_fail={"uninstall.contract"},
        ),
        dict(
            label="钩子缺编译期门禁（没打补丁也能编译成功）",
            kwargs={"hook": "no_gate"},
            expect_fail={"uninstall.contract"},
        ),
        dict(
            label="没有构建 manifest（记 WARN，不判失败）",
            kwargs={"no_manifest": True},
            expect_fail=set(),
            expect_warn={"build.manifest"},
        ),
        dict(
            label="manifest 描述的是别的产物",
            kwargs={"manifest_foreign": True},
            expect_fail={"build.manifest"},
        ),
        dict(
            label="安装器签后又被改（旧 .sig 必须红）",
            kwargs={"stale_sig": True},
            expect_fail={"installer.sig.verified", "latest.json.signature.verified"},
        ),
        dict(
            label="包内缺少随包程序（构建目录同名文件不能充数）",
            kwargs={"missing_payloads": ("qio.exe", "qio-uninstall-helper.exe")},
            expect_fail={"authenticode.payloads"},
        ),
        dict(
            label="构建目录已签但包内主程序未签",
            kwargs={"payload_unsigned": "qio.exe"},
            expect_fail={"authenticode.payloads"},
        ),
        dict(
            label="未签名测试产物：签名/Authenticode 项红、更新产物只记 WARN",
            kwargs={"unsigned": True},
            expect_fail={
                "installer.sig",
                "latest.json",
                "authenticode.installer",
                "authenticode.payloads",
            },
            expect_warn={"updater.artifacts"},
        ),
        dict(label="没有模型包（安装包又不内置模型）", kwargs={"pack": "missing"}, expect_fail={"model_pack"}),
        dict(label="模型包内容被改过（sha256 不符）", kwargs={"pack": "corrupt"}, expect_fail={"model_pack"}),
        dict(
            label="模型包下载地址用了第三方加速节点",
            kwargs={"pack": "bad_url"},
            expect_fail={"model_pack"},
        ),
        dict(
            label="增量清单版本与本版不一致",
            kwargs={"update_manifest": "bad-version"},
            expect_fail={"update_manifest"},
        ),
        dict(
            label="增量清单签名不是内置公钥签的",
            kwargs={"update_manifest": "unsigned"},
            expect_fail={"update_manifest"},
        ),
    )

    failures: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix="qio-gate-selftest-"))  # noqa: S108 - 自检临时目录
    try:
        for case in cases:
            label = case["label"]
            root = tmp / label.replace("/", "_")
            build_fixture(root, **case["kwargs"])
            set_repo(root)
            gate = Gate()
            conf = json.loads(
                (root / "frontend" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
            )
            names = sorted((root / "dist").glob("QIO_*_x64-setup*.exe"))
            installer = names[-1] if names else root / "dist" / "QIO_9.9.9_x64-setup.exe"
            run_checks(
                gate,
                root / "dist",
                installer,
                conf,
                with_repo_identity=False,
                # 合成 PE 不可能被真实 signtool 信任；自检注入"信任通过"，
                # 真实的信任路径由 test_release_gate_signing.py 用假 signtool 覆盖。
                trust_verifier=lambda _path: (0, "selftest synthetic trust"),
                # 合成安装包没有真实 NSIS 归档；从安装包内嵌 ZIP 提取 payload。
                # 生产路径走 7-Zip，构建目录里的文件永远不参与这项判定。
                payload_extractor=_fixture_installer_extractor,
            )

            failed = {r.name for r in gate.failed}
            warned = {r.name for r in gate.warned}
            expect_fail = set(case["expect_fail"])
            expect_warn = set(case.get("expect_warn") or ())
            if failed != expect_fail:
                failures.append(f"{label}: 期望失败 {sorted(expect_fail) or '无'}，实际 {sorted(failed) or '无'}")
                continue
            missing_warn = expect_warn - warned
            if missing_warn:
                failures.append(f"{label}: 期望 {sorted(missing_warn)} 记 WARN，实际没记")
                continue
            suffix = f"（失败 {sorted(failed) or '无'}；警告 {sorted(warned) or '无'}）"
            print(f"  [OK] {label} {suffix}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        set_repo(Path(__file__).resolve().parents[1])

    if failures:
        print("[FAIL] 发布闸门自检失败：")
        for item in failures:
            print("  -", item)
        return 1
    print(
        "[PASS] 发布闸门自检通过：健康产物全绿；哈希不符 / 后端过期 / 缺卸载钩子 / "
        "钩子删用户状态 / manifest 串包 / 安装器签后又被改 都能变红；"
        "包内缺 payload / 包内 payload 未签也能变红（构建目录同名文件不算证据）；"
        "未签名测试产物只让签名类检查变红、updater.artifacts 记 WARN"
    )
    return 0


def main() -> int:
    _configure_output()
    parser = argparse.ArgumentParser(description="QIO 离线发布闸门（不联网、不安装）")
    parser.add_argument("--repo", help="产出这些安装包的检出根目录（默认脚本所在检出）")
    parser.add_argument("--dist", help="发布产物目录（默认 <repo>/../dist）")
    parser.add_argument("--installer", help="指定安装包；默认取 dist 里最新的 QIO_*_x64-setup.exe")
    parser.add_argument("--json", help="把机器可读结果写到这个文件")
    parser.add_argument("--selftest", action="store_true", help="用合成产物自检闸门本身")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--formal",
        action="store_true",
        help="正式发布模式：安装包内缺随包文件 / 无法解包 / 缺 signtool / 任一签名不可信一律 FAIL；"
        "scripts/publish_release.ps1 必须使用它",
    )
    mode_group.add_argument(
        "--synthetic-fixture",
        action="store_true",
        help="仅给离线合成产物测试：跳过 Authenticode 信任验证、从合成安装包内嵌 ZIP 取 payload；"
        "真实发布不得使用（与 --formal 互斥）",
    )
    parser.add_argument("--history-file", help=f"发布历史 JSONL（默认 {DEFAULT_HISTORY}）")
    parser.add_argument("--no-history", action="store_true", help="只判定，不写历史")
    parser.add_argument(
        "--allow-unsigned-authenticode",
        action="store_true",
        help="显式接受「不带 Windows 发布者签名」的发布（与 0.3.5/0.3.6 一致）："
        "两项 Authenticode 记 WARN 而不是 FAIL；其它检查不变",
    )
    parser.add_argument(
        "--skip-incremental",
        action="store_true",
        help="本次有意不发布增量清单（应急只发整包时用）：缺 v2 清单只记 WARN，不判失败",
    )
    parser.add_argument("--history", action="store_true", help="读历史：最近几条 + 最近两条的差异")
    parser.add_argument("--history-limit", type=int, default=10, help="--history 打印最近几条")
    args = parser.parse_args()
    if args.selftest:
        return _selftest()
    history_path = Path(args.history_file) if args.history_file else DEFAULT_HISTORY
    if args.history:
        return print_history(history_path, args.history_limit)

    if args.repo:
        set_repo(Path(args.repo).resolve())
    dist = Path(args.dist) if args.dist else DEFAULT_DIST
    mode = "正式发布" if args.formal else ("合成夹具（仅测试）" if args.synthetic_fixture else "本地诊断")
    print(f"模式：{mode}")
    gate = Gate()

    if args.installer:
        installer = Path(args.installer)
    else:
        found = sorted(dist.glob("QIO_*_x64-setup.exe"), key=lambda p: p.stat().st_mtime if p.exists() else 0)
        installer = found[-1] if found else dist / "QIO_0.0.0_x64-setup.exe"

    conf: dict = {}
    try:
        conf = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
        gate.add("tauri.conf.json", PASS, f"version={conf.get('version')}")
    except (OSError, ValueError) as exc:
        gate.add("tauri.conf.json", FAIL, f"读不出/解析失败：{exc}")

    trust_verifier = _synthetic_trust if args.synthetic_fixture else None
    payload_extractor = _fixture_installer_extractor if args.synthetic_fixture else None
    digest = run_checks(
        gate,
        dist,
        installer,
        conf,
        skip_incremental=args.skip_incremental,
        allow_unsigned_authenticode=args.allow_unsigned_authenticode,
        trust_verifier=trust_verifier,
        formal=args.formal,
        payload_extractor=payload_extractor,
    )

    print(gate.report())
    failures = gate.failed
    warnings = gate.warned
    print()
    if warnings:
        for item in warnings:
            print(f"  警告 {item.name}：{item.detail}")
        print()
    if failures:
        print(f"发布闸门：{len(failures)} 项不通过 —— 不要发布。")
    else:
        print("发布闸门：本地可判定的项目全部通过。")
        print("仍未覆盖（必须人工在真机做）：安装 → 首次启动 → 打包后端启动 → 内置模型就位 →")
        print("设置 provider → 保存凭据 → 对话 → 创建工具 → 测试前授权 → 依赖安装 → 测试 →")
        print("提交 → 注册 → 调用 → 工具记录 → 重启恢复 → 更新 → 卸载。")

    if args.json:
        Path(args.json).write_text(
            json.dumps(
                {
                    "installer": str(installer),
                    "sha256": digest,
                    # 判定结果必须能对到"哪一版源码 + 哪次构建配置"
                    "commit": _git_commit(REPO),
                    "version": str(conf.get("version") or ""),
                    "mode": mode,
                    "results": [r.__dict__ for r in gate.results],
                    "failed": len(failures),
                    "warned": len(warnings),
                    "warnings": [r.name for r in warnings],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    # 结果落库：先跟上一条比较（明确说出增减），再追加本次记录。
    if not args.no_history:
        record = make_record(gate, installer, digest, str(conf.get("version") or ""))
        if args.allow_unsigned_authenticode:
            # 台账里必须是可查的「这一版没做 Authenticode」，不能只靠当时的命令行。
            record["authenticode"] = "unsigned"
        previous = load_history(history_path)
        if previous:
            print()
            print("\n".join(format_comparison(compare_records(previous[-1], record))))
        append_history(history_path, record)
        print(f"\n历史记录 +1 -> {history_path}（共 {len(previous) + 1} 条）")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
