/**
 * 轮次标签（界面文案统一中文）。
 *
 * 之前是 `TURN 01` / `NOW` 这类英文 HUD 标签；视觉语言（等宽、小字、低对比）
 * 保留，但标签本身改成中文，避免中英混排。
 */
export function turnLabel(index: number, isCurrentRunning: boolean): string {
  if (isCurrentRunning) return "本轮";
  return `第 ${String(index).padStart(2, "0")} 轮`;
}

/**
 * 这一轮的用户消息是否已经显示了发送时间（07）。
 *
 * 用户消息的 `.meta` 会显示时间；此时轮次标题不再重复写同一分钟。
 * 时间无效 / 缺失时用户消息本身显示「──」，按「没有可见时间」处理，
 * 轮次标题仍保留自己的时间。只做展示判断，不改任何消息数据。
 */
export function hasUserMessageTime(
  userMessages: readonly { createdAt?: string | null }[],
): boolean {
  return userMessages.some((message) => {
    const raw = String(message.createdAt ?? "");
    if (!raw) return false;
    return !Number.isNaN(new Date(raw).getTime());
  });
}
