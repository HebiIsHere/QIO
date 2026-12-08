<script setup lang="ts">
/**
 * 首次引导 v2：八步向导（欢迎 / 连接模型 / 本地模型 / 认识你 / 偏好 / 目标 / 追问 / 核对并完成）。
 * 「本地模型」可跳过：下载失败只影响语义检索，应用照常可用。
 *
 * 三条硬性规则（来自产品决策）：
 * - **核对之前什么都不写**：所有输入只存在这里，走完最后一步确认后才一次性提交；
 * - **中途关闭 = 当没填过**：关掉再打开是空白，草稿不落任何地方；
 * - **新用户不能在密钥这一步跳过**（老用户主页已有内容，可以整场关闭）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { vQioScrollbar } from "../../composables/useQioScrollbars";
import { useModalArbiterStore } from "../../stores/modalArbiter";
import { useOnboardingStore } from "../../stores/onboarding";
import { api, type CredentialMeta, type OnboardingSubmitPayload, type VerifyReport } from "../../services/api";
import { getTheme, setTheme, type Theme } from "../../utils/theme";
import CredentialForm from "../credentials/CredentialForm.vue";
import LocalModelStep from "./LocalModelStep.vue";
import QConfirm from "../ui/QConfirm.vue";
import QInput from "../ui/QInput.vue";
import QIconButton from "../ui/QIconButton.vue";
import { usageSummary } from "../../services/credentials";
import { chromeContentBounds } from "../../utils/windowFrame";
import { GOAL_EXAMPLES, ONBOARDING_STEPS, PREFERENCE_DIMENSIONS, type StepKey } from "./steps";

const emit = defineEmits<{ done: [] }>();
const store = useOnboardingStore();

/**
 * 引导是整窗级中央弹窗（优先级 onboarding）。注册到仲裁器：
 * - 关闭询问（close-ask）等更高层触发器出现时只 v-show 隐藏，步骤/草稿/已填内容都保留，
 *   取消后回到同一步；
 * - 注册被挡住时不强行叠层；更高层关闭后再补注册。
 */
const ONBOARDING_MODAL_ID = "qio-onboarding";
const arbiter = useModalArbiterStore();
/** 仲裁是否已放行（open() 返回 false 时不得强行显示，改为条件恢复后补注册）。 */
const modalRegistered = ref(false);
/**
 * 统一活动判断（F01）：已打开 && 无整体挂起 && 是栈顶活动项。
 * 关闭询问等更高层触发器出现时只 v-show 隐藏：步骤、已填内容与焦点顺序都保留。
 */
const layerActive = computed(() => modalRegistered.value && arbiter.isActive(ONBOARDING_MODAL_ID));

/**
 * 引导层顶部从**标题条实际底边**开始，不再按整个窗口内容面居中。
 *
 * 标题条是 fixed 的窗口层（拖窗口/关窗口的命中区）；引导层若盖住它，关闭按钮
 * 的上缘（尤其是小窗里卡片顶到内容区顶时）会落在拖动面上，点击被解释成「关闭
 * QIO 主窗口？」。这里消费 chromeContentBounds()：top 含实际标题条高度，
 * left/right/bottom 仍是窗口留白（CSS inset 继续负责），标题条高度 32↔70 或窗口
 * 尺寸变化时重新读取。
 */
const topPx = ref(chromeContentBounds().top);
let titlebarObserver: MutationObserver | null = null;
function syncChromeBounds(): void {
  topPx.value = chromeContentBounds().top;
}
function watchChromeBounds(): void {
  syncChromeBounds();
  window.addEventListener("resize", syncChromeBounds);
  if (typeof MutationObserver !== "undefined") {
    titlebarObserver = new MutationObserver(syncChromeBounds);
    titlebarObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["style", "data-window-frame", "data-window-state"],
    });
  }
}
function unwatchChromeBounds(): void {
  window.removeEventListener("resize", syncChromeBounds);
  titlebarObserver?.disconnect();
  titlebarObserver = null;
}

function registerModal() {
  if (!arbiter.isOpen(ONBOARDING_MODAL_ID)) {
    modalRegistered.value = arbiter.open({
      id: ONBOARDING_MODAL_ID,
      kind: "onboarding",
      dismissible: closable.value,
    });
    return;
  }
  modalRegistered.value = true;
  // 已登记：只更新描述（可关闭性可能随状态变化），不改变层级次序
  arbiter.open({ id: ONBOARDING_MODAL_ID, kind: "onboarding", dismissible: closable.value });
}
watch(
  () => [arbiter.count, arbiter.activeId, arbiter.suspendedBy] as const,
  () => registerModal(),
);

const index = ref(0);
const step = computed<StepKey>(() => ONBOARDING_STEPS[index.value].key);
const isFirst = computed(() => index.value === 0);
const isLast = computed(() => index.value === ONBOARDING_STEPS.length - 1);
/**
 * 老用户（主页已经有内容）才允许关掉整场引导。
 *
 * 另外：曾经完成过设置的人再次运行助手，也随时可以关 —— 这份引导对他是"回看/修改"，
 * 不是"必须先过的新手门槛"。
 */
const closable = computed(() => {
  const status = store.status;
  if (!status) return false;
  if (typeof status.required_setup_complete === "boolean") {
    return status.required_setup_complete;
  }
  return Boolean(status.has_content) || Boolean(status.done);
});
/**
 * 关闭前的草稿保护：只有真的填过东西时才提示会丢。
 * 「连接模型」的未保存 Key 也必须算进来 —— 它只存在当前表单内存，卸载即丢失。
 */
type LeaveKind = "close" | "back" | "skip";
const pendingLeave = ref<{ kind: LeaveKind; run: () => void } | null>(null);
const closeAsk = computed(() => pendingLeave.value !== null);
const leaveTitle = computed(() =>
  pendingLeave.value?.kind === "close" ? "关闭引导？" : "放弃已填写的 API Key？",
);
const leaveDetail = computed(() =>
  pendingLeave.value?.kind === "close"
    ? "已填写的内容不会保存，下次打开是空白。"
    : "这段 API Key 还没有保存；离开这一步后需要重新填写。",
);
const leaveConfirmText = computed(() =>
  pendingLeave.value?.kind === "close" ? "关闭并丢弃" : "放弃并继续",
);
const credentialDraft = computed(() => Boolean(credentialForm.value?.hasUnsavedChanges));
/**
 * 「连接模型」这一步和设置页共用同一个表单（默认厂商、默认用途、保存与验证逻辑全一致）。
 * 这里只记最后一次结果：验证通过才算准备好了。
 */
const credentialReport = ref<VerifyReport | null>(null);
const credentialSaved = ref<CredentialMeta | null>(null);
/** 共用表单的句柄：这一步的主按钮由引导页给，点了就提交它 */
const credentialForm = ref<{
  submit: () => Promise<void>;
  busy: boolean;
  touched: boolean;
  hasUnsavedChanges: boolean;
} | null>(null);
const credentialReady = computed(
  () => credentialReport.value?.ok === true || Boolean(store.status?.has_credential),
);
const canSkipCredential = computed(() => {
  const status = store.status;
  if (typeof status?.can_skip_credential === "boolean") return status.can_skip_credential;
  return Boolean(status?.has_content) || Boolean(status?.done);
});
const canLeaveCredential = computed(() => credentialReady.value || canSkipCredential.value);
/**
 * 「连接模型」这一步只有一个主按钮。
 *
 * 以前是表单自己的「保存」+ 底部「下一步」两个按钮并排：用户得先保存、再前进，
 * 而且两步之间的关系看不出来。现在合并成一个 —— 需要保存时它叫「保存」（保存
 * 通过就自动进入下一步），已经有可用凭据又没在填新的时候它就叫「下一步」。
 */
const credentialNeedsSave = computed(
  () => !credentialReady.value || Boolean(credentialForm.value?.touched),
);
const credentialPrimaryLabel = computed(() => {
  if (credentialForm.value?.busy) return "保存中…";
  return credentialNeedsSave.value ? "保存" : "下一步";
});
/**
 * 「跳过」只在它比主按钮多做一件事的时候出现。
 *
 * 已有可用凭据、用户也没在填新的 → 主按钮就是「下一步」，此时再放一个「跳过」
 * 是同义重复（两个按钮做的是同一件事）；只有「确实有一份还没保存的填写」时，
 * 「保存」与「这次不配了，直接往下走」才是两件不同的事。
 */
const showCredentialSkip = computed(() => closable.value && credentialNeedsSave.value);
const credentialHint = computed(() => {
  if (credentialReady.value && !credentialNeedsSave.value) {
    return "已有一把通过验证的密钥，点「下一步」继续就行；下面也可以再添加一把。";
  }
  if (credentialReady.value) {
    return "下面可以直接再添加一把密钥；不想现在配就点「跳过」。";
  }
  if (closable.value) {
    return "选厂商、填 API Key，然后点「保存」：QIO 会把它配成主对话用途，并真的调用一次来确认模型可用。不想现在配就点「跳过」，之后可以在设置里补。";
  }
  return "选厂商、填 API Key，然后点「保存」：QIO 会把它配成主对话用途，并真的调用一次来确认模型可用。没有可用密钥时 QIO 无法回答任何问题，所以这一步不能跳过。";
});

const draft = reactive({
  name: "",
  background: "",
  currentFocus: "",
  currentFocusEnded: false,
  interests: "",
  familiarity: "",
  dontDo: "",
  howToTalk: "",
  preferences: {} as Record<string, string>,
  /** 每个维度勾了「其他」之后，用户自己写的内容 */
  customPreferences: {} as Record<string, string>,
  /** 该维度当前是否用的是「其他」 */
  useCustom: {} as Record<string, boolean>,
  goals: [] as string[],
  answers: {} as Record<string, string>,
});

/**
 * 关闭前的草稿保护：欢迎页只说明「资料何时保存」，不再在正文里反复解释「中途关掉等于没填」。
 * 真正有内容会丢时，在关闭动作上当场说清楚（提示层只在已填过东西时出现）。
 */
const hasDraft = computed(() => {
  const fields = [
    draft.name,
    draft.background,
    draft.currentFocus,
    draft.interests,
    draft.familiarity,
    draft.dontDo,
    draft.howToTalk,
  ];
  if (fields.some((value) => value.trim())) return true;
  if (draft.goals.some((value) => value.trim())) return true;
  if (Object.values(draft.answers).some((value) => String(value ?? "").trim())) return true;
  if (Object.values(draft.preferences).some((value) => String(value ?? "").trim())) return true;
  if (Object.values(draft.customPreferences).some((value) => String(value ?? "").trim())) return true;
  return credentialDraft.value;
});

function requestClose() {
  if (!closable.value) return;
  // 保存中按既有 busy 规则挡住所有会让表单消失的动作（请求还在跑，不是取消）。
  if (credentialForm.value?.busy) return;
  if (hasDraft.value) {
    pendingLeave.value = { kind: "close", run: () => emit("done") };
    return;
  }
  emit("done");
}

function confirmLeave() {
  const pending = pendingLeave.value;
  pendingLeave.value = null;
  if (pending) pending.run();
}

function cancelLeave() {
  pendingLeave.value = null;
  // 取消 = 继续填写：把焦点放回密钥输入框，不丢输入。
  if (step.value === "credential") {
    void nextTick(() => document.getElementById("cred-secret")?.focus());
  }
}

const goalInput = ref("");
const nameError = ref("");
const showOptional = ref(false);

/** 偏好 */
const theme = ref<Theme>(getTheme());

/** 追问 */
const questions = ref<string[]>([]);
const followUpState = ref<"idle" | "loading" | "ready">("idle");

/** 核对清单 */
const removed = reactive<Record<string, boolean>>({});
const editing = ref<string | null>(null);
const editBuffer = ref("");

/**
 * 追问答案的稳定身份：规范化后的问题文本。
 *
 * 不能再用数组下标 —— 返回上一步后问题可能重新生成/换序，
 * 下标会把「问题乙」的答案配到「问题甲」上。规范化口径与后端一致
 * （NFKC + 连续空白折叠），后端据此生成 followup field_key。
 */
function normalizeQuestion(question: string): string {
  return String(question ?? "").normalize("NFKC").replace(/\s+/g, "");
}

function followupKey(question: string): string {
  return "followup:" + normalizeQuestion(question);
}

/**
 * 本轮追问是否「确认纳入」核对清单。
 *
 * 「下一步」确认纳入；「跳过」把本轮答案移出清单但保留草稿，返回后仍可编辑。
 * 与 removed 分开：removed 是用户在核对页主动删除的单条终态。
 */
const followupIncluded = reactive<Record<string, boolean>>({});

function answerOf(question: string): string {
  return draft.answers[normalizeQuestion(question)] ?? "";
}

interface ReviewItem {
  key: string;
  label: string;
  value: string;
  /** 追问行：上方显示原问题（label 仍是可访问的完整文案） */
  question?: string;
}

const description = computed(() =>
  [draft.background, draft.currentFocus, draft.interests, Object.values(draft.preferences).join("；")]
    .map((part) => part.trim())
    .filter(Boolean)
    .join("\n"),
);

/** 一个维度的最终取值：选了「其他」就用自己写的，否则用选项。 */
function preferenceValue(key: string): string {
  return draft.useCustom[key] ? (draft.customPreferences[key] ?? "").trim() : (draft.preferences[key] ?? "");
}

const reviewItems = computed<ReviewItem[]>(() => {
  const items: ReviewItem[] = [];
  const push = (key: string, label: string, value: string) => {
    if (value.trim() && !removed[key]) items.push({ key, label, value: value.trim() });
  };
  push("name", "称呼", draft.name);
  push("background", "学习 / 工作背景", draft.background);
  push("currentFocus", draft.currentFocusEnded ? "最近在做（已结束）" : "最近在做", draft.currentFocus);
  push("interests", "长期关注", draft.interests);
  push("familiarity", "熟悉程度", draft.familiarity);
  push("dontDo", "不要做什么", draft.dontDo);
  push("howToTalk", "希望怎么表达", draft.howToTalk);
  for (const dim of PREFERENCE_DIMENSIONS) {
    const value = preferenceValue(dim.key);
    push(`pref:${dim.key}`, `偏好 · ${dim.label}`, value);
  }
  draft.goals.forEach((goal, i) => push(`goal:${i}`, `目标（会新建话题）`, goal));
  // 追问排在目标之后，每题一行；只显示本轮确认纳入、未被删除且非空的最终答案。
  for (const question of questions.value) {
    const key = followupKey(question);
    const answer = answerOf(question).trim();
    if (!answer || !followupIncluded[key] || removed[key]) continue;
    items.push({ key, label: `追问：${question}`, question, value: answer });
  }
  return items;
});

onMounted(() => {
  watchChromeBounds();
  registerModal();
  void store.markSeen();
});

onBeforeUnmount(() => {
  unwatchChromeBounds();
  arbiter.close(ONBOARDING_MODAL_ID);
});

function goNext() {
  index.value = Math.min(index.value + 1, ONBOARDING_STEPS.length - 1);
}

async function next() {
  if (step.value === "profile") {
    if (!draft.name.trim()) {
      nameError.value = "称呼是完成设置的必填项";
      return;
    }
    nameError.value = "";
  }
  // 兜底：密钥这一步没有可用凭据时不前进（正常入口是主按钮 → 表单校验，
  // 错误显示在表单里；这里只是防止将来别处直接调用 next() 绕过它）。
  if (step.value === "credential" && !canLeaveCredential.value) return;
  if (step.value === "goal" || step.value === "preference") {
    // 追问基于用户自己写下的描述：进入追问步骤时现问一次
    goNext();
    const reached = step.value as StepKey;
    if (reached === "followup") await loadQuestions();
    return;
  }
  if (step.value === "followup") {
    confirmFollowups();
    return;
  }
  goNext();
}

/** 「下一步」＝把本轮非空答案确认纳入核对清单（之前删掉的也会重新纳入）。 */
function confirmFollowups() {
  for (const question of questions.value) {
    const key = followupKey(question);
    if (answerOf(question).trim()) {
      followupIncluded[key] = true;
      delete removed[key];
    } else {
      followupIncluded[key] = false;
    }
  }
  goNext();
}

/** 「跳过」＝本轮答案退出核对清单；草稿保留，返回后仍可编辑再确认。 */
function skipFollowups() {
  for (const question of questions.value) {
    followupIncluded[followupKey(question)] = false;
  }
  goNext();
}

function back() {
  nameError.value = "";
  index.value = Math.max(0, index.value - 1);
}

function requestBack() {
  if (credentialForm.value?.busy) return;
  if (step.value === "credential" && credentialDraft.value) {
    pendingLeave.value = { kind: "back", run: back };
    return;
  }
  back();
}

function skip() {
  nameError.value = "";
  goNext();
  if (step.value === "followup") void loadQuestions();
}

function requestSkip() {
  if (credentialForm.value?.busy) return;
  if (step.value === "credential" && credentialDraft.value) {
    pendingLeave.value = { kind: "skip", run: skip };
    return;
  }
  skip();
}

async function loadQuestions() {
  if (followUpState.value === "loading") return;
  const text = description.value;
  if (!text) {
    questions.value = [];
    followUpState.value = "ready";
    return;
  }
  followUpState.value = "loading";
  try {
    const result = await api.suggestFollowUps(text);
    const seen = new Set<string>();
    questions.value = (result.questions ?? []).filter((question) => {
      const key = followupKey(question);
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  } catch {
    questions.value = [];
  } finally {
    followUpState.value = "ready";
  }
}

function onCredentialSaved(payload: {
  credential: CredentialMeta | null;
  report: VerifyReport | null;
}) {
  credentialReport.value = payload.report;
  credentialSaved.value = payload.credential ?? credentialSaved.value;
  // 引导页要在本机也立刻反映「已经有一把可用凭据」，否则同一份状态会被判定成没配。
  if (payload.report?.ok) {
    void store.load();
    // 合并后的主按钮：保存通过就继续下一步（没通过则留在原地看原因并重试）
    goNext();
  }
}

/** 「连接模型」的主按钮：该保存就保存（保存通过后自动前进），否则直接前进。 */
async function onCredentialPrimary() {
  if (!credentialNeedsSave.value) {
    await next();
    return;
  }
  await credentialForm.value?.submit();
}

function chooseTheme(nextTheme: Theme) {
  theme.value = nextTheme;
  setTheme(nextTheme);
}

function addGoal() {
  const value = goalInput.value.trim();
  if (!value) return;
  if (!draft.goals.includes(value)) draft.goals.push(value);
  goalInput.value = "";
}

/** 选预设选项：退出「其他」态。 */
function choosePreference(key: string, option: string) {
  draft.useCustom[key] = false;
  draft.preferences[key] = option;
}

/** 选「其他」：改成自己写。 */
function chooseCustomPreference(key: string) {
  draft.useCustom[key] = true;
}

function removeGoal(at: number) {
  draft.goals.splice(at, 1);
}

function startEdit(item: ReviewItem) {
  editing.value = item.key;
  editBuffer.value = item.value;
}

/**
 * 核对清单里的「删除」统一入口。
 *
 * 行消失后 editing 不能继续指向它，否则「完成设置」会被一条已不存在的
 * 未保存修改永久禁用。删除其它行时保留当前编辑。
 */
function removeReviewItem(item: ReviewItem) {
  removed[item.key] = true;
  if (editing.value === item.key) {
    editing.value = null;
    editBuffer.value = "";
  }
}

function applyEdit() {
  const key = editing.value;
  if (!key) return;
  const value = editBuffer.value.trim();
  if (key.startsWith("pref:")) {
    // 在核对清单里改偏好 = 改成自己写的值（相当于自动切到「其他」）
    const dim = key.slice(5);
    draft.customPreferences[dim] = value;
    draft.useCustom[dim] = true;
  }
  else if (key.startsWith("goal:")) draft.goals[Number(key.slice(5))] = value;
  else if (key.startsWith("followup:")) {
    // 身份就是规范化问题文本；问题换序/重新生成都不会配错。
    draft.answers[key.slice("followup:".length)] = value;
    if (!value.trim()) followupIncluded[key] = false;
  } else if (key === "name") draft.name = value;
  else if (key === "background") draft.background = value;
  else if (key === "currentFocus") draft.currentFocus = value;
  else if (key === "interests") draft.interests = value;
  else if (key === "familiarity") draft.familiarity = value;
  else if (key === "dontDo") draft.dontDo = value;
  else if (key === "howToTalk") draft.howToTalk = value;
  editing.value = null;
}

function buildPayload(): OnboardingSubmitPayload {
  const preferences = PREFERENCE_DIMENSIONS.filter(
    (dim) => preferenceValue(dim.key) && !removed[`pref:${dim.key}`],
  ).map((dim) => ({
    kind: dim.key,
    value: preferenceValue(dim.key),
    // 引导只收集"你希望怎么被对待"；"只在某个话题里生效"属于星球·知识页的管理
    scope: { type: "global" as const },
  }));
  const payload: OnboardingSubmitPayload = {
    name: draft.name.trim(),
    preferences,
    goals: draft.goals.filter((goal, i) => goal.trim() && !removed[`goal:${i}`]),
  };
  if (!removed.background && draft.background.trim()) payload.background = draft.background.trim();
  if (!removed.currentFocus && draft.currentFocus.trim()) {
    payload.current_focus = draft.currentFocus.trim();
    payload.current_focus_ended = draft.currentFocusEnded;
  }
  const interests = draft.interests
    .split(/[、,，\s]+/)
    .map((part) => part.trim())
    .filter(Boolean);
  if (!removed.interests && interests.length) payload.interests = interests;
  if (!removed.familiarity && draft.familiarity.trim()) payload.familiarity = draft.familiarity.trim();
  const limits: { dont_do?: string; how_to_talk?: string } = {};
  if (!removed.dontDo && draft.dontDo.trim()) limits.dont_do = draft.dontDo.trim();
  if (!removed.howToTalk && draft.howToTalk.trim()) limits.how_to_talk = draft.howToTalk.trim();
  if (Object.keys(limits).length) payload.limits = limits;
  // 追问只提交「核对清单里最终保留且非空」的问答；问题用用户看到的原文，
  // 后端按规范化文本生成稳定 field_key。
  const followupAnswers = questions.value
    .map((question) => ({
      question: String(question).trim(),
      answer: answerOf(question).trim(),
    }))
    .filter(
      (item) =>
        item.answer &&
        followupIncluded[followupKey(item.question)] &&
        !removed[followupKey(item.question)],
    );
  if (followupAnswers.length) payload.followup_answers = followupAnswers;
  return payload;
}

async function finish() {
  try {
    await store.submit(buildPayload());
  } catch {
    /* 写不进去时留在清单页：store.error 会给出原因，用户可以重试 */
    return;
  }
  emit("done");
}
</script>

<template>
  <div
    v-show="layerActive"
    class="onboarding"
    :style="{ top: topPx + 'px' }"
    role="dialog"
    aria-modal="true"
    aria-label="首次引导"
    :aria-hidden="layerActive ? undefined : 'true'"
    :inert="layerActive ? undefined : true"
  >
    <div class="onboarding-card">
      <!-- 纯图标按钮走 QIconButton：可访问名称必填、500ms 用途说明、14px 圆角容器 -->
      <QIconButton
        v-if="closable"
        class="onboarding-close"
        icon="close"
        label="关闭引导"
        description="关闭引导；本次填写不会写入（下次打开是空白）"
        size="sm"
        tone="quiet"
        @click="requestClose"
      />
      <!-- 关闭前的草稿提示：只在真的填过内容时出现；取消＝继续填写，确认才丢弃并关闭 -->
      <div v-if="closeAsk" class="onboarding-close-ask" role="presentation">
        <QConfirm
          :open="closeAsk"
          variant="inline"
          tone="danger"
          :title="leaveTitle"
          :detail="leaveDetail"
          :confirm-text="leaveConfirmText"
          cancel-text="继续填写"
          title-id="onboarding-close-ask-title"
          @confirm="confirmLeave"
          @cancel="cancelLeave"
        />
      </div>
      <nav class="onboarding-steps" aria-label="设置步骤">
        <span
          v-for="(item, i) in ONBOARDING_STEPS"
          :key="item.key"
          class="step"
          :class="{ current: i === index, done: i < index }"
          :aria-current="i === index ? 'step' : undefined"
        >
          {{ item.title }}
        </span>
      </nav>

      <div class="onboarding-body" v-qio-scrollbar data-qio-fit>
        <section v-if="step === 'welcome'" class="panel welcome">
          <div class="brand" aria-hidden="true"><span class="brand-orb"></span></div>
          <h1>QIO</h1>
          <p class="lede">你的私人记忆星球</p>
          <p class="hint">你的个人资料只会在最后核对确认后才保存。</p>
        </section>

        <section v-else-if="step === 'credential'" class="panel">
          <h2>连接模型</h2>
          <p class="hint">{{ credentialHint }}</p>
          <CredentialForm
            ref="credentialForm"
            mode="create"
            variant="onboarding"
            :show-actions="false"
            @saved="onCredentialSaved"
          />
          <p v-if="credentialSaved && credentialReport?.ok" class="note ok">
            已保存，模型可用；用途：{{ usageSummary(credentialSaved.tags) }}。
          </p>
        </section>

        <section v-else-if="step === 'local-model'" class="panel">
          <h2>本地模型</h2>
          <p class="hint">
            QIO 的记忆检索、话题判定与工具挑选默认用本地语义模型（bge-small-zh-v1.5）。
            不装也能用：会退回关键词匹配，只是记得没那么准。可以现在下载，也可以稍后在设置里继续。
          </p>
          <LocalModelStep />
        </section>

        <section v-else-if="step === 'profile'" class="panel">
          <h2>认识你</h2>
          <label class="field">
            <span>称呼</span>
            <QInput v-model="draft.name" placeholder="名字或昵称…" :error="Boolean(nameError)" />
          </label>
          <p v-if="nameError" class="note err">{{ nameError }}</p>
          <label class="field">
            <span>最近主要在做什么</span>
            <QInput v-model="draft.currentFocus" placeholder="例如：开发 QIO。可以留空" />
          </label>
          <label class="check">
            <input v-model="draft.currentFocusEnded" class="qio-check" type="checkbox" />
            <span>这件事已经结束了（结束不等于删掉，只是不再当作当前状态）</span>
          </label>
          <label class="field">
            <span>学习或工作背景</span>
            <QInput v-model="draft.background" placeholder="例如：学生。可以留空" />
          </label>
          <button class="qio-btn quiet optional-toggle" type="button" @click="showOptional = !showOptional">
            {{ showOptional ? "收起可选项" : "展开可选项（都可以跳过）" }}
          </button>
          <template v-if="showOptional">
            <label class="field">
              <span>长期关注</span>
              <QInput v-model="draft.interests" placeholder="多个用顿号分隔…" />
            </label>
            <label class="field">
              <span>熟悉程度</span>
              <QInput v-model="draft.familiarity" placeholder="例如：刚入门" />
            </label>
            <label class="field">
              <span>不要做什么</span>
              <QInput v-model="draft.dontDo" placeholder="例如：不要自动动用外部工具" />
            </label>
            <label class="field">
              <span>希望怎么表达</span>
              <QInput v-model="draft.howToTalk" placeholder="例如：先讲逻辑再给代码" />
            </label>
          </template>
        </section>

        <section v-else-if="step === 'preference'" class="panel">
          <h2>偏好</h2>
          <p class="hint">
            这些是"你希望 QIO 怎么对待你"。不填就是不设这条偏好；
            如果某一条只想在某个话题里生效，之后可以在「星球 → 知识」里改它的适用范围。
          </p>
          <div v-for="dim in PREFERENCE_DIMENSIONS" :key="dim.key" class="pref-row">
            <span class="pref-label">{{ dim.label }}</span>
            <div class="chips">
              <button
                v-for="option in dim.options"
                :key="option"
                type="button"
                class="chip"
                :class="{ on: !draft.useCustom[dim.key] && draft.preferences[dim.key] === option }"
                @click="choosePreference(dim.key, option)"
              >
                {{ option }}
              </button>
              <button
                type="button"
                class="chip other"
                :class="{ on: draft.useCustom[dim.key] }"
                @click="chooseCustomPreference(dim.key)"
              >
                其他
              </button>
            </div>
            <QInput
              v-if="draft.useCustom[dim.key]"
              v-model="draft.customPreferences[dim.key]"
              class="pref-custom"
              :placeholder="`自己写一个${dim.label}的要求…`"
            />
          </div>
          <div class="theme-row">
            <span>主题</span>
            <button type="button" class="chip" :class="{ on: theme === 'light' }" @click="chooseTheme('light')">亮色</button>
            <button type="button" class="chip" :class="{ on: theme === 'dark' }" @click="chooseTheme('dark')">暗色</button>
          </div>
        </section>

        <section v-else-if="step === 'goal'" class="panel">
          <h2>目标</h2>
          <p class="hint">
            写下你想推进的事（例如：{{ GOAL_EXAMPLES[0] }}）。每一条都会新建一个话题；一条都不写也可以。
          </p>
          <div class="goal-input">
            <QInput v-model="goalInput" placeholder="你想推进的事…" @keyup.enter="addGoal" />
            <button class="qio-btn mini add-goal" type="button" @click="addGoal">添加</button>
          </div>
          <ul class="goal-list">
            <li v-for="(goal, i) in draft.goals" :key="`${goal}-${i}`">
              <span>{{ goal }}</span>
              <button class="qio-btn mini quiet" type="button" @click="removeGoal(i)">删除</button>
            </li>
          </ul>
        </section>

        <section v-else-if="step === 'followup'" class="panel">
          <h2>追问</h2>
          <p class="hint">这些问题根据你前面写的内容现问。</p>
          <p v-if="followUpState === 'loading'" class="note">正在根据你的描述准备问题…</p>
          <p v-else-if="!questions.length" class="note">这次没有需要追问的内容。</p>
          <label v-for="question in questions" :key="followupKey(question)" class="field followup-field">
            <span>{{ question }}</span>
            <QInput v-model="draft.answers[normalizeQuestion(question)]" placeholder="可以留空" />
          </label>
        </section>

        <section v-else class="panel">
          <h2>核对并完成</h2>
          <!-- 逐项动作由每行的「修改 / 删除」按钮表达，不再写一长串说明 -->
          <p class="hint">以下内容将在完成设置后保存。</p>
          <ul class="review-list">
            <li
              v-for="item in reviewItems"
              :key="item.key"
              class="review-item"
              :class="{ 'review-item--followup': item.question }"
            >
              <div class="review-text">
                <span v-if="item.question" class="review-question">{{ item.question }}</span>
                <span v-else class="review-label">{{ item.label }}</span>
                <QInput
                  v-if="editing === item.key"
                  v-model="editBuffer"
                  class="review-edit"
                />
                <span v-else class="review-value">{{ item.value }}</span>
              </div>
              <div class="review-actions">
                <button v-if="editing === item.key" class="qio-btn mini" type="button" @click="applyEdit">保存</button>
                <button v-else class="qio-btn mini quiet edit" type="button" @click="startEdit(item)">修改</button>
                <button class="qio-btn mini quiet remove" type="button" @click="removeReviewItem(item)">删除</button>
              </div>
            </li>
          </ul>
          <p v-if="!reviewItems.length" class="note">目前没有要写入的内容。</p>
        </section>
      </div>

      <footer class="onboarding-actions" :class="{ 'onboarding-actions--last': isLast }">
        <button
          v-if="step === 'credential' && showCredentialSkip"
          class="qio-btn quiet skip"
          type="button"
          @click="requestSkip"
        >
          跳过
        </button>
        <button
          v-if="step === 'followup'"
          class="qio-btn quiet skip-followup"
          type="button"
          @click="skipFollowups"
        >
          跳过
        </button>
        <button v-if="!isFirst" class="qio-btn quiet back" type="button" @click="requestBack">上一步</button>
        <button
          v-if="step === 'credential'"
          class="qio-btn primary credential-primary"
          type="button"
          :disabled="Boolean(credentialForm?.busy)"
          :aria-busy="credentialForm?.busy ? 'true' : undefined"
          @click="onCredentialPrimary"
        >
          {{ credentialPrimaryLabel }}
        </button>
        <button v-else-if="!isLast" class="qio-btn primary" type="button" @click="next">
          {{ isFirst ? "开始设置" : "下一步" }}
        </button>
        <button
          v-else
          class="qio-btn primary finish"
          type="button"
          :disabled="store.saving || editing !== null"
          @click="finish"
        >
          {{ store.saving ? "正在写入…" : "完成设置" }}
        </button>
      </footer>
      <!-- 底部按钮下方沿用现有错误区域；技术原因放在 title，不改变用户看到的一句话。 -->
      <p v-if="store.error" class="note err submit-error" :title="store.error">
        保存失败，请重试
      </p>
    </div>
  </div>
</template>

<style scoped>
.onboarding {
  position: fixed;
  inset: var(--window-frame-inset);
  border-radius: var(--window-radius);
  z-index: 60;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px;
  background: var(--bg-overlay);
  backdrop-filter: blur(6px);
}
.onboarding-card {
  position: relative;
  display: flex;
  flex-direction: column;
  width: min(780px, 100%);
  max-height: 100%;
  border: 1px solid var(--border-subtle);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-panel);
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.28);
}
/* 关闭：QIconButton 绝对定位在标题区右槽；尺寸/圆角/命中区由组件统一。 */
.onboarding-close {
  position: absolute;
  top: 10px;
  right: 12px;
}
/* 关闭前的草稿提示：盖在向导卡片内，不另开第二层窗口（引导本身已是整窗层）。 */
.onboarding-close-ask {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--sp-6);
  border-radius: inherit;
  background: var(--bg-overlay);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}
.onboarding-steps {
  display: flex;
  gap: 12px;
  padding: 18px 26px;
  border-bottom: 1px solid var(--border-subtle);
  font-size: 12px;
  color: var(--text-faint);
}
.onboarding-steps .step { padding-bottom: 4px; border-bottom: 2px solid transparent; }
.onboarding-steps .step.current { border-bottom-color: var(--accent); color: var(--accent); }
/* 引导正文：整个向导唯一的主要纵向滚动层（步骤条在顶部、操作区在底部，都不随正文滚动）。
   滚动条走统一策略（原生外观已全局移除），横向永不滚动。 */
.onboarding-body { flex: 1; min-height: 0; overflow-y: auto; overflow-x: clip; overscroll-behavior: contain; padding: 26px; }
.panel { display: flex; flex-direction: column; gap: 12px; }
.panel h1, .panel h2 { margin: 0; color: var(--text-strong); font-size: 20px; font-weight: 600; }
.panel .lede { margin: 0; color: var(--text-primary); font-size: 15px; }
.panel .hint { margin: 0; color: var(--text-muted); font-size: 13px; line-height: 1.7; }
.welcome .brand { display: flex; align-items: center; }
/* 欢迎页的星体标识：纯装饰的环（不是字符图标） */
.welcome .brand-orb {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  border: 2px solid var(--accent);
  box-shadow: inset 0 0 0 4px var(--accent-soft);
}
.field { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--text-secondary); }
.check { display: flex; align-items: flex-start; gap: 8px; font-size: 12px; line-height: 1.6; color: var(--text-muted); text-align: left; }
/* 自定义外观复选：保留真实 input 语义（键盘/读屏），不用系统默认方框。 */
.check .qio-check,
.qio-check {
  appearance: none;
  -webkit-appearance: none;
  width: 16px;
  height: 16px;
  flex: none;
  margin-top: 1px;
  display: inline-grid;
  place-content: center;
  border: 1px solid var(--border-strong);
  border-radius: var(--qio-ui-radius);
  background: var(--bg-inset);
  cursor: pointer;
  transition: background var(--mo-1-state) var(--ease-1), border-color var(--mo-1-state) var(--ease-1);
}
.qio-check::after {
  content: "";
  width: 8px;
  height: 5px;
  margin-top: -2px;
  border-left: 1.6px solid var(--on-accent);
  border-bottom: 1.6px solid var(--on-accent);
  transform: rotate(-45deg) scale(0);
  transition: transform var(--mo-1-fast) var(--ease-1);
}
.qio-check:checked { background: var(--accent); border-color: var(--accent); }
.qio-check:checked::after { transform: rotate(-45deg) scale(1); }
.qio-check:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
.pref-row { display: grid; grid-template-columns: 88px 1fr; gap: 8px; align-items: center; }
.pref-label { font-size: 12px; color: var(--text-secondary); }
/* 「其他」自己写的内容是句子长度：独占一整行 */
.pref-row > input.qio-input { grid-column: 1 / -1; width: 100%; }
.chips, .theme-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12px; color: var(--text-secondary); }
.chip {
  padding: 5px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: 999px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  cursor: pointer;
}
.chip.on { border-color: var(--accent); background: var(--accent-soft); color: var(--text-strong); }
.goal-input { display: flex; gap: 8px; }
.goal-list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; }
.goal-list li { display: flex; justify-content: space-between; align-items: center; font-size: 13px; color: var(--text-primary); }
.review-list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 8px; }
.review-item { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; border-bottom: 1px solid var(--border-subtle); padding-bottom: 6px; }
/* 追问行：问题在上、答案在下；长问题/长答案在行内换行，不把操作按钮挤出可视区。 */
.review-text { min-width: 0; flex: 1; }
.review-label { display: block; font-size: 11px; color: var(--text-faint); }
.review-question { display: block; font-size: 11px; color: var(--text-faint); overflow-wrap: anywhere; }
.review-value { display: block; font-size: 13px; color: var(--text-primary); white-space: pre-wrap; overflow-wrap: anywhere; }
.review-actions { display: flex; flex: none; gap: 6px; }
.note { margin: 0; font-size: 12px; color: var(--text-muted); }
.note.ok { color: var(--success, #5fbf8f); }
.note.err { color: var(--danger, #e06a6a); }
.submit-error { padding: 0 26px 8px; }
.onboarding-actions { display: flex; justify-content: flex-end; gap: 10px; padding: 16px 26px; border-top: 1px solid var(--border-subtle); }
/* 核对页：「上一步」在左、「完成设置」在右（其它步骤保持右侧相邻）。 */
.onboarding-actions--last .back { margin-right: auto; }
</style>
