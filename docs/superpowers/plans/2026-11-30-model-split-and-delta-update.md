# 模型拆分与增量更新实施计划（2026-11-30）

> 设计：[2026-11-29-model-split-and-delta-update](../specs/2026-11-29-model-split-and-delta-update.md)
> 分支：`feat/model-split-and-delta-20261130` · worktree：`D:\qio-dev\qio-msd` · 基线：`main` @ `86176819`

## 执行原则

- 每个任务都有**可验证产出**：能跑的命令 + 期望输出，不写「看起来对」。
- 有测试可写的先写失败用例（TDD）；没有测试装置的用脚本自检并留下输出。
- 不动后端模型加载语义（仍按 `QIO_MODELS_DIR` / `data_dir/models` 找）；不改用户数据布局。
- 每个里程碑收口跑：`cargo test --bin qio`、`npx vue-tsc --noEmit`、`npm test`、`python scripts/release_gate.py`（按改动范围取全量或定向）。

## M1 — 安装包去模型（本轮先做）

### M1-1 模型包构建器

- 新文件：`scripts/models/build_model_pack.py`
- 产出：`<out>/models/<name>/<sha256>.zip`（与 OSS 目录结构一致）+ `<out>/models/models.json`
- 要求：zip 条目时间戳固定、按文件名排序 → **同样的输入产出同样的 sha256**；跳过 `.ready`。
- 自检：构建完重新打开 zip，逐文件 sha256 与入参目录一致，不一致即非零退出。
- 验证：连跑两次 sha256 相同；zip 内文件与 `model_manifest.json` 对得上。

### M1-2 安装包去掉 models

- 改：`frontend/src-tauri/tauri.conf.json` 的 `bundle.resources` 移除 `resources/models`
- 验证：构建后安装包体积实测；安装目录不再有 `models\`。

### M1-3 构建脚本改产线

- 改：`scripts/build_installer.ps1` —— 第 1 步由「取模型放进 resources」改为「取模型 → 产出模型包到 dist/models」，打包前校验产物存在且 sha256 与 models.json 一致。
- 验证：跑一次构建脚本（可 `-UnsignedTestArtifact`）看 dist 里出现 zip + models.json。

### M1-4 闸门改造

- 改：`scripts/release_gate.py`
  - `check_models` → 改为校验 `dist/models/models.json` 与对应 zip 逐文件一致；
  - 新增 `installer.no_models`：安装包内不得出现 `models\` 资源；
  - 新增 `model_pack.present` / `model_pack.sha256`。
- 验证：正常 dist → PASS；删掉 zip → FAIL；把 models 塞回 resources 构建 → `installer.no_models` FAIL。

### M1-5 文档

- `docs/SETUP.md` 装机说明改为「首启下载模型」；`docs/status.md` 记一条里程碑。

## M2 — 首启下载（客户端）

- M2-1 Rust：下载器（多源、Range 续传、sha256 校验、解包到 `data_dir/models`、写 `.ready`）
- M2-2 Rust：老安装包迁移（安装目录 `models\` → 数据目录，幂等）
- M2-3 前端：设置页「模型」区块（状态、进度、重试、从 zip 导入）
- M2-4 降级与日志（失败退 BM25，日志写明原因，不阻塞启动）
- M2-5 验证：干净安装 / 断网 / 下载中断续传 / 本地导入 四条路径

## M3a — 文件级替换（不含差分）

- M3a-1 清单 v2 `qio-update.json` + 客户端下载器（多源、逐文件 sha256、staging）
- M3a-2 `qio-update-helper.exe`（替换文件、同步 `DisplayVersion`、失败回滚）
- M3a-3 旧安装包保底路径（增量不可用时回退整包 NSIS）
- M3a-4 真机：0.3.6 → 0.3.7 只下变化文件、断网续传、回滚可复现

## M3b — 补丁（CDC + deflate）

- M3b-1 Python 生成器：FastCDC（min 2KB / avg 4KB / max 16KB）+ 复制指令 + deflate 字面量
- M3b-2 Rust 应用器：按 `base_sha256` 匹配旧文件 → 还原 → 校验新 sha256
- M3b-3 清单 `patches` 字段与选择逻辑（N-1）
- M3b-4 真机：3.5MB 量级、篡改补丁必须拒绝、跨版本回退整文件

## 退出条件（本轮交付定义）

M1 全部通过 + 一次真实构建产出「不含模型」的安装包，且 `release_gate.py` 全 PASS；
M2/M3 按里程碑另起，不阻塞 M1 的发布。


---

## 附：M3a-2 前置实验（2026-12-01，本机实测）

在 `D:\qio-dev\_spike-m3a` 用真实 exe（timeout.exe 复制成 qio.exe 并启动）验证 Windows 的替换语义：

| 场景 | 结果 |
| --- | --- |
| 删除正在运行的 exe | ❌ Access denied |
| **改名正在运行的 exe** | ✅ 成功（旧进程继续跑） |
| 改名后写同名新 exe | ✅ 成功，且能立刻启动 |
| 删除旧 exe（旧进程仍在跑） | ❌ Access denied —— 必须等进程退出 |
| 改名成功但 helper 中途死掉（只剩 `.old`） | ✅ 下次启动把 `.old` 改回原名即可恢复，旧进程不受影响 |
| 恢复后再启动新实例 | ✅ 成功 |
| 运行中改**整个安装目录**的名字 | ✅ 成功（备选方案可行，但不必用） |
| 注册表 | 安装在 `HKCU\...\Uninstall\QIO`，`DisplayVersion` 可写（当前 0.3.5） |

**结论（helper 设计）**：

1. 替换文件一律走**「先改名腾空 → 再写新文件」**，不要先删（运行中的 exe 删不掉、但改得掉）；
2. 旧文件先留在磁盘上，**等旧进程退出后再删**（helper 要等父进程退出，或下次启动清理）；
3. 崩溃恢复只需一条规则：`<name>` 缺失且存在 `<name>.old-*` → 改名回去；
4. 注册表 `DisplayVersion` 由 helper 在**全部文件写完并校验通过之后**再写，写在最后一步；
5. 安装目录里没有需要替换的 DLL（壳是单文件），只有 `qio.exe` 与 `qio-backend.exe` 两个可执行文件需要处理。
