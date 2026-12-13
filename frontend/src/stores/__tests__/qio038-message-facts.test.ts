/**
 * QIO 0.38 · 消息事实实时同步（契约：引用实时更新 / 媒体读取回执）
 *
 * 缺口（基线 6c8da6ca）：卡片引用与媒体读取事实只在**读历史页**时随
 * `message.cardRefs` / `message.media_facts` 回来；本轮发生的事实没有事件，
 * 界面要刷新才出现（引用入口不出现、附件一直显示「这一轮没有媒体读取事实」）。
 *
 * 这里锁死共享合并层（stores/session.ts::applyMessageFacts）的五条承诺：
 * 1. 事件类型进入 EVENT_TYPES（否则 EventSource 根本收不到）；
 * 2. 按 refId 幂等合并：同一事件重放不产生重复标记；
 * 3. 乐观消息的本地 id 与库 id 不同时，按 turn_id 落到该轮的用户消息上；
 * 4. 消息还没载入时暂存，`_historyMessage` 建条目时合并（不丢事实、不造假消息）；
 * 5. 本机已移除的引用（R29 事实）仍然优先：重放事件不得把它加回来。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";

vi.mock("../../services/recoveryApi", () => ({
  fetchRecoveryRecords: vi.fn(async () => ({ records: [] })),
  continueRecovery: vi.fn(),
  repairOrphan: vi.fn(),
  ignoreRecovery: vi.fn(),
  requeueDerived: vi.fn(),
  confirmStopped: vi.fn(),
  isRecoveryConflict: (e: unknown) => (e as { status?: number })?.status === 409,
}));

vi.mock("../../services/api", () => ({
  ApiError: class ApiError extends Error {
    constructor(
      readonly status: number,
      readonly path: string,
      detail: string,
    ) {
      super(detail);
    }
  },
  api: {
    getSessionContext: vi.fn(async () => ({ topic_id: "", messages: [] })),
    getRuntimeState: vi.fn(async () => ({
      instance_id: "i",
      revision: 1,
      turn_queue: { instance_id: "i", revision: 1, running: null, queued: [], cancelled: [] },
      approvals: [],
      tasks: [],
    })),
    getDevTasks: vi.fn(async () => ({ tasks: [] })),
    listDevAuthorizations: vi.fn(async () => ({ authorizations: [] })),
  },
}));

import { useSessionStore } from "../session";
import { EVENT_TYPES } from "../../services/events";

function ref(refId: string, cardId: string, version: number, title: string) {
  return { refId, archiveId: "ar_" + refId, cardId, version, title, kind: "text", availability: "readable" };
}

describe("QIO 0.38 消息事实实时同步", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  it("事件类型进入 EVENT_TYPES（否则前端收不到）", () => {
    expect(EVENT_TYPES).toContain("MESSAGE_FACTS_CHANGED");
  });

  it("按 refId 幂等合并：重复事件不新增重复引用", () => {
    const store = useSessionStore();
    store.pushMessage({ role: "user", content: "引用这两张卡", contentType: "text", id: "m_1", turnId: "t_1" });
    const payload = {
      message_id: "m_1",
      turn_id: "t_1",
      card_refs: [ref("ref_a", "card_a", 1, "第一张"), ref("ref_b", "card_b", 2, "第二张")],
    };
    expect(store.applyMessageFacts(payload)).toBe(true);
    expect(store.applyMessageFacts(payload)).toBe(true);
    const message = store.messages.find((m) => m.id === "m_1");
    expect(message?.cardRefs?.map((item) => item.refId)).toEqual(["ref_a", "ref_b"]);
    // 后到的服务端摘要覆盖同 refId 的旧摘要，不新增第二条
    store.applyMessageFacts({
      message_id: "m_1",
      card_refs: [ref("ref_a", "card_a", 3, "第一张（改名）")],
    });
    expect(message?.cardRefs?.map((item) => item.refId)).toEqual(["ref_a", "ref_b"]);
    expect(message?.cardRefs?.[0].version).toBe(3);
    expect(message?.cardRefs?.[0].title).toBe("第一张（改名）");
  });

  it("乐观消息按 turn_id 命中：库 id 与本地 id 不同也能落到正确消息", () => {
    const store = useSessionStore();
    store.pushMessage({ role: "user", content: "发一个视频", contentType: "text", id: "m_local", turnId: "t_9" });
    store.pushMessage({ role: "assistant", content: "好", contentType: "text", id: "m_reply", turnId: "t_9" });
    const applied = store.applyMessageFacts({
      message_id: "db_msg_9",
      turn_id: "t_9",
      media_facts: [
        { id: "att_video", source: "video_sampled", read: true, frames: [{ at: 0 }, { at: 2 }] },
      ],
    });
    expect(applied).toBe(true);
    const user = store.messages.find((m) => m.id === "m_local");
    expect(user?.mediaFacts?.length).toBe(1);
    expect(user?.mediaFacts?.[0].source).toBe("video_sampled");
    // 助手消息不得被当成事实承载者
    expect(store.messages.find((m) => m.id === "m_reply")?.mediaFacts).toBeUndefined();
  });

  it("消息还没载入时暂存：历史落地时合并（不丢事实、不造假消息）", () => {
    const store = useSessionStore();
    const before = store.messages.length;
    const applied = store.applyMessageFacts({
      message_id: "db_msg_11",
      turn_id: "t_11",
      media_facts: [{ id: "att_img", source: "image_delivered", read: true }],
      card_refs: [ref("ref_c", "card_c", 1, "C")],
    });
    expect(applied).toBe(false);
    expect(store.messages.length).toBe(before); // 绝不新建一条假消息
    const built = store._historyMessage({
      id: "db_msg_11",
      role: "user",
      content: "带图片",
      content_type: "text",
      created_at: "2026-12-13T00:00:00Z",
      turn_id: "t_11",
    });
    expect(built.cardRefs?.map((item) => item.refId)).toEqual(["ref_c"]);
    expect(built.mediaFacts?.[0].source).toBe("image_delivered");
    // 取走之后不再重复合并
    const again = store._historyMessage({
      id: "db_msg_11",
      role: "user",
      content: "带图片",
      content_type: "text",
      created_at: "2026-12-13T00:00:00Z",
      turn_id: "t_11",
    });
    expect(again.cardRefs).toBeUndefined();
    expect(again.mediaFacts).toBeUndefined();
  });

  it("本机已移除的引用仍然优先：重放事件不会把它加回来", () => {
    const store = useSessionStore();
    store.pushMessage({ role: "user", content: "x", contentType: "text", id: "m_2", turnId: "t_2" });
    store.applyMessageFacts({
      message_id: "m_2",
      card_refs: [ref("ref_a", "card_a", 1, "A"), ref("ref_b", "card_b", 1, "B")],
    });
    expect(store.dropCardReference("ref_a")).toBe(true);
    store.applyMessageFacts({
      message_id: "m_2",
      card_refs: [ref("ref_a", "card_a", 1, "A"), ref("ref_b", "card_b", 1, "B")],
    });
    const message = store.messages.find((m) => m.id === "m_2");
    expect(message?.cardRefs?.map((item) => item.refId)).toEqual(["ref_b"]);
  });

  it("历史页 media_facts 与事件 media_facts 同一套归一化：没有 source 的行不成事实", () => {
    const store = useSessionStore();
    const built = store._historyMessage({
      id: "m_3",
      role: "user",
      content: "x",
      content_type: "text",
      created_at: "2026-12-13T00:00:00Z",
      turn_id: "t_3",
      media_facts: [
        { id: "att_video", source: "video_sampled", read: true, frames: [{ at: 0 }, { at: 2 }] },
        { id: "att_broken" },
        "not-an-object",
      ],
    });
    expect(built.mediaFacts?.length).toBe(1);
    expect(built.mediaFacts?.[0].id).toBe("att_video");
  });
});
