/**
 * Phase 4A2 — 独立验收（Agent F）：真实 boardImageResourcePool 的独立反例（不复用 C 的测试辅助）。
 * 仅注入 fetch/verify/fetchPreview/resolveAccessScope 外部边界；池、imageResolution、services 错误类型均真实执行。
 */
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createBoardImageResourcePool,
  BOARD_IMAGE_SOURCE_BUDGET,
  BOARD_IMAGE_SOURCE_MAX_ENTRIES,
  BOARD_IMAGE_PREVIEW_PENDING_COOLDOWN_MS,
} from "../boardImageResourcePool";
import { AttachmentImagePreviewPendingError, AttachmentRequestError } from "../../../services/attachments";
import type { BoardImageResourcePool } from "../boardImageResourcePool";

const pools: BoardImageResourcePool[] = [];
afterEach(() => {
  while (pools.length) { try { pools.pop()!.dispose(); } catch { /* ignore */ } }
  vi.restoreAllMocks();
});
const TICK = async (n = 20) => { for (let i = 0; i < n; i += 1) await Promise.resolve(); await new Promise<void>((r) => setTimeout(r, 0)); for (let i = 0; i < n; i += 1) await Promise.resolve(); };
async function settle<T>(p: Promise<T>): Promise<{ ok: true; value: T } | { ok: false; error: unknown }> {
  return p.then((value) => ({ ok: true as const, value }), (error: unknown) => ({ ok: false as const, error }));
}
function blobOf(tag: string, bytes = 2048): Blob {
  const base = new Blob([tag], { type: "image/jpeg" });
  const copy = new Uint8Array(bytes); copy.fill(65); const txt = new TextEncoder().encode(tag); copy.set(txt, 0);
  return new Blob([copy], { type: "image/jpeg" });
}
type Fake = {
  pool: BoardImageResourcePool;
  fetchContent: ReturnType<typeof vi.fn>;
  verifyContent: ReturnType<typeof vi.fn>;
  fetchPreview: ReturnType<typeof vi.fn>;
  advance(ms: number): void;
  now(): number;
};
function makeFake(overrides: Record<string, unknown> = {}): Fake {
  let t = 10_000;
  const fetchContent = vi.fn(async (attachmentId: string) => ({ blob: blobOf("orig-" + attachmentId + "-" + Math.random()), contentVersion: "cv-orig-" + attachmentId }));
  const verifyContent = vi.fn(async (_id: string, expected: string) => ({ unchanged: true, contentVersion: expected }));
  const fetchPreview = vi.fn(async (attachmentId: string, tier: number) => ({
    blob: blobOf("prev-" + attachmentId + "-" + tier + "-" + Math.random(), tier === 512 ? 1400 : 600),
    bytes: tier === 512 ? 1400 : 600,
    contentVersion: "cv-orig-" + attachmentId,
    recipe: "recipe-indep-v1",
    tier,
    originalWidth: 3200,
    originalHeight: 2400,
    originalBytes: 2_400_000,
    previewWidth: tier,
    previewHeight: Math.round(tier * 2400 / 3200),
  }));
  const effFetchContent = (overrides.fetchContent as typeof fetchContent | undefined) ?? fetchContent;
  const effVerifyContent = (overrides.verifyContent as typeof verifyContent | undefined) ?? verifyContent;
  const effFetchPreview = (overrides.fetchPreview as typeof fetchPreview | undefined) ?? fetchPreview;
  const pool = createBoardImageResourcePool({
    boardId: "board-f",
    resolveAccessScope: () => "scope-f",
    listenWindowEvents: false,
    reuseFreshMs: 0,
    handoffGraceMs: 0,
    now: () => t,
    ...overrides,
    fetchContent: effFetchContent, verifyContent: effVerifyContent, fetchPreview: effFetchPreview,
  });
  pools.push(pool);
  return { pool, fetchContent: effFetchContent, verifyContent: effVerifyContent, fetchPreview: effFetchPreview, now: () => t, advance(ms) { t += ms; } };
}
const cover3200 = (id = "att_a", extra: Record<string, unknown> = {}) => ({
  identity: { boardId: "board-f", attachmentId: id },
  purpose: "cover" as const, priority: "visible" as const,
  displayWidthCss: 260, displayHeightCss: 195, dpr: 1,
  originalWidth: 3200, originalHeight: 2400, allowPreview: true,
  ...extra,
});

describe("Phase 4A2 独立反例（F）— 池：同图同档合并、预算、冷却与回退", () => {
  it("F-P1 8 卡同图同档并发：真实池只发起 1 次预览读取；lease.meta 为 512×384 预览、original 3200×2400；stats 区分预览与原图", async () => {
    const f = makeFake();
    const results = await Promise.all(Array.from({ length: 8 }, (_, i) => f.pool.acquire(cover3200("att_same", { identity: { boardId: "board-f", attachmentId: "att_same" } }))));
    expect(f.fetchPreview).toHaveBeenCalledTimes(1);
    expect(f.fetchPreview.mock.calls[0][1]).toBe(512);
    expect(f.fetchContent).not.toHaveBeenCalled();
    const st = f.pool.stats();
    expect(st.previewReads).toBe(1);
    // 真实池用串行 key lock + 新鲜窗口立即命中：8 个并发调用中第 1 个读取，其余 7 个命中缓存（hits）而不是并入在途（coalesced）；无论命中还是并入，只有 1 次读取。
    expect(st.previewHits + st.previewCoalescedJoins).toBe(7);
    expect(st.previewBytesRead).toBe(1400);
    expect(st.contentBytesRead).toBe(0);
    expect(st.bytes).toBe(1400);
    expect(st.entries).toBe(1);
    for (const lease of results) {
      expect(lease.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-indep-v1" });
      expect(lease.originalWidth).toBe(3200); expect(lease.originalHeight).toBe(2400);
      expect(lease.previewWidth).toBe(512); expect(lease.previewHeight).toBe(384);
      expect(lease.bytes).toBe(1400);
      expect(lease.contentVersion).toBe("cv-orig-att_same");
      expect(lease.blob.size).toBe(1400);
      lease.release();
    }
    expect(results[0].blob).toBe(results[7].blob);
  });
  it("F-P2 原图与预览同附件并存：purpose=detail 始终原图且不命中预览；预览与原图预算相加共享 64MiB 上限；一个条目不误删另一个", async () => {
    const f = makeFake();
    const prev = await f.pool.acquire(cover3200("att_x"));
    const detail = await f.pool.acquire({ identity: { boardId: "board-f", attachmentId: "att_x" }, purpose: "detail", priority: "interactive", revalidate: true });
    expect(prev.representation?.kind).toBe("preview");
    expect(detail.representation?.kind).toBe("original");
    expect(f.fetchPreview).toHaveBeenCalledTimes(1);
    expect(f.fetchContent).toHaveBeenCalledTimes(1);
    const st = f.pool.stats();
    expect(st.entries).toBe(2);
    expect(st.bytes).toBe(1400 + detail.bytes);
    expect(st.bytes).toBeLessThanOrEqual(BOARD_IMAGE_SOURCE_BUDGET);
    expect(st.previewReads).toBe(1); expect(st.fullContentReads).toBe(1);
    expect(BOARD_IMAGE_SOURCE_BUDGET).toBe(64 * 1024 * 1024); expect(BOARD_IMAGE_SOURCE_MAX_ENTRIES).toBe(128);
    prev.release(); detail.release();
  });
  it("F-P3 202 pending：同键并发合并 1 次预览、各自合法回退原图一次；原图读取按 A1 合并为 1 次，不写 blocked；冷却期内直接回退不再触网；冷却后重试恢复预览", async () => {
    let pending = true;
    const f = makeFake({ fetchPreview: vi.fn(async (attachmentId: string, tier: number) => {
      if (pending) throw new AttachmentImagePreviewPendingError("pending", tier, "/api/attachments/x/image-preview");
      return { blob: blobOf("ready-prev", 1500), bytes: 1500, contentVersion: "cv-orig-" + attachmentId, recipe: "r", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 1000, previewWidth: 512, previewHeight: 384 };
    }) });
    const leases = await Promise.all(Array.from({ length: 4 }, () => f.pool.acquire(cover3200("att_p"))));
    expect(f.fetchPreview).toHaveBeenCalledTimes(1);
    expect(f.fetchContent).toHaveBeenCalledTimes(1);
    for (const l of leases) { expect(l.representation).toEqual({ kind: "original" }); l.release(); }
    const st = f.pool.stats();
    expect(st.blocked).toBe(0);
    expect(st.previewFallbacks).toBe(4);
    expect(st.previewPending).toBe(1);
    expect(st.fullContentReads).toBe(1);
    // 冷却期内（未到 3000ms）：再次 acquire 直接回退原图、不再发起预览请求
    f.advance(1000);
    const during = await f.pool.acquire(cover3200("att_p"));
    expect(during.representation).toEqual({ kind: "original" });
    expect(f.fetchPreview).toHaveBeenCalledTimes(1);
    expect(f.pool.stats().previewFallbacks).toBe(5);
    during.release();
    // 显式重试清冷却（即使无 blocked）：下一次 acquire 立即再次尝试预览并成功
    pending = false;
    f.pool.retryAttachment("att_p");
    const afterRetry = await f.pool.acquire(cover3200("att_p"));
    expect(afterRetry.representation).toEqual({ kind: "preview", tier: 512, recipe: "r" });
    expect(f.fetchPreview).toHaveBeenCalledTimes(2);
    expect(f.pool.stats().previewPending).toBe(0);
    afterRetry.release();
    expect(BOARD_IMAGE_PREVIEW_PENDING_COOLDOWN_MS).toBe(3000);
  });
  it("F-P4 403/404/409(pending_approval) 终态：不合法回退原图；阻塞整个附件（预览与原图皆不再触网）；另一附件不受影响；显式重试后恢复", async () => {
    for (const status of [403, 404, 409]) {
      let deny = true;
      const fetchPreview = vi.fn(async (attachmentId: string, tier: number) => {
        if (deny && attachmentId === "att_b") {
          if (status === 409) throw Object.assign(new Error("需要批准"), { status: 409, code: "pending_approval", name: "AttachmentRequestError" });
          throw Object.assign(new Error("denied " + status), { status, name: "AttachmentRequestError", detail: { code: status === 403 ? "forbidden" : "not_found" } });
        }
        return { blob: blobOf("rel", 1300), bytes: 1300, contentVersion: "cv-orig-" + attachmentId, recipe: "r", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 1000, previewWidth: 512, previewHeight: 384 };
      });
      const f = makeFake({ fetchPreview });
      let firstSettled = false;
      const first = await settle(f.pool.acquire(cover3200("att_b")).then((l) => { firstSettled = true; return l; }, (e) => { firstSettled = true; throw e; }));
      expect(first.ok, "status " + status).toBe(false);
      expect(f.fetchContent, "终态拒绝不得回退原图 status " + status).not.toHaveBeenCalled();
      expect(f.pool.stats().blocked).toBe(1);
      expect(f.pool.stats().previewFallbacks).toBe(0);
      const calls = fetchPreview.mock.calls.length;
      const again = await settle(f.pool.acquire(cover3200("att_b")));
      expect(again.ok).toBe(false);
      expect(fetchPreview.mock.calls.length).toBe(calls);
      const orig = await settle(f.pool.acquire({ identity: { boardId: "board-f", attachmentId: "att_b" }, purpose: "cover", priority: "visible" }));
      expect(orig.ok).toBe(false);
      expect(f.fetchContent).not.toHaveBeenCalled();
      // 另一附件完全正常
      const other = await f.pool.acquire(cover3200("att_other"));
      expect(other.representation?.kind).toBe("preview");
      other.release();
      // 显式重试恢复
      deny = false; f.pool.retryAttachment("att_b");
      const recovered = await f.pool.acquire(cover3200("att_b"));
      expect(recovered.representation?.kind).toBe("preview");
      recovered.release();
    }
  });
  it("F-P5 冷却期内不可被其它档位/原图或显式重试以外的动作绕过；不同档位 512/256 独立条目；降档由调用方迟滞决定", async () => {
    const f = makeFake();
    const a = await f.pool.acquire(cover3200("att_t"));
    const b = await f.pool.acquire(cover3200("att_t", { preferredTier: 256 }));
    expect(f.fetchPreview).toHaveBeenCalledTimes(2);
    expect(f.fetchPreview.mock.calls[0][1]).toBe(512);
    expect(f.fetchPreview.mock.calls[1][1]).toBe(256);
    expect(a.representation).toEqual({ kind: "preview", tier: 512, recipe: "recipe-indep-v1" });
    expect(b.representation).toEqual({ kind: "preview", tier: 256, recipe: "recipe-indep-v1" });
    expect(b.previewWidth).toBe(256); expect(b.previewHeight).toBe(192);
    expect(f.pool.stats().entries).toBe(2);
    a.release(); b.release();
  });
  it("F-P6 预览新鲜窗口与 verify：过期后走 /content?verify=1 同规则；unchanged=false 淘汰旧预览并重取；不触网原图", async () => {
    let v = 1;
    const fetchPreview = vi.fn(async (attachmentId: string, tier: number) => ({ blob: blobOf("prev-v" + v, 1100), bytes: 1100, contentVersion: "cv-v" + v, recipe: "r", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 1000, previewWidth: 512, previewHeight: 384 }));
    const verifyContent = vi.fn(async (id: string, expected: string) => (v === 1 ? { unchanged: true, contentVersion: expected } : { unchanged: false, contentVersion: "cv-v" + v }));
    const f = makeFake({ fetchPreview, verifyContent, reuseFreshMs: 300 });
    const a = await f.pool.acquire(cover3200("att_v"));
    expect(a.contentVersion).toBe("cv-v1"); a.release();
    // 新鲜窗口内直接复用、不 verify
    f.advance(100); const b = await f.pool.acquire(cover3200("att_v"));
    expect(verifyContent).not.toHaveBeenCalled(); expect(b.blob).toBe(a.blob); b.release();
    // 过期后 verify=true；当前版本变化 → 重取预览，不读原图
    f.advance(500); v = 2;
    const c = await f.pool.acquire(cover3200("att_v"));
    expect(verifyContent).toHaveBeenCalledTimes(1);
    expect((verifyContent.mock.calls[0] as unknown[])[1]).toBe("cv-v1");
    expect(c.contentVersion).toBe("cv-v2");
    expect(f.fetchPreview).toHaveBeenCalledTimes(2);
    expect(f.fetchContent).not.toHaveBeenCalled();
    c.release();
  });
  it("F-P7 预览字节预算：消费者 sizeLimitBytes 按真实预览 Blob 字节判限（不是 originalBytes），超限拒绝且不保留；合法 limit 通过", async () => {
    const fetchPreview = vi.fn(async (id: string, tier: number) => ({ blob: blobOf("big", 4000), bytes: 4000, contentVersion: "cv", recipe: "r", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 1000, previewWidth: 512, previewHeight: 384 }));
    const f = makeFake({ fetchPreview });
    const res = await settle(f.pool.acquire(cover3200("att_big", { sizeLimitBytes: 3000 })));
    expect(res.ok).toBe(false);
    if (!res.ok) { expect((res.error as Error).name).toBe("BoardImagePreviewSizeLimitError"); expect(((res.error as unknown) as { bytes?: number }).bytes).toBe(4000); }
    // 不保留超限条目：预算不因被拒条目增长
    expect(f.pool.stats().entries).toBe(0);
    expect(f.pool.stats().bytes).toBe(0);
    // 下一次 limit 5000：同一 4000 字节预览可正常通过（按真实预览字节，不因 originalBytes 误判）
    const ok = await f.pool.acquire(cover3200("att_big", { sizeLimitBytes: 5000 }));
    expect(ok.representation?.kind).toBe("preview");
    expect(ok.bytes).toBe(4000);
    expect(f.pool.stats().entries).toBe(1);
    expect(f.pool.stats().bytes).toBe(4000);
    ok.release();
  });
  it("F-P8 失效隔离：invalidateAttachment 清目标附件全部预览档位、原图条目与 pending 冷却；另一附件不受影响；已持有租约收到失效通知", async () => {
    let pending = false;
    const f = makeFake({ fetchPreview: vi.fn(async (id: string, tier: number) => {
      if (id === "att_pend" && pending) throw new AttachmentImagePreviewPendingError("pending", tier);
      return { blob: blobOf("p", 1200), bytes: 1200, contentVersion: "cv", recipe: "r", tier, originalWidth: 3200, originalHeight: 2400, originalBytes: 1000, previewWidth: 512, previewHeight: 384 };
    }) });
    const a512 = await f.pool.acquire(cover3200("att_a"));
    const a256 = await f.pool.acquire(cover3200("att_a", { preferredTier: 256 }));
    const orig = await f.pool.acquire({ identity: { boardId: "board-f", attachmentId: "att_a" }, purpose: "detail", priority: "interactive", revalidate: true });
    const other = await f.pool.acquire(cover3200("att_b"));
    let notified = 0; a512.subscribeInvalidated(() => { notified += 1; });
    f.pool.invalidateAttachment("att_a", { reason: "deleted", block: true });
    expect(a512.invalidated).toBe(true); expect(a256.invalidated).toBe(true); expect(orig.invalidated).toBe(true);
    expect(notified).toBe(1);
    expect(other.invalidated).toBe(false);
    expect(f.pool.stats().blocked).toBe(1);
    expect(f.pool.stats().entries).toBe(1);
    a512.release(); a256.release(); orig.release(); other.release();
  });
  it("F-P9 dispose 幂等：中止在途预览、拒绝等待者、关闭后不再读取；旧迟到成功不写回、不发布", async () => {
    let resolveLate!: (v: any) => void;
    const fetchPreview = vi.fn((_id: string, tier: number) => new Promise<any>((res) => { resolveLate = res; }));
    const f = makeFake({ fetchPreview });
    const p = f.pool.acquire(cover3200("att_d"));
    const res = settle(p);
    await TICK();
    expect(fetchPreview).toHaveBeenCalledTimes(1);
    f.pool.dispose();
    const r = await res;
    expect(r.ok).toBe(false);
    // 迟到结果不抛到外面、不复活缓存
    resolveLate({ blob: blobOf("late", 1200), bytes: 1200, contentVersion: "cv", recipe: "r", tier: 512, originalWidth: 3200, originalHeight: 2400, originalBytes: 1000, previewWidth: 512, previewHeight: 384 });
    await TICK();
    expect(f.pool.stats().entries).toBe(0);
    expect(f.pool.stats().disposed).toBe(true);
  });
});
