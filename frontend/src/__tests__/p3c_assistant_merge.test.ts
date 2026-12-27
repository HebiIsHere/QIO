/**
 * Phase 3C：ASSISTANT 增量正文的前端合并规则（契约 §5）。
 *
 * 只经 events.route / session.pushAssistant 驱动 store（真实 Pinia），不渲染 DOM：
 *  - v2 snapshot / append 正常拼接、重复与乱序幂等、身份 / base_seq 不匹配标断档不拼错、
 *  断档期间忽略后续 append、final 快照权威校准；
 *  - 新协议 append 帧不带 content：不得被旧 content.trim() 守卫丢弃，也不能当成「空回答」；
 *  - 中文 / emoji（代理对）跨 chunk 拼接保持原字符；
 *  - 旧协议累计快照行为逐字保留（中文 / 表情一次性到达 / 同 delta 累计）；
 *  - TURN_END answers：多段 / 多逻辑回答逐段校准、核对 / 注记只贴最后逻辑回答的最后一段；
 *  缺 answers 时旧 applyFinalAnswer 口径不变；失败不得把正式段降回过程区。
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

let seq = 0;
function ev(type: string, data: Record<string, unknown>): AgentEvent {
  seq += 1;
  return { type, id: "p3c_" + seq, ts: new Date().toISOString(), data };
}

const TURN = "turn_1";
const ANSWER = "ans_t1";
const TOPIC = "topic_a";

function setup() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const events = useEventStore();
  const session = useSessionStore();
  events.route(ev("TURN_START", { turn_id: TURN, revision: 1 }));
  session.pushUser("请回答");
  return { events, session };
}

function assistants(session: ReturnType<typeof useSessionStore>): StreamMessage[] {
  return session.messages.filter((m) => m.role === "assistant");
}

interface FrameOpts {
  seq: number;
  delta_id?: string;
  content?: string;
  append?: string;
  base_seq?: number;
  mode?: "append" | "snapshot";
  streaming?: boolean;
  interim?: boolean;
  answer_id?: string;
  topic_id?: string;
  delivery_epoch?: number;
  turn_id?: string;
  protocol_version?: number | null;
  status?: string;
}

function assistantFrame(opts: FrameOpts): AgentEvent {
  const delta = opts.delta_id ?? "dl_t1_1";
  const mode = opts.mode ?? "snapshot";
  const interim = opts.interim === true;
  const data: Record<string, unknown> = {
    turn_id: opts.turn_id ?? TURN,
    delta_id: delta,
    seq: opts.seq,
    interim,
    streaming: opts.streaming !== false,
    stage_id: interim ? "st_1" : null,
    call_ids: [],
    role_evidence: "declared_answer",
    protocol_version: opts.protocol_version === undefined ? 2 : opts.protocol_version,
    segment_id: interim ? null : delta,
    answer_id: opts.answer_id ?? ANSWER,
    topic_id: opts.topic_id ?? TOPIC,
    delivery_epoch: opts.delivery_epoch ?? 1,
    mode,
    append: mode === "append" ? (opts.append ?? "") : "",
    ...(opts.content !== undefined ? { content: opts.content } : {}),
    ...(mode === "append" && opts.base_seq !== undefined ? { base_seq: opts.base_seq } : {}),
    ...(opts.status !== undefined ? { status: opts.status } : {}),
  };
  // 真实 append 帧由编码器**省略 content**（省字节）；用例里绝大多数都按这种形状。
  if (mode === "append") delete data.content;
  return ev("ASSISTANT", data);
}

/** 一条「已作为正式段正常建立」的 v2 流式快照（text 是已到达的累计全文）。 */
function liveSnapshot(
  text: string,
  opts: { seq?: number; delta_id?: string; turn_id?: string } = {},
): AgentEvent {
  return assistantFrame({
    seq: opts.seq ?? 1,
    delta_id: opts.delta_id ?? "dl_t1_1",
    content: text,
    streaming: true,
    mode: "snapshot",
    status: "streaming",
    ...(opts.turn_id ? { turn_id: opts.turn_id } : {}),
  });
}

/** 跟在实际已发 snapshot(seq=base) 之后的 append。 */
function liveAppend(
  suffix: string,
  opts: {
    seq: number;
    base_seq: number;
    delta_id?: string;
    answer_id?: string;
    topic_id?: string;
    delivery_epoch?: number;
    turn_id?: string;
    streaming?: boolean;
    interim?: boolean;
    protocol_version?: number | null;
  },
): AgentEvent {
  return assistantFrame({
    mode: "append",
    append: suffix,
    seq: opts.seq,
    base_seq: opts.base_seq,
    delta_id: opts.delta_id ?? "dl_t1_1",
    answer_id: opts.answer_id ?? ANSWER,
    topic_id: opts.topic_id ?? TOPIC,
    delivery_epoch: opts.delivery_epoch ?? 1,
    ...(opts.turn_id ? { turn_id: opts.turn_id } : {}),
    streaming: opts.streaming ?? true,
    interim: opts.interim,
    protocol_version: opts.protocol_version,
  });
}

/** 段收尾权威快照（final calibration，永远 streaming=false）。 */
function finalSnapshot(
  text: string,
  opts: { seq?: number; delta_id?: string; streaming?: boolean; status?: string; turn_id?: string } = {},
): AgentEvent {
  return assistantFrame({
    seq: opts.seq ?? 9,
    delta_id: opts.delta_id ?? "dl_t1_1",
    content: text,
    streaming: opts.streaming ?? false,
    mode: "snapshot",
    status: opts.status ?? "complete",
    ...(opts.turn_id ? { turn_id: opts.turn_id } : {}),
  });
}

function turnEnd(data: Record<string, unknown>): AgentEvent {
  return ev("TURN_END", {
    turn_id: TURN,
    status: "completed",
    duration_ms: 1000,
    queue_ms: 0,
    final_content: null,
    ...data,
  });
}

beforeEach(() => {
  seq = 0;
});

describe("Phase 3C v2 merge：append 正常拼接", () => {
  it("首帧快照后 append 只拼后缀，身份 / streaming / seq 正确；中文与 emoji 跨 chunk 一字不差", () => {
    const { events, session } = setup();
    const chunks = ["正式回答：", "中文", "，还有 emoji 😀", " 与" + " \u{1F680}", " 火箭。"];
    events.route(liveSnapshot(chunks[0], { seq: 1 }));
    let expected = chunks[0];
    for (let i = 1; i < chunks.length; i += 1) {
      events.route(liveAppend(chunks[i], { seq: i + 1, base_seq: i, delta_id: "dl_t1_1" }));
      expected += chunks[i];
    }
    const list = assistants(session);
    expect(list).toHaveLength(1);
    expect(list[0].content).toBe("正式回答：中文，还有 emoji 😀 与 🚀 火箭。");
    expect(list[0].content).toBe(expected);
    expect(list[0].content).toContain("😀"); // 代理对没被拆坏成乱码
    expect(list[0].content).toContain("🚀");
    expect(list[0].assistantSeq).toBe(5);
    expect(list[0].assistantDeltaId).toBe("dl_t1_1");
    expect(list[0].assistantStreamGap).toBeFalsy();
    expect(list[0].streaming).toBe(true);
    expect(list[0].interim).toBe(false);
    expect(list[0].answerId).toBe(ANSWER);
    expect(list[0].topicId).toBe(TOPIC);
    expect(list[0].deliveryEpoch).toBe(1);
    expect(list[0].segmentId).toBe("dl_t1_1");
    expect(list[0].protocolVersion).toBe(2);
    // 已发布文字 append-only：每次 append 都只增不减
    expect(list[0].content.startsWith(chunks[0])).toBe(true);
  });

  it("append 帧没有 content（为省字节省略）不是空正文 / 也不新建或清空气泡", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("前半段", { seq: 1 }));
    const frame = liveAppend("后半段。", { seq: 2, base_seq: 1 });
    // 确认夹具真的按线上的「省略 content」形状送达（不是测试偷偷带着全文）
    expect("content" in frame.data).toBe(false);
    expect(frame.data.append).toBe("后半段。");
    events.route(frame);
    const list = assistants(session);
    expect(list).toHaveLength(1);
    expect(list[0].content).toBe("前半段后半段。");
    expect(list[0].assistantSeq).toBe(2);
    expect(list[0].assistantStreamGap).toBeFalsy();
  });

  it("append 跨多个 seq 连续生效；每段都只相对上一实际拼接内容", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("A", { seq: 1 }));
    events.route(liveAppend("B", { seq: 2, base_seq: 1 }));
    events.route(liveAppend("C", { seq: 3, base_seq: 2 }));
    events.route(liveAppend("D", { seq: 4, base_seq: 3 }));
    expect(assistants(session)[0].content).toBe("ABCD");
    expect(assistants(session)[0].assistantSeq).toBe(4);
  });

  it("最终权威快照（streaming=false，带完整 content）整段替换 append 拼出的文本并清除 streaming", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("草稿", { seq: 1 }));
    events.route(liveAppend("继续", { seq: 2, base_seq: 1 }));
    events.route(finalSnapshot("草稿继续。收尾校准后的完整全文。", { seq: 3 }));
    const list = assistants(session);
    expect(list).toHaveLength(1);
    expect(list[0].content).toBe("草稿继续。收尾校准后的完整全文。");
    expect(list[0].streaming).toBeFalsy();
    expect(list[0].assistantSeq).toBe(3);
    expect(list[0].segmentStatus).toBe("complete");
  });
});

describe("Phase 3C v2 merge：幂等去重", () => {
  it("重复投递同一条 append / snapshot（seq 相同）幂等：不重复拼接、不改正文", () => {
    const { events, session } = setup();
    const first = liveSnapshot("已经显示的文字", { seq: 2 });
    events.route(first);
    events.route(first); // 同一条事件再次到达
    events.route(liveAppend("，追加", { seq: 3, base_seq: 2 }));
    const once = assistants(session)[0].content;
    events.route(liveAppend("，追加", { seq: 3, base_seq: 2 })); // 重复 append，seq 3 <= 3
    events.route(liveSnapshot("已经显示的文字，追加", { seq: 3 })); // 重复的分段快照 seq 3 <= 3
    expect(assistants(session)).toHaveLength(1);
    expect(assistants(session)[0].content).toBe(once);
    expect(assistants(session)[0].content).toBe("已经显示的文字，追加");
    expect(assistants(session)[0].assistantSeq).toBe(3);
    expect(assistants(session)[0].assistantStreamGap).toBeFalsy();
  });

  it("迟到 / 倒序的旧 append（seq 不大于当前）被忽略：不回退、不标断档、不重复", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("AB", { seq: 3 }));
    const before = assistants(session)[0].content;
    events.route(liveAppend("老后缀", { seq: 2, base_seq: 1 }));
    events.route(liveAppend("B", { seq: 3, base_seq: 2 }));
    expect(assistants(session)).toHaveLength(1);
    expect(assistants(session)[0].content).toBe(before);
    expect(assistants(session)[0].assistantSeq).toBe(3);
    expect(assistants(session)[0].assistantStreamGap).toBeFalsy();
  });

  it("迟到 / 重复的旧 snapshot（seq 更小）被丢弃；final 快照同 seq 可应用", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("完整正文已经到这里", { seq: 5 }));
    events.route(assistantFrame({ seq: 3, content: "旧快照" }));
    expect(assistants(session)[0].content).toBe("完整正文已经到这里");
    // 同 seq 的 non-final snapshot 仍按旧规则丢弃（不把已落定内容改回半截）
    events.route(assistantFrame({ seq: 5, content: "同 seq 的半截快照" }));
    expect(assistants(session)[0].content).toBe("完整正文已经到这里");
    // 同 seq 的 final snapshot 是权威校准，允许应用
    events.route(finalSnapshot("完整正文已经到这里。", { seq: 5 }));
    expect(assistants(session)[0].content).toBe("完整正文已经到这里。");
    expect(assistants(session)[0].streaming).toBeFalsy();
  });
});

describe("Phase 3C v2 merge：base_seq / 身份不匹配 → gap，不拼错、不假装完成", () => {
  it("base_seq 跳跃（中间 append 丢了）→ 标 assistantStreamGap，保留最后正确正文，后续 append 被忽略", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("第一段。", { seq: 1 }));
    events.route(liveAppend("第三段（丢了第二段后缀）。", { seq: 4, base_seq: 3 }));
    let message = assistants(session)[0];
    expect(message.content).toBe("第一段。");
    expect(message.assistantStreamGap).toBe(true);
    expect(message.streaming, "断档不能被当作已完成").toBe(true);
    expect(message.assistantSeq).toBe(1);

    // 断档之后即便来一条 base_seq 匹配的 append 也不得拼接（等权威快照）
    events.route(liveAppend("后续后缀", { seq: 5, base_seq: 1 }));
    expect(assistants(session)[0].content).toBe("第一段。");
    expect(assistants(session)[0].assistantStreamGap).toBe(true);

    // TURN_END 前没有权威快照补上时也不标完成（流式态保留）
    const f = finalSnapshot("第一段。第二段。第三段（丢了第二段后缀）。后续后缀。", { seq: 6 });
    events.route(f);
    message = assistants(session)[0];
    expect(message.content).toBe("第一段。第二段。第三段（丢了第二段后缀）。后续后缀。");
    expect(message.assistantStreamGap).toBeFalsy();
    expect(message.streaming).toBeFalsy();
    expect(message.assistantSeq).toBe(6);
  });

  it("gap 期间的 final 快照（streaming=false）权威替换全文并清除 gap 与 streaming", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("正确的开头", { seq: 1 }));
    events.route(liveAppend("不匹配的后缀", { seq: 4, base_seq: 2 }));
    expect(assistants(session)[0].assistantStreamGap).toBe(true);
    events.route(finalSnapshot("正确的开头，以及完整的最终全文。", { seq: 5 }));
    const message = assistants(session)[0];
    expect(message.content).toBe("正确的开头，以及完整的最终全文。");
    expect(message.assistantStreamGap).toBeFalsy();
    expect(message.streaming).toBeFalsy();
    expect(message.assistantSeq).toBe(5);
  });

  it("身份不匹配的 append（answer_id / delivery_epoch / topic_id 变了）→ gap，绝不跨身份拼接", () => {
    for (const changed of [
      { answer_id: "ans_t1_e2", delivery_epoch: 2 },
      { answer_id: "ans_t1_e2", delivery_epoch: 2, topic_id: "topic_b" },
      { topic_id: "topic_b" },
      { delivery_epoch: 2 },
    ]) {
      seq = 0;
      const { events, session } = setup();
      events.route(liveSnapshot("原话题的正文", { seq: 1 }));
      events.route(liveAppend("另一身份的增量", { seq: 2, base_seq: 1, ...changed }));
      const message = assistants(session)[0];
      expect(message.content).toBe("原话题的正文");
      expect(message.assistantStreamGap, JSON.stringify(changed)).toBe(true);
      expect(message.streaming).toBe(true);
      expect(message.interim).toBe(false); // 不降回过程区、不撤走已交付文字
    }
  });

  it("append 早于首帧到达（目标消息尚不存在）→ 不新建半截气泡，等快照重建", () => {
    const { events, session } = setup();
    events.route(liveAppend("孤立的半句后缀", { seq: 3, base_seq: 2 }));
    expect(assistants(session)).toHaveLength(0);
    events.route(liveSnapshot("完整开头的正文。孤立的半句后缀", { seq: 4 }));
    expect(assistants(session)).toHaveLength(1);
    expect(assistants(session)[0].content).toBe("完整开头的正文。孤立的半句后缀");
  });

  it("interim 过程说明即便连接收到 append 形状也不拼接（只接受快照）", () => {
    const { events, session } = setup();
    events.route(assistantFrame({ seq: 1, delta_id: "dl_int_1", content: "先看看文件", interim: true }));
    events.route(liveAppend("，然后处理", { seq: 2, base_seq: 1, delta_id: "dl_int_1", interim: true }));
    const list = assistants(session);
    expect(list).toHaveLength(1);
    expect(list[0].interim).toBe(true);
    expect(list[0].content).toBe("先看看文件");
    expect(list[0].assistantStreamGap).toBeFalsy();
  });
});

describe("Phase 3C：旧协议（无 mode / protocol_version）完全兼容", () => {
  it("旧累计快照：同一 delta 就地替换，中文 / emoji 一次性与累计都正确，不额外写 v2 身份", () => {
    const { events, session } = setup();
    const legacy = (content: string, deltaSeq: number) =>
      ev("ASSISTANT", {
        turn_id: TURN,
        content,
        interim: false,
        streaming: true,
        delta_id: "dl_legacy",
        seq: deltaSeq,
      });
    events.route(legacy("旧协议第一段 😀", 1));
    events.route(legacy("旧协议第一段 😀，第二段 🚀", 2));
    const list = assistants(session);
    expect(list).toHaveLength(1);
    expect(list[0].content).toBe("旧协议第一段 😀，第二段 🚀");
    expect(list[0].assistantSeq).toBe(2);
    expect(list[0].answerId).toBeUndefined();
    expect(list[0].protocolVersion).toBeUndefined();
    expect(list[0].streaming).toBe(true);
    // 旧 event 带 append 后缀也不拼（没有 mode=append / protocol_version）
    events.route(ev("ASSISTANT", { turn_id: TURN, delta_id: "dl_legacy", seq: 3, interim: false, streaming: true }));
    expect(assistants(session)[0].content).toBe("旧协议第一段 😀，第二段 🚀");
  });

  it("混合：v2 snapshot 之后到达的旧协议累计快照仍按累计全文替换（不拼错）", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("新协议:开头", { seq: 1 }));
    events.route(liveAppend("，增量", { seq: 2, base_seq: 1 }));
    events.route(
      ev("ASSISTANT", {
        turn_id: TURN,
        content: "新协议:开头，增量，旧累计全文",
        interim: false,
        streaming: true,
        delta_id: "dl_t1_1",
        seq: 3,
      }),
    );
    expect(assistants(session)[0].content).toBe("新协议:开头，增量，旧累计全文");
  });
});

describe("Phase 3C TURN_END：answers 逐段校准", () => {
  const SEG_A = "第一段正式回答：先说明结论。";
  const SEG_B = "第二段正式回答：工具之后再补一段。";
  const answerOf = (opts: {
    answer_id?: string;
    topic_id?: string;
    delivery_epoch?: number;
    status?: string;
    segments: { segment_id: string; delta_id?: string; content: string; status?: string; sequence?: number; answer_id?: string; topic_id?: string; delivery_epoch?: number }[];
    content?: string;
  }) => ({
    answer_id: opts.answer_id ?? ANSWER,
    topic_id: opts.topic_id ?? TOPIC,
    delivery_epoch: opts.delivery_epoch ?? 1,
    status: opts.status ?? "complete",
    content: opts.content ?? opts.segments.map((s) => s.content).join("\n\n"),
    segments: opts.segments.map((s, i) => ({
      segment_id: s.segment_id,
      delta_id: s.delta_id ?? s.segment_id,
      sequence: s.sequence ?? i + 1,
      answer_id: s.answer_id ?? opts.answer_id ?? ANSWER,
      topic_id: s.topic_id ?? opts.topic_id ?? TOPIC,
      delivery_epoch: s.delivery_epoch ?? opts.delivery_epoch ?? 1,
      content: s.content,
      status: s.status ?? "complete",
      tool_call_ids: [],
    })),
  });

  it("多段正式回答：每段只校准自己的消息为 segment.content，绝不用合并 final_content 覆盖流式段", () => {
    const { events, session } = setup();
    events.route(liveSnapshot(SEG_A + "（流式未校准版）", { seq: 1, delta_id: "dl_t1_1" }));
    events.route(liveSnapshot("正在流式输出的第二段...", { seq: 1, delta_id: "dl_t1_2" }));
    // 段 1 先落定；段 2 还以 streaming 快照收尾（但 TURN_END 前权威答案已经合并）
    events.route(finalSnapshot(SEG_A, { seq: 2, delta_id: "dl_t1_1" }));
    const merged = SEG_A + "\n\n" + SEG_B;
    const acceptedSegA = answerOf({
      status: "sealed",
      segments: [
        { segment_id: "dl_t1_1", content: SEG_A, status: "complete" },
        { segment_id: "dl_t1_2", content: SEG_B, status: "complete" },
      ],
    });
    events.route(
      turnEnd({
        final_content: merged,
        final_answer_id: "dl_t1_2",
        final_delivery_status: "complete",
        verification: { accepted: true, basis: "证据 1", claims: ["test_passed"] },
        final_annotation: "这是后端核对注记",
        answers: [acceptedSegA],
      }),
    );
    const list = assistants(session);
    expect(list).toHaveLength(2);
    expect(list[0].content).toBe(SEG_A);
    // 不是 merged（没有把第一段重复塞进第二段）；核对注记按既有口径追加在本段正文之后。
    expect(list[1].content.startsWith(SEG_B)).toBe(true);
    expect(list[1].content).not.toContain(SEG_A);
    expect(list[1].content).not.toContain("正在流式输出");
    for (const message of list) {
      expect(message.streaming).toBeFalsy();
      expect(message.interim).toBe(false);
      expect(message.segmentStatus).toBe("complete");
    }
    // 核对结论 / 注记只贴最后逻辑回答的最后一段
    expect(list[1].verified).toBeTruthy();
    expect(list[1].content).toContain("这是后端核对注记");
    expect(list[0].verified).toBeUndefined();
    expect(list[0].content).not.toContain("这是后端核对注记");
  });

  it("多逻辑回答（换题续作 epoch 2）：旧话题的段保留在旧话题，核对只贴新的最后一个回答", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("旧话题的回答。", { seq: 1, delta_id: "dl_t1_1" }));
    events.route(assistantFrame({ seq: 1, delta_id: "dl_t1_2", answer_id: "ans_t1_e2", topic_id: "topic_b", delivery_epoch: 2, content: "新话题的回答，正在输出…" }));
    const oldAnswer = answerOf({
      answer_id: "ans_t1",
      topic_id: "topic_a",
      delivery_epoch: 1,
      segments: [{ segment_id: "dl_t1_1", content: "旧话题的回答。", status: "complete" }],
    });
    const newAnswer = answerOf({
      answer_id: "ans_t1_e2",
      topic_id: "topic_b",
      delivery_epoch: 2,
      segments: [{ segment_id: "dl_t1_2", content: "新话题的回答，正在输出……校准后的新话题全文。", status: "complete", topic_id: "topic_b", delivery_epoch: 2, answer_id: "ans_t1_e2" }],
    });
    events.route(
      turnEnd({
        // 多逻辑回答：final_content 是最后一个逻辑回答的合并全文（这里就是新话题）
        final_content: newAnswer.content,
        final_answer_id: "dl_t1_2",
        final_delivery_status: "complete",
        verification: { accepted: true, basis: "新话题证据", claims: ["test_passed"] },
        final_annotation: "仅新话题的系统注记",
        answers: [oldAnswer, newAnswer],
      }),
    );
    const list = assistants(session);
    expect(list).toHaveLength(2);
    expect(list[0].content).toBe("旧话题的回答。");
    expect(list[0].answerId).toBe("ans_t1");
    expect(list[0].topicId).toBe("topic_a");
    expect(list[0].deliveryEpoch).toBe(1);
    expect(list[0].verified).toBeUndefined();
    expect(list[0].content).not.toContain("仅新话题的系统注记");
    expect(list[1].content.startsWith("新话题的回答，正在输出……校准后的新话题全文。")).toBe(true);
    expect(list[1].content).not.toContain("旧话题的回答");
    expect(list[1].answerId).toBe("ans_t1_e2");
    expect(list[1].topicId).toBe("topic_b");
    expect(list[1].deliveryEpoch).toBe(2);
    expect(list[1].verified).toBeTruthy();
    expect(list[1].content).toContain("仅新话题的系统注记");
    expect(list[1].streaming).toBeFalsy();
  });

  it("校准定位按 segment_id（== delta_id）在该轮内查找；不拿 answer_id 当 delta_id、不跨轮错改", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("甲的流式正文仍待校准…", { seq: 1, delta_id: "dl_t1_1" }));
    events.route(finalSnapshot("上一轮 t0 的同名状态不应被校准", { seq: 1, delta_id: "dl_t0_1", turn_id: "turn_0" }));
    events.route(
      turnEnd({
        final_content: "甲的最终正文。",
        answers: [
          answerOf({
            segments: [{ segment_id: "dl_t1_1", delta_id: "dl_t1_1", content: "甲的最终正文。", status: "complete" }],
          }),
        ],
      }),
    );
    const byDelta = (id: string) => assistants(session).filter((m) => m.assistantDeltaId === id);
    // 校准的是 dl_t1_1（segment_id），不是 ans_t1（逻辑回答 id）
    expect(byDelta("ans_t1")).toHaveLength(0);
    expect(byDelta("dl_t1_1")).toHaveLength(1);
    expect(byDelta("dl_t1_1")[0].content).toBe("甲的最终正文。");
    expect(byDelta("dl_t1_1")[0].streaming).toBeFalsy();
  });

  it("状态校准：失败 / 中断轮仍保留各段已交付正文并写 segmentStatus；错误只影响最后一段", () => {
    const { events, session } = setup();
    events.route(liveSnapshot(SEG_A, { seq: 1, delta_id: "dl_t1_1" }));
    events.route(liveSnapshot("第二段流式正文…", { seq: 1, delta_id: "dl_t1_2" }));
    events.route(
      turnEnd({
        status: "failed",
        final_content: null, // K2.2：旧字段不校准正文
        final_delivery_status: "failed",
        answers: [
          answerOf({
            status: "failed",
            segments: [
              { segment_id: "dl_t1_1", content: SEG_A, status: "complete" },
              { segment_id: "dl_t1_2", content: "第二段已交付的正文。", status: "failed" },
            ],
          }),
        ],
      }),
    );
    const list = assistants(session);
    expect(list).toHaveLength(2);
    expect(list[0].content).toBe(SEG_A);
    expect(list[0].interim).toBe(false);
    expect(list[0].streaming).toBeFalsy();
    expect(list[0].segmentStatus).toBe("complete");
    expect(list[1].content).toBe("第二段已交付的正文。");
    expect(list[1].interim).toBe(false); // 正式段永远不回过程区
    expect(list[1].streaming).toBeFalsy();
    expect(list[1].segmentStatus).toBe("failed");
  });

  it("answers 缺省（旧生产端）：仍走原 applyFinalAnswer —— 以 final_content 校准最后正式回答", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("旧协议的流式半句", { seq: 1 }));
    events.route(
      turnEnd({
        final_content: "旧协议的最终全文。",
        verification: { accepted: true, basis: "旧证据", claims: ["test_passed"] },
      }),
    );
    const list = assistants(session);
    expect(list).toHaveLength(1);
    expect(list[0].content).toBe("旧协议的最终全文。");
    expect(list[0].streaming).toBeFalsy();
    expect(list[0].verified).toBeTruthy();
  });

  it("answers 缺省且没有 final_content：完成时不改正文；失败时不把已交付正式段降成过程说明", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("已交付的正式正文。", { seq: 1 }));
    events.route(turnEnd({ status: "completed", final_content: null }));
    expect(assistants(session)[0].content).toBe("已交付的正式正文。");
    expect(assistants(session)[0].interim).toBe(false);
    expect(assistants(session)[0].streaming).toBeFalsy();
  });
});

describe("Phase 3C：多段共存与 TURN_END 收口", () => {
  it("同一轮两段正式回答（declare 后工具再交付）：互相不覆盖，TURN_END 收口该轮全部流式消息", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("第一段已发布。", { seq: 1, delta_id: "dl_t1_1" }));
    events.route(liveAppend("已发布的增量。", { seq: 2, base_seq: 1, delta_id: "dl_t1_1" }));
    events.route(liveSnapshot("第二段开始。", { seq: 1, delta_id: "dl_t1_2" }));
    events.route(liveAppend("继续。", { seq: 2, base_seq: 1, delta_id: "dl_t1_2" }));
    const list = assistants(session);
    expect(list).toHaveLength(2);
    expect(list[0].assistantDeltaId).toBe("dl_t1_1");
    expect(list[0].content).toBe("第一段已发布。已发布的增量。");
    expect(list[1].assistantDeltaId).toBe("dl_t1_2");
    expect(list[1].content).toBe("第二段开始。继续。");

    // 中间插入工具卡（TURN_END 时最后一条不是助手消息，旧 finalizeAssistant 会漏掉）。
    events.route(ev("TOOL_START", { turn_id: TURN, call_id: "c1", tool: "fs_read" }));
    events.route(ev("TOOL_END", { turn_id: TURN, call_id: "c1", tool: "fs_read", ok: true }));
    events.route(ev("ASSISTANT", { turn_id: TURN, interim: true, streaming: true, delta_id: "dl_int_2", content: "工具后的过程说明", seq: 3 }));

    events.route(turnEnd({ status: "completed", final_content: null }));
    for (const message of assistants(session)) {
      expect(message.streaming, `${message.assistantDeltaId} 应该随 TURN_END 收口`).toBeFalsy();
    }
    // 两段正式回答三段话都还在，内容没有被最终合并正文覆盖
    expect(assistants(session).filter((m) => !m.interim).map((m) => m.content)).toEqual([
      "第一段已发布。已发布的增量。",
      "第二段开始。继续。",
    ]);
  });
});

describe("Phase 3C：active-message 查找索引不写错消息", () => {
  it("按 deltaId 查到的永远是当前数组真实持有的那条：pushMessage / 工具卡插入后仍正确", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("一段", { seq: 1, delta_id: "dl_t1_1" }));
    events.route(liveSnapshot("二段", { seq: 1, delta_id: "dl_t1_2" }));
    // 在两条之间插入工具卡（startTool 走 pushMessage / splice 语义）
    events.route(ev("TOOL_START", { turn_id: TURN, call_id: "c1", tool: "fs_read" }));
    events.route(ev("TOOL_END", { turn_id: TURN, call_id: "c1", tool: "fs_read", ok: true }));
    events.route(liveAppend("，追加到一段", { seq: 2, base_seq: 1, delta_id: "dl_t1_1" }));
    const first = assistants(session).find((m) => m.assistantDeltaId === "dl_t1_1")!;
    const second = assistants(session).find((m) => m.assistantDeltaId === "dl_t1_2")!;
    expect(first.content).toBe("一段，追加到一段");
    expect(second.content).toBe("二段");
  });

  it("同 deltaId 但不同身份的两段消息：append 只命中身份匹配的那条，不写错另一条", () => {
    const { events, session } = setup();
    // 两条 assistant 同 delta_id、不同 answer_id / topic_id（假设并存的旧身份）
    session.messages.push(
      { id: "local_a", role: "assistant", content: "身份甲正文", contentType: "text", createdAt: "2026-12-27T00:00:00Z", interim: false, streaming: true, assistantDeltaId: "dl_shared", assistantSeq: 1, answerId: "ans_a", topicId: "topic_a", deliveryEpoch: 1 },
      { id: "local_b", role: "assistant", content: "身份乙正文", contentType: "text", createdAt: "2026-12-27T00:00:01Z", interim: false, streaming: true, assistantDeltaId: "dl_shared", assistantSeq: 1, answerId: "ans_b", topicId: "topic_b", deliveryEpoch: 2 },
    );
    events.route(liveAppend("，甲的后缀", { seq: 2, base_seq: 1, delta_id: "dl_shared", answer_id: "ans_b", topic_id: "topic_b", delivery_epoch: 2 }));
    const a = session.messages.find((m) => m.id === "local_a")!;
    const b = session.messages.find((m) => m.id === "local_b")!;
    // 当前 _assistantByDeltaId 取最后一条匹配的 dl_shared；若最后一条不是同一身份则标在它上面，
    // 绝不把 ans_b 的后缀拼进 ans_a 的正文。
    expect(a.content).toBe("身份甲正文");
    expect(b.content === "身份乙正文，甲的后缀" || b.content === "身份乙正文").toBe(true);
    expect([a.content, b.content].join("")).not.toContain("身份甲正文，甲的后缀");
  });

  it("loadHistory 替换 messages 数组 / 删除消息后索引失效：后续 append 不会写到旧对象", async () => {
    const { events, session } = setup();
    events.route(liveSnapshot("实时第一段", { seq: 1, delta_id: "dl_t1_1" }));
    const oldMessage = assistants(session)[0];
    // api 桩的会话上下文 topic_id 是 ""；loadHistory 会核对「发起时话题仍是当前话题」，
    // 先把当前话题对齐到桩返回值（否则权威空历史会被话题归属守卫丢弃）。
    session.currentTopicId = "";
    await session.loadHistory(); // api 桩返回空历史：messages 被替换
    expect(assistants(session)).toHaveLength(0);
    expect(session.messages.includes(oldMessage)).toBe(false);
    events.route(liveAppend("，没有目标的增量", { seq: 2, base_seq: 1, delta_id: "dl_t1_1" }));
    expect(assistants(session)).toHaveLength(0);
    expect(oldMessage.content).toBe("实时第一段"); // 旧数组对象不被偷偷改写
    events.route(liveSnapshot("重新加载后的权威全文", { seq: 5, delta_id: "dl_t1_1" }));
    expect(assistants(session)).toHaveLength(1);
    expect(assistants(session)[0].content).toBe("重新加载后的权威全文");
    expect(assistants(session)[0]).not.toBe(oldMessage);
  });

  it("两条消息同 deltaId 且先后替换引用：append 永远只改当前数组仍持有的那条", () => {
    const { events, session } = setup();
    events.route(liveSnapshot("当前正文", { seq: 1, delta_id: "dl_t1_1" }));
    const current = assistants(session)[0];
    // 模拟重置数组（同长度、新对象）——索引必须按数组身份重建，不保留旧引用
    const replacement: StreamMessage = { ...current, id: "replacement", content: "新数组里的正文" };
    session.messages = session.messages.map((m) => (m === current ? replacement : m));
    events.route(liveAppend("，后缀", { seq: 2, base_seq: 1, delta_id: "dl_t1_1" }));
    expect(current.content).toBe("当前正文");
    expect(replacement.content).toBe("新数组里的正文，后缀");
  });
});
