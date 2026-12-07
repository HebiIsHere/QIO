/**
 * R29-C 契约 §4：话题审批的**转场身份登记**与**权威事件消费**（frontend/src/stores/boardSwitch.ts）。
 *
 * 只钉行为，不测实现：
 * 1) 登记：批准请求发出前登记一次；缺身份（operation/param/turn）不登记、不臆造；
 * 2) 匹配：只有 origin=topic_operation 且 operation/param/turn 精确匹配、topic 等于目标
 *    （新建时用事件真实 topic 补全）、nav_version 不低于登记依据；
 * 3) 一次消费：同一权威事件只消费一次（重复 / 重放 / 双击不再启动）；
 * 4) 旧 / 别的操作 / 目标不符 / nav 回退 / 同实例 seq 回退 → 清除等待并留在原板（返回 false）；
 * 5) 拒绝 / 过期 / 取消 → 不启动转场；
 * 6) phase / activeRun / complete / cancel / reset 的可断言形状；
 * 7) 不持有板面与导航：本 store 只登记「这次批准」与「这次权威结果」，不写 session anchor。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPinia, setActivePinia } from "pinia";
import {
  BOARD_SWITCH_PHASES,
  boardTransitionRenderer,
  loadBoardTransitionRenderer,
  setBoardTransitionRenderer,
  useBoardSwitchStore,
} from "../boardSwitch";

type Store = ReturnType<typeof useBoardSwitchStore>;

function setup(): Store {
  setActivePinia(createPinia());
  return useBoardSwitchStore();
}

function approval(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    approvalId: "ap-1",
    operationId: "op-1",
    paramVersion: 1,
    turnId: "turn-1",
    fromTopicId: "t1",
    fromBoardId: "b1",
    targetTopicId: "t2",
    baseNavVersion: 7,
    targetTitle: "目标话题",
    ...over,
  };
}

/** 权威 ANCHOR 的 data（后端扁平字段；只列本 store 需要的）。 */
function anchor(over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    origin: "topic_operation",
    operation_id: "op-1",
    param_version: 1,
    turn_id: "turn-1",
    topic_id: "t2",
    nav_version: 7,
    instance_id: "inst-1",
    seq: 1,
    ...over,
  };
}

beforeEach(() => {
  setActivePinia(createPinia());
  setBoardTransitionRenderer(null);
});

afterEach(() => {
  vi.useRealTimers();
  setBoardTransitionRenderer(null);
});

describe("R29-C · 登记（批准请求发出之前）", () => {
  it("登记后进入 awaiting-authority：身份字段来自真实审批，activeRun 仍为空", () => {
    const store = setup();
    const pending = store.registerApproval(approval() as never);

    expect(pending).not.toBeNull();
    expect(store.phase).toBe("awaiting-authority");
    expect(store.activeRun).toBeNull();
    expect(store.pending).toMatchObject({
      approvalId: "ap-1",
      operationId: "op-1",
      paramVersion: 1,
      turnId: "turn-1",
      fromTopicId: "t1",
      fromBoardId: "b1",
      toTopicId: "t2",
      targetTitle: "目标话题",
    });
    expect(store.pending?.expiresAt).toBeGreaterThan(Date.now());
  });

  it("缺操作身份的登记不成立（不伪造 operation/param/turn）", () => {
    const store = setup();
    expect(store.registerApproval(approval({ operationId: "" }) as never)).toBeNull();
    expect(store.registerApproval(approval({ paramVersion: null }) as never)).toBeNull();
    expect(store.registerApproval(approval({ turnId: "" }) as never)).toBeNull();
    expect(store.registerApproval(approval({ approvalId: "" }) as never)).toBeNull();
    expect(store.pending).toBeNull();
    expect(store.phase).toBe("idle");
  });

  it("双击批准只留一条等待：登记以最后一次为准，不产生第二条", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    store.registerApproval(approval({ targetTitle: "目标话题（改名）" }) as never);
    expect(store.phase).toBe("awaiting-authority");
    expect(store.pending?.targetTitle).toBe("目标话题（改名）");
    expect(store.consumeAuthority(anchor() as never)).toBe(true);
    expect(store.pending).toBeNull();
  });
});

describe("R29-C · 权威事件消费（只一次）", () => {
  it("精确匹配后只消费一次，并记录事件里的真实 nav_version", () => {
    const store = setup();
    store.registerApproval(approval() as never);

    expect(store.consumeAuthority(anchor({ nav_version: 8 }) as never)).toBe(true);
    expect(store.pending).toBeNull();
    expect(store.activeRun).toMatchObject({
      operationId: "op-1",
      paramVersion: 1,
      turnId: "turn-1",
      fromTopicId: "t1",
      fromBoardId: "b1",
      toTopicId: "t2",
      navVersion: 8,
    });
    expect(store.phase).toBe("compressing");

    // 重放同一条权威事件：不产生第二次消费，也不重新启动
    const run = store.activeRun;
    expect(store.consumeAuthority(anchor({ nav_version: 8 }) as never)).toBe(false);
    expect(store.activeRun).toBe(run);
  });

  it("新建话题（目标为空）用事件里的真实 topic 补全", () => {
    const store = setup();
    store.registerApproval(approval({ targetTopicId: "", targetTitle: "新话题" }) as never);
    expect(store.consumeAuthority(anchor({ topic_id: "t9" }) as never)).toBe(true);
    expect(store.activeRun?.toTopicId).toBe("t9");
    // 第二个权威事件不再补成另一块板
    expect(store.consumeAuthority(anchor({ topic_id: "t10", seq: 2 }) as never)).toBe(false);
    expect(store.activeRun?.toTopicId).toBe("t9");
  });

  it("改名后批准：同一 approval 的 param_version 推进仍算这一次确认", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(
      store.consumeAuthority(anchor({ param_version: 2, approval_id: "ap-1" }) as never),
    ).toBe(true);
    expect(store.activeRun?.paramVersion).toBe(2);
  });

  it("只有 origin=topic_operation 才接受：手动导航不清等待", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ origin: "manual" }) as never)).toBe(false);
    expect(store.pending).not.toBeNull();
    expect(store.activeRun).toBeNull();
    expect(store.phase).toBe("awaiting-authority");
  });

  it("旧事件（param_version 更低）清除等待并留在原板", () => {
    const store = setup();
    store.registerApproval(approval({ paramVersion: 2 }) as never);
    expect(store.consumeAuthority(anchor({ param_version: 1 }) as never)).toBe(false);
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();
    expect(store.phase).toBe("idle");
  });

  it("别的操作 / 别的轮清除等待（导航代次已经换人）", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ operation_id: "op-2" }) as never)).toBe(false);
    expect(store.pending).toBeNull();
    expect(store.phase).toBe("idle");

    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ turn_id: "turn-2" }) as never)).toBe(false);
    expect(store.pending).toBeNull();
  });

  it("事件话题不等于登记目标：清除等待，不改当前板", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ topic_id: "t3" }) as never)).toBe(false);
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();
  });

  it("nav_version 低于登记依据 → 代次冲突，清除等待", () => {
    const store = setup();
    store.registerApproval(approval({ baseNavVersion: 7 }) as never);
    expect(store.consumeAuthority(anchor({ nav_version: 6 }) as never)).toBe(false);
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();
  });

  it("nav_version 不低于登记依据 → 接受（等于 / 更高都成立）", () => {
    const store = setup();
    store.registerApproval(approval({ baseNavVersion: 7 }) as never);
    expect(store.consumeAuthority(anchor({ nav_version: 9 }) as never)).toBe(true);
  });

  it("同实例 seq 回退 / 重复：先消费过的不再第二次启动", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ seq: 5 }) as never)).toBe(true);
    store.cancel("test");

    // 同一条流位置被重放（同实例、同 seq）：清除等待，不启动
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ seq: 5 }) as never)).toBe(false);
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();

    // 新的一条更高 seq：正常消费
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ seq: 6 }) as never)).toBe(true);
  });

  it("跨实例 seq 不可比：不把新进程的 seq=1 当成回退", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ instance_id: "inst-1", seq: 9 }) as never)).toBe(true);
    store.cancel("test");

    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ instance_id: "inst-2", seq: 1 }) as never)).toBe(true);
  });
});

describe("R29-C · 拒绝 / 过期 / 收口", () => {
  it("拒绝调用 cancel：不留下等待，也不会启动转场", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    store.cancel("rejected");
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();
    expect(store.phase).toBe("idle");
    expect(store.consumeAuthority(anchor() as never)).toBe(false);
  });

  it("cancel 只清指定申请：别的申请还在等待", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    store.cancel("rejected", "ap-other");
    expect(store.pending?.approvalId).toBe("ap-1");
  });

  it("过期后消费失败并清除（不把迟到的权威事件当成功）", () => {
    const store = setup();
    store.registerApproval(approval({ ttlMs: 1000 }) as never);
    const expiry = store.pending?.expiresAt ?? 0;
    expect(store.expire(expiry + 1)).toBe(true);
    expect(store.pending).toBeNull();
    expect(store.phase).toBe("idle");
    expect(store.consumeAuthority(anchor() as never)).toBe(false);
  });

  it("等待超时后到来的权威事件同样不启动", () => {
    vi.useFakeTimers();
    const store = setup();
    store.registerApproval(approval({ ttlMs: 1000 }) as never);
    vi.advanceTimersByTime(5000);
    expect(store.consumeAuthority(anchor() as never)).toBe(false);
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();
  });

  it("complete / cancel / reset 清掉覆盖层状态", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor() as never)).toBe(true);
    store.setPhase("rotating");
    expect(store.phase).toBe("rotating");
    store.complete();
    expect(store.activeRun).toBeNull();
    expect(store.phase).toBe("idle");

    store.registerApproval(approval() as never);
    store.cancel("page_left");
    expect(store.pending).toBeNull();
    expect(store.phase).toBe("idle");

    store.registerApproval(approval() as never);
    store.reset();
    expect(store.pending).toBeNull();
    expect(store.activeRun).toBeNull();
    expect(store.phase).toBe("idle");
    // reset 之后同实例 seq=1 重新可用（测试替身 / 重新登录的同一实例）
    store.registerApproval(approval() as never);
    expect(store.consumeAuthority(anchor({ seq: 1 }) as never)).toBe(true);
  });

  it("phase 只接受契约里的四个非 idle 阶段（其余一律忽略）", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    store.setPhase("compressing");
    // 还没消费权威事件：阶段只跟随登记状态，不被界面写花
    expect(store.phase).toBe("awaiting-authority");
    expect(store.consumeAuthority(anchor() as never)).toBe(true);
    for (const phase of BOARD_SWITCH_PHASES) {
      if (phase === "idle" || phase === "awaiting-authority") continue;
      store.setPhase(phase);
      expect(store.phase).toBe(phase);
    }
    store.setPhase("unknown" as never);
    expect(store.phase).toBe("expanding");
  });

  it("activeRun 只匹配同一个目标话题", () => {
    const store = setup();
    store.registerApproval(approval() as never);
    store.consumeAuthority(anchor() as never);
    expect(store.matchesActiveRun("t2")).toBe(true);
    expect(store.matchesActiveRun(" t2 ")).toBe(true);
    expect(store.matchesActiveRun("t1")).toBe(false);
    expect(store.matchesActiveRun("")).toBe(false);
  });
});

describe("R29-C · 与 D 的转场组件解耦（本分支未交付时安全降级）", () => {
  it("没有 BoardTopicTransition.vue 时渲染器为空，加载不抛错", async () => {
    expect(boardTransitionRenderer()).toBeNull();
    await expect(loadBoardTransitionRenderer()).resolves.toBeNull();
    expect(boardTransitionRenderer()).toBeNull();
  });

  it("可由外部注册渲染器（测试替身 / D 交付后由加载器注册）", async () => {
    const stub = { name: "BoardTopicTransition" };
    setBoardTransitionRenderer(stub as never);
    expect(boardTransitionRenderer()).toBe(stub);
    await expect(loadBoardTransitionRenderer()).resolves.toBe(stub);
    setBoardTransitionRenderer(null);
    expect(boardTransitionRenderer()).toBeNull();
  });
});
