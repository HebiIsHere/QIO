# -*- coding: utf-8 -*-
"""Deterministic QIO board datasets for Agent-B Windows desktop acceptance."""
import json, hashlib, copy
STAMP = '2026-01-01T00:00:00.000Z'
CARD_W, CARD_H = 240, 150
COL_STEP, ROW_STEP = 264, 168
CONTENT = '第 %04d 张合成卡片：Windows 桌面验收固定数据。'
VIEW = {'x': 0, 'y': 0, 'scale': 1}

def _card(i, x, y):
    return {'id': 'c%04d' % i, 'kind': 'text', 'content': CONTENT % i, 'meta': {'name': '合成卡 %04d' % i},
            'x': float(x), 'y': float(y), 'w': CARD_W, 'h': CARD_H, 'checked': True, 'hidden': False,
            'participation': 'included', 'version': 1, 'folded': False, 'bookmarked': False, 'deleted': False,
            'createdAt': STAMP, 'updatedAt': STAMP}

def _group(g, members, x, y):
    return {'id': 'g%04d' % g, 'name': '合成组 %04d' % g, 'defaultName': False, 'ordered': False,
            'x': float(x), 'y': float(y), 'w': 1.0, 'h': 1.0, 'members': list(members), 'collapsed': False,
            'deleted': False, 'createdAt': STAMP, 'updatedAt': STAMP, 'version': 1}

def _link(l, src, dst):
    return {'id': 'l%04d' % l, 'src': src, 'dst': dst, 'direction': False, 'meaning': '合成关系 %04d' % l,
            'curve': {'x': 0, 'y': 0}, 'deleted': False, 'createdAt': STAMP, 'updatedAt': STAMP, 'version': 1}

def _grid_cards(start_i, count, x0, y0, cols):
    out = []
    for k in range(count):
        i = start_i + k; col = k % cols; row = k // cols
        out.append(_card(i, x0 + col * COL_STEP, y0 + row * ROW_STEP))
    return out

def _grouped_cards(start_i, group_count, gx0, gy0, cols, rows):
    cards = []; groups = []
    for g in range(group_count):
        gi = g + 1; col = g % cols; row = g // cols
        gx = gx0 + col * 620; gy = gy0 + row * 460
        members = []
        for m, (dx, dy) in enumerate([(0, 0), (264, 0), (0, 168), (264, 168)]):
            ci = start_i + g * 4 + m
            cards.append(_card(ci, gx + dx, gy + dy)); members.append('c%04d' % ci)
        groups.append(_group(gi, members, gx, gy))
    return cards, groups

def _links_visible_and_rest(total, card_count, group_count):
    links = []
    # first links are visible in the initial viewport: ungrouped c0001..c0004 and first group c0005..c0008
    visible = [('c0001', 'c0002'), ('c0001', 'c0005'), ('c0005', 'c0006'), ('c0006', 'c0007'),
               ('c0007', 'c0008'), ('c0008', 'c0002'), ('c0002', 'c0003'), ('c0003', 'c0004'),
               ('c0004', 'c0001'), ('c0005', 'c0009'), ('c0009', 'c0010'), ('c0010', 'c0006'),
               ('c0002', 'c0005'), ('c0003', 'c0006'), ('c0004', 'c0007'), ('c0001', 'c0008'),
               ('c0005', 'c0001'), ('c0006', 'c0002'), ('c0007', 'c0003'), ('c0008', 'c0004')]
    seen = set()
    def add(s, d):
        if s == d or frozenset((s, d)) in seen: return False
        seen.add(frozenset((s, d))); links.append(_link(len(links) + 1, s, d)); return True
    for s, d in visible[:total]: add(s, d)
    i = 0
    while len(links) < total:
        s = ((i * 7) % card_count) + 1; d = ((i * 13 + 3) % card_count) + 1; i += 1
        if s == d: continue
        add('c%04d' % s, 'c%04d' % d)
    return links

def build_dataset(name):
    name = name.upper()
    if name == 'D0':
        cards, groups, links = [], [], []
    elif name == 'D1':
        cards = _grid_cards(1, 100, 80, 120, 10); groups, links = [], []
    elif name == 'D2':
        cards = _grid_cards(1, 500, 80, 120, 25); groups, links = [], []
    elif name == 'D3':
        cards = _grid_cards(1, 4, 80, 120, 2)
        gc, groups = _grouped_cards(5, 100, 720, 120, 10, 10)
        cards += gc
        cards += _grid_cards(405, 96, 80, 5200, 10)
        links = _links_visible_and_rest(200, 500, 100)
    elif name == 'S1':
        cards = _grid_cards(1, 4, 80, 120, 2)
        gc, groups = _grouped_cards(5, 3, 720, 120, 3, 1)
        cards += gc
        cards += _grid_cards(17, 4, 80, 520, 2)
        links = _links_visible_and_rest(6, 20, 3)
    elif name == 'S5':
        cards = _grid_cards(1, 4, 80, 120, 2)
        gc, groups = _grouped_cards(5, 200, 720, 120, 10, 20)
        cards += gc
        cards += _grid_cards(805, 196, 80, 9200, 10)
        links = _links_visible_and_rest(200, 1000, 200)
    else:
        raise ValueError('unknown dataset ' + name)
    cards.sort(key=lambda c: c['id']); groups.sort(key=lambda g: g['id']); links.sort(key=lambda l: l['id'])
    return {'name': name, 'cards': cards, 'groups': groups, 'links': links, 'view': dict(VIEW),
            'expected': {'cards': len(cards), 'groups': len(groups), 'links': len(links)}}

def state_payload(ds, board_id, seq):
    return {'boardId': board_id, 'seq': int(seq), 'updatedAt': STAMP, 'cards': copy.deepcopy(ds['cards']),
            'groups': copy.deepcopy(ds['groups']), 'links': copy.deepcopy(ds['links']), 'selection': [], 'participationVersion': 1}

def semantic_state(state, view=None):
    cards = sorted([{k: c.get(k) for k in ('id','kind','content','meta','x','y','w','h','checked','hidden','participation','folded','bookmarked','deleted')} for c in state.get('cards', [])], key=lambda c: c['id'])
    groups = sorted([{k: g.get(k) for k in ('id','name','defaultName','ordered','x','y','w','h','members','collapsed','deleted')} for g in state.get('groups', [])], key=lambda g: g['id'])
    links = sorted([{k: l.get(k) for k in ('id','src','dst','direction','meaning','curve','deleted')} for l in state.get('links', [])], key=lambda l: l['id'])
    return {'cards': cards, 'groups': groups, 'links': links, 'view': view or VIEW}

def digest_state(state, view=None):
    sem = semantic_state(state, view)
    raw = json.dumps(sem, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return {'semanticSha256': hashlib.sha256(raw.encode('utf-8')).hexdigest(), 'semanticBytes': len(raw.encode('utf-8')),
            'counts': {'cards': len(sem['cards']), 'groups': len(sem['groups']), 'links': len(sem['links'])},
            'contentLengths': {'min': min([len(c['content']) for c in sem['cards']] or [0]), 'max': max([len(c['content']) for c in sem['cards']] or [0]), 'total': sum(len(c['content']) for c in sem['cards'])}, 'view': sem['view']}

if __name__ == '__main__':
    for n in ['D0','D1','D2','D3','S1','S5']:
        ds = build_dataset(n); print(n, ds['expected'], 'contentTotal', sum(len(c['content']) for c in ds['cards']))