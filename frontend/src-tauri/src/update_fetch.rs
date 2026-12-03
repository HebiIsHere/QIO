//! 增量更新：把「差分计划」落到 staging 目录。
//!
//! 这一层只做一件事：**按计划把文件下载到 staging 并逐个校验**，绝不修改已安装目录。
//! 替换已安装文件需要独立进程（qio.exe 不能自我覆盖），那是下一步（helper）的事。
//!
//! 三条约束：
//! 1. 每个文件下载后按清单里的 sha256 逐字节校验；**校验失败立刻删掉断点** ——
//!    否则下一次「续传」会把坏字节接在好字节后面，永远对不上；
//! 2. 补丁（ApplyPatch）在本里程碑仍按整文件下载，补丁还原在下一步接；
//! 3. 全程只写 staging 目录，路径一律过 safe_join。
#![allow(dead_code)]

use std::fs;
use std::path::Path;

use crate::model_pack::{http_get_to_file, safe_join, sha256_of_file};
use crate::update_manifest::{PlannedAction, UpdateManifest, UpdatePlan};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FetchedFile {
    pub path: String,
    pub bytes: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FetchOutcome {
    pub files: Vec<FetchedFile>,
    pub downloaded_bytes: u64,
}

/// 依次尝试清单里的地址；失败的删掉断点再换下一个（坏字节不能续传）。
fn download_first(
    urls: &[String],
    part: &Path,
    size: u64,
    sha256: &str,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<u64, String> {
    let mut last = String::from("没有下载地址");
    for url in urls {
        match download_one(url, part, size, sha256, on_progress) {
            Ok(bytes) => return Ok(bytes),
            Err(err) => {
                log::warn!("[qio] 更新文件下载失败（{url}）：{err}");
                last = format!("{url} => {err}");
            }
        }
    }
    Err(format!("全部地址都失败：{last}"))
}

fn download_one(
    url: &str,
    part: &Path,
    size: u64,
    sha256: &str,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<u64, String> {
    http_get_to_file(url, part, size, on_progress)?;
    let actual = sha256_of_file(part)?;
    if !actual.eq_ignore_ascii_case(sha256) {
        let _ = fs::remove_file(part);
        return Err(format!(
            "内容与清单哈希不符（期望 {}… / 实际 {}…）",
            &sha256[..12],
            &actual[..12]
        ));
    }
    Ok(size)
}

/// 按计划把文件抓到 staging；已经就绪的文件不会出现在计划里。
pub fn fetch_into_staging(
    manifest: &UpdateManifest,
    plan: &UpdatePlan,
    install_dir: &Path,
    staging: &Path,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<FetchOutcome, String> {
    fs::create_dir_all(staging).map_err(|e| format!("建 staging 目录失败：{e}"))?;
    let total = plan.total_bytes;
    let mut done: u64 = 0;
    let mut files = Vec::new();
    on_progress(0, total);
    for planned in &plan.files {
        if planned.action == PlannedAction::Skip {
            continue;
        }
        let spec = manifest
            .files
            .iter()
            .find(|f| f.path == planned.path)
            .ok_or_else(|| format!("计划里的 {} 不在清单里", planned.path))?;
        let target = safe_join(staging, &spec.path)?;
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("建目录失败：{e}"))?;
        }
        let file_name = target
            .file_name()
            .map(|v| v.to_string_lossy().to_string())
            .unwrap_or_else(|| "download".to_string());

        let bytes = match &planned.action {
            PlannedAction::ApplyPatch { base_sha256, .. } => {
                let patch = spec
                    .patches
                    .iter()
                    .find(|item| item.base_sha256.eq_ignore_ascii_case(base_sha256))
                    .ok_or_else(|| format!("{} 的补丁在清单里找不到", spec.path))?;
                let patch_dir = staging.join(".patches");
                fs::create_dir_all(&patch_dir).map_err(|e| format!("建补丁目录失败：{e}"))?;
                let patch_path = patch_dir.join(format!("{}.qio-delta", patch.sha256));
                let patch_bytes =
                    download_first(&[patch.url.clone()], &patch_path, patch.size, &patch.sha256, on_progress)?;

                // 旧文件必须在安装目录里；补丁应用后再按清单校验新文件
                let base = safe_join(install_dir, &spec.path)?;
                let part = target.with_file_name(format!("{file_name}.part"));
                crate::update_patch::apply_patch(&base, &patch_path, &part)?;
                let actual = sha256_of_file(&part)?;
                if !actual.eq_ignore_ascii_case(&spec.sha256) {
                    let _ = fs::remove_file(&part);
                    return Err(format!("{} 补丁还原后哈希不符", spec.path));
                }
                fs::rename(&part, &target).map_err(|e| format!("就位 {} 失败：{e}", spec.path))?;
                let _ = fs::remove_file(&patch_path);
                patch_bytes
            }
            _ => {
                let part = target.with_file_name(format!("{file_name}.part"));
                let bytes = download_first(&spec.urls, &part, spec.size, &spec.sha256, on_progress)?;
                fs::rename(&part, &target).map_err(|e| format!("就位 {} 失败：{e}", spec.path))?;
                bytes
            }
        };
        done += bytes;
        on_progress(done, total);
        files.push(FetchedFile {
            path: spec.path.clone(),
            bytes,
        });
    }
    Ok(FetchOutcome {
        files,
        downloaded_bytes: done,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::update_manifest::parse_manifest;
    use sha2::{Digest, Sha256};
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::path::PathBuf;

    fn sha(data: &[u8]) -> String {
        format!("{:x}", Sha256::digest(data))
    }

    /// 起一个只服务一次的 HTTP 服务器，返回 URL 与线程句柄。
    fn serve_once(body: Vec<u8>, status: u16) -> (String, std::thread::JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let addr = listener.local_addr().expect("addr");
        let handle = std::thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut buf = [0u8; 2048];
                let _ = stream.read(&mut buf);
                let head = format!(
                    "HTTP/1.1 {status} X\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                );
                let _ = stream.write_all(head.as_bytes());
                let _ = stream.write_all(&body);
                let _ = stream.flush();
            }
        });
        (format!("http://{addr}/file.bin"), handle)
    }

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("qio-fetch-{tag}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn manifest_for(path: &str, body: &[u8], url: &str, wrong_hash: bool) -> UpdateManifest {
        let digest = if wrong_hash { "0".repeat(64) } else { sha(body) };
        let json = format!(
            "{{\"schema\":2,\"version\":\"0.3.7\",\"min_from\":\"0.3.6\",\"notes_url\":\"\",\"signature\":\"s\",\"files\":[{{\"path\":\"{path}\",\"size\":{},\"sha256\":\"{digest}\",\"urls\":[\"{url}\"]}}]}}",
            body.len()
        );
        parse_manifest(&json).expect("manifest")
    }

    #[test]
    fn downloads_and_verifies_one_file() {
        let dir = temp_dir("ok");
        let body = b"HELLO-UPDATE".to_vec();
        let (url, handle) = serve_once(body.clone(), 200);
        let manifest = manifest_for("bin/qio.exe", &body, &url, false);
        let plan = crate::update_manifest::plan_update(&dir, &manifest).unwrap();
        let staging = dir.join("staging");
        let mut progress = Vec::new();
        let outcome = fetch_into_staging(&manifest, &plan, &dir, &staging, &mut |done, total| {
            progress.push((done, total))
        })
        .expect("应当下载成功");
        handle.join().ok();

        assert_eq!(outcome.files.len(), 1);
        assert_eq!(outcome.downloaded_bytes, body.len() as u64);
        assert_eq!(fs::read(staging.join("bin/qio.exe")).unwrap(), body);
        assert!(!staging.join("bin/qio.exe.part").exists());
        assert_eq!(
            progress.last().copied(),
            Some((body.len() as u64, body.len() as u64))
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_hash_mismatch_and_removes_partial() {
        let dir = temp_dir("bad");
        let body = b"TAMPERED".to_vec();
        let (url, handle) = serve_once(body.clone(), 200);
        let manifest = manifest_for("qio.exe", &body, &url, true);
        let plan = crate::update_manifest::plan_update(&dir, &manifest).unwrap();
        let staging = dir.join("staging");
        let err = fetch_into_staging(&manifest, &plan, &dir, &staging, &mut |_, _| {}).unwrap_err();
        handle.join().ok();

        assert!(err.contains("哈希不符"), "实际：{err}");
        assert!(
            !staging.join("qio.exe.part").exists(),
            "校验失败必须删掉断点"
        );
        assert!(!staging.join("qio.exe").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    /// 手工构造一个补丁（COPY 旧文件 [4,8) + 字面量 "XY"），走真实下载 + 应用 + 校验链路。
    #[test]
    fn applies_patch_when_base_matches() {
        use flate2::write::DeflateEncoder;
        use flate2::Compression;
        use std::io::Write as _;

        let dir = temp_dir("patch");
        let install = dir.join("install");
        fs::create_dir_all(&install).unwrap();
        let base_bytes = b"AAAABBBB".to_vec();
        fs::write(install.join("qio.exe"), &base_bytes).unwrap();

        let target_bytes = b"BBBBXY".to_vec();
        let mut ops = Vec::new();
        ops.push(1u8); // OP_COPY
        ops.extend_from_slice(&4u64.to_le_bytes());
        ops.extend_from_slice(&4u64.to_le_bytes());
        ops.push(2u8); // OP_LIT
        ops.extend_from_slice(&2u32.to_le_bytes());
        ops.push(0u8); // END
        let mut encoder = DeflateEncoder::new(Vec::new(), Compression::default());
        encoder.write_all(b"XY").unwrap();
        let packed = encoder.finish().unwrap();
        let mut patch = Vec::new();
        patch.extend_from_slice(b"QIODELTA1");
        patch.extend_from_slice(&(ops.len() as u32).to_le_bytes());
        patch.extend_from_slice(&ops);
        patch.extend_from_slice(&packed);

        let (patch_url, handle) = serve_once(patch.clone(), 200);
        let json = format!(
            "{{\"schema\":2,\"version\":\"0.3.7\",\"min_from\":\"0.3.6\",\"notes_url\":\"\",\"files\":[{{\"path\":\"qio.exe\",\"size\":{},\"sha256\":\"{}\",\"urls\":[\"http://127.0.0.1:1/unused\"],\"patches\":[{{\"base_sha256\":\"{}\",\"url\":\"{}\",\"size\":{},\"sha256\":\"{}\"}}]}}]}}",
            target_bytes.len(),
            sha(&target_bytes),
            sha(&base_bytes),
            patch_url,
            patch.len(),
            sha(&patch)
        );
        let manifest = parse_manifest(&json).expect("manifest");
        let plan = crate::update_manifest::plan_update(&install, &manifest).unwrap();
        assert!(matches!(
            plan.files[0].action,
            PlannedAction::ApplyPatch { .. }
        ));

        let staging = dir.join("staging");
        let outcome = fetch_into_staging(&manifest, &plan, &install, &staging, &mut |_, _| {})
            .expect("补丁路径应当成功");
        handle.join().ok();

        assert_eq!(fs::read(staging.join("qio.exe")).unwrap(), target_bytes);
        assert_eq!(outcome.downloaded_bytes, patch.len() as u64);
        assert!(!staging.join(".patches").join(format!("{}.qio-delta", sha(&patch))).exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn reports_http_error() {
        let dir = temp_dir("404");
        let (url, handle) = serve_once(Vec::new(), 404);
        let manifest = manifest_for("qio.exe", b"X", &url, false);
        let plan = crate::update_manifest::plan_update(&dir, &manifest).unwrap();
        let staging = dir.join("staging");
        let err = fetch_into_staging(&manifest, &plan, &dir, &staging, &mut |_, _| {}).unwrap_err();
        handle.join().ok();
        assert!(err.contains("HTTP 404"), "实际：{err}");
        let _ = fs::remove_dir_all(&dir);
    }
}
