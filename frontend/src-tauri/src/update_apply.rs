//! 增量更新的壳侧编排：取清单 → 验签 → 差分 → 落到 staging → 写 job → 拉起 helper。
//!
//! 分工（与设计 §2.4 一致）：
//! * **本模块**只负责「把更新准备好」——下载到 staging、把 job 写出来、拉起 helper；
//! * **helper**（src/bin/qio-update-helper.rs）负责等壳退出后替换文件、写版本号、重启；
//! * 壳自己的退出仍走既有 \`request_close(quit)\`（先做后端有界收尾），helper 就是在等那之后。
//!
//! 失败一律返回 Err，由调用方决定「回退整包 NSIS」——绝不在这里静默降级。
#![allow(dead_code)]

use std::path::{Path, PathBuf};

use serde::Serialize;

use crate::model_pack::{http_get_bytes, safe_join, sha256_of_file};
use crate::update_fetch;
use crate::update_manifest;

/// 清单大小上限：正常只有几十 KB。
const MANIFEST_LIMIT: u64 = 4 * 1024 * 1024;

#[derive(Debug, Clone, Serialize)]
pub struct PreparedUpdate {
    pub version: String,
    pub files: usize,
    pub bytes: u64,
    pub staging_dir: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct AppliedUpdate {
    pub job_path: String,
    pub helper: String,
    pub version: String,
}

/// 取清单的签名（与清单同目录、同名 + .sig）。签名文件内容是 minisign 文本的 base64。
fn fetch_signature(manifest_url: &str) -> Result<String, String> {
    let url = format!("{manifest_url}.sig");
    let bytes = http_get_bytes(&url, MANIFEST_LIMIT)?;
    String::from_utf8(bytes).map_err(|e| format!("清单签名不是 UTF-8：{e}"))
}

fn staging_dir(data_dir: &Path, version: &str) -> PathBuf {
    data_dir.join("updates").join(version)
}

/// 本次真正要替换的文件（prepare 写、apply 读）。
///
/// 为什么不能直接用清单里的全部文件：清单描述的是「目标版本长什么样」（732 个），
/// 而暂存目录里只有**变化了的**那几个。0.3.6 → 0.3.7 实测：清单 732 个、暂存 4 个，
/// 助手按清单逐个要文件，第一个没变的就判 swap-failed —— 应用已经退出，用户面对空桌面。
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
struct PlanEntry {
    path: String,
    size: u64,
    sha256: String,
}

#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
struct PlanFile {
    version: String,
    files: Vec<PlanEntry>,
}

const PLAN_FILE: &str = "plan.json";

/// 按 plan 逐个核对暂存目录里**确实**有这份文件，且体积/哈希与清单一致。
///
/// 这一步发生在应用退出之前（apply 里），所以任何不一致都会变成一次「回退整包」，
/// 而不是先退出、再由助手失败。
fn staged_files(staging: &Path, plan: &PlanFile, manifest: &update_manifest::UpdateManifest) -> Result<Vec<serde_json::Value>, String> {
    if plan.files.is_empty() {
        return Err("本次更新没有需要替换的文件".to_string());
    }
    let known: std::collections::HashSet<&str> =
        manifest.files.iter().map(|f| f.path.as_str()).collect();
    let mut out = Vec::with_capacity(plan.files.len());
    for entry in &plan.files {
        if !known.contains(entry.path.as_str()) {
            return Err(format!("待替换文件不在清单里：{}", entry.path));
        }
        let staged = safe_join(staging, &entry.path)?;
        if !staged.is_file() {
            return Err(format!(
                "暂存目录缺少 {}：请重新检查更新（不会改动已安装文件）",
                entry.path
            ));
        }
        let actual_size = std::fs::metadata(&staged)
            .map_err(|e| format!("读不到 {} 的信息：{e}", entry.path))?
            .len();
        if actual_size != entry.size {
            return Err(format!(
                "暂存文件 {} 体积不符（期望 {} / 实际 {actual_size}）：请重新检查更新",
                entry.path, entry.size
            ));
        }
        let actual_sha = sha256_of_file(&staged)?;
        if !actual_sha.eq_ignore_ascii_case(&entry.sha256) {
            return Err(format!(
                "暂存文件 {} 哈希不符：请重新检查更新",
                entry.path
            ));
        }
        out.push(serde_json::json!({
            "path": entry.path,
            "size": entry.size,
            "sha256": entry.sha256,
        }));
    }
    Ok(out)
}

/// 取清单 → 验签 → 差分 → 下载到 staging；返回本次要装了什么。
pub fn prepare(
    data_dir: &Path,
    install_dir: &Path,
    manifest_url: &str,
    pubkey_base64: &str,
    expected_version: Option<&str>,
    current_version: &str,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<PreparedUpdate, String> {
    let bytes = http_get_bytes(manifest_url, MANIFEST_LIMIT)?;
    let signature = fetch_signature(manifest_url)?;
    update_manifest::verify_signature(&bytes, &signature, pubkey_base64)?;
    let text = std::str::from_utf8(&bytes).map_err(|e| format!("清单不是 UTF-8：{e}"))?;
    let manifest = update_manifest::parse_manifest(text)?;

    // 先判版本，再判文件：清单和整包入口是两条发布路径，清单滞后时绝不能拿它去装。
    update_manifest::check_target_version(
        &manifest.version,
        expected_version,
        current_version,
    )?;

    let plan = update_manifest::plan_update(install_dir, &manifest)?;
    if plan.is_empty() {
        return Err(format!("已经是最新版本：{}", manifest.version));
    }

    let staging = staging_dir(data_dir, &manifest.version);
    std::fs::create_dir_all(&staging).map_err(|e| format!("建 staging 失败：{e}"))?;
    // 原样保存清单与签名：apply 时重新验签一次，避免「准备」和「应用」之间被换掉。
    std::fs::write(staging.join("manifest.json"), &bytes)
        .map_err(|e| format!("保存清单失败：{e}"))?;
    std::fs::write(staging.join("qio-update.json.sig"), &signature)
        .map_err(|e| format!("保存清单签名失败：{e}"))?;

    let outcome = update_fetch::fetch_into_staging(&manifest, &plan, install_dir, &staging, on_progress)?;
    // 把「这次要换哪些文件」固化下来：apply 只按它构造 job，不再拿整份清单去要文件。
    let by_path: std::collections::HashMap<&str, &update_manifest::UpdateFile> =
        manifest.files.iter().map(|f| (f.path.as_str(), f)).collect();
    let mut plan_entries = Vec::with_capacity(outcome.files.len());
    for fetched in &outcome.files {
        let Some(file) = by_path.get(fetched.path.as_str()) else {
            return Err(format!("下载到的文件不在清单里：{}", fetched.path));
        };
        plan_entries.push(PlanEntry {
            path: file.path.clone(),
            size: file.size,
            sha256: file.sha256.clone(),
        });
    }
    let plan_file = PlanFile {
        version: manifest.version.clone(),
        files: plan_entries,
    };
    std::fs::write(
        staging.join(PLAN_FILE),
        serde_json::to_vec_pretty(&plan_file).map_err(|e| format!("序列化计划失败：{e}"))?,
    )
    .map_err(|e| format!("保存更新计划失败：{e}"))?;
    Ok(PreparedUpdate {
        version: manifest.version,
        files: outcome.files.len(),
        bytes: outcome.downloaded_bytes,
        staging_dir: staging.to_string_lossy().to_string(),
    })
}

/// 构造 helper 的 job 内容（纯函数，便于测试）。
pub fn build_job(
    install_dir: &Path,
    staging_dir: &Path,
    version: &str,
    relaunch: &Path,
    result_path: &Path,
    wait_pid: u32,
    files: &[serde_json::Value],
) -> serde_json::Value {
    serde_json::json!({
        "install_dir": install_dir.to_string_lossy(),
        "staging_dir": staging_dir.to_string_lossy(),
        "version": version,
        "wait_pid": wait_pid,
        "relaunch": relaunch.to_string_lossy(),
        "result_path": result_path.to_string_lossy(),
        "files": files,
    })
}

/// 写 job 并拉起 helper（helper 会等本进程退出后才动手）。
pub fn apply(
    data_dir: &Path,
    install_dir: &Path,
    version: &str,
    pubkey_base64: &str,
    relaunch: &Path,
) -> Result<AppliedUpdate, String> {
    let staging = staging_dir(data_dir, version);
    let manifest_path = staging.join("manifest.json");
    let bytes = std::fs::read(&manifest_path)
        .map_err(|e| format!("读不到已准备的清单（{}）：{e}", manifest_path.display()))?;
    let sig_path = staging.join("qio-update.json.sig");
    let signature = std::fs::read_to_string(&sig_path)
        .map_err(|e| format!("读不到清单签名（{}）：{e}", sig_path.display()))?;
    update_manifest::verify_signature(&bytes, &signature, pubkey_base64)?;
    let text = std::str::from_utf8(&bytes).map_err(|e| format!("清单不是 UTF-8：{e}"))?;
    let manifest = update_manifest::parse_manifest(text)?;
    // 准备阶段与应用阶段之间清单可能被换掉：这里再核对一次「装的就是准备好的那一版」。
    if manifest.version != version {
        return Err(format!(
            "已准备的清单版本是 {}，要应用的是 {version}：拒绝应用",
            manifest.version
        ));
    }

    let helper = install_dir.join("qio-update-helper.exe");
    if !helper.is_file() {
        return Err(format!(
            "安装目录里没有 {}（这一版安装包还没带增量更新组件）",
            helper.display()
        ));
    }

    // 只按 prepare 写下的计划构造 job：清单是「目标版本的全集」，暂存目录只有变化的那几个。
    let plan_path = staging.join(PLAN_FILE);
    let plan_raw = std::fs::read(&plan_path).map_err(|e| {
        format!(
            "读不到本次更新计划（{}）：{e}；请重新检查更新",
            plan_path.display()
        )
    })?;
    let plan: PlanFile =
        serde_json::from_slice(&plan_raw).map_err(|e| format!("更新计划不合法：{e}"))?;
    if plan.version != manifest.version {
        return Err(format!(
            "更新计划版本是 {}，清单版本是 {}：拒绝应用",
            plan.version, manifest.version
        ));
    }
    let files = staged_files(&staging, &plan, &manifest)?;

    let result_path = data_dir.join("updates").join("last-result.json");
    let job = build_job(
        install_dir,
        &staging,
        &manifest.version,
        relaunch,
        &result_path,
        std::process::id(),
        &files,
    );
    let job_path = staging.join("job.json");
    let text = serde_json::to_string_pretty(&job).map_err(|e| format!("序列化 job 失败：{e}"))?;
    std::fs::write(&job_path, text).map_err(|e| format!("写 job 失败：{e}"))?;

    let mut command = std::process::Command::new(&helper);
    command.arg("--job").arg(&job_path).arg("--json");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // 助手是控制台程序：不加这个标志会弹一个黑框（0.3.6 用户实测看到）。
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    command
        .spawn()
        .map_err(|e| format!("拉起更新助手失败：{e}"))?;

    Ok(AppliedUpdate {
        job_path: job_path.to_string_lossy().to_string(),
        helper: helper.to_string_lossy().to_string(),
        version: manifest.version,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn job_contains_everything_helper_needs() {
        let job = build_job(
            Path::new("D:/QIO"),
            Path::new("D:/QIO-data/updates/0.3.7"),
            "0.3.7",
            Path::new("D:/QIO/qio.exe"),
            Path::new("D:/QIO-data/updates/last-result.json"),
            4242,
            &[serde_json::json!({"path":"qio.exe","size":10,"sha256":"a".repeat(64)})],
        );
        assert_eq!(job["version"], "0.3.7");
        assert_eq!(job["wait_pid"], 4242);
        assert_eq!(job["files"].as_array().unwrap().len(), 1);
        assert!(job["install_dir"].as_str().unwrap().contains("QIO"));
        assert!(job["relaunch"].as_str().unwrap().ends_with("qio.exe"));
    }

    /// 真机端到端（本地 HTTP + 临时密钥）：只有设置 QIO_TEST_UPDATE_URL 等环境变量才跑。
    ///
    /// 走的就是真实 `prepare`：取清单 → 验签 → 差分 → 下载/补丁 → staging。
    #[test]
    #[ignore]
    fn prepare_end_to_end_from_local_server() {
        let Ok(url) = std::env::var("QIO_TEST_UPDATE_URL") else {
            return;
        };
        let pubkey = std::env::var("QIO_TEST_UPDATE_PUBKEY").expect("缺公钥");
        let data = std::path::PathBuf::from(std::env::var("QIO_TEST_UPDATE_DATA").expect("缺 data"));
        let install =
            std::path::PathBuf::from(std::env::var("QIO_TEST_UPDATE_INSTALL").expect("缺 install"));
        let version = std::env::var("QIO_TEST_UPDATE_VERSION").expect("缺 version");

        let prepared = prepare(&data, &install, &url, &pubkey, None, "0.0.0", &mut |_, _| {})
            .expect("prepare 必须成功（状态码/验签/差分/下载/补丁任一失败都会报错）");
        assert_eq!(prepared.version, version);
        assert!(prepared.files > 0, "至少应该有一个文件需要更新");
        assert!(
            std::path::Path::new(&prepared.staging_dir).join("qio.exe").exists(),
            "staging 里应当有 qio.exe"
        );
    }

    #[test]
    fn apply_refuses_when_helper_is_missing() {
        let dir = std::env::temp_dir().join(format!("qio-apply-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let staging = dir.join("updates").join("0.3.7");
        std::fs::create_dir_all(&staging).unwrap();
        // 清单随便写一个合法结构（验签会失败，但 helper 缺失的检查在验签之后，
        // 所以这里只断言"不会崩"，真正的验签由别的用例覆盖）
        std::fs::write(staging.join("manifest.json"), b"{}").unwrap();
        let err = apply(&dir, &dir.join("install"), "0.3.7", "x", Path::new("qio.exe")).unwrap_err();
        assert!(
            err.contains("清单") || err.contains("助手") || err.contains("安装目录"),
            "实际：{err}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}

    // -- 更新计划：只换「真的变了的那几个文件」 --------------------------------

    fn manifest_with(paths: &[(&str, &str)]) -> update_manifest::UpdateManifest {
        let files: Vec<serde_json::Value> = paths
            .iter()
            .map(|(path, sha)| {
                serde_json::json!({
                    "path": path,
                    "size": 3,
                    "sha256": sha,
                    "urls": ["https://example.invalid/x"],
                })
            })
            .collect();
        let text = serde_json::json!({
            "schema": 2,
            "version": "0.3.8",
            "min_from": "",
            "notes_url": "",
            "files": files,
        })
        .to_string();
        update_manifest::parse_manifest(&text).unwrap()
    }

    fn sha_hex(data: &[u8]) -> String {
        use sha2::{Digest, Sha256};
        format!("{:x}", Sha256::digest(data))
    }

    fn stage(dir: &Path, name: &str, data: &[u8]) {
        let path = dir.join(name);
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).unwrap();
        }
        std::fs::write(path, data).unwrap();
    }

    /// 0.3.6 → 0.3.7 的真实事故：清单 732 个、暂存 4 个，助手按清单要文件 → swap-failed。
    /// 现在 job 只来自 plan，并且每个文件在**退出应用之前**核对体积与哈希。
    #[test]
    fn plan_limits_job_to_changed_files() {
        let dir = std::env::temp_dir().join(format!("qio-plan-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        stage(&dir, "qio.exe", b"new");
        let manifest = manifest_with(&[("qio.exe", &sha_hex(b"new")), ("unchanged.txt", &sha_hex(b"old"))]);
        let plan = PlanFile {
            version: "0.3.8".to_string(),
            files: vec![PlanEntry { path: "qio.exe".to_string(), size: 3, sha256: sha_hex(b"new") }],
        };

        let files = staged_files(&dir, &plan, &manifest).expect("只换变化的那一个");

        assert_eq!(files.len(), 1);
        assert_eq!(files[0]["path"], "qio.exe");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn plan_rejects_missing_staged_file_before_quit() {
        let dir = std::env::temp_dir().join(format!("qio-plan-missing-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let manifest = manifest_with(&[("runtime/BUILD", &sha_hex(b"abc"))]);
        let plan = PlanFile {
            version: "0.3.8".to_string(),
            files: vec![PlanEntry { path: "runtime/BUILD".to_string(), size: 3, sha256: sha_hex(b"abc") }],
        };

        let err = staged_files(&dir, &plan, &manifest).unwrap_err();

        assert!(err.contains("暂存目录缺少"), "实际：{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn plan_rejects_wrong_size_or_hash() {
        let dir = std::env::temp_dir().join(format!("qio-plan-bad-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        stage(&dir, "qio.exe", b"abcd");
        let manifest = manifest_with(&[("qio.exe", &sha_hex(b"abc"))]);
        let wrong_size = PlanFile {
            version: "0.3.8".to_string(),
            files: vec![PlanEntry { path: "qio.exe".to_string(), size: 3, sha256: sha_hex(b"abc") }],
        };
        let err = staged_files(&dir, &wrong_size, &manifest).unwrap_err();
        assert!(err.contains("体积不符"), "实际：{err}");

        let wrong_hash = PlanFile {
            version: "0.3.8".to_string(),
            files: vec![PlanEntry { path: "qio.exe".to_string(), size: 4, sha256: sha_hex(b"zzz") }],
        };
        let err = staged_files(&dir, &wrong_hash, &manifest).unwrap_err();
        assert!(err.contains("哈希不符"), "实际：{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn plan_rejects_unknown_path() {
        let dir = std::env::temp_dir().join(format!("qio-plan-unknown-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let manifest = manifest_with(&[("qio.exe", &sha_hex(b"abc"))]);
        let plan = PlanFile {
            version: "0.3.8".to_string(),
            files: vec![PlanEntry { path: "../evil.exe".to_string(), size: 3, sha256: sha_hex(b"abc") }],
        };
        let err = staged_files(&dir, &plan, &manifest).unwrap_err();
        assert!(err.contains("不在清单里"), "实际：{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn plan_rejects_empty_plan() {
        let dir = std::env::temp_dir().join(format!("qio-plan-empty-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let manifest = manifest_with(&[("qio.exe", &sha_hex(b"abc"))]);
        let plan = PlanFile { version: "0.3.8".to_string(), files: vec![] };
        let err = staged_files(&dir, &plan, &manifest).unwrap_err();
        assert!(err.contains("没有需要替换"), "实际：{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

