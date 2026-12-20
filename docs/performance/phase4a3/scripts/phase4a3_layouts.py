# -*- coding: utf-8 -*-
"""QIO Phase 4A3 layouts for S0-S4 (deterministic synthetic fixtures).

Board coordinate system: with view x=0,y=0,scale=1 the board origin maps to the .board-viewport
top-left. In headless Chromium viewport 1656x1026 the .board-viewport is at (28,98) and is 1600x900 CSS px,
so the visible world rectangle at identity is x in [0,1600), y in [0,900).
S1/S2 share identical first-screen layout and content (8 visible image cards, text cards below, docs lower).
S3 is the S2 equal-count pure-text control: every S2 card position keeps a card; image cards become plain text cards.
S4 reuses the S2 data (same uploads, topic, boardId, layout).
"""
from __future__ import annotations
TS = "2026-10-15T00:00:00.000Z"


def image_card(cid, m, x, y, w=260, h=195):
    nm = m["name"]
    return {"id": cid, "kind": "file", "content": "", "x": x, "y": y, "w": w, "h": h, "checked": False,
            "hidden": False, "folded": False, "bookmarked": False, "deleted": False, "createdAt": TS, "updatedAt": TS,
            "meta": {"name": nm, "file": {"name": nm, "attachmentId": m["attachmentId"], "size": int(m.get("bytes") or 0)},
                     "display": {"width": m["width"], "height": m["height"], "aspectRatio": round(m["width"] / m["height"], 6)}},
            "checkedAt": None, "bookmarkedAt": None, "participation": "included"}


def make_text_card(cid, x, y, i, w=260, h=120):
    txt = "备注 %03d：用于性能排查的合成普通文字说明，内容简短，无特殊格式。" % i
    return {"id": cid, "kind": "text", "content": txt, "x": x, "y": y, "w": w, "h": h, "checked": False,
            "hidden": False, "folded": False, "bookmarked": False, "deleted": False, "createdAt": TS, "updatedAt": TS,
            "meta": {"doc": {"schema": "qio.textcard/1", "blocks": [{"id": "b_syn_%05d" % i, "kind": "paragraph", "text": txt}]}, "docText": txt},
            "checkedAt": None, "bookmarkedAt": None, "participation": "excluded"}


def doc_card(cid, i, x, y, w=260, h=140):
    nm = "synthetic-note-%02d.txt" % (i + 1)
    return {"id": cid, "kind": "file", "content": "", "x": x, "y": y, "w": w, "h": h, "checked": False,
            "hidden": False, "folded": False, "bookmarked": False, "deleted": False, "createdAt": TS, "updatedAt": TS,
            "meta": {"name": nm}, "checkedAt": None, "bookmarkedAt": None, "participation": "included"}


def _first_screen(prefix: str, ups: dict, n_images: int, second_images_x: int, far_y: int, include_extra_texts: int, extra_text_y: int = 3960, extra_doc_y: int = 4640, docs_near: int = 5, docs_far: int = 5):
    """Build the shared first screen block + extras in far regions."""
    cards = []
    for i in range(n_images):
        if i < 8:
            x = 96 + (i % 4) * 304; y = 70 + (i // 4) * 225
        else:
            k = i - 8
            x = 96 + (k % 4) * 304; y = far_y + (k // 4) * 240
        cards.append(image_card("%s-img-%02d" % (prefix, i + 1), ups["img%02d" % ((i % 20) + 1)], x, y, w=260, h=195))
    txt = []
    for j in range(10):
        txt.append(make_text_card("%s-text-%02d" % (prefix, j + 1), 96 + (j % 5) * 304, 640 + (j // 5) * 140, j + 1))
    for j in range(include_extra_texts):
        kk = j
        txt.append(make_text_card("%s-text-%02d" % (prefix, 11 + j), 96 + (kk % 5) * 304, extra_text_y + (kk // 5) * 150, 11 + j))
    cards += txt
    docs = []
    for i in range(docs_near):
        docs.append(doc_card("%s-doc-%02d" % (prefix, i + 1), i, 96 + (i % 5) * 304, 940))
    for i in range(docs_far):
        docs.append(doc_card("%s-doc-%02d" % (prefix, 6 + i), 5 + i, 96 + (i % 5) * 304, extra_doc_y))
    cards += docs
    return cards


def layout(sc: str, ups: dict) -> dict:
    if sc == "S0":
        return {"cards": [], "expectedVisibleImages": [], "expectedVisibleImageAttachments": [], "description": "blank board (no cards, no files, no complex cards)"}
    if sc == "S1":
        cards = _first_screen("s1", ups, 10, 0, 1240, 0, docs_near=5, docs_far=0)
        vis = ["s1-img-%02d" % (j + 1) for j in range(8)]
        return {"cards": cards, "expectedVisibleImages": vis, "expectedVisibleImageAttachments": [ups["img%02d" % (j + 1)]["attachmentId"] for j in range(8)],
                "counts": {"images": 10, "text": 10, "docs": 5, "total": 25},
                "description": "10 image cards (8 first-screen) + 10 ordinary text cards + 5 ordinary file cards; 8 first-screen images same content/layout as S2."}
    if sc in ("S2", "S4"):
        cards = _first_screen("s2", ups, 50, 0, 1240, 20)
        vis = ["s2-img-%02d" % (j + 1) for j in range(8)]
        return {"cards": cards, "expectedVisibleImages": vis, "expectedVisibleImageAttachments": [ups["img%02d" % (j + 1)]["attachmentId"] for j in range(8)],
                "counts": {"images": 50, "text": 30, "docs": 10, "total": 90},
                "description": "50 image cards (8 first-screen; 20 distinct synthetic images reused across positions beyond the first screen) + 30 ordinary text cards + 10 ordinary file cards; first-screen content/layout identical to S1; remaining cards in far regions y>=1240."}
    if sc == "S3":
        # S2 equal-count pure text control: replace each S2 image card with a plain text card at the SAME position/size.
        s2cards, _ = layout("S2", ups)["cards"], None
        cards = []
        for c in s2cards:
            cid = c["id"]
            if cid.startswith("s2-img-"):
                i = int(cid.split("-")[-1])
                cards.append(make_text_card("s3-t%02d" % i, c["x"], c["y"], 1000 + i, w=c["w"], h=c["h"]))
            elif cid.startswith("s2-text-"):
                i = int(cid.split("-")[-1])
                cards.append(make_text_card("s3-t%02d" % (50 + i), c["x"], c["y"], 2000 + i, w=c["w"], h=c["h"]))
            else:
                i = int(cid.split("-")[-1])
                cards.append(doc_card("s3-doc-%02d" % i, i, c["x"], c["y"], w=c["w"], h=c["h"]))
        return {"cards": cards, "expectedVisibleImages": [], "expectedVisibleImageAttachments": [],
                "counts": {"images": 0, "text": 80, "docs": 10, "total": 90},
                "description": "S2 equal-count pure text control: 80 ordinary text cards (the 50 former image positions become plain text cards at same x,y,w,h) + 10 doc/file cards; no images, no extra long text/Markdown."}
    raise ValueError("unknown scenario " + sc)
