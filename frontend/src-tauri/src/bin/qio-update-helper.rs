//! qio-update-helper —— 等外壳退出后替换已安装文件、写版本号、必要时重启。
//!
//! 为什么必须是独立进程：qio.exe 正在跑时**删不掉也覆盖不了**（2026-12-01 实测），
//! 只有改名可以；而替换自己的 exe 必须在旧进程退出之后。所以流程是：
//! 壳把「换哪些文件、从哪拿、换成什么版本」写进一份 job 文件，拉起本程序，然后自己退出；
//! 本程序轮询等壳的 pid 消失，再逐个文件做「写新副本 → 原子替换 → 留备份」。
//!
//! 用法：
//!   qio-update-helper --job <JOB.json> [--timeout-ms 60000] [--json]
//!
//! job 文件（壳侧写入）：
//! {
//!   "install_dir": "D:\\QIO",
//!   "staging_dir": "D:\\QIO-data\\updates\\0.3.7",
//!   "version": "0.3.7",
//!   "wait_pid": 1234,
//!   "relaunch": "D:\\QIO\\qio.exe",
//!   "result_path": "D:\\QIO-data\\updates\\last-result.json",
//!   "files": [{"path":"qio.exe","size":1,"sha256":"…"}]
//! }
//!
//! 退出码：0 成功；3 已回滚（安装目录恢复到更新前）；2 参数/任务文件错误。

use std::path::{Path, PathBuf};

use qio_core::update_swap::{self, SwapEntry};

const EXIT_OK: i32 = 0;
const EXIT_USAGE: i32 = 2;
const EXIT_ROLLED_BACK: i32 = 3;
const DEFAULT_TIMEOUT_MS: u32 = 60_000;

#[derive(Debug)]
struct Job {
    install_dir: PathBuf,
    staging_dir: PathBuf,
    version: String,
    wait_pid: u32,
    relaunch: Option<PathBuf>,
    result_path: Option<PathBuf>,
    registry_subkey: Option<String>,
    files: Vec<SwapEntry>,
}

#[derive(Debug)]
struct Args {
    job_path: PathBuf,
    timeout_ms: u32,
    json: bool,
}

fn parse_args() -> Result<Args, String> {
    let mut job_path: Option<PathBuf> = None;
    let mut timeout_ms = DEFAULT_TIMEOUT_MS;
    let mut json = false;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--job" => {
                job_path = args.next().map(PathBuf::from);
                if job_path.is_none() {
                    return Err("--job 需要一个路径".to_string());
                }
            }
            "--timeout-ms" => {
                let value = args.next().ok_or("--timeout-ms 需要一个数字")?;
                timeout_ms = value.parse().map_err(|_| format!("不是合法毫秒数：{value}"))?;
            }
            "--json" => json = true,
            other => return Err(format!("不认识的参数：{other}")),
        }
    }
    let job_path = job_path.ok_or("缺少 --job <JOB.json>")?;
    Ok(Args {
        job_path,
        timeout_ms,
        json,
    })
}

fn load_job(path: &Path) -> Result<Job, String> {
    let text = std::fs::read_to_string(path).map_err(|e| format!("读 job 失败：{e}"))?;
    // 容忍 UTF-8 BOM：Windows 上 PowerShell 5.1 的 Set-Content -Encoding utf8 会写 BOM,
    // serde_json 会把它当成非法首字符（本机 E2E 实测踩到）。
    let text = text.trim_start_matches('﻿');
    let value: serde_json::Value =
        serde_json::from_str(text).map_err(|e| format!("job 不是合法 JSON：{e}"))?;
    let install_dir = value
        .get("install_dir")
        .and_then(|v| v.as_str())
        .ok_or("job 缺 install_dir")?;
    let staging_dir = value
        .get("staging_dir")
        .and_then(|v| v.as_str())
        .ok_or("job 缺 staging_dir")?;
    let version = value
        .get("version")
        .and_then(|v| v.as_str())
        .unwrap_or_default()
        .to_string();
    let wait_pid = value.get("wait_pid").and_then(|v| v.as_u64()).unwrap_or(0) as u32;
    let relaunch = value
        .get("relaunch")
        .and_then(|v| v.as_str())
        .map(PathBuf::from);
    let result_path = value
        .get("result_path")
        .and_then(|v| v.as_str())
        .map(PathBuf::from);
    let registry_subkey = value
        .get("registry_subkey")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string());
    let files = value
        .get("files")
        .and_then(|v| v.as_array())
        .map(|items| {
            items
                .iter()
                .filter_map(|item| {
                    Some(SwapEntry {
                        path: item.get("path")?.as_str()?.to_string(),
                        size: item.get("size")?.as_u64()?,
                        sha256: item.get("sha256")?.as_str()?.to_string(),
                    })
                })
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    if files.is_empty() {
        return Err("job 里没有要替换的文件".to_string());
    }
    Ok(Job {
        install_dir: PathBuf::from(install_dir),
        staging_dir: PathBuf::from(staging_dir),
        version,
        wait_pid,
        relaunch,
        result_path,
        registry_subkey,
        files,
    })
}

/// 等指定 pid 退出；超时返回 false。
#[cfg(windows)]
fn wait_for_process(pid: u32, timeout_ms: u32) -> Result<bool, String> {
    use windows_sys::Win32::Foundation::CloseHandle;
    use windows_sys::Win32::Storage::FileSystem::SYNCHRONIZE;
    use windows_sys::Win32::System::Threading::{OpenProcess, WaitForSingleObject};

    if pid == 0 {
        return Ok(true);
    }
    unsafe {
        let handle = OpenProcess(SYNCHRONIZE, 0, pid);
        if handle.is_null() {
            // 打不开通常意味着它已经退出
            return Ok(true);
        }
        let rc = WaitForSingleObject(handle, timeout_ms);
        CloseHandle(handle);
        Ok(rc == 0)
    }
}

#[cfg(not(windows))]
fn wait_for_process(_pid: u32, _timeout_ms: u32) -> Result<bool, String> {
    Ok(true)
}

fn write_result(path: &Option<PathBuf>, payload: &serde_json::Value) {
    let Some(path) = path else { return };
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(text) = serde_json::to_string_pretty(payload) {
        let _ = std::fs::write(path, text);
    }
}

fn run(job: &Job, timeout_ms: u32) -> Result<serde_json::Value, (i32, serde_json::Value)> {
    let waited = wait_for_process(job.wait_pid, timeout_ms).unwrap_or(false);
    if !waited {
        return Err((
            EXIT_ROLLED_BACK,
            serde_json::json!({
                "ok": false,
                "code": "parent-still-running",
                "message": "等到超时外壳仍未退出；本次未替换任何文件",
            }),
        ));
    }

    // 先做一次自愈：上次失败的残留（.qio-old 目标缺失就改回去）。
    let recovery = update_swap::recover(&job.install_dir);
    if !recovery.problems.is_empty() {
        log_line(&format!("自愈有告警：{:?}", recovery.problems));
    }

    let mut swapped: Vec<String> = Vec::new();
    for entry in &job.files {
        match update_swap::swap_in(&job.install_dir, &job.staging_dir, entry, &token()) {
            Ok(()) => {
                swapped.push(entry.path.clone());
                log_line(&format!("已替换 {}", entry.path));
            }
            Err(err) => {
                let rolled = update_swap::rollback(&job.install_dir, &job.files, &token());
                return Err((
                    EXIT_ROLLED_BACK,
                    serde_json::json!({
                        "ok": false,
                        "code": "swap-failed",
                        "message": err,
                        "swapped": swapped,
                        "rolled_back": rolled,
                    }),
                ));
            }
        }
    }

    if !job.version.is_empty() {
        let subkey = job
            .registry_subkey
            .clone()
            .unwrap_or_else(|| update_swap::DEFAULT_UNINSTALL_SUBKEY.to_string());
        match update_swap::set_display_version_in(&subkey, &job.version) {
            Ok(update_swap::RegistryWriteOutcome::Written) => {}
            Ok(update_swap::RegistryWriteOutcome::KeyMissing) => {
                log_line("安装登记键不存在，跳过版本号（不影响本次更新的文件替换）");
            }
            Err(err) => {
                log_line(&format!("写注册表版本号失败：{err}"));
                return Err((
                    EXIT_ROLLED_BACK,
                    serde_json::json!({
                        "ok": false,
                        "code": "registry-failed",
                        "message": err,
                        "swapped": swapped,
                    }),
                ));
            }
        }
    }

    // 只剩"全都成功了"这一条路：备份已经没用了，清掉（失败也不影响结果，下次启动自愈会再清）。
    for note in update_swap::cleanup_backups(&job.install_dir, &job.files, &token()) {
        log_line(&note);
    }

    if let Some(exe) = &job.relaunch {
        match std::process::Command::new(exe).spawn() {
            Ok(_) => log_line("已重启外壳"),
            Err(err) => log_line(&format!("重启失败（用户可手动启动）：{err}")),
        }
    }

    Ok(serde_json::json!({
        "ok": true,
        "version": job.version,
        "swapped": swapped,
        "recovered": recovery.restored,
    }))
}

fn token() -> String {
    format!("{}", std::process::id())
}

fn log_line(message: &str) {
    eprintln!("[qio-update-helper] {message}");
}

fn main() {
    let args = match parse_args() {
        Ok(args) => args,
        Err(err) => {
            eprintln!("[qio-update-helper] {err}");
            std::process::exit(EXIT_USAGE);
        }
    };
    let job = match load_job(&args.job_path) {
        Ok(job) => job,
        Err(err) => {
            eprintln!("[qio-update-helper] {err}");
            std::process::exit(EXIT_USAGE);
        }
    };

    let outcome = run(&job, args.timeout_ms);
    let (code, payload) = match outcome {
        Ok(payload) => (EXIT_OK, payload),
        Err((code, payload)) => (code, payload),
    };
    write_result(&job.result_path, &payload);
    if code != EXIT_OK {
        // 失败也要把用户带回应用：助手跑完就退出，不重启的话用户面对的是空桌面
        // （0.3.6 → 0.3.7 实测：swap 失败后 QIO 窗口再也没回来）。
        if let Some(exe) = &job.relaunch {
            match std::process::Command::new(exe).spawn() {
                Ok(_) => log_line("更新未完成，已重新启动旧版本"),
                Err(err) => log_line(&format!("更新未完成，且重启失败（请手动启动）：{err}")),
            }
        }
    }
    if args.json {
        println!("{}", serde_json::to_string(&payload).unwrap_or_default());
    }
    std::process::exit(code);
}
