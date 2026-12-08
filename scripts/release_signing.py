"""Windows 发布签名编排：Authenticode + Tauri updater 签名的**顺序**与校验。

为什么单独成模块
----------------
#11 的根因不是「没有调用 signtool」，而是**顺序**：安装器在 NSIS 编译完成后还要
被 Authenticode 签名（字节会变），如果 updater .sig 在签名前就生成并被复用，
结构看起来完全合法，但客户端会拒绝更新。这里把顺序固化成一条可测试的流水线：

    签 sidecar / 卸载助手 / 主程序（Tauri bundle.windows.signCommand）
      -> NSIS 打包
      -> 对最终安装器做 Authenticode 签名 + 时间戳
      -> **在最终字节上重新生成 updater .sig**
      -> latest.json / SHA256SUMS / 构建 manifest（哈希都是签后字节）

0.3.6 结构的两点差异（只影响 build_plan 的步骤描述，不影响签名顺序本身）：
  * 模型不再打进安装包，第 1 步产出的是 dist/models 下内容寻址的模型包，
    只把 models.json 复制进 resources；
  * 多一个 qio-update-helper.exe（增量更新帮助程序）。它随包分发，但**不在**
    REQUIRED_PAYLOADS 的 Authenticode 契约里 —— 这里如实把"未纳入签名契约"记在
    plan 里，不把未签说成已签。

环境变量（都不提交任何证书/私钥/口令）：
  QIO_SIGN_CERT_THUMBPRINT   证书存储里的指纹（优先）
  QIO_SIGN_PFX_PATH          PFX 路径（与下面一组二选一）
  QIO_SIGN_PFX_PASSWORD      PFX 口令（必须设置；不写日志）
  QIO_SIGN_TIMESTAMP_URL     时间戳服务（默认 http://timestamp.digicert.com）
  QIO_SIGN_TIMESTAMP_MODE    rfc3161（默认，/tr + /td）或 legacy（/t）
  QIO_SIGN_DIGEST            sha256（默认）
  QIO_SIGNTOOL               signtool.exe 路径（默认 PATH / Windows SDK）
  TAURI_SIGNING_PRIVATE_KEY_PATH / TAURI_SIGNING_PRIVATE_KEY_PASSWORD
                             Tauri updater 私钥与口令（正式模式必需）

用法：
  python scripts/release_signing.py check-config
  python scripts/release_signing.py plan --repo D:\\qio-dev\\r20-e --mode formal
  python scripts/release_signing.py sign --path <exe> [--path <exe> ...]
  python scripts/release_signing.py sign-tauri-binary --path <qio.exe>   # 供 signCommand 调
  python scripts/release_signing.py finalize --installer ... --dist ... --version ... --mode formal

  build_installer.ps1 -DryRun 会调用本模块的 plan，单独验证签名顺序，不跑真实构建。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

import minisign_verify

# 这些名字会出现在错误信息里；不要在这里放任何真实值。
ENV_THUMBPRINT = "QIO_SIGN_CERT_THUMBPRINT"
ENV_PFX_PATH = "QIO_SIGN_PFX_PATH"
ENV_PFX_PASSWORD = "QIO_SIGN_PFX_PASSWORD"
ENV_TIMESTAMP_URL = "QIO_SIGN_TIMESTAMP_URL"
ENV_TIMESTAMP_MODE = "QIO_SIGN_TIMESTAMP_MODE"
ENV_DIGEST = "QIO_SIGN_DIGEST"
ENV_SIGNTOOL = "QIO_SIGNTOOL"
ENV_CERT_STORE = "QIO_SIGN_CERT_STORE"
ENV_UNSIGNED = "QIO_UNSIGNED_RELEASE"
ENV_UPDATER_KEY_PATH = "TAURI_SIGNING_PRIVATE_KEY_PATH"
ENV_UPDATER_KEY_PASSWORD = "TAURI_SIGNING_PRIVATE_KEY_PASSWORD"

DEFAULT_TIMESTAMP_URL = "http://timestamp.digicert.com"
DEFAULT_DESCRIPTION = "QIO"
UPDATER_MARKER = "-UNSIGNED-TEST"

Runner = Callable[..., subprocess.CompletedProcess]
UpdaterSigner = Callable[[Path, Path], None]


class SigningError(RuntimeError):
    """签名配置缺失、签名失败或验签失败。消息必须是可操作的。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_utf8_no_bom(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log_default(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _run(runner: Runner | None, cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess:
    if runner is not None:
        try:
            return runner(cmd, cwd=cwd)
        except TypeError:
            return runner(cmd)
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=900,
        )
    except FileNotFoundError as exc:
        raise SigningError(f"找不到可执行文件：{cmd[0]}（{exc}）") from exc


def _proc_text(proc: subprocess.CompletedProcess) -> str:
    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    text = (stdout + "\n" + stderr).strip()
    return text[-2000:]


# ---------------------------------------------------------------------------
# PE 证书目录（Authenticode 的落点）
# ---------------------------------------------------------------------------


def pe_security_directory(path: str | Path) -> dict:
    """读取 PE 可选头里的 IMAGE_DIRECTORY_ENTRY_SECURITY。

    这是 #11 复现依据用的同一个事实：未签名 exe 的 (offset,size) 是 (0,0)。
    """
    path = Path(path)
    try:
        with path.open("rb") as fh:
            dos = fh.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                raise SigningError(f"{path.name} 不是 PE 文件（缺少 MZ 头）")
            e_lfanew = struct.unpack_from("<I", dos, 0x3C)[0]
            if e_lfanew <= 0 or e_lfanew > 64 * 1024 * 1024:
                raise SigningError(f"{path.name} 的 PE 头偏移异常：{e_lfanew}")
            fh.seek(e_lfanew)
            signature = fh.read(4)
            if signature != b"PE\x00\x00":
                raise SigningError(f"{path.name} 缺少 PE 签名")
            coff = fh.read(20)
            if len(coff) < 20:
                raise SigningError(f"{path.name} 的 COFF 头不完整")
            optional_size = struct.unpack_from("<H", coff, 16)[0]
            optional = fh.read(optional_size)
            if len(optional) < 2:
                raise SigningError(f"{path.name} 的可选头不完整")
            magic = struct.unpack_from("<H", optional, 0)[0]
            if magic == 0x20B:  # PE32+
                data_dir_off = 112
            elif magic == 0x10B:  # PE32
                data_dir_off = 96
            else:
                raise SigningError(f"{path.name} 的可选头 magic 未知：0x{magic:x}")
            security_off = data_dir_off + 4 * 8  # index 4 = security
            if len(optional) < security_off + 8:
                raise SigningError(f"{path.name} 的可选头没有安全目录项")
            cert_offset, cert_size = struct.unpack_from("<II", optional, security_off)
            file_size = path.stat().st_size
            if cert_size and (cert_offset <= 0 or cert_offset + cert_size > file_size):
                raise SigningError(
                    f"{path.name} 的证书目录越界：offset={cert_offset}, size={cert_size}, file={file_size}"
                )
            return {
                "path": str(path),
                "cert_offset": cert_offset,
                "cert_size": cert_size,
                "signed": bool(cert_offset and cert_size),
                "file_size": file_size,
            }
    except SigningError:
        raise
    except OSError as exc:
        raise SigningError(f"读不出 {path}：{exc}") from exc


def inspect_authenticode(
    path: str | Path,
    *,
    signtool: str | None = None,
    runner: Runner | None = None,
    verifier: Callable[[Path], tuple[int, str]] | None = None,
) -> dict:
    """结构 + 信任两层判定。

    返回 state：
      * PASS：证书目录非空，且 signtool verify /pa 成功（或注入的 verifier 成功）；
      * FAIL：证书目录为空 / PE 不合法 / 验证命令失败；
      * SKIP：证书目录非空，但本机没有 signtool（只做了结构检查，明确说不能证明信任）。
    """
    path = Path(path)
    try:
        info = pe_security_directory(path)
    except SigningError as exc:
        return {"state": "FAIL", "detail": str(exc), "path": str(path), "cert_offset": 0, "cert_size": 0}
    offset = info["cert_offset"]
    size = info["cert_size"]
    if not info["signed"]:
        return {
            "state": "FAIL",
            "detail": f"PE 证书目录 offset={offset}, size={size}：没有 Authenticode 签名",
            "path": str(path),
            "cert_offset": offset,
            "cert_size": size,
        }
    base = f"PE 证书目录 offset={offset}, size={size}"
    if verifier is not None:
        code, output = verifier(path)
        state = "PASS" if code == 0 else "FAIL"
        detail = f"{base}；验证器 exit={code}" + (f"：{output[-500:]}" if output else "")
        return {"state": state, "detail": detail, "path": str(path), **info}
    if signtool:
        proc = _run(runner, [signtool, "verify", "/pa", "/v", str(path)])
        if proc.returncode == 0:
            return {
                "state": "PASS",
                "detail": f"{base}；signtool verify /pa 通过",
                "path": str(path),
                **info,
            }
        return {
            "state": "FAIL",
            "detail": f"{base}；signtool verify /pa 失败（exit {proc.returncode}）：{_proc_text(proc)[-500:]}",
            "path": str(path),
            **info,
        }
    return {
        "state": "SKIP",
        "detail": f"{base}；本机没有 signtool，无法验证证书链/信任策略（只证明有证书目录）",
        "path": str(path),
        **info,
    }


# ---------------------------------------------------------------------------
# 签名配置解析
# ---------------------------------------------------------------------------


def _sdk_signtool_candidates() -> list[Path]:
    roots: list[Path] = []
    for env_name in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432"):
        raw = os.environ.get(env_name)
        if raw:
            roots.append(Path(raw))
    seen: set[str] = set()
    found: list[Path] = []
    for root in roots:
        kits = root / "Windows Kits" / "10" / "bin"
        if not kits.is_dir():
            continue
        for candidate in sorted(kits.glob("*/x64/signtool.exe"), reverse=True):
            key = str(candidate).lower()
            if key not in seen:
                seen.add(key)
                found.append(candidate)
        for candidate in sorted(kits.glob("*/x86/signtool.exe"), reverse=True):
            key = str(candidate).lower()
            if key not in seen:
                seen.add(key)
                found.append(candidate)
    return found


def resolve_signtool(env: Mapping[str, str] | None = None) -> str | None:
    env = os.environ if env is None else env
    raw = str(env.get(ENV_SIGNTOOL) or "").strip()
    if raw:
        candidate = Path(raw)
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(raw)
        if found:
            return found
        raise SigningError(f"{ENV_SIGNTOOL} 指向的 signtool 不存在：{raw}")
    found = shutil.which("signtool") or shutil.which("signtool.exe")
    if found:
        return found
    candidates = _sdk_signtool_candidates()
    return str(candidates[0]) if candidates else None


@dataclass(frozen=True)
class SigningConfig:
    method: str  # "store" | "pfx"
    signtool: str
    timestamp_url: str = DEFAULT_TIMESTAMP_URL
    timestamp_mode: str = "rfc3161"
    digest: str = "sha256"
    description: str = DEFAULT_DESCRIPTION
    cert_thumbprint: str | None = None
    cert_store: str = "My"
    pfx_path: str | None = None
    pfx_password: str | None = None

    def sign_args(self, path: str | Path) -> list[str]:
        args = ["sign", "/fd", self.digest, "/d", self.description]
        if self.timestamp_mode == "legacy":
            args += ["/t", self.timestamp_url]
        else:
            args += ["/tr", self.timestamp_url, "/td", self.digest]
        if self.method == "store":
            if not self.cert_thumbprint:
                raise SigningError("证书存储模式缺少指纹")
            args += ["/sha1", self.cert_thumbprint, "/s", self.cert_store]
        else:
            if not self.pfx_path or self.pfx_password is None:
                raise SigningError("PFX 模式缺少路径或口令")
            args += ["/f", self.pfx_path, "/p", self.pfx_password]
        args += ["/v", str(path)]
        return args

    def verify_args(self, path: str | Path) -> list[str]:
        return ["verify", "/pa", "/v", str(path)]

    def describe(self) -> dict:
        """可安全写进日志/plan 的描述；永不包含口令。"""
        if self.method == "none":
            return {
                "method": "none",
                "credential": "无（unsigned-release：本版不做 Authenticode，与 0.3.5/0.3.6 一致）",
                "timestamp_url": "",
                "timestamp_mode": "",
                "digest": "",
                "signtool": "",
            }
        if self.method == "store":
            credential = f"证书存储指纹 {self.cert_thumbprint}（store={self.cert_store}）"
        else:
            credential = f"PFX {self.pfx_path}（口令已隐藏）"
        return {
            "method": self.method,
            "credential": credential,
            "timestamp_url": self.timestamp_url,
            "timestamp_mode": self.timestamp_mode,
            "digest": self.digest,
            "signtool": self.signtool,
        }


def _is_unsigned_release(env: Mapping[str, str]) -> bool:
    return str(env.get(ENV_UNSIGNED) or "").strip().lower() in ("1", "true", "yes", "on")


def load_config(env: Mapping[str, str] | None = None) -> SigningConfig:
    """正式模式必须解析出签名材料；缺什么就明确报什么（绝不静默出未签名包）。"""
    env = os.environ if env is None else env
    if _is_unsigned_release(env):
        # 显式选择了「无 Authenticode 发布」（与 0.3.5/0.3.6 一致）：
        # 这条路必须由调用方用开关打开，且构建/发布都会把它记进产物与台账。
        return SigningConfig(method="none", signtool="")
    thumbprint = str(env.get(ENV_THUMBPRINT) or "").strip()
    pfx_path = str(env.get(ENV_PFX_PATH) or "").strip()
    pfx_password = env.get(ENV_PFX_PASSWORD)
    digest = str(env.get(ENV_DIGEST) or "sha256").strip().lower()
    if digest not in ("sha1", "sha256", "sha384", "sha512"):
        raise SigningError(f"{ENV_DIGEST} 不是受支持的摘要算法：{digest}")
    timestamp_url = str(env.get(ENV_TIMESTAMP_URL) or DEFAULT_TIMESTAMP_URL).strip()
    timestamp_mode = str(env.get(ENV_TIMESTAMP_MODE) or "rfc3161").strip().lower()
    if timestamp_mode not in ("rfc3161", "legacy"):
        raise SigningError(f"{ENV_TIMESTAMP_MODE} 只能是 rfc3161 或 legacy：{timestamp_mode}")
    cert_store = str(env.get(ENV_CERT_STORE) or "My").strip() or "My"

    if thumbprint:
        method = "store"
        if not thumbnail_ok(thumbprint):
            raise SigningError(
                f"{ENV_THUMBPRINT} 必须是不带空格的 40 位十六进制 SHA-1 指纹：{thumbprint!r}"
            )
    elif pfx_path:
        method = "pfx"
        if pfx_password is None:
            raise SigningError(
                f"已设置 {ENV_PFX_PATH}，但缺少 {ENV_PFX_PASSWORD}（口令只从环境变量读取，不写日志）"
            )
        if not Path(pfx_path).is_file():
            raise SigningError(f"{ENV_PFX_PATH} 指向的 PFX 不存在：{pfx_path}")
    else:
        raise SigningError(
            "缺少 Windows 代码签名材料：请设置 "
            f"{ENV_THUMBPRINT}（证书存储指纹）或 {ENV_PFX_PATH} + {ENV_PFX_PASSWORD}。"
            "正式模式不允许静默产出未签名安装包；本地测试请显式使用 "
            "build_installer.ps1 -UnsignedTestArtifact。"
        )

    signtool = resolve_signtool(env)
    if not signtool:
        raise SigningError(
            "找不到 signtool.exe：请设置 QIO_SIGNTOOL 指向 Windows SDK 的 signtool，"
            "或安装 Windows SDK 签名工具。正式模式不允许跳过 Authenticode。"
        )
    config = SigningConfig(
        method=method,
        signtool=signtool,
        timestamp_url=timestamp_url,
        timestamp_mode=timestamp_mode,
        digest=digest,
        cert_thumbprint=thumbprint or None,
        cert_store=cert_store,
        pfx_path=pfx_path or None,
        pfx_password=(pfx_password if method == "pfx" else None),
    )
    # 早失败：即使还没开始构建，也要让缺材料/缺 signtool 的错误立刻可见。
    return config


def thumbnail_ok(value: str) -> bool:
    cleaned = value.replace(" ", "").replace(":", "").lower()
    return len(cleaned) == 40 and all(ch in "0123456789abcdef" for ch in cleaned)


# ---------------------------------------------------------------------------
# Authenticode 签名
# ---------------------------------------------------------------------------


def sign_path(
    config: SigningConfig,
    path: str | Path,
    *,
    runner: Runner | None = None,
    log: Callable[[str], None] = _log_default,
    label: str = "",
) -> dict:
    """签名一个 PE 并**立刻验签**；失败就抛出，不把问题留到发布之后。"""
    path = Path(path)
    if not path.is_file():
        raise SigningError(f"待签文件不存在：{path}")
    before = sha256_file(path)
    if config.method == "none":
        log(f"跳过 Authenticode 签名 {label or path.name}：unsigned-release（显式无签名发布）")
        return {
            "label": label or path.name,
            "path": str(path),
            "sha256_before": before,
            "sha256_after": before,
            "verification": {
                "state": "SKIPPED",
                "detail": "unsigned-release：本版显式不做 Authenticode 签名（与 0.3.5/0.3.6 一致）",
            },
        }
    log(f"Authenticode 签名 {label or path.name}：{path}")
    cmd = [config.signtool] + config.sign_args(path)
    proc = _run(runner, cmd)
    if proc.returncode != 0:
        raise SigningError(
            f"Authenticode 签名失败（{label or path.name}，exit {proc.returncode}）："
            f"{_redact(_proc_text(proc), config)[-1000:]}"
        )
    result = inspect_authenticode(path, signtool=config.signtool, runner=runner)
    if result["state"] != "PASS":
        raise SigningError(
            f"Authenticode 签名后验签失败（{label or path.name}）：{result['detail']}"
        )
    after = sha256_file(path)
    log(f"  已签名并验签：{label or path.name} {before[:12]}… -> {after[:12]}…")
    return {
        "label": label or path.name,
        "path": str(path),
        "sha256_before": before,
        "sha256_after": after,
        "verification": result,
    }


def _redact(text: str, config: SigningConfig) -> str:
    if config.pfx_password:
        return text.replace(config.pfx_password, "***")
    return text


# ---------------------------------------------------------------------------
# updater 签名（在最终字节上重新生成）
# ---------------------------------------------------------------------------


def _updater_credentials(env: Mapping[str, str]) -> tuple[str, str]:
    key_path = str(env.get(ENV_UPDATER_KEY_PATH) or "").strip()
    password = env.get(ENV_UPDATER_KEY_PASSWORD)
    if not key_path:
        raise SigningError(
            f"缺少更新签名私钥：请设置 {ENV_UPDATER_KEY_PATH}（应用内更新签名，"
            "与 Authenticode 是两套东西）"
        )
    if password is None or password == "":
        raise SigningError(f"缺少更新签名口令：请设置 {ENV_UPDATER_KEY_PASSWORD}")
    if not Path(key_path).is_file():
        raise SigningError(f"更新签名私钥不存在：{key_path}")
    return key_path, password


def regenerate_updater_signature(
    installer: str | Path,
    sig_path: str | Path,
    *,
    repo: str | Path,
    env: Mapping[str, str] | None = None,
    runner: Runner | None = None,
    updater_signer: UpdaterSigner | None = None,
    log: Callable[[str], None] = _log_default,
) -> dict:
    """在**所有**安装器修改完成后，对最终字节重新生成 .sig。

    不复用 Tauri 在打包时生成的 .sig：那个签名早于 Authenticode 签名，字节已经变了。
    """
    installer = Path(installer)
    sig_path = Path(sig_path)
    env = os.environ if env is None else env
    if sig_path.exists():
        sig_path.unlink()
    log(f"重新生成 updater 签名（最终字节）：{installer.name}")
    if updater_signer is not None:
        updater_signer(installer, sig_path)
    else:
        key_path, password = _updater_credentials(env)
        npx = shutil.which("npx") or shutil.which("npx.cmd") or "npx"
        cmd = [
            npx,
            "tauri",
            "signer",
            "sign",
            "-f",
            key_path,
            "-p",
            password,
            str(installer),
        ]
        proc = _run(runner, cmd, cwd=Path(repo) / "frontend")
        if proc.returncode != 0:
            raise SigningError(
                f"重建 updater 签名失败（exit {proc.returncode}）："
                f"{_proc_text(proc).replace(password, '***')[-1000:]}"
            )
    if not sig_path.is_file():
        raise SigningError(f"重建 updater 签名后仍然没有 .sig：{sig_path}")
    info = verify_updater_signature(installer, sig_path, repo=repo)
    log(f"  updater 签名已对最终字节验签通过（key id {info['key_id']}）")
    return {"sig_path": str(sig_path), "sig_sha256": sha256_file(sig_path), **info}


def _load_tauri_conf(repo: str | Path) -> dict:
    path = Path(repo) / "frontend" / "src-tauri" / "tauri.conf.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SigningError(f"读不出 tauri.conf.json（{path}）：{exc}") from exc


def verify_updater_signature(
    installer: str | Path, sig_path: str | Path, *, repo: str | Path, tauri_conf: str | Path | None = None
) -> dict:
    conf_path = Path(tauri_conf) if tauri_conf else Path(repo) / "frontend" / "src-tauri" / "tauri.conf.json"
    try:
        conf = json.loads(conf_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SigningError(f"读不出 tauri.conf.json（{conf_path}）：{exc}") from exc
    pubkey = str(((conf.get("plugins") or {}).get("updater") or {}).get("pubkey") or "")
    if not pubkey:
        raise SigningError("tauri.conf.json 里没有内嵌 updater 公钥，无法核对 .sig")
    try:
        sig_text = Path(sig_path).read_text(encoding="utf-8", errors="replace")
        return minisign_verify.verify_file(pubkey, sig_text, installer)
    except (OSError, minisign_verify.MinisignError) as exc:
        raise SigningError(f"updater .sig 与最终安装包不匹配：{exc}") from exc


# ---------------------------------------------------------------------------
# 计划（DryRun）与最终清单
# ---------------------------------------------------------------------------


def build_plan(
    repo: str | Path,
    mode: str,
    *,
    env: Mapping[str, str] | None = None,
) -> dict:
    repo = Path(repo)
    if mode not in ("formal", "unsigned-test", "unsigned-release"):
        raise SigningError(f"未知构建模式：{mode}")
    env = os.environ if env is None else env
    config = None
    if mode in ("formal", "unsigned-release"):
        config = load_config(env)
    does_authenticode = mode == "formal"
    has_updater = mode in ("formal", "unsigned-release")

    signing = config.describe() if config else None
    steps: list[dict] = [
        # 0.3.6 起模型是独立产物：dist/models/<name>/<sha256>.zip + models.json，
        # 只有清单随安装包分发（安装包不再内置模型目录）。
        {
            "order": 1,
            "id": "build-model",
            "artifact": "dist/models（内容寻址模型包）+ frontend/src-tauri/resources/models.json",
        },
        {"order": 2, "id": "build-runtime", "artifact": "frontend/src-tauri/resources/python-runtime"},
        {
            "order": 3,
            "id": "build-sidecar",
            "artifact": "frontend/src-tauri/binaries/qio-backend-x86_64-pc-windows-msvc.exe",
        },
    ]
    order = ["build-model", "build-runtime", "build-sidecar"]
    next_order = 4
    if does_authenticode:
        steps += [
            {
                "order": next_order,
                "id": "sign-sidecar",
                "artifact": "frontend/src-tauri/binaries/qio-backend-x86_64-pc-windows-msvc.exe",
                "mechanism": "Authenticode",
                "when": "build_sidecar 之后、tauri build 之前",
            },
            {"order": next_order + 1, "id": "build-uninstall-helper", "artifact": "frontend/src-tauri/resources/qio-uninstall-helper.exe"},
            {
                "order": next_order + 2,
                "id": "sign-uninstall-helper",
                "artifact": "frontend/src-tauri/resources/qio-uninstall-helper.exe",
                "mechanism": "Authenticode",
                "when": "build_uninstall_helper 之后、tauri build 之前",
            },
        ]
        order += ["sign-sidecar", "build-uninstall-helper", "sign-uninstall-helper"]
        next_order += 3
    else:
        steps.append({"order": next_order, "id": "build-uninstall-helper", "artifact": "frontend/src-tauri/resources/qio-uninstall-helper.exe"})
        order.append("build-uninstall-helper")
        next_order += 1

    # 0.3.6 新增：增量更新帮助程序。它随包分发，所以必须排在 tauri build 之前；
    # 但它**不在** REQUIRED_PAYLOADS（qio.exe / qio-backend.exe /
    # qio-uninstall-helper.exe）里，本模块既不签它、也不声称它已签。
    steps.append(
        {
            "order": next_order,
            "id": "build-update-helper",
            "artifact": "frontend/src-tauri/resources/qio-update-helper.exe",
            "signing": None,
            "note": "不在 Authenticode 契约内（REQUIRED_PAYLOADS 只有三个随包程序）",
        }
    )
    order.append("build-update-helper")
    next_order += 1

    steps.append(
        {
            "order": next_order,
            "id": "tauri-build",
            "artifact": "frontend/src-tauri/target/release/bundle/nsis/QIO_*_x64-setup.exe",
            "sign_main_exe": (
                {
                    "artifact": "frontend/src-tauri/target/release/qio.exe",
                    "mechanism": "bundle.windows.signCommand",
                    "command": "release_signing.py sign-tauri-binary --path %1",
                    "when": "NSIS 打包之前",
                }
                if does_authenticode
                else None
            ),
        }
    )
    order.append("tauri-build")
    next_order += 1
    if has_updater:
        steps += [
            {
                "order": next_order,
                "id": "sign-installer",
                "artifact": "最终 QIO_*_x64-setup.exe",
                "mechanism": (
                    "Authenticode + 时间戳"
                    if does_authenticode
                    else "跳过（unsigned-release：不签 Windows 发布者）"
                ),
                "when": "NSIS 补丁与编译全部完成之后",
            },
            {
                "order": next_order + 1,
                "id": "regenerate-updater-signature",
                "artifact": "QIO_*_x64-setup.exe.sig",
                "when": "Authenticode 签名之后（必须是最终字节）",
            },
            {"order": next_order + 2, "id": "write-latest-json", "artifact": "dist/latest.json"},
            {"order": next_order + 3, "id": "write-sha256sums", "artifact": "dist/SHA256SUMS.txt"},
            {"order": next_order + 4, "id": "write-build-manifest", "artifact": "dist/...build.json"},
        ]
        order += [
            "sign-installer",
            "regenerate-updater-signature",
            "write-latest-json",
            "write-sha256sums",
            "write-build-manifest",
        ]
    else:
        steps += [
            {"order": next_order, "id": "copy-unsigned-test-artifact", "artifact": "dist/QIO_*_x64-setup-UNSIGNED-TEST.exe"},
            {"order": next_order + 1, "id": "write-sha256sums", "artifact": "dist/SHA256SUMS.txt"},
            {"order": next_order + 2, "id": "write-build-manifest", "artifact": "dist/...build.json"},
        ]
        order += ["copy-unsigned-test-artifact", "write-sha256sums", "write-build-manifest"]

    return {
        "schema": 1,
        "mode": mode,
        "repo": str(repo),
        "signing": signing,
        "order": order,
        "steps": steps,
        "forbidden_in_mode": (
            ["Authenticode", "updater .sig", "latest.json"] if mode == "unsigned-test" else []
        ),
        "notes": (
            "正式模式：任何一步缺材料/验签失败都必须让构建失败。"
            if mode == "formal"
            else (
                "无 Authenticode 发布：不签 Windows 发布者，但会生成更新签名与 latest.json，"
                "可发布（与 0.3.5/0.3.6 一致）。"
                if mode == "unsigned-release"
                else "未签名测试产物：不生成 .sig/latest.json，不能发布。"
            )
        ),
    }


def _summarize_artifact(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return {"name": path.name, "sha256": sha256_file(path), "bytes": path.stat().st_size}


def write_sha256sums(dist: str | Path) -> Path:
    dist = Path(dist)
    sums = []
    for item in sorted(dist.iterdir(), key=lambda p: p.name):
        if item.is_file() and item.name.endswith(".exe") and item.name.startswith("QIO_"):
            sums.append(f"{item.name}  {sha256_file(item)}")
    path = dist / "SHA256SUMS.txt"
    _write_utf8_no_bom(path, "\r\n".join(sums) + ("\r\n" if sums else ""))
    return path


def _build_manifest(
    *,
    installer: Path,
    version: str,
    repo: Path,
    commit: str,
    bundles: str,
    sidecar: Path | None,
    signing: str,
    overrides: dict,
    authenticode: dict,
    updater_signature_sha256: str | None,
    signing_order: list[str],
    now: str,
) -> dict:
    return {
        "schema": 1,
        "product": "QIO",
        "version": version,
        "commit": commit,
        "built_at": now,
        "bundles": bundles,
        "installer": installer.name,
        "installer_sha256": sha256_file(installer),
        "installer_bytes": installer.stat().st_size,
        "sidecar": _summarize_artifact(sidecar) if sidecar else None,
        # 两种可发布产物都带更新签名（unsigned-release 只是没有 Windows 发布者签名）。
        "updater_artifacts": signing in ("signed", "unsigned-release"),
        "config_overrides": overrides,
        "signing": signing,
        "authenticode": authenticode,
        "updater_signature_sha256": updater_signature_sha256,
        "signing_order": signing_order,
    }


def finalize_release(
    *,
    installer: str | Path,
    dist: str | Path,
    version: str,
    mode: str,
    repo: str | Path,
    notes_url: str | None = None,
    commit: str = "",
    bundles: str = "nsis",
    sidecar: str | Path | None = None,
    verify_artifacts: Mapping[str, str | Path] | None = None,
    tauri_conf: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    runner: Runner | None = None,
    updater_signer: UpdaterSigner | None = None,
    now: str | None = None,
    log: Callable[[str], None] = _log_default,
) -> dict:
    """安装器签后收口：签名 -> 重建 .sig -> latest/SHA/manifest。"""
    installer = Path(installer)
    dist = Path(dist)
    repo = Path(repo)
    env = os.environ if env is None else env
    if mode not in ("formal", "unsigned-test", "unsigned-release"):
        raise SigningError(f"未知构建模式：{mode}")
    if not installer.is_file():
        raise SigningError(f"找不到安装器：{installer}")
    dist.mkdir(parents=True, exist_ok=True)
    version = str(version)
    now = now or _utc_now()
    sidecar_path = Path(sidecar) if sidecar else None

    if mode == "unsigned-test":
        final_name = f"QIO_{version}_x64-setup{UPDATER_MARKER}.exe"
        final_path = dist / final_name
        shutil.copy2(installer, final_path)
        stale_sig = final_path.with_name(final_path.name + ".sig")
        if stale_sig.exists():
            stale_sig.unlink()
        sums = write_sha256sums(dist)
        manifest = _build_manifest(
            installer=final_path,
            version=version,
            repo=repo,
            commit=commit,
            bundles=bundles,
            sidecar=sidecar_path,
            signing="unsigned-test",
            overrides={"bundle": {"createUpdaterArtifacts": False}},
            authenticode={"installer": {"state": "SKIPPED", "detail": "unsigned-test：显式不签名"}},
            updater_signature_sha256=None,
            signing_order=["copy-unsigned-test-artifact", "write-sha256sums", "write-build-manifest"],
            now=now,
        )
        manifest_path = final_path.with_name(final_path.name + ".build.json")
        _write_utf8_no_bom(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
        log(f"未签名测试产物：{final_path}")
        log("  没有生成 .sig，也没有写 latest.json（发布闸门应判 FAIL，而不是静默通过）")
        return {
            "mode": mode,
            "installer": str(final_path),
            "installer_sha256": manifest["installer_sha256"],
            "manifest": str(manifest_path),
            "sha256sums": str(sums),
            "updater_signature": None,
            "signing_order": manifest["signing_order"],
            "warning": "unsigned-test：不可发布；未生成 updater .sig/latest.json",
        }

    order: list[str] = []
    if mode == "unsigned-release":
        # 显式无签名发布：不签安装器、也不核对入包前的签名；更新签名（minisign）照常重建。
        log("== 跳过安装器 Authenticode（unsigned-release：与 0.3.5/0.3.6 一致） ==")
        installer_auth = {
            "sha256_before": sha256_file(installer),
            "verification": {
                "state": "SKIPPED",
                "detail": "unsigned-release：本版显式不做 Authenticode 签名",
            },
        }
        payload_auth: dict[str, dict] = {}
        order.append("skip-authenticode")
    else:
        config = load_config(env)
        log("== 安装器 Authenticode 签名（NSIS 编译完成之后） ==")
        installer_auth = sign_path(config, installer, runner=runner, log=log, label="installer")
        order.append("sign-installer")

        payload_auth = {}
        for label, path in (verify_artifacts or {}).items():
            result = inspect_authenticode(path, signtool=config.signtool, runner=runner)
            if result["state"] != "PASS":
                raise SigningError(
                    f"打包所用 {label} 没有可信 Authenticode 签名：{result['detail']}"
                )
            payload_auth[label] = result
            log(f"  已核对 {label} 的 Authenticode：{Path(path).name}")
        order.append("verify-payload-authenticode")

    sig_path = installer.with_name(installer.name + ".sig")
    updater = regenerate_updater_signature(
        installer,
        sig_path,
        repo=repo,
        env=env,
        runner=runner,
        updater_signer=updater_signer,
        log=log,
    )
    order.append("regenerate-updater-signature")
    final_hash = sha256_file(installer)

    final_path = dist / installer.name
    if final_path.resolve() != installer.resolve():
        shutil.copy2(installer, final_path)
    shutil.copy2(sig_path, final_path.with_name(final_path.name + ".sig"))
    order.append("copy-installer-and-sig")

    latest_path = dist / "latest.json"
    existing: dict = {}
    if latest_path.is_file():
        try:
            loaded = json.loads(latest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    latest = dict(existing)  # 保留 manifest 既有字段
    latest["version"] = version
    latest.setdefault("notes", "见 GitHub Release 说明")
    latest["pub_date"] = now
    url = notes_url or (
        f"https://github.com/HebiIsHere/QIO/releases/latest/download/{final_path.name}"
    )
    platforms = dict(existing.get("platforms") or {})
    platforms["windows-x86_64"] = {
        "signature": sig_path.read_text(encoding="utf-8").strip(),
        "url": url,
    }
    latest["platforms"] = platforms
    _write_utf8_no_bom(latest_path, json.dumps(latest, ensure_ascii=False, indent=2))
    order.append("write-latest-json")

    sums = write_sha256sums(dist)
    order.append("write-sha256sums")
    manifest = _build_manifest(
        installer=final_path,
        version=version,
        repo=repo,
        commit=commit,
        bundles=bundles,
        sidecar=sidecar_path,
        signing=("unsigned-release" if mode == "unsigned-release" else "signed"),
        overrides={},
        authenticode={
            "installer": installer_auth["verification"],
            "payloads": payload_auth,
        },
        updater_signature_sha256=updater["sig_sha256"],
        signing_order=order + ["write-build-manifest"],
        now=now,
    )
    manifest_path = final_path.with_name(final_path.name + ".build.json")
    _write_utf8_no_bom(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
    order.append("write-build-manifest")

    # 断言：清单里记的哈希必须就是签名之后的最终字节。
    if manifest["installer_sha256"] != final_hash:
        raise SigningError("内部错误：构建 manifest 的安装器哈希与签后字节不一致")
    log(f"完成：{final_path} sha256={final_hash}")
    return {
        "mode": mode,
        "installer": str(final_path),
        "installer_sha256": final_hash,
        "installer_before_signing_sha256": installer_auth["sha256_before"],
        "updater_signature_sha256": updater["sig_sha256"],
        "updater_key_id": updater["key_id"],
        "manifest": str(manifest_path),
        "sha256sums": str(sums),
        "latest_json": str(latest_path),
        "signing_order": order,
        "authenticode": manifest["authenticode"],
        "authenticode_skipped": mode == "unsigned-release",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_verify_artifacts(values: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in values or []:
        if "=" not in raw:
            raise SigningError(f"--verify-artifact 需要 label=path：{raw!r}")
        label, path = raw.split("=", 1)
        label = label.strip()
        if not label or not path.strip():
            raise SigningError(f"--verify-artifact 需要 label=path：{raw!r}")
        out[label] = path.strip()
    return out


def _cmd_plan(args: argparse.Namespace) -> int:
    try:
        plan = build_plan(args.repo, args.mode, env=os.environ)
    except SigningError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    return 0


def _cmd_check_config(args: argparse.Namespace) -> int:
    try:
        config = load_config(os.environ)
    except SigningError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(json.dumps(config.describe(), ensure_ascii=False, indent=2))
    return 0


def _cmd_sign(args: argparse.Namespace) -> int:
    try:
        config = load_config(os.environ)
        results = []
        for path in args.path:
            results.append(sign_path(config, path, label=Path(path).name))
    except SigningError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


def _cmd_sign_tauri_binary(args: argparse.Namespace) -> int:
    path = Path(args.path)
    try:
        config = load_config(os.environ)
        existing = inspect_authenticode(path, signtool=config.signtool)
        if existing["state"] == "PASS":
            # Tauri 可能对已签的 sidecar 再调一次；不重复改字节。
            print(f"[sign-command] already signed: {path}", file=sys.stderr)
            return 0
        sign_path(config, path, label="tauri-binary")
    except SigningError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    return 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    try:
        report = finalize_release(
            installer=args.installer,
            dist=args.dist,
            version=args.version,
            mode=args.mode,
            repo=args.repo,
            notes_url=args.notes_url,
            commit=args.commit,
            bundles=args.bundles,
            sidecar=args.sidecar,
            verify_artifacts=_parse_verify_artifacts(args.verify_artifact),
            tauri_conf=args.tauri_conf,
            env=os.environ,
        )
    except SigningError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    if args.json_out:
        _write_utf8_no_bom(Path(args.json_out), json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    # 报告层在 cp1252 / cp936 控制台也不能崩（沿用 release_gate 的口径）。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except (OSError, ValueError):
                pass

    repo_default = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="QIO Windows 发布签名编排（Authenticode + updater）")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="输出签名顺序计划（不构建）")
    plan.add_argument("--repo", default=str(repo_default))
    plan.add_argument(
        "--mode", choices=("formal", "unsigned-test", "unsigned-release"), default="formal"
    )
    plan.set_defaults(func=_cmd_plan)

    check = sub.add_parser("check-config", help="校验签名材料是否齐全（缺什么明确报什么）")
    check.set_defaults(func=_cmd_check_config)

    sign = sub.add_parser("sign", help="Authenticode 签名一个或多个 PE（签后立刻验签）")
    sign.add_argument("--path", action="append", required=True)
    sign.set_defaults(func=_cmd_sign)

    tauri = sub.add_parser("sign-tauri-binary", help="供 Tauri bundle.windows.signCommand 调用")
    tauri.add_argument("--path", required=True)
    tauri.set_defaults(func=_cmd_sign_tauri_binary)

    finalize = sub.add_parser("finalize", help="安装器签后收口：签名/重建 .sig/latest/SHA/manifest")
    finalize.add_argument("--installer", required=True)
    finalize.add_argument("--dist", required=True)
    finalize.add_argument("--version", required=True)
    finalize.add_argument(
        "--mode", choices=("formal", "unsigned-test", "unsigned-release"), default="formal"
    )
    finalize.add_argument("--repo", default=str(repo_default))
    finalize.add_argument("--notes-url")
    finalize.add_argument("--commit", default="")
    finalize.add_argument("--bundles", default="nsis")
    finalize.add_argument("--sidecar")
    finalize.add_argument("--verify-artifact", action="append", default=[])
    finalize.add_argument("--tauri-conf")
    finalize.add_argument("--json-out")
    finalize.set_defaults(func=_cmd_finalize)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
