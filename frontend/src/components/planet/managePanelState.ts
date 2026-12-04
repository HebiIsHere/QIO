/**
 * 待处理 / 整理记录面板 → 父页头（ManagementArea）的唯一状态契约（D2 ↔ D1）。
 *
 * 两个面板在**自己那次真实请求**的状态变化时 emit 一个 `state` 事件，父页头据此显示
 * 真实计数 / 读取中 / 读取失败 —— 父页绝不为了数字额外发请求。
 *
 * 三条底线：
 * 1. total 未成功读取一律为 null：父页不得把「不知道」显示成 0；
 * 2. status 区分「没读到（idle / loading）」「读取失败（error）」「后端暂不提供
 *    （unavailable）」「读到真实数据（ok）」，空态只能由父级/子级在 ok 且确实为空时给出；
 * 3. error 只放最近一次读取失败的真实原因（脱敏后的可读文案），没有失败为 null。
 */
export type ManagePanelStatus = "idle" | "loading" | "ok" | "error" | "unavailable";

export interface ManagePanelState {
  status: ManagePanelStatus;
  /** 真实总数；未成功读取为 null（父页不得用 0 代替未知）。 */
  total: number | null;
  /** 服务端一次只返回了一部分（本批不是全部；本批条数见面板内说明）。 */
  truncated: boolean;
  /** 最近一次读取失败的可读原因；没有失败为 null。 */
  error: string | null;
}
