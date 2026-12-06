/**
 * [R28-C] 附件预览可用性 = 可读状态 + 格式能力 + 当前上下文入口。
 *
 * 修复前红：扩展名只判断格式能力 —— 准备中 / 丢失 / 失败 / 当前没有预览入口的附件
 * 仍显示「可本地预览」，消息区甚至给一个点了打不开的预览按钮；摘要、详情、按钮
 * 三处各写一套口径。
 *
 * 这一组用例锁死：
 *   * 同一后缀 .png 下，只有状态可读（ready / changed）且当前上下文真有入口才可预览；
 *   * 可发送（isSendable）与可预览相互独立：准备中的附件不可预览，但不可预览格式仍可发送；
 *   * 摘要（brief）、详情（fact lines）与预览按钮共用同一句原因，按钮只在真正可用时出现；
 *   * 恢复操作按 attachmentActions 既有规则出现（重试 / 重新定位 / 重新上传），
 *     预览不可用原因指向的正是那个真实可用的操作；
 *   * 无预览宿主（输入区 / 预览桥未接线）时不冒充可预览。
 *
 * 运行：cd frontend; npx vitest run src/components/__tests__/AttachmentPreviewAvailability.test.ts
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import AttachmentChip from "../AttachmentChip.vue";
import MessageItem from "../MessageItem.vue";
import { registerConversationPreviewOpener } from "../conversation/previewBridge";
import { ATTACHMENT_PREVIEW_REASONS, attachmentPreviewAvailabilityOf } from "../mediaFacts";
import { isSendable, type AttachmentRef } from "../../services/attachments";
import type { StreamMessage } from "../../stores/session";

function ref(over: Partial<AttachmentRef> = {}): AttachmentRef {
  return {
    id: "att_img",
    name: "示意图.png",
    sizeBytes: 2048,
    kind: "copy",
    display: "已保存副本",
    state: "ready",
    error: null,
    actions: [],
    ...over,
  };
}

function chip(attachment: AttachmentRef, extra: { previewable?: boolean } = {}) {
  return mount(AttachmentChip, { props: { attachment, ...extra } });
}

function briefText(w: ReturnType<typeof chip>): string {
  const node = w.find('[data-test="attach-media-brief"]');
  return node.exists() ? node.text() : "";
}

function detailText(w: ReturnType<typeof chip>): string {
  const node = w.find('[data-test="attach-fact-details"]');
  return node.exists() ? node.text() : "";
}

function previewButton(w: ReturnType<typeof chip>) {
  return w.find('[data-test="attach-preview"]');
}

function buttonTexts(w: ReturnType<typeof chip>): string[] {
  return w.findAll("button").map((button) => button.text());
}

describe("预览可用性：可读状态 / 格式能力 / 当前入口，三件事都算数", () => {
  it("同一后缀 .png：ready 可预览；prepared / missing / failed 各自给出具体、可读的原因", () => {
    const ready = attachmentPreviewAvailabilityOf(ref(), { entryAvailable: true });
    expect(ready).toMatchObject({
      available: true,
      reason: "",
      readable: true,
      formatSupported: true,
      entryAvailable: true,
    });

    const prepared = attachmentPreviewAvailabilityOf(ref({ state: "prepared" }), { entryAvailable: true });
    expect(prepared.available).toBe(false);
    expect(prepared.reason).toBe("准备中，还没有可预览的文件");

    const missing = attachmentPreviewAvailabilityOf(ref({ state: "missing", actions: ["relocate"] }), { entryAvailable: true });
    expect(missing.available).toBe(false);
    expect(missing.reason).toBe("文件不在原位，先重新定位");

    const failed = attachmentPreviewAvailabilityOf(ref({ state: "failed", actions: ["retry"] }), { entryAvailable: true });
    expect(failed.available).toBe(false);
    expect(failed.reason).toBe("读取失败，先重试");
  });

  it("changed 与 ready 同口径（可读）；暂时无法确认不冒充可读", () => {
    const changed = attachmentPreviewAvailabilityOf(ref({ state: "changed" }), { entryAvailable: true });
    expect(changed.readable).toBe(true);
    expect(changed.available).toBe(true);

    const unconfirmed = attachmentPreviewAvailabilityOf(ref({ unconfirmed: true }), { entryAvailable: true });
    expect(unconfirmed.available).toBe(false);
    // 暂时无法确认时后端给的可恢复动作只有「重新核对」：原因必须指向它。
    expect(unconfirmed.reason).toBe(ATTACHMENT_PREVIEW_REASONS.unconfirmed + "，先重试");
  });

  it("扩展名只判断格式能力：.tiff 不可内联预览；有格式能力但没有入口时 .png 也不可用", () => {
    const unsupported = attachmentPreviewAvailabilityOf(ref({ name: "扫描件.tiff" }), { entryAvailable: true });
    expect(unsupported.formatSupported).toBe(false);
    expect(unsupported.readable).toBe(true);
    expect(unsupported.available).toBe(false);
    expect(unsupported.reason).toBe("这种图片格式不能内联预览（可以打开副本或下载）");

    const noEntry = attachmentPreviewAvailabilityOf(ref(), { entryAvailable: false });
    expect(noEntry.formatSupported).toBe(true);
    expect(noEntry.readable).toBe(true);
    expect(noEntry.available).toBe(false);
    expect(noEntry.reason).toBe("当前没有预览入口");
  });

  it("恢复提示跟 attachmentActions 走：浏览器上传失败指向「重新上传」而不是不存在的「重试」", () => {
    const failedUpload = attachmentPreviewAvailabilityOf(
      ref({ state: "failed", kind: "copy", actions: ["reupload"], sourcePath: null }),
      { entryAvailable: true },
    );
    expect(failedUpload.reason).toBe("读取失败，先重新上传");
    expect(failedUpload.reason).not.toContain("先重试");
  });
});

describe("AttachmentChip：摘要 / 详情 / 按钮同一口径", () => {
  /**
   * 同一组用例只改附件状态 / 格式 / 入口：
   *   * 可用图片、准备中图片、丢失图片、失败图片 都是 .png（只看状态）；
   *   * 不可预览格式换成同目录的 .tiff；
   *   * 无预览宿主仍是可读的 .png，只是当前上下文不传入口。
   */
  const cases = [
    {
      label: "可用图片",
      attachment: () => ref({ id: "att_ready" }),
      previewable: true,
      sendable: true,
      previewNow: true,
      reason: "",
    },
    {
      label: "准备中图片",
      attachment: () => ref({ id: "att_prepared", state: "prepared" }),
      previewable: true,
      sendable: false,
      previewNow: false,
      reason: "准备中，还没有可预览的文件",
    },
    {
      label: "丢失图片",
      attachment: () => ref({ id: "att_missing", state: "missing", actions: ["relocate"] }),
      previewable: true,
      sendable: false,
      previewNow: false,
      reason: "文件不在原位，先重新定位",
    },
    {
      label: "失败图片",
      attachment: () => ref({ id: "att_failed", state: "failed", error: "复制失败：磁盘已满", actions: ["retry"] }),
      previewable: true,
      sendable: false,
      previewNow: false,
      reason: "读取失败，先重试",
    },
    {
      label: "不可预览格式",
      attachment: () => ref({ id: "att_tiff", name: "扫描件.tiff" }),
      previewable: true,
      sendable: true,
      previewNow: false,
      reason: "这种图片格式不能内联预览（可以打开副本或下载）",
    },
    {
      label: "无预览宿主",
      attachment: () => ref({ id: "att_no_host" }),
      previewable: false,
      sendable: true,
      previewNow: false,
      reason: "当前没有预览入口",
    },
  ] as const;

  for (const item of cases) {
    it(`${item.label}：可发送与可预览独立变化，预览按钮只在真正可用时出现`, () => {
      const attachment = item.attachment();
      // 发送口径是另一件事实：准备中不可发送；不可预览格式 / 无入口仍可发送。
      expect(isSendable(attachment)).toBe(item.sendable);

      const w = chip(attachment, { previewable: item.previewable });
      expect(previewButton(w).exists()).toBe(item.previewNow);

      if (item.previewNow) {
        expect(briefText(w)).toContain("可本地预览");
        expect(detailText(w)).toContain("本地预览：可用");
      } else {
        // 摘要与详情使用同一句原因，不是各写一套。
        expect(briefText(w), "摘要没有给出预览不可用原因").toContain(item.reason);
        expect(detailText(w), "详情没有给出同一句预览不可用原因").toContain(item.reason);
        expect(w.find('[data-test="attach-media-brief"]').attributes("data-preview")).toBe("false");
      }
      w.unmount();
    });
  }

  it("丢失 / 失败：恢复按钮按 attachmentActions 出现，不出现走不通的预览入口", () => {
    const missing = chip(ref({ state: "missing", actions: ["relocate"] }), { previewable: true });
    expect(buttonTexts(missing)).toContain("重新定位");
    expect(buttonTexts(missing)).not.toContain("重试");
    expect(previewButton(missing).exists()).toBe(false);
    missing.unmount();

    const failed = chip(ref({ state: "failed", actions: ["retry"] }), { previewable: true });
    expect(buttonTexts(failed)).toContain("重试");
    expect(buttonTexts(failed)).not.toContain("重新定位");
    expect(previewButton(failed).exists()).toBe(false);
    failed.unmount();

    const failedUpload = chip(
      ref({ state: "failed", actions: ["reupload"], sourcePath: null }),
      { previewable: true },
    );
    expect(buttonTexts(failedUpload)).toContain("重新上传");
    expect(buttonTexts(failedUpload)).not.toContain("重试");
    expect(briefText(failedUpload)).toContain("先重新上传");
    expect(failedUpload.find('[data-test="attach-no-recovery-note"]').exists()).toBe(true);
    failedUpload.unmount();
  });

  it("就绪但当前没有入口：不出现预览按钮，也不出现假的「打开副本」之外的预览动作", () => {
    const w = chip(ref(), { previewable: false });
    expect(previewButton(w).exists()).toBe(false);
    expect(buttonTexts(w)).toContain("打开副本");
    expect(briefText(w)).toContain("当前没有预览入口");
    w.unmount();
  });
});

describe("MessageItem：预览入口按实际可用性出现，回执关联规则不变", () => {
  function message(over: Partial<StreamMessage> = {}): StreamMessage {
    return {
      id: "m1",
      role: "user",
      content: "看看这些文件",
      contentType: "text",
      createdAt: "2026-12-06T10:00:00+08:00",
      turnId: "turn_1",
      ...over,
    };
  }

  function mountItem(msg: StreamMessage) {
    const pinia = createPinia();
    setActivePinia(pinia);
    return mount(MessageItem, {
      props: { message: msg },
      global: { plugins: [pinia], stubs: { MarkdownContent: true } },
    });
  }

  const attachments = () => [
    ref({ id: "att_ready" }),
    ref({ id: "att_prepared", state: "prepared" }),
    ref({ id: "att_missing", state: "missing", actions: ["relocate"] }),
    ref({ id: "att_tiff", name: "扫描件.tiff" }),
  ];

  beforeEach(() => {
    localStorage.clear();
    registerConversationPreviewOpener(null);
  });

  afterEach(() => {
    registerConversationPreviewOpener(null);
  });

  it("预览桥已接线：只有可读 + 格式支持的附件有预览按钮", () => {
    registerConversationPreviewOpener(() => undefined);
    const w = mountItem(message({ attachments: attachments() }));
    const items = w.findAll('[data-test="message-attachment"]');
    expect(items).toHaveLength(4);
    expect(items[0].find('[data-test="attach-preview"]').exists(), "就绪图片应可预览").toBe(true);
    expect(items[1].find('[data-test="attach-preview"]').exists(), "准备中不应有预览入口").toBe(false);
    expect(items[2].find('[data-test="attach-preview"]').exists(), "丢失不应有预览入口").toBe(false);
    expect(items[3].find('[data-test="attach-preview"]').exists(), "不可内联格式不应有预览入口").toBe(false);
    // 消息上下文：详情里给出具体原因，按钮与详情同一口径
    expect(items[1].text()).toContain("准备中，还没有可预览的文件");
    expect(items[2].text()).toContain("文件不在原位，先重新定位");
    expect(items[3].text()).toContain("这种图片格式不能内联预览");
    w.unmount();
  });

  it("预览桥未接线：一个预览按钮都不出现，就绪图片的详情说「当前没有预览入口」", () => {
    const w = mountItem(message({ attachments: attachments() }));
    expect(w.findAll('[data-test="attach-preview"]')).toHaveLength(0);
    const items = w.findAll('[data-test="message-attachment"]');
    expect(items[0].text()).toContain("当前没有预览入口");
    // 附件真实 ID 关联的真实回执仍在（不因预览入口变化而丢）
    expect(items[0].attributes("data-id")).toBe("att_ready");
    w.unmount();
  });
});
