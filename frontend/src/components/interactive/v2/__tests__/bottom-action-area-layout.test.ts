/**
 * 互动模式底部操作区（2026-11）布局守卫。
 *
 * 用户的确认稿要求：
 * - 收起：一条轻量操作行 + 下方独立胶囊输入；模式切换在左、扁长把手在整个输入区域水平正中、
 *   板面工具靠右；操作行透明底、按钮独立；
 * - 展开：同一根把手在面板顶边，顶边由把手 + 左右两段细线接成，两侧线到输入胶囊水平中线淡出；
 * - 玻璃材质集中在聊天面板并按真实面板范围裁剪；开合/拖动只更新显示态。
 *
 * 组件行为由 InteractiveConversation.test.ts 覆盖；这里只守**结构与样式契约**（源码级），
 * 防止布局/材质/把手定位被后续改动悄悄改回去。
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const SRC = resolve(process.cwd(), "src");
const view = readFileSync(resolve(SRC, "views/InteractiveView.vue"), "utf8");
const conversation = readFileSync(
  resolve(SRC, "components/interactive/v2/InteractiveConversation.vue"),
  "utf8",
);
const toolbar = readFileSync(resolve(SRC, "components/interactive/BoardToolbar.vue"), "utf8");
const chrome = readFileSync(resolve(SRC, "components/WindowChrome.vue"), "utf8");

function block(source: string, selector: string): string {
  const start = source.indexOf(selector + " {");
  if (start < 0) return "";
  const end = source.indexOf("\n}", start);
  return end < 0 ? "" : source.slice(start, end + 2);
}

describe("操作行：状态 / 中常驻把手 / 右侧板面工具；模式切换在全局栏", () => {
  it("DOM 顺序：把手 → 工具槽；模式切换不在底部结构里；同一页只有一根把手", () => {
    const lever = conversation.indexOf("data-ic-toggle");
    const toolbarSlot = conversation.indexOf('<slot name="toolbar"');
    expect(lever).toBeGreaterThan(-1);
    expect(toolbarSlot).toBeGreaterThan(lever);
    // 2026-12-05：模式切换改到顶部全局栏（BoardToolbar 会挡不住附件菜单/把手），底部不再承载。
    expect(conversation).not.toContain('<slot name="mode-switch"');
    expect(toolbar).not.toContain('<slot name="mode-switch"');
    expect(conversation.indexOf("data-ic-close")).toBe(-1);
    expect(conversation.split("data-ic-toggle").length - 1).toBe(1);
    // 旧布局的收起条 / 分隔条 / 独立 composer-leading 槽不复存在
    expect(conversation).not.toContain('class="ic-bar"');
    expect(conversation).not.toContain("composer-leading");
    expect(conversation).not.toContain('name="header-extra"');
  });

  it("把手：绝对定位于操作行水平正中（左右内容宽度变化不影响居中），扁长外形", () => {
    const lever = block(conversation, ".ic-lever");
    expect(lever).toContain("position: absolute");
    expect(lever).toContain("left: 50%");
    expect(lever).toContain("transform: translateX(-50%)");
    expect(lever).toContain("touch-action: none");
    const bar = block(conversation, ".ic-lever-bar");
    expect(bar).toContain("height: 5px");
    expect(bar).toContain("border-radius: 4px");
    // 2026-11-24 用户口径：默认主题洋红实心；选中（展开）/ 悬停 / 拖动为白底 + 洋红边框。
    expect(bar).toContain("background: var(--accent)");
    expect(bar).toContain("border: 1px solid var(--accent)");
    expect(conversation).toContain('[data-ic-expanded="true"] .ic-lever');
    expect(conversation).toContain('[data-ic-expanded="true"] .ic-lever-bar');
    expect(conversation).toContain('[data-ic-dragging="true"] .ic-lever-bar');
    expect(conversation).toMatch(/\[data-ic-expanded="true"\] \.ic-lever-bar[\s\S]{0,200}background: var\(--on-accent\)/);
  });

  it("操作行透明、左右两组等宽让位：右侧工具量到确定可用宽度", () => {
    const rail = block(conversation, ".ic-rail");
    expect(rail).toContain("background: transparent");
    expect(rail).toContain("justify-content: space-between");
    expect(conversation).toContain("--ic-rail-side");
    const right = block(conversation, ".ic-rail-right");
    expect(right).toContain("width: var(--ic-rail-side");
  });

  it("操作行按钮与输入胶囊同边界；工具按钮 28px 缩小以拉开与胶囊的间距", () => {
    // 按钮组外缘收在输入胶囊两端半圆（radius = 胶囊高/2）的水平范围内。
    const rail = block(conversation, ".ic-rail");
    expect(rail).toContain("padding: 1px var(--sp-6)");
    // 操作行 30px、按钮 28px，下方 .ic-dock 顶部再让 6px：按钮与输入胶囊之间约 7px。
    expect(rail).toContain("min-height: 30px");
    const dock = block(conversation, ".ic-dock");
    // 底部 20px：胶囊下面留出玻璃渐隐段（底边不再是硬切线）。
    expect(dock).toContain("padding: 6px var(--sp-3) 20px");
    // 右侧：文字/图标/详情/提交都是 28px 高、同一套描边/底色/字号/圆角。
    expect(toolbar).toContain('[data-tb-rail="true"] .tb-btn');
    expect(toolbar).toContain("height: 28px");
    expect(toolbar).toContain('[data-tb-rail="true"] :deep(.add .plus)');
    expect(toolbar).toMatch(/\[data-tb-rail="true"\] :deep\(\.add \.plus\)\s*\{[^}]*color:\s*currentColor/);
    expect(toolbar).toMatch(/\[data-tb-rail="true"\] :deep\(\.actions \.submit\)\s*\{[^}]*padding: 0 var\(--sp-2\)/);
    expect(toolbar).toMatch(/\[data-tb-rail="true"\] :deep\(\.actions \.submit:disabled\)\s*\{[^}]*color: var\(--text-faint\)/);
  });

  it("模式切换由顶部全局栏承载；工具栏进入 #toolbar 槽并走 rail 形态", () => {
    expect(view).not.toContain("<template #mode-switch>");
    expect(view).not.toContain("ConversationModeSwitch");
    expect(view).toContain("<template #toolbar>");
    expect(view).toContain("BoardToolbar");
    expect(view).toMatch(/<BoardToolbar[\s\S]{0,200}rail/);
    expect(view).not.toContain("<template #composer-leading>");
    // 全局栏：只有互动路由渲染；品牌右侧、搜索左侧由左区真实 flex 布局决定。
    expect(chrome).toContain('<ConversationModeSwitch v-if="isInteractive" class="chrome-mode-switch" />');
    expect(chrome).toContain('class="chrome-left"');
    expect(block(chrome, ".chrome-mode-switch")).toContain("position: static");
    // PR #12 的绝对 left:207px 是临时基线：已由真实三区布局取代
    expect(chrome).not.toContain("left: 207px");
    // 互动对话壳的过期说明已改正：模式切换不再由 BoardToolbar 的 #mode-switch 槽承载
    expect(conversation).not.toContain("#mode-switch");
  });
});

describe("顶边线框与玻璃：面板范围 / 镜像路径 / 胶囊中线淡出", () => {
  it("两条镜像 SVG 开放路径按弧长揭示（同一条路径字符串来源）", () => {
    expect(conversation).toContain("data-ic-frame-path=\"left\"");
    expect(conversation).toContain("data-ic-frame-path=\"right\"");
    expect(conversation).toContain("strokeDasharray");
    expect(conversation).toContain("conversationFrameGeometry");
    // 镜像：左路径从中心左侧出发、右路径从中心右侧出发，圆弧后向下
    expect(conversation).toMatch(/leftPath|rightPath/);
  });

  it("玻璃只在聊天面板（::before 之外的独立层），按面板范围裁 14px 顶角、底边开口", () => {
    const glass = block(conversation, ".ic-glass");
    expect(glass).toContain("position: absolute");
    expect(glass).toContain("backdrop-filter: blur(16px)");
    expect(glass).toContain("clip-path: inset(");
    expect(glass).toContain("var(--ic-glass-inset");
    expect(glass).toContain("var(--qio-ui-radius)");
    expect(glass).toContain("bottom: 0");
    // 材质只有这一层：消息区不再各自叠模糊（FU7 的旧做法已随重做移除）
    expect(conversation).not.toContain("backdrop-filter: blur(26px)");
  });

  it("玻璃底部渐隐到透明：没有硬底边、也没有左右两个底角", () => {
    const glass = block(conversation, ".ic-glass");
    expect(glass).toContain("mask-image");
    expect(glass).toContain("calc(100% - var(--ic-glass-fade");
    expect(glass).toContain("rgba(0, 0, 0, 0) 100%");
    // 起点按「输入胶囊垂直中线 → 面板底边」实测写入（胶囊变高时渐隐自动变长）
    expect(conversation).toContain('root.style.setProperty("--ic-glass-fade"');
    expect(conversation).toContain("panelHeight.value - frame.endY");
  });

  it("淡出终点以输入胶囊实测中线为准；线框高度 = 胶囊 top + 高度/2", () => {
    expect(conversation).toContain(".input-pill");
    expect(conversation).toContain("composerCapsuleRect");
    expect(conversation).toContain("inputTop");
    expect(conversation).toContain("inputHeight");
  });
});

describe("动效与降级：出现/消失同速非线性；消息随把手升降并虚化；减少动画直接落最终几何", () => {
  it("线框与高度共用一条 easeInOutCubic 时间轴（存在与消失同速，时长常量在模块内单测）", () => {
    expect(conversation).toContain("conversationMotion");
    expect(conversation).toContain("easeInOutCubic");
    expect(conversation).toContain("CONVERSATION_MOTION");
    expect(conversation).toContain("progressAnim");
    // 高度与揭示在同一帧内先后更新（同一 time step），不是两条独立 CSS transition
    expect(conversation).toContain("drawFrame()");
    // 旧的「展开 11 / 收起 21」两条独立弹簧轴已移除
    expect(conversation).not.toContain("stepMotionAxis");
    expect(conversation).not.toContain("motionRateFor");
    expect(conversation).not.toContain("heightAxis");
    expect(conversation).not.toContain("revealAxis");
  });

  it("消息流关闭浏览器滚动锚定：开合时消息内容与把手同速升降", () => {
    expect(conversation).toContain("overflow-anchor: none");
    // 消息 / 滚动指示条只在顶边线以下绘制，不能溢到边框外（用户 2026-11-22 实机反馈）。
    expect(conversation).toContain("--ic-frame-top");
    expect(conversation).toContain("clip-path: inset(var(--ic-frame-top");
    expect(conversation).toContain("data-ic-empty");
    // 不能再把 .stream 改成 position: static：QIO 滚动指示条依赖它做滚动偏移补偿。
    expect(conversation).not.toContain("position: static");
  });

  it("消息内容随下沉虚化：与开合同一进度，驱动 .ic-stream 的 opacity/filter", () => {
    expect(conversation).toContain("conversationContentMist");
    expect(conversation).toContain("dataset.icMist");
    expect(conversation).toContain("stream.style.opacity");
    expect(conversation).toContain("blur(");
  });

  it("消息内容固定在面板顶边下方、与把手同速升降（不垂直居中，把手永远在消息上方）", () => {
    const empty = conversation.slice(conversation.indexOf(".ic-stream :deep(.empty)"));
    expect(empty.slice(0, 400)).toContain("inset: 0 0 auto 0");
    expect(empty.slice(0, 400)).toContain("justify-content: flex-start");
    // 顶部现在是渐隐（裁切线本身看不见），空态起点落在渐隐之下：56px。
    expect(empty.slice(0, 400)).toContain("var(--ic-empty-top, 56px)");
    // 点击开合降低到同一条时间轴：收起 / 展开走同一个 startMotion
    expect(conversation).toContain("startMotion()");
  });

  it("操作行叠在消息区上：消息区从把手铺到输入框上沿，重叠量与负外边距等量抵消", () => {
    // 2026-12-09 用户定稿：消息区的位置是「输入框上沿 → 扁长条顶部」，不留空档。
    const wrap = block(conversation, ".ic-stream-wrap");
    expect(wrap).toContain("calc(var(--ic-stream-h, 0px) + var(--ic-rail-overlap, 0px))");
    const rail = block(conversation, ".ic-rail");
    expect(rail).toContain("margin-top: calc(-1 * var(--ic-rail-overlap, 0px))");
    // 空档不吃指针事件：滚轮与选中照常落到下面的消息上，按钮自己保留命中。
    expect(rail).toContain("pointer-events: none");
    expect(conversation).toMatch(/\.ic-rail > \*[^{]*\{[^}]*pointer-events: auto/);
    // 面板总高仍是「消息区 + 固定区」：--ic-panel-h 不含重叠量；固定区直接量 操作行 + 输入区。
    expect(conversation).toContain('root.style.setProperty("--ic-panel-h", Math.round(streamH + chromeHeight.value)');
    expect(conversation).toContain("rail.offsetHeight + dock.offsetHeight");
  });

  it("把手挂在面板顶边（不在操作行里）：线框 / 玻璃 / 消息裁切都以它的中心线为顶边", () => {
    // 模板顺序：把手在消息区之前、操作行之前 —— 一旦被挪进操作行，
    // leverY 会变成「面板高 - 输入区」，线框、玻璃和消息 clip-path 全部落到面板外。
    const leverAt = conversation.indexOf("data-ic-toggle");
    const streamAt = conversation.indexOf("data-ic-stream-wrap");
    const railAt = conversation.indexOf('class="ic-rail"');
    expect(leverAt).toBeGreaterThan(-1);
    expect(leverAt).toBeLessThan(streamAt);
    expect(leverAt).toBeLessThan(railAt);
    // 上级样式里不能再有把它压成流内元素的覆盖（那会让 15% 宽度按收缩容器求解 → 10px）。
    expect(conversation).not.toContain(".ic-lever { position: static");
    expect(block(conversation, ".ic-lever")).toContain("position: absolute");
  });

  it("消息区上下渐隐：不在裁切线 / 操作行交接处硬切", () => {
    const stream = block(conversation, ".ic-stream");
    expect(stream).toContain("mask-image");
    expect(stream).toContain("transparent var(--ic-frame-top");
    expect(stream).toContain("transparent 100%");
    // 底部留白与渐隐同高：滚到底时最后一条不会被渐隐吃掉。
    expect(conversation).toContain("padding-bottom: 76px");
  });

  it("减少动画：监听 prefers-reduced-motion，直接落位 + 极短淡入淡出", () => {
    expect(conversation).toContain("prefers-reduced-motion");
    expect(conversation).toContain('data-ic-reduced');
    expect(conversation).toContain('[data-ic-reduced="true"] .ic-glass');
  });

  it("面板宽度与消息列/输入胶囊同轴（页面浮层 860）", () => {
    expect(view).toMatch(/width:\s*min\(calc\(100% - 24px\), 860px\)/);
  });
});