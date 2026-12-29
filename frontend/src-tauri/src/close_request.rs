//! ask 档关闭请求的单一状态机（#12）。
//!
//! 背景（0.3.5 安装版回归）：壳每次进入 ask 分支都把全局 close_ack 复位，再发事件、
//! 重新启动 1.8s 兜底计时。关闭确认框已经打开时再按一次 Alt+F4：
//! * 前端在 askOpen 时提前返回，不会重新 ACK；
//! * 壳却已经把 ack 复位 → 1.8s 后按「前端没响应」把窗口藏进托盘（误隐藏）。
//!
//! 现在每次真实关闭请求只有一个稳定 request_id：
//! * waiting-ack：已发出事件、等前端回执（只有这个阶段超时会兜底隐藏）；
//! * dialog-shown：前端已回执并显示确认框（超时不再隐藏）；
//! * completed / cancelled：用户选了托盘/退出，或点了取消 —— 结束这一轮。
//!
//! 重复关闭请求（连续 X / 连续 Alt+F4 / 交替）复用当前 request_id，**不重置**兜底窗口；
//! 回执/取消/超时只认当前请求 ID，旧 ID 一律无效（不能影响新请求）。

use std::sync::{Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use crate::backend_lifecycle::QuitReport;

/// 一个关闭请求的阶段。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    /// 事件已发出，等前端回执（超时会兜底隐藏到托盘）。
    WaitingAck,
    /// 前端已回执并显示确认框（超时不再隐藏）。
    DialogShown,
    /// 用户选择托盘 / 退出：这一轮已经执行。
    Completed,
    /// 用户取消 / 外壳退出：这一轮已经结束。
    Cancelled,
}

impl Phase {
    pub fn label(self) -> &'static str {
        match self {
            Phase::WaitingAck => "waiting-ack",
            Phase::DialogShown => "dialog-shown",
            Phase::Completed => "completed",
            Phase::Cancelled => "cancelled",
        }
    }

    fn is_pending(self) -> bool {
        matches!(self, Phase::WaitingAck | Phase::DialogShown)
    }
}

#[derive(Debug, Clone)]
struct Pending {
    request_id: String,
    phase: Phase,
    #[cfg_attr(not(test), allow(dead_code))]
    requested_at: Instant,
}

#[derive(Debug, Clone)]
struct Finished {
    request_id: String,
    phase: Phase,
}

#[derive(Debug, Default)]
struct State {
    seq: u64,
    pending: Option<Pending>,
    last: Option<Finished>,
}

/// `begin` 的结果：`duplicate=true` 表示复用当前 request_id（不要再开兜底计时）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Ticket {
    pub request_id: String,
    pub duplicate: bool,
}

/// 回执/取消的结果（与前端 ShellCloseResult 同构）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Ack {
    pub accepted: bool,
    pub request_id: Option<String>,
    pub state: &'static str,
}

/// 关闭请求状态机。内部只有一把锁：所有转换都是 O(1)。
pub struct CloseCoordinator {
    state: Mutex<State>,
    fallback: Duration,
}

impl CloseCoordinator {
    pub fn new(fallback: Duration) -> Self {
        Self {
            state: Mutex::new(State::default()),
            fallback,
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, State> {
        // 中毒也继续用：关闭流程的状态事实不能因为一次 panic 丢掉。
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// 开始/复用一次关闭请求。
    ///
    /// 已有等待中的请求（waiting-ack / dialog-shown）→ 复用同一 ID 且 **不刷新** requested_at；
    /// 上一轮已经结束 → 分配新 ID。
    pub fn begin(&self) -> Ticket {
        let mut state = self.lock();
        if let Some(pending) = state.pending.as_mut() {
            if pending.phase.is_pending() {
                return Ticket {
                    request_id: pending.request_id.clone(),
                    duplicate: true,
                };
            }
        }
        state.seq += 1;
        // 进程内单调：request_id 不需要不可猜测（它只用于同进程事件/回执配对）。
        let request_id = format!("{}-{}", std::process::id(), state.seq);
        state.pending = Some(Pending {
            request_id: request_id.clone(),
            phase: Phase::WaitingAck,
            requested_at: Instant::now(),
        });
        state.last = None;
        Ticket {
            request_id,
            duplicate: false,
        }
    }

    /// 前端确认收到关闭问询。只接受当前等待中的 request_id。
    ///
    /// `request_id=None` 只用于 0.3.5 旧前端的兼容路径（它调用 qio_close_ack 时不带 ID）：
    /// 仅在 waiting-ack 阶段接受，并记成 dialog-shown；新前端必须带 ID。
    pub fn ack(&self, request_id: Option<&str>) -> Ack {
        let mut state = self.lock();
        let Some(pending) = state.pending.as_mut() else {
            return Ack {
                accepted: false,
                request_id: state.last.as_ref().map(|last| last.request_id.clone()),
                state: state
                    .last
                    .as_ref()
                    .map(|last| last.phase.label())
                    .unwrap_or("none"),
            };
        };
        let matches = match request_id {
            Some(id) => id == pending.request_id,
            None => pending.phase == Phase::WaitingAck,
        };
        if !matches {
            return Ack {
                accepted: false,
                request_id: Some(pending.request_id.clone()),
                state: pending.phase.label(),
            };
        }
        pending.phase = Phase::DialogShown;
        Ack {
            accepted: true,
            request_id: Some(pending.request_id.clone()),
            state: Phase::DialogShown.label(),
        }
    }

    /// 用户取消关闭询问：只结束**当前这个** request_id。
    pub fn cancel(&self, request_id: Option<&str>) -> Ack {
        let mut state = self.lock();
        let Some(pending) = state.pending.as_ref() else {
            return Ack {
                accepted: false,
                request_id: state.last.as_ref().map(|last| last.request_id.clone()),
                state: state
                    .last
                    .as_ref()
                    .map(|last| last.phase.label())
                    .unwrap_or("none"),
            };
        };
        if request_id != Some(pending.request_id.as_str()) {
            return Ack {
                accepted: false,
                request_id: Some(pending.request_id.clone()),
                state: pending.phase.label(),
            };
        }
        let pending = state.pending.take().expect("刚确认存在");
        state.last = Some(Finished {
            request_id: pending.request_id.clone(),
            phase: Phase::Cancelled,
        });
        Ack {
            accepted: true,
            request_id: Some(pending.request_id),
            state: Phase::Cancelled.label(),
        }
    }

    /// 执行了一个结局（托盘 / 退出）：结束当前请求。
    pub fn complete(&self, phase: Phase) -> Ack {
        let mut state = self.lock();
        let Some(pending) = state.pending.take() else {
            return Ack {
                accepted: false,
                request_id: state.last.as_ref().map(|last| last.request_id.clone()),
                state: state
                    .last
                    .as_ref()
                    .map(|last| last.phase.label())
                    .unwrap_or("none"),
            };
        };
        state.last = Some(Finished {
            request_id: pending.request_id.clone(),
            phase,
        });
        Ack {
            accepted: true,
            request_id: Some(pending.request_id),
            state: phase.label(),
        }
    }

    /// 兜底计时到点：**只**处理仍处于 waiting-ack 的同一 request_id。
    ///
    /// 返回 true = 调用方应当把窗口隐藏到托盘。
    pub fn expire(&self, request_id: &str) -> bool {
        let mut state = self.lock();
        let Some(pending) = state.pending.as_ref() else {
            return false;
        };
        if pending.request_id != request_id || pending.phase != Phase::WaitingAck {
            return false;
        }
        let pending = state.pending.take().expect("刚确认存在");
        state.last = Some(Finished {
            request_id: pending.request_id,
            phase: Phase::Completed,
        });
        true
    }

    /// 外壳开始退出：结束任何等待中的请求（之后的回执/超时都无效）。
    pub fn finish_all(&self, phase: Phase) -> Option<String> {
        let mut state = self.lock();
        let pending = state.pending.take()?;
        let request_id = pending.request_id.clone();
        state.last = Some(Finished { request_id, phase });
        Some(pending.request_id)
    }

    /// 兜底窗口（生产路径用同一份常量；测试用它算截止时间）。
    pub fn fallback(&self) -> Duration {
        self.fallback
    }

    /// 当前请求的兜底截止时间（重复请求不会把它往后推）。
    #[cfg(test)]
    pub fn fallback_deadline(&self) -> Option<Instant> {
        let state = self.lock();
        state
            .pending
            .as_ref()
            .map(|pending| pending.requested_at + self.fallback)
    }

    /// 当前阶段（测试与日志用）。
    #[cfg(test)]
    pub fn phase(&self) -> Option<Phase> {
        self.lock().pending.as_ref().map(|pending| pending.phase)
    }
}

// ===========================================================================
// 交互式退出（真正退出）的单一状态机与有界「保存准备」握手
// ===========================================================================
//
// 三个阶段必须分清（用户要求 C-2）：
// * **退出准备阶段（preparing，可撤销）**：壳发 `qio://quit-prepare`，前端在 `QUIT_PREPARE_ACK_WAIT`
//   内回执、在 `QUIT_PREPARE_SAVE_WAIT` 内保存完成并回 `qio_quit_ready`。
//   * 前端失联（未 ack）→ 有界继续退出（不无限等）；
//   * 前端在线但保存失败/超时 → 中止退出、回 idle、发 `qio://quit-aborted`，**不动后端**；
// * **最终关闭阶段（closing，不可撤销）**：进入 closing 才 `begin_quit()`、发
//   `qio://quit-requested`，由唯一的后台任务做后端收尾与进程树核验；
// * **失败待处理阶段（failed）**：预算耗尽/核验未通过 → 不自动强杀、不清理记录，发
//   `qio://quit-failed`；之后只允许「继续等待/重新核验」或用户确认后的强制退出。
//
// 重复 quit（任意阶段）复用同一个 request_id / 同一个后台任务：不重复启动关闭任务，
// 也不能借重复调用绕过准备或收尾。

/// 壳发起退出后等前端确认收到 `qio://quit-prepare` 的上限（前端失联的有界处理）。
pub const QUIT_PREPARE_ACK_WAIT: Duration = Duration::from_millis(1200);
/// 前端确认收到后，等它完成保存准备的窗口（从首次 ack 起算；重复 ack 不延长）。
pub const QUIT_PREPARE_SAVE_WAIT: Duration = Duration::from_millis(4000);

/// 退出状态机的阶段（协议里的 `QuitStatus.state`）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QuitState {
    Idle,
    Preparing,
    Closing,
    Failed,
    Verified,
}

impl QuitState {
    pub fn label(self) -> &'static str {
        match self {
            QuitState::Idle => "idle",
            QuitState::Preparing => "preparing",
            QuitState::Closing => "closing",
            QuitState::Failed => "failed",
            QuitState::Verified => "verified",
        }
    }

    /// 是否有一次交互式退出正在进行/已进入不可撤销阶段。
    pub fn is_active(self) -> bool {
        !matches!(self, QuitState::Idle)
    }
}

/// 交给前端的退出状态（协议：camelCase 字段，`qio_quit_status` 与 `qio://quit-failed` 共用）。
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QuitStatus {
    /// idle / preparing / closing / failed / verified
    pub state: &'static str,
    pub backend_pid: Option<u32>,
    pub graceful: bool,
    pub forced: bool,
    pub verified: bool,
    pub survivors: Vec<u32>,
    pub detail: String,
    pub can_force: bool,
}

/// `begin` 的结果：`owner=true` 的调用者负责启动唯一的退出任务。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QuitBegin {
    pub owner: bool,
    pub request_id: String,
    /// true = 前端已 prepared，跳过准备等待（也不发 quit-prepare）
    pub skip_prepare: bool,
    pub state: &'static str,
}

impl QuitBegin {
    /// 是否应当在 wait_prepare 之前发 `qio://quit-prepare {request_id}`：
    /// 只有本次调用是唯一 owner 且前端尚未 prepared 时为真（壳发起的退出 / 未带 prepared 的 quit）。
    /// 重复调用、prepared=true、closing/failed/verified 一律不发，避免重复准备或重置前端状态。
    pub fn emits_prepare(&self) -> bool {
        self.owner && !self.skip_prepare
    }
}

/// 准备阶段等待的结论。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PrepareOutcome {
    /// 继续进入最终关闭阶段。`frontend_offline=true` 表示未收到 ack（按失联有界继续）。
    Proceed { frontend_offline: bool },
    /// 前端在线但保存失败/超时：退出已中止，后端未被关闭，应用可继续使用。
    Aborted { detail: String },
}

/// `qio_quit_ready` 的返回语义。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReadyResult {
    /// true = 该 request_id 仍是当前正在准备中的退出，已接受（ok=false 时随后由退出任务发 quit-aborted）
    pub accepted: bool,
    /// true = 本次调用导致退出中止
    pub aborted: bool,
    pub detail: String,
}

/// `qio_force_quit` 的入口结论。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ForceStart {
    /// 本次调用负责执行唯一一次强制收尾。
    Owner { request_id: String, tracked: Vec<u32> },
    /// 不允许强制（非 failed / 正在强制 / 重复调用）：返回当前状态，不做任何强制动作。
    Rejected { status: QuitStatus },
}

#[derive(Debug, Clone)]
struct QuitInner {
    seq: u64,
    phase: QuitState,
    request_id: Option<String>,
    acked: bool,
    /// preparing 阶段的当前截止时刻（ack 前 = ack 截止；ack 后 = 保存截止）。
    deadline: Option<Instant>,
    report: QuitReport,
    /// 本轮退出已经核验过的 pid 名单（failed 后供继续等待/强制复核）。
    tracked: Vec<u32>,
    can_force: bool,
    forcing: bool,
    /// 最近一次中止原因（wait_prepare 取走后清空）。
    last_abort: Option<String>,
    detail: String,
}

/// 交互式退出的单一状态机。`wait_prepare` 在 owner 的退出任务里阻塞等待有界握手；
/// 其余命令只做 O(1) 的状态转换并 `notify_all`。
pub struct QuitCoordinator {
    inner: Mutex<QuitInner>,
    cv: Condvar,
    ack_wait: Duration,
    save_wait: Duration,
}

impl QuitCoordinator {
    pub fn new(ack_wait: Duration, save_wait: Duration) -> Self {
        Self {
            inner: Mutex::new(QuitInner {
                seq: 0,
                phase: QuitState::Idle,
                request_id: None,
                acked: false,
                deadline: None,
                report: QuitReport::default(),
                tracked: Vec::new(),
                can_force: false,
                forcing: false,
                last_abort: None,
                detail: String::new(),
            }),
            cv: Condvar::new(),
            ack_wait,
            save_wait,
        }
    }

    /// 生产默认预算：ack 1200ms / 保存 4000ms。
    pub fn with_defaults() -> Self {
        Self::new(QUIT_PREPARE_ACK_WAIT, QUIT_PREPARE_SAVE_WAIT)
    }

    fn lock(&self) -> MutexGuard<'_, QuitInner> {
        // 中毒也继续用：退出状态事实不能因为一次 panic 丢掉。
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn state(&self) -> QuitState {
        self.lock().phase
    }

    pub fn is_active(&self) -> bool {
        self.state().is_active()
    }

    pub fn is_verified(&self) -> bool {
        self.state() == QuitState::Verified
    }

    fn status_of(inner: &QuitInner) -> QuitStatus {
        let idle = inner.phase == QuitState::Idle;
        QuitStatus {
            state: inner.phase.label(),
            backend_pid: if idle { None } else { inner.report.backend_pid },
            graceful: if idle { false } else { inner.report.graceful },
            forced: if idle { false } else { inner.report.forced },
            verified: if idle { false } else { inner.report.verified },
            survivors: if idle {
                Vec::new()
            } else {
                inner.report.survivors.clone()
            },
            detail: if idle {
                String::new()
            } else {
                inner.detail.clone()
            },
            can_force: inner.can_force,
        }
    }

    pub fn status(&self) -> QuitStatus {
        Self::status_of(&self.lock())
    }

    fn reset_to_idle(inner: &mut QuitInner) {
        inner.phase = QuitState::Idle;
        inner.request_id = None;
        inner.acked = false;
        inner.deadline = None;
        inner.report = QuitReport::default();
        inner.tracked.clear();
        inner.can_force = false;
        inner.forcing = false;
        inner.detail = String::new();
    }

    /// 开始/复用一次退出。
    ///
    /// * idle → 分配 request_id；`prepared=true` 直接进入 closing（跳过准备等待），
    ///   否则进入 preparing 并等前端有界准备；只有 owner 启动唯一的退出任务；
    /// * preparing：`prepared=true` 表示前端此时明确确认已保存完成 → 同一请求推进到 closing
    ///   （owner 任务继续，不另起第二个）；`prepared=false` 只返回当前状态；
    /// * closing/failed/verified：一律复用当前状态，不启动第二个任务、不绕过收尾。
    pub fn begin(&self, prepared: bool, now: Instant) -> QuitBegin {
        let mut inner = self.lock();
        match inner.phase {
            QuitState::Idle => {
                inner.seq += 1;
                let request_id = format!("{}-quit-{}", std::process::id(), inner.seq);
                inner.request_id = Some(request_id.clone());
                inner.acked = prepared;
                inner.deadline = if prepared {
                    None
                } else {
                    Some(now + self.ack_wait)
                };
                inner.report = QuitReport::default();
                inner.tracked.clear();
                inner.can_force = false;
                inner.forcing = false;
                inner.last_abort = None;
                inner.phase = if prepared {
                    QuitState::Closing
                } else {
                    QuitState::Preparing
                };
                // closing 不可撤销但用户已可二次确认强制退出；preparing 阶段只能 abort。
                inner.can_force = prepared;
                inner.detail = if prepared {
                    "前端已停止新操作并完成保存，开始退出".to_string()
                } else {
                    "正在等待前端确认退出准备".to_string()
                };
                QuitBegin {
                    owner: true,
                    request_id,
                    skip_prepare: prepared,
                    state: inner.phase.label(),
                }
            }
            QuitState::Preparing => {
                let request_id = inner.request_id.clone().unwrap_or_default();
                if prepared {
                    // 前端已 prepared：跳过剩余等待，同一请求进入 closing；
                    // 既有 owner 任务从 wait_prepare 醒来继续唯一的收尾任务。
                    inner.acked = true;
                    inner.deadline = None;
                    inner.phase = QuitState::Closing;
                    inner.can_force = true;
                    inner.detail = "前端已停止新操作并完成保存，开始退出".to_string();
                    self.cv.notify_all();
                    QuitBegin {
                        owner: false,
                        request_id,
                        skip_prepare: true,
                        state: QuitState::Closing.label(),
                    }
                } else {
                    QuitBegin {
                        owner: false,
                        request_id,
                        skip_prepare: false,
                        state: QuitState::Preparing.label(),
                    }
                }
            }
            other => QuitBegin {
                owner: false,
                request_id: inner.request_id.clone().unwrap_or_default(),
                skip_prepare: false,
                state: other.label(),
            },
        }
    }

    /// 前端确认收到 `qio://quit-prepare`（必须带当前 request_id）。
    ///
    /// 返回 true = 是当前 preparing 请求且 ack 已记录（重复 ack 幂等 true，但不延长保存窗口）；
    /// false = 过期/已 abort/已进入 closing 之后，前端不应再依赖这次准备。
    pub fn ack(&self, request_id: &str, now: Instant) -> bool {
        let mut inner = self.lock();
        if inner.phase != QuitState::Preparing || inner.request_id.as_deref() != Some(request_id) {
            return false;
        }
        if inner.acked {
            // 重复 ack 绝不刷新 deadline：否则反复 ack 可以无限延长保存等待。
            return true;
        }
        inner.acked = true;
        inner.deadline = Some(now + self.save_wait);
        inner.detail = "前端已确认收到退出准备，正在等待保存完成".to_string();
        self.cv.notify_all();
        true
    }

    /// 前端保存准备完成：`ok=false` 立即中止（回 idle，随后 owner 任务发 `qio://quit-aborted`）；
    /// `ok=true` 推进到 closing（不可再撤销）。
    ///
    /// accepted=false 只表示 request_id 已不是当前 preparing 请求（过期 / 已中止 / 已进入
    /// closing/failed/verified），前端不应重试，改查 `qio_quit_status`。
    pub fn ready(&self, request_id: &str, ok: bool, detail: Option<&str>) -> ReadyResult {
        let mut inner = self.lock();
        if inner.phase != QuitState::Preparing || inner.request_id.as_deref() != Some(request_id) {
            return ReadyResult {
                accepted: false,
                aborted: false,
                detail: inner.detail.clone(),
            };
        }
        if ok {
            inner.acked = true;
            inner.deadline = None;
            inner.phase = QuitState::Closing;
            inner.can_force = true;
            inner.detail = "前端保存准备完成，开始退出".to_string();
            self.cv.notify_all();
            return ReadyResult {
                accepted: true,
                aborted: false,
                detail: inner.detail.clone(),
            };
        }
        let reason = detail
            .map(str::trim)
            .filter(|text| !text.is_empty())
            .unwrap_or("前端保存准备未完成")
            .to_string();
        Self::reset_to_idle(&mut inner);
        inner.last_abort = Some(reason.clone());
        self.cv.notify_all();
        ReadyResult {
            accepted: true,
            aborted: true,
            detail: reason,
        }
    }

    /// owner 退出任务在 preparing 阶段的有界等待。
    ///
    /// * 未 ack 且到 ack 截止 → 视为前端失联，进入 closing 继续退出；
    /// * 已 ack 但到保存截止仍无 ready → 中止（回 idle）并返回原因；
    /// * 收到 `ready(ok=false)` 或 `begin(prepared=true)`：由状态转换直接给出结论；
    /// * 请求已被新的退出请求取代（旧任务晚醒）→ 返回 Aborted，绝不等待/推进新请求。
    pub fn wait_prepare(&self, request_id: &str) -> PrepareOutcome {
        let mut inner = self.lock();
        loop {
            match inner.phase {
                QuitState::Preparing => {
                    if inner.request_id.as_deref() != Some(request_id) {
                        return PrepareOutcome::Aborted {
                            detail: "退出请求已被新的退出请求取代".to_string(),
                        };
                    }
                    let now = Instant::now();
                    let deadline = inner.deadline.unwrap_or(now);
                    if now >= deadline {
                        if !inner.acked {
                            inner.phase = QuitState::Closing;
                            inner.deadline = None;
                            inner.can_force = true;
                            inner.detail = format!(
                                "前端未在 {}ms 内应答退出准备，按失联继续退出",
                                self.ack_wait.as_millis()
                            );
                            self.cv.notify_all();
                            return PrepareOutcome::Proceed {
                                frontend_offline: true,
                            };
                        }
                        let reason = format!(
                            "前端保存准备超过 {}ms 未完成，已取消退出",
                            self.save_wait.as_millis()
                        );
                        Self::reset_to_idle(&mut inner);
                        inner.last_abort = Some(reason.clone());
                        self.cv.notify_all();
                        return PrepareOutcome::Aborted { detail: reason };
                    }
                    let wait = deadline.saturating_duration_since(now);
                    let (guard, _timeout) = self
                        .cv
                        .wait_timeout(inner, wait)
                        .unwrap_or_else(|poisoned| poisoned.into_inner());
                    inner = guard;
                }
                QuitState::Idle => {
                    let detail = inner
                        .last_abort
                        .take()
                        .unwrap_or_else(|| "退出准备已取消".to_string());
                    return PrepareOutcome::Aborted { detail };
                }
                // closing（含 prepared 快进）/ failed / verified：这是 owner 的退出任务，继续。
                _ => {
                    if inner.request_id.as_deref() != Some(request_id) {
                        return PrepareOutcome::Aborted {
                            detail: "退出请求已被新的退出请求取代".to_string(),
                        };
                    }
                    return PrepareOutcome::Proceed {
                        frontend_offline: false,
                    };
                }
            }
        }
    }

    /// 记录后端收尾 + 进程树核验的结论。只有 verified 且 survivors 为空才进入 verified；
    /// 否则进入 failed（可强制），绝不把幸存/未核验当干净。
    ///
    /// 返回 None 表示已被中止/用户强制退出接管/请求过期：调用方不得再决定退出或发失败通知，
    /// 由接管方（强制退出）负责最终状态、退出码与记录清理。
    pub fn finish_if_closing(
        &self,
        request_id: &str,
        mut report: QuitReport,
        tracked: Vec<u32>,
    ) -> Option<QuitStatus> {
        let mut inner = self.lock();
        if inner.phase != QuitState::Closing || inner.request_id.as_deref() != Some(request_id) {
            return None;
        }
        let clean = report.verified && report.survivors.is_empty();
        if !clean {
            report.verified = false;
        }
        inner.tracked = tracked;
        inner.phase = if clean {
            QuitState::Verified
        } else {
            QuitState::Failed
        };
        inner.can_force = !clean;
        inner.forcing = false;
        inner.detail = report.detail.clone();
        inner.report = report;
        self.cv.notify_all();
        Some(Self::status_of(&inner))
    }

    /// 记录后端收尾结论；状态已被接管/过期时返回当前状态（不覆盖）。
    /// 仅测试使用（生产走 `finish_if_closing`，必须区分“被接管”与“已应用”）。
    #[cfg(test)]
    pub fn finish(&self, request_id: &str, report: QuitReport, tracked: Vec<u32>) -> QuitStatus {
        self.finish_if_closing(request_id, report, tracked)
            .unwrap_or_else(|| self.status())
    }

    /// 关闭闸门失败（防御性：退出闸门已被其它路径占用）时如实进入 failed，
    /// 不重复启动第二个关闭任务。
    pub fn mark_failed(
        &self,
        request_id: &str,
        detail: impl Into<String>,
        tracked: Vec<u32>,
    ) -> QuitStatus {
        let mut inner = self.lock();
        if inner.phase == QuitState::Closing && inner.request_id.as_deref() == Some(request_id) {
            let detail = detail.into();
            inner.phase = QuitState::Failed;
            inner.can_force = true;
            inner.forcing = false;
            inner.tracked = tracked;
            inner.detail = detail.clone();
            inner.report = QuitReport {
                backend_pid: inner.tracked.first().copied(),
                detail,
                ..QuitReport::default()
            };
            self.cv.notify_all();
        }
        Self::status_of(&inner)
    }

    /// 等待当前 closing 的退出任务给出结论（`qio_quit_continue_wait` 在 closing 时用）。
    /// 不启动任何新任务；超时防御返回当前状态。
    pub fn wait_until_settled(&self, timeout: Duration) -> QuitStatus {
        let started = Instant::now();
        let mut inner = self.lock();
        while inner.phase == QuitState::Closing {
            let elapsed = started.elapsed();
            if elapsed >= timeout {
                break;
            }
            let wait = (timeout - elapsed).min(Duration::from_millis(100));
            let (guard, _timeout) = self
                .cv
                .wait_timeout(inner, wait)
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            inner = guard;
        }
        Self::status_of(&inner)
    }

    /// failed 后重新核验的结论：幸存清零 → verified（保留原 forced 事实）；否则保持 failed。
    pub fn finish_reverify(&self, survivors: Vec<u32>, detail: String) -> QuitStatus {
        let mut inner = self.lock();
        if inner.phase != QuitState::Failed || inner.forcing {
            return Self::status_of(&inner);
        }
        inner.forcing = false;
        if survivors.is_empty() {
            inner.phase = QuitState::Verified;
            inner.can_force = false;
            inner.report.verified = true;
            inner.report.survivors.clear();
            inner.report.detail = detail.clone();
            inner.detail = detail;
        } else {
            inner.report.verified = false;
            inner.report.survivors = survivors;
            inner.report.detail = detail.clone();
            inner.detail = detail;
            inner.can_force = true;
        }
        self.cv.notify_all();
        Self::status_of(&inner)
    }

    /// 进入唯一一次强制收尾：closing（用户已二次确认风险）或 failed 且当前没有正在强制时。
    ///
    /// closing 阶段进入强制会立即把状态置为 failed（`canForce=false`，表示强制进行中），
    /// 原优雅收尾任务看到状态已变即停止，不会覆盖后续 forced/verified 事实。
    pub fn begin_force(&self) -> ForceStart {
        let mut inner = self.lock();
        let allowed = matches!(inner.phase, QuitState::Closing | QuitState::Failed);
        if allowed && !inner.forcing {
            if inner.phase == QuitState::Closing {
                inner.phase = QuitState::Failed;
                inner.detail =
                    "用户已确认风险：正在强制退出（不等待后端优雅收尾）".to_string();
            }
            inner.forcing = true;
            inner.can_force = false;
            self.cv.notify_all();
            return ForceStart::Owner {
                request_id: inner.request_id.clone().unwrap_or_default(),
                tracked: inner.tracked.clone(),
            };
        }
        ForceStart::Rejected {
            status: Self::status_of(&inner),
        }
    }

    /// 强制收尾完成：幸存为空才 verified；仍有幸存则保持 failed（如实报 survivors，不清理）。
    pub fn finish_force(
        &self,
        request_id: &str,
        survivors: Vec<u32>,
        detail: String,
        forced: bool,
        tracked: Vec<u32>,
    ) -> QuitStatus {
        let mut inner = self.lock();
        if inner.phase != QuitState::Failed || inner.request_id.as_deref() != Some(request_id) {
            inner.forcing = false;
            return Self::status_of(&inner);
        }
        inner.forcing = false;
        inner.tracked = tracked;
        if inner.report.backend_pid.is_none() {
            // closing 阶段被用户强制接管时还没有 finish 报告：用名单首项（root pid）补齐。
            inner.report.backend_pid = inner.tracked.first().copied();
        }
        inner.report.graceful = false;
        inner.report.forced = forced;
        inner.report.verified = survivors.is_empty();
        inner.report.survivors = survivors.clone();
        inner.report.detail = detail.clone();
        inner.detail = detail;
        if survivors.is_empty() {
            inner.phase = QuitState::Verified;
            inner.can_force = false;
        } else {
            inner.phase = QuitState::Failed;
            inner.report.verified = false;
            inner.can_force = true;
        }
        self.cv.notify_all();
        Self::status_of(&inner)
    }

    /// 当前 failed 状态记录的待核验 pid 名单（测试与日志用）。
    pub fn tracked(&self) -> Vec<u32> {
        self.lock().tracked.clone()
    }

    /// closing 阶段在开始等待前发布本轮要核验的 pid 名单（root + 已发现后代）：
    /// 用户在 closing 阶段确认强制退出时，必须用这份名单核验（不能等 15s 失败后才回填，
    /// 否则 root 先退出、child 仍活着时会漏杀并误报 verified）。仅当前 closing 请求生效。
    pub fn publish_tracked(&self, request_id: &str, tracked: &[u32]) {
        let mut inner = self.lock();
        if inner.phase == QuitState::Closing && inner.request_id.as_deref() == Some(request_id) {
            inner.tracked = tracked.to_vec();
        }
    }

    /// 是否正在执行用户确认后的强制收尾。
    pub fn is_forcing(&self) -> bool {
        self.lock().forcing
    }

    /// 测试用：当前 preparing 截止时刻（验证重复 ack 不延长保存窗口）。
    #[cfg(test)]
    fn prepare_deadline(&self) -> Option<Instant> {
        self.lock().deadline
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use std::thread;
    use std::thread::sleep;

    const FALLBACK: Duration = Duration::from_millis(1800);

    fn coordinator() -> CloseCoordinator {
        CloseCoordinator::new(FALLBACK)
    }

    #[test]
    fn repeated_and_alternating_close_requests_reuse_one_request_id() {
        let c = coordinator();
        let first = c.begin();
        assert!(!first.duplicate, "第一次关闭必须是新请求");
        for _ in 0..8 {
            let ticket = c.begin();
            assert!(ticket.duplicate, "重复关闭必须复用同一个请求");
            assert_eq!(ticket.request_id, first.request_id);
        }
        assert_eq!(c.phase(), Some(Phase::WaitingAck));
    }

    #[test]
    fn duplicate_close_does_not_reset_the_fallback_window() {
        let c = coordinator();
        let first = c.begin();
        let deadline = c.fallback_deadline().expect("有等待中的请求就有截止时间");
        sleep(Duration::from_millis(30));
        let duplicate = c.begin();
        assert!(duplicate.duplicate);
        assert_eq!(
            c.fallback_deadline(),
            Some(deadline),
            "重复关闭不许把兜底窗口往后推"
        );
        assert_eq!(duplicate.request_id, first.request_id);
    }

    #[test]
    fn ack_matches_only_the_current_waiting_request() {
        let c = coordinator();
        let ticket = c.begin();
        let wrong = c.ack(Some("not-the-current-id"));
        assert!(!wrong.accepted, "旧/错的 ID 不能确认当前请求");
        assert_eq!(wrong.state, "waiting-ack");
        assert_eq!(c.phase(), Some(Phase::WaitingAck), "错 ID 不许改变状态");

        let ok = c.ack(Some(ticket.request_id.as_str()));
        assert!(ok.accepted);
        assert_eq!(ok.state, "dialog-shown");
        assert_eq!(c.phase(), Some(Phase::DialogShown));

        // 重复回执幂等：确认框已经打开，再收到一次不算错。
        assert!(c.ack(Some(ticket.request_id.as_str())).accepted);
    }

    #[test]
    fn timeout_never_hides_a_dialog_that_is_already_shown() {
        // 正是 #12 的误隐藏路径：确认框已打开时第二次关闭触发兜底计时。
        let c = coordinator();
        let ticket = c.begin();
        c.ack(Some(ticket.request_id.as_str()));
        assert!(
            !c.expire(ticket.request_id.as_str()),
            "dialog-shown 超时不许隐藏"
        );
        assert_eq!(c.phase(), Some(Phase::DialogShown));
    }

    #[test]
    fn timeout_hides_only_the_waiting_request_and_ends_it() {
        let c = coordinator();
        let first = c.begin();
        assert!(c.expire(first.request_id.as_str()));
        assert!(
            !c.expire(first.request_id.as_str()),
            "同一请求的超时只能生效一次"
        );
        assert_eq!(c.phase(), None);

        let second = c.begin();
        assert!(!second.duplicate, "已结束的请求不能复用");
        assert_ne!(second.request_id, first.request_id);
        assert!(
            !c.expire(first.request_id.as_str()),
            "旧请求超时不许影响新请求"
        );
        assert_eq!(c.phase(), Some(Phase::WaitingAck));
    }

    #[test]
    fn cancel_ends_the_current_request_and_allows_a_new_dialog() {
        let c = coordinator();
        let first = c.begin();
        c.ack(Some(first.request_id.as_str()));
        let cancelled = c.cancel(Some(first.request_id.as_str()));
        assert!(cancelled.accepted);
        assert_eq!(cancelled.state, "cancelled");
        assert!(!c.expire(first.request_id.as_str()), "取消后超时无效");
        assert!(
            !c.ack(Some(first.request_id.as_str())).accepted,
            "取消后旧回执无效"
        );

        let second = c.begin();
        assert!(!second.duplicate, "取消之后必须能重新弹出确认框");
        assert_ne!(second.request_id, first.request_id);
        assert!(
            !c.cancel(Some(first.request_id.as_str())).accepted,
            "旧 ID 不能取消新请求"
        );
        assert_eq!(c.phase(), Some(Phase::WaitingAck));
    }

    #[test]
    fn tray_or_quit_completion_ends_the_request_once() {
        for phase in [Phase::Completed, Phase::Cancelled] {
            let c = coordinator();
            let ticket = c.begin();
            let done = c.complete(phase);
            assert!(done.accepted);
            assert_eq!(done.state, phase.label());
            assert!(
                !c.ack(Some(ticket.request_id.as_str())).accepted,
                "结束后的回执必须无效"
            );
            assert!(
                !c.expire(ticket.request_id.as_str()),
                "结束后的超时必须无效"
            );
            assert!(!c.complete(phase).accepted, "结局只执行一次");
        }
    }

    #[test]
    fn quitting_ends_any_pending_request() {
        let c = coordinator();
        let ticket = c.begin();
        assert_eq!(
            c.finish_all(Phase::Cancelled),
            Some(ticket.request_id.clone())
        );
        assert!(!c.expire(ticket.request_id.as_str()));
        assert!(c.finish_all(Phase::Cancelled).is_none());
        assert_eq!(c.phase(), None);
    }

    #[test]
    fn legacy_ack_without_id_only_works_while_waiting() {
        // 0.3.5 旧前端调用 qio_close_ack 时不带 request_id：只在 waiting-ack 接受一次。
        let c = coordinator();
        let ticket = c.begin();
        assert!(c.ack(None).accepted);
        assert_eq!(c.phase(), Some(Phase::DialogShown));
        c.complete(Phase::Completed);
        assert!(!c.ack(None).accepted, "结束之后不许再被无 ID 回执影响");
        let next = c.begin();
        assert_ne!(next.request_id, ticket.request_id);
    }

    // ---- 交互式退出状态机（QuitCoordinator） --------------------------------

    fn quit_with(ack_ms: u64, save_ms: u64) -> QuitCoordinator {
        QuitCoordinator::new(Duration::from_millis(ack_ms), Duration::from_millis(save_ms))
    }

    fn report(verified: bool, forced: bool, survivors: Vec<u32>, detail: &str) -> QuitReport {
        QuitReport {
            backend_pid: Some(4242),
            graceful: verified && !forced,
            forced,
            verified,
            survivors,
            detail: detail.to_string(),
        }
    }

    #[test]
    fn prepared_true_skips_prepare_and_duplicate_quit_never_starts_second_task() {
        let c = quit_with(1000, 1000);
        let first = c.begin(true, Instant::now());
        assert!(first.owner);
        assert!(first.skip_prepare);
        assert_eq!(first.state, "closing");
        assert_eq!(c.state(), QuitState::Closing);

        for prepared in [false, true, false] {
            let repeat = c.begin(prepared, Instant::now());
            assert!(!repeat.owner, "重复 quit 不许启动第二个关闭任务");
            assert_eq!(repeat.request_id, first.request_id);
            assert_eq!(repeat.state, "closing");
        }
        // prepared=true 的 owner 也立即通过准备等待（无 ack/ready 需求）
        assert_eq!(
            c.wait_prepare(&first.request_id),
            PrepareOutcome::Proceed {
                frontend_offline: false
            }
        );

        let status = c.finish(
            &first.request_id,
            report(true, false, vec![], "后端已核验退出"),
            vec![4242],
        );
        assert_eq!(status.state, "verified");
        assert!(status.verified);
        assert!(!status.can_force);
        let after = c.begin(false, Instant::now());
        assert!(!after.owner, "verified 之后不得重新启动退出任务");
        assert_eq!(after.state, "verified");
    }

    #[test]
    fn save_failure_aborts_before_backend_shutdown_and_returns_to_usable_idle() {
        let c = quit_with(1000, 1000);
        let started = c.begin(false, Instant::now());
        assert!(started.owner);
        assert_eq!(started.state, "preparing");
        let status = c.status();
        assert_eq!(status.state, "preparing");
        assert!(!status.can_force, "准备阶段不能强制退出");
        assert_eq!(status.backend_pid, None);

        assert!(c.ack(&started.request_id, Instant::now()));
        let ready = c.ready(&started.request_id, false, Some("聊天草稿保存失败"));
        assert!(ready.accepted);
        assert!(ready.aborted);
        assert_eq!(ready.detail, "聊天草稿保存失败");

        // owner 任务醒来看到的是「中止」，后端从未被关闭（状态机没有进入 closing）。
        match c.wait_prepare(&started.request_id) {
            PrepareOutcome::Aborted { detail } => assert!(detail.contains("聊天草稿保存失败")),
            other => panic!("保存失败必须中止退出，实际：{other:?}"),
        }
        assert_eq!(c.state(), QuitState::Idle);
        let idle = c.status();
        assert_eq!(idle.state, "idle");
        assert!(!idle.verified, "中止不是干净退出");
        assert!(!idle.can_force);
        assert!(idle.survivors.is_empty());

        // 应用可继续使用，之后还能发起新的退出并拿到新 request_id。
        let retry = c.begin(false, Instant::now());
        assert!(retry.owner, "中止后必须能重新发起退出");
        assert_ne!(retry.request_id, started.request_id);
        assert_eq!(c.state(), QuitState::Preparing);
    }

    #[test]
    fn ready_ok_moves_to_closing_and_emits_no_abort() {
        let c = quit_with(1000, 1000);
        let started = c.begin(false, Instant::now());
        assert!(c.ack(&started.request_id, Instant::now()));
        // 重复 ack 幂等 true，但绝不延长保存截止窗口。
        let deadline = c.prepare_deadline().expect("ack 后有保存截止");
        sleep(Duration::from_millis(10));
        assert!(c.ack(&started.request_id, Instant::now() + Duration::from_secs(5)));
        assert_eq!(
            c.prepare_deadline(),
            Some(deadline),
            "重复 ack 不许延长保存等待"
        );

        let ready = c.ready(&started.request_id, true, None);
        assert!(ready.accepted);
        assert!(!ready.aborted);
        assert_eq!(c.state(), QuitState::Closing);
        assert_eq!(
            c.wait_prepare(&started.request_id),
            PrepareOutcome::Proceed {
                frontend_offline: false
            }
        );

        // 进入 closing 之后：迟到的 ack / ready（含 ok=false）一律无效，不能把退出拉回可用态。
        assert!(!c.ack(&started.request_id, Instant::now()));
        let late = c.ready(&started.request_id, false, Some("太晚了"));
        assert!(!late.accepted);
        assert!(!late.aborted);
        assert_eq!(c.state(), QuitState::Closing);
    }

    #[test]
    fn stale_or_wrong_request_ids_cannot_ack_ready_or_abort_the_current_quit() {
        let c = quit_with(1000, 1000);
        let started = c.begin(false, Instant::now());
        assert!(!c.ack("not-the-current-id", Instant::now()));
        assert_eq!(c.state(), QuitState::Preparing);
        let wrong = c.ready("not-the-current-id", false, Some("旧请求"));
        assert!(!wrong.accepted);
        assert!(!wrong.aborted);
        assert_eq!(c.state(), QuitState::Preparing, "旧 ID 不能中止当前退出");
        assert!(c.ack(&started.request_id, Instant::now()));
        let wrong_ok = c.ready("not-the-current-id", true, None);
        assert!(!wrong_ok.accepted);
        assert_eq!(c.state(), QuitState::Preparing);
    }

    #[test]
    fn frontend_ack_timeout_is_bounded_and_treated_as_offline_continue() {
        let c = quit_with(30, 1000);
        let started = c.begin(false, Instant::now());
        let begin = Instant::now();
        let outcome = c.wait_prepare(&started.request_id);
        let elapsed = begin.elapsed();
        assert_eq!(
            outcome,
            PrepareOutcome::Proceed {
                frontend_offline: true
            }
        );
        assert!(
            elapsed >= Duration::from_millis(25),
            "必须等满 ack 窗口才按失联继续：{elapsed:?}"
        );
        assert!(elapsed < Duration::from_secs(2), "失联处理必须有界：{elapsed:?}");
        assert_eq!(c.state(), QuitState::Closing);
        assert!(c.status().detail.contains("按失联继续退出"));
        // 失联继续后迟到的 ack / ready 无效（不能把退出拉回来）。
        assert!(!c.ack(&started.request_id, Instant::now()));
        assert!(!c.ready(&started.request_id, false, Some("迟到的失败")).accepted);
        assert_eq!(c.state(), QuitState::Closing);
    }

    #[test]
    fn frontend_save_timeout_aborts_and_allows_a_new_quit() {
        let c = quit_with(1000, 40);
        let started = c.begin(false, Instant::now());
        assert!(c.ack(&started.request_id, Instant::now()));
        let begin = Instant::now();
        match c.wait_prepare(&started.request_id) {
            PrepareOutcome::Aborted { detail } => {
                assert!(detail.contains("保存准备"), "中止原因应说明保存超时：{detail}");
            }
            other => panic!("保存超时必须中止退出，实际：{other:?}"),
        }
        let elapsed = begin.elapsed();
        assert!(
            elapsed >= Duration::from_millis(35),
            "必须等满保存窗口：{elapsed:?}"
        );
        assert!(elapsed < Duration::from_secs(2), "保存超时必须是有界的：{elapsed:?}");
        assert_eq!(c.state(), QuitState::Idle);
        assert!(!c.status().verified);
        // 迟到的 ready(ok=true) 不能把已中止的退出推进到 closing。
        let late = c.ready(&started.request_id, true, None);
        assert!(!late.accepted);
        assert_eq!(c.state(), QuitState::Idle);
        let again = c.begin(false, Instant::now());
        assert!(again.owner);
        assert_ne!(again.request_id, started.request_id);
    }

    #[test]
    fn prepared_while_preparing_escalates_same_request_without_bypassing_teardown() {
        let c = quit_with(1000, 1000);
        let started = c.begin(false, Instant::now());
        assert!(started.owner);
        // 壳发起后前端主动说「已保存完成」：同一请求进入 closing，不另起任务。
        let prepared = c.begin(true, Instant::now());
        assert!(!prepared.owner);
        assert!(prepared.skip_prepare);
        assert_eq!(prepared.request_id, started.request_id);
        assert_eq!(c.state(), QuitState::Closing);
        assert_eq!(
            c.wait_prepare(&started.request_id),
            PrepareOutcome::Proceed {
                frontend_offline: false
            }
        );
        // 还没有任何核验结果：绝不能已经是 verified。
        assert_eq!(c.status().state, "closing");
        assert!(!c.status().verified);
        // 迟到的 ready(ok=false) 不能撤销已进入 closing 的退出。
        assert!(!c.ready(&started.request_id, false, Some("太晚")).accepted);
        assert_eq!(c.state(), QuitState::Closing);
    }

    #[test]
    fn status_mapping_covers_idle_preparing_closing_failed_and_verified() {
        let c = quit_with(1000, 1000);
        let idle = c.status();
        assert_eq!(idle.state, "idle");
        assert_eq!(idle.backend_pid, None);
        assert!(!idle.graceful && !idle.forced && !idle.verified && !idle.can_force);
        assert!(idle.survivors.is_empty());
        assert_eq!(idle.detail, "");

        let started = c.begin(false, Instant::now());
        let preparing = c.status();
        assert_eq!((preparing.state, preparing.can_force), ("preparing", false));
        assert!(!preparing.verified);
        assert!(c.ack(&started.request_id, Instant::now()));
        let ready = c.ready(&started.request_id, true, None);
        assert!(ready.accepted);
        let closing = c.status();
        assert_eq!((closing.state, closing.can_force), ("closing", true));
        assert!(!closing.verified);

        let failed = c.finish(
            &started.request_id,
            report(false, false, vec![77], "预算耗尽，仍有幸存 77"),
            vec![4242, 77],
        );
        assert_eq!(failed.state, "failed");
        assert!(!failed.verified);
        assert!(!failed.forced);
        assert_eq!(failed.survivors, vec![77]);
        assert_eq!(failed.backend_pid, Some(4242));
        assert!(failed.can_force, "failed 是唯一允许强制退出的状态");
        assert_eq!(c.tracked(), vec![4242, 77]);

        // 即便调用方误报 verified=true，只要 survivors 非空也不能进入 verified。
        let c2 = quit_with(1000, 1000);
        let s2 = c2.begin(true, Instant::now());
        let inconsistent = c2.finish(
            &s2.request_id,
            report(true, true, vec![88], "误报干净"),
            vec![88],
        );
        assert_eq!(inconsistent.state, "failed");
        assert!(!inconsistent.verified);
        assert!(inconsistent.can_force);

        // verified 映射：只有 verified && 无幸存才出现。
        let c3 = quit_with(1000, 1000);
        let s3 = c3.begin(true, Instant::now());
        let verified = c3.finish(
            &s3.request_id,
            report(true, true, vec![], "强制结束并核验"),
            vec![4242],
        );
        assert_eq!(verified.state, "verified");
        assert!(verified.verified);
        assert!(verified.forced);
        assert!(verified.survivors.is_empty());
        assert!(!verified.can_force);
        assert_eq!(verified.backend_pid, Some(4242));
    }

    #[test]
    fn failed_force_is_single_flight_and_keeps_failed_when_survivors_remain() {
        let c = quit_with(1000, 1000);
        let started = c.begin(true, Instant::now());
        let failed = c.finish(
            &started.request_id,
            report(false, false, vec![77, 78], "预算耗尽"),
            vec![77, 78],
        );
        assert_eq!(failed.state, "failed");

        let ForceStart::Owner { request_id, tracked } = c.begin_force() else {
            panic!("failed 状态下第一次 force 必须是 owner");
        };
        assert_eq!(request_id, started.request_id);
        assert_eq!(tracked, vec![77, 78]);
        // 正在强制期间：并发/重复 force 不再启动第二次，且 canForce=false。
        let during = c.status();
        assert_eq!(during.state, "failed");
        assert!(!during.can_force);
        match c.begin_force() {
            ForceStart::Rejected { status } => {
                assert_eq!(status.state, "failed");
                assert!(!status.can_force);
            }
            _ => panic!("强制进行中不得重复执行"),
        }

        // 强制后仍有幸存：保持 failed、不报 verified、可再次尝试（如实）。
        let still = c.finish_force(
            &request_id,
            vec![77],
            "强制结束失败，仍有幸存 77".into(),
            true,
            vec![77, 78],
        );
        assert_eq!(still.state, "failed");
        assert!(!still.verified);
        assert!(still.forced, "确实动用过强制结束要如实标记");
        assert_eq!(still.survivors, vec![77]);
        assert!(still.can_force, "强制失败后仍可由用户确认再试");
        assert_eq!(still.backend_pid, Some(4242));

        // 再试且幸存清零：verified、forced=true、无幸存。
        let ForceStart::Owner { request_id, .. } = c.begin_force() else {
            panic!("强制失败后仍可再次由用户确认");
        };
        let clean = c.finish_force(
            &request_id,
            vec![],
            "强制结束并核验 pid 消失".into(),
            true,
            vec![77, 78],
        );
        assert_eq!(clean.state, "verified");
        assert!(clean.verified);
        assert!(clean.forced);
        assert!(clean.survivors.is_empty());
        assert!(!clean.can_force);
        assert!(c.is_verified());

        // verified 后任何 force 都只是拒绝并返回当前状态，不重复执行。
        match c.begin_force() {
            ForceStart::Rejected { status } => assert_eq!(status.state, "verified"),
            _ => panic!("verified 后不得再次强制"),
        }
    }

    #[test]
    fn force_is_rejected_in_idle_and_preparing_but_allowed_in_closing() {
        let c = quit_with(1000, 1000);
        match c.begin_force() {
            ForceStart::Rejected { status } => assert_eq!(status.state, "idle"),
            _ => panic!("idle 状态不允许强制退出"),
        }
        let started = c.begin(false, Instant::now());
        match c.begin_force() {
            ForceStart::Rejected { status } => assert_eq!(status.state, "preparing"),
            _ => panic!("准备阶段不允许强制退出（应先 ready(false) 中止）"),
        }
        assert!(c.ack(&started.request_id, Instant::now()));
        assert!(c.ready(&started.request_id, true, None).accepted);
        // closing 阶段（不可撤销、用户已二次确认风险）允许强制接管。
        let ForceStart::Owner { request_id, tracked } = c.begin_force() else {
            panic!("closing 阶段应允许用户确认后的强制退出");
        };
        assert_eq!(request_id, started.request_id);
        assert!(tracked.is_empty(), "closing 阶段名单由壳按当前后端树补齐");
        let during = c.status();
        assert_eq!(during.state, "failed", "强制接管后进入 failed/forcing，原关闭任务停止");
        assert!(!during.can_force, "强制进行中不允许重复强制");
        assert!(c.is_forcing());
        // 强制进行中 finish（原优雅任务）与 finish_reverify（继续等待）都不能覆盖强制事实。
        let ignored = c.finish(
            &started.request_id,
            report(true, false, vec![], "优雅任务迟到的报告"),
            vec![4242],
        );
        assert_eq!(ignored.state, "failed");
        assert!(!ignored.verified);
        let reverified = c.finish_reverify(vec![], "不应生效".into());
        assert_eq!(reverified.state, "failed");
        assert!(c.is_forcing());
        // 强制成功：verified、forced=true、保存实际核验的名单。
        let clean = c.finish_force(&request_id, vec![], "用户强制结束并核验".into(), true, vec![4242]);
        assert_eq!(clean.state, "verified");
        assert!(clean.verified && clean.forced && clean.survivors.is_empty());
        assert_eq!(clean.backend_pid, Some(4242), "closing 强制接管也要回填后端 pid");
        assert!(!clean.can_force);
        assert_eq!(c.tracked(), vec![4242]);
        match c.begin_force() {
            ForceStart::Rejected { status } => assert_eq!(status.state, "verified"),
            _ => panic!("verified 之后不得再次强制"),
        }
    }

    #[test]
    fn continue_wait_waits_for_the_existing_closing_task_and_never_starts_another() {
        let c = Arc::new(quit_with(1000, 1000));
        let started = c.begin(true, Instant::now());
        let worker = {
            let c = Arc::clone(&c);
            let request_id = started.request_id.clone();
            thread::spawn(move || {
                sleep(Duration::from_millis(40));
                c.finish(&request_id, report(false, false, vec![55], "仍有幸存"), vec![55])
            })
        };
        let status = c.wait_until_settled(Duration::from_secs(2));
        assert_eq!(status.state, "failed");
        assert_eq!(status.survivors, vec![55]);
        assert_eq!(worker.join().unwrap().state, "failed");
        // 已结束的 failed 不会因为 continue_wait 被重新启动成 closing。
        let again = c.wait_until_settled(Duration::from_millis(50));
        assert_eq!(again.state, "failed");
        assert_eq!(again.survivors, vec![55]);
    }

    #[test]
    fn reverify_after_failure_promotes_only_when_survivors_are_gone() {
        let c = quit_with(1000, 1000);
        let started = c.begin(true, Instant::now());
        c.finish(
            &started.request_id,
            report(false, false, vec![55, 56], "预算耗尽"),
            vec![55, 56],
        );
        let still = c.finish_reverify(vec![55], "仍在等待：幸存 [55]".into());
        assert_eq!(still.state, "failed");
        assert!(!still.verified);
        assert_eq!(still.survivors, vec![55]);
        assert!(still.can_force);

        let clean = c.finish_reverify(vec![], "幸存进程已自行退出并完成核验".into());
        assert_eq!(clean.state, "verified");
        assert!(clean.verified);
        assert!(clean.survivors.is_empty());
        assert!(!clean.forced, "没有强制过，不能标记 forced");
        assert!(!clean.graceful, "超时后自行退出不算预算内 graceful");
        assert!(!clean.can_force);
        // 非 failed 状态下 reverify 是 no-op。
        let noop = c.finish_reverify(vec![1], "不应改变".into());
        assert_eq!(noop.state, "verified");
    }

    #[test]
    fn shell_initiated_quit_emits_prepare_first_and_save_failure_never_enters_closing() {
        // 壳发起（tray / close_behavior=quit / 未带 prepared 的 request_close）：
        // 必须先发 qio://quit-prepare 再 wait_prepare；ack/ready 只认同一个 request_id。
        let c = quit_with(1000, 1000);
        let started = c.begin(false, Instant::now());
        assert!(started.owner);
        assert!(
            started.emits_prepare(),
            "壳发起且前端未 prepared：必须在 wait_prepare 之前 emit qio://quit-prepare"
        );
        let dup = c.begin(false, Instant::now());
        assert!(
            !dup.owner && !dup.emits_prepare(),
            "重复 quit 不得重复发 prepare"
        );
        assert_eq!(dup.request_id, started.request_id);
        // 旧 request_id 不能 ack/ready 当前请求。
        assert!(!c.ack("stale-id", Instant::now()));
        assert!(!c.ready("stale-id", true, None).accepted);

        assert!(c.ack(&started.request_id, Instant::now()));
        let ready = c.ready(&started.request_id, false, Some("draft save failed"));
        assert!(ready.accepted && ready.aborted);
        match c.wait_prepare(&started.request_id) {
            PrepareOutcome::Aborted { detail } => assert_eq!(detail, "draft save failed"),
            other => panic!("前端保存失败必须中止退出：{other:?}"),
        }
        // 从未进入 closing：壳不会调用 POST /api/lifecycle/shutdown / 结束进程树。
        assert_eq!(c.state(), QuitState::Idle);
        assert_eq!(c.status().state, "idle");
        assert!(!c.status().verified);

        // prepared=true：owner 但跳过 prepare（不发、不等）。
        let c2 = quit_with(1000, 1000);
        let prepared = c2.begin(true, Instant::now());
        assert!(prepared.owner);
        assert!(!prepared.emits_prepare(), "prepared=true 不发 quit-prepare");
        assert!(prepared.skip_prepare);
        assert_eq!(prepared.state, "closing");

        // 失联：ack 超时前不得进入 closing；到点才按离线继续。
        let c3 = quit_with(40, 1000);
        let waiting = c3.begin(false, Instant::now());
        assert!(waiting.emits_prepare());
        let begin = Instant::now();
        let outcome = c3.wait_prepare(&waiting.request_id);
        assert_eq!(
            outcome,
            PrepareOutcome::Proceed {
                frontend_offline: true
            }
        );
        assert!(
            begin.elapsed() >= Duration::from_millis(35),
            "必须等满 ack 窗口才按失联继续"
        );
        assert_eq!(c3.state(), QuitState::Closing);
    }

    #[test]
    fn old_task_cannot_wait_on_or_advance_a_replacement_quit_request() {
        // 保存失败后前端立刻重试：新请求已经进入 preparing；旧任务哪怕晚醒也不能等待/推进新请求。
        let c = quit_with(1000, 1000);
        let first = c.begin(false, Instant::now());
        assert!(c.ack(&first.request_id, Instant::now()));
        assert!(c.ready(&first.request_id, false, Some("save failed")).aborted);
        let second = c.begin(false, Instant::now());
        assert!(second.owner);
        assert_ne!(second.request_id, first.request_id);
        assert_eq!(c.state(), QuitState::Preparing);

        match c.wait_prepare(&first.request_id) {
            PrepareOutcome::Aborted { detail } => {
                assert!(detail.contains("取代"), "旧任务必须识别已被取代：{detail}");
            }
            other => panic!("旧任务不得等待/推进新请求：{other:?}"),
        }
        assert_eq!(c.state(), QuitState::Preparing, "旧任务不能改变新请求状态");
        // 旧任务也不能用旧 request_id 的 finish 覆盖新请求。
        let stale = c.finish(
            &first.request_id,
            report(false, false, vec![9], "旧任务结论"),
            vec![9],
        );
        assert_eq!(stale.state, "preparing");
        assert!(!stale.verified);

        // 新请求仍可正常完成握手并进入 closing；旧任务若再报 finish 也不得覆盖。
        assert!(c.ack(&second.request_id, Instant::now()));
        assert!(c.ready(&second.request_id, true, None).accepted);
        assert_eq!(
            c.wait_prepare(&second.request_id),
            PrepareOutcome::Proceed {
                frontend_offline: false
            }
        );
        let stale_after = c.finish(
            &first.request_id,
            report(true, false, vec![], "旧任务的假干净报告"),
            vec![4242],
        );
        assert_eq!(stale_after.state, "closing", "旧 request_id 不能把新请求判成 verified");
        assert!(!stale_after.verified);
        let clean = c
            .finish_if_closing(
                &second.request_id,
                report(true, false, vec![], "新请求核验通过"),
                vec![4242],
            )
            .expect("新请求仍是 closing，应接受结论");
        assert_eq!(clean.state, "verified");
        assert!(clean.verified);
    }

    #[test]
    fn closing_publishes_tracked_pids_for_user_confirmed_force_but_not_while_preparing() {
        let c = quit_with(1000, 1000);
        let started = c.begin(false, Instant::now());
        // preparing 阶段发布无效（后端还没开始收尾，也不允许强制）。
        c.publish_tracked(&started.request_id, &[999]);
        assert!(c.tracked().is_empty(), "preparing 阶段不得提前登记/暴露强制名单");
        assert!(c.ack(&started.request_id, Instant::now()));
        assert!(c.ready(&started.request_id, true, None).accepted);
        c.publish_tracked(&started.request_id, &[100, 101]);
        assert_eq!(c.tracked(), vec![100, 101]);
        // 用户确认强制退出：即使还没到 15s 失败，也能拿到 root+child 名单并真实核验。
        let ForceStart::Owner { request_id, tracked } = c.begin_force() else {
            panic!("closing 阶段应允许用户确认后的强制退出");
        };
        assert_eq!(request_id, started.request_id);
        assert_eq!(tracked, vec![100, 101]);
        let status = c.finish_force(&request_id, vec![], "用户强制结束并核验".into(), true, tracked);
        assert_eq!(status.state, "verified");
        assert!(status.verified && status.forced);
        assert_eq!(status.backend_pid, Some(100), "名单首项（root pid）回填 backendPid");
    }
}
