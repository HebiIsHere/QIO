//! 安装实例所有权（lease）：谁在跑、怎么只收「本安装实例自己的」进程。
//!
//! 为什么要这个模块（2026-10-03 A 项的两条实测事实）：
//! * 卸载钩子过去按**映像名**收 sidecar（NSIS_HOOK_PREUNINSTALL 里的
//!   CheckIfAppIsRunning "qio-backend.exe"）—— 两份 QIO 安装并存时，卸载 A 会连 B 的
//!   sidecar 一起杀掉；
//! * 运行中的 qio-backend.exe 删不掉也覆盖不了（只有 rename 能成功），所以卸载前必须
//!   真的把**本实例的**后端结束掉，但又不能碰别的实例。
//!
//! 事实源 = 安装目录下的**按实例区分**的 lease 文件：`sidecar.lease.<shell_pid>.json`
//! （外壳启动时写自己那一份、退出时只删自己那一份）。
//!
//! 为什么按实例分文件（2026-10-05 §7 核查发现的缺陷）：旧实现固定写
//! `sidecar.lease.json` 一个文件 —— 同一安装目录下第二个实例会**覆盖**第一个实例的记录，
//! 而**先退出的实例会把后启动实例的记录删掉**，卸载器从此看不到它。现在：
//! * 每个实例写自己的文件（`shell.pid` 命名），互不覆盖；
//! * 退出只删自己那份（外加"如果旧版镜像记的正是我"才删镜像）；
//! * 旧版单文件名仍然写一份**兼容镜像**（NSIS 卸载钩子、e2e 脚本、老帮助程序都认这个名字），
//!   但它是镜像不是事实源：权威记录在各自的 per-pid 文件里。
//!
//! 字段（schema = 1）：
//!   * schema：固定 1，不认识的版本一律拒绝；
//!   * install_dir：安装目录绝对路径（外壳 exe 所在目录）；
//!   * shell：{ pid, created_filetime, exe }；
//!   * backend：{ pid, created_filetime, exe }；
//!   * started_at：UTC ISO8601 字符串，只是给人看的。
//!
//! 判定「这个 pid 就是当时那个进程」要**三件事同时匹配**：pid + 创建时间（Windows
//! FILETIME，100ns 精度，外壳那份来自外壳进程自己的 GetProcessTimes）+ 映像路径。
//! 这就是抗 PID 复用的全部依据；两侧（外壳/后端）都用同一套三要素。
//!
//! 结束进程只允许 taskkill /PID <pid>（可加 /T），**绝不按映像名杀**：
//! taskkill /IM 之类不许出现在这条路径上。
//!
//! 这个文件被两个二进制共用（同一份实现，不是复制粘贴两份）：
//! * qio（src/main.rs，外壳）：写 / 删 lease；
//! * qio-uninstall-helper（src/bin/qio-uninstall-helper.rs，卸载器调用的帮助程序）：
//!   读 lease、验身份、只收本实例的进程。
//!
//! 两个入口：
//! * close_installation：判定 + 收进程（默认严格：backend 记录必须完全对得上；
//!   allow_main_exe = true 时允许只凭壳的三要素收壳，后端记录对不上就不碰它）；
//! * check_installation：**只读**判定（--check-only），一个进程都不碰。
//!
//! 原则是**宁可不杀**。

use std::fmt;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

use serde::{Deserialize, Serialize};

/// lease 的 schema 版本。帮助程序只认这一个值；不认识的版本一律拒绝（宁可不杀）。
pub const LEASE_SCHEMA: u32 = 1;
/// 旧版单文件 lease 名（与外壳 exe 同目录）。
///
/// 新外壳仍然写它，但只当**兼容镜像**：NSIS 卸载钩子、e2e 脚本、老帮助程序都认这个名字。
/// 权威记录是按实例区分的 `sidecar.lease.<shell_pid>.json`（见 [`instance_lease_path`]）。
pub const LEASE_FILE_NAME: &str = "sidecar.lease.json";

/// 按实例区分的 lease 文件名：`sidecar.lease.<shell_pid>.json`。
pub fn instance_lease_file_name(shell_pid: u32) -> String {
    format!("sidecar.lease.{shell_pid}.json")
}

/// 某个实例**自己**的 lease 路径（权威记录；不会被别的实例覆盖）。
pub fn instance_lease_path(install_dir: &Path, shell_pid: u32) -> PathBuf {
    install_dir.join(instance_lease_file_name(shell_pid))
}

/// 文件名是不是一份 lease 记录（旧版单文件或 per-instance 文件）。
///
/// 临时文件（`….tmp<pid>`）不算：它们不参与判定。
fn is_lease_file_name(name: &str) -> bool {
    if name == LEASE_FILE_NAME {
        return true;
    }
    let Some(rest) = name.strip_prefix("sidecar.lease.") else {
        return false;
    };
    let Some(pid) = rest.strip_suffix(".json") else {
        return false;
    };
    !pid.is_empty() && pid.chars().all(|c| c.is_ascii_digit())
}

/// 结束进程的硬超时：taskkill 卡住不能拖住卸载流程（本机实测它报过 0xC0000142）。
const KILL_TIMEOUT: Duration = Duration::from_secs(5);
/// 发出结束动作之后，等进程真正消失的上限。
const KILL_VERIFY_TIMEOUT: Duration = Duration::from_secs(5);
/// 轮询间隔。
const POLL_INTERVAL: Duration = Duration::from_millis(100);
/// 外壳已经不在了之后，留给「job 关句柄 → 系统收树」的时间（这两件事是异步的）。
const SHELL_GONE_GRACE: Duration = Duration::from_secs(3);

// ---------------------------------------------------------------------------
// 跑系统命令：硬超时（从 main.rs 挪进来共享 —— 帮助程序也要用同一套语义）
// ---------------------------------------------------------------------------

/// 创建子进程时**不分配控制台窗口**（Windows）。
///
/// 为什么必须有：release 版 qio.exe 是 GUI 子系统（WINDOWS_GUI，PE subsystem=2，自己
/// 没有控制台）。从这种进程拉起 console 程序时，Windows 会**新分配一个控制台窗口** ——
/// 于是 reg query（代理探测）与 taskkill（收进程树）每跑一次，用户屏幕上就闪一个黑框
/// / Windows 终端窗口。2026-10-12 实测（第二个隔离实例，WinEvent 顶层窗口事件流）：
/// 启动头 13 秒录到 4 次可见窗口（本机默认终端，各 194-394ms）；同一宿主只加
/// CREATE_NO_WINDOW 的对照组 0 次。用户自己那次启动的日志旁证：三分钟内 9 个 reg.exe
/// 加 1 次 taskkill。
///
/// 对 console 子进程它是「隐藏的控制台」（标准句柄照常可用，所以下面的管道不受影响）；
/// 对 GUI 子进程无副作用。
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// 跑一条命令并等它结束，超时就结束子进程并按「拿不到输出」处理。
///
/// 为什么必须有硬超时：Command::output() 会一直等子进程退出。2026-09-24 实测 ——
/// reg.exe 报 0xC0000142（DLL 初始化失败）并弹出"必须先点掉"的模态框，子进程因此
/// 不退出，外壳启动流程被钉住 1 分 42 秒。taskkill 在这台机器上也报过同样的错。
/// 子进程一律按 CREATE_NO_WINDOW 创建（见上），不新增控制台窗口。
pub fn run_command_with_timeout(
    cmd: &mut std::process::Command,
    timeout: Duration,
) -> Option<std::process::Output> {
    use std::process::Stdio;

    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);
    let mut child = cmd.spawn().ok()?;
    let deadline = Instant::now() + timeout;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => return child.wait_with_output().ok(),
            Ok(None) => {
                if Instant::now() >= deadline {
                    // 超时就结束子进程：Windows 上「卡住的系统程序」往往挂着模态框，
                    // 不杀掉它会连带把调用方一起钉住
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(_) => return None,
        }
    }
}

// ---------------------------------------------------------------------------
// lease 数据结构与读写
// ---------------------------------------------------------------------------

/// 进程身份（lease 里的 shell / backend 条目）：三要素。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LeaseProcess {
    pub pid: u32,
    /// 进程创建时间：Windows FILETIME（100ns，UTC）的十进制字符串。
    /// 外壳这一份必须是**外壳主进程自己**的（GetCurrentProcessId + GetProcessTimes）。
    pub created_filetime: String,
    /// 映像路径（Win32 形式）。记下来才能凑齐三要素，防止 PID 复用被当成"就是它"。
    pub exe: String,
}

/// 后端进程的身份（lease 里的 backend 条目）。字段与 shell 相同，单独一个类型是为了
/// 让「backend 才是锁住 qio-backend.exe 的那个进程」这件事在类型上看得见。
pub type LeaseBackend = LeaseProcess;

/// 一份完整的 lease。内容里**没有**任何密钥/令牌（它只是一个所有权记录）。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Lease {
    pub schema: u32,
    pub install_dir: String,
    pub shell: LeaseProcess,
    pub backend: LeaseBackend,
    pub started_at: String,
}

/// lease 判定失败的原因（机器可读，进 --json 与日志；不含敏感信息）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LeaseErrorKind {
    /// 文件不存在
    Missing,
    /// 文件存在但读不出来（权限/IO）
    Unreadable,
    /// 不是合法 JSON，或字段缺失
    InvalidJson,
    /// schema 不是 1（不认识的版本）
    SchemaMismatch,
    /// lease 里的 install_dir 与调用方传入的安装目录不是同一个
    InstallDirMismatch,
}

impl LeaseErrorKind {
    /// 机器可读的 reason 字符串。
    pub fn reason(self) -> &'static str {
        match self {
            LeaseErrorKind::Missing => "lease_missing",
            LeaseErrorKind::Unreadable => "lease_unreadable",
            LeaseErrorKind::InvalidJson => "lease_invalid",
            LeaseErrorKind::SchemaMismatch => "lease_schema_mismatch",
            LeaseErrorKind::InstallDirMismatch => "install_dir_mismatch",
        }
    }
}

#[derive(Debug, Clone)]
pub struct LeaseError {
    pub kind: LeaseErrorKind,
    pub detail: String,
}

impl fmt::Display for LeaseError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{}（{}）", self.detail, self.kind.reason())
    }
}

impl std::error::Error for LeaseError {}

/// 旧版单文件 lease 的固定路径：<install_dir>\sidecar.lease.json。
///
/// 保留它是为了兼容（NSIS 卸载钩子、e2e 脚本、老帮助程序）；**权威记录**是
/// [`instance_lease_path`] 那份按 pid 命名的文件。
pub fn lease_path(install_dir: &Path) -> PathBuf {
    install_dir.join(LEASE_FILE_NAME)
}

/// 外壳 exe 所在目录 = 本安装实例的安装目录。
pub fn shell_install_dir() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    exe.parent().map(|dir| dir.to_path_buf())
}

/// 路径归一化，**只用于比较**（不用于拼路径）。
///
/// Windows 路径大小写不敏感；canonicalize 会带上 \\?\ 前缀；调用方传进来的目录
/// 可能带结尾分隔符。这三件事都不该让「同一个目录」被判成两个。
pub fn normalize_dir(path: &Path) -> String {
    normalize_path_str(&path.to_string_lossy())
}

fn normalize_path_str(raw: &str) -> String {
    let mut text = raw.trim().replace('/', "\\");
    if let Some(rest) = text.strip_prefix(r"\\?\") {
        text = rest.to_string();
    }
    while text.len() > 3 && text.ends_with('\\') {
        text.pop();
    }
    text.to_ascii_lowercase()
}

/// 两个路径是否指向同一个文件/目录（只做上面的归一化后比较）。
fn same_path(a: &str, b: &str) -> bool {
    normalize_path_str(a) == normalize_path_str(b)
}

/// 写 lease：先写临时文件再原子替换（rename 在 Windows 上是 MoveFileEx + REPLACE_EXISTING）。
///
/// 为什么必须原子：卸载器随时可能读这份文件，半夜读到写了一半的 JSON 就会把
/// 「本实例还活着」误判成「lease 非法 → 宁可不杀」，该收的进程收不掉。
pub fn write_lease(install_dir: &Path, lease: &Lease) -> Result<PathBuf, String> {
    write_lease_to(&lease_path(install_dir), install_dir, lease)
}

/// 写「本实例」的权威记录：`sidecar.lease.<shell_pid>.json`。
///
/// 每个实例一份文件 → 第二个实例不会覆盖第一个的记录，退出时也只删自己那份。
pub fn write_instance_lease(install_dir: &Path, lease: &Lease) -> Result<PathBuf, String> {
    write_lease_to(
        &instance_lease_path(install_dir, lease.shell.pid),
        install_dir,
        lease,
    )
}

/// 写旧版单文件名那份**兼容镜像**。
///
/// 规则：如果这个名字已经被**另一个还活着的实例**占着，就**不覆盖**（否则又退回
/// "后写覆盖先写"）；否则写成本实例的记录。返回 `Ok(None)` 表示"让给别人，没写"。
pub fn write_legacy_mirror(install_dir: &Path, lease: &Lease) -> Result<Option<PathBuf>, String> {
    let path = lease_path(install_dir);
    if let Ok(existing) = read_lease_file(&path, install_dir) {
        if !same_instance(&existing, lease) && instance_is_running(&existing) {
            return Ok(None);
        }
    }
    write_lease_to(&path, install_dir, lease).map(Some)
}

/// 只删「记的正是这个 pid 且三要素对得上」的旧版镜像（退出路径用；别人的记录一律不动）。
pub fn remove_legacy_mirror_if_owned(install_dir: &Path, shell_pid: u32) -> Result<bool, String> {
    let path = lease_path(install_dir);
    let Ok(existing) = read_lease_file(&path, install_dir) else {
        return Ok(false);
    };
    if existing.shell.pid != shell_pid || !record_matches_current_process(&existing.shell) {
        return Ok(false);
    }
    remove_lease_at(&path)?;
    Ok(true)
}

fn write_lease_to(path: &Path, install_dir: &Path, lease: &Lease) -> Result<PathBuf, String> {
    if lease.schema != LEASE_SCHEMA {
        return Err(format!(
            "拒绝写 schema={} 的 lease（只写 {LEASE_SCHEMA}）",
            lease.schema
        ));
    }
    std::fs::create_dir_all(install_dir)
        .map_err(|err| format!("建目录 {} 失败：{err}", install_dir.display()))?;
    let file_name = path
        .file_name()
        .map(|name| name.to_string_lossy().to_string())
        .unwrap_or_else(|| LEASE_FILE_NAME.to_string());
    // 临时名带 pid：两个实例同时写各自的文件也不会撞（它们连文件名都不同）
    let tmp_path = install_dir.join(format!("{file_name}.tmp{}", std::process::id()));
    let mut body =
        serde_json::to_string_pretty(lease).map_err(|err| format!("序列化 lease 失败：{err}"))?;
    body.push('\n');
    std::fs::write(&tmp_path, body.as_bytes())
        .map_err(|err| format!("写临时文件 {} 失败：{err}", tmp_path.display()))?;
    if let Err(err) = std::fs::rename(&tmp_path, path) {
        let _ = std::fs::remove_file(&tmp_path);
        return Err(format!("原子替换 {} 失败：{err}", path.display()));
    }
    Ok(path.to_path_buf())
}

/// 读一份 lease 文件并做全部静态校验：可读 / 合法 JSON / schema=1 / install_dir 一致。
fn read_lease_file(path: &Path, install_dir: &Path) -> Result<Lease, LeaseError> {
    let raw = match std::fs::read_to_string(path) {
        Ok(raw) => raw,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
            return Err(LeaseError {
                kind: LeaseErrorKind::Missing,
                detail: format!("{} 不存在", path.display()),
            })
        }
        Err(err) => {
            return Err(LeaseError {
                kind: LeaseErrorKind::Unreadable,
                detail: format!("读 {} 失败：{err}", path.display()),
            })
        }
    };
    let lease: Lease = serde_json::from_str(&raw).map_err(|err| LeaseError {
        kind: LeaseErrorKind::InvalidJson,
        detail: format!("{} 不是合法的 lease JSON：{err}", path.display()),
    })?;
    if lease.schema != LEASE_SCHEMA {
        return Err(LeaseError {
            kind: LeaseErrorKind::SchemaMismatch,
            detail: format!(
                "lease schema={}，本帮助程序只认 {LEASE_SCHEMA}",
                lease.schema
            ),
        });
    }
    if normalize_dir(Path::new(&lease.install_dir)) != normalize_dir(install_dir) {
        return Err(LeaseError {
            kind: LeaseErrorKind::InstallDirMismatch,
            detail: format!(
                "lease 记的安装目录是 {}，本次卸载的是 {}",
                lease.install_dir,
                install_dir.display()
            ),
        });
    }
    Ok(lease)
}

/// 读旧版单文件 lease（兼容入口，行为与历史一致）。
pub fn read_lease(install_dir: &Path) -> Result<Lease, LeaseError> {
    read_lease_file(&lease_path(install_dir), install_dir)
}

/// 两份记录是不是**同一个实例**（三要素：pid + 创建时间 + 映像路径）。
fn same_instance(a: &Lease, b: &Lease) -> bool {
    a.shell.pid == b.shell.pid
        && a.shell.created_filetime == b.shell.created_filetime
        && same_path(&a.shell.exe, &b.shell.exe)
}

/// 记录里的三要素是不是**当前这个进程**（用于"只删自己那份"）。
fn record_matches_current_process(record: &LeaseProcess) -> bool {
    if record.pid != std::process::id() {
        return false;
    }
    let filetime = process_created_filetime(record.pid);
    let exe = process_image_path(record.pid);
    match (filetime, exe) {
        (Some(filetime), Some(exe)) => {
            filetime == record.created_filetime && same_path(&exe, &record.exe)
        }
        _ => false,
    }
}

/// 删 lease（幂等：文件本来就不在也算成功）。
pub fn remove_lease_at(path: &Path) -> Result<(), String> {
    match std::fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(format!("删 {} 失败：{err}", path.display())),
    }
}

/// 删安装目录下的 lease（幂等）。
pub fn remove_lease(install_dir: &Path) -> Result<(), String> {
    remove_lease_at(&lease_path(install_dir))
}

// ---------------------------------------------------------------------------
// 多实例：扫描 / 识别 / 清理
// ---------------------------------------------------------------------------

/// 安装目录里的一份 lease 记录。
#[derive(Debug, Clone)]
pub struct LeaseCandidate {
    pub path: PathBuf,
    pub lease: Lease,
    /// 旧版单文件名（兼容镜像）那份
    pub legacy: bool,
}

/// 扫描结果：可用记录 + 解析不过的记录（后者不参与判定，但原因要看得见）。
#[derive(Debug, Clone, Default)]
pub struct LeaseScan {
    pub candidates: Vec<LeaseCandidate>,
    pub errors: Vec<(LeaseErrorKind, String)>,
}

/// 扫出安装目录下**所有**实例的 lease 记录。
///
/// * 兼容旧版单文件（`sidecar.lease.json`）与新的按实例文件（`sidecar.lease.<pid>.json`）；
/// * 同一个实例同时有镜像与权威文件时**只留一份**（优先 per-pid 那份）；
/// * 顺序稳定：per-pid 在前、同类按 shell pid 升序（判定结果可复现）。
pub fn scan_leases(install_dir: &Path) -> Result<LeaseScan, LeaseError> {
    let entries = std::fs::read_dir(install_dir).map_err(|err| LeaseError {
        kind: if err.kind() == std::io::ErrorKind::NotFound {
            LeaseErrorKind::Missing
        } else {
            LeaseErrorKind::Unreadable
        },
        detail: format!("读目录 {} 失败：{err}", install_dir.display()),
    })?;
    let mut scan = LeaseScan::default();
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !is_lease_file_name(&name) {
            continue;
        }
        let path = entry.path();
        match read_lease_file(&path, install_dir) {
            Ok(lease) => scan.candidates.push(LeaseCandidate {
                path,
                lease,
                legacy: name == LEASE_FILE_NAME,
            }),
            Err(err) => scan.errors.push((err.kind, err.detail)),
        }
    }
    scan.candidates
        .sort_by_key(|candidate| (candidate.legacy, candidate.lease.shell.pid));
    let mut deduped: Vec<LeaseCandidate> = Vec::new();
    for candidate in scan.candidates {
        if deduped
            .iter()
            .any(|kept| same_instance(&kept.lease, &candidate.lease))
        {
            continue;
        }
        deduped.push(candidate);
    }
    scan.candidates = deduped;
    Ok(scan)
}

/// 这个实例（记录里的外壳）是不是**还在跑**：三要素对得上且进程活着。
pub fn instance_is_running(lease: &Lease) -> bool {
    matches!(
        probe_process(lease.shell.pid, &lease.shell.created_filetime, &lease.shell.exe),
        Probe::Ours(guard) if guard.is_alive()
    )
}

/// 安装目录下**正在运行**的其它实例（`exclude_shell_pid` 排除自己）。
///
/// 外壳启动时用它做「重复启动同目录」的识别与日志：能看见已有实例，而不是把它的记录覆盖掉。
pub fn live_instances(install_dir: &Path, exclude_shell_pid: u32) -> Vec<LeaseCandidate> {
    match scan_leases(install_dir) {
        Ok(scan) => scan
            .candidates
            .into_iter()
            .filter(|candidate| {
                candidate.lease.shell.pid != exclude_shell_pid
                    && instance_is_running(&candidate.lease)
            })
            .collect(),
        Err(_) => Vec::new(),
    }
}

/// 已退出外壳留下、但后端进程仍活着的 pid（按 lease 三要素核验）。
///
/// 重置恢复时，正常后端不会启动；这里用来确认旧实例的后端进程树真的结束了，
/// 然后才允许删除正在被它占用的数据库/文件。
pub fn stale_instance_backend_pids(install_dir: &Path, exclude_shell_pid: u32) -> Vec<u32> {
    #[cfg(windows)]
    {
        let Ok(scan) = scan_leases(install_dir) else {
            return Vec::new();
        };
        let mut out: Vec<u32> = Vec::new();
        for candidate in scan.candidates {
            if candidate.lease.shell.pid == exclude_shell_pid
                || instance_is_running(&candidate.lease)
            {
                continue;
            }
            if let Probe::Ours(guard) = probe_process(
                candidate.lease.backend.pid,
                &candidate.lease.backend.created_filetime,
                &candidate.lease.backend.exe,
            ) {
                if guard.is_alive() {
                    out.push(candidate.lease.backend.pid);
                }
            }
        }
        out.sort_unstable();
        out.dedup();
        out
    }
    #[cfg(not(windows))]
    {
        let _ = (install_dir, exclude_shell_pid);
        Vec::new()
    }
}

/// 找一份「backend 三要素仍在、pid 与调用方一致」的 lease（重置恢复用）。
///
/// 旧版重置记录只留了 `backend_pid`：一个 pid 不能证明归属，必须用 lease 里保存的
/// 三要素（pid + 创建时间 + 映像路径）补足身份，才能继续结束进程。**只是 pid 相同不算**：
/// 三要素对不上就当作记录已失效（宁可不杀）。
pub fn lease_for_backend_pid(install_dir: &Path, backend_pid: u32) -> Option<Lease> {
    let scan = scan_leases(install_dir).ok()?;
    for candidate in scan.candidates {
        if candidate.lease.backend.pid != backend_pid {
            continue;
        }
        if let Probe::Ours(guard) = probe_process(
            candidate.lease.backend.pid,
            &candidate.lease.backend.created_filetime,
            &candidate.lease.backend.exe,
        ) {
            if guard.is_alive() {
                return Some(candidate.lease);
            }
        }
    }
    None
}

/// 删掉「外壳进程已经不存在」的实例记录（崩溃残留）。
///
/// 只删**确定不存在**的：pid 还在（可能是复用）就一律保留 —— 宁可不删，也不误删活实例的记录。
pub fn prune_dead_instance_leases(install_dir: &Path) -> Vec<PathBuf> {
    let Ok(scan) = scan_leases(install_dir) else {
        return Vec::new();
    };
    let mut removed: Vec<PathBuf> = Vec::new();
    for candidate in scan.candidates {
        if process_created_filetime(candidate.lease.shell.pid).is_some() {
            continue;
        }
        if remove_lease_at(&candidate.path).is_ok() {
            removed.push(candidate.path);
        }
    }
    removed
}

/// 由外壳调用：把「本实例」的进程身份读出来，组成一份 lease 内容。
///
/// 读不到任何一项身份就**不写**：写一份没法核验的 lease 等于给卸载器一个假的把柄。
/// shell_pid 传外壳主进程自己的 pid（std::process::id()），创建时间由这里用
/// GetProcessTimes 读出来 —— 即"外壳主进程自己的创建时间"，不是任何子进程的。
pub fn lease_for_current_processes(
    install_dir: &Path,
    shell_pid: u32,
    backend_pid: u32,
    backend_exe: Option<String>,
) -> Result<Lease, String> {
    let shell_filetime = process_created_filetime(shell_pid).ok_or_else(|| {
        format!("读不到外壳进程（pid {shell_pid}）的创建时间，不写无法核验的 lease")
    })?;
    let shell_exe = process_image_path(shell_pid).ok_or_else(|| {
        format!("读不到外壳进程（pid {shell_pid}）的映像路径，不写无法核验的 lease")
    })?;
    let backend_filetime = process_created_filetime(backend_pid).ok_or_else(|| {
        format!("读不到后端进程（pid {backend_pid}）的创建时间，不写无法核验的 lease")
    })?;
    let backend_exe = match backend_exe {
        Some(exe) => exe,
        None => process_image_path(backend_pid).ok_or_else(|| {
            format!("读不到后端进程（pid {backend_pid}）的映像路径，不写无法核验的 lease")
        })?,
    };
    Ok(Lease {
        schema: LEASE_SCHEMA,
        install_dir: install_dir.to_string_lossy().to_string(),
        shell: LeaseProcess {
            pid: shell_pid,
            created_filetime: shell_filetime,
            exe: shell_exe,
        },
        backend: LeaseBackend {
            pid: backend_pid,
            created_filetime: backend_filetime,
            exe: backend_exe,
        },
        started_at: iso8601_utc(SystemTime::now()),
    })
}

/// UTC 时间戳（2026-10-03T02:00:00Z）。自己算，不引入时间库：
/// 这里只需要一个可读的「什么时候开始的」，不值得为它加依赖。
pub fn iso8601_utc(now: SystemTime) -> String {
    let secs = now
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        rem / 3600,
        (rem % 3600) / 60,
        rem % 60
    )
}

/// 把「1970-01-01 起的天数」换成公历年月日（Howard Hinnant 的 civil_from_days）。
fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64; // [0, 146096]
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let year = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100); // [0, 365]
    let mp = (5 * doy + 2) / 153; // [0, 11]
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32; // [1, 31]
    let month = if mp < 10 { mp + 3 } else { mp - 9 } as u32; // [1, 12]
    (if month <= 2 { year + 1 } else { year }, month, day)
}

// ---------------------------------------------------------------------------
// 进程身份：句柄 + 三要素
// ---------------------------------------------------------------------------

/// 一个「已打开」的进程句柄。
///
/// 为什么要持有句柄而不是每次按 pid 重查：**句柄在手时这个 pid 不会被系统复用**
/// （进程对象还有引用，PID 属于对象）。于是「验身份 → 结束它」之间不存在 PID 复用窗口，
/// 这比「查一次再 taskkill /PID」更强 —— 卸载时误杀别人是不可接受的。
#[cfg(windows)]
pub struct ProcessGuard {
    handle: windows_sys::Win32::Foundation::HANDLE,
    pid: u32,
    /// 打开时是否拿到了 PROCESS_TERMINATE（拿不到仍然可以读身份，只是不能用句柄结束）
    can_terminate: bool,
}

// 句柄只在调用线程内使用；显式声明是为了能放进闭包/结构体里跨线程传递
#[cfg(windows)]
unsafe impl Send for ProcessGuard {}
#[cfg(windows)]
unsafe impl Sync for ProcessGuard {}

#[cfg(windows)]
impl ProcessGuard {
    /// 按 pid 打开。进程不存在 → None。
    ///
    /// 优先连 PROCESS_TERMINATE 一起申请（这样"结束它"可以走句柄，不依赖 taskkill 能否
    /// 在进程列表里看到这个 pid）；拿不到就退回只查询权限 —— 身份判定照常，只是不能用句柄结束。
    pub fn open(pid: u32) -> Option<ProcessGuard> {
        use windows_sys::Win32::System::Threading::{
            OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_TERMINATE,
        };
        unsafe {
            let full = OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE,
                0,
                pid,
            );
            if !full.is_null() {
                return Some(ProcessGuard {
                    handle: full,
                    pid,
                    can_terminate: true,
                });
            }
            let query_only = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if query_only.is_null() {
                return None;
            }
            Some(ProcessGuard {
                handle: query_only,
                pid,
                can_terminate: false,
            })
        }
    }

    /// 用**句柄**结束这个进程（TerminateProcess）。
    ///
    /// 为什么需要它（2026-10-03 实测）：taskkill 靠"能在进程列表里看到这个 pid"工作，
    /// 而在受限环境里有些进程它看不到（taskkill 报 "The process ... not found"），
    /// 可我们手里明明握着这个进程的句柄。句柄路径还更强：句柄在手 → 身份已核验过，
    /// 且这个 pid 不会被系统复用（进程对象仍被引用）。
    ///
    /// 注意：它只结束**这一个**进程，不带 /T。所以只用于外壳（外壳一死，它的 job 句柄
    /// 随进程消失 → 整棵树由系统收）；后端仍然只走 taskkill /T，避免留下 onefile 的 child。
    pub fn terminate(&self) -> (bool, String) {
        use windows_sys::Win32::System::Threading::TerminateProcess;
        if !self.can_terminate {
            return (false, "打开时没拿到 PROCESS_TERMINATE 权限".to_string());
        }
        let ok = unsafe { TerminateProcess(self.handle, 1) };
        if ok != 0 {
            (true, "TerminateProcess(句柄)".to_string())
        } else {
            (
                false,
                format!(
                    "TerminateProcess 失败：{}",
                    std::io::Error::last_os_error()
                ),
            )
        }
    }

    pub fn pid(&self) -> u32 {
        self.pid
    }

    /// 创建时间（FILETIME 十进制字符串）。用**句柄**读，不受 PID 复用影响。
    pub fn created_filetime(&self) -> Option<String> {
        use windows_sys::Win32::Foundation::FILETIME;
        use windows_sys::Win32::System::Threading::GetProcessTimes;
        unsafe {
            let mut creation: FILETIME = std::mem::zeroed();
            let mut exit: FILETIME = std::mem::zeroed();
            let mut kernel: FILETIME = std::mem::zeroed();
            let mut user: FILETIME = std::mem::zeroed();
            if GetProcessTimes(self.handle, &mut creation, &mut exit, &mut kernel, &mut user) == 0 {
                return None;
            }
            Some(filetime_to_decimal(&creation))
        }
    }

    /// 映像路径（QueryFullProcessImageNameW，Win32 形式）。用**句柄**读。
    pub fn exe(&self) -> Option<String> {
        use windows_sys::Win32::System::Threading::QueryFullProcessImageNameW;
        unsafe {
            let mut buf = vec![0u16; 32_768];
            let mut size = buf.len() as u32;
            if QueryFullProcessImageNameW(self.handle, 0, buf.as_mut_ptr(), &mut size) == 0 {
                return None;
            }
            buf.truncate(size as usize);
            Some(String::from_utf16_lossy(&buf))
        }
    }

    /// 进程是否还活着：看这个**句柄**的退出码是不是 STILL_ACTIVE。
    ///
    /// 不能只看 OpenProcess 成不成功：我们自己持有句柄时，进程退出后进程对象仍然存在，
    /// OpenProcess 照样成功 —— 那会把「已经死了」判成「还活着」。
    pub fn is_alive(&self) -> bool {
        use windows_sys::Win32::Foundation::STILL_ACTIVE;
        use windows_sys::Win32::System::Threading::GetExitCodeProcess;
        unsafe {
            let mut code: u32 = 0;
            if GetExitCodeProcess(self.handle, &mut code) == 0 {
                return false;
            }
            code == STILL_ACTIVE as u32
        }
    }

    /// 三要素是否与 lease 记录一致（pid 由 open 保证，剩下创建时间 + 映像路径）。
    pub fn matches(&self, created_filetime: &str, exe: &str) -> bool {
        match (self.created_filetime(), self.exe()) {
            (Some(filetime), Some(path)) => filetime == created_filetime && same_path(&path, exe),
            _ => false,
        }
    }
}

#[cfg(windows)]
impl Drop for ProcessGuard {
    fn drop(&mut self) {
        unsafe { windows_sys::Win32::Foundation::CloseHandle(self.handle) };
    }
}

/// 非 Windows 占位：本产品只在 Windows 上安装，但 lib 要能跨平台编译（同 main.rs 的写法）。
#[cfg(not(windows))]
pub struct ProcessGuard {
    pid: u32,
}

#[cfg(not(windows))]
impl ProcessGuard {
    pub fn open(_pid: u32) -> Option<ProcessGuard> {
        None
    }
    pub fn pid(&self) -> u32 {
        self.pid
    }
    pub fn created_filetime(&self) -> Option<String> {
        None
    }
    pub fn exe(&self) -> Option<String> {
        None
    }
    pub fn is_alive(&self) -> bool {
        false
    }
    pub fn matches(&self, _created_filetime: &str, _exe: &str) -> bool {
        false
    }
    pub fn terminate(&self) -> (bool, String) {
        (false, "非 Windows 平台不支持".to_string())
    }
}

#[cfg(windows)]
fn filetime_to_decimal(ft: &windows_sys::Win32::Foundation::FILETIME) -> String {
    (((ft.dwHighDateTime as u64) << 32) | ft.dwLowDateTime as u64).to_string()
}

/// 按 pid 读创建时间（FILETIME 十进制字符串）。进程不存在或读不到 → None。
pub fn process_created_filetime(pid: u32) -> Option<String> {
    ProcessGuard::open(pid)?.created_filetime()
}

/// 按 pid 读映像路径（Win32 形式）。进程不存在或读不到 → None。
pub fn process_image_path(pid: u32) -> Option<String> {
    ProcessGuard::open(pid)?.exe()
}

/// 一个 pid 的探测结果。
enum Probe {
    /// pid 上没有进程（已经退出 / 打不开）
    Gone,
    /// pid 上有进程，但身份对不上（PID 复用、映像路径不同）—— 附上实际身份供诊断
    Foreign(String),
    /// 三要素都对得上；句柄在手可以判存活（可能已退出，但进程对象还在）
    Ours(ProcessGuard),
}

fn probe_process(pid: u32, created_filetime: &str, exe: &str) -> Probe {
    match ProcessGuard::open(pid) {
        None => Probe::Gone,
        Some(guard) => {
            let actual_filetime = guard.created_filetime();
            let actual_exe = guard.exe();
            let filetime_ok = actual_filetime.as_deref() == Some(created_filetime);
            let exe_ok = actual_exe
                .as_deref()
                .map(|path| same_path(path, exe))
                .unwrap_or(false);
            if filetime_ok && exe_ok {
                return Probe::Ours(guard);
            }
            // 精确到字段：卸载日志里必须一眼看出是"创建时间"还是"映像路径"对不上，
            // 否则只能靠猜（第一版只打印整串，排查时吃过亏）。
            let mut parts: Vec<String> = Vec::new();
            if !filetime_ok {
                parts.push(format!(
                    "创建时间不符：lease={created_filetime} 实际={}",
                    actual_filetime.unwrap_or_else(|| "读不到".to_string())
                ));
            }
            if !exe_ok {
                parts.push(format!(
                    "映像路径不符：lease={exe} 实际={}",
                    actual_exe.unwrap_or_else(|| "读不到".to_string())
                ));
            }
            Probe::Foreign(parts.join("；"))
        }
    }
}

/// 身份三要素对得上（不论死活）。
fn identity_ok(probe: &Probe) -> bool {
    matches!(probe, Probe::Ours(_))
}

/// 身份对得上**且**还活着。
fn alive_ok(probe: &Probe) -> bool {
    matches!(probe, Probe::Ours(guard) if guard.is_alive())
}

/// 取走「身份对得上且活着」的句柄；其他情况返回 None（= 没有可收的目标）。
fn take_alive(probe: Probe) -> Option<ProcessGuard> {
    match probe {
        Probe::Ours(guard) if guard.is_alive() => Some(guard),
        _ => None,
    }
}

/// 给人看的短说明（进报告与日志）。
fn describe_probe(probe: &Probe, label: &str, pid: u32) -> String {
    match probe {
        Probe::Gone => format!("{label} pid {pid} 已经不在"),
        Probe::Foreign(actual) => format!("{label} pid {pid} 的身份对不上（{actual}）"),
        Probe::Ours(guard) if guard.is_alive() => String::new(),
        Probe::Ours(_) => format!("{label} pid {pid} 已经退出"),
    }
}

/// 「记录里的旧进程」核验结果（重置恢复用；不猜、不杀）。
pub enum RecordedProcessProbe {
    /// 这个 pid 上没有进程：记录里的进程已经退出。
    Gone,
    /// pid 上是**别的**进程（创建时间/映像路径不符）：PID 被复用，旧进程已退出。
    ///
    /// 带上实际读到的创建时间/映像路径，调用方据此显示「为什么判成复用」。
    Recycled {
        created_filetime: String,
        exe: String,
    },
    /// 三要素对得上；句柄在手（可能已经退出，用 `is_alive` 判断）。
    ///
    /// 调用方必须**继续用这个句柄**结束进程 —— 核验与结束之间不允许再按 pid 重新定位。
    Verified(ProcessGuard),
    /// 打不开或读不出身份（权限等）：无法核验 —— 调用方必须停下来，不能猜。
    Unverifiable(String),
}

/// 按 pid 打开进程并核验三要素（重置恢复路径的唯一入口）。
///
/// 与 `process_alive(pid)` 的区别：这里区分「pid 上没有进程」「pid 被复用」「读不出身份」
/// 三种事实。只有三要素对得上才给句柄；PID 复用不算「还活着」，权限不足也不算「已退出」。
pub fn probe_recorded_process(
    pid: u32,
    created_filetime: &str,
    exe: &str,
) -> RecordedProcessProbe {
    #[cfg(windows)]
    {
        match ProcessGuard::open(pid) {
            Some(guard) => {
                // 已经退出的进程对象（句柄还活着时系统不会复用它的 pid）：身份读不全也很正常。
                // 「退出码 != STILL_ACTIVE」本身就是结论 —— 记录里的进程已经退出，不是无法核验。
                if !guard.is_alive() {
                    return RecordedProcessProbe::Gone;
                }
                match (guard.created_filetime(), guard.exe()) {
                    (Some(actual_filetime), Some(actual_exe)) => {
                        if actual_filetime == created_filetime && same_path(&actual_exe, exe) {
                            RecordedProcessProbe::Verified(guard)
                        } else {
                            RecordedProcessProbe::Recycled {
                                created_filetime: actual_filetime,
                                exe: actual_exe,
                            }
                        }
                    }
                    _ => RecordedProcessProbe::Unverifiable(format!(
                        "读不出进程 pid {pid} 的身份（权限不足），不能确认它是不是旧后端"
                    )),
                }
            }
            None => {
                // OpenProcess 对不存在的 pid 报 ERROR_INVALID_PARAMETER(87)；
                // 其它错误（典型是 ERROR_ACCESS_DENIED）说明 pid 上可能还有进程，不能当成已退出。
                let code = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
                if code == 87 {
                    RecordedProcessProbe::Gone
                } else {
                    RecordedProcessProbe::Unverifiable(format!(
                        "无法打开 pid {pid}（os error {code}），不能确认它是不是旧后端"
                    ))
                }
            }
        }
    }
    #[cfg(not(windows))]
    {
        // 产品只发布 Windows；非 Windows 没有这套身份核验，按 process_alive 的口径视为已退出。
        let _ = (created_filetime, exe);
        RecordedProcessProbe::Gone
    }
}

/// 一个 pid 上「有没有进程」的结论（不核验身份，只看能否打开）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ProcessPresence {
    /// 这个 pid 上没有进程
    Missing,
    /// 这个 pid 上有进程（身份未知）
    Present,
    /// 打不开，无法判断
    Unreadable(String),
}

/// 只看 pid 上有没有进程。用于旧记录只有 pid、又没有 lease 时的保守判定：
/// 只有**确定没有进程**才允许当作「旧后端已退出」；有进程或打不开都必须停下来。
pub fn probe_process_presence(pid: u32) -> ProcessPresence {
    #[cfg(windows)]
    {
        if ProcessGuard::open(pid).is_some() {
            return ProcessPresence::Present;
        }
        let code = std::io::Error::last_os_error().raw_os_error().unwrap_or(0);
        if code == 87 {
            ProcessPresence::Missing
        } else {
            ProcessPresence::Unreadable(format!(
                "无法打开 pid {pid}（os error {code}），不能确认它是不是旧后端"
            ))
        }
    }
    #[cfg(not(windows))]
    {
        let _ = pid;
        ProcessPresence::Missing
    }
}

// ---------------------------------------------------------------------------
// 结束进程：只按 pid（可带 /T）
// ---------------------------------------------------------------------------

/// 跑一次 taskkill，返回（是否成功，说明）。
///
/// 说明里带上 taskkill 自己的输出：卸载日志里"为什么没杀掉"必须看得见原因
/// （Access denied / 找不到进程 / 超时），而不是只有一句"失败了"。
fn taskkill(args: &[&str]) -> (bool, String) {
    let mut cmd = std::process::Command::new("taskkill");
    cmd.args(args);
    match run_command_with_timeout(&mut cmd, KILL_TIMEOUT) {
        Some(out) => {
            let stdout = String::from_utf8_lossy(&out.stdout).trim().to_string();
            let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
            let note = match (stdout.is_empty(), stderr.is_empty()) {
                (false, false) => format!("{stdout} {stderr}"),
                (false, true) => stdout,
                (true, false) => stderr,
                (true, true) => format!("退出码 {:?}", out.status.code()),
            };
            (out.status.success(), note)
        }
        None => (
            false,
            format!("taskkill {} 超时或启动失败", args.join(" ")),
        ),
    }
}

/// 按 **pid** 结束整棵进程树（taskkill /PID <pid> /T /F）。
///
/// 为什么必须带 /T：onefile 的 launcher 被杀掉之后，真正提供服务的 child 还活着，
/// 它会锁住 qio-backend.exe，安装器报 Can't write（同 main.rs 里的注释）。
/// 为什么绝不按名字：开发实例、测试实例、其它安装实例都不能被误伤。
pub fn kill_tree_by_pid(pid: u32) -> bool {
    kill_tree_by_pid_verbose(pid).0
}

/// 同上，但把 taskkill 的说明一起带回来（卸载日志要能看见"为什么没杀掉"）。
pub fn kill_tree_by_pid_verbose(pid: u32) -> (bool, String) {
    taskkill(&["/PID", &pid.to_string(), "/T", "/F"])
}

/// 按 **pid** 结束单个进程（taskkill /PID <pid> /F），不带 /T。
pub fn kill_pid(pid: u32) -> bool {
    kill_pid_verbose(pid).0
}

/// 同上，但带 taskkill 的说明。
pub fn kill_pid_verbose(pid: u32) -> (bool, String) {
    taskkill(&["/PID", &pid.to_string(), "/F"])
}

// ---------------------------------------------------------------------------
// 窗口：给外壳发 WM_CLOSE（优雅退出路径）
// ---------------------------------------------------------------------------

/// 向 pid 拥有的顶层窗口发 WM_CLOSE；投递成功 → true。
///
/// 为什么是「pid 拥有的窗口」而不是广播：绝不误关用户正在用的其它窗口。
/// 为什么要挑窗口：进程可能有多个顶层窗口（WebView2 的消息泵、伪控制台……），
/// 关错了那个不会让应用退出，于是白等一整个超时。挑法 = 打分：
/// 可见(+4) + 有标题(+2) + 不是工具窗口(+1)，取分最高者，并列时取先枚举到的（Z 序）。
#[cfg(windows)]
pub fn post_close_to_pid(pid: u32) -> bool {
    let Some(hwnd) = best_window_for_pid(pid) else {
        return false;
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_CLOSE};
    unsafe { PostMessageW(hwnd, WM_CLOSE, 0, 0) != 0 }
}

#[cfg(not(windows))]
pub fn post_close_to_pid(_pid: u32) -> bool {
    false
}

/// pid 是否有可用的顶层窗口（测试夹具等窗口出现时用；与判定用的是同一套挑选逻辑）。
#[cfg(windows)]
pub fn has_top_level_window(pid: u32) -> bool {
    best_window_for_pid(pid).is_some()
}

#[cfg(not(windows))]
pub fn has_top_level_window(_pid: u32) -> bool {
    false
}

/// 明确不碰的辅助窗口类名：它们不是应用主窗口，关了也不会让外壳退出。
#[cfg(windows)]
fn is_helper_window_class(class: &str) -> bool {
    const HELPERS: [&str; 6] = [
        "Chrome_MessagePumpWindow",
        "PseudoConsoleWindow",
        "GDI+ Hook Window Class",
        "Default IME",
        "MSCTFIME UI",
        "IME",
    ];
    HELPERS.iter().any(|helper| class.eq_ignore_ascii_case(helper))
        || class.starts_with(".NET-BroadcastEventWindow")
}

#[cfg(windows)]
fn best_window_for_pid(pid: u32) -> Option<windows_sys::Win32::Foundation::HWND> {
    use windows_sys::Win32::Foundation::{HWND, LPARAM};
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetClassNameW, GetWindowLongW, GetWindowTextW, GetWindowThreadProcessId,
        IsWindowVisible, GWL_EXSTYLE, WS_EX_TOOLWINDOW,
    };

    struct Ctx {
        pid: u32,
        best: HWND,
        best_score: i32,
    }

    unsafe extern "system" fn visit(hwnd: HWND, lparam: LPARAM) -> i32 {
        let ctx = &mut *(lparam as *mut Ctx);
        let mut owner: u32 = 0;
        GetWindowThreadProcessId(hwnd, &mut owner);
        if owner == ctx.pid {
            let mut title = [0u16; 256];
            let title_len = GetWindowTextW(hwnd, title.as_mut_ptr(), title.len() as i32);
            let mut class_buf = [0u16; 256];
            let class_len = GetClassNameW(hwnd, class_buf.as_mut_ptr(), class_buf.len() as i32);
            let class = String::from_utf16_lossy(&class_buf[..class_len.max(0) as usize]);
            if !is_helper_window_class(&class) {
                let visible = IsWindowVisible(hwnd) != 0;
                let has_title = title_len > 0;
                let is_tool = (GetWindowLongW(hwnd, GWL_EXSTYLE) as u32 & WS_EX_TOOLWINDOW) != 0;
                let score = if visible { 4 } else { 0 }
                    + if has_title { 2 } else { 0 }
                    + if is_tool { 0 } else { 1 };
                if score > ctx.best_score {
                    ctx.best_score = score;
                    ctx.best = hwnd;
                }
            }
        }
        1
    }

    let mut ctx = Ctx {
        pid,
        best: std::ptr::null_mut(),
        best_score: -1,
    };
    unsafe {
        EnumWindows(Some(visit), &mut ctx as *mut Ctx as LPARAM);
    }
    if ctx.best.is_null() {
        None
    } else {
        Some(ctx.best)
    }
}

// ---------------------------------------------------------------------------
// 卸载时的判定与动作
// ---------------------------------------------------------------------------

/// 一次「收掉本安装实例」的请求。
#[derive(Debug, Clone)]
pub struct CloseRequest {
    /// 安装目录（帮助程序由 --install-dir 传入；lease 必须就在这里）。
    pub install_dir: PathBuf,
    /// 给外壳优雅退出的时间（对应 --timeout-ms）。
    pub timeout: Duration,
    /// true = 允许只凭壳的三要素收壳（对应 --allow-main-exe）：
    /// 即使 backend 记录已经对不上（后端崩了/被换过），也能把本实例的壳收掉。
    /// 默认 false = 严格：backend 记录必须完全对得上才动手。
    pub allow_main_exe: bool,
}

/// 判定结果（--json 就是把这一份打成一行；字段里没有敏感信息）。
#[derive(Debug, Clone, Serialize)]
pub struct CloseReport {
    /// 机器可读的判定：
    /// refused / would_close / already_stopped / closed / killed / failed
    pub action: String,
    /// 机器可读的原因。
    pub reason: String,
    /// 退出码：0 = 已处理（或 --check-only 判定"可收"）；3 = 无法确认归属 / 无法结束
    /// （不动任何进程 / 保留 lease）；2 = 参数错误（CLI 层）。
    pub exit_code: i32,
    pub install_dir: String,
    pub backend_pid: Option<u32>,
    pub shell_pid: Option<u32>,
    /// lease 记录的后端三要素是否与现有进程对上（不论死活）。
    pub backend_identity_ok: bool,
    /// 后端进程是否还活着。
    pub backend_alive: bool,
    /// lease 记录的外壳三要素是否与现有进程对上（不论死活）。
    pub shell_identity_ok: bool,
    /// 外壳进程是否还活着。
    pub shell_alive: bool,
    /// 是否给外壳投递过 WM_CLOSE。
    pub posted_close: bool,
    /// 是否按 pid 结束过后端整棵树。
    pub killed_backend: bool,
    /// 是否按 pid 结束过外壳。
    pub killed_shell: bool,
    /// 结束时 lease 是否已删除（外壳自己删掉也算）。
    pub lease_removed: bool,
    /// 同一安装目录下**其它实例**的处置结果（多实例时才非空；卸载要删整个目录，
    /// 所以能确认归属的其它实例也一并收掉）。旧消费者忽略这个字段即可。
    pub instances: Vec<InstanceOutcome>,
    /// 人话（中文），给日志与 NSIS 输出用。
    pub message: String,
}

/// 同一安装目录下另一个实例的处置结果（[`CloseReport::instances`] 的元素）。
#[derive(Debug, Clone, Serialize)]
pub struct InstanceOutcome {
    pub lease_file: String,
    pub shell_pid: u32,
    pub backend_pid: u32,
    /// 处置前外壳是否还活着
    pub shell_alive: bool,
    pub action: String,
    pub reason: String,
    pub killed_shell: bool,
    pub killed_backend: bool,
    pub lease_removed: bool,
    pub message: String,
}

impl InstanceOutcome {
    fn from_report(candidate: &LeaseCandidate, report: &CloseReport) -> InstanceOutcome {
        InstanceOutcome {
            lease_file: candidate
                .path
                .file_name()
                .map(|name| name.to_string_lossy().to_string())
                .unwrap_or_default(),
            shell_pid: candidate.lease.shell.pid,
            backend_pid: candidate.lease.backend.pid,
            shell_alive: report.shell_alive,
            action: report.action.clone(),
            reason: report.reason.clone(),
            killed_shell: report.killed_shell,
            killed_backend: report.killed_backend,
            lease_removed: report.lease_removed,
            message: report.message.clone(),
        }
    }
}

impl CloseReport {
    fn new(install_dir: &Path) -> CloseReport {
        CloseReport {
            action: "refused".to_string(),
            reason: String::new(),
            exit_code: 3,
            install_dir: install_dir.to_string_lossy().to_string(),
            backend_pid: None,
            shell_pid: None,
            backend_identity_ok: false,
            backend_alive: false,
            shell_identity_ok: false,
            shell_alive: false,
            posted_close: false,
            killed_backend: false,
            killed_shell: false,
            lease_removed: false,
            instances: Vec::new(),
            message: String::new(),
        }
    }
}

fn refuse(mut report: CloseReport, reason: &str, message: String) -> CloseReport {
    report.action = "refused".to_string();
    report.reason = reason.to_string();
    report.exit_code = 3;
    report.message = message;
    report
}

fn fail(mut report: CloseReport, reason: &str, message: String) -> CloseReport {
    report.action = "failed".to_string();
    report.reason = reason.to_string();
    report.exit_code = 3;
    report.message = message;
    report
}

/// 把一份记录的探测结果填进报告。
fn probe_lease(lease: &Lease, report: &mut CloseReport) -> (Probe, Probe) {
    report.shell_pid = Some(lease.shell.pid);
    report.backend_pid = Some(lease.backend.pid);
    let backend = probe_process(
        lease.backend.pid,
        &lease.backend.created_filetime,
        &lease.backend.exe,
    );
    let shell = probe_process(
        lease.shell.pid,
        &lease.shell.created_filetime,
        &lease.shell.exe,
    );
    report.backend_identity_ok = identity_ok(&backend);
    report.backend_alive = alive_ok(&backend);
    report.shell_identity_ok = identity_ok(&shell);
    report.shell_alive = alive_ok(&shell);
    (backend, shell)
}

/// 读安装目录下的全部记录，选出「要处理的那一个实例」。
///
/// 规则（宁可不杀）：
/// 1. 优先选**外壳三要素对得上且活着**的那个（多个就取 shell pid 最小的，结果可复现）；
/// 2. 一份记录都没有：有解析错误就用第一条错误的原因（与旧版单文件的语义一致），
///    否则是 `lease_missing`；
/// 3. 只有一份记录：就用它 —— 该拒绝的按具体原因拒绝（保持旧行为与旧文案）；
/// 4. 多份记录且没有一份能确认对应进程还活着 → `lease_ambiguous`，不动任何进程。
fn select_primary(scan: &LeaseScan, req: &CloseRequest) -> Result<usize, (String, String)> {
    let mut best: Option<(usize, u32)> = None;
    for (index, candidate) in scan.candidates.iter().enumerate() {
        if instance_is_running(&candidate.lease) {
            let pid = candidate.lease.shell.pid;
            if best.map(|(_, best_pid)| pid < best_pid).unwrap_or(true) {
                best = Some((index, pid));
            }
        }
    }
    if let Some((index, _)) = best {
        return Ok(index);
    }
    if scan.candidates.is_empty() {
        if let Some((kind, detail)) = scan.errors.first() {
            return Err((
                kind.reason().to_string(),
                format!("{detail}：无法确认本安装实例还在不在，不动任何进程"),
            ));
        }
        return Err((
            "lease_missing".to_string(),
            format!(
                "{} 下没有任何 lease 记录（每个实例一份 sidecar.lease.<pid>.json）：无法确认归属，不动任何进程",
                req.install_dir.display()
            ),
        ));
    }
    if scan.candidates.len() == 1 {
        return Ok(0);
    }
    Err((
        "lease_ambiguous".to_string(),
        format!(
            "{} 下有 {} 份 lease 记录，但没有任何一份能确认对应进程还活着：无法确认归属，不动任何进程（{}）",
            req.install_dir.display(),
            scan.candidates.len(),
            scan.candidates
                .iter()
                .map(|candidate| format!(
                    "{}：shell pid {}",
                    candidate
                        .path
                        .file_name()
                        .map(|name| name.to_string_lossy().to_string())
                        .unwrap_or_default(),
                    candidate.lease.shell.pid
                ))
                .collect::<Vec<String>>()
                .join("；")
        ),
    ))
}

/// --check-only：**只读**判定，一个进程都不碰、一个文件都不删。
///
/// 退出码 0 = **本安装实例的壳正在运行**（三要素对得上且活着）→ 可以交给
/// close_installation（必要时配 --allow-main-exe）去收；
/// 退出码 3 = 无法确认 / 本实例没在运行 / 记录对不上。
///
/// 多实例：优先判定"还活着的那个实例"（`select_primary`）；其余实例的存在与存活情况
/// 列在 `instances` 里（同样一个进程都不碰）。
pub fn check_installation(req: &CloseRequest) -> CloseReport {
    let mut report = CloseReport::new(&req.install_dir);
    let scan = match scan_leases(&req.install_dir) {
        Ok(scan) => scan,
        Err(err) => {
            return refuse(
                report,
                err.kind.reason(),
                format!("{err}：无法确认本安装实例还在不在，不动任何进程"),
            )
        }
    };
    let index = match select_primary(&scan, req) {
        Ok(index) => index,
        Err((reason, message)) => return refuse(report, &reason, message),
    };
    let lease = scan.candidates[index].lease.clone();
    for (other_index, candidate) in scan.candidates.iter().enumerate() {
        if other_index == index {
            continue;
        }
        let alive = instance_is_running(&candidate.lease);
        report.instances.push(InstanceOutcome {
            lease_file: candidate
                .path
                .file_name()
                .map(|name| name.to_string_lossy().to_string())
                .unwrap_or_default(),
            shell_pid: candidate.lease.shell.pid,
            backend_pid: candidate.lease.backend.pid,
            shell_alive: alive,
            action: if alive { "would_close".to_string() } else { "not_running".to_string() },
            reason: if alive { "shell_running".to_string() } else { "shell_exited".to_string() },
            killed_shell: false,
            killed_backend: false,
            lease_removed: false,
            message: format!(
                "同一安装目录的另一个实例（shell pid {}）：{}",
                candidate.lease.shell.pid,
                if alive { "外壳还活着，close 时会一并收掉" } else { "已经不在，close 时不会碰" }
            ),
        });
    }
    let (_backend, shell) = probe_lease(&lease, &mut report);
    let backend_note = describe_probe(&_backend, "后端", lease.backend.pid);
    match &shell {
        Probe::Ours(guard) if guard.is_alive() => {
            report.action = "would_close".to_string();
            report.reason = "shell_running".to_string();
            report.exit_code = 0;
            report.message = format!(
                "本安装实例的外壳正在运行（shell pid {}，三要素对得上），可收；后端：{}；--check-only 未动任何进程",
                lease.shell.pid,
                if backend_note.is_empty() {
                    format!("pid {} 身份对得上且活着", lease.backend.pid)
                } else {
                    backend_note
                }
            );
        }
        Probe::Ours(_) => {
            return refuse(
                report,
                "shell_exited",
                format!(
                    "lease 记录的外壳 pid {} 已经退出：本安装实例没在运行，不动任何进程",
                    lease.shell.pid
                ),
            )
        }
        Probe::Foreign(actual) => {
            return refuse(
                report,
                "shell_identity_mismatch",
                format!(
                    "外壳 pid {} 的身份对不上（{actual}）：像是 PID 被复用，不动任何进程",
                    lease.shell.pid
                ),
            )
        }
        Probe::Gone => {
            return refuse(
                report,
                "shell_exited",
                format!(
                    "lease 记录的外壳 pid {} 已经不存在：本安装实例没在运行，不动任何进程",
                    lease.shell.pid
                ),
            )
        }
    }
    report
}

/// 收掉**一个**实例：`candidate` 决定读哪份记录、最后删哪份记录。判定顺序（宁可不杀）：
///
/// 默认（allow_main_exe = false，严格）：
/// 1. 记录缺失 / 不可读 / 非法 JSON / schema≠1 / install_dir 不一致 → 不动任何进程，退出码 3；
/// 2. backend 三要素对不上（PID 复用、映像路径不同）→ 不动任何进程，退出码 3；
/// 3. backend 已经退出 / 不存在 → 不动任何进程，退出码 3（确认不了归属就如实报告，不猜）；
/// 4. 都对得上 → 先给外壳发 WM_CLOSE（外壳自己的退出路径会关 job → 收掉整棵树），
///    等 timeout；超时（或外壳已经不在了）才 taskkill /F /T /PID backend，
///    再 taskkill /F /T /PID shell（**只按 pid，且 pid 已经过三要素核验**）；
///    taskkill 收不掉外壳时（受限环境里它可能看不到这个 pid），退回用手里这个
///    **已核验身份的句柄**结束它（TerminateProcess，见 ProcessGuard::terminate）；
///    外壳有没有顶层窗口**不影响身份判定**：有窗口才发 WM_CLOSE，没有就跳过直接等超时；
/// 5. 结束动作之后确认不了 backend 已经死了 → 保留**这一份**记录、退出码 3，便于下次再试。
///
/// allow_main_exe = true（模板把「按名字杀 qio.exe」换成「先 --check-only，再收自己的壳」时用）：
/// 门槛换成**外壳**的三要素 —— 壳对得上且活着就收壳（先 WM_CLOSE，超时按 pid 结束）；
/// backend 记录仍然对得上就顺手一起收；对不上就**不碰它**（绝不动无法核验的进程）。
fn close_one(req: &CloseRequest, candidate: &LeaseCandidate) -> CloseReport {
    let mut report = CloseReport::new(&req.install_dir);
    let lease = candidate.lease.clone();
    let (backend_probe, shell_probe) = probe_lease(&lease, &mut report);

    if !req.allow_main_exe {
        // 严格模式：backend 记录必须完全对得上才动手
        match &backend_probe {
            Probe::Gone => {
                return refuse(
                    report,
                    "backend_exited",
                    format!(
                        "lease 记录的后端 pid {} 已经不存在（进程已退出）：没有可结束的目标，但无法确认当前状态，不动任何进程",
                        lease.backend.pid
                    ),
                )
            }
            Probe::Foreign(actual) => {
                return refuse(
                    report,
                    "backend_identity_mismatch",
                    format!(
                        "后端 pid {} 的身份对不上（{actual}）：像是 PID 被复用，不动任何进程",
                        lease.backend.pid
                    ),
                )
            }
            Probe::Ours(guard) if !guard.is_alive() => {
                return refuse(
                    report,
                    "backend_exited",
                    format!(
                        "lease 记录的后端 pid {} 已经退出：没有可结束的目标，但无法确认当前状态，不动任何进程",
                        lease.backend.pid
                    ),
                )
            }
            Probe::Ours(_) => {}
        }
    } else {
        // 允许只凭壳的身份收壳：不能没有壳，但 backend 记录坏掉不算错
        match &shell_probe {
            Probe::Gone => {
                return refuse(
                    report,
                    "shell_exited",
                    format!(
                        "lease 记录的外壳 pid {} 已经不存在（进程已退出）：没有可收的目标，不动任何进程",
                        lease.shell.pid
                    ),
                )
            }
            Probe::Foreign(actual) => {
                return refuse(
                    report,
                    "shell_identity_mismatch",
                    format!(
                        "外壳 pid {} 的身份对不上（{actual}）：像是 PID 被复用，不动任何进程",
                        lease.shell.pid
                    ),
                )
            }
            Probe::Ours(guard) if !guard.is_alive() => {
                return refuse(
                    report,
                    "shell_exited",
                    format!(
                        "lease 记录的外壳 pid {} 已经退出：本安装实例没在运行，不动任何进程",
                        lease.shell.pid
                    ),
                )
            }
            Probe::Ours(_) => {}
        }
    }

    let backend_note = describe_probe(&backend_probe, "后端", lease.backend.pid);
    let shell_note = describe_probe(&shell_probe, "外壳", lease.shell.pid);
    let shell = take_alive(shell_probe);
    let backend = take_alive(backend_probe);

    // 先请外壳自己退出：它的退出路径会关 job → 整棵树一起走
    if let Some(guard) = &shell {
        report.posted_close = post_close_to_pid(guard.pid());
    }

    let deadline = Instant::now() + req.timeout;
    let mut shell_gone_at: Option<Instant> = None;
    loop {
        let backend_dead = backend.as_ref().map(|g| !g.is_alive()).unwrap_or(true);
        let shell_alive = shell.as_ref().map(|g| g.is_alive()).unwrap_or(false);
        if backend_dead && !shell_alive {
            break;
        }
        if !shell_alive {
            // 外壳没了：不会再有人帮我们收树（job 已随外壳消失），等一小会儿就兜底
            let since = *shell_gone_at.get_or_insert_with(Instant::now);
            if since.elapsed() >= SHELL_GONE_GRACE {
                break;
            }
        } else {
            shell_gone_at = None;
        }
        if Instant::now() >= deadline {
            break;
        }
        std::thread::sleep(POLL_INTERVAL);
    }

    // 兜底：按 pid 结束（句柄在手 → 身份已核验过，且这个 pid 不会被复用）
    let mut kill_notes: Vec<String> = Vec::new();
    if let Some(guard) = &backend {
        if guard.is_alive() {
            let (ok, note) = kill_tree_by_pid_verbose(lease.backend.pid);
            report.killed_backend = ok;
            if !ok {
                kill_notes.push(format!("结束后端 pid {} 失败：{note}", lease.backend.pid));
            }
        }
    }
    if let Some(guard) = &shell {
        if guard.is_alive() {
            // 带 /T：外壳这一棵树（WebView2 子进程、还没被 job 收掉的 sidecar……）一起收。
            // 前提不变：pid 已经过三要素核验，且句柄在手（这个 pid 不会被复用）。
            let (ok, note) = kill_tree_by_pid_verbose(lease.shell.pid);
            report.killed_shell = ok;
            if !ok {
                kill_notes.push(format!(
                    "结束外壳 pid {} 整棵树失败：{note}",
                    lease.shell.pid
                ));
                // taskkill 看不到这个 pid 时（受限期进程列表里没有它），
                // 用手里这个**已核验身份的句柄**收 —— 外壳一死，它的 job 句柄随之消失，
                // 整棵树由系统收掉；所以这里不需要 /T。
                let (ok_by_handle, handle_note) = guard.terminate();
                if ok_by_handle {
                    report.killed_shell = true;
                    kill_notes.push(format!(
                        "已按句柄结束外壳 pid {}（{handle_note}）",
                        lease.shell.pid
                    ));
                } else {
                    kill_notes.push(format!(
                        "按句柄结束外壳 pid {} 也失败：{handle_note}",
                        lease.shell.pid
                    ));
                }
            }
        }
    }

    // 确认结束：确认不了就保留 lease、如实报告失败（下次还能再试）
    if let Some(guard) = &backend {
        let verify_until = Instant::now() + KILL_VERIFY_TIMEOUT;
        while guard.is_alive() && Instant::now() < verify_until {
            std::thread::sleep(POLL_INTERVAL);
        }
        if guard.is_alive() {
            let killed_backend = report.killed_backend;
            return fail(
                report,
                "backend_still_alive",
                format!(
                    "后端 pid {} 仍然活着（killed_backend={killed_backend}；{}）：保留 lease，退出码 3",
                    lease.backend.pid,
                    if kill_notes.is_empty() {
                        "没有可用的 taskkill 说明".to_string()
                    } else {
                        kill_notes.join("；")
                    }
                ),
            );
        }
    }
    if let Some(guard) = &shell {
        let verify_until = Instant::now() + KILL_VERIFY_TIMEOUT;
        while guard.is_alive() && Instant::now() < verify_until {
            std::thread::sleep(POLL_INTERVAL);
        }
        if guard.is_alive() {
            let killed_shell = report.killed_shell;
            return fail(
                report,
                "shell_still_alive",
                format!(
                    "外壳 pid {} 仍然活着（killed_shell={killed_shell}；{}）：保留 lease，退出码 3",
                    lease.shell.pid,
                    if kill_notes.is_empty() {
                        "没有可用的 taskkill 说明".to_string()
                    } else {
                        kill_notes.join("；")
                    }
                ),
            );
        }
    }

    // 成功：只删**这个实例**的记录（外壳退出时也会删；这里删是为了「卸载后不留记录」）
    let mut lease_note = String::new();
    match remove_lease_at(&candidate.path) {
        Ok(()) => report.lease_removed = true,
        Err(err) => lease_note = format!("{err}；"),
    }
    // 旧版单文件镜像如果记的正是这个实例，一并删掉：脚本/钩子按这个名字核对"记录已消失"。
    // 记的是**别人**就绝不碰（那正是"先退出的实例删掉后启动实例记录"的缺陷）。
    if !candidate.legacy {
        let mirror = lease_path(&req.install_dir);
        if let Ok(existing) = read_lease_file(&mirror, &req.install_dir) {
            if same_instance(&existing, &candidate.lease) {
                let _ = remove_lease_at(&mirror);
            }
        }
    }
    report.exit_code = 0;
    report.action = if report.killed_backend || report.killed_shell {
        "killed".to_string()
    } else if report.posted_close {
        "closed".to_string()
    } else {
        "already_stopped".to_string()
    };
    report.reason = if report.killed_backend {
        "killed_by_pid".to_string()
    } else if report.killed_shell {
        "killed_shell_by_pid".to_string()
    } else if report.posted_close {
        "closed_by_wm_close".to_string()
    } else {
        "processes_already_gone".to_string()
    };
    let how = if report.killed_backend && report.killed_shell {
        format!(
            "按 pid 结束了后端整棵树（{}）与外壳（{}）",
            lease.backend.pid, lease.shell.pid
        )
    } else if report.killed_backend {
        format!("按 pid {} 结束了后端整棵树", lease.backend.pid)
    } else if report.killed_shell {
        format!("按 pid {} 结束了外壳（后端未动）", lease.shell.pid)
    } else if report.posted_close {
        format!("外壳 pid {} 收到 WM_CLOSE 后自行退出", lease.shell.pid)
    } else {
        "本实例的进程都已经结束".to_string()
    };
    let notes: Vec<String> = [backend_note, shell_note]
        .into_iter()
        .filter(|note| !note.is_empty())
        .collect();
    report.message = format!(
        "{lease_note}{how}（backend pid {} / shell pid {}{}）",
        lease.backend.pid,
        lease.shell.pid,
        if notes.is_empty() {
            String::new()
        } else {
            format!("；{}", notes.join("；"))
        }
    );
    report
}

/// 收掉安装目录下**所有能确认归属**的实例（多实例：卸载要删整个目录）。
///
/// 判定规则见 [`close_one`]（每个实例各自过一遍同样的门槛）。
/// 主实例（`select_primary` 选中的那个）的字段直接放在返回值顶层，保持既有 CLI 语义；
/// 其它实例的处置结果放在 `instances` 里。
pub fn close_installation(req: &CloseRequest) -> CloseReport {
    let scan = match scan_leases(&req.install_dir) {
        Ok(scan) => scan,
        Err(err) => {
            return refuse(
                CloseReport::new(&req.install_dir),
                err.kind.reason(),
                format!("{err}：无法确认本安装实例还在不在，不动任何进程"),
            )
        }
    };
    let index = match select_primary(&scan, req) {
        Ok(index) => index,
        Err((reason, message)) => {
            return refuse(CloseReport::new(&req.install_dir), &reason, message)
        }
    };
    let mut report = close_one(req, &scan.candidates[index]);
    let mut notes: Vec<String> = Vec::new();
    for (other_index, candidate) in scan.candidates.iter().enumerate() {
        if other_index == index {
            continue;
        }
        // 已经不在的实例不碰（没有可结束的目标，也不该动别人的记录）
        if !instance_is_running(&candidate.lease) {
            continue;
        }
        let sub = close_one(req, candidate);
        if sub.exit_code == 0 {
            report.instances.push(InstanceOutcome::from_report(candidate, &sub));
        } else {
            let outcome = InstanceOutcome::from_report(candidate, &sub);
            notes.push(format!(
                "另有实例 {}（shell pid {}）无法确认/无法结束：{}",
                outcome.lease_file, outcome.shell_pid, outcome.message
            ));
        }
    }
    if !report.instances.is_empty() {
        let closed: Vec<String> = report
            .instances
            .iter()
            .map(|outcome| format!("{}（shell pid {}）", outcome.lease_file, outcome.shell_pid))
            .collect();
        notes.push(format!(
            "同一安装目录另有 {} 个实例也按同样规则收掉：{}",
            closed.len(),
            closed.join("、")
        ));
    }
    if !notes.is_empty() {
        report.message = format!("{}；{}", report.message, notes.join("；"));
    }
    report
}

// ---------------------------------------------------------------------------
// 测试：真进程 + 临时目录，不 mock 进程表
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    // ---------- 纯逻辑（不需要进程） ----------

    #[test]
    fn iso8601_utc_formats_known_instants() {
        assert_eq!(iso8601_utc(UNIX_EPOCH), "1970-01-01T00:00:00Z");
        assert_eq!(
            iso8601_utc(UNIX_EPOCH + Duration::from_secs(1_000_000_000)),
            "2001-09-09T01:46:40Z"
        );
        // 2000-02-29（闰年）：946_684_800 是 2000-01-01，加 31 天 + 28 天
        assert_eq!(
            iso8601_utc(UNIX_EPOCH + Duration::from_secs(951_782_400)),
            "2000-02-29T00:00:00Z"
        );
    }

    #[test]
    fn normalize_dir_ignores_case_prefix_and_trailing_separator() {
        assert_eq!(
            normalize_dir(Path::new(r"C:\Program Files\QIO\")),
            normalize_dir(Path::new(r"\\?\c:\program files\qio"))
        );
        assert_ne!(
            normalize_dir(Path::new(r"C:\Program Files\QIO")),
            normalize_dir(Path::new(r"C:\Program Files\QIO2"))
        );
    }

    #[test]
    fn lease_write_read_delete_roundtrip_is_atomic_and_leaves_no_temp_files() {
        let dir = TempDir::new("roundtrip");
        let lease = lease_with(
            dir.path(),
            &(11, "133400000000000000".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(
                22,
                "133400000012345678".to_string(),
                r"C:\QIO\qio-backend.exe".to_string(),
            ),
        );
        let path = write_lease(dir.path(), &lease).expect("写 lease 失败");
        assert_eq!(path, lease_path(dir.path()));
        assert_eq!(read_lease(dir.path()).expect("读 lease 失败"), lease);

        // 原子替换写：目录里只应该有 lease 本身，没有 .tmp 残留
        let mut names: Vec<String> = std::fs::read_dir(dir.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name().to_string_lossy().to_string())
            .collect();
        names.sort();
        assert_eq!(
            names,
            vec![LEASE_FILE_NAME.to_string()],
            "不该留下临时文件：{names:?}"
        );

        // 覆盖写走同一条路径
        let mut second = lease.clone();
        second.backend.pid = 33;
        write_lease(dir.path(), &second).unwrap();
        assert_eq!(read_lease(dir.path()).unwrap(), second);

        remove_lease(dir.path()).unwrap();
        assert!(!lease_path(dir.path()).exists());
        remove_lease(dir.path()).unwrap(); // 幂等
        assert_eq!(
            read_lease(dir.path()).unwrap_err().kind,
            LeaseErrorKind::Missing
        );
    }

    #[test]
    fn read_lease_reports_missing_invalid_schema_and_dir_mismatch() {
        let dir = TempDir::new("lease-errors");
        assert_eq!(
            read_lease(dir.path()).unwrap_err().kind,
            LeaseErrorKind::Missing
        );

        std::fs::write(lease_path(dir.path()), b"{ not json").unwrap();
        assert_eq!(
            read_lease(dir.path()).unwrap_err().kind,
            LeaseErrorKind::InvalidJson
        );

        let mut lease = lease_with(
            dir.path(),
            &(1, "1".to_string(), "a".to_string()),
            &(2, "2".to_string(), "b".to_string()),
        );
        lease.schema = 99;
        std::fs::write(lease_path(dir.path()), serde_json::to_vec(&lease).unwrap()).unwrap();
        assert_eq!(
            read_lease(dir.path()).unwrap_err().kind,
            LeaseErrorKind::SchemaMismatch
        );

        lease.schema = LEASE_SCHEMA;
        lease.install_dir = r"C:\Somewhere\Else".to_string();
        std::fs::write(lease_path(dir.path()), serde_json::to_vec(&lease).unwrap()).unwrap();
        assert_eq!(
            read_lease(dir.path()).unwrap_err().kind,
            LeaseErrorKind::InstallDirMismatch
        );
    }

    // ---------- 进程相关的夹具 ----------

    /// 测试用临时目录（%TEMP% 下，进程退出时清掉）。
    #[allow(dead_code)]
    struct TempDir(PathBuf);

    impl TempDir {
        #[allow(dead_code)]
        fn new(name: &str) -> TempDir {
            let mut dir = std::env::temp_dir();
            dir.push(format!("qio-ownership-{}-{}", name, std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).expect("建测试临时目录失败");
            TempDir(dir)
        }
        #[allow(dead_code)]
        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    /// 被记录的目标 / 替身：真进程，退出时按 pid 收掉（绝不按名字）。
    #[allow(dead_code)]
    struct Proc(Option<std::process::Child>);

    impl Proc {
        #[allow(dead_code)]
        fn spawn(mut cmd: std::process::Command) -> Proc {
            use std::process::Stdio;
            cmd.stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            Proc(Some(cmd.spawn().expect("拉起测试子进程失败")))
        }
        #[allow(dead_code)]
        fn pid(&self) -> u32 {
            self.0.as_ref().expect("进程句柄已被取走").id()
        }
        /// 结束并**释放句柄**：句柄放掉之后进程对象才会消失（测试"已退出"用）。
        #[allow(dead_code)]
        fn wait_and_release(&mut self) {
            if let Some(mut child) = self.0.take() {
                let _ = kill_tree_by_pid(child.id());
                let _ = child.wait();
            }
        }
    }

    impl Drop for Proc {
        fn drop(&mut self) {
            if let Some(mut child) = self.0.take() {
                let _ = kill_tree_by_pid(child.id());
                let _ = child.wait();
            }
        }
    }

    #[allow(dead_code)]
    fn system32(name: &str) -> PathBuf {
        let root = std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".to_string());
        PathBuf::from(root).join("System32").join(name)
    }

    /// 一个跑得够久的真进程（ping），当"被记录的目标"或"替身"。
    #[allow(dead_code)]
    fn ping(seconds: u32) -> std::process::Command {
        let mut cmd = std::process::Command::new(system32("ping.exe"));
        cmd.args(["-n", &seconds.to_string(), "127.0.0.1"]);
        cmd
    }

    #[allow(dead_code)]
    fn alive(pid: u32) -> bool {
        ProcessGuard::open(pid)
            .map(|guard| guard.is_alive())
            .unwrap_or(false)
    }

    #[allow(dead_code)]
    fn identity_of(pid: u32) -> (String, String) {
        let guard = ProcessGuard::open(pid).unwrap_or_else(|| panic!("打开 pid {pid} 失败"));
        (
            guard.created_filetime().expect("读创建时间失败"),
            guard.exe().expect("读映像路径失败"),
        )
    }

    #[allow(dead_code)]
    fn identity_tuple(pid: u32) -> (u32, String, String) {
        let (filetime, exe) = identity_of(pid);
        (pid, filetime, exe)
    }

    /// 把 ping.exe 复制成 qio-backend.exe 并跑起来：安装目录里的"替身后端"，
    /// 有真映像路径、真 pid —— 但（除非 lease 明确记录）它不属于任何安装实例。
    #[allow(dead_code)]
    fn decoy_backend(dir: &Path) -> (PathBuf, Proc) {
        let exe = dir.join("qio-backend.exe");
        std::fs::copy(system32("ping.exe"), &exe).expect("复制替身 exe 失败");
        let mut cmd = std::process::Command::new(&exe);
        cmd.args(["-n", "120", "127.0.0.1"]);
        (exe, Proc::spawn(cmd))
    }

    #[allow(dead_code)]
    fn powershell() -> PathBuf {
        let exe = system32(r"WindowsPowerShell\v1.0\powershell.exe");
        if exe.exists() {
            exe
        } else {
            PathBuf::from("powershell")
        }
    }

    /// 外壳替身：一个真的有顶层窗口、收到 WM_CLOSE 会退出的进程。
    /// 没有它就只能测"超时后按 pid 收"那条兜底路径，测不到优雅退出。
    #[allow(dead_code)]
    fn shell_stand_in() -> Proc {
        let script = "Add-Type -AssemblyName System.Windows.Forms; \
            $f = New-Object System.Windows.Forms.Form; \
            $f.Text = 'qio-test-shell'; \
            $f.ShowInTaskbar = $false; \
            [System.Windows.Forms.Application]::Run($f)";
        let mut cmd = std::process::Command::new(powershell());
        cmd.args(["-NoProfile", "-EncodedCommand", &encode_powershell(script)]);
        let proc = Proc::spawn(cmd);
        let deadline = Instant::now() + Duration::from_secs(25);
        while !has_top_level_window(proc.pid()) {
            assert!(
                Instant::now() < deadline,
                "外壳替身（pid {}）没有出现顶层窗口，WM_CLOSE 夹具不可用",
                proc.pid()
            );
            std::thread::sleep(Duration::from_millis(100));
        }
        proc
    }

    /// PowerShell 的 -EncodedCommand 要 UTF-16LE + base64 —— 自己算，免得依赖外部命令。
    #[allow(dead_code)]
    fn encode_powershell(script: &str) -> String {
        const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        let mut bytes: Vec<u8> = Vec::with_capacity(script.len() * 2);
        for unit in script.encode_utf16() {
            bytes.push((unit & 0xff) as u8);
            bytes.push((unit >> 8) as u8);
        }
        let mut out = String::new();
        for chunk in bytes.chunks(3) {
            let b0 = chunk[0] as u32;
            let b1 = *chunk.get(1).unwrap_or(&0) as u32;
            let b2 = *chunk.get(2).unwrap_or(&0) as u32;
            let triple = (b0 << 16) | (b1 << 8) | b2;
            out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
            out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
            out.push(if chunk.len() > 1 {
                TABLE[((triple >> 6) & 0x3f) as usize] as char
            } else {
                '='
            });
            out.push(if chunk.len() > 2 {
                TABLE[(triple & 0x3f) as usize] as char
            } else {
                '='
            });
        }
        out
    }

    #[allow(dead_code)]
    fn lease_with(
        install_dir: &Path,
        shell: &(u32, String, String),
        backend: &(u32, String, String),
    ) -> Lease {
        Lease {
            schema: LEASE_SCHEMA,
            install_dir: install_dir.to_string_lossy().to_string(),
            shell: LeaseProcess {
                pid: shell.0,
                created_filetime: shell.1.clone(),
                exe: shell.2.clone(),
            },
            backend: LeaseProcess {
                pid: backend.0,
                created_filetime: backend.1.clone(),
                exe: backend.2.clone(),
            },
            started_at: iso8601_utc(SystemTime::now()),
        }
    }

    #[allow(dead_code)]
    fn close_req(dir: &Path, timeout_ms: u64) -> CloseRequest {
        CloseRequest {
            install_dir: dir.to_path_buf(),
            timeout: Duration::from_millis(timeout_ms),
            allow_main_exe: false,
        }
    }

    #[allow(dead_code)]
    fn close_req_allow(dir: &Path, timeout_ms: u64) -> CloseRequest {
        CloseRequest {
            allow_main_exe: true,
            ..close_req(dir, timeout_ms)
        }
    }

    // ---------- 进程身份 ----------

    #[test]
    fn process_created_filetime_is_stable_and_identifies_the_process() {
        let first = Proc::spawn(ping(60));
        let second = Proc::spawn(ping(60));
        let fa = process_created_filetime(first.pid()).expect("读不到创建时间");
        assert!(
            fa.len() >= 17 && fa.chars().all(|ch| ch.is_ascii_digit()),
            "FILETIME 应当是十进制字符串：{fa}"
        );
        assert_eq!(
            Some(fa.clone()),
            process_created_filetime(first.pid()),
            "同一个进程的创建时间必须稳定"
        );
        let fb = process_created_filetime(second.pid()).expect("读不到第二个进程的创建时间");
        assert_ne!(fa, fb, "两个进程的创建时间不该相同（100ns 精度）");
    }

    #[test]
    fn process_image_path_reports_the_real_image_of_a_decoy_exe() {
        let dir = TempDir::new("image-path");
        let (exe, decoy) = decoy_backend(dir.path());
        let image = process_image_path(decoy.pid()).expect("读不到映像路径");
        assert!(
            same_path(&image, &exe.to_string_lossy()),
            "映像路径必须是替身 exe 自己：{image}"
        );
    }

    #[test]
    fn process_guard_matches_needs_creation_time_and_image_path() {
        let proc = Proc::spawn(ping(60));
        let (filetime, exe) = identity_of(proc.pid());
        let guard = ProcessGuard::open(proc.pid()).expect("打开失败");
        assert!(guard.matches(&filetime, &exe), "三要素一致时必须匹配");
        assert!(!guard.matches("1", &exe), "创建时间对不上不能算匹配");
        assert!(
            !guard.matches(&filetime, &format!("{exe}.not-the-same")),
            "映像路径对不上不能算匹配"
        );
        assert!(
            guard.matches(&filetime, &exe.to_ascii_uppercase()),
            "Windows 路径大小写不敏感"
        );
    }

    #[test]
    fn process_guard_terminate_ends_the_process_by_handle() {
        // taskkill 看不到某个 pid 时（受限环境）的兜底：用已核验身份的句柄结束它。
        let proc = Proc::spawn(ping(120));
        let (filetime, exe) = identity_of(proc.pid());
        let guard = ProcessGuard::open(proc.pid()).expect("打开失败");
        assert!(guard.matches(&filetime, &exe), "三要素必须一致");
        assert!(guard.is_alive(), "夹具应当是活着的");
        let (ok, note) = guard.terminate();
        assert!(ok, "按句柄结束失败：{note}");
        let deadline = Instant::now() + Duration::from_secs(10);
        while guard.is_alive() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!guard.is_alive(), "TerminateProcess 之后进程应当已结束");
    }

    #[test]
    fn post_close_to_pid_closes_a_real_window() {
        let shell = shell_stand_in();
        let pid = shell.pid();
        assert!(has_top_level_window(pid), "夹具应该已经有窗口");
        assert!(post_close_to_pid(pid), "WM_CLOSE 投递失败");
        let deadline = Instant::now() + Duration::from_secs(20);
        while alive(pid) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(100));
        }
        assert!(!alive(pid), "收到 WM_CLOSE 的窗口进程应该自己退出");
    }

    // ---------- 判定：拒绝（宁可不杀） ----------

    #[test]
    fn close_installation_refuses_without_a_lease_and_leaves_the_decoy_alone() {
        let dir = TempDir::new("no-lease");
        let (_exe, decoy) = decoy_backend(dir.path());
        let report = close_installation(&close_req(dir.path(), 500));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "lease_missing", "{report:?}");
        assert!(
            !report.posted_close && !report.killed_backend && !report.killed_shell,
            "{report:?}"
        );
        assert!(alive(decoy.pid()), "没有 lease 时替身后端不能被结束");
    }

    #[test]
    fn close_installation_refuses_when_pid_was_reused_by_an_unrelated_process() {
        let dir = TempDir::new("pid-reuse");
        let (_exe, decoy) = decoy_backend(dir.path());
        let unrelated = Proc::spawn(ping(120));
        let (filetime, real_exe) = identity_of(unrelated.pid());
        // 外壳条目故意指向这个无关进程且三要素都真 —— 如果拒绝没发生在动手之前，
        // 这条测试就会看到它被 WM_CLOSE / taskkill 掉。
        let shell = (unrelated.pid(), filetime.clone(), real_exe.clone());

        // 伪造 1：pid + 创建时间是真的，但映像路径写成安装目录里的 qio-backend.exe
        let forged_exe = dir.path().join("qio-backend.exe").to_string_lossy().to_string();
        let backend = (unrelated.pid(), filetime.clone(), forged_exe);
        write_lease(dir.path(), &lease_with(dir.path(), &shell, &backend)).unwrap();
        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "backend_identity_mismatch", "{report:?}");
        assert!(!report.posted_close, "拒绝时不许给外壳发 WM_CLOSE");
        assert!(alive(unrelated.pid()), "无关进程不能被结束");
        assert!(alive(decoy.pid()), "替身后端不能被结束");

        // 伪造 2：映像路径是真的，但创建时间是编的（= PID 复用后的新进程）
        let backend = (unrelated.pid(), "1".to_string(), system32("ping.exe").to_string_lossy().to_string());
        write_lease(dir.path(), &lease_with(dir.path(), &shell, &backend)).unwrap();
        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "backend_identity_mismatch", "{report:?}");
        assert!(alive(unrelated.pid()), "无关进程不能被结束");
        assert!(alive(decoy.pid()), "替身后端不能被结束");
    }

    #[test]
    fn close_installation_refuses_when_the_recorded_backend_already_exited() {
        let dir = TempDir::new("backend-exited");
        let mut backend = Proc::spawn(ping(60));
        let backend_identity = identity_tuple(backend.pid());
        backend.wait_and_release();
        // 外壳条目指向一个真实存活的无关进程：拒绝必须发生在碰它之前
        let shell_proc = Proc::spawn(ping(120));
        let shell = identity_tuple(shell_proc.pid());
        write_lease(
            dir.path(),
            &lease_with(dir.path(), &shell, &backend_identity),
        )
        .unwrap();

        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "backend_exited", "{report:?}");
        assert!(alive(shell_proc.pid()), "拒绝时不许碰外壳");
    }

    #[test]
    fn close_installation_refuses_when_install_dir_differs() {
        let dir = TempDir::new("dir-mismatch");
        let other = TempDir::new("dir-mismatch-other");
        let (_exe, decoy) = decoy_backend(dir.path());
        let shell_proc = Proc::spawn(ping(120));
        let shell = identity_tuple(shell_proc.pid());
        let backend = identity_tuple(decoy.pid());
        // lease 写在 dir 里，但里面记的是 other —— 卸载别的实例时不许动 dir 里的东西
        write_lease(dir.path(), &lease_with(other.path(), &shell, &backend)).unwrap();

        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "install_dir_mismatch", "{report:?}");
        assert!(alive(decoy.pid()) && alive(shell_proc.pid()));
    }

    // ---------- 判定：收本实例（只有本实例的进程会死） ----------

    #[test]
    fn close_installation_closes_the_recorded_installation_gracefully() {
        let dir = TempDir::new("close-ok");
        let (_exe, backend) = decoy_backend(dir.path());
        let shell = shell_stand_in();
        let shell_identity = identity_tuple(shell.pid());
        let backend_identity = identity_tuple(backend.pid());
        write_lease(
            dir.path(),
            &lease_with(dir.path(), &shell_identity, &backend_identity),
        )
        .unwrap();

        let report = close_installation(&close_req(dir.path(), 8000));
        assert_eq!(report.exit_code, 0, "{report:?}");
        assert!(report.posted_close, "应该给外壳替身发了 WM_CLOSE：{report:?}");
        assert!(
            report.killed_backend,
            "外壳替身没有 job，替身后端只能按 pid 收：{report:?}"
        );
        assert!(!alive(backend.pid()), "后端替身必须已经结束");
        assert!(!alive(shell.pid()), "外壳替身必须已经退出");
        assert!(!lease_path(dir.path()).exists(), "成功后必须删掉 lease");
        assert_eq!(report.reason, "killed_by_pid", "{report:?}");
        assert!(report.lease_removed, "{report:?}");
    }

    #[test]
    fn close_installation_falls_back_to_pid_kill_when_the_shell_has_no_window() {
        let dir = TempDir::new("kill-fallback");
        let (_exe, backend) = decoy_backend(dir.path());
        let shell = Proc::spawn(ping(120));
        let shell_identity = identity_tuple(shell.pid());
        let backend_identity = identity_tuple(backend.pid());
        write_lease(
            dir.path(),
            &lease_with(dir.path(), &shell_identity, &backend_identity),
        )
        .unwrap();

        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 0, "{report:?}");
        assert!(
            !report.posted_close,
            "没有窗口就不该假装发过 WM_CLOSE：{report:?}"
        );
        assert!(
            report.killed_backend && report.killed_shell,
            "超时后必须按 pid 收掉两侧：{report:?}"
        );
        assert!(!alive(backend.pid()) && !alive(shell.pid()));
        assert!(!lease_path(dir.path()).exists());
    }

    // ---------- --check-only：只读判定 ----------

    #[test]
    fn check_only_reports_a_running_shell_and_touches_nothing() {
        let dir = TempDir::new("check-only-ok");
        let (_exe, backend) = decoy_backend(dir.path());
        let shell = Proc::spawn(ping(120));
        let shell_identity = identity_tuple(shell.pid());
        let backend_identity = identity_tuple(backend.pid());
        write_lease(
            dir.path(),
            &lease_with(dir.path(), &shell_identity, &backend_identity),
        )
        .unwrap();

        let report = check_installation(&close_req(dir.path(), 500));
        assert_eq!(report.exit_code, 0, "壳在跑就应当返回 0（可收）：{report:?}");
        assert_eq!(report.action, "would_close", "{report:?}");
        assert_eq!(report.reason, "shell_running", "{report:?}");
        assert!(
            report.shell_alive && report.shell_identity_ok,
            "{report:?}"
        );
        assert!(report.backend_alive && report.backend_identity_ok, "{report:?}");
        assert!(
            !report.posted_close && !report.killed_backend && !report.killed_shell,
            "--check-only 绝不许动进程：{report:?}"
        );
        assert!(
            alive(shell.pid()) && alive(backend.pid()),
            "--check-only 跑完两个真进程都必须还活着"
        );
        assert!(lease_path(dir.path()).exists(), "--check-only 不许删 lease");
    }

    #[test]
    fn check_only_refuses_when_the_shell_is_not_running() {
        let dir = TempDir::new("check-only-dead");
        let (_exe, backend) = decoy_backend(dir.path());
        let mut shell = Proc::spawn(ping(60));
        let shell_identity = identity_tuple(shell.pid());
        shell.wait_and_release();
        let backend_identity = identity_tuple(backend.pid());
        write_lease(
            dir.path(),
            &lease_with(dir.path(), &shell_identity, &backend_identity),
        )
        .unwrap();

        let report = check_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "shell_exited", "{report:?}");
        assert!(!report.posted_close && !report.killed_backend && !report.killed_shell);
        assert!(alive(backend.pid()), "只读判定不许碰后端");
    }

    #[test]
    fn check_only_refuses_when_the_shell_pid_was_reused() {
        let dir = TempDir::new("check-only-reuse");
        let (_exe, backend) = decoy_backend(dir.path());
        let unrelated = Proc::spawn(ping(120));
        let (filetime, real_exe) = identity_of(unrelated.pid());
        // 外壳记录：pid 是真的、创建时间是编的 —— 典型的 PID 复用
        let shell = (unrelated.pid(), "1".to_string(), real_exe);
        let backend_identity = identity_tuple(backend.pid());
        let _ = filetime;
        write_lease(
            dir.path(),
            &lease_with(dir.path(), &shell, &backend_identity),
        )
        .unwrap();

        let report = check_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "shell_identity_mismatch", "{report:?}");
        assert!(alive(unrelated.pid()), "只读判定不许碰任何进程");
        assert!(alive(backend.pid()));
    }

    // ---------- --allow-main-exe：只凭壳的三要素收壳 ----------

    #[test]
    fn strict_mode_still_refuses_when_the_backend_record_is_stale() {
        let dir = TempDir::new("allow-off");
        let (_exe, decoy) = decoy_backend(dir.path());
        let unrelated = Proc::spawn(ping(120));
        let shell_proc = Proc::spawn(ping(120));
        let shell = identity_tuple(shell_proc.pid());
        let backend = (
            unrelated.pid(),
            "1".to_string(),
            system32("ping.exe").to_string_lossy().to_string(),
        );
        write_lease(dir.path(), &lease_with(dir.path(), &shell, &backend)).unwrap();

        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "默认必须严格：{report:?}");
        assert_eq!(report.reason, "backend_identity_mismatch", "{report:?}");
        assert!(alive(shell_proc.pid()), "严格模式下不许收壳");
        assert!(alive(unrelated.pid()) && alive(decoy.pid()));
    }

    #[test]
    fn allow_main_exe_refuses_when_the_shell_identity_is_wrong() {
        // --allow-main-exe 把门槛换成了壳：壳的三要素对不上 → exit 3，一个进程都不动
        let dir = TempDir::new("allow-on-bad-shell");
        let (_exe, decoy) = decoy_backend(dir.path());
        let unrelated = Proc::spawn(ping(120));
        let backend_proc = Proc::spawn(ping(120));
        let (filetime, exe) = identity_of(unrelated.pid());
        let shell = (unrelated.pid(), "1".to_string(), exe); // 创建时间是编的
        let backend = (backend_proc.pid(), filetime, system32("ping.exe").to_string_lossy().to_string());
        write_lease(dir.path(), &lease_with(dir.path(), &shell, &backend)).unwrap();

        let report = close_installation(&close_req_allow(dir.path(), 300));
        assert_eq!(report.exit_code, 3, "{report:?}");
        assert_eq!(report.reason, "shell_identity_mismatch", "{report:?}");
        assert!(
            !report.posted_close && !report.killed_backend && !report.killed_shell,
            "{report:?}"
        );
        assert!(lease_path(dir.path()).exists(), "拒绝时必须保留 lease");
        assert!(alive(unrelated.pid()) && alive(backend_proc.pid()) && alive(decoy.pid()));
    }

    #[test]
    fn allow_main_exe_collects_the_shell_and_leaves_the_unverified_backend_alone() {
        let dir = TempDir::new("allow-on");
        let (_exe, decoy) = decoy_backend(dir.path());
        let unrelated = Proc::spawn(ping(120));
        let shell_proc = Proc::spawn(ping(120));
        let shell = identity_tuple(shell_proc.pid());
        let backend = (
            unrelated.pid(),
            "1".to_string(),
            system32("ping.exe").to_string_lossy().to_string(),
        );
        write_lease(dir.path(), &lease_with(dir.path(), &shell, &backend)).unwrap();

        let report = close_installation(&close_req_allow(dir.path(), 300));
        assert_eq!(report.exit_code, 0, "{report:?}");
        assert!(report.killed_shell, "应当按 pid 收掉本实例的壳：{report:?}");
        assert!(
            !report.killed_backend && !report.backend_identity_ok,
            "backend 记录对不上就不许碰它：{report:?}"
        );
        assert!(!alive(shell_proc.pid()), "本实例的壳必须被收掉");
        assert!(
            alive(unrelated.pid()),
            "backend 记录对不上的进程即使活着也不许被结束"
        );
        assert!(alive(decoy.pid()), "安装目录里的替身后端不许被碰");
        assert!(!lease_path(dir.path()).exists());
    }

    // 帮助程序（真 exe / CLI 退出码 / 一行 JSON）的测试在
    // src/tests_uninstall_helper_cli.rs：那里是**集成测试**，cargo 会真的构建 bin 产物
    // 并给出 CARGO_BIN_EXE_qio-uninstall-helper（lib 单元测试里拿不到它）。

    /// 实测事故（2026-09-24）：reg.exe 报 0xC0000142 并弹出"必须先点掉"的模态框，
    /// 子进程因此一直不退出，Command::output() 把外壳的启动流程钉住 1 分 42 秒。
    /// 所以跑系统命令必须有硬超时：超时就结束子进程、按"拿不到"处理。
    #[cfg(windows)]
    #[test]
    fn hanging_command_is_killed_after_the_timeout() {
        let mut cmd = std::process::Command::new("cmd");
        cmd.args(["/c", "ping", "-n", "6", "127.0.0.1"]);
        let started = Instant::now();
        let out = run_command_with_timeout(&mut cmd, Duration::from_millis(800));
        let elapsed = started.elapsed();
        assert!(out.is_none(), "超时的命令不能返回输出");
        assert!(
            elapsed < Duration::from_secs(4),
            "超时后必须立刻返回（实测 {elapsed:?}）"
        );
    }

    #[cfg(windows)]
    #[test]
    fn fast_command_still_returns_its_output() {
        let mut cmd = std::process::Command::new("cmd");
        cmd.args(["/c", "echo", "hello-qio"]);
        let out = run_command_with_timeout(&mut cmd, Duration::from_secs(10)).expect("应拿到输出");
        assert!(String::from_utf8_lossy(&out.stdout).contains("hello-qio"));
    }

    // ---------- 多实例：按实例区分的记录（§7 修复） ----------

    #[test]
    fn is_lease_file_name_accepts_only_the_two_forms() {
        assert!(is_lease_file_name(LEASE_FILE_NAME));
        assert!(is_lease_file_name("sidecar.lease.1234.json"));
        // 临时文件不参与判定
        assert!(!is_lease_file_name("sidecar.lease.json.tmp42"));
        assert!(!is_lease_file_name("sidecar.lease.1234.json.tmp42"));
        assert!(!is_lease_file_name("sidecar.lease..json"));
        assert!(!is_lease_file_name("sidecar.lease.abc.json"));
        assert!(!is_lease_file_name("other.json"));
    }

    #[test]
    fn two_instances_keep_separate_records_and_one_exit_leaves_the_other() {
        // §7 的核心要求：两个实例各写各的记录；先退出的那个**只删自己那份**。
        let dir = TempDir::new("two-instances");
        let a = lease_with(
            dir.path(),
            &(111, "1".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(112, "2".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        let b = lease_with(
            dir.path(),
            &(222, "3".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(223, "4".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );

        let path_a = write_instance_lease(dir.path(), &a).unwrap();
        let path_b = write_instance_lease(dir.path(), &b).unwrap();
        assert_ne!(path_a, path_b, "两个实例必须落在两个文件里");
        assert!(path_a.exists() && path_b.exists());
        assert_eq!(path_a, instance_lease_path(dir.path(), 111));
        assert_eq!(path_b, instance_lease_path(dir.path(), 222));

        let scan = scan_leases(dir.path()).unwrap();
        assert_eq!(
            scan.candidates.len(),
            2,
            "两份记录都要能看到：{:?}",
            scan.candidates
                .iter()
                .map(|candidate| candidate.path.clone())
                .collect::<Vec<PathBuf>>()
        );
        assert_eq!(scan.candidates[0].lease.shell.pid, 111);
        assert_eq!(scan.candidates[1].lease.shell.pid, 222);

        // 实例 A 退出（外壳退出路径做的就是这件事）
        remove_lease_at(&path_a).unwrap();
        assert!(!path_a.exists());
        assert!(path_b.exists(), "先退出的实例不许删掉后启动实例的记录");
        assert_eq!(read_lease_file(&path_b, dir.path()).unwrap(), b);

        // B 再退出：目录里不再有任何记录
        remove_lease_at(&path_b).unwrap();
        assert!(scan_leases(dir.path()).unwrap().candidates.is_empty());
    }

    #[test]
    fn old_single_file_layout_loses_the_second_instance() {
        // 旧布局（固定文件名）的缺陷本体，钉在这里防止改回去：
        // 后启动的实例覆盖先启动的记录；先退出者删文件会把后者的记录一起删掉。
        let dir = TempDir::new("legacy-loss");
        let a = lease_with(
            dir.path(),
            &(111, "1".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(112, "2".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        let b = lease_with(
            dir.path(),
            &(222, "3".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(223, "4".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        write_lease(dir.path(), &a).unwrap();
        write_lease(dir.path(), &b).unwrap();
        assert_eq!(
            read_lease(dir.path()).unwrap().shell.pid,
            222,
            "单文件名布局：后写覆盖先写"
        );
        remove_lease(dir.path()).unwrap(); // 实例 A 退出
        assert!(
            !lease_path(dir.path()).exists(),
            "A 退出把 B 的记录一起删了 —— 这就是旧布局的缺陷"
        );
    }

    #[test]
    fn scan_leases_dedupes_the_legacy_mirror_of_the_same_instance() {
        let dir = TempDir::new("mirror-dedupe");
        let lease = lease_with(
            dir.path(),
            &(333, "5".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(334, "6".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        write_instance_lease(dir.path(), &lease).unwrap();
        write_lease(dir.path(), &lease).unwrap(); // 同一个实例的兼容镜像

        let scan = scan_leases(dir.path()).unwrap();
        assert_eq!(scan.candidates.len(), 1, "同一个实例的镜像不能算两份");
        assert!(!scan.candidates[0].legacy, "留下的应当是 per-pid 那份");
        assert!(scan.candidates[0].path.ends_with(instance_lease_file_name(333)));
    }

    #[test]
    fn legacy_mirror_is_not_overwritten_by_another_live_instance() {
        // 兼容镜像也不能退回"后写覆盖"：已被另一个**活着的**实例占着就不写。
        let dir = TempDir::new("mirror-owner");
        let first = Proc::spawn(ping(60));
        let second = Proc::spawn(ping(60));
        let a = lease_with(
            dir.path(),
            &identity_tuple(first.pid()),
            &(9001, "x".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        let b = lease_with(
            dir.path(),
            &identity_tuple(second.pid()),
            &(9002, "y".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );

        assert!(write_legacy_mirror(dir.path(), &a).unwrap().is_some());
        assert!(
            write_legacy_mirror(dir.path(), &b).unwrap().is_none(),
            "另一个活实例占着镜像时不许覆盖"
        );
        assert_eq!(read_lease(dir.path()).unwrap().shell.pid, a.shell.pid);
        // 同一个实例重写自己的镜像：允许
        assert!(write_legacy_mirror(dir.path(), &a).unwrap().is_some());
    }

    #[test]
    fn prune_removes_only_records_of_dead_shells() {
        let dir = TempDir::new("prune");
        let live_pid = std::process::id();
        let live = lease_with(
            dir.path(),
            &(
                live_pid,
                process_created_filetime(live_pid).unwrap(),
                process_image_path(live_pid).unwrap(),
            ),
            &(9001, "x".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        let dead = lease_with(
            dir.path(),
            &(0xFFFF_FFF0, "1".to_string(), r"C:\QIO\qio.exe".to_string()),
            &(0xFFFF_FFF1, "2".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        let live_path = write_instance_lease(dir.path(), &live).unwrap();
        let dead_path = write_instance_lease(dir.path(), &dead).unwrap();

        let removed = prune_dead_instance_leases(dir.path());
        assert_eq!(removed, vec![dead_path.clone()]);
        assert!(!dead_path.exists(), "已退出实例的记录要清掉");
        assert!(live_path.exists(), "活实例的记录不许删");
    }

    #[test]
    fn live_instances_lists_other_running_shells_only() {
        let dir = TempDir::new("live-instances");
        let shell = Proc::spawn(ping(60));
        let other = lease_with(
            dir.path(),
            &identity_tuple(shell.pid()),
            &(9001, "x".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        write_instance_lease(dir.path(), &other).unwrap();

        let me = std::process::id();
        let mine = lease_with(
            dir.path(),
            &(
                me,
                process_created_filetime(me).unwrap(),
                process_image_path(me).unwrap(),
            ),
            &(9002, "y".to_string(), r"C:\QIO\qio-backend.exe".to_string()),
        );
        write_instance_lease(dir.path(), &mine).unwrap();

        let others = live_instances(dir.path(), me);
        assert_eq!(others.len(), 1, "只列别的活实例：{others:?}");
        assert_eq!(others[0].lease.shell.pid, shell.pid());
    }

    #[test]
    fn close_installation_closes_every_live_instance_in_the_directory() {
        // 同一安装目录两个实例（各自真进程 + 同一个替身后端 exe）：
        // 卸载要删整个目录，两个都要按同样门槛收掉，两份记录都要删掉。
        let dir = TempDir::new("multi-close");
        let (backend_exe, backend_a) = decoy_backend(dir.path());
        let shell_a = Proc::spawn(ping(120));
        write_instance_lease(
            dir.path(),
            &lease_with(
                dir.path(),
                &identity_tuple(shell_a.pid()),
                &identity_tuple(backend_a.pid()),
            ),
        )
        .unwrap();

        let mut second = std::process::Command::new(&backend_exe);
        second.args(["-n", "120", "127.0.0.1"]);
        let backend_b = Proc::spawn(second);
        let shell_b = Proc::spawn(ping(120));
        write_instance_lease(
            dir.path(),
            &lease_with(
                dir.path(),
                &identity_tuple(shell_b.pid()),
                &identity_tuple(backend_b.pid()),
            ),
        )
        .unwrap();
        assert_eq!(scan_leases(dir.path()).unwrap().candidates.len(), 2);

        let report = close_installation(&close_req(dir.path(), 300));
        assert_eq!(report.exit_code, 0, "两个实例都要能收掉：{}", report.message);
        assert!(report.killed_backend && report.killed_shell, "{report:?}");
        assert_eq!(
            report.instances.len(),
            1,
            "另一个实例要出现在 instances 里：{}",
            report.message
        );
        assert_eq!(report.instances[0].lease_removed, true);
        assert!(!alive(shell_a.pid()) && !alive(backend_a.pid()));
        assert!(!alive(shell_b.pid()) && !alive(backend_b.pid()));
        assert!(
            scan_leases(dir.path()).unwrap().candidates.is_empty(),
            "两份记录都要删掉（镜像也不能留下）"
        );
    }

    // ---------- 重置恢复：记录里的旧进程身份核验 ----------

    #[test]
    fn probe_recorded_process_never_treats_a_reused_pid_as_the_old_process() {
        let dir = TempDir::new("probe-reused");
        let process = Proc::spawn(ping(120));
        let pid = process.pid();
        let (filetime, exe) = identity_of(pid);

        // 同 PID、不同创建时间 → PID 被系统复用，旧进程已退出。
        match probe_recorded_process(pid, "1", &exe) {
            RecordedProcessProbe::Recycled {
                created_filetime, ..
            } => assert_eq!(created_filetime, filetime),
            _ => panic!("创建时间不同必须判成 PID 复用"),
        }
        // 同 PID、同创建时间、不同可执行文件 → 同样判成复用。
        let other_exe = dir.path().join("other.exe").to_string_lossy().to_string();
        match probe_recorded_process(pid, &filetime, &other_exe) {
            RecordedProcessProbe::Recycled { exe, .. } => {
                assert_eq!(exe, process_image_path(pid).unwrap())
            }
            _ => panic!("映像路径不同必须判成 PID 复用"),
        }
        assert!(alive(pid), "身份不符时绝不允许结束任何进程");

        // 三要素一致 → 给出已核验句柄。
        match probe_recorded_process(pid, &filetime, &exe) {
            RecordedProcessProbe::Verified(guard) => {
                assert_eq!(guard.pid(), pid);
                assert!(guard.is_alive());
            }
            _ => panic!("三要素一致时必须核验通过"),
        }
        // 不存在的 pid → 已退出（不是「无法核验」）。
        assert!(matches!(
            probe_recorded_process(0xFFFF_FFF0, &filetime, &exe),
            RecordedProcessProbe::Gone
        ));
    }

    #[test]
    fn a_terminated_process_is_reported_as_gone_not_as_unverifiable() {
        // 现场（2026-12-04 完整重置 E2E 实测）：shell_quit 结束后端后，外壳仍持有
        // CommandChild 句柄，进程对象还在；旧实现先读身份，读不到就判成「无法核验」，
        // 把一次正常的重置卡在「正在停止后台任务」。退出码已经是结论：旧进程已退出。
        let proc = Proc::spawn(ping(60));
        let pid = proc.pid();
        let (filetime, exe) = identity_of(pid);
        let _ = kill_tree_by_pid(pid);
        std::thread::sleep(Duration::from_millis(300));
        let zombie = ProcessGuard::open(pid).map(|guard| !guard.is_alive());
        assert!(
            matches!(
                probe_recorded_process(pid, &filetime, &exe),
                RecordedProcessProbe::Gone
            ),
            "已退出进程必须判成 Gone（zombie 句柄={zombie:?}）"
        );
    }

    #[test]
    fn lease_for_backend_pid_only_returns_a_lease_whose_identity_still_matches() {
        let dir = TempDir::new("lease-by-pid");
        let backend = Proc::spawn(ping(120));
        let shell = Proc::spawn(ping(120));
        let lease = lease_with(
            dir.path(),
            &identity_tuple(shell.pid()),
            &identity_tuple(backend.pid()),
        );
        write_instance_lease(dir.path(), &lease).unwrap();

        let found = lease_for_backend_pid(dir.path(), backend.pid()).expect("应当找到匹配的 lease");
        assert_eq!(found.backend.pid, backend.pid());
        // 记录里的创建时间对不上（PID 复用）→ 不能用它补身份。
        let mut stale = lease.clone();
        stale.backend.created_filetime = "1".to_string();
        write_instance_lease(dir.path(), &stale).unwrap();
        assert!(lease_for_backend_pid(dir.path(), backend.pid()).is_none());
        assert!(alive(backend.pid()), "找不到可信 lease 时不许碰进程");
    }
}
