// @vitest-environment node
import { describe, expect, it } from "vitest";
import { hasUserMessageTime, turnLabel } from "../turnLabel";

describe("turnLabel", () => {
  it("普通轮次用「第 NN 轮」", () => {
    expect(turnLabel(1, false)).toBe("第 01 轮");
    expect(turnLabel(12, false)).toBe("第 12 轮");
  });

  it("正在运行的那一轮显示「本轮」", () => {
    expect(turnLabel(3, true)).toBe("本轮");
  });

  it("07：用户消息已经有可见时间时，轮次标题不再重复时间", () => {
    expect(hasUserMessageTime([{ createdAt: "2026-12-04T10:00:00+08:00" }])).toBe(true);
    // 没有用户消息 / 时间缺失或无效 → 轮次标题仍可显示自己的时间
    expect(hasUserMessageTime([])).toBe(false);
    expect(hasUserMessageTime([{ createdAt: "" }])).toBe(false);
    expect(hasUserMessageTime([{ createdAt: "not-a-date" }])).toBe(false);
  });

  it("不再出现 TURN / NOW 这类英文标签", () => {
    for (const label of [turnLabel(1, false), turnLabel(1, true)]) {
      expect(label).not.toMatch(/TURN|NOW/);
    }
  });
});
