//! QIO desktop shell.
//!
//! Architecture: this Rust process is a thin shell. It launches the Python
//! backend (uvicorn + SSE) as a child process and renders the Vue UI in a
//! WebView. The frontend talks to the backend over localhost HTTP/SSE.
//!
//! - Debug builds: spawn the Python backend directly from the repo layout.
//! - Release builds: spawn the bundled sidecar (qio-backend).
//!
//! 本机 API 的身份与地址（见 backend/src/agent/api/auth.py）：
//! * 端口每次启动随机挑一个空闲端口，前端不再假设 8734（避免端口冲突与误连他人）；
//! * 后端自己生成 256-bit 会话令牌并写到一个用户私有的临时文件（不进命令行、
//!   不进日志），本壳只把文件路径读出来交给自己的 WebView；
//! * 前端通过 `qio_backend_info` 命令拿到 {port, token}，其它进程/网页拿不到。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant, SystemTime};

mod attachment_picker;
mod close_request;
mod backend_lifecycle;
// 桌面全机单实例（R9 #46 Task 1）：Global 命名互斥 + 同会话激活 + 更新重启交接。
// 必须在 main() 最前面、任何共享写操作（job/日志/令牌/窗口/后端）之前取锁。
mod single_instance;
mod model_pack;
mod reset;
mod update_apply;
mod update_fetch;
mod update_manifest;
mod update_patch;
mod updater_net;
// 0.3.2 窗口层是 Windows 专用实现（DWM / Win32 子窗 / WebView2 穿透）；
// Linux CI 只做 \`cargo check\`，必须整体隔离，不能让 Windows API 参与 Linux 编译。
#[cfg(windows)]
mod window_frame;

/// 窗口层 IPC 的跨平台门面：Windows 用真实命令，其它平台给可编译的同名占位
/// （产品只发布 Windows；非 Windows 命令行调用返回明确的“不支持”错误）。
#[cfg(windows)]
use window_frame::commands as window_ipc;
#[cfg(not(windows))]
mod window_ipc {
    #[tauri::command]
    pub fn qio_set_hit_regions(_regions: serde_json::Value) -> Result<serde_json::Value, String> {
        Err("窗口层仅支持 Windows".to_string())
    }
    #[tauri::command]
    pub fn qio_get_window_frame() -> Result<serde_json::Value, String> {
        Err("窗口层仅支持 Windows".to_string())
    }
    #[tauri::command]
    pub fn qio_window_action(_action: String) -> Result<serde_json::Value, String> {
        Err("窗口层仅支持 Windows".to_string())
    }
    #[tauri::command]
    pub fn qio_set_passthrough(_mode: String) -> Result<serde_json::Value, String> {
        Err("窗口层仅支持 Windows".to_string())
    }
}

use backend_lifecycle::{
    capture_tracked_tree_with_root_guard, capture_tracked_tree_with_unverified_root,
    decide_exit, empty_shared_tree, finish_backend_tree_with_shared_tree, force_stop_tracked,
    process_alive, stop_pids, stop_tree_by_pid, stop_verified_tree, tracked_pids,
    wait_tracked_exit, Deadline, QuitReport, SharedTrackedTree, StopFailure, StopReport,
    QUIT_TOTAL_BUDGET, STOP_VERIFY_BUDGET,
};
use close_request::{
    ForceStart, PrepareOutcome, QuitCoordinator, QuitState, QuitStatus,
};
use qio_core::ownership;
use serde::Serialize;
// R9 §11（W5）：托盘图标/菜单 + 把「关闭请求」交给前端处理的事件。
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager, RunEvent};
use tauri_plugin_shell::process::CommandChild;
use tauri_plugin_shell::ShellExt;
use updater_net::{install_direct_fallback_guard, resolve_updater_proxy};

/// 后端连接信息：只在壳与自己的 WebView 之间传递。
#[derive(Serialize)]
struct BackendInfo {
    port: u16,
    token: String,
}

fn pick_free_port() -> u16 {
    // 让操作系统分配一个空闲端口；释放后立刻传给后端，冲突窗口极小。
    TcpListener::bind("127.0.0.1:0")
        .and_then(|listener| listener.local_addr())
        .map(|addr| addr.port())
        .unwrap_or(8734)
}

fn session_token_path() -> PathBuf {
    let mut path = std::env::temp_dir();
    path.push(format!("qio-session-{}.token", std::process::id()));
    path
}

/// 用户数据目录：与后端 Python 的默认值保持一致（`%APPDATA%\\qio`）。
///
/// 壳必须和后端算同一个目录，否则「内置模型复制到哪」和「后端去哪找模型」会对不上。
/// 环境变量 `QIO_DATA_DIR` 仍然优先（与后端一致，便于测试与隔离实例）。
fn data_dir() -> PathBuf {
    if let Ok(explicit) = std::env::var("QIO_DATA_DIR") {
        if !explicit.trim().is_empty() {
            return PathBuf::from(explicit);
        }
    }
    let base = std::env::var("APPDATA").unwrap_or_else(|_| {
        std::env::var("HOME").unwrap_or_else(|_| ".".to_string())
    });
    PathBuf::from(base).join("qio")
}

/// 内置模型的「内容指纹」：清单里每个文件的体积 + sha256。
///
/// 用它判断要不要重新复制：用户目录里的 `.ready` 与当前内置内容一致就直接跳过，
/// 升级换了模型（哈希变了）才重写一次。
fn model_fingerprint(manifest: &serde_json::Value) -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(files) = manifest.get("files").and_then(|v| v.as_array()) {
        for entry in files {
            let name = entry.get("file").and_then(|v| v.as_str()).unwrap_or("");
            let bytes = entry.get("bytes").and_then(|v| v.as_u64()).unwrap_or(0);
            let sha = entry.get("sha256").and_then(|v| v.as_str()).unwrap_or("");
            if !name.is_empty() {
                parts.push(format!("{name}:{bytes}:{sha}"));
            }
        }
    }
    parts.push(format!(
        "default:{}",
        manifest.get("default").and_then(|v| v.as_str()).unwrap_or("")
    ));
    parts.join("|")
}

#[derive(Debug, PartialEq, Eq)]
enum SyncOutcome {
    /// 用户目录里已经是同一份**完整**内容（跳过复制）
    AlreadyPresent,
    /// 复制完成并已原子发布（首次安装或内置模型换版）
    Copied,
}

/// 发布用的临时文件标记。
///
/// 临时文件必须和目标在**同一个目录**：只有同目录 rename 才是原子的
/// （跨目录/跨卷 rename 会退化成"复制 + 删除"，就又出现半成品窗口了）。
const PUBLISH_TEMP_MARK: &str = ".qio-tmp-";
/// 超过这个年龄的临时文件按「上次崩溃留下的」清掉。
///
/// 为什么要有年龄门槛：另一个实例可能**正在**发布，它的临时文件是新的 —— 不能碰。
const STALE_TEMP_AGE: Duration = Duration::from_secs(60 * 60);

/// 一个要同步的文件及其完整性判据。
#[derive(Debug, Clone, PartialEq, Eq)]
struct FileSpec {
    name: String,
    /// 期望字节数：清单里声明的 `bytes`（并已与内置源核对过）。
    bytes: u64,
    /// 期望 sha256：清单里声明的；清单没给就只比体积（见 `verify_file` 注释）。
    sha256: Option<String>,
    /// 必需文件：清单里的模型档 + tokenizer + 清单本身。
    /// 许可证/声明是可选文件：缺了不该让语义检索整个关掉。
    required: bool,
}

/// 每次发布用唯一的临时名（同进程多次发布、两个实例并发发布都不会撞）。
fn next_temp_seq() -> u64 {
    static SEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    SEQ.fetch_add(1, std::sync::atomic::Ordering::SeqCst)
}

fn temp_path_for(target: &Path, name: &str) -> PathBuf {
    target.join(format!(
        "{name}{PUBLISH_TEMP_MARK}{}-{}",
        std::process::id(),
        next_temp_seq()
    ))
}

/// 文件的 sha256（十六进制小写）。
fn sha256_file(path: &Path) -> Result<String, String> {
    use sha2::{Digest, Sha256};
    let mut file =
        std::fs::File::open(path).map_err(|e| format!("打开 {} 失败：{e}", path.display()))?;
    let mut hasher = Sha256::new();
    std::io::copy(&mut file, &mut hasher)
        .map_err(|e| format!("读 {} 失败：{e}", path.display()))?;
    Ok(format!("{:x}", hasher.finalize()))
}

fn short_hash(hash: &str) -> String {
    hash.chars().take(12).collect()
}

/// 完整性判据（写清在这里，便于复核）：
///
/// 1. **体积必须完全相等**（清单声明 `bytes` 的按清单，其余按内置源文件的体积）；
/// 2. 清单声明了 `sha256` 的，**必须逐字节哈希一致**；
/// 3. 清单没给哈希的（tokenizer / 清单 / 许可证），退化为体积判据 ——
///    这些文件要么来自我们自己的安装包，要么被第 1 条挡住；90MB 的模型档有清单哈希，
///    不会漏掉。
///
/// 为什么快路径也做体积校验：旧实现只查 `exists()`，于是「半成品 + `.ready` 匹配」
/// 会被永久当成就绪（多实例共享数据目录时真的会发生）。
fn verify_file(path: &Path, spec: &FileSpec, label: &str) -> Result<(), String> {
    let meta = std::fs::metadata(path)
        .map_err(|e| format!("{label} {} 读不到：{e}", path.display()))?;
    if meta.len() != spec.bytes {
        return Err(format!(
            "{label} {} 体积不对：期望 {} 字节 / 实际 {} 字节",
            path.display(),
            spec.bytes,
            meta.len()
        ));
    }
    if let Some(expected) = &spec.sha256 {
        let actual = sha256_file(path)?;
        if !actual.eq_ignore_ascii_case(expected) {
            return Err(format!(
                "{label} {} 内容与清单哈希不符：期望 {}… / 实际 {}…",
                path.display(),
                short_hash(expected),
                short_hash(&actual)
            ));
        }
    }
    Ok(())
}

/// 清单 + tokenizer + 清单文件 + （存在就带上的）许可证/声明 → 逐项判据。
fn model_file_specs(bundled: &Path, manifest: &serde_json::Value) -> Result<Vec<FileSpec>, String> {
    let mut specs: Vec<FileSpec> = Vec::new();
    if let Some(files) = manifest.get("files").and_then(|v| v.as_array()) {
        for entry in files {
            let name = entry.get("file").and_then(|v| v.as_str()).unwrap_or("");
            if name.is_empty() {
                continue;
            }
            push_spec(
                &mut specs,
                bundled,
                name,
                entry.get("bytes").and_then(|v| v.as_u64()),
                entry
                    .get("sha256")
                    .and_then(|v| v.as_str())
                    .map(|value| value.trim().to_ascii_lowercase()),
                true,
            )?;
        }
    }
    for name in ["tokenizer.json", "model_manifest.json"] {
        if !specs.iter().any(|spec| spec.name == name) {
            push_spec(&mut specs, bundled, name, None, None, true)?;
        }
    }
    for name in optional_files() {
        if bundled.join(name).exists() {
            push_spec(&mut specs, bundled, name, None, None, false)?;
        }
    }
    if specs.is_empty() {
        return Err("清单里没有可同步的文件".to_string());
    }
    Ok(specs)
}

fn push_spec(
    specs: &mut Vec<FileSpec>,
    bundled: &Path,
    name: &str,
    declared_bytes: Option<u64>,
    sha256: Option<String>,
    required: bool,
) -> Result<(), String> {
    let source = bundled.join(name);
    let meta = std::fs::metadata(&source)
        .map_err(|e| format!("内置资源里缺少 {name}（{}）：{e}", source.display()))?;
    if let Some(declared) = declared_bytes {
        if declared != meta.len() {
            return Err(format!(
                "内置资源 {name} 的体积与清单不符：清单 {declared} 字节 / 实际 {} 字节",
                meta.len()
            ));
        }
    }
    specs.push(FileSpec {
        name: name.to_string(),
        bytes: declared_bytes.unwrap_or(meta.len()),
        sha256,
        required,
    });
    Ok(())
}

/// 清掉上次崩溃留下的发布临时文件；**只动明显过期的**，绝不碰正在发布的另一实例。
fn cleanup_stale_temps(target: &Path) -> Vec<PathBuf> {
    let mut removed: Vec<PathBuf> = Vec::new();
    let Ok(entries) = std::fs::read_dir(target) else {
        return removed;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.contains(PUBLISH_TEMP_MARK) {
            continue;
        }
        let Ok(metadata) = entry.metadata() else { continue };
        let Ok(modified) = metadata.modified() else { continue };
        let Ok(age) = std::time::SystemTime::now().duration_since(modified) else {
            continue;
        };
        if age < STALE_TEMP_AGE {
            continue;
        }
        let path = entry.path();
        if std::fs::remove_file(&path).is_ok() {
            removed.push(path);
        }
    }
    removed
}

/// 发布单个文件：写临时文件 → **校验临时文件** → 同目录 rename（原子替换目标）。
///
/// 任何一步失败都删掉临时文件并返回 Err：目标文件保持原样（要么旧的完整版，要么不存在），
/// 绝不会让读者看到一个写了一半的文件。
fn publish_file(source: &Path, target: &Path, spec: &FileSpec, temp: &Path) -> Result<(), String> {
    let _ = std::fs::remove_file(temp);
    std::fs::copy(source, temp).map_err(|e| format!("复制 {} 失败：{e}", spec.name))?;
    if let Err(err) = verify_file(temp, spec, "临时文件") {
        let _ = std::fs::remove_file(temp);
        return Err(format!("{}：已删除临时文件，不发布", err));
    }
    if let Err(err) = std::fs::rename(temp, target) {
        let _ = std::fs::remove_file(temp);
        return Err(format!("发布 {} 失败：{err}", target.display()));
    }
    Ok(())
}

/// 把内置模型同步到用户数据目录：幂等、可重复调用、**原子发布**。
///
/// 为什么要原子发布（多实例共享同一个数据目录）：旧实现直接 `fs::copy` 到目标文件、
/// 直接写 `.ready`，跳过条件只看 `exists()` —— 两个实例同时首启时，先写完的一方留下
/// `.ready`，另一方还在写；此后每次启动都会「指纹匹配 + 文件存在」而跳过复制，
/// 半成品被永久当成就绪（表现为语义检索静默失效）。
///
/// 现在的顺序：
/// 1. 快路径：`.ready` 指纹一致 **且逐个必需文件完整性校验通过** → `AlreadyPresent`；
/// 2. 否则：撤掉 `.ready`（内容没发布完之前不该有任何"就绪"标记）→ 清理过期临时文件；
/// 3. 逐文件「复制到临时文件 → 校验 → 同目录 rename 原子替换」；
/// 4. 全部成功之后才把 `.ready`（临时文件 + rename）发布出去。
///
/// 并发：两个实例写的是**同一份内置内容**，各自用唯一临时名 + 原子 rename，互相踩不到；
/// 版本不同的两个实例混写时，下一次启动的「指纹 + 体积/哈希校验」会判定不完整并重做
/// （`.ready` 不再被当成唯一事实）。
fn sync_model_dir(bundled: &Path, target: &Path) -> Result<SyncOutcome, String> {
    let manifest_path = bundled.join("model_manifest.json");
    let raw = std::fs::read_to_string(&manifest_path)
        .map_err(|e| format!("读不到清单 {}：{e}", manifest_path.display()))?;
    let manifest: serde_json::Value =
        serde_json::from_str(&raw).map_err(|e| format!("清单不是合法 JSON：{e}"))?;
    let fingerprint = model_fingerprint(&manifest);
    if fingerprint.is_empty() {
        return Err("清单里没有可用的文件条目".to_string());
    }
    let specs = model_file_specs(bundled, &manifest)?;

    let ready_path = target.join(".ready");
    let ready_matches = std::fs::read_to_string(&ready_path)
        .map(|content| content.trim() == fingerprint)
        .unwrap_or(false);
    if ready_matches {
        let mut incomplete: Vec<String> = Vec::new();
        for spec in specs.iter().filter(|spec| spec.required) {
            if let Err(err) = verify_file(&target.join(&spec.name), spec, "已发布文件") {
                incomplete.push(err);
            }
        }
        if incomplete.is_empty() {
            return Ok(SyncOutcome::AlreadyPresent);
        }
        log::warn!(
            "[qio] 内置模型标记存在但内容不完整，重新发布：{}",
            incomplete.join("；")
        );
    }

    std::fs::create_dir_all(target)
        .map_err(|e| format!("建目录 {} 失败：{e}", target.display()))?;
    // 先撤掉 .ready：发布完成之前不该有"就绪"标记（中断也不会留下假 ready）
    let _ = std::fs::remove_file(&ready_path);
    let removed = cleanup_stale_temps(target);
    if !removed.is_empty() {
        log::info!("[qio] 清掉 {} 个上次残留的发布临时文件", removed.len());
    }

    for spec in &specs {
        let source = bundled.join(&spec.name);
        let final_path = target.join(&spec.name);
        let temp = temp_path_for(target, &spec.name);
        // 先验内置源：坏源不该被复制进去（也避免白复制 90MB）
        if let Err(err) = verify_file(&source, spec, "内置资源") {
            let _ = std::fs::remove_file(&temp);
            if !spec.required {
                log::warn!("[qio] 可选文件 {err}：跳过它，不影响语义检索");
                continue;
            }
            return Err(format!("内置资源不完整，已中止发布：{err}"));
        }
        if let Err(err) = publish_file(&source, &final_path, spec, &temp) {
            if !spec.required {
                log::warn!("[qio] 可选文件 {err}：跳过它，不影响语义检索");
                continue;
            }
            return Err(err);
        }
    }

    // 全部发布成功之后才写标记（临时文件 + rename，和模型档同一套原子语义）
    let ready_tmp = temp_path_for(target, ".ready");
    std::fs::write(&ready_tmp, &fingerprint).map_err(|e| format!("写标记临时文件失败：{e}"))?;
    if let Err(err) = std::fs::rename(&ready_tmp, &ready_path) {
        let _ = std::fs::remove_file(&ready_tmp);
        return Err(format!("发布标记文件失败：{err}"));
    }
    Ok(SyncOutcome::Copied)
}

/// 可选文件：许可证与声明。有就一起带上；万一打包时漏了，
/// 也不该因此把「语义检索」整个关掉（那是分发包的义务，不是运行前提）。
fn optional_files() -> [&'static str; 2] {
    ["LICENSE-BAAI-bge-small-zh-v1.5.txt", "NOTICE.txt"]
}

/// 打包后的模型准备：把内置模型复制到用户数据目录，返回要交给后端的 `models` 目录。
///
/// 失败时返回 None（**不阻塞启动**）：后端会退回关键词检索，日志里能看到原因。
fn prepare_models(app: &tauri::AppHandle) -> Option<PathBuf> {
    let bundled_root = match app.path().resource_dir() {
        Ok(dir) => dir.join("models"),
        Err(err) => {
            eprintln!("[qio] 找不到资源目录，内置模型不可用：{err}");
            return None;
        }
    };
    let bundled = bundled_root.join("bge-small-zh-v1.5");
    if !bundled.join("model_manifest.json").exists() {
        // 2026-12-01 起安装包不再内置模型，改为「独立模型包」形态（见 docs 设计 §1.2）。
        // 这里不阻塞启动：数据目录里已就绪就直接用；缺的话在后台下载，
        // 装好后发事件给界面，由前端调后端 `/api/local-model/reload` 热接
        // （2026-12-08 起不需要重启应用），本轮仍可能先走关键词检索。
        eprintln!(
            "[qio] 安装包里没有内置模型（{}）：改为检查模型包",
            bundled.display()
        );
        return ensure_model_pack_at_startup(app);
    }
    let models_dir = data_dir().join("models");
    let target = models_dir.join("bge-small-zh-v1.5");
    match sync_model_dir(&bundled, &target) {
        Ok(SyncOutcome::AlreadyPresent) => {
            eprintln!("[qio] 内置模型已就位：{}", target.display());
        }
        Ok(SyncOutcome::Copied) => {
            eprintln!("[qio] 内置模型已复制到：{}", target.display());
        }
        Err(err) => {
            eprintln!("[qio] 内置模型准备失败（语义检索退回关键词检索）：{err}");
            return None;
        }
    }
    Some(models_dir)
}

/// 模型包形态的模型准备（M2）：就绪就直接用，未就绪就后台装，**绝不阻塞启动**。
///
/// 为什么不让后端等下载：模型包 55MB，弱网要几分钟；应用必须先可用
/// （关键词检索仍然能工作），语义检索等模型就位后重启生效。
fn ensure_model_pack_at_startup(app: &tauri::AppHandle) -> Option<PathBuf> {
    let models_dir = data_dir().join("models");
    let Some(json) = read_bundled_model_manifest(app) else {
        log::warn!("[qio] 没有 models.json：本次构建未附带模型包，语义检索退回关键词检索");
        return None;
    };
    let manifest = match model_pack::parse_manifest(&json) {
        Ok(manifest) => manifest,
        Err(err) => {
            log::warn!("[qio] models.json 不合法，语义检索退回关键词检索：{err}");
            return None;
        }
    };
    if model_pack::is_ready(&data_dir(), &manifest) {
        log::info!("[qio] 模型包已就绪：{} {}", manifest.name, manifest.variant);
        return Some(models_dir);
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        let data = data_dir();
        let install_dir = std::env::current_exe()
            .ok()
            .and_then(|exe| exe.parent().map(|dir| dir.to_path_buf()));
        // 启动期下载也要发进度：首启向导要展示「常驻进度」，而它订阅的正是这条事件。
        let progress_emitter = handle.clone();
        let mut last = Instant::now() - Duration::from_secs(1);
        let mut on_progress = |done: u64, total: u64| {
            if done == total || last.elapsed() >= Duration::from_millis(200) {
                last = Instant::now();
                let _ = progress_emitter.emit(
                    "qio://model-pack-progress",
                    serde_json::json!({ "downloaded": done, "total": total }),
                );
            }
        };
        match model_pack::ensure_model_pack_with_progress(
            &data,
            install_dir.as_deref(),
            &manifest,
            &mut on_progress,
        ) {
            Ok(outcome) => {
                log::info!(
                    "[qio] 模型包安装完成：{}（{} 字节，来源 {}）；界面收到事件后会热接后端",
                    outcome.reason,
                    outcome.bytes_used,
                    outcome.source
                );
                let _ = handle.emit("qio://model-pack-ready", &outcome);
            }
            Err(err) => log::warn!("[qio] 模型包安装失败（语义检索退回关键词检索）：{err}"),
        }
    });
    Some(models_dir)
}

/// 安装包自带的 Python 运行时目录（资源目录下的 `python-runtime`）。
///
/// 为什么需要它：冻结后的后端 `sys.executable` 是 qio-backend.exe，**不能**当解释器用；
/// 而"用户自己装一个 Python 3.11"是产品级缺陷（绝大多数 Windows 机器上没有）。
/// 所以安装包里带一份运行时，外壳把**目录**交给后端（`QIO_BUNDLED_PYTHON_DIR`），
/// 由 backend/src/agent/tools/tool_envs.py 解析成解释器并校验版本与后端一致。
///
/// 开发态（debug 构建）通常没有这份资源：这时返回 None，后端行为与以前完全一样
/// （用后端自己的解释器）。**不猜路径**：目录里没有 python.exe 就当作没有，
/// 免得给后端一个"看起来存在、其实不可用"的目录。
fn bundled_python_dir(app: &tauri::AppHandle) -> Option<PathBuf> {
    let dir = match app.path().resource_dir() {
        Ok(root) => root.join("python-runtime"),
        Err(err) => {
            log::warn!("[qio] 找不到资源目录，自带 Python 运行时不可用：{err}");
            return None;
        }
    };
    let exe = dir.join(if cfg!(windows) { "python.exe" } else { "python3" });
    if !exe.is_file() {
        log::info!(
            "[qio] 安装包里没有自带 Python 运行时（{}）：依赖型工具会退回本机解释器或给出可行动的失败",
            dir.display()
        );
        return None;
    }
    log::info!("[qio] 自带 Python 运行时：{}", exe.display());
    Some(dir)
}

/// 等后端把令牌写出来（后端启动要几秒）。只在后台线程里阻塞。
///
/// 代理探测（按优先级 + 总预算）、系统代理读取与可达性验证都搬到了
/// `updater_net`：那里的实现带单测，也保证不改进程级代理环境变量。

fn read_token_file(path: &PathBuf, timeout: Duration) -> Option<String> {
    let deadline = Instant::now() + timeout;
    loop {
        if let Ok(raw) = std::fs::read_to_string(path) {
            let token = raw.trim().to_string();
            if !token.is_empty() {
                return Some(token);
            }
        }
        if Instant::now() >= deadline {
            return None;
        }
        std::thread::sleep(Duration::from_millis(120));
    }
}

/// 前端启动时调用：拿到本实例的后端端口与一次性会话令牌。
///
/// 异步命令 + `spawn_blocking`：等后端写令牌最多 30 秒，绝不能占住窗口主线程。
#[tauri::command]
async fn qio_backend_info(
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> Result<BackendInfo, String> {
    let port = state.port;
    let path = state.token_path.clone();
    let token = tauri::async_runtime::spawn_blocking(move || {
        read_token_file(&path, Duration::from_secs(30))
    })
    .await
    .map_err(|err| format!("token read task failed: {err}"))?
    .ok_or_else(|| "backend did not publish a session token".to_string())?;
    Ok(BackendInfo { port, token })
}

/// 更新前调用：把本实例后端进程**整棵树**结束掉，并返回**真实结果**。
///
/// 为什么必须有这一步（2026-09-22 实测）：后端是 PyInstaller 单文件程序，它自己会再起一个
/// 子进程跑真正的服务。只杀父进程会留下子进程继续占着 `qio-backend.exe`，
/// 于是 NSIS 安装器报 `Can't write: ...\qio-backend.exe` 并中止安装 —— 用户看到的就是
/// 「安装失败」，实际是文件被残留进程锁住。所以按 **pid** 结束整棵树（`/T`），绝不按映像名。
///
/// **只报真实结果**：超时、权限错误、退出验证失败都返回 Err（前端据此放弃安装），
/// 不吞任何异常假装兼容旧命令。异步 + `spawn_blocking`：taskkill 与退出验证要等几秒，
/// 占住窗口主线程就是卡顿本身。
#[tauri::command]
async fn qio_prepare_for_update(
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> Result<StopReport, String> {
    let runtime = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || runtime.prepare_for_update())
        .await
        .map_err(|err| format!("结束后端任务失败：{err}"))?
}

/// 停止后端之后安装失败（或结束后端失败）时调用：恢复本实例后端与前端连接。
///
/// 幂等：后端**真的**还在跑就什么都不做（不重复启动）；已经停了就重新拉起（同一端口、
/// 同一令牌文件，重写归属记录并重新纳入 job），并等它把新令牌写出来。
/// 前端拿到 `restored=true` 之后重置连接缓存即可继续用 —— 不允许只显示「更新失败」
/// 却把聊天留在不可用状态。
#[tauri::command]
async fn qio_restore_backend(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> Result<RestoreResult, String> {
    let runtime = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || runtime.restore_backend(&app))
        .await
        .map_err(|err| format!("恢复后端任务失败：{err}"))?
}

/// 前端每次检查更新之前调用：按当前网络环境重新判断该不该走代理。
///
/// 为什么由前端触发而不是只在启动时判断一次：VPN 是随时开关的。启动时缓存住判断结果，
/// 用户在会话期间开了 VPN（或关掉）就失效了。每次检查前重算一遍，用户就不用重启 QIO。
///
/// 返回**这次操作**要用的代理（null = 明确直连）：前端把它显式交给 updater 插件，
/// 检查 / 下载 / 安装共用同一个 `Update` 上下文（配置变化不会追溯改已开始的操作）。
/// 这里**不改任何进程级环境变量**。
#[tauri::command]
async fn qio_refresh_updater_proxy() -> Result<Option<String>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let file = std::fs::read_to_string(data_dir().join("updater-proxy.txt")).ok();
        let started = Instant::now();
        let plan = resolve_updater_proxy(file);
        let summary = format!("{}（{}）", plan.source.label(), plan.detail);
        let proxy = plan.proxy.clone();
        log::info!(
            "[qio] 更新代理探测完成：{summary}，耗时 {}ms",
            started.elapsed().as_millis()
        );
        proxy
    })
    .await
    .map_err(|err| format!("代理探测任务失败：{err}"))
}

/// 模型包就绪状态（M2-1）：只读清单 + 本地 @BT@.ready@BT@，不联网、不改任何文件。
///
/// 清单由构建期打进资源（@BT@bundle.resources@BT@ 的 @BT@models.json@BT@）。这一条命令只回答
/// 「用户数据目录里那一份是不是当前版本」，下载/解包在下一步接；
/// 任何异常都只体现在返回值里，绝不 panic、不阻塞启动。
/// 读安装包里随附的模型包清单（缺失只记一条 warn，返回 None）。
fn read_bundled_model_manifest(app: &tauri::AppHandle) -> Option<String> {
    let path = app
        .path()
        .resolve("models.json", tauri::path::BaseDirectory::Resource)
        .ok()?;
    match std::fs::read_to_string(&path) {
        Ok(text) => Some(text),
        Err(err) => {
            log::warn!("[qio] 读模型包清单失败（{}）：{err}", path.display());
            None
        }
    }
}

#[tauri::command]
fn qio_model_pack_status(app: tauri::AppHandle) -> model_pack::ModelPackStatus {
    let manifest = read_bundled_model_manifest(&app);
    let status = model_pack::status_with_live(
        &data_dir(),
        manifest.as_deref(),
        model_pack::install_in_progress(),
    );
    log::info!("[qio] 模型包状态：{}（{}）", status.state, status.detail);
    status
}

/// 确保模型包就位（M2-2）：已就绪直接返回；安装目录里有旧模型就先迁移；否则下载。
///
/// 下载/解包/发布全在阻塞线程里做（几十分钟级的 I/O 不能占事件循环），
/// 失败只返回错误字符串 —— 调用方决定是否提示，绝不影响应用启动。
#[tauri::command]
async fn qio_model_pack_install(
    app: tauri::AppHandle,
) -> Result<model_pack::ModelPackOutcome, String> {
    let Some(json) = read_bundled_model_manifest(&app) else {
        return Err("安装包里没有 models.json：本次构建未附带模型包清单".to_string());
    };
    let manifest = model_pack::parse_manifest(&json)?;
    let data = data_dir();
    let install_dir = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(|dir| dir.to_path_buf()));
    let emitter = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        // 进度事件：200ms 节流，免得 256KB 一块就往 IPC 里塞一次。
        let mut last = Instant::now() - Duration::from_secs(1);
        let mut on_progress = |done: u64, total: u64| {
            if done == total || last.elapsed() >= Duration::from_millis(200) {
                last = Instant::now();
                let _ = emitter.emit(
                    "qio://model-pack-progress",
                    serde_json::json!({ "downloaded": done, "total": total }),
                );
            }
        };
        let result = model_pack::ensure_model_pack_with_progress(
            &data,
            install_dir.as_deref(),
            &manifest,
            &mut on_progress,
        );
        match &result {
            Ok(outcome) => log::info!(
                "[qio] 模型包安装完成：{}（{} 字节，来源 {}）",
                outcome.reason,
                outcome.bytes_used,
                outcome.source
            ),
            Err(err) => log::warn!("[qio] 模型包安装失败：{err}"),
        }
        result
    })
    .await
    .map_err(|err| format!("模型包安装任务失败：{err}"))?
}

/// 增量更新的清单地址（发布脚本会上传到同一个桶的 updates/ 下）。
const UPDATE_MANIFEST_URL: &str =
    "https://qio-dl.oss-cn-beijing.aliyuncs.com/updates/qio-update.json";

/// 取壳配置里内嵌的 updater 公钥（与 latest.json 验签同一把）。
fn updater_public_key(app: &tauri::AppHandle) -> Option<String> {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|value| value.get("pubkey"))
        .and_then(|value| value.as_str())
        .map(|value| value.to_string())
}

/// 准备增量更新：取清单 → 验签 → 差分 → 下载到 staging。**不修改任何已安装文件**。
///
/// 失败一律返回错误，由前端决定是否回退到「整包 NSIS」那条路。
#[tauri::command]
async fn qio_update_prepare(
    app: tauri::AppHandle,
    expected_version: Option<String>,
) -> Result<update_apply::PreparedUpdate, String> {
    let pubkey = updater_public_key(&app).ok_or("壳配置里没有 updater 公钥")?;
    // 「界面上显示、用户确认过的版本」由前端传入；本机已装版本由壳自己给。
    // 两个都对不上就不做增量，交给整包路径（整包那边还有一次同样的核对）。
    let current_version = app.package_info().version.to_string();
    let data = data_dir();
    let install_dir = std::env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(|dir| dir.to_path_buf()))
        .ok_or("拿不到安装目录")?;
    let emitter = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let mut last = Instant::now() - Duration::from_secs(1);
        let mut on_progress = |done: u64, total: u64| {
            if done == total || last.elapsed() >= Duration::from_millis(200) {
                last = Instant::now();
                let _ = emitter.emit(
                    "qio://update-progress",
                    serde_json::json!({ "downloaded": done, "total": total }),
                );
            }
        };
        let result = update_apply::prepare(
            &data,
            &install_dir,
            UPDATE_MANIFEST_URL,
            &pubkey,
            expected_version.as_deref(),
            &current_version,
            &mut on_progress,
        );
        match &result {
            Ok(prepared) => log::info!(
                "[qio] 增量更新准备完成：{}（{} 个文件，{} 字节）",
                prepared.version,
                prepared.files,
                prepared.bytes
            ),
            Err(err) => log::warn!("[qio] 增量更新准备失败（可回退整包）：{err}"),
        }
        result
    })
    .await
    .map_err(|err| format!("增量更新准备任务失败：{err}"))?
}

/// 应用已准备好的增量更新：写 job、拉起 helper。
///
/// **调用方随后必须走正常的退出流程**（request_close(quit)）—— helper 在等本进程退出，
/// 后端也会在那条路径里被有界收尾。这里不自己 exit，避免绕过收尾逻辑。
#[tauri::command]
async fn qio_update_apply(
    app: tauri::AppHandle,
    version: String,
) -> Result<update_apply::AppliedUpdate, String> {
    let pubkey = updater_public_key(&app).ok_or("壳配置里没有 updater 公钥")?;
    let data = data_dir();
    let exe = std::env::current_exe().map_err(|e| format!("拿不到当前程序路径：{e}"))?;
    let install_dir = exe
        .parent()
        .map(|dir| dir.to_path_buf())
        .ok_or("拿不到安装目录")?;
    let relaunch = exe.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let result = update_apply::apply(&data, &install_dir, &version, &pubkey, &relaunch);
        match &result {
            Ok(applied) => log::info!(
                "[qio] 已拉起更新助手：{}（{}）",
                applied.helper,
                applied.job_path
            ),
            Err(err) => log::warn!("[qio] 拉起更新助手失败：{err}"),
        }
        result
    })
    .await
    .map_err(|err| format!("增量更新任务失败：{err}"))?
}

/// 更新重启交接：前端在调用 plugin-process 的 relaunch() **之前**调用（见 services/updater.ts）。
///
/// 为什么要先握手：安装器重启应用时旧进程可能还没退完 —— 新进程会看到单实例锁仍被占。
/// 置位同会话的交接事件后，新进程才知道「这是更新重启」从而等待旧进程退出释放锁，
/// 而不是把自己当成重复启动（弹提示后退出，用户看到的是「更新完应用没重启」）。
///
/// 返回 false = 交接事件不可用（前端仍继续重启，新实例退回重复启动兜底，不卡住更新）。
#[tauri::command]
fn qio_arm_relaunch() -> bool {
    let armed = single_instance::arm_relaunch_handoff();
    log::info!("[qio] 更新重启：交接事件置位={armed}");
    armed
}

/// 「重置 QIO」状态：未完成的重置优先于主页显示（前端启动前查询）。
#[tauri::command]
fn qio_reset_status(state: tauri::State<'_, Arc<ShellRuntime>>) -> reset::ResetStatus {
    state.reset_status()
}

/// 「重置 QIO」唯一入口：幂等，只有失败/被拒绝时返回；成功会重启应用。
#[tauri::command]
async fn qio_reset_start(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> Result<ResetStartResult, String> {
    let runtime = Arc::clone(state.inner());
    tauri::async_runtime::spawn_blocking(move || runtime.run_reset(&app))
        .await
        .map_err(|err| format!("重置任务失败：{err}"))?
}

// kill_tree_by_pid 已挪到 qio_core::ownership（卸载帮助程序也要用同一份实现）：
// 只按 pid 杀我们自己拉起的这棵树（taskkill /PID <pid> /T /F），绝不按进程名批量杀 ——
// 开发实例、测试实例、其它安装实例都不能被误伤。

/// Windows Job Object：把后端放进「job 关闭即终止」的 job。
///
/// 这是孤儿进程问题的根治手段（2026-09-22 实测：壳退出只杀父进程，PyInstaller 的子进程
/// 会留下来锁住 `qio-backend.exe`，安装器因此报 `Can't write` 并中止）。
/// Job 句柄由壳持有：壳正常退出、被强杀、被安装器结束 —— 只要句柄随进程消失，
/// 系统就会连带终止 job 里的所有进程，包括那个子进程。
#[cfg(windows)]
mod backend_job {
    use std::ffi::c_void;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::{OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE};

    /// 持有 job 句柄（进程活着句柄就活着；句柄关闭 = 系统杀掉 job 内所有进程）
    pub struct BackendJob(HANDLE);

    // 句柄只在主线程创建、进程生命周期内一直存在
    unsafe impl Send for BackendJob {}
    unsafe impl Sync for BackendJob {}

    pub fn create() -> Option<BackendJob> {
        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if job.is_null() {
                log::warn!("[qio] 建 Job Object 失败，退回 taskkill 兜底");
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            if SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const c_void,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            ) == 0
            {
                log::warn!("[qio] 设置 Job Object 失败，退回 taskkill 兜底");
                CloseHandle(job);
                return None;
            }
            Some(BackendJob(job))
        }
    }

    impl BackendJob {
        /// 把某个 pid 放进 job。失败不是致命的：退出时仍有 taskkill 兜底。
        pub fn assign(&self, pid: u32) -> bool {
            unsafe {
                let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid);
                if process.is_null() {
                    log::warn!("[qio] OpenProcess({pid}) 失败，job 未生效");
                    return false;
                }
                let ok = AssignProcessToJobObject(self.0, process) != 0;
                CloseHandle(process);
                if !ok {
                    log::warn!("[qio] 把 pid {pid} 放进 job 失败（可能已在别的 job 里）");
                }
                ok
            }
        }

        /// 立刻结束 job 里的所有进程（不是关句柄那种"随壳退出"的被动收）。
        ///
        /// fail-closed 用：归属记录写不下来时，绝不允许留下「后台还在跑、但卸载器
        /// 无法确认归属」的状态 —— 那条路的终点是安装目录删不干净。
        pub fn terminate(&self) -> bool {
            unsafe { TerminateJobObject(self.0, 1) != 0 }
        }
    }

    #[cfg(test)]
    mod tests {
        //! Job Object 语义的回归测试（真进程，不是 mock）。
        //!
        //! 守的是两件事：
        //! 1. 「指派之后创建的后代自动进 job」—— onefile 的 child 靠的就是这条；
        //! 2. 「先有后代再指派，后代收不到」—— 这条反证把 main.rs 里 assign 的**时序**
        //!    钉死：谁把 assign 挪到 child 创建之后，测试就会红。

        use super::*;
        use std::process::{Command, Stdio};
        use std::time::{Duration, Instant};
        use windows_sys::Win32::Foundation::{CloseHandle, STILL_ACTIVE};
        use windows_sys::Win32::System::JobObjects::{
            JobObjectBasicProcessIdList, QueryInformationJobObject,
        };
        use windows_sys::Win32::System::Threading::{
            GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
        };

        const MAX_PIDS: usize = 64;

        #[repr(C)]
        struct PidList {
            assigned: u32,
            count: u32,
            pids: [usize; MAX_PIDS],
        }

        fn job_pids(job: &BackendJob) -> Vec<u32> {
            let mut list = PidList { assigned: 0, count: 0, pids: [0; MAX_PIDS] };
            let ok = unsafe {
                QueryInformationJobObject(
                    job.0,
                    JobObjectBasicProcessIdList,
                    &mut list as *mut PidList as *mut core::ffi::c_void,
                    std::mem::size_of::<PidList>() as u32,
                    std::ptr::null_mut(),
                )
            };
            assert_ne!(ok, 0, "QueryInformationJobObject 失败");
            list.pids[..list.count as usize].iter().map(|p| *p as u32).collect()
        }

        /// 进程是否还活着。
        ///
        /// 不能只看 OpenProcess 成不成功：测试自己持有 Child 句柄时，进程对象在退出后
        /// 仍然存在，OpenProcess 照样成功 —— 那会把「已经死了」判成「还活着」。
        /// 所以要看退出码是不是 STILL_ACTIVE。
        fn process_alive(pid: u32) -> bool {
            unsafe {
                let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
                if handle.is_null() {
                    return false;
                }
                let mut code: u32 = 0;
                let ok = GetExitCodeProcess(handle, &mut code);
                CloseHandle(handle);
                ok != 0 && code == STILL_ACTIVE as u32
            }
        }

        fn spawn_spawner(seconds: u32) -> std::process::Child {
            // cmd 先等一秒再起 ping：模拟 onefile「launcher 先起、child 后到」
            let script = format!("ping -n 2 127.0.0.1 >nul & ping -n {seconds} 127.0.0.1");
            Command::new("cmd")
                .args(["/c", script.as_str()])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .expect("拉起测试子进程失败")
        }

        #[test]
        fn descendants_created_after_assignment_join_the_job_and_die_with_it() {
            let job = create().expect("CreateJobObjectW 失败");
            let mut spawner = spawn_spawner(30);
            assert!(job.assign(spawner.id()), "assign 失败");

            let deadline = Instant::now() + Duration::from_secs(20);
            let mut pids = job_pids(&job);
            while pids.len() < 2 && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(200));
                pids = job_pids(&job);
            }
            assert!(pids.len() >= 2, "指派之后创建的后代没有进入 job：{pids:?}");
            let grandchild = *pids.iter().find(|pid| **pid != spawner.id()).expect("没有后代");

            // 关掉 job 句柄 = 壳退出（正常退出/被强杀/被安装器结束都一样）
            unsafe { CloseHandle(job.0) };
            let deadline = Instant::now() + Duration::from_secs(20);
            while process_alive(grandchild) && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(200));
            }
            assert!(!process_alive(grandchild), "job 关闭后后代还活着（孤儿）");
            let _ = spawner.kill();
            let _ = spawner.wait();
        }

        #[test]
        fn descendants_created_before_assignment_are_not_captured() {
            // 反证：先让后代跑起来，再 assign —— 后代不在 job 里。
            // 这条失败通常意味着「assign 被挪到 child 创建之后」，那正是孤儿问题复发。
            let mut spawner = spawn_spawner(5);
            std::thread::sleep(Duration::from_secs(3));
            let job = create().expect("CreateJobObjectW 失败");
            assert!(job.assign(spawner.id()), "assign 失败");
            let pids = job_pids(&job);
            assert_eq!(pids, vec![spawner.id()], "先存在的后代不应被收容：{pids:?}");
            let _ = spawner.kill();
            let _ = spawner.wait();
        }

        #[test]
        fn assign_reports_failure_for_an_unknown_pid() {
            let job = create().expect("CreateJobObjectW 失败");
            assert!(!job.assign(0xFFFF_FFF0), "不存在的 pid 不该报成功");
        }

        #[test]
        fn kill_tree_by_pid_ends_the_whole_tree() {
            // job 没生效时的兜底路径：只按 pid 杀整棵树（绝不按进程名）
            let mut spawner = spawn_spawner(30);
            let pid = spawner.id();
            std::thread::sleep(Duration::from_secs(2));
            assert!(qio_core::ownership::kill_tree_by_pid(pid), "taskkill /T 应返回成功");
            let deadline = Instant::now() + Duration::from_secs(15);
            while process_alive(pid) && Instant::now() < deadline {
                std::thread::sleep(Duration::from_millis(200));
            }
            assert!(!process_alive(pid), "按 pid 的 taskkill 没有结束这棵树");
            let _ = spawner.wait();
        }
    }
}

#[cfg(not(windows))]
mod backend_job {
    pub struct BackendJob;
    pub fn create() -> Option<BackendJob> {
        None
    }
    impl BackendJob {
        pub fn assign(&self, _pid: u32) -> bool {
            false
        }

        /// 非 Windows 没有 job 语义（`create()` 返回 None，调用方拿不到实例）。
        /// 这里保留同签名只是为了跨平台编译：fail-closed 的收尾在那边走按 pid 结束进程树。
        pub fn terminate(&self) -> bool {
            false
        }
    }
}

// ---------------------------------------------------------------------------
// 生命周期闸门与外壳运行时状态
// ---------------------------------------------------------------------------

/// 后端生命周期阶段。
///
/// 启动、退出与更新之间只允许**合法**转换（见 [`ShellRuntime::transition`]）：
/// 例如外壳已经在退出就不再拉起后端（关窗时后台准备任务不许制造孤儿进程），
/// 正在结束后端时不能再起第二个「结束」或「恢复」。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum BackendPhase {
    /// 启动准备中（后台在跑模型准备，还没拉起后端）
    Preparing,
    Running,
    /// 更新前正在结束后端
    Stopping,
    /// 后端已结束（等安装器接手，或等恢复）
    Stopped,
    /// 正在恢复后端
    Restoring,
    /// 正在执行「重置 QIO」：不再拉起/恢复后端，也不再接受关闭动作
    Resetting,
    /// 外壳正在退出：任何后台任务都不许再拉起后端
    Exiting,
}

impl BackendPhase {
    fn label(self) -> &'static str {
        match self {
            BackendPhase::Preparing => "启动准备中",
            BackendPhase::Running => "运行中",
            BackendPhase::Stopping => "正在结束后端",
            BackendPhase::Stopped => "已结束",
            BackendPhase::Restoring => "正在恢复后端",
            BackendPhase::Resetting => "正在重置",
            BackendPhase::Exiting => "正在退出",
        }
    }
}

/// 拉起后端时的失败分类：调用方按场景决定「退出应用」还是「报告可恢复状态」。
enum LaunchFailure {
    /// 进程根本没起来（sidecar/命令缺失、参数错误……）
    Spawn(String),
    /// 归属记录写不下：进程已经按 fail-closed 收掉了，**绝不能**留下无归属的后台
    Lease { reason: String, pid: u32 },
}

/// 恢复后端的结果（前端据此决定要不要重置连接缓存）。
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct RestoreResult {
    /// 本实例后端当前可用
    restored: bool,
    /// 这次是否真的重新拉起（false = 本来就在跑，没有重复启动）
    started: bool,
    port: u16,
    detail: String,
}

/// 「ask」档下通知前端弹确认框后，等前端 ACK 的兜底窗口。
///
/// 真机安装版实测（2026-10-22，install_e2e）：前端在启动握手失败/WebView 异常时
/// 事件可能送达不了或页面卡死 —— 这时点 X 不能「没有任何反应」。超过这个窗口没有 ACK，
/// 壳自己按「最小化到托盘」兜底（可逆、不退出），并留下日志。
const ASK_FALLBACK_WAIT: Duration = Duration::from_millis(1800);

/// 启动阶段清理 WebView 时给「刚退出的 WebView2 子进程」留的等待窗口。
///
/// 浏览器子进程可能比外壳晚几百毫秒退出；一次瞬时文件占用不该让用户再点一次继续重置。
const WEBVIEW_CLEANUP_RETRY_BUDGET: Duration = Duration::from_secs(10);

/// 「重置 QIO」命令的返回：只有失败/被拒绝时才会返回（成功后应用会重启）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct ResetStartResult {
    started: bool,
    already: bool,
    ok: bool,
    /// 首个不可逆动作前的只读预检失败：没有写重置记录，关闭后可继续使用原数据。
    preflight: bool,
    status: reset::ResetStatus,
    detail: String,
}

/// `request_close` 的返回值：前端据此决定「弹确认框 / 已隐藏 / 已在退出」。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct CloseOutcome {
    /// ask = 需要前端弹确认框；hidden = 已隐藏到托盘；quitting = 已进入真正退出
    action: String,
    hidden: bool,
    quitting: bool,
    detail: String,
}

/// ask 档回执/取消的结果（与前端 ShellCloseResult 同构）。
#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct ShellCloseResult {
    /// false = 这个 request_id 已经不是当前等待中的请求（旧 ID 不能影响新请求）
    accepted: bool,
    /// 当前（被拒绝时）/已处理（被接受时）的请求 ID
    request_id: Option<String>,
    /// waiting-ack / dialog-shown / completed / cancelled / none
    state: String,
}

impl From<close_request::Ack> for ShellCloseResult {
    fn from(ack: close_request::Ack) -> Self {
        Self {
            accepted: ack.accepted,
            request_id: ack.request_id,
            state: ack.state.to_string(),
        }
    }
}

/// 后端 root 的原始句柄/身份：launch 成功后立即捕获并随 child 生命周期维护。
///
/// 为什么不能等到退出时再按 PID 打开：后端可能早已崩溃退出且 PID 被系统复用，届时
/// `ProcessGuard::open(pid)` 会把无关进程当成 root。launch 时打开并一直持有句柄，
/// root 即使提前退出，其 PID 也不会被复用；退出阶段据此建共享树，不按 PID 重新猜测。
#[derive(Clone)]
enum BackendRoot {
    /// launch 时已打开 root 原始句柄（身份从该句柄读取）。
    Guard {
        pid: u32,
        guard: Arc<ownership::ProcessGuard>,
    },
    /// launch 时拿不到句柄（罕见权限失败）：身份不可确认，退出时按 unverified 处理，
    /// 绝不按 PID 重新打开、绝不终止、绝不虚报 verified。
    Unverifiable { pid: u32, reason: String },
}

/// 把 launch 时的 root guard 打开结果转成运行时保存的 root 状态（纯逻辑，便于测试两分支）。
fn backend_root_from_launch_result(
    pid: u32,
    guard: Option<Arc<ownership::ProcessGuard>>,
) -> BackendRoot {
    match guard {
        Some(guard) => BackendRoot::Guard { pid, guard },
        None => BackendRoot::Unverifiable {
            pid,
            reason: format!(
                "launch 后无法打开 root pid {pid} 的进程句柄（可能权限不足），身份不可确认；禁止按 PID 重新打开或终止"
            ),
        },
    }
}

/// 外壳的运行时状态：后端进程、归属记录、生命周期闸门、更新网络策略。
///
/// 加锁顺序（避免死锁）：**先 `phase`，后 `child` / `backend_root` / `lease_path` / `residual_pids`**。
struct ShellRuntime {
    port: u16,
    token_path: PathBuf,
    /// 内置模型目录（后台准备完成后写入，恢复后端时复用）
    models_dir: Mutex<Option<PathBuf>>,
    /// 安装包自带的 Python 运行时目录（后台准备时探测出来）
    python_dir: Mutex<Option<PathBuf>>,
    child: Mutex<Option<CommandChild>>,
    /// 后端 root 的原始句柄/不可确认标记：随 child 设置/清除/替换同步维护。
    /// 退出流程优先用它建共享树（不按 PID 重开）。
    backend_root: Mutex<Option<BackendRoot>>,
    lease_path: Mutex<Option<PathBuf>>,
    /// 上一次结束后端时没杀干净的 pid（恢复时按 pid 再清一遍）
    residual_pids: Mutex<Vec<u32>>,
    job: Option<Arc<backend_job::BackendJob>>,
    job_active: AtomicBool,
    phase: Mutex<BackendPhase>,
    /// 真正退出的幂等闸门：第一个开始退出的人置 true；后台启动/恢复/隐藏都不会置它。
    quitting: AtomicBool,
    /// 前端同步过来的关闭行为缓存（壳侧兜底用）：ask / tray / quit。
    ///
    /// 为什么壳要自己缓存/读设置：真机 E2E 实测前端在启动握手异常时会停在启动页，
    /// 若关闭行为只由前端决定，点 X 就变成「没有任何反应」。壳侧必须能独立执行。
    close_behavior: Mutex<Option<String>>,
    /// ask 档关闭请求的单一状态机（#12）：重复关闭复用同一 request_id，
    /// 回执/取消/超时只认当前 ID，迟到的旧事件不能再影响新请求。
    close_requests: close_request::CloseCoordinator,
    /// 交互式退出（真正退出）的单一状态机：准备握手（可撤销）/ 最终关闭（不可撤销）/
    /// 失败待处理；重复 quit 复用同一任务，failed 后只允许继续等待或用户确认强制退出。
    quits: QuitCoordinator,
    /// 前端是否完成过启动（`qio_frontend_ready`）。用于区分「从未完成初始化」（退出准备
    /// 1200ms 无 ACK → 有界继续退出）与「正常运行后暂时无响应」（不得直接关闭后端，
    /// 进入可撤销的异常等待）。只由 boot 成功且退出事件监听装好的前端置位。
    frontend_ready: AtomicBool,
    /// 壳侧异常退出确认框是否已打开：自动弹出 / 再次关闭 / 托盘退出只允许一个原生确认框。
    abnormal_exit_dialog_open: AtomicBool,
    /// 已授权退出（exit_app 调度后置位）：ExitRequested 只放行这类退出与 Tauri 重启交接，
    /// 防止默认关窗/外部退出请求绕过准备与收尾。
    exit_authorized: AtomicBool,
    /// exit_app 已调度（幂等）：并发路径不重复 app.exit。
    exit_scheduled: AtomicBool,
    /// 后端进程树是否**已核验停止**（从未拉起 / 更新准备成功 / 重置已验证 / 退出 verified）。
    /// RunEvent::Exit 的兜底清理只在这个事实为真时删本实例记录，绝不把未确认当干净。
    backend_verified_stopped: AtomicBool,
    /// 重置命令的幂等闸门：重复点击只产生一次重置。
    reset_running: AtomicBool,
    /// 启动时解析出的 WebView 持久数据目录（Tauri 按 bundle identifier 解析）。
    webview_data_dir: Mutex<Option<PathBuf>>,
    /// 启动时发现的未完成重置（读写进度失败时作为兜底状态）。
    startup_reset: Mutex<Option<reset::ResetStatus>>,
}

fn lock<'a, T>(mutex: &'a Mutex<T>) -> MutexGuard<'a, T> {
    // 中毒也继续用里面的值：一个后台任务的 panic 不该让「谁在跑、什么阶段」失去事实。
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

impl ShellRuntime {
    fn phase(&self) -> BackendPhase {
        *lock(&self.phase)
    }

    /// 唯一的生命周期转换入口：当前阶段不在 `expected` 里就拒绝（返回 Err）。
    fn transition(&self, expected: &[BackendPhase], next: BackendPhase) -> Result<(), String> {
        let mut phase = lock(&self.phase);
        if !expected.contains(&*phase) {
            return Err(format!(
                "非法生命周期转换：{} → {}",
                phase.label(),
                next.label()
            ));
        }
        *phase = next;
        Ok(())
    }

    fn backend_pid(&self) -> Option<u32> {
        lock(&self.child).as_ref().map(|child| child.pid())
    }

    /// 记录新 child 与 launch 时立即捕获的 root 身份（Guard 或 Unverifiable）。
    fn set_backend_child(&self, child: CommandChild, root: BackendRoot) {
        *lock(&self.child) = Some(child);
        *lock(&self.backend_root) = Some(root);
    }

    /// 清除 child 与 root 句柄/身份（停止成功、恢复前 dead child、失败清理、shutdown 共用）。
    fn clear_backend_child(&self) {
        let _ = lock(&self.child).take();
        *lock(&self.backend_root) = None;
    }

    /// 用 launch 时保存的 root 原始句柄/不可确认标记建共享树；绝不在这里按 PID 重新打开 root。
    ///
    /// * 保存了 root guard 且 pid 一致 → `capture_tracked_tree_with_root_guard`（直接采用句柄）；
    /// * launch 无 guard / 状态缺失 / pid 不一致 → `capture_tracked_tree_with_unverified_root`
    ///   （root 恒为未核验幸存、绝不 kill、绝不虚报 verified）。
    fn capture_backend_tree(&self, pid: u32) -> SharedTrackedTree {
        match lock(&self.backend_root).clone() {
            Some(BackendRoot::Guard {
                pid: saved_pid,
                guard,
            }) if saved_pid == pid => capture_tracked_tree_with_root_guard(pid, guard),
            Some(BackendRoot::Guard { .. }) => capture_tracked_tree_with_unverified_root(
                pid,
                "保存的 root 原始句柄与当前后端 pid 不一致，身份不可确认（禁止按 PID 重新打开）",
            ),
            Some(BackendRoot::Unverifiable {
                pid: saved_pid,
                reason,
            }) if saved_pid == pid => capture_tracked_tree_with_unverified_root(pid, &reason),
            Some(BackendRoot::Unverifiable { .. }) => capture_tracked_tree_with_unverified_root(
                pid,
                "保存的 root 不可确认身份且 pid 已变化，禁止按 PID 猜测",
            ),
            None => capture_tracked_tree_with_unverified_root(
                pid,
                "未保存 root 原始句柄，身份不可确认（禁止按 PID 重新打开猜测）",
            ),
        }
    }

    /// 后端是不是**真的**还在跑（句柄在 + 进程存活）。
    ///
    /// 不能只看句柄：进程可能已经退出（句柄还在我们手里），那会把死进程当成"在跑"，
    /// 恢复流程就会跳过重启、把聊天留在不可用状态。
    fn is_backend_alive(&self) -> bool {
        self.backend_pid().map(process_alive).unwrap_or(false)
    }

    fn is_quitting(&self) -> bool {
        self.quitting.load(Ordering::SeqCst)
    }

    fn is_resetting(&self) -> bool {
        self.phase() == BackendPhase::Resetting
    }

    // -- 前端就绪 / 壳侧异常退出入口 ----------------------------------------

    /// 前端启动成功（boot ready 且退出协议事件监听已装好）后登记就绪。幂等。
    /// 返回 true = 首次登记（之后再次登记不重复打日志）。
    fn mark_frontend_ready(&self) -> bool {
        let first = !self.frontend_ready.swap(true, Ordering::SeqCst);
        if first {
            log::info!(
                "[qio] 前端已完成启动并标记就绪（退出保护：已运行前端无响应时进入可撤销异常等待，不直接关闭后端）"
            );
        }
        first
    }

    /// 尝试占用壳侧异常退出确认框（并发/重复的关闭、托盘退出只弹一个）。
    fn try_begin_abnormal_exit_dialog(&self) -> bool {
        self.abnormal_exit_dialog_open
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_ok()
    }

    fn end_abnormal_exit_dialog(&self) {
        self.abnormal_exit_dialog_open
            .store(false, Ordering::SeqCst);
    }

    // -- 壳侧关闭行为（不依赖前端 IPC） ------------------------------------

    /// 前端在 ui.load()/保存设置后同步过来的关闭行为缓存。
    fn set_close_behavior(&self, behavior: &str) {
        let normalized = behavior.trim().to_ascii_lowercase();
        if normalized == "ask" || normalized == "tray" || normalized == "quit" {
            *lock(&self.close_behavior) = Some(normalized.clone());
            log::info!("[qio] 前端已同步关闭行为：{normalized}");
        }
    }

    /// 后端会话令牌：优先环境变量（安装 E2E / 开发脚本注入），否则读后端写出的令牌文件。
    ///
    /// 只在本机内存里用，绝不打印。环境变量优先是必要的：后端在 QIO_SESSION_TOKEN
    /// 已提供时**不会**再写令牌文件（见 backend/api/auth.py），此时壳仍要能连自己后端。
    fn backend_token_within(&self, cap: Duration) -> Option<String> {
        if let Ok(token) = std::env::var("QIO_SESSION_TOKEN") {
            let token = token.trim().to_string();
            if !token.is_empty() {
                return Some(token);
            }
        }
        // 退出路径从共享 deadline 的剩余里取；不让令牌等待先吃掉一部分预算。
        read_token_file(&self.token_path, cap.min(Duration::from_millis(1200)))
    }

    /// 极简本机 HTTP 客户端：只服务「壳侧读关闭行为 / 请求后端有界收尾」两条兜底路径。
    ///
    /// 不引入 HTTP 依赖（reqwest 只被 updater 插件间接使用）：请求是固定的短 JSON，
    /// 连 127.0.0.1 固定端口；连接/写/读超时全部从**同一份** deadline 的剩余里取；
    /// 失败一律返回 None，由调用方决定降级。
    fn backend_http(
        &self,
        method: &str,
        path: &str,
        body: Option<&str>,
        timeout: Duration,
    ) -> Option<(u16, String)> {
        self.backend_http_until(method, path, body, Deadline::after(timeout))
    }

    fn backend_http_until(
        &self,
        method: &str,
        path: &str,
        body: Option<&str>,
        deadline: Deadline,
    ) -> Option<(u16, String)> {
        let token = self
            .backend_token_within(deadline.remaining())
            .unwrap_or_default();
        let payload = body.unwrap_or("");
        let mut request = format!(
            "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\nAccept: application/json\r\n",
            self.port
        );
        if !token.is_empty() {
            request.push_str(&format!("Authorization: Bearer {token}\r\n"));
        }
        if !payload.is_empty() {
            request.push_str("Content-Type: application/json\r\n");
        }
        request.push_str(&format!("Content-Length: {}\r\n\r\n", payload.len()));
        request.push_str(payload);

        let addr = SocketAddr::from(([127, 0, 0, 1], self.port));
        let connect_budget = deadline.cap(Duration::from_millis(900));
        if connect_budget.is_zero() {
            return None;
        }
        let mut stream = TcpStream::connect_timeout(&addr, connect_budget).ok()?;
        let write_budget = deadline.cap(Duration::from_millis(900));
        if write_budget.is_zero() {
            return None;
        }
        let _ = stream.set_write_timeout(Some(write_budget));
        stream.write_all(request.as_bytes()).ok()?;
        let read_budget = deadline.remaining();
        if read_budget.is_zero() {
            return None;
        }
        let _ = stream.set_read_timeout(Some(read_budget));
        let mut response = String::new();
        // 读失败（对端提前关连接）也可能已经拿到完整响应，按已有字节解析。
        let _ = stream.read_to_string(&mut response);
        let status = response.split_whitespace().nth(1)?.parse::<u16>().ok()?;
        Some((status, response))
    }

    /// 从后端设置里读 ui.close_behavior（壳侧兜底：前端不可用时也能按用户设置执行）。
    fn fetch_backend_close_behavior(&self) -> Option<String> {
        let (status, response) =
            self.backend_http("GET", "/api/settings/ui", None, Duration::from_secs(3))?;
        if status != 200 {
            log::warn!("[qio] 读取关闭行为失败：HTTP {status}");
            return None;
        }
        let body = response.split("\r\n\r\n").nth(1).unwrap_or("");
        let value: serde_json::Value = serde_json::from_str(body).ok()?;
        let behavior = value.get("close_behavior")?.as_str()?.to_string();
        if behavior == "ask" || behavior == "tray" || behavior == "quit" {
            // 回退成功只更新内存缓存；壳**不写** sidecar（后端是唯一写者，避免壳用旧缓存
            // 与后端并发写导致旧值覆盖新值）。持久化修复由后端 GET /api/settings/ui 负责。
            *lock(&self.close_behavior) = Some(behavior.clone());
            Some(behavior)
        } else {
            None
        }
    }

    /// 壳侧解析关闭行为：**优先用同步事实**（sidecar 文件 / 前端缓存），不每次关闭都等后端 HTTP。
    ///
    /// 优先级（问题 2 修正）：无人值守环境覆盖 > 有效 sidecar（未过期、未被失效标记命中、
    /// 内容合法，且与前端缓存不冲突）> 后端设置（HTTP，3s 上界）> ask。
    /// sidecar 缺失/损坏/过期/被失效标记命中，或与前端缓存冲突时一律回退后端；后端不可达
    /// 用 ask，不回退旧缓存。后端回退成功只更新内存缓存（`fetch_backend_close_behavior`），
    /// 壳不直接写 sidecar——后端是唯一写者，避免壳用旧缓存覆盖后端新值。
    fn resolve_close_behavior(&self) -> String {
        let override_value = close_behavior_override();
        let sidecar = if override_value.is_none() {
            read_close_behavior_sidecar()
        } else {
            None
        };
        let cached = lock(&self.close_behavior).clone();
        if override_value.is_none() && sidecar.is_none() {
            log::warn!(
                "[qio] 壳侧没有可用的关闭行为 sidecar（缺失/损坏/过期/被失效标记命中）：回退读取后端设置（HTTP 有 3s 上界）；后端不可达时按 ask 处理"
            );
        }
        resolve_close_behavior_order(override_value, sidecar, cached, || {
            self.fetch_backend_close_behavior()
        })
    }

    /// 向后端发有界关闭请求：与等待/核验共享同一 deadline（全部从剩余预算取）。
    fn request_backend_shutdown(&self, deadline: Deadline) {
        log::info!(
            "[qio] 退出：先请求后端有界收尾（POST /api/lifecycle/shutdown，剩余预算 {:?}）",
            deadline.remaining()
        );
        match self.backend_http_until("POST", "/api/lifecycle/shutdown", Some("{}"), deadline) {
            Some((status, response)) => {
                let body = response.split("\r\n\r\n").nth(1).unwrap_or("");
                log::info!(
                    "[qio] 后端退出收尾 HTTP {status}（响应 {} 字节，不打印内容以免带出业务信息）",
                    body.len()
                );
            }
            None => log::warn!(
                "[qio] 后端退出收尾请求失败或预算耗尽（后端可能已经退出/未就绪）；继续按 pid 名单核验本实例进程树"
            ),
        }
    }

    /// 删除本实例的归属记录（lease + 旧版镜像）与会话令牌文件。
    ///
    /// 为什么退出路径要显式调用：Tauri 的 app.exit() 在个别情况下 request_exit 会失败并
    /// 直接 std::process::exit（安装版实测 "failed to exit: failed to send message to the
    /// webview"）——此时 RunEvent::Exit 不执行，shutdown_runtime 的清理就被跳过，
    /// sidecar.lease.json 会残留（install_e2e A-119）。所以退出前主动收一遍；
    /// 与 RunEvent::Exit 的清理幂等（lease_path 取走后第二次为空）。
    fn cleanup_instance_records(&self) {
        if let Some(path) = lock(&self.lease_path).take() {
            match ownership::remove_lease_at(&path) {
                Ok(()) => log::info!("[qio] 已删除本实例的 sidecar lease：{}", path.display()),
                Err(err) => log::warn!("[qio] 删除本实例 sidecar lease 失败：{err}"),
            }
        }
        if !cfg!(debug_assertions) {
            if let Some(install_dir) = ownership::shell_install_dir() {
                match ownership::remove_legacy_mirror_if_owned(&install_dir, std::process::id()) {
                    Ok(true) => log::info!("[qio] 已删除旧版 sidecar lease 镜像（记的是本实例）"),
                    Ok(false) => {}
                    Err(err) => log::warn!("[qio] 删除旧版 sidecar lease 镜像失败：{err}"),
                }
            }
        }
        let _ = std::fs::remove_file(session_token_path());
    }

    /// 真正退出的闸门：第一个调用者返回 true。
    ///
    /// 同时把生命周期阶段置成 Exiting —— 后台启动准备/恢复流程从此不能再拉起后端
    /// （关闭到托盘**不算**退出，不会走到这里；隐藏后恢复也不经过这里）。
    fn begin_quit(&self) -> bool {
        if self.quitting.swap(true, Ordering::SeqCst) {
            return false;
        }
        if let Some(request_id) = self.close_requests.finish_all(close_request::Phase::Cancelled) {
            log::info!("[qio] 退出流程结束等待中的关闭请求：request_id {request_id}");
        }
        *lock(&self.phase) = BackendPhase::Exiting;
        log::info!("[qio] 进入真正退出流程：停止受理新工作、等待后端进程树退出");
        true
    }

    /// 后端收尾 + 进程树核验（交互退出与重置重启共用；HTTP/等待/核验共享同一 deadline）。
    ///
    /// * `allow_force=false`（交互退出）：预算耗尽进入 failed，**不自动强杀**；
    /// * `allow_force=true`（重置重启专用路径，保留既有自动 force 语义）：预算耗尽才强制结束。
    ///
    /// 只有核验通过（verified 且无幸存）才记下「后端已核验停止」，退出时据此决定是否清理记录。
    /// 返回 `(report, shared)`：`shared` 是持有 root/后代原始句柄的共享进程树，供 failed 后的
    /// 继续等待/强制退出复用（不按历史 PID 重建）。
    fn finish_backend_after_shutdown(
        &self,
        allow_force: bool,
        on_tracked: impl FnOnce(&SharedTrackedTree),
    ) -> (QuitReport, SharedTrackedTree) {
        let Some(pid) = self.backend_pid() else {
            log::info!("[qio] 真正退出：本实例没有在跑的后端");
            self.backend_verified_stopped.store(true, Ordering::SeqCst);
            return (QuitReport::no_backend(), empty_shared_tree());
        };
        // 用 launch 时保存的 root 原始句柄建树（无 guard 时按不可确认身份），不按 PID 重开 root。
        let shared = self.capture_backend_tree(pid);
        let (report, tracked) = finish_backend_tree_with_shared_tree(
            shared,
            pid,
            QUIT_TOTAL_BUDGET,
            allow_force,
            on_tracked,
            |deadline| {
                self.request_backend_shutdown(deadline);
            },
        );
        if report.verified && report.survivors.is_empty() {
            self.backend_verified_stopped.store(true, Ordering::SeqCst);
        }
        (report, tracked)
    }

    /// 拉起后端 + Job Object 指派 + 归属记录。
    ///
    /// **时序不可换**：必须在 spawn 之后立刻 assign（onefile 的 child 比 launcher 晚约 1.5s，
    /// Windows 只把「指派之后创建的后代」收进 job）；归属记录写不下就 fail-closed 收掉后台。
    ///
    /// 调用方必须已经持有一个不会再被退出/更新插进来的阶段（Preparing/Restoring）——
    /// 关窗时后台任务不许再拉起孤儿后端，靠的就是这道闸门。
    fn launch_backend_locked(&self, app: &tauri::AppHandle) -> Result<u32, LaunchFailure> {
        let models_dir = lock(&self.models_dir).clone();
        let python_dir = lock(&self.python_dir).clone();
        let child = backend_launch(app, self.port, &self.token_path, models_dir, python_dir)
            .map_err(LaunchFailure::Spawn)?;
        let pid = child.pid();
        // launch/assign 后立即持有 root 原始句柄与身份：后端即使随后提前退出，PID 也不会被
        // 系统复用；退出阶段据此建共享树，绝不等到退出时按 PID 重新打开猜测 root。
        let root_guard = ownership::ProcessGuard::open(pid).map(Arc::new);
        let root_state = backend_root_from_launch_result(pid, root_guard);
        match &root_state {
            BackendRoot::Guard { .. } => log::info!(
                "[qio] 已立即持有后端 root pid {pid} 的原始句柄（退出阶段按已核验身份建树，不按 PID 重开）"
            ),
            BackendRoot::Unverifiable { reason, .. } => log::warn!(
                "[qio] {reason}（退出阶段按不可确认身份处理：绝不按 PID 猜测/终止/虚报）"
            ),
        }
        if let Some(job) = self.job.as_ref() {
            let assigned = job.assign(pid);
            self.job_active.store(assigned, Ordering::SeqCst);
            if assigned {
                log::info!(
                    "[qio] 后端 pid {} 已纳入 job（随壳退出自动终止）",
                    pid
                );
            } else {
                log::warn!(
                    "[qio] job 未生效：退出时会按已核验句柄清理本实例进程树（不按映像名）"
                );
            }
        }
        self.set_backend_child(child, root_state);
        // 新后端已拉起：在它被核验停止之前，任何退出都不能清理本实例记录。
        self.backend_verified_stopped.store(false, Ordering::SeqCst);
        // 同一安装目录重复启动：先认一认已有实例（只记日志，不阻断合法实例），
        // 顺手清掉已退出实例留下的记录 —— 绝不覆盖别人的记录。
        if let Some(install_dir) = ownership::shell_install_dir() {
            note_and_prune_instances(&install_dir, std::process::id());
        }
        match write_install_lease(std::process::id(), pid) {
            Ok(path) => {
                *lock(&self.lease_path) = Some(path);
                Ok(pid)
            }
            Err(err) if cfg!(debug_assertions) => {
                log::info!("[qio] 开发态不写 sidecar lease：{err}");
                Ok(pid)
            }
            Err(reason) => {
                // fail-closed：绝不留「后台在跑、卸载器却认不出归属」的状态。
                log::error!("[qio] 归属记录写不下（{reason}）：收掉本次启动的后端 pid {pid}");
                let _ = stop_tree_by_pid(pid, STOP_VERIFY_BUDGET);
                self.clear_backend_child();
                Err(LaunchFailure::Lease { reason, pid })
            }
        }
    }

    /// 启动准备完成之后拉起后端（后台线程里调用）。
    ///
    /// 拿不到闸门（外壳正在退出）时**什么都不做**：这是「关窗后不许再拉起孤儿后端」的落点。
    fn launch_backend_at_startup(&self, app: &tauri::AppHandle) -> Result<(), LaunchFailure> {
        let mut phase = lock(&self.phase);
        match *phase {
            BackendPhase::Preparing => {}
            BackendPhase::Exiting => {
                log::info!("[qio] 外壳正在退出，本次启动不再拉起后端");
                return Ok(());
            }
            BackendPhase::Resetting => {
                log::info!("[qio] 正在重置 QIO，本次启动不再拉起后端");
                return Ok(());
            }
            other => {
                return Err(LaunchFailure::Spawn(format!(
                    "非法生命周期转换：{} → 运行中",
                    other.label()
                )))
            }
        }
        self.launch_backend_locked(app)?;
        *phase = BackendPhase::Running;
        Ok(())
    }

    /// 更新前结束后端进程树：**只返回真实结果**，拿不到「已确认退出」就是 Err。
    ///
    /// 注意（全机单实例）：单实例锁是**进程级**的（见 `single_instance::Guard`），
    /// 这里结束后端**不释放**它 —— 更新安装期间本进程仍是主实例，新进程只有在本进程
    /// 真正退出（内核释放锁）之后才会接任。
    fn prepare_for_update(&self) -> Result<StopReport, String> {
        let pid = {
            let mut phase = lock(&self.phase);
            match *phase {
                BackendPhase::Stopped => {
                    self.backend_verified_stopped.store(true, Ordering::SeqCst);
                    return Ok(StopReport::already_stopped(
                        "本实例后端已经结束过，无需重复结束",
                    ))
                }
                BackendPhase::Running => {}
                BackendPhase::Preparing => {
                    return Err("后端还在启动准备中，请稍后再试（本次不安装）".to_string())
                }
                BackendPhase::Exiting => {
                    return Err("外壳正在退出，不再结束后端".to_string())
                }
                BackendPhase::Resetting => {
                    return Err("正在重置 QIO，不能再执行更新".to_string())
                }
                BackendPhase::Stopping | BackendPhase::Restoring => {
                    return Err(format!(
                        "后端生命周期正在转换中（{}），请稍后再试",
                        phase.label()
                    ))
                }
            }
            let Some(pid) = self.backend_pid() else {
                *phase = BackendPhase::Stopped;
                self.backend_verified_stopped.store(true, Ordering::SeqCst);
                return Ok(StopReport::already_stopped("本实例没有在跑的后端"));
            };
            *phase = BackendPhase::Stopping;
            pid
        }; // 立刻放掉闸门：结束进程要等几秒，不能占着生命周期锁

        let outcome = stop_tree_by_pid(pid, STOP_VERIFY_BUDGET);

        let mut phase = lock(&self.phase);
        if *phase == BackendPhase::Exiting {
            // 外壳在结束后端的过程中退出了：退出阶段优先，不要把它改回去（更不要报"已结束"）
            log::info!("[qio] 结束后端期间外壳正在退出：保持退出阶段");
            return match outcome {
                Ok(report) => {
                    self.backend_verified_stopped.store(true, Ordering::SeqCst);
                    Ok(report)
                }
                Err(StopFailure { detail, .. }) => Err(detail),
            };
        }
        match outcome {
            Ok(report) => {
                // 只有确认退出之后才丢掉 child 句柄（失败时保留，恢复流程要靠它判断"其实还在跑"）
                self.clear_backend_child();
                *lock(&self.residual_pids) = Vec::new();
                *phase = BackendPhase::Stopped;
                self.backend_verified_stopped.store(true, Ordering::SeqCst);
                Ok(report)
            }
            Err(StopFailure { detail, survivors }) => {
                // 没确认退出：不谎报成功，也不谎报「已结束」。
                *lock(&self.residual_pids) = survivors;
                *phase = if self.is_backend_alive() {
                    BackendPhase::Running
                } else {
                    BackendPhase::Stopped
                };
                Err(detail)
            }
        }
    }

    /// 停止后端之后把本实例后端恢复回来（幂等：本来在跑就不重复启动）。
    ///
    /// 单实例锁同样**不随恢复释放**：更新失败后本进程继续作为主实例运行，
    /// 用户不会因为一次失败的更新而出现「第二套应用」（锁在进程退出时才由内核释放）。
    fn restore_backend(&self, app: &tauri::AppHandle) -> Result<RestoreResult, String> {
        log::info!("[qio] 收到恢复后端请求：当前阶段 {}", self.phase().label());
        {
            let mut phase = lock(&self.phase);
            match *phase {
                BackendPhase::Exiting => {
                    return Err("外壳正在退出，不再拉起后端".to_string())
                }
                BackendPhase::Resetting => {
                    return Err("正在重置 QIO，不再拉起后端".to_string())
                }
                BackendPhase::Stopping | BackendPhase::Restoring => {
                    return Err(format!(
                        "后端生命周期正在转换中（{}），请稍后再试",
                        phase.label()
                    ))
                }
                BackendPhase::Running => {}
                // Stopped：更新时停掉了；Preparing：启动还没拉起后端，恢复流程接管
                BackendPhase::Stopped | BackendPhase::Preparing => {}
            }
            if self.is_backend_alive() {
                // 没有重复启动：后端还在服务，前端只需要继续用（连接信息没变）
                *phase = BackendPhase::Running;
                return Ok(RestoreResult {
                    restored: true,
                    started: false,
                    port: self.port,
                    detail: "本实例后端仍在运行，未重复启动".to_string(),
                });
            }
            // 句柄在但进程已经没了：清掉，避免把死进程当成"在跑"
            self.clear_backend_child();
            *phase = BackendPhase::Restoring;
        }

        // 上一次没杀干净的残留：按 pid 再清一遍（只按 pid，来自我们自己的后代快照）。
        // 清理期间放掉闸门（要等几秒），但**拉起之前会重新确认阶段仍是 Restoring** ——
        // 外壳若在这期间开始退出，就绝不拉起新后端（关窗后不许制造孤儿进程）。
        let residual = std::mem::take(&mut *lock(&self.residual_pids));
        if !residual.is_empty() {
            let left = stop_pids(&residual, Duration::from_secs(5));
            if !left.is_empty() {
                let _ = self.transition(&[BackendPhase::Restoring], BackendPhase::Stopped);
                return Err(format!(
                    "恢复前清理残留后端进程失败（还在跑：{left:?}），请完全退出 QIO 后重新启动"
                ));
            }
        }

        // 令牌文件先删：绝不让前端读到上一轮的旧令牌
        let _ = std::fs::remove_file(&self.token_path);
        // 拉起必须在闸门内完成：spawn → job 指派 → 归属记录期间，退出/更新都不能插进来
        let phase_guard = lock(&self.phase);
        if *phase_guard != BackendPhase::Restoring {
            return Err(format!(
                "后端生命周期已变为 {}（外壳可能在退出），放弃恢复",
                phase_guard.label()
            ));
        }
        let pid = match self.launch_backend_locked(app) {
            Ok(pid) => pid,
            Err(LaunchFailure::Spawn(reason)) => {
                drop(phase_guard);
                let _ = self.transition(&[BackendPhase::Restoring], BackendPhase::Stopped);
                return Err(format!("重新拉起后端失败：{reason}"));
            }
            Err(LaunchFailure::Lease { reason, .. }) => {
                drop(phase_guard);
                let _ = self.transition(&[BackendPhase::Restoring], BackendPhase::Stopped);
                return Err(format!(
                    "无法写归属记录（{reason}），已停止刚拉起的内核；请完全退出 QIO 后重新启动"
                ));
            }
        };
        drop(phase_guard); // 拉起已完成、child 已登记：等令牌期间不占着生命周期锁

        // 等后端真的把令牌写出来：前端要靠它重新连上，否则恢复就是假的
        let published = read_token_file(&self.token_path, Duration::from_secs(20)).is_some();
        {
            let mut phase = lock(&self.phase);
            // 退出阶段优先：等令牌期间外壳可能已经开始退出（那时 child 已被退出路径收走）
            if *phase == BackendPhase::Restoring {
                *phase = BackendPhase::Running;
            }
        }
        if !published {
            return Err(format!(
                "后端 pid {pid} 已重新拉起，但 20 秒内没有发布会话令牌"
            ));
        }
        log::info!("[qio] 已恢复本实例后端：pid {pid}，端口 {}", self.port);
        Ok(RestoreResult {
            restored: true,
            started: true,
            port: self.port,
            detail: format!("已重新拉起后端 pid {pid}（端口 {}）", self.port),
        })
    }

    // -- 「重置 QIO」 -----------------------------------------------------

    /// 重置闸门：从此不再拉起/恢复后端，也不再接受窗口关闭动作。
    ///
    /// 重复调用是幂等的（已经处于重置阶段直接成功）；退出/恢复等冲突阶段拒绝。
    fn begin_reset_gate(&self) -> Result<(), String> {
        // 退出准备阶段也可撤销但不可与重置并行：两者都会改变后端生命周期，
        // 必须互斥（否则 reset 可能在退出准备途中被 begin_quit 抢占阶段）。
        if self.is_quitting() || self.quits.is_active() {
            return Err("应用正在退出，不能再开始重置".to_string());
        }
        let mut phase = lock(&self.phase);
        match *phase {
            BackendPhase::Resetting => Ok(()),
            BackendPhase::Exiting => Err("应用正在退出，不能再开始重置".to_string()),
            BackendPhase::Stopping | BackendPhase::Restoring => Err(format!(
                "后端生命周期正在转换中（{}），请稍后重试",
                phase.label()
            )),
            _ => {
                *phase = BackendPhase::Resetting;
                log::info!("[qio] 进入重置阶段：停止拉起/恢复后端，开始有界收尾");
                Ok(())
            }
        }
    }

    fn webview_data_dir(&self) -> Option<PathBuf> {
        lock(&self.webview_data_dir).clone()
    }

    /// 按受信任的配置解析清理目标：环境覆盖必须落在数据目录内，安装目录/工作区不动。
    fn reset_targets(&self) -> Result<reset::ResetTargets, String> {
        let install_dir = std::env::current_exe()
            .ok()
            .and_then(|exe| exe.parent().map(Path::to_path_buf));
        let db_override = std::env::var_os("QIO_DB")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from);
        let archive_override = std::env::var_os("QIO_ARCHIVE")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from);
        let webview = self
            .webview_data_dir()
            .ok_or_else(|| "没有解析出 WebView 数据目录，无法确认清理范围".to_string())?;
        reset::resolve_targets(
            &data_dir(),
            db_override.as_deref(),
            archive_override.as_deref(),
            install_dir.as_deref(),
            &webview,
        )
    }

    /// 重启完成 WebView 清理之前的范围核对（与启动阶段同一套口径）。
    ///
    /// * 记录里有已确认范围 → 逐项比较（数据库/归档已被上一阶段删除也算一致）；
    /// * 旧记录没有范围 → 只用可信记录恢复原目标（默认数据库/归档 + 应用配置的
    ///   WebView 目录）；证明不了就停下来，不按当前解析结果直接删。
    /// 最后复用 [`reset::preflight_targets`] 的归属/保护目录/链接边界校验。
    fn verify_webview_stage(
        &self,
        journal: &mut reset::ResetJournal,
        app: &tauri::AppHandle,
    ) -> Result<(), String> {
        let targets = self.reset_targets()?;
        let current = targets.scope();
        if journal.scope.is_some() {
            reset::verify_webview_scope(journal, &current)?;
        } else {
            let default_webview = app
                .path()
                .app_local_data_dir()
                .unwrap_or_else(|_| data_dir().join("webview"));
            let recovered = reset::reconstruct_legacy_scope(&current, &default_webview)?;
            journal.scope = Some(recovered);
        }
        reset::preflight_targets(&targets)
            .map_err(|detail| format!("清理范围校验没有通过：{detail}"))
    }

    /// 最小凭据清理：停止正常后端之后，用独立进程只读旧数据库并删除系统凭据。
    ///
    /// 这条路径不会启动 uvicorn/FastAPI，也不进入审批恢复、互动任务恢复、
    /// 记忆维护或自动化调度。成功/失败只由 stdout 的最后一行 JSON 判定。
    fn purge_credentials_without_backend(&self) -> Result<(), String> {
        let mut command = if cfg!(debug_assertions) {
            let backend_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join("..")
                .join("..")
                .join("backend");
            let python = std::env::var("PYTHON").unwrap_or_else(|_| "python".to_string());
            let mut cmd = std::process::Command::new(python);
            cmd.current_dir(&backend_dir)
                .env("PYTHONPATH", backend_dir.join("src"))
                .args(["-m", "agent.main", "--reset-credentials"]);
            cmd
        } else {
            let exe = std::env::current_exe()
                .map_err(|err| format!("拿不到当前程序路径：{err}"))?;
            let dir = exe
                .parent()
                .ok_or_else(|| "拿不到安装目录".to_string())?;
            let name = if cfg!(windows) {
                "qio-backend.exe"
            } else {
                "qio-backend"
            };
            let mut cmd = std::process::Command::new(dir.join(name));
            cmd.arg("--reset-credentials");
            cmd
        };
        command
            .env("QIO_DATA_DIR", data_dir().to_string_lossy().to_string())
            .env("QIO_LOG", "ERROR")
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        if let Ok(db) = std::env::var("QIO_DB") {
            if !db.trim().is_empty() {
                command.env("QIO_DB", db);
            }
        }
        let output = command
            .output()
            .map_err(|err| format!("无法启动最小凭据清理进程：{err}"))?;
        let stdout = String::from_utf8_lossy(&output.stdout);
        let stderr = String::from_utf8_lossy(&output.stderr);
        let line = stdout
            .lines()
            .rev()
            .find(|line| !line.trim().is_empty())
            .ok_or_else(|| {
                let tail = stderr
                    .lines()
                    .rev()
                    .find(|line| !line.trim().is_empty())
                    .unwrap_or("没有输出");
                format!("最小凭据清理进程没有返回结果（{}）：{tail}", output.status)
            })?;
        let value: serde_json::Value = serde_json::from_str(line)
            .map_err(|err| format!("无法解析最小凭据清理结果：{err}"))?;
        if value.get("ok").and_then(serde_json::Value::as_bool) == Some(true) {
            return Ok(());
        }
        let detail = value
            .get("detail")
            .and_then(serde_json::Value::as_str)
            .unwrap_or("系统凭据未能确认删除");
        Err(format!(
            "{}；请关闭占用凭据存储的程序后重试",
            reset::clean_text(detail)
        ))
    }

    /// 停止正常后端与记录里的旧进程树；文件清理必须等它们退出。
    ///
    /// P1：记录里的 `backend_pid` 可能已经被系统复用 —— 只检查「pid 还活着」会把别的
    /// 程序一起停掉。这里改成「先核验、再用已核验的句柄结束」：
    /// * 三要素（pid + 创建时间 + 映像路径）与记录一致，才允许结束；
    /// * pid 上是别的进程 → 记录里的旧进程已经退出，**不调用任何终止动作**；
    /// * 旧记录只有 pid 时，用能证明归属的 lease 补足身份；
    /// * 读不出身份（权限等）→ 暂停清理并给出具体原因，绝不猜着杀；
    /// * 结束只走已核验的进程句柄（见 [`backend_lifecycle::stop_verified_tree`]），
    ///   核验之后不再按 pid 重新定位。
    fn stop_backend_for_reset(&self, journal: &reset::ResetJournal) -> Result<(), String> {
        // 重置是专用路径：保留既有「预算耗尽后自动 force」语义（allow_force=true），
        // 交互式退出不走这里（allow_force=false，失败进入 failed、不自动强杀）。
        let (report, _tracked) = self.finish_backend_after_shutdown(true, |_| {});
        if !report.verified {
            return Err(format!("后台进程没有全部退出：{}", report.detail));
        }
        let data_dir = data_dir();
        let install_dir = ownership::shell_install_dir();
        let Some(identity) =
            self.reset_backend_identity(journal, &data_dir, install_dir.as_deref())?
        else {
            return Ok(());
        };
        // 归属：必须证明是**本次数据域**的后端；别的实例（隔离测试/另一个数据目录）一律不碰。
        reset::verify_backend_domain(&identity, &data_dir)?;

        // 唯一一次按 pid 打开进程：结果分成「已退出 / PID 复用 / 无法核验 / 已核验句柄」。
        // 之后只允许用这个句柄结束进程，不再按 pid 重新定位。
        let probe = ownership::probe_recorded_process(
            identity.pid,
            &identity.created_filetime,
            &identity.exe,
        );
        let (observed, verified) = match probe {
            ownership::RecordedProcessProbe::Gone => (reset::ObservedProcess::Missing, None),
            ownership::RecordedProcessProbe::Recycled {
                created_filetime,
                exe,
            } => (
                reset::ObservedProcess::Present(reset::ResetProcessIdentity {
                    pid: identity.pid,
                    created_filetime,
                    exe,
                }),
                None,
            ),
            ownership::RecordedProcessProbe::Unverifiable(detail) => {
                (reset::ObservedProcess::Unreadable(detail), None)
            }
            ownership::RecordedProcessProbe::Verified(guard) => {
                // probe 已经用同一个句柄核验过三要素；这里不再二次读身份（进程可能刚好退出，
                // 二次读失败会把「已退出」误当成别的东西）。观察值就是记录值。
                let observed = reset::ObservedProcess::Present(reset::ResetProcessIdentity {
                    pid: identity.pid,
                    created_filetime: identity.created_filetime.clone(),
                    exe: identity.exe.clone(),
                });
                (observed, Some(guard))
            }
        };
        // 三态判定（纯逻辑，有单测）：已退出 / 仍是它 / 无法核验。
        match reset::classify_backend_process(&identity, &observed) {
            reset::BackendProcessState::Exited(reason) => {
                log::warn!("[qio] 重置：{reason}；不调用任何终止动作");
            }
            reset::BackendProcessState::Unverifiable(reason) => {
                return Err(format!("无法核验重置记录里的旧后端：{reason}；已暂停清理"));
            }
            reset::BackendProcessState::Alive => {
                let Some(guard) = verified else {
                    return Err(
                        "内部错误：身份核验通过却没有可用的进程句柄，已暂停清理".to_string()
                    );
                };
                if !guard.is_alive() {
                    log::info!("[qio] 重置：记录里的旧后端 pid {} 已经退出", identity.pid);
                } else {
                    log::info!(
                        "[qio] 重置：旧后端 pid {} 身份核验通过，开始用已核验句柄结束进程树",
                        identity.pid
                    );
                    match stop_verified_tree(guard, STOP_VERIFY_BUDGET) {
                        Ok(exited) => log::info!("[qio] 旧后端进程树已结束：{exited:?}"),
                        Err(StopFailure { detail, survivors }) => {
                            return Err(format!(
                                "旧后端进程树没有结束（{detail}，幸存 {survivors:?}）"
                            ))
                        }
                    }
                }
            }
        }
        Ok(())
    }

    /// 取出本次重置要核验的旧后端身份：新记录直接给，旧记录用 lease 补足。
    fn reset_backend_identity(
        &self,
        journal: &reset::ResetJournal,
        data_dir: &Path,
        install_dir: Option<&Path>,
    ) -> Result<Option<reset::ResetBackendIdentity>, String> {
        if let Some(identity) = journal.backend_identity.as_ref() {
            return Ok(Some(identity.clone()));
        }
        let Some(pid) = journal.backend_pid else {
            return Ok(None);
        };
        // 旧记录只记了 pid：用 lease 里保存的三要素补足身份（只是 pid 相同不算）。
        if let Some(install) = install_dir {
            if let Some(lease) = ownership::lease_for_backend_pid(install, pid) {
                log::info!(
                    "[qio] 重置：旧记录只有 pid {pid}，已用 lease（shell pid {}）补足可核验身份",
                    lease.shell.pid
                );
                return Ok(Some(reset::backend_identity_from_lease(&lease, data_dir)));
            }
        }
        // 没有能证明归属的 lease：只有「这个 pid 上确实没有进程」时才可以不核验；
        // 否则一律暂停 —— 绝不凭一个可能被复用的 pid 结束进程。
        match ownership::probe_process_presence(pid) {
            ownership::ProcessPresence::Missing => {
                log::info!("[qio] 重置：旧记录里的 pid {pid} 已经没有进程，按旧后端已退出处理");
                Ok(None)
            }
            ownership::ProcessPresence::Present => Err(format!(
                "重置记录里只有旧后端 pid {pid}，找不到能证明归属的 lease，无法确认它就是本次重置的后端；已暂停清理"
            )),
            ownership::ProcessPresence::Unreadable(detail) => Err(format!(
                "无法核验重置记录里的旧后端（pid {pid}）：{detail}；已暂停清理"
            )),
        }
    }

    fn fail_reset(
        &self,
        app: &tauri::AppHandle,
        path: &Path,
        journal: &mut reset::ResetJournal,
        stage: &str,
        detail: &str,
    ) -> ResetStartResult {
        reset::touch(journal, reset::STATE_FAILED, stage, detail);
        if let Err(err) = reset::write_journal_at(path, journal) {
            log::error!("[qio] 重置进度写入失败：{err}");
        }
        send_reset_progress(app, reset::STATE_FAILED, stage, detail);
        log::warn!("[qio] 重置停在阶段 {stage}：{detail}");
        ResetStartResult {
            started: true,
            already: false,
            ok: false,
            preflight: false,
            status: reset::status_from(Some(journal)),
            detail: detail.to_string(),
        }
    }

    /// 通过现有单实例重启交接拉起新进程；新进程在建窗之前清理 WebView 持久状态。
    fn relaunch_for_reset(&self, app: &tauri::AppHandle) -> Result<(), String> {
        let armed = single_instance::arm_relaunch_handoff();
        log::info!("[qio] 重置重启：交接事件置位={armed}");
        let pid = reset::spawn_relaunch()?;
        log::info!("[qio] 已拉起重置后的新进程 pid {pid}；本进程退出以释放 WebView/数据库句柄");
        self.cleanup_instance_records();
        exit_app(self, app, 0);
        Ok(())
    }

    /// 真正执行重置。只有失败/被拒绝时返回；成功会退出并重启应用。
    fn run_reset(self: &Arc<Self>, app: &tauri::AppHandle) -> Result<ResetStartResult, String> {
        if self.reset_running.swap(true, Ordering::SeqCst) {
            let status = self.reset_status();
            return Ok(ResetStartResult {
                started: false,
                already: true,
                ok: true,
                preflight: false,
                status,
                detail: "重置已经在进行中".to_string(),
            });
        }
        struct ResetRunningGuard<'a>(&'a AtomicBool);
        impl Drop for ResetRunningGuard<'_> {
            fn drop(&mut self) {
                self.0.store(false, Ordering::SeqCst);
            }
        }
        let _guard = ResetRunningGuard(&self.reset_running);

        let path = reset::journal_path(&data_dir());
        let existing = reset::read_journal_at(&path)?;
        let had_pending = matches!(&existing, Some(item) if item.state != reset::STATE_COMPLETE);
        let mut journal = match existing {
            Some(item) if item.state != reset::STATE_COMPLETE => item,
            _ => reset::new_journal(reset::STAGE_PRECHECK, "准备重置 QIO"),
        };

        // 已经完成文件清理、只差 WebView 状态：当前进程正占用它，重启后交给新进程在建窗前清理。
        //
        // P1：重启前再核对一次范围。不一致就停在这里 —— 不重启、不删任何目录，显示
        // 「重置尚未完成」+ 具体原因；否则新进程会在启动阶段再撞一次，用户只看到反复重启。
        if journal.stage == reset::STAGE_RESTART || journal.stage == reset::STAGE_WEBVIEW {
            if let Err(detail) = self.verify_webview_stage(&mut journal, app) {
                return Ok(self.fail_reset(
                    app,
                    &path,
                    &mut journal,
                    reset::STAGE_WEBVIEW,
                    &detail,
                ));
            }
            reset::touch(
                &mut journal,
                reset::STATE_RUNNING,
                reset::STAGE_RESTART,
                "正在重启以完成 WebView 状态清理",
            );
            reset::write_journal_at(&path, &journal)?;
            send_reset_progress(
                app,
                reset::STATE_RUNNING,
                reset::STAGE_RESTART,
                "正在重启以完成 WebView 状态清理",
            );
            self.relaunch_for_reset(app)?;
            return Ok(ResetStartResult {
                started: true,
                already: false,
                ok: true,
                preflight: false,
                status: self.reset_status(),
                detail: "正在重启应用".to_string(),
            });
        }

        let preflight_failure = |detail: String| ResetStartResult {
            started: false,
            already: false,
            ok: false,
            preflight: true,
            status: reset::status_from(None),
            detail,
        };

        // **首个不可逆动作之前**解析并校验完整清理范围。失败时：
        // - 首次确认：不写进度、不动凭据/文件，关闭弹窗后原应用继续可用；
        // - 中途恢复：暂停清理并写入失败原因，不按新路径删另一份数据。
        let targets = match self.reset_targets() {
            Ok(value) => value,
            Err(detail) => {
                if had_pending {
                    return Ok(self.fail_reset(
                        app,
                        &path,
                        &mut journal,
                        reset::STAGE_PRECHECK,
                        &detail,
                    ));
                }
                return Ok(preflight_failure(detail));
            }
        };
        let scope = targets.scope();
        if had_pending {
            if let Err(detail) = reset::verify_scope(&journal, &scope) {
                return Ok(self.fail_reset(
                    app,
                    &path,
                    &mut journal,
                    reset::STAGE_PRECHECK,
                    &detail,
                ));
            }
        }
        if let Err(detail) = reset::preflight_targets(&targets) {
            if had_pending {
                return Ok(self.fail_reset(
                    app,
                    &path,
                    &mut journal,
                    reset::STAGE_PRECHECK,
                    &detail,
                ));
            }
            return Ok(preflight_failure(detail));
        }

        let original_stage = journal.stage.clone();
        if !had_pending {
            journal = reset::new_journal(reset::STAGE_STOPPING, "开始重置 QIO");
        }
        journal.scope = Some(scope);
        // 旧后端身份：除 pid 外还要记创建时间与映像路径，恢复时才能证明「还是那个进程」。
        // 读不到身份就不写身份（恢复时按 lease 补足/停下来），绝不写一份没法核验的记录。
        if let Some(pid) = self.backend_pid() {
            journal.backend_pid = Some(pid);
            match reset::backend_identity_of(pid, &data_dir()) {
                Ok(identity) => journal.backend_identity = Some(identity),
                Err(err) => {
                    log::warn!(
                        "[qio] 重置：读不到旧后端（pid {pid}）的可核验身份，恢复时将按 lease 补足：{err}"
                    );
                    journal.backend_identity = None;
                }
            }
        }

        // 进度先落盘，再关闭正常业务写入入口；从这一刻起才进入「待恢复」的重置状态。
        reset::touch(
            &mut journal,
            reset::STATE_RUNNING,
            reset::STAGE_STOPPING,
            "正在结束后台任务与子进程",
        );
        reset::write_journal_at(&path, &journal)?;
        send_reset_progress(
            app,
            reset::STATE_RUNNING,
            reset::STAGE_STOPPING,
            "正在结束后台任务与子进程",
        );
        self.begin_reset_gate()?;

        // 先停后端与记录里的旧进程树，等文件句柄释放后再动凭据/文件。
        if let Err(detail) = self.stop_backend_for_reset(&journal) {
            return Ok(self.fail_reset(
                app,
                &path,
                &mut journal,
                reset::STAGE_STOPPING,
                &detail,
            ));
        }

        // 凭据阶段只需读旧数据库：用独立最小进程处理系统凭据，不启动正常后端。
        let need_credentials =
            !(had_pending && original_stage == reset::STAGE_FILES);
        if need_credentials {
            reset::touch(
                &mut journal,
                reset::STATE_RUNNING,
                reset::STAGE_CREDENTIALS,
                "正在清除系统凭据",
            );
            reset::write_journal_at(&path, &journal)?;
            send_reset_progress(
                app,
                reset::STATE_RUNNING,
                reset::STAGE_CREDENTIALS,
                "正在清除系统凭据",
            );
            if let Err(detail) = self.purge_credentials_without_backend() {
                return Ok(self.fail_reset(
                    app,
                    &path,
                    &mut journal,
                    reset::STAGE_CREDENTIALS,
                    &detail,
                ));
            }
        }

        // 文件与本地数据（WebView 目录留给重启后的新进程清理）。
        reset::touch(
            &mut journal,
            reset::STATE_RUNNING,
            reset::STAGE_FILES,
            "正在清理本机数据",
        );
        reset::write_journal_at(&path, &journal)?;
        send_reset_progress(
            app,
            reset::STATE_RUNNING,
            reset::STAGE_FILES,
            "正在清理本机数据",
        );
        if let Err(detail) = reset::cleanup_files(&targets) {
            return Ok(self.fail_reset(
                app,
                &path,
                &mut journal,
                reset::STAGE_FILES,
                &format!("{detail}；请关闭其它占用文件的程序后重试"),
            ));
        }

        // WebView 持久状态需要旧进程退出后才能删：交给重启后的新进程在建窗前完成。
        reset::touch(
            &mut journal,
            reset::STATE_RUNNING,
            reset::STAGE_RESTART,
            "正在重启以清理 WebView 状态",
        );
        reset::write_journal_at(&path, &journal)?;
        send_reset_progress(
            app,
            reset::STATE_RUNNING,
            reset::STAGE_RESTART,
            "正在重启以清理 WebView 状态",
        );
        if let Err(detail) = self.relaunch_for_reset(app) {
            return Ok(self.fail_reset(
                app,
                &path,
                &mut journal,
                reset::STAGE_RESTART,
                &detail,
            ));
        }
        Ok(ResetStartResult {
            started: true,
            already: false,
            ok: true,
            preflight: false,
            status: self.reset_status(),
            detail: "正在重启应用".to_string(),
        })
    }

    /// 当前重置状态（启动时发现的未完成状态优先，其次读进度文件）。
    fn reset_status(&self) -> reset::ResetStatus {
        if let Some(status) = lock(&self.startup_reset).clone() {
            if status.pending {
                return status;
            }
        }
        match reset::read_journal_at(&reset::journal_path(&data_dir())) {
            Ok(Some(journal)) => reset::status_from(Some(&journal)),
            Ok(None) => reset::status_from(None),
            Err(err) => reset::ResetStatus {
                pending: true,
                state: reset::STATE_FAILED.to_string(),
                stage: String::new(),
                stage_label: "重置进度不可读".to_string(),
                detail: err,
                can_retry: true,
            },
        }
    }
}

fn send_reset_progress(
    app: &tauri::AppHandle,
    state: &str,
    stage: &str,
    detail: &str,
) {
    let label = reset::label_for(stage);
    let _ = app.emit(
        "qio://reset-progress",
        serde_json::json!({
            "state": state,
            "stage": stage,
            "stageLabel": label,
            "detail": reset::clean_text(detail),
        }),
    );
}

/// 收掉本次启动/恢复的后台（job 优先，否则按 pid 结束整棵树）。
fn terminate_runtime_backend(runtime: &ShellRuntime) -> bool {
    let pid = runtime.backend_pid();
    match (pid, runtime.job.as_deref()) {
        (Some(_), Some(job)) if runtime.job_active.load(Ordering::SeqCst) => job.terminate(),
        (Some(pid), _) => {
            #[cfg(windows)]
            {
                ownership::kill_tree_by_pid(pid)
            }
            #[cfg(not(windows))]
            {
                let _ = pid;
                false
            }
        }
        (None, _) => false,
    }
}

/// 后端根本起不来时的统一处置：留原因 → 收后台 → 让用户看到 → 退出码 1。
///
/// 旧行为是 setup 里 `?` 直接失败 → `Builder::build().expect()` panic；这里保持
/// 「进程退出 + 原因可见」，但不再把失败藏在 panic 里。
fn fatal_backend_start_failure(reason: &str, runtime: &ShellRuntime) -> ! {
    let detail = format!(
        "QIO-BACKEND-START-FAILED\n原因：{reason}\n\
         处理：本次启动没有可用的后端，已终止后台并以退出码 1 结束。"
    );
    log::error!("[qio] {detail}");
    let written = report_startup_error(&detail);
    let killed = terminate_runtime_backend(runtime);
    let where_text = match &written {
        Some(path) => format!("原因已写入：{}", path.display()),
        None => "原因写盘失败，见 stderr".to_string(),
    };
    let killed_text = if killed {
        "已终止本次启动的后台进程。"
    } else {
        "没有需要终止的后台进程（或终止失败）。"
    };
    let text = format!("QIO 的后端没有启动起来，应用无法工作。\n\n原因：{reason}\n{killed_text}\n{where_text}");
    show_startup_error_dialog(&text);
    std::process::exit(1)
}

fn backend_launch(
    app: &tauri::AppHandle,
    port: u16,
    token_path: &PathBuf,
    models_dir: Option<PathBuf>,
    python_dir: Option<PathBuf>,
) -> Result<CommandChild, String> {
    let port = port.to_string();
    let token_path = token_path.to_string_lossy().to_string();
    let user_data_dir = data_dir().to_string_lossy().to_string();
    let models_env = models_dir.map(|dir| dir.to_string_lossy().to_string());
    // 自带 Python 运行时：只在**真的存在**时传，避免给后端一个不可用的目录。
    // 后端只认 QIO_PYTHON（显式指定，优先级最高）→ QIO_BUNDLED_PYTHON_DIR → 本机解释器。
    let python_env = python_dir.map(|dir| dir.to_string_lossy().to_string());
    if cfg!(debug_assertions) {
        // Repo layout: frontend/src-tauri -> ../../backend
        let backend_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("backend");
        let python = std::env::var("PYTHON").unwrap_or_else(|_| "python".to_string());
        // 用 `-m agent.main` 而不是 `uvicorn ... --factory`：退出收尾（R9 §11）需要
        // 后端入口持有 uvicorn Server 句柄，收尾完成后才能真正优雅停下 —— 工厂模式
        // 拿不到句柄，开发态就测不了「后端自己退出、壳按 pid 核验」这条真实路径。
        let (mut rx, child) = app
            .shell()
            .command(python)
            .args(["-m", "agent.main"])
            .current_dir(backend_dir.clone())
            .env("PYTHONPATH", backend_dir.join("src"))
            .env("QIO_HOST", "127.0.0.1")
            .env("QIO_PORT", port.clone())
            // 大写：后端 logging.basicConfig 只认级别名（小写 "warning" 会让后端启动即崩）。
            .env("QIO_LOG", "WARNING")
            .env("QIO_SESSION_TOKEN_FILE", token_path.clone())
            // 数据目录显式传入：壳与后端必须算同一个目录（内置模型就放在它下面）
            .env("QIO_DATA_DIR", user_data_dir.clone())
            .envs(models_env.clone().map(|dir| ("QIO_MODELS_DIR", dir)))
            .envs(python_env.clone().map(|dir| ("QIO_BUNDLED_PYTHON_DIR", dir)))
            // 壳为了「直连」判定把 NO_PROXY 固定成 *（见 updater_net::install_direct_fallback_guard）。
            // 那是**壳自己**的更新策略，不能泄漏给后端：后端/工具链自己的 HTTP 客户端
            // 该按用户环境走代理，就还按用户环境走。
            .env("NO_PROXY", "")
            .env("no_proxy", "")
            .spawn()
            .map_err(|e| format!("failed to start backend: {e}"))?;
        tauri::async_runtime::spawn(async move {
            while rx.recv().await.is_some() {}
        });
        Ok(child)
    } else {
        let (mut rx, child) = app
            .shell()
            .sidecar("qio-backend")
            .map_err(|e| format!("sidecar setup failed: {e}"))?
            .env("QIO_HOST", "127.0.0.1")
            .env("QIO_PORT", port.clone())
            .env("QIO_SESSION_TOKEN_FILE", token_path.clone())
            .env("QIO_DATA_DIR", user_data_dir.clone())
            .envs(models_env.clone().map(|dir| ("QIO_MODELS_DIR", dir)))
            .envs(python_env.clone().map(|dir| ("QIO_BUNDLED_PYTHON_DIR", dir)))
            // 同 debug 分支：壳的 NO_PROXY=* 只是壳的更新策略，不泄漏给后端。
            .env("NO_PROXY", "")
            .env("no_proxy", "")
            .spawn()
            .map_err(|e| format!("sidecar spawn failed: {e}"))?;
        tauri::async_runtime::spawn(async move {
            while rx.recv().await.is_some() {}
        });
        Ok(child)
    }
}

/// 写「本安装实例」的所有权记录（安装目录 = 外壳 exe 所在目录）。
///
/// 只有 release 构建（安装态）才写：开发态的实例不能成为某个安装实例的清理目标
/// （计划 1.1 的硬约束）。写失败**不阻塞启动**：宁可没有记录（卸载器就"宁可不杀"），
/// 也不要让应用起不来。
///
/// shell_pid 传的是外壳**主进程自己**（std::process::id()），创建时间由
/// ownership 用 GetProcessTimes 读出来 —— 不是任何子进程的创建时间。
/// 启动期致命问题（目前只有一种：写不下归属记录）的**稳定标记**。
/// 卸载验证脚本按这一行 grep 原因；不要改它，改了要同步改脚本与文档。
const LEASE_ERROR_MARKER: &str = "QIO-LEASE-WRITE-FAILED";

/// 把启动期致命原因写到**不依赖日志插件**的地方：数据目录 → 安装目录 → stderr。
///
/// 为什么不能只写日志：日志插件本身可能初始化失败（2026-10-03 实测：安装态下
/// `failed to initialize plugin log: 拒绝访问 (os error 5)`），那时日志里一个字都没有，
/// 用户和排查者都只能看到"双击没反应"。
fn report_startup_error(detail: &str) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = vec![data_dir().join("qio-startup-error.txt")];
    if let Some(dir) = ownership::shell_install_dir() {
        candidates.push(dir.join("qio-startup-error.txt"));
    }
    for path in candidates {
        if std::fs::write(&path, detail.as_bytes()).is_ok() {
            return Some(path);
        }
    }
    eprintln!("[qio] {detail}");
    None
}

/// GUI 下把原因摆到用户面前（没有控制台可看）。`QIO_STARTUP_ERROR_DIALOG=0` 关掉它 ——
/// 无人值守/自动化环境需要进程可预期地退出，而不是停在一个模态框上等点击。
#[cfg(windows)]
fn show_startup_error_dialog(text: &str) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK, MB_SETFOREGROUND};
    if std::env::var("QIO_STARTUP_ERROR_DIALOG").ok().as_deref() == Some("0") {
        return;
    }
    let mut wide: Vec<u16> = text.encode_utf16().collect();
    wide.push(0);
    let mut title: Vec<u16> = "QIO 启动失败".encode_utf16().collect();
    title.push(0);
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            wide.as_ptr(),
            title.as_ptr(),
            MB_OK | MB_ICONERROR | MB_SETFOREGROUND,
        );
    }
}

#[cfg(not(windows))]
fn show_startup_error_dialog(text: &str) {
    eprintln!("[qio] {text}");
}

/// 写不下归属记录时的统一处理（fail-closed）：
///   1. 留下**明确原因**（数据目录 → 安装目录 → stderr，不依赖日志插件）；
///   2. **收掉已经启动的后台**：job 优先（一次收整棵树），否则按 pid 结束进程树；
///   3. 让用户看到原因（`QIO_STARTUP_ERROR_DIALOG=0` 可关）；
///   4. 以 1 退出 —— 绝不带着「后台在跑、卸载器却认不出归属」的状态继续运行。
///
/// 为什么是退出而不是"继续跑但没有记录"：那条路的终点是卸载时宁可不杀 → 安装目录删不干净，
/// 用户看到的是"卸载失败"，而且没有任何线索指向真正的原因（2026-10-03 用户明确要求堵掉）。
fn fatal_lease_failure(
    reason: &str,
    backend_pid: u32,
    job: Option<&backend_job::BackendJob>,
    child: Option<tauri_plugin_shell::process::CommandChild>,
) -> ! {
    let _ = &child; // 非 Windows 才用得到（那里没有 job 兜底）
    let detail = format!(
        "{LEASE_ERROR_MARKER}\n原因：{reason}\n后台 pid：{backend_pid}\n\
         处理：已终止本次启动的后台进程，并以退出码 1 结束（不留无归属的后台）。"
    );
    log::error!("[qio] {detail}");
    let written = report_startup_error(&detail);
    let killed = match job {
        Some(job) => job.terminate(),
        None => {
            #[cfg(windows)]
            {
                ownership::kill_tree_by_pid(backend_pid)
            }
            #[cfg(not(windows))]
            {
                // CommandChild::kill(self) 是按值消费，这里必须 move（Linux 上编译才过）。
                match child {
                    Some(c) => c.kill().is_ok(),
                    None => false,
                }
            }
        }
    };
    let where_text = match &written {
        Some(path) => format!("原因已写入：{}", path.display()),
        None => "原因写盘失败，见 stderr".to_string(),
    };
    let killed_text = if killed {
        "已终止本次启动的后台进程。"
    } else {
        "终止后台进程失败 —— 请手动结束它，再重新启动 QIO。"
    };
    let text = format!(
        "QIO 无法记录本次安装的所有权信息，已停止启动。\n\n原因：{reason}\n{killed_text}\n{where_text}\n\n\
         常见原因：安装目录不可写（杀毒软件/权限）。修好后重试即可。"
    );
    show_startup_error_dialog(&text);
    std::process::exit(1)
}

/// 写「本安装实例」的所有权记录（安装目录 = 外壳 exe 所在目录）。
///
/// 按实例区分（2026-10-05 §7 修复）：
/// * **权威记录** = `sidecar.lease.<shell_pid>.json`（本实例自己一份，别人覆盖不到，
///   退出时也只删这一份）；
/// * 另外写一份旧版单文件名的**兼容镜像**（NSIS 卸载钩子、e2e 脚本、老帮助程序都认它），
///   但如果这个名字已被**另一个还活着的实例**占着就不覆盖（否则又退回"后写覆盖先写"）。
/// * 旧版文件名写不下（安装目录不可写 / 被预建成目录）**仍然按"归属记录写不下"处理**：
///   这是既有的 fail-closed 语义，也是验证脚本构造真实失败路径的方式，不许改成忽略。
fn write_install_lease(shell_pid: u32, backend_pid: u32) -> Result<PathBuf, String> {
    if cfg!(debug_assertions) {
        log::info!("[qio] 开发态（debug 构建）不写 sidecar lease");
        // 开发态不是失败：调用方按 Ok 处理，只是不记路径（见 setup 里的 Debug 分支）。
        return Err("开发态（debug 构建）不写 lease".to_string());
    }
    let install_dir = ownership::shell_install_dir()
        .ok_or_else(|| "拿不到外壳 exe 所在目录，无法确定安装目录".to_string())?;
    let lease = ownership::lease_for_current_processes(&install_dir, shell_pid, backend_pid, None)
        .map_err(|err| format!("读进程身份失败：{err}"))?;
    let path = ownership::write_instance_lease(&install_dir, &lease)
        .map_err(|err| format!("写本实例记录失败：{err}"))?;
    match ownership::write_legacy_mirror(&install_dir, &lease) {
        Ok(Some(mirror)) => log::info!(
            "[qio] 已写 sidecar lease：shell pid {shell_pid} / backend pid {backend_pid} → {}（兼容镜像 {}）",
            path.display(),
            mirror.display()
        ),
        Ok(None) => log::info!(
            "[qio] 已写 sidecar lease：shell pid {shell_pid} / backend pid {backend_pid} → {}（旧版镜像已被另一个活实例占用，未覆盖）",
            path.display()
        ),
        Err(err) => return Err(format!("写旧版 lease 镜像失败：{err}")),
    }
    Ok(path)
}

/// 安装实例记录的**诊断**（全机单实例锁已保证只有一个活动实例；这里不再承担互斥职责）。
///
/// 保留它的原因：安装目录里可能残留**已退出实例**的记录（强杀/旧版本），清理掉能让
/// 卸载器/排查看到干净的事实；同时把「本目录发现别的实例记录」如实写进日志（诊断用，
/// 不阻断、不覆盖别人的记录）。
fn note_and_prune_instances(install_dir: &Path, own_shell_pid: u32) {
    let removed = ownership::prune_dead_instance_leases(install_dir);
    if !removed.is_empty() {
        log::info!(
            "[qio] 清掉 {} 份已退出实例留下的所有权记录",
            removed.len()
        );
    }
    let others = ownership::live_instances(install_dir, own_shell_pid);
    if !others.is_empty() {
        let listed: Vec<String> = others
            .iter()
            .map(|candidate| {
                format!(
                    "shell pid {}（{}）",
                    candidate.lease.shell.pid,
                    candidate
                        .path
                        .file_name()
                        .map(|name| name.to_string_lossy().to_string())
                        .unwrap_or_default()
                )
            })
            .collect();
        log::info!(
            "[qio] 诊断：同一安装目录发现 {} 个其它实例记录：{}；\
             全机单实例锁已保证本机只有一个活动实例（这些是已退出实例的残留记录，\
             或升级前旧版本留下的进程）",
            listed.len(),
            listed.join("、")
        );
    }
}

/// 启动准备（全部在后台线程/任务里）：代理探测 → 模型准备 → 拉起后端。
///
/// 窗口先可用（可拖动 / 缩放 / 关闭）：setup 只做日志与状态注册，耗时工作不占主线程。
/// 只有**真实依赖**被保留顺序：模型目录 → 后端启动 → job 指派 → 归属记录。
fn start_backend_in_background(app: tauri::AppHandle, runtime: Arc<ShellRuntime>) {
    // 1) 代理探测：与后端启动**无关**，不作为后端启动的前置条件（改代理也不用重启后端）
    tauri::async_runtime::spawn_blocking(move || {
        let file = std::fs::read_to_string(data_dir().join("updater-proxy.txt")).ok();
        let started = Instant::now();
        let plan = resolve_updater_proxy(file);
        let summary = format!("{}（{}）", plan.source.label(), plan.detail);
        log::info!(
            "[qio] 启动期代理探测完成：{summary}，耗时 {}ms",
            started.elapsed().as_millis()
        );
    });

    tauri::async_runtime::spawn(async move {
        let t_start = Instant::now();
        // 2) 内置模型 + 自带 Python 运行时：真实依赖（后端启动要用这两个目录）
        let app_for_prepare = app.clone();
        let runtime_for_prepare = Arc::clone(&runtime);
        let models_ms = tauri::async_runtime::spawn_blocking(move || {
            let started = Instant::now();
            let models = prepare_models(&app_for_prepare);
            let elapsed = started.elapsed().as_millis();
            let python = bundled_python_dir(&app_for_prepare);
            *lock(&runtime_for_prepare.models_dir) = models;
            *lock(&runtime_for_prepare.python_dir) = python;
            elapsed
        })
        .await
        .unwrap_or(0);
        log::info!("[qio] 启动准备：内置模型 {models_ms}ms（在后台线程完成，不占窗口主线程）");

        // 3) 拉起后端：spawn → job 指派 → 归属记录的顺序固定在 launch_backend_locked 里
        let app_for_launch = app.clone();
        let runtime_for_launch = Arc::clone(&runtime);
        let t_backend = Instant::now();
        let outcome = tauri::async_runtime::spawn_blocking(move || {
            runtime_for_launch.launch_backend_at_startup(&app_for_launch)
        })
        .await;
        match outcome {
            Ok(Ok(())) => {
                if let Some(pid) = runtime.backend_pid() {
                    log::info!(
                        "[qio] 后端已拉起：pid {pid}（拉起 {}ms / 启动合计 {}ms）",
                        t_backend.elapsed().as_millis(),
                        t_start.elapsed().as_millis()
                    );
                } else {
                    log::info!("[qio] 外壳在启动准备期间退出：本次没有拉起后端");
                }
            }
            Ok(Err(LaunchFailure::Spawn(reason))) => fatal_backend_start_failure(&reason, &runtime),
            Ok(Err(LaunchFailure::Lease { reason, pid })) => {
                // 归属记录写不下（fail-closed 已经收掉了后台）：与旧行为一致 —— 停下启动
                fatal_lease_failure(&reason, pid, runtime.job.as_deref(), None);
            }
            Err(join_error) => fatal_backend_start_failure(
                &format!("启动任务失败：{join_error}"),
                &runtime,
            ),
        }
    });
}

/// 进程真正退出时的兜底收尾（RunEvent::Exit）。
///
/// **只在后端已被核验停止时**才清理本实例记录（交互退出 verified、重置/更新准备已验证、
/// 或从未拉起后端）。准备中/关闭中/失败/强制后仍有幸存时，记录是「本实例可能还有后台进程」
/// 的唯一事实源，必须保留 —— 绝不把未确认当干净退出；也不在这里抢杀/中断后端（退出任务
/// 自己按预算收尾，Job Object 句柄随进程消失兜底）。
fn shutdown_runtime(runtime: &ShellRuntime) {
    runtime.quitting.store(true, Ordering::SeqCst);
    let verified = runtime.backend_verified_stopped.load(Ordering::SeqCst);
    if !verified {
        log::warn!(
            "[qio] 进程退出时后端未经核验停止（quit state={}）：保留本实例记录不清理，不当作干净退出",
            runtime.quits.state().label()
        );
        return;
    }
    // 已核验：收掉旧 child 句柄（进程应已退出；不再 taskkill，避免对已退出的 pid 做无效动作）。
    runtime.clear_backend_child();
    // 记录是「本安装实例还活着」的事实源：只删**自己那一份**（+ 旧版镜像里记的正是自己时
    // 才删镜像）。别人的记录一律不动（2026-10-05 §7 缺陷）。重复清理幂等。
    runtime.cleanup_instance_records();
}

/// 关闭行为 sidecar 文件名（后端在 PUT /api/settings/ui 成功后原子写入 data_dir 下）。
const CLOSE_BEHAVIOR_SIDECAR_FILE: &str = "ui-close-behavior";

/// 独立失效标记文件名：与 sidecar 同目录（后端 `UI_CLOSE_BEHAVIOR_INVALID_FILE`）。
///
/// JSON 协议（必须与 backend/src/agent/api/server.py 保持一致）：
/// `{"version":1,"sha256":"<旧 sidecar 原始字节 sha256 或 *>","created_at":<unix 秒>,"reason":"..."}`。
/// 标记存在且 sha256 命中当前 sidecar 原始字节（或为 `*` 通配）时，该 sidecar 不可信任；
/// 标记损坏/不可读/字段非法时同样保守视为命中（宁可不信任旧值）。
/// 失效标记由后端写入（不依赖 os.replace），壳只读；成功写入或 GET 修复后由后端清理。
/// 标记不依赖 wall clock、没有过期时间：残留标记只可能命中相同旧内容，最多多一次后端回读。
const CLOSE_BEHAVIOR_INVALID_FILE: &str = "ui-close-behavior.invalid";

/// sidecar 新鲜度 TTL：7 天，必须与后端 `UI_CLOSE_BEHAVIOR_TTL_SECONDS` 一致。
///
/// 过期 sidecar 不再被信任（回退后端确认）；正常写入/GET 修复都会刷新 mtime。
/// 时钟策略：mtime 晚于当前时间（时钟回拨/未来时间戳）无法证明新鲜，按无效处理，
/// 不把未来时间戳当作“永久新鲜”。失效标记不依赖时钟，也不随 TTL 过期。
const CLOSE_BEHAVIOR_SIDECAR_TTL: Duration = Duration::from_secs(7 * 24 * 60 * 60);

/// 归一化并校验关闭行为取值（ask / tray / quit）；非法值返回 None。
fn parse_close_behavior(raw: &str) -> Option<String> {
    let value = raw.trim().to_ascii_lowercase();
    if value == "ask" || value == "tray" || value == "quit" {
        Some(value)
    } else {
        None
    }
}

/// 由 sidecar 路径推出同目录失效标记路径（`<name>.invalid`），与后端命名一致。
fn close_behavior_invalidator_path(sidecar_path: &Path) -> PathBuf {
    match sidecar_path.file_name() {
        Some(name) => {
            let mut invalid_name = name.to_os_string();
            invalid_name.push(".invalid");
            sidecar_path.with_file_name(invalid_name)
        }
        None => PathBuf::from(CLOSE_BEHAVIOR_INVALID_FILE),
    }
}

fn close_behavior_sha256_hex(raw: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    format!("{:x}", Sha256::digest(raw))
}

/// 失效标记是否命中当前 sidecar 原始字节。
///
/// 标记缺失 = 未命中；标记损坏/不可读/字段非法 = 保守命中（返回 true），调用方不得再
/// 信任 sidecar。标记按“旧 sidecar 原始字节 sha256”精确命中，或 `*` 通配命中。
fn close_behavior_sidecar_invalidated(sidecar_path: &Path, raw: &[u8]) -> bool {
    let marker_path = close_behavior_invalidator_path(sidecar_path);
    let marker_bytes = match std::fs::read(&marker_path) {
        Ok(bytes) => bytes,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return false,
        Err(err) => {
            log::warn!(
                "[qio] 读取关闭行为失效标记失败（{}）：{err}；保守视为已失效",
                marker_path.display()
            );
            return true;
        }
    };
    let marker: serde_json::Value = match serde_json::from_slice(&marker_bytes) {
        Ok(value) => value,
        Err(err) => {
            log::warn!(
                "[qio] 关闭行为失效标记损坏（{}）：{err}；保守视为已失效",
                marker_path.display()
            );
            return true;
        }
    };
    match marker.get("sha256").and_then(|value| value.as_str()) {
        Some("*") => true,
        Some(expected)
            if expected.len() == 64 && expected.chars().all(|c| c.is_ascii_hexdigit()) =>
        {
            close_behavior_sha256_hex(raw).eq_ignore_ascii_case(expected)
        }
        _ => {
            log::warn!(
                "[qio] 关闭行为失效标记缺少合法 sha256（{}）：保守视为已失效",
                marker_path.display()
            );
            true
        }
    }
}

/// sidecar 是否仍在 TTL 内。mtime 读不到/晚于 now 都视为无法确认新鲜度（无效）。
fn close_behavior_sidecar_is_fresh(path: &Path, now: SystemTime, ttl: Duration) -> bool {
    let mtime = match std::fs::metadata(path).and_then(|meta| meta.modified()) {
        Ok(mtime) => mtime,
        Err(err) => {
            log::warn!(
                "[qio] 读取关闭行为 sidecar 修改时间失败（{}）：{err}；视为已过期",
                path.display()
            );
            return false;
        }
    };
    let age = match now.duration_since(mtime) {
        Ok(age) => age,
        Err(_) => {
            log::warn!(
                "[qio] 关闭行为 sidecar 修改时间晚于当前时钟（{}）：无法确认新鲜度，视为已过期",
                path.display()
            );
            return false;
        }
    };
    age <= ttl
}

/// 读取并校验 `<data_dir>/ui-close-behavior` sidecar（后端设置变更的即时同步通道）。
///
/// 只做小文件读取、不发 HTTP。以下任一情况都返回 None（调用方回退后端，不得回退旧缓存）：
/// 文件缺失/不可读、内容非法、mtime 超出 7 天 TTL、被独立失效标记命中。
/// 正常有效 sidecar 不触发后端 HTTP（快速路径）。
fn read_close_behavior_sidecar_at(path: &Path) -> Option<String> {
    read_close_behavior_sidecar_at_with(path, SystemTime::now(), CLOSE_BEHAVIOR_SIDECAR_TTL)
}

/// 可注入 now/ttl 的纯读取版本（测试 TTL/时钟边界；真实调用走上面的 now）。
fn read_close_behavior_sidecar_at_with(
    path: &Path,
    now: SystemTime,
    ttl: Duration,
) -> Option<String> {
    let raw = match std::fs::read(path) {
        Ok(raw) => raw,
        Err(err) => {
            if err.kind() != std::io::ErrorKind::NotFound {
                log::warn!(
                    "[qio] 读取关闭行为 sidecar 失败（{}）：{err}；回退后端设置",
                    path.display()
                );
            }
            return None;
        }
    };
    let text = match std::str::from_utf8(&raw) {
        Ok(text) => text,
        Err(err) => {
            log::warn!(
                "[qio] 关闭行为 sidecar 不是合法 UTF-8（{}）：{err}；忽略并回退后端设置",
                path.display()
            );
            return None;
        }
    };
    let value = match parse_close_behavior(text) {
        Some(value) => value,
        None => {
            log::warn!(
                "[qio] 关闭行为 sidecar 取值非法（{text:?}）：忽略并回退后端设置"
            );
            return None;
        }
    };
    if close_behavior_sidecar_invalidated(path, &raw) {
        log::warn!(
            "[qio] 关闭行为 sidecar 被失效标记命中（{}）：忽略旧值，回退后端设置",
            path.display()
        );
        return None;
    }
    if !close_behavior_sidecar_is_fresh(path, now, ttl) {
        log::warn!(
            "[qio] 关闭行为 sidecar 已过期（{}）：忽略旧值，回退后端设置",
            path.display()
        );
        return None;
    }
    Some(value)
}

fn read_close_behavior_sidecar() -> Option<String> {
    read_close_behavior_sidecar_at(&data_dir().join(CLOSE_BEHAVIOR_SIDECAR_FILE))
}

/// 关闭行为解析的纯逻辑：环境覆盖 > 有效 sidecar（与前端缓存不冲突）> 后端设置 > ask。
///
/// 规则：
/// * 环境覆盖（真机脚本）永远优先，不读 sidecar/缓存/HTTP。
/// * sidecar 已由 `read_close_behavior_sidecar_at` 校验（存在、内容合法、未过期、未被失效
///   标记命中）。它有效且前端缓存缺失或一致时直接采用，**不调用** `read_backend`。
/// * 前端缓存与有效 sidecar 同时存在且值不同 = 前后端冲突：两边都可能旧，必须回退后端确认。
/// * sidecar 缺失/损坏/过期/被失效标记命中（参数为 None）或冲突：回退后端；后端也不可达
///   时返回 ask。**不回退旧缓存**——旧缓存无法证明自己比无效 sidecar 新。
/// * 缓存单独存在、sidecar 缺失时不单独信任缓存（同样回退后端）。
fn resolve_close_behavior_order(
    override_value: Option<String>,
    sidecar: Option<String>,
    cached: Option<String>,
    read_backend: impl FnOnce() -> Option<String>,
) -> String {
    if let Some(value) = override_value {
        return value;
    }
    if let Some(sidecar_value) = sidecar {
        let conflict = matches!(
            cached.as_deref(),
            Some(value) if value != sidecar_value.as_str()
        );
        if !conflict {
            return sidecar_value;
        }
        log::warn!(
            "[qio] 关闭行为前端缓存（{:?}）与 sidecar（{sidecar_value:?}）冲突：回退后端设置确认",
            cached
        );
    }
    if let Some(value) = read_backend() {
        return value;
    }
    "ask".to_string()
}

/// 无人值守关闭覆盖：`QIO_CLOSE_BEHAVIOR` 环境变量（ask / tray / quit）。
///
/// 只给**真机验证脚本**用：默认关闭行为是 ask，脚本发 WM_CLOSE 时没有手点确认框，
/// 会停在弹窗上。覆盖只影响「系统关闭事件」这一次的行为，**不写设置**、不改变用户配置；
/// 未设置或取值非法时返回 None（按用户设置处理，非法值留一条警告）。
fn close_behavior_override() -> Option<String> {
    let raw = std::env::var("QIO_CLOSE_BEHAVIOR").ok()?;
    let value = raw.trim().to_ascii_lowercase();
    if value == "ask" || value == "tray" || value == "quit" {
        log::info!("[qio] 关闭行为被 QIO_CLOSE_BEHAVIOR 覆盖：{value}（无人值守验证用，不改设置）");
        return Some(value);
    }
    log::warn!("[qio] QIO_CLOSE_BEHAVIOR 取值非法（{raw:?}）：按用户设置处理");
    None
}

/// 显示主窗口：隐藏到托盘后必须能恢复（show + unminimize + focus 缺一不可）。
///
/// 只隐藏、不重建窗口：后端不会被重新拉起，也不会出现「第二个实例」。
///
/// pub(crate)：单实例激活监听线程（single_instance.rs）复用同一条恢复路径 ——
/// 同会话重复启动必须和托盘恢复表现一致（show + unminimize + focus），不许各写一份。
#[cfg(windows)]
fn notify_frame_shown(app: &tauri::AppHandle) {
    if let Some(frame) = app.try_state::<Arc<window_frame::state::WindowFrameState>>() {
        window_frame::on_window_shown(&frame, "tray-show");
    }
}
#[cfg(not(windows))]
fn notify_frame_shown(_app: &tauri::AppHandle) {}

#[cfg(windows)]
fn notify_frame_hidden(app: &tauri::AppHandle) {
    if let Some(frame) = app.try_state::<Arc<window_frame::state::WindowFrameState>>() {
        window_frame::on_window_hidden(&frame, "tray-hide");
    }
}
#[cfg(not(windows))]
fn notify_frame_hidden(_app: &tauri::AppHandle) {}

pub(crate) fn show_main_window(app: &tauri::AppHandle) {
    let Some(window) = app.get_webview_window("main") else {
        log::warn!("[qio] 找不到主窗口，无法从托盘恢复");
        return;
    };
    if let Err(err) = window.show() {
        log::warn!("[qio] 从托盘恢复窗口失败（show）：{err}");
    }
    if let Err(err) = window.unminimize() {
        log::warn!("[qio] 从托盘恢复窗口失败（unminimize）：{err}");
    }
    if let Err(err) = window.set_focus() {
        log::warn!("[qio] 从托盘恢复窗口失败（focus）：{err}");
    }
    notify_frame_shown(app);
    log::info!("[qio] 已从托盘恢复主窗口");
}

/// 把主窗口隐藏到托盘（壳侧动作，不经过前端）。
fn hide_main_window(app: &tauri::AppHandle, reason: &str) {
    match app.get_webview_window("main") {
        Some(window) => match window.hide() {
            Ok(()) => {
                notify_frame_hidden(app);
                log::info!("[qio] 主窗口已隐藏到托盘（{reason}）：后端继续运行，托盘可恢复")
            }
            Err(err) => log::error!("[qio] 隐藏主窗口失败（{reason}）：{err}"),
        },
        None => log::error!("[qio] 隐藏主窗口失败（{reason}）：找不到主窗口"),
    }
}

/// 退出应用（调用方已按核验结论决定是否清理实例记录）。
///
/// 优先把 app.exit 调度到主线程：Tauri 的 request_exit 在非主线程偶尔会
/// "failed to send message to the webview" → 直接 std::process::exit，RunEvent::Exit
/// 不执行。调度失败才退回直接 exit。
///
/// `exit_authorized` 必须先置位：`RunEvent::ExitRequested` 只放行我们自己的退出与 Tauri
/// 重启交接，默认关窗/外部退出请求在此之前一律 `prevent_exit`。
/// `exit_scheduled` 保证并发路径（正常退出任务 / continue_wait / force）只调度一次。
fn exit_app(runtime: &ShellRuntime, app: &tauri::AppHandle, code: i32) {
    runtime.exit_authorized.store(true, Ordering::SeqCst);
    if runtime.exit_scheduled.swap(true, Ordering::SeqCst) {
        log::info!("[qio] 退出已调度（exit {code}），忽略重复的 exit_app");
        return;
    }
    let handle = app.clone();
    if let Err(err) = app.run_on_main_thread(move || handle.exit(code)) {
        log::warn!("[qio] 主线程退出调度失败（直接退出 exit {code}）：{err}");
        app.exit(code);
    }
}

/// 给前端发退出相关事件（best effort；前端失联不阻塞壳侧退出）。
fn emit_quit_event<T: Serialize + Clone>(app: &tauri::AppHandle, event: &str, payload: T) {
    if let Err(err) = app.emit(event, payload) {
        log::warn!("[qio] 发送退出事件 {event} 失败：{err}");
    }
}

/// reset 与交互退出的互斥判定（调用方必须持有 phase 锁）：
/// * 重置正在执行时禁止开始退出（避免 reset 与 prepare/begin_quit 抢阶段）；
/// * 重置已失败但未重启（reset_running=false）时允许退出，避免重置失败后无法关闭应用；
/// * 已进入最终退出（Exiting）时不再开始新的退出流程。
fn quit_start_block_reason(phase: BackendPhase, reset_running: bool) -> Option<&'static str> {
    match phase {
        BackendPhase::Resetting if reset_running => Some("正在重置 QIO，暂不能退出"),
        BackendPhase::Exiting => Some("应用已经在退出中，忽略重复的退出请求"),
        _ => None,
    }
}

/// 发起/复用唯一一次交互式退出（统一 ask 选退出 / 托盘退出 / 标题条 request_close 的真实退出）。
///
/// * 准备阶段（可撤销）：不改 quitting/phase，只发 `qio://quit-prepare` 并等前端有界准备；
///   前端保存失败/超时 → 回 idle、发 `qio://quit-aborted`，应用可继续使用，**绝不关后端**；
/// * 最终关闭阶段（不可撤销）：进入 closing 后才 `begin_quit()`、发 `qio://quit-requested`，
///   由唯一的后台任务做后端收尾与核验；
/// * 失败待处理阶段：核验未通过/预算耗尽 → failed（不自动强杀），发 `qio://quit-failed`。
///
/// 重复调用（任意阶段）只返回当前状态：不启动第二个关闭任务、不绕过准备或收尾。
/// `prepared=true` 表示前端已停止新操作、保存完成并启动最终守卫：跳过 prepare 等待。
fn start_quit_flow(
    app: &tauri::AppHandle,
    runtime: &Arc<ShellRuntime>,
    prepared: bool,
) -> Result<CloseOutcome, String> {
    // 与 begin_reset_gate 用同一把 phase 锁串行化：reset 与 quit 只能有一个先建立状态，
    // 避免「quit 通过 resetting 检查后 reset 又把阶段改成 Resetting」的竞态。
    let begin = {
        let phase = lock(&runtime.phase);
        if let Some(reason) =
            quit_start_block_reason(*phase, runtime.reset_running.load(Ordering::SeqCst))
        {
            return Err(reason.to_string());
        }
        runtime.quits.begin(prepared, Instant::now())
    };
    if begin.owner {
        // 用户已经选了退出：结束等待中的关闭询问（若还在等）。
        runtime.close_requests.complete(close_request::Phase::Completed);
        if begin.emits_prepare() {
            // 先发准备事件、再启动唯一的退出任务：前端据此在 QUIT_PREPARE_ACK_WAIT 内 ack
            // 并保存，再 qio_quit_ready；prepared=true 的路径不发（前端已准备好）。
            emit_quit_event(
                app,
                "qio://quit-prepare",
                serde_json::json!({ "request_id": begin.request_id }),
            );
        }
        let handle = app.clone();
        let worker = Arc::clone(runtime);
        let request_id = begin.request_id.clone();
        std::thread::spawn(move || run_quit_task(handle, worker, request_id));
        log::info!(
            "[qio] 发起退出：request_id {}（prepared={}，{}）",
            begin.request_id,
            prepared,
            if prepared {
                "跳过准备等待"
            } else {
                "等待前端有界保存准备"
            }
        );
    } else {
        log::info!(
            "[qio] 忽略重复的退出请求：复用 request_id {}（当前状态 {}）",
            begin.request_id,
            begin.state
        );
    }
    let status = runtime.quits.status();
    Ok(CloseOutcome {
        action: "quitting".to_string(),
        hidden: false,
        quitting: true,
        detail: if begin.owner && !prepared {
            "正在等待前端完成保存准备".to_string()
        } else if status.detail.is_empty() {
            "正在退出".to_string()
        } else {
            status.detail
        },
    })
}

/// 唯一的退出后台任务：准备等待 → 最终关闭 → 后端收尾/核验 → 退出或 failed。
fn run_quit_task(app: tauri::AppHandle, runtime: Arc<ShellRuntime>, request_id: String) {
    // 壳发起（未 prepared）时若已就绪前端失联：在 ack 超时点自动弹出一次壳侧原生确认框，
    // 否则首次点关闭后前端完全无响应时界面没有任何反馈（后端未关闭，用户可选继续等待/
    // 强制退出/取消退出）。后台线程、不持锁、不阻塞退出任务；再次关闭/托盘退出仍可重开；
    // QIO_ABNORMAL_EXIT_DIALOG=0 时自动继续等待。
    if runtime.quits.state() == QuitState::Preparing {
        let prompt_app = app.clone();
        let prompt_runtime = Arc::clone(&runtime);
        let prompt_request_id = request_id.clone();
        std::thread::spawn(move || {
            if prompt_runtime.quits.wait_for_unresponsive(&prompt_request_id) {
                log::warn!(
                    "[qio] 已就绪前端超过 {}ms 未应答退出准备：保持可撤销异常等待（后端尚未关闭），自动弹出壳侧退出确认",
                    close_request::QUIT_PREPARE_ACK_WAIT.as_millis()
                );
                show_abnormal_exit_confirm(&prompt_app, &prompt_runtime);
            }
        });
    }
    // 1) 准备阶段（prepared=true 已直接进入 closing，这里立即 Proceed）。
    let frontend_offline = match runtime.quits.wait_prepare(&request_id, &runtime.frontend_ready) {
        PrepareOutcome::Proceed { frontend_offline } => frontend_offline,
        PrepareOutcome::Aborted { detail } => {
            // 后端一个字节都没动：退出中止，应用回到可继续使用状态。
            log::warn!("[qio] 退出已中止（后端尚未关闭，应用可继续使用）：{detail}");
            // 只有当前确实回到 idle（没有新退出请求接管）才发中止事件；
            // 若前端已重试、新请求正在准备/关闭，旧任务的迟到通知不得干扰新请求。
            if runtime.quits.state() == QuitState::Idle {
                emit_quit_event(
                    &app,
                    "qio://quit-aborted",
                    serde_json::json!({ "request_id": request_id, "detail": detail }),
                );
            } else {
                log::info!(
                    "[qio] 跳过旧退出任务的中止通知：当前已有新退出（{}）",
                    runtime.quits.state().label()
                );
            }
            return;
        }
    };
    if frontend_offline {
        log::warn!(
            "[qio] 前端未在 {}ms 内应答退出准备：按失联继续退出（request_id {request_id}）",
            close_request::QUIT_PREPARE_ACK_WAIT.as_millis()
        );
    }

    // 等待期间状态可能已变：准备被中止，或用户在 closing 阶段已确认强制接管（failed/forcing）。
    // 只有仍处于 closing 时本任务才继续做最终关闭；绝不与强制退出并发启动另一套收尾。
    if runtime.quits.state() != QuitState::Closing {
        log::warn!(
            "[qio] 退出状态已变为 {}（已中止或已被用户强制接管）：本退出任务停止",
            runtime.quits.state().label()
        );
        return;
    }

    // 2) 最终关闭阶段：不可撤销。begin_quit 是幂等闸门；owner 唯一，所以这里只会成功一次。
    if !runtime.begin_quit() {
        // 防御：退出闸门已被其它路径占用。绝不启动第二个关闭任务，也不谎报干净。
        log::error!("[qio] 退出闸门已被占用：不启动第二个关闭任务（request_id {request_id}）");
        let tracked = runtime
            .backend_pid()
            .map(|pid| runtime.capture_backend_tree(pid))
            .unwrap_or_else(empty_shared_tree);
        let status = runtime
            .quits
            .mark_failed(
                &request_id,
                "退出流程冲突：未重复启动关闭任务，应用保持打开",
                tracked,
            );
        emit_quit_event(&app, "qio://quit-failed", status);
        return;
    }
    // 拿到闸门后、发最终守卫前再次确认没有被用户确认的强制退出接管（极小窗口）。
    if runtime.quits.state() != QuitState::Closing {
        log::warn!(
            "[qio] 退出状态已变为 {}：放弃发最终守卫/启动优雅收尾（由接管方负责）",
            runtime.quits.state().label()
        );
        return;
    }
    log::info!(
        "[qio] 进入最终关闭阶段：request_id {request_id}，通知前端最终退出守卫并开始后端收尾"
    );
    emit_quit_event(
        &app,
        "qio://quit-requested",
        serde_json::json!({ "request_id": request_id }),
    );

    // 3) 后端收尾 + 进程树核验：共享 15s deadline、预算耗尽不自动强杀（交互退出）。
    //    若用户在此时确认强制退出（closing→failed/forcing），立即停止优雅收尾，由强制任务接管。
    if runtime.quits.state() != QuitState::Closing {
        log::warn!(
            "[qio] 用户确认的强制退出已接管（{}）：不启动优雅后端收尾",
            runtime.quits.state().label()
        );
        return;
    }
    // 等待前把共享树（root+后代原始句柄）发布给状态机：用户在 closing 阶段确认强制退出时，
    // 即使 root 先退出、child 仍活着，也复用同一批句柄真实核验（不漏杀、不虚报、不按 PID 重建）。
    let tracked_publisher = Arc::clone(&runtime);
    let tracked_request = request_id.clone();
    let (report, tracked) = runtime.finish_backend_after_shutdown(false, |tracked| {
        tracked_publisher
            .quits
            .publish_tracked(&tracked_request, tracked.clone());
    });
    let Some(status) = runtime.quits.finish_if_closing(&request_id, report, tracked) else {
        // 已被中止/强制退出接管/请求过期：不覆盖结论、不发失败通知、不自行退出（接管方负责）。
        log::warn!(
            "[qio] 退出结论未应用：状态已被接管（当前 {}），由接管方决定最终退出",
            runtime.quits.state().label()
        );
        return;
    };
    let decision = decide_exit(status.verified, &status.survivors);
    log::info!(
        "[qio] 退出核验：state={} backend_pid={:?} graceful={} forced={} verified={} survivors={:?} exit_code={} cleanup={}",
        status.state,
        status.backend_pid,
        status.graceful,
        status.forced,
        status.verified,
        status.survivors,
        decision.exit_code,
        decision.cleanup_records
    );
    if decision.verified {
        // 只有核验通过才清理本实例记录并退出（exit 0）。
        if decision.cleanup_records {
            runtime.cleanup_instance_records();
        }
        exit_app(&runtime, &app, decision.exit_code);
    } else {
        // 失败待处理：应用保持打开；退出已不可撤销，只提供继续等待 / 用户确认后的强制退出。
        // **不清理实例记录**（记录是未确认后台进程的唯一事实源）。
        log::error!(
            "[qio] 退出未完成（{}）：幸存 {:?}；保持打开，等待继续等待或用户确认强制退出",
            status.detail,
            status.survivors
        );
        emit_quit_event(&app, "qio://quit-failed", status);
    }
}

/// `qio_quit_continue_wait` 的实现：对当前退出做真正的等待/重新核验，绝不启动第二个关闭任务。
fn continue_wait_quit(app: &tauri::AppHandle, runtime: &Arc<ShellRuntime>) -> QuitStatus {
    match runtime.quits.state() {
        QuitState::Idle | QuitState::Verified => runtime.quits.status(),
        QuitState::Preparing => {
            // 正常保存准备或前端失联的异常等待：只返回当前状态，不启动新任务、不阻塞。
            // 异常等待下“继续等待”保持此状态；前端恢复后仍可迟到 ack/ready。
            let status = runtime.quits.status();
            log::info!(
                "[qio] 继续等待退出：仍在准备阶段（frontendUnresponsive={}，后端尚未关闭；不启动新任务）",
                status.frontend_unresponsive
            );
            status
        }
        QuitState::Closing => {
            // 真正等当前退出任务结束（不重复启动）；超时防御返回当前状态。
            runtime
                .quits
                .wait_until_settled(QUIT_TOTAL_BUDGET + Duration::from_secs(2))
        }
        QuitState::Failed => {
            if runtime.quits.is_forcing() {
                log::info!("[qio] 继续等待退出：用户确认的强制收尾正在进行，返回当前状态");
                return runtime.quits.status();
            }
            // 复用状态机里 failed 时保存的共享树（同一批原始句柄）；仅在尚无树时兜底尽早抓一次
            // 并登记，保证之后的重复 continue/force 仍复用同一份句柄，绝不按历史 PID 重建。
            let tracked = match runtime.quits.shared_tracked() {
                Some(tree) => tree,
                None => {
                    let tree = runtime
                        .backend_pid()
                        .map(|pid| runtime.capture_backend_tree(pid))
                        .unwrap_or_else(empty_shared_tree);
                    let request_id = runtime.quits.active_request_id().unwrap_or_default();
                    runtime.quits.adopt_tracked(&request_id, tree.clone());
                    tree
                }
            };
            let tracked_list = tracked_pids(&tracked);
            log::info!(
                "[qio] 继续等待退出：重新核验共享树里的幸存进程（名单 {tracked_list:?}，最多 {STOP_VERIFY_BUDGET:?}）"
            );
            let survivors = wait_tracked_exit(&tracked, STOP_VERIFY_BUDGET);
            let status = if survivors.is_empty() {
                runtime.quits.finish_reverify(
                    Vec::new(),
                    format!("继续等待后幸存进程已全部退出并完成核验（原名单 {tracked_list:?}）"),
                )
            } else {
                runtime.quits.finish_reverify(
                    survivors.clone(),
                    format!("继续等待后仍有进程存活 {survivors:?}；可再次等待或确认强制退出"),
                )
            };
            let decision = decide_exit(status.verified, &status.survivors);
            log::info!(
                "[qio] 继续等待退出结论：state={} verified={} survivors={:?}",
                status.state,
                status.verified,
                status.survivors
            );
            if decision.verified {
                runtime.backend_verified_stopped.store(true, Ordering::SeqCst);
                if decision.cleanup_records {
                    runtime.cleanup_instance_records();
                }
                exit_app(runtime, app, decision.exit_code);
            }
            status
        }
    }
}

/// `qio_force_quit` 的实现：用户确认风险后强制结束本实例后端树并退出。
///
/// 允许：closing / failed，或 preparing 且前端失联的异常等待（`frontend_unresponsive`）。
/// 正常 preparing 仍拒绝（不能绕过保存准备）；其他状态只返回当前状态、不做任何强制。
/// 本实例没有在跑的后端（`backend_pid=None`、无 tracked）时也能安全退出壳：
/// 不结束任何无关进程，只按“无后端可核验”记录并退出。
fn force_quit_now(app: &tauri::AppHandle, runtime: &Arc<ShellRuntime>) -> QuitStatus {
    let phase = runtime.quits.state();
    let unresponsive_wait = phase == QuitState::Preparing && runtime.quits.frontend_unresponsive();
    if !matches!(phase, QuitState::Closing | QuitState::Failed) && !unresponsive_wait {
        let status = runtime.quits.status();
        log::warn!(
            "[qio] 忽略无效的强制退出请求：当前状态 {}（只有 closing/failed 或前端无响应的 preparing 才允许强制）",
            status.state
        );
        return status;
    }
    if runtime.quits.is_forcing() {
        return runtime.quits.status();
    }
    if phase == QuitState::Closing && !runtime.is_quitting() {
        // 刚进入 closing 但唯一退出任务还没拿到闸门：此刻强制会与它的 begin_quit 竞态。
        // 返回当前状态让前端稍后重试（窗口只有毫秒级，实际 force 都在数秒后）。
        log::info!("[qio] 强制退出：最终关闭收尾尚未开始，返回当前状态（稍后重试）");
        return runtime.quits.status();
    }
    // 复用状态机已持有的共享树（closing 时由 on_tracked 发布 / failed 时保存）；
    // 若尚无树（preparing+unresponsive 强制等）或树是空的，在 backend_pid 存在时用 runtime
    // 保存的 root 原始句柄尽早建树（capture_backend_tree，绝不按 PID 重开 root）；
    // 无后端时为空树（安全 no-op，不猜、不按历史 PID 重建）。
    let existing = runtime.quits.shared_tracked();
    let candidate = match existing {
        Some(tree) if !tracked_pids(&tree).is_empty() => Some(tree),
        _ => runtime
            .backend_pid()
            .map(|pid| runtime.capture_backend_tree(pid)),
    };
    // 防御：后端 pid 仍在却连 root 都没有任何可核验树（正常 capture 至少含 root/unverified）：
    // 不按空名单猜着杀，也不声称干净。
    if let Some(tree) = candidate.as_ref() {
        if tracked_pids(tree).is_empty() && runtime.backend_pid().is_some() {
            log::warn!(
                "[qio] 忽略强制退出：后端 pid {:?} 仍在但没有可核验的共享树（状态 {}）",
                runtime.backend_pid(),
                phase.label()
            );
            return runtime.quits.status();
        }
    }
    let ForceStart::Owner {
        request_id,
        tracked,
    } = runtime.quits.begin_force(candidate)
    else {
        let status = runtime.quits.status();
        log::warn!(
            "[qio] 忽略无效的强制退出请求：当前状态 {}（已结束/正在强制/非当前请求）",
            status.state
        );
        return status;
    };
    let tracked_list = tracked_pids(&tracked);
    let scope = if phase == QuitState::Preparing {
        "前端无响应的 preparing 阶段"
    } else if phase == QuitState::Closing {
        "closing 阶段放弃等待优雅收尾"
    } else {
        "failed 阶段"
    };
    log::warn!(
        "[qio] 用户已确认风险（{scope}）：开始强制结束本实例后端进程树（共享树名单 {tracked_list:?}，预算 {STOP_VERIFY_BUDGET:?}）；日志明确标记为用户强制"
    );
    let (survivors, detail) = if tracked_list.is_empty() {
        // 本实例没有在跑的后端：不结束任何无关进程；用户确认风险后直接退出壳。
        (
            Vec::new(),
            "本实例没有在跑的后端进程（无 tracked）：用户确认风险后直接退出，未结束任何无关进程"
                .to_string(),
        )
    } else {
        let survivors = force_stop_tracked(&tracked, STOP_VERIFY_BUDGET);
        let detail = if survivors.is_empty() {
            format!("用户确认后已强制结束本实例后端进程树并核验 pid 消失（原名单 {tracked_list:?}）")
        } else {
            format!(
                "用户确认后强制结束本实例后端进程树，但仍有进程存活 {survivors:?}；保留实例记录，不报干净退出"
            )
        };
        (survivors, detail)
    };
    let status = runtime
        .quits
        .finish_force(&request_id, survivors, detail, true, tracked);
    let decision = decide_exit(status.verified, &status.survivors);
    if decision.cleanup_records {
        runtime.cleanup_instance_records();
    }
    if decision.verified {
        runtime.backend_verified_stopped.store(true, Ordering::SeqCst);
    }
    if decision.verified {
        log::info!(
            "[qio] 强制退出已核验：{}（exit {}）",
            status.detail,
            decision.exit_code
        );
    } else {
        log::error!(
            "[qio] 强制退出未通过核验：{}（exit {}，保留实例记录）",
            status.detail,
            decision.exit_code
        );
    }
    // 先让本次 IPC 把真实状态返回给前端，再调度退出（无论是否核验通过都退出：
    // 用户已确认风险；仍未退出干净时用非零退出码 + 保留记录如实表达）。
    schedule_forced_exit(app, runtime, decision.exit_code);
    status
}

/// 强制退出后的退出调度：留一个很短的回执窗口，让前端收到最终 QuitStatus，再退出应用。
fn schedule_forced_exit(app: &tauri::AppHandle, runtime: &Arc<ShellRuntime>, code: i32) {
    let handle = app.clone();
    let runtime = Arc::clone(runtime);
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(150));
        exit_app(&runtime, &handle, code);
    });
}
// ===========================================================================
// 壳侧异常退出入口：前端已就绪但退出准备失联（可撤销等待，后端未关闭）
// ===========================================================================
//
// 为什么还需要壳侧原生确认：前端主线程卡死/失联时，`qio://quit-prepare` 无人 ACK，
// 前端自己的退出面板也渲染不出来。首次关闭后壳保持 preparing 等待（不关闭后端），
// 并在 ack 超时点自动弹一次原生确认；之后每次再次关闭 / 托盘退出都可重开本确认。
// 选项：继续等待（默认安全）/ 明确确认风险后强制退出 / 取消退出（仅准备阶段可撤销）。

/// 壳侧异常退出确认框的结论。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum AbnormalExitChoice {
    ContinueWaiting,
    ForceQuit,
    CancelExit,
}

/// 确认框结论在当前状态下的动作（纯逻辑，便于无头测试）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum AbnormalExitAction {
    KeepWaiting,
    AbortPreparing,
    ForceQuit,
    Ignore,
}

/// 无头/自动化开关 `QIO_ABNORMAL_EXIT_DIALOG`（与 `QIO_STARTUP_ERROR_DIALOG` 同风格）：
/// `0` / `wait` / `continue` → 继续等待；`force` → 强制退出；`cancel` → 取消退出；
/// 其它值按未设置处理（正常弹原生确认框）。
fn parse_abnormal_exit_dialog_override(raw: &str) -> Option<AbnormalExitChoice> {
    match raw.trim().to_ascii_lowercase().as_str() {
        "0" | "wait" | "continue" => Some(AbnormalExitChoice::ContinueWaiting),
        "force" => Some(AbnormalExitChoice::ForceQuit),
        "cancel" => Some(AbnormalExitChoice::CancelExit),
        _ => None,
    }
}

fn abnormal_exit_dialog_override() -> Option<AbnormalExitChoice> {
    let raw = std::env::var("QIO_ABNORMAL_EXIT_DIALOG").ok()?;
    parse_abnormal_exit_dialog_override(&raw)
}

/// MessageBoxW 按钮返回值 → 选择（IDNO=7 强制退出；IDCANCEL=2 取消退出；
/// IDYES=6 或失败/未知 → 继续等待，安全默认不强制、不取消）。纯逻辑便于无头测试。
fn abnormal_exit_choice_from_button(button: i32) -> AbnormalExitChoice {
    match button {
        7 => AbnormalExitChoice::ForceQuit,
        2 => AbnormalExitChoice::CancelExit,
        _ => AbnormalExitChoice::ContinueWaiting,
    }
}

/// 确认框结论 → 动作。
/// * 继续等待：只在 preparing 异常等待下保持等待（不关后端）；
/// * 取消退出：只在准备阶段（后端尚未关闭）安全；用户明确点了取消即按取消处理；
/// * 强制退出：preparing 异常等待 / closing / failed；普通 preparing 与 idle/verified 拒绝；
/// * 其它情况（期间状态已被前端恢复推进等）：不执行动作。
fn decide_abnormal_exit_action(
    state: QuitState,
    frontend_unresponsive: bool,
    choice: AbnormalExitChoice,
) -> AbnormalExitAction {
    match choice {
        AbnormalExitChoice::ContinueWaiting => {
            if state == QuitState::Preparing && frontend_unresponsive {
                AbnormalExitAction::KeepWaiting
            } else {
                AbnormalExitAction::Ignore
            }
        }
        AbnormalExitChoice::CancelExit => {
            if state == QuitState::Preparing {
                AbnormalExitAction::AbortPreparing
            } else {
                AbnormalExitAction::Ignore
            }
        }
        AbnormalExitChoice::ForceQuit => match state {
            QuitState::Preparing if frontend_unresponsive => AbnormalExitAction::ForceQuit,
            QuitState::Closing | QuitState::Failed => AbnormalExitAction::ForceQuit,
            _ => AbnormalExitAction::Ignore,
        },
    }
}

/// 原生确认框文案（与 MessageBoxW 的“是 / 否 / 取消”一一对应，明确写出风险）。
fn abnormal_exit_dialog_text() -> String {
    [
        "QIO 前端在退出准备期间没有响应（可能暂时繁忙，或页面已失联）。",
        "后端尚未关闭，应用仍在运行；此刻无法确认未保存的草稿是否已落盘。",
        "",
        "请选择：",
        "· “是”：继续等待前端恢复（推荐，不关闭后端，不丢失未保存内容）",
        "· “否”：我已知晓风险，强制退出（未保存的草稿可能丢失）",
        "· “取消”：取消这次退出，继续使用 QIO（后端未关闭）",
    ]
    .join("\r\n")
}

/// 弹出壳侧原生确认框并返回用户选择（阻塞当前线程；调用方必须是后台线程）。
#[cfg(windows)]
fn ask_abnormal_exit_choice() -> AbnormalExitChoice {
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        MessageBoxW, MB_DEFBUTTON1, MB_ICONWARNING, MB_SETFOREGROUND, MB_YESNOCANCEL,
    };
    if let Some(choice) = abnormal_exit_dialog_override() {
        log::info!("[qio] QIO_ABNORMAL_EXIT_DIALOG 覆盖异常退出确认：{choice:?}（不弹原生框）");
        return choice;
    }
    let mut text: Vec<u16> = abnormal_exit_dialog_text().encode_utf16().collect();
    text.push(0);
    let mut title: Vec<u16> = "QIO 退出确认".encode_utf16().collect();
    title.push(0);
    let button = unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            text.as_ptr(),
            title.as_ptr(),
            MB_YESNOCANCEL | MB_ICONWARNING | MB_DEFBUTTON1 | MB_SETFOREGROUND,
        )
    };
    abnormal_exit_choice_from_button(button)
}

#[cfg(not(windows))]
fn ask_abnormal_exit_choice() -> AbnormalExitChoice {
    if let Some(choice) = abnormal_exit_dialog_override() {
        log::info!("[qio] QIO_ABNORMAL_EXIT_DIALOG 覆盖异常退出确认：{choice:?}");
        return choice;
    }
    eprintln!("[qio] {}（非 Windows 无原生确认框，按继续等待处理）", abnormal_exit_dialog_text());
    AbnormalExitChoice::ContinueWaiting
}

/// 壳侧异常退出入口：由自动超时 / 再次关闭 / 托盘退出在后台线程调用。
///
/// 不持任何全局状态锁、不阻塞主线程；同一时刻只允许一个原生确认框（原子防重入）。
fn show_abnormal_exit_confirm(app: &tauri::AppHandle, runtime: &Arc<ShellRuntime>) {
    if !runtime.try_begin_abnormal_exit_dialog() {
        log::info!("[qio] 壳侧异常退出确认已打开，忽略重复触发（关闭/托盘退出）");
        return;
    }
    let choice = ask_abnormal_exit_choice();

    let state = runtime.quits.state();
    let unresponsive = runtime.quits.frontend_unresponsive();
    let action = decide_abnormal_exit_action(state, unresponsive, choice);
    log::warn!(
        "[qio] 壳侧异常退出确认：choice={choice:?} state={} frontendUnresponsive={unresponsive} → {action:?}",
        state.label()
    );
    match action {
        AbnormalExitAction::KeepWaiting => {
            log::info!("[qio] 继续等待前端恢复（后端仍未关闭；再次关闭/托盘退出可重开确认）");
        }
        AbnormalExitAction::AbortPreparing => {
            if let Some(request_id) = runtime.quits.active_request_id() {
                let result = runtime.quits.ready(
                    &request_id,
                    false,
                    Some("用户取消退出（前端无响应期间）：继续使用 QIO，后端未关闭"),
                );
                log::info!(
                    "[qio] 壳侧取消退出：request_id {request_id}，accepted={} aborted={}",
                    result.accepted,
                    result.aborted
                );
            }
        }
        AbnormalExitAction::ForceQuit => {
            let status = force_quit_now(app, runtime);
            log::warn!(
                "[qio] 壳侧确认强制退出：state={} verified={} survivors={:?}",
                status.state,
                status.verified,
                status.survivors
            );
        }
        AbnormalExitAction::Ignore => {
            log::info!("[qio] 壳侧异常退出确认已过期（当前状态 {}），不执行动作", state.label());
        }
    }
    // 动作执行完再释放防重入标记：确认框打开/强制收尾期间重复关闭或托盘退出都不会叠加。
    runtime.end_abnormal_exit_dialog();
}

/// 系统关闭请求的**壳侧**处理（按 pid 收尾，不依赖前端 IPC）。
///
/// 真机 install_e2e 实测（2026-10-22）：前端可能因启动握手异常停在启动页，
/// 此时若关闭行为只在前端判定，点 X 就是「没有任何反应」。所以：
/// * 先由壳自己解析设置（前端同步的缓存 / 直接读后端 / 环境覆盖）；
/// * tray 直接在壳里 hide；
/// * quit 走统一的 `start_quit_flow`：先发 `qio://quit-prepare` 等前端有界保存准备，
///   再进入最终关闭（`begin_quit` + `qio://quit-requested` + 后端收尾/核验）；
/// * ask 才通知前端弹框；前端 1.8s 内没有 ACK 就隐藏到托盘兜底（可逆、不退出）。
fn handle_shell_close(app: tauri::AppHandle, runtime: Arc<ShellRuntime>) {
    if runtime.is_resetting() {
        log::info!("[qio] 重置进行中：忽略窗口关闭请求（不可逆操作不能被误关）");
        return;
    }
    if runtime.quits.needs_abnormal_exit_confirm() {
        // 已就绪前端在退出准备中失联：再次关闭是壳侧异常退出入口（后台线程原生确认，防重入）。
        log::warn!("[qio] 前端已就绪但退出准备无响应：再次关闭触发壳侧异常退出确认");
        show_abnormal_exit_confirm(&app, &runtime);
        return;
    }
    if runtime.quits.is_active() {
        log::info!(
            "[qio] 已有退出流程（{}）：忽略重复的窗口关闭请求",
            runtime.quits.state().label()
        );
        return;
    }
    let behavior = runtime.resolve_close_behavior();
    log::info!("[qio] 关闭请求：壳侧解析关闭行为 = {behavior}");
    match behavior.as_str() {
        "tray" => hide_main_window(&app, "ui.close_behavior=tray"),
        "quit" => {
            if let Err(detail) = start_quit_flow(&app, &runtime, false) {
                log::warn!("[qio] 无法启动退出：{detail}");
            }
        }
        _ => {
            // 单一状态机（#12）：等待中的请求复用同一个 request_id，回执/超时/取消都只认它。
            let ticket = runtime.close_requests.begin();
            if ticket.duplicate {
                log::info!(
                    "[qio] 关闭请求仍在等待确认：复用 request_id {}（不重置兜底窗口）",
                    ticket.request_id
                );
            } else {
                log::info!(
                    "[qio] 新的关闭请求：request_id {}（{:?} 内等前端回执）",
                    ticket.request_id,
                    ASK_FALLBACK_WAIT
                );
            }
            let request_id = ticket.request_id.clone();
            if let Some(window) = app.get_webview_window("main") {
                // forcedBehavior 保留给真机脚本的进程级覆盖（正常用户路径恒为 null）。
                // request_id 让前端只显示一个确认框、并用同一个 ID 回执/取消。
                if let Err(err) = window.emit(
                    "qio://close-requested",
                    serde_json::json!({
                        "request_id": request_id.clone(),
                        "forcedBehavior": close_behavior_override(),
                    }),
                ) {
                    log::warn!("[qio] 关闭请求事件发送失败：{err}");
                }
            }
            if ticket.duplicate {
                // 重复请求由第一次请求的兜底计时负责：不再睡一轮，也不重置超时。
                return;
            }
            std::thread::sleep(runtime.close_requests.fallback());
            // 只有「仍是 waiting-ack 的同一 ID」才会被这个回调结束；确认框已经打开时
            // 不会再被误藏进托盘，迟到的旧 ID 也一律无效。
            if runtime.close_requests.expire(&request_id)
                && !runtime.is_quitting()
                && !runtime.quits.is_active()
            {
                log::warn!(
                    "[qio] 前端 {:?} 内没有确认收到关闭请求（request_id {request_id}；启动握手/WebView 异常）：壳兜底隐藏到托盘",
                    ASK_FALLBACK_WAIT
                );
                hide_main_window(&app, "前端未响应兜底");
            }
        }
    }
}

/// 托盘菜单「退出 QIO」：恢复窗口让用户看到退出/保存/失败状态，再走统一退出流程
/// （壳发起 → `qio://quit-prepare` 有界保存准备握手）。
fn request_quit_from_tray(app: &tauri::AppHandle) {
    let Some(state) = app.try_state::<Arc<ShellRuntime>>() else {
        log::warn!("[qio] 托盘退出：运行时状态尚未注册，直接请求退出");
        // 运行时尚未注册说明退出流程/后端都还没起来：没有需要核验的后端。
        std::process::exit(0);
    };
    let runtime = Arc::clone(state.inner());
    if runtime.reset_running.load(Ordering::SeqCst) {
        log::info!("[qio] 重置进行中：忽略托盘退出（不可逆操作不能被误关）");
        return;
    }
    if runtime.quits.needs_abnormal_exit_confirm() {
        // 已就绪前端在退出准备中失联：托盘“退出 QIO”同样是壳侧异常退出入口。
        // 菜单回调可能在主线程：恢复窗口后把原生确认放到后台线程，避免阻塞事件循环。
        if let Some(window) = app.get_webview_window("main") {
            let _ = window.show();
            let _ = window.unminimize();
            let _ = window.set_focus();
        }
        let handle = app.clone();
        let prompt_runtime = Arc::clone(&runtime);
        std::thread::spawn(move || show_abnormal_exit_confirm(&handle, &prompt_runtime));
        return;
    }
    if runtime.quits.is_active() {
        log::info!(
            "[qio] 已有退出流程（{}）：忽略重复的托盘退出",
            runtime.quits.state().label()
        );
        return;
    }
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
    if let Err(detail) = start_quit_flow(app, &runtime, false) {
        log::warn!("[qio] 托盘退出未启动：{detail}");
    }
}

/// 创建系统托盘：图标（应用自身图标）+ 菜单「显示主窗口 / 退出 QIO」。
fn setup_tray(app: &tauri::AppHandle) -> tauri::Result<()> {
    let show_item = MenuItem::with_id(app, "show-main", "显示主窗口", true, None::<&str>)?;
    let quit_item = MenuItem::with_id(app, "quit-qio", "退出 QIO", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show_item, &quit_item])?;
    let mut builder = TrayIconBuilder::with_id("qio-tray")
        .tooltip("QIO")
        .menu(&menu)
        // 左键点击直接恢复窗口；菜单只在右键/显式唤出时出现（桌面惯例）。
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "show-main" => show_main_window(app),
            "quit-qio" => request_quit_from_tray(app),
            other => log::warn!("[qio] 未知托盘菜单项：{other}"),
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        });
    // 图标用应用自身的图标（tauri.conf.json 的 bundle.icon）；缺图标时如实报错，
    // 不去伪造一个占位图标 —— 托盘失败只降级，不影响主窗口使用。
    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon);
    } else {
        log::warn!("[qio] 应用没有默认窗口图标：托盘将使用系统默认外观");
    }
    builder.build(app)?;
    log::info!("[qio] 系统托盘已创建：菜单「显示主窗口 / 退出 QIO」");
    Ok(())
}

/// 关闭主窗口的统一入口（R9 契约 §11）。
///
/// 标题条关闭按钮、系统 CloseRequested、Alt+F4 全部走这里：
///
/// * `ask`（默认）：返回 `action=ask`，由前端弹确认框（最小化到托盘 / 退出 QIO / 取消）；
/// * `tray`：`window.hide()`，后端与前端继续运行；托盘可恢复；
/// * `quit`：**立即返回** `{action:"quitting",hidden:false,quitting:true}`；真实收尾由唯一的
///   后台退出任务完成：前端未 prepared 时先走有界保存准备握手（`qio://quit-prepare`），
///   `prepared=true` 时跳过准备等待直接进入后端关闭；绝不在 IPC 里等到后端收尾结束。
///
/// 幂等：任何进行中的退出（preparing/closing/failed/verified）都只返回 `quitting`，
/// 不重复启动关闭任务、不绕过准备或收尾。准备阶段可撤销（保存失败/超时 → `qio://quit-aborted`，
/// 应用可继续使用）；进入最终关闭后才不可撤销。
#[tauri::command]
fn request_close(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<ShellRuntime>>,
    action: Option<String>,
    prepared: Option<bool>,
) -> Result<CloseOutcome, String> {
    let runtime = Arc::clone(state.inner());
    let action = action.unwrap_or_else(|| "ask".to_string());
    // 壳发起后前端已完成保存、再次以 prepared=true 调用 request_close(quit)：
    // 推进同一个请求到 closing（仍是唯一 owner 任务，不另起任务、不绕过收尾）。
    if runtime.quits.state() == QuitState::Preparing && action == "quit" && prepared == Some(true) {
        return start_quit_flow(&app, &runtime, true);
    }
    if runtime.quits.is_active() || runtime.is_quitting() {
        let status = runtime.quits.status();
        return Ok(CloseOutcome {
            action: "quitting".to_string(),
            hidden: false,
            quitting: true,
            detail: if status.detail.is_empty() {
                "已经在退出中，忽略重复的关闭请求".to_string()
            } else {
                status.detail
            },
        });
    }
    match action.as_str() {
        "ask" => {
            // 旧前端不带 request_id：只在 waiting-ack 阶段接受（新前端走 qio_close_ack）。
            let ack = runtime.close_requests.ack(None);
            if !ack.accepted {
                log::warn!(
                    "[qio] request_close(ask) 没有对应的等待请求（当前状态 {}）：可能是重复/迟到的调用",
                    ack.state
                );
            }
            Ok(CloseOutcome {
                action: "ask".to_string(),
                hidden: false,
                quitting: false,
                detail: "等待用户选择：最小化到托盘 / 退出 QIO / 取消".to_string(),
            })
        }
        "tray" => {
            runtime.close_requests.complete(close_request::Phase::Completed);
            let window = app
                .get_webview_window("main")
                .ok_or_else(|| "找不到主窗口，无法隐藏到托盘".to_string())?;
            window
                .hide()
                .map_err(|err| format!("隐藏主窗口失败：{err}"))?;
            log::info!("[qio] 主窗口已隐藏到托盘：后端继续运行，托盘可恢复");
            Ok(CloseOutcome {
                action: "hidden".to_string(),
                hidden: true,
                quitting: false,
                detail: "已最小化到系统托盘，QIO 继续运行".to_string(),
            })
        }
        "quit" => start_quit_flow(&app, &runtime, prepared.unwrap_or(false)),
        other => Err(format!(
            "未知的关闭动作：{other}（只接受 ask / tray / quit）"
        )),
    }
}

/// 前端收到 `qio://quit-prepare` 后立即回执「在线且正在保存」。
///
/// 返回 true = 该 request_id 仍是当前 preparing 的退出且 ack 已记录（重复 ack 幂等 true，
/// 但不延长保存窗口）；false = 过期/已中止/已进入 closing，前端不应再依赖这次准备。
#[tauri::command]
fn qio_quit_prepare_ack(
    state: tauri::State<'_, Arc<ShellRuntime>>,
    request_id: String,
) -> bool {
    let accepted = state.quits.ack(&request_id, Instant::now());
    if accepted {
        log::info!("[qio] 前端已确认收到退出准备：request_id {request_id}");
    } else {
        log::warn!(
            "[qio] 忽略无效的退出准备回执：request_id {request_id}（当前状态 {}）",
            state.quits.state().label()
        );
    }
    accepted
}

/// 前端保存准备完成。`ok=false` 时在调用后端 shutdown **之前**中止退出（回 idle，
/// 由退出任务发 `qio://quit-aborted`）；`ok=true` 进入最终关闭（不可撤销）。
///
/// 返回 false 只表示 request_id 已过期/太晚（已中止或已进入 closing/failed/verified），
/// 前端不要重试，改查 `qio_quit_status`。
#[tauri::command]
fn qio_quit_ready(
    state: tauri::State<'_, Arc<ShellRuntime>>,
    request_id: String,
    ok: bool,
    detail: Option<String>,
) -> bool {
    let result = state.quits.ready(&request_id, ok, detail.as_deref());
    if result.accepted {
        if result.aborted {
            log::warn!(
                "[qio] 前端保存准备失败/取消：退出已中止（后端尚未关闭）：request_id {request_id}，{}",
                result.detail
            );
        } else {
            log::info!("[qio] 前端保存准备完成：request_id {request_id}，进入最终关闭阶段");
        }
    } else {
        log::warn!(
            "[qio] 忽略过期/太晚的 qio_quit_ready：request_id {request_id}（当前状态 {}）",
            state.quits.state().label()
        );
    }
    result.accepted
}

/// 当前退出状态（前端对账用；不做任何状态转换）。
#[tauri::command]
fn qio_quit_status(state: tauri::State<'_, Arc<ShellRuntime>>) -> QuitStatus {
    state.quits.status()
}

/// 前端就绪通知的纯决策部分：首次登记 + 若壳正处于退出准备（普通等待或前端失联等待），
/// 需要重发的 request_id。与 IPC / 事件发送分离，便于无头测试。
///
/// 数据安全边界：**就绪登记不依赖任何事件监听是否注册成功**——只要 boot 成功就登记；
/// 否则「监听注册失败但用户已能编辑数据」的前端会被误判为「从未初始化」，
/// 退出准备 1200ms 无 ACK 后直接关闭后端而丢数据。
/// 若登记时退出准备已经在等待（无论是否已进入 `frontend_unresponsive`），返回同 request_id
/// 以便重发 `qio://quit-prepare`（不新建任务、不重置截止；前端按同 id 幂等处理）：
/// 监听晚装好后再次就绪通知即可恢复事件。返回 `(first, resend_request_id)`。
fn register_frontend_ready(runtime: &ShellRuntime) -> (bool, Option<String>) {
    let first = runtime.mark_frontend_ready();
    let resend = if runtime.quits.state() == QuitState::Preparing {
        runtime.quits.active_request_id()
    } else {
        None
    };
    (first, resend)
}

/// 前端启动成功（boot ready）后登记就绪；**不等待也不依赖退出协议事件监听是否装好**。
///
/// 壳据此区分「从未完成初始化」（启动失败/仅 splash：退出准备 1200ms 无 ACK → 有界继续退出）
/// 与「正常运行后暂时无响应」（不得直接关闭后端，进入可撤销的异常等待）。
/// 启动失败 / 仅 splash 绝不调用本命令。
/// 幂等；返回 true = 首次登记。每次就绪通知若当前处于 Preparing（普通等待或已
/// `frontendUnresponsive` 均算），都重发一次同 request_id 的 `qio://quit-prepare`
/// （不新建任务、不重置 deadline；前端按同 id 幂等处理），用于前端重载或监听晚装好后恢复事件。
#[tauri::command]
fn qio_frontend_ready(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> bool {
    let (first, resend) = register_frontend_ready(&state);
    if let Some(request_id) = resend {
        emit_quit_event(
            &app,
            "qio://quit-prepare",
            serde_json::json!({ "request_id": request_id }),
        );
        log::info!(
            "[qio] 前端就绪通知到达时退出准备正在等待：重发 qio://quit-prepare（request_id {request_id}，first={first}）"
        );
    }
    first
}

/// 真正等待/重新核验当前退出：closing 时等当前任务结束、failed 时对幸存名单做有界重新核验；
/// 绝不重复启动关闭任务。语义见 continue_wait_quit。
#[tauri::command]
async fn qio_quit_continue_wait(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> Result<QuitStatus, String> {
    let runtime = Arc::clone(state.inner());
    let fallback = Arc::clone(state.inner());
    let handle = app.clone();
    Ok(tauri::async_runtime::spawn_blocking(move || continue_wait_quit(&handle, &runtime))
        .await
        .unwrap_or_else(|err| {
            log::error!("[qio] 继续等待退出任务失败：{err}");
            fallback.quits.status()
        }))
}

/// 仅在用户明确确认风险后由前端调用：强制结束本实例后端树并退出。
///
/// 只有 state=closing/failed，或 preparing 且 `frontendUnresponsive`（已就绪前端失联的
/// 异常等待）才执行；普通 preparing 仍拒绝（应先用 ready(false) 中止，不能绕过保存准备）；
/// 其他状态只返回当前状态、不做任何强制。本实例没有在跑的后端时，用户确认后也可安全退出壳
/// （不杀无关进程）。仍有 survivors 时如实保持 failed（verified=false、forced=true、
/// 保留实例记录）并以非零退出码退出。
#[tauri::command]
async fn qio_force_quit(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<ShellRuntime>>,
) -> Result<QuitStatus, String> {
    let runtime = Arc::clone(state.inner());
    let fallback = Arc::clone(state.inner());
    let handle = app.clone();
    Ok(tauri::async_runtime::spawn_blocking(move || force_quit_now(&handle, &runtime))
        .await
        .unwrap_or_else(|err| {
            log::error!("[qio] 强制退出任务失败：{err}");
            fallback.quits.status()
        }))
}

/// 前端在 ui.load()/保存设置后同步关闭行为：给壳侧兜底用（不改变后端设置）。
#[tauri::command]
fn qio_set_close_behavior(
    state: tauri::State<'_, Arc<ShellRuntime>>,
    behavior: String,
) -> Result<(), String> {
    let normalized = behavior.trim().to_ascii_lowercase();
    if normalized != "ask" && normalized != "tray" && normalized != "quit" {
        return Err(format!("未知的关闭行为：{behavior}"));
    }
    state.set_close_behavior(&normalized);
    Ok(())
}

/// 前端确认收到关闭请求（ask 档）：壳 1.8s 内没等到就会走「隐藏到托盘」兜底。
///
/// 正常 WebView 里前端会在收到 qio://close-requested 后立刻调用（见 WindowChrome）。
#[tauri::command]
fn qio_close_ack(
    state: tauri::State<'_, Arc<ShellRuntime>>,
    request_id: Option<String>,
) -> ShellCloseResult {
    let result: ShellCloseResult = state.close_requests.ack(request_id.as_deref()).into();
    if result.accepted {
        log::info!(
            "[qio] 关闭请求已确认：request_id {:?} → {}",
            result.request_id, result.state
        );
    } else {
        log::warn!(
            "[qio] 忽略无效的关闭回执：request_id {:?}（当前状态 {}）",
            request_id, result.state
        );
    }
    result
}

/// 用户取消关闭询问：只结束当前这个 request_id；之后可以重新弹出确认框。
///
/// 冻结接口：invoke('qio_close_cancel', { requestId })。旧 ID 返回 accepted=false。
#[tauri::command]
fn qio_close_cancel(
    state: tauri::State<'_, Arc<ShellRuntime>>,
    request_id: Option<String>,
) -> ShellCloseResult {
    let result: ShellCloseResult = state.close_requests.cancel(request_id.as_deref()).into();
    if result.accepted {
        log::info!(
            "[qio] 关闭询问已取消：request_id {:?}（下一次关闭会重新弹确认框）",
            result.request_id
        );
    } else {
        log::warn!(
            "[qio] 忽略无效的关闭取消：request_id {:?}（当前状态 {}）",
            request_id, result.state
        );
    }
    result
}

/// 创建主窗口并按平台初始化窗口层：Windows 走 0.3.2 透明圆角/overlay/poll 实现，
/// 其它平台只建普通窗口（产品只发布 Windows；Linux 仅用于 CI 的 \`cargo check\`）。
#[cfg(windows)]
fn create_and_init_main_window(app: &tauri::AppHandle) -> tauri::Result<()> {
    let frame_cfg = window_frame::config::FrameConfig::from_env();
    let evidence_dir = window_frame::evidence_dir_from_env(&data_dir());
    let (frame_state, main_window) =
        window_frame::create_main_window(app, frame_cfg, evidence_dir)?;
    window_frame::init(app, &frame_state, &main_window);
    Ok(())
}

#[cfg(not(windows))]
fn create_and_init_main_window(app: &tauri::AppHandle) -> tauri::Result<()> {
    tauri::WebviewWindowBuilder::new(app, "main", tauri::WebviewUrl::App("index.html".into()))
        .title("QIO")
        .inner_size(1200.0, 800.0)
        .build()?;
    Ok(())
}

#[cfg(windows)]
fn shutdown_window_layer(app: &tauri::AppHandle) {
    window_frame::shutdown(app);
}

#[cfg(not(windows))]
fn shutdown_window_layer(_app: &tauri::AppHandle) {}

fn main() {
    // 全机单实例闸门：**必须在任何共享写操作之前**（Job Object / 日志目录探针 / 令牌文件 /
    // 窗口 / 后端都算共享写操作）。锁是 Global 命名内核互斥（产品级 v1，与安装路径、
    // Windows 账号、登录会话、是否提权、QIO 版本无关）；进程结束（含崩溃）由内核释放。
    let instance = single_instance::acquire();
    // 跨进程契约测试探针（仅测试构建 + QIO_INSTANCE_PROBE 触发；release/安装版恒 false，
    // 即使继承了测试 env 也按正式实例启动）：只走锁/激活/交接逻辑，打一行 JSON 后退出
    // —— 不初始化日志、不碰数据目录、不建窗口、不拉后端。
    if single_instance::probe_requested() {
        single_instance::run_probe(instance);
    }
    match instance {
        single_instance::Acquire::Primary(guard) => single_instance::install_guard(guard),
        single_instance::Acquire::Duplicate { same_session } => {
            if same_session {
                // 同会话：acquire 已经把激活事件置位 → 已有实例会恢复/聚焦窗口。
                eprintln!(
                    "[qio] 已有 QIO 实例在本会话运行：已请求它恢复并聚焦主窗口，本进程退出（不会启动第二套应用/窗口/后端）"
                );
            } else {
                // 不同会话/账号：本地无法唤醒另一个会话的窗口，给一次可关闭的说明后退出。
                eprintln!(
                    "[qio] 已有 QIO 实例在其它 Windows 会话/账号运行：提示用户使用已有窗口，本进程退出（不会启动第二套应用）"
                );
                single_instance::show_already_running_dialog();
            }
            std::process::exit(0);
        }
    }

    // 后端进程随这份 job 的生死而生死：壳没了，系统负责清干净，不留孤儿。
    let job = backend_job::create().map(Arc::new);

    // 自愈：上次增量更新可能中途失败（helper 被杀/掉电），留下 `.qio-old-*` 或 `.qio-new-*`。
    // 规则：目标缺失时备份就是真相 —— 先把备份改回去，再清理没完成的副本。
    // 放在最前面：必须在任何窗口/后端逻辑之前，避免带着半套文件继续跑。
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let report = qio_core::update_swap::recover(dir);
            if !report.is_clean() {
                eprintln!(
                    "[qio] 启动自愈：恢复 {:?}，清理 {:?}，问题 {:?}",
                    report.restored, report.removed, report.problems
                );
            }
        }
    }

    // 日志目录先探测一次可写性：**写不了日志不该让应用起不来**。
    // 2026-10-03 实测（安装版外壳）：tauri_plugin_log 的 setup 里 acquire_logger 一旦返回 Err，
    // 插件初始化就失败；而插件初始化失败会让 Builder::build() 直接 panic —— 用户看到的是
    // "双击没反应"（panic 里只有 PluginInitialization("log", 拒绝访问)）。
    // 日志是诊断手段，不是运行前提：写不了就退回只打控制台，并把原因说清楚。
    //
    // 探针用**独立文件名**、用完即删：探针自己占着 qio.log 会让插件的 RotatingFile
    // 在同一路径上再开一次，失败原因会被搅浑（排查时踩过）。
    let log_dir = data_dir().join("logs");
    let probe_path = log_dir.join(format!("qio-write-probe-{}.tmp", std::process::id()));
    let log_dir_ready = std::fs::create_dir_all(&log_dir).is_ok()
        && std::fs::write(&probe_path, b"probe").is_ok();
    let _ = std::fs::remove_file(&probe_path);
    if !log_dir_ready {
        eprintln!(
            "[qio] 日志目录不可写（{}）：本次只打控制台，不影响使用",
            log_dir.display()
        );
    }
    // 注意用 `targets([...])` 而**不是** `target(...)`：`Builder::new()` 的默认 targets 是
    // [Stdout, LogDir]，`target()` 是追加 —— 那个默认 LogDir 目标一旦初始化失败，整个插件
    // 初始化就失败，和我们自己加的 target 成不成没关系（2026-10-03 实测：两个变体报的错
    // 一模一样，都是 `拒绝访问 (os error 5)`，就是被默认 target 拖死的）。
    // `targets()` 是替换，所以这里显式列全我们真正要的落点。
    let logger_with = |kind: tauri_plugin_log::TargetKind| {
        tauri_plugin_log::Builder::new()
            .level(log::LevelFilter::Info)
            .targets([tauri_plugin_log::Target::new(kind)])
            .build()
    };
    let folder_logger = {
        let dir = log_dir.clone();
        move || {
            logger_with(tauri_plugin_log::TargetKind::Folder {
                path: dir.clone(),
                file_name: Some("qio".to_string()),
            })
        }
    };
    let logdir_logger = move || logger_with(tauri_plugin_log::TargetKind::LogDir { file_name: None });
    let console_logger = move || logger_with(tauri_plugin_log::TargetKind::Stdout);

    let port = pick_free_port();
    let token_path = session_token_path();
    // 清掉上一轮的残留文件：令牌绝不跨进程生命周期复用。
    let _ = std::fs::remove_file(&token_path);
    // 真机安装 E2E / 开发脚本可能直接注入 QIO_SESSION_TOKEN。此时后端不会再写令牌文件
    // （auth.py：已有令牌就不生成），而前端只能通过 qio_backend_info 读文件拿连接信息 ——
    // 真机 E2E 实测这会让 WebView 永远停在「正在启动 QIO 后端…」，关闭行为也就无从谈起。
    // 壳把同一个令牌写进约定路径，双方立刻一致；令牌不进日志、只在本机临时目录。
    if let Ok(injected) = std::env::var("QIO_SESSION_TOKEN") {
        let injected = injected.trim();
        if !injected.is_empty() {
            match std::fs::write(&token_path, injected.as_bytes()) {
                Ok(()) => eprintln!("[qio] 已把注入的会话令牌写入本实例令牌文件（不打印内容）"),
                Err(err) => eprintln!("[qio] 写入注入的会话令牌失败：{err}"),
            }
        }
    }
    let runtime = Arc::new(ShellRuntime {
        port,
        token_path,
        models_dir: Mutex::new(None),
        python_dir: Mutex::new(None),
        child: Mutex::new(None),
        backend_root: Mutex::new(None),
        lease_path: Mutex::new(None),
        residual_pids: Mutex::new(Vec::new()),
        job,
        job_active: AtomicBool::new(false),
        // 启动准备中：后台准备完成后才允许拉起后端（见 launch_backend_at_startup）
        phase: Mutex::new(BackendPhase::Preparing),
        // R9 §11：真正退出与「隐藏到托盘」是两条路；只有前者会置退出闸门。
        quitting: AtomicBool::new(false),
        // 壳侧关闭行为兜底：前端会同步一次；未同步时壳自己读后端设置。
        close_behavior: Mutex::new(None),
        close_requests: close_request::CloseCoordinator::new(ASK_FALLBACK_WAIT),
        // 交互式退出的单一状态机（准备握手 / 最终关闭 / failed 待处理）。
        quits: QuitCoordinator::with_defaults(),
        // 前端 boot 成功且退出事件监听装好后由 qio_frontend_ready 置位。
        frontend_ready: AtomicBool::new(false),
        // 壳侧异常退出确认框防重入（同一时刻只允许一个原生模态框）。
        abnormal_exit_dialog_open: AtomicBool::new(false),
        // 只有 exit_app 调度后（或 Tauri 重启交接）才放行 ExitRequested。
        exit_authorized: AtomicBool::new(false),
        exit_scheduled: AtomicBool::new(false),
        // 启动时尚未拉起后端：没有需要核验的后端进程。拉起时置 false，核验停止后置 true。
        backend_verified_stopped: AtomicBool::new(true),
        reset_running: AtomicBool::new(false),
        webview_data_dir: Mutex::new(None),
        startup_reset: Mutex::new(None),
    });
    let runtime_for_setup = Arc::clone(&runtime);

    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        // 应用内更新：updater（检查/下载/校验/安装）+ process（装完重启）。
        // 两者都在 Rust 侧工作，前端只通过插件 API 驱动，不需要放宽 CSP。
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .setup(move |app| {
            // 日志插件**在这里**注册（AppHandle::plugin 返回 Result），而不是在 Builder 链上：
            // Builder::plugin 的初始化错误会在 build() 里变成 panic（用户看到"双击没反应"），
            // 而日志只是诊断手段、不是运行前提。注册失败就退回控制台并说明原因，应用照常启动。
            //
            // 按「文件夹 → 控制台」顺序试：装到文件里最好，但**任何一个能成就行**。
            // 每个失败原因都留档（数据目录 → 安装目录 → stderr），不能只在控制台上喊一声 ——
            // 安装态下没有控制台可看。2026-10-03 实测：文件夹目标会报 `拒绝访问 (os error 5)`，
            // 用户据此能知道该去查什么（目录权限/杀软）。
            let mut log_errors: Vec<String> = Vec::new();
            let mut log_ok = false;
            for (label, plugin) in [
                ("数据目录文件", folder_logger()),
                ("插件默认日志目录", logdir_logger()),
                ("控制台", console_logger()),
            ] {
                match app.handle().plugin(plugin) {
                    Ok(()) => {
                        log_ok = true;
                        eprintln!("[qio] 日志落点：{label}");
                        break;
                    }
                    Err(err) => log_errors.push(format!("{label}目标初始化失败：{err}")),
                }
            }
            if !log_ok {
                let detail = format!(
                    "QIO-LOG-INIT-FAILED\n原因：{}\n说明：日志不可用不影响使用，但排查时只能靠这一行。",
                    log_errors.join("；")
                );
                eprintln!("[qio] {detail}");
                report_startup_error(&detail);
            }
            // 「直连」这个结论要真的生效：壳自己按操作决定代理，不让底层 HTTP 客户端再自动挑
            // 系统代理（reqwest 的 system-proxy 会直接读 Windows 设置，只清环境变量不够）。
            // 这不是「按操作改进程环境变量」—— 它是一次性常量，且后端子进程会显式清掉它
            // （见 backend_launch 里的 NO_PROXY=""）。
            install_direct_fallback_guard();

            // 0.3.2 窗口层：程序化建窗（tauri.conf.json 的 app.windows 已清空）。
            // 必须在托盘/后端之前：关闭行为、托盘恢复、ownership 的 WM_CLOSE 兜底
            // 都以 main 窗口存在为前提；窗口 label 必须保持 "main"（capabilities 依赖）。
            // Windows 用窗口层（透明圆角 + overlay + poll）；其它平台只建普通主窗口，
            // 保证 Linux CI 的 \`cargo check\` 不触碰 Win32 API。
            // 重置收尾：旧进程已退出、窗口还没创建，此刻才能安全删除 WebView 持久状态。
            // 正常首次启动必须等这一步成功之后才继续（否则会把旧 WebView 状态带进新会话）。
            let webview_dir = if cfg!(debug_assertions) {
                std::env::var("QIO_WEBVIEW_DATA_DIR")
                    .ok()
                    .filter(|value| !value.trim().is_empty())
                    .map(PathBuf::from)
                    .unwrap_or_else(|| {
                        app.path().app_local_data_dir().unwrap_or_else(|err| {
                            log::warn!(
                                "[qio] 解析 WebView 数据目录失败，退回数据目录下 webview：{err}"
                            );
                            data_dir().join("webview")
                        })
                    })
            } else {
                app.path().app_local_data_dir().unwrap_or_else(|err| {
                    log::warn!("[qio] 解析 WebView 数据目录失败，退回数据目录下 webview：{err}");
                    data_dir().join("webview")
                })
            };
            *lock(&runtime_for_setup.webview_data_dir) = Some(webview_dir.clone());
            // 应用配置解析出的**默认** WebView 目录（不含 debug 的环境覆盖）：
            // 旧记录没有已确认范围时，只能用它证明「原目标」。
            let default_webview = app
                .path()
                .app_local_data_dir()
                .unwrap_or_else(|_| data_dir().join("webview"));
            let journal_path = reset::journal_path(&data_dir());
            let mut startup_reset: Option<reset::ResetStatus> = None;
            match reset::read_journal_at(&journal_path) {
                Ok(Some(mut item)) => {
                    let webview_stage = item.state != reset::STATE_COMPLETE
                        && (item.stage == reset::STAGE_RESTART
                            || item.stage == reset::STAGE_WEBVIEW);
                    if webview_stage {
                        log::info!(
                            "[qio] 启动时发现待完成的 WebView 清理（阶段 {}）：先核对范围再决定清理",
                            item.stage
                        );
                        // P1：建窗与删除文件之前，把本次解析出的范围与用户确认时记录的范围
                        // 核对一次，并复用同一套归属/保护目录/链接边界校验。数据库与归档
                        // 在前一阶段已被删除属于正常状态（比较路径，不要求文件还在）。
                        let checked = match runtime_for_setup.reset_targets() {
                            Ok(targets) => {
                                let current = targets.scope();
                                let scoped = if item.scope.is_some() {
                                    reset::verify_webview_scope(&item, &current)
                                } else {
                                    // 旧记录没有已确认范围：只按可信记录恢复原目标。
                                    reset::reconstruct_legacy_scope(&current, &default_webview)
                                        .map(|recovered| {
                                            item.scope = Some(recovered);
                                        })
                                };
                                scoped.and_then(|()| {
                                    reset::preflight_targets(&targets).map_err(|detail| {
                                        format!("清理范围校验没有通过：{detail}")
                                    })
                                })
                            }
                            Err(detail) => Err(detail),
                        };
                        match checked {
                            Ok(()) => {
                                // 先把（旧记录补出来的）范围落盘，再删 WebView 持久状态。
                                if let Err(err) = reset::write_journal_at(&journal_path, &item) {
                                    log::warn!("[qio] 重置进度写入失败：{err}");
                                }
                                match reset::cleanup_webview_with_retry(
                                    &webview_dir,
                                    WEBVIEW_CLEANUP_RETRY_BUDGET,
                                ) {
                                    Ok(removed) => {
                                        log::info!(
                                            "[qio] WebView 持久状态已清理：{}（实际删除={removed}）",
                                            webview_dir.display()
                                        );
                                        if let Err(err) = reset::clear_journal_at(&journal_path) {
                                            log::warn!(
                                                "[qio] 删除重置进度失败，改写为完成态：{err}"
                                            );
                                            reset::touch(
                                                &mut item,
                                                reset::STATE_COMPLETE,
                                                reset::STAGE_RESTART,
                                                "重置已完成",
                                            );
                                            let _ = reset::write_journal_at(&journal_path, &item);
                                        }
                                    }
                                    Err(detail) => {
                                        reset::touch(
                                            &mut item,
                                            reset::STATE_FAILED,
                                            reset::STAGE_WEBVIEW,
                                            &detail,
                                        );
                                        let _ = reset::write_journal_at(&journal_path, &item);
                                        startup_reset = Some(reset::status_from(Some(&item)));
                                        log::error!("[qio] WebView 持久状态清理失败：{detail}");
                                    }
                                }
                            }
                            Err(detail) => {
                                // 范围不一致：**一处目录都不删**，保留原来确认的范围与 WebView
                                // 待清理阶段，显示「重置尚未完成」+ 具体原因，等用户恢复原配置。
                                reset::touch(
                                    &mut item,
                                    reset::STATE_FAILED,
                                    reset::STAGE_WEBVIEW,
                                    &detail,
                                );
                                let _ = reset::write_journal_at(&journal_path, &item);
                                startup_reset = Some(reset::status_from(Some(&item)));
                                log::error!(
                                    "[qio] 重置范围核对没有通过，WebView 清理暂停：{detail}"
                                );
                            }
                        }
                    } else if item.state != reset::STATE_COMPLETE {
                        startup_reset = Some(reset::status_from(Some(&item)));
                    } else {
                        let _ = reset::clear_journal_at(&journal_path);
                    }
                }
                Ok(None) => {}
                Err(err) => {
                    log::error!("[qio] 重置进度不可读：{err}");
                    startup_reset = Some(reset::ResetStatus {
                        pending: true,
                        state: reset::STATE_FAILED.to_string(),
                        stage: String::new(),
                        stage_label: "重置进度不可读".to_string(),
                        detail: err,
                        can_retry: true,
                    });
                }
            }
            let pending_reset_at_startup = startup_reset.is_some();
            *lock(&runtime_for_setup.startup_reset) = startup_reset;

            create_and_init_main_window(app.handle())?;
            app.manage(Arc::clone(&runtime_for_setup));
            // 全机单实例：窗口已就绪 → 开始监听「同会话重复启动」的激活事件。
            // 事件在取锁后立刻创建（手动手重置）：首个实例仍在启动时到达的激活不会丢，
            // 这里启动监听后立刻会被处理（show + unminimize + focus，不重建窗口/后端）。
            single_instance::spawn_activation_listener(app.handle().clone());
            // R9 §11：系统托盘。创建失败只降级（关闭行为仍可用），不让应用起不来。
            if let Err(err) = setup_tray(app.handle()) {
                log::error!(
                    "[qio] 系统托盘创建失败（关闭到托盘的选项会降级为每次询问）：{err}"
                );
            }
            // 有未完成重置时**绝不**拉起正常后端：否则审批恢复、互动任务恢复、
            // 记忆维护和自动化调度会在清理前重新跑起来，旧数据也会被再次打开。
            // 先让 App 显示「重置尚未完成」；用户点「继续重置」时由 qio_reset_start
            // 走最小凭据清理/文件清理路径，全部完成后自动重启进入首次引导。
            if pending_reset_at_startup {
                log::warn!(
                    "[qio] 启动时存在未完成重置：跳过正常后端启动与后台恢复，等待用户继续重置"
                );
            } else {
                // 窗口先可用：代理探测、模型准备、拉起后端全部在后台完成（见函数注释）。
                start_backend_in_background(app.handle().clone(), Arc::clone(&runtime_for_setup));
            }
            Ok(())
        })
        // R9 §11：标题条关闭 / 系统 CloseRequested / Alt+F4 统一进入壳侧处理。
        //
        // 真机 install_e2e 实测的教训：关闭行为**不能只由前端判定** —— 前端启动握手异常时
        // 点 X 会毫无反应。这里先拦下默认关窗，再在后台线程里由壳自己解析并执行
        // ask / tray / quit（前端只负责 ask 的确认框）。
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                // 任何关闭都先拦下：默认关窗会销毁窗口并触发 ExitRequested/Exit，可能绕过
                // 保存准备握手与后端收尾（尤其退出中）。真正的退出只由退出任务在核验后
                // 通过 exit_app 触发；ExitRequested 还有第二道闸门（见 run 回调）。
                api.prevent_close();
                let app = window.app_handle();
                let Some(state) = app.try_state::<Arc<ShellRuntime>>() else {
                    log::warn!("[qio] 关闭请求：运行时状态尚未注册，忽略（等待初始化完成）");
                    return;
                };
                if state.quits.is_active() || state.is_quitting() {
                    if state.quits.needs_abnormal_exit_confirm() {
                        // 前端已就绪但退出准备失联：再次关闭/Alt+F4 打开壳侧原生确认
                        // （后台线程、原子防重入；不持锁、不阻塞事件循环）。
                        log::info!("[qio] 退出准备等待前端响应中：再次关闭触发壳侧异常退出确认");
                        let runtime = Arc::clone(state.inner());
                        let handle = app.clone();
                        std::thread::spawn(move || show_abnormal_exit_confirm(&handle, &runtime));
                    } else {
                        // 已有退出流程（准备/最终关闭/失败待处理/已核验）：不重复进入，也不放行默认关窗。
                        log::info!(
                            "[qio] 已有退出流程（{}）：忽略重复的窗口关闭（已阻止默认关窗）",
                            state.quits.state().label()
                        );
                    }
                    return;
                }
                let runtime = Arc::clone(state.inner());
                let handle = app.clone();
                std::thread::spawn(move || handle_shell_close(handle, runtime));
            }
        })
        .invoke_handler(tauri::generate_handler![
            qio_backend_info,
            // R9 §11：关闭行为 / 托盘 / 真正退出的唯一入口（幂等）。
            request_close,
            // 前端同步关闭行为给壳侧兜底 + ask 事件 ACK（壳侧不依赖 IPC 也能关窗）。
            qio_set_close_behavior,
            qio_close_ack,
            qio_close_cancel,
            // 前端启动成功（boot ready + 退出事件监听装好）后登记就绪。
            qio_frontend_ready,
            // 退出准备握手 / 状态查询 / 继续等待 / 用户确认后的强制退出（与前端 D 的协议）。
            qio_quit_prepare_ack,
            qio_quit_ready,
            qio_quit_status,
            qio_quit_continue_wait,
            qio_force_quit,
            qio_prepare_for_update,
            qio_restore_backend,
            qio_refresh_updater_proxy,
            // 模型包就绪状态（M2-1）：只读清单与本地指纹，不联网。
            qio_model_pack_status,
            // 模型包安装（M2-2）：迁移 / 下载 / 解包 / 发布；失败只返回错误，不影响启动。
            qio_model_pack_install,
            // 增量更新（M3a）：准备只下载到 staging，应用只拉起 helper；退出仍走 request_close。
            qio_update_prepare,
            qio_update_apply,
            // 更新重启交接：前端请求插件重启**之前**置位同会话交接事件（见 single_instance）。
            qio_arm_relaunch,
            // 「重置 QIO」：状态查询（启动前先判定）+ 唯一执行入口（成功会重启应用）。
            qio_reset_status,
            qio_reset_start,
            // 附件：点击「附件」时的原生文件选择（Win32 对话框给真实路径；不新增 crate）
            attachment_picker::pick_attachment_file,
            // R9：源文件引用入口——一次性返回真实路径与元信息（文件卡/附件来源登记用）。
            attachment_picker::pick_attachment_source,
            attachment_picker::pick_attachment_file_available,
            // 附件：打开 / 在文件夹中显示（可执行 / 脚本类只给后者 —— 不自动执行）
            attachment_picker::open_attachment_path,
            attachment_picker::reveal_attachment_path,
            // 0.3.2 窗口层 IPC（spec §3.3）：命中布局上报 / 首屏 runtime / 窗口动作 /
            // 穿透诊断；自定义命令不走 capability，capabilities/default.json 不需要改。
            window_ipc::qio_set_hit_regions,
            window_ipc::qio_get_window_frame,
            window_ipc::qio_window_action,
            window_ipc::qio_set_passthrough
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(move |app, event| match event {
            RunEvent::ExitRequested { api, code, .. } => {
                // 默认的「窗口都没了 → 退出」/外部退出请求不得绕过退出流程：只有我们自己
                // 通过 exit_app 调度的退出（exit_authorized 已置位）或 Tauri 重启交接放行。
                let restart = code == Some(tauri::RESTART_EXIT_CODE);
                if restart
                    || runtime.exit_authorized.load(Ordering::SeqCst)
                    || runtime.quits.is_verified()
                {
                    return;
                }
                log::warn!(
                    "[qio] 阻止未经核验的退出请求（quit state={}，code={code:?}）：退出必须由退出任务完成收尾",
                    runtime.quits.state().label()
                );
                api.prevent_exit();
            }
            RunEvent::Exit => {
                // 0.3.2：先停 poll（join 最多一个 8ms 周期）、销毁 overlay，再收尾后端。
                shutdown_window_layer(app);
                shutdown_runtime(&runtime);
            }
            _ => {}
        });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::process::{Child, Command, Stdio};

    fn temp_dir(name: &str) -> PathBuf {
        let mut dir = std::env::temp_dir();
        dir.push(format!("qio-model-sync-{}-{}", name, std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// 本轮 C 新增测试专用临时目录（%TEMP%\qio-pm-exit-c-*；测试结束清理）。
    fn pm_exit_temp_dir(name: &str) -> PathBuf {
        let mut dir = std::env::temp_dir();
        dir.push(format!("qio-pm-exit-c-{}-{}", name, std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// 造一个内置模型目录：清单里的 `bytes` 与 `sha256` 都是**真实**值
    /// （发布路径会逐字节核对，假的哈希连自己都发布不出去）。
    fn write_bundle(bundled: &Path, body: &[u8]) -> String {
        fs::create_dir_all(bundled).unwrap();
        fs::write(bundled.join("model.onnx"), body).unwrap();
        fs::write(bundled.join("tokenizer.json"), b"{}").unwrap();
        fs::write(bundled.join("NOTICE.txt"), b"notice").unwrap();
        let sha = sha256_file(&bundled.join("model.onnx")).unwrap();
        let manifest = serde_json::json!({
            "name": "bge-small-zh-v1.5",
            "default": "model.onnx",
            "files": [
                {"file": "model.onnx", "precision": "fp32", "bytes": body.len(), "sha256": sha}
            ]
        });
        let fingerprint = model_fingerprint(&manifest);
        fs::write(
            bundled.join("model_manifest.json"),
            serde_json::to_string(&manifest).unwrap(),
        )
        .unwrap();
        fingerprint
    }

    /// 目标目录里的临时文件（发布中途的残留）。
    fn temp_files_in(target: &Path) -> Vec<String> {
        fs::read_dir(target)
            .map(|entries| {
                entries
                    .flatten()
                    .map(|entry| entry.file_name().to_string_lossy().to_string())
                    .filter(|name| name.contains(PUBLISH_TEMP_MARK))
                    .collect()
            })
            .unwrap_or_default()
    }

    #[test]
    fn copies_bundle_into_data_dir_and_skips_second_time() {
        let root = temp_dir("copy");
        let bundled = root.join("bundled");
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");
        let fingerprint = write_bundle(&bundled, b"fake-onnx-bytes");

        assert_eq!(sync_model_dir(&bundled, &target).unwrap(), SyncOutcome::Copied);
        assert!(target.join("model.onnx").exists());
        assert!(target.join("tokenizer.json").exists());
        // 许可证/声明是可选的：这里没放，也必须复制成功（不该因为它禁用语义检索）
        assert!(target.join("model_manifest.json").exists());
        assert_eq!(
            fs::read_to_string(target.join(".ready")).unwrap().trim(),
            fingerprint
        );
        // 原子发布：目录里不许留下临时文件
        assert!(
            temp_files_in(&target).is_empty(),
            "发布后不该有临时文件：{:?}",
            temp_files_in(&target)
        );

        // 第二次：内容一致 → 跳过复制（幂等）
        assert_eq!(
            sync_model_dir(&bundled, &target).unwrap(),
            SyncOutcome::AlreadyPresent
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn refreshes_when_the_bundled_model_changes() {
        let root = temp_dir("refresh");
        let bundled = root.join("bundled");
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");
        write_bundle(&bundled, b"old-model-bytes");
        sync_model_dir(&bundled, &target).unwrap();

        // 升级换了模型（哈希变了）→ 必须重写
        write_bundle(&bundled, b"new-model-bytes!!");
        assert_eq!(sync_model_dir(&bundled, &target).unwrap(), SyncOutcome::Copied);
        assert_eq!(
            fs::read_to_string(target.join(".ready")).unwrap().trim(),
            model_fingerprint(
                &serde_json::from_str(&fs::read_to_string(bundled.join("model_manifest.json")).unwrap())
                    .unwrap()
            )
        );
        assert_eq!(
            fs::read(target.join("model.onnx")).unwrap(),
            b"new-model-bytes!!".to_vec()
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn missing_manifest_is_an_error_not_a_silent_success() {
        let root = temp_dir("missing");
        let bundled = root.join("bundled");
        fs::create_dir_all(&bundled).unwrap();
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");

        assert!(sync_model_dir(&bundled, &target).is_err());
        assert!(!target.join(".ready").exists());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_matching_ready_marker_over_a_truncated_file_is_republished() {
        // 多实例共享数据目录时最危险的状态：`.ready` 匹配 + 文件存在，但内容是半成品。
        // 旧实现只查 exists() → 永久跳过复制（语义检索静默失效）；新实现必须重做。
        let root = temp_dir("truncated");
        let bundled = root.join("bundled");
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");
        write_bundle(&bundled, b"fake-onnx-bytes");
        assert_eq!(sync_model_dir(&bundled, &target).unwrap(), SyncOutcome::Copied);

        // 模拟"另一个实例写到一半就崩了"：截断目标文件，`.ready` 原样留着
        fs::write(target.join("model.onnx"), b"fake").unwrap();
        assert_eq!(
            sync_model_dir(&bundled, &target).unwrap(),
            SyncOutcome::Copied,
            "半成品不得被当成就绪"
        );
        assert_eq!(
            fs::read(target.join("model.onnx")).unwrap(),
            b"fake-onnx-bytes".to_vec()
        );
        assert!(temp_files_in(&target).is_empty());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_matching_ready_marker_over_same_size_wrong_content_is_caught_by_hash() {
        // 体积判据挡不住"同体积但内容不对"（例如并发混写）。清单声明了 sha256，
        // 发布/校验就必须用哈希 —— 这条用例把"至少大小，能做哈希更好"钉在哈希这一档。
        let root = temp_dir("hashcheck");
        let bundled = root.join("bundled");
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");
        write_bundle(&bundled, b"fake-onnx-bytes");
        assert_eq!(sync_model_dir(&bundled, &target).unwrap(), SyncOutcome::Copied);

        fs::write(target.join("model.onnx"), b"FAKE-ONNX-BYTES").unwrap(); // 同体积，内容不同
        assert_eq!(
            sync_model_dir(&bundled, &target).unwrap(),
            SyncOutcome::Copied,
            "同体积的错内容必须靠哈希发现"
        );
        assert_eq!(
            fs::read(target.join("model.onnx")).unwrap(),
            b"fake-onnx-bytes".to_vec()
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_failed_publish_leaves_no_ready_marker_and_no_temp_files() {
        // 发布失败（这里用"清单声明的哈希与内置内容不符"构造）→ 不许留下假 ready、
        // 不许留下临时文件；下次启动还能重做。
        let root = temp_dir("failpublish");
        let bundled = root.join("bundled");
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");
        write_bundle(&bundled, b"fake-onnx-bytes");
        // 把清单里的哈希改成错的（内容不变）
        let manifest_path = bundled.join("model_manifest.json");
        let mut manifest: serde_json::Value =
            serde_json::from_str(&fs::read_to_string(&manifest_path).unwrap()).unwrap();
        manifest["files"][0]["sha256"] = serde_json::json!("0".repeat(64));
        fs::write(&manifest_path, serde_json::to_string(&manifest).unwrap()).unwrap();

        let err = sync_model_dir(&bundled, &target).unwrap_err();
        assert!(err.contains("哈希"), "失败原因要说清是哈希不符：{err}");
        assert!(
            !target.join(".ready").exists(),
            "失败之后不许留下 .ready（假 ready）"
        );
        assert!(temp_files_in(&target).is_empty(), "失败要清掉自己的临时文件");

        // 修好清单之后重做必须成功（可恢复）
        write_bundle(&bundled, b"fake-onnx-bytes");
        assert_eq!(sync_model_dir(&bundled, &target).unwrap(), SyncOutcome::Copied);
        assert_eq!(
            fs::read(target.join("model.onnx")).unwrap(),
            b"fake-onnx-bytes".to_vec()
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn stale_publish_temps_are_cleaned_and_fresh_ones_are_left_alone() {
        // 崩溃残留（老）要清掉；另一实例正在写的（新）绝不能碰。
        let root = temp_dir("staletemp");
        let bundled = root.join("bundled");
        let target = root.join("data").join("models").join("bge-small-zh-v1.5");
        write_bundle(&bundled, b"fake-onnx-bytes");
        fs::create_dir_all(&target).unwrap();

        let stale = target.join(format!("model.onnx{PUBLISH_TEMP_MARK}999-1"));
        let fresh = target.join(format!("tokenizer.json{PUBLISH_TEMP_MARK}999-2"));
        fs::write(&stale, b"half").unwrap();
        fs::write(&fresh, b"in-progress").unwrap();
        // 把 stale 的修改时间拨到 2 小时前
        let old = std::time::SystemTime::now() - Duration::from_secs(2 * 60 * 60);
        fs::File::options()
            .write(true)
            .open(&stale)
            .unwrap()
            .set_modified(old)
            .unwrap();

        assert_eq!(sync_model_dir(&bundled, &target).unwrap(), SyncOutcome::Copied);
        assert!(!stale.exists(), "过期的临时文件要被清掉");
        assert!(fresh.exists(), "另一实例正在写的临时文件不许碰");
        let _ = fs::remove_dir_all(&root);
    }

    // 代理相关的测试（优先级、总预算、系统代理值解析、可达性、有界解析器）随实现一起
    // 挪到了 `updater_net`；跑命令的硬超时测试在 `qio_core::ownership`。

    /// 测试用：写失效标记（与后端 JSON 协议一致）。
    fn write_close_behavior_invalidator(sidecar_path: &Path, sha256: &str) -> PathBuf {
        let marker = close_behavior_invalidator_path(sidecar_path);
        let payload = serde_json::json!({
            "version": 1,
            "sha256": sha256,
            "created_at": 1_700_000_000u64,
            "reason": "test",
        });
        fs::write(&marker, serde_json::to_vec(&payload).unwrap()).unwrap();
        marker
    }

    fn close_behavior_sha256_for_test(text: &str) -> String {
        close_behavior_sha256_hex(text.as_bytes())
    }

    /// 测试用：把真实临时目录里的 sidecar 依次经过壳侧读取与纯解析函数，
    /// 返回「壳最终解析值 + 后端 HTTP 调用次数」。
    fn resolve_close_behavior_from_dir(
        sidecar_path: &Path,
        cached: Option<&str>,
        backend: Option<&str>,
    ) -> (String, usize) {
        let sidecar = read_close_behavior_sidecar_at(sidecar_path);
        let mut backend_calls = 0usize;
        let resolved = resolve_close_behavior_order(
            None,
            sidecar,
            cached.map(str::to_string),
            || {
                backend_calls += 1;
                backend.map(str::to_string)
            },
        );
        (resolved, backend_calls)
    }

    fn set_close_behavior_mtime(path: &Path, modified: SystemTime) {
        fs::File::options()
            .write(true)
            .open(path)
            .unwrap()
            .set_modified(modified)
            .unwrap();
    }

    #[test]
    fn close_behavior_prefers_valid_sidecar_and_falls_back_to_backend_on_conflict_or_missing() {
        let mut backend_calls = 0usize;
        // 有效 sidecar（后端 API 同步）与前端缓存一致或缓存缺失时直接采用，不发 HTTP。
        let resolved = resolve_close_behavior_order(
            None,
            Some("tray".into()),
            Some("tray".into()),
            || {
                backend_calls += 1;
                Some("ask".into())
            },
        );
        assert_eq!(resolved, "tray");
        assert_eq!(backend_calls, 0, "sidecar 与缓存一致时不得回读后端 HTTP");

        let resolved = resolve_close_behavior_order(None, Some("tray".into()), None, || {
            backend_calls += 1;
            Some("ask".into())
        });
        assert_eq!(resolved, "tray", "sidecar 有效且前端缓存缺失时信任 sidecar");
        assert_eq!(backend_calls, 0, "sidecar 有效时不得回读后端 HTTP");

        // 前后端值冲突（sidecar 与缓存都存在且不同）：不得直接信任何一边，回退后端。
        let resolved = resolve_close_behavior_order(
            None,
            Some("tray".into()),
            Some("quit".into()),
            || {
                backend_calls += 1;
                Some("ask".into())
            },
        );
        assert_eq!(resolved, "ask", "sidecar 与前端缓存冲突时必须回退后端设置");
        assert_eq!(backend_calls, 1);

        // sidecar 缺失（含损坏/过期/被失效标记命中的读取结果 None）时回退后端；
        // 旧缓存不单独可信（问题 2 语义调整：不再“缺失走缓存”）。
        let resolved = resolve_close_behavior_order(None, None, Some("tray".into()), || {
            backend_calls += 1;
            Some("quit".into())
        });
        assert_eq!(resolved, "quit", "sidecar 缺失时回退后端，不再直接信任旧缓存");
        assert_eq!(backend_calls, 2);

        // 环境覆盖优先于 sidecar 与缓存。
        let resolved = resolve_close_behavior_order(
            Some("quit".into()),
            Some("tray".into()),
            Some("ask".into()),
            || {
                backend_calls += 1;
                Some("tray".into())
            },
        );
        assert_eq!(resolved, "quit", "QIO_CLOSE_BEHAVIOR 环境覆盖优先");
        assert_eq!(backend_calls, 2);

        // sidecar 与缓存都缺失才读后端设置。
        let resolved = resolve_close_behavior_order(None, None, None, || {
            backend_calls += 1;
            Some("quit".into())
        });
        assert_eq!(resolved, "quit", "sidecar 与缓存缺失时读后端设置");
        assert_eq!(backend_calls, 3);

        let resolved = resolve_close_behavior_order(None, None, None, || None);
        assert_eq!(resolved, "ask", "都不可用时安全回退 ask");
    }

    #[test]
    fn close_behavior_sidecar_parses_valid_values_and_falls_back_on_missing_or_invalid() {
        // 解析：大小写/首尾空白容忍；非法值返回 None（调用方回退后端）。
        assert_eq!(parse_close_behavior("tray"), Some("tray".to_string()));
        assert_eq!(parse_close_behavior(" QUIT\n"), Some("quit".to_string()));
        assert_eq!(parse_close_behavior("ask\r\n"), Some("ask".to_string()));
        assert_eq!(parse_close_behavior("hide"), None);
        assert_eq!(parse_close_behavior(""), None);

        // 文件：合法值即时生效（覆盖旧内容）；缺失/非法返回 None。
        let dir = pm_exit_temp_dir("close-behavior-sidecar");
        let path = dir.join("ui-close-behavior");
        assert_eq!(read_close_behavior_sidecar_at(&path), None, "缺失文件必须安全回退");
        fs::write(&path, b"tray\n").unwrap();
        assert_eq!(read_close_behavior_sidecar_at(&path), Some("tray".to_string()));
        fs::write(&path, b"quit").unwrap();
        assert_eq!(
            read_close_behavior_sidecar_at(&path),
            Some("quit".to_string()),
            "API 改设置后 sidecar 覆写应即时生效"
        );
        fs::write(&path, b"not-a-behavior").unwrap();
        assert_eq!(read_close_behavior_sidecar_at(&path), None, "非法值回退后端");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn close_behavior_ttl_and_invalidator_protocol_are_enforced() {
        let dir = pm_exit_temp_dir("close-behavior-ttl-marker");
        let sidecar = dir.join("ui-close-behavior");
        let now = SystemTime::now();
        fs::write(&sidecar, b"quit").unwrap();
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            Some("quit".to_string())
        );

        // TTL：7 天内旧文件仍有效；超过 7 天视为过期（回退后端，不信任旧值）。
        set_close_behavior_mtime(&sidecar, now - Duration::from_secs(6 * 24 * 60 * 60));
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            Some("quit".to_string()),
            "TTL 内（6 天）仍有效"
        );
        set_close_behavior_mtime(&sidecar, now - Duration::from_secs(8 * 24 * 60 * 60));
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            None,
            "超过 7 天 TTL 的 sidecar 必须视为无效"
        );

        // 注入 now 验证边界：恰好 TTL 仍有效，超过 1 秒即过期。
        let base = SystemTime::UNIX_EPOCH + Duration::from_secs(1_700_000_000);
        fs::write(&sidecar, b"quit").unwrap();
        set_close_behavior_mtime(&sidecar, base);
        assert_eq!(
            read_close_behavior_sidecar_at_with(
                &sidecar,
                base + CLOSE_BEHAVIOR_SIDECAR_TTL,
                CLOSE_BEHAVIOR_SIDECAR_TTL
            ),
            Some("quit".to_string())
        );
        assert_eq!(
            read_close_behavior_sidecar_at_with(
                &sidecar,
                base + CLOSE_BEHAVIOR_SIDECAR_TTL + Duration::from_secs(1),
                CLOSE_BEHAVIOR_SIDECAR_TTL
            ),
            None
        );
        // 时钟回拨/未来 mtime 无法证明新鲜度：按过期处理（不当作永久新鲜）。
        set_close_behavior_mtime(&sidecar, base + Duration::from_secs(3600));
        assert_eq!(
            read_close_behavior_sidecar_at_with(&sidecar, base, CLOSE_BEHAVIOR_SIDECAR_TTL),
            None,
            "mtime 晚于当前时钟时按无法确认新鲜度处理"
        );

        // 恢复正常 mtime；失效标记按「旧 sidecar 原始字节 sha256」精确命中。
        fs::write(&sidecar, b"quit").unwrap();
        let marker =
            write_close_behavior_invalidator(&sidecar, &close_behavior_sha256_for_test("quit"));
        assert_eq!(
            marker,
            dir.join("ui-close-behavior.invalid"),
            "标记协议文件名必须与后端一致"
        );
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            None,
            "失效标记命中旧 sidecar 时不得信任旧值"
        );
        // 命中旧值但 DB 已是新值：壳回退后端拿新值。
        let (resolved, calls) =
            resolve_close_behavior_from_dir(&sidecar, Some("quit"), Some("ask"));
        assert_eq!(resolved, "ask");
        assert_eq!(calls, 1, "失效标记命中时必须回退后端确认");

        // 标记记录的是旧内容：sidecar 被成功改写为新值后，旧标记不会误伤新值。
        fs::write(&sidecar, b"tray").unwrap();
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            Some("tray".to_string()),
            "旧标记只命中相同原始字节，不影响新内容"
        );

        // 通配失效（*）、损坏标记、缺 sha256 都保守视为失效。
        write_close_behavior_invalidator(&sidecar, "*");
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            None,
            "通配失效必须拦截任何 sidecar"
        );
        fs::write(&marker, b"{not json").unwrap();
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            None,
            "损坏的标记保守视为失效"
        );
        fs::write(&marker, b"{\"version\":1}").unwrap();
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            None,
            "缺 sha256 的标记保守视为失效"
        );
        let _ = fs::remove_file(&marker);
        assert_eq!(
            read_close_behavior_sidecar_at(&sidecar),
            Some("tray".to_string())
        );

        // 损坏 sidecar：非法值/非 UTF-8 均回退。
        fs::write(&sidecar, b"not-a-behavior").unwrap();
        assert_eq!(read_close_behavior_sidecar_at(&sidecar), None);
        fs::write(&sidecar, [0xffu8, 0xfe, 0xfd]).unwrap();
        assert_eq!(read_close_behavior_sidecar_at(&sidecar), None);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn close_behavior_fallback_failure_uses_ask_not_stale_cache() {
        let dir = pm_exit_temp_dir("close-behavior-fallback");
        let sidecar = dir.join("ui-close-behavior");

        // 缺失：即使前端缓存是 quit，sidecar 缺失时也不能直接信任缓存。
        let (resolved, calls) = resolve_close_behavior_from_dir(&sidecar, Some("quit"), None);
        assert_eq!(resolved, "ask", "sidecar 缺失且后端不可达时必须 ask，不回退旧缓存");
        assert_eq!(calls, 1);

        // 损坏：缓存 quit、后端不可达 → ask。
        fs::write(&sidecar, b"garbage").unwrap();
        let (resolved, calls) = resolve_close_behavior_from_dir(&sidecar, Some("quit"), None);
        assert_eq!(resolved, "ask");
        assert_eq!(calls, 1);

        // 过期：缓存与 sidecar 都是 quit，但 sidecar 已过期；后端不可达 → ask。
        fs::write(&sidecar, b"quit").unwrap();
        set_close_behavior_mtime(
            &sidecar,
            SystemTime::now() - Duration::from_secs(8 * 24 * 60 * 60),
        );
        let (resolved, calls) = resolve_close_behavior_from_dir(&sidecar, Some("quit"), None);
        assert_eq!(resolved, "ask", "sidecar 过期且后端不可达时 ask，不回退旧缓存");
        assert_eq!(calls, 1);

        // 冲突：sidecar tray、缓存 quit，后端不可达 → ask（不选任何一边的旧值）。
        fs::write(&sidecar, b"tray").unwrap();
        let (resolved, calls) = resolve_close_behavior_from_dir(&sidecar, Some("quit"), None);
        assert_eq!(resolved, "ask", "前后端冲突且后端不可达时必须 ask");
        assert_eq!(calls, 1);

        // 失效标记命中旧 sidecar（tray）、缓存也是旧值、后端不可达 → ask。
        write_close_behavior_invalidator(&sidecar, &close_behavior_sha256_for_test("tray"));
        let (resolved, calls) = resolve_close_behavior_from_dir(&sidecar, Some("tray"), None);
        assert_eq!(resolved, "ask", "失效标记命中且后端不可达时 ask，不回退旧缓存");
        assert_eq!(calls, 1);

        // 对照：正常有效 sidecar 与缓存一致时全程不调用后端。
        let _ = fs::remove_file(close_behavior_invalidator_path(&sidecar));
        fs::write(&sidecar, b"tray").unwrap();
        let (resolved, calls) =
            resolve_close_behavior_from_dir(&sidecar, Some("tray"), Some("quit"));
        assert_eq!(resolved, "tray");
        assert_eq!(calls, 0, "正常有效 sidecar 命中不得发 HTTP");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn close_behavior_marker_hit_old_sidecar_falls_back_to_new_backend_value() {
        let dir = pm_exit_temp_dir("close-behavior-marker-db");
        let sidecar = dir.join("ui-close-behavior");
        fs::write(&sidecar, b"quit").unwrap();
        write_close_behavior_invalidator(&sidecar, &close_behavior_sha256_for_test("quit"));
        // 旧文件仍是 quit，但标记命中；DB 已是 ask：壳必须回退后端拿到 ask。
        let (resolved, calls) =
            resolve_close_behavior_from_dir(&sidecar, Some("quit"), Some("ask"));
        assert_eq!(resolved, "ask");
        assert_eq!(calls, 1);
        // 模拟后端 GET 修复完成（写入 ask 并清理标记）后，壳恢复快速路径（不发 HTTP）。
        fs::write(&sidecar, b"ask").unwrap();
        let _ = fs::remove_file(close_behavior_invalidator_path(&sidecar));
        let (resolved, calls) =
            resolve_close_behavior_from_dir(&sidecar, Some("ask"), Some("quit"));
        assert_eq!(resolved, "ask");
        assert_eq!(calls, 0);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn close_behavior_env_override_wins_without_reading_sidecar_or_backend() {
        let mut calls = 0usize;
        let resolved = resolve_close_behavior_order(
            Some("quit".into()),
            Some("tray".into()),
            Some("ask".into()),
            || {
                calls += 1;
                Some("tray".into())
            },
        );
        assert_eq!(resolved, "quit");
        assert_eq!(calls, 0);

        // sidecar 缺失/失效（None）且缓存冲突时，环境覆盖仍最高优先、不触发 HTTP。
        let resolved =
            resolve_close_behavior_order(Some("tray".into()), None, Some("quit".into()), || {
                calls += 1;
                Some("ask".into())
            });
        assert_eq!(resolved, "tray");
        assert_eq!(calls, 0);
    }

    #[test]
    fn quit_start_is_blocked_only_while_reset_is_running_or_exit_started() {
        // 重置执行中：拒绝新退出；重置失败（reset_running=false）后：允许退出。
        assert!(quit_start_block_reason(BackendPhase::Resetting, true).is_some());
        assert!(quit_start_block_reason(BackendPhase::Resetting, false).is_none());
        // 已进入最终退出：不再开始新的退出流程。
        assert!(quit_start_block_reason(BackendPhase::Exiting, false).is_some());
        assert!(quit_start_block_reason(BackendPhase::Exiting, true).is_some());
        // 其它阶段（启动准备/运行/停止/恢复）允许发起退出。
        for phase in [
            BackendPhase::Preparing,
            BackendPhase::Running,
            BackendPhase::Stopping,
            BackendPhase::Stopped,
            BackendPhase::Restoring,
        ] {
            assert!(
                quit_start_block_reason(phase, true).is_none(),
                "{phase:?} 不应阻止退出"
            );
        }
    }

    #[test]
    fn reset_gate_rejects_quit_in_preparation_and_allows_after_abort() {
        let dir = pm_exit_temp_dir("reset-quit-gate");
        let runtime = test_runtime(&dir, false);
        let first = runtime.quits.begin(false, Instant::now());
        assert!(first.owner);
        assert!(
            runtime.begin_reset_gate().is_err(),
            "退出准备阶段（可撤销）也不得与重置并行"
        );
        // 保存失败中止退出后：回到可用状态，重置可以开始；重置期间 quit 起始被阻止。
        assert!(runtime.quits.ready(&first.request_id, false, Some("save failed")).aborted);
        assert_eq!(runtime.quits.state(), QuitState::Idle);
        assert!(runtime.begin_reset_gate().is_ok());
        let phase = *lock(&runtime.phase);
        assert_eq!(phase, BackendPhase::Resetting);
        runtime.reset_running.store(true, Ordering::SeqCst);
        assert!(
            quit_start_block_reason(phase, runtime.reset_running.load(Ordering::SeqCst)).is_some(),
            "重置执行期间不得开始交互退出"
        );
        let _ = fs::remove_dir_all(&dir);
    }

    fn test_runtime(dir: &Path, verified_stopped: bool) -> ShellRuntime {
        ShellRuntime {
            port: 0,
            token_path: dir.join("session.token"),
            models_dir: Mutex::new(None),
            python_dir: Mutex::new(None),
            child: Mutex::new(None),
            backend_root: Mutex::new(None),
            lease_path: Mutex::new(None),
            residual_pids: Mutex::new(Vec::new()),
            job: None,
            job_active: AtomicBool::new(false),
            phase: Mutex::new(BackendPhase::Running),
            quitting: AtomicBool::new(false),
            close_behavior: Mutex::new(None),
            close_requests: close_request::CloseCoordinator::new(ASK_FALLBACK_WAIT),
            quits: QuitCoordinator::with_defaults(),
            frontend_ready: AtomicBool::new(false),
            abnormal_exit_dialog_open: AtomicBool::new(false),
            exit_authorized: AtomicBool::new(false),
            exit_scheduled: AtomicBool::new(false),
            backend_verified_stopped: AtomicBool::new(verified_stopped),
            reset_running: AtomicBool::new(false),
            webview_data_dir: Mutex::new(None),
            startup_reset: Mutex::new(None),
        }
    }

    #[test]
    fn shutdown_runtime_keeps_records_until_backend_is_verified_stopped() {
        let dir = pm_exit_temp_dir("shutdown-runtime");
        let lease_path = dir.join("sidecar.lease.test.json");
        fs::write(&lease_path, b"{}").unwrap();
        let runtime = test_runtime(&dir, false);
        *lock(&runtime.lease_path) = Some(lease_path.clone());

        // 未核验（如准备/关闭中/失败/强制后仍有幸存）：RunEvent::Exit 不得清理实例记录。
        shutdown_runtime(&runtime);
        assert!(
            lease_path.exists(),
            "未核验退出不得删除本实例 lease（否则无法核对残留后台进程）"
        );
        assert!(
            lock(&runtime.lease_path).is_some(),
            "未核验退出不得丢掉本实例记录路径"
        );
        assert!(runtime.is_quitting(), "退出兜底必须关闭退出闸门");

        // 只有后端已核验停止（退出 verified / 更新准备成功 / 重置已验证）才清理记录。
        runtime.backend_verified_stopped.store(true, Ordering::SeqCst);
        shutdown_runtime(&runtime);
        assert!(!lease_path.exists(), "已核验停止才允许清理本实例记录");
        assert!(lock(&runtime.lease_path).is_none());
        let _ = fs::remove_dir_all(&dir);
    }

    // ---- 前端就绪标识 / 壳侧异常退出决策（问题 1）---------------------------

    #[test]
    fn frontend_ready_marker_is_unset_initially_and_idempotent() {
        let dir = pm_exit_temp_dir("frontend-ready");
        let runtime = test_runtime(&dir, false);
        assert!(
            !runtime.frontend_ready.load(Ordering::SeqCst),
            "启动时前端尚未完成初始化：必须默认未就绪（退出准备 1200ms 后按旧失联行为继续）"
        );
        assert!(runtime.mark_frontend_ready(), "首次登记就绪返回 true");
        assert!(runtime.frontend_ready.load(Ordering::SeqCst));
        assert!(!runtime.mark_frontend_ready(), "重复登记幂等（不重复记日志/不改状态）");
        assert!(runtime.frontend_ready.load(Ordering::SeqCst));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn frontend_ready_registers_on_boot_and_resends_prepare_during_normal_preparing() {
        let dir = pm_exit_temp_dir("frontend-ready-resend");
        let runtime = test_runtime(&dir, false);
        // 1) boot 未成功 / 启动失败 / 仅 splash：不调用本命令，必须始终未就绪。
        assert!(!runtime.frontend_ready.load(Ordering::SeqCst));

        // 2) 首次就绪通知：不依赖任何退出事件监听是否注册成功，立即登记；
        //    当前没有退出流程 → 不需要重发 prepare。
        let (first, resend) = register_frontend_ready(&runtime);
        assert!(first, "首次登记返回 true（保留原返回值语义）");
        assert!(resend.is_none(), "没有进行中的退出准备时不需要重发");
        assert!(runtime.frontend_ready.load(Ordering::SeqCst));

        // 重复通知幂等：first=false；仍无退出流程 → 不重发。
        let (first, resend) = register_frontend_ready(&runtime);
        assert!(!first);
        assert!(resend.is_none());

        // 3) 壳进入普通 preparing（尚未 ack 超时、frontendUnresponsive=false）：
        //    再次收到前端就绪通知（例如监听晚装好后重发）必须重发同一个 request_id 的 prepare，
        //    不能因为还没进入 unresponsive 就跳过。
        let started = runtime.quits.begin(false, Instant::now());
        assert!(started.owner && started.emits_prepare());
        assert_eq!(runtime.quits.state(), QuitState::Preparing);
        assert!(!runtime.quits.frontend_unresponsive());
        assert!(!runtime.quits.status().can_force, "普通 preparing 仍不允许绕过保存准备强制");

        let (first, resend) = register_frontend_ready(&runtime);
        assert!(!first, "重复就绪通知不改变首次登记语义");
        assert_eq!(
            resend.as_deref(),
            Some(started.request_id.as_str()),
            "普通 preparing 阶段再次就绪也必须重发同 request_id 的 qio://quit-prepare"
        );
        // 重发只给决策结果：不改状态、不新建请求、不进入 unresponsive、不放开强制。
        let after = runtime.quits.status();
        assert_eq!(after.state, "preparing");
        assert_eq!(after.request_id.as_deref(), Some(started.request_id.as_str()));
        assert!(!after.frontend_unresponsive);
        assert!(!after.can_force);
        let again = runtime.quits.begin(false, Instant::now());
        assert!(!again.owner, "就绪通知/重发不得新建退出任务");
        assert_eq!(again.request_id, started.request_id);

        // 4) 首次就绪通知恰逢 preparing：同样立即登记并重发（前端在退出准备开始后才 boot 完成）。
        let dir2 = pm_exit_temp_dir("frontend-ready-first-during-preparing");
        let runtime2 = test_runtime(&dir2, false);
        let started2 = runtime2.quits.begin(false, Instant::now());
        let (first2, resend2) = register_frontend_ready(&runtime2);
        assert!(first2, "boot 成功后的首次通知返回 true，且不等待监听注册");
        assert_eq!(resend2.as_deref(), Some(started2.request_id.as_str()));

        // 5) 离开 preparing（进入 closing / 回到 idle）后不再重发 prepare。
        assert!(runtime.quits.ack(&started.request_id, Instant::now()));
        assert!(runtime.quits.ready(&started.request_id, true, None).accepted);
        assert_eq!(runtime.quits.state(), QuitState::Closing);
        let (first, resend) = register_frontend_ready(&runtime);
        assert!(!first);
        assert!(resend.is_none(), "closing 后不得再重发 prepare");

        let dir3 = pm_exit_temp_dir("frontend-ready-idle");
        let runtime3 = test_runtime(&dir3, false);
        let started3 = runtime3.quits.begin(false, Instant::now());
        assert!(runtime3
            .quits
            .ready(&started3.request_id, false, Some("保存失败"))
            .aborted);
        assert_eq!(runtime3.quits.state(), QuitState::Idle);
        let (first3, resend3) = register_frontend_ready(&runtime3);
        assert!(first3, "idle 时首次就绪仍可登记");
        assert!(resend3.is_none(), "idle 不重发 prepare");

        let _ = fs::remove_dir_all(&dir);
        let _ = fs::remove_dir_all(&dir2);
        let _ = fs::remove_dir_all(&dir3);
    }

    #[test]
    fn abnormal_exit_dialog_button_and_override_mapping_is_safe() {
        // MessageBoxW: IDYES=6 / IDNO=7 / IDCANCEL=2；未知/失败保持安全等待。
        assert_eq!(
            abnormal_exit_choice_from_button(6),
            AbnormalExitChoice::ContinueWaiting
        );
        assert_eq!(abnormal_exit_choice_from_button(7), AbnormalExitChoice::ForceQuit);
        assert_eq!(abnormal_exit_choice_from_button(2), AbnormalExitChoice::CancelExit);
        assert_eq!(
            abnormal_exit_choice_from_button(0),
            AbnormalExitChoice::ContinueWaiting
        );
        assert_eq!(
            abnormal_exit_choice_from_button(-1),
            AbnormalExitChoice::ContinueWaiting
        );

        // 无头/自动化覆盖：0/wait/continue=继续等待；force=强制退出；cancel=取消退出。
        for raw in ["0", "wait", " continue\n"] {
            assert_eq!(
                parse_abnormal_exit_dialog_override(raw),
                Some(AbnormalExitChoice::ContinueWaiting),
                "覆盖值 {raw:?} 应按继续等待处理"
            );
        }
        assert_eq!(
            parse_abnormal_exit_dialog_override(" FORCE "),
            Some(AbnormalExitChoice::ForceQuit)
        );
        assert_eq!(
            parse_abnormal_exit_dialog_override("Cancel"),
            Some(AbnormalExitChoice::CancelExit)
        );
        assert_eq!(parse_abnormal_exit_dialog_override("bogus"), None);
        assert_eq!(parse_abnormal_exit_dialog_override(""), None);
    }

    #[test]
    fn abnormal_exit_action_only_forces_unresponsive_preparing_closing_or_failed() {
        let cases = [
            (QuitState::Preparing, true, AbnormalExitChoice::ContinueWaiting, AbnormalExitAction::KeepWaiting),
            (QuitState::Preparing, true, AbnormalExitChoice::CancelExit, AbnormalExitAction::AbortPreparing),
            (QuitState::Preparing, true, AbnormalExitChoice::ForceQuit, AbnormalExitAction::ForceQuit),
            // 普通 preparing（前端在正常保存窗口内）：不能借确认框绕过保存准备。
            (QuitState::Preparing, false, AbnormalExitChoice::ContinueWaiting, AbnormalExitAction::Ignore),
            (QuitState::Preparing, false, AbnormalExitChoice::CancelExit, AbnormalExitAction::AbortPreparing),
            (QuitState::Preparing, false, AbnormalExitChoice::ForceQuit, AbnormalExitAction::Ignore),
            // 已进入最终关闭/失败：只能强制或忽略，取消已不可逆。
            (QuitState::Closing, false, AbnormalExitChoice::ForceQuit, AbnormalExitAction::ForceQuit),
            (QuitState::Closing, false, AbnormalExitChoice::ContinueWaiting, AbnormalExitAction::Ignore),
            (QuitState::Closing, false, AbnormalExitChoice::CancelExit, AbnormalExitAction::Ignore),
            (QuitState::Failed, false, AbnormalExitChoice::ForceQuit, AbnormalExitAction::ForceQuit),
            (QuitState::Failed, false, AbnormalExitChoice::ContinueWaiting, AbnormalExitAction::Ignore),
            (QuitState::Failed, false, AbnormalExitChoice::CancelExit, AbnormalExitAction::Ignore),
            // 已结束/已核验：任何选择都不再执行动作。
            (QuitState::Idle, false, AbnormalExitChoice::ForceQuit, AbnormalExitAction::Ignore),
            (QuitState::Idle, false, AbnormalExitChoice::CancelExit, AbnormalExitAction::Ignore),
            (QuitState::Idle, false, AbnormalExitChoice::ContinueWaiting, AbnormalExitAction::Ignore),
            (QuitState::Verified, false, AbnormalExitChoice::ForceQuit, AbnormalExitAction::Ignore),
            (QuitState::Verified, false, AbnormalExitChoice::CancelExit, AbnormalExitAction::Ignore),
            (QuitState::Verified, false, AbnormalExitChoice::ContinueWaiting, AbnormalExitAction::Ignore),
        ];
        for (state, unresponsive, choice, expected) in cases {
            assert_eq!(
                decide_abnormal_exit_action(state, unresponsive, choice),
                expected,
                "state={state:?} unresponsive={unresponsive} choice={choice:?}"
            );
        }
    }

    #[test]
    fn abnormal_exit_dialog_text_states_risk_and_all_three_choices() {
        let text = abnormal_exit_dialog_text();
        for needle in [
            "继续等待",
            "强制退出",
            "取消这次退出",
            "风险",
            "后端尚未关闭",
            "草稿",
        ] {
            assert!(text.contains(needle), "确认框文案必须写明「{needle}」：{text}");
        }
    }

    #[test]
    fn abnormal_exit_dialog_allows_only_one_prompt_and_reopens_after_release() {
        let dir = pm_exit_temp_dir("abnormal-dialog-slot");
        let runtime = test_runtime(&dir, false);
        assert!(
            runtime.try_begin_abnormal_exit_dialog(),
            "首次关闭/托盘退出/自动超时应能打开确认框"
        );
        assert!(
            !runtime.try_begin_abnormal_exit_dialog(),
            "确认框已打开时重复关闭/托盘退出不得叠加第二个原生模态框"
        );
        assert!(!runtime.try_begin_abnormal_exit_dialog());
        runtime.end_abnormal_exit_dialog();
        assert!(
            runtime.try_begin_abnormal_exit_dialog(),
            "关闭后再次关闭/托盘退出可重开确认框"
        );
        runtime.end_abnormal_exit_dialog();
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn shell_abnormal_choices_drive_unresponsive_wait_to_force_or_idle_without_backend() {
        // 纯状态机 + 决策表：确认框“取消退出”经 ready(false) 回 idle（后端未动）；
        // “强制退出”走 begin_force/finish_force；且异常等待前普通 preparing 不能强制。
        use close_request::QuitCoordinator;
        let c = std::sync::Arc::new(QuitCoordinator::new(
            Duration::from_millis(25),
            Duration::from_millis(500),
        ));
        let frontend_ready = std::sync::Arc::new(AtomicBool::new(true));
        let started = c.begin(false, Instant::now());
        let waiter = {
            let c = std::sync::Arc::clone(&c);
            let frontend_ready = std::sync::Arc::clone(&frontend_ready);
            let request_id = started.request_id.clone();
            std::thread::spawn(move || c.wait_prepare(&request_id, &frontend_ready))
        };
        std::thread::sleep(Duration::from_millis(90));
        let state = c.state();
        assert_eq!(state, QuitState::Preparing);
        assert!(c.frontend_unresponsive());
        assert_eq!(
            decide_abnormal_exit_action(state, c.frontend_unresponsive(), AbnormalExitChoice::CancelExit),
            AbnormalExitAction::AbortPreparing
        );
        // 壳侧“取消退出”复用 ready(false)：回 idle、owner 收到 Aborted（后端一字节未动）。
        let request_id = c.active_request_id().expect("异常等待应保留 request_id 供取消");
        let cancelled = c.ready(&request_id, false, Some("用户取消退出（前端无响应期间）"));
        assert!(cancelled.accepted && cancelled.aborted);
        assert_eq!(c.state(), QuitState::Idle);
        assert!(matches!(waiter.join().unwrap(), PrepareOutcome::Aborted { .. }));
        assert!(!c.status().verified);
        assert!(!c.status().can_force);

        // 再来一轮，用户选“强制退出”：begin_force 只允许一次；无后端（tracked 空）也可安全收尾。
        let c2 = std::sync::Arc::new(QuitCoordinator::new(
            Duration::from_millis(25),
            Duration::from_millis(500),
        ));
        let frontend_ready2 = std::sync::Arc::new(AtomicBool::new(true));
        let started2 = c2.begin(false, Instant::now());
        let waiter2 = {
            let c2 = std::sync::Arc::clone(&c2);
            let frontend_ready2 = std::sync::Arc::clone(&frontend_ready2);
            let request_id = started2.request_id.clone();
            std::thread::spawn(move || c2.wait_prepare(&request_id, &frontend_ready2))
        };
        std::thread::sleep(Duration::from_millis(90));
        assert!(c2.frontend_unresponsive());
        assert_eq!(
            decide_abnormal_exit_action(c2.state(), c2.frontend_unresponsive(), AbnormalExitChoice::ForceQuit),
            AbnormalExitAction::ForceQuit
        );
        let ForceStart::Owner { request_id, tracked } = c2.begin_force(None) else {
            panic!("异常等待下用户确认风险后应允许强制退出");
        };
        assert!(
            tracked_pids(&tracked).is_empty(),
            "preparing 尚无 tracked（本实例无后端可结束）"
        );
        match c2.begin_force(None) {
            ForceStart::Rejected { status } => assert_eq!(status.state, "failed"),
            _ => panic!("重复强制不得再次执行"),
        }
        let _ = waiter2.join();
        assert_eq!(c2.state(), QuitState::Failed, "准备任务不得覆盖强制接管");
        let clean = c2.finish_force(
            &request_id,
            Vec::new(),
            "本实例没有在跑的后端进程（无 tracked）：用户确认风险后直接退出".into(),
            true,
            tracked,
        );
        assert_eq!(clean.state, "verified");
        assert!(clean.verified && clean.forced);
        assert!(clean.survivors.is_empty());
        assert_eq!(decide_exit(clean.verified, &clean.survivors).exit_code, 0);
    }

    // ---- C2 跨层测试：共享树（真实句柄）贯穿 closing→failed→continue→force ----------

    /// 跨层真实进程测试夹具：只清理本测试自己拉起的 cmd→ping 树（不按映像名）。
    struct ExitTreeFixture {
        child: Child,
        root: u32,
    }

    impl ExitTreeFixture {
        fn spawn(seconds: u32) -> Self {
            let script = format!("ping -n {seconds} 127.0.0.1");
            let child = Command::new("cmd")
                .args(["/c", script.as_str()])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .expect("拉起测试子进程失败");
            let root = child.id();
            Self { child, root }
        }

        fn wait(&mut self) {
            let _ = self.child.wait();
        }
    }

    impl Drop for ExitTreeFixture {
        fn drop(&mut self) {
            if matches!(self.child.try_wait(), Ok(None)) {
                let _ = qio_core::ownership::kill_tree_by_pid_verbose(self.root);
                let _ = self.child.kill();
                let _ = self.child.wait();
            }
        }
    }

    /// 测试兜底清理：持有已打开句柄，Drop 时只终止本测试快照里发现的 pid。
    struct ExitPidReaper {
        guards: Vec<qio_core::ownership::ProcessGuard>,
    }

    impl ExitPidReaper {
        fn new(pids: &[u32]) -> Self {
            Self {
                guards: pids
                    .iter()
                    .filter_map(|pid| qio_core::ownership::ProcessGuard::open(*pid))
                    .collect(),
            }
        }
    }

    impl Drop for ExitPidReaper {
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

    fn wait_for_tree_descendants(root: u32) -> Vec<u32> {
        let deadline = Instant::now() + Duration::from_secs(10);
        loop {
            let descendants = backend_lifecycle::descendant_pids(root);
            if !descendants.is_empty() || Instant::now() >= deadline {
                return descendants;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    #[test]
    fn shared_tree_flow_closing_failed_continue_force_reuses_handles_and_isolates_other_tree() {
        let mut tree_a = ExitTreeFixture::spawn(30);
        let root_a = tree_a.root;
        let desc_a = wait_for_tree_descendants(root_a);
        let tree_b = ExitTreeFixture::spawn(30);
        let root_b = tree_b.root;
        let desc_b = wait_for_tree_descendants(root_b);
        assert!(!desc_a.is_empty(), "第一棵测试树没有后代");
        assert!(!desc_b.is_empty(), "另一棵测试树没有后代");
        let _reaper_a = ExitPidReaper::new(&[root_a]);
        let _reaper_a_desc = ExitPidReaper::new(&desc_a);
        let _reaper_b = ExitPidReaper::new(&[root_b]);
        let _reaper_b_desc = ExitPidReaper::new(&desc_b);

        // closing 阶段：尽早抓共享树并发布，closing→failed→continue→force 全程同一份句柄。
        let shared = backend_lifecycle::capture_tracked_tree(root_a);
        let pids = tracked_pids(&shared);
        assert!(pids.contains(&root_a), "共享树应含 root：{pids:?}");
        for pid in &desc_a {
            assert!(pids.contains(pid), "共享树应含本树后代 {pid}：{pids:?}");
        }
        assert!(!pids.contains(&root_b), "不得收编另一实例 root");
        for pid in &desc_b {
            assert!(!pids.contains(pid), "不得收编另一实例后代 {pid}");
        }

        let c = QuitCoordinator::new(Duration::from_millis(200), Duration::from_millis(500));
        let started = c.begin(true, Instant::now());
        c.publish_tracked(&started.request_id, shared.clone());
        assert!(
            Arc::ptr_eq(&c.shared_tracked().expect("closing 应保存发布的共享树"), &shared),
            "publish_tracked 必须原样保存共享树"
        );

        // 模拟预算耗尽：failed 保存同一共享树（不按历史 PID 重建）。
        let report = QuitReport {
            backend_pid: Some(root_a),
            graceful: false,
            forced: false,
            verified: false,
            survivors: pids.clone(),
            detail: "预算耗尽，仍有幸存".to_string(),
        };
        let failed = c
            .finish_if_closing(&started.request_id, report, shared.clone())
            .expect("closing 应接受收尾结论");
        assert_eq!(failed.state, "failed");
        assert_eq!(failed.backend_pid, Some(root_a));
        assert!(failed.survivors.contains(&root_a));
        assert!(Arc::ptr_eq(&c.shared_tracked().unwrap(), &shared));
        assert_eq!(c.tracked(), pids);

        // continue_wait：对同一共享树做有界等待；进程仍活着 → 如实失败、共享树不变。
        let still_alive = wait_tracked_exit(&shared, Duration::from_millis(120));
        assert!(still_alive.contains(&root_a), "继续等待应如实返回仍存活的 root：{still_alive:?}");
        assert!(
            still_alive.iter().any(|pid| desc_a.contains(pid)),
            "继续等待应如实返回仍存活的 child：{still_alive:?}"
        );
        let still = c.finish_reverify(still_alive, "继续等待后仍有进程存活".into());
        assert_eq!(still.state, "failed");
        assert!(Arc::ptr_eq(&c.shared_tracked().unwrap(), &shared));

        // 用户确认强制：begin_force 返回同一共享树；只结束本树，不动另一实例。
        let ForceStart::Owner { request_id, tracked } = c.begin_force(None) else {
            panic!("failed 状态应允许唯一一次强制");
        };
        assert_eq!(request_id, started.request_id);
        assert!(Arc::ptr_eq(&tracked, &shared), "begin_force 不得按历史 PID 重建共享树");
        let survivors = force_stop_tracked(&tracked, Duration::from_secs(10));
        assert!(survivors.is_empty(), "强制后仍有幸存：{survivors:?}");
        assert!(!process_alive(root_a));
        for pid in &desc_a {
            assert!(!process_alive(*pid), "本树后代 {pid} 还活着");
        }
        assert!(process_alive(root_b), "另一实例 root 不得被误杀");
        for pid in &desc_b {
            assert!(process_alive(*pid), "另一实例后代 {pid} 不得被误杀");
        }
        let status = c.finish_force(
            &request_id,
            survivors,
            "用户确认强制结束并核验".into(),
            true,
            tracked,
        );
        assert_eq!(status.state, "verified");
        assert!(status.verified && status.forced);
        assert!(Arc::ptr_eq(&c.shared_tracked().unwrap(), &shared));

        // 重复强制/重复调用幂等：不再终止、不 panic、结果仍 verified，另一实例仍活着。
        match c.begin_force(None) {
            ForceStart::Rejected { status } => assert_eq!(status.state, "verified"),
            _ => panic!("verified 后不得再次强制"),
        }
        assert!(force_stop_tracked(&shared, Duration::from_millis(100)).is_empty());
        assert!(process_alive(root_b));
        let _ = tree_a.wait();
    }

    #[test]
    fn cross_layer_force_after_root_exits_early_ends_residual_child_by_handle() {
        let mut tree = ExitTreeFixture::spawn(30);
        let root = tree.root;
        let descendants = wait_for_tree_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let other = ExitTreeFixture::spawn(30);
        let other_root = other.root;
        let other_desc = wait_for_tree_descendants(other_root);
        assert!(!other_desc.is_empty(), "另一棵测试树没有后代");
        let _root_reaper = ExitPidReaper::new(&[root]);
        let _desc_reaper = ExitPidReaper::new(&descendants);
        let _other_reaper = ExitPidReaper::new(&[other_root]);
        let _other_desc_reaper = ExitPidReaper::new(&other_desc);

        // 先抓共享树（已有 child 原始句柄），再让原 root 提前退出、child 残留。
        let shared = backend_lifecycle::capture_tracked_tree(root);
        assert!(qio_core::ownership::kill_pid(root), "结束测试 root 失败");
        let deadline = Instant::now() + Duration::from_secs(5);
        while process_alive(root) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!process_alive(root), "root 应当已退出");
        let residual: Vec<u32> = descendants
            .iter()
            .copied()
            .filter(|pid| process_alive(*pid))
            .collect();
        assert!(!residual.is_empty(), "root 提前退出后应有残留 child");

        // gate-conflict（mark_failed）保存共享树：failed 后 continue/force 复用同一批句柄。
        let c = QuitCoordinator::new(Duration::from_millis(200), Duration::from_millis(500));
        let started = c.begin(true, Instant::now());
        let failed = c.mark_failed(
            &started.request_id,
            "退出闸门冲突：按共享树继续核验",
            shared.clone(),
        );
        assert_eq!(failed.state, "failed");
        assert_eq!(failed.backend_pid, Some(root));
        assert!(Arc::ptr_eq(&c.shared_tracked().unwrap(), &shared));

        // 继续等待：按共享树里的 child 句柄如实报告残留，不按历史 PID 重建、不误杀其他实例。
        let still = wait_tracked_exit(&shared, Duration::from_millis(120));
        for pid in &residual {
            assert!(still.contains(pid), "继续等待应如实报告残留 child {pid}：{still:?}");
            assert!(process_alive(*pid), "继续等待不得终止残留 child {pid}");
        }
        assert!(process_alive(other_root), "另一实例 root 不得被误杀");
        for pid in &other_desc {
            assert!(process_alive(*pid), "另一实例后代 {pid} 不得被误杀");
        }

        let ForceStart::Owner { request_id, tracked } = c.begin_force(None) else {
            panic!("failed 后应允许强制");
        };
        assert!(Arc::ptr_eq(&tracked, &shared), "强制必须复用 failed 保存的共享树");
        let survivors = force_stop_tracked(&tracked, Duration::from_secs(10));
        assert!(survivors.is_empty(), "残留 child 未被句柄结束：{survivors:?}");
        for pid in &residual {
            assert!(!process_alive(*pid), "残留 child {pid} 还活着");
        }
        assert!(process_alive(other_root), "另一实例 root 不得被误杀");
        for pid in &other_desc {
            assert!(process_alive(*pid), "另一实例后代 {pid} 不得被误杀");
        }
        let status = c.finish_force(
            &request_id,
            survivors,
            "门冲突后用户确认强制结束残留进程树".into(),
            true,
            tracked,
        );
        assert_eq!(status.state, "verified");
        assert!(Arc::ptr_eq(&c.shared_tracked().unwrap(), &shared));
        let _ = tree.wait();
    }


    #[test]
    fn runtime_capture_uses_saved_root_guard_and_force_only_ends_that_tree() {
        let dir = pm_exit_temp_dir("root-guard");
        let runtime = test_runtime(&dir, false);
        let mut tree = ExitTreeFixture::spawn(30);
        let root = tree.root;
        let descendants = wait_for_tree_descendants(root);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let other_tree = ExitTreeFixture::spawn(30);
        let other_root = other_tree.root;
        let other_desc = wait_for_tree_descendants(other_root);
        assert!(!other_desc.is_empty(), "另一棵测试树没有后代");
        let _reaper = ExitPidReaper::new(&[root]);
        let _desc_reaper = ExitPidReaper::new(&descendants);
        let _other_reaper = ExitPidReaper::new(&[other_root]);
        let _other_desc_reaper = ExitPidReaper::new(&other_desc);

        // 模拟 launch：立即打开 root 原始句柄并保存到 runtime。
        let launch_guard =
            Arc::new(qio_core::ownership::ProcessGuard::open(root).expect("打开 root 句柄失败"));
        let guard_state = backend_root_from_launch_result(root, Some(launch_guard.clone()));
        assert!(matches!(&guard_state, BackendRoot::Guard { pid, .. } if *pid == root));
        *lock(&runtime.backend_root) = Some(guard_state);

        // root 提前退出（child 残留）：root 原始 PID 由保存的句柄固定，不会被无关进程复用。
        assert!(qio_core::ownership::kill_pid(root), "结束测试 root 失败");
        let deadline = Instant::now() + Duration::from_secs(5);
        while process_alive(root) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(50));
        }
        assert!(!process_alive(root), "root 应当已退出");

        // 退出阶段用 runtime 保存的 root guard 建树：Arc::ptr_eq 证明未按 PID 重开 root。
        let shared = runtime.capture_backend_tree(root);
        let used_guard = backend_lifecycle::tracked_root_guard(&shared)
            .expect("应直接采用保存的 root guard");
        assert!(
            Arc::ptr_eq(&used_guard, &launch_guard),
            "capture_backend_tree 必须沿用保存的 root 原始句柄，不得按 PID 重开"
        );
        let pids = tracked_pids(&shared);
        assert!(pids.contains(&root), "共享树应含 root：{pids:?}");
        for pid in &descendants {
            assert!(pids.contains(pid), "共享树应含残留 child {pid}：{pids:?}");
        }
        assert!(!pids.contains(&other_root), "不得收编另一实例 root");
        for pid in &other_desc {
            assert!(!pids.contains(pid), "不得收编另一实例后代 {pid}");
        }

        let survivors = force_stop_tracked(&shared, Duration::from_secs(10));
        assert!(survivors.is_empty(), "残留 child 应被句柄结束：{survivors:?}");
        for pid in &descendants {
            assert!(!process_alive(*pid), "残留 child {pid} 还活着");
        }
        assert!(process_alive(other_root), "无关/另一实例 root 绝不能被误杀");
        for pid in &other_desc {
            assert!(process_alive(*pid), "无关/另一实例后代 {pid} 绝不能被误杀");
        }
        let _ = tree.wait();
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn runtime_capture_without_root_guard_marks_unverified_and_never_kills() {
        let dir = pm_exit_temp_dir("root-unverified");
        let runtime = test_runtime(&dir, false);
        let process = ExitTreeFixture::spawn(30);
        let pid = process.root;
        let descendants = wait_for_tree_descendants(pid);
        assert!(!descendants.is_empty(), "测试树没有后代");
        let _reaper = ExitPidReaper::new(&[pid]);
        let _desc_reaper = ExitPidReaper::new(&descendants);

        // launch 时拿不到 root 句柄：保存 Unverifiable（而非 None/按 PID 猜测）。
        let root_state = backend_root_from_launch_result(pid, None);
        assert!(matches!(&root_state, BackendRoot::Unverifiable { pid: p, .. } if *p == pid));
        *lock(&runtime.backend_root) = Some(root_state);

        // 注意：pid 指向真实存活进程，验证未核验 root 绝不会被 kill/虚报。
        let shared = runtime.capture_backend_tree(pid);
        assert!(
            backend_lifecycle::tracked_root_guard(&shared).is_none(),
            "不可确认 root 不得有已核验句柄节点"
        );
        let pids = tracked_pids(&shared);
        assert!(pids.contains(&pid), "不可确认 root 必须进入共享树：{pids:?}");

        let survivors = force_stop_tracked(&shared, Duration::from_millis(150));
        assert!(survivors.contains(&pid), "不可确认 root 必须恒为幸存：{survivors:?}");
        assert!(process_alive(pid), "launch 无 guard 时绝不能按 PID 终止 root");
        let still = wait_tracked_exit(&shared, Duration::from_millis(100));
        assert!(still.contains(&pid), "继续等待必须如实报告不可确认 root：{still:?}");
        assert!(process_alive(pid), "进程仍应存活");
        let decision = decide_exit(false, &still);
        assert!(
            !decision.verified && !decision.cleanup_records,
            "不可确认 root 不得被当作干净退出"
        );

        // 状态缺失（backend_pid 存在但 runtime 没有保存 root 状态）同样只能按不可确认处理。
        *lock(&runtime.backend_root) = None;
        let shared2 = runtime.capture_backend_tree(pid);
        assert!(backend_lifecycle::tracked_root_guard(&shared2).is_none());
        assert!(tracked_pids(&shared2).contains(&pid));
        let survivors2 = force_stop_tracked(&shared2, Duration::from_millis(80));
        assert!(survivors2.contains(&pid));
        assert!(process_alive(pid), "缺失 root 状态时也绝不能按 PID 猜测并终止");
        let _ = fs::remove_dir_all(&dir);
    }
}
