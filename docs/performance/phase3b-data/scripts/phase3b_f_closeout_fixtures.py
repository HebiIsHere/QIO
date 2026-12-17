# -*- coding: utf-8 -*-
"""Agent F closeout deterministic datasets (B/S/T share the exact raw state payload).

Historical fixed-visible and density datasets reuse phase3b_f_fixtures byte-for-byte for comparability.
Closeout adds: Windows desktop D0-D5 datasets, richer mixed-content dataset with explicit list/table/quote/long-image/group/link slots.
"""
from __future__ import annotations
import copy, math
import phase3b_f_fixtures as FX
STAMP = FX.STAMP
W, H = 240, 150
COL, ROW = 264, 168
FENCE = chr(96) * 3

def _card(i, x, y, w=W, h=H, kind='text', content=None, meta=None, **extra):
    return FX._card(i, x, y, kind=kind, content=content, meta=meta, w=w, h=h, **extra)

def desktop_counts(scenario):
    table = {'D0': (0, 0, 0), 'D1': (100, 0, 0), 'D2': (500, 0, 0), 'D3': (500, 100, 200), 'D4': (1000, 200, 520), 'D5': (2000, 0, 0)}
    return table[scenario]

def make_desktop_dataset(scenario):
    """D0..D5: exact requested counts. Remote groups/cards/lines are real persisted board state, not placeholders.
    Visible layout (1144x674 WebView2 board viewport at 1200x800 window): 4 loose cards row1; 2 visible groups row2 (when groups exist); links row1 when links exist.
    All remaining cards/groups/links are placed outside the initial viewport so each scenario can exercise search-locate-far-card.
    """
    nc, ng, nl = desktop_counts(scenario)
    if nc == 0: return {'name': 'desktop-' + scenario, 'cards': [], 'groups': [], 'links': [], 'initialView': {'x': 0, 'y': 0, 'scale': 1}, 'expectedDataCounts': {'cards': 0, 'groups': 0, 'links': 0}, 'meta': {'scenario': scenario, 'visibleCardIds': [], 'visibleGroupIds': [], 'visibleLinkIds': [], 'farTargetId': None}}
    cards = []; groups = []; links = []; visible_ids = []
    # visible top row: loose cards
    for c in range(4):
        i = len(cards) + 1; cards.append(_card(i, 36 + c * 252.0, 56.0)); visible_ids.append('f%05d' % i)
    vis_groups = []
    if ng > 0:
        for g in range(min(2, ng)):
            gx = 36.0 + g * 500.0; gy = 282.0; mem = []
            for m in range(2):
                i = len(cards) + 1; cards.append(_card(i, gx + m * 252.0, gy)); mem.append('f%05d' % i); visible_ids.append('f%05d' % i)
            gid = 'fg%04d' % (g + 1); groups.append(FX._group(g + 1, mem, gx - 12.0, gy - 38.0, w=252.0 + W + 24.0, h=38.0 + H + 14.0, name='可见组 %04d' % (g + 1))); vis_groups.append(gid)
    # remote groups 4 cards each
    remote_base = 1700.0
    for g in range(len(groups), ng):
        col = (g - len(groups)) % 6; row = (g - len(groups)) // 6; gx = 40.0 + col * 620.0; gy = remote_base + row * 440.0; mem = []
        for m in range(4):
            i = len(cards) + 1; cards.append(_card(i, gx + 12.0 + (m % 2) * 252.0, gy + 46.0 + (m // 2) * 168.0)); mem.append('f%05d' % i)
        groups.append(FX._group(g + 1, mem, gx, gy, w=252.0 + W + 24.0, h=46.0 + 2 * 168.0 + 10.0, name='远端组 %04d' % (g + 1)))
    # far loose cards after all groups
    far_base = (remote_base + ((max(0, ng - 2) + 5) // 6) * 440.0 + 500.0) if ng > 2 else 1700.0
    far_cards = cards[:]
    while len(cards) < nc:
        k = len(cards); x = 40.0 + (k % 24) * 252.0; y = far_base + (k // 24) * 168.0; cards.append(_card(k + 1, x, y))
    far_ids = [c['id'] for c in cards if c['id'] not in visible_ids]
    # links: two visible among loose cards; rest among far cards (no accidental overlays across viewport)
    if nl > 0:
        if len(visible_ids) >= 4: links.append(FX._link(1, visible_ids[0], visible_ids[1], meaning='可见关系 0001')); links.append(FX._link(2, visible_ids[2], visible_ids[3], meaning='可见关系 0002'))
        seed_links = links[:]
        pool = [c['id'] for c in cards if c['id'] not in (visible_ids[:4] if len(visible_ids) >= 4 else [])]; used = set((l['src'], l['dst']) for l in seed_links); used |= set((l['dst'], l['src']) for l in seed_links); k = 0
        while len(links) < nl and pool:
            n = len(pool); src = pool[(k * 37 + 1) % n]; dst = pool[(k * 91 + 7) % n]; k += 1
            if src == dst or (src, dst) in used:
                if k > 100000: break
                continue
            used.add((src, dst)); links.append(FX._link(len(links) + 1, src, dst, meaning='远端关系 %05d' % (len(links) + 1)))
    cards.sort(key=lambda c: c['id']); groups.sort(key=lambda g: g['id']); links.sort(key=lambda l: l['id'])
    far_target = next((cid for cid in far_ids if cid.endswith(('0001', '0099', '0250', '0500')) or True), far_ids[len(far_ids) // 2] if far_ids else None)
    # deterministic mid-list far target, never visible
    far_target = far_ids[len(far_ids) // 2] if far_ids else None
    return {'name': 'desktop-' + scenario, 'cards': cards, 'groups': groups, 'links': links, 'initialView': {'x': 0, 'y': 0, 'scale': 1}, 'expectedDataCounts': {'cards': len(cards), 'groups': len(groups), 'links': len(links)}, 'meta': {'scenario': scenario, 'visibleCardIds': visible_ids, 'visibleGroupIds': vis_groups, 'visibleLinkIds': [l['id'] for l in links[:2]], 'farTargetId': far_target}}

def make_mixed_closeout(total, attachments):
    """Final-T mixed content 100/250/500: explicit short/long/markdown/list/table/quote/code/image/file/long-image/missing/folded + groups + links.
    First 20 cards stay on original visible 4x5 grid; first four cards form one visible group; remaining groups/cards/lines are remote real state.
    Image kinds use real uploaded attachments from shared local fixtures (square.png, wide.png, tall.png=tall/long image); file kinds use sample.pdf/notes.txt; missing is intentionally absent attachment reference.
    """
    atts = attachments or {'images': [], 'files': []}; ims = [x for x in atts.get('images', []) if x.get('ok', True)]; fs = [x for x in atts.get('files', []) if x.get('ok', True)]
    if not ims or not fs: raise RuntimeError('mixed dataset requires real uploaded image + file attachments')
    bykey = {x.get('key'): x for x in ims + fs}
    slots = ['short', 'long', 'markdown', 'list', 'table', 'quote', 'code', 'image', 'file', 'longimage', 'missing', 'folded']
    cards = []; groups = []; links = []
    for k in range(total):
        i = k + 1; slot = slots[k % len(slots)]
        if k < 20: x = 80.0 + (k % 5) * COL; y = 100.0 + (k // 5) * 160.0
        else:
            q = k - 20; x = 80.0 + (q % 16) * COL; y = 2200.0 + (q // 16) * ROW
        if slot == 'short': c = _card(i, x, y, content='短文字卡 %05d：轻量摘要' % i)
        elif slot == 'long': c = _card(i, x, y, content=('长正文观察与结论 %05d：' % i) + '分段说明：结果、限制、方法、来源。' * 28 + '\n第二段：继续核对。\n' * 8)
        elif slot == 'markdown': c = _card(i, x, y, kind='reply', content=('# 结果复核 %05d\n\n' % i) + '## 数据表\n\n| 项目 | 结果 |\n| --- | --- |\n| 样本 | 12 |\n| 状态 | 已记录 |\n\n> 引用说明：保留原始证据。\n\n- 第一项\n- 第二项\n\n' + FENCE + 'python\nfor i in range(3):\n    print(i)\n' + FENCE, meta={'name': '结果卡 %05d' % i, 'title': '复核 %05d' % i})
        elif slot == 'list': c = _card(i, x, y, kind='reply', content='## 核对清单 %05d\n\n- 记录原始观测\n- 复核限制条件\n- 保留复现步骤\n- 回填验收结论\n- 检查异常分支\n' % i, meta={'name': '清单 %05d' % i, 'title': '清单 %05d' % i})
        elif slot == 'table': c = _card(i, x, y, kind='reply', content='## 数据表 %05d\n\n| 指标 | 基线 | 复测 |\n| --- | --- | --- |\n| 挂载 | 1 | 2 |\n| 内存 | 3 | 4 |\n' % i, meta={'name': '表格 %05d' % i, 'title': '表格 %05d' % i})
        elif slot == 'quote': c = _card(i, x, y, kind='reply', content='> 引用说明 %05d：保留原文、来源与边界，不把观察写成因果。\n> 第二行：仅记录可核对事实。\n' % i, meta={'name': '引用 %05d' % i, 'title': '引用 %05d' % i})
        elif slot == 'code': c = _card(i, x, y, kind='code', content='export const measure_%05d = (x: number) => x * 2; // local synthetic code fixture\n'.replace('%05d', str(i)), meta={'name': 'sample-%05d.ts' % (i % 10000), 'language': 'typescript'})
        elif slot == 'image': im = bykey.get('square') or ims[0]; c = _card(i, x, y, kind='file', content='', meta={'name': im['name'], 'file': im, 'version': 1})
        elif slot == 'longimage': im = bykey.get('tall') or ims[-1]; c = _card(i, x, y, kind='file', content='', meta={'name': im['name'], 'file': im, 'version': 1})
        elif slot == 'file': f = fs[(k // len(slots)) % len(fs)]; c = _card(i, x, y, kind='file', content='', meta={'name': f['name'], 'file': f, 'version': 1})
        elif slot == 'missing': c = _card(i, x, y, kind='file', content='', meta={'name': '缺失附件-%05d.pdf' % i, 'file': {'attachmentId': 'missing-att-%05d' % i, 'name': '缺失附件-%05d.pdf' % i, 'size': 4096, 'version': 1}, 'version': 1})
        else: c = _card(i, x, y, folded=True, content='折叠标题卡 %05d；只留真实标题行，正文仍保存在业务数据中。' % i)
        cards.append(c)
    # groups: first visible group = cards 1..4 (top row); remaining groups 4 cards each among remote cards
    ng = max(0, total // 10)
    if ng > 0:
        groups.append(FX._group(1, ['f%05d' % k for k in range(1, 5)], 68.0, 64.0, w=4 * COL - 24 + 24, h=204.0, name='近端混合组 0001'))
        # use remote cards that are not already in visible group
        remote = ['f%05d' % k for k in range(21, total + 1)]; gi = 1; idx = 0
        for g in range(1, ng):
            if idx + 4 > len(remote): break
            mem = remote[idx:idx + 4]; idx += 4; base = cards[int(mem[0][1:]) - 1]; gx = base['x'] - 12.0; gy = base['y'] - 40.0
            # avoid overlap with grid: position group frame per 4 member cards in 4 columns of same row (grid is 16 cols)
            groups.append(FX._group(g + 1, mem, gx, gy, w=4 * COL - 24 + 24, h=206.0, name='远端混合组 %04d' % (g + 1))); gi += 1
    # links: two visible links among loose cards on rows below first group; rest among remote cards
    nl = max(0, total // 10)
    if nl > 0:
        links.append(FX._link(1, 'f00006', 'f00011', meaning='可见关系 0001')); links.append(FX._link(2, 'f00007', 'f00012', meaning='可见关系 0002'))
        pool = ['f%05d' % k for k in range(21, total + 1)]; used = {('f00006', 'f00011'), ('f00011', 'f00006'), ('f00007', 'f00012'), ('f00012', 'f00007')}; k = 0
        while len(links) < nl and pool:
            n = len(pool); a = pool[(k * 37 + 1) % n]; b = pool[(k * 91 + 7) % n]; k += 1
            if a == b or (a, b) in used:
                if k > 100000: break
                continue
            used.add((a, b)); links.append(FX._link(len(links) + 1, a, b, meaning='混合关系 %04d' % (len(links) + 1)))
    cards.sort(key=lambda c: c['id']); groups.sort(key=lambda g: g['id']); links.sort(key=lambda l: l['id'])
    return {'name': 'mixed-closeout-%d' % total, 'cards': cards, 'groups': groups, 'links': links, 'initialView': {'x': 0, 'y': 0, 'scale': 1}, 'expectedDataCounts': {'cards': len(cards), 'groups': len(groups), 'links': len(links)}, 'meta': {'slots': slots, 'visibleGroupIds': [g['id'] for g in groups[:1]], 'visibleLinkIds': [l['id'] for l in links[:2]], 'slotHistogram': {s: sum(1 for k in range(total) if slots[k % len(slots)] == s) for s in slots}}}

def make_threshold_dataset(total=100):
    """Closeout zoom-threshold dataset: fixed-visible grid 100/1000, with f00001 a genuinely long readable reply card.
    All cards remain raw text cards (no attachments) so threshold measurements isolate zoom/handoff, not image decode."""
    ds = FX.make_fixedvisible(total)
    long = ('长文阅读阈值卡 %05d：' % total) + ('分段观察：记录原始值、边界与复测结论；仅事实与可核对步骤。' * 36) + ('\n第二段：继续核对同一阅读位置。\n' * 10)
    for c in ds['cards']:
        if c['id'] == 'f00001':
            c['kind'] = 'reply'; c['content'] = long; c['meta'] = {'name': '阈值长文卡 f00001', 'title': '阈值长文卡 f00001'}
    ds['name'] = 'threshold-%d' % total; ds['meta'] = {'longCardId': 'f00001', 'longContentChars': len(long), 'total': total}; return ds
