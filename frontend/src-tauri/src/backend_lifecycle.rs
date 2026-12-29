//! 后端进程树的结束与**退出验证**（更新安装准备路径）。
//!
//! 为什么单独成模块并带单测：安装器写不进 `qio-backend.exe` 的根因就是残留进程
//! （PyInstaller onefile 的 launcher 被杀掉后，真正提供服务的 child 还活着）。
//! 「结束了」这件事必须是**验证过的结论**，不是一次 taskkill 的返回值 ——
//! 超时、权限错误、验证失败都不许报成功，否则更新会在安装那一步失败。
//!
//! 原则：
//! * 只按 **pid**（`taskkill /PID <pid> /T /F`），绝不按映像名批量杀（别的实例不能被误伤）；
//! * 结束前后都拿 pid 名单：先快照后代，再逐个验证它们真的没了；
//! * 验证窗口有硬上限，超时就如实报失败并带上幸存 pid。

use std::time::{Duration, Instant};

use qio_core::ownership::{kill_tree_by_pid_verbose, ProcessGuard};

/// 发出结束动作之后，等整棵树消失的上限。
pub const STOP_VERIFY_BUDGET: Duration = Duration::from_secs(5);
/// 轮询间隔。
const POLL_INTERVAL: Duration = Duration::from_millis(100);
/// 交互式退出 / 重置重启共用的后端收尾总预算（HTTP 收尾 + 等待进程树退出 + 最终核验）。
///
/// 旧实现把 HTTP 12s、等待 15s、强制核验 5s 串行叠加（最坏 32s+）；现在所有阶段共享
/// 同一份单调 deadline，各自只能从剩余预算里取。后端退出路由的等待上界是 8s，uvicorn
/// 优雅关闭上界 3s，加上响应后余量约 11.3s；15s 覆盖它并留出余量，同时把最坏等待钉死。
pub const QUIT_TOTAL_BUDGET: Duration = Duration::from_secs(15);
/// 等进程树退出时的存活检查间隔（句柄复用，不再每轮 OpenProcess）。
const EXIT_POLL_INTERVAL: Duration = Duration::from_millis(50);
/// 退出等待期间补抓新后代的最小间隔（onefile 的 child 可能晚出现）。
const DESCENDANT_REFRESH_INTERVAL: Duration = Duration::from_millis(250);

/// 一份共享的单调截止时间：退出各阶段只从中取剩余预算，不各自开新窗口。
#[derive(Debug, Clone, Copy)]
pub struct Deadline {
    at: Instant,
}

impl Deadline {
    /// 从现在起 `budget` 的截止时刻。
    pub fn after(budget: Duration) -> Self {
        Self {
            at: Instant::now() + budget,
        }
    }

    /// 测试用：显式指定截止时刻（不依赖调用时刻，便于断言剩余预算）。
    #[cfg(test)]
    pub fn at(at: Instant) -> Self {
        Self { at }
    }

    /// 距离截止还剩多少（已过点返回零）。
    pub fn remaining(&self) -> Duration {
        self.at.saturating_duration_since(Instant::now())
    }

    /// 是否已经到点（仅测试断言使用；生产用 `remaining().is_zero()`）。
    #[cfg(test)]
    pub fn expired(&self) -> bool {
        self.remaining().is_zero()
    }

    /// 在共享预算内再设上限：取「剩余预算」与 `cap` 的较小值。
    pub fn cap(&self, cap: Duration) -> Duration {
        self.remaining().min(cap)
    }
}

/// 退出码与实例记录清理的唯一决策（纯逻辑，有单测）。
///
/// * `verified && survivors.is_empty()`：已确认后端进程树停止（含用户确认后的强制退出），
///   退出码 0，允许清理本实例记录；
/// * 其它（未核验 / 仍有幸存）：退出码 1，**不清理**记录、**不报** verified。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ExitDecision {
    pub exit_code: i32,
    pub cleanup_records: bool,
    pub verified: bool,
}

pub fn decide_exit(verified: bool, survivors: &[u32]) -> ExitDecision {
    let clean = verified && survivors.is_empty();
    ExitDecision {
        exit_code: if clean { 0 } else { 1 },
        cleanup_records: clean,
        verified: clean,
    }
}

/// 交互式占用的退出结果（不含 UI 状态机字段；`QuitStatus` 在 close_request 里组装）。
#[derive(Debug, Clone, PartialEq, Eq, Default, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QuitReport {
    pub backend_pid: Option<u32>,
    /// 后端进程树在预算内自行退出（没有触发强制结束）
    pub graceful: bool,
    /// 是否动用了强制结束（仅重置专用路径或用户确认后的强制退出）
    pub forced: bool,
    /// pid 核验结论：树内进程是否全部确认消失（false 时 survivors 非空）
    pub verified: bool,
    pub survivors: Vec<u32>,
    pub detail: String,
}

impl QuitReport {
    /// 「本来就没有后端」：当作已核验，无需恢复。
    pub fn no_backend() -> Self {
        Self {
            backend_pid: None,
            graceful: true,
            forced: false,
            verified: true,
            survivors: Vec::new(),
            detail: "本实例没有在跑的后端，无需结束".to_string(),
        }
    }

    /// 退出码与记录清理决策：未核验/仍有幸存一律不清理、不报干净。
    /// 仅测试使用（生产由 `decide_exit(status.verified, &status.survivors)` 直接计算）。
    #[cfg(test)]
    pub fn exit_decision(&self) -> ExitDecision {
        decide_exit(self.verified, &self.survivors)
    }
}

/// 一次「结束后端」的真实结果。
///
/// 字段名按 camelCase 交给前端（`qio_prepare_for_update` 的返回值）。
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub struct StopReport {
    /// 本实例后端的 pid（本来就没有 → None）
    pub pid: Option<u32>,
    /// 调用时后端就已经不在（无需恢复）
    pub already_stopped: bool,
    /// 结束动作是否成功（`verified` 为真时恒为真）
    pub stopped: bool,
    /// 进程树是否**确认**退出（调用方只有拿到 true 才允许继续安装）
    pub verified: bool,
    /// 结束时在名单里、且已确认退出的 pid
    pub exited: Vec<u32>,
    /// 验证窗口结束时还活着的 pid（失败时才非空）
    pub survivors: Vec<u32>,
    /// 人话说明（进日志与前端错误信息）
    pub detail: String,
}

/// 结束失败时的结构化结果：调用方需要知道**还有谁活着**（恢复流程要再清一遍）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StopFailure {
    pub detail: String,
    pub survivors: Vec<u32>,
}

impl StopReport {
    /// 「本来就不在」：不是失败，也无需恢复。
    pub fn already_stopped(detail: impl Into<String>) -> Self {
        Self {
            pid: None,
            already_stopped: true,
            stopped: true,
            verified: true,
            exited: Vec::new(),
            survivors: Vec::new(),
            detail: detail.into(),
        }
    }
}

/// 进程是否还活着。
///
/// 用 `ProcessGuard`（句柄 + 退出码）而不是"OpenProcess 成不成功"：
/// 进程退出后进程对象还在时 OpenProcess 照样成功，那会把「已经死了」判成「还活着」。
pub fn process_alive(pid: u32) -> bool {
    ProcessGuard::open(pid).map(|guard| guard.is_alive()).unwrap_or(false)
}

/// 某个 pid 当前的全部后代（含孙代），按 BFS 展开。
///
/// 结束前先记名单：`taskkill /T` 会带走它们，但"有没有真的带走"只能靠这份名单验证。
#[cfg(windows)]
pub fn descendant_pids(pid: u32) -> Vec<u32> {
    descendants_of(&[pid])
}

#[cfg(not(windows))]
pub fn descendant_pids(_pid: u32) -> Vec<u32> {
    Vec::new()
}

/// 一次进程快照里的全部 (pid, 父 pid) 对。
#[cfg(windows)]
fn process_tree_pairs() -> Vec<(u32, u32)> {
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
    };

    let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if snapshot == INVALID_HANDLE_VALUE {
        log::warn!("[qio] 进程快照失败，无法列出后代 pid");
        return Vec::new();
    }
    let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
    let mut pairs: Vec<(u32, u32)> = Vec::new();
    let mut ok = unsafe { Process32FirstW(snapshot, &mut entry) };
    while ok != 0 {
        pairs.push((entry.th32ProcessID, entry.th32ParentProcessID));
        ok = unsafe { Process32NextW(snapshot, &mut entry) };
    }
    unsafe { CloseHandle(snapshot) };
    pairs
}

/// 一份快照里收集 `roots` 的全部后代（不含 roots 自身；多个 root 共享同一份快照）。
#[cfg(windows)]
fn descendants_of(roots: &[u32]) -> Vec<u32> {
    if roots.is_empty() {
        return Vec::new();
    }
    let pairs = process_tree_pairs();
    if pairs.is_empty() {
        return Vec::new();
    }
    let mut out: Vec<u32> = Vec::new();
    let mut frontier: Vec<u32> = roots.to_vec();
    while let Some(parent) = frontier.pop() {
        for (child, ppid) in &pairs {
            if *ppid == parent && !roots.contains(child) && !out.contains(child) {
                out.push(*child);
                frontier.push(*child);
            }
        }
    }
    out
}

#[cfg(not(windows))]
fn descendants_of(_roots: &[u32]) -> Vec<u32> {
    Vec::new()
}

/// 结束某个 pid 的整棵进程树，并**验证**它真的退出了。
///
/// * `Ok(report)`：`verified == true` —— 要么本来就不在（`already_stopped`），要么已确认退出；
/// * `Err(failure)`：结束动作失败或验证窗口内仍有幸存进程 —— 调用方**不得**继续安装。
pub fn stop_tree_by_pid(pid: u32, budget: Duration) -> Result<StopReport, StopFailure> {
    if !process_alive(pid) {
        return Ok(StopReport::already_stopped(format!(
            "后端 pid {pid} 已经不在，无需结束"
        )));
    }
    let descendants = descendant_pids(pid);
    let mut names: Vec<u32> = vec![pid];
    names.extend(descendants.iter().copied());
    log::info!(
        "[qio] 准备结束后端进程树：pid {pid}，树内 pid {names:?}（taskkill /PID {pid} /T /F）"
    );

    let (kill_ok, kill_note) = kill_tree_by_pid_verbose(pid);
    let deadline = Instant::now() + budget;
    loop {
        let survivors: Vec<u32> = names.iter().copied().filter(|pid| process_alive(*pid)).collect();
        if survivors.is_empty() {
            let exited: Vec<u32> = names.clone();
            let detail = format!(
                "已结束本实例后端进程树（pid {pid}，共 {} 个进程）；taskkill：{kill_note}",
                exited.len()
            );
            log::info!("[qio] {detail}");
            return Ok(StopReport {
                pid: Some(pid),
                already_stopped: false,
                stopped: true,
                verified: true,
                exited,
                survivors: Vec::new(),
                detail,
            });
        }
        if Instant::now() >= deadline {
            let detail = format!(
                "结束后端进程树失败：pid {pid} 的树里仍有进程存活 {survivors:?}；\
                 taskkill 成功={kill_ok}（{kill_note}）"
            );
            log::error!("[qio] {detail}");
            return Err(StopFailure { detail, survivors });
        }
        std::thread::sleep(POLL_INTERVAL);
    }
}

/// 用**已经核验过的句柄**结束整棵后端进程树（重置恢复路径）。
///
/// 与 [`stop_tree_by_pid`] 的区别：root 的身份在调用方已经核验（句柄在手），这里
/// 不再按 pid 重新定位 root，也不调用 taskkill；后代先取两轮快照、各自打开句柄并确认
/// 仍挂在树里，才允许结束 —— 避免「核验之后 PID 又被复用」误杀别的进程。
///
/// 返回**已确认退出**的 pid 列表；验证窗口内还有幸存进程时返回 Err（调用方必须停下来）。
pub fn stop_verified_tree(
    root: ProcessGuard,
    budget: Duration,
) -> Result<Vec<u32>, StopFailure> {
    let root_pid = root.pid();
    log::info!("[qio] 用已核验的句柄结束旧后端进程树：root pid {root_pid}");
    let root_created = root
        .created_filetime()
        .and_then(|value| value.parse::<u64>().ok());
    let mut children: Vec<ProcessGuard> = Vec::new();
    // 两轮快照：onefile 的 child 比 launcher 晚一点出现；句柄一旦拿到，pid 在结束之前
    // 就不会被系统复用（进程对象仍被引用）。
    for round in 0..2 {
        for pid in descendant_pids(root_pid) {
            if children.iter().any(|guard| guard.pid() == pid) {
                continue;
            }
            let Some(guard) = ProcessGuard::open(pid) else {
                continue;
            };
            if !guard.is_alive() {
                continue;
            }
            if let (Some(root_created), Some(child_created)) = (
                root_created,
                guard
                    .created_filetime()
                    .and_then(|value| value.parse::<u64>().ok()),
            ) {
                // 比 root 还老的进程不可能是它的后代：多半是快照与打开之间 pid 被复用了。
                if child_created < root_created {
                    log::warn!("[qio] 跳过比 root 更老的 pid {pid}（疑似 PID 复用）");
                    continue;
                }
            }
            children.push(guard);
        }
        if round == 0 {
            std::thread::sleep(POLL_INTERVAL);
        }
    }
    // 结束之前再确认一次它们仍挂在这棵树上：只有仍在树里的句柄才允许结束。
    let current: Vec<u32> = descendant_pids(root_pid);
    children.retain(|guard| current.contains(&guard.pid()));
    let mut tracked: Vec<u32> = vec![root_pid];
    tracked.extend(children.iter().map(ProcessGuard::pid));
    tracked.sort_unstable();
    tracked.dedup();
    log::info!("[qio] 已核验句柄的后端进程树：{tracked:?}");

    let mut notes: Vec<String> = Vec::new();
    for guard in &children {
        if guard.is_alive() {
            let (_ok, note) = guard.terminate();
            notes.push(format!("pid {}：{note}", guard.pid()));
        }
    }
    if root.is_alive() {
        let (_ok, note) = root.terminate();
        notes.push(format!("pid {root_pid}：{note}"));
    }
    let deadline = Instant::now() + budget;
    loop {
        let survivors: Vec<u32> = children
            .iter()
            .chain(std::iter::once(&root))
            .filter(|guard| guard.is_alive())
            .map(ProcessGuard::pid)
            .collect();
        if survivors.is_empty() {
            let detail = format!(
                "已用核验过的句柄结束旧后端进程树（root {root_pid}，共 {} 个进程）",
                tracked.len()
            );
            log::info!("[qio] {detail}");
            return Ok(tracked);
        }
        if Instant::now() >= deadline {
            let detail = format!(
                "用已核验句柄结束旧后端进程树失败：仍有进程存活 {survivors:?}；{}",
                notes.join("；")
            );
            log::error!("[qio] {detail}");
            return Err(StopFailure { detail, survivors });
        }
        std::thread::sleep(POLL_INTERVAL);
    }
}

/// 按 pid 结束一批进程（用于恢复流程：清掉上一次没杀掉的幸存进程）。
///
/// 仍然是**只按 pid**：这些 pid 来自我们自己的后代快照，不是按映像名找出来的。
pub fn stop_pids(pids: &[u32], budget: Duration) -> Vec<u32> {
    let deadline = Instant::now() + budget;
    let mut remaining: Vec<u32> = pids.iter().copied().filter(|pid| process_alive(*pid)).collect();
    for pid in &remaining {
        let (ok, note) = kill_tree_by_pid_verbose(*pid);
        log::warn!("[qio] 清理上次残留的后端进程 pid {pid}：taskkill 成功={ok}（{note}）");
    }
    while !remaining.is_empty() && Instant::now() < deadline {
        std::thread::sleep(POLL_INTERVAL);
        remaining.retain(|pid| process_alive(*pid));
    }
    remaining
}

/// 退出/核验期间跟踪的一棵进程树：pid 名单 + 一次性打开的进程句柄。
///
/// 句柄只开一次；之后存活判断走 `ProcessGuard::is_alive`（GetExitCodeProcess），
/// 不再每轮按 pid 重新 OpenProcess；句柄在手同时防止已记录的 pid 被系统复用。
struct TrackedTree {
    pids: Vec<u32>,
    handles: Vec<(u32, ProcessGuard)>,
    last_refresh: Option<Instant>,
}

impl TrackedTree {
    fn from_pids<I: IntoIterator<Item = u32>>(pids: I) -> Self {
        let mut tree = Self {
            pids: Vec::new(),
            handles: Vec::new(),
            last_refresh: None,
        };
        for pid in pids {
            tree.add(pid);
        }
        tree
    }

    fn capture(root: u32) -> Self {
        let mut tree = Self::from_pids([root]);
        tree.refresh_descendants();
        tree
    }

    fn add(&mut self, pid: u32) {
        if self.pids.contains(&pid) {
            if !self.handles.iter().any(|(known, _)| *known == pid) {
                if let Some(guard) = ProcessGuard::open(pid) {
                    self.handles.push((pid, guard));
                }
            }
            return;
        }
        self.pids.push(pid);
        if let Some(guard) = ProcessGuard::open(pid) {
            self.handles.push((pid, guard));
        }
    }

    fn alive(&self, pid: u32) -> bool {
        match self.handles.iter().find(|(known, _)| *known == pid) {
            Some((_, guard)) => guard.is_alive(),
            // 没拿到句柄（打开失败/权限）：退回按 pid 检查，宁可多查一次也不漏报存活。
            None => process_alive(pid),
        }
    }

    fn alive_pids(&self) -> Vec<u32> {
        self.pids
            .iter()
            .copied()
            .filter(|pid| self.alive(*pid))
            .collect()
    }

    fn all_pids(&self) -> Vec<u32> {
        self.pids.clone()
    }

    /// 从当前仍存活/已记录且未退出的 pid 出发补抓新出现的后代（共享一次进程快照）。
    fn refresh_descendants(&mut self) {
        let roots = self.alive_pids();
        if roots.is_empty() {
            self.last_refresh = Some(Instant::now());
            return;
        }
        for pid in descendants_of(&roots) {
            self.add(pid);
        }
        self.last_refresh = Some(Instant::now());
    }

    fn maybe_refresh_descendants(&mut self) {
        let due = self
            .last_refresh
            .map(|at| at.elapsed() >= DESCENDANT_REFRESH_INTERVAL)
            .unwrap_or(true);
        if due {
            self.refresh_descendants();
        }
    }
}

/// 在共享 deadline 内等进程树退出；期间节流补抓晚出现的后代。
fn wait_for_tree_exit(tree: &mut TrackedTree, deadline: Deadline) -> Vec<u32> {
    loop {
        let survivors = tree.alive_pids();
        if survivors.is_empty() {
            return survivors;
        }
        let remaining = deadline.remaining();
        if remaining.is_zero() {
            return survivors;
        }
        tree.maybe_refresh_descendants();
        std::thread::sleep(EXIT_POLL_INTERVAL.min(remaining));
    }
}

/// 后端收尾 + 进程树核验：HTTP 收尾与等待/核验共享同一份单调 deadline。
///
/// * `allow_force == false`（交互式退出）：预算耗尽后**不**自动强杀，返回 `verified=false`
///   与幸存名单，由壳进入 failed 状态等用户选择「继续等待」或「确认强制退出」；
/// * `allow_force == true`（重置重启专用路径，保留既有自动 force 语义）：预算耗尽后按同一份
///   pid 名单强制结束，并用一次 `STOP_VERIFY_BUDGET` 核验；仍有幸存如实报失败。
///
/// `post_shutdown` 由壳提供（发送 `POST /api/lifecycle/shutdown`），必须使用传入的 deadline；
/// 返回 `(report, tracked_pids)`：tracked 是核验过的完整名单（供 failed 后的重新核验/强制）。
pub fn finish_backend_tree(
    pid: u32,
    total_budget: Duration,
    allow_force: bool,
    on_tracked: impl FnOnce(&[u32]),
    post_shutdown: impl FnOnce(Deadline),
) -> (QuitReport, Vec<u32>) {
    let deadline = Deadline::after(total_budget);
    // 名单必须在 root 退出前抓：onefile 的 child 会在 root 退出后被 reparent，之后反查不到。
    let mut tree = TrackedTree::capture(pid);
    // 在等待/强制之前把初始名单交给调用方（closing 阶段用户确认强制退出时要用它核验，
    // 不能等 15s 预算耗尽才回填；否则 root 已退出而 child 仍活着时会被漏掉）。
    on_tracked(&tree.all_pids());
    post_shutdown(deadline);

    let survivors = wait_for_tree_exit(&mut tree, deadline);
    if survivors.is_empty() {
        let tracked = tree.all_pids();
        let detail = format!(
            "后端进程树已在预算内自行退出（pid {pid}，树内 {} 个进程，预算 {total_budget:?}）",
            tracked.len()
        );
        log::info!("[qio] {detail}");
        return (
            QuitReport {
                backend_pid: Some(pid),
                graceful: true,
                forced: false,
                verified: true,
                survivors: Vec::new(),
                detail,
            },
            tracked,
        );
    }

    if !allow_force {
        let tracked = tree.all_pids();
        let detail = format!(
            "后端进程树在 {total_budget:?} 内没有全部退出（pid {pid}，幸存 {survivors:?}）；\
             交互式退出不自动强杀，等待用户选择继续等待或确认强制退出"
        );
        log::error!("[qio] {detail}");
        return (
            QuitReport {
                backend_pid: Some(pid),
                graceful: false,
                forced: false,
                verified: false,
                survivors,
                detail,
            },
            tracked,
        );
    }

    // 专用自动 force 路径（重置重启）：补抓后代后按名单只按 pid 结束，核验用一次固定预算。
    tree.refresh_descendants();
    let alive = tree.alive_pids();
    log::warn!(
        "[qio] 后端在 {total_budget:?} 内没有自行退出：按 pid 名单强制结束（{alive:?}；taskkill /PID <pid> /T /F，绝不按进程名）"
    );
    let _ = stop_pids(&alive, STOP_VERIFY_BUDGET);
    let survivors = tree.alive_pids();
    let tracked = tree.all_pids();
    let verified = survivors.is_empty();
    let detail = if verified {
        format!(
            "后端进程树已强制结束并核验 pid 消失（pid {pid}，树内 {} 个进程，强制=true）",
            tracked.len()
        )
    } else {
        format!(
            "后端进程树强制结束后仍有进程存活 {survivors:?}（pid {pid}）；未确认退出，不清理实例记录"
        )
    };
    if verified {
        log::info!("[qio] {detail}");
    } else {
        log::error!("[qio] {detail}");
    }
    (
        QuitReport {
            backend_pid: Some(pid),
            graceful: false,
            forced: true,
            verified,
            survivors,
            detail,
        },
        tracked,
    )
}

/// 用户确认后的强制收尾：只按 pid 名单（含补抓的后代）结束并核验，返回幸存 pid。
///
/// 只用于交互退出的 failed 状态；预算使用一次 `STOP_VERIFY_BUDGET`，不与之前共享预算叠加。
/// 仍有幸存时如实返回非空名单（调用方不得清理记录/报 verified）。
pub fn force_stop_tracked(tracked: &[u32], budget: Duration) -> Vec<u32> {
    let mut tree = TrackedTree::from_pids(tracked.iter().copied());
    tree.refresh_descendants();
    let alive = tree.alive_pids();
    if alive.is_empty() {
        return Vec::new();
    }
    log::warn!(
        "[qio] 用户已确认强制退出：按 pid 名单结束本实例后端进程树（只按 pid，不按映像名）：{alive:?}"
    );
    let left = stop_pids(&alive, budget);
    let survivors = tree.alive_pids();
    log::info!("[qio] 强制退出收尾完成：幸存 {survivors:?}（stop_pids 返回 {left:?}）");
    survivors
}

/// failed 后「继续等待/重新核验」：只对已记录的 pid 名单（含补抓的后代）做有界等待，
/// 不重发关闭请求、不启动新的关闭任务；返回仍存活的 pid。
pub fn wait_tracked_exit(tracked: &[u32], budget: Duration) -> Vec<u32> {
    let deadline = Deadline::after(budget);
    let mut tree = TrackedTree::from_pids(tracked.iter().copied());
    tree.refresh_descendants();
    wait_for_tree_exit(&mut tree, deadline)
}

/// 抓当前本实例后端进程树名单（root + 后代；已打开句柄防 PID 复用）。
/// 用于 failed 期间用户确认强制退出、或退出闸门冲突时补齐待核验名单。
pub fn capture_tree_pids(root: u32) -> Vec<u32> {
    TrackedTree::capture(root).all_pids()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::{Command, Stdio};

    /// 起一棵真的有两层进程的树：cmd → ping（模拟 onefile 的 launcher → child）。
    ///
    /// 只用一个长时间运行的子进程：早期版本写的是「先跑 2 秒的短 ping，再跑长的」，
    /// 快照可能正好抓到那个已经退出的短进程，于是并行跑测试时结果不稳定（踩过）。
    fn spawn_tree(seconds: u32) -> std::process::Child {
        let script = format!("ping -n {seconds} 127.0.0.1");
        Command::new("cmd")
            .args(["/c", script.as_str()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("拉起测试子进程失败")
    }

    #[test]
    fn stops_the_whole_tree_and_verifies_every_pid_is_gone() {
        let mut tree = spawn_tree(30);
        let root = tree.id();
        // 等后代出现（cmd 先等一秒再起 ping）
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut descendants = descendant_pids(root);
        while descendants.is_empty() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(200));
            descendants = descendant_pids(root);
        }
        assert!(!descendants.is_empty(), "测试树没有后代，无法验证整棵树");

        let report = stop_tree_by_pid(root, Duration::from_secs(10)).expect("结束整棵树应成功");
        assert!(report.verified, "必须报告「已确认退出」");
        assert!(report.stopped);
        assert!(!report.already_stopped);
        assert!(report.survivors.is_empty());
        assert!(!process_alive(root), "根进程还活着");
        for pid in descendants {
            assert!(!process_alive(pid), "后代 pid {pid} 还活着（安装器会被它挡住）");
        }
        let _ = tree.wait();
    }

    #[test]
    fn an_unknown_pid_is_reported_as_already_stopped_not_as_failure() {
        // 后端已经退出（或本来就没起来）时不该让更新失败：如实报"本来就不在"。
        let report = stop_tree_by_pid(0xFFFF_FFF0, Duration::from_secs(2))
            .expect("不存在的 pid 不该报失败");
        assert!(report.already_stopped);
        assert!(report.verified);
        assert_eq!(report.pid, None);
    }

    #[test]
    fn stop_verified_tree_ends_the_tree_through_the_verified_handle() {
        // 重置恢复路径：root 的身份已经核验并拿着句柄，这里不再按 pid 重新定位。
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut descendants = descendant_pids(root);
        while descendants.is_empty() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(200));
            descendants = descendant_pids(root);
        }
        assert!(!descendants.is_empty(), "测试树没有后代，无法验证整棵树");

        let guard = ProcessGuard::open(root).expect("打开 root 句柄失败");
        assert!(guard.is_alive(), "root 应当在跑");
        let exited = stop_verified_tree(guard, Duration::from_secs(10)).expect("结束整棵树应成功");
        assert!(exited.contains(&root), "root 应当出现在已退出名单里：{exited:?}");
        assert!(!process_alive(root), "root 还活着");
        for pid in descendants {
            assert!(!process_alive(pid), "后代 pid {pid} 还活着");
        }
        let _ = tree.wait();
    }

    #[test]
    fn stop_verified_tree_does_not_touch_a_process_whose_identity_was_not_verified() {
        // 反证：只核验身份、对不上时不结束 —— 用另一个活进程当「记录」，pid 相同
        // 但创建时间不同（典型的 PID 复用）。这里直接验证「不结束」这个事实。
        let mut unrelated = spawn_tree(30);
        let pid = unrelated.id();
        let created = ProcessGuard::open(pid)
            .and_then(|guard| guard.created_filetime())
            .expect("读不到创建时间");
        let bogus_created = if created == "1" { "2" } else { "1" };
        match qio_core::ownership::probe_recorded_process(
            pid,
            bogus_created,
            &qio_core::ownership::process_image_path(pid).unwrap_or_default(),
        ) {
            qio_core::ownership::RecordedProcessProbe::Recycled { .. } => {}
            _ => panic!("创建时间不同必须判成 PID 复用"),
        }
        assert!(process_alive(pid), "身份不符时绝不能结束任何进程");
        let _ = qio_core::ownership::kill_tree_by_pid(pid);
        let _ = unrelated.wait();
    }

    #[test]
    fn stop_pids_clears_residual_descendants_left_by_an_earlier_partial_kill() {
        // 恢复流程用得到：上一次只杀掉了根（或只杀掉了一部分）时，幸存的后代还在占着
        // qio-backend.exe。按 pid 名单再清一遍必须能把它们清干净。
        // 「幸存 → Err」那条路径需要构造一个**杀不掉**的进程（要提权/别的会话），
        // 本机无法构造，见汇报里的 NOT RUN。
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let deadline = Instant::now() + Duration::from_secs(10);
        let mut descendants = descendant_pids(root);
        while descendants.is_empty() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(200));
            descendants = descendant_pids(root);
        }
        assert!(!descendants.is_empty(), "测试树没有后代，无法构造残留场景");

        // 只结束根进程（不带 /T）：后代留下来 —— 正是安装器报 Can't write 的场景
        assert!(qio_core::ownership::kill_pid(root), "结束根进程失败");
        let _ = tree.wait();
        assert!(
            descendants.iter().any(|pid| process_alive(*pid)),
            "残留进程没有构造出来"
        );

        let left = stop_pids(&descendants, Duration::from_secs(10));
        assert!(left.is_empty(), "残留进程没被清掉：{left:?}");
    }

    fn wait_for_descendants(root: u32) -> Vec<u32> {
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            let descendants = descendant_pids(root);
            if !descendants.is_empty() || Instant::now() >= deadline {
                return descendants;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    #[test]
    fn deadline_remaining_is_shared_and_never_negative() {
        let deadline = Deadline::after(Duration::from_secs(1));
        let first = deadline.remaining();
        assert!(
            first <= Duration::from_secs(1) && first > Duration::from_millis(500),
            "剩余预算应约为 1s：{first:?}"
        );
        assert_eq!(
            deadline.cap(Duration::from_millis(30)),
            Duration::from_millis(30),
            "cap 取剩余预算与自身上限的较小值"
        );
        assert!(deadline.cap(Duration::from_secs(5)) <= first);
        std::thread::sleep(Duration::from_millis(60));
        let second = deadline.remaining();
        assert!(second < first, "剩余预算必须随真实时间递减");

        let expired = Deadline::at(Instant::now() - Duration::from_millis(1));
        assert_eq!(expired.remaining(), Duration::ZERO);
        assert!(expired.expired());
        assert_eq!(expired.cap(Duration::from_secs(5)), Duration::ZERO);
    }

    #[test]
    fn exit_decision_only_cleans_when_verified_and_no_survivors() {
        let clean = decide_exit(true, &[]);
        assert_eq!(clean.exit_code, 0);
        assert!(clean.cleanup_records);
        assert!(clean.verified);

        // 未核验 / 强制后仍有幸存：如实失败（退出码 1）、保留实例记录、不报 verified。
        let dirty = decide_exit(false, &[4321]);
        assert_eq!(dirty.exit_code, 1);
        assert!(!dirty.cleanup_records);
        assert!(!dirty.verified);

        // 即便调用方误报 verified=true，只要 survivors 非空也不允许清理/报干净。
        let inconsistent = decide_exit(true, &[4321]);
        assert_eq!(inconsistent.exit_code, 1);
        assert!(!inconsistent.cleanup_records);
        assert!(!inconsistent.verified);

        // 用户确认后强制结束且核验通过 = 干净退出（退出码 0、可清理）。
        let forced_clean = decide_exit(true, &[]);
        assert_eq!(forced_clean.exit_code, 0);
        assert!(forced_clean.cleanup_records);

        let no_backend = QuitReport::no_backend();
        assert!(no_backend.verified);
        assert_eq!(no_backend.exit_decision().exit_code, 0);
        assert!(no_backend.exit_decision().cleanup_records);

        let failed = QuitReport {
            verified: false,
            survivors: vec![9],
            ..QuitReport::default()
        };
        assert_eq!(failed.exit_decision().exit_code, 1);
        assert!(!failed.exit_decision().cleanup_records);
    }

    #[test]
    fn interactive_budget_exhaustion_fails_without_force_killing() {
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");

        // 模拟 HTTP 收尾阶段把共享预算耗尽：后续等待必须只看同一 deadline 的剩余
        // （旧实现是 HTTP 12s + 等待 15s 串行叠加；这里总耗时只应约等于一次预算）。
        let started = Instant::now();
        let mut published: Vec<u32> = Vec::new();
        let (report, tracked) =
            finish_backend_tree(root, Duration::from_millis(250), false, |tracked| {
                published = tracked.to_vec();
            }, |deadline| {
                std::thread::sleep(Duration::from_millis(400));
                assert!(deadline.expired(), "共享 deadline 应已被 HTTP 阶段耗尽");
            });
        assert!(
            published.contains(&root),
            "等待前必须发布待核验名单（含 root）：{published:?}"
        );
        assert!(
            published.iter().any(|pid| descendants.contains(pid)),
            "等待前发布的名单应含后代：{published:?}"
        );
        let elapsed = started.elapsed();
        assert!(elapsed >= Duration::from_millis(400), "不应早于 HTTP 阶段结束：{elapsed:?}");
        assert!(
            elapsed < Duration::from_millis(560),
            "HTTP 与等待必须共享预算，不能串行叠加：{elapsed:?}"
        );
        assert!(!report.verified, "预算耗尽必须如实报未核验");
        assert!(!report.forced, "交互式退出预算耗尽不得自动强杀");
        assert!(!report.graceful);
        assert!(
            report.survivors.contains(&root),
            "root 应列为幸存：{:?}",
            report.survivors
        );
        assert!(tracked.contains(&root));
        assert!(tracked.iter().any(|pid| descendants.contains(pid)));
        assert!(
            process_alive(root),
            "交互式预算耗尽后 root 必须仍活着（没有静默强杀）"
        );

        let decision = report.exit_decision();
        assert_eq!(decision.exit_code, 1);
        assert!(!decision.cleanup_records, "未核验不得清理实例记录");
        assert!(!decision.verified);

        // 「继续等待/重新核验」：进程还活着时必须如实返回非空幸存名单（不虚报干净）。
        let still_alive = wait_tracked_exit(&tracked, Duration::from_millis(120));
        assert!(
            still_alive.contains(&root),
            "继续等待后仍有进程存活应如实返回：{still_alive:?}"
        );
        let captured = capture_tree_pids(root);
        assert!(captured.contains(&root), "强制前的名单抓取应包含 root：{captured:?}");

        // 用户确认后的强制收尾：只按 pid 名单；核验通过才是 verified/可清理。
        let survivors = force_stop_tracked(&tracked, Duration::from_secs(10));
        assert!(survivors.is_empty(), "强制收尾后仍有幸存：{survivors:?}");
        assert!(!process_alive(root));
        for pid in descendants {
            assert!(!process_alive(pid), "后代 pid {pid} 还活着");
        }
        let _ = tree.wait();
        let clean = decide_exit(true, &survivors);
        assert_eq!(clean.exit_code, 0);
        assert!(clean.cleanup_records);
    }

    #[test]
    fn reset_style_force_path_kills_and_verifies_within_its_own_budget() {
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");

        let (report, tracked) =
            finish_backend_tree(root, Duration::from_millis(250), true, |_| {}, |_| {});
        assert!(report.forced, "专用路径预算耗尽后自动 force，并如实标记 forced");
        assert!(report.verified, "强制结束后核验通过：{report:?}");
        assert!(report.survivors.is_empty());
        assert!(tracked.len() >= 2, "tracked 应含 root 与后代：{tracked:?}");
        assert!(!process_alive(root));
        for pid in descendants {
            assert!(!process_alive(pid), "后代 pid {pid} 还活着");
        }
        let decision = report.exit_decision();
        assert_eq!(decision.exit_code, 0);
        assert!(decision.cleanup_records);
        let _ = tree.wait();

        // 空名单强制收尾是安全 no-op（不猜、不按映像名杀）。
        assert!(force_stop_tracked(&[], Duration::from_millis(50)).is_empty());
    }
}
