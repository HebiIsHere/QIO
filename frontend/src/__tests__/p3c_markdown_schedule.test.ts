/**
 * Phase 3C：MarkdownContent 流式合并解析调度。
 *
 * 观测真实解析入口 markdownPipeline.render 的调用次数与 DOM（不做实现细节断言）：
 *  - 首段可见内容立刻渲染，不等合并窗口；
 *  - 后续连续增长在 ~80ms 窗口内合并，最多隔 240ms 一定重解析（不会因持续增长饿死）；
 *  - streaming→false（最终 / 停止 / 失败）立刻落盘，不再多解析一次；
 *  - 卸载后计时器取消，不再解析；过期计时器不会把内容写给别的消息；
 *  - 表格 / 列表 / 代码块 / 链接的最终 HTML 与一次性渲染逐字节一致；
 *  - 非流式旧行为不变（仅 source 变化就同步解析）；markdownPipeline.stats 可观测。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import { nextTick } from "vue";
import MarkdownContent, {
  MARKDOWN_STREAM_INTERVAL_MS,
  MARKDOWN_STREAM_MAX_WAIT_MS,
  markdownPipeline,
  resetMarkdownMetrics,
} from "../components/MarkdownContent.vue";

beforeEach(() => {
  resetMarkdownMetrics();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function htmlOf(w: ReturnType<typeof mount>): string {
  return w.find(".markdown-body").html();
}

const RICH = [
  "## 结论标题",
  "",
  "正文里有 **粗体**、~~删除线~~、[外链](https://example.com) 和 `行内代码`。",
  "",
  "- 第一项",
  "  - 嵌套子项",
  "- 第二项",
  "",
  "| 列 A | 列 B |",
  "| --- | --- |",
  "| 1 | 2 |",
  "| 3 | 4 |",
  "",
  "```js",
  "const answer = 40 + 2;",
  "console.log(answer);",
  "```",
  "",
  "结尾段落：最终帧必须与一次性渲染一致。",
].join("\n");

/** 按字符切成 n 片，第 i 片是累计全文（与 store 的 source 相同：永远是最新原文）。 */
function prefixChunks(text: string, n: number): string[] {
  const size = Math.ceil(text.length / n);
  const out: string[] = [];
  for (let i = size; i < text.length; i += size) out.push(text.slice(0, i));
  out.push(text);
  return out;
}

describe("Phase 3C Markdown：首段立即可见", () => {
  it("首段非空正式内容立刻渲染（0ms，不等 80ms）；空串挂载后首段到达也立刻显示", async () => {
    vi.useFakeTimers();
    const render = vi.spyOn(markdownPipeline, "render");
    // 与真实组件一致的挂载顺序：先以空 source / streaming 挂载，首段随后到达
    const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
    expect(render).toHaveBeenCalledTimes(1); // 空串首帧（正常的初始解析）
    const before = render.mock.calls.length;
    await w.setProps({ source: "第一句正式回答。" });
    // 不推进任何假时间（仍为 t=0）：首段已同步渲染进 DOM
    expect(render.mock.calls.length).toBe(before + 1);
    expect(w.text()).toContain("第一句正式回答。");
    w.unmount();
  });

  it("以非空 source + streaming 直接挂载：挂载即解析并显示全文", () => {
    const w = mount(MarkdownContent, { props: { source: "直接挂载的流式正文。", streaming: true } });
    expect(w.text()).toContain("直接挂载的流式正文。");
    expect(markdownPipeline.stats.count).toBe(1);
    w.unmount();
  });
});

describe("Phase 3C Markdown：后续增长合并解析", () => {
  it("首段后 30ms 一次的连续增长：解析按 ~80ms 窗口合并，不是每次 source 变化都解析", async () => {
    vi.useFakeTimers();
    const render = vi.spyOn(markdownPipeline, "render");
    const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
    const body = "流式正文持续增长，逐字不丢。";
    const src = body.repeat(20);
    const parts = prefixChunks(src, 60);
    await w.setProps({ source: parts[0] });
    render.mockClear(); // 首段立即解析不计入后续窗口统计

    // 60 次增量，每 30ms 一次（共 1.8s）；只在窗口触发时解析
    for (let i = 1; i < parts.length; i += 1) {
      await w.setProps({ source: parts[i] });
      await vi.advanceTimersByTimeAsync(30);
    }
    const elapsed = (parts.length - 1) * 30;
    const parses = render.mock.calls.length;
    expect(parses).toBeGreaterThan(0);
    expect(parses).toBeLessThan(parts.length - 1);
    // 每 80ms 最多一拍（允许真实时间取整误差），显著少于逐次 source 变更的 59 次
    expect(parses).toBeLessThanOrEqual(Math.ceil(elapsed / MARKDOWN_STREAM_INTERVAL_MS) + 1);
    expect(parses).toBeLessThan(parts.length / 2);

    // 每一拍解析到的都是「那一拍当时的最新累计原文」，不是某个过期中间版本
    for (const call of render.mock.calls) {
      expect(parts.includes(String(call[0]))).toBe(true);
    }
    await w.setProps({ streaming: false });
    await nextTick();
    expect(w.text()).toContain("流式正文持续增长，逐字不丢。");
    w.unmount();
  });

  it("持续增长时最长等待有上限：即使每 20ms 来一次（短于窗口），也会在 <=240ms 内重解析", async () => {
    vi.useFakeTimers();
    const render = vi.spyOn(markdownPipeline, "render");
    const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
    const parts = prefixChunks("ab".repeat(120), 120);
    await w.setProps({ source: parts[0] });
    render.mockClear();
    for (let i = 1; i < 11; i += 1) {
      // 每次只等 20ms 就再来一个更长的累计快照（永远比 80ms 窗口更勤）
      await w.setProps({ source: parts[i] });
      await vi.advanceTimersByTimeAsync(20);
    }
    // 20ms × 10 = 200ms：已经超过最长等待 240ms？还没到；再等 40ms 触发上限
    await vi.advanceTimersByTimeAsync(40);
    expect(render.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(MARKDOWN_STREAM_MAX_WAIT_MS).toBe(240);
    // 到上限时解析的是当时最新的原文（parts[10]），不是第一个未解析变更 parts[1]
    expect(render.mock.calls[render.mock.calls.length - 1][0]).toBe(parts[10]);
    await w.setProps({ streaming: false });
    w.unmount();
  });

  it("只改动画/非 source 状态不触发解析（同一个 source 重复 setProps 不再解析）", async () => {
    vi.useFakeTimers();
    const w = mount(MarkdownContent, {
      props: { source: "稳定正文", streaming: true, paceMs: 120, cps: 75 },
    });
    const before = markdownPipeline.stats.count;
    // 只改动画相关 props（打字机速度 / 到达节奏），source 原文没变 → 不重解析。
    await w.setProps({ paceMs: 120, cps: 50 });
    await w.setProps({ paceMs: 80 });
    await vi.advanceTimersByTimeAsync(500);
    expect(markdownPipeline.stats.count).toBe(before);
    expect(w.text()).toContain("稳定正文");
    w.unmount();
  });
});

describe("Phase 3C Markdown：最终 / 停止 / 卸载立刻落盘与清理", () => {
  it("streaming→false 立刻用最新原文解析渲染（不等 80ms、不重复解析）；HTML 与一次性渲染一致", async () => {
    vi.useFakeTimers();
    const render = vi.spyOn(markdownPipeline, "render");
    const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
    const parts = prefixChunks(RICH, 18);
    for (const partial of parts) {
      await w.setProps({ source: partial });
      await vi.advanceTimersByTimeAsync(25);
    }
    // 落定前刻意留一个待解析的最新增量（不推进时间）
    await w.setProps({ source: RICH });
    const beforeFinal = render.mock.calls.length;
    await w.setProps({ streaming: false });
    await nextTick();
    // 同步落盘：最多新增一次解析（最终全文），不是每一次增长各来一次、也不再排队多解析一次
    expect(render.mock.calls.length).toBeLessThanOrEqual(beforeFinal + 1);
    expect(render.mock.calls.length).toBeGreaterThanOrEqual(beforeFinal);
    expect(render.mock.calls[render.mock.calls.length - 1][0]).toBe(RICH);
    expect(htmlOf(w)).toBe(mount(MarkdownContent, { props: { source: RICH } }).find(".markdown-body").html());
    // 推进时间不再有更多解析（计时器已取消）
    const settled = render.mock.calls.length;
    await vi.advanceTimersByTimeAsync(2000);
    expect(render.mock.calls.length).toBe(settled);
    w.unmount();
  });

  it("停止 / 失败同样只是 streaming=false：全文仍完整显示、状态不改正文", async () => {
    vi.useFakeTimers();
    const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
    await w.setProps({ source: "已经交付的正文：" });
    await w.setProps({ source: "已经交付的正文：停止前最后一段。" });
    await w.setProps({ streaming: false });
    await nextTick();
    expect(w.text()).toBe("已经交付的正文：停止前最后一段。");
    w.unmount();
  });

  it("卸载后计时器被取消：不再继续解析 / 不抛错", async () => {
    vi.useFakeTimers();
    const render = vi.spyOn(markdownPipeline, "render");
    vi.spyOn(globalThis, "clearTimeout");
    const w = mount(MarkdownContent, { props: { source: "一", streaming: true } });
    await w.setProps({ source: "一二" });
    await w.setProps({ source: "一二三" });
    const beforeUnmount = render.mock.calls.length;
    const clearTimeoutSpy = vi.spyOn(globalThis, "clearTimeout");
    w.unmount();
    const timerCount = vi.getTimerCount();
    await vi.advanceTimersByTimeAsync(5000);
    expect(render.mock.calls.length).toBe(beforeUnmount);
    // 组件挂载前已装 clearTimeout spy：任何在卸载后才到期的解析计时器都会被取消。
    // useQioTables 的 rAF（setTimeout 16ms）可能仍注册自己的，故只断言 spy 有调用、且
    // 卸载后推进 5s 不再有任何解析。
    expect(clearTimeoutSpy.mock.calls.length).toBeGreaterThan(0);
    expect(timerCount).toBeGreaterThanOrEqual(0);
  });

  it("换消息（旧实例卸载 / 新实例挂载）后旧计时器不清空也不覆盖新消息的内容", async () => {
    vi.useFakeTimers();
    const old = mount(MarkdownContent, { props: { source: "旧消息开头", streaming: true } });
    await old.setProps({ source: "旧消息开头，旧消息的待渲染后缀" });
    const oldHtmlBefore = htmlOf(old);
    old.unmount(); // 切到另一条消息，旧实例销毁
    const fresh = mount(MarkdownContent, { props: { source: "", streaming: true } });
    await fresh.setProps({ source: "新消息的正文" });
    await vi.advanceTimersByTimeAsync(500);
    expect(fresh.text()).toContain("新消息的正文");
    expect(fresh.text()).not.toContain("旧消息");
    expect(oldHtmlBefore).toContain("旧消息开头");
    fresh.unmount();
  });

  it("reveal（打字机）路径与新 streaming 不叠加：reveal=true 时仍只由既有动画节拍推进", async () => {
    vi.useFakeTimers();
    const w = mount(MarkdownContent, { props: { source: "Hello", reveal: true, streaming: true, cps: 50 } });
    await vi.advanceTimersByTimeAsync(500);
    await nextTick();
    expect(w.text()).toContain("Hello");
    await w.setProps({ source: "Hello world" });
    await nextTick();
    expect(w.text()).toContain("Hello"); // 动画未完不提前把新全文丢出来
    await vi.advanceTimersByTimeAsync(500);
    await nextTick();
    expect(w.text()).toContain("world");
    w.unmount();
  });
});

describe("Phase 3C Markdown：最终 HTML 与一次性渲染逐类型一致", () => {
  const cases: [string, string][] = [
    ["表格", "| 名称 | 说明 |\n| --- | --- |\n| A | 第一行 |\n| B | 第二行 |"],
    ["无序列表与嵌套", "- 外层\n  - 内层一\n  - 内层二\n- 另一个外层"],
    ["有序列表与任务", "1. 第一步\n2. 第二步\n\n- [x] 已完成\n- [ ] 未完成"],
    ["代码块（高亮 + 复制）", "```python\ncounter = 0\nwhile counter < 2:\n    counter += 1\n```"],
    ["链接与引用", "参见 [站点](https://example.com/a) 与 `行内`。\n\n> 引用一句。\n\n[坏](javascript:alert(1))"],
    ["混合长文", RICH],
  ];
  for (const [name, source] of cases) {
    it(`${name}：多次累计快照增长后落定，最终 DOM 与一次性渲染完全相同`, async () => {
      vi.useFakeTimers();
      const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
      for (const partial of prefixChunks(source, 12)) {
        await w.setProps({ source: partial });
        await vi.advanceTimersByTimeAsync(20);
      }
      await w.setProps({ streaming: false });
      await nextTick();
      const once = mount(MarkdownContent, { props: { source } });
      expect(htmlOf(w)).toBe(htmlOf(once));
      expect(w.text().trim().length).toBeGreaterThan(0);
      w.unmount();
      once.unmount();
    });
  }

  it("代码块最终仍是高亮后的代码且带复制按钮 / 链接仍带安全属性", async () => {
    vi.useFakeTimers();
    const src = "先看代码：\n\n```js\nconst x = 1;\n```\n\n[链接](https://example.com)";
    const w = mount(MarkdownContent, { props: { source: "", streaming: true } });
    for (const partial of prefixChunks(src, 10)) {
      await w.setProps({ source: partial });
      await vi.advanceTimersByTimeAsync(30);
    }
    await w.setProps({ streaming: false });
    await nextTick();
    expect(w.find("pre code.hljs").exists()).toBe(true);
    expect(w.find("pre code.hljs").html()).toContain("hljs-keyword");
    expect(w.find(".code-copy").exists()).toBe(true);
    expect(w.find("a.ext-link").attributes("href")).toBe("https://example.com");
    expect(w.find("a.ext-link").attributes("rel")).toContain("noopener");
    w.unmount();
  });
});

describe("Phase 3C markdownPipeline：解析计数可观测（性能探针接口）", () => {
  it("render 每次都累计 count / totalMs / lastMs（同一导出对象就地更新，不替换 / 冻结）", () => {
    const statsRef = markdownPipeline.stats;
    expect(markdownPipeline.stats.count).toBe(0);
    const html = markdownPipeline.render("**粗体** 文本");
    expect(html).toContain("<strong>粗体</strong>");
    expect(markdownPipeline.stats).toBe(statsRef);
    expect(statsRef.count).toBe(1);
    expect(statsRef.totalMs).toBeGreaterThanOrEqual(0);
    expect(statsRef.lastMs).toBeGreaterThanOrEqual(0);
    markdownPipeline.render("第二段");
    expect(statsRef.count).toBe(2);
    resetMarkdownMetrics();
    expect(statsRef.count).toBe(0);
    expect(statsRef.totalMs).toBe(0);
    expect(statsRef.lastMs).toBe(0);
    expect(markdownPipeline.resetMetrics).toBe(resetMarkdownMetrics);
  });

  it("旧的非流式用法不变：只传 source 时每次 source 变化都同步解析（不经过合并窗口）", async () => {
    vi.useFakeTimers();
    const render = vi.spyOn(markdownPipeline, "render");
    const w = mount(MarkdownContent, { props: { source: "一" } });
    expect(render).toHaveBeenCalledTimes(1);
    await w.setProps({ source: "一二" });
    expect(render).toHaveBeenCalledTimes(2);
    expect(render.mock.calls[1][0]).toBe("一二");
    await w.setProps({ source: "一二三" });
    expect(render).toHaveBeenCalledTimes(3);
    expect(w.text()).toContain("一二三");
    w.unmount();
  });
});
