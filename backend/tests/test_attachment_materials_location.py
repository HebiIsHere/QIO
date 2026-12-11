# -*- coding: utf-8 -*-
"""QIO 的材料副本不再放进用户工作区（2026-12-12）。

新位置：<data_dir>/materials/<yyyy>/<mm>/<附件id>__<文件名>（应用数据目录里，
和数据库、附件副本放在一起；界面不显示这个路径）。
旧位置 <data_dir>/workspace/materials 在启动时搬过去：只搬 QIO 自己写的副本，
并更新 attachments.source_path / stored_path 与 file_origins.path。

理由：工作区只放用户文件与成果；材料副本是 QIO 的应用数据，
换工作区时不应该连它一起搬走，清理/重置应用数据时的语义才对。
"""

from __future__ import annotations

from pathlib import Path

from agent.services.attachments import AttachmentService, _local_month


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _service(db_conn, tmp_path: Path) -> AttachmentService:
    return AttachmentService(db_conn, tmp_path / "data")


def _materials_root(tmp_path: Path) -> Path:
    return tmp_path / "data" / "materials"


def test_write_material_lands_in_data_dir_not_workspace(db_conn, tmp_path: Path):
    service = _service(db_conn, tmp_path)
    att = service.write_material_bytes(
        b"hello-material", name="笔记.txt", source_kind="browser_upload"
    )
    landed = Path(att.source_path)
    materials = _materials_root(tmp_path)
    assert landed.is_file()
    assert landed.read_bytes() == b"hello-material"
    assert materials in landed.parents, "材料副本必须落在 <data_dir>/materials 下"
    assert service.materials_root == materials
    # 工作区里不能再出现 QIO 的材料副本
    assert not (tmp_path / "data" / "workspace").exists()
    assert service.is_material_path(landed) is True


def test_migrate_moves_legacy_material_and_updates_paths(db_conn, tmp_path: Path):
    service = _service(db_conn, tmp_path)
    att = service.write_material_bytes(
        b"old-bytes", name="旧材料.txt", source_kind="browser_upload"
    )
    year, month = _local_month()
    legacy = tmp_path / "data" / "workspace" / "materials" / year / month / "att_old__旧材料.txt"
    _write(legacy, b"old-bytes")
    Path(att.source_path).unlink()
    db_conn.execute(
        "UPDATE attachments SET source_path = ?, stored_path = ? WHERE id = ?",
        (str(legacy), str(legacy), att.id),
    )
    db_conn.commit()

    report = service.migrate_legacy_materials()
    assert report["moved"] == 1, report
    assert report["failed"] == 0, report
    moved = _materials_root(tmp_path) / year / month / "att_old__旧材料.txt"
    assert moved.is_file() and moved.read_bytes() == b"old-bytes"
    row = db_conn.execute(
        "SELECT source_path, stored_path FROM attachments WHERE id = ?", (att.id,)
    ).fetchone()
    assert Path(row["source_path"]) == moved
    assert Path(row["stored_path"]) == moved
    assert not legacy.exists()
    assert not (tmp_path / "data" / "workspace" / "materials").exists()

    # 幂等：再跑一次不搬任何东西
    again = service.migrate_legacy_materials()
    assert again["moved"] == 0 and again["deduped"] == 0 and again["renamed"] == 0


def test_migrate_leaves_user_files_in_workspace_materials_alone(db_conn, tmp_path: Path):
    service = _service(db_conn, tmp_path)
    user_file = tmp_path / "data" / "workspace" / "materials" / "我自己的文件.txt"
    _write(user_file, b"user data")

    report = service.migrate_legacy_materials()
    assert report["moved"] == 0
    assert user_file.is_file() and user_file.read_bytes() == b"user data"
    # 不搬用户文件，也就不删它的目录
    assert user_file.parent.is_dir()


def test_migrate_dedupes_identical_and_keeps_different_content(db_conn, tmp_path: Path):
    service = _service(db_conn, tmp_path)
    year, month = _local_month()
    target_root = _materials_root(tmp_path) / year / month
    legacy_root = tmp_path / "data" / "workspace" / "materials" / year / month

    # 同内容：目标位置已经有同名文件 → 合并（删掉旧的一份），不重复
    _write(target_root / "att_same__a.txt", b"same")
    _write(legacy_root / "att_same__a.txt", b"same")
    # 不同内容：目标位置已有同名文件 → 两份都保留，旧的一份改名
    _write(target_root / "att_diff__b.txt", b"new")
    _write(legacy_root / "att_diff__b.txt", b"old-different")

    report = service.migrate_legacy_materials()
    assert report["deduped"] == 1, report
    assert report["renamed"] == 1, report
    assert (target_root / "att_same__a.txt").read_bytes() == b"same"
    assert not (legacy_root / "att_same__a.txt").exists()
    assert (target_root / "att_diff__b.txt").read_bytes() == b"new"
    kept = sorted(target_root.glob("att_diff__b*.txt"))
    assert len(kept) == 2, kept
    assert b"old-different" in [item.read_bytes() for item in kept]


def test_migrate_noop_when_no_legacy_dir(db_conn, tmp_path: Path):
    service = _service(db_conn, tmp_path)
    report = service.migrate_legacy_materials()
    assert report["moved"] == 0 and report["failed"] == 0
    assert not (tmp_path / "data" / "workspace").exists()
