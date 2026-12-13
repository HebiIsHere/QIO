/**
 * 联网搜索通道状态的**数据适配层**（#7）。
 *
 * 为什么单独一个模块：后端 /api/settings/search/status|check 返回的真实字段是
 * `{id, label, configured, enabled, usable, check_state, reason_code, message, checked_at}`，
 * 而界面早期是按 `{channel, checked, ok, reason}` 读的。两边字段名不同，一旦把映射散在
 * 模板与判断里，就会把「5 个已配置通道全部不可达、2 个未配置」显示成「全部通道通过」——
 * 即界面把「没有读到结论」当成了「没有失败」。
 *
 * 这里做三件事，且只在这里做：
 * 1. 把两种形状（真实后端字段 / 旧字段夹具）归一成同一个视图对象；
 * 2. 把「未配置 / 已停用」从「检查失败」里分出来（它们不是检查结论）；
 * 3. 给出**可核对的数量结论**：通过 / 失败 / 未配置 / 停用 / 未检查，只有全部通道都
 *    真实通过才允许说「全部通道通过」。
 *
 * 组件与模板只消费本模块的视图对象，不再各自解释原始字段。
 */

/** 通道的结论分类：passed/failed 才是「检查结论」，其余三种都不是。 */
export type SearchChannelState =
  | "passed"
  | "failed"
  | "unchecked"
  | "not_configured"
  | "disabled";

export interface SearchChannelView {
  /** 通道 id（真实后端为 id，旧后端为 channel） */
  id: string;
  /** 展示名（后端 label，缺省用 id） */
  label: string;
  configured: boolean;
  enabled: boolean;
  state: SearchChannelState;
  /** 一次真实检查的结论；没检查过是 null */
  usable: boolean | null;
  reasonCode: string | null;
  /** 给用户看的原因（不含密钥）；无原因时为空串 */
  reason: string;
  /** 这条结论的检查时间（ISO 字符串）；未知为空串 */
  checkedAt: string;
}

/** 原始通道条目：真实后端字段与旧字段都接受（只读，不改动调用方的对象）。 */
export interface RawSearchChannel {
  // 真实后端字段
  id?: unknown;
  label?: unknown;
  configured?: unknown;
  enabled?: unknown;
  usable?: unknown;
  check_state?: unknown;
  reason_code?: unknown;
  message?: unknown;
  checked_at?: unknown;
  // 旧字段（旧后端 / 早期接口夹具）
  channel?: unknown;
  checked?: unknown;
  ok?: unknown;
  reason?: unknown;
  detail?: unknown;
}

/** 原因码 → 中文（只在后端没给 message 时补位；不编造原因）。 */
const REASON_LABELS: Record<string, string> = {
  not_configured: "还没有配置（没有可检查的凭据或地址）",
  disabled: "当前没有参与搜索",
  unreachable: "网络不可达",
  timeout: "响应超时",
  rate_limit: "被限流",
  invalid_key: "凭据无效",
  blocked: "要求人机验证（反爬）",
  http_error: "服务返回错误",
  bad_response: "返回格式异常",
  json_disabled: "SearXNG 未开启 JSON 输出",
  empty: "返回空结果",
  unknown: "未知原因",
};

function asText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function asBool(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

/**
 * 单条通道 → 视图对象。无法识别（没有 id/channel）时返回 null（不编造通道）。
 */
export function adaptSearchChannel(raw: unknown): SearchChannelView | null {
  if (!raw || typeof raw !== "object") return null;
  const data = raw as RawSearchChannel;
  const id = asText(data.id) || asText(data.channel);
  if (!id) return null;

  const configured = asBool(data.configured) ?? true;
  const enabled = asBool(data.enabled) ?? true;
  const legacyChecked = asBool(data.checked);
  const legacyOk = asBool(data.ok);

  const usable =
    asBool(data.usable) ?? (legacyChecked === null ? null : legacyChecked ? legacyOk === true : null);

  let checkState = asText(data.check_state);
  if (!checkState) {
    if (legacyChecked === null) checkState = "unchecked";
    else checkState = legacyChecked ? (legacyOk ? "passed" : "failed") : "unchecked";
  }

  const reasonCode = asText(data.reason_code) || null;
  const reason =
    asText(data.message) ||
    asText(data.reason) ||
    asText(data.detail) ||
    (reasonCode ? REASON_LABELS[reasonCode] ?? reasonCode : "");

  const label = asText(data.label) || id;
  const checkedAt = asText(data.checked_at);

  let state: SearchChannelState;
  if (!configured || checkState === "not_configured" || reasonCode === "not_configured") {
    state = "not_configured";
  } else if (!enabled || checkState === "disabled" || reasonCode === "disabled") {
    state = "disabled";
  } else if (checkState === "passed" && usable !== false) {
    state = "passed";
  } else if (checkState === "failed" || usable === false) {
    state = "failed";
  } else {
    state = "unchecked";
  }

  return {
    id,
    label,
    configured,
    enabled,
    state,
    usable,
    reasonCode,
    reason,
    checkedAt,
  };
}

/** 批量适配（保持后端顺序，丢弃无法识别的条目）。 */
export function adaptSearchChannels(raw: unknown): SearchChannelView[] {
  if (!Array.isArray(raw)) return [];
  const out: SearchChannelView[] = [];
  for (const entry of raw) {
    const view = adaptSearchChannel(entry);
    if (view) out.push(view);
  }
  return out;
}

export interface SearchCheckTally {
  total: number;
  passed: number;
  failed: number;
  unchecked: number;
  notConfigured: number;
  disabled: number;
  /** 真正可检查的通道：已配置且参与搜索 */
  checkable: number;
}

export function tallySearchChannels(channels: SearchChannelView[]): SearchCheckTally {
  const tally: SearchCheckTally = {
    total: channels.length,
    passed: 0,
    failed: 0,
    unchecked: 0,
    notConfigured: 0,
    disabled: 0,
    checkable: 0,
  };
  for (const channel of channels) {
    if (channel.configured && channel.enabled) tally.checkable += 1;
    if (channel.state === "passed") tally.passed += 1;
    else if (channel.state === "failed") tally.failed += 1;
    else if (channel.state === "not_configured") tally.notConfigured += 1;
    else if (channel.state === "disabled") tally.disabled += 1;
    else tally.unchecked += 1;
  }
  return tally;
}

export interface SearchCheckReport {
  tally: SearchCheckTally;
  /** all_passed：每个通道都真实通过；has_failures：存在失败；no_checkable：没有可检查的通道；inconclusive：没有给出结论 */
  verdict: "all_passed" | "has_failures" | "no_checkable" | "inconclusive";
  kind: "ok" | "warn" | "info" | "err";
  text: string;
  /** 逐通道失败原因（「通道：原因」每行一条；没有失败时为空串） */
  detail: string;
  failures: { id: string; label: string; reason: string }[];
}

function countsText(tally: SearchCheckTally): string {
  const parts: string[] = ["通过 " + tally.passed];
  if (tally.failed > 0) parts.push("失败 " + tally.failed);
  if (tally.notConfigured > 0) parts.push("未配置 " + tally.notConfigured);
  if (tally.disabled > 0) parts.push("停用 " + tally.disabled);
  if (tally.unchecked > 0) parts.push("未检查 " + tally.unchecked);
  return parts.join(" · ");
}

/**
 * 把「这次检查的真实结论」写成一句可核对的话。
 *
 * 关键约束（#7 的验收）：**只有每个通道都真实通过**才说「全部通道通过」；
 * 未配置 / 停用 / 未检查都不是通过，失败必须连同数量与原因一起说清楚。
 */
export function summarizeSearchCheck(channels: SearchChannelView[]): SearchCheckReport {
  const tally = tallySearchChannels(channels);
  const failures = channels
    .filter((channel) => channel.state === "failed")
    .map((channel) => ({
      id: channel.id,
      label: channel.label,
      reason: channel.reason || "服务端没有给出失败原因",
    }));
  const detail = failures.map((item) => item.label + "：" + item.reason).join("\n");

  if (tally.total === 0) {
    return {
      tally,
      verdict: "inconclusive",
      kind: "info",
      text: "连接检查完成，但没有通道返回状态：这次没有可用的检查结论。",
      detail: "",
      failures,
    };
  }

  if (tally.checkable === 0) {
    return {
      tally,
      verdict: "no_checkable",
      kind: "info",
      text:
        "没有可检查的通道：先配置博查 API Key 或 SearXNG 地址（或开启免密钥通道），再检查连接。",
      detail: "",
      failures,
    };
  }

  if (tally.failed > 0) {
    return {
      tally,
      verdict: "has_failures",
      kind: "warn",
      text: "连接检查完成：" + countsText(tally),
      detail,
      failures,
    };
  }

  if (tally.unchecked > 0) {
    return {
      tally,
      verdict: "inconclusive",
      kind: "warn",
      text: "连接检查完成，但有通道没有给出结论：" + countsText(tally),
      detail,
      failures,
    };
  }

  if (tally.passed === tally.total && tally.total > 0) {
    return {
      tally,
      verdict: "all_passed",
      kind: "ok",
      text: "连接检查完成：全部 " + tally.passed + " 个通道通过",
      detail: "",
      failures,
    };
  }

  // 有通道通过、其余是未配置 / 停用：不是「全部通过」，如实分开说。
  return {
    tally,
    verdict: "inconclusive",
    kind: "info",
    text: "连接检查完成：" + countsText(tally) + "（未配置 / 停用的通道不参与检查）",
    detail,
    failures,
  };
}
