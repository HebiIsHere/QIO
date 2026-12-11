/**
 * 语义检索模型包的全局状态（首启向导 / 设置卡片 / 常驻提示共用一份）。
 *
 * 为什么要有这个 store：模型包是**跨组件、跨会话**的长任务 —— 引导里能看到进度、
 * 关掉引导后设置页还能继续、下载完还要通知后端热接。各自读一遍状态必然打架，
 * 所以「壳的磁盘事实」与「后端的生效事实」都在这里合成一份，组件只读它。
 *
 * 两条事实不能混：
 * - `status`（壳）：模型包在磁盘上就位没有、下到第几字节、上次为什么失败；
 * - `local`（后端）：这个后端进程现在真的在用 ONNX 还是 BM25。
 * 下载完成 → 壳 ready → 调热接 → 后端 enabled，三步都成功才算「语义检索可用」。
 */
import { defineStore } from "pinia";
import {
  installModelPack,
  listenModelPackProgress,
  listenModelPackReady,
  readModelPackStatus,
  type ModelPackOutcome,
  type ModelPackProgress,
  type ModelPackStatus,
} from "../services/modelPack";
import { readLocalModelStatus, reloadLocalModel, type LocalModelStatus } from "../services/localModel";

export const useModelPackStore = defineStore("modelPack", {
  state: () => ({
    /** 壳的事实：磁盘上的模型包 */
    status: null as ModelPackStatus | null,
    /** 后端的事实：进程里生效的后端 */
    local: null as LocalModelStatus | null,
    progress: null as ModelPackProgress | null,
    busy: false,
    reloading: false,
    error: "",
    outcome: null as ModelPackOutcome | null,
    loaded: false,
    /** 订阅只建立一次（App.vue 挂载时调） */
    subscribed: false,
  }),
  getters: {
    /** 模型包已就位（磁盘） */
    ready: (state): boolean => Boolean(state.status?.ready),
    /** 后端进程已经在用向量召回 */
    active: (state): boolean => Boolean(state.local?.enabled),
    /** 磁盘就位但后端还没生效：需要热接 */
    pendingActivation(): boolean {
      return this.ready && !this.active;
    },
    /** 还欠用户一个动作（没下完 / 下载中断 / 上次失败） */
    needsAttention: (state): boolean => {
      const value = state.status;
      if (!value) return false;
      if (value.ready) return false;
      return ["not-ready", "paused", "failed", "downloading"].includes(value.state);
    },
    percent: (state): number | null => {
      const live = state.progress;
      if (live && live.total > 0) {
        return Math.min(100, Math.round((live.downloaded / live.total) * 100));
      }
      const status = state.status;
      if (status && status.total > 0 && status.downloaded > 0) {
        return Math.min(100, Math.round((status.downloaded / status.total) * 100));
      }
      return null;
    },
  },
  actions: {
    /** 读一次两端事实（不联网下载；后端没起来时 local 保持 null）。 */
    async refresh(): Promise<void> {
      // 重新读一次状态时清掉上一次的错误：用户回到这一步不该还背着旧失败。
      this.error = "";
      try {
        this.status = await readModelPackStatus();
      } catch (error) {
        this.error = error instanceof Error ? error.message : String(error);
      }
      try {
        this.local = await readLocalModelStatus();
      } catch {
        // 后端还没起来 / 浏览器预览：保持 null，不把「读不到」当成「不可用」写进 error
        this.local = null;
      }
      this.loaded = true;
    },

    /**
     * 触发装包（迁移 / 续传 / 下载）。
     *
     * 成功后立刻尝试热接：用户不需要知道「下载完还要再点一次」。
     */
    async install(): Promise<ModelPackOutcome | null> {
      if (this.busy) return null;
      this.busy = true;
      this.error = "";
      this.progress = null;
      try {
        const reply = await installModelPack();
        this.outcome = reply;
        await this.refresh();
        if (this.ready) await this.activate();
        return reply;
      } catch (error) {
        // 先刷新再写错误：refresh() 会清掉旧错误，顺序反了会把这次的失败一起抹掉。
        await this.refresh();
        this.error = error instanceof Error ? error.message : String(error);
        return null;
      } finally {
        this.busy = false;
        this.progress = null;
      }
    },

    /**
     * 把已经就位的模型热接进后端进程（幂等；已生效时不发请求）。
     *
     * 这是「不用重启」的唯一入口：壳 ready 之后调它，后端才会真的换后端。
     */
    async activate(): Promise<boolean> {
      if (this.reloading) return false;
      if (!this.ready) return false;
      if (this.active) return true;
      this.reloading = true;
      try {
        // 后端刚启动/刚重启时，第一次请求可能连接失败（浏览器报 "Failed to fetch"）。
        // 这类失败不是"模型有问题"，重试一次即可；成功后不留下任何错误文案。
        let lastError: unknown = null;
        for (let attempt = 0; attempt < 2; attempt += 1) {
          try {
            const reply = await reloadLocalModel();
            this.local = reply;
            this.error = "";
            return Boolean(reply.enabled);
          } catch (error) {
            lastError = error;
            if (attempt === 0) await new Promise((resolve) => setTimeout(resolve, 800));
          }
        }
        const raw = lastError instanceof Error ? lastError.message : String(lastError);
        // 面向用户只留可行动的一句话；"Failed to fetch" 这类浏览器原文不直接甩给用户。
        this.error = /fetch|network|ECONN|连接/i.test(raw)
          ? "本地后端暂时没有响应，请点「重试」再试一次"
          : raw;
        // 热接失败不回退「已下载」事实：下次启动/再次点击还会重试
        return false;
      } finally {
        this.reloading = false;
      }
    },

    /** 订阅壳的进度与就绪事件（幂等；只在桌面壳里有事件）。 */
    async subscribe(): Promise<void> {
      if (this.subscribed) return;
      this.subscribed = true;
      await listenModelPackProgress((value) => {
        this.progress = value;
      });
      await listenModelPackReady(() => {
        // 启动期后台装包完成：先把 ready 事实读回来，再热接后端。
        void (async () => {
          await this.refresh();
          await this.activate();
        })();
      });
    },
  },
});
