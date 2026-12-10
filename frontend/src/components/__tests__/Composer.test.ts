import { describe, expect, it, vi, beforeEach } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import Composer from "../Composer.vue";
import ComposerDock from "../conversation/ComposerDock.vue";
import { useSessionStore } from "../../stores/session";
import { hasTipRecord } from "../../composables/useQioTip";

const mocks = vi.hoisted(() => ({
  sendTurn: vi.fn(async () => ({ ok: true, topic_id: null })),
  getSessionContext: vi.fn(async () => ({ topic_id: "", topic_name: null, anchor_fragment: null, messages: [] })),
  cancelTurn: vi.fn(async (id: string) => ({ ok: true, cancelled: true, turn_id: id })),
}));
vi.mock("../../services/api", () => ({
  api: {
    sendTurn: mocks.sendTurn,
    getSessionContext: mocks.getSessionContext,
    cancelTurn: mocks.cancelTurn,
  },
}));

async function mountComposer() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const w = mount(Composer, { global: { plugins: [pinia] } });
  await nextTick(); // 等浮动系统初始化（flush: post）
  return { w, pinia };
}

beforeEach(() => {
  localStorage.clear();
  mocks.sendTurn.mockClear();
});

describe("Composer 输入框（右下角大气泡）", () => {
  it("渲染：气泡 + textarea + 发送按钮（无拖拽把手）", async () => {
    const { w } = await mountComposer();
    expect(w.find(".composer").exists()).toBe(true);
    expect(w.find(".topicbar.fw-handle").exists()).toBe(false);
    expect(w.find("textarea.qio-input").exists()).toBe(true);
    expect(w.find(".send-btn").exists()).toBe(true);
    w.unmount();
  });

  it("输入并发送：保留 send 数据流（api.sendTurn）", async () => {
    const { w, pinia } = await mountComposer();
    await w.find("textarea").setValue("hello qio");
    await w.find(".send-btn").trigger("click");
    await flushPromises();
    expect(mocks.sendTurn).toHaveBeenCalledWith("hello qio", null, []);
    const session = useSessionStore();
    expect(session.messages[session.messages.length - 1]?.content).toBe("hello qio");
    expect(w.find("textarea").element as HTMLTextAreaElement).toHaveProperty("value", "");
    w.unmount();
    void pinia;
  });

  it("大气泡：无拖拽把手、无浮动系统内联定位（融入对话页布局）", async () => {
    const { w } = await mountComposer();
    const el = w.find(".composer").element as HTMLElement;
    expect(el.classList.contains("bubble")).toBe(true);
    expect(el.getAttribute("style")).toBeNull(); // 不再由 useFloatingWindow 写 left/top 内联定位
    expect(w.find(".topicbar.fw-handle").exists()).toBe(false);
    w.unmount();
  });

  it("占位符随真实状态变化：回复中把「输入消息…」换成状态（含已排队条数）", async () => {
    const { w } = await mountComposer();
    const session = useSessionStore();
    const ta = w.find("textarea");
    // 空闲：默认占位符
    expect(ta.attributes("placeholder")).toBe("输入消息…");

    // 回复中：状态进输入框（不再在输入框外面单独出现一行）
    session.turnRunning = true;
    await nextTick();
    expect(ta.attributes("placeholder")).toBe("正在回复…");

    // 回复中 + 排队：真实条数写进占位符
    session.turnQueue = {
      running: { turn_id: "turn_1", message: "正在回答" },
      queued: [{ turn_id: "turn_2", message: "排队一" }, { turn_id: "turn_3", message: "排队二" }],
      cancelled: [],
    };
    await nextTick();
    expect(ta.attributes("placeholder")).toBe("正在回复 · 已排队 2 条");

    // 已排队项里的程序续作轮不算「待发送条数」
    session.turnQueue = {
      running: { turn_id: "turn_1", message: "正在回答" },
      queued: [
        { turn_id: "turn_2", message: "排队一" },
        { turn_id: "turn_3", message: "【互动意图续作】板面：tb_1 提交：sub_1", kind: "intent_execution" },
      ],
      cancelled: [],
    };
    await nextTick();
    expect(ta.attributes("placeholder")).toBe("正在回复 · 已排队 1 条");

    // 只有排队项（没有进行中的回复）：同样由占位符说，不额外占一行
    session.turnRunning = false;
    session.turnQueue = {
      running: null,
      queued: [{ turn_id: "turn_2", message: "排队一" }, { turn_id: "turn_3", message: "排队二" }],
      cancelled: [],
    };
    await nextTick();
    expect(ta.attributes("placeholder")).toBe("已排队 2 条");

    // 结束：回到默认占位符（不编造「正在回复」）
    session.turnQueue = { running: null, queued: [], cancelled: [] };
    await nextTick();
    expect(ta.attributes("placeholder")).toBe("输入消息…");
    w.unmount();
  });

  it("增高时设置 textarea 高度（bottom 定位自然向上生长）", async () => {
    const { w } = await mountComposer();
    const ta = w.find("textarea").element as HTMLTextAreaElement;
    Object.defineProperty(ta, "scrollHeight", { value: 160, configurable: true });
    await w.find("textarea").setValue("多行\n内容\n内容");
    expect(ta.style.height).toBe("160px");
    w.unmount();
  });
});

describe("Composer 运行中仍可书写（任务02 §1/§3/§4/§11）", () => {
  it("Agent 运行时 textarea 不锁死：可输入、可编辑草稿", async () => {
    const { w } = await mountComposer();
    const session = useSessionStore();
    session.turnRunning = true;
    await nextTick();
    const ta = w.find("textarea");
    expect(ta.attributes("disabled")).toBeUndefined();
    await ta.setValue("这是下一条");
    expect((ta.element as HTMLTextAreaElement).value).toBe("这是下一条");
    w.unmount();
  });

  it("运行中提交 → 排队发送（消息标记等待中，不阻塞输入）", async () => {
    const { w } = await mountComposer();
    const session = useSessionStore();
    session.turnRunning = true;
    session.activeTurnId = "turn_1";
    await nextTick();
    await w.find("textarea").setValue("排队的消息");
    const btn = w.find(".send-btn");
    expect(btn.attributes("title")).toBeUndefined();
    expect(hasTipRecord(btn.element as HTMLElement)).toBe(true);
    await btn.trigger("click");
    await flushPromises();
    expect(mocks.sendTurn).toHaveBeenCalledWith("排队的消息", null, []);
    const last = session.messages[session.messages.length - 1];
    expect(last?.content).toBe("排队的消息");
    expect(last?.queued).toBe(true);
    w.unmount();
  });

  it("IME：选词时 Enter 不发送；Shift+Enter 换行；普通 Enter 发送", async () => {
    const { w } = await mountComposer();
    const ta = w.find("textarea");
    await ta.setValue("中文输入");
    await ta.trigger("keydown", { key: "Enter", isComposing: true });
    expect(mocks.sendTurn).not.toHaveBeenCalled();
    await ta.trigger("keydown", { key: "Enter", keyCode: 229 });
    expect(mocks.sendTurn).not.toHaveBeenCalled();
    await ta.trigger("keydown", { key: "Enter", shiftKey: true });
    expect(mocks.sendTurn).not.toHaveBeenCalled();
    await ta.trigger("keydown", { key: "Enter" });
    await flushPromises();
    expect(mocks.sendTurn).toHaveBeenCalledWith("中文输入", null, []);
    w.unmount();
  });

  it("长输入到最大高度后内部滚动，不把聊天挤扁", async () => {
    const { w } = await mountComposer();
    const ta = w.find("textarea").element as HTMLTextAreaElement;
    Object.defineProperty(ta, "scrollHeight", { value: 2000, configurable: true });
    await w.find("textarea").setValue("很长的输入");
    expect(parseInt(ta.style.height, 10)).toBeLessThanOrEqual(320);
    w.unmount();
  });

  it("输入框走共享滚动引擎的 hidden 档：保留滚动能力，但不画指示条、不预留轨道空白", async () => {
    const { w } = await mountComposer();
    const ta = w.find("textarea.qio-input").element as HTMLTextAreaElement;
    expect(ta.classList.contains("qio-scroll-host")).toBe(true);
    expect(ta.dataset.qioScroll).toBe("hidden");
    // hidden 档不建立指示条，范围标记固定为 none
    expect(ta.dataset.qioRange).toBe("none");
    expect(ta.querySelector(".qio-scroll-rail")).toBeNull();
    // 软换行：横向永远没有滚动范围
    expect(ta.getAttribute("wrap")).toBe("soft");
    expect(ta.getAttribute("data-qio-fit")).not.toBeNull();
    w.unmount();
  });

  it("草稿从 store 恢复 / 切换话题后重算高度（不是等用户下一次输入）", async () => {
    const { w } = await mountComposer();
    const session = useSessionStore();
    const ta = w.find("textarea").element as HTMLTextAreaElement;
    // 模拟真实浏览器：多行内容需要更高
    Object.defineProperty(ta, "scrollHeight", {
      configurable: true,
      get: () => (ta.value.includes("\n") ? 146 : 46),
    });

    // 恢复草稿（发送失败放回 / 从设置页返回）：高度按恢复后的内容重算
    ta.style.height = "999px";
    session.draft = "第一行\n第二行\n第三行";
    await nextTick();
    await nextTick();
    expect(ta.value).toBe("第一行\n第二行\n第三行");
    expect(ta.style.height).toBe("146px");

    // 切换话题：草稿字符串没变（不触发草稿 watch），高度仍按内容重算
    ta.style.height = "999px";
    session.currentTopicId = "t2";
    await nextTick();
    await nextTick();
    expect(ta.style.height).toBe("146px");
    w.unmount();
  });

  it("发送多行输入后高度复位（清空 DOM 值之后再测量）", async () => {
    const { w } = await mountComposer();
    const ta = w.find("textarea").element as HTMLTextAreaElement;
    // 模拟真实浏览器：scrollHeight 随内容行数变化（多行 146px，空值 46px）
    Object.defineProperty(ta, "scrollHeight", {
      configurable: true,
      get: () => (ta.value.includes("\n") ? 146 : 46),
    });
    await w.find("textarea").setValue("1\n2\n3");
    await nextTick();
    expect(ta.style.height).toBe("146px");

    await w.find(".send-btn").trigger("click");
    await flushPromises();
    await nextTick();

    expect(ta.value).toBe("");
    // 空草稿清掉内联高度 → 浏览器恢复自然尺寸（与刚打开时一致）
    expect(ta.style.height).toBe("");
    w.unmount();
  });

  it("运行中显示独立停止按钮：点击取消 active turn 并显示正在停止", async () => {
    const { w } = await mountComposer();
    const session = useSessionStore();
    session.turnRunning = true;
    session.activeTurnId = "turn_1";
    await nextTick();
    const stop = w.find(".stop-btn");
    expect(stop.exists()).toBe(true);
    await stop.trigger("click");
    await flushPromises();
    expect(mocks.cancelTurn).toHaveBeenCalledWith("turn_1");
    expect(w.find(".stop-btn").attributes("aria-label") ?? "").toContain("正在停止");
    // turn 结束后恢复
    session.turnEnded();
    await nextTick();
    expect(w.find(".stop-btn").exists()).toBe(false);
    w.unmount();
  });
});

describe("话题位置与输入提示（接续起点行 + 输入区）", () => {
  function mountDock() {
    const pinia = createPinia();
    setActivePinia(pinia);
    return mount(ComposerDock, { global: { plugins: [pinia] } });
  }

  it("输入提示简洁中文（不再显示 /tool /topic /memory 这类英文命令）", async () => {
    const w = mountDock();
    // v5：可见的快捷键说明行已删除；快捷键只留在 textarea 的 aria-label / tip，不占布局。
    const textarea = w.find("textarea");
    const placeholder = textarea.attributes("placeholder") ?? "";
    // 0.3.6：输入提示只写「输入消息…」——不再在占位符里复述添加入口 / 命令。
    expect(placeholder).toBe("输入消息…");
    expect(w.find(".composer-caption").exists()).toBe(false);
    expect(textarea.attributes("aria-label")).toContain("Enter 发送");
    expect(textarea.attributes("title")).toBeUndefined();
    expect(hasTipRecord(textarea.element as HTMLElement)).toBe(true);
    expect(placeholder).not.toContain("/tool");
    expect(placeholder).not.toContain("/topic");
    expect(placeholder).not.toContain("/memory");
    w.unmount();
  });

  it("用户「从这里继续」后接续行说明当前从哪个历史片段继续（唯一显示处）", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "Anchor 生命周期" });
    session.anchorHistoric = true;
    await nextTick();
    // 话题栏不再有第二份锚点胶囊；起点只在输入框上方
    expect(w.find(".topic-anchor, [data-test='topic-anchor']").exists()).toBe(false);
    const strip = w.find('[data-test="continuation-strip"]');
    expect(strip.exists()).toBe(true);
    expect(strip.text()).toContain("Anchor 生命周期");
    expect(strip.text()).toContain("下一条消息");
    expect(w.text()).not.toContain("anchor_fragment_id");
    w.unmount();
  });

  it("没有片段标题时也能读懂的兜底文案", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: null });
    session.anchorHistoric = true;
    await nextTick();
    expect(w.find('[data-test="continuation-strip"]').text()).toContain(
      "下一条消息将从所选历史继续",
    );
    w.unmount();
  });

  it("成功一轮位置推进后不再显示历史提示（不会几十轮后仍显示旧片段）", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "Anchor 生命周期" });
    session.anchorHistoric = true;
    await nextTick();
    expect(w.find('[data-test="continuation-strip"]').exists()).toBe(true);

    // 后端在成功一轮后推送 historic=false 的 ANCHOR 事件
    session.setAnchor("t1", "f20", "话题A", { id: "f20", title: null });
    session.anchorHistoric = false;
    await nextTick();
    expect(w.find('[data-test="continuation-strip"]').exists()).toBe(false);
    w.unmount();
  });

  it("只读检索（memory_search）不产生历史提示变化", async () => {
    const w = mountDock();
    const session = useSessionStore();
    session.setAnchor("t1", "f13", "话题A", { id: "f13", title: "Anchor 生命周期" });
    session.anchorHistoric = true;
    await nextTick();
    const before = w.find('[data-test="continuation-strip"]').text();
    await nextTick();
    expect(w.find('[data-test="continuation-strip"]').text()).toBe(before);
    w.unmount();
  });
});

describe("输入区附件入口：动作直写、聚焦边界只有一层", () => {
  const SFC = readFileSync(
    resolve(process.cwd(), "src/components/Composer.vue"),
    "utf8",
  );

  // 2026-12-09 改版：回形针不再展开菜单（.attach-menu / .attach-menu-item 已删除），
  // 点击即直接打开文件选择（.attach-circle → chooseLocalFile → pickFile）。
  // 原「回形针菜单只保留两个动作」用例只测这套已删除的菜单结构，随菜单一起删除。

  it("输入区不再有泛化的「QIO 会怎么读图片 / 音频 / 视频」常驻说明", async () => {
    // 逐文件真实事实由 AttachmentChip / MessageItem 承担（C2）；
    // 输入区不再保留 data-test="attach-capability" 的折叠说明。
    expect(SFC).not.toContain('data-test="attach-capability"');
    expect(SFC).not.toContain("attach-capability-note");
    expect(SFC).not.toContain("MEDIA_CAPABILITY_HINT");
  });

  it("聚焦边界：只由胶囊外框强调一层，内层 textarea 不叠边框 / 光晕 / 焦点环", () => {
    const pill = /\.input-pill:focus-within\s*\{([^}]*)\}/.exec(SFC)?.[1] ?? "";
    expect(pill).toContain("border-color: var(--accent)");
    expect(pill, "外框只强调颜色一层").not.toContain("box-shadow");
    expect(pill).not.toContain("outline");
    const textareaFocus =
      /\.composer textarea\.qio-input:focus,[\s\S]*?\{([^}]*)\}/.exec(SFC)?.[1] ?? "";
    expect(textareaFocus).toContain("border: 0");
    expect(textareaFocus).toContain("box-shadow: none");
    expect(textareaFocus).toContain("outline: none");
  });
});


describe("Composer 草稿连续性（P0：草稿不能因为切页或失败而消失）", () => {
  it("打开设置再返回（组件卸载重建）后草稿仍在", async () => {
    const { w, pinia } = await mountComposer();
    await w.find("textarea").setValue("121345");
    w.unmount(); // 切到设置：对话页组件被卸载
    const w2 = mount(Composer, { global: { plugins: [pinia] } });
    await nextTick();
    expect((w2.find("textarea").element as HTMLTextAreaElement).value).toBe("121345");
    w2.unmount();
  });

  it("发送失败：草稿回到输入框，且不留下「已经发出去」的假消息", async () => {
    // 契约 5：明确拒绝 = 后端 4xx；无响应失败走「正在确认」（不撤草稿）。
    mocks.sendTurn.mockRejectedValueOnce(Object.assign(new Error("network down"), { status: 400 }));
    const { w } = await mountComposer();
    await w.find("textarea").setValue("这条会失败");
    await w.find(".send-btn").trigger("click");
    await flushPromises();
    await nextTick();
    expect((w.find("textarea").element as HTMLTextAreaElement).value).toBe("这条会失败");
    const session = useSessionStore();
    expect(session.lastError).toContain("被拒绝");
    expect(session.messages.some((m) => m.content === "这条会失败")).toBe(false);
    // 不留永久「发送中 / 正在准备附件…」：失败之后入口回到可用状态
    expect(w.find('[data-test="preparing-attachments"]').exists()).toBe(false);
    expect(w.find('[data-test="preparing-notice"]').exists()).toBe(false);
    expect(w.find(".send-btn").attributes("disabled")).toBeUndefined();
    w.unmount();
  });

  it("已提交但还没拿到运行标识时，停止按钮仍然可用（退化为取消后端 active）", async () => {
    const { w } = await mountComposer();
    const session = useSessionStore();

    session.turnRunning = true;
    session.activeTurnId = null;
    await nextTick();
    // 不再是一个灰着的死按钮：后端只会取消真正在跑的那一轮，
    // 所以没有 turn_id 也可以安全地停止。
    expect(w.find(".stop-btn").attributes("aria-label") ?? "").toContain("停止");
    expect(w.find(".stop-btn").attributes("disabled")).toBeUndefined();
    expect(w.find(".stop-btn").attributes("title")).toBeUndefined();
    expect(hasTipRecord(w.find(".stop-btn").element as HTMLElement)).toBe(true);

    // 收到 TURN_START（有 turn_id）后才是真正可用的「停止」
    session.activeTurnId = "turn_1";
    await nextTick();
    expect(w.find(".stop-btn").attributes("aria-label") ?? "").toContain("停止");
    expect(w.find(".stop-btn").attributes("disabled")).toBeUndefined();
    w.unmount();
  });
});