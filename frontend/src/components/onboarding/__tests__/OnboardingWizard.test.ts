import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import OnboardingWizard from "../OnboardingWizard.vue";
import { api } from "../../../services/api";

const PRESETS = [
  {
    id: "deepseek",
    name: "DeepSeek",
    kind: "openai",
    base_url: "https://api.deepseek.com/v1",
    suggested_model: "deepseek-v4-flash",
    category: "official",
    category_label: "官方服务",
    note: "",
  },
  {
    id: "custom",
    name: "其他 / 自定义服务",
    kind: "openai",
    base_url: "",
    suggested_model: "",
    category: "custom",
    category_label: "自定义服务",
    note: "",
  },
];

function credentialMeta(overrides: Record<string, unknown> = {}) {
  return {
    key_id: "k1",
    version: 1,
    tags: ["main-loop"],
    endpoint: "https://api.deepseek.com/v1",
    default_model: "deepseek-v4-flash",
    budget: null,
    budget_used: 0,
    status: "active",
    enabled: true,
    note: "DeepSeek",
    verify_state: "verified",
    is_default: true,
    ...overrides,
  };
}

const baseStatus = {
  done: false,
  has_credential: false,
  has_name: false,
  has_content: false,
  wizard_seen: false,
  welcome_version: "",
  app_version: "0.1.7",
  show_wizard: true,
  hint_dismissed: false,
};

function mountWizard(status: Record<string, unknown> = {}) {
  const merged = { ...baseStatus, ...status };
  vi.spyOn(api, "getOnboardingStatus").mockResolvedValue({ ...merged });
  vi.spyOn(api, "markOnboardingSeen").mockResolvedValue({ ...merged, wizard_seen: true });
  vi.spyOn(api, "submitOnboarding").mockResolvedValue({
    name: "祠莎",
    self_card_id: "ec_1",
    written: [],
    pending: [],
    topics: [],
  });
  vi.spyOn(api, "completeOnboarding").mockResolvedValue({ ...merged, done: true });
  vi.spyOn(api, "suggestFollowUps").mockResolvedValue({ questions: [] });
  vi.spyOn(api, "listProviders").mockResolvedValue({
    providers: PRESETS,
    model_note: "预设里的模型名只是推荐值",
  });
  vi.spyOn(api, "createCredential").mockResolvedValue({
    ok: true,
    saved: true,
    key_id: "k1",
    version: 1,
    credential: credentialMeta(),
    verify: {
      ok: true,
      state: "verified",
      reason_code: null,
      message: "模型可用",
      detail: "",
      mode: "native",
    },
  });
  vi.spyOn(api, "verifyCredential").mockResolvedValue({
    ok: true,
    key_id: "k1",
    verify: {
      ok: true,
      state: "verified",
      reason_code: null,
      message: "模型可用",
      detail: "",
      mode: "native",
    },
  });
  vi.spyOn(api, "listCredentialModels").mockResolvedValue({ models: [] });
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(OnboardingWizard, { global: { plugins: [pinia] } });
  return wrapper;
}

async function toProfile(wrapper: ReturnType<typeof mountWizard>) {
  // 欢迎 → 连接模型（老用户可以跳过）→ 本地模型（可稍后再说）→ 认识你
  await wrapper.find(".onboarding-actions .primary").trigger("click");
  const skip = wrapper.find(".onboarding-actions .skip");
  if (skip.exists()) await skip.trigger("click");
  // 已有可用密钥时「跳过」与主按钮合并，主按钮就是「下一步」
  else await wrapper.find(".onboarding-actions .credential-primary").trigger("click");
  await flushPromises();
  // 本地模型这一步不阻塞：直接下一步
  await wrapper.find(".onboarding-actions .primary").trigger("click");
  await flushPromises();
}

describe("首次引导向导 v2", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("八步进度条，首屏是欢迎页", async () => {
    const w = mountWizard();
    await flushPromises();
    expect(w.findAll(".onboarding-steps .step")).toHaveLength(8);
    expect(w.find(".onboarding-steps .step.current").attributes("aria-current")).toBe("step");
    expect(w.find(".onboarding-actions .primary").text()).toBe("开始设置");
    expect(api.markOnboardingSeen).toHaveBeenCalledTimes(1);
  });

  it("连接模型用的是与设置页相同的表单：只需要选厂商、填 Key、保存", async () => {
    const w = mountWizard({ has_content: false });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click"); // → 连接模型

    // 这一步只有一个主按钮：表单自己不再另起一行「取消 / 保存」
    expect(w.find(".onboarding-body .btn-submit").exists()).toBe(false);
    expect(w.find(".onboarding-actions .credential-primary").text()).toBe("保存");

    // 选厂商（可搜索的下拉）
    await w.find(".onboarding-body .qio-combo-trigger").trigger("click");
    const option = w.findAll(".qio-combo-opt").find((o) => o.text().includes("DeepSeek"));
    expect(option).toBeTruthy();
    await option!.trigger("click");

    await w.find("#cred-secret").setValue("sk-abcdefghijklmnopqrstuvwxyz012345");
    await w.find(".onboarding-actions .credential-primary").trigger("click");
    await flushPromises();

    const payload = (api.createCredential as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as Record<string, unknown>;
    expect(payload.tags).toEqual(["main-loop"]);
    // 选完厂商就自动补齐地址、协议与默认模型，普通用户不用碰这些
    expect(payload.endpoint).toBe("https://api.deepseek.com/v1");
    expect(payload.default_model).toBe("deepseek-v4-flash");
    expect(payload.kind).toBe("openai");
    expect(typeof payload.client_request_id).toBe("string");
    // 保存通过就自动进入下一步：同一个按钮同时完成保存与前进
    // （「已保存，模型可用」这段反馈由 CredentialForm 自己的用例守着；
    //   引导页这里成功后立刻换步，所以状态区只会在瞬间出现）
    // 保存通过后进入「本地模型」一步（下载不阻塞，可稍后再说）
    expect(w.find(".onboarding-steps .step.current").text()).toContain("本地模型");
    expect(w.find(".onboarding-body .btn-submit").exists()).toBe(false);
  });

  it("连接模型：验证没通过时停在原地，按钮仍是「保存」并给出重试", async () => {
    const w = mountWizard({ has_content: false });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click"); // → 连接模型
    (api.createCredential as ReturnType<typeof vi.fn>).mockResolvedValue({
      ok: true,
      saved: true,
      key_id: "k1",
      version: 1,
      credential: credentialMeta({ verify_state: "failed", is_default: false }),
      verify: {
        ok: false,
        state: "failed",
        reason_code: "invalid_key",
        message: "API Key 无效或已被停用，请确认后重新填写",
        detail: "401",
        mode: null,
      },
    });
    await w.find(".onboarding-body .qio-combo-trigger").trigger("click");
    const option = w.findAll(".qio-combo-opt").find((o) => o.text().includes("DeepSeek"));
    await option!.trigger("click");
    await w.find("#cred-secret").setValue("sk-bad-key-abcdefghijkl");
    await w.find(".onboarding-actions .credential-primary").trigger("click");
    await flushPromises();

    expect(w.find(".onboarding-steps .step.current").text()).toContain("连接模型");
    expect(w.find(".onboarding-actions .credential-primary").text()).toBe("保存");
    expect(w.find(".onboarding-body .qio-feedback").text()).toContain("已保存，尚未通过验证");
    expect(w.find(".onboarding-body .btn-retry").exists()).toBe(true);
  });

  it("连接模型：已经有可用凭据且没在填新的时，按钮是「下一步」", async () => {
    const w = mountWizard({ has_content: false, has_credential: true });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click"); // → 连接模型
    expect(w.find(".onboarding-actions .credential-primary").text()).toBe("下一步");
    // 「下一步」和「跳过」在这一刻做的是同一件事：只留一个
    expect(w.find(".onboarding-actions .skip").exists()).toBe(false);
    await w.find(".onboarding-actions .credential-primary").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("本地模型");
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("认识你");
  });

  it("连接模型：开始填新的凭据后才出现「跳过」（此时它与「保存」不是一回事）", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click"); // → 连接模型
    expect(w.find(".onboarding-actions .skip").exists()).toBe(false);
    await w.find("#cred-secret").setValue("sk-want-to-replace-1234");
    await flushPromises();
    expect(w.find(".onboarding-actions .credential-primary").text()).toBe("保存");
    expect(w.find(".onboarding-actions .skip").exists()).toBe(true);
  });

  it("连接模型：没有可用凭据时，「跳过」仍然是把这一步放过去的出口", async () => {
    const w = mountWizard({ has_content: true, has_credential: false });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click"); // → 连接模型
    expect(w.find(".onboarding-actions .credential-primary").text()).toBe("保存");
    const skip = w.find(".onboarding-actions .skip");
    expect(skip.exists()).toBe(true);
    await skip.trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("本地模型");
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("认识你");
  });

  it("新用户（主页没有内容）不能离开连接模型这一步", async () => {
    const w = mountWizard({ has_content: false });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click");
    expect(w.find(".onboarding-steps .step.current").text()).toContain("连接模型");

    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("连接模型");
    // 没填任何东西就点保存：错误出现在表单里（当前表单项旁），不是另开一句提示
    expect(w.text()).toContain("请先选择服务厂商");
    // 新用户看不到关闭按钮
    expect(w.find(".onboarding-close").exists()).toBe(false);
  });

  it("老用户（主页已有内容）可以关闭，也可以跳过密钥", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    expect(w.find(".onboarding-close").exists()).toBe(true);

    await w.find(".onboarding-close").trigger("click");
    expect(w.emitted("done")).toHaveLength(1);
  });

  it("曾经完成过设置的老用户再次运行助手：即使暂时量不到内容也可以关闭", async () => {
    const w = mountWizard({ has_content: false, done: true, has_credential: true });
    await flushPromises();
    expect(w.find(".onboarding-close").exists()).toBe(true);
  });

  it("已经有一把可用密钥时：说明清楚，并且可以直接继续", async () => {
    const w = mountWizard({ has_content: false, has_credential: true });
    await flushPromises();
    await w.find(".onboarding-actions .primary").trigger("click"); // → 连接模型
    expect(w.text()).toContain("已有一把通过验证的密钥");

    await w.find(".onboarding-actions .credential-primary").trigger("click"); // → 本地模型
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("本地模型");
    await w.find(".onboarding-actions .primary").trigger("click"); // → 认识你
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("认识你");
  });

  it("认识你没填称呼就停在原地", async () => {
    const w = mountWizard({ has_content: true });
    await flushPromises();
    await toProfile(w);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-steps .step.current").text()).toContain("认识你");
    expect(w.text()).toContain("称呼是完成设置的必填项");
  });

  it("追问按描述现问：跳过不进清单，答了才进清单", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    vi.spyOn(api, "suggestFollowUps").mockResolvedValue({ questions: ["你最想先解决什么？"] });
    await flushPromises();
    await toProfile(w);
    const inputs = w.findAll("input.qio-input");
    await inputs[0].setValue("祠莎");
    await inputs[1].setValue("开发 QIO"); // 有了描述，追问才会现问
    await w.find(".onboarding-actions .primary").trigger("click"); // → 偏好
    await w.find(".onboarding-actions .primary").trigger("click"); // → 目标
    await w.find(".onboarding-actions .primary").trigger("click"); // → 追问
    await flushPromises();

    expect(api.suggestFollowUps).toHaveBeenCalled();
    expect(w.text()).toContain("你最想先解决什么？");
    await w.find(".onboarding-actions .skip-followup").trigger("click"); // 跳过追问
    expect(w.text()).not.toContain("你最想先解决什么？"); // 跳过的追问不进清单
    await w.find(".onboarding-actions .primary").trigger("click"); // 完成设置
    await flushPromises();
    expect(api.submitOnboarding).toHaveBeenCalled();
  });

  it("每个偏好维度都能选「其他」并自己填，填的内容按自定义值提交", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    await toProfile(w);
    await w.find("input.qio-input").setValue("祠莎");
    await w.find(".onboarding-actions .primary").trigger("click"); // 认识你 → 偏好

    const verbosity = w.findAll(".pref-row")[0];
    const other = verbosity.findAll(".chip").find((chip) => chip.text() === "其他");
    expect(other).toBeTruthy();
    await other!.trigger("click");
    const custom = verbosity.find("input.qio-input");
    expect(custom.exists()).toBe(true);
    await custom.setValue("一句话说完");

    await w.find(".onboarding-actions .primary").trigger("click"); // 偏好 → 目标
    await w.find(".onboarding-actions .primary").trigger("click"); // 目标 → 追问
    await flushPromises();
    await w.find(".onboarding-actions .skip-followup").trigger("click");
    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();

    const payload = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as { preferences: { kind: string; value: string }[] };
    expect(payload.preferences).toEqual([
      { kind: "verbosity", value: "一句话说完", scope: { type: "global" } },
    ]);
  });

  it("清单里删掉一条就不写进去，改过的按新值写", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    await toProfile(w);
    const inputs = w.findAll("input.qio-input");
    await inputs[0].setValue("祠莎");
    await inputs[1].setValue("开发 QIO");
    await inputs[2].setValue("学生");
    await w.find(".onboarding-actions .primary").trigger("click"); // → 偏好
    await w.find(".onboarding-actions .primary").trigger("click"); // → 目标
    await w.find(".onboarding-actions .primary").trigger("click"); // → 追问
    await flushPromises();
    await w.find(".onboarding-actions .skip-followup").trigger("click");

    // 清单：删掉「学习 / 工作背景」
    const rows = w.findAll(".review-item");
    const backgroundRow = rows.find((row) => row.text().includes("学习 / 工作背景"));
    expect(backgroundRow).toBeTruthy();
    await backgroundRow!.find(".remove").trigger("click");

    // 改「称呼」
    const nameRow = w.findAll(".review-item").find((row) => row.text().includes("称呼"));
    await nameRow!.find(".edit").trigger("click");
    await nameRow!.find("input").setValue("柯莎");
    await nameRow!.find("button").trigger("click");

    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();

    const payload = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as Record<string, unknown>;
    expect(payload.name).toBe("柯莎");
    expect(payload.background).toBeUndefined();
    expect(w.emitted("done")).toHaveLength(1);
  });
});

/** #14 / #15 / #20：追问、核对页与欢迎页的文案，以及关闭前的草稿提示。 */
async function toFollowup(
  w: ReturnType<typeof mountWizard>,
  questions: string[],
  answers: string[] = [],
): Promise<void> {
  vi.spyOn(api, "suggestFollowUps").mockResolvedValue({ questions });
  await flushPromises();
  await toProfile(w);
  const inputs = w.findAll("input.qio-input");
  await inputs[0].setValue("祠莎");
  await inputs[1].setValue("开发 QIO");
  await w.find(".onboarding-actions .primary").trigger("click"); // → 偏好
  await w.find(".onboarding-actions .primary").trigger("click"); // → 目标
  await w.find(".onboarding-actions .primary").trigger("click"); // → 追问
  await flushPromises();
  const answerInputs = w.findAll('input[placeholder="可以留空"]');
  for (let i = 0; i < answers.length; i += 1) {
    if (answerInputs[i]) await answerInputs[i].setValue(answers[i]);
  }
}

function followupRow(w: ReturnType<typeof mountWizard>, question: string) {
  return w.findAll(".review-item").find((row) => row.text().includes(question));
}

describe("追问答案的核对与最终提交", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("核对清单按「目标之后、每题一行」显示问答；修改一题、删除另一题后只提交保留的最终答案", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await toFollowup(w, ["你最想先解决什么？", "你希望我怎么表达？"], ["先做记忆", "先讲逻辑"]);
    await w.find(".onboarding-actions .primary").trigger("click"); // 确认纳入 → 核对
    await flushPromises();

    // 目标之后是追问：两题各占一行，问题在上、答案在下
    const rows = w.findAll(".review-item");
    const goalIndex = rows.findIndex((row) => row.text().includes("目标"));
    const firstIndex = rows.findIndex((row) => row.text().includes("你最想先解决什么？"));
    const secondIndex = rows.findIndex((row) => row.text().includes("你希望我怎么表达？"));
    expect(firstIndex).toBeGreaterThan(goalIndex);
    expect(secondIndex).toBeGreaterThan(firstIndex);
    const firstRow = followupRow(w, "你最想先解决什么？")!;
    expect(firstRow.find(".review-question").text()).toBe("你最想先解决什么？");
    expect(firstRow.find(".review-value").text()).toBe("先做记忆");

    // 行内修改：答案变成输入框，「保存」占据「修改」的位置，保存后生效值立刻反映到清单
    await firstRow.find(".edit").trigger("click");
    expect(firstRow.find("input").exists()).toBe(true);
    expect(firstRow.find(".edit").exists()).toBe(false);
    expect(firstRow.findAll("button").map((b) => b.text())).toContain("保存");
    await firstRow.find("input").setValue("先做完整重置");
    await firstRow.find("button").trigger("click");
    await flushPromises();
    expect(followupRow(w, "你最想先解决什么？")!.find(".review-value").text()).toBe("先做完整重置");

    // 删除另一题：只保留第一题
    await followupRow(w, "你希望我怎么表达？")!.find(".remove").trigger("click");
    expect(followupRow(w, "你希望我怎么表达？")).toBeUndefined();

    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();

    const payload = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as { followup_answers?: { question: string; answer: string }[] };
    expect(payload.followup_answers).toEqual([
      { question: "你最想先解决什么？", answer: "先做完整重置" },
    ]);
    expect(w.emitted("done")).toHaveLength(1);
  });

  it("留空答案不进入清单，也不会出现在提交里", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await toFollowup(w, ["你最想先解决什么？", "你希望我怎么表达？"], ["", "先讲逻辑"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    expect(followupRow(w, "你最想先解决什么？")).toBeUndefined();
    expect(followupRow(w, "你希望我怎么表达？")).toBeTruthy();

    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();
    const payload = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as { followup_answers?: { question: string; answer: string }[] };
    expect(payload.followup_answers).toEqual([
      { question: "你希望我怎么表达？", answer: "先讲逻辑" },
    ]);
  });

  it("点「跳过」让本轮答案退出清单；返回追问页改完再点「下一步」会重新纳入", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await toFollowup(w, ["你最想先解决什么？"], ["先做记忆"]);
    await w.find(".onboarding-actions .skip-followup").trigger("click");
    await flushPromises();

    expect(followupRow(w, "你最想先解决什么？")).toBeUndefined();
    // 草稿还在：返回追问页时输入框仍有原答案，可以继续编辑
    await w.find(".onboarding-actions .back").trigger("click"); // 核对 → 追问
    const input = w.find('input[placeholder="可以留空"]');
    expect((input.element as HTMLInputElement).value).toBe("先做记忆");
    await input.setValue("先做完整重置");
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    expect(followupRow(w, "你最想先解决什么？")!.find(".review-value").text()).toBe("先做完整重置");
    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();
    const payload = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as { followup_answers?: { question: string; answer: string }[] };
    expect(payload.followup_answers).toEqual([
      { question: "你最想先解决什么？", answer: "先做完整重置" },
    ]);
  });

  it("返回上一步重新生成、题目换序后答案仍按问题身份对应，不会配错", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    const firstOrder = ["问题甲？", "问题乙？"];
    await toFollowup(w, firstOrder, ["答案甲", "答案乙"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();
    expect(followupRow(w, "问题甲？")!.find(".review-value").text()).toBe("答案甲");
    expect(followupRow(w, "问题乙？")!.find(".review-value").text()).toBe("答案乙");

    // 回退到目标再前进：追问重新生成，且顺序反过来
    vi.spyOn(api, "suggestFollowUps").mockResolvedValue({ questions: ["问题乙？", "问题甲？"] });
    await w.find(".onboarding-actions .back").trigger("click"); // 核对 → 追问
    await w.find(".onboarding-actions .back").trigger("click"); // 追问 → 目标
    await w.find(".onboarding-actions .primary").trigger("click"); // 目标 → 追问（重新生成）
    await flushPromises();

    const inputs = w.findAll('input[placeholder="可以留空"]');
    const values = inputs.map((item) => (item.element as HTMLInputElement).value);
    expect(values).toEqual(["答案乙", "答案甲"]);

    await w.find(".onboarding-actions .primary").trigger("click"); // 确认纳入
    await flushPromises();
    expect(followupRow(w, "问题甲？")!.find(".review-value").text()).toBe("答案甲");
    expect(followupRow(w, "问题乙？")!.find(".review-value").text()).toBe("答案乙");
    expect(w.findAll(".review-item").filter((row) => row.text().includes("问题"))).toHaveLength(2);
  });

  it("行内修改尚未保存时禁用「完成设置」，保存后恢复", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await toFollowup(w, ["问题甲？"], ["答案甲"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    const finish = () => w.find(".onboarding-actions .finish");
    expect(finish().attributes("disabled")).toBeUndefined();
    const row = followupRow(w, "问题甲？")!;
    await row.find(".edit").trigger("click");
    expect(finish().attributes("disabled")).toBeDefined();
    await row.find("input").setValue("答案甲改");
    await row.find("button").trigger("click");
    await flushPromises();
    expect(finish().attributes("disabled")).toBeUndefined();
    expect(followupRow(w, "问题甲？")!.find(".review-value").text()).toBe("答案甲改");
  });

  it("先点修改再删除同一行：行消失、「完成设置」恢复可用，提交里没有该条", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await toFollowup(w, ["问题甲？", "问题乙？"], ["答案甲", "答案乙"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    const finish = () => w.find(".onboarding-actions .finish");
    const row = followupRow(w, "问题甲？")!;
    await row.find(".edit").trigger("click");
    expect(finish().attributes("disabled")).toBeDefined();

    // 同一行先修改再删除：editing 不能继续指向已不存在的行
    await row.find(".remove").trigger("click");
    await flushPromises();
    expect(followupRow(w, "问题甲？")).toBeUndefined();
    expect(finish().attributes("disabled")).toBeUndefined();

    await finish().trigger("click");
    await flushPromises();
    const payload = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0] as { followup_answers?: { question: string; answer: string }[] };
    expect(payload.followup_answers).toEqual([
      { question: "问题乙？", answer: "答案乙" },
    ]);
  });

  it("删除其它行时保留当前编辑，完成设置仍禁用直到保存", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await toFollowup(w, ["问题甲？", "问题乙？"], ["答案甲", "答案乙"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    const first = followupRow(w, "问题甲？")!;
    const second = followupRow(w, "问题乙？")!;
    await first.find(".edit").trigger("click");
    await first.find("input").setValue("答案甲改");
    await second.find(".remove").trigger("click");
    await flushPromises();

    expect(w.find(".onboarding-actions .finish").attributes("disabled")).toBeDefined();
    expect(first.find("input").exists()).toBe(true);
    await first.find("button").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-actions .finish").attributes("disabled")).toBeUndefined();
  });

  it("写入失败时在现有错误区域提示「保存失败，请重试」，清单与输入全部保留", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    (api.submitOnboarding as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("backend exploded"),
    );
    await toFollowup(w, ["问题甲？"], ["答案甲"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();

    expect(w.find(".submit-error").text()).toBe("保存失败，请重试");
    expect(followupRow(w, "问题甲？")!.find(".review-value").text()).toBe("答案甲");
    expect(w.find(".onboarding-steps .step.current").text()).toContain("核对并完成");
    expect(w.emitted("done")).toBeUndefined();

    // 失败后原样重试：清单没丢，第二次成功才关闭
    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();
    expect((api.submitOnboarding as ReturnType<typeof vi.fn>).mock.calls).toHaveLength(2);
    expect(w.emitted("done")).toHaveLength(1);
  });

  it("写入成功但完成状态更新失败：保留清单，可原样重试且不会重复写入知识", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    (api.completeOnboarding as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error("complete failed"),
    );
    await toFollowup(w, ["问题甲？"], ["答案甲"]);
    await w.find(".onboarding-actions .primary").trigger("click");
    await flushPromises();

    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();
    expect(w.emitted("done")).toBeUndefined();
    expect(followupRow(w, "问题甲？")).toBeTruthy();

    await w.find(".onboarding-actions .finish").trigger("click");
    await flushPromises();
    expect((api.submitOnboarding as ReturnType<typeof vi.fn>).mock.calls).toHaveLength(2);
    const first = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[0][0];
    const second = (api.submitOnboarding as unknown as { mock: { calls: unknown[][] } }).mock
      .calls[1][0];
    expect(second).toEqual(first);
    expect(w.emitted("done")).toHaveLength(1);
  });
});

describe("首次引导文案与关闭保护（#14 / #15 / #20）", () => {
  it("#20 欢迎页只说明个人资料「何时保存」", async () => {
    const w = mountWizard();
    await flushPromises();
    expect(w.find(".welcome .hint").text()).toBe("你的个人资料只会在最后核对确认后才保存。");
    // 不再在欢迎页正文里重复解释「中途关掉等于没填」（真正要丢内容时在关闭动作上提示）
    expect(w.find(".welcome").text()).not.toContain("中途关掉");
  });

  it("#14 追问保留「跳过」与「可以留空」，去掉重复解释", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    vi.spyOn(api, "suggestFollowUps").mockResolvedValue({ questions: ["你最想先解决什么？"] });
    await flushPromises();
    await toProfile(w);
    const inputs = w.findAll("input.qio-input");
    await inputs[0].setValue("祠莎");
    await inputs[1].setValue("开发 QIO");
    await w.find(".onboarding-actions .primary").trigger("click"); // → 偏好
    await w.find(".onboarding-actions .primary").trigger("click"); // → 目标
    await w.find(".onboarding-actions .primary").trigger("click"); // → 追问
    await flushPromises();

    const hint = w.find(".panel .hint").text();
    expect(hint).toBe("这些问题根据你前面写的内容现问。");
    expect(hint).not.toContain("可以跳过");
    // 两个出口都还在：底部的「跳过」按钮、输入框占位「可以留空」
    expect(w.find(".onboarding-actions .skip-followup").exists()).toBe(true);
    expect(w.find('input[placeholder="可以留空"]').exists()).toBe(true);
  });

  it("#15 核对页用「以下内容将在完成设置后保存」，逐项动作靠按钮表达", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    await toProfile(w);
    await w.find("input.qio-input").setValue("祠莎");
    await w.find(".onboarding-actions .primary").trigger("click"); // → 偏好
    await w.find(".onboarding-actions .primary").trigger("click"); // → 目标
    await w.find(".onboarding-actions .primary").trigger("click"); // → 追问
    await flushPromises();
    await w.find(".onboarding-actions .skip-followup").trigger("click"); // → 核对并完成

    expect(w.find(".panel .hint").text()).toBe("以下内容将在完成设置后保存。");
    const row = w.find(".review-item");
    expect(row.text()).toContain("修改");
    expect(row.text()).toContain("删除");
    // 不再写「可以逐条修改或删除；删除的不会写进去」这一长串说明
    expect(w.find(".panel .hint").text()).not.toContain("逐条修改");
  });

  it("#20 填过资料再关闭：先提示草稿会丢失，确认后才关闭；没填过则直接关闭", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    await toProfile(w);
    await w.find("input.qio-input").setValue("祠莎");

    await w.find(".onboarding-close").trigger("click");
    await flushPromises();
    expect(w.emitted("done")).toBeUndefined();
    expect(w.find(".onboarding-close-ask").exists()).toBe(true);
    expect(w.find(".onboarding-close-ask").text()).toContain("已填写的内容不会保存");

    // 取消 = 继续填写：引导还在，草稿也还在
    const keep = w.findAll("button").find((item) => item.text() === "继续填写");
    expect(keep).toBeTruthy();
    await keep!.trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-close-ask").exists()).toBe(false);
    expect((w.find("input.qio-input").element as HTMLInputElement).value).toBe("祠莎");
    expect(w.emitted("done")).toBeUndefined();

    // 再次关闭并确认丢弃：才真的关闭
    await w.find(".onboarding-close").trigger("click");
    await flushPromises();
    const discard = w.findAll("button").find((item) => item.text() === "关闭并丢弃");
    expect(discard).toBeTruthy();
    await discard!.trigger("click");
    await flushPromises();
    expect(w.emitted("done")).toHaveLength(1);
  });

  it("#20 没填过任何内容时关闭不额外拦一道", async () => {
    const w = mountWizard({ has_content: true, has_credential: true });
    await flushPromises();
    await w.find(".onboarding-close").trigger("click");
    await flushPromises();
    expect(w.find(".onboarding-close-ask").exists()).toBe(false);
    expect(w.emitted("done")).toHaveLength(1);
  });
});