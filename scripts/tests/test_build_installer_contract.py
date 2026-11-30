"""build_installer.ps1 的静态契约：签名步骤必须排在打包/最终收口的正确位置。

这不是替代真实构建：真实 Tauri/NSIS 构建依赖模型、运行时、证书，本机无法跑。
它拦的是"改脚本时把顺序改回去"这类回归 —— 顺序已在 release_signing 的 plan 与
finalize 单测里验证，这里确保 PowerShell 入口没有绕开它们。
"""

from __future__ import annotations

from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_installer.ps1"


def test_script_exists_and_has_dryrun():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "$DryRun" in text
    assert "$Plan" in text
    assert "release_signing.py" in text


def test_payload_signing_happens_before_tauri_build():
    text = SCRIPT.read_text(encoding="utf-8")
    sidecar_sign = text.index("Authenticode 签名 sidecar")
    helper_sign = text.index("Authenticode 签名卸载助手")
    tauri_build = text.index('python (Join-Path $root "scripts\\build_nsis_with_patch.py") --')
    assert sidecar_sign < tauri_build
    assert helper_sign < tauri_build
    # 主程序用 Tauri signCommand 在 NSIS 打包前签，入口必须是 sign-tauri-binary
    assert "sign-tauri-binary" in text
    assert '"%1"' in text


def test_installer_finalize_happens_after_tauri_build():
    text = SCRIPT.read_text(encoding="utf-8")
    tauri_build = text.index('python (Join-Path $root "scripts\\build_nsis_with_patch.py") --')
    finalize = text.index('"finalize"')
    # 安装器 Authenticode + 在最终字节上重建 updater .sig 必须都在打包之后
    assert tauri_build < finalize
    assert "TAURI_SIGNING_PRIVATE_KEY_PATH" in text
    assert "TAURI_SIGNING_PRIVATE_KEY_PASSWORD" in text


def test_unsigned_test_mode_disables_updater_and_signcommand():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "createUpdaterArtifacts = $false" in text
    assert "signCommand = $null" in text
    assert "-UNSIGNED-TEST" in text
    assert "不会写" in text or "不写" in text
