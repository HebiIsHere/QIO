/**
 * 「统一提问」发送门禁的注入点（契约 §8）。
 *
 * 为什么放在 services 的独立小模块：`services/api.ts` 不能 import pinia/store
 * （会形成 store -> service -> store 的循环）。App 启动时把 questions store 的
 * `sendBlockedReason` 注册进来，发送 / 重发等**直接调用**也经过同一门禁。
 */
export type SendGate = () => string | null;

let gate: SendGate | null = null;

/** 注册 / 注销门禁（null = 不拦）。 */
export function setSendGate(next: SendGate | null): void {
  gate = next;
}

/** 发送前检查：有原因就抛可读错误（调用方按既有失败路径展示）。 */
export function assertSendAllowed(): void {
  const reason = gate ? gate() : null;
  if (reason) throw new Error(reason);
}
