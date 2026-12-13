/**
 * QIO 0.3.8 #7：联网检查把全部不可用显示成「全部通道通过」的回归锁。
 *
 * 根因是界面按旧字段（channel / checked / ok / reason）读真实后端字段（id / check_state /
 * usable / configured / reason_code / message），于是每个通道都被当成「尚未检查」，
 * 「失败数」永远是 0 ⇒ 无论多少通道不可用都报「全部通道通过」。
 *
 * 这里锁两件事：
 * 1. 数据适配层（views/settings/searchChannelStatus.ts）两种形状都能如实归一；
 * 2. 组件入口：5 个通道失败 + 2 个未配置时**绝不**出现「全部通道通过」，数量与原因如实。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import { resetFloatPositions } from "../../../composables/floatingState";
import {
  adaptSearchChannels,
  summarizeSearchCheck,
  tallySearchChannels,
} from "../searchChannelStatus";
import { flushFrames, mountSettings, openCategory, sectionById } from "./settingsTestUtils";

vi.mock("../../../services/api", async () => {
  const { settingsApiModule } = await import("./settingsApiMock");
  return settingsApiModule();
});

vi.mock("../../../services/modelCatalog", async () => {
  const { modelCatalogModule } = await import("./settingsApiMock");
  return modelCatalogModule();
});

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  resetFloatPositions();
  document.body.innerHTML = "";
});

afterEach(() => {
  document.body.innerHTML = "";
});

/** 真实后端形状（GET/POST 返回的通道条目）。 */
function backendChannel(
  id: string,
  checkState: "unchecked" | "passed" | "failed",
  extra: Record<string, unknown> = {},
) {
  return {
    id,
    label: id,
    configured: true,
    enabled: true,
    usable: checkState === "passed" ? true : checkState === "failed" ? false : null,
    check_state: checkState,
    checked_at: "2026-12-13T00:00:00Z",
    reason_code: checkState === "failed" ? "unreachable" : checkState === "passed" ? "ok" : null,
    message: checkState === "failed" ? id + " 网络不可达" : "",
    ...extra,
  };
}

describe("searchChannelStatus 数据适配层（#7）", () => {
  it("真实后端字段：check_state / usable / configured / reason_code 归一成结论", () => {
    const views = adaptSearchChannels([
      backendChannel("bocha", "passed"),
      backendChannel("searxng", "failed", { reason_code: "json_disabled", message: "SearXNG 未开启 JSON 输出" }),
      backendChannel("exa", "unchecked"),
      backendChannel("bing", "failed", { configured: false, reason_code: "not_configured", message: "必应还没有配置" }),
      backendChannel("baidu", "failed", { enabled: false, reason_code: "disabled", message: "百度当前没有参与搜索" }),
    ]);
    expect(views.map((item) => [item.id, item.state])).toEqual([
      ["bocha", "passed"],
      ["searxng", "failed"],
      ["exa", "unchecked"],
      ["bing", "not_configured"],
      ["baidu", "disabled"],
    ]);
    expect(views[1].reason).toContain("JSON");
  });

  it("旧字段形状仍然兼容（checked / ok / reason）", () => {
    const views = adaptSearchChannels([
      { channel: "searxng", configured: true, checked: true, ok: true, reason: "" },
      { channel: "bocha", configured: true, checked: true, ok: false, reason: "连接被拒绝" },
      { channel: "keyless", configured: true, checked: false, ok: null, reason: "" },
    ]);
    expect(views.map((item) => [item.id, item.state])).toEqual([
      ["searxng", "passed"],
      ["bocha", "failed"],
      ["keyless", "unchecked"],
    ]);
    expect(views[1].reason).toBe("连接被拒绝");
  });

  it("5 个失败 + 2 个未配置：绝不报「全部通道通过」，数量与原因如实", () => {
    const channels = adaptSearchChannels([
      backendChannel("bocha", "failed", { configured: false, reason_code: "not_configured", message: "博查还没有配置" }),
      backendChannel("searxng", "failed", { configured: false, reason_code: "not_configured", message: "SearXNG 还没有配置" }),
      backendChannel("exa", "failed"),
      backendChannel("parallel", "failed"),
      backendChannel("duckduckgo", "failed", { reason_code: "blocked", message: "DuckDuckGo 要求人机验证（反爬）" }),
      backendChannel("bing", "failed"),
      backendChannel("baidu", "failed"),
    ]);
    const tally = tallySearchChannels(channels);
    expect(tally).toMatchObject({ total: 7, passed: 0, failed: 5, notConfigured: 2 });
    const report = summarizeSearchCheck(channels);
    expect(report.verdict).toBe("has_failures");
    expect(report.kind).toBe("warn");
    expect(report.text).not.toContain("全部通道通过");
    expect(report.text).toContain("失败 5");
    expect(report.text).toContain("未配置 2");
    // 每个失败通道的原因都保留
    expect(report.failures).toHaveLength(5);
    expect(report.detail).toContain("DuckDuckGo 要求人机验证");
    expect(report.detail.split("\n")).toHaveLength(5);
  });

  it("只有全部通道真实通过才说「全部通过」；有未配置 / 停用时分开说", () => {
    const allPassed = summarizeSearchCheck(
      adaptSearchChannels([backendChannel("a", "passed"), backendChannel("b", "passed")]),
    );
    expect(allPassed.verdict).toBe("all_passed");
    expect(allPassed.text).toBe("连接检查完成：全部 2 个通道通过");

    const someNotConfigured = summarizeSearchCheck(
      adaptSearchChannels([
        backendChannel("a", "passed"),
        backendChannel("b", "failed", { configured: false, reason_code: "not_configured" }),
      ]),
    );
    expect(someNotConfigured.text).not.toContain("全部通道通过");
    expect(someNotConfigured.text).toContain("通过 1");
    expect(someNotConfigured.text).toContain("未配置 1");
  });

  it("没有可检查的通道时直接说明（不拿「没有结论」当「通过」）", () => {
    const report = summarizeSearchCheck(
      adaptSearchChannels([
        backendChannel("bocha", "failed", { configured: false, reason_code: "not_configured" }),
        backendChannel("searxng", "failed", { configured: false, reason_code: "not_configured" }),
      ]),
    );
    expect(report.verdict).toBe("no_checkable");
    expect(report.text).toContain("没有可检查的通道");
  });
});

describe("#7 组件入口：检查结果按真实结论统计", () => {
  it("5 个通道失败 + 2 个未配置：界面不出现「全部通道通过」，逐项原因可见", async () => {
    const { api } = await import("../../../services/api");
    (api.checkSearch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      channels: [
        backendChannel("bocha", "failed", {
          configured: false,
          enabled: false,
          reason_code: "not_configured",
          message: "博查还没有配置（没有可检查的凭据或地址）",
        }),
        backendChannel("searxng", "failed", {
          configured: false,
          enabled: false,
          reason_code: "not_configured",
          message: "SearXNG（自建）还没有配置",
        }),
        backendChannel("exa", "failed", { label: "Exa 搜索（免密钥）", message: "Exa 搜索（免密钥）网络不可达" }),
        backendChannel("parallel", "failed", { label: "Parallel 搜索（免密钥）", message: "Parallel 搜索（免密钥）响应超时" }),
        backendChannel("duckduckgo", "failed", { label: "DuckDuckGo（免密钥）", message: "DuckDuckGo（免密钥）要求人机验证（反爬）" }),
        backendChannel("bing", "failed", { label: "必应", message: "必应返回 429（被限流）" }),
        backendChannel("baidu", "failed", { label: "百度", message: "百度要求人机验证（反爬）" }),
      ],
    });

    const w = await mountSettings();
    await openCategory(w, "models");
    const models = sectionById(w, "models");
    await models.find('[data-testid="settings-search-check"]').trigger("click");
    await flushFrames();

    const notice = models.find(".set-notice");
    expect(notice.exists()).toBe(true);
    const text = notice.text();
    expect(text).not.toContain("全部通道通过");
    expect(text).toContain("失败 5");
    expect(text).toContain("未配置 2");
    // 逐通道失败原因在技术详情里可见（不是只报一个数字）
    const detail = models.find('[data-settings-notice] details').text();
    expect(detail).toContain("DuckDuckGo（免密钥）要求人机验证");
    expect(detail).toContain("必应返回 429");
    // 真实通道也各自有一行状态，不把失败藏在聚合行里
    const duck = models.find('[data-search-channel="duckduckgo"]');
    expect(duck.exists()).toBe(true);
    expect(duck.find("[data-channel-check-state]").attributes("data-channel-check-state")).toBe("failed");
    w.unmount();
  });

  it("配置改动后旧的检查结论失效：不再展示上一次「全部通过」", async () => {
    const { api } = await import("../../../services/api");
    (api.getSearchSettings as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      searxng_url: "https://old.example",
      bocha_has_key: false,
      keyless_fallback: true,
      top_k_default: 5,
      max_fetch_chars: 15000,
    });
    (api.checkSearch as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      channels: [
        backendChannel("exa", "passed", { label: "Exa 搜索（免密钥）" }),
        backendChannel("parallel", "passed", { label: "Parallel 搜索（免密钥）" }),
        backendChannel("duckduckgo", "passed", { label: "DuckDuckGo（免密钥）" }),
        backendChannel("bing", "passed", { label: "必应" }),
        backendChannel("baidu", "passed", { label: "百度" }),
        backendChannel("searxng", "passed", { label: "SearXNG（自建）" }),
        backendChannel("bocha", "passed", { label: "博查" }),
      ],
    });

    const w = await mountSettings();
    await openCategory(w, "models");
    const models = sectionById(w, "models");
    await models.find('[data-testid="settings-search-check"]').trigger("click");
    await flushFrames();
    expect(models.find(".set-notice").text()).toContain("全部 7 个通道通过");
    expect(models.text()).toContain("上次检查");

    // 改 SearXNG 地址并保存：旧的「全部通过」属于旧地址，必须失效
    await models.find('[data-settings-fold-toggle="models.search.advanced"]').trigger("click");
    await nextTick();
    await models.find('input[aria-label="自建 SearXNG 地址"]').setValue("https://new.example");
    await nextTick();
    await models
      .find('[data-settings-group="models.search"] [data-settings-action="save"]')
      .trigger("click");
    await flushFrames();

    const searxng = models.find('[data-search-channel="searxng"]');
    expect(searxng.text()).toContain("尚未检查");
    expect(searxng.text()).not.toContain("检查通过");
    expect(models.text()).not.toContain("全部 7 个通道通过");
    expect(models.text()).not.toContain("上次检查");
    w.unmount();
  });
});
