/**
 * PM-QIO032 · i-layout 页面级接线与外壳回归（#05/#14/#15/#16/#20/#40/#55/#71/#73/#80/#81/#86/#88 + 文案 1-5/13）
 *
 * 口径：
 * - 纯函数（面板空间 / 模式入口布局 / 收起态状态文案）直接跑边界值；
 * - 组件级契约用源码断言（结构、文案、唯一入口、层级、inert 门禁）——
 *   真实窗口 E2E 由 Lead 在 800×600、1121/1120、Tab/Esc、主题下做最终验收。
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { conversationStatusText } from "../../components/interactive/v2/conversationLayout";
import {
  PANEL_SIDE_BY_SIDE_MIN_WIDTH,
  panelSpaceMode,
} from "../../components/interactive/v2/layout";

const SRC = resolve(process.cwd(), "src");
const read = (path: string): string => readFileSync(resolve(SRC, path), "utf8");
const composerSource = read("components/Composer.vue");

const view = read("views/InteractiveView.vue");
const conversation = read("components/interactive/v2/InteractiveConversation.vue");
const toolbar = read("components/interactive/BoardToolbar.vue");
const submit = read("components/interactive/SubmitCluster.vue");
const bookmarks = read("components/interactive/v2/InteractiveBookmarks.vue");
const chrome = read("components/interactive/v2/InteractiveChromeTools.vue");
const stream = read("components/MessageStream.vue");

function count(haystack: string, needle: string): number {
  return haystack.split(needle).length - 1;
}

describe("#05/#71 面板空间规则：宽窗并排、窄窗明确切换", () => {
  it("1120/1121 是实际边界（窄窗 switch，宽窗 side-by-side）", () => {
    expect(PANEL_SIDE_BY_SIDE_MIN_WIDTH).toBe(1121);
    expect(panelSpaceMode(800)).toBe("switch");
    expect(panelSpaceMode(1120)).toBe("switch");
    expect(panelSpaceMode(1121)).toBe("side-by-side");
    expect(panelSpaceMode(1920)).toBe("side-by-side");
    expect(panelSpaceMode(0)).toBe("switch");
    expect(panelSpaceMode(Number.NaN)).toBe("switch");
  });

  it("提交详情已删除：页面壳不再做提交面板与任务面板的切换，也不再有详情转发", () => {
    expect(view).not.toContain("onSubmitPanelOpen");
    expect(view).not.toContain("closeSubmitDetails");
    expect(view).toContain(":data-im-panel-space");
    expect(toolbar).not.toContain("closeSubmitDetails");
    expect(toolbar).not.toContain("board-more-details");
    expect(submit).not.toContain("submit-details");
  });

  it("执行记录层级高于聊天与任务面板（只开任务和聊天也遮不住执行记录，#71）", () => {
    // 聊天：dialog + 20；任务面板：dialog + 10；执行记录：dialog + 24/25
    // 只取 .im-floating-chat 自己的 CSS 块：InteractiveView 里还有材料预览层等其它层级，
    // 直接搜第一个 --im-z-dialog 会把别层当聊天层（新增层级后守卫会假绿）。
    const chatBlock = /\.im-floating-chat\s*\{([\s\S]*?)\}/.exec(view)?.[1] ?? "";
    const chat = /--im-z-dialog\)\s*\+\s*(\d+)/.exec(chatBlock)?.[1];
    const task = /--im-z-dialog\)\s*\+\s*(\d+)/.exec(
      read("components/interactive/v2/TaskCenterPanel.vue"),
    )?.[1];
    const record = /--im-z-dialog\)\s*\+\s*(\d+)/.exec(
      read("components/interactive/ExecutionRecordPanel.vue"),
    )?.[1];
    expect(Number(chat)).toBeGreaterThan(Number(task));
    expect(Number(record)).toBeGreaterThan(Number(chat));
  });
});

describe("#14 常态工具栏移除未开放标注入口", () => {
  it("工具栏源码里不再有标注入口 / 未开放菜单", () => {
    expect(toolbar).not.toContain('data-im="annotate');
    expect(toolbar).not.toContain("annotateOpen");
    expect(toolbar).not.toContain("未开放");
  });

  it("添加 / 撤销重做 / 书签 / 提交仍在（移除的是未开放入口，不是工具）", () => {
    expect(toolbar).toContain("<AddMenu");
    expect(toolbar).toContain('data-im="undo"');
    expect(toolbar).toContain('data-im="redo"');
    expect(toolbar).toContain('data-im="bookmarks-toggle"');
    expect(toolbar).toContain("<SubmitCluster");
  });
});

describe("#15/#86 底部操作区：轻量操作行 + 胶囊输入；唯一开关是同一根把手", () => {
  it("对话区结构：消息区在操作行上方，操作行在输入区上方，输入区始终挂载", () => {
    const streamIndex = conversation.indexOf("data-ic-stream");
    const railIndex = conversation.indexOf("data-ic-rail");
    const composerIndex = conversation.indexOf("data-ic-composer");
    expect(streamIndex).toBeGreaterThan(-1);
    expect(railIndex).toBeGreaterThan(streamIndex);
    expect(composerIndex).toBeGreaterThan(railIndex);
  });

  it("消息滚动区上方不再有重复的关闭按钮；开合与调高是同一根居中把手", () => {
    expect(conversation).not.toContain("data-ic-close");
    expect(count(conversation, "data-ic-toggle")).toBe(1);
    expect(count(conversation, "data-ic-resize")).toBe(1);
    // 收起了旧的 ic-bar 开合条与 ic-resize 分隔条：同一元素同时承担开合与拖动调高
    expect(conversation).not.toContain('class="ic-bar"');
    expect(conversation).not.toContain('class="ic-resize"');
    /*
      同一根把手 = 同一个元素上同时有这两个属性。
      这里按**结构**判断，不按源码里的换行 / 缩进判断 —— 后者会随工作树的换行符
      （LF / CRLF）与格式化变化而假红，而它想证明的只是「两个属性在同一个标签上」。
    */
    const leverTag = /<button\b[^>]*\bdata-ic-toggle\b[^>]*>/.exec(conversation)?.[0] ?? "";
    expect(leverTag, "把手必须是一个 <button> 元素").not.toBe("");
    expect(leverTag).toContain("data-ic-resize");
    expect(leverTag).toContain('class="ic-lever"');
  });

  it("板面「添加」与事项入口是两个用途（画布工具 vs 会话事项），事项回到输入框左上方", () => {
    expect(view).toContain("<template #toolbar>");
    // 2026-12-09：事项从板面工具栏回到对话面板的输入框左上方（InteractiveConversation 渲染 ComposerEntries）
    expect(conversation).toContain("<ComposerEntries");
    expect(conversation).toContain('context="interactive"');
    expect(toolbar).not.toContain("<ComposerEntries");
    expect(view).toContain(":extra-entries=\"recoveryEntries\"");
  });
});

describe("文案 4 / 13：展开 / 收起只写「展开对话」「收起对话」，折叠后说真实状态", () => {
  it("收起态状态文案只用真实会话状态，没有状态时安静", () => {
    expect(conversationStatusText({ turnRunning: true })).toBe("正在回复…");
    expect(conversationStatusText({ turnRunning: true, queuedCount: 2 })).toBe("正在回复 · 已排队 2 条");
    expect(conversationStatusText({ hasDraft: true })).toBe("草稿已保留");
    expect(conversationStatusText({})).toBe("");
    expect(conversationStatusText({ queuedCount: -3 })).toBe("");
  });

  it("入口文案去掉「点开继续对话」与展开方向说明", () => {
    expect(conversation).not.toContain("点开继续对话");
    expect(conversation).not.toContain("从输入区向上展开");
    expect(conversation).not.toContain("不影响正在进行的回复");
    expect(conversation).toContain("leverLabel");
    expect(conversation).toContain('"收起对话" : "展开对话"');
  });

  it("「正在回复…」进输入框占位符：两种模式共用 Composer，面板外不再单独出现一行", () => {
    // 状态文案的唯一来源仍是 conversationStatusText（纯函数，边界已在上面覆盖）
    expect(composerSource).toContain("conversationStatusText");
    expect(composerSource).toContain(':placeholder="placeholderText"');
    // 占位符承担两种真实状态：回复中（含排队条数）与只有排队项
    expect(composerSource).toContain("if (session.turnRunning) return conversationStatusText");
    expect(composerSource).toContain("if (queued > 0) return conversationStatusText");
    expect(composerSource).toContain('return "输入消息…";');
    // 互动面板外那行在「回复中 / 有排队项」时都不出现：状态不重复占一行
    expect(conversation).toContain("if (session.turnRunning || queued > 0) return \"\"");
  });
});

describe("#16 互动空态只提示发消息或提交板面", () => {
  it("MessageStream 增加互动专属空态，其它模式空态保持原样", () => {
    expect(stream).toContain("emptyVariant");
    expect(stream).toContain("发消息，或提交板面");
    expect(stream).toContain("今天想聊点什么？");
    // 2026-12-05（PDF 06）：删除「输入在下方 / 星球在右下」这类位置说明，
    // 空态只保留一句开场；入口本身仍由 PlanetDock 固定在右下角。
    expect(stream).not.toContain("话题星球在右下角");
    expect(stream).not.toContain("从下方输入框开始");
    expect(conversation).toContain('empty-variant="interactive"');
  });
});

describe("#55 板内搜索无命中：保留结果层并显示「没有找到卡片」", () => {
  it("结果层不再以命中数作为渲染条件；无命中时给明确空态", () => {
    expect(chrome).toContain("没有找到卡片");
    expect(chrome).toContain('v-if="resultsOpen"');
    expect(chrome).not.toContain('v-if="resultsOpen && hits.length"');
    expect(chrome).toContain('data-iw-chrome-search-empty');
  });
});

describe("#73 书签栏：紧凑、Esc/工具栏可收起、长列表单独滚动", () => {
  it("打开时注册 Esc 层；关闭入口在头部；列表自己滚动", () => {
    expect(bookmarks).toContain("useEscapeLayer");
    expect(bookmarks).toContain("interactive-bookmarks");
    expect(bookmarks).toContain("data-im=\"bookmarks-panel\"");
    expect(bookmarks).toContain(".bk-close");
    expect(bookmarks).toMatch(/\.bk-list\s*\{[^}]*overflow-y:\s*auto/);
    expect(bookmarks).toMatch(/\.bk-list\s*\{[^}]*flex:\s*1/);
  });
});

describe("#20 整板读取失败：只读展示 / 首次失败两个入口 / 失败期间不编辑不提交", () => {
  it("首次失败给「重试」「返回对话」", () => {
    expect(view).toContain("boardFirstLoadFailed");
    expect(view).toContain('data-im="board-load-failed"');
    expect(view).toContain('data-im="board-load-retry"');
    expect(view).toContain('data-im="board-load-back"');
    expect(view).toContain("返回对话");
    expect(view).toContain("backToConversation");
  });

  it("有上次成功数据只读展示 + 重试；画布与工具栏在失败期间 inert", () => {
    expect(view).toContain("boardReadOnly");
    expect(view).toContain("只读展示上次成功读取的内容");
    expect(view).toContain(":inert=\"boardReadOnly");
    expect(view).toContain("retryBoardLoad");
    // 事实来源：i-state 的 boardLoadedOnce/boardReadOnly/retryBoardLoad（可选读取，落地即生效）
    expect(view).toContain("boardEditBlockedReason");
  });

  it("重试只读路径不重建板面（按钮只调 retryBoardLoad，不调 submit）", () => {
    const failedBlock = view.slice(view.indexOf("board-load-failed"));
    expect(failedBlock).not.toContain("store.submit()");
  });
});

describe("#40 Esc 收起最上层可关闭的非模态面板（不清草稿、不停回复、输入法优先）", () => {
  it("对话区：展开时注册共用 Esc 层，只收起显示", () => {
    expect(conversation).toContain("registerEscapeLayer");
    expect(conversation).toContain('id: "interactive-conversation"');
    expect(conversation).toContain("collapse();");
  });

  it("提交详情：专用 Esc 层与焦点恢复随面板一起删除（对话层不受影响）", () => {
    expect(submit).not.toContain("registerEscapeLayer");
    expect(submit).not.toContain('id: "submit-cluster-panel"');
    expect(submit).not.toContain("submit-panels");
  });

  it("任务面板：页面壳注册一层；书签栏自己注册一层（同一套层级栈，输入法在公共层处理）", () => {
    expect(view).toContain("registerEscapeLayer");
    expect(view).toContain('id: "interactive-task-center"');
    expect(bookmarks).toContain("useEscapeLayer");
    expect(bookmarks).toContain("onEscape");
  });
});

describe("#03/#13/#80/#81 提交区主状态与门禁（数据由 i-state 提供，UI 只消费）", () => {
  it("#03 提交进度只在提交按钮上呈现（2026-12-09 起提交区没有第二处状态行）", () => {
    expect(submit).toContain("const feedback = computed");
    expect(submit).toContain("store.roundStatus");
    expect(count(submit, 'data-im="submit"')).toBe(1);
    expect(submit).toContain("data-submit-feedback");
    expect(submit).not.toContain('data-im="submit-status"');
  });

  it("#13 无有效内容时仍由 store 门禁禁用提交并说明原因", () => {
    expect(submit).toContain("store.canSubmit");
    expect(submit).toContain("store.submitBlockedReason");
    expect(submit).toContain("没有可提交的有效改动");
  });

  it("#80 重复提交不再常驻状态卡（2026-12-09 定稿）；旧进度面板入口不回来", () => {
    // 2026-12-09 用户要求：重复提交没有新动作，整块说明区不再渲染（提交按钮照常可用）。
    expect(submit).not.toContain('data-im="submit-duplicate"');
    expect(submit).not.toContain('data-im="submit-status"');
    expect(submit).not.toContain("查看原进度");
    expect(submit).not.toContain("submit-result-panel");
  });

  it("#81 回执待确认：板面上方提示区一行短状态 + 按钮「重试」，不再有详情面板", () => {
    // 2026-12-09：提交区的状态行删除；待确认与「不会重复提交」由页面提示区
    // （InteractiveView.submitNotice，data-im="submit-notice"）承担，提交按钮变为「重试」。
    expect(view).toContain("提交结果待确认");
    expect(view).toContain("不会重复提交");
    expect(submit).toContain('return "重试";');
    expect(submit).not.toContain('data-im="submit-unknown-details"');
    expect(submit).not.toContain("查提交结果");
  });
});

describe("#76 操作行透明、按钮独立（不再给工具栏套整条胶囊）", () => {
  it("整条操作行透明；工具栏不再有整条胶囊承载面（按钮由 BoardToolbar rail 形态自己负责）", () => {
    expect(conversation).toContain(".ic-rail");
    expect(conversation).toMatch(/\.ic-rail \{[\s\S]*?background: transparent/);
    expect(view).not.toContain(".ic-toolbar .board-toolbar");
    expect(view).not.toContain("backdrop-filter: blur(10px)");
  });
});

describe("#41 旧「上次提交结果 / 本次改动」面板已删除", () => {
  it("读取三态与重试入口不再出现在提交区（理解重试入口随说明区一起删除）", () => {
    expect(submit).not.toContain('data-im="submit-last-read-error"');
    expect(submit).not.toContain('data-im="submit-last-result-empty"');
    expect(submit).not.toContain('data-im="submit-details-retry"');
    expect(submit).not.toContain('data-im="understanding-retry"');
  });
});

describe("文案 1/2/3：回执/改动/详情", () => {
  it("文案 1：待确认由页面提示区写「提交结果待确认」；查证无记录文案仍由 store 给出", () => {
    // 2026-12-09：提交区不再有状态行，待确认文案改由页面提示区（submitNotice）写。
    expect(view).toContain("提交结果待确认");
    // 查证无记录文案由 store（interactive/submission）给出，UI 不改写。
    expect(read("interactive/submission.ts")).toContain("暂未查到这次提交");
    expect(submit).not.toContain("查证受理结果（按请求身份）");
  });

  it("文案 2：对象清单与「本次改动」面板随详情一起删除", () => {
    expect(submit).not.toContain("本次改动 · ");
    expect(submit).not.toContain('data-im="submit-send-list"');
    expect(submit).not.toContain("change-kind");
  });

  it("文案 3：不再有提交详情入口与提示", () => {
    expect(submit).not.toContain('aria-label="提交详情"');
    expect(submit).not.toContain("提交状态与详情");
    expect(submit).not.toContain("点击查看详情");
    expect(toolbar).not.toContain("提交详情");
  });

  it("文案 5：任务入口已下线（2026-12-08 定稿），页面不再有任务悬停文案", () => {
    expect(view).not.toContain("tasksEntryTip");
    expect(view).not.toContain('data-im="tasks-entry"');
    expect(view).not.toContain("<TaskCenterPanel");
  });
});