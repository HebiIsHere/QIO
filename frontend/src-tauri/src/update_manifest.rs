//! 增量更新清单 v2（`qio-update.json`）的解析、校验与「本地差分计划」。
//!
//! 设计：docs/superpowers/specs/2026-11-29-model-split-and-delta-update.md §2.3–2.4。
//!
//! 这一层只做**可判定的纯逻辑**：清单能不能信、本地缺哪些文件、哪些文件能走补丁。
//! 下载、补丁还原、helper 替换与回滚在下一步接进来（M3a-2）。
//!
//! 三条硬约束：
//! 1. 清单里的路径一律相对、必须过 safe_join —— 与服务端产出的安装目录布局一致；
//! 2. 每个文件自带 sha256，**下载/还原后按它校验**，补丁只是传输格式；
//! 3. 本地文件哈希与任何 patch.base_sha256 对不上就退回整文件下载（跨版本用户），
//!    绝不拿"看起来差不多"的旧文件去套补丁。
//!
//! 注意：本模块先落地协议与计划，**签名校验**在 M3a-2 与之一起接（minisign，公钥来自
//! tauri.conf 内嵌的 updater 公钥）。在此之前它不会改变任何真实文件。
#![allow(dead_code)]

use std::collections::HashSet;
use std::path::{Path, PathBuf};

use crate::model_pack::{safe_join, sha256_of_file};

/// 清单里的一个补丁（从 base_sha256 那一版升到本文件）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PatchSpec {
    pub base_sha256: String,
    pub url: String,
    pub size: u64,
    pub sha256: String,
}

/// 清单里的一个文件。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UpdateFile {
    pub path: String,
    pub size: u64,
    pub sha256: String,
    pub urls: Vec<String>,
    pub patches: Vec<PatchSpec>,
}

/// `qio-update.json`（schema 2）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UpdateManifest {
    pub schema: u32,
    pub version: String,
    pub min_from: String,
    pub notes_url: String,
    pub files: Vec<UpdateFile>,
}

fn is_sha256_hex(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn is_http_url(value: &str) -> bool {
    value.starts_with("https://") || value.starts_with("http://")
}

impl UpdateManifest {
    fn validate(&self) -> Result<(), String> {
        if self.schema != 2 {
            return Err(format!("不支持的清单版本：{}", self.schema));
        }
        if self.version.trim().is_empty() {
            return Err("清单缺 version".to_string());
        }
        if self.files.is_empty() {
            return Err("清单 files 为空".to_string());
        }
        let mut seen = HashSet::new();
        for file in &self.files {
            if !seen.insert(file.path.clone()) {
                return Err(format!("清单里 {} 出现了两次", file.path));
            }
            safe_join(Path::new("."), &file.path)?;
            if !is_sha256_hex(&file.sha256) {
                return Err(format!("{} 的 sha256 不合法", file.path));
            }
            if file.urls.is_empty() {
                return Err(format!("{} 没有下载地址", file.path));
            }
            for url in &file.urls {
                if !is_http_url(url) {
                    return Err(format!("{} 的下载地址不是 http(s)：{url}", file.path));
                }
            }
            for patch in &file.patches {
                if !is_sha256_hex(&patch.base_sha256) {
                    return Err(format!("{} 的补丁 base_sha256 不合法", file.path));
                }
                if !is_sha256_hex(&patch.sha256) {
                    return Err(format!("{} 的补丁 sha256 不合法", file.path));
                }
                if !is_http_url(&patch.url) {
                    return Err(format!("{} 的补丁地址不是 http(s)：{}", file.path, patch.url));
                }
            }
        }
        Ok(())
    }
}

/// 比较两个版本号：按 `.` 分段，两段都是数字时按数值比，否则按字符串比。
///
/// 返回 -1 / 0 / 1。只用于「增量清单的版本是不是更高」这一类判断；
/// QIO 的版本号是纯数字段（0.3.6 / 0.3.10），预发布后缀按字符串比较，不做语义排序。
pub fn compare_versions(a: &str, b: &str) -> i32 {
    let left: Vec<&str> = a.trim().split('.').collect();
    let right: Vec<&str> = b.trim().split('.').collect();
    let len = left.len().max(right.len());
    for i in 0..len {
        let x = left.get(i).copied().unwrap_or("0");
        let y = right.get(i).copied().unwrap_or("0");
        let ord = match (x.parse::<u64>(), y.parse::<u64>()) {
            (Ok(nx), Ok(ny)) => nx.cmp(&ny),
            _ => x.cmp(y),
        };
        if ord != std::cmp::Ordering::Equal {
            return if ord == std::cmp::Ordering::Less { -1 } else { 1 };
        }
    }
    0
}

/// 增量更新只允许装「用户确认过的那个版本，且它比本机已装版本新」。
///
/// 这两条都不是「防御性编程」：清单与整包入口是两条独立发布路径，前者滞后时
/// 客户端会拿着过期清单去装另一个版本；清单版本等于/低于本机时则是一次降级。
/// 任何一条不成立都返回错误，由调用方回退整包（绝不静默换版本）。
pub fn check_target_version(
    manifest_version: &str,
    expected_version: Option<&str>,
    current_version: &str,
) -> Result<(), String> {
    if let Some(expected) = expected_version.map(str::trim).filter(|v| !v.is_empty()) {
        if compare_versions(manifest_version, expected) != 0 {
            return Err(format!(
                "增量清单的版本是 {manifest_version}，界面显示的是 {expected}：放弃增量，改为整包"
            ));
        }
    }
    if compare_versions(manifest_version, current_version) <= 0 {
        return Err(format!(
            "增量清单的版本是 {manifest_version}，不高于本机已安装的 {current_version}：放弃增量，改为整包"
        ));
    }
    Ok(())
}

/// 解析并校验 `qio-update.json`。
pub fn parse_manifest(json: &str) -> Result<UpdateManifest, String> {
    let value: serde_json::Value =
        serde_json::from_str(json).map_err(|e| format!("清单不是合法 JSON：{e}"))?;
    let files = value
        .get("files")
        .and_then(|v| v.as_array())
        .map(|items| {
            items
                .iter()
                .filter_map(|item| {
                    let path = item.get("path").and_then(|v| v.as_str())?.to_string();
                    Some(UpdateFile {
                        path,
                        size: item.get("size").and_then(|v| v.as_u64()).unwrap_or(0),
                        sha256: item
                            .get("sha256")
                            .and_then(|v| v.as_str())
                            .unwrap_or_default()
                            .to_string(),
                        urls: item
                            .get("urls")
                            .and_then(|v| v.as_array())
                            .map(|u| {
                                u.iter()
                                    .filter_map(|v| v.as_str().map(|s| s.to_string()))
                                    .collect()
                            })
                            .unwrap_or_default(),
                        patches: item
                            .get("patches")
                            .and_then(|v| v.as_array())
                            .map(|items| {
                                items
                                    .iter()
                                    .filter_map(|p| {
                                        Some(PatchSpec {
                                            base_sha256: p
                                                .get("base_sha256")
                                                .and_then(|v| v.as_str())
                                                .unwrap_or_default()
                                                .to_string(),
                                            url: p
                                                .get("url")
                                                .and_then(|v| v.as_str())
                                                .unwrap_or_default()
                                                .to_string(),
                                            size: p.get("size").and_then(|v| v.as_u64()).unwrap_or(0),
                                            sha256: p
                                                .get("sha256")
                                                .and_then(|v| v.as_str())
                                                .unwrap_or_default()
                                                .to_string(),
                                        })
                                    })
                                    .collect()
                            })
                            .unwrap_or_default(),
                    })
                })
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();

    let manifest = UpdateManifest {
        schema: value.get("schema").and_then(|v| v.as_u64()).unwrap_or(0) as u32,
        version: value
            .get("version")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string(),
        min_from: value
            .get("min_from")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string(),
        notes_url: value
            .get("notes_url")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string(),
        files,
    };
    manifest.validate()?;
    Ok(manifest)
}

/// 用 tauri.conf 里内嵌的 updater 公钥验证清单签名。
///
/// 签名**不在清单里**（否则就是鸡生蛋）：随清单发布一个独立的 `qio-update.json.sig`，
/// 内容与安装包的 .sig 同一形式（minisign 签名文件文本的 base64）。
///
/// 与 tauri-plugin-updater 完全同一套流程（base64 → PublicKey::decode → Signature::decode →
/// verify(data, sig, allow_legacy=true)）：**清单本身就带 sha256 表**，所以「先验清单、再按
/// sha256 收文件」等价于「每个文件都被这把私钥签过」。
pub fn verify_signature(
    json_bytes: &[u8],
    signature_base64: &str,
    public_key_base64: &str,
) -> Result<(), String> {
    use base64::Engine as _;
    let engine = base64::engine::general_purpose::STANDARD;
    let key_text = engine
        .decode(public_key_base64.trim())
        .map_err(|e| format!("公钥不是合法 base64：{e}"))?;
    let key_text = String::from_utf8(key_text).map_err(|e| format!("公钥不是 UTF-8：{e}"))?;
    let public_key = minisign_verify::PublicKey::decode(&key_text)
        .map_err(|e| format!("公钥解析失败：{e}"))?;

    let sig_text = engine
        .decode(signature_base64.trim())
        .map_err(|e| format!("签名不是合法 base64：{e}"))?;
    let sig_text = String::from_utf8(sig_text).map_err(|e| format!("签名不是 UTF-8：{e}"))?;
    let signature = minisign_verify::Signature::decode(&sig_text)
        .map_err(|e| format!("签名解析失败：{e}"))?;

    public_key
        .verify(json_bytes, &signature, true)
        .map_err(|e| format!("清单签名校验失败：{e}"))
}

/// 单个文件的处理方式。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PlannedAction {
    /// 本地已与清单一致，跳过
    Skip,
    /// 整文件下载（跨版本 / 本地被改过 / 没有可用补丁）
    DownloadFull { bytes: u64 },
    /// 已有可用的旧版本，走补丁
    ApplyPatch { bytes: u64, base_sha256: String },
}

/// 计划里的一项。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PlannedFile {
    pub path: String,
    pub action: PlannedAction,
}

/// 一次更新的下载计划。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UpdatePlan {
    pub files: Vec<PlannedFile>,
    /// 预计需要从网络读取的字节数（补丁按补丁大小算）
    pub total_bytes: u64,
}

impl UpdatePlan {
    pub fn is_empty(&self) -> bool {
        self.files.iter().all(|f| f.action == PlannedAction::Skip)
    }

    pub fn to_fetch(&self) -> Vec<&PlannedFile> {
        self.files
            .iter()
            .filter(|f| f.action != PlannedAction::Skip)
            .collect()
    }
}

fn local_path(install_dir: &Path, relative: &str) -> Result<PathBuf, String> {
    safe_join(install_dir, relative)
}

/// 本地文件的 sha256；不存在或读不了都返回 None（当作"需要整文件"）。
fn local_sha256(install_dir: &Path, relative: &str) -> Option<String> {
    let path = local_path(install_dir, relative).ok()?;
    if !path.is_file() {
        return None;
    }
    sha256_of_file(&path).ok()
}

/// 算「从当前安装目录升到清单版本」需要下什么。
pub fn plan_update(install_dir: &Path, manifest: &UpdateManifest) -> Result<UpdatePlan, String> {
    let mut files = Vec::with_capacity(manifest.files.len());
    let mut total = 0u64;
    for file in &manifest.files {
        let local = local_sha256(install_dir, &file.path);
        let action = match local {
            Some(hash) if hash.eq_ignore_ascii_case(&file.sha256) => PlannedAction::Skip,
            Some(hash) => {
                // 有补丁就优先补丁；多个可用时取体积最小的那个（代价最小）。
                let patch = file
                    .patches
                    .iter()
                    .filter(|p| p.base_sha256.eq_ignore_ascii_case(&hash))
                    .min_by_key(|p| p.size);
                match patch {
                    Some(p) => PlannedAction::ApplyPatch {
                        bytes: p.size,
                        base_sha256: p.base_sha256.clone(),
                    },
                    None => PlannedAction::DownloadFull { bytes: file.size },
                }
            }
            None => PlannedAction::DownloadFull { bytes: file.size },
        };
        match &action {
            PlannedAction::Skip => {}
            PlannedAction::DownloadFull { bytes } => total += bytes,
            PlannedAction::ApplyPatch { bytes, .. } => total += bytes,
        }
        files.push(PlannedFile {
            path: file.path.clone(),
            action,
        });
    }
    Ok(UpdatePlan {
        files,
        total_bytes: total,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sha(data: &[u8]) -> String {
        use sha2::{Digest, Sha256};
        format!("{:x}", Sha256::digest(data))
    }

    fn manifest_json(files: &str) -> String {
        format!(
            "{{\"schema\":2,\"version\":\"0.3.7\",\"min_from\":\"0.3.6\",\"notes_url\":\"https://example.invalid/notes\",\"files\":[{files}]}}"
        )
    }

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("qio-update-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn parses_valid_manifest() {
        let file_sha = sha(b"NEW");
        let json = manifest_json(&format!(
            "{{\"path\":\"qio.exe\",\"size\":3,\"sha256\":\"{file_sha}\",\"urls\":[\"https://example.invalid/qio.exe\"]}}"
        ));
        let manifest = parse_manifest(&json).expect("应当解析成功");
        assert_eq!(manifest.version, "0.3.7");
        assert_eq!(manifest.files.len(), 1);
        assert_eq!(manifest.files[0].path, "qio.exe");
        assert!(manifest.files[0].patches.is_empty());
    }

    #[test]
    fn rejects_duplicate_paths() {
        let file_sha = sha(b"NEW");
        let entry = format!(
            "{{\"path\":\"qio.exe\",\"size\":3,\"sha256\":\"{file_sha}\",\"urls\":[\"https://example.invalid/qio.exe\"]}}"
        );
        let json = manifest_json(&format!("{entry},{entry}"));
        let err = parse_manifest(&json).unwrap_err();
        assert!(err.contains("出现了两次"), "实际：{err}");
    }

    #[test]
    fn rejects_path_traversal() {
        let file_sha = sha(b"NEW");
        let json = manifest_json(&format!(
            "{{\"path\":\"../evil.exe\",\"size\":3,\"sha256\":\"{file_sha}\",\"urls\":[\"https://example.invalid/x\"]}}"
        ));
        assert!(parse_manifest(&json).is_err());
    }

    #[test]
    fn rejects_non_http_url() {
        let file_sha = sha(b"NEW");
        let json = manifest_json(&format!(
            "{{\"path\":\"qio.exe\",\"size\":3,\"sha256\":\"{file_sha}\",\"urls\":[\"file:///c:/x.exe\"]}}"
        ));
        assert!(parse_manifest(&json).is_err());
    }

    #[test]
    fn plans_skip_patch_and_full_download() {
        let dir = temp_dir("plan");
        // 与清单一致 → 跳过
        std::fs::write(dir.join("same.txt"), b"NEW").unwrap();
        // 旧版本，且清单给了对应补丁 → 走补丁
        std::fs::write(dir.join("patched.txt"), b"OLD").unwrap();
        // 本地没有 → 整文件
        // 本地有但哈希不在补丁表里 → 整文件
        std::fs::write(dir.join("unknown.txt"), b"???").unwrap();

        let new_sha = sha(b"NEW");
        let old_sha = sha(b"OLD");
        let patch_sha = sha(b"PATCH");
        let json = manifest_json(&format!(
            concat!(
                "{{\"path\":\"same.txt\",\"size\":3,\"sha256\":\"{new_sha}\",\"urls\":[\"https://example.invalid/a\"]}},",
                "{{\"path\":\"patched.txt\",\"size\":3,\"sha256\":\"{new_sha}\",\"urls\":[\"https://example.invalid/b\"],\"patches\":[{{\"base_sha256\":\"{old_sha}\",\"url\":\"https://example.invalid/p\",\"size\":10,\"sha256\":\"{patch_sha}\"}}]}},",
                "{{\"path\":\"missing.txt\",\"size\":100,\"sha256\":\"{new_sha}\",\"urls\":[\"https://example.invalid/c\"]}},",
                "{{\"path\":\"unknown.txt\",\"size\":200,\"sha256\":\"{new_sha}\",\"urls\":[\"https://example.invalid/d\"]}}"
            ),
            new_sha = new_sha,
            old_sha = old_sha,
            patch_sha = patch_sha,
        ));
        let manifest = parse_manifest(&json).expect("manifest");

        let plan = plan_update(&dir, &manifest).unwrap();
        let by_path: std::collections::HashMap<&str, &PlannedAction> = plan
            .files
            .iter()
            .map(|f| (f.path.as_str(), &f.action))
            .collect();

        assert_eq!(by_path["same.txt"], &PlannedAction::Skip);
        assert_eq!(
            by_path["patched.txt"],
            &PlannedAction::ApplyPatch {
                bytes: 10,
                base_sha256: old_sha.clone()
            }
        );
        assert_eq!(
            by_path["missing.txt"],
            &PlannedAction::DownloadFull { bytes: 100 }
        );
        assert_eq!(
            by_path["unknown.txt"],
            &PlannedAction::DownloadFull { bytes: 200 }
        );
        assert_eq!(plan.total_bytes, 10 + 100 + 200);
        assert_eq!(plan.to_fetch().len(), 3);
        assert!(!plan.is_empty());

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 真实清单解析：只有设置了 QIO_TEST_UPDATE_MANIFEST 才会跑。
    #[test]
    #[ignore]
    fn parses_generated_manifest_file() {
        let Ok(path) = std::env::var("QIO_TEST_UPDATE_MANIFEST") else {
            return;
        };
        let text = std::fs::read_to_string(&path).expect("读不到清单");
        let manifest = parse_manifest(&text).expect("生成的清单必须能解析");
        assert!(!manifest.files.is_empty());
        assert!(manifest.files.iter().all(|f| !f.urls.is_empty()));
        // 生成脚本必须产出无 BOM 的 UTF-8
        assert!(!text.starts_with('﻿'), "清单不能带 BOM");
    }

    #[test]
    fn compares_versions_numerically() {
        assert_eq!(compare_versions("0.3.7", "0.3.7"), 0);
        assert_eq!(compare_versions("0.3.10", "0.3.9"), 1);
        assert_eq!(compare_versions("0.3.6", "0.3.10"), -1);
        assert_eq!(compare_versions("0.4", "0.3.9"), 1);
        assert_eq!(compare_versions(" 0.3.7 ", "0.3.7"), 0);
    }

    /// 增量只允许装「界面确认过的版本」且「比本机新」：两条都不成立时给可读原因。
    #[test]
    fn target_version_rules() {
        assert!(check_target_version("0.3.7", Some("0.3.7"), "0.3.6").is_ok());
        assert!(check_target_version("0.3.7", None, "0.3.6").is_ok());
        // 空字符串 == 没有确认目标（老调用方），不参与比对
        assert!(check_target_version("0.3.7", Some("  "), "0.3.6").is_ok());

        let mismatch = check_target_version("0.3.6", Some("0.3.7"), "0.3.5").unwrap_err();
        assert!(mismatch.contains("界面显示的是 0.3.7"), "实际：{mismatch}");

        // 不高于本机：0.3.6 装到 0.3.6 上、或 0.3.5 装到 0.3.6 上，都拒绝
        assert!(check_target_version("0.3.6", Some("0.3.6"), "0.3.6").is_err());
        let older = check_target_version("0.3.5", None, "0.3.6").unwrap_err();
        assert!(older.contains("不高于本机"), "实际：{older}");
    }

    /// 真实产物验签：只有设置了 QIO_TEST_SIGNED_ARTIFACT 才会跑（默认不读 100MB 级文件）。
    #[test]
    #[ignore]
    fn verifies_real_installer_signature() {
        let Ok(exe) = std::env::var("QIO_TEST_SIGNED_ARTIFACT") else {
            return;
        };
        // Tauri 产出的 .sig 文件内容**本身就是** base64（minisign 签名文件文本的 base64），
        // 与 latest.json 里的 signature 字段同一份；这里直接用，不能再编码一次。
        let sig_b64 = std::fs::read_to_string(format!("{exe}.sig")).expect("读不到 .sig");

        let conf: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string("tauri.conf.json").expect("tauri.conf.json"))
                .expect("tauri.conf.json 不是 JSON");
        let pubkey = conf["plugins"]["updater"]["pubkey"]
            .as_str()
            .expect("tauri.conf.json 里没有 updater 公钥")
            .to_string();

        let data = std::fs::read(&exe).expect("读不到安装包");
        verify_signature(&data, &sig_b64, &pubkey).expect("真实产物必须验签通过");

        let mut tampered = data.clone();
        tampered[0] ^= 0xff;
        assert!(
            verify_signature(&tampered, &sig_b64, &pubkey).is_err(),
            "改一个字节必须验签失败"
        );
    }

    #[test]
    fn plan_is_empty_when_everything_matches() {
        let dir = temp_dir("empty");
        std::fs::write(dir.join("qio.exe"), b"NEW").unwrap();
        let file_sha = sha(b"NEW");
        let json = manifest_json(&format!(
            "{{\"path\":\"qio.exe\",\"size\":3,\"sha256\":\"{file_sha}\",\"urls\":[\"https://example.invalid/a\"]}}"
        ));
        let manifest = parse_manifest(&json).unwrap();
        let plan = plan_update(&dir, &manifest).unwrap();
        assert!(plan.is_empty());
        assert_eq!(plan.total_bytes, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
