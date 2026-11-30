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
    /// `ok` / `no-manifest` / `invalid-manifest` / `not-ready`
    pub state: String,
    pub name: String,
    pub variant: String,
    pub version: String,
    pub detail: String,
}

/// 读清单 + 判断本地就绪；清单缺失或损坏都只返回状态，不返回错误（调用方据此降级）。
pub fn status_from_json(data_dir: &Path, manifest_json: Option<&str>) -> ModelPackStatus {
    let Some(json) = manifest_json else {
        return ModelPackStatus {
            ready: false,
            state: "no-manifest".to_string(),
            name: String::new(),
            variant: String::new(),
            version: String::new(),
            detail: "安装包里没有 models.json：本次构建未附带模型包清单".to_string(),
        };
    };
    match parse_manifest(json) {
        Ok(manifest) => {
            let ready = is_ready(data_dir, &manifest);
            ModelPackStatus {
                ready,
                state: if ready { "ok" } else { "not-ready" }.to_string(),
                name: manifest.name.clone(),
                variant: manifest.variant.clone(),
                version: manifest.version.clone(),
                detail: if ready {
                    format!("{} {} 已就位", manifest.name, manifest.variant)
                } else {
                    format!(
                        "{} {} 未就位（需下载 {} 字节，{} 个下载地址）",
                        manifest.name,
                        manifest.variant,
                        manifest.size,
                        manifest.urls.len()
                    )
                },
            }
        }
        Err(err) => ModelPackStatus {
            ready: false,
            state: "invalid-manifest".to_string(),
            name: String::new(),
            variant: String::new(),
            version: String::new(),
            detail: format!("models.json 不合法：{err}"),
        },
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
}
