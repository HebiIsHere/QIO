//! 已安装文件的替换、回滚与自愈（qio-update-helper 与 qio 主程序共用）。
//!
//! 2026-12-01 本机实测（见 docs/superpowers/plans/2026-11-30-…md 附录）：
//! * 运行中的 exe **删不掉，但改得掉**；
//! * 改名腾空后，可以写入同名新文件并立刻启动；
//! * 改名成功后掉电/被杀，下次把 .old 改名回去就恢复。
//!
//! 所以这里的策略是：**先把新文件写进同目录的 .qio-new-<token> 并校验，再用
//! ReplaceFileW 做「原子替换 + 留备份」**；ReplaceFileW 不可用时退回两次 rename，
//! 且第二次失败会立刻把备份改回去。任何一步失败都不会留下"文件半新半旧"。
//!
//! 只处理**安装目录顶层**的文件（qio.exe / qio-backend.exe）。带子目录的运行时文件
//! 现在不参与增量替换 —— 真要换就整包走 NSIS，别在这里扩大爆炸半径。

use std::fs;
use std::path::{Path, PathBuf};

/// 要替换的一个文件。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SwapEntry {
    pub path: String,
    pub sha256: String,
    pub size: u64,
}

/// 自愈结果（给日志与退出码用）。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RecoverReport {
    pub restored: Vec<String>,
    pub removed: Vec<String>,
    pub problems: Vec<String>,
}

impl RecoverReport {
    pub fn is_clean(&self) -> bool {
        self.restored.is_empty() && self.removed.is_empty() && self.problems.is_empty()
    }
}

/// 只接受相对路径（拒绝绝对路径与 ..），与清单校验同一口径。
fn safe_join(root: &Path, relative: &str) -> Result<PathBuf, String> {
    if relative.trim().is_empty() {
        return Err("路径为空".to_string());
    }
    let normalized = relative.replace('\\', "/");
    let candidate = Path::new(&normalized);
    if candidate.is_absolute() {
        return Err(format!("不允许绝对路径：{relative}"));
    }
    let mut joined = root.to_path_buf();
    for component in candidate.components() {
        match component {
            std::path::Component::Normal(part) => joined.push(part),
            _ => return Err(format!("不允许的路径成分：{relative}")),
        }
    }
    Ok(joined)
}

fn sha256_of(path: &Path) -> Result<String, String> {
    use sha2::{Digest, Sha256};
    let bytes = fs::read(path).map_err(|e| format!("读 {} 失败：{e}", path.display()))?;
    Ok(format!("{:x}", Sha256::digest(&bytes)))
}

fn verify_file(path: &Path, entry: &SwapEntry) -> Result<(), String> {
    let meta = fs::metadata(path).map_err(|_| format!("{} 不存在", path.display()))?;
    if meta.len() != entry.size {
        return Err(format!(
            "{} 体积不符：期望 {} / 实际 {}",
            path.display(),
            entry.size,
            meta.len()
        ));
    }
    let actual = sha256_of(path)?;
    if !actual.eq_ignore_ascii_case(&entry.sha256) {
        return Err(format!("{} 哈希不符", path.display()));
    }
    Ok(())
}

fn sibling(target: &Path, suffix: &str) -> PathBuf {
    let name = target
        .file_name()
        .map(|v| v.to_string_lossy().to_string())
        .unwrap_or_else(|| "file".to_string());
    target.with_file_name(format!("{name}{suffix}"))
}

/// ReplaceFileW：原子替换并把旧文件留成备份（同一卷内）。
#[cfg(windows)]
fn replace_file_with_backup(target: &Path, replacement: &Path, backup: &Path) -> std::io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::ReplaceFileW;

    fn wide(path: &Path) -> Vec<u16> {
        path.as_os_str()
            .encode_wide()
            .chain(std::iter::once(0))
            .collect()
    }
    let target_w = wide(target);
    let replacement_w = wide(replacement);
    let backup_w = wide(backup);
    let ok = unsafe {
        ReplaceFileW(
            target_w.as_ptr(),
            replacement_w.as_ptr(),
            backup_w.as_ptr(),
            0,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

#[cfg(not(windows))]
fn replace_file_with_backup(_: &Path, _: &Path, _: &Path) -> std::io::Result<()> {
    Err(std::io::Error::new(
        std::io::ErrorKind::Unsupported,
        "ReplaceFileW 仅 Windows 可用",
    ))
}

/// 把一个文件从 staging 换进安装目录。
///
/// 步骤：校验 staging → 复制到同目录 `.qio-new-<token>` → 再校验 → 原子替换（带备份）。
pub fn swap_in(
    install_dir: &Path,
    staging_dir: &Path,
    entry: &SwapEntry,
    token: &str,
) -> Result<(), String> {
    let target = safe_join(install_dir, &entry.path)?;
    let staged = safe_join(staging_dir, &entry.path)?;
    verify_file(&staged, entry)?;

    if let Some(parent) = target.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("建目录失败（{}）：{e}", parent.display()))?;
    }
    let pending = sibling(&target, &format!(".qio-new-{token}"));
    let backup = sibling(&target, &format!(".qio-old-{token}"));
    let _ = fs::remove_file(&pending);
    fs::copy(&staged, &pending).map_err(|e| format!("复制新文件失败：{e}"))?;
    verify_file(&pending, entry)?;

    if !target.exists() {
        fs::rename(&pending, &target).map_err(|e| format!("就位 {} 失败：{e}", entry.path))?;
        return Ok(());
    }

    match replace_file_with_backup(&target, &pending, &backup) {
        Ok(()) => Ok(()),
        Err(err) => {
            // 退路：两次 rename；第二次失败立刻把备份改回去，绝不留在"目标缺失"状态。
            log::warn!(
                "[qio] ReplaceFileW 不可用（{err}），退回两次 rename：{}",
                entry.path
            );
            let _ = fs::remove_file(&pending);
            fs::copy(&staged, &pending).map_err(|e| format!("复制新文件失败：{e}"))?;
            fs::rename(&target, &backup).map_err(|e| format!("腾空旧文件失败：{e}"))?;
            if let Err(e) = fs::rename(&pending, &target) {
                let _ = fs::rename(&backup, &target);
                return Err(format!("就位 {} 失败（已还原旧文件）：{e}", entry.path));
            }
            Ok(())
        }
    }
}

/// 回滚：把备份改回原名，删掉未完成的 .qio-new。
pub fn rollback(install_dir: &Path, entries: &[SwapEntry], token: &str) -> Vec<String> {
    let mut notes = Vec::new();
    for entry in entries {
        let Ok(target) = safe_join(install_dir, &entry.path) else {
            continue;
        };
        let pending = sibling(&target, &format!(".qio-new-{token}"));
        let backup = sibling(&target, &format!(".qio-old-{token}"));
        if pending.exists() {
            let _ = fs::remove_file(&pending);
        }
        if backup.exists() {
            if target.exists() {
                let _ = fs::remove_file(&target);
            }
            match fs::rename(&backup, &target) {
                Ok(()) => notes.push(format!("已回滚 {}", entry.path)),
                Err(err) => notes.push(format!("回滚 {} 失败：{err}", entry.path)),
            }
        }
    }
    notes
}

/// 替换全部成功之后清理备份（尽力而为）。
///
/// 备份是为了回滚；替换完成、注册表也写好之后它就没用了。
/// 不删的话每次更新都会在安装目录里留一份与安装包同样大的旧文件。
pub fn cleanup_backups(install_dir: &Path, entries: &[SwapEntry], token: &str) -> Vec<String> {
    let mut notes = Vec::new();
    for entry in entries {
        let Ok(target) = safe_join(install_dir, &entry.path) else {
            continue;
        };
        let backup = sibling(&target, &format!(".qio-old-{token}"));
        if backup.exists() {
            match fs::remove_file(&backup) {
                Ok(()) => notes.push(format!("已清理备份 {}", entry.path)),
                Err(err) => notes.push(format!("清理备份 {} 失败（下次启动会再试）：{err}", entry.path)),
            }
        }
    }
    notes
}

/// 启动自愈：处理上次遗留的 .qio-old-* / .qio-new-*。
///
/// 规则只有一条硬道理：**目标缺失时，备份就是真相** —— 先改名回去，再由调用方决定是否重新更新。
pub fn recover(install_dir: &Path) -> RecoverReport {
    let mut report = RecoverReport::default();
    let entries = match fs::read_dir(install_dir) {
        Ok(entries) => entries,
        Err(err) => {
            report
                .problems
                .push(format!("读安装目录失败：{err}"));
            return report;
        }
    };
    for item in entries.flatten() {
        let path = item.path();
        if !path.is_file() {
            continue;
        }
        let name = item.file_name().to_string_lossy().to_string();
        if let Some(index) = name.rfind(".qio-old-") {
            let base_name = &name[..index];
            let target = install_dir.join(base_name);
            if target.exists() {
                // 目标已在（替换其实成功过），备份是上一版残留
                match fs::remove_file(&path) {
                    Ok(()) => report.removed.push(name.clone()),
                    Err(err) => report.problems.push(format!("删残留 {name} 失败：{err}")),
                }
            } else {
                match fs::rename(&path, &target) {
                    Ok(()) => report.restored.push(name.clone()),
                    Err(err) => report.problems.push(format!("恢复 {name} 失败：{err}")),
                }
            }
        } else if name.contains(".qio-new-") {
            // 没完成的副本：目标要么还在（替换没发生），要么已经换好；两种情况都删掉
            match fs::remove_file(&path) {
                Ok(()) => report.removed.push(name.clone()),
                Err(err) => report.problems.push(format!("删残留 {name} 失败：{err}")),
            }
        }
    }
    report
}

/// 写版本号的结果。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RegistryWriteOutcome {
    /// 已写入
    Written,
    /// 安装登记键不存在（便携版 / 测试环境）：不算失败
    KeyMissing,
}

/// 把控制面板里显示的版本号改成新版本。
#[cfg(windows)]
pub fn set_display_version(version: &str) -> Result<RegistryWriteOutcome, String> {
    set_display_version_in(DEFAULT_UNINSTALL_SUBKEY, version)
}

/// 默认的安装登记位置（currentUser 安装）。
pub const DEFAULT_UNINSTALL_SUBKEY: &str =
    "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\QIO";

/// 指定子键版本（测试与将来换登记位置都用它）。
#[cfg(windows)]
pub fn set_display_version_in(
    subkey_path: &str,
    version: &str,
) -> Result<RegistryWriteOutcome, String> {
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegOpenKeyExW, RegSetValueExW, HKEY_CURRENT_USER, KEY_SET_VALUE, REG_SZ,
    };

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain(std::iter::once(0)).collect()
    }

    let subkey = wide(subkey_path);
    let mut key = std::ptr::null_mut();
    let opened = unsafe {
        RegOpenKeyExW(
            HKEY_CURRENT_USER,
            subkey.as_ptr(),
            0,
            KEY_SET_VALUE,
            &mut key,
        )
    };
    if opened != 0 {
        // 2 = 键不存在：说明没有走 NSIS 安装登记（便携/测试），这不是更新失败的理由。
        if opened == 2 {
            return Ok(RegistryWriteOutcome::KeyMissing);
        }
        return Err(format!("打开注册表失败（code={opened}）"));
    }
    let value_name = wide("DisplayVersion");
    let data = wide(version);
    let bytes: &[u8] =
        unsafe { std::slice::from_raw_parts(data.as_ptr() as *const u8, data.len() * 2) };
    let written = unsafe {
        RegSetValueExW(
            key,
            value_name.as_ptr(),
            0,
            REG_SZ,
            bytes.as_ptr(),
            bytes.len() as u32,
        )
    };
    unsafe { RegCloseKey(key) };
    if written != 0 {
        return Err(format!("写 DisplayVersion 失败（code={written}）"));
    }
    Ok(RegistryWriteOutcome::Written)
}

#[cfg(not(windows))]
pub fn set_display_version_in(
    _subkey: &str,
    _version: &str,
) -> Result<RegistryWriteOutcome, String> {
    Err("仅 Windows 支持".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("qio-swap-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn entry_for(path: &str, bytes: &[u8]) -> SwapEntry {
        use sha2::{Digest, Sha256};
        SwapEntry {
            path: path.to_string(),
            sha256: format!("{:x}", Sha256::digest(bytes)),
            size: bytes.len() as u64,
        }
    }

    #[test]
    fn swap_creates_missing_file() {
        let dir = temp_dir("create");
        let install = dir.join("install");
        let staging = dir.join("staging");
        fs::create_dir_all(&install).unwrap();
        fs::create_dir_all(&staging).unwrap();
        fs::write(staging.join("qio.exe"), b"NEW").unwrap();

        let entry = entry_for("qio.exe", b"NEW");
        swap_in(&install, &staging, &entry, "t1").expect("应当成功");
        assert_eq!(fs::read(install.join("qio.exe")).unwrap(), b"NEW");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn swap_replaces_existing_and_keeps_backup() {
        let dir = temp_dir("replace");
        let install = dir.join("install");
        let staging = dir.join("staging");
        fs::create_dir_all(&install).unwrap();
        fs::create_dir_all(&staging).unwrap();
        fs::write(install.join("qio.exe"), b"OLD").unwrap();
        fs::write(staging.join("qio.exe"), b"NEW").unwrap();

        let entry = entry_for("qio.exe", b"NEW");
        swap_in(&install, &staging, &entry, "t2").expect("应当成功");
        assert_eq!(fs::read(install.join("qio.exe")).unwrap(), b"NEW");
        let backup = install.join("qio.exe.qio-old-t2");
        assert_eq!(fs::read(&backup).unwrap(), b"OLD", "旧文件必须留成备份");

        rollback(&install, &[entry], "t2");
        assert_eq!(fs::read(install.join("qio.exe")).unwrap(), b"OLD");
        assert!(!backup.exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn swap_rejects_tampered_staging() {
        let dir = temp_dir("tamper");
        let install = dir.join("install");
        let staging = dir.join("staging");
        fs::create_dir_all(&install).unwrap();
        fs::create_dir_all(&staging).unwrap();
        fs::write(install.join("qio.exe"), b"OLD").unwrap();
        fs::write(staging.join("qio.exe"), b"EVIL").unwrap();

        let entry = entry_for("qio.exe", b"NEW");
        let err = swap_in(&install, &staging, &entry, "t3").unwrap_err();
        assert!(err.contains("哈希不符") || err.contains("体积不符"), "实际：{err}");
        assert_eq!(fs::read(install.join("qio.exe")).unwrap(), b"OLD", "失败不能动旧文件");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn cleanup_removes_backups_after_success() {
        let dir = temp_dir("cleanup-backups");
        let install = dir.join("install");
        let staging = dir.join("staging");
        fs::create_dir_all(&install).unwrap();
        fs::create_dir_all(&staging).unwrap();
        fs::write(install.join("qio.exe"), b"OLD").unwrap();
        fs::write(staging.join("qio.exe"), b"NEW").unwrap();

        let entry = entry_for("qio.exe", b"NEW");
        swap_in(&install, &staging, &entry, "c1").expect("swap");
        assert!(install.join("qio.exe.qio-old-c1").exists());

        let notes = cleanup_backups(&install, std::slice::from_ref(&entry), "c1");
        assert_eq!(notes.len(), 1, "应当报告清理了一条备份：{notes:?}");
        assert!(!install.join("qio.exe.qio-old-c1").exists());
        assert_eq!(fs::read(install.join("qio.exe")).unwrap(), b"NEW");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn recover_restores_backup_when_target_missing() {
        let dir = temp_dir("recover");
        fs::write(dir.join("qio.exe.qio-old-x"), b"OLD").unwrap();
        let report = recover(&dir);
        assert_eq!(report.restored.len(), 1);
        assert_eq!(fs::read(dir.join("qio.exe")).unwrap(), b"OLD");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn recover_removes_stale_backup_and_partial_copies() {
        let dir = temp_dir("cleanup");
        fs::write(dir.join("qio.exe"), b"NEW").unwrap();
        fs::write(dir.join("qio.exe.qio-old-x"), b"OLD").unwrap();
        fs::write(dir.join("qio.exe.qio-new-x"), b"PARTIAL").unwrap();
        let report = recover(&dir);
        assert_eq!(report.removed.len(), 2);
        assert_eq!(fs::read(dir.join("qio.exe")).unwrap(), b"NEW");
        let _ = fs::remove_dir_all(&dir);
    }
}
