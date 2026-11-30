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

use std::sync::Mutex;
use std::time::{Duration, Instant};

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

#[cfg(test)]
mod tests {
    use super::*;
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
}
