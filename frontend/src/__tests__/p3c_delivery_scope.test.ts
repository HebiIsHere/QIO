/**
 * Phase 3C R4/R5 regression pins (store-level, real Pinia, no DOM):
 * - TURN_END.answers restores missed formal segments of the current turn in logical
 *   order (missing first/middle/last/all), never mutates interim / merged content,
 *   never duplicates an existing identity, clears streaming and is idempotent.
 * - v2 formal segments obey the unified turn/protocol/delivery/topic/epoch/answer/phase
 *   scope: early decision_open authorized delivery, approved continuation, stale epoch
 *   rejection, blocked-phase rejection, same-topic continuation after refusal, and
 *   calibration of already delivered old-topic segments only.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import type { AgentEvent } from "../services/events";
import { useEventStore } from "../stores/events";
import { useSessionStore, type StreamMessage } from "../stores/session";

vi.mock("../services/api", () => ({
  api: {
    getSessionContext: vi.fn(async () => ({
      topic_id: "",
      topic_name: null,
      anchor_fragment: null,
      messages: [],
    })),
    getSessionMessagesBefore: vi.fn(async () => ({ messages: [], has_more: false })),
  },
  ApiError: class ApiError extends Error {},
}));

let eventSeq = 0;
function ev(type: string, data: Record<string, unknown>): AgentEvent {
  eventSeq += 1;
  return { type, id: "p3c_scope_" + eventSeq, ts: new Date().toISOString(), data };
}

const TURN = "turn_1";
const A = { answer_id: "ans_t1", topic_id: "topic_a", delivery_epoch: 1 };
const B = { answer_id: "ans_t1_e2", topic_id: "topic_b", delivery_epoch: 2 };

function setup(topicId: string | null = null) {
  setActivePinia(createPinia());
  const events = useEventStore();
  const session = useSessionStore();
  if (topicId) session.currentTopicId = topicId;
  events.route(ev("TURN_START", { turn_id: TURN, revision: 1 }));
  session.pushUser("请回答");
  return { events, session };
}

type Session = ReturnType<typeof useSessionStore>;
function formal(session: Session): StreamMessage[] {
  return session.messages.filter((m) => m.role === "assistant" && m.interim !== true);
}

function v2(
  delta_id: string,
  content: string,
  opts: {
    seq?: number;
    streaming?: boolean;
    authorized?: boolean;
    interim?: boolean;
    mode?: "snapshot" | "append";
    append?: string;
    base_seq?: number;
    status?: string;
    identity?: { answer_id: string; topic_id: string; delivery_epoch: number };
    turn_id?: string;
    protocol_version?: number | null;
  } = {},
): AgentEvent {
  const identity = opts.identity ?? A;
  const mode = opts.mode ?? "snapshot";
  return ev("ASSISTANT", {
    turn_id: opts.turn_id ?? TURN,
    delta_id,
    segment_id: delta_id,
    answer_id: identity.answer_id,
    topic_id: identity.topic_id,
    delivery_epoch: identity.delivery_epoch,
    protocol_version: opts.protocol_version === undefined ? 2 : opts.protocol_version,
    mode,
    ...(mode === "append" ? { append: opts.append ?? "", base_seq: opts.base_seq ?? 1 } : { content }),
    seq: opts.seq ?? 1,
    streaming: opts.streaming !== false,
    interim: opts.interim === true,
    ...(opts.authorized ? { delivery_authorized: true } : {}),
    ...(opts.status ? { status: opts.status } : {}),
  });
}

function end(answers: unknown[], extra: Record<string, unknown> = {}): AgentEvent {
  return ev("TURN_END", {
    turn_id: TURN,
    status: "completed",
    final_content: null,
    answers,
    ...extra,
  });
}

function answer(
  identity: { answer_id: string; topic_id: string; delivery_epoch: number },
  segments: { segment_id: string; content: string; status?: string; tool_call_ids?: string[] }[],
  status = "complete",
) {
  return {
    ...identity,
    status,
    content: segments.map((s) => s.content).join("\n\n"),
    segments: segments.map((s, i) => ({
      ...identity,
      segment_id: s.segment_id,
      delta_id: s.segment_id,
      sequence: i + 1,
      content: s.content,
      status: s.status ?? "complete",
      tool_call_ids: s.tool_call_ids ?? [],
    })),
  };
}

function phase(events: ReturnType<typeof useEventStore>, data: Record<string, unknown>) {
  events.route(ev("TOPIC_PHASE", { turn_id: TURN, operation_id: "op-1", ...data }));
}

beforeEach(() => {
  eventSeq = 0;
});

describe("R4 authoritative TURN_END.answers calibration / restore", () => {
  it("none live: all three delivered formal segments are restored in order; only last gets verification/annotation", () => {
    const { events, session } = setup("topic_a");
    const merged = "甲正文\n\n乙正文\n\n丙正文";
    events.route(
      end(
        [
          answer(A, [
            { segment_id: "dl_a", content: "甲正文" },
            { segment_id: "dl_b", content: "乙正文" },
            { segment_id: "dl_c", content: "丙正文" },
          ]),
        ],
        {
          final_content: merged,
          verification: { accepted: true, basis: "证据 1", claims: ["test_passed"] },
          final_annotation: "系统核对注记",
        },
      ),
    );
    const list = formal(session);
    // Existing TURN_END contract appends the system annotation to the last answer's content;
    // only the last segment may carry it, the first two stay verbatim segment content.
    expect(list[0].content).toBe("甲正文");
    expect(list[1].content).toBe("乙正文");
    expect(list[2].content.startsWith("丙正文")).toBe(true);
    expect(list.map((m) => m.assistantDeltaId)).toEqual(["dl_a", "dl_b", "dl_c"]);
    for (const m of list) {
      expect(m.role).toBe("assistant");
      expect(m.turnId).toBe(TURN);
      expect(m.topicId).toBe("topic_a");
      expect(m.answerId).toBe("ans_t1");
      expect(m.deliveryEpoch).toBe(1);
      expect(m.interim).toBe(false);
      expect(m.streaming).toBeFalsy();
      expect(m.protocolVersion).toBe(2);
      expect(m.segmentStatus).toBe("complete");
    }
    expect(list[0].content).not.toContain("系统核对注记");
    expect(list[1].content).not.toContain("系统核对注记");
    expect(list[2].content).toContain("系统核对注记");
    expect(list[2].verified?.basis).toBe("证据 1");
    expect(list[0].verified).toBeUndefined();
    expect(list[1].verified).toBeUndefined();
    // The merged answer.content / final_content is never written into any single segment.
    expect(list.some((m) => m.content === merged)).toBe(false);
  });

  it("missing first, middle, last or any combination is restored around existing live segments without duplicates", () => {
    const answers = () => [
      answer(A, [
        { segment_id: "dl_a", content: "甲正文" },
        { segment_id: "dl_b", content: "乙正文" },
        { segment_id: "dl_c", content: "丙正文" },
      ]),
    ];
    for (const liveIds of [
      ["dl_b", "dl_c"],
      ["dl_a", "dl_c"],
      ["dl_a", "dl_b"],
      ["dl_a", "dl_b", "dl_c"],
      [],
    ]) {
      eventSeq = 0;
      const { events, session } = setup("topic_a");
      events.route(ev("TOOL_START", { turn_id: TURN, call_id: "t1", tool: "fs_read" }));
      if (liveIds.includes("dl_a")) events.route(v2("dl_a", "正在输出甲…", { seq: 1 }));
      if (liveIds.includes("dl_b")) {
        events.route(ev("TOOL_START", { turn_id: TURN, call_id: "t2", tool: "fs_read" }));
        events.route(v2("dl_b", "乙正文", { seq: 1 }));
        events.route(v2("dl_b", "正在输出乙…", { seq: 0 }));
      }
      if (liveIds.includes("dl_c")) events.route(v2("dl_c", "正在输出丙…", { seq: 1 }));
      events.route(end(answers()));
      const list = formal(session);
      expect(list, JSON.stringify(liveIds)).toHaveLength(3);
      expect(list.map((m) => m.assistantDeltaId)).toEqual(["dl_a", "dl_b", "dl_c"]);
      expect(list.map((m) => m.content)).toEqual(["甲正文", "乙正文", "丙正文"]);
      expect(list.every((m) => m.streaming === undefined || m.streaming === false)).toBe(true);
      // User message stays first; restoring never moves it or removes tool records.
      expect(session.messages[0].role).toBe("user");
      expect(session.messages.filter((m) => m.role === "tool").length).toBeGreaterThan(0);
      // Reapplying the same authoritative facts is idempotent (including re-live/repeated end).
      events.route(end(answers()));
      session.applyFinalAnswers(answers(), undefined, { turnId: TURN, status: "complete" });
      expect(formal(session)).toHaveLength(3);
      expect(formal(session).map((m) => m.content)).toEqual(["甲正文", "乙正文", "丙正文"]);
    }
  });

  it("restored middle segment with tool_call_ids lands before its own tool record / next answer; preserves user messages and interim", () => {
    const { events, session } = setup("topic_a");
    events.route(v2("dl_a", "甲正文", { seq: 1 }));
    events.route(ev("TOOL_END", { turn_id: TURN, call_id: "call_b", tool: "fs_read", ok: true, preview: "tool B" }));
    events.route(v2("dl_c", "丙正文", { seq: 1 }));
    events.route(ev("ASSISTANT", { turn_id: TURN, delta_id: "dl_interim", interim: true, streaming: true, content: "过程说明", stage_id: "st_1", seq: 1 }));
    // A later queued user message is pushed after live formal segments; all existing user
    // messages must keep their original identities / order when the missing middle is restored.
    session.pushMessage({ role: "user", content: "排队中的下一条", contentType: "text" });
    const queued = session.messages[session.messages.length - 1];
    queued.queued = true;
    const originalUsers = session.messages.filter((m) => m.role === "user").map((m) => ({ id: m.id, content: m.content }));
    events.route(
      end([
        answer(A, [
          { segment_id: "dl_a", content: "甲正文" },
          { segment_id: "dl_b", content: "乙正文（缺失恢复）", tool_call_ids: ["call_b"] },
          { segment_id: "dl_c", content: "丙正文" },
        ]),
      ]),
    );
    const list = formal(session);
    expect(list.map((m) => m.assistantDeltaId)).toEqual(["dl_a", "dl_b", "dl_c"]);
    const ids = session.messages.map((m) => m.role + ":" + (m.assistantDeltaId ?? m.callId ?? m.id));
    expect(ids.indexOf("assistant:dl_b")).toBeLessThan(ids.indexOf("tool:call_b"));
    expect(ids.indexOf("tool:call_b")).toBeLessThan(ids.indexOf("assistant:dl_c"));
    expect(session.messages.filter((m) => m.role === "user").map((m) => ({ id: m.id, content: m.content }))).toEqual(originalUsers);
    expect(queued).toBeTruthy();
    // Later queued user was already after all live segments; restored middle goes before
    // its own tool card and next answer, never after the queued user.
    expect(session.messages[session.messages.length - 1]).toBe(queued);
    expect(queued.queued).toBe(true);
    const interim = session.messages.find((m) => m.assistantDeltaId === "dl_interim")!;
    expect(interim.interim).toBe(true);
    expect(interim.content).toBe("过程说明");
  });

  it("never promotes / recreates interim as formal; never restores another turn or wrong topic", () => {
    const { events, session } = setup("topic_a");
    const seededOtherTurn: StreamMessage = {
      id: "other_turn_existing",
      role: "assistant",
      content: "平时已有的别的轮原文",
      contentType: "text",
      createdAt: "2026-12-27T00:00:00Z",
      interim: false,
      turnId: "turn_other",
      assistantDeltaId: "dl_other_existing",
    };
    session.messages.push(seededOtherTurn);
    events.route(v2("dl_same", "过程说明", { interim: true }));
    events.route(v2("dl_other_turn", "别的轮的正式段", { turn_id: "turn_other" }));
    events.route(v2("dl_old", "旧话题已有段"));
    events.route(
      end([
        answer(A, [
          { segment_id: "dl_same", content: "不该凭中间话造出的正式段" },
          { segment_id: "dl_new", content: "本话题新段" },
        ]),
        answer({ answer_id: "ans_other", topic_id: "topic_wrong", delivery_epoch: 1 }, [{ segment_id: "dl_wrong_topic", content: "错话题" }]),
        answer({ answer_id: "ans_t2", topic_id: "topic_a", delivery_epoch: 1 }, [{ segment_id: "dl_other_turn", content: "别的轮篡改" }]),
      ]),
    );
    const list = formal(session);
    expect(list.filter((m) => m.turnId === TURN).map((m) => m.assistantDeltaId)).toEqual(["dl_old", "dl_new"]);
    expect(list.some((m) => m.assistantDeltaId === "dl_wrong_topic" || m.assistantDeltaId === "dl_same")).toBe(false);
    const interim = session.messages.find((m) => m.assistantDeltaId === "dl_same")!;
    expect(interim.interim).toBe(true);
    expect(interim.content).toBe("过程说明");
    // The other-turn v2 frame was rejected at the route (not appended to main turn), and
    // TURN_END never touches or restores anything into that other turn.
    expect(session.messages.some((m) => m.assistantDeltaId === "dl_other_turn")).toBe(false);
    expect(seededOtherTurn.content).toBe("平时已有的别的轮原文");
    expect(seededOtherTurn.turnId).toBe("turn_other");
    expect(seededOtherTurn.answerId).toBeUndefined();
  });

  it("clears streaming/gap and calibrates only original segment content (not merged final_content)", () => {
    const { events, session } = setup("topic_a");
    events.route(v2("dl_a", "半截流式…", { seq: 1 }));
    events.route(v2("dl_b", "第二段流式…", { seq: 1 }));
    expect(formal(session).some((m) => m.streaming)).toBe(true);
    events.route(
      end(
        [
          answer(A, [
            { segment_id: "dl_a", content: "甲最终正文。", status: "complete" },
            { segment_id: "dl_b", content: "乙最终正文。", status: "complete" },
          ]),
        ],
        { final_content: "甲最终正文。\n\n乙最终正文。", final_delivery_status: "complete" },
      ),
    );
    const list = formal(session);
    expect(list).toHaveLength(2);
    expect(list[0].content).toBe("甲最终正文。");
    expect(list[1].content).toBe("乙最终正文。");
    expect(list.every((m) => !m.streaming && !m.assistantStreamGap)).toBe(true);
    expect(list[0].segmentStatus).toBe("complete");
    expect(list[1].segmentStatus).toBe("complete");
  });
});

describe("R5 unified formal delivery scope (events.route + Pinia store)", () => {
  function earlyAuthorized() {
    const ctx = setup("topic_a");
    ctx.events.route(ev("TOPIC_PHASE", { turn_id: TURN, phase: "decision_open", operation_id: "op-1" }));
    ctx.events.route(v2("dl_a", "旧话题正文 A", { seq: 1, authorized: true, status: "streaming" }));
    return ctx;
  }

  it("normal decision_open server-authorized segment still delivers early and accepts its append", () => {
    const { events, session } = earlyAuthorized();
    expect(session.stage).toBe("decision_open");
    expect(formal(session).map((m) => m.content)).toEqual(["旧话题正文 A"]);
    events.route(v2("dl_a", "", { seq: 2, base_seq: 1, mode: "append", append: "，继续 A", authorized: true, status: "streaming" }));
    expect(formal(session)).toHaveLength(1);
    expect(formal(session)[0].content).toBe("旧话题正文 A，继续 A");
    expect(formal(session)[0].streaming).toBe(true);
    // Without protocol v2 + segment identity the same decision_open frame is not authorized.
    events.route(ev("ASSISTANT", { turn_id: TURN, content: "未授权的新正式段", interim: false, streaming: true, delta_id: "dl_unauth" }));
    expect(formal(session).map((m) => m.assistantDeltaId)).toEqual(["dl_a"]);
  });

  it("approved topic switch continues in new answer id / topic / epoch; stale old epoch cannot append, create, or regress current", () => {
    const { events, session } = earlyAuthorized();
    phase(events, { phase: "executing", target_topic_id: "topic_b" });
    phase(events, { phase: "context_preparing", target_topic_id: "topic_b" });
    // Old authorized append arriving during context_preparing is not allowed.
    events.route(v2("dl_a", "", { seq: 2, base_seq: 1, mode: "append", append: "旧代次续写", authorized: true }));
    expect(formal(session)[0].content).toBe("旧话题正文 A");
    phase(events, { phase: "answerable", target_topic_id: "topic_b" });
    events.route(v2("dl_b", "新话题正文 B", { seq: 1, streaming: true, identity: B, status: "streaming" }));
    events.route(v2("dl_b", "", { seq: 2, base_seq: 1, append: "，继续 B", mode: "append", identity: B, streaming: true, status: "streaming" }));
    expect(formal(session).map((m) => [m.answerId, m.topicId, m.deliveryEpoch, m.content])).toEqual([
      ["ans_t1", "topic_a", 1, "旧话题正文 A"],
      ["ans_t1_e2", "topic_b", 2, "新话题正文 B，继续 B"],
    ]);
    // Stale old epoch / answer: new records never enter current topic; old original not overwritten by a growth frame.
    events.route(v2("dl_stale_new", "旧代次新内容", { identity: A, authorized: true }));
    events.route(v2("dl_a", "旧代次改写后的流式正文", { seq: 3, identity: A, authorized: true }));
    events.route(v2("dl_b", "冒用新代次旧后缀", { seq: 3, identity: A }));
    events.route(v2("dl_new_wrong_ans", "错逻辑回答", { identity: { ...B, answer_id: "ans_fake" } }));
    events.route(v2("dl_only_topic_wrong_epoch", "只换 epoch", { identity: { ...B, delivery_epoch: 3 } }));
    expect(formal(session).map((m) => [m.assistantDeltaId, m.answerId, m.topicId, m.deliveryEpoch, m.content])).toEqual([
      ["dl_a", "ans_t1", "topic_a", 1, "旧话题正文 A"],
      ["dl_b", "ans_t1_e2", "topic_b", 2, "新话题正文 B，继续 B"],
    ]);
    // Authoritative old-topic final snapshot may calibrate the already-existing old-topic segment only.
    events.route(v2("dl_a", "旧话题正文 A（收尾校准）", { seq: 9, streaming: false, status: "complete", identity: A }));
    expect(formal(session).map((m) => m.content)).toEqual(["旧话题正文 A（收尾校准）", "新话题正文 B，继续 B"]);
    expect(formal(session)[0].topicId).toBe("topic_a");
    expect(formal(session)[1].topicId).toBe("topic_b");
  });

  it("old delivery_authorized during context_preparing / recoverable_failure cannot create or append; existing original is preserved", () => {
    const { events, session } = earlyAuthorized();
    for (const blocked of ["executing", "context_preparing", "recoverable_failure"]) {
      phase(events, blocked === "executing" ? { phase: blocked } : blocked === "context_preparing" ? { phase: blocked, target_topic_id: "topic_b" } : { phase: blocked, recovery: { record_id: "rec-1", message: "准备失败", retryable: true } });
      // New segment with old authorization, plus append to original, plus snapshot growth to original.
      events.route(v2("dl_blocked_new_" + blocked, "不该出现", { authorized: true, identity: { ...A, delivery_epoch: 1 } }));
      events.route(v2("dl_a", "", { seq: 2, base_seq: 1, mode: "append", append: "，不该拼接", authorized: true, identity: A }));
      events.route(v2("dl_a", "旧原段被流式改写", { seq: 2, authorized: true, identity: A, streaming: true }));
      expect(formal(session)).toHaveLength(1);
      expect(formal(session)[0].content).toBe("旧话题正文 A");
    }
  });

  it("rejected switch keeps same topic / answer id; later legitimate segments and appends are not permanently blocked", () => {
    const { events, session } = earlyAuthorized();
    phase(events, { phase: "awaiting_confirmation", operation_id: "op-1", target_topic_id: "topic_b" });
    events.route(v2("dl_a", "", { seq: 2, base_seq: 1, mode: "append", append: "，等待期不许加", authorized: true }));
    expect(formal(session)[0].content).toBe("旧话题正文 A");
    // Refusal: answerable without a new target, epoch stays 1 / answer ans_t1 / topic_a.
    phase(events, { phase: "answerable", operation_id: "op-1" });
    expect(session.stage).toBe("answerable");
    events.route(v2("dl_a", "", { seq: 2, base_seq: 1, mode: "append", append: "，合法追加", authorized: true }));
    events.route(v2("dl_a2", "拒绝后的合法第二段", { seq: 1 }));
    events.route(v2("dl_a2", "", { seq: 2, base_seq: 1, mode: "append", append: "，继续", identity: A }));
    expect(formal(session).map((m) => [m.assistantDeltaId, m.answerId, m.topicId, m.deliveryEpoch, m.content])).toEqual([
      ["dl_a", "ans_t1", "topic_a", 1, "旧话题正文 A，合法追加"],
      ["dl_a2", "ans_t1", "topic_a", 1, "拒绝后的合法第二段，继续"],
    ]);
    expect(session._formalDeliveryPending).toBeNull();
  });

  it("legacy protocol stays unchanged even when a topic phase is active (no v2 identity required)", () => {
    const { events, session } = setup("topic_a");
    phase(events, { phase: "awaiting_confirmation" });
    events.route(ev("ASSISTANT", { turn_id: TURN, content: "旧协议等待期间暂存的正文", interim: false, streaming: true, delta_id: "d-old" }));
    expect(formal(session)).toHaveLength(0);
    phase(events, { phase: "answerable" });
    expect(formal(session).map((m) => m.content)).toEqual(["旧协议等待期间暂存的正文"]);
    events.route(ev("ASSISTANT", { turn_id: TURN, content: "旧协议累计全文", interim: false, streaming: false, delta_id: "d-old", seq: 2 }));
    expect(formal(session)).toHaveLength(1);
    expect(formal(session)[0].content).toBe("旧协议累计全文");
    expect(formal(session)[0].answerId).toBeUndefined();
  });
});
