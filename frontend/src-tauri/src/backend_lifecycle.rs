//! 后端进程树的结束与**退出验证**（更新安装准备路径）。
//!
//! 为什么单独成模块并带单测：安装器写不进 `qio-backend.exe` 的根因就是残留进程
//! （PyInstaller onefile 的 launcher 被杀掉后，真正提供服务的 child 还活着）。
//! 「结束了」这件事必须是**验证过的结论**，不是一次 taskkill 的返回值 ——
//! 超时、权限错误、验证失败都不许报成功，否则更新会在安装那一步失败。
//!
//! 原则：
//! * 更新安装/恢复等兼容路径只按 **pid**（`taskkill /PID <pid> /T /F`），绝不按映像名批量杀；
//! * **交互式退出/强制退出/继续等待**不再按历史 PID 重建进程对象或调用 taskkill：
//!   `capture_tracked_tree` 只打开一次原始句柄并核验身份，之后的等待/强制/重复强制都复用
//!   同一份 `SharedTrackedTree`；后代补抓必须通过父链 + 创建时间窗口 + 打开后存活核验，
//!   无法确认身份的一律不终止、如实按未核验幸存处理（见 `TrackedTree`）；
//! * 结束前后都拿 pid 名单：先快照后代，再逐个验证它们真的没了；
//! * 验证窗口有硬上限，超时就如实报失败并带上幸存 pid。

use std::collections::HashSet;
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use qio_core::ownership::{
    kill_tree_by_pid_verbose, probe_process_presence, ProcessGuard, ProcessPresence,
};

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
///
/// 注意：这是**按 pid 重新打开**的查询，只供更新/恢复等其它路径与测试使用；
/// 退出流程的共享树存活判断必须走节点里已持有的 `ProcessGuard::is_alive`，不得回退到这里。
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

/// 一次进程快照：全部 (pid, 父 pid) 对。
struct ProcessSnapshot {
    pairs: Vec<(u32, u32)>,
}

#[cfg(windows)]
fn process_tree_snapshot() -> ProcessSnapshot {
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::System::Diagnostics::ToolHelp::{
        CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
    };

    let snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if snapshot == INVALID_HANDLE_VALUE {
        log::warn!("[qio] 进程快照失败，无法列出后代 pid");
        return ProcessSnapshot {
            pairs: Vec::new(),
        };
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
    ProcessSnapshot { pairs }
}

#[cfg(not(windows))]
fn process_tree_snapshot() -> ProcessSnapshot {
    ProcessSnapshot {
        pairs: Vec::new(),
    }
}

/// 一次进程快照里的全部 (pid, 父 pid) 对。
#[cfg(windows)]
fn process_tree_pairs() -> Vec<(u32, u32)> {
    process_tree_snapshot().pairs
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

/// 按 pid 结束一批进程（仅用于恢复流程：清掉上一次没杀掉的幸存进程）。
///
/// 仍然是**只按 pid**：这些 pid 来自我们自己的后代快照，不是按映像名找出来的。
///
/// **不得用于交互式退出/强制退出/继续等待/自动 force 路径**：这些路径必须使用
/// `SharedTrackedTree` 里已核验的原始句柄，不能按历史 PID 重新 taskkill（ PID 可能已被复用）。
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

/// 已通过句柄核验身份的一个受跟踪进程。
///
/// `guard` 是打开一次的原始进程句柄（`Arc` 让节点可跨线程共享/克隆引用而不重开）；
/// `created_filetime` 与 `exe` 是打开句柄后读到的身份，用于给后代做归属核验与日志。
struct TrackedNode {
    pid: u32,
    guard: Arc<ProcessGuard>,
    /// 打开句柄后读到的创建时间（FILETIME 十进制转 u64）。
    created_filetime: u64,
    /// 打开句柄后读到的映像路径（身份留档/诊断；读不到时为 None）。
    #[allow(dead_code)]
    exe: Option<String>,
    parent_pid: Option<u32>,
    /// 只记录第一次句柄终止尝试（成功与否、说明）：重复强制不重复 TerminateProcess。
    termination: Option<(bool, String)>,
}

/// 疑似存活但无法打开句柄/无法确认身份的 pid：绝不终止，但如实计入幸存/未核验。
struct UnverifiedProcess {
    pid: u32,
    parent_pid: Option<u32>,
    reason: String,
    /// 已打开但无法确认身份的句柄（只用于判存活，绝不 terminate）；打不开时为 None。
    guard: Option<Arc<ProcessGuard>>,
}

/// 退出/核验期间共享跟踪的一棵本实例进程树。
///
/// 句柄只打开一次并保存在节点里；之后正常等待、异常等待、继续等待、强制退出、重复强制
/// 全部复用同一份 `Arc<ProcessGuard>`，**不再按历史 PID 重新 OpenProcess/taskkill**。
/// 句柄在手同时保证已记录的 PID 不会被系统复用：即使进程已退出，PID 仍属于这个进程对象，
/// 直到整棵树被释放。
pub struct TrackedTree {
    root_pid: Option<u32>,
    nodes: Vec<TrackedNode>,
    unverified: Vec<UnverifiedProcess>,
    last_refresh: Option<Instant>,
}

/// 共享所有权类型：closing/failed/continue_wait/force 都持有同一个共享树（同一批句柄）。
pub type SharedTrackedTree = Arc<Mutex<TrackedTree>>;

/// 加锁共享树；即使某次持锁 panic 也继续用里面的事实（退出状态不能因一次 panic 丢失）。
fn lock_tree(shared: &SharedTrackedTree) -> MutexGuard<'_, TrackedTree> {
    shared
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// 快照里的候选子进程是否可能属于已核验的父/根（纯身份校验，便于单测）：
///
/// * 不能早于父或根：排除父 PID 被复用前留下的陈旧子进程；
/// * 打开句柄之后，还会用一份**新的快照**确认它的父链仍指向该父进程（`snapshot_confirms_parent`），
///   这能抓住「旧子进程退出后 PID 被无关进程复用」的情况（新进程的实际 ppid 不会是我们的父进程）。
///
/// 真实归属还要同时满足「快照父链能追溯到已跟踪节点」且「打开句柄后仍存活」，
/// 并由打开的句柄固定身份——缺一不可，无法确认的一律不加入、不终止。
fn is_plausible_descendant(
    parent_created: u64,
    root_created: u64,
    child_created: u64,
) -> bool {
    child_created >= parent_created && child_created >= root_created
}

/// 候选后代身份核验结论（纯逻辑）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum DescendantVerdict {
    /// 父链 + 创建时间窗口 + 句柄全部核验通过，可加入跟踪。
    Verified,
    /// 身份对不上（创建时间早于父/根、陈旧快照、别的树）：不加入、不终止。
    Mismatch,
    /// 读不到创建时间等，无法确认身份：不加入、不终止；若仍存活如实记未核验幸存。
    Unverifiable,
}

fn judge_descendant_identity(
    parent_created: u64,
    root_created: u64,
    child_created: Option<u64>,
) -> DescendantVerdict {
    match child_created {
        Some(child_created) if is_plausible_descendant(parent_created, root_created, child_created) => {
            DescendantVerdict::Verified
        }
        Some(_) => DescendantVerdict::Mismatch,
        None => DescendantVerdict::Unverifiable,
    }
}

/// 快照中 ppid 指向 `parent` 的直接子进程 pid（只表达父子链，身份还需逐个打开句柄核验）。
fn snapshot_children_of(pairs: &[(u32, u32)], parent: u32) -> Vec<u32> {
    pairs
        .iter()
        .filter(|(_, ppid)| *ppid == parent)
        .map(|(pid, _)| *pid)
        .collect()
}

/// 打开候选句柄后，用**新的快照**确认它此刻的父链仍指向已核验的父进程：
/// 若 pid 在快照里但 ppid 不同，说明它已被无关进程复用，不得加入/终止。
fn snapshot_confirms_parent(pairs: &[(u32, u32)], pid: u32, parent_pid: u32) -> bool {
    pairs
        .iter()
        .any(|(child, ppid)| *child == pid && *ppid == parent_pid)
}

/// 已打开句柄、等待新快照确认父链的候选后代。
struct PendingCandidate {
    pid: u32,
    parent_pid: u32,
    guard: ProcessGuard,
    created_filetime: u64,
    exe: Option<String>,
}

impl TrackedTree {
    fn empty() -> Self {
        Self {
            root_pid: None,
            nodes: Vec::new(),
            unverified: Vec::new(),
            last_refresh: None,
        }
    }

    fn root_created(&self) -> Option<u64> {
        self.nodes
            .iter()
            .find(|node| node.parent_pid.is_none())
            .map(|node| node.created_filetime)
    }

    /// 打开 root 的原始句柄并记录身份。打不开/读不到身份时保守处理：
    /// 若它可能还活着，记入未核验幸存；绝不在后续按 PID 重新打开或 taskkill。
    fn capture_root(&mut self, root: u32) {
        match ProcessGuard::open(root) {
            None => match probe_process_presence(root) {
                ProcessPresence::Missing => {
                    log::info!("[qio] 后端 root pid {root} 已经不在");
                }
                ProcessPresence::Present => {
                    self.record_unverified(
                        root,
                        None,
                        "无法打开 root 进程句柄（可能无权限），不能确认身份",
                        None,
                    );
                }
                ProcessPresence::Unreadable(reason) => {
                    self.record_unverified(
                        root,
                        None,
                        &format!("无法打开 root 进程句柄（{reason}），不能确认身份"),
                        None,
                    );
                }
            },
            Some(guard) => self.adopt_root_guard(root, Arc::new(guard)),
        }
    }

    /// 采用一份**已经打开**的 root 原始句柄（launch 时捕获或 capture_root 刚打开）：
    /// 直接读取该句柄的身份，不再按 PID 重新 OpenProcess。拿不到创建时间时按未核验处理。
    fn adopt_root_guard(&mut self, root: u32, guard: Arc<ProcessGuard>) {
        let created = guard
            .created_filetime()
            .and_then(|raw| raw.trim().parse::<u64>().ok());
        let alive = guard.is_alive();
        match created {
            Some(created_filetime) => {
                let exe = guard.exe();
                self.nodes.push(TrackedNode {
                    pid: root,
                    guard,
                    created_filetime,
                    exe,
                    parent_pid: None,
                    termination: None,
                });
                if !alive {
                    log::info!(
                        "[qio] 后端 root pid {root} 已退出（已持有原始句柄，PID 不复用；按已知身份核验）"
                    );
                }
            }
            None => {
                if alive {
                    self.record_unverified(
                        root,
                        None,
                        "已持有的 root 句柄读不到创建时间，无法确认身份",
                        Some(guard),
                    );
                } else {
                    log::warn!(
                        "[qio] 后端 root pid {root} 已退出且读不到身份；按已退出处理（不按 PID 重新打开）"
                    );
                }
            }
        }
    }

    fn record_unverified(
        &mut self,
        pid: u32,
        parent_pid: Option<u32>,
        reason: &str,
        guard: Option<Arc<ProcessGuard>>,
    ) {
        if let Some(existing) = self.unverified.iter_mut().find(|entry| entry.pid == pid) {
            if existing.parent_pid.is_none() {
                existing.parent_pid = parent_pid;
            }
            if existing.guard.is_none() {
                existing.guard = guard;
            }
            log::warn!("[qio] pid {pid} 仍未通过身份核验，不终止：{reason}");
            return;
        }
        log::warn!(
            "[qio] pid {pid} 无法确认身份（{reason}）：不调用 taskkill/terminate，按未核验幸存处理"
        );
        self.unverified.push(UnverifiedProcess {
            pid,
            parent_pid,
            reason: reason.to_string(),
            guard,
        });
    }

    /// 补抓当前快照里新出现的后代，并逐个核验归属。
    ///
    /// 归属核验（缺一不可）：
    /// 1. 快照父子链从某个已跟踪的已核验节点（root 或已加入的后代）展开；
    /// 2. 打开候选句柄后它仍存活；
    /// 3. 创建时间不早于父/根（拒绝父 PID 复用前留下的陈旧子进程），且打开句柄后用一份
    ///    **新的快照**确认它的 ppid 仍指向该父进程（拒绝打开前 PID 被无关进程复用）；
    /// 4. 打不开/读不到身份的一律不加入、不终止；若可能存活如实记入未核验幸存。
    ///
    /// 父节点已退出但仍持有句柄时也允许展开：句柄让 PID 无法被复用，子进程创建时间又落在
    /// [父创建, 快照时刻] 内，只可能是该父进程的后代——这覆盖 launcher 提前退出、child 残留
    /// 的窗口，同时不会把无关进程收进来。
    fn refresh_descendants(&mut self) {
        let snapshot = process_tree_snapshot();
        let Some(root_created) = self.root_created() else {
            // 没有已核验的 root 身份就无法证明归属：宁可只保留已有句柄，不猜。
            self.last_refresh = Some(Instant::now());
            return;
        };
        if snapshot.pairs.is_empty() {
            self.last_refresh = Some(Instant::now());
            return;
        }
        let mut frontier: Vec<(u32, u64)> = self
            .nodes
            .iter()
            .map(|node| (node.pid, node.created_filetime))
            .collect();
        let mut seen: HashSet<u32> = HashSet::new();
        seen.extend(self.nodes.iter().map(|node| node.pid));
        seen.extend(self.unverified.iter().map(|entry| entry.pid));
        if let Some(root) = self.root_pid {
            seen.insert(root);
        }

        loop {
            let mut batch: Vec<(u32, u32, u64)> = Vec::new();
            for (parent_pid, parent_created) in &frontier {
                for child in snapshot_children_of(&snapshot.pairs, *parent_pid) {
                    if seen.contains(&child) {
                        continue;
                    }
                    if batch.iter().any(|(known, _, _)| *known == child) {
                        continue;
                    }
                    batch.push((child, *parent_pid, *parent_created));
                }
            }
            if batch.is_empty() {
                break;
            }
            let mut pending: Vec<PendingCandidate> = Vec::new();
            for (child_pid, parent_pid, parent_created) in batch {
                seen.insert(child_pid);
                if let Some(candidate) =
                    self.open_descendant_candidate(child_pid, parent_pid, parent_created, root_created)
                {
                    pending.push(candidate);
                }
            }
            if pending.is_empty() {
                break;
            }
            // 句柄已打开（PID 不会再被复用）：再用一份**新快照**确认每个候选此刻的父链
            // 仍指向已核验的父进程，排除「旧子进程退出后 PID 被无关进程复用」。
            let confirm = process_tree_snapshot();
            let mut added: Vec<(u32, u64)> = Vec::new();
            for candidate in pending {
                if !candidate.guard.is_alive() {
                    continue;
                }
                if confirm.pairs.is_empty() {
                    self.record_unverified(
                        candidate.pid,
                        Some(candidate.parent_pid),
                        "无法获取确认快照，不能确认父链归属",
                        Some(Arc::new(candidate.guard)),
                    );
                    continue;
                }
                if snapshot_confirms_parent(&confirm.pairs, candidate.pid, candidate.parent_pid) {
                    if !candidate.guard.is_alive() {
                        continue;
                    }
                    self.nodes.push(TrackedNode {
                        pid: candidate.pid,
                        guard: Arc::new(candidate.guard),
                        created_filetime: candidate.created_filetime,
                        exe: candidate.exe,
                        parent_pid: Some(candidate.parent_pid),
                        termination: None,
                    });
                    added.push((candidate.pid, candidate.created_filetime));
                } else if confirm.pairs.iter().any(|(pid, _)| *pid == candidate.pid) {
                    log::warn!(
                        "[qio] 跳过 pid {}：确认快照里它的父进程已不是已核验的 pid {}（疑似 PID 复用），不加入也不终止",
                        candidate.pid,
                        candidate.parent_pid
                    );
                } else {
                    self.record_unverified(
                        candidate.pid,
                        Some(candidate.parent_pid),
                        "确认快照里找不到该 pid，无法确认父链归属",
                        Some(Arc::new(candidate.guard)),
                    );
                }
            }
            if added.is_empty() {
                break;
            }
            frontier = added;
        }
        self.last_refresh = Some(Instant::now());
    }

    /// 打开一个候选后代的句柄并做创建时间核验；通过则返回待新快照确认父链的候选。
    /// 打不开/读不到身份/身份不符一律不加入、不终止（无法确认的如实记未核验幸存）。
    fn open_descendant_candidate(
        &mut self,
        pid: u32,
        parent_pid: u32,
        parent_created: u64,
        root_created: u64,
    ) -> Option<PendingCandidate> {
        match ProcessGuard::open(pid) {
            None => {
                match probe_process_presence(pid) {
                    ProcessPresence::Missing => {}
                    ProcessPresence::Present => self.record_unverified(
                        pid,
                        Some(parent_pid),
                        "无法打开进程句柄（可能无权限），不能确认身份",
                        None,
                    ),
                    ProcessPresence::Unreadable(reason) => self.record_unverified(
                        pid,
                        Some(parent_pid),
                        &format!("无法打开进程句柄（{reason}），不能确认身份"),
                        None,
                    ),
                }
                None
            }
            Some(guard) => {
                if !guard.is_alive() {
                    return None;
                }
                let created = guard
                    .created_filetime()
                    .and_then(|raw| raw.trim().parse::<u64>().ok());
                match judge_descendant_identity(parent_created, root_created, created) {
                    DescendantVerdict::Verified => {
                        let created_filetime = created.expect("Verified 必然有创建时间");
                        let exe = guard.exe();
                        Some(PendingCandidate {
                            pid,
                            parent_pid,
                            guard,
                            created_filetime,
                            exe,
                        })
                    }
                    DescendantVerdict::Mismatch => {
                        log::warn!(
                            "[qio] 跳过 pid {pid}：创建时间早于已核验父进程 {parent_pid}/root 的创建时间（疑似 PID 复用/陈旧快照），不加入也不终止"
                        );
                        None
                    }
                    DescendantVerdict::Unverifiable => {
                        self.record_unverified(
                            pid,
                            Some(parent_pid),
                            "打开句柄后读不到创建时间，无法确认身份",
                            Some(Arc::new(guard)),
                        );
                        None
                    }
                }
            }
        }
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

    /// 已核验的存活节点（只走句柄，不按 PID 重新打开）。
    fn verified_alive_pids(&self) -> Vec<u32> {
        self.nodes
            .iter()
            .filter(|node| node.guard.is_alive())
            .map(|node| node.pid)
            .collect()
    }

    /// 仍可能存活的全部 pid：已核验节点的存活句柄 + 未核验但可能存活的进程。
    ///
    /// 未核验项（打不开/读不到身份）**永远**计入幸存：无法证明它已退出就不能报 verified。
    fn survivors(&self) -> Vec<u32> {
        let mut out = self.verified_alive_pids();
        for entry in &self.unverified {
            let alive = match &entry.guard {
                Some(guard) => guard.is_alive(),
                None => true,
            };
            if alive && !out.contains(&entry.pid) {
                out.push(entry.pid);
            }
        }
        out
    }

    fn all_pids(&self) -> Vec<u32> {
        let mut out = Vec::new();
        if let Some(root) = self.root_pid {
            out.push(root);
        }
        for node in &self.nodes {
            if !out.contains(&node.pid) {
                out.push(node.pid);
            }
        }
        for entry in &self.unverified {
            if !out.contains(&entry.pid) {
                out.push(entry.pid);
            }
        }
        out
    }

    /// 只对已核验句柄调用 TerminateProcess；每个节点最多尝试一次（重复/并发强制幂等）。
    /// 失败（如缺 PROCESS_TERMINATE）只记录，不退回按历史 PID taskkill。
    fn terminate_alive(&mut self) -> Vec<String> {
        let mut notes = Vec::new();
        for node in &mut self.nodes {
            if !node.guard.is_alive() || node.termination.is_some() {
                continue;
            }
            let (ok, note) = node.guard.terminate();
            if ok {
                log::info!("[qio] 已用已核验句柄结束 pid {}：{note}", node.pid);
            } else {
                log::error!(
                    "[qio] 已核验句柄结束 pid {} 失败（保守记录，不退回按 PID taskkill）：{note}",
                    node.pid
                );
            }
            node.termination = Some((ok, note.clone()));
            notes.push(format!("pid {}：{note}", node.pid));
        }
        notes
    }

    fn termination_failures(&self) -> Vec<String> {
        self.nodes
            .iter()
            .filter_map(|node| match &node.termination {
                Some((false, note)) => Some(format!("pid {}：{note}", node.pid)),
                _ => None,
            })
            .collect()
    }
}

/// 句柄终止失败说明（进日志与失败详情；没有失败时为空串）。
fn termination_failure_note(failures: &[String]) -> String {
    if failures.is_empty() {
        String::new()
    } else {
        format!("；句柄终止失败：{}", failures.join("；"))
    }
}

/// 未核验项说明（进失败详情/日志：解释为什么幸存名单里还有无法确认身份的 pid）。
fn unverified_note(shared: &SharedTrackedTree) -> String {
    let tree = lock_tree(shared);
    if tree.unverified.is_empty() {
        return String::new();
    }
    let details: Vec<String> = tree
        .unverified
        .iter()
        .map(|entry| match entry.parent_pid {
            Some(parent) => format!("pid {}（父 pid {parent}：{}）", entry.pid, entry.reason),
            None => format!("pid {}（{}）", entry.pid, entry.reason),
        })
        .collect();
    format!("；未核验项：{}", details.join("；"))
}

struct ForceOutcome {
    survivors: Vec<u32>,
    failures: Vec<String>,
}

/// 用同一份共享树、只经已核验句柄终止并等待核验（用户强制与重置自动 force 共用）。
///
/// 锁只在补抓/修改/读取时短暂持有；每次 sleep 前释放。并发/重复调用幂等：
/// 每个节点最多发一次 TerminateProcess，后来者只观察句柄退出。
fn force_stop_shared(shared: &SharedTrackedTree, budget: Duration) -> ForceOutcome {
    let deadline = Deadline::after(budget);
    {
        let mut tree = lock_tree(shared);
        tree.refresh_descendants();
        tree.terminate_alive();
    }
    loop {
        let survivors = {
            let mut tree = lock_tree(shared);
            tree.maybe_refresh_descendants();
            tree.terminate_alive();
            tree.survivors()
        };
        if survivors.is_empty() {
            let tree = lock_tree(shared);
            return ForceOutcome {
                survivors: Vec::new(),
                failures: tree.termination_failures(),
            };
        }
        let remaining = deadline.remaining();
        if remaining.is_zero() {
            let tree = lock_tree(shared);
            return ForceOutcome {
                survivors: tree.survivors(),
                failures: tree.termination_failures(),
            };
        }
        std::thread::sleep(POLL_INTERVAL.min(remaining));
    }
}

/// 在共享 deadline 内等进程树退出；期间节流补抓晚出现的后代。
///
/// 所有句柄存活检查都走共享树内部；tree 锁在每次 sleep 前释放，不持任何全局状态锁。
fn wait_for_tree_exit(shared: &SharedTrackedTree, deadline: Deadline) -> Vec<u32> {
    loop {
        let survivors = {
            let mut tree = lock_tree(shared);
            let mut survivors = tree.survivors();
            if survivors.is_empty() {
                // 所有已跟踪句柄都已退出：再补抓一次，确认没有刚出现的晚到后代才判定核验通过。
                tree.refresh_descendants();
                survivors = tree.survivors();
            } else if !deadline.remaining().is_zero() {
                tree.maybe_refresh_descendants();
                survivors = tree.survivors();
            }
            survivors
        };
        if survivors.is_empty() {
            return survivors;
        }
        let remaining = deadline.remaining();
        if remaining.is_zero() {
            return survivors;
        }
        std::thread::sleep(EXIT_POLL_INTERVAL.min(remaining));
    }
}

/// 抓取当前本实例后端进程树，返回持有原始句柄的共享树。
///
/// 句柄只在这里打开一次；之后正常等待、异常等待、继续等待、强制退出都复用同一份共享树。
pub fn capture_tracked_tree(root: u32) -> SharedTrackedTree {
    let mut tree = TrackedTree::empty();
    tree.root_pid = Some(root);
    tree.capture_root(root);
    tree.refresh_descendants();
    Arc::new(Mutex::new(tree))
}

/// 用**启动时已经打开并保存的 root 原始句柄**建共享树：直接采用该句柄与身份，绝不按 PID 重开。
///
/// 句柄在 launch 后立即持有 → root 即使提前退出/PID 复用，系统也不会把它的 PID 交给无关进程；
/// 身份（创建时间/映像路径）从这份句柄读取；后代补抓仍按父链 + 创建时间 + 新快照核验。
/// 句柄 pid 与 `root` 不一致时按不可确认身份处理（绝不按 PID 猜、不终止）。
pub fn capture_tracked_tree_with_root_guard(
    root: u32,
    guard: Arc<ProcessGuard>,
) -> SharedTrackedTree {
    let mut tree = TrackedTree::empty();
    tree.root_pid = Some(root);
    if guard.pid() != root {
        tree.record_unverified(
            root,
            None,
            "保存的 root 原始句柄 pid 与请求 pid 不一致，无法确认身份",
            None,
        );
        tree.last_refresh = Some(Instant::now());
        drop(guard);
    } else {
        tree.adopt_root_guard(root, guard);
        tree.refresh_descendants();
    }
    Arc::new(Mutex::new(tree))
}

/// launch 时拿不到 root 原始句柄：把 root 作为**不可确认身份**的 unverified 项放进共享树。
///
/// 该 root 恒在 survivors 里、绝不终止、绝不虚报 verified；没有已核验 root 身份也不补抓后代，
/// 更不会退回按 PID 重新打开猜测 root。
pub fn capture_tracked_tree_with_unverified_root(
    root: u32,
    reason: &str,
) -> SharedTrackedTree {
    let mut tree = TrackedTree::empty();
    tree.root_pid = Some(root);
    tree.record_unverified(root, None, reason, None);
    tree.last_refresh = Some(Instant::now());
    Arc::new(Mutex::new(tree))
}

/// 空共享树（没有后端 / 强制空名单的安全 no-op 用；不猜、不按映像名杀）。
pub fn empty_shared_tree() -> SharedTrackedTree {
    Arc::new(Mutex::new(TrackedTree::empty()))
}

/// 仅测试用：构造一份带占位 pid 的共享树，供状态机单测验证「同一共享树对象被发布/传递」。
///
/// 不打开真实句柄，不用于任何生产路径；跨层真实进程测试必须用 `capture_tracked_tree`。
#[cfg(test)]
pub fn test_shared_tree_with_pids(pids: &[u32]) -> SharedTrackedTree {
    let mut tree = TrackedTree::empty();
    if let Some((&root, rest)) = pids.split_first() {
        tree.root_pid = Some(root);
        for &pid in rest {
            tree.unverified.push(UnverifiedProcess {
                pid,
                parent_pid: Some(root),
                reason: "测试占位 pid（无真实句柄）".to_string(),
                guard: None,
            });
        }
    }
    Arc::new(Mutex::new(tree))
}

/// 仅测试用：取共享树 root 节点的原始句柄 `Arc`（验证建树确实沿用传入的 root guard，不按 PID 重开）。
#[cfg(test)]
pub fn tracked_root_guard(shared: &SharedTrackedTree) -> Option<Arc<ProcessGuard>> {
    let tree = lock_tree(shared);
    tree.nodes
        .iter()
        .find(|node| node.parent_pid.is_none())
        .map(|node| Arc::clone(&node.guard))
}

/// 共享树当前记录的 pid 名单（root + 已核验后代 + 未核验项），用于发布/日志/状态展示。
/// 仅取快照，不重建句柄；强制/继续等待必须直接使用共享树本身。
pub fn tracked_pids(shared: &SharedTrackedTree) -> Vec<u32> {
    lock_tree(shared).all_pids()
}

/// 后端收尾 + 进程树核验：HTTP 收尾与等待/核验共享同一份单调 deadline。
///
/// * `allow_force == false`（交互式退出）：预算耗尽后**不**自动强杀，返回 `verified=false`
///   与幸存名单，由壳进入 failed 状态等用户选择「继续等待」或「确认强制退出」；
/// * `allow_force == true`（重置重启专用路径，保留既有自动 force 语义）：预算耗尽后复用
///   同一套已核验句柄强制结束（`force_stop_shared`，不调用 `stop_pids`/taskkill），并用一次
///   `STOP_VERIFY_BUDGET` 核验；仍有幸存如实报失败。
///
/// `post_shutdown` 由壳提供（发送 `POST /api/lifecycle/shutdown`），必须使用传入的 deadline；
/// `on_tracked` 在等待/强制之前收到共享树（closing 阶段用户确认强制退出时直接复用同一批
/// 句柄，不能等 15s 预算耗尽才回填，也不能按历史 PID 重建）。
/// 返回 `(report, shared)`：共享树由调用方继续发布/保留。
pub fn finish_backend_tree(
    pid: u32,
    total_budget: Duration,
    allow_force: bool,
    on_tracked: impl FnOnce(&SharedTrackedTree),
    post_shutdown: impl FnOnce(Deadline),
) -> (QuitReport, SharedTrackedTree) {
    // 名单/句柄必须在 root 退出前抓：onefile 的 child 会在 root 退出后被 reparent，之后反查不到。
    let shared = capture_tracked_tree(pid);
    finish_backend_tree_with_shared_tree(
        shared,
        pid,
        total_budget,
        allow_force,
        on_tracked,
        post_shutdown,
    )
}

/// 与 `finish_backend_tree` 相同，但使用调用方**已建好**的共享树（main 用 launch 时保存的 root
/// 原始句柄建树，不按 PID 重开）。`shared` 的 root 身份已确定；其余等待/强制/回调语义一致。
pub fn finish_backend_tree_with_shared_tree(
    shared: SharedTrackedTree,
    pid: u32,
    total_budget: Duration,
    allow_force: bool,
    on_tracked: impl FnOnce(&SharedTrackedTree),
    post_shutdown: impl FnOnce(Deadline),
) -> (QuitReport, SharedTrackedTree) {
    let deadline = Deadline::after(total_budget);
    // 在等待/强制之前把共享树交给调用方（closing 阶段用户确认强制退出时直接复用同一批句柄）。
    on_tracked(&shared);
    post_shutdown(deadline);

    let survivors = wait_for_tree_exit(&shared, deadline);
    if survivors.is_empty() {
        let tracked = tracked_pids(&shared);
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
            shared,
        );
    }

    if !allow_force {
        let unverified = unverified_note(&shared);
        let detail = format!(
            "后端进程树在 {total_budget:?} 内没有全部退出（pid {pid}，幸存 {survivors:?}）；\
             交互式退出不自动强杀，等待用户选择继续等待或确认强制退出{unverified}"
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
            shared,
        );
    }

    // 专用自动 force 路径（重置重启）：与用户强制共用同一套已核验句柄终止+核验，不再 stop_pids。
    log::warn!(
        "[qio] 后端在 {total_budget:?} 内没有自行退出：用已核验句柄强制结束本实例进程树（不按 PID 重建、不按映像名）"
    );
    let outcome = force_stop_shared(&shared, STOP_VERIFY_BUDGET);
    let survivors = outcome.survivors;
    let tracked = tracked_pids(&shared);
    let unverified = unverified_note(&shared);
    let verified = survivors.is_empty();
    let detail = if verified {
        format!(
            "后端进程树已强制结束并核验 pid 消失（pid {pid}，树内 {} 个进程，强制=true）",
            tracked.len()
        )
    } else {
        format!(
            "后端进程树强制结束后仍有进程存活 {survivors:?}（pid {pid}）{}{}；未确认退出，不清理实例记录",
            termination_failure_note(&outcome.failures),
            unverified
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
        shared,
    )
}

/// 用户确认后的强制收尾：复用共享树里已核验的原始句柄（含补抓后代）终止并核验，返回幸存 pid。
///
/// 只用于交互退出的 failed/closing 状态；预算使用一次 `STOP_VERIFY_BUDGET`，不与之前共享预算叠加。
/// **绝不按历史 PID 重建句柄或调用 taskkill/stop_pids**；个别句柄缺 PROCESS_TERMINATE 时保守
/// 记失败并如实返回幸存。仍有幸存时返回非空名单（调用方不得清理记录/报 verified）。
/// 重复/并发调用幂等（每个句柄最多 TerminateProcess 一次）。
pub fn force_stop_tracked(shared: &SharedTrackedTree, budget: Duration) -> Vec<u32> {
    let before = {
        let tree = lock_tree(shared);
        tree.survivors()
    };
    log::warn!(
        "[qio] 用户已确认强制退出：用已核验句柄结束本实例后端进程树（不按 PID 重建、不按映像名）：{before:?}"
    );
    let outcome = force_stop_shared(shared, budget);
    let unverified = unverified_note(shared);
    log::info!(
        "[qio] 强制退出收尾完成：幸存 {:?}{}{}",
        outcome.survivors,
        termination_failure_note(&outcome.failures),
        unverified
    );
    outcome.survivors
}

/// failed 后「继续等待/重新核验」：对共享树里已记录的句柄（含补抓后代）做有界等待，
/// 不重发关闭请求、不启动新的关闭任务、不按历史 PID 重建句柄；返回仍存活的 pid。
pub fn wait_tracked_exit(shared: &SharedTrackedTree, budget: Duration) -> Vec<u32> {
    let deadline = Deadline::after(budget);
    {
        let mut tree = lock_tree(shared);
        tree.refresh_descendants();
    }
    let _ = wait_for_tree_exit(shared, deadline);
    let survivors = {
        let tree = lock_tree(shared);
        tree.survivors()
    };
    log::info!("[qio] 继续等待/重新核验完成：幸存 {survivors:?}");
    survivors
}

/// 抓当前本实例后端进程树名单（root + 后代；句柄只在抓取期间持有，随后释放）。
///
/// **仅供日志/状态/恢复等非退出核验路径**；退出流程的强制退出/继续等待/自动 force 不得用
/// 这份历史 PID 名单重建进程对象，而必须持有 `capture_tracked_tree` 返回的共享树。
pub fn capture_tree_pids(root: u32) -> Vec<u32> {
    tracked_pids(&capture_tracked_tree(root))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::{Child, Command, Stdio};

    /// 测试用进程树夹具：cmd → ping（模拟 onefile 的 launcher → child）。
    ///
    /// Drop 兜底清理：只清理本测试自己拉起的 root（Child 句柄在手，pid 不会被复用），
    /// 不按映像名、不碰任何陌生进程。后代由 PidReaper 按本测试快照里的 pid 兜底清理。
    struct SpawnedTree {
        child: Child,
    }

    impl SpawnedTree {
        fn spawn_with_script(script: String) -> Self {
            let child = Command::new("cmd")
                .args(["/c", script.as_str()])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .expect("拉起测试子进程失败");
            Self { child }
        }

        fn spawn(seconds: u32) -> Self {
            Self::spawn_with_script(format!("ping -n {seconds} 127.0.0.1"))
        }

        /// 单个直接子进程（没有更深的 ping 后代），用于「无关进程」隔离断言。
        fn ping(seconds: u32) -> Self {
            let seconds_text = seconds.to_string();
            let child = Command::new("ping")
                .args(["-n", seconds_text.as_str(), "127.0.0.1"])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .expect("拉起测试 ping 失败");
            Self { child }
        }
    }

    impl std::ops::Deref for SpawnedTree {
        type Target = Child;
        fn deref(&self) -> &Child {
            &self.child
        }
    }

    impl std::ops::DerefMut for SpawnedTree {
        fn deref_mut(&mut self) -> &mut Child {
            &mut self.child
        }
    }

    impl Drop for SpawnedTree {
        fn drop(&mut self) {
            if matches!(self.child.try_wait(), Ok(None)) {
                let _ = qio_core::ownership::kill_tree_by_pid_verbose(self.child.id());
                let _ = self.child.kill();
                let _ = self.child.wait();
            }
        }
    }

    /// 起一棵真的有两层进程的树：cmd → ping（模拟 onefile 的 launcher → child）。
    ///
    /// 只用一个长时间运行的子进程：早期版本写的是「先跑 2 秒的短 ping，再跑长的」，
    /// 快照可能正好抓到那个已经退出的短进程，于是并行跑测试时结果不稳定（踩过）。
    fn spawn_tree(seconds: u32) -> SpawnedTree {
        SpawnedTree::spawn(seconds)
    }

    /// 测试兜底清理：持有已打开句柄，Drop 时只终止这些本测试快照里发现的 pid
    /// （句柄在手，pid 不会被复用；绝不按映像名）。
    struct PidReaper {
        guards: Vec<ProcessGuard>,
    }

    impl PidReaper {
        fn new(pids: &[u32]) -> Self {
            Self {
                guards: pids
                    .iter()
                    .filter_map(|pid| ProcessGuard::open(*pid))
                    .collect(),
            }
        }
    }

    impl Drop for PidReaper {
        fn drop(&mut self) {
            for guard in &self.guards {
                if guard.is_alive() {
                    let _ = guard.terminate();
                }
            }
            let deadline = Instant::now() + Duration::from_secs(3);
            while self.guards.iter().any(|guard| guard.is_alive()) && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(50));
            }
        }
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

    fn assert_send_sync<T: Send + Sync>() {}

    #[test]
    fn shared_tree_and_nodes_are_send_sync() {
        assert_send_sync::<SharedTrackedTree>();
        assert_send_sync::<TrackedTree>();
        assert_send_sync::<TrackedNode>();
        assert_send_sync::<UnverifiedProcess>();
    }

    #[test]
    fn stops_the_whole_tree_and_verifies_every_pid_is_gone() {
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        let _reaper = PidReaper::new(&descendants);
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
        let descendants = wait_for_descendants(root);
        let _reaper = PidReaper::new(&descendants);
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
    fn recorded_identity_comparison_detects_recycled_pid_and_never_kills() {
        // 把节点记录的身份（创建时间 + 映像路径）与当前 pid 重新解析结果对比：
        // 对不上就是 PID 复用，不提供可终止句柄、绝不结束进程。
        let process = spawn_tree(30);
        let pid = process.id();
        let guard = ProcessGuard::open(pid).expect("打开进程句柄失败");
        let created = guard.created_filetime().expect("读不到创建时间");
        let exe = guard.exe().unwrap_or_default();
        assert!(guard.matches(&created, &exe), "同一进程身份应匹配");
        let bogus_created = if created == "1" { "2" } else { "1" };
        assert!(!guard.matches(&bogus_created, &exe), "创建时间不符必须判身份不符");
        assert!(
            !guard.matches(&created, &format!("{exe}.other")),
            "映像路径不符必须判身份不符"
        );
        match qio_core::ownership::probe_recorded_process(pid, &bogus_created, &exe) {
            qio_core::ownership::RecordedProcessProbe::Recycled { .. } => {}
            _ => panic!("创建时间不符必须判成 PID 复用"),
        }
        assert!(process_alive(pid), "身份不符时绝不能结束进程");
        // 不在这里手动结束：交由 SpawnedTree::drop 只清本测试自己拉起的 root 树（含后代），
        // 避免只按 pid 结束 root 后把 ping 后代留下。
        drop(guard);
    }

    #[test]
    fn stop_pids_clears_residual_descendants_left_by_an_earlier_partial_kill() {
        // 恢复流程用得到：上一次只杀掉了根（或只杀掉了一部分）时，幸存的后代还在占着
        // qio-backend.exe。按 pid 名单再清一遍必须能把它们清干净。
        // 注意：这条路径只用于恢复流程（stop_pids）；退出 force/wait 已改用共享句柄树。
        // 「幸存 → Err」那条路径需要构造一个**杀不掉**的进程（要提权/别的会话），
        // 本机无法构造，见汇报里的 NOT RUN。
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        let _reaper = PidReaper::new(&descendants);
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
    fn identity_verdict_rejects_reused_or_unconfirmable_descendants() {
        let root = 1_000_000_000u64;
        // 正常：创建时间不早于父/根。
        assert_eq!(
            judge_descendant_identity(root, root, Some(root)),
            DescendantVerdict::Verified
        );
        assert_eq!(
            judge_descendant_identity(root + 10, root, Some(root + 20)),
            DescendantVerdict::Verified
        );
        // 身份对不上：
        //  * 早于父/根 = 父 PID 复用前留下的陈旧子进程；
        //  * 父早于根（合成异常数据）也必须被根约束挡住。
        assert_eq!(
            judge_descendant_identity(root, root, Some(root - 1)),
            DescendantVerdict::Mismatch
        );
        assert_eq!(
            judge_descendant_identity(root, root + 100, Some(root + 50)),
            DescendantVerdict::Mismatch
        );
        // 读不到创建时间：无法确认身份（同样不加入、不终止）。
        assert_eq!(
            judge_descendant_identity(root, root, None),
            DescendantVerdict::Unverifiable
        );
        // 只有 Verified 才可能进入 nodes；Mismatch/Unverifiable 绝不进入终止路径。
        assert!(is_plausible_descendant(root, root, root));
        assert!(!is_plausible_descendant(root, root, root - 1));
        // 打开句柄后的新快照：同一个 pid 若已被无关进程复用，它的实际 ppid 不再是已核验父进程。
        let confirm: Vec<(u32, u32)> = vec![(101, 100), (102, 101), (200, 1), (999, 12345)];
        assert!(snapshot_confirms_parent(&confirm, 101, 100));
        // 同一 pid 若挂到了别的父进程下（被复用），不能按原父进程确认。
        let recycled: Vec<(u32, u32)> = vec![(101, 777), (102, 101)];
        assert!(!snapshot_confirms_parent(&recycled, 101, 100));
        assert!(!snapshot_confirms_parent(&confirm, 999, 100));
        assert!(!snapshot_confirms_parent(&confirm, 12345, 100));
    }

    #[test]
    fn snapshot_parentage_only_selects_children_of_the_tracked_tree() {
        // (pid, ppid)：100/200 是两棵不同实例的 root；101→100，102→101；201→200；999 无关。
        let pairs: Vec<(u32, u32)> = vec![
            (1, 0),
            (100, 1),
            (101, 100),
            (102, 101),
            (200, 1),
            (201, 200),
            (999, 12345),
        ];
        assert_eq!(snapshot_children_of(&pairs, 100), vec![101]);
        assert_eq!(snapshot_children_of(&pairs, 101), vec![102]);
        assert_eq!(snapshot_children_of(&pairs, 200), vec![201]);
        assert!(snapshot_children_of(&pairs, 201).is_empty());
        assert!(!snapshot_children_of(&pairs, 100).contains(&201));
        assert!(!snapshot_children_of(&pairs, 100).contains(&999));
        assert!(snapshot_confirms_parent(&pairs, 101, 100));
        assert!(!snapshot_confirms_parent(&pairs, 201, 100));
        assert!(!snapshot_confirms_parent(&pairs, 999, 100));
    }

    #[test]
    fn interactive_budget_exhaustion_fails_without_force_killing() {
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let _reaper = PidReaper::new(&[root]);
        let _descendant_reaper = PidReaper::new(&descendants);

        // 模拟 HTTP 收尾阶段把共享预算耗尽：后续等待必须只看同一 deadline 的剩余
        // （旧实现是 HTTP 12s + 等待 15s 串行叠加；这里总耗时只应约等于一次预算）。
        let started = Instant::now();
        let mut published: Vec<u32> = Vec::new();
        let (report, shared) =
            finish_backend_tree(root, Duration::from_millis(250), false, |tracked| {
                published = tracked_pids(tracked);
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
        let tracked = tracked_pids(&shared);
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

        // 「继续等待/重新核验」：共享树里的进程还活着时必须如实返回非空幸存名单（不虚报干净）。
        let still_alive = wait_tracked_exit(&shared, Duration::from_millis(120));
        assert!(
            still_alive.contains(&root),
            "继续等待后仍有进程存活应如实返回：{still_alive:?}"
        );
        let captured = capture_tree_pids(root);
        assert!(captured.contains(&root), "强制前的名单抓取应包含 root：{captured:?}");

        // 用户确认后的强制收尾：只经共享树里已核验的句柄；核验通过才是 verified/可清理。
        let survivors = force_stop_tracked(&shared, Duration::from_secs(10));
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
        let _reaper = PidReaper::new(&[root]);
        let _descendant_reaper = PidReaper::new(&descendants);
        assert!(!descendants.is_empty(), "测试树没有后代");

        let (report, shared) =
            finish_backend_tree(root, Duration::from_millis(250), true, |_| {}, |_| {});
        assert!(report.forced, "专用路径预算耗尽后自动 force，并如实标记 forced");
        assert!(report.verified, "强制结束后核验通过：{report:?}");
        assert!(report.survivors.is_empty());
        let tracked = tracked_pids(&shared);
        assert!(tracked.len() >= 2, "tracked 应含 root 与后代：{tracked:?}");
        assert!(!process_alive(root));
        for pid in descendants {
            assert!(!process_alive(pid), "后代 pid {pid} 还活着");
        }
        // 自动 force 走已核验句柄（TerminateProcess），不调用 taskkill/stop_pids。
        {
            let tree = lock_tree(&shared);
            assert!(tree.unverified.is_empty(), "不应有未核验项：{:?}", tree.unverified.iter().map(|u| (u.pid, u.reason.clone())).collect::<Vec<_>>());
            assert!(
                tree.nodes.iter().all(|node| node.termination.as_ref().map(|(_, note)| note.contains("TerminateProcess")).unwrap_or(false)),
                "自动 force 必须经已核验句柄结束（node termination：{:?}）",
                tree.nodes.iter().map(|n| (n.pid, n.termination.clone())).collect::<Vec<_>>()
            );
        }
        let decision = report.exit_decision();
        assert_eq!(decision.exit_code, 0);
        assert!(decision.cleanup_records);
        let _ = tree.wait();

        // 空名单强制收尾是安全 no-op（不猜、不按映像名杀）。
        assert!(force_stop_tracked(&empty_shared_tree(), Duration::from_millis(50)).is_empty());
    }

    #[test]
    fn force_stop_keeps_child_handle_after_root_exits_early() {
        // 原进程提前退出但子进程残留：root 被单独结束后，child 的原始句柄仍在共享树里，
        // 继续等待能如实报告它，强制退出只按句柄结束它（不按 pid 重建）。
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let _reaper = PidReaper::new(&[root]);
        let _descendant_reaper = PidReaper::new(&descendants);

        let shared = capture_tracked_tree(root);
        let tracked = tracked_pids(&shared);
        assert!(tracked.contains(&root), "初始树应含 root：{tracked:?}");
        for pid in &descendants {
            assert!(tracked.contains(pid), "初始树应含后代 {pid}：{tracked:?}");
        }

        // 只结束 root（不带 /T）：模拟原进程提前退出，child 残留。
        assert!(qio_core::ownership::kill_pid(root), "结束测试 root 失败");
        let deadline = Instant::now() + Duration::from_secs(5);
        while process_alive(root) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!process_alive(root), "root 应当已退出");
        let Some(child) = descendants.iter().copied().find(|pid| process_alive(*pid)) else {
            panic!("root 退出后没有残留 child，无法验证句柄残留场景");
        };

        // 继续等待：不得丢失/终止残留 child 的身份，必须如实返回幸存。
        let still_alive = wait_tracked_exit(&shared, Duration::from_millis(150));
        assert!(
            still_alive.contains(&child),
            "继续等待应如实返回残留 child：{still_alive:?}"
        );
        assert!(process_alive(child), "继续等待不得终止残留 child");

        // 强制退出：按共享树里 child 的原始句柄结束，只结束这一棵树的残留进程。
        let survivors = force_stop_tracked(&shared, Duration::from_secs(10));
        assert!(survivors.is_empty(), "强制收尾后仍有幸存：{survivors:?}");
        assert!(!process_alive(root));
        for pid in &descendants {
            assert!(!process_alive(*pid), "后代 pid {pid} 还活着");
        }
        {
            let tree = lock_tree(&shared);
            let child_node = tree
                .nodes
                .iter()
                .find(|node| node.pid == child)
                .expect("残留 child 应仍在共享树节点里");
            assert!(
                child_node.termination.as_ref().map(|(_, note)| note.contains("TerminateProcess")).unwrap_or(false),
                "残留 child 必须经已核验句柄终止：{:?}",
                child_node.termination
            );
        }
        let _ = tree.wait();
    }

    #[test]
    fn capture_after_root_exit_still_tracks_residual_child_by_handle() {
        // 原进程先退出、之后才抓共享树：root 句柄仍可由 shell 侧持有的 child 对象打开
        // （进程对象还在），按父链 + 创建时间核验找到残留 child 的原始句柄，只结束它。
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let _reaper = PidReaper::new(&descendants);

        assert!(qio_core::ownership::kill_pid(root), "结束测试 root 失败");
        let deadline = Instant::now() + Duration::from_secs(5);
        while process_alive(root) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!process_alive(root), "root 应当已退出");
        let Some(child) = descendants.iter().copied().find(|pid| process_alive(*pid)) else {
            panic!("root 退出后没有残留 child，无法验证残留场景");
        };

        let shared = capture_tracked_tree(root);
        let tracked = tracked_pids(&shared);
        assert!(
            tracked.contains(&child),
            "root 提前退出后仍应通过父链+句柄找到残留 child：{tracked:?}（期望含 {child}）"
        );
        let survivors = force_stop_tracked(&shared, Duration::from_secs(10));
        assert!(survivors.is_empty(), "强制收尾后仍有幸存：{survivors:?}");
        assert!(!process_alive(root));
        for pid in &descendants {
            assert!(!process_alive(*pid), "后代 pid {pid} 还活着");
        }
        {
            let tree = lock_tree(&shared);
            let child_node = tree
                .nodes
                .iter()
                .find(|node| node.pid == child)
                .expect("残留 child 应以原始句柄进入共享树");
            assert!(
                child_node.termination.as_ref().map(|(_, note)| note.contains("TerminateProcess")).unwrap_or(false),
                "残留 child 必须经已核验句柄终止：{:?}",
                child_node.termination
            );
        }
        let _ = tree.wait();
    }

    #[test]
    fn capture_with_saved_root_guard_after_root_exit_ends_only_residual_child() {
        // 模拟 launch 时已打开并保存 root 原始句柄：root 提前退出后 PID 不会被复用；
        // 退出阶段用保存的句柄建树，只结束残留 child，不碰无关进程。
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let other = SpawnedTree::ping(30);
        let other_pid = other.id();
        let _reaper = PidReaper::new(&[root]);
        let _desc_reaper = PidReaper::new(&descendants);
        let _other_reaper = PidReaper::new(&[other_pid]);

        // launch 阶段打开 root 原始句柄并一直持有。
        let root_guard = Arc::new(ProcessGuard::open(root).expect("打开 root 句柄失败"));
        assert!(root_guard.is_alive(), "root 应在 launch 时存活");
        let root_created = root_guard.created_filetime().expect("读不到 root 创建时间");

        // root 提前退出（只结束 root，不带走 child）→ child 残留。
        assert!(qio_core::ownership::kill_pid(root), "结束测试 root 失败");
        let deadline = Instant::now() + Duration::from_secs(5);
        while process_alive(root) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!process_alive(root), "root 应当已退出");
        let Some(child) = descendants.iter().copied().find(|pid| process_alive(*pid)) else {
            panic!("root 退出后没有残留 child");
        };
        // 保存的句柄仍在：PID 没有被无关进程复用，身份可直接从该句柄核对。
        assert_eq!(
            root_guard.created_filetime().as_deref(),
            Some(root_created.as_str())
        );

        let shared = capture_tracked_tree_with_root_guard(root, Arc::clone(&root_guard));
        let used_guard = tracked_root_guard(&shared).expect("root guard 应被直接采用");
        assert!(
            Arc::ptr_eq(&used_guard, &root_guard),
            "必须沿用保存的 root 句柄，不得按 PID 重新打开"
        );
        assert_eq!(
            used_guard.created_filetime().as_deref(),
            Some(root_created.as_str()),
            "root 身份必须与保存句柄一致"
        );
        let pids = tracked_pids(&shared);
        assert!(
            pids.contains(&root) && pids.contains(&child),
            "共享树应含 root 与残留 child：{pids:?}"
        );
        assert!(!pids.contains(&other_pid), "不得收编无关进程：{pids:?}");

        let survivors = force_stop_tracked(&shared, Duration::from_secs(10));
        assert!(survivors.is_empty(), "残留 child 应被保存句柄结束：{survivors:?}");
        assert!(!process_alive(child), "残留 child 还活着");
        assert!(process_alive(other_pid), "无关进程绝不能被误杀");
        let _ = tree.wait();
    }

    #[test]
    fn unverified_root_from_launch_is_never_killed_or_reported_verified() {
        // launch 时拿不到 root 句柄（模拟权限失败）：root 以 unverified 进入共享树，
        // survivors 恒含它、绝不 kill、绝不虚报 verified（也不得退回按 PID 猜测）。
        let process = SpawnedTree::ping(30);
        let pid = process.id();
        let _reaper = PidReaper::new(&[pid]);
        let shared = capture_tracked_tree_with_unverified_root(
            pid,
            "测试：launch 后无法打开 root 进程句柄（模拟权限失败）",
        );
        assert!(
            tracked_root_guard(&shared).is_none(),
            "不可确认 root 不得拥有可终止的已核验节点"
        );
        let pids = tracked_pids(&shared);
        assert!(pids.contains(&pid), "不可确认 root 必须进入共享树 pid 名单：{pids:?}");

        let survivors = force_stop_tracked(&shared, Duration::from_millis(150));
        assert!(survivors.contains(&pid), "不可确认 root 必须恒为幸存：{survivors:?}");
        assert!(process_alive(pid), "不可确认身份绝不能终止进程");
        let still = wait_tracked_exit(&shared, Duration::from_millis(100));
        assert!(still.contains(&pid), "继续等待也必须如实报告不可确认 root：{still:?}");
        assert!(process_alive(pid), "继续等待后进程仍应存活（绝未 kill）");

        let (report, _shared2) = finish_backend_tree_with_shared_tree(
            shared,
            pid,
            Duration::from_millis(80),
            false,
            |_| {},
            |_| {},
        );
        assert!(!report.verified, "不可确认 root 绝不虚报 verified：{report:?}");
        assert!(report.survivors.contains(&pid), "survivors 必须含不可确认 root：{report:?}");
        assert!(process_alive(pid), "不可确认身份在任何退出路径都不得被终止");
        drop(process);
    }

    #[test]
    fn force_stop_is_idempotent_and_concurrent_forces_do_not_panic() {
        let mut tree = spawn_tree(30);
        let root = tree.id();
        let descendants = wait_for_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let _reaper = PidReaper::new(&[root]);
        let _descendant_reaper = PidReaper::new(&descendants);

        let shared = capture_tracked_tree(root);
        let mut joins = Vec::new();
        for _ in 0..3 {
            let shared = Arc::clone(&shared);
            joins.push(std::thread::spawn(move || {
                force_stop_tracked(&shared, Duration::from_secs(10))
            }));
        }
        for join in joins {
            let survivors = join.join().expect("并发强制退出线程 panic");
            assert!(survivors.is_empty(), "并发强制退出后仍有幸存：{survivors:?}");
        }
        // 重复强制：幂等、有界、无 panic；仍然不误伤无关进程。
        assert!(force_stop_tracked(&shared, Duration::from_millis(200)).is_empty());
        assert!(force_stop_tracked(&shared, Duration::from_millis(50)).is_empty());
        assert!(!process_alive(root));
        for pid in &descendants {
            assert!(!process_alive(*pid), "后代 pid {pid} 还活着");
        }
        {
            let tree = lock_tree(&shared);
            assert!(tree.nodes.len() >= 2, "共享树应保留 root 与后代节点");
            assert!(
                tree.nodes.iter().any(|node| node.termination.is_some()),
                "应记录经句柄终止的事实"
            );
            assert!(
                tree.nodes.iter().all(|node| node.termination.as_ref().map(|(_, note)| note.contains("TerminateProcess")).unwrap_or(true)),
                "终止只能走 TerminateProcess(句柄)：{:?}",
                tree.nodes.iter().map(|n| (n.pid, n.termination.clone())).collect::<Vec<_>>()
            );
        }
        let _ = tree.wait();
    }

    #[test]
    fn multi_instance_force_does_not_touch_another_tree() {
        // 多实例/兄弟进程隔离：另起一棵自己的 cmd→ping 树与无关进程，
        // 捕获/强制第一棵树时，另一棵树与无关进程绝不能被加入名单或终止。
        let mut tracked_tree = spawn_tree(30);
        let root = tracked_tree.id();
        let descendants = wait_for_descendants(root);
        let other_tree = spawn_tree(30);
        let other_root = other_tree.id();
        let other_descendants = wait_for_descendants(other_root);
        let unrelated = SpawnedTree::ping(30);
        let unrelated_root = unrelated.id();
        assert!(!descendants.is_empty(), "第一棵树没有后代");
        assert!(!other_descendants.is_empty(), "另一棵树没有后代");
        let _reaper = PidReaper::new(&[root]);
        let _descendant_reaper = PidReaper::new(&descendants);
        let _other_reaper = PidReaper::new(&[other_root]);
        let _other_descendant_reaper = PidReaper::new(&other_descendants);
        let _unrelated_reaper = PidReaper::new(&[unrelated_root]);

        let shared = capture_tracked_tree(root);
        let tracked = tracked_pids(&shared);
        assert!(tracked.contains(&root), "应包含本树 root：{tracked:?}");
        assert!(!tracked.contains(&other_root), "不得收编另一实例 root：{tracked:?}");
        for pid in &other_descendants {
            assert!(!tracked.contains(pid), "不得收编另一实例后代 {pid}：{tracked:?}");
        }
        assert!(!tracked.contains(&unrelated_root), "不得收编无关进程：{tracked:?}");

        let survivors = force_stop_tracked(&shared, Duration::from_secs(10));
        assert!(survivors.is_empty(), "本树强制收尾后仍有幸存：{survivors:?}");
        assert!(!process_alive(root));
        for pid in &descendants {
            assert!(!process_alive(*pid), "本树后代 pid {pid} 还活着");
        }
        assert!(process_alive(other_root), "另一实例 root 不能被误杀");
        for pid in &other_descendants {
            assert!(process_alive(*pid), "另一实例后代 {pid} 不能被误杀");
        }
        assert!(process_alive(unrelated_root), "无关进程不能被误杀");
        let _ = tracked_tree.wait();
    }

    #[test]
    fn unverified_processes_are_reported_but_never_terminated() {
        // 无法打开/无法确认身份的 pid：不得调用 taskkill/terminate；若可能存活，
        // 必须如实作为未核验幸存返回（绝不虚报 verified）。
        let unknown = spawn_tree(30);
        let unknown_root = unknown.id();
        let unknown_descendants = wait_for_descendants(unknown_root);
        assert!(!unknown_descendants.is_empty(), "无关测试树没有后代");
        let unknown_child = unknown_descendants[0];
        let _reaper = PidReaper::new(&[unknown_root]);
        let _descendant_reaper = PidReaper::new(&unknown_descendants);
        let opened = ProcessGuard::open(unknown_root).expect("打开无关进程句柄失败");

        // 合成两种未核验项：一个有句柄但身份无法确认（例如读不到创建时间），
        // 一个打不开句柄（可能权限不足但进程仍存活）。
        let mut tree = TrackedTree::empty();
        tree.unverified.push(UnverifiedProcess {
            pid: unknown_root,
            parent_pid: None,
            reason: "测试：有句柄但身份未确认".to_string(),
            guard: Some(Arc::new(opened)),
        });
        tree.unverified.push(UnverifiedProcess {
            pid: unknown_child,
            parent_pid: Some(unknown_root),
            reason: "测试：打不开句柄（权限不足），可能仍存活".to_string(),
            guard: None,
        });
        let shared: SharedTrackedTree = Arc::new(Mutex::new(tree));

        let survivors = force_stop_tracked(&shared, Duration::from_millis(150));
        assert!(
            survivors.contains(&unknown_root),
            "未核验 root 必须如实计入幸存：{survivors:?}"
        );
        assert!(
            survivors.contains(&unknown_child),
            "打不开句柄的后代必须如实计入幸存：{survivors:?}"
        );
        assert!(process_alive(unknown_root), "未核验身份绝不能终止进程");
        for pid in &unknown_descendants {
            assert!(process_alive(*pid), "未核验身份绝不能终止后代 {pid}");
        }
        // 空共享树的强制是安全 no-op。
        assert!(force_stop_tracked(&empty_shared_tree(), Duration::from_millis(50)).is_empty());
    }

    #[test]
    fn refresh_discovers_late_child_and_force_ends_it_through_handles() {
        // 模拟 onefile：launcher（root）先起，child 约 1 秒后才出现（cmd 先等一个短 ping）；
        // 初始捕获看不到 long ping，等待期间 refresh 必须按父链+创建时间窗口把它纳入共享树。
        let mut tree = SpawnedTree::spawn_with_script(
            "ping -n 2 127.0.0.1 >nul & ping -n 30 127.0.0.1".to_string(),
        );
        let root = tree.id();
        let shared = capture_tracked_tree(root);
        let before = tracked_pids(&shared);
        let survivors = wait_tracked_exit(&shared, Duration::from_millis(1800));
        let after = tracked_pids(&shared);
        let new_alive: Vec<u32> = after
            .iter()
            .copied()
            .filter(|pid| {
                !before.contains(pid) && survivors.contains(pid) && process_alive(*pid)
            })
            .collect();
        assert!(
            !new_alive.is_empty(),
            "等待期间应补抓到晚出现的后代：before={before:?} after={after:?} survivors={survivors:?}"
        );
        let _reaper = PidReaper::new(&after);

        let left = force_stop_tracked(&shared, Duration::from_secs(10));
        assert!(left.is_empty(), "晚到后代未被强制收尾：{left:?}");
        for pid in &after {
            assert!(!process_alive(*pid), "树内 pid {pid} 还活着");
        }
        {
            let tree = lock_tree(&shared);
            assert!(
                tree.nodes.iter().all(|node| node.termination.as_ref().map(|(_, note)| note.contains("TerminateProcess")).unwrap_or(true)),
                "强制终止只能走已核验句柄"
            );
        }
        let _ = tree.wait();
    }
}
