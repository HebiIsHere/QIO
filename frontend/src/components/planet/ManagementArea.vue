<script setup lang="ts">
/**
 * 管理区（契约 §3.5）—— 记忆 / 知识 / 实体三个标签页 + 待处理 / 整理记录两条辅助入口，
 * 全部占据**同一块**管理内容区域（不是额外侧栏、不是抽屉）。
 *
 * 三条硬规则：
 * 1. **v-show 保活**：标签面板首次激活才挂载，之后一律 v-show —— 切换标签页保留各自的
 *    列表位置、搜索词、已打开条目；也**绝不**触碰星球（不换景、不动相机）；
 * 2. **返回恢复上下文**：进待处理 / 整理记录前记住当前标签页，返回时回到原标签页与原条目；
 *    搜索结果打开条目后可以回到搜索结果（关键词、结果、滚动都在）；
 * 3. **定位靠真实 id**：知识 / 实体 / 待处理都用 B 组件的 `focusId` prop 打开对应条目，
 *    这里只负责切标签页与传 id（不猜、不构造假条目）。
 */
import { computed, nextTick, onMounted, reactive, ref, watch } from "vue";
import QIconButton from "../ui/QIconButton.vue";
import MemoryTab from "./MemoryTab.vue";
import KnowledgePanel from "./KnowledgePanel.vue";
import EntityPanel from "./EntityPanel.vue";
/**
 * 待处理 / 整理记录：`PendingItems.vue` / `MaintenanceRecords.vue`（B 交付，契约 §4.2），
 * 与三个标签页共用同一块管理内容区域；它们的处理结果通过 `changed` 回来，
 * 这里只负责刷新真实数量（角标与「待处理」入口上的数字）。
 */
import PendingItems from "./PendingItems.vue";
import MaintenanceRecords from "./MaintenanceRecords.vue";
import type { ManagePanelState } from "./managePanelState";
import GlobalSearchPanel from "./GlobalSearchPanel.vue";
import CardReferencePanel from "../cardrefs/CardReferencePanel.vue";
import type { CardReferenceSummary } from "../../services/cardReferences";
import { usePlanetPendingStore } from "../../stores/planetPending";
import { useSessionStore } from "../../stores/session";
import { cardRefRebaseOf } from "../../planet/cardRefFacts";
import {
  resolveInitialRequest,
  type ManageTab,
  type ManageView,
  type PlanetInitialTab,
  type SearchHit,
} from "../../planet/manageViews";

/**
 * 知识面板的跨分支接口（knowledge 分支用 defineExpose 提供，这里全部写成**可选**方法，
 * 不产生编译期依赖）：搜索/记忆页要打开知识条目时先问它有没有未保存草稿，
 * 有就交给面板自己做离开检查与跳转。
 */
interface KnowledgePanelApi {
  hasUnsavedDraft?: () => boolean;
  /** true = 已允许并完成跳转；false = 用户选择继续编辑 / 保存失败，未跳转 */
  requestOpenKnowledge?: (id: string) => Promise<boolean>;
}

/**
 * 子面板的跨分支接口（待处理 / 整理记录 / 记忆页各自用 defineExpose 提供，
 * 这里全部写成**可选**方法，不产生编译期依赖）。
 *
 * - 待处理 / 整理记录：面板内部在详情态时，导航返回 / Esc 先退它的详情回列表，
 *   再按一次才离开这个子页；
 * - 记忆页：把焦点交给话题列表里的真实搜索入口；从卡片引用预览返回时恢复讨论记录的
 *   位置；移除引用后把本地那条胶囊去掉（服务端已解绑）；改绑成功后按服务端回执
 *   更新同一 refId 的胶囊。
 */
interface ManageSubpageApi {
  /** true = 已退到面板自己的列表层；false = 本来就在列表层，交给父级 */
  escapeLayer?: () => boolean;
  /** 记忆页：把焦点交给列表里的真实搜索入口；true = 焦点真的落下了 */
  focusTopicList?: () => boolean;
  /** 记忆页：引用预览返回时恢复讨论记录的位置（片段 / 筛选 / 已读分页都还在） */
  restoreAfterCardRef?: () => void;
  /** 记忆页：移除成功后本地去掉这条引用胶囊（不留下点了没用的入口） */
  dropCardReference?: (refId: string) => void;
  /** 记忆页：改绑成功，按服务端回执更新讨论记录里同一 refId 的胶囊。 */
  updateCardReference?: (refId: string, reference: CardReferenceSummary) => void;
}
const props = withDefaults(
  defineProps<{
    /** 管理区是否展开（= C 的 progress 目标态）；关闭时不渲染内容焦点也不刷新数据 */
    open?: boolean;
    /** 外部落点（对话页深链 / 记忆提醒）：原样透传 PlanetView 的 initialTab */
    requestView?: PlanetInitialTab | null;
    /** 外部要求定位的条目 id（待处理事项等） */
    requestFocusId?: string | null;
    /** 请求代号：同一落点重复请求也要生效 */
    requestSeq?: number;
    /** 页面工具行「搜索」的请求代号 */
    searchTicket?: number;
    /** 星球上选中的话题（只在用户点了话题点时变，不随自动聚焦抖动） */
    focusedTopicId?: string | null;
    /** 锚点切换的进行中 / 失败原因（来自 PlanetView 的唯一状态） */
    continueBusy?: boolean;
    continueError?: string;
    /**
     * 外部（星球 WebGL 降级的「打开话题列表」）要求回到话题列表的请求代号。
     * 只切标签页不够：记忆页可能正停在旧话题详情里，所以这一层必须再往下传。
     */
    listTicket?: number;
  }>(),
  {
    open: false,
    requestView: null,
    requestFocusId: null,
    requestSeq: 0,
    searchTicket: 0,
    focusedTopicId: null,
    continueBusy: false,
    continueError: "",
    listTicket: 0,
  },
);

const emit = defineEmits<{
  /** 收起管理区（回到默认浏览态） */
  close: [];
  /** 记忆页选中话题 → 星球同步聚焦（浏览，不改起点） */
  "topic-select": [topicId: string];
  /** 继续讨论 / 从这里继续 → 由 PlanetView 走既有锚点切换机制（historic 决定是否先取消旧接续） */
  continue: [payload: { topicId: string; fragmentId: string | null; historic: boolean }];
  /**
   * 当前话题概览的「回到对话」：独立事件，只关星球层。
   * 与 continue 严格分开 —— 它不得触发任何导航、不得清待接续。
   */
  "return-to-chat": [];
  /** 搜索已关闭（返回按钮与 Esc 走同一条恢复链）：父级把焦点交还真实搜索入口 */
  "search-closed": [];
  /** 话题结束/恢复后：星球侧的数据也要跟着刷新 */
  "topics-changed": [];
  /** 管理区当前状态（供页面根元素上的只读验收属性 data-tab / data-view 使用） */
  state: [state: { tab: ManageTab; view: ManageView }];
}>();

const pending = usePlanetPendingStore();
/**
 * 共享会话状态：聊天渲染读的就是这一份。
 * 引用在星球页被改绑 / 移除后必须落到这里，否则关掉星球回到聊天还显示旧版本。
 */
const session = useSessionStore();

const tab = ref<ManageTab>("memory");
const view = ref<ManageView>("tabs");
/** 首次激活才挂载（之后一律 v-show 保活） */
const mountedTabs = reactive<Record<ManageTab, boolean>>({ memory: false, knowledge: false, entity: false });
const mountedAux = reactive<Record<"pending" | "records" | "search", boolean>>({
  pending: false,
  records: false,
  search: false,
});

/** 进辅助视图 / 搜索前记住的标签页：返回时恢复 */
const tabBeforeAux = ref<ManageTab>("memory");
const viewBeforeSearch = ref<{ view: ManageView; tab: ManageTab }>({ view: "tabs", tab: "memory" });
/** 从搜索结果打开过条目 → 顶部提供「返回搜索结果」 */
const searchReturn = ref(false);

/** 定位 id：B 组件的 focusId（知识 / 实体 / 待处理各自一份，互不干扰） */
const knowledgeFocusId = ref<string | null>(null);
/** 已挂载的知识面板实例（面板首次激活才挂载；未挂载时 ref 为 null） */
const knowledgePanelRef = ref<KnowledgePanelApi | null>(null);
/** 待处理 / 整理记录面板实例：返回 / Esc 先交给面板内部退一层（详情 → 列表） */
const pendingPanelRef = ref<ManageSubpageApi | null>(null);
const recordsPanelRef = ref<ManageSubpageApi | null>(null);
const entityFocusId = ref<string | null>(null);
const entityNodeId = ref<string | null>(null);
const pendingFocusId = ref<string | null>(null);
const memoryFocusTopicId = ref<string | null>(null);
const memoryFocusTicket = ref(0);
/** 回到话题列表的请求代号：与「定位某个话题」是两条不同的信号 */
const memoryListTicket = ref(0);
/**
 * 记忆页实例（模板 ref 与脚本同一个名字）：降级入口展开后把焦点交给列表里的
 * 真实控件（不伪造焦点），引用预览返回时恢复现场（位置 / 本地胶囊）。
 */
const memoryRef = ref<ManageSubpageApi | null>(null);

/**
 * 「整理记录 / 待处理」子页页头的真实状态。
 *
 * 唯一来源是子组件自己的列表请求（它们 emit `state`）：父级**不再发一遍请求**，
 * 只消费同一份已有状态。没收到事件时页头只显示标题（保持旧行为，不编造数字）。
 */
const auxState = reactive<Record<"pending" | "records", ManagePanelState>>({
  pending: { status: "idle", total: null, truncated: false, error: null },
  records: { status: "idle", total: null, truncated: false, error: null },
});
function onAuxState(kind: "pending" | "records", state: ManagePanelState): void {
  if (!state || typeof state.status !== "string") return;
  auxState[kind] = {
    status: state.status,
    total: typeof state.total === "number" ? state.total : null,
    truncated: Boolean(state.truncated),
    error: state.error ?? null,
  };
}

/**
 * 卡片引用预览（契约 §3.3）：从讨论记录里的一条引用**深入一层**。
 *
 * 只在管理内容区里换视图，不新开侧栏 / 抽屉；记忆页用 v-show 保活，
 * 所以「返回」天然恢复消息位置、片段与筛选，不需要重新加载。
 */
interface CardRefView {
  refId: string;
  summary: CardReferenceSummary;
  messageId: string;
}
const cardRefView = ref<CardRefView | null>(null);

function openCardReference(payload: {
  reference: CardReferenceSummary;
  messageId: string;
  fragmentId: string | null;
}): void {
  const reference = payload?.reference;
  if (!reference?.refId) return;
  activateTab("memory");
  cardRefView.value = {
    refId: reference.refId,
    summary: reference,
    messageId: String(payload.messageId || ""),
  };
  view.value = "cardref";
}

/** 从引用预览返回讨论记录：回到记忆页原位置（片段 / 筛选 / 已读分页都还在）。 */
function backFromCardRef(): void {
  view.value = "tabs";
  tab.value = "memory";
  mountedTabs.memory = true;
  cardRefView.value = null;
  void nextTick(() => {
    memoryRef.value?.restoreAfterCardRef?.();
  });
}

/**
 * 移除这条引用成功（@detached 携带准确的 refId，只有服务端确认后才上报）。
 *
 * 两处都要更新，缺一不可：
 * - **共享会话状态**：聊天读的是 store，不写它的话关掉星球回聊天，胶囊还在；
 * - **记忆页本地列表**：当前这页讨论记录就地去掉胶囊，并把焦点移回所属消息行。
 *
 * 粒度是引用 id：同一条消息的其它引用原样保留，别的消息不受影响。
 */
function onCardRefDetached(payload: { refId?: string }): void {
  const refId = String(payload?.refId || "").trim();
  if (refId) session.dropCardReference(refId);
  memoryRef.value?.dropCardReference?.(refId);
  backFromCardRef();
}

/**
 * 改绑成功：按服务端回执用**原 refId** 更新这一条引用，面板继续显示新版本。
 *
 * 与聊天（MessageStream）走同一条路径：回执字段的解析与 store 的改绑记录共用
 * `planet/cardRefFacts`，所以星球详情、讨论记录和已加载的聊天都显示服务端确认的
 * 新版本，迟到的历史分页也不会把它改回旧版。
 */
function onCardRefRebound(payload: {
  refId?: string;
  previousArchiveId?: string;
  reference?: CardReferenceSummary;
}): void {
  const rebased = cardRefRebaseOf(payload);
  if (!rebased) return;
  session.rebaseCardReference(rebased.refId, rebased.reference);
  memoryRef.value?.updateCardReference?.(
    rebased.refId,
    rebased.reference as CardReferenceSummary,
  );
  if (cardRefView.value) {
    cardRefView.value = {
      ...cardRefView.value,
      summary: rebased.reference as CardReferenceSummary,
    };
  }
}

/**
 * 同一个 id 再次定位也要生效：先把 prop 清空，等一帧再写入。
 * 否则「搜同一个条目两次」第二次不会触发子组件的 watch（值没变）。
 */
async function refocus<T extends string | null>(target: { value: T }, id: T): Promise<void> {
  target.value = null as unknown as T;
  await nextTick();
  target.value = id;
}

function activateTab(next: ManageTab) {
  tab.value = next;
  mountedTabs[next] = true;
  view.value = "tabs";
}

function selectTab(next: ManageTab) {
  activateTab(next);
}

async function focusKnowledge(id: string) {
  activateTab("knowledge");
  await refocus(knowledgeFocusId, id);
}

/**
 * 打开知识条目（搜索结果 / 记忆页关联知识共用同一条离开检查路径）。
 *
 * 面板已挂载且有未保存草稿时：先切到知识标签页（确认层要在可见面板里），
 * 再委托面板自己「离开检查 + 打开目标」——面板返回 false 表示用户选择继续编辑
 * 或保存失败：这里什么都不做，**绝不在旧 Promise 之后补一次旧目标跳转**。
 * 无草稿 / 未挂载 / 面板还没提供该接口时走既有的 focusKnowledge（真实 id 定位）。
 */
async function openKnowledgeHit(id: string) {
  const panel = knowledgePanelRef.value;
  const dirty = panel?.hasUnsavedDraft?.() === true;
  if (dirty && panel && typeof panel.requestOpenKnowledge === "function") {
    activateTab("knowledge");
    await nextTick();
    await panel.requestOpenKnowledge(id);
    return;
  }
  await focusKnowledge(id);
}

async function focusEntity(id: string) {
  activateTab("entity");
  // 基线 EntityPanel 按 node_id 打开，B 的新实现按 focusId 打开：两者都传，集成时按 B 收口
  await refocus(entityFocusId, id);
  await refocus(entityNodeId, id);
}

async function focusMemoryTopic(id: string) {
  activateTab("memory");
  memoryFocusTopicId.value = id;
  memoryFocusTicket.value += 1;
}

/** 辅助入口：待处理 / 整理记录 */
function openAux(next: "pending" | "records") {
  if (view.value === "tabs") tabBeforeAux.value = tab.value;
  mountedAux[next] = true;
  view.value = next;
  if (next === "pending") void pending.refresh();
}

/**
 * 辅助视图里处理完一条事项后回来：只刷新**真实数量**。
 *
 * 不在这里重置列表/滚动位置 —— 那是组件自己的浏览状态（契约 §4.2 要求保留），
 * 也不把数量往后延一拍：角标读的就是 store 的 count，刷新失败时 store 会保留上次
 * 真实值并标记 partial，不把「不知道」显示成 0。
 */
function onAuxChanged() {
  void pending.refresh();
}

/**
 * 返回：先给当前子面板一次「退自己内部一层」的机会（详情 → 列表），
 * 它说已经退了就停在本层；再按一次才回原标签页 / 退出搜索。
 * 视觉返回按钮与 Esc 走的是同一条恢复链。
 */
function backFromView() {
  if (view.value === "cardref") {
    backFromCardRef();
    return;
  }
  if (view.value === "search") {
    closeSearch();
    return;
  }
  const panel = view.value === "pending" ? pendingPanelRef.value : view.value === "records" ? recordsPanelRef.value : null;
  if (panel?.escapeLayer?.() === true) return;
  view.value = "tabs";
  tab.value = tabBeforeAux.value;
  mountedTabs[tabBeforeAux.value] = true;
}

function openSearch() {
  if (view.value !== "search") viewBeforeSearch.value = { view: view.value, tab: tab.value };
  searchReturn.value = false;
  mountedAux.search = true;
  view.value = "search";
}

/**
 * 关闭搜索（不是「返回上一个视图」，而是恢复进入搜索前的管理上下文）。
 *
 * 视觉上只有**一个**入口（子页导航返回），Esc 走的是同一条恢复链；
 * 关闭后通知父级把焦点还给真实搜索按钮（不伪造焦点）。
 */
function closeSearch() {
  view.value = viewBeforeSearch.value.view;
  tab.value = viewBeforeSearch.value.tab;
  if (view.value === "tabs") mountedTabs[viewBeforeSearch.value.tab] = true;
  searchReturn.value = false;
  emit("search-closed");
}

function returnToSearch() {
  view.value = "search";
}

/** 搜索结果点开：切到对应标签页并定位真实条目（记忆页 / 知识页 / 实体页各自保留状态） */
async function openHit(hit: SearchHit) {
  searchReturn.value = true;
  if (hit.kind === "topic") {
    await focusMemoryTopic(hit.id);
    return;
  }
  if (hit.kind === "knowledge") {
    await openKnowledgeHit(hit.id);
    return;
  }
  await focusEntity(hit.id);
}

/** 外部落点（深链 / 记忆提醒）：解析成管理区视图 + 标签页 */
function applyRequest() {
  const resolved = resolveInitialRequest(props.requestView ?? "topic");
  if (resolved.view === "pending") {
    openAux("pending");
  } else {
    activateTab(resolved.tab);
  }
  const focusId = props.requestFocusId;
  if (focusId) {
    if (resolved.view === "pending") {
      mountedAux.pending = true;
      pendingFocusId.value = focusId;
    } else if (resolved.tab === "knowledge") void refocus(knowledgeFocusId, focusId);
    else if (resolved.tab === "entity") void focusEntity(focusId);
  }
}

watch(
  () => [props.requestSeq, props.requestView] as const,
  ([seq], previous) => {
    // 只在真的有请求代号时才应用（避免打开页面时把默认值当成请求）
    if (!seq) return;
    if (previous && previous[0] === seq) return;
    applyRequest();
  },
  // 首次挂载就可能带着落点（深链 / 记忆提醒）：immediate 保证这次请求也生效
  { flush: "post", immediate: true },
);

watch(
  () => props.searchTicket,
  (ticket) => {
    if (ticket > 0) openSearch();
  },
  { immediate: true },
);

/**
 * 把焦点交给记忆页的话题列表（真实搜索入口）。
 *
 * 只在管理区确实展开、且当前就在记忆标签页时生效；返回是否真的落上焦点，
 * 调用方不伪造焦点。给的是**局部**方法（记忆页自己的 ref），不在别处 querySelector 猜元素。
 */
function focusTopicList(): boolean {
  if (!props.open || view.value !== "tabs" || tab.value !== "memory") return false;
  return memoryRef.value?.focusTopicList?.() === true;
}

/**
 * 星球降级入口的「打开话题列表」：先切回记忆标签页，再把「回到列表」的信号
 * 交给记忆页 —— 它可能正停在某个话题的概览/讨论记录里。
 *
 * 焦点不在这一层交：管理区展开第一帧面板还是 visibility:hidden（可见性跟的是进度态），
 * 由 PlanetView 在进度 > 0 之后调用本层暴露的 focusTopicList()，把焦点交给列表里的
 * 真实搜索入口（不伪造焦点）。
 */
watch(
  () => props.listTicket,
  (ticket) => {
    if (ticket <= 0) return;
    activateTab("memory");
    memoryListTicket.value += 1;
  },
  { immediate: true },
);

watch(
  () => props.open,
  (open) => {
    // 展开时刷一次真实未处理数量（角标要反映当下，不是打开页面那一刻）
    if (open) void pending.refresh();
  },
);

/** 星球上真的点了话题点：记忆页打开这个话题的概览（同一个话题再点一次也要重新打开） */
watch(
  () => props.focusedTopicId,
  (id) => {
    if (!id) return;
    memoryFocusTopicId.value = id;
    memoryFocusTicket.value += 1;
  },
  // 管理区可能在「已经选中了某个话题」之后才挂载（点话题点的那一刻才展开）：
  // immediate 保证挂载时也把这次选中落到记忆页，而不是等下一次选中
  { immediate: true },
);

/** 状态上报：页面根元素上的 data-tab / data-view 是验收脚本的只读读数，不参与布局 */
watch(
  [tab, view],
  () => emit("state", { tab: tab.value, view: view.value }),
  { immediate: true },
);

onMounted(() => {
  mountedTabs.memory = true;
  if (props.open) void pending.refresh();
});

/**
 * Esc 分层的第一层（供 PlanetView 调用）：
 * 在搜索视图 → 先关搜索回上一个管理上下文；在待处理/整理记录 → 先回原标签页；
 * 已经在标签页上 → 返回 false，由父级收起整个管理区。
 * 这样 Esc 永远是「一次退一层」，而不是从搜索里一按就整层收起。
 */
function escapeLayer(): boolean {
  // 引用预览是最内一层：先退回讨论记录，再退搜索 / 辅助视图，最后才收起管理区
  if (view.value === "cardref") {
    backFromCardRef();
    return true;
  }
  if (view.value === "search") {
    closeSearch();
    return true;
  }
  if (view.value !== "tabs") {
    backFromView();
    return true;
  }
  // 从搜索结果打开过条目：Esc 先回搜索结果，再按一次才退搜索（逐级返回）
  if (searchReturn.value) {
    returnToSearch();
    return true;
  }
  return false;
}

/** 子页页标题：层级由「导航返回 + 一个页标题」交代，不再重复写父页名 */
const contextTitle = computed(() => {
  if (view.value === "pending") return "待处理";
  if (view.value === "records") return "整理记录";
  // 引用预览是最内一层子页：标题写清它是「卡片引用」，与讨论记录区分
  if (view.value === "cardref") return "卡片引用";
  return "全局搜索";
});

/**
 * 子页页头计数：只用已有状态，绝不为了数字再发请求。
 * - 待处理：planetPending store（父级展开时本来就会 refresh）；
 * - 整理记录：子组件 `state` 事件（它自己的列表请求）；
 * - 搜索：结果面板自己显示真实总数，这里不重复。
 */
const contextCount = computed(() => {
  if (view.value === "pending") {
    const state = auxState.pending;
    // 面板优先：它回传的就是自己那次真实请求的状态（不再另发请求）
    if (state.status === "loading") return "读取中…";
    if (state.status === "error") return "读取失败";
    if (state.status === "unavailable") return "暂不提供";
    if (state.status === "ok" && typeof state.total === "number") return String(state.total);
    // 面板还没上报（旧版本 / 未挂载）时退回既有 store 的真实数量
    const storeStatus = pending.status;
    const count = pending.count;
    if (storeStatus === "loading" && pending.loadedAt === null) return "读取中…";
    if (storeStatus === "error") return "读取失败";
    if (typeof count === "number" && (storeStatus === "ready" || storeStatus === "partial")) {
      return String(count);
    }
    return "";
  }
  if (view.value === "records") {
    const state = auxState.records;
    if (state.status === "loading") return "读取中…";
    if (state.status === "error") return "读取失败";
    if (state.status === "unavailable") return "暂不提供";
    if (state.status === "ok" && typeof state.total === "number") return String(state.total);
    return "";
  }
  return "";
});

/** 供父级在收起管理区时保留现场：重新展开时不清空任何状态 */
defineExpose({ selectTab, escapeLayer, focusTopicList });
</script>

<template>
  <div class="management" :data-view="view" :data-tab="tab">
    <header class="ma-head">
      <div v-if="view === 'tabs'" class="ma-tabs" role="tablist" aria-label="管理区">
        <button
          class="ma-tab"
          type="button"
          role="tab"
          data-tab="memory"
          data-mp-tab="memory"
          :aria-selected="tab === 'memory'"
          :class="{ active: tab === 'memory' }"
          @click="selectTab('memory')"
        >
          记忆
        </button>
        <button
          class="ma-tab"
          type="button"
          role="tab"
          data-tab="knowledge"
          data-mp-tab="knowledge"
          :aria-selected="tab === 'knowledge'"
          :class="{ active: tab === 'knowledge' }"
          @click="selectTab('knowledge')"
        >
          知识
        </button>
        <button
          class="ma-tab"
          type="button"
          role="tab"
          data-tab="entity"
          data-mp-tab="entity"
          :aria-selected="tab === 'entity'"
          :class="{ active: tab === 'entity' }"
          @click="selectTab('entity')"
        >
          实体
        </button>
      </div>
      <!-- 子页：导航返回 + 一个页标题（+ 真实计数）。视觉上只有一个退出入口，Esc 同一条链 -->
      <div v-else class="ma-context">
        <button class="qio-btn quiet mini ma-back" type="button" data-mp-context-back @click="backFromView">← 返回</button>
        <span class="ma-context-title serif">{{ contextTitle }}</span>
        <span v-if="contextCount" class="ma-context-count mono" data-mp-context-count>{{ contextCount }}</span>
      </div>
      <span class="spacer"></span>
      <!-- 待处理 / 整理记录只在上层出现；子页不重复摆同一组入口 -->
      <div v-if="view === 'tabs'" class="ma-aux">
        <button
          v-if="searchReturn"
          class="ma-aux-btn return-search"
          type="button"
          data-mp-search-return
          @click="returnToSearch"
        >
          返回搜索结果
        </button>
        <button
          class="ma-aux-btn aux-pending"
          type="button"
          data-mp-aux="pending"
          :data-mp-pending-count="pending.count"
          @click="openAux('pending')"
        >
          待处理<span v-if="pending.count > 0" class="count mono">{{ pending.count }}</span>
        </button>
        <button
          class="ma-aux-btn aux-records"
          type="button"
          data-mp-aux="records"
          @click="openAux('records')"
        >
          整理记录
        </button>
        <QIconButton
          data-mp-close
          icon="collapse"
          label="收起管理"
          description="收起管理区，回到星球中央浏览"
          size="sm"
          @click="emit('close')"
        />
      </div>
    </header>

    <div class="ma-body">
      <!-- 标签页：首次激活挂载，之后 v-show 保活（列表位置 / 搜索 / 打开条目都留着） -->
      <div v-show="view === 'tabs' && tab === 'memory'" class="ma-view" data-view-panel="memory">
        <MemoryTab
          v-if="mountedTabs.memory"
          ref="memoryRef"
          :focus-topic-id="memoryFocusTopicId"
          :focus-ticket="memoryFocusTicket"
          :continue-busy="continueBusy"
          :continue-error="continueError"
          :list-ticket="memoryListTicket"
          @topic-select="emit('topic-select', $event)"
          @continue="emit('continue', $event)"
          @return-to-chat="emit('return-to-chat')"
          @topics-changed="emit('topics-changed')"
          @focus-knowledge="openKnowledgeHit"
          @focus-entity="focusEntity"
          @open-card-ref="openCardReference"
        />
      </div>
      <div v-show="view === 'tabs' && tab === 'knowledge'" class="ma-view" data-view-panel="knowledge">
        <KnowledgePanel
          v-if="mountedTabs.knowledge"
          ref="knowledgePanelRef"
          :focus-id="knowledgeFocusId"
          @focus-topic="focusMemoryTopic"
          @changed="onAuxChanged"
        />
      </div>
      <div v-show="view === 'tabs' && tab === 'entity'" class="ma-view" data-view-panel="entity">
        <EntityPanel
          v-if="mountedTabs.entity"
          :focus-id="entityFocusId"
          :open-by-node-id="entityNodeId ?? ''"
          @changed="onAuxChanged"
        />
      </div>
      <!-- 待处理 / 整理记录：同一块管理内容区域内的两个辅助视图（不新开侧栏/抽屉） -->
      <div v-show="view === 'pending'" class="ma-view" data-view-panel="pending">
        <PendingItems
          v-if="mountedAux.pending"
          ref="pendingPanelRef"
          :focus-id="pendingFocusId"
          @state="onAuxState('pending', $event)"
          @changed="onAuxChanged"
        />
      </div>
      <div v-show="view === 'records'" class="ma-view" data-view-panel="records">
        <!-- state 是子组件自己的列表请求状态：父页头只消费它，绝不另发请求 -->
        <MaintenanceRecords
          v-if="mountedAux.records"
          ref="recordsPanelRef"
          @state="onAuxState('records', $event)"
          @changed="onAuxChanged"
        />
      </div>
      <div v-show="view === 'search'" class="ma-view" data-view-panel="search">
        <GlobalSearchPanel
          v-if="mountedAux.search"
          :active="view === 'search'"
          @open="openHit"
        />
      </div>
      <!--
        卡片引用预览：从讨论记录里的一条引用**深入一层**（同一块管理内容区）。
        复用唯一的引用面板（inline 形态），返回时记忆页的现场原样还在。
      -->
      <div v-show="view === 'cardref'" class="ma-view" data-view-panel="cardref">
        <CardReferencePanel
          v-if="view === 'cardref' && cardRefView"
          :key="cardRefView.refId"
          :ref-id="cardRefView.refId"
          :summary="cardRefView.summary"
          variant="inline"
          @close="backFromCardRef"
          @detached="onCardRefDetached"
          @rebound="onCardRefRebound"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.management {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  min-width: 0;
}
.ma-head {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-2) var(--sp-3) var(--sp-2) var(--sp-4);
  border-bottom: 1px solid var(--border-subtle);
  flex: none;
  /* 窄窗口/长文案换行，绝不把面板撑出横向溢出 */
  flex-wrap: wrap;
  min-width: 0;
}
.ma-tabs {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  min-width: 0;
  flex-wrap: wrap;
}
.ma-tab {
  padding: 5px 10px;
  border: 1px solid transparent;
  border-radius: var(--qio-ui-radius);
  background: none;
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-base);
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease-1), background var(--dur-fast) var(--ease-1);
}
.ma-tab:hover {
  color: var(--text-strong);
  background: var(--layer-hover);
}
.ma-tab.active {
  color: var(--text-strong);
  background: var(--accent-soft);
  font-weight: 600;
}
.ma-tab:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.ma-context {
  display: flex;
  align-items: baseline;
  gap: var(--sp-2);
  min-width: 0;
}
.ma-context-title {
  font-size: var(--fs-md);
  color: var(--text-strong);
}
/* 子页页头计数：等宽「数据」声部，失败/读取中同样是真实状态而不是造数 */
.ma-context-count {
  flex: none;
  font-size: var(--fs-xs);
  color: var(--text-muted);
  letter-spacing: 0.04em;
  font-variant-numeric: tabular-nums;
}
.ma-back {
  padding-left: 0;
}
.ma-head .spacer {
  flex: 1;
  min-width: var(--sp-2);
}
.ma-aux {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex-wrap: wrap;
  min-width: 0;
}
.ma-aux-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 9px;
  border: 1px solid transparent;
  border-radius: var(--qio-ui-radius);
  background: none;
  color: var(--text-secondary);
  font-family: var(--sans);
  font-size: var(--fs-sm);
  cursor: pointer;
  white-space: nowrap;
  transition: color var(--dur-fast) var(--ease-1), background var(--dur-fast) var(--ease-1),
    border-color var(--dur-fast) var(--ease-1);
}
.ma-aux-btn:hover {
  color: var(--text-strong);
  background: var(--layer-hover);
}
.ma-aux-btn.active {
  color: var(--accent);
  border-color: var(--accent-soft);
  background: var(--accent-soft);
}
.ma-aux-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.ma-aux-btn .count {
  font-size: var(--fs-xs);
  color: var(--link);
  font-variant-numeric: tabular-nums;
}
.ma-body {
  position: relative;
  flex: 1 1 auto;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  /* 布局容器不承担滚动：各视图自己滚，避免多一层可被程序性滚动的容器 */
  overflow: clip;
}
.ma-view {
  flex: 1 1 auto;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  /* 长内容一律换行，横向不滚动的根因修复 */
  overflow-wrap: anywhere;
}
.ma-view :deep(*) {
  min-width: 0;
}
</style>
