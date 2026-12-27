/**
 * Phase 3C：前端 SSE 连接显式 opt-in 增量协议（`assistant_stream=v2`），
 * 同时保持 ticket / Last-Event-ID / 去重表 / 重连的既有行为。
 *
 * 观测 EventSource URL 与收到的 AgentEvent（真实 services/events.ts connectEvents）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ASSISTANT_STREAM_PARAM,
  ASSISTANT_STREAM_V2,
  connectEvents,
  eventsStreamQuery,
} from "../services/events";
import { resetBackend } from "../services/backend";

const ipcMock = vi.fn(async (cmd: string) =>
  cmd === "qio_backend_info" ? { port: 8841, token: "tk_test" } : null,
);

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  closed = false;
  onopen: (() => void) | null = null;
  onerror: ((err?: unknown) => void) | null = null;
  private listeners = new Map<string, ((raw: unknown) => void)[]>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, handler: (raw: unknown) => void) {
    const list = this.listeners.get(type) ?? [];
    list.push(handler);
    this.listeners.set(type, list);
  }
  close() {
    this.closed = true;
  }
  fail() {
    this.onerror?.(new Error("stream error"));
  }
  /** 模拟一帧 SSE：原始 `data` 文本 + 最近事件 id。 */
  emit(type: string, id: string, data: Record<string, unknown>) {
    const raw = { data: JSON.stringify({ type, id, ts: new Date().toISOString(), data }), lastEventId: id };
    for (const handler of this.listeners.get(type) ?? []) handler(raw);
  }
}

const realSetTimeout = setTimeout;
let fetchCalls: string[] = [];
let nextTicket = 0;

beforeEach(() => {
  FakeEventSource.instances = [];
  fetchCalls = [];
  nextTicket = 0;
  ipcMock.mockClear();
  (globalThis as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__ = {
    invoke: ipcMock,
  };
  resetBackend();
  (globalThis as unknown as { EventSource: unknown }).EventSource = FakeEventSource;
  (globalThis as unknown as { fetch: unknown }).fetch = (url: unknown) => {
    fetchCalls.push(String(url));
    nextTicket += 1;
    return Promise.resolve({
      ok: true,
      status: 200,
      json: async () => ({ ticket: "tk_" + nextTicket, auth_required: true, expires_in: 60 }),
    });
  };
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  delete (globalThis as unknown as { EventSource?: unknown }).EventSource;
  delete (globalThis as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
});

/** 等 connectEvents 内部（真实动态 import → IPC → ticket → EventSource）落地。 */
async function settle(wantSources = 1): Promise<void> {
  for (let i = 0; i < 100; i += 1) {
    if (FakeEventSource.instances.length >= wantSources) return;
    await new Promise((resolve) => realSetTimeout(resolve, 0));
    await vi.advanceTimersByTimeAsync(1);
  }
  throw new Error("connectEvents did not create the expected EventSource");
}

function queryOf(url: string): URLSearchParams {
  return new URL(url).searchParams;
}

describe("Phase 3C events service：opt-in 查询参数", () => {
  it("导出协议常量 assistant_stream = v2；ticket 只在有值时出现", () => {
    expect(ASSISTANT_STREAM_PARAM).toBe("assistant_stream");
    expect(ASSISTANT_STREAM_V2).toBe("v2");
    const withTicket = eventsStreamQuery({ ticket: "tk_1", lastEventId: null });
    expect(withTicket.get("ticket")).toBe("tk_1");
    expect(withTicket.get("assistant_stream")).toBe("v2");
    expect(withTicket.has("last_event_id")).toBe(false);
    const anonymous = eventsStreamQuery({});
    expect(anonymous.has("ticket")).toBe(false);
    expect(anonymous.get("assistant_stream")).toBe("v2");
    expect(anonymous.toString()).toBe("assistant_stream=v2");
  });

  it("首次连接 URL 同时带一次性 ticket 与 assistant_stream=v2；不带 Last-Event-ID", async () => {
    const handle = connectEvents(() => {});
    try {
      await settle();
      const qs = queryOf(FakeEventSource.instances[0].url);
      expect(qs.get("assistant_stream")).toBe("v2");
      expect(qs.get("ticket")).toMatch(/^tk_\d+$/);
      expect(qs.has("last_event_id")).toBe(false);
      // 票据仍走 POST /api/events/ticket 用 Authorization header（不把主令牌放 URL）
      expect(fetchCalls[0]).toContain("/api/events/ticket");
      expect(FakeEventSource.instances[0].url).not.toContain("token=");
    } finally {
      handle.close();
    }
  });

  it("收到事件后用 lastEventId 作为 Last-Event-ID 重连：新票据 + last_event_id + v2，旧 id 仍去重", async () => {
    const received: { type: string; id: string; content?: unknown; append?: unknown }[] = [];
    const handle = connectEvents((event) => {
      received.push({ type: event.type, id: event.id, content: event.data.content, append: event.data.append });
    });
    try {
      await settle();
      const first = FakeEventSource.instances[0];
      first.emit("ASSISTANT", "evt_1", { content: "第一段", mode: "snapshot", protocol_version: 2 });
      expect(received).toHaveLength(1);
      expect(received[0].content).toBe("第一段");

      // 断线 → 自行重连（票据一次性）；重连 URL 带上一事件 id 且仍 opt-in v2
      first.fail();
      await vi.advanceTimersByTimeAsync(2000); // 第一次退避 ~1s + 抖动（≤15s）
      await settle(2);
      const second = FakeEventSource.instances[1];
      expect(first.closed).toBe(true);
      const qs = queryOf(second.url);
      expect(qs.get("assistant_stream")).toBe("v2");
      expect(qs.get("last_event_id")).toBe("evt_1");
      expect(qs.get("ticket")).not.toBe(queryOf(first.url).get("ticket"));
      expect(second.url).not.toBe(first.url);

      // 去重表：重连后同一 event id 的重复投递不再消费（Set 仍生效）
      second.emit("ASSISTANT", "evt_1", { content: "重复的旧事件", mode: "snapshot" });
      expect(received).toHaveLength(1);

      // 新事件（append 形状：没有 content，只有 append）原样交给上层，不被 service 丢弃/改写
      second.emit("ASSISTANT", "evt_2", {
        mode: "append",
        append: "，第二段",
        base_seq: 1,
        seq: 2,
        streaming: true,
        protocol_version: 2,
        delta_id: "dl_t1_1",
      });
      expect(received).toHaveLength(2);
      expect(received[1].id).toBe("evt_2");
      expect(received[1].content).toBeUndefined();
      expect(received[1].append).toBe("，第二段");
    } finally {
      handle.close();
    }
  });

  it("close() 后不再重连 / 不再收新事件（既有清理语义不变）", async () => {
    const received: string[] = [];
    const handle = connectEvents((event) => received.push(event.id));
    await settle();
    const first = FakeEventSource.instances[0];
    handle.close();
    first.fail();
    await vi.advanceTimersByTimeAsync(60000);
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(received).toHaveLength(0);
  });
});
