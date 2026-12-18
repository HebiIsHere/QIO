/**
 * Phase 4A1：板级图片资源共享池单元测试（纯对象；可控 Promise / 假时钟，无网络）。
 */
import { describe, expect, it, vi } from "vitest";
import {
  BOARD_IMAGE_HANDOFF_GRACE_MS,
  BOARD_IMAGE_MAX_CONCURRENT_READS,
  BOARD_IMAGE_MAX_CONCURRENT_VERIFICATIONS,
  BOARD_IMAGE_REUSE_FRESH_MS,
  BOARD_IMAGE_SOURCE_BUDGET,
  BOARD_IMAGE_SOURCE_MAX_ENTRIES,
  BoardImagePoolClosedError,
  BoardImagePoolError,
  BoardImageSizeLimitError,
  createBoardImageResourcePool,
  type AcquireBoardImageOptions,
  type BoardImageFetchedContent,
  type BoardImageIdentity,
  type BoardImagePoolStats,
  type BoardImageResourcePool,
  type BoardImageVerification,
  type CreateBoardImageResourcePoolOptions,
} from "../boardImageResourcePool";

type Deferred<T> = { promise: Promise<T>; resolve: (v: T) => void; reject: (e: unknown) => void };
function deferred<T>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}
const flush = () => new Promise<void>((r) => setTimeout(r, 0));

function makeBlob(size: number, tag = "x"): Blob {
  // jsdom Blob accepts string parts; pad to exact size.
  const text = tag.length >= size ? tag.slice(0, size) : tag.padEnd(size, ".");
  return new Blob([text], { type: "image/jpeg" });
}

function fakeRequestOptions(overrides: Partial<AcquireBoardImageOptions> = {}, identity: Partial<BoardImageIdentity> = {}): AcquireBoardImageOptions {
  return {
    identity: { boardId: "b1", attachmentId: "a1", ...identity },
    purpose: "cover",
    priority: "visible",
    ...overrides,
  };
}

function makePool(options: Partial<CreateBoardImageResourcePoolOptions> = {}) {
  const fetchCalls: Array<{ attachmentId: string; signal: AbortSignal }> = [];
  const verifyCalls: Array<{ attachmentId: string; expected: string; signal: AbortSignal }> = [];
  let versionSeq = 0;
  const fetchImpl = vi.fn(async (attachmentId: string, opts: { signal: AbortSignal }): Promise<BoardImageFetchedContent> => {
    fetchCalls.push({ attachmentId, signal: opts.signal });
    versionSeq += 1;
    return { blob: makeBlob(8, "img:" + attachmentId + ":" + versionSeq), contentVersion: "cv-" + attachmentId + "-" + versionSeq };
  });
  const verifyImpl = vi.fn(async (attachmentId: string, expected: string, opts: { signal: AbortSignal }): Promise<BoardImageVerification> => {
    verifyCalls.push({ attachmentId, expected, signal: opts.signal });
    return { unchanged: true, contentVersion: expected };
  });
  const pool = createBoardImageResourcePool({
    boardId: "b1",
    fetchContent: options.fetchContent ?? fetchImpl,
    verifyContent: options.verifyContent ?? verifyImpl,
    resolveAccessScope: options.resolveAccessScope ?? (() => "scope-1"),
    listenWindowEvents: false,
    reuseFreshMs: 0,
    handoffGraceMs: 0,
    ...options,
  });
  return { pool, fetchImpl, verifyImpl, fetchCalls, verifyCalls };
}

describe("Phase 4A1 资源共享池 — 基础常量与身份", () => {
  it("预算/上限/并发默认值符合冻结契约", () => {
    expect(BOARD_IMAGE_SOURCE_BUDGET).toBe(64 * 1024 * 1024);
    expect(BOARD_IMAGE_SOURCE_MAX_ENTRIES).toBe(128);
    expect(BOARD_IMAGE_HANDOFF_GRACE_MS).toBeGreaterThanOrEqual(100);
    expect(BOARD_IMAGE_HANDOFF_GRACE_MS).toBeLessThanOrEqual(200);
    expect(BOARD_IMAGE_REUSE_FRESH_MS).toBeGreaterThan(0);
  });

  it("R01：8 个消费者同时请求同一附件 -> 仅 1 次实际内容读取、8 个独立租约", async () => {
    const gate = deferred<BoardImageFetchedContent>();
    const spy = vi.fn(() => gate.promise);
    const { pool } = makePool({ fetchContent: spy });
    const waiters = Array.from({ length: 8 }, () => pool.acquire(fakeRequestOptions()));
    await flush();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(pool.stats().inflight).toBe(1);
    expect(pool.stats().coalescedJoins).toBe(7);
    gate.resolve({ blob: makeBlob(32, "same"), contentVersion: "cv1" });
    const leases = await Promise.all(waiters);
    expect(leases).toHaveLength(8);
    expect(new Set(leases.map((l) => l.blob)).size).toBe(1);
    expect(pool.stats().fullContentReads).toBe(1);
    expect(pool.stats().contentBytesRead).toBe(32);
    expect(pool.stats().bytes).toBe(32);
    expect(pool.stats().references).toBe(8);
    for (const l of leases) {
      expect(l.bytes).toBe(32);
      expect(l.contentVersion).toBe("cv1");
      expect(l.invalidated).toBe(false);
    }
    for (const l of leases) l.release();
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().bytes).toBe(32);
    pool.dispose();
  });

  it("R02：相同图片重复申请（新鲜窗口内）直接复用，不再读取或校验；过期后先校验再复用", async () => {
    let t = 1000;
    const { pool, fetchImpl, verifyImpl } = makePool({ now: () => t, reuseFreshMs: 300 });
    const a = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(verifyImpl).not.toHaveBeenCalled();
    a.release();
    t += 100; // fresh
    const b = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(verifyImpl).not.toHaveBeenCalled();
    expect(b.blob).toBe(a.blob);
    b.release();
    t += 1000; // stale -> verify then reuse
    const c = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(verifyImpl).toHaveBeenCalledTimes(1);
    expect(verifyImpl.mock.calls[0][1]).toBe("cv-a1-1");
    expect(c.blob).toBe(a.blob);
    expect(pool.stats().validationHits).toBe(1);
    expect(pool.stats().hits).toBe(2); // b 的新鲜命中 + c 的校验命中
    c.release();
    pool.dispose();
  });

  it("R03：两个不同附件不错误共享", async () => {
    const { pool, fetchImpl } = makePool();
    const [x, y] = await Promise.all([
      pool.acquire(fakeRequestOptions({}, { attachmentId: "att_x" })) ,
      pool.acquire(fakeRequestOptions({}, { attachmentId: "att_y" })),
    ]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(x.blob).not.toBe(y.blob);
    expect(x.identity.attachmentId).toBe("att_x");
    expect(y.identity.attachmentId).toBe("att_y");
    x.release(); y.release();
    pool.dispose();
  });

  it("R04：相同附件真实版本变化（verify unchanged=false）-> 重新读取并只保留新内容", async () => {
    let t = 1000;
    let verifyOutcome = true;
    const { pool, fetchImpl, verifyImpl, fetchCalls } = makePool({
      now: () => t,
      reuseFreshMs: 0,
      verifyContent: async (id, expected) => ({ unchanged: verifyOutcome, contentVersion: verifyOutcome ? expected : "cv-new" }),
    });
    const a = await pool.acquire(fakeRequestOptions());
    expect(fetchCalls).toHaveLength(1);
    a.release();
    t += 5000;
    // 第一次 verify 说已变化 -> 自动重新读取
    verifyOutcome = false;
    const b = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(b.blob).not.toBe(a.blob);
    expect(b.contentVersion).not.toBe(a.contentVersion);
    b.release();
    // 新条目可用（新鲜）直接命中
    const c = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(c.blob).toBe(b.blob);
    c.release();
    pool.dispose();
  });

  it("R05：同一附件不同卡片版本 / 无关字段不产生重复读取（身份不含 cardId/card.version/几何/缩放）", async () => {
    const { pool, fetchImpl, verifyCalls } = makePool({ reuseFreshMs: 60000 });
    const a = await pool.acquire(fakeRequestOptions({}, { attachmentId: "att_shared", attachmentVersion: "card-version-1" }));
    a.release();
    const b = await pool.acquire(fakeRequestOptions({}, { attachmentId: "att_shared", attachmentVersion: "card-version-99", sourceRevision: "noise" }));
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(verifyCalls).toHaveLength(0);
    expect(b.blob).toBe(a.blob);
    b.release();
    pool.dispose();
  });

  it("R06：一个消费者取消，其余消费者继续拿到同一结果", async () => {
    const gate = deferred<BoardImageFetchedContent>();
    const spy = vi.fn((_id: string, _opts: { signal: AbortSignal }) => gate.promise);
    const { pool } = makePool({ fetchContent: spy });
    const ac = new AbortController();
    const p1 = pool.acquire(fakeRequestOptions({ signal: ac.signal }));
    const p2 = pool.acquire(fakeRequestOptions());
    const p3 = pool.acquire(fakeRequestOptions());
    await flush();
    ac.abort();
    await expect(p1).rejects.toMatchObject({ name: "AbortError" });
    await flush();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(spy.mock.calls[0][1].signal.aborted).toBe(false);
    gate.resolve({ blob: makeBlob(16), contentVersion: "cv-g" });
    const [l2, l3] = await Promise.all([p2, p3]);
    expect(l2.blob).toBe(l3.blob);
    expect(pool.stats().references).toBe(2);
    l2.release(); l3.release();
    pool.dispose();
  });

  it("R07：所有消费者取消 -> 交接窗口后按规则中止底层共享读取", async () => {
    vi.useFakeTimers();
    try {
      const gate = deferred<BoardImageFetchedContent>();
      const captured: { signal?: AbortSignal } = {};
      const fetchImpl = vi.fn((_id: string, opts: { signal: AbortSignal }) => { captured.signal = opts.signal; return gate.promise; });
      const pool = createBoardImageResourcePool({
        boardId: "b1",
        fetchContent: fetchImpl,
        verifyContent: async () => ({ unchanged: true }),
        resolveAccessScope: () => "s1",
        listenWindowEvents: false,
        handoffGraceMs: 150,
      });
      const c1 = new AbortController();
      const c2 = new AbortController();
      const p1 = pool.acquire(fakeRequestOptions({ signal: c1.signal }));
      const p2 = pool.acquire(fakeRequestOptions({ signal: c2.signal }));
      await vi.advanceTimersByTimeAsync(0);
      expect(fetchImpl).toHaveBeenCalledTimes(1);
      c1.abort();
      await expect(p1).rejects.toMatchObject({ name: "AbortError" });
      await vi.advanceTimersByTimeAsync(80);
      expect(captured.signal?.aborted).toBe(false); // 还有 c2
      c2.abort();
      await expect(p2).rejects.toMatchObject({ name: "AbortError" });
      await vi.advanceTimersByTimeAsync(100); // 仍在交接窗口内
      expect(captured.signal?.aborted).toBe(false);
      await vi.advanceTimersByTimeAsync(80); // 超过 150ms
      expect(captured.signal?.aborted).toBe(true);
      expect(pool.stats().inflight).toBe(0);
      expect(pool.stats().handoffCancelled).toBe(1);
      expect(pool.stats().fullFailures).toBe(0); // 取消不算失败
      pool.dispose();
    } finally {
      vi.useRealTimers();
    }
  });

  it("R08：旧请求晚于新版本返回 -> 旧结果被丢弃，不覆盖新版本", async () => {
    const first = deferred<BoardImageFetchedContent>();
    const second = deferred<BoardImageFetchedContent>();
    let call = 0;
    const fetchImpl = vi.fn((_id: string, _o: { signal: AbortSignal }) => (++call === 1 ? first.promise : second.promise));
    const verifyImpl = vi.fn(async (id: string, expected: string) => ({ unchanged: true, contentVersion: expected }));
    const { pool } = makePool({ fetchContent: fetchImpl, verifyContent: verifyImpl, reuseFreshMs: 0 });
    const pOld = pool.acquire(fakeRequestOptions());
    await flush();
    // 显式使旧内容失效（内容变化）并强制换新
    pool.invalidateAttachment("a1", { reason: "changed", block: false });
    await expect(pOld).rejects.toBeInstanceOf(BoardImagePoolError);
    const pNew = pool.acquire(fakeRequestOptions({ forceRefresh: true }));
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    const newBlob = makeBlob(24, "NEW-CONTENT");
    second.resolve({ blob: newBlob, contentVersion: "cv2" });
    const leaseNew = await pNew;
    expect(leaseNew.blob).toBe(newBlob);
    // 旧请求现在才失败/返回：不得覆盖
    first.resolve({ blob: makeBlob(24, "OLD-CONTENT"), contentVersion: "cv1" });
    await flush();
    const again = await pool.acquire(fakeRequestOptions({ revalidate: true }));
    expect(again.blob).toBe(newBlob);
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().bytes).toBe(24);
    expect(pool.stats().staleDiscarded).toBeGreaterThanOrEqual(1);
    leaseNew.release(); again.release();
    pool.dispose();
  });

  it("R09：首次读取失败（瞬时）后可重试恢复，不永久污染状态", async () => {
    let fail = true;
    const fetchImpl = vi.fn(async () => {
      if (fail) throw new Error("临时后端不可用");
      return { blob: makeBlob(12), contentVersion: "cv-ok" };
    });
    const { pool } = makePool({ fetchContent: fetchImpl });
    await expect(pool.acquire(fakeRequestOptions())).rejects.toThrow(/临时/);
    expect(pool.stats().fullFailures).toBe(1);
    expect(pool.stats().inflight).toBe(0);
    expect(pool.stats().blocked).toBe(0);
    fail = false;
    const lease = await pool.acquire(fakeRequestOptions());
    expect(lease.bytes).toBe(12);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    lease.release();
    pool.dispose();
  });

  it("R10：重复 release 安全，不出现负引用 / 负字节", async () => {
    const { pool } = makePool();
    const lease = await pool.acquire(fakeRequestOptions());
    expect(pool.stats().references).toBe(1);
    lease.release();
    lease.release();
    lease.release();
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().activeBytes).toBe(0);
    expect(pool.stats().bytes).toBe(8);
    expect(pool.stats().released).toBe(1);
    pool.dispose();
    pool.dispose();
    expect(pool.stats().disposed).toBe(true);
  });

  it("R11：超出内存预算 -> 淘汰最久未使用的未使用资源；最近使用保留", async () => {
    const { pool, fetchImpl } = makePool({ budgetBytes: 20 });
    const a = await pool.acquire(fakeRequestOptions({}, { attachmentId: "a" }));
    a.release();
    const b = await pool.acquire(fakeRequestOptions({}, { attachmentId: "b" }));
    b.release();
    expect(pool.stats().entries).toBe(2);
    expect(pool.stats().bytes).toBe(16);
    // 第三个 8 字节 -> 总共 24 > 20：淘汰最久未使用且无消费者的 a
    const c = await pool.acquire(fakeRequestOptions({}, { attachmentId: "c" }));
    expect(pool.stats().evictions).toBe(1);
    expect(pool.stats().entries).toBe(2);
    expect(pool.stats().bytes).toBe(16);
    expect(pool.stats().bytes).toBeLessThanOrEqual(20);
    c.release();
    // a 已淘汰，再次获取需重新读取
    const before = fetchImpl.mock.calls.length;
    const a2 = await pool.acquire(fakeRequestOptions({}, { attachmentId: "a" }));
    expect(fetchImpl.mock.calls.length).toBe(before + 1);
    a2.release();
    pool.dispose();
  });

  it("R12：使用中的资源超过预算 -> 正常显示不提前释放；真实记录超预算与活跃字节", async () => {
    const { pool } = makePool({ budgetBytes: 10 });
    const x = await pool.acquire(fakeRequestOptions({}, { attachmentId: "x" }));
    const y = await pool.acquire(fakeRequestOptions({}, { attachmentId: "y" }));
    expect(x.bytes + y.bytes).toBe(16);
    expect(pool.stats().activeBytes).toBe(16);
    expect(pool.stats().overBudget).toBe(true);
    expect(pool.stats().overBudgetPeakActiveBytes).toBe(16);
    expect(pool.stats().evictions).toBe(0);
    expect(x.invalidated).toBe(false);
    expect(y.invalidated).toBe(false);
    // 仍在有效使用：再次 acquire 命中，不破坏当前显示
    const x2 = await pool.acquire(fakeRequestOptions({}, { attachmentId: "x" }));
    expect(x2.blob).toBe(x.blob);
    x2.release();
    x.release(); y.release();
    pool.dispose();
  });

  it("R13：dispose 后旧请求完成 -> 不重新发布资源；后续 acquire 被拒绝", async () => {
    const gate = deferred<BoardImageFetchedContent>();
    const { pool } = makePool({ fetchContent: () => gate.promise });
    const p = pool.acquire(fakeRequestOptions());
    await flush();
    pool.dispose();
    await expect(p).rejects.toBeInstanceOf(BoardImagePoolClosedError);
    gate.resolve({ blob: makeBlob(8), contentVersion: "cv-late" });
    await flush();
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().bytes).toBe(0);
    expect(pool.stats().inflight).toBe(0);
    await expect(pool.acquire(fakeRequestOptions())).rejects.toBeInstanceOf(BoardImagePoolClosedError);
  });

  it("R14：元数据大小不可信，真实 blob.size 决定限制与预算", async () => {
    const fetchImpl = vi.fn(async () => ({ blob: makeBlob(40, "real"), contentVersion: "cv-real", bytes: 1 } as unknown as BoardImageFetchedContent));
    const { pool } = makePool({ fetchContent: fetchImpl, budgetBytes: 20 });
    // 超单消费者上限：拒绝并且不保留
    await expect(pool.acquire(fakeRequestOptions({ sizeLimitBytes: 24 }))).rejects.toBeInstanceOf(BoardImageSizeLimitError);
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().bytes).toBe(0);
    expect(pool.stats().contentBytesRead).toBe(40);
    // 大图超预算：使用中的短租约正常返回，但绝不长期保留（结束后即释放）
    const lease = await pool.acquire(fakeRequestOptions());
    expect(lease.bytes).toBe(40);
    expect(lease.invalidated).toBe(false);
    expect(pool.stats().activeBytes).toBe(40);
    lease.release();
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().bytes).toBe(0);
    expect(pool.stats().activeBytes).toBe(0);
    // 结束后不再复用：下一次必须重新读取
    const again = await pool.acquire(fakeRequestOptions());
    expect(again.blob).not.toBe(lease.blob);
    expect(pool.stats().fullContentReads).toBe(3);
    again.release();
  });

  it("R15：异步访问范围解析 / 校验等待期间并发申请不创建重复请求", async () => {
    const scopeGate = deferred<string>();
    const verifyGate = deferred<BoardImageVerification>();
    let t = 1000;
    let scopeCalls = 0;
    const fetchSpy = vi.fn(async (attachmentId: string) => ({ blob: makeBlob(8, "img:" + attachmentId), contentVersion: "cv-a1-1" }));
    const verifySpy = vi.fn(() => verifyGate.promise);
    const pool = createBoardImageResourcePool({
      boardId: "b1",
      fetchContent: fetchSpy,
      verifyContent: verifySpy,
      resolveAccessScope: () => { scopeCalls += 1; return scopeGate.promise; },
      now: () => t,
      reuseFreshMs: 0,
      handoffGraceMs: 0,
      listenWindowEvents: false,
    });
    const first = Array.from({ length: 6 }, () => pool.acquire(fakeRequestOptions()));
    await flush();
    scopeGate.resolve("scope-1");
    const leases = await Promise.all(first);
    expect(scopeCalls).toBeGreaterThanOrEqual(1);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(new Set(leases.map((l) => l.blob)).size).toBe(1);
    for (const l of leases) l.release();
    t += 10000;
    // 过期后 5 个并发都需 verify：只能有 1 个校验任务
    const verifyWaiters = Array.from({ length: 5 }, () => pool.acquire(fakeRequestOptions()));
    await flush();
    await flush();
    expect(verifySpy).toHaveBeenCalledTimes(1);
    expect(pool.stats().verifying).toBe(1);
    verifyGate.resolve({ unchanged: true, contentVersion: "cv-a1-1" });
    const reLeases = await Promise.all(verifyWaiters);
    expect(verifySpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(new Set(reLeases.map((l) => l.blob)).size).toBe(1);
    for (const l of reLeases) l.release();
    pool.dispose();
  });
});

describe("Phase 4A1 资源共享池 — 失效、权限边界、生命周期", () => {
  it("终态 403/404/409(approval) 写入 blocked：不再触碰网络，显式 retryAttachment 后恢复", async () => {
    for (const [status, expectName, expectCalls] of [[403, "auth", 1], [404, "missing", 1], [409, "approval", 1]] as const) {
      const err = Object.assign(new Error("status " + status), { status, name: "AttachmentRequestError", ...(status === 409 ? { code: "pending_approval", detail: "需要用户批准" } : {}) });
      const fetchImpl = vi.fn(async () => { throw err; });
      const { pool } = makePool({ fetchContent: fetchImpl });
      const listener = vi.fn();
      pool.subscribeInvalidated(listener);
      await expect(pool.acquire(fakeRequestOptions())).rejects.toThrow();
      expect(pool.stats().blocked).toBe(1);
      await expect(pool.acquire(fakeRequestOptions())).rejects.toThrow();
      expect(listener).toHaveBeenCalledTimes(1);
      expect(fetchImpl).toHaveBeenCalledTimes(expectCalls);
      expect(listener).toHaveBeenCalled();
      expect(listener.mock.calls[0][0]).toEqual({ attachmentId: "a1", reason: expectName, target: "attachment" });
      pool.retryAttachment("a1");
      expect(pool.stats().blocked).toBe(0);
      // 恢复后允许再次尝试
      await expect(pool.acquire(fakeRequestOptions())).rejects.toThrow();
      expect(fetchImpl).toHaveBeenCalledTimes(2);
      pool.dispose();
    }
  });

  it("详情显式打开（purpose=detail / revalidate）即使新鲜也先校验权限与版本", async () => {
    const { pool, fetchImpl, verifyImpl } = makePool({ reuseFreshMs: 60000 });
    const cover = await pool.acquire(fakeRequestOptions({ purpose: "cover" }));
    cover.release();
    expect(verifyImpl).not.toHaveBeenCalled();
    const detail = await pool.acquire(fakeRequestOptions({ purpose: "detail", priority: "interactive" }));
    expect(verifyImpl).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(detail.blob).toBe(cover.blob);
    detail.release();
    pool.dispose();
  });

  it("校验拒绝（403 / approval）时清掉旧内容并阻塞；已持有租约被标记失效可读；不自动重试", async () => {
    let deny = false;
    const { pool, fetchImpl } = makePool({
      reuseFreshMs: 0,
      verifyContent: async (id, expected) => {
        if (deny) throw Object.assign(new Error("403 拒绝"), { status: 403, name: "AttachmentRequestError" });
        return { unchanged: true, contentVersion: expected };
      },
    });
    // 先用原图渲染（持有租约）
    const gateLease = await pool.acquire(fakeRequestOptions({ purpose: "detail" }));
    const coverLease = await pool.acquire(fakeRequestOptions({ purpose: "cover" }));
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const invalidated = vi.fn();
    coverLease.subscribeInvalidated(invalidated);
    deny = true;
    // 新的详情申请触发校验 -> 403：旧条目/旧租约全部失效并阻塞
    await expect(pool.acquire(fakeRequestOptions({ purpose: "detail" }))).rejects.toThrow(/403/);
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().blocked).toBe(1);
    expect(coverLease.invalidated).toBe(true);
    expect(gateLease.invalidated).toBe(true);
    expect(invalidated).toHaveBeenCalledWith("auth");
    // 被拒绝的新申请不再触发任何网络读取：只发生校验请求，不出现额外内容读取
    const before = fetchImpl.mock.calls.length;
    await expect(pool.acquire(fakeRequestOptions({ purpose: "detail" }))).rejects.toThrow();
    expect(fetchImpl.mock.calls.length).toBe(before);
    coverLease.release(); gateLease.release();
    pool.dispose();
  });

  it("invalidateAttachment(deleted) 使缓存、在途读取、活跃租约、明细订阅全部失效；重新 acquire 不返回旧内容", async () => {
    const { pool, fetchImpl } = makePool({ reuseFreshMs: 600000 });
    const lease = await pool.acquire(fakeRequestOptions());
    const leaseCb = vi.fn();
    lease.subscribeInvalidated(leaseCb);
    const poolCb = vi.fn();
    pool.subscribeInvalidated(poolCb);
    pool.invalidateAttachment("a1", { reason: "deleted", block: true });
    expect(lease.invalidated).toBe(true);
    expect(leaseCb).toHaveBeenCalledWith("deleted");
    expect(poolCb).toHaveBeenCalledWith({ attachmentId: "a1", reason: "deleted", target: "attachment" });
expect(poolCb).toHaveBeenCalledTimes(1);
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().activeBytes).toBe(0); // 资源已失效，不再算可复用/活跃持有
    expect(pool.stats().blocked).toBe(1);
    const before = fetchImpl.mock.calls.length;
    await expect(pool.acquire(fakeRequestOptions())).rejects.toThrow(/删除|无法访问/);
    expect(fetchImpl.mock.calls.length).toBe(before);
    lease.release();
    expect(pool.stats().references).toBe(0);
    pool.dispose();
  });

  it("只失效目标附件：删除引用同一图片的卡片 A 后，B 仍正常（按消费者各自 release，共享条目保留）", async () => {
    const { pool, fetchImpl } = makePool({ reuseFreshMs: 60000 });
    const cardA = await pool.acquire(fakeRequestOptions({}, { attachmentId: "shared_img" }));
    const cardB = await pool.acquire(fakeRequestOptions({}, { attachmentId: "shared_img" }));
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(pool.stats().references).toBe(2);
    cardA.release();
    expect(pool.stats().references).toBe(1);
    expect(cardB.invalidated).toBe(false);
    cardB.release();
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().entries).toBe(1); // 仍可短期复用
    const again = await pool.acquire(fakeRequestOptions({}, { attachmentId: "shared_img" }));
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    again.release();
    pool.dispose();
  });

  it("关闭保护区：一次性无效校验 / 过期 scope 失效全部资源，不允许跨权限范围复用", async () => {
    let scope = "user-A-session-1";
    const { pool, fetchImpl } = makePool({ resolveAccessScope: () => scope, reuseFreshMs: 600000 });
    const l1 = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const cb = vi.fn();
    pool.subscribeInvalidated(cb);
    scope = "user-B-session-2";
    const l2 = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(2); // 不能复用 A 的字节
    expect(l1.invalidated).toBe(true);
    expect(l2.blob).not.toBe(l1.blob);
    expect(l2.invalidated).toBe(false);
    expect(cb.mock.calls).toEqual([[{ attachmentId: "", reason: "scope", target: "scope" }]]);
    l1.release(); l2.release();
    pool.dispose();
  });

  it("身份键不含认证令牌：架空 accessScope 值不会出现在 stats 或错误文案中", async () => {
    const secret = "Bearer sk-super-secret-token-value";
    const { pool } = makePool({ resolveAccessScope: () => "opaque-scope-7f3a" });
    const lease = await pool.acquire(fakeRequestOptions());
    const snapshot = JSON.stringify(pool.stats());
    expect(snapshot).not.toContain("opaque-scope-7f3a");
    expect(snapshot).not.toContain(secret);
    expect(JSON.stringify(lease.identity)).not.toContain(secret);
    lease.release();
    pool.dispose();
  });

  it("不同板面不得共享：池带 boardId 时拒绝其它板的 acquire；换板 invalidateBoard 释放旧资源", async () => {
    const { pool, fetchImpl } = makePool({ reuseFreshMs: 600000 });
    await expect(pool.acquire(fakeRequestOptions({ identity: { boardId: "other-board", attachmentId: "a1" } }))).rejects.toMatchObject({ code: "board_mismatch" });
    const lease = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    const cb = vi.fn();
    pool.subscribeInvalidated(cb);
    pool.invalidateBoard("b1");
    expect(lease.invalidated).toBe(true);
    expect(pool.stats().entries).toBe(0);
    const next = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(next.blob).not.toBe(lease.blob);
    expect(cb.mock.calls).toEqual([[{ attachmentId: "", reason: "board", target: "board" }]]);
    lease.release(); next.release();
    pool.dispose();
  });

  it("window 失效事件：删除终态阻塞、relocated 只清内容不阻塞并允许重取", async () => {
    const { pool, fetchImpl } = makePool({ reuseFreshMs: 600000, listenWindowEvents: true });
    const lease = await pool.acquire(fakeRequestOptions({}, { attachmentId: "att-window" }));
    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att-window", reason: "relocated" } }));
    expect(lease.invalidated).toBe(true);
    expect(pool.stats().blocked).toBe(0);
    lease.release();
    const next = await pool.acquire(fakeRequestOptions({}, { attachmentId: "att-window" }));
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(next.invalidated).toBe(false);
    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att-window", reason: "deleted" } }));
    expect(next.invalidated).toBe(true);
    expect(pool.stats().blocked).toBe(1);
    next.release();
    await expect(pool.acquire(fakeRequestOptions({}, { attachmentId: "att-window" }))).rejects.toThrow();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    pool.dispose();
    // dispose 后不再响应事件
    window.dispatchEvent(new CustomEvent("qio:attachment-resource-invalidated", { detail: { attachmentId: "att-window", reason: "deleted" } }));
    expect(pool.stats().disposed).toBe(true);
  });

  it("无 contentVersion 的响应只合并并发、不长期保留（无法证明内容仍然有效时不复用）", async () => {
    const fetchImpl = vi.fn(async () => ({ blob: makeBlob(10), contentVersion: "" }));
    const { pool } = makePool({ fetchContent: fetchImpl, reuseFreshMs: 600000 });
    const a = await pool.acquire(fakeRequestOptions());
    a.release();
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().bytes).toBe(0);
    const b = await pool.acquire(fakeRequestOptions());
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(b.blob).not.toBe(a.blob);
    b.release();
    pool.dispose();
  });

  it("stats 为事实计数（hits/misses/reads/bytes/coalesced），不因共享重复累计占用字节", async () => {
    const { pool } = makePool({ reuseFreshMs: 600000 });
    const xs = await Promise.all([pool.acquire(fakeRequestOptions()), pool.acquire(fakeRequestOptions()), pool.acquire(fakeRequestOptions())]);
    const s1: BoardImagePoolStats = pool.stats();
    expect(s1.fullContentReads).toBe(1);
    expect(s1.bytes).toBe(8);
    expect(s1.references).toBe(3);
    expect(s1.contentBytesRead).toBe(8);
    for (const x of xs) x.release();
    const s2 = pool.stats();
    expect(s2.references).toBe(0);
    expect(s2.bytes).toBe(8);
    pool.dispose();
  });
});

describe("Phase 4A1 资源共享池 — 补充边界（并发上限/优先级/注入定时器/forceRefresh/校验并发/事件/隔离）", () => {
  it("冻结默认值精确匹配契约，且 stats 暴露契约要求的全部计数字段", () => {
    expect(BOARD_IMAGE_SOURCE_BUDGET).toBe(64 * 1024 * 1024);
    expect(BOARD_IMAGE_SOURCE_MAX_ENTRIES).toBe(128);
    expect(BOARD_IMAGE_MAX_CONCURRENT_READS).toBe(2);
    expect(BOARD_IMAGE_MAX_CONCURRENT_VERIFICATIONS).toBe(2);
    expect(BOARD_IMAGE_HANDOFF_GRACE_MS).toBe(150);
    expect(BOARD_IMAGE_REUSE_FRESH_MS).toBe(300);
    const { pool } = makePool();
    const s = pool.stats() as unknown as Record<string, unknown>;
    for (const key of [
      "entries", "bytes", "activeEntries", "activeBytes", "references", "inflight", "queued", "verifying",
      "hits", "misses", "fullContentReads", "coalescedJoins", "validations", "validationHits", "validationChanged",
      "evictions", "invalidations", "blocked", "released", "handoffCancelled",
    ]) {
      expect(typeof s[key], "stats." + key).toBe("number");
    }
    expect(typeof s.overBudget).toBe("boolean");
    expect(s.overBudget).toBe(false);
    expect(typeof s.disposed).toBe("boolean");
    expect(s.disposed).toBe(false);
    pool.dispose();
  });

  it("读取并发上限 2 + 优先级：interactive 先于 visible 先于 buffer，空出读取槽后按优先级启动", async () => {
    const gates = new Map<string, Deferred<BoardImageFetchedContent>>();
    const order: string[] = [];
    const fetchImpl = vi.fn((id: string, _o: { signal: AbortSignal }) => {
      order.push(id);
      const d = deferred<BoardImageFetchedContent>();
      gates.set(id, d);
      return d.promise;
    });
    const { pool } = makePool({ fetchContent: fetchImpl, reuseFreshMs: 600000, maxConcurrentReads: 2 });
    const pA = pool.acquire(fakeRequestOptions({ priority: "interactive" }, { attachmentId: "a" }));
    const pB = pool.acquire(fakeRequestOptions({ priority: "interactive" }, { attachmentId: "b" }));
    await flush();
    expect(order).toEqual(["a", "b"]); // 默认上限 2：两个都被接收
    const pC = pool.acquire(fakeRequestOptions({ priority: "buffer" }, { attachmentId: "c" }));
    await flush();
    const pD = pool.acquire(fakeRequestOptions({ priority: "visible" }, { attachmentId: "d" }));
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(pool.stats().inflight).toBe(4);
    expect(pool.stats().queued).toBe(2);
    gates.get("a")!.resolve({ blob: makeBlob(8, "a"), contentVersion: "cv-a" });
    const la = await pA;
    await flush();
    expect(order).toEqual(["a", "b", "d"]); // visible 越过先排队的 buffer
    expect(pool.stats().queued).toBe(1);
    gates.get("d")!.resolve({ blob: makeBlob(8, "d"), contentVersion: "cv-d" });
    const ld = await pD;
    await flush();
    expect(order).toEqual(["a", "b", "d", "c"]);
    gates.get("b")!.resolve({ blob: makeBlob(8, "b"), contentVersion: "cv-b" });
    gates.get("c")!.resolve({ blob: makeBlob(8, "c"), contentVersion: "cv-c" });
    const [lb, lc] = await Promise.all([pB, pC]);
    expect(pool.stats().fullContentReads).toBe(4);
    expect(pool.stats().inflight).toBe(0);
    expect(pool.stats().queued).toBe(0);
    for (const l of [la, lb, lc, ld]) l.release();
    pool.dispose();
  });

  it("maxEntries 超限：淘汰最久未使用的未持有条目；新鲜命中会刷新 LRU 次序", async () => {
    const { pool, fetchImpl } = makePool({ maxEntries: 2, reuseFreshMs: 600000 });
    const a = await pool.acquire(fakeRequestOptions({}, { attachmentId: "a" }));
    a.release();
    const b = await pool.acquire(fakeRequestOptions({}, { attachmentId: "b" }));
    b.release();
    expect(pool.stats().entries).toBe(2);
    const aHit = await pool.acquire(fakeRequestOptions({}, { attachmentId: "a" }));
    expect(aHit.blob).toBe(a.blob);
    aHit.release();
    const c = await pool.acquire(fakeRequestOptions({}, { attachmentId: "c" }));
    c.release();
    expect(pool.stats().entries).toBe(2);
    expect(pool.stats().evictions).toBe(1);
    expect(fetchImpl).toHaveBeenCalledTimes(3);
    // b 最久未用被淘汰；再次获取必须重读
    const b2 = await pool.acquire(fakeRequestOptions({}, { attachmentId: "b" }));
    expect(fetchImpl).toHaveBeenCalledTimes(4);
    b2.release();
    expect(pool.stats().entries).toBe(2);
    pool.dispose();
  });

  it("forceRefresh 跳过新鲜缓存重新读取：旧租约继续有效，新内容替换缓存且旧租约 release 不误删新条目", async () => {
    const { pool, fetchImpl, verifyImpl } = makePool({ reuseFreshMs: 600000 });
    const oldLease = await pool.acquire(fakeRequestOptions());
    const cb = vi.fn();
    oldLease.subscribeInvalidated(cb);
    const freshLease = await pool.acquire(fakeRequestOptions({ forceRefresh: true }));
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(verifyImpl).not.toHaveBeenCalled();
    expect(freshLease.blob).not.toBe(oldLease.blob);
    expect(oldLease.invalidated).toBe(false); // 已显示的旧资源不被强制打断
    expect(cb).not.toHaveBeenCalled();
    expect(pool.stats().entries).toBe(1);
    expect(pool.stats().bytes).toBe(freshLease.bytes);
    oldLease.release();
    expect(pool.stats().entries).toBe(1);
    const hit = await pool.acquire(fakeRequestOptions());
    expect(hit.blob).toBe(freshLease.blob);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    hit.release();
    freshLease.release();
    pool.dispose();
  });

  it("注入定时器：交接窗口内新消费者加入取消定时器并复用同一次读取；窗口超时才中止底层并清理在途", async () => {
    type Handle = { fn: () => void; ms: number; cancelled: boolean };
    const timers: Handle[] = [];
    const scheduleTimer = (fn: () => void, ms: number): unknown => {
      const h: Handle = { fn, ms, cancelled: false };
      timers.push(h);
      return h;
    };
    const cancelTimer = (h: unknown): void => {
      (h as Handle).cancelled = true;
    };
    const signals: AbortSignal[] = [];
    const gates = [deferred<BoardImageFetchedContent>(), deferred<BoardImageFetchedContent>()];
    let call = 0;
    const fetchImpl = vi.fn((_id: string, o: { signal: AbortSignal }) => {
      signals.push(o.signal);
      return gates[call++].promise;
    });
    const pool = createBoardImageResourcePool({
      boardId: "b1",
      fetchContent: fetchImpl,
      verifyContent: async (id: string, expected: string) => ({ unchanged: true, contentVersion: expected }),
      resolveAccessScope: () => "s1",
      listenWindowEvents: false,
      handoffGraceMs: 150,
      reuseFreshMs: 600000,
      scheduleTimer,
      cancelTimer,
    });
    const c1 = new AbortController();
    const p1 = pool.acquire(fakeRequestOptions({ signal: c1.signal }));
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(timers).toHaveLength(0); // 还有消费者时不启动交接定时器
    c1.abort();
    await expect(p1).rejects.toMatchObject({ name: "AbortError" });
    expect(timers).toHaveLength(1);
    expect(timers[0].ms).toBe(150);
    // 交接窗口内新消费者加入：取消定时器、复用同一次底层读取
    const p2 = pool.acquire(fakeRequestOptions());
    await flush();
    expect(timers[0].cancelled).toBe(true);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(signals[0].aborted).toBe(false);
    gates[0].resolve({ blob: makeBlob(8, "handoff"), contentVersion: "cv-h" });
    const l2 = await p2;
    expect(l2.blob.size).toBe(8);
    expect(l2.invalidated).toBe(false);
    expect(pool.stats().entries).toBe(1);
    l2.release();
    // 第二轮：所有消费者离开且窗口过期 -> 按注入定时器中止底层、移除 inflight
    const c3 = new AbortController();
    const p3 = pool.acquire(fakeRequestOptions({ signal: c3.signal }, { attachmentId: "a2" }));
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    c3.abort();
    await expect(p3).rejects.toMatchObject({ name: "AbortError" });
    expect(timers).toHaveLength(2);
    expect(timers[1].ms).toBe(150);
    expect(timers[1].cancelled).toBe(false);
    timers[1].fn();
    expect(signals[1].aborted).toBe(true);
    expect(pool.stats().inflight).toBe(0);
    expect(pool.stats().handoffCancelled).toBe(1);
    expect(pool.stats().cancelledRequests).toBe(1);
    expect(pool.stats().fullFailures).toBe(0); // 交接取消不算失败
    gates[1].resolve({ blob: makeBlob(8, "late"), contentVersion: "cv-late" });
    await flush();
    expect(pool.stats().entries).toBe(1); // 迟到的取消请求结果不发布
    expect(pool.stats().bytes).toBe(8);
    expect(pool.stats().handoffCancelled).toBe(1);
    pool.dispose();
  });

  it("新鲜窗口边界：now-verifiedAt === reuseFreshMs 直接命中；多 1ms 触发校验；校验成功后刷新计时", async () => {
    let t = 5000;
    const { pool, fetchImpl, verifyImpl } = makePool({ now: () => t, reuseFreshMs: 300 });
    const a = await pool.acquire(fakeRequestOptions());
    a.release();
    t += 300;
    const b = await pool.acquire(fakeRequestOptions());
    expect(b.blob).toBe(a.blob);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(verifyImpl).not.toHaveBeenCalled();
    b.release();
    t += 1; // 距 verifiedAt 301ms > 300ms -> 过期
    const c = await pool.acquire(fakeRequestOptions());
    expect(verifyImpl).toHaveBeenCalledTimes(1);
    expect(verifyImpl.mock.calls[0][1]).toBe("cv-a1-1");
    expect(c.blob).toBe(a.blob);
    c.release();
    t += 300; // 校验成功刷新 verifiedAt 后，边界内再次直接命中
    const d = await pool.acquire(fakeRequestOptions());
    expect(verifyImpl).toHaveBeenCalledTimes(1);
    expect(d.blob).toBe(a.blob);
    expect(pool.stats().hits).toBe(3);
    expect(pool.stats().validationHits).toBe(1);
    d.release();
    pool.dispose();
  });

  it("verify 瞬时失败：拒绝等待者、保留旧条目且不阻塞；下一次 acquire 重新校验并成功复用", async () => {
    let t = 1000;
    let mode: "ok" | "net" = "ok";
    const verifySpy = vi.fn(async (id: string, expected: string) => {
      if (mode === "net") throw new Error("网络抖动");
      return { unchanged: true, contentVersion: expected };
    });
    const { pool, fetchImpl } = makePool({
      now: () => t,
      reuseFreshMs: 0,
      verifyContent: verifySpy,
    });
    const first = await pool.acquire(fakeRequestOptions());
    first.release();
    t += 500;
    mode = "net";
    await expect(pool.acquire(fakeRequestOptions())).rejects.toThrow(/网络抖动/);
    expect(pool.stats().entries).toBe(1); // 未证实内容变化，旧条目保留
    expect(pool.stats().blocked).toBe(0);
    expect(pool.stats().inflight).toBe(0);
    expect(pool.stats().verifying).toBe(0);
    expect(pool.stats().fullContentReads).toBe(1);
    mode = "ok";
    const again = await pool.acquire(fakeRequestOptions());
    expect(again.blob).toBe(first.blob);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(verifySpy).toHaveBeenCalledTimes(2);
    expect(pool.stats().validationHits).toBe(1);
    expect(pool.stats().validations).toBe(2);
    again.release();
    pool.dispose();
  });

  it("R04 补充：verify 发现内容变化 -> 池订阅方与旧租约收到 reason=changed（不阻塞），等待者重新读取新内容", async () => {
    let t = 1000;
    const verifySpy = vi.fn(async () => ({ unchanged: false, contentVersion: "cv-new" }));
    const { pool, fetchImpl } = makePool({
      now: () => t,
      reuseFreshMs: 0,
      verifyContent: verifySpy,
    });
    const oldLease = await pool.acquire(fakeRequestOptions());
    const leaseCb = vi.fn();
    oldLease.subscribeInvalidated(leaseCb);
    const poolCb = vi.fn();
    pool.subscribeInvalidated(poolCb);
    t += 1000;
    const fresh = await pool.acquire(fakeRequestOptions());
    expect(verifySpy).toHaveBeenCalledTimes(1);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(oldLease.invalidated).toBe(true);
    expect(leaseCb).toHaveBeenCalledWith("changed");
    expect(poolCb.mock.calls).toEqual([[{ attachmentId: "a1", reason: "changed", target: "attachment" }]]);
    expect(pool.stats().blocked).toBe(0); // changed 不阻塞
    expect(pool.stats().validationChanged).toBe(1);
    expect(fresh.blob).not.toBe(oldLease.blob);
    expect(fresh.contentVersion).not.toBe(oldLease.contentVersion);
    expect(pool.stats().entries).toBe(1);
    oldLease.release();
    // 未阻塞：新条目立即命中（同一注入时钟，窗口内）
    const next = await pool.acquire(fakeRequestOptions());
    expect(next.blob).toBe(fresh.blob);
    expect(verifySpy).toHaveBeenCalledTimes(1);
    next.release();
    fresh.release();
    pool.dispose();
  });

  it("verify 并发上限 2：第三个校验排队，空出槽位后才启动；结果对各自等待者共享", async () => {
    let t = 1000;
    const verifyGates = new Map<string, Deferred<BoardImageVerification>>();
    const verifyImpl = vi.fn((id: string, _expected: string) => {
      const d = deferred<BoardImageVerification>();
      verifyGates.set(id, d);
      return d.promise;
    });
    const fetchImpl = vi.fn(async (id: string) => ({ blob: makeBlob(8, "v-" + id), contentVersion: "cv-" + id }));
    const pool = createBoardImageResourcePool({
      boardId: "b1",
      fetchContent: fetchImpl,
      verifyContent: verifyImpl,
      resolveAccessScope: () => "s",
      now: () => t,
      reuseFreshMs: 0,
      listenWindowEvents: false,
      maxConcurrentVerifications: 2,
    });
    const pre = await Promise.all(["a", "b", "c"].map((id) => pool.acquire(fakeRequestOptions({}, { attachmentId: id }))));
    for (const l of pre) l.release();
    expect(fetchImpl).toHaveBeenCalledTimes(3);
    t += 500; // 三条均过期
    const reqs = [
      pool.acquire(fakeRequestOptions({ purpose: "detail" }, { attachmentId: "a" })),
      pool.acquire(fakeRequestOptions({ purpose: "detail" }, { attachmentId: "b" })),
      pool.acquire(fakeRequestOptions({ purpose: "detail" }, { attachmentId: "c" })),
    ];
    await flush();
    await flush();
    const started = [...verifyGates.keys()];
    expect(started).toHaveLength(2); // 并发上限 2
    expect(pool.stats().verifying).toBe(3); // 2 个运行 + 1 个排队
    const pending = ["a", "b", "c"].find((id) => !verifyGates.has(id))!;
    expect(typeof pending).toBe("string");
    const [firstId, secondId] = started;
    verifyGates.get(firstId)!.resolve({ unchanged: true, contentVersion: "cv-" + firstId });
    await flush();
    await flush();
    expect(verifyImpl).toHaveBeenCalledTimes(3); // 空出槽位后才启动第三个
    expect(verifyGates.has(pending)).toBe(true);
    verifyGates.get(secondId)!.resolve({ unchanged: true, contentVersion: "cv-" + secondId });
    verifyGates.get(pending)!.resolve({ unchanged: true, contentVersion: "cv-" + pending });
    const [la, lb, lc] = await Promise.all(reqs);
    expect(la.blob).toBe(pre[0].blob);
    expect(lb.blob).toBe(pre[1].blob);
    expect(lc.blob).toBe(pre[2].blob);
    expect(pool.stats().validationHits).toBe(3);
    expect(pool.stats().fullContentReads).toBe(3);
    expect(pool.stats().verifying).toBe(0);
    la.release();
    lb.release();
    lc.release();
    pool.dispose();
  });

  it("verify 终态 404 / 非 approval 的 409 归类 missing：失效并阻塞；retryAttachment 后恢复", async () => {
    for (const [status, detail] of [[404, "not found"], [409, "source missing"]] as const) {
      let fail = true;
      const err = Object.assign(new Error("verify " + status + " " + detail), { status, name: "AttachmentRequestError", detail });
      const fetchImpl = vi.fn(async (id: string) => ({ blob: makeBlob(8, "rv-" + id), contentVersion: "cv-rv" }));
      const { pool } = makePool({
        fetchContent: fetchImpl,
        reuseFreshMs: 600000,
        verifyContent: async (id, expected) => {
          if (fail) throw err;
          return { unchanged: true, contentVersion: expected };
        },
      });
      const cover = await pool.acquire(fakeRequestOptions());
      const poolCb = vi.fn();
      pool.subscribeInvalidated(poolCb);
      await expect(pool.acquire(fakeRequestOptions({ purpose: "detail" }))).rejects.toBe(err);
      expect(pool.stats().entries).toBe(0);
      expect(pool.stats().blocked).toBe(1);
      expect(cover.invalidated).toBe(true);
      expect(poolCb).toHaveBeenCalledWith({ attachmentId: "a1", reason: "missing", target: "attachment" });
expect(poolCb).toHaveBeenCalledTimes(1);
      const reads = fetchImpl.mock.calls.length;
      await expect(pool.acquire(fakeRequestOptions())).rejects.toBe(err); // 阻塞期间不再触网
      expect(fetchImpl.mock.calls.length).toBe(reads);
      pool.retryAttachment("a1");
      expect(pool.stats().blocked).toBe(0);
      fail = false;
      const again = await pool.acquire(fakeRequestOptions());
      expect(again.blob.size).toBe(8);
      expect(fetchImpl.mock.calls.length).toBe(reads + 1);
      cover.release();
      again.release();
      pool.dispose();
    }
  });

  it("终态 401 / 非 pending 的 409（fetch 阶段）归类 auth / missing 并阻塞；retryAttachment 清除墓碑", async () => {
    for (const [status, expectReason] of [[401, "auth"], [409, "missing"]] as const) {
      const err = Object.assign(new Error("status " + status), { status, name: "AttachmentRequestError" });
      const fetchImpl = vi.fn(async () => { throw err; });
      const { pool } = makePool({ fetchContent: fetchImpl });
      const cb = vi.fn();
      pool.subscribeInvalidated(cb);
      await expect(pool.acquire(fakeRequestOptions())).rejects.toBe(err);
      expect(pool.stats().blocked).toBe(1);
      expect(cb).toHaveBeenLastCalledWith({ attachmentId: "a1", reason: expectReason, target: "attachment" });
      await expect(pool.acquire(fakeRequestOptions())).rejects.toBe(err);
      expect(fetchImpl).toHaveBeenCalledTimes(1);
      pool.retryAttachment("a1");
      expect(pool.stats().blocked).toBe(0);
      pool.dispose();
    }
  });

  it("缓存命中同样遵守单个消费者 sizeLimitBytes：拒绝且不发租约；错误携带真实 bytes/limit，缓存条目保留", async () => {
    const { pool, fetchImpl } = makePool({ reuseFreshMs: 600000 });
    const lease = await pool.acquire(fakeRequestOptions({}, { attachmentId: "big" }));
    lease.release();
    let caught: unknown;
    try {
      await pool.acquire(fakeRequestOptions({ sizeLimitBytes: 4 }, { attachmentId: "big" }));
    } catch (error) {
      caught = error;
    }
    expect(caught).toBeInstanceOf(BoardImageSizeLimitError);
    expect(caught).toBeInstanceOf(BoardImagePoolError);
    const err = caught as BoardImageSizeLimitError;
    expect(err.bytes).toBe(8);
    expect(err.limit).toBe(4);
    expect(err.code).toBe("size_limit");
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().entries).toBe(1);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    pool.dispose();
  });

  it("超预算/无版本瞬时资源：并发加入者共享同一 Blob，但不保留、不可跨请求复用", async () => {
    const gate = deferred<BoardImageFetchedContent>();
    let fetchCall = 0;
    const fetchImpl = vi.fn((_id: string, _o: { signal: AbortSignal }) =>
      fetchCall++ === 0 ? gate.promise : Promise.resolve({ blob: makeBlob(8, "big2"), contentVersion: "cv-big2" }),
    );
    const { pool } = makePool({ fetchContent: fetchImpl, budgetBytes: 4, reuseFreshMs: 600000 });
    const p1 = pool.acquire(fakeRequestOptions({}, { attachmentId: "oversize" }));
    const p2 = pool.acquire(fakeRequestOptions({}, { attachmentId: "oversize" }));
    const p3 = pool.acquire(fakeRequestOptions({}, { attachmentId: "oversize" }));
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    gate.resolve({ blob: makeBlob(8, "big"), contentVersion: "cv-big" });
    const leases = await Promise.all([p1, p2, p3]);
    expect(new Set(leases.map((l) => l.blob)).size).toBe(1);
    expect(pool.stats().entries).toBe(0); // 单 Blob 超预算：可服务租约但不保留
    expect(pool.stats().bytes).toBe(0);
    expect(pool.stats().activeEntries).toBe(1);
    expect(pool.stats().activeBytes).toBe(8);
    expect(pool.stats().references).toBe(3);
    for (const l of leases) l.release();
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().activeBytes).toBe(0);
    expect(pool.stats().activeEntries).toBe(0);
    const before = fetchImpl.mock.calls.length;
    const again = await pool.acquire(fakeRequestOptions({}, { attachmentId: "oversize" }));
    expect(fetchImpl.mock.calls.length).toBe(before + 1); // 未保留 -> 下一次必须重新读取
    expect(again.blob).not.toBe(leases[0].blob);
    expect(again.contentVersion).toBe("cv-big2");
    expect(pool.stats().entries).toBe(0); // 仍超预算，仍不保留
    expect(pool.stats().activeBytes).toBe(8);
    again.release();
    expect(pool.stats().activeBytes).toBe(0);
    pool.dispose();
  });

  it("invalidateAll('scope')：清空阻塞墓碑与缓存、中止在途并让旧结果作废；之后可重新获取（含曾被阻塞附件）", async () => {
    const gate = deferred<BoardImageFetchedContent>();
    const signals: AbortSignal[] = [];
    const fetchImpl = vi.fn((id: string, o: { signal: AbortSignal }) => {
      if (id === "a2") {
        signals.push(o.signal);
        return gate.promise;
      }
      return Promise.resolve({ blob: makeBlob(8, id), contentVersion: "cv-" + id });
    });
    const pool = createBoardImageResourcePool({
      boardId: "b1",
      fetchContent: fetchImpl,
      verifyContent: async (id: string, expected: string) => ({ unchanged: true, contentVersion: expected }),
      resolveAccessScope: () => "s",
      now: () => 1000,
      reuseFreshMs: 600000,
      listenWindowEvents: false,
    });
    const lease = await pool.acquire(fakeRequestOptions({}, { attachmentId: "a1" }));
    const leaseCb = vi.fn();
    lease.subscribeInvalidated(leaseCb);
    const poolCb = vi.fn();
    pool.subscribeInvalidated(poolCb);
    pool.invalidateAttachment("ghost", { reason: "auth", block: true });
    expect(pool.stats().blocked).toBe(1);
    const pLate = pool.acquire(fakeRequestOptions({}, { attachmentId: "a2" }));
    await flush();
    expect(pool.stats().inflight).toBe(1);
    expect(poolCb).toHaveBeenCalledTimes(1);
    expect(poolCb).toHaveBeenCalledWith({ attachmentId: "ghost", reason: "auth", target: "attachment" });
    pool.invalidateAll("scope");
    await expect(pLate).rejects.toMatchObject({ name: "BoardImagePoolError", code: "scope" });
    expect(signals[0].aborted).toBe(true);
    expect(lease.invalidated).toBe(true);
    expect(leaseCb).toHaveBeenCalledWith("scope");
    expect(poolCb).toHaveBeenCalledTimes(2);
    expect(poolCb.mock.calls).toEqual([
      [{ attachmentId: "ghost", reason: "auth", target: "attachment" }],
      [{ attachmentId: "", reason: "scope", target: "scope" }],
    ]);
    expect(pool.stats().blocked).toBe(0); // 墓碑随范围切换清空
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().inflight).toBe(0);
    gate.resolve({ blob: makeBlob(8, "late"), contentVersion: "cv-late" });
    await flush();
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().bytes).toBe(0);
    expect(pool.stats().staleDiscarded).toBeGreaterThanOrEqual(1);
    const ghost = await pool.acquire(fakeRequestOptions({}, { attachmentId: "ghost" }));
    expect(ghost.contentVersion).toBe("cv-ghost");
    const revived = await pool.acquire(fakeRequestOptions({}, { attachmentId: "a2" }));
    expect(revived.contentVersion).toBe("cv-late");
    ghost.release();
    revived.release();
    lease.release();
    pool.dispose();
  });

  it("显式 identity.accessScope 优先于 resolveAccessScope：不同权限范围不复用，旧租约失效 reason=scope", async () => {
    const resolver = vi.fn(() => "should-not-be-used");
    const { pool, fetchImpl } = makePool({ resolveAccessScope: resolver, reuseFreshMs: 600000 });
    const leaseA = await pool.acquire(fakeRequestOptions({}, { accessScope: "scope-A" }));
    expect(resolver).not.toHaveBeenCalled();
    const leaseB = await pool.acquire(fakeRequestOptions({}, { accessScope: "scope-B" }));
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(leaseB.blob).not.toBe(leaseA.blob);
    expect(leaseA.invalidated).toBe(true);
    expect(leaseB.invalidated).toBe(false);
    leaseA.release();
    leaseB.release();
    pool.dispose();
  });

  it("未配置 boardId 的池按 identity.boardId 隔离：不同板面同附件不共享；空白 boardId 被拒绝", async () => {
    const fetchImpl = vi.fn(async (id: string) => ({ blob: makeBlob(8, "blob-" + id), contentVersion: "cv-" + id }));
    const pool = createBoardImageResourcePool({
      fetchContent: fetchImpl,
      verifyContent: async (id: string, expected: string) => ({ unchanged: true, contentVersion: expected }),
      resolveAccessScope: () => "s",
      listenWindowEvents: false,
      reuseFreshMs: 600000,
    });
    expect(pool.boardId).toBe("");
    await expect(pool.acquire(fakeRequestOptions({ identity: { boardId: "   ", attachmentId: "a1" } }))).rejects.toMatchObject({ code: "invalid_identity" });
    const b1 = await pool.acquire(fakeRequestOptions({}, { boardId: "board-1", attachmentId: "shared" }));
    const b2 = await pool.acquire(fakeRequestOptions({}, { boardId: "board-2", attachmentId: "shared" }));
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(b2.blob).not.toBe(b1.blob);
    expect(b1.identity.boardId).toBe("board-1");
    expect(b2.identity.boardId).toBe("board-2");
    expect(pool.stats().entries).toBe(2);
    const b1Hit = await pool.acquire(fakeRequestOptions({}, { boardId: "board-1", attachmentId: "shared" }));
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(b1Hit.blob).toBe(b1.blob);
    b1.release();
    b2.release();
    b1Hit.release();
    pool.dispose();
  });

  it("配置 boardId 的池接受空串 identity.boardId（由池自身归属）；invalidateBoard 只作用于本板", async () => {
    const { pool, fetchImpl } = makePool({ boardId: "board-main", reuseFreshMs: 600000 });
    expect(pool.boardId).toBe("board-main");
    const lease = await pool.acquire(fakeRequestOptions({}, { boardId: "", attachmentId: "a-empty" }));
    expect(lease.identity.boardId).toBe("board-main");
    lease.release();
    pool.invalidateBoard("other-board"); // 其它板名的失效通知不影响本池
    expect(pool.stats().entries).toBe(1);
    const hit = await pool.acquire(fakeRequestOptions({}, { boardId: "", attachmentId: "a-empty" }));
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(hit.blob).toBe(lease.blob);
    hit.release();
    pool.dispose();
  });

  it("stats / 错误 / lease.identity 不泄露 accessScope 或令牌样式字符串", async () => {
    const secret = "Bearer sk-LEAK-CHECK-0123456789";
    const scope = "scope-fingerprint-9a8b7c6d";
    const { pool } = makePool({
      resolveAccessScope: async () => scope,
      fetchContent: async () => {
        throw Object.assign(new Error("403 forbidden"), { status: 403, name: "AttachmentRequestError" });
      },
    });
    let err: unknown;
    try {
      await pool.acquire(fakeRequestOptions());
    } catch (error) {
      err = error;
    }
    expect(err).toBeInstanceOf(Error);
    expect((err as Error).message).not.toContain(scope);
    expect((err as Error).message).not.toContain(secret);
    expect(JSON.stringify(pool.stats())).not.toContain(scope);
    expect(JSON.stringify(pool.stats())).not.toContain(secret);
    await expect(pool.acquire(fakeRequestOptions())).rejects.toBe(err);
    pool.dispose();
    const { pool: pool2 } = makePool({ resolveAccessScope: () => { throw new Error("应使用显式 scope"); } });
    const lease2 = await pool2.acquire(fakeRequestOptions({}, { accessScope: secret }));
    expect(JSON.stringify(lease2.identity)).not.toContain(secret);
    expect(JSON.stringify(pool2.stats())).not.toContain(secret);
    expect(JSON.stringify(pool2.stats())).not.toContain(scope);
    lease2.release();
    pool2.dispose();
  });

  it("dispose：中止在途读取、拒绝等待者、活跃租约被标记为 dispose、清空状态；重复调用与之后的操作是安全 no-op", async () => {
    const gate = deferred<BoardImageFetchedContent>();
    const signals: AbortSignal[] = [];
    const fetchImpl = vi.fn((id: string, o: { signal: AbortSignal }) => {
      if (id === "a-late") {
        signals.push(o.signal);
        return gate.promise;
      }
      return Promise.resolve({ blob: makeBlob(8, "first"), contentVersion: "cv-first" });
    });
    const { pool } = makePool({ fetchContent: fetchImpl, reuseFreshMs: 600000 });
    const lease = await pool.acquire(fakeRequestOptions());
    const leaseCb = vi.fn();
    lease.subscribeInvalidated(leaseCb);
    const poolCb = vi.fn();
    pool.subscribeInvalidated(poolCb);
    const p = pool.acquire(fakeRequestOptions({}, { attachmentId: "a-late" }));
    await flush();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    pool.dispose();
    expect(signals[0].aborted).toBe(true);
    await expect(p).rejects.toBeInstanceOf(BoardImagePoolClosedError);
    expect(lease.invalidated).toBe(true);
    expect(leaseCb).toHaveBeenCalledWith("dispose");
    expect(poolCb).not.toHaveBeenCalled(); // dispose 只标记租约，不广播伪 invalidations
    expect(pool.stats().disposed).toBe(true);
    expect(pool.stats().entries).toBe(0);
    expect(pool.stats().bytes).toBe(0);
    expect(pool.stats().inflight).toBe(0);
    expect(() => pool.dispose()).not.toThrow();
    lease.release();
    lease.release();
    expect(pool.stats().references).toBe(0);
    expect(pool.stats().released).toBe(1);
    pool.retryAttachment("a-late");
    pool.invalidateAttachment("a-late", { block: true });
    pool.invalidateBoard("b1");
    pool.invalidateAll();
    pool.trim();
    expect(pool.stats().blocked).toBe(0);
    gate.resolve({ blob: makeBlob(8, "late"), contentVersion: "cv-late" });
    await flush();
    expect(pool.stats().entries).toBe(0);
    await expect(pool.acquire(fakeRequestOptions({}, { attachmentId: "a-late" }))).rejects.toBeInstanceOf(BoardImagePoolClosedError);
  });

  it("window 失效事件默认监听：refreshed->changed 非阻塞并清旧内容；listenWindowEvents:false 不注册；dispose 移除监听", async () => {
    const originalAdd = window.addEventListener;
    const originalRemove = window.removeEventListener;
    const rawAdd = (originalAdd as unknown as (type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | AddEventListenerOptions) => void).bind(window);
    const rawRemove = (originalRemove as unknown as (type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | EventListenerOptions) => void).bind(window);
    const added: string[] = [];
    const removed: string[] = [];
    window.addEventListener = ((type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | AddEventListenerOptions) => {
      added.push(String(type));
      rawAdd(type, listener, options);
    }) as unknown as typeof window.addEventListener;
    window.removeEventListener = ((type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | EventListenerOptions) => {
      removed.push(String(type));
      rawRemove(type, listener, options);
    }) as unknown as typeof window.removeEventListener;
    try {
      const eventName = "qio:attachment-resource-invalidated";
      let seq = 0;
      const fetchImpl = vi.fn(async (id: string) => ({ blob: makeBlob(8, "w" + ++seq), contentVersion: "cv-" + id + "-" + seq }));
      const verifyContent = async (id: string, expected: string) => ({ unchanged: true, contentVersion: expected });
      const pool = createBoardImageResourcePool({
        boardId: "b1",
        fetchContent: fetchImpl,
        verifyContent,
        resolveAccessScope: () => "s",
        reuseFreshMs: 600000,
        // listenWindowEvents 未传：默认 true
      });
      expect(added.filter((t) => t === eventName)).toHaveLength(1);
      const lease = await pool.acquire(fakeRequestOptions({}, { attachmentId: "win-att" }));
      const leaseCb = vi.fn();
      lease.subscribeInvalidated(leaseCb);
      const poolCb = vi.fn();
      pool.subscribeInvalidated(poolCb);
      window.dispatchEvent(new CustomEvent(eventName, { detail: { attachmentId: "win-att", reason: "refreshed" } }));
      expect(lease.invalidated).toBe(true);
      expect(leaseCb).toHaveBeenCalledWith("changed");
      expect(poolCb).toHaveBeenCalledWith({ attachmentId: "win-att", reason: "changed", target: "attachment" });
expect(poolCb).toHaveBeenCalledTimes(1);
      expect(pool.stats().blocked).toBe(0);
      expect(pool.stats().entries).toBe(0);
      lease.release();
      const fresh = await pool.acquire(fakeRequestOptions({}, { attachmentId: "win-att" }));
      expect(fetchImpl).toHaveBeenCalledTimes(2);
      expect(fresh.blob).not.toBe(lease.blob);
      fresh.release();
      // listenWindowEvents:false 不注册
      const silent = createBoardImageResourcePool({
        boardId: "b2",
        fetchContent: fetchImpl,
        verifyContent,
        resolveAccessScope: () => "s",
        listenWindowEvents: false,
        reuseFreshMs: 600000,
      });
      expect(added.filter((t) => t === eventName)).toHaveLength(1);
      window.dispatchEvent(new CustomEvent(eventName, { detail: { attachmentId: "win-att", reason: "deleted" } }));
      expect(silent.stats().blocked).toBe(0);
      const l2 = await silent.acquire(fakeRequestOptions({}, { boardId: "b2", attachmentId: "win-att" }));
      expect(fetchImpl).toHaveBeenCalledTimes(3); // 独立池 / 不同 boardId 不共享
      l2.release();
      silent.dispose();
      pool.dispose();
      expect(removed.filter((t) => t === eventName)).toHaveLength(1); // dispose 移除监听
      window.dispatchEvent(new CustomEvent(eventName, { detail: { attachmentId: "win-att", reason: "deleted" } }));
      expect(pool.stats().blocked).toBe(0);
    } finally {
      window.addEventListener = originalAdd;
      window.removeEventListener = originalRemove;
    }
  });
});
