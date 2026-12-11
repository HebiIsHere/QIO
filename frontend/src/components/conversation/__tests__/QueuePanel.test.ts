/**
 * 入口④「待发送消息」面板（components/conversation/QueuePanel.vue）。
 *
 * 口径（2026-12-10 实测返修）：
 * - 面板只列**还没开始执行**的排队项（排队中 / 本机已提交）；
 *   运行中的回合不在面板里（它的「停止」属于输入区已有能力），已取消也不是待办；
 * - 程序续作 / 板面提交轮只显示固定标签「提交成果 · 程序续作」+ 可读摘要，
 *   绝不显示内部提示原文（不出现任何 tb_ / sub_ / i_ / turn_ / manual_retry / 授权版本）；
 * - 取消请求 ≠ 已经取消：只显示「已提交取消请求（以后端确认为准）」，不宣称已停止；
 * - 本机行没有 turn_id，不能凭它取消。
 */
import { describe, expect, it, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import QueuePanel from "../QueuePanel.vue";
import { useSessionStore } from "../../../stores/session";

const mocks = vi.hoisted(() => ({ cancelTurn: vi.fn(async () => ({ ok: true })) }));
vi.mock("../../../services/api", () => ({ api: { cancelTurn: mocks.cancelTurn } }));

/** 内部提示原文（旧行为会整段显示在面板里；新行为只能出现固定标签 + 可读摘要）。 */
export const INTERNAL_RESUME_TEXT =
  "【互动意图续作】板面：tb_8a19695930c8b4f8 提交：sub_98672100c2c1 意图：i_f2c11481c0a8 来源：manual_retry 尝试：第 7 次 授权版本：i_f2c11481c0a8=v1";

function setup() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const session = useSessionStore();
  const w = mount(QueuePanel, { global: { plugins: [pinia] } });
  return { w, session };
}

beforeEach(() => {
  mocks.cancelTurn.mockReset();
  mocks.cancelTurn.mockResolvedValue({ ok: true });
});

describe("入口④ 待发送面板：只列待发送，不含运行中 / 已取消", () => {
  it("运行中的回合不出现在面板里；排队项仍可取消", async () => {
    const { w, session } = setup();
    session.turnQueue = {
      running: { turn_id: "t1", message: "正在回答的问题" },
      queued: [{ turn_id: "t2", message: "排队的消息" }],
      cancelled: [],
    };
    await nextTick();
    const rows = w.findAll(".row");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("排队的消息");
    // 「停止」属于输入区能力，不在待发送面板里重复出现
    expect(w.find(".row button.stop").exists()).toBe(false);
    expect(rows[0].find("button").text()).toBe("取消排队");
    w.unmount();
  });

  it("队列为空时说明「没有待发送的消息」", async () => {
    const { w, session } = setup();
    session.turnQueue = { running: null, queued: [], cancelled: [] };
    await nextTick();
    expect(w.find(".empty").text()).toContain("没有待发送的消息");
    w.unmount();
  });

  it("已取消的项不再列在待发送面板里；本机未确认的行不能按身份取消", async () => {
    const { w, session } = setup();
    session.turnQueue = {
      running: null,
      queued: [],
      cancelled: [{ turn_id: "t9", message: "已经取消的消息" }],
    };
    session.messages = [
      { id: "local1", content: "本机刚提交、还没有回执的消息", queued: true, turnId: undefined },
    ] as never;
    await nextTick();
    const text = w.text();
    expect(text).not.toContain("已经取消的消息");
    expect(text).toContain("本机已提交");
    expect(text).toContain("不能按身份取消");
    expect(w.findAll(".row button")).toHaveLength(0);
    w.unmount();
  });
});

describe("入口④ 程序消息：固定标签 + 可读摘要（不泄露内部提示）", () => {
  it("排队中的数据源 kind=intent_execution：不显示原文与任何内部编号", async () => {
    const { w, session } = setup();
    session.turnQueue = {
      running: null,
      queued: [{ turn_id: "t7", message: INTERNAL_RESUME_TEXT, kind: "intent_execution" }],
      cancelled: [],
    };
    await nextTick();
    const row = w.find(".row");
    expect(row.exists()).toBe(true);
    expect(row.attributes("data-row-kind")).toBe("intent_execution");
    const text = w.text();
    expect(text).toContain("提交成果 · 程序续作");
    expect(text).toContain("程序生成");
    for (const leak of ["tb_8a19695930c8b4f8", "sub_98672100c2c1", "i_f2c11481c0a8", "turn_", "manual_retry", "授权版本", "【互动意图续作】", "第 7 次"]) {
      expect(text).not.toContain(leak);
    }
    // 程序生成的消息没有用户可做的取消动作
    expect(w.find(".row button").exists()).toBe(false);
    w.unmount();
  });

  it("新后端形状（无 message，只有 kind / label / display）同样不出现原文", async () => {
    const { w, session } = setup();
    session.turnQueue = {
      running: null,
      queued: [
        {
          turn_id: "t6",
          kind: "board_submission",
          label: "互动提交 · 程序发起",
          display: "按本次提交范围处理板面",
        } as never,
      ],
      cancelled: [],
    };
    await nextTick();
    const text = w.text();
    expect(text).toContain("互动提交 · 程序发起");
    expect(text).toContain("按本次提交范围处理板面");
    expect(text).not.toContain("board_submission");
    expect(w.find(".row button").exists()).toBe(false);
    w.unmount();
  });

  it("旧后端没有 kind：按固定前缀识别（普通消息原文照常显示）", async () => {
    const { w, session } = setup();
    session.turnQueue = {
      running: null,
      queued: [
        { turn_id: "t8", message: "【互动板面提交】board_id=tb_1 submission_id=sub_1" },
        { turn_id: "t9", message: "用户自己写的普通消息" },
      ],
      cancelled: [],
    };
    await nextTick();
    const rows = w.findAll(".row");
    const program = rows.find((row) => row.attributes("data-row-kind") === "board_submission");
    expect(program?.text()).toContain("互动提交 · 程序发起");
    expect(rows.find((row) => row.text().includes("用户自己写的普通消息"))).toBeTruthy();
    expect(w.text()).not.toContain("tb_1");
    expect(w.text()).not.toContain("sub_1");
    w.unmount();
  });
});

describe("入口④ 取消语义", () => {
  it("点击取消后显示等待确认，期间禁止重复提交", async () => {
    const { w, session } = setup();
    let release: (v: { ok: boolean }) => void = () => {};
    mocks.cancelTurn.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    session.turnQueue = {
      running: { turn_id: "t1", message: "正在回答的问题" },
      queued: [{ turn_id: "t2", message: "排队的消息" }],
      cancelled: [],
    };
    await nextTick();
    const btn = w.find(".row button");
    await btn.trigger("click");
    await flushPromises();
    const pending = w.find(".row button");
    expect(pending.text()).toBe("正在取消…");
    expect(pending.attributes("disabled")).toBeDefined();
    release({ ok: true });
    await flushPromises();
    // 文案 11：后端没给取消结论时不宣称已取消/已停止，只说请求已提交且没有结论
    const notice = w.find(".notice").text();
    expect(notice).toContain("取消请求已提交");
    expect(notice).not.toContain("已取消");
    expect(notice).not.toContain("已停止");
    w.unmount();
  });

  it("取消失败：错误就地可见，不假装已经取消", async () => {
    const { w, session } = setup();
    mocks.cancelTurn.mockRejectedValueOnce(new Error("500 boom"));
    session.turnQueue = {
      running: null,
      queued: [{ turn_id: "t2", message: "排队的消息" }],
      cancelled: [],
    };
    await nextTick();
    await w.find(".row button").trigger("click");
    await flushPromises();
    const err = w.find(".error");
    expect(err.exists()).toBe(true);
    expect(err.text()).toContain("取消没有成功");
    expect(err.text()).toContain("未改变");
    expect(w.find(".notice").exists()).toBe(false);
    w.unmount();
  });
});
