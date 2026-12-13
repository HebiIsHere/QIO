/**
 * #17：已撤销的连接不能再被展示成「Key 已验证可用」，也不提供无效启停。
 *
 * 历史验证结论不删除：它继续留在「用量与记录」里；但「现在能不能用」由撤销状态
 * 优先决定（历史结论 ≠ 当前可用性）。
 */
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ConnectionCard from "../ConnectionCard.vue";
import type { ModelConnection } from "../../../services/modelCatalog";

function connection(overrides: Partial<ModelConnection> = {}): ModelConnection {
  return {
    credentialId: "key_revoked",
    name: "f test",
    endpoint: "https://api.example.com/v1",
    kind: "openai",
    providerId: null,
    providerName: null,
    enabled: true,
    status: "active",
    verifyState: "verified",
    budget: null,
    budgetUsed: 0,
    budgetLeft: null,
    models: [],
    ...overrides,
  };
}

const credential = {
  version: 2,
  verified_at: "2026-12-13T07:45:15+00:00",
  verify_error: null,
  usage_input: 0,
  usage_output: 0,
} as never;

function mountCard(conn: ModelConnection) {
  return mount(ConnectionCard, {
    props: {
      connection: conn,
      credential,
      usages: [],
      discovery: null,
      defaultModel: null,
    },
  });
}

describe("#17 已撤销连接的状态投影", () => {
  it("撤销优先：标题与验证徽标都说当前不可用，不再出现「Key 已验证可用」", () => {
    const w = mountCard(connection({ status: "revoked" }));
    const head = w.find(".conn__title").text();
    expect(head).toContain("已撤销");
    expect(head).toContain("已撤销，当前不可用");
    expect(head).not.toContain("Key 已验证可用");
    w.unmount();
  });

  it("概览说明历史验证保留在哪里，而不是把历史结论当现在的能力", () => {
    const w = mountCard(connection({ status: "revoked" }));
    expect(w.find("[data-test='connection-revoked-verify-hint']").text()).toContain(
      "用量与记录",
    );
    expect(w.text()).not.toContain("Key 已验证可用");
    w.unmount();
  });

  it("管理页不提供无效启停，也不允许对已撤销连接重新验证", async () => {
    const w = mountCard(connection({ status: "revoked" }));
    const manageTab = w.findAll("button.tab").find((b) => b.text().trim() === "管理");
    expect(manageTab).toBeTruthy();
    await manageTab!.trigger("click");
    expect(w.text()).toContain("不能启停");
    expect(w.text()).not.toContain("停用\n");
    const labels = w.findAll("button").map((b) => b.text().trim());
    expect(labels).not.toContain("停用");
    expect(labels).not.toContain("启用");
    const verifyButton = w
      .findAll("button")
      .find((b) => b.text().trim() === "重新验证");
    expect(verifyButton?.attributes("disabled")).toBeDefined();
    w.unmount();
  });

  it("历史验证时间仍在「用量与记录」里可查", async () => {
    const w = mountCard(connection({ status: "revoked" }));
    const usageTab = w.findAll("button.tab").find((b) => b.text().trim() === "用量与记录");
    expect(usageTab).toBeTruthy();
    await usageTab!.trigger("click");
    expect(w.text()).toContain("2026-12-13T07:45:15+00:00");
    w.unmount();
  });

  it("正常连接不回归：仍显示「Key 已验证可用」与启停操作", () => {
    const w = mountCard(connection());
    expect(w.find(".conn__title").text()).toContain("Key 已验证可用");
    const manageTab = w.findAll("button.tab").find((b) => b.text().trim() === "管理");
    expect(manageTab).toBeTruthy();
    w.unmount();
  });
});
