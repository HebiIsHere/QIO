/**
 * 启动握手：先拿后端地址与令牌，再确认后端**真的在应答**。
 *
 * 为什么要这一步（2026-09-24 实测）：外壳会先把窗口显示出来，后端要几秒才起来；
 * 这段时间里界面若直接调接口，只会拿到"连接失败"，看起来就是一片空白（用户只能
 * 判断"它没启动"）。把等待做成一个明确的状态：界面说清在等什么，等不到给原因与重试。
 *
 * 判定标准用 `/api/health`：它不需要会话令牌，是"后端真的在服务"的最短握手。
 * 浏览器开发模式下同样适用 —— 没有后端在跑时如实报错，而不是渲染一个坏掉的界面。
 */

import { resetBackend, resolveBackend } from "./backend";
import { restoreBackend } from "./desktop";

export interface BackendReady {
  base: string;
  token: string;
}

export interface BootOptions {
  /** 等待后端应答的总时长（毫秒） */
  timeoutMs?: number;
  /** 两次探测之间的间隔（毫秒） */
  intervalMs?: number;
  /** 单次探测的超时（毫秒）：卡住的请求不能拖住整个等待 */
  probeTimeoutMs?: number;
  /** 每次失败后回报已等待时长（界面用它显示"已等 N 秒"） */
  onTick?: (elapsedMs: number) => void;
}

export const BOOT_DEFAULT_TIMEOUT_MS = 60_000;
/**
 * 启动多久算「比平时慢」：只有超过这个时长才在界面上显示「已等待 N 秒」。
 * 更短的时间不打扰用户（大多数启动在几秒内完成）；集中在这里，App 与 BootStatus 读同一份。
 */
export const BOOT_SLOW_MS = 10_000;
const DEFAULT_INTERVAL_MS = 400;
const DEFAULT_PROBE_TIMEOUT_MS = 1500;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** 单次健康探测：带超时，避免请求挂住把整个启动卡死。 */
async function probeHealth(base: string, probeTimeoutMs: number): Promise<void> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), probeTimeoutMs);
  try {
    const resp = await fetch(`${base}/api/health`, { signal: controller.signal });
    if (!resp.ok) throw new Error(`/api/health -> ${resp.status}`);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * 等到后端能应答为止；`timeoutMs` 内没等到就抛出人话原因（含最后一次错误）。
 *
 * 每次循环都重新解析一次连接信息：外壳发布令牌是异步的，第一次可能还没就绪；
 * `resolveBackend()` 本身不会把失败缓存下来（见 services/backend.ts）。
 */
export async function waitForBackend(opts: BootOptions = {}): Promise<BackendReady> {
  const timeoutMs = opts.timeoutMs ?? BOOT_DEFAULT_TIMEOUT_MS;
  const intervalMs = opts.intervalMs ?? DEFAULT_INTERVAL_MS;
  const probeTimeoutMs = opts.probeTimeoutMs ?? DEFAULT_PROBE_TIMEOUT_MS;
  const started = Date.now();
  let lastError = "";

  while (Date.now() - started < timeoutMs) {
    try {
      const info = await resolveBackend();
      await probeHealth(info.base, probeTimeoutMs);
      return { base: info.base, token: info.token };
    } catch (err) {
      lastError = (err as Error)?.message || String(err);
    }
    opts.onTick?.(Date.now() - started);
    await sleep(intervalMs);
  }

  throw new Error(
    lastError ? `后端没有应答（最后一条错误：${lastError}）` : "后端没有应答",
  );
}

/**
 * 启动页「重试」：先让壳把**本实例**后台恢复起来，再重新等健康检查（#13）。
 *
 * 为什么不能只重跑 waitForBackend：后台进程已经退出时，等待多久都等不回来。
 * 壳侧 qio_restore_backend 会按自己的进程句柄/归属校验判断「其实还活着」还是「重新拉起
 * 同一实例一份后台」，并保持退出/更新/恢复的既有互斥。
 *
 * 失败语义：壳报告没恢复（restored=false）或恢复请求报错时**如实抛出**，
 * 不 resetBackend、不进入等待 —— 保留真实原因，界面还能再重试。
 * 只有壳接受恢复之后才作废旧连接：端口/令牌可能已经变了，必须重新解析。
 *
 * 浏览器预览（没有壳）里 restoreBackend 返回 null：按既有开发模式只做等待。
 */
export async function retryBackend(opts: BootOptions = {}): Promise<BackendReady> {
  const restored = await restoreBackend();
  if (restored && !restored.restored) {
    throw new Error(restored.detail || "桌面壳没有恢复本实例的后台");
  }
  resetBackend();
  return waitForBackend(opts);
}
