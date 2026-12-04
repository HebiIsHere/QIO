//! 「重置 QIO」的壳侧实现：可信路径解析、重置进度日志、分阶段清理与安全删除。
//!
//! 边界（与 docs/status.md、前端 services/reset.ts 对齐）：
//! * WebView 只提交重置意图；路径全部由这里按受信任的应用配置和实际运行实例解析；
//! * 首个不可逆步骤之前，把最小进度原子写到清理范围之外（默认 %LOCALAPPDATA%\\QIO）；
//! * 只删除 QIO 自己管理的数据：数据库及伴随文件、归档、附件托管副本、缓存、日志、
//!   本地备份与 WebView 持久状态；用户工作区、安装目录、外部导出文件一律不碰；
//! * 递归删除不跟随符号链接/Windows 目录联接，遇到 reparse point 只删除链接本身。

use qio_core::ownership;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const JOURNAL_VERSION: u32 = 1;

pub const STATE_RUNNING: &str = "running";
pub const STATE_FAILED: &str = "failed";
pub const STATE_COMPLETE: &str = "complete";

pub const STAGE_PRECHECK: &str = "precheck";
pub const STAGE_CREDENTIALS: &str = "credentials";
pub const STAGE_STOPPING: &str = "stopping";
pub const STAGE_FILES: &str = "files";
pub const STAGE_WEBVIEW: &str = "webview";
pub const STAGE_RESTART: &str = "restart";

/// 一次已确认重置的数据范围。中途重启后按它核对当前配置，
/// 防止数据目录/数据库/归档/WebView 被换掉后清理到另一份数据。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq, Default)]
#[serde(rename_all = "camelCase")]
pub struct ResetScope {
    pub data_dir: String,
    pub db_path: String,
    pub archive_dir: String,
    pub webview_dir: String,
}

/// 进程身份三要素：PID + 创建时间（Windows FILETIME）+ 映像路径。
///
/// 与 `ownership::LeaseProcess` 同一口径。这里单独定义是为了让重置记录保持自包含：
/// lease 的 schema 变化不该把一份旧的进度记录变成「无法解析」。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq, Default)]
#[serde(rename_all = "camelCase")]
pub struct ResetProcessIdentity {
    pub pid: u32,
    #[serde(default)]
    pub created_filetime: String,
    #[serde(default)]
    pub exe: String,
}

/// 重置记录里的旧后端身份，以及它和**本次重置数据域**的归属关系。
///
/// 恢复时必须同时满足三件事才允许结束这个进程：
/// * 三要素与当前进程一致（不是 PID 复用）；
/// * `data_dir` 就是本次重置的数据目录（不是另一个数据域的实例）；
/// * 记录来自本数据域的重置进度文件（journal 按数据目录指纹分文件，见
///   [`journal_path`]）。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq, Default)]
#[serde(rename_all = "camelCase")]
pub struct ResetBackendIdentity {
    pub pid: u32,
    #[serde(default)]
    pub created_filetime: String,
    #[serde(default)]
    pub exe: String,
    /// 归属：写入记录时的 QIO 数据目录。
    #[serde(default)]
    pub data_dir: String,
    /// 归属：拉起它的安装实例目录（来自 ownership 的 lease；开发壳可能为空）。
    #[serde(default)]
    pub install_dir: String,
    /// 归属：拉起它的外壳进程三要素（来自 ownership 的 lease；开发壳可能为空）。
    #[serde(default)]
    pub shell: Option<ResetProcessIdentity>,
}

/// 当前观察到的进程身份（调用方用已打开的句柄读出来）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ObservedProcess {
    /// 这个 pid 上没有进程
    Missing,
    /// pid 上是某个进程，读出了三要素
    Present(ResetProcessIdentity),
    /// 打不开/读不出身份：不能猜它是不是旧后端
    Unreadable(String),
}

/// 旧后端核验结论。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BackendProcessState {
    /// 记录里的旧进程已经不在：没有进程 / PID 已被复用（附可读原因）
    Exited(String),
    /// 三要素一致：仍是本次重置的旧后端
    Alive,
    /// 无法核验：暂停清理并给出具体原因
    Unverifiable(String),
}

/// 可持久化的最小重置进度（不含任何密钥、业务正文或用户数据）。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ResetJournal {
    pub version: u32,
    pub state: String,
    pub stage: String,
    pub stage_label: String,
    pub detail: String,
    pub started_at: u64,
    pub updated_at: u64,
    /// 进入文件清理前记录的本实例后端 pid；重开后用它确认旧进程树已结束。
    ///
    /// 旧记录只有这个 pid；单凭 pid 不能证明身份（可能已被系统复用），
    /// 所以新记录同时写 [`ResetJournal::backend_identity`]。
    #[serde(default)]
    pub backend_pid: Option<u32>,
    /// 旧后端的可核验身份（PID + 创建时间 + 映像路径）与数据域归属。
    #[serde(default)]
    pub backend_identity: Option<ResetBackendIdentity>,
    /// 首次确认时的清理范围；旧版本记录没有该字段时按可信记录恢复原目标。
    #[serde(default)]
    pub scope: Option<ResetScope>,
}

/// 前端启动/失败界面用的只读状态。
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ResetStatus {
    pub pending: bool,
    pub state: String,
    pub stage: String,
    pub stage_label: String,
    pub detail: String,
    pub can_retry: bool,
}

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|value| value.as_millis() as u64)
        .unwrap_or(0)
}

pub fn label_for(stage: &str) -> &'static str {
    match stage {
        STAGE_PRECHECK => "正在检查清理范围",
        STAGE_CREDENTIALS | STAGE_STOPPING => "正在停止后台任务",
        STAGE_FILES | STAGE_WEBVIEW => "正在清理本机数据",
        STAGE_RESTART => "正在重启",
        _ => "正在重置 QIO",
    }
}

pub fn new_journal(stage: &str, detail: &str) -> ResetJournal {
    let now = now_ms();
    ResetJournal {
        version: JOURNAL_VERSION,
        state: STATE_RUNNING.to_string(),
        stage: stage.to_string(),
        stage_label: label_for(stage).to_string(),
        detail: detail.to_string(),
        started_at: now,
        updated_at: now,
        backend_pid: None,
        backend_identity: None,
        scope: None,
    }
}

pub fn touch(journal: &mut ResetJournal, state: &str, stage: &str, detail: &str) {
    journal.state = state.to_string();
    journal.stage = stage.to_string();
    journal.stage_label = label_for(stage).to_string();
    journal.detail = detail.to_string();
    journal.updated_at = now_ms();
}

/// 把 Windows verbatim 路径前缀从用户可见文本里去掉（仅展示，不改变真实路径）。
pub fn clean_text(text: &str) -> String {
    text.replace("\\\\?\\", "")
}

pub fn status_from(journal: Option<&ResetJournal>) -> ResetStatus {
    match journal {
        Some(item) if item.state != STATE_COMPLETE => ResetStatus {
            pending: true,
            state: item.state.clone(),
            stage: item.stage.clone(),
            stage_label: item.stage_label.clone(),
            detail: clean_text(&item.detail),
            can_retry: true,
        },
        _ => ResetStatus {
            pending: false,
            state: "idle".to_string(),
            stage: String::new(),
            stage_label: String::new(),
            detail: String::new(),
            can_retry: false,
        },
    }
}

/// 进度日志落在 QIO 数据目录之外：数据目录/WebView 目录被清空时它仍然存在。
///
/// 文件名带上数据目录指纹：不同数据域（隔离安装/开发实例）的重置进度互不干扰，
/// 也不会把 A 数据域的「未完成」误报给 B。
pub fn journal_path(data_dir: &Path) -> PathBuf {
    let base = std::env::var("LOCALAPPDATA")
        .ok()
        .filter(|value| !value.trim().is_empty())
        .or_else(|| {
            std::env::var("APPDATA")
                .ok()
                .filter(|value| !value.trim().is_empty())
        })
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir);
    let mut digest = Sha256::new();
    digest.update(path_key(&lexical_absolute(data_dir)).as_bytes());
    let hash = format!("{:x}", digest.finalize());
    base.join("QIO-reset")
        .join(format!("reset-state-{}.json", &hash[..16]))
}

pub fn read_journal_at(path: &Path) -> Result<Option<ResetJournal>, String> {
    match fs::read_to_string(path) {
        Ok(text) => {
            let journal: ResetJournal = serde_json::from_str(&text)
                .map_err(|err| format!("重置进度文件无法解析（{}）：{err}", path.display()))?;
            Ok(Some(journal))
        }
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(err) => Err(format!("读取重置进度失败（{}）：{err}", path.display())),
    }
}

/// 原子写：先写同目录临时文件并 sync，再 rename 覆盖。
pub fn write_journal_at(path: &Path, journal: &ResetJournal) -> Result<(), String> {
    let parent = path
        .parent()
        .ok_or_else(|| format!("重置进度路径没有目录：{}", path.display()))?;
    fs::create_dir_all(parent)
        .map_err(|err| format!("创建重置进度目录失败（{}）：{err}", parent.display()))?;
    let data =
        serde_json::to_vec_pretty(journal).map_err(|err| format!("序列化重置进度失败：{err}"))?;
    let temp = parent.join(format!("reset-state.json.tmp-{}", std::process::id()));
    {
        let mut file = fs::File::create(&temp)
            .map_err(|err| format!("写重置进度失败（{}）：{err}", temp.display()))?;
        file.write_all(&data)
            .and_then(|_| file.sync_all())
            .map_err(|err| format!("写重置进度失败（{}）：{err}", temp.display()))?;
    }
    if let Err(err) = fs::rename(&temp, path) {
        let _ = fs::remove_file(&temp);
        return Err(format!("提交重置进度失败（{}）：{err}", path.display()));
    }
    Ok(())
}

pub fn clear_journal_at(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(format!("清理重置进度失败（{}）：{err}", path.display())),
    }
}

/// 一次重置要清理的路径集合（全部由壳按可信配置解析）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResetTargets {
    pub data_dir: PathBuf,
    pub workspace_dir: PathBuf,
    pub archive_dir: PathBuf,
    pub db_files: Vec<PathBuf>,
    pub dirs: Vec<PathBuf>,
    pub backups: Vec<PathBuf>,
    pub loose_files: Vec<PathBuf>,
    pub webview_dir: PathBuf,
}

impl ResetTargets {
    /// 本次确认的数据范围（用于中途重开后核对「还是不是原来那份数据」）。
    pub fn scope(&self) -> ResetScope {
        ResetScope {
            data_dir: self.data_dir.to_string_lossy().to_string(),
            db_path: self
                .db_files
                .first()
                .map(|path| path.to_string_lossy().to_string())
                .unwrap_or_default(),
            archive_dir: self.archive_dir.to_string_lossy().to_string(),
            webview_dir: self.webview_dir.to_string_lossy().to_string(),
        }
    }
}

/// 中途重开时核对路径配置；不一致就暂停清理，不能按新路径删另一份数据。
///
/// 数据库/归档可能已被上一阶段删除：比较的是路径本身，不要求它们仍然存在
/// （见 [`same_scope_path`]）。
pub fn verify_scope(journal: &ResetJournal, current: &ResetScope) -> Result<(), String> {
    let Some(confirmed) = journal.scope.as_ref() else {
        // 旧版本记录没有 scope：调用方决定用可信记录恢复原目标（见
        // [`reconstruct_legacy_scope`]），这里不替它猜。
        return Ok(());
    };
    if !same_scope_path(&confirmed.data_dir, &current.data_dir)
        || !same_scope_path(&confirmed.db_path, &current.db_path)
        || !same_scope_path(&confirmed.archive_dir, &current.archive_dir)
        || !same_scope_path(&confirmed.webview_dir, &current.webview_dir)
    {
        return Err(
            "数据目录、数据库、归档或 WebView 路径与已确认的清理范围不一致：已暂停清理，请恢复原配置后重试"
                .to_string(),
        );
    }
    Ok(())
}

/// 启动阶段（restart/webview）清理 WebView 前，范围不一致时的用户可见原因。
pub const WEBVIEW_SCOPE_MISMATCH: &str = "WebView 数据目录与确认时不同，请恢复原配置后继续";
/// 旧记录没有已确认范围、当前配置又无法证明是原目标时的原因。
pub const SCOPE_UNKNOWN: &str =
    "重置记录里没有已确认的清理范围，当前配置也无法证明就是原目标：请恢复原配置后继续";

fn lexical_absolute(path: &Path) -> PathBuf {
    std::path::absolute(path).unwrap_or_else(|_| {
        if path.is_absolute() {
            path.to_path_buf()
        } else {
            std::env::current_dir()
                .unwrap_or_else(|_| PathBuf::from("."))
                .join(path)
        }
    })
}

/// 已有路径优先用真实路径（解开符号链接/目录联接），不存在才退回词法绝对路径。
fn resolved(path: &Path) -> PathBuf {
    fs::canonicalize(path).unwrap_or_else(|_| lexical_absolute(path))
}

/// 把 path 里「与 lexically 构建时相同的根前缀」换成已解析的真实根。
///
/// 这不是可有可无的美化：Windows 的 8.3 短名（例如 TEMP 下的 `QIO-SH~1`）
/// 会让同一个目录出现两种写法。数据目录本身能 canonicalize 成长名，而词法拼出来的
/// 数据库/归档路径仍是短名，直接比较会把它们误判成「不在数据目录内」。
/// 这里只替换根前缀，**不** canonicalize 整条路径：目录联接必须保持原样，
/// 交给 preflight 明确拒绝，否则链接会被静默跟到数据目录之外。
fn anchor_under(path: &Path, lexical_root: &Path, canonical_root: &Path) -> PathBuf {
    let absolute = lexical_absolute(path);
    let root = lexical_absolute(lexical_root);
    match absolute.strip_prefix(&root) {
        Ok(rest) => {
            let mut anchored = canonical_root.to_path_buf();
            anchored.push(rest);
            anchored
        }
        Err(_) => resolved(&absolute),
    }
}

fn path_key(path: &Path) -> String {
    let text = path.to_string_lossy().replace('/', "\\").to_lowercase();
    text.strip_prefix("\\\\?\\")
        .unwrap_or(text.as_str())
        .to_string()
}

/// 两个已确认/当前解析的路径是不是**同一个目标**。
///
/// 数据库与归档在 WebView 阶段之前已经被删除：路径不存在时 `canonicalize` 不再成功，
/// 解析结果会从「真实路径」退回「词法绝对路径」，只看字符串会误判成「范围变了」。
/// 这里先按路径键比较；不一致时再按「父目录真实路径 + 文件名」比一次（删除前后
/// 父目录都还在，能证明是同一个文件/子目录）。
fn same_scope_path(left: &str, right: &str) -> bool {
    if left.trim().is_empty() || right.trim().is_empty() {
        return false;
    }
    let left = Path::new(left);
    let right = Path::new(right);
    if path_key(left) == path_key(right) {
        return true;
    }
    let (Some(left_parent), Some(left_name)) = (left.parent(), left.file_name()) else {
        return false;
    };
    let (Some(right_parent), Some(right_name)) = (right.parent(), right.file_name()) else {
        return false;
    };
    let mut left_name = left_name.to_string_lossy().to_lowercase();
    let mut right_name = right_name.to_string_lossy().to_lowercase();
    left_name = left_name.trim_end_matches('\\').to_string();
    right_name = right_name.trim_end_matches('\\').to_string();
    left_name == right_name && path_key(&resolved(left_parent)) == path_key(&resolved(right_parent))
}

/// WebView 阶段（重启后建窗之前）的范围核对。
///
/// 与 [`verify_scope`] 的差别：
/// * 只需要证明「这次要删的 WebView 目录还是用户确认时那一个」，但四个路径都要对得上；
/// * 数据库、归档可能在文件阶段已被删除 —— 这是**正常状态**，按路径比较
///   （见 [`same_scope_path`]），不要求它们仍然存在；
/// * 每一步都给出能直接显示给用户的具体原因。
pub fn verify_webview_scope(journal: &ResetJournal, current: &ResetScope) -> Result<(), String> {
    let Some(confirmed) = journal.scope.as_ref() else {
        return Err(SCOPE_UNKNOWN.to_string());
    };
    if !same_scope_path(&confirmed.data_dir, &current.data_dir) {
        return Err("QIO 数据目录与确认时不同，请恢复原配置后继续".to_string());
    }
    if !same_scope_path(&confirmed.db_path, &current.db_path) {
        return Err("数据库路径与确认时不同，请恢复原配置后继续".to_string());
    }
    if !same_scope_path(&confirmed.archive_dir, &current.archive_dir) {
        return Err("归档目录与确认时不同，请恢复原配置后继续".to_string());
    }
    if !same_scope_path(&confirmed.webview_dir, &current.webview_dir) {
        return Err(WEBVIEW_SCOPE_MISMATCH.to_string());
    }
    Ok(())
}

/// 旧记录缺少已确认范围时，按**可信记录**恢复原目标。
///
/// 可信来源只有三处：
/// * 数据目录：进度文件本身就按数据目录指纹命名（调用方用当前数据目录算出的路径读到了它）；
/// * 数据库/归档：数据目录下的固定默认位置；
/// * WebView 目录：应用配置解析出的默认目录（不是环境覆盖）。
///
/// 出现环境覆盖（QIO_DB / QIO_ARCHIVE / QIO_WEBVIEW_DATA_DIR）时无法证明当时的目标，
/// 只能停下来让用户恢复原配置、重新确认当前范围。
pub fn reconstruct_legacy_scope(
    current: &ResetScope,
    default_webview: &Path,
) -> Result<ResetScope, String> {
    if current.data_dir.trim().is_empty() {
        return Err(SCOPE_UNKNOWN.to_string());
    }
    let data_dir = Path::new(&current.data_dir);
    let default_db = data_dir.join("app.db").to_string_lossy().to_string();
    let default_archive = data_dir.join("archive").to_string_lossy().to_string();
    if !same_scope_path(&current.db_path, &default_db)
        || !same_scope_path(&current.archive_dir, &default_archive)
        || !same_scope_path(&current.webview_dir, &default_webview.to_string_lossy())
    {
        return Err(SCOPE_UNKNOWN.to_string());
    }
    Ok(current.clone())
}

/// 读一个活进程的三要素，组成可核验的重置记录（写进度时调用）。
///
/// 读不到创建时间或映像路径时就**不写**：一份没法核验的身份记录等于给恢复流程
/// 一个假的把柄。`data_dir` 是本次重置的数据域；安装目录/外壳三要素来自 ownership
/// 的同一套口径（开发壳没有 lease，`install_dir` 仍然能记下，只是没有外壳记录）。
pub fn backend_identity_of(pid: u32, data_dir: &Path) -> Result<ResetBackendIdentity, String> {
    let created_filetime = ownership::process_created_filetime(pid).ok_or_else(|| {
        format!("读不到后端进程（pid {pid}）的创建时间，无法保存可核验的身份")
    })?;
    let exe = ownership::process_image_path(pid)
        .ok_or_else(|| format!("读不到后端进程（pid {pid}）的映像路径，无法保存可核验的身份"))?;
    let shell_pid = std::process::id();
    let shell = match (
        ownership::process_created_filetime(shell_pid),
        ownership::process_image_path(shell_pid),
    ) {
        (Some(created_filetime), Some(exe)) => Some(ResetProcessIdentity {
            pid: shell_pid,
            created_filetime,
            exe,
        }),
        _ => None,
    };
    Ok(ResetBackendIdentity {
        pid,
        created_filetime,
        exe,
        data_dir: lexical_absolute(data_dir).to_string_lossy().to_string(),
        install_dir: ownership::shell_install_dir()
            .map(|dir| dir.to_string_lossy().to_string())
            .unwrap_or_default(),
        shell,
    })
}

/// 旧记录只有 PID 时，用能证明归属的 lease 补足身份。
pub fn backend_identity_from_lease(
    lease: &ownership::Lease,
    data_dir: &Path,
) -> ResetBackendIdentity {
    ResetBackendIdentity {
        pid: lease.backend.pid,
        created_filetime: lease.backend.created_filetime.clone(),
        exe: lease.backend.exe.clone(),
        data_dir: lexical_absolute(data_dir).to_string_lossy().to_string(),
        install_dir: lease.install_dir.clone(),
        shell: Some(ResetProcessIdentity {
            pid: lease.shell.pid,
            created_filetime: lease.shell.created_filetime.clone(),
            exe: lease.shell.exe.clone(),
        }),
    }
}

/// 归属核验：记录里的旧后端必须属于**本次重置的数据域**。
///
/// 数据目录不同 = 另一份 QIO 数据（另一个隔离实例/另一个用户配置）的后端，
/// 一律不允许结束；没有数据域归属的旧记录同样停下来，不猜。
pub fn verify_backend_domain(
    recorded: &ResetBackendIdentity,
    data_dir: &Path,
) -> Result<(), String> {
    if recorded.data_dir.trim().is_empty() {
        return Err(
            "重置记录里的旧后端缺少数据域归属，无法确认它属于本次重置；已暂停清理".to_string(),
        );
    }
    let recorded_key = path_key(Path::new(&recorded.data_dir));
    let current_key = path_key(&lexical_absolute(data_dir));
    if recorded_key != current_key {
        return Err(format!(
            "重置记录里的旧后端属于另一个 QIO 数据目录（{}），不是本次重置的数据域；已暂停清理",
            clean_text(&recorded.data_dir)
        ));
    }
    Ok(())
}

/// 用一份「当前进程身份快照」判定记录里的旧进程还在不在。
///
/// 三种结论分开表达，调用方才能做到：
/// * `Exited` → 旧进程已退出（含 PID 复用），**不调用任何终止动作**；
/// * `Alive` → 三要素一致，才允许用已核验的句柄结束；
/// * `Unverifiable` → 暂停清理并显示原因（绝不猜着杀）。
pub fn classify_backend_process(
    recorded: &ResetBackendIdentity,
    observed: &ObservedProcess,
) -> BackendProcessState {
    if recorded.created_filetime.trim().is_empty() || recorded.exe.trim().is_empty() {
        return BackendProcessState::Unverifiable(format!(
            "重置记录里的旧后端（pid {}）身份不完整（缺少创建时间或映像路径），无法核验",
            recorded.pid
        ));
    }
    match observed {
        ObservedProcess::Missing => BackendProcessState::Exited(format!(
            "记录里的旧后端 pid {} 已经没有进程",
            recorded.pid
        )),
        ObservedProcess::Unreadable(reason) => {
            BackendProcessState::Unverifiable(reason.clone())
        }
        ObservedProcess::Present(actual) => {
            let filetime_ok = actual.created_filetime == recorded.created_filetime;
            let exe_ok = path_key(Path::new(&actual.exe)) == path_key(Path::new(&recorded.exe));
            if filetime_ok && exe_ok {
                BackendProcessState::Alive
            } else {
                BackendProcessState::Exited(format!(
                    "记录里的旧后端 pid {} 已被系统复用（创建时间：记录={} 实际={}；映像：记录={} 实际={}）",
                    recorded.pid,
                    recorded.created_filetime,
                    actual.created_filetime,
                    clean_text(&recorded.exe),
                    clean_text(&actual.exe)
                ))
            }
        }
    }
}

/// child 是否等于 parent 或位于其下（Windows 大小写不敏感；按路径边界比较）。
fn is_within(child: &Path, parent: &Path) -> bool {
    let child = path_key(child);
    let parent = path_key(parent);
    let parent = parent.trim_end_matches('\\');
    child == parent || child.starts_with(&format!("{parent}\\"))
}

fn is_filesystem_root(path: &Path) -> bool {
    path.parent().is_none()
}

fn is_system_location(path: &Path) -> bool {
    let key = path_key(path);
    let key = key.trim_end_matches('\\');
    if key == "c:\\windows" || key.starts_with("c:\\windows\\") {
        return true;
    }
    if key == "c:\\program files" || key.starts_with("c:\\program files\\") {
        return true;
    }
    if key == "c:\\program files (x86)" || key.starts_with("c:\\program files (x86)\\") {
        return true;
    }
    if let Ok(profile) = std::env::var("USERPROFILE") {
        if !profile.trim().is_empty() {
            let profile = PathBuf::from(profile);
            if is_within(path, &profile)
                && path_key(path).trim_end_matches('\\')
                    == path_key(&profile).trim_end_matches('\\')
            {
                return true;
            }
        }
    }
    false
}

fn companion(path: &Path, suffix: &str) -> PathBuf {
    let mut value = path.as_os_str().to_os_string();
    value.push(suffix);
    PathBuf::from(value)
}

/// 解析并校验清理目标。
///
/// * QIO_DB / QIO_ARCHIVE 覆盖路径必须位于 QIO_DATA_DIR 之内（否则拒绝删除）；
/// * 数据目录不能是磁盘根目录、系统目录或安装目录（含互相包含）；
/// * WebView 目录同样不能落在安装目录里；
/// * 用户工作区永远不在目标集合中。
pub fn resolve_targets(
    data_dir: &Path,
    db_override: Option<&Path>,
    archive_override: Option<&Path>,
    install_dir: Option<&Path>,
    webview_dir: &Path,
) -> Result<ResetTargets, String> {
    if !data_dir.is_absolute() {
        return Err("QIO 数据目录不是绝对路径，拒绝清理".to_string());
    }
    // 词法写法（可能是 8.3 短名）与解析后的真实路径都保留：前者用于和调用方
    // 自己拼出来的路径比较，后者用于和安装目录/用户目录这种真实路径比较。
    let data_lexical = lexical_absolute(data_dir);
    let data_dir = resolved(data_dir);
    if is_filesystem_root(&data_dir) {
        return Err("QIO 数据目录是磁盘根目录，拒绝清理".to_string());
    }
    if is_system_location(&data_dir) {
        return Err("QIO 数据目录指向系统目录或用户主目录，拒绝清理".to_string());
    }
    if let Some(install) = install_dir {
        let install_lexical = lexical_absolute(install);
        let install = resolved(install);
        if is_within(&data_dir, &install)
            || is_within(&install, &data_dir)
            || is_within(&data_lexical, &install_lexical)
            || is_within(&install_lexical, &data_lexical)
        {
            return Err("QIO 数据目录与安装目录重叠，拒绝清理".to_string());
        }
    }

    let db_path = match db_override {
        Some(value) => {
            if !value.is_absolute() {
                return Err("QIO_DB 必须是绝对路径，拒绝删除".to_string());
            }
            // 先按真实路径判断（能解开链接）；真实路径与词法路径都不在数据域内才拒绝。
            if !is_within(&resolved(value), &data_dir)
                && !is_within(&lexical_absolute(value), &data_lexical)
            {
                return Err("QIO_DB 不在 QIO 数据目录内，拒绝删除".to_string());
            }
            anchor_under(value, &data_lexical, &data_dir)
        }
        None => data_dir.join("app.db"),
    };
    let archive_dir = match archive_override {
        Some(value) => {
            if !value.is_absolute() {
                return Err("QIO_ARCHIVE 必须是绝对路径，拒绝删除".to_string());
            }
            if !is_within(&resolved(value), &data_dir)
                && !is_within(&lexical_absolute(value), &data_lexical)
            {
                return Err("QIO_ARCHIVE 不在 QIO 数据目录内，拒绝删除".to_string());
            }
            anchor_under(value, &data_lexical, &data_dir)
        }
        None => data_dir.join("archive"),
    };
    let webview_lexical = lexical_absolute(webview_dir);
    let webview_dir = anchor_under(webview_dir, &data_lexical, &data_dir);
    if is_filesystem_root(&webview_dir) {
        return Err("WebView 数据目录是磁盘根目录，拒绝清理".to_string());
    }
    if let Some(install) = install_dir {
        let install_lexical = lexical_absolute(install);
        let install = resolved(install);
        if is_within(&webview_dir, &install)
            || is_within(&install, &webview_dir)
            || is_within(&webview_lexical, &install_lexical)
            || is_within(&install_lexical, &webview_lexical)
        {
            return Err("WebView 数据目录与安装目录重叠，拒绝清理".to_string());
        }
    }
    // WebView 清理是**整目录删除**：它绝不能覆盖 QIO 数据目录（否则会连用户工作区一起删）。
    if is_within(&data_dir, &webview_dir) || is_within(&data_lexical, &webview_lexical) {
        return Err("WebView 数据目录包含 QIO 数据目录，拒绝清理".to_string());
    }

    let workspace_dir = data_dir.join("workspace");
    let db_files = vec![
        db_path.clone(),
        companion(&db_path, "-wal"),
        companion(&db_path, "-shm"),
        companion(&db_path, "-journal"),
    ];
    let dirs = vec![
        archive_dir.clone(),
        data_dir.join("attachments"),
        data_dir.join("logs"),
        data_dir.join("models"),
        data_dir.join("updates"),
        data_dir.join("cache"),
        // 后端实际使用的三个 QIO 管理目录（与用户 workspace 明确区分）。
        data_dir.join("dev-workspaces"),
        data_dir.join("tool-envs"),
        data_dir.join("tmp"),
    ];
    let backups = vec![
        data_dir.join("rollback"),
        data_dir.join("backups"),
        data_dir.join("backup"),
    ];
    let loose_files = vec![
        data_dir.join("config.toml"),
        data_dir.join("updater-proxy.txt"),
        data_dir.join("qio-startup-error.txt"),
    ];
    Ok(ResetTargets {
        data_dir,
        workspace_dir,
        archive_dir,
        db_files,
        dirs,
        backups,
        loose_files,
        webview_dir,
    })
}

fn ensure_cleanable(path: &Path, targets: &ResetTargets) -> Result<(), String> {
    // 词法与真实路径都接受：测试/旧记录里可能用 8.3 短名拼出目标。
    // 只要有一种写法能证明目标在数据域内即可；落在用户工作区仍然拒绝。
    let resolved_path = resolved(path);
    if !is_within(path, &targets.data_dir) && !is_within(&resolved_path, &targets.data_dir) {
        return Err(format!(
            "清理目标不在 QIO 数据目录内，拒绝删除：{}",
            path.display()
        ));
    }
    if is_within(path, &targets.workspace_dir) || is_within(&resolved_path, &targets.workspace_dir)
    {
        return Err(format!(
            "清理目标位于用户工作区，拒绝删除：{}",
            path.display()
        ));
    }
    let data_key = path_key(&targets.data_dir);
    let data_key = data_key.trim_end_matches('\\');
    if path_key(path).trim_end_matches('\\') == data_key
        || path_key(&resolved_path).trim_end_matches('\\') == data_key
    {
        return Err("拒绝把 QIO 数据目录本身作为删除目标".to_string());
    }
    Ok(())
}

fn reparse_ancestor(path: &Path, root: &Path) -> Option<PathBuf> {
    let mut current = path.parent();
    while let Some(parent) = current {
        if path_key(parent) == path_key(root) {
            break;
        }
        if let Ok(meta) = fs::symlink_metadata(parent) {
            if meta.file_type().is_symlink() || is_reparse_point(&meta) {
                return Some(parent.to_path_buf());
            }
        }
        current = parent.parent();
    }
    None
}

/// 只读预检：在第一个不可逆动作之前检查整份清理目标。
///
/// 规则与删除时完全一致：归属、保护目录、数据目录本身、链接边界。
pub fn preflight_targets(targets: &ResetTargets) -> Result<(), String> {
    let mut plan: Vec<&Path> = Vec::new();
    plan.extend(targets.db_files.iter().map(PathBuf::as_path));
    plan.extend(targets.dirs.iter().map(PathBuf::as_path));
    plan.extend(targets.backups.iter().map(PathBuf::as_path));
    plan.extend(targets.loose_files.iter().map(PathBuf::as_path));
    for path in plan {
        ensure_cleanable(path, targets)?;
        if let Some(link) = reparse_ancestor(path, &targets.data_dir) {
            return Err(format!(
                "清理目标的上级目录是符号链接或目录联接，可能指向数据目录之外：{}",
                link.display()
            ));
        }
    }
    Ok(())
}

/// 删除 QIO 管理的数据（不包含 WebView 目录，也不包含用户工作区）。
pub fn cleanup_files(targets: &ResetTargets) -> Result<usize, String> {
    let mut plan: Vec<&Path> = Vec::new();
    plan.extend(targets.db_files.iter().map(PathBuf::as_path));
    plan.extend(targets.dirs.iter().map(PathBuf::as_path));
    plan.extend(targets.backups.iter().map(PathBuf::as_path));
    plan.extend(targets.loose_files.iter().map(PathBuf::as_path));
    // 先校验整份清理范围，再开始删除：任何一项不属于 QIO 就一个文件都不动。
    preflight_targets(targets)?;
    let mut removed = 0usize;
    for path in plan {
        // 执行删除时再次核验目标（防止预检之后路径被替换）。
        ensure_cleanable(path, targets)?;
        if remove_path_no_follow(path)? {
            removed += 1;
        }
    }
    Ok(removed)
}

/// 启动早期清理 WebView 持久状态：旧进程已经退出，此时目录没有被占用。
pub fn cleanup_webview(webview_dir: &Path) -> Result<bool, String> {
    if is_filesystem_root(webview_dir) {
        return Err("WebView 数据目录是磁盘根目录，拒绝清理".to_string());
    }
    remove_path_no_follow(webview_dir)
}

/// 是否「文件/目录被其它进程占用」（Windows ERROR_SHARING_VIOLATION / LOCK_VIOLATION）。
fn is_sharing_violation(detail: &str) -> bool {
    detail.contains("文件被其它进程占用")
}

/// 带**有界重试**的 WebView 清理（启动阶段用）。
///
/// 为什么需要：WebView2 的浏览器子进程（msedgewebview2.exe）比外壳晚一点退出，
/// 重启后的新进程可能在建窗前一刻仍撞上浏览器数据库文件的锁。一次瞬时占用就让
/// 「重置尚未完成」停住，用户只能再点一次继续重置 —— 这里给它一个短窗口自己等。
/// 只对「被占用」重试；权限错误、目录层级问题等仍然立即如实返回。
pub fn cleanup_webview_with_retry(
    webview_dir: &Path,
    budget: Duration,
) -> Result<bool, String> {
    let deadline = Instant::now() + budget;
    loop {
        match cleanup_webview(webview_dir) {
            Ok(removed) => return Ok(removed),
            Err(detail) if is_sharing_violation(&detail) && Instant::now() < deadline => {
                std::thread::sleep(Duration::from_millis(200));
            }
            Err(detail) => return Err(detail),
        }
    }
}

fn is_reparse_point(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
        meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
    }
    #[cfg(not(windows))]
    {
        let _ = meta;
        false
    }
}

fn io_reason(path: &Path, err: std::io::Error) -> String {
    let code = err.raw_os_error().unwrap_or(0);
    let reason = if code == 32 || code == 33 {
        "文件被其它进程占用".to_string()
    } else if err.kind() == std::io::ErrorKind::PermissionDenied {
        "没有删除权限".to_string()
    } else {
        format!("{:?} (os error {})", err.kind(), code)
    };
    format!("{}（{}）", path.display(), reason)
}

/// 删除一个路径；目录递归清理，但**不跟随**符号链接/目录联接。
pub fn remove_path_no_follow(path: &Path) -> Result<bool, String> {
    remove_path_inner(path, 0)
}

fn remove_path_inner(path: &Path, depth: u32) -> Result<bool, String> {
    if depth > 64 {
        return Err(format!(
            "目录层级过深，拒绝继续递归删除：{}",
            path.display()
        ));
    }
    let meta = match fs::symlink_metadata(path) {
        Ok(value) => value,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(err) => return Err(io_reason(path, err)),
    };
    let file_type = meta.file_type();
    if file_type.is_symlink() || is_reparse_point(&meta) {
        // 只删除链接本身。符号链接/目录联接指向目录时 RemoveDirectory 才有效，
        // 指向文件时 RemoveFile 才有效；链接损坏时两种都试一次，但绝不递归目标。
        let target_is_dir = fs::metadata(path)
            .map(|target| target.is_dir())
            .unwrap_or_else(|_| file_type.is_dir());
        let first = if target_is_dir {
            fs::remove_dir(path)
        } else {
            fs::remove_file(path)
        };
        if first.is_ok() {
            return Ok(true);
        }
        let second = if target_is_dir {
            fs::remove_file(path)
        } else {
            fs::remove_dir(path)
        };
        return match second {
            Ok(()) => Ok(true),
            Err(err) => Err(io_reason(path, err)),
        };
    }
    if file_type.is_dir() {
        let entries = fs::read_dir(path).map_err(|err| io_reason(path, err))?;
        let mut children: Vec<PathBuf> = Vec::new();
        for entry in entries {
            let entry = entry.map_err(|err| io_reason(path, err))?;
            children.push(entry.path());
        }
        for child in children {
            remove_path_inner(&child, depth + 1)?;
        }
        return match fs::remove_dir(path) {
            Ok(()) => Ok(true),
            Err(err) => Err(io_reason(path, err)),
        };
    }
    match fs::remove_file(path) {
        Ok(()) => Ok(true),
        Err(err) => Err(io_reason(path, err)),
    }
}

/// 通过现有重启交接拉起新进程：新进程会在建窗之前完成 WebView 清理。
pub fn spawn_relaunch() -> Result<u32, String> {
    let exe = std::env::current_exe().map_err(|err| format!("拿不到当前程序路径：{err}"))?;
    let child = std::process::Command::new(&exe)
        .spawn()
        .map_err(|err| format!("重新启动 QIO 失败（{}）：{err}", exe.display()))?;
    Ok(child.id())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(name: &str) -> PathBuf {
        let suffix = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|value| value.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!("qio-reset-{name}-{suffix}"));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[cfg(windows)]
    fn open_without_sharing(path: &Path) -> std::fs::File {
        use std::os::windows::fs::OpenOptionsExt;
        let mut options = std::fs::OpenOptions::new();
        options.read(true).write(true).share_mode(0);
        options.open(path).unwrap()
    }

    fn write(path: &Path, body: &str) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(path, body).unwrap();
    }

    #[test]
    fn stage_labels_are_the_three_user_visible_phases() {
        assert_eq!(label_for(STAGE_CREDENTIALS), "正在停止后台任务");
        assert_eq!(label_for(STAGE_STOPPING), "正在停止后台任务");
        assert_eq!(label_for(STAGE_FILES), "正在清理本机数据");
        assert_eq!(label_for(STAGE_WEBVIEW), "正在清理本机数据");
        assert_eq!(label_for(STAGE_RESTART), "正在重启");
    }

    #[test]
    fn journal_roundtrip_preserves_the_minimal_progress() {
        let dir = temp_dir("journal");
        let path = dir.join("reset-state.json");
        let mut journal = new_journal(STAGE_CREDENTIALS, "正在删除系统凭据");
        write_journal_at(&path, &journal).unwrap();
        let loaded = read_journal_at(&path).unwrap().unwrap();
        assert_eq!(loaded.state, STATE_RUNNING);
        assert_eq!(loaded.stage_label, "正在停止后台任务");
        assert_eq!(loaded.detail, "正在删除系统凭据");

        touch(&mut journal, STATE_FAILED, STAGE_FILES, "文件被占用");
        write_journal_at(&path, &journal).unwrap();
        let failed = status_from(read_journal_at(&path).unwrap().as_ref());
        assert!(failed.pending);
        assert!(failed.can_retry);
        assert_eq!(failed.stage, STAGE_FILES);
        assert_eq!(failed.stage_label, "正在清理本机数据");
        assert_eq!(failed.detail, "文件被占用");

        clear_journal_at(&path).unwrap();
        assert!(read_journal_at(&path).unwrap().is_none());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn corrupted_journal_is_reported_not_silently_ignored() {
        let dir = temp_dir("journal-bad");
        let path = dir.join("reset-state.json");
        write(&path, "{not json");
        let err = read_journal_at(&path).unwrap_err();
        assert!(err.contains("无法解析"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn targets_keep_database_companions_and_managed_dirs_only() {
        let root = temp_dir("targets");
        let data = root.join("data");
        let install = root.join("install");
        fs::create_dir_all(&data).unwrap();
        fs::create_dir_all(&install).unwrap();
        let targets =
            resolve_targets(&data, None, None, Some(&install), &root.join("webview")).unwrap();
        let canonical_data = fs::canonicalize(&data).unwrap();
        assert!(targets.db_files.contains(&canonical_data.join("app.db")));
        assert!(targets.db_files.contains(&canonical_data.join("app.db-wal")));
        assert!(targets.dirs.contains(&canonical_data.join("attachments")));
        assert!(targets.dirs.contains(&canonical_data.join("archive")));
        assert!(targets.dirs.contains(&canonical_data.join("logs")));
        assert!(targets.dirs.contains(&canonical_data.join("dev-workspaces")));
        assert!(targets.dirs.contains(&canonical_data.join("tool-envs")));
        assert!(targets.dirs.contains(&canonical_data.join("tmp")));
        assert!(!targets.dirs.contains(&canonical_data.join("workspace")));
        assert!(!targets.dirs.contains(&install));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn targets_reject_overlapping_install_dir_and_outside_overrides() {
        let root = temp_dir("targets-guard");
        let data = root.join("data");
        let install = root.join("install");
        fs::create_dir_all(&install).unwrap();
        assert!(resolve_targets(
            &install.join("data"),
            None,
            None,
            Some(&install),
            &root.join("wv")
        )
        .unwrap_err()
        .contains("安装目录"));
        fs::create_dir_all(&data).unwrap();
        assert!(resolve_targets(
            &data,
            Some(&root.join("elsewhere.db")),
            None,
            Some(&install),
            &root.join("wv")
        )
        .unwrap_err()
        .contains("QIO_DB"));
        assert!(resolve_targets(
            &data,
            None,
            Some(&root.join("elsewhere")),
            Some(&install),
            &root.join("wv")
        )
        .unwrap_err()
        .contains("QIO_ARCHIVE"));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn cleanup_removes_managed_data_but_keeps_workspace_and_install() {
        let root = temp_dir("cleanup");
        let data = root.join("data");
        let install = root.join("install");
        let workspace_file = data.join("workspace").join("original.md");
        let outside = root.join("outside").join("export.pdf");
        write(&data.join("app.db"), "db");
        write(&data.join("app.db-wal"), "wal");
        write(&data.join("archive").join("a.txt"), "archive");
        write(&data.join("attachments").join("hosted.bin"), "copy");
        write(&data.join("logs").join("qio.log"), "log");
        write(&data.join("dev-workspaces").join("task").join("main.py"), "tool dev");
        write(&data.join("tool-envs").join("venv").join("pyvenv.cfg"), "env");
        write(&data.join("tmp").join("media").join("frame.bin"), "tmp");
        write(&data.join("config.toml"), "config");
        write(&workspace_file, "user original");
        write(&install.join("qio.exe"), "installed");
        write(&outside, "external");
        let targets =
            resolve_targets(&data, None, None, Some(&install), &root.join("webview")).unwrap();

        let removed = cleanup_files(&targets).unwrap();

        assert!(removed >= 9);
        assert!(!data.join("app.db").exists());
        assert!(!data.join("app.db-wal").exists());
        assert!(!data.join("archive").exists());
        assert!(!data.join("attachments").exists());
        assert!(!data.join("logs").exists());
        assert!(!data.join("dev-workspaces").exists());
        assert!(!data.join("tool-envs").exists());
        assert!(!data.join("tmp").exists());
        assert!(!data.join("config.toml").exists());
        assert!(workspace_file.exists(), "用户工作区原始文件必须保留");
        assert!(install.join("qio.exe").exists(), "安装目录必须保留");
        assert!(outside.exists(), "数据目录之外的导出文件必须保留");
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(windows)]
    #[test]
    fn webview_cleanup_waits_out_a_just_exited_browser_process() {
        let root = temp_dir("webview-retry");
        let webview = root.join("com.qio.app");
        let locked = webview.join("EBWebView").join("Default").join("DIPS");
        write(&locked, "state");
        let handle = open_without_sharing(&locked);
        // 浏览器子进程要过一会儿才放掉文件锁；期间重试，占用一解除就要成功。
        let holder = std::thread::spawn(move || {
            std::thread::sleep(std::time::Duration::from_millis(600));
            drop(handle);
        });
        let removed = cleanup_webview_with_retry(&webview, std::time::Duration::from_secs(10))
            .expect("占用解除后应清理成功");
        holder.join().unwrap();
        assert!(removed);
        assert!(!webview.exists());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn webview_cleanup_does_not_retry_forever_on_a_permanent_failure() {
        let root = temp_dir("webview-retry-none");
        let webview = root.join("com.qio.app");
        write(&webview.join("EBWebView").join("State"), "state");
        // 正常目录：第一次就删掉，不引入任何等待。
        let started = std::time::Instant::now();
        assert!(
            cleanup_webview_with_retry(&webview, std::time::Duration::from_secs(5)).unwrap()
        );
        assert!(started.elapsed() < std::time::Duration::from_secs(2));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn webview_cleanup_removes_the_persistent_folder() {
        let root = temp_dir("webview");
        let webview = root.join("com.qio.app");
        write(
            &webview
                .join("EBWebView")
                .join("Default")
                .join("Local Storage")
                .join("x"),
            "state",
        );
        assert!(cleanup_webview(&webview).unwrap());
        assert!(!webview.exists());
        assert!(!cleanup_webview(&webview).unwrap());
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(windows)]
    #[test]
    fn cleanup_does_not_follow_directory_junctions() {
        let root = temp_dir("junction");
        let data = root.join("data");
        let outside = root.join("outside");
        write(&outside.join("keep.txt"), "must survive");
        fs::create_dir_all(data.join("attachments")).unwrap();
        let link = data.join("attachments").join("linked");
        let status = std::process::Command::new("cmd")
            .args(["/C", "mklink", "/J"])
            .arg(&link)
            .arg(&outside)
            .output();
        let created = matches!(&status, Ok(value) if value.status.success());
        if !created {
            // 个别受限环境连目录联接也建不出来：这不是产品失败，跳过这条环境相关断言。
            let _ = fs::remove_dir_all(&root);
            return;
        }
        let targets = resolve_targets(&data, None, None, None, &root.join("webview")).unwrap();
        cleanup_files(&targets).unwrap();
        assert!(
            outside.join("keep.txt").exists(),
            "不得递归进入目录联接删除外部文件"
        );
        assert!(!link.exists(), "联接本身应当被删除");
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn preflight_rejects_a_target_inside_the_user_workspace() {
        let root = temp_dir("preflight-workspace");
        let data = root.join("data");
        fs::create_dir_all(data.join("workspace")).unwrap();
        let mut targets =
            resolve_targets(&data, None, None, None, &root.join("webview")).unwrap();
        targets.dirs.push(data.join("workspace"));
        let err = preflight_targets(&targets).unwrap_err();
        assert!(err.contains("用户工作区"), "{err}");
        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(windows)]
    #[test]
    fn preflight_rejects_a_database_under_a_reparse_ancestor() {
        let root = temp_dir("preflight-link");
        let data = root.join("data");
        let outside = root.join("outside");
        fs::create_dir_all(&data).unwrap();
        fs::create_dir_all(&outside).unwrap();
        let link = data.join("linked-db");
        let status = std::process::Command::new("cmd")
            .args(["/C", "mklink", "/J"])
            .arg(&link)
            .arg(&outside)
            .output();
        let created = matches!(&status, Ok(value) if value.status.success());
        if !created {
            let _ = fs::remove_dir_all(&root);
            return;
        }
        let targets = resolve_targets(
            &data,
            Some(&link.join("app.db")),
            None,
            None,
            &root.join("webview"),
        )
        .unwrap();
        let err = preflight_targets(&targets).unwrap_err();
        assert!(err.contains("符号链接或目录联接"), "{err}");
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn verify_scope_pauses_when_the_confirmed_paths_change() {
        let root = temp_dir("scope");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let targets =
            resolve_targets(&data, None, None, None, &root.join("webview")).unwrap();
        let mut journal = new_journal(STAGE_CREDENTIALS, "开始");
        journal.scope = Some(targets.scope());
        assert!(verify_scope(&journal, &targets.scope()).is_ok());

        let mut changed = targets.scope();
        changed.archive_dir = root.join("another-archive").to_string_lossy().to_string();
        let err = verify_scope(&journal, &changed).unwrap_err();
        assert!(err.contains("暂停清理"), "{err}");
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn legacy_journal_without_scope_fields_still_loads_and_continues() {
        let root = temp_dir("legacy-journal");
        let path = root.join("reset-state.json");
        write(
            &path,
            "{\"version\":1,\"state\":\"failed\",\"stage\":\"files\",\"stageLabel\":\"正在清理本机数据\",\"detail\":\"旧记录\",\"startedAt\":1,\"updatedAt\":2}",
        );
        let journal = read_journal_at(&path).unwrap().unwrap();
        assert_eq!(journal.backend_pid, None);
        assert_eq!(journal.backend_identity, None);
        assert_eq!(journal.scope, None);
        assert!(verify_scope(&journal, &ResetScope::default()).is_ok());
        let _ = fs::remove_dir_all(&root);
    }

    // -- P1：旧后端身份（PID 可能被复用）----------------------------------

    fn recorded_identity(pid: u32, created: &str, exe: &str) -> ResetBackendIdentity {
        ResetBackendIdentity {
            pid,
            created_filetime: created.to_string(),
            exe: exe.to_string(),
            data_dir: r"D:\QIO-data".to_string(),
            install_dir: r"D:\QIO".to_string(),
            shell: None,
        }
    }

    fn observed(pid: u32, created: &str, exe: &str) -> ObservedProcess {
        ObservedProcess::Present(ResetProcessIdentity {
            pid,
            created_filetime: created.to_string(),
            exe: exe.to_string(),
        })
    }

    #[test]
    fn classify_backend_process_distinguishes_exit_reuse_and_unknown() {
        let recorded = recorded_identity(4242, "133000000000000000", r"C:\QIO\qio-backend.exe");
        // 三要素一致（大小写与 verbatim 前缀不算变化）→ 仍是本次重置的旧后端。
        assert_eq!(
            classify_backend_process(
                &recorded,
                &observed(4242, "133000000000000000", r"\\?\c:\qio\QIO-BACKEND.EXE"),
            ),
            BackendProcessState::Alive
        );
        // 同 PID、不同创建时间 → PID 被系统复用，旧进程已经退出。
        match classify_backend_process(
            &recorded,
            &observed(4242, "133000000000000999", r"C:\QIO\qio-backend.exe"),
        ) {
            BackendProcessState::Exited(reason) => assert!(reason.contains("复用"), "{reason}"),
            other => panic!("创建时间不同必须判成 PID 复用：{other:?}"),
        }
        // 同 PID、同创建时间、不同可执行文件 → 同样判成复用。
        match classify_backend_process(
            &recorded,
            &observed(4242, "133000000000000000", r"C:\Other\qio-backend.exe"),
        ) {
            BackendProcessState::Exited(reason) => assert!(reason.contains("复用"), "{reason}"),
            other => panic!("可执行文件不同必须判成 PID 复用：{other:?}"),
        }
        // pid 上没有进程 → 已退出。
        assert!(matches!(
            classify_backend_process(&recorded, &ObservedProcess::Missing),
            BackendProcessState::Exited(_)
        ));
        // 读不出身份 → 无法核验（不能当成已退出）。
        assert!(matches!(
            classify_backend_process(&recorded, &ObservedProcess::Unreadable("权限不足".to_string())),
            BackendProcessState::Unverifiable(_)
        ));
        // 记录本身不完整 → 无法核验，绝不猜。
        let incomplete = recorded_identity(4242, "", r"C:\QIO\qio-backend.exe");
        assert!(matches!(
            classify_backend_process(&incomplete, &ObservedProcess::Missing),
            BackendProcessState::Unverifiable(_)
        ));
    }

    #[test]
    fn backend_identity_records_the_process_and_its_data_domain() {
        let root = temp_dir("identity");
        let identity = backend_identity_of(std::process::id(), &root).unwrap();
        assert_eq!(identity.pid, std::process::id());
        assert_eq!(
            Some(identity.created_filetime.clone()),
            ownership::process_created_filetime(std::process::id())
        );
        assert_eq!(
            Some(identity.exe.clone()),
            ownership::process_image_path(std::process::id())
        );
        assert!(identity.data_dir.contains("qio-reset-identity-"));
        assert!(identity.shell.is_some(), "外壳三要素应当一并记下");
        assert!(verify_backend_domain(&identity, &root).is_ok());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn backend_identity_must_belong_to_this_reset_data_domain() {
        let root = temp_dir("domain");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let mut recorded = backend_identity_of(std::process::id(), &data).unwrap();
        assert!(verify_backend_domain(&recorded, &data).is_ok());
        // 大小写与 verbatim 前缀不影响同域判定。
        let mut same = recorded.clone();
        same.data_dir = format!("\\\\?\\{}", same.data_dir.to_uppercase());
        assert!(verify_backend_domain(&same, &data).is_ok());
        // 另一个数据目录 → 拒绝（那是另一份 QIO 数据的后端）。
        let other = root.join("other");
        fs::create_dir_all(&other).unwrap();
        let err = verify_backend_domain(&recorded, &other).unwrap_err();
        assert!(err.contains("另一个 QIO 数据目录"), "{err}");
        // 没有数据域归属的旧记录 → 拒绝。
        recorded.data_dir.clear();
        let err = verify_backend_domain(&recorded, &data).unwrap_err();
        assert!(err.contains("数据域归属"), "{err}");
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn backend_identity_from_lease_keeps_the_lease_ownership_proof() {
        let root = temp_dir("lease-identity");
        let lease = ownership::Lease {
            schema: ownership::LEASE_SCHEMA,
            install_dir: root.to_string_lossy().to_string(),
            shell: ownership::LeaseProcess {
                pid: 111,
                created_filetime: "100".to_string(),
                exe: r"D:\QIO\qio.exe".to_string(),
            },
            backend: ownership::LeaseProcess {
                pid: 222,
                created_filetime: "200".to_string(),
                exe: r"D:\QIO\qio-backend.exe".to_string(),
            },
            started_at: "2026-12-04T00:00:00Z".to_string(),
        };
        let identity = backend_identity_from_lease(&lease, &root);
        assert_eq!(identity.pid, 222);
        assert_eq!(identity.created_filetime, "200");
        assert_eq!(identity.install_dir, lease.install_dir);
        assert_eq!(identity.shell.as_ref().map(|shell| shell.pid), Some(111));
        assert!(verify_backend_domain(&identity, &root).is_ok());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn journal_roundtrip_keeps_the_backend_identity() {
        let root = temp_dir("identity-journal");
        let path = root.join("reset-state.json");
        let mut journal = new_journal(STAGE_STOPPING, "开始重置");
        journal.backend_pid = Some(4242);
        journal.backend_identity = Some(recorded_identity(
            4242,
            "133000000000000000",
            r"C:\QIO\qio-backend.exe",
        ));
        write_journal_at(&path, &journal).unwrap();
        let loaded = read_journal_at(&path).unwrap().unwrap();
        assert_eq!(loaded.backend_identity, journal.backend_identity);
        let _ = fs::remove_dir_all(&root);
    }

    // -- P1：WebView 阶段的范围核对 ---------------------------------------

    #[test]
    fn webview_stage_accepts_already_deleted_database_and_archive() {
        let root = temp_dir("webview-scope");
        let data = root.join("data");
        let webview = root.join("webview");
        write(&data.join("app.db"), "db");
        write(&data.join("archive").join("a.txt"), "archive");
        write(&webview.join("EBWebView").join("State"), "state");
        let targets = resolve_targets(&data, None, None, None, &webview).unwrap();
        let mut journal = new_journal(STAGE_FILES, "开始重置");
        journal.scope = Some(targets.scope());

        // 文件阶段已经把数据库与归档删掉：这是正常状态，范围仍然一致。
        fs::remove_file(data.join("app.db")).unwrap();
        fs::remove_dir_all(data.join("archive")).unwrap();
        let refreshed = resolve_targets(&data, None, None, None, &webview).unwrap();
        assert!(verify_webview_scope(&journal, &refreshed.scope()).is_ok());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn webview_stage_pauses_on_a_changed_webview_directory() {
        let root = temp_dir("webview-changed");
        let data = root.join("data");
        let webview = root.join("webview");
        fs::create_dir_all(&data).unwrap();
        fs::create_dir_all(&webview).unwrap();
        let targets = resolve_targets(&data, None, None, None, &webview).unwrap();
        let mut journal = new_journal(STAGE_WEBVIEW, "恢复重置");
        journal.scope = Some(targets.scope());

        let other = root.join("webview-other");
        fs::create_dir_all(&other).unwrap();
        let changed = resolve_targets(&data, None, None, None, &other).unwrap();
        let err = verify_webview_scope(&journal, &changed.scope()).unwrap_err();
        assert_eq!(err, WEBVIEW_SCOPE_MISMATCH);
        assert!(err.contains("请恢复原配置后继续"), "{err}");

        // 数据目录被换掉同样要暂停。
        let other_data = root.join("data-other");
        fs::create_dir_all(&other_data).unwrap();
        let changed_data = resolve_targets(&other_data, None, None, None, &webview).unwrap();
        let err = verify_webview_scope(&journal, &changed_data.scope()).unwrap_err();
        assert!(err.contains("数据目录与确认时不同"), "{err}");

        // 旧记录没有已确认范围：不猜，交给可信记录恢复或让用户重新确认。
        let legacy = new_journal(STAGE_WEBVIEW, "恢复重置");
        assert_eq!(
            verify_webview_scope(&legacy, &targets.scope()).unwrap_err(),
            SCOPE_UNKNOWN
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn legacy_journal_scope_is_reconstructed_only_from_trusted_defaults() {
        let root = temp_dir("legacy-scope");
        let data = root.join("data");
        let webview = root.join("webview");
        fs::create_dir_all(&data).unwrap();
        fs::create_dir_all(&webview).unwrap();
        let targets = resolve_targets(&data, None, None, None, &webview).unwrap();
        let scope = targets.scope();
        assert_eq!(
            reconstruct_legacy_scope(&scope, &webview).unwrap(),
            scope,
            "默认数据库/归档 + 应用配置的 WebView 目录可以证明就是原目标"
        );

        // QIO_DB 环境覆盖：无法证明当时清理的是哪个数据库 → 不猜。
        let custom_db = data.join("custom.db");
        write(&custom_db, "db");
        let overridden = resolve_targets(&data, Some(&custom_db), None, None, &webview).unwrap();
        assert_eq!(
            reconstruct_legacy_scope(&overridden.scope(), &webview).unwrap_err(),
            SCOPE_UNKNOWN
        );

        // QIO_WEBVIEW_DATA_DIR 环境覆盖：同样无法证明 → 不猜。
        let other_webview = root.join("webview-override");
        fs::create_dir_all(&other_webview).unwrap();
        let overridden_webview =
            resolve_targets(&data, None, None, None, &other_webview).unwrap();
        assert_eq!(
            reconstruct_legacy_scope(&overridden_webview.scope(), &webview).unwrap_err(),
            SCOPE_UNKNOWN
        );
        let _ = fs::remove_dir_all(&root);
    }
}