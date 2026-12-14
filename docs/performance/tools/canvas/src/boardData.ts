/**
 * Deterministic synthetic board states for the BoardCanvas browser harness.
 * Same fixture for A / B / C: ids, coordinates, grouping and links never change.
 * Types are imported only for documentation -- erased at build time.
 */
import type { BoardState, BoardCard, BoardGroup, BoardLink } from "@target/interactive/types";

export type ScenarioName = "s1000x0" | "s250x50" | "s500x100" | "s1000x200";

export interface ScenarioSpec {
  name: ScenarioName;
  cards: number;
  groups: number;      // 0 or cards/5
  membersPerGroup: number;
  cols: number;        // cluster grid columns (grouped) / card grid columns (ungrouped)
}

export const SCENARIOS: Record<ScenarioName, ScenarioSpec> = {
  s1000x0:   { name: "s1000x0",   cards: 1000, groups: 0,   membersPerGroup: 0, cols: 40 },
  s250x50:   { name: "s250x50",   cards: 250,  groups: 50,  membersPerGroup: 5, cols: 10 },
  s500x100:  { name: "s500x100",  cards: 500,  groups: 100, membersPerGroup: 5, cols: 14 },
  s1000x200: { name: "s1000x200", cards: 1000, groups: 200, membersPerGroup: 5, cols: 20 },
};

// card geometry constants (fixed fixture, not the product defaults)
const CARD_W = 240;
const CARD_H = 150;
const CARD_GAP_X = 24;
const CARD_GAP_Y = 18;
const ORIGIN_X = 80;
const ORIGIN_Y = 120;
// group frame padding copied from interactive/board.ts reflowGroup
const GROUP_PAD_X = 16;
const GROUP_PAD_TOP = 58;
const GROUP_PAD_BOTTOM = 16;
const CLUSTER_GAP_X = 120;
const CLUSTER_GAP_Y = 100;

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return function () {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const STAMP = "2026-01-01T00:00:00.000Z";
const CONTENT_PREFIX = "第 {n} 张固定卡片：用于画布渲染与交互测量的稳定内容。";

function makeCard(index: number, x: number, y: number): BoardCard {
  const n = String(index + 1).padStart(4, "0");
  return {
    id: "c" + n,
    kind: "text",
    content: CONTENT_PREFIX.replace("{n}", n),
    meta: { name: "合成卡 " + n },
    x, y, w: CARD_W, h: CARD_H,
    checked: false,
    hidden: false,
    participation: undefined,
    version: 1,
    folded: false,
    bookmarked: false,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
  };
}

function makeGroup(index: number, members: BoardCard[]): BoardGroup {
  const minX = Math.min(...members.map((c) => c.x));
  const minY = Math.min(...members.map((c) => c.y));
  const maxX = Math.max(...members.map((c) => c.x + c.w));
  const maxY = Math.max(...members.map((c) => c.y + c.h));
  return {
    id: "g" + String(index + 1).padStart(4, "0"),
    name: "组 " + String(index + 1).padStart(4, "0"),
    defaultName: false,
    ordered: false,
    x: minX - GROUP_PAD_X,
    y: minY - GROUP_PAD_TOP,
    w: maxX - minX + GROUP_PAD_X * 2,
    h: maxY - minY + GROUP_PAD_TOP + GROUP_PAD_BOTTOM,
    members: members.map((c) => c.id),
    collapsed: false,
    version: 1,
    deleted: false,
    createdAt: STAMP,
    updatedAt: STAMP,
  };
}

export function buildBoard(name: ScenarioName, boardId: string): BoardState {
  const spec = SCENARIOS[name] ?? SCENARIOS.s1000x0;
  const cards: BoardCard[] = [];
  const groups: BoardGroup[] = [];

  if (spec.groups > 0) {
    // grouped layout: each group = 5 cards in a 3+2 cluster
    const perRow = 3;
    for (let g = 0; g < spec.groups; g += 1) {
      const col = g % spec.cols;
      const row = Math.floor(g / spec.cols);
      const clusterX = ORIGIN_X + col * (CARD_W * 3 + CARD_GAP_X * 2 + CLUSTER_GAP_X);
      const clusterY = ORIGIN_Y + row * (CARD_H * 2 + CARD_GAP_Y + 58 + GROUP_PAD_BOTTOM + CLUSTER_GAP_Y);
      const memberCards: BoardCard[] = [];
      for (let m = 0; m < spec.membersPerGroup; m += 1) {
        const r = Math.floor(m / perRow);
        const c = m % perRow;
        const card = makeCard(g * spec.membersPerGroup + m, clusterX + c * (CARD_W + CARD_GAP_X), clusterY + r * (CARD_H + CARD_GAP_Y));
        cards.push(card);
        memberCards.push(card);
      }
      groups.push(makeGroup(g, memberCards));
    }
  } else {
    const rows = Math.ceil(spec.cards / spec.cols);
    for (let i = 0; i < spec.cards; i += 1) {
      const col = i % spec.cols;
      const row = Math.floor(i / spec.cols);
      cards.push(makeCard(i, ORIGIN_X + col * (CARD_W + CARD_GAP_X), ORIGIN_Y + row * (CARD_H + CARD_GAP_Y)));
    }
    void rows;
  }

  // deterministic links: 200 links for 500+ cards, otherwise 1 per 3 cards
  const linkCount = Math.min(spec.cards, spec.cards >= 500 ? 200 : Math.floor(spec.cards / 3));
  const links: BoardLink[] = [];
  const rand = mulberry32(0x5eed + spec.cards);
  for (let i = 0; i < linkCount; i += 1) {
    const a = Math.floor(rand() * cards.length);
    let b = Math.floor(rand() * cards.length);
    if (b === a) b = (b + 1) % cards.length;
    links.push({
      id: "l" + String(i + 1).padStart(4, "0"),
      src: cards[a].id,
      dst: cards[b].id,
      direction: false,
      meaning: "相关",
      deleted: false,
      version: 1,
      createdAt: STAMP,
      updatedAt: STAMP,
    });
  }

  return {
    boardId,
    seq: 1,
    updatedAt: STAMP,
    cards,
    groups,
    links,
    selection: [],
    participationVersion: 1,
  };
}
