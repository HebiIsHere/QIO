/**
 * 本地语义检索模型（ONNX）在**后端进程**里的生效状态与热接入口。
 *
 * 与 `services/modelPack.ts` 的区别（两者会不一致，界面要能区分）：
 * - `modelPack`：桌面壳的事实 —— 磁盘上有没有模型包、下到哪了（Tauri 命令）；
 * - `localModel`：后端进程的事实 —— 这一秒检索到底走 ONNX 还是 BM25（HTTP）。
 *
 * 模型刚下完、还没热接时，前者是 ready、后者仍 enabled=false；热接成功两者才一致。
 */
import { API_TIMEOUT_MS, request } from "./api";

export interface LocalModelStatus {
  /** 后端进程当前是否真的在用 ONNX 向量召回 */
  enabled: boolean;
  /** "onnx" / "bm25" */
  backend: string;
  model: string;
  identity: string;
  dims: number;
  docs: number;
  /** 只在热接回执里有：这次有没有真的换后端 / 为什么换不了 */
  changed?: boolean;
  reason?: string;
}

/** 读一次后端进程的生效状态（只读，不触发加载）。 */
export async function readLocalModelStatus(): Promise<LocalModelStatus> {
  return request<LocalModelStatus>("/api/local-model/status");
}

/**
 * 把已经就位的模型热接进当前后端进程（幂等）。
 *
 * 首次热接要嵌入没有向量缓存的文档，可能十几秒 —— 超时按大批量请求给。
 */
export async function reloadLocalModel(): Promise<LocalModelStatus> {
  return request<LocalModelStatus>("/api/local-model/reload", {
    method: "POST",
    timeoutMs: API_TIMEOUT_MS.bulk,
  });
}
