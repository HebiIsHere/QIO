//! 模型包（内容寻址 zip）的清单解析与本地就绪判定。
//!
//! 背景（2026-11-30 设计）：安装包不再内置模型，模型改为独立产物
//! `models/<name>/<sha256>.zip` + `models.json`。清单随安装包一起打包
//! （`bundle.resources` 里的 `models.json`），壳在启动时据此判断
//! 用户数据目录里那一份是不是当前版本、需不需要下载。
//!
//! 这个模块只做**可判定的部分**：清单解析与校验、路径安全、本地就绪判定。
//! 下载 / 解包 / 发布在下一步接进来。
//!
//! 三条硬约束：
//! 1. 清单里的路径一律按「相对路径」处理，出现绝对路径、盘符或 `..` 直接判非法；
//! 2. `.ready` 里存的是**内容指纹**（包 sha256 + 名字 + 档位），不是时间戳 —— 换包必须重新就位；
//! 3. 任何一步失败都只影响「语义检索是否可用」，绝不阻塞启动（调用方负责降级）。

use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

/// 清单里的一个文件。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PackFile {
    pub path: String,
    pub size: u64,
    pub sha256: String,
}

/// `models.json`（构建期由 scripts/models/build_model_pack.py 产出）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PackManifest {
    pub schema: u32,
    pub name: String,
    pub variant: String,
    pub version: String,
    /// 整包 zip 的 sha256（也是包名）。
    pub sha256: String,
    pub size: u64,
    pub urls: Vec<String>,
    pub files: Vec<PackFile>,
}

fn is_sha256_hex(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

/// 把清单里的相对路径安全地拼到根目录下。
///
/// 拒绝：空路径、绝对路径（`/x`、`C:\x`）、任何 `..` 或 `.` 段。
pub fn safe_join(root: &Path, relative: &str) -> Result<PathBuf, String> {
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
            Component::Normal(part) => joined.push(part),
            _ => return Err(format!("不允许的路径成分（. / .. / 盘符）：{relative}")),
        }
    }
    Ok(joined)
}

impl PackManifest {
    /// 内容指纹：换包/换档位就必须重新就位，避免「半新半旧」被当成就绪。
    pub fn fingerprint(&self) -> String {
        format!(
            "{}:{}:{}:{}",
            self.name,
            self.variant,
            self.sha256,
            self.files.len()
        )
    }

    /// 校验清单里的文件路径与哈希格式（解析阶段就挡住明显有问题的包）。
    fn validate(&self) -> Result<(), String> {
        if self.schema != 1 {
            return Err(format!("不支持的清单版本：{}", self.schema));
        }
        if self.name.trim().is_empty() {
            return Err("清单缺 name".to_string());
        }
        if !is_sha256_hex(&self.sha256) {
            return Err(format!("整包 sha256 不合法：{}", self.sha256));
        }
        if self.files.is_empty() {
            return Err("清单 files 为空".to_string());
        }
        if self.urls.is_empty() {
            return Err("清单 urls 为空：没有下载地址".to_string());
        }
        for file in &self.files {
            safe_join(Path::new("."), &file.path)?;
            if !is_sha256_hex(&file.sha256) {
                return Err(format!("{} 的 sha256 不合法", file.path));
            }
        }
        Ok(())
    }
}

/// 解析并校验 `models.json`。
pub fn parse_manifest(json: &str) -> Result<PackManifest, String> {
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
                    Some(PackFile {
                        path,
                        size: item.get("size").and_then(|v| v.as_u64()).unwrap_or(0),
                        sha256: item
                            .get("sha256")
                            .and_then(|v| v.as_str())
                            .unwrap_or_default()
                            .to_string(),
                    })
                })
                .collect::<Vec<_>>()
        })
        .unwrap_or_default();
    let manifest = PackManifest {
        schema: value.get("schema").and_then(|v| v.as_u64()).unwrap_or(0) as u32,
        name: value
            .get("name")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string(),
        variant: value
            .get("variant")
            .and_then(|v| v.as_str())
            .unwrap_or("fp32")
            .to_string(),
        version: value
            .get("version")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string(),
        sha256: value
            .get("sha256")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .to_string(),
        size: value.get("size").and_then(|v| v.as_u64()).unwrap_or(0),
        urls: value
            .get("urls")
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .filter_map(|v| v.as_str().map(|s| s.to_string()))
                    .collect()
            })
            .unwrap_or_default(),
        files,
    };
    manifest.validate()?;
    Ok(manifest)
}

/// 模型在数据目录里的落点。
pub fn model_dir(data_dir: &Path, name: &str) -> PathBuf {
    data_dir.join("models").join(name)
}

pub fn ready_file(data_dir: &Path, name: &str) -> PathBuf {
    model_dir(data_dir, name).join(".ready")
}

/// 本地是否已经是清单要求的那一份（`.ready` 指纹一致）。
pub fn is_ready(data_dir: &Path, manifest: &PackManifest) -> bool {
    let ready = ready_file(data_dir, &manifest.name);
    match std::fs::read_to_string(&ready) {
        Ok(text) => text.trim() == manifest.fingerprint(),
        Err(_) => false,
    }
}

/// 给界面看的就绪情况（不含下载）。
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct ModelPackStatus {
    pub ready: bool,
    /// `ok` / `no-manifest` / `invalid-manifest` / `not-ready` /
    /// `downloading`（此刻有装包任务在跑）/ `paused`（有断点、没在跑）/
    /// `failed`（上次失败，带 `error`）
    pub state: String,
    pub name: String,
    pub variant: String,
    pub version: String,
    pub detail: String,
    /// 断点文件已有字节（0 = 没有断点）
    pub downloaded: u64,
    /// 清单里的整包体积（界面据此算百分比）
    pub total: u64,
    /// 最近一次失败原因（空 = 没有失败过；就绪时恒为空）
    pub error: String,
}

/// 安装任务的单飞闸：同一时刻只允许一个装包任务。
///
/// 不加闸时，启动线程与用户在设置页点「下载模型包」会同时写同一个
/// `.partial/<sha256>.zip`，两个写入者交错，最终必然整包校验失败。
static INSTALLING: AtomicBool = AtomicBool::new(false);

/// 装包任务是否正在跑（状态接口据此显示 `downloading`）。
pub fn install_in_progress() -> bool {
    INSTALLING.load(Ordering::SeqCst)
}

struct InstallGuard;

fn acquire_install_guard() -> Option<InstallGuard> {
    if INSTALLING.swap(true, Ordering::SeqCst) {
        None
    } else {
        Some(InstallGuard)
    }
}

impl Drop for InstallGuard {
    fn drop(&mut self) {
        INSTALLING.store(false, Ordering::SeqCst);
    }
}

/// 断点文件路径（与 `download_pack` 写的位置必须一致）。
fn partial_zip_path(data_dir: &Path, manifest: &PackManifest) -> PathBuf {
    data_dir
        .join("models")
        .join(".partial")
        .join(format!("{}.zip", manifest.sha256))
}

/// 最近一次安装失败的原因（落盘，跨重启可见）。
fn last_error_path(data_dir: &Path) -> PathBuf {
    data_dir.join("models").join(".last-error.txt")
}

fn read_last_error(data_dir: &Path) -> String {
    std::fs::read_to_string(last_error_path(data_dir))
        .map(|text| text.trim().to_string())
        .unwrap_or_default()
}

fn record_last_error(data_dir: &Path, message: &str) {
    let path = last_error_path(data_dir);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = std::fs::write(&path, message);
}

fn clear_last_error(data_dir: &Path) {
    let _ = std::fs::remove_file(last_error_path(data_dir));
}

/// 读清单 + 判断本地就绪；清单缺失或损坏都只返回状态，不返回错误（调用方据此降级）。
///
/// 这一层只看磁盘事实（就绪指纹、断点文件、上次错误），不触发下载。
pub fn status_from_json(data_dir: &Path, manifest_json: Option<&str>) -> ModelPackStatus {
    status_with_live(data_dir, manifest_json, false)
}

/// 与 `status_from_json` 相同，但额外带上「此刻是否有装包任务在跑」。
///
/// 分成两个入口而不是读全局原子量，是为了让纯逻辑可以单独测：
/// `status_with_live` 只在参数里接收运行期事实。
pub fn status_with_live(
    data_dir: &Path,
    manifest_json: Option<&str>,
    installing: bool,
) -> ModelPackStatus {
    let Some(json) = manifest_json else {
        return ModelPackStatus {
            ready: false,
            state: "no-manifest".to_string(),
            name: String::new(),
            variant: String::new(),
            version: String::new(),
            detail: "安装包里没有 models.json：本次构建未附带模型包清单".to_string(),
            downloaded: 0,
            total: 0,
            error: String::new(),
        };
    };
    match parse_manifest(json) {
        Ok(manifest) => {
            let ready = is_ready(data_dir, &manifest);
            if ready {
                // 就绪时旧错误已经过期：留着会让界面一直显示「上次失败」。
                return ModelPackStatus {
                    ready: true,
                    state: "ok".to_string(),
                    name: manifest.name.clone(),
                    variant: manifest.variant.clone(),
                    version: manifest.version.clone(),
                    detail: format!("{} {} 已就位", manifest.name, manifest.variant),
                    downloaded: 0,
                    total: manifest.size,
                    error: String::new(),
                };
            }
            let downloaded = std::fs::metadata(partial_zip_path(data_dir, &manifest))
                .map(|meta| meta.len())
                .unwrap_or(0);
            let error = read_last_error(data_dir);
            let (state, detail) = if installing {
                (
                    "downloading",
                    format!(
                        "正在下载 {} {}（已有 {} / {} 字节）",
                        manifest.name, manifest.variant, downloaded, manifest.size
                    ),
                )
            } else if !error.is_empty() {
                ("failed", format!("上次安装失败：{error}"))
            } else if downloaded > 0 {
                (
                    "paused",
                    format!("下载中断：已有 {downloaded} 字节断点，可以继续"),
                )
            } else {
                (
                    "not-ready",
                    format!(
                        "{} {} 未就位（需下载 {} 字节，{} 个下载地址）",
                        manifest.name,
                        manifest.variant,
                        manifest.size,
                        manifest.urls.len()
                    ),
                )
            };
            ModelPackStatus {
                ready: false,
                state: state.to_string(),
                name: manifest.name.clone(),
                variant: manifest.variant.clone(),
                version: manifest.version.clone(),
                detail,
                downloaded,
                total: manifest.size,
                error,
            }
        }
        Err(err) => ModelPackStatus {
            ready: false,
            state: "invalid-manifest".to_string(),
            name: String::new(),
            variant: String::new(),
            version: String::new(),
            detail: format!("models.json 不合法：{err}"),
            downloaded: 0,
            total: 0,
            error: String::new(),
        },
    }
}

// ---------------------------------------------------------------------------
// 下载 / 解包 / 发布（M2-2）
// ---------------------------------------------------------------------------

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::sync::atomic::AtomicU64;
use std::time::Duration;

use sha2::{Digest, Sha256};

/// 一次安装的结果（给界面与日志用）。
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct ModelPackOutcome {
    pub installed: bool,
    /// `already-ready` / `migrated` / `downloaded`
    pub reason: String,
    /// 实际从网络读到的字节（0 = 没下载）
    pub bytes_used: u64,
    /// 成功的来源（URL 或 `install-dir`）
    pub source: String,
}

fn next_seq() -> u64 {
    static SEQ: AtomicU64 = AtomicU64::new(0);
    SEQ.fetch_add(1, Ordering::SeqCst)
}

fn outcome(installed: bool, reason: &str, bytes_used: u64, source: &str) -> ModelPackOutcome {
    ModelPackOutcome {
        installed,
        reason: reason.to_string(),
        bytes_used,
        source: source.to_string(),
    }
}

/// 文件的 sha256（十六进制小写）。
pub fn sha256_of_file(path: &Path) -> Result<String, String> {
    let mut file =
        File::open(path).map_err(|e| format!("打开 {} 失败：{e}", path.display()))?;
    let mut hasher = Sha256::new();
    std::io::copy(&mut file, &mut hasher)
        .map_err(|e| format!("读 {} 失败：{e}", path.display()))?;
    Ok(format!("{:x}", hasher.finalize()))
}

/// 目录里的文件是否与清单逐一对上（体积 + sha256）。
pub fn verify_dir(root: &Path, manifest: &PackManifest) -> Result<(), String> {
    for entry in &manifest.files {
        let target = safe_join(root, &entry.path)?;
        let meta = fs::metadata(&target)
            .map_err(|_| format!("{} 不存在", entry.path))?;
        if meta.len() != entry.size {
            return Err(format!(
                "{} 体积不符：期望 {} / 实际 {}",
                entry.path,
                entry.size,
                meta.len()
            ));
        }
        let actual = sha256_of_file(&target)?;
        if !actual.eq_ignore_ascii_case(&entry.sha256) {
            return Err(format!("{} 内容与清单哈希不符", entry.path));
        }
    }
    Ok(())
}

fn verify_zip(path: &Path, manifest: &PackManifest) -> Result<(), String> {
    let meta = fs::metadata(path).map_err(|e| format!("读不到模型包：{e}"))?;
    if meta.len() != manifest.size {
        return Err(format!(
            "模型包体积不符：期望 {} / 实际 {}",
            manifest.size,
            meta.len()
        ));
    }
    let actual = sha256_of_file(path)?;
    if !actual.eq_ignore_ascii_case(&manifest.sha256) {
        return Err(format!(
            "模型包 sha256 不符：期望 {}… / 实际 {}…",
            &manifest.sha256[..12],
            &actual[..12]
        ));
    }
    Ok(())
}

/// 建 HTTP 客户端：TLS 用依赖树里已有的 rustls(ring) + 系统证书校验。
///
/// 为什么不用 reqwest 自带的 rustls feature：它会拉进 aws-lc-rs（C 实现 + cmake，
/// 16 个新 crate），而这两块本来就在依赖树里 —— 不该为一次下载扩依赖面。
pub(crate) fn build_http_client() -> Result<reqwest::blocking::Client, String> {
    use rustls_platform_verifier::BuilderVerifierExt;
    let provider = std::sync::Arc::new(rustls::crypto::ring::default_provider());
    let tls = rustls::ClientConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .map_err(|e| format!("TLS 协议版本初始化失败：{e}"))?
        .with_platform_verifier()
        .map_err(|e| format!("系统证书校验器初始化失败：{e}"))?
        .with_no_client_auth();
    reqwest::blocking::Client::builder()
        .tls_backend_preconfigured(tls)
        .connect_timeout(Duration::from_secs(20))
        .timeout(Duration::from_secs(900))
        .build()
        .map_err(|e| format!("建 HTTP 客户端失败：{e}"))
}

/// 取一个小文件（清单）到内存；超过 `limit` 字节直接报错（防止被塞大文件）。
pub(crate) fn http_get_bytes(url: &str, limit: u64) -> Result<Vec<u8>, String> {
    let client = build_http_client()?;
    let mut response = client
        .get(url)
        .send()
        .map_err(|e| format!("请求失败：{e}"))?;
    if !response.status().is_success() {
        return Err(format!("HTTP {}", response.status()));
    }
    let mut buffer = Vec::new();
    let mut chunk = vec![0u8; 64 * 1024];
    loop {
        let read = response
            .read(&mut chunk)
            .map_err(|e| format!("读响应失败：{e}"))?;
        if read == 0 {
            break;
        }
        buffer.extend_from_slice(&chunk[..read]);
        if buffer.len() as u64 > limit {
            return Err(format!("响应超过 {limit} 字节上限：{url}"));
        }
    }
    Ok(buffer)
}

/// 把 http(s) 响应体拉进 `partial`（支持 Range 续传），并核对最终字节数。
///
/// 只负责「拿到 expected_size 个字节」；内容校验由调用方按自己的方式做
/// （模型包校验整包 zip 的 sha256，增量更新逐文件校验 sha256）。
pub(crate) fn http_get_to_file(
    url: &str,
    partial: &Path,
    expected_size: u64,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<(), String> {
    let mut offset = fs::metadata(partial).map(|m| m.len()).unwrap_or(0);
    if offset > expected_size {
        let _ = fs::remove_file(partial);
        offset = 0;
    }
    if offset == expected_size {
        on_progress(offset, expected_size);
        return Ok(());
    }

    let client = build_http_client()?;
    let mut request = client.get(url);
    if offset > 0 {
        request = request.header("Range", format!("bytes={offset}-"));
    }
    let mut response = request.send().map_err(|e| format!("请求失败：{e}"))?;
    if !response.status().is_success() {
        return Err(format!("HTTP {}", response.status()));
    }
    // 服务器不认 Range（回 200）时从头写，不能接在旧字节后面。
    let resumed = offset > 0 && response.status() == reqwest::StatusCode::PARTIAL_CONTENT;
    if !resumed {
        offset = 0;
    }
    let mut file = if resumed {
        OpenOptions::new()
            .append(true)
            .open(partial)
            .map_err(|e| format!("打开断点文件失败：{e}"))?
    } else {
        File::create(partial).map_err(|e| format!("创建下载文件失败：{e}"))?
    };

    let mut buffer = vec![0u8; 256 * 1024];
    let mut written = offset;
    let mut next_log = 32 * 1024 * 1024;
    on_progress(written, expected_size);
    loop {
        let read = response
            .read(&mut buffer)
            .map_err(|e| format!("读响应失败：{e}"))?;
        if read == 0 {
            break;
        }
        file.write_all(&buffer[..read])
            .map_err(|e| format!("写下载文件失败：{e}"))?;
        written += read as u64;
        if written >= next_log {
            log::info!("[qio] 下载中：{written}/{expected_size} 字节");
            next_log += 32 * 1024 * 1024;
        }
        on_progress(written, expected_size);
    }
    file.sync_all().map_err(|e| format!("落盘失败：{e}"))?;
    drop(file);

    if written != expected_size {
        return Err(format!(
            "下载不完整：期望 {expected_size} / 实际 {written}（保留断点供续传）"
        ));
    }
    Ok(())
}

/// 从单个 URL 拉模型包：拿到字节后按整包 sha256 校验。
fn fetch_into(
    url: &str,
    partial: &Path,
    manifest: &PackManifest,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<(), String> {
    http_get_to_file(url, partial, manifest.size, on_progress)?;
    verify_zip(partial, manifest)
}

/// 依次尝试清单里的下载地址；失败的保留断点，下一个地址从断点续。
fn download_pack(
    manifest: &PackManifest,
    models_root: &Path,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<(std::path::PathBuf, String), String> {
    let partial_dir = models_root.join(".partial");
    fs::create_dir_all(&partial_dir).map_err(|e| format!("建断点目录失败：{e}"))?;
    let partial = partial_dir.join(format!("{}.zip", manifest.sha256));
    let mut last = String::from("清单里没有下载地址");
    for url in &manifest.urls {
        match fetch_into(url, &partial, manifest, on_progress) {
            Ok(()) => {
                log::info!("[qio] 模型包下载完成：{url}");
                return Ok((partial.clone(), url.clone()));
            }
            Err(err) => {
                log::warn!("[qio] 模型包下载失败（{url}）：{err}");
                last = format!("{url} => {err}");
            }
        }
    }
    Err(format!("全部下载地址都失败：{last}"))
}

/// 解包：只写清单列出的文件，逐个边写边校验（体积 + sha256），路径一律过 safe_join。
pub fn extract_pack(zip_path: &Path, staging: &Path, manifest: &PackManifest) -> Result<(), String> {
    let file = File::open(zip_path).map_err(|e| format!("打开模型包失败：{e}"))?;
    let mut archive =
        zip::ZipArchive::new(file).map_err(|e| format!("不是合法 zip：{e}"))?;
    for entry in &manifest.files {
        let target = safe_join(staging, &entry.path)?;
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("建目录失败：{e}"))?;
        }
        let mut source = archive
            .by_name(&entry.path)
            .map_err(|e| format!("包内缺少 {}：{e}", entry.path))?;
        let mut out = File::create(&target).map_err(|e| format!("写 {} 失败：{e}", target.display()))?;
        let mut hasher = Sha256::new();
        let mut buffer = vec![0u8; 256 * 1024];
        let mut total: u64 = 0;
        loop {
            let read = source.read(&mut buffer).map_err(|e| format!("解 {} 失败：{e}", entry.path))?;
            if read == 0 {
                break;
            }
            out.write_all(&buffer[..read]).map_err(|e| format!("写 {} 失败：{e}", target.display()))?;
            hasher.update(&buffer[..read]);
            total += read as u64;
        }
        drop(source);
        if total != entry.size {
            return Err(format!("{} 解包体积不符：期望 {} / 实际 {total}", entry.path, entry.size));
        }
        let actual = format!("{:x}", hasher.finalize());
        if !actual.eq_ignore_ascii_case(&entry.sha256) {
            return Err(format!("{} 解包后哈希不符", entry.path));
        }
    }
    Ok(())
}

/// 原子发布：先把旧目录挪开，再把 staging 改名过去。
fn publish(staging: &Path, target: &Path) -> Result<(), String> {
    let name = target
        .file_name()
        .map(|v| v.to_string_lossy().to_string())
        .unwrap_or_else(|| "model".to_string());
    let backup = target.with_file_name(format!("{name}.old-{}", std::process::id()));
    if target.exists() {
        let _ = fs::remove_dir_all(&backup);
        fs::rename(target, &backup).map_err(|e| format!("挪开旧模型目录失败：{e}"))?;
    }
    fs::rename(staging, target).map_err(|e| format!("发布模型目录失败：{e}"))?;
    let _ = fs::remove_dir_all(&backup);
    Ok(())
}

/// 从安装目录迁移（0.3.x 升级上来的机器：老安装包把模型解在了安装目录里）。
fn try_migrate(data_dir: &Path, install_dir: &Path, manifest: &PackManifest) -> Result<bool, String> {
    let source = install_dir.join("models").join(&manifest.name);
    if !source.is_dir() {
        return Ok(false);
    }
    if let Err(err) = verify_dir(&source, manifest) {
        log::info!("[qio] 安装目录里的模型与当前清单不一致，改为下载：{err}");
        return Ok(false);
    }
    let models_root = data_dir.join("models");
    fs::create_dir_all(&models_root).map_err(|e| format!("建目录失败：{e}"))?;
    let staging = models_root.join(format!(".staging-{}-{}", std::process::id(), next_seq()));
    let _ = fs::remove_dir_all(&staging);
    for entry in &manifest.files {
        let from = safe_join(&source, &entry.path)?;
        let to = safe_join(&staging, &entry.path)?;
        if let Some(parent) = to.parent() {
            fs::create_dir_all(parent).map_err(|e| format!("建目录失败：{e}"))?;
        }
        fs::copy(&from, &to).map_err(|e| format!("复制 {} 失败：{e}", entry.path))?;
    }
    publish(&staging, &model_dir(data_dir, &manifest.name))?;
    fs::write(ready_file(data_dir, &manifest.name), manifest.fingerprint())
        .map_err(|e| format!("写 .ready 失败：{e}"))?;
    log::info!("[qio] 已从安装目录迁移模型（不重新下载）");
    Ok(true)
}

/// 确保模型包就位；已就绪或迁移成功时不联网。
/// 不带进度的入口（启动期用：只写日志）。
pub fn ensure_model_pack(
    data_dir: &Path,
    install_dir: Option<&Path>,
    manifest: &PackManifest,
) -> Result<ModelPackOutcome, String> {
    if is_ready(data_dir, manifest) {
        return Ok(outcome(false, "already-ready", 0, ""));
    }
    ensure_model_pack_with_progress(data_dir, install_dir, manifest, &mut |_, _| {})
}

/// 带进度回调的版本：`on_progress(已下载, 总大小)` 在下载过程中被调用（含续传起点）。
///
/// 三个前置判定都**不产生副作用**：已就绪 / 已有任务在跑 / 才开始真正安装。
/// 装包结果（成功或失败）都会落盘成界面的状态（就绪清错误、失败写原因）。
pub fn ensure_model_pack_with_progress(
    data_dir: &Path,
    install_dir: Option<&Path>,
    manifest: &PackManifest,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<ModelPackOutcome, String> {
    if is_ready(data_dir, manifest) {
        // 就绪即视为「上次失败已经不再成立」：不抹掉这条记录，换清单/换档位后
        // 界面会继续显示一条早就过期的失败原因。
        clear_last_error(data_dir);
        return Ok(outcome(false, "already-ready", 0, ""));
    }
    let Some(_guard) = acquire_install_guard() else {
        // 并发的第二个任务绝不能也去写断点文件：让调用方按「已有任务在跑」处理。
        log::warn!("[qio] 已有模型包装任务在跑，本次跳过");
        return Ok(outcome(false, "already-running", 0, ""));
    };
    match ensure_model_pack_inner(data_dir, install_dir, manifest, on_progress) {
        Ok(result) => {
            clear_last_error(data_dir);
            Ok(result)
        }
        Err(err) => {
            record_last_error(data_dir, &err);
            Err(err)
        }
    }
}

/// 真正的装包动作（调用方已拿到单飞闸）。
fn ensure_model_pack_inner(
    data_dir: &Path,
    install_dir: Option<&Path>,
    manifest: &PackManifest,
    on_progress: &mut dyn FnMut(u64, u64),
) -> Result<ModelPackOutcome, String> {
    if let Some(dir) = install_dir {
        if try_migrate(data_dir, dir, manifest)? {
            return Ok(outcome(false, "migrated", 0, "install-dir"));
        }
    }
    let models_root = data_dir.join("models");
    fs::create_dir_all(&models_root).map_err(|e| format!("建模型目录失败：{e}"))?;
    let (zip_path, source) = download_pack(manifest, &models_root, on_progress)?;
    let bytes = fs::metadata(&zip_path).map(|m| m.len()).unwrap_or(0);

    let staging = models_root.join(format!(".staging-{}-{}", std::process::id(), next_seq()));
    let _ = fs::remove_dir_all(&staging);
    fs::create_dir_all(&staging).map_err(|e| format!("建暂存目录失败：{e}"))?;
    if let Err(err) = extract_pack(&zip_path, &staging, manifest) {
        let _ = fs::remove_dir_all(&staging);
        return Err(err);
    }
    publish(&staging, &model_dir(data_dir, &manifest.name))?;
    fs::write(ready_file(data_dir, &manifest.name), manifest.fingerprint())
        .map_err(|e| format!("写 .ready 失败：{e}"))?;
    let _ = fs::remove_file(&zip_path);
    let _ = fs::remove_dir(&models_root.join(".partial"));
    log::info!("[qio] 模型包已就位（{bytes} 字节，来源 {source}）");
    Ok(outcome(true, "downloaded", bytes, &source))
}

#[cfg(test)]
mod install_tests {
    use super::*;
    use zip::write::SimpleFileOptions;

    fn manifest_for(files: &[(&str, &[u8])]) -> PackManifest {
        let entries = files
            .iter()
            .map(|(path, data)| PackFile {
                path: (*path).to_string(),
                size: data.len() as u64,
                sha256: format!("{:x}", Sha256::digest(data)),
            })
            .collect::<Vec<_>>();
        PackManifest {
            schema: 1,
            name: "fake-model".to_string(),
            variant: "fp32".to_string(),
            version: "test".to_string(),
            sha256: "a".repeat(64),
            size: 1,
            urls: vec!["https://example.invalid/x.zip".to_string()],
            files: entries,
        }
    }

    fn write_zip(path: &Path, entries: &[(&str, &[u8])], method: zip::CompressionMethod) {
        let file = File::create(path).unwrap();
        let mut writer = zip::ZipWriter::new(file);
        let options = SimpleFileOptions::default().compression_method(method);
        for (name, data) in entries {
            writer.start_file(*name, options).unwrap();
            writer.write_all(data).unwrap();
        }
        writer.finish().unwrap();
    }

    #[test]
    fn extracts_deflated_entries_and_verifies() {
        let dir = std::env::temp_dir().join(format!("qio-extract-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let zip_path = dir.join("pack.zip");
        write_zip(&zip_path, &[("model.onnx", b"MODEL-BYTES")], zip::CompressionMethod::Deflated);

        let manifest = manifest_for(&[("model.onnx", b"MODEL-BYTES")]);
        let staging = dir.join("staging");
        fs::create_dir_all(&staging).unwrap();
        extract_pack(&zip_path, &staging, &manifest).expect("应当解包成功");
        assert_eq!(fs::read(staging.join("model.onnx")).unwrap(), b"MODEL-BYTES");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_tampered_content() {
        let dir = std::env::temp_dir().join(format!("qio-extract-bad-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let zip_path = dir.join("pack.zip");
        write_zip(&zip_path, &[("model.onnx", b"TAMPERED")], zip::CompressionMethod::Stored);

        let manifest = manifest_for(&[("model.onnx", b"ORIGINAL")]);
        let staging = dir.join("staging");
        fs::create_dir_all(&staging).unwrap();
        let err = extract_pack(&zip_path, &staging, &manifest).unwrap_err();
        assert!(err.contains("体积不符") || err.contains("哈希不符"), "实际：{err}");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn ignores_unlisted_entries() {
        let dir = std::env::temp_dir().join(format!("qio-extract-extra-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let zip_path = dir.join("pack.zip");
        write_zip(
            &zip_path,
            &[("model.onnx", b"OK"), ("../evil.txt", b"BAD")],
            zip::CompressionMethod::Stored,
        );

        let manifest = manifest_for(&[("model.onnx", b"OK")]);
        let staging = dir.join("staging");
        fs::create_dir_all(&staging).unwrap();
        extract_pack(&zip_path, &staging, &manifest).expect("未列出的条目应当被忽略");
        assert!(staging.join("model.onnx").exists());
        assert!(!dir.join("evil.txt").exists());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn publish_replaces_previous_directory() {
        let dir = std::env::temp_dir().join(format!("qio-publish-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let old = dir.join("model");
        fs::create_dir_all(&old).unwrap();
        fs::write(old.join("stale.txt"), b"OLD").unwrap();

        let staging = dir.join("staging");
        fs::create_dir_all(&staging).unwrap();
        fs::write(staging.join("model.onnx"), b"NEW").unwrap();

        publish(&staging, &old).expect("发布应当成功");
        assert!(!old.join("stale.txt").exists(), "旧文件必须被清掉");
        assert_eq!(fs::read(old.join("model.onnx")).unwrap(), b"NEW");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn verify_dir_reports_mismatch() {
        let dir = std::env::temp_dir().join(format!("qio-verify-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let manifest = manifest_for(&[("model.onnx", b"RIGHT")]);
        // 体积不符
        fs::write(dir.join("model.onnx"), b"MUCH-LONGER-CONTENT").unwrap();
        let err = verify_dir(&dir, &manifest).unwrap_err();
        assert!(err.contains("体积不符"), "实际：{err}");
        // 同体积、内容不同 → 必须由哈希挡住
        fs::write(dir.join("model.onnx"), b"WRONG").unwrap();
        let err = verify_dir(&dir, &manifest).unwrap_err();
        assert!(err.contains("哈希不符"), "实际：{err}");
        let _ = fs::remove_dir_all(&dir);
    }

    /// 真实下载联调：只有设置了 QIO_TEST_PACK_MANIFEST 才会跑（默认不联网）。
    #[test]
    #[ignore]
    fn real_download_from_oss() {
        let Ok(path) = std::env::var("QIO_TEST_PACK_MANIFEST") else {
            return;
        };
        let json = fs::read_to_string(&path).expect("读不到清单");
        let manifest = parse_manifest(&json).expect("清单解析失败");
        let base = std::env::temp_dir().join(format!("qio-real-pack-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        let outcome = ensure_model_pack(&base, None, &manifest).expect("下载/解包/发布失败");
        assert_eq!(outcome.reason, "downloaded");
        assert!(is_ready(&base, &manifest), "完成后应当是就绪状态");
        verify_dir(&model_dir(&base, &manifest.name), &manifest).expect("落盘内容应当与清单一致");
        let _ = fs::remove_dir_all(&base);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_json() -> String {
        let mut file_sha = String::from("ab");
        file_sha.push_str(&"c".repeat(62));
        let mut pack_sha = String::from("12");
        pack_sha.push_str(&"3".repeat(62));
        format!(
            "{{\"schema\":1,\"name\":\"bge-small-zh-v1.5\",\"variant\":\"fp32\",\"version\":\"abc123\",\"sha256\":\"{pack_sha}\",\"size\":55370028,\"urls\":[\"https://qio-dl.oss-cn-beijing.aliyuncs.com/models/x.zip\"],\"files\":[{{\"path\":\"model.onnx\",\"size\":94851877,\"sha256\":\"{file_sha}\"}}]}}"
        )
    }

    #[test]
    fn parses_valid_manifest() {
        let manifest = parse_manifest(&sample_json()).expect("应当解析成功");
        assert_eq!(manifest.name, "bge-small-zh-v1.5");
        assert_eq!(manifest.variant, "fp32");
        assert_eq!(manifest.files.len(), 1);
        assert_eq!(manifest.files[0].path, "model.onnx");
    }

    #[test]
    fn rejects_missing_sha256() {
        let json = sample_json().replace(&"3".repeat(62), "");
        assert!(parse_manifest(&json).is_err());
    }

    #[test]
    fn rejects_path_traversal() {
        let json = sample_json().replace("model.onnx", "../../evil.exe");
        let err = parse_manifest(&json).unwrap_err();
        assert!(err.contains("路径成分"), "错误信息应指出路径问题：{err}");
    }

    #[test]
    fn rejects_absolute_path() {
        let json = sample_json().replace("model.onnx", "C:/Windows/system32/x.dll");
        assert!(parse_manifest(&json).is_err());
    }

    #[test]
    fn rejects_empty_urls() {
        let mut json = sample_json();
        let start = json.find("\"urls\":[").unwrap();
        let end = json[start..].find(']').unwrap() + start + 1;
        json.replace_range(start..end, "\"urls\":[]");
        assert!(parse_manifest(&json).is_err());
    }

    #[test]
    fn safe_join_keeps_relative_under_root() {
        let root = Path::new("D:/QIO-data/models");
        let joined = safe_join(root, "bge/model.onnx").expect("合法相对路径");
        assert!(joined.ends_with("bge/model.onnx") || joined.ends_with("bge\\model.onnx"));
        assert!(safe_join(root, "").is_err());
        assert!(safe_join(root, "../x").is_err());
        assert!(safe_join(root, "/abs").is_err());
    }

    #[test]
    fn fingerprint_changes_with_pack() {
        let a = parse_manifest(&sample_json()).unwrap();
        let mut b = a.clone();
        b.sha256 = "9".repeat(64);
        assert_ne!(a.fingerprint(), b.fingerprint());
    }

    #[test]
    fn status_reports_missing_and_ready() {
        let dir = std::env::temp_dir().join(format!("qio-model-pack-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();

        let missing = status_from_json(&dir, None);
        assert_eq!(missing.state, "no-manifest");

        let json = sample_json();
        let not_ready = status_from_json(&dir, Some(&json));
        assert_eq!(not_ready.state, "not-ready");
        assert!(!not_ready.ready);

        let manifest = parse_manifest(&json).unwrap();
        let ready_path = ready_file(&dir, &manifest.name);
        std::fs::create_dir_all(ready_path.parent().unwrap()).unwrap();
        std::fs::write(&ready_path, manifest.fingerprint()).unwrap();

        let ready = status_from_json(&dir, Some(&json));
        assert!(ready.ready);
        assert_eq!(ready.state, "ok");

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 界面上要能看出「下到一半 / 正在下 / 上次失败」，否则「常驻进度 + 重试」
    /// 就只能靠猜测：status 必须带断点字节数与最近一次失败原因。
    #[test]
    fn status_reports_partial_progress_and_last_error() {
        let dir = std::env::temp_dir().join(format!("qio-model-pack-live-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();

        let json = sample_json();
        let manifest = parse_manifest(&json).unwrap();
        let partial = partial_zip_path(&dir, &manifest);
        std::fs::create_dir_all(partial.parent().unwrap()).unwrap();
        std::fs::write(&partial, vec![0u8; 4096]).unwrap();

        let paused = status_with_live(&dir, Some(&json), false);
        assert_eq!(paused.state, "paused");
        assert_eq!(paused.downloaded, 4096);
        assert_eq!(paused.total, manifest.size);
        assert!(!paused.ready);

        let downloading = status_with_live(&dir, Some(&json), true);
        assert_eq!(downloading.state, "downloading");

        std::fs::write(last_error_path(&dir), "全部下载地址都失败：HTTP 404").unwrap();
        let failed = status_with_live(&dir, Some(&json), false);
        assert_eq!(failed.state, "failed");
        assert!(failed.error.contains("HTTP 404"), "要带回原始错误：{}", failed.error);

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 同一时刻只允许一个装包任务：两个写入者交错写同一个 .partial 文件，
    /// 最后必然校验失败，用户看到的是「下载完成但校验失败」的死循环。
    #[test]
    fn install_is_single_flight() {
        let _first = acquire_install_guard().expect("第一个任务应当拿到闸");
        let dir = std::env::temp_dir().join(format!("qio-model-pack-single-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let manifest = parse_manifest(&sample_json()).unwrap();

        let outcome = ensure_model_pack(&dir, None, &manifest).expect("并发调用不应报错");

        assert_eq!(outcome.reason, "already-running");
        assert!(!outcome.installed);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 成功装包后必须抹掉上一次的失败记录，否则界面会一直显示「上次失败」。
    #[test]
    fn ready_status_clears_stale_error() {
        let dir = std::env::temp_dir().join(format!("qio-model-pack-clear-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();

        let json = sample_json();
        let manifest = parse_manifest(&json).unwrap();
        std::fs::create_dir_all(last_error_path(&dir).parent().unwrap()).unwrap();
        std::fs::write(last_error_path(&dir), "旧失败").unwrap();
        let ready_path = ready_file(&dir, &manifest.name);
        std::fs::create_dir_all(ready_path.parent().unwrap()).unwrap();
        std::fs::write(&ready_path, manifest.fingerprint()).unwrap();

        let status = status_with_live(&dir, Some(&json), false);
        assert_eq!(status.state, "ok");
        assert!(status.error.is_empty(), "就绪时不该再报旧错误：{}", status.error);

        let _ = std::fs::remove_dir_all(&dir);
    }
}
