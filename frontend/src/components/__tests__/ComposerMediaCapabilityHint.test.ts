/**
 * [P3 多媒体 / R27-C2] 附件能力提示：从输入区的**泛化三条**改为**逐文件真实事实**。
 *
 * 判据仍是「说真话」（保留原契约）：
 *   * 图片 / 音频 / 视频各自的真实处理方式都要看得见，且不许承诺「一定能看见 / 一定听得见」；
 *   * 但事实必须挂在**真正有文件**的 AttachmentChip 上：一个图片 chip 只说自己这一类，
 *     不再在输入区常驻三条泛化说明（那三条由 C1 从 Composer 移除）；
 *   * 草稿只陈述已经知道的准备 / 预览与不可用能力，绝不提前说「已交付」；
 *   * 非媒体附件不出现媒体事实（不编造）。
 *
 * 运行：cd frontend; npx --no-install vitest run src/components/__tests__/ComposerMediaCapabilityHint.test.ts
 */
import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import AttachmentChip from "../AttachmentChip.vue";
import type { AttachmentRef } from "../../services/attachments";

function ref(over: Partial<AttachmentRef> = {}): AttachmentRef {
  return {
    id: "att_1",
    name: "文件.bin",
    sizeBytes: 2048,
    kind: "copy",
    display: "已保存副本",
    state: "ready",
    error: null,
    ...over,
  };
}

/** 传 previewable 表示当前上下文真的提供预览入口（输入区没有，消息区由预览桥决定）。 */
function chip(attachment: AttachmentRef, extra: { previewable?: boolean } = {}) {
  return mount(AttachmentChip, { props: { attachment, ...extra } });
}

function brief(w: ReturnType<typeof chip>): string {
  const node = w.find('[data-test="attach-media-brief"]');
  return node.exists() ? node.text() : "";
}

describe("逐文件能力事实：每个文件只说自己这一类", () => {
  it("图片 / 音频 / 视频各自挂在真正的附件 chip 上，互不串台", () => {
    const image = chip(ref({ id: "a_img", name: "示意图.png" }));
    const audio = chip(ref({ id: "a_audio", name: "会议录音.mp3" }));
    const video = chip(ref({ id: "a_video", name: "屏幕录制.mp4" }));

    expect(brief(image)).toContain("图片");
    expect(brief(image)).not.toContain("音频");
    expect(brief(image)).not.toContain("视频");
    expect(brief(audio)).toContain("音频");
    expect(brief(audio)).not.toContain("图片");
    expect(brief(video)).toContain("视频");
    expect(brief(video)).not.toContain("音频");

    image.unmount();
    audio.unmount();
    video.unmount();
  });

  it("非媒体附件不出现媒体事实（不把普通文件当媒体）", () => {
    const w = chip(ref({ name: "报告.pdf" }));
    expect(w.find('[data-test="attach-media-brief"]').exists()).toBe(false);
    expect(w.find('[data-test="attach-fact-more"]').exists()).toBe(false);
    w.unmount();
  });

  it("后端 media_kind 优先：不按扩展名硬猜（.bin 声明为 audio 时按音频呈现）", () => {
    const w = chip(ref({ name: "未命名.bin", mediaKind: "audio" }));
    expect(brief(w)).toContain("音频");
    w.unmount();
  });
});

describe("草稿只陈述已经知道的准备 / 预览与不可用能力", () => {
  it("图片：说明本地可预览与「发出后才知道是否交付」，绝不提前说已交付 / 已理解", () => {
    const w = chip(ref({ name: "示意图.png" }), { previewable: true });
    const text = w.text();
    expect(brief(w)).toContain("可本地预览");
    expect(brief(w)).toContain("发出后才知道是否交付");
    expect(text).not.toContain("已交付");
    expect(text).not.toContain("已理解");
    // 展开后是原有能力事实与原因（不是承诺）
    const detail = w.find('[data-test="attach-fact-details"]').text();
    expect(detail).toContain("视觉能力");
    expect(detail).toContain("不编造画面描述");
    w.unmount();
  });

  it("音频：说清靠本次链路的能力或转写通道，不承诺一定能听", () => {
    const w = chip(ref({ name: "会议录音.mp3" }));
    const text = w.text();
    expect(text).toMatch(/链路|转写/);
    expect(text).not.toContain("一定");
    expect(text).not.toContain("已交付");
    const detail = w.find('[data-test="attach-fact-details"]').text();
    expect(detail).toContain("转写");
    w.unmount();
  });

  it("视频：写明抽样帧、不是逐帧，以及没有转换程序时如实说不能", () => {
    const w = chip(ref({ name: "屏幕录制.mp4" }));
    const text = w.text();
    expect(text).toContain("抽样");
    expect(text).toContain("不是逐帧");
    expect(text).toMatch(/转换程序|ffmpeg/);
    expect(text).not.toContain("已交付");
    w.unmount();
  });

  it("还没准备就绪的附件：不假装它会随下一条发出", () => {
    const w = chip(ref({ name: "坏的.mp3", state: "failed", error: "复制失败：磁盘已满" }));
    expect(w.text()).toContain("准备失败");
    expect(brief(w)).toContain("还没有准备好");
    expect(brief(w)).not.toContain("发出后才知道");
    // 失败原因照旧用户可见
    expect(w.find('[data-test="attach-error"]').text()).toContain("磁盘已满");
    w.unmount();
  });

  it("不可内联预览的媒体格式：如实说不能，不冒充可预览", () => {
    const w = chip(ref({ name: "扫描件.tiff" }));
    expect(brief(w)).toContain("不能内联预览");
    w.unmount();
  });
});

describe("本地可预览与模型实际收到是两个事实", () => {
  it("预览可用不会说成已交付；两条事实分开显示", () => {
    const w = chip(ref({ name: "示意图.png" }), { previewable: true });
    const detail = w.find('[data-test="attach-fact-details"]').text();
    expect(detail).toContain("本地预览：可用");
    expect(detail).toContain("不代表模型收到");
    expect(detail).toContain("还没有交付事实");
    w.unmount();
  });
});