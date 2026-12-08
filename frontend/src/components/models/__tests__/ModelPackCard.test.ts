/**
 * 语义检索模型包卡片：只按真实服务回执呈现状态，不预演完成。
 *
 * 覆盖：未下载 / 下载中进度 / 安装失败重试（原始错误按需展开）/
 * 已安装（重启口径以回执为准）/ 浏览器预览诚实降级。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount, type VueWrapper } from "@vue/test-utils";

const mocks = vi.hoisted(() => ({
  readModelPackStatus: vi.fn(),
  installModelPack: vi.fn(),
  listenModelPackProgress: vi.fn(),
  reloadLocalModel: vi.fn(),
}));

vi.mock("../../../services/modelPack", () => ({
  readModelPackStatus: mocks.readModelPackStatus,
  installModelPack: mocks.installModelPack,
  listenModelPackProgress: mocks.listenModelPackProgress,
}));

vi.mock("../../../services/localModel", () => ({
  reloadLocalModel: mocks.reloadLocalModel,
}));

import ModelPackCard from "../ModelPackCard.vue";

function status(overrides: Record<string, unknown> = {}) {
  return {
    ready: false,
    state: "not-ready",
    name: "bge-small-zh-v1.5",
    variant: "fp32",
    version: "9e1a582d241c",
    detail: "bge-small-zh-v1.5 fp32 未就位（需下载 57671680 字节，2 个下载地址）",
    ...overrides,
  };
}

const mounted: VueWrapper[] = [];
async function mountCard(): Promise<VueWrapper> {
  const wrapper = mount(ModelPackCard, { attachTo: document.body });
  mounted.push(wrapper);
  await flushPromises();
  return wrapper;
}

let progressHandler: ((value: { downloaded: number; total: number }) => void) | null = null;

beforeEach(() => {
  vi.clearAllMocks();
  progressHandler = null;
  mocks.listenModelPackProgress.mockImplementation(
    async (handler: (value: { downloaded: number; total: number }) => void) => {
      progressHandler = handler;
      return () => {};
    },
  );
  // 默认：下完就能热接成功（热接是一条独立的能力，下面的用例按需覆盖失败分支）
  mocks.reloadLocalModel.mockResolvedValue({ enabled: true, backend: "onnx" });
});

afterEach(() => {
  for (const wrapper of mounted) wrapper.unmount();
  mounted.length = 0;
  document.body.innerHTML = "";
});

describe("ModelPackCard · 真实状态", () => {
  it("未下载：明确结论 + 下载动作；技术详情按需展开大小/版本，不在主界面堆原始数据", async () => {
    mocks.readModelPackStatus.mockResolvedValue(status());
    const wrapper = await mountCard();
    expect(wrapper.find('[data-testid="model-pack-state"]').text()).toContain("未下载");
    expect(wrapper.find('[data-testid="model-pack-install"]').text()).toBe("下载模型包");
    const details = wrapper.find('[data-testid="model-pack-details"]');
    expect(details.exists()).toBe(true);
    // details 收起时也应保留内容（按需展开，不是删掉信息）
    expect(details.text()).toContain("bge-small-zh-v1.5");
    expect(details.text()).toContain("9e1a582d241c");
    expect(details.text()).toContain("57671680");
  });

  it("下载中：进度来自真实进度事件；结束后进度消失", async () => {
    mocks.readModelPackStatus.mockResolvedValue(status());
    let resolveInstall: (value: unknown) => void = () => {};
    mocks.installModelPack.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveInstall = resolve;
        }),
    );
    const wrapper = await mountCard();
    await wrapper.find('[data-testid="model-pack-install"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="model-pack-progress"]').exists()).toBe(true);
    progressHandler?.({ downloaded: 30 * 1024 * 1024, total: 60 * 1024 * 1024 });
    await flushPromises();
    expect(wrapper.find(".pack__bar").attributes("style")).toContain("50%");
    expect(wrapper.find(".pack__progress-text").text()).toContain("30.0 / 60.0 MB");

    mocks.readModelPackStatus.mockResolvedValue(status({ ready: true, state: "ok" }));
    resolveInstall({ installed: true, reason: "downloaded", bytes_used: 60 * 1024 * 1024, source: "https://example/x.zip" });
    await flushPromises();
    expect(wrapper.find('[data-testid="model-pack-progress"]').exists()).toBe(false);
    // 热接成功：切到「无需重启」，不再要求用户重启应用
    expect(wrapper.find('[data-testid="model-pack-installed"]').text()).toContain("已启用");
    expect(wrapper.find('[data-testid="model-pack-installed"]').text()).toContain("无需重启");
    expect(mocks.reloadLocalModel).toHaveBeenCalledTimes(1);
  });

  it("安装失败：主界面只说可重试，原始错误收进技术详情；重试重发真实安装", async () => {
    mocks.readModelPackStatus.mockResolvedValue(status());
    mocks.installModelPack.mockRejectedValueOnce("全部下载地址都失败：HTTP 522");
    const wrapper = await mountCard();
    await wrapper.find('[data-testid="model-pack-install"]').trigger("click");
    await flushPromises();

    const error = wrapper.find('[data-testid="model-pack-error"]');
    expect(error.text()).toContain("安装失败");
    expect(error.text()).not.toContain("HTTP 522"); // 主界面不喷原始错误
    expect(wrapper.find('[data-testid="model-pack-details"]').text()).toContain(
      "全部下载地址都失败：HTTP 522",
    );
    const retry = wrapper.find('[data-testid="model-pack-install"]');
    expect(retry.text()).toBe("重试下载");

    mocks.readModelPackStatus.mockResolvedValue(status({ ready: true, state: "ok" }));
    mocks.installModelPack.mockResolvedValueOnce({
      installed: true,
      reason: "downloaded",
      bytes_used: 1024,
      source: "https://example/x.zip",
    });
    await retry.trigger("click");
    await flushPromises();
    expect(mocks.installModelPack).toHaveBeenCalledTimes(2);
    expect(wrapper.find('[data-testid="model-pack-error"]').exists()).toBe(false);
  });

  it("迁移完成：重启要求来自原回执（migrated），不把已就位说成必须重启", async () => {
    mocks.readModelPackStatus.mockResolvedValueOnce(status());
    mocks.readModelPackStatus.mockResolvedValue(status({ ready: true, state: "ok" }));
    mocks.installModelPack.mockResolvedValueOnce({
      installed: false,
      reason: "migrated",
      bytes_used: 0,
      source: "install-dir",
    });
    const wrapper = await mountCard();
    await wrapper.find('[data-testid="model-pack-install"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="model-pack-installed"]').text()).toContain("已启用");
    expect(wrapper.find('[data-testid="model-pack-installed"]').text()).toContain("无需重启");
  });

  it("already-ready：本次没有变化，不声称需要重启", async () => {
    mocks.readModelPackStatus.mockResolvedValue(status());
    mocks.installModelPack.mockResolvedValueOnce({
      installed: false,
      reason: "already-ready",
      bytes_used: 0,
      source: "",
    });
    const wrapper = await mountCard();
    await wrapper.find('[data-testid="model-pack-install"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[data-testid="model-pack-installed"]').text()).toContain("无需重启");
    expect(wrapper.find('[data-testid="model-pack-installed"]').text()).not.toContain("重启 QIO");
  });

  it("热接失败时如实退回「重启后生效」，不冒充已启用", async () => {
    mocks.readModelPackStatus.mockResolvedValueOnce(status());
    mocks.readModelPackStatus.mockResolvedValue(status({ ready: true, state: "ok" }));
    mocks.installModelPack.mockResolvedValueOnce({
      installed: false,
      reason: "already-ready",
      bytes_used: 0,
      source: "",
    });
    mocks.reloadLocalModel.mockRejectedValueOnce(new Error("后端还没起来"));
    const wrapper = await mountCard();
    await wrapper.find('[data-testid="model-pack-install"]').trigger("click");
    await flushPromises();
    const text = wrapper.find('[data-testid="model-pack-installed"]').text();
    expect(text).toContain("重启");
    expect(text).not.toContain("已启用");
  });

  it("浏览器预览没有桌面壳：如实说明不能下载，不伪造安装按钮", async () => {
    mocks.readModelPackStatus.mockResolvedValue(null);
    const wrapper = await mountCard();
    expect(wrapper.find('[data-testid="model-pack-state"]').text()).toContain("没有桌面壳");
    expect(wrapper.find('[data-testid="model-pack-install"]').exists()).toBe(false);
  });
});
