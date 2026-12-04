/**
 * 消息框改版（2026-10-27）的结构守卫。
 *
 * 用户要求：对话页里「装消息的框」要把 输入框 + 记忆星球入口 + 输入框上方的各类按钮
 * 一起包进去 —— 这样审批等按钮出现时只在框内向上生长，输入胶囊不会被推动，
 * 模式切换与星球入口也始终和输入胶囊同一条中心线。
 *
 * jsdom 没有布局引擎，量不到像素，所以这里守**结构与唯一的尺寸来源**；
 * 真实几何（有/无入口行时输入胶囊中心不动、三者中心一致）由浏览器探针核对。
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const SRC = resolve(process.cwd(), "src");
const read = (rel: string) => readFileSync(resolve(SRC, rel), "utf8");

/** 取某个选择器的规则块（简单 CSS，够用；不依赖正则转义） */
function block(css: string, selector: string): string {
  const at = css.indexOf(selector + " {");
  if (at < 0) return "";
  const close = css.indexOf("\n}", at);
  return close < 0 ? "" : css.slice(at, close + 2);
}

describe("消息框：消息流 + 底部输入块同一个框", () => {
  const chat = read("components/conversation/ChatColumn.vue");
  const dock = read("components/conversation/ComposerDock.vue");
  const composer = read("components/Composer.vue");
  const planetView = read("views/PlanetView.vue");
  const entryLayout = read("planet/entryLayout.ts");

  it("输入区与消息流被同一个 .chat-box 包住", () => {
    const boxAt = chat.indexOf('class="chat-box"');
    const streamAt = chat.indexOf("<MessageStream");
    const dockAt = chat.indexOf("<ComposerDock");
    expect(boxAt, "chat-box 容器").toBeGreaterThan(-1);
    expect(streamAt).toBeGreaterThan(boxAt);
    expect(dockAt).toBeGreaterThan(streamAt);
    // 不再有「底部让位占位块」那套补偿
    expect(chat.includes("bottom-cluster")).toBe(false);
  });

  it("边框/圆角/底色只在 .chat-box 上，消息流自己不再画表面", () => {
    const box = block(chat, ".chat-box");
    expect(box).toMatch(/border:\s*1px solid var\(--border-subtle\)/);
    expect(box).toMatch(/border-radius:\s*var\(--qio-ui-radius\)/);
    expect(box).toMatch(/background:\s*var\(--bg-base\)/);
    expect(box).toMatch(/overflow:\s*clip/);
    const stage = block(chat, ".message-stage");
    expect(stage).toMatch(/border:\s*none/);
    expect(stage).toMatch(/border-radius:\s*0/);
    expect(stage).toMatch(/background:\s*transparent/);
  });

  it("入口按钮行浮在输入胶囊上方：绝对定位，不占输入区高度", () => {
    const gridAt = dock.indexOf('class="composer-grid"');
    const stackAt = dock.indexOf('class="composer-stack"');
    const entriesAt = dock.indexOf('class="composer-entries-layer"');
    expect(gridAt, "composer-grid").toBeGreaterThan(-1);
    expect(stackAt, "composer-stack").toBeGreaterThan(-1);
    // 03/11：入口行在 stack 内部、Composer 之前，绝对定位成为浮层。
    expect(entriesAt).toBeGreaterThan(stackAt);
    expect(entriesAt).toBeLessThan(dock.indexOf("<Composer />"));
    const entries = block(dock, ".composer-entries-layer");
    expect(entries).toMatch(/position:\s*absolute/);
    expect(entries).toMatch(/pointer-events:\s*none/);
    expect(entries).toMatch(/bottom:/);
    expect(block(dock, ".composer-stack")).toMatch(/position:\s*relative/);
    // 输入胶囊仍在第 2 列；浮层不参与 grid 行高。
    const grid = block(dock, ".composer-grid");
    // 2026-11-24：左右控件宽度不等（mode 79 / 星球 54）时优先保证两侧 gap 相等
    //（12px）；取舍是胶囊中心右移约 12.5px，居中版见 P122 证据。
    expect(grid).toMatch(/grid-template-columns:\s*auto minmax\(0,\s*860px\) var\(--planet-size/);
    expect(grid).toMatch(/column-gap:\s*12px/);
    expect(grid).toMatch(/align-items:\s*center/);
    expect(block(dock, ".composer-stack")).toMatch(/grid-column:\s*2/);
    expect(block(dock, ".composer-mode-cell")).toMatch(/grid-column:\s*1/);
    expect(block(dock, ".composer-planet-cell")).toMatch(/grid-column:\s*3/);
    // 浮层只让真实按钮 / 面板接收点击。
    const entriesComp = read("components/conversation/ComposerEntries.vue");
    expect(block(entriesComp, ".entry-row")).toMatch(/pointer-events:\s*none/);
    expect(block(entriesComp, ".entry-btn")).toMatch(/pointer-events:\s*auto/);
    expect(block(entriesComp, ".panel")).toMatch(/pointer-events:\s*auto/);
  });

  it("接续起点行只在自身范围接收点击：空白仍交给消息区", () => {
    const entriesComp = read("components/conversation/ComposerEntries.vue");
    // 外层定位层与接续行容器不拦截点击，只有接续行本体（含取消按钮）可点。
    expect(block(entriesComp, ".continuation-layer")).toMatch(/pointer-events:\s*none/);
    expect(block(entriesComp, ".continuation-strip")).toMatch(/pointer-events:\s*auto/);
    // 接续行与入口行在同一块浮层里（不参与输入区高度、消息区下缘由输入框本体划定）。
    const entriesMarkup = entriesComp;
    const stripAt = entriesMarkup.indexOf('data-test="continuation-strip"');
    expect(stripAt, "接续行不在 ComposerEntries 的浮层里").toBeGreaterThan(-1);
    expect(entriesMarkup.indexOf('class="continuation-layer"')).toBeGreaterThan(-1);
    // 唯一显示：对话页不再渲染「继续」图标入口
    expect(entriesMarkup).toContain('entry.id === "continuation" && props.context === "conversation"');
  });

  it("星球入口直径 = 输入胶囊单行高度（同一个令牌）", () => {
    expect(composer).toMatch(/--composer-pill-h:\s*54px/);
    expect(block(composer, ".input-pill")).toMatch(/min-height:\s*var\(--composer-pill-h/);
    expect(dock).toMatch(/--planet-size:\s*var\(--composer-pill-h/);
    expect(block(dock, ".composer-grid")).toMatch(/var\(--planet-size/);
  });

  it("入口小球的画布尺寸跟着球的直径走（54 / 0.887 ≈ 61，scale ≈ 1）", () => {
    expect(planetView).toMatch(/--ball-size:\s*61px/);
    expect(entryLayout).toMatch(/BALL_SIZE_FALLBACK\s*=\s*61\b/);
    const ball = 61 * 0.887; // 画布里球体占 88.7%
    expect(Math.abs(ball - 54)).toBeLessThanOrEqual(1);
  });

  it("消息流与输入区共用同一个左右留白令牌", () => {
    expect(chat).toMatch(/--chat-pad-inline:\s*12px/);
    const stream = read("components/MessageStream.vue");
    expect(stream).toMatch(/var\(--chat-pad-inline/);
    expect(dock).toMatch(/var\(--chat-pad-inline/);
    // 09：右侧预留滚动条操作区（轨道命中带 + 内缩）。
    expect(stream).toMatch(/--chat-scrollbar-gutter/);
    expect(stream).toMatch(/var\(--scroll-indicator-hit/);
  });

  it("卡片间距只在 .chat-column gap 上定义一次（topic-bar / chat-box 不再各写 margin 叠加）", () => {
    const column = block(chat, ".chat-column");
    expect(column).toMatch(/gap:\s*var\(--conversation-card-gap/);
    expect(block(chat, ".topic-bar")).not.toMatch(/margin:\s*0 0 var\(--conversation-card-gap/);
    expect(block(chat, ".chat-box")).not.toMatch(/margin-top:\s*var\(--conversation-card-gap/);
    // 横向内容内缩统一 12px：话题文字与消息/输入区共用 --sp-3。
    expect(block(chat, ".topic-main")).toMatch(/padding:\s*10px var\(--sp-3\)/);
    const stream = read("components/MessageStream.vue");
    // 09：右侧是固定预留区，左 / 上 / 下仍用 12px 阅读节奏。
    expect(stream).toMatch(/padding:\s*12px var\(--chat-scrollbar-gutter\) 12px var\(--chat-pad-inline/);
  });
});
