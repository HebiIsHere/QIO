/**
 * 语义检索模型包（M2）：状态查询 / 安装 / 进度事件。
 *
 * 为什么单独一层：组件不直接写 invoke（浏览器预览里没有 Tauri 运行时会炸），
 * 且这两条命令的返回形状要在这里固定下来，避免组件里散落 any。
 *
 * 与壳的契约（frontend/src-tauri/src/model_pack.rs）：
 * - qio_model_pack_status  → ModelPackStatus（只读，不联网）
 * - qio_model_pack_install → ModelPackOutcome（迁移/下载/解包/发布；失败抛错）
 * - qio://model-pack-progress → { downloaded, total }
 * - qio://model-pack-ready    → ModelPackOutcome（启动期后台装包完成时发）
 */
import { inTauriShell } from "./desktop";

export interface ModelPackStatus {
  ready: boolean;
  /**
   * ok / not-ready / downloading / paused / failed / no-manifest / invalid-manifest
   *
   * - downloading：此刻有装包任务在跑（壳里的单飞闸）；
   * - paused：有断点文件、没在跑（下次可以续传）；
   * - failed：上次失败，原始原因在 error 里。
   */
  state: string;
  name: string;
  variant: string;
  version: string;
  detail: string;
  /** 断点文件已有字节（0 = 没有断点） */
  downloaded: number;
  /** 清单里的整包体积（界面据此算百分比） */
  total: number;
  /** 最近一次失败原因（空 = 没有失败过） */
  error: string;
}

export interface ModelPackOutcome {
  installed: boolean;
  /** already-ready / migrated / downloaded */
  reason: string;
  bytes_used: number;
  source: string;
}

export interface ModelPackProgress {
  downloaded: number;
  total: number;
}

/** 读一次状态；不在桌面壳里返回 null（浏览器预览只看得到「未接入」）。 */
export async function readModelPackStatus(): Promise<ModelPackStatus | null> {
  if (!inTauriShell()) return null;
  const { invoke } = await import("@tauri-apps/api/core");
  return (await invoke("qio_model_pack_status")) as ModelPackStatus;
}

/** 确保模型包就位（迁移或下载）。失败时抛出壳给的原始错误文本。 */
export async function installModelPack(): Promise<ModelPackOutcome> {
  if (!inTauriShell()) {
    throw new Error("不在桌面壳里：浏览器预览无法安装模型包");
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return (await invoke("qio_model_pack_install")) as ModelPackOutcome;
}

/** 订阅下载进度；返回取消订阅函数（浏览器预览里是空函数）。 */
export async function listenModelPackProgress(
  handler: (progress: ModelPackProgress) => void,
): Promise<() => void> {
  if (!inTauriShell()) return () => {};
  const { listen } = await import("@tauri-apps/api/event");
  const unlisten = await listen<ModelPackProgress>("qio://model-pack-progress", (event) => {
    const payload = event.payload;
    if (
      payload &&
      typeof payload.downloaded === "number" &&
      typeof payload.total === "number"
    ) {
      handler(payload);
    }
  });
  return () => {
    try {
      unlisten();
    } catch {
      // 卸载阶段取消订阅失败不影响功能：监听随页面卸载一起消失
    }
  };
}

/** 启动期后台装包完成的通知（只在桌面壳里有效）。 */
export async function listenModelPackReady(
  handler: (outcome: ModelPackOutcome) => void,
): Promise<() => void> {
  if (!inTauriShell()) return () => {};
  const { listen } = await import("@tauri-apps/api/event");
  const unlisten = await listen<ModelPackOutcome>("qio://model-pack-ready", (event) => {
    if (event.payload) handler(event.payload);
  });
  return () => {
    try {
      unlisten();
    } catch {
      // 同上
    }
  };
}
