# -*- coding: utf-8 -*-
"""根历史协作文件治理契约（stdlib unittest，仅读仓库内本地文件）。

为什么单独测：这五份文件含旧任务分派、旧分支/提交纪律与旧权限语义，若
把历史原文删改、把无引用的旧入口重新放回根目录，或把仍是历史定位的
说明去掉，后来的代理就可能再次把旧任务当现行规则。测试只使用本地
文件与合成夹具，不需要服务、网络或依赖。
"""

from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ARCHIVE_REL = "docs/history/agent-coordination"
ARCHIVE = REPO / "docs" / "history" / "agent-coordination"
MARKER = "<!-- 历史原文起始：以下为原文件正文，逐字保留；不是现行指令。 -->"

# 基线 ac47d66f762ac74820b7b142ee6e55457bfc55aa 中各原文件（即完整历史正文）的 SHA-256。
# 以该提交的原始 Git blob 字节为准，仅把字节序列 CR LF 替换为 LF 后计算。
# 只比对正文，不比对本次新增的文件头。
ORIGINALS = {
    "COORDINATION-A.md": (ARCHIVE_REL + "/COORDINATION-A.md", "66ae54259b962682edb6a9d954a100d647b7ffb84c2f086f7a9ee09b7fdc473a"),
    "NEXT-TASK.md": (ARCHIVE_REL + "/NEXT-TASK.md", "504c43d5508ce9b5be0735ce50e935b44e83cee11973572a3be9ee6a4fa86336"),
    "_AGENT-COMMON.md": (ARCHIVE_REL + "/_AGENT-COMMON.md", "2bf59b019ab879808a84e5b7207a16116966458d248ce5e4092f00372f85c7e1"),
    "_QIO032-SHELL-COMMON.md": (ARCHIVE_REL + "/_QIO032-SHELL-COMMON.md", "5071e3802537be02450d3ce9f79de5e7a84e9c62e6e1498ed04cea2b3a4ac658"),
    # 该文件被前端源码/测试注释和历史文档按原名引用，原位保留并加页首历史说明。
    "_IML-COMMON.md": ("_IML-COMMON.md", "b85df716f17385292f980d57f7e1dfbd25220ebdc600427e19b597fd40942406"),
}
MOVED = tuple(name for name in ORIGINALS if name != "_IML-COMMON.md")
README_REL = ARCHIVE_REL + "/README.md"
LINK = re.compile(r"\[[^\]\n]+\]\(([^)\n]+)\)")


def split_history_file(data: bytes) -> tuple[bytes, bytes]:
    """拆成新增说明头与逐字保留的原正文；结构缺失或重复起始标记即报错。"""
    marker = MARKER.encode("utf-8")
    first = data.find(marker)
    if first < 0:
        raise ValueError("缺少历史原文起始注释")
    if data.find(marker, first + len(marker)) >= 0:
        raise ValueError("历史原文起始注释出现多次")
    header = data[:first]
    if not header.strip():
        raise ValueError("缺少历史说明头")
    rest = data[first + len(marker):]
    if rest.startswith(b"\r\n"):
        return header, rest[2:]
    if rest.startswith(b"\n"):
        return header, rest[1:]
    raise ValueError("起始标记后缺少换行")


def body_problems(data: bytes, expected_sha256: str) -> list[str]:
    """合成或真实文本的正文完整性检查；仅把 CR LF 规范化为 LF 后比对摘要，返回问题列表。"""
    try:
        _header, body = split_history_file(data)
    except ValueError as exc:
        return [str(exc)]
    if hashlib.sha256(body.replace(b"\r\n", b"\n")).hexdigest() != expected_sha256:
        return ["历史正文与基线 SHA-256 不一致"]
    return []


def relative_file_links(text: str) -> list[str]:
    targets: list[str] = []
    for raw in LINK.findall(text):
        target = raw.strip().strip("<>").split("#", 1)[0]
        if target and "://" not in target and not target.startswith("mailto:"):
            targets.append(target)
    return targets


class HistoryGovernanceContract(unittest.TestCase):
    def test_fixture_accepts_intact_history_and_rejects_missing_header_or_tampering(self):
        """最小合成正反例：LF/CRLF 正文均通过，被改写、末尾换行变化或无说明的文本被拒绝。"""
        original = "# 合成样本\n\n原任务：仅用于测试。\n".encode("utf-8")
        digest = hashlib.sha256(original).hexdigest()
        valid = ("# 合成历史说明头\n\n" + MARKER + "\n").encode("utf-8") + original
        self.assertEqual(body_problems(valid, digest), [])
        crlf = valid.replace(b"\n", b"\r\n")
        self.assertEqual(body_problems(crlf, digest), [], "CRLF 工作树文件应规范化为 LF 后通过")
        self.assertTrue(body_problems(original, digest), "缺少历史说明头应被检出")
        missing_header = (MARKER + "\n").encode("utf-8") + original
        self.assertTrue(body_problems(missing_header, digest), "空说明头应被检出")
        tampered = valid.replace("原任务".encode("utf-8"), "新任务".encode("utf-8"))
        self.assertTrue(body_problems(tampered, digest), "正文任一改动应被检出")
        truncated = valid[: -len("仅用于测试。\n".encode("utf-8"))]
        self.assertTrue(body_problems(truncated, digest), "删减正文应被检出")
        self.assertTrue(body_problems(valid[:-1], digest), "删除末尾换行应被检出")
        self.assertTrue(body_problems(valid + b"\n", digest), "追加末尾换行应被检出")
        self.assertTrue(body_problems(crlf[:-2], digest), "CRLF 删除末尾换行应被检出")
        self.assertTrue(body_problems(crlf + b"\r\n", digest), "CRLF 追加末尾换行应被检出")
        duplicated = valid + MARKER.encode("utf-8")
        self.assertTrue(body_problems(duplicated, digest), "重复起始标记应被检出")

    def test_archive_holds_only_readme_and_moved_files_and_kept_file_stays_put(self):
        self.assertTrue(ARCHIVE.is_dir(), ARCHIVE_REL + " 不存在")
        self.assertEqual(sorted(p.name for p in ARCHIVE.iterdir()), sorted(["README.md", *MOVED]))
        for name in MOVED:
            with self.subTest(name=name):
                self.assertFalse((REPO / name).exists(), "已归档的根入口不应留在根目录：" + name)
        self.assertTrue((REPO / "_IML-COMMON.md").is_file(), "有源引用依赖的 _IML-COMMON.md 应原位保留")

    def test_five_historical_bodies_are_byte_for_byte_preserved_with_headers(self):
        for name, (rel, digest) in ORIGINALS.items():
            with self.subTest(name=name):
                data = (REPO / rel).read_bytes()
                self.assertEqual(body_problems(data, digest), [])
                header, body = split_history_file(data)
                header_text = header.decode("utf-8")
                self.assertIn("AGENTS.md", header_text, "说明头须指向现行开发约定")
                self.assertIn("当前历史状态", header_text, "说明头须明示当前历史状态")
                self.assertIn("当前规范入口", header_text, "说明头须指向当前规范入口")
                self.assertIn("已失效的指令效力", header_text, "说明头须明示旧指令不再自动生效")
                self.assertTrue(body.startswith(b"# "), "起始标记之后须直接是原正文标题")

    def test_readme_documents_all_five_and_links_in_new_prose_resolve(self):
        readme_text = (REPO / README_REL).read_text(encoding="utf-8")
        for name in ORIGINALS:
            with self.subTest(document=name):
                self.assertIn(name, readme_text, "README 须交代全部五份文件的原位置与处置")
        checked = 0
        for rel in (README_REL, *(rel for rel, _digest in ORIGINALS.values())):
            doc = REPO / rel
            raw = doc.read_bytes()
            if rel != README_REL:
                raw, _body = split_history_file(raw)
            for target in relative_file_links(raw.decode("utf-8")):
                checked += 1
                with self.subTest(document=rel, target=target):
                    self.assertTrue((doc.parent / target).is_file(), rel + " 的链接不存在：" + target)
        self.assertGreater(checked, 0, "新增说明至少应有可解析的现行规范链接")


if __name__ == "__main__":
    unittest.main()
