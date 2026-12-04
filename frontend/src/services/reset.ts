/**
 * 「重置 QIO」桌面壳通道。
 *
 * 边界（与 Rust 侧 reset 模块一一对应）：
 * - WebView 只提交「重置意图」；删除哪些路径、凭据怎么取，全部由壳按受信任的
 *   应用配置与实际运行实例解析，前端不传任何路径；
 * - 只有最终确认之后才调用 startReset()；
 * - 进度由壳事件 qio://reset-progress 推送，前端只做展示；
 * - 浏览器预览没有壳：状态按「无需重置」处理，真正执行时给明确的可读原因。
 */
import { inTauriShell } from "./desktop";

export type ResetRunState = "idle" | "running" | "failed" | "restart" | "complete";

export interface ResetStatus {
  /** 是否有未完成的重置（启动时应先显示「重置尚未完成」而不是主页） */
  pending: boolean;
  state: ResetRunState | string;
  /** 稳定阶段标识（credentials / stopping / files / webview / restart） */
  stage: string;
  /** 面向用户的阶段名（正在停止后台任务 / 正在清理本机数据 / 正在重启） */
  stageLabel: string;
  /** 可操作的原因或当前细节；失败时必填 */
  detail: string;
  canRetry: boolean;
}

export interface ResetProgress {
  state: ResetRunState | string;
  stage: string;
  stageLabel: string;
  detail: string;
}

export interface ResetStartResult {
  started: boolean;
  already: boolean;
  ok: boolean;
  /** 首个不可逆操作之前的只读预检失败：没有进入待恢复的重置状态。 */
  preflight?: boolean;
  status: ResetStatus;
  detail: string;
}

const IDLE_STATUS: ResetStatus = {
  pending: false,
  state: "idle",
  stage: "",
  stageLabel: "",
  detail: "",
  canRetry: false,
};

/** 未完成重置的启动状态：壳不可用时返回 idle（浏览器预览/单测不误报）。 */
export async function getResetStatus(): Promise<ResetStatus> {
  if (!inTauriShell()) return { ...IDLE_STATUS };
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    const payload = (await invoke("qio_reset_status")) as ResetStatus | null;
    if (!payload || typeof payload !== "object") return { ...IDLE_STATUS };
    return { ...IDLE_STATUS, ...payload };
  } catch (err) {
    console.warn("[qio] 读取重置状态失败（按没有未完成重置处理）", err);
    return { ...IDLE_STATUS };
  }
}

/** 开始/继续重置。成功重启时进程会退出，这个 Promise 不会返回。 */
export async function startReset(): Promise<ResetStartResult> {
  if (!inTauriShell()) {
    throw new Error("重置 QIO 只能在桌面应用里执行");
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return (await invoke("qio_reset_start")) as ResetStartResult;
}

export async function listenResetProgress(
  handler: (progress: ResetProgress) => void,
): Promise<() => void> {
  if (!inTauriShell()) return () => {};
  try {
    const { listen } = await import("@tauri-apps/api/event");
    const unlisten = await listen("qio://reset-progress", (raw) => {
      const payload = (raw as { payload?: unknown } | null)?.payload;
      if (payload && typeof payload === "object") handler(payload as ResetProgress);
    });
    return () => {
      try {
        unlisten();
      } catch {
        // 卸载时取消订阅失败不影响任何功能
      }
    };
  } catch (err) {
    console.warn("[qio] 监听重置进度失败", err);
    return () => {};
  }
}
