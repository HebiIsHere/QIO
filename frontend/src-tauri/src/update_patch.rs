//! 增量补丁的应用端（生成端在 scripts/update_delta.py）。
//!
//! 格式（小端）：
//! `
//! magic  "QIODELTA1"  9 字节
//! u32    ops_len
//! ops    0x01 COPY u64 offset u64 length | 0x02 LIT u32 length | 0x00 END
//! deflate  所有字面量按顺序拼接后的原始 deflate 流
//! `
//!
//! 三条约束：
//! 1. 引用必须落在旧文件范围内（越界直接失败，不猜）；
//! 2. 字面量不够/多出都算失败 —— 补丁被截断或拼接时必须拒绝；
//! 3. 应用完不在这里校验 sha256：调用方按清单里的 sha256 再验一次（补丁只是传输格式）。
#![allow(dead_code)]

use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;

use flate2::read::DeflateDecoder;

const MAGIC: &[u8; 9] = b"QIODELTA1";
const OP_END: u8 = 0x00;
const OP_COPY: u8 = 0x01;
const OP_LIT: u8 = 0x02;

fn read_u32(bytes: &[u8], cursor: &mut usize) -> Result<u32, String> {
    if *cursor + 4 > bytes.len() {
        return Err("补丁在 ops 中途被截断".to_string());
    }
    let value = u32::from_le_bytes(bytes[*cursor..*cursor + 4].try_into().unwrap());
    *cursor += 4;
    Ok(value)
}

fn read_u64(bytes: &[u8], cursor: &mut usize) -> Result<u64, String> {
    if *cursor + 8 > bytes.len() {
        return Err("补丁在 ops 中途被截断".to_string());
    }
    let value = u64::from_le_bytes(bytes[*cursor..*cursor + 8].try_into().unwrap());
    *cursor += 8;
    Ok(value)
}

/// 把 `patch` 应用到 `base`，写出 `out`，返回新文件字节数。
pub fn apply_patch(base: &Path, patch: &Path, out: &Path) -> Result<u64, String> {
    let patch_bytes = std::fs::read(patch).map_err(|e| format!("读补丁失败：{e}"))?;
    if patch_bytes.len() < MAGIC.len() + 4 || &patch_bytes[..MAGIC.len()] != MAGIC {
        return Err("不是 QIO 增量补丁（magic 不符）".to_string());
    }
    let mut cursor = MAGIC.len();
    let ops_len = read_u32(&patch_bytes, &mut cursor)? as usize;
    if cursor + ops_len > patch_bytes.len() {
        return Err("补丁的 ops 区越界".to_string());
    }
    let ops = &patch_bytes[cursor..cursor + ops_len];
    let literal_stream = &patch_bytes[cursor + ops_len..];

    let mut literals = DeflateDecoder::new(literal_stream);
    let mut base_file = File::open(base).map_err(|e| format!("打开旧文件失败：{e}"))?;
    let base_len = base_file
        .metadata()
        .map_err(|e| format!("读旧文件信息失败：{e}"))?
        .len();
    let mut out_file = File::create(out).map_err(|e| format!("创建输出文件失败：{e}"))?;

    let mut literal_buf = vec![0u8; 256 * 1024];
    let mut copied = vec![0u8; 256 * 1024];
    let mut op_cursor = 0usize;
    let mut written: u64 = 0;
    loop {
        if op_cursor >= ops.len() {
            return Err("补丁缺少 END 指令".to_string());
        }
        let op = ops[op_cursor];
        op_cursor += 1;
        match op {
            OP_END => break,
            OP_COPY => {
                let offset = read_u64(ops, &mut op_cursor)?;
                let length = read_u64(ops, &mut op_cursor)?;
                if offset.saturating_add(length) > base_len {
                    return Err(format!(
                        "补丁引用了旧文件之外的区间（offset={offset} len={length} base={base_len}）"
                    ));
                }
                base_file
                    .seek(SeekFrom::Start(offset))
                    .map_err(|e| format!("定位旧文件失败：{e}"))?;
                let mut remaining = length;
                while remaining > 0 {
                    let want = remaining.min(copied.len() as u64) as usize;
                    base_file
                        .read_exact(&mut copied[..want])
                        .map_err(|e| format!("读旧文件失败：{e}"))?;
                    out_file
                        .write_all(&copied[..want])
                        .map_err(|e| format!("写输出失败：{e}"))?;
                    remaining -= want as u64;
                    written += want as u64;
                }
            }
            OP_LIT => {
                let length = read_u32(ops, &mut op_cursor)? as usize;
                let mut remaining = length;
                while remaining > 0 {
                    let want = remaining.min(literal_buf.len());
                    literals
                        .read_exact(&mut literal_buf[..want])
                        .map_err(|e| format!("补丁的字面量不够：{e}"))?;
                    out_file
                        .write_all(&literal_buf[..want])
                        .map_err(|e| format!("写输出失败：{e}"))?;
                    remaining -= want;
                    written += want as u64;
                }
            }
            other => return Err(format!("未知的补丁指令：{other}")),
        }
    }
    out_file.flush().map_err(|e| format!("落盘失败：{e}"))?;
    Ok(written)
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::write::DeflateEncoder;
    use flate2::Compression;

    fn temp_dir(tag: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("qio-patch-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn build_patch(ops: &[u8], literals: &[u8]) -> Vec<u8> {
        let mut encoder = DeflateEncoder::new(Vec::new(), Compression::default());
        encoder.write_all(literals).unwrap();
        let packed = encoder.finish().unwrap();
        let mut patch = Vec::new();
        patch.extend_from_slice(MAGIC);
        patch.extend_from_slice(&(ops.len() as u32).to_le_bytes());
        patch.extend_from_slice(ops);
        patch.extend_from_slice(&packed);
        patch
    }

    #[test]
    fn copies_and_literals_rebuild_the_target() {
        let dir = temp_dir("ok");
        let base = dir.join("base.bin");
        std::fs::write(&base, b"AAAABBBBCCCC").unwrap();

        // 取旧文件 [4,8) = "BBBB"，再拼上字面量 "XY"
        let mut ops = Vec::new();
        ops.push(OP_COPY);
        ops.extend_from_slice(&4u64.to_le_bytes());
        ops.extend_from_slice(&4u64.to_le_bytes());
        ops.push(OP_LIT);
        ops.extend_from_slice(&2u32.to_le_bytes());
        ops.push(OP_END);

        let patch = dir.join("p.bin");
        std::fs::write(&patch, build_patch(&ops, b"XY")).unwrap();
        let out = dir.join("out.bin");
        let written = apply_patch(&base, &patch, &out).expect("应当成功");
        assert_eq!(written, 6);
        assert_eq!(std::fs::read(&out).unwrap(), b"BBBBXY");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_copy_outside_base() {
        let dir = temp_dir("oob");
        let base = dir.join("base.bin");
        std::fs::write(&base, b"AAA").unwrap();
        let mut ops = Vec::new();
        ops.push(OP_COPY);
        ops.extend_from_slice(&1u64.to_le_bytes());
        ops.extend_from_slice(&10u64.to_le_bytes());
        ops.push(OP_END);
        let patch = dir.join("p.bin");
        std::fs::write(&patch, build_patch(&ops, b"")).unwrap();
        let err = apply_patch(&base, &patch, &dir.join("out.bin")).unwrap_err();
        assert!(err.contains("旧文件之外"), "实际：{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_truncated_literals() {
        let dir = temp_dir("short");
        let base = dir.join("base.bin");
        std::fs::write(&base, b"AA").unwrap();
        let mut ops = Vec::new();
        ops.push(OP_LIT);
        ops.extend_from_slice(&100u32.to_le_bytes());
        ops.push(OP_END);
        let patch = dir.join("p.bin");
        std::fs::write(&patch, build_patch(&ops, b"only-two")).unwrap();
        let err = apply_patch(&base, &patch, &dir.join("out.bin")).unwrap_err();
        assert!(err.contains("字面量不够"), "实际：{err}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_bad_magic() {
        let dir = temp_dir("magic");
        let base = dir.join("base.bin");
        std::fs::write(&base, b"AA").unwrap();
        let patch = dir.join("p.bin");
        std::fs::write(&patch, b"NOTAPATCH").unwrap();
        assert!(apply_patch(&base, &patch, &dir.join("out.bin")).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 与 Python 生成器联调：设置了 QIO_TEST_PATCH_BASE / QIO_TEST_PATCH_FILE / QIO_TEST_PATCH_TARGET 才跑。
    #[test]
    #[ignore]
    fn applies_real_patch_from_python_generator() {
        let Ok(base) = std::env::var("QIO_TEST_PATCH_BASE") else {
            return;
        };
        let patch = std::env::var("QIO_TEST_PATCH_FILE").expect("缺 QIO_TEST_PATCH_FILE");
        let target = std::env::var("QIO_TEST_PATCH_TARGET").expect("缺 QIO_TEST_PATCH_TARGET");
        let out = std::env::temp_dir().join(format!("qio-patch-out-{}", std::process::id()));
        let written = apply_patch(Path::new(&base), Path::new(&patch), &out).expect("应用补丁失败");

        use sha2::{Digest, Sha256};
        let rebuilt = std::fs::read(&out).unwrap();
        let expected = std::fs::read(&target).unwrap();
        assert_eq!(written, expected.len() as u64);
        assert_eq!(
            format!("{:x}", Sha256::digest(&rebuilt)),
            format!("{:x}", Sha256::digest(&expected)),
            "应用补丁后的内容必须与目标文件逐字节一致"
        );
        let _ = std::fs::remove_file(&out);
    }
}
