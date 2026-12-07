# -*- coding: utf-8 -*-
"""给 R29 真实界面截图加标注，并合成一张总览。"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

BASE = Path(r"D:\qio-dev\r29-integrate\docs\r29-evidence")
ACCENT = (232, 62, 140)
INK = (255, 255, 255)
MUTED = (210, 200, 215)
FONT = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 22)
FONT_SMALL = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 17)
FONT_TITLE = ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 26)


def annotate(src: str, dst: str, boxes, title: str, subtitle: str):
    im = Image.open(BASE / src).convert("RGB")
    draw = ImageDraw.Draw(im, "RGBA")
    # 顶部标题条
    draw.rectangle([(0, 0), (im.width, 70)], fill=(28, 18, 30, 235))
    draw.text((24, 14), title, font=FONT_TITLE, fill=INK)
    draw.text((24, 44), subtitle, font=FONT_SMALL, fill=MUTED)
    for index, (rect, label) in enumerate(boxes, start=1):
        x, y, w, h = rect
        draw.rounded_rectangle([(x, y), (x + w, y + h)], radius=10, outline=ACCENT + (255,), width=4)
        badge_x, badge_y = max(4, x - 16), max(74, y - 16)
        draw.ellipse([(badge_x, badge_y), (badge_x + 34, badge_y + 34)], fill=ACCENT + (255,))
        number = str(index)
        tw = draw.textlength(number, font=FONT)
        draw.text((badge_x + 17 - tw / 2, badge_y + 3), number, font=FONT, fill=INK)
        label_w = draw.textlength(label, font=FONT_SMALL) + 20
        ly = badge_y + 38 if badge_y + 38 + 30 < im.height else badge_y - 34
        draw.rounded_rectangle([(badge_x, ly), (badge_x + label_w, ly + 30)], radius=8, fill=(28, 18, 30, 235))
        draw.text((badge_x + 10, ly + 4), label, font=FONT_SMALL, fill=INK)
    im.save(BASE / dst, quality=92)
    return im


annotated = []
annotated.append(annotate(
    "02-conversation-topic-approval.png",
    "A1-既有话题审批入口.png",
    [((447, 260, 546, 375), "现有审批弹窗（唯一决定入口）"),
     ((575, 536, 277, 46), "原按钮：在当前话题回答 / 转到并回答")],
    "① 沿用现有话题审批入口（对话模式）",
    "批准/拒绝都走 UnifiedApprovalLayer + TopicApprovalContent；没有新增切题按钮或确认条。",
))
annotated.append(annotate(
    "05-interactive-topic-board-dark.png",
    "A2-一话题一板.png",
    [((200, 250, 812, 540), "同一话题的真实板面"),
     ((1180, 710, 210, 50), "原有输入/提交区不变")],
    "② 一话题一块板（互动模式）",
    "中央舞台 [data-im=interactive-stage]；普通对话与互动对话共享同一话题讨论记录。",
))
annotated.append(annotate(
    "03-card-reference-panel-dark.png",
    "A3-卡片历史引用.png",
    [((945, 105, 480, 200), "历史引用侧栏（默认当时版本）"),
     ((1070, 305, 190, 34), "消息末尾「卡名 · 第 N 版」")],
    "③ 卡片级历史引用",
    "普通对话/互动/星球三处共用同一引用；侧栏无切题按钮，关闭后焦点回触发标签。",
))
annotated.append(annotate(
    "11-planet-card-filtered.png",
    "A4-星球按卡筛选.png",
    [((790, 225, 390, 40), "只列有引用卡片的记录：已筛选"),
     ((790, 270, 630, 75), "服务端按 card_id 真实分页，不筛缓存页")],
    "④ 星球讨论记录按卡片筛选",
    "从原右侧管理栏进入；返回恢复消息位置、片段与筛选状态。",
))
narrow = Image.open(BASE / "08-interactive-narrow-light.png").convert("RGB")
narrow = annotate(
    "08-interactive-narrow-light.png",
    "A5-窄窗浅色.png",
    [((20, 90, 760, 470), "800×600 浅色：板面/工具栏/输入区可用")],
    "⑤ 窄窗与浅色主题",
    "沿用现有 token、工具栏与窗口边框；转场期间板面与输入暂时不可交互。",
)
annotated.append(narrow)

# 总览：两列三行
thumb_w = 760
thumbs = []
for im in annotated:
    ratio = thumb_w / im.width
    thumbs.append(im.resize((thumb_w, int(im.height * ratio)), Image.LANCZOS))
row_h = max(t.height for t in thumbs) + 26
sheet = Image.new("RGB", (thumb_w * 2 + 36, row_h * 3 + 110), (18, 12, 20))
draw = ImageDraw.Draw(sheet)
draw.text((24, 20), "QIO R29 · 多板与话题转场 · 真实界面成果", font=ImageFont.truetype(r"C:\Windows\Fonts\msyhbd.ttc", 34), fill=INK)
draw.text((24, 66), "真实后端 8734 + Vite 5199 + 隔离数据 _r29-data；截图 2026-12-07；原始图见 docs/r29-evidence/",
          font=FONT_SMALL, fill=MUTED)
for index, im in enumerate(thumbs):
    col, row = index % 2, index // 2
    sheet.paste(im, (18 + col * (thumb_w + 8), 104 + row * row_h))
sheet.save(BASE / "A0-成果总览.png", quality=92)
print("annotated", [p.name for p in BASE.glob("A*.png")])
