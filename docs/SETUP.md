# QIO 新机器安装与运行指南

QIO 是一个本地优先、长对话场景的 agent：Python(FastAPI) 后端 + Vue3 前端 + Tauri(Rust) 桌面壳，记忆/知识双域，向量召回（本地 ONNX embedding），BYOK（用户自带模型 Key）。

> 适用：Windows 10/11（keyring 依赖 Windows 凭据库；Linux/macOS 未验证）。
> 一键安装依赖：`powershell -ExecutionPolicy Bypass -File scripts/setup_env.ps1`（或按下面分步装）。
> 依赖锁定：后端用 **uv**（`backend/uv.lock`），前端用 **npm ci**（`frontend/package-lock.json`）——
> 安装命令与 CI 完全一致，换机器不会解析出另一组版本。

---

## 1. 系统环境

- Windows 10/11
- Git
- Chrome/Chromium（可选，WebGL 调试用）

## 2. 后端（Python 3.11+，实测 3.12）

```powershell
python -m pip install uv          # 只需一次；已有 uv 可跳过
cd backend
uv sync --frozen --extra dev      # 按 uv.lock 精确安装（CI 同款命令）
```

`uv sync` 会在 `backend/.venv` 建好隔离环境（已 gitignore），无需手动激活；
后续命令统一用 `uv run --frozen <cmd>` 执行，自动指向该环境。
应急替代（不推荐长期使用）：`python -m pip install -e ".[dev]"`——能跑，但版本解析可能与 CI 不一致。

依赖（已完整声明在 `backend/pyproject.toml`）：

| 包 | 用途 |
| --- | --- |
| fastapi / uvicorn[standard] | HTTP + SSE 服务 |
| openai | 主模型适配（native / text） |
| pydantic | 事件 / 摘要契约 |
| keyring | Windows 凭据库存 API Key |
| tiktoken | token 估算 |
| httpx | 凭据识别 / 端点探测 / 远端 embedding |
| numpy / onnxruntime / tokenizers | 本地向量召回（bge-small-zh-v1.5） |
| pypdf | 卡片内 PDF 预览的只读事实（页数 / 标题 / 是否加密 / 可提取文本量）。纯 Python，随 sidecar 打包 |

dev 额外：`pytest`、`pytest-asyncio`、`pytest-xdist`（受控并行；worker 数显式指定，**禁止 `auto`**）。

## 2.1 卡片内预览与多媒体处理（安装版不需要用户另装东西）

卡片内预览分两条路，**都不要求用户安装 Office、Python 或任何转换程序**：

| 格式 | 在哪做 | 运行依赖 |
| --- | --- | --- |
| 图片 | 前端原卡片内位图 | 浏览器原生 |
| PDF（逐页、保留原页面外观） | **前端** pdf.js 渲染 | `frontend/package.json` 的 `pdfjs-dist`（进前端构建产物） |
| Word `.docx` / Excel `.xlsx` / PowerPoint `.pptx` | **后端**结构化转换 + 前端原卡片渲染 | 无新依赖：`zipfile` + `xml.etree`（stdlib），随 sidecar 打包 |
| 代码 / 文本文件 | 前端只读渲染（行号 + 语言） | highlight.js（已有） |
| 旧版 `.doc` / `.xls` / `.ppt` | **不内嵌预览** | 界面如实说明并保留打开 / 下载入口 |

说明（不要含糊）：

* Word / Excel / PowerPoint 的卡片内预览是**结构化正文预览**（段落 / 标题 / 列表 / 表格、工作表与单元格地址、
  幻灯片文本），**不是逐页原版面渲染**；PDF 与图片保留原外观。
* 转换在工作线程里做，按「附件 + 文件版本 + 配方版本」缓存；文件版本变了重新转换，
  **旧版本结果绝不复用**。单文件参与转换的字节上限与一次转换的单元上限写在
  `backend/src/agent/services/preview.py` 的常量里，超限会**标注截断**而不是假装完整。

音频与视频（对话模式与互动悬浮聊天里的附件）分两种处置：

* 所选链路**原生支持**音频 / 视频 → 把真实字节作为内容块交付（能力位由适配器声明）。
* 否则**派生处理**：音频抽取音轨后转写（带时段与提供方）；视频按时间点抽样画面（带时间位置，
  明确「不是逐帧」）。

派生处理需要本机有一个可用的 ffmpeg。**查找顺序**：

1. 环境变量 `QIO_FFMPEG`（指向 ffmpeg 可执行文件的绝对路径）；
2. 应用资源目录 `resources/ffmpeg/`（若打包时放了进去，见下）；
3. `PATH` 上的 `ffmpeg`；
4. 常见安装位置。

**找不到时如实降级**：界面与材料条目会说明「这台机器上没有可用的转换程序，也没有随包提供」，
不会假装完成了整段视频处理。要随包提供，把 ffmpeg 可执行文件放进
`frontend/src-tauri/resources/ffmpeg/` 再构建（安装包体积会增加约 80–120 MB，
当前默认**不**内置 —— 这是有意的取舍，不是遗漏）。开发机上也可以用
`$env:QIO_FFMPEG = 'C:\path\to\ffmpeg.exe'` 指定。

## 3. 前端（Node.js ≥ 20，实测 24）

```powershell
cd frontend
npm ci
```

依赖见 `frontend/package.json`：Vue 3 / Pinia / Vue Router / Vite / Vitest / three.js（星球）/ @tanstack/vue-virtual / remark 系等。

## 4. Tauri 桌面壳（Rust）

```powershell
rustup toolchain install stable   # https://rustup.rs
cd frontend/src-tauri
cargo check   # 编译检查（CI 的 ubuntu 任务跑这一条）
cargo test    # 单元测试：内置模型同步、代理解析、系统命令硬超时（Windows 专属）；CI 的 windows 任务跑这一条
```

- crates.io 直连不通时，配置 `rsproxy.cn` 镜像（见 `~/.cargo/config.toml`）。
- Cargo 依赖：tauri 2、tauri-plugin-shell、serde、serde_json。

## 5. Embedding 模型（安装包内置 fp32；开发可指向本地模型）

**打包内置**：构建安装包前跑一次抓取脚本，把模型放进 Tauri 资源目录：

```powershell
# 从本机已有模型目录复制（校验 sha256，生成清单）
python scripts/models/fetch_model.py --from-dir "C:\Tools\models\bge-small-zh-v1.5"
# 或从 ModelScope 下载（hf-mirror 太慢时用这个源）
python scripts/models/fetch_model.py --from-modelscope
```

2026-11-30 起**模型不再打进安装包**：`build_installer.ps1` 把模型先落到 `.build-tmp/models/`，
再用 `scripts/models/build_model_pack.py` 打成内容寻址的模型包，产物在 `dist/models/`：

```text
dist/models/<name>/<sha256>.zip     # 包名就是内容哈希
dist/models/models.json             # 清单：体积 / 逐文件 sha256 / 下载地址
```

安装包因此从约 123MB 降到约 73MB。**构建时缺模型会让构建失败**，不会静默出一个没模型可发的版本。

> 运行期行为（0.3.6 起）：安装包**不含模型**；首启在后台下载模型包（不阻塞窗口与后端），
> 下完立刻调 `POST /api/local-model/reload` 热接进后端，**不需要重启应用**。下载失败只影响
> 语义检索（退回 BM25），可以稍后在「设置 → 模型与服务」重试；断点会保留、下次续传。
> 手动补救：把模型包解到 `<数据目录>\models\bge-small-zh-v1.5\`（数据目录默认 `%APPDATA%\qio`，
> 设了 `QIO_DATA_DIR` 时以它为准），再打开设置页点「立即启用」或重启一次。

打包命令：

```powershell
# 一条命令按正确顺序：取模型 → 打模型包 → 重建 sidecar → 打安装包
pwsh -File scripts/build_installer.ps1
# 产物（默认都在检出同一层的 dist\ 下）：
#   dist\QIO_x.y.z_x64-setup.exe       安装包（不含模型）
#   dist\models\models.json            模型包清单
#   dist\models\<name>\<sha256>.zip    模型包（内容寻址）
```

**⚠️ 不要直接跑 `tauri build`**：它只用**已经存在**的 sidecar，不会重建后端。
实测踩过一次：安装包里的后端比源码早一个多月，内置模型加载失败、静默退回 BM25，
而安装包看起来完全是好的。`build_installer.ps1` 就是为这件事准备的（顺序错/漏跑会构建失败）。

**只验证后端冻结产物**（不打安装包，CI 的 `frozen-worker` 任务用同一条路径）：

```powershell
uv sync --frozen --extra dev                     # backend 依赖（CI 同款命令）
pwsh -File scripts/build_sidecar.ps1             # 重建 sidecar
python scripts/frozen_worker_smoke.py frontend/src-tauri/binaries/qio-backend-x86_64-pc-windows-msvc.exe
```

三项冒烟：单文件代码、多文件项目（包内相对 import）、坏 worker 被拒。源码测试跑的是
`python tool_worker.py`，用户机器上跑的是这个 exe —— 只有这一步能证明打包之后仍然成立。

### 发一版更新（应用内更新，2026-09-22 起）

从 v0.1.3 起，QIO 支持在应用内「检查 → 下载 → 安装 → 重启」。更新源是 GitHub Releases：

```
https://github.com/HebiIsHere/QIO/releases/latest/download/latest.json
```

发一版的完整顺序：

```powershell
# 1) 改版本号（7 处：tauri.conf.json / Cargo.toml / Cargo.lock 里 name="qio" 那一条 /
#    package.json / pyproject.toml / agent/__init__.py / api/server.py 的 FastAPI title），
#    并写 docs/releases/vX.Y.Z.md
#    注意：Cargo.lock 只能按包名定位 —— 批量替换曾把 winapi-util 的版本一起改错，cargo 直接解析失败。
#    （package-lock.json 的 version 不在这 7 处里，历史上一直没跟着变。）

# 2) 让签名私钥与口令进环境（只在你本机；绝不写进仓库）
$env:TAURI_SIGNING_PRIVATE_KEY_PATH     = "D:\qio-dev\dist\qio-updater.key"
$env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = "<你的口令>"

# 3) 构建（取模型 → 重建 sidecar → tauri build → 签名 + latest.json + 落 dist/）
#    检出不在 C 盘时要显式指定 C 盘上的临时目录（脚本头写明：临时目录放在 D 盘会让 esbuild
#    删不掉自己的临时文件，报一堆与代码无关的假故障）：
powershell -File scripts\build_installer.ps1 -TempDir "$env:LOCALAPPDATA\Temp\qio-build"

# 4) 发布（OSS 主源 + GitHub Releases）
#    顺序固定：模型包 → 安装包/签名 → 应用文件树/补丁 → 增量清单+签名 → 匿名校验 → 最后换 latest.json
#    模型包按内容哈希寻址：地址上已有同一份内容就跳过上传，但仍会下载校验；
#    清单里声明的 GitHub 备用资产缺失时会自动补建，并做匿名下载校验。
powershell -File scripts\publish_release.ps1 -Version X.Y.Z
```

（没装 PowerShell 7 就用系统自带的 `powershell`；两个脚本都已兼容 Windows PowerShell 5.1。）

增量补丁是自动接线的：发布 X.Y.Z 时，`publish_release.ps1` 会读已发布清单中的 version，
找本机 `dist\.update-tree\<该版本>`，把它传给 `build_update_manifest.ps1 -PreviousTree` 生成 FastCDC 补丁；
找不到就只发文件级增量（客户端跳过未变文件），不会让发布失败。每次发布后要保留
`dist\.update-tree\<刚发布的版本>`，下一版生成补丁要用它；指定别的基线可显式传 `-PreviousTree <目录>`。

恢复增量清单时还要注意旧客户端兼容：0.3.6/0.3.7 不写更新计划，发现清单里未变化的文件时会
跳过下载而仍把完整清单交给助手。此时应先把对应版本的**官方安装包**解出真实安装目录（不要用
`target\release` 的构建输出，NSIS 安装的文件哈希可能与构建输出不同），再执行：

```powershell
# TreeDir 是本次 0.3.9 安装包解出的真实安装目录；PreviousTree 是上一版真实安装目录（生成补丁）；
# CompatibilityTrees 只列仍在使用的旧式客户端基线，0.3.8 已写 plan.json，不列入。
powershell -File scripts\publish_release.ps1 -Version 0.3.9 -UnsignedRelease \
  -TreeDir <0.3.9解出的目录> -PreviousTree <0.3.8解出的目录> \
  -CompatibilityTrees "<0.3.6解出的目录>;<0.3.7解出的目录>"
```

`build_update_manifest.ps1` 会把相对每一棵旧式基线都未变化的文件从清单剔除；若同一个文件在
某棵旧式基线已经和本次相同、在另一棵不同，无法同时兼容时生成会直接失败，应移出冲突基线或
先统一基线内容。

两条硬规则：

* **缺私钥或口令就构建失败** —— 绝不产出没有签名的更新包（客户端会拒绝安装未签名的包）；
* 私钥文件与口令是这套机制的信任根：私钥泄露 = 所有已安装的 QIO 都能被投毒。
  私钥不进仓库、不进构建产物、不进日志；口令丢了也签不出后续更新。

**一次性迁移**：当前已发布的 0.1.2 里没有更新器代码，所以 0.1.2 → 0.1.3 必须**手动安装**一次；
从 0.1.3 起才能在应用内一键更新。

### 一台干净的 Windows 电脑需要什么

| 需要 | 说明 |
| --- | --- |
| Windows 10/11 64 位 | 11 自带 WebView2；**10 上若没装 WebView2，安装包会在安装阶段联网下载**（`downloadBootstrapper`）。要完全离线安装就把它换成 `embedBootstrapper` 或 `offlineInstaller` |
| 约 250MB 磁盘 | 安装目录（sidecar + 运行时，**不含模型**）+ 数据目录里的模型包（约 55MB 压缩 / 90MB 解压） |
| 能访问你自己的模型服务 | BYOK：填 OpenAI / Anthropic / 其它兼容服务商的 API Key |
| **不需要** | Python、Node、uv、任何其它运行时（后端是 PyInstaller 单文件 sidecar） |

首次启动流程（目标形态）：安装 → 启动 → 壳把模型包就位到 `%APPDATA%\qio\models\bge-small-zh-v1.5\`
（幂等，之后启动跳过）→ 后端加载 fp32 模型（日志 `loaded bge-small-zh-v1.5（model.onnx…）`）
→ 在「设置 → 凭据」填入 API Key 即可开始对话。

> 现状：安装包不含模型；首启后台下载 + 热接（见上一节）。下载完成前后端一直可用，
> 区别只是检索走向量还是关键词（日志 `model_pack` / `onnx embedding backend` 两处会写明）。

只用 **fp32**（`model.onnx`，90.5MB，无量化损失）；2026-11-30 起不做档位切换。

**运行时**：桌面壳启动时把模型就位到用户数据目录（幂等；内容指纹一致就跳过），
并把 `QIO_MODELS_DIR` 与 `QIO_DATA_DIR` 一起注入后端：

```
%APPDATA%\qio\models\bge-small-zh-v1.5\
├── model.onnx              # 内置默认档（fp32）
├── tokenizer.json
├── model_manifest.json     # 体积 + sha256 + 默认档
├── LICENSE-…txt / NOTICE.txt
└── .ready                  # 内容指纹：内容没变就不重复复制
```

**开发/自定义**：用 `QIO_MODELS_DIR` 指向任意符合上面布局的目录即可（例如你已经下好的
`C:\Tools\models`）；模型目录里放 `model_manifest.json` 就能选择加载哪一档，
向量缓存按「模型身份 + 维度」区分，换档位会重新编码。

**缺失影响**：不崩——向量召回自动降级为 **BM25**，话题预测走规则兜底；
日志里会写明原因（`model files missing; falling back`）。

## 5.2 第三方组件声明（合规）

QIO 的安装包与前端产物里分发了第三方开源组件（后端 Python 依赖、前端 npm 包、Rust crate、
内置 CPython 运行时、内置嵌入模型与中文字体）。完整声明与合规口径见 `docs/compliance.md`，
目录说明见 `licenses/README.md`。**改了依赖就必须重新生成并提交生成物**：

```powershell
# 重新生成声明（组件清单 + 各许可证全文；人读版是 THIRD-PARTY-NOTICES.md）
python scripts/licenses/build_third_party.py

# 覆盖率校验（离线；少一个组件就失败，CI 的 docs 任务会跑）
python scripts/licenses/check_third_party.py
python scripts/licenses/check_third_party.py --selftest
```

声明文本随构建内联进 `dist/`，因此用户在应用内就能读到原文：**设置 → 关于 → 第三方开源组件**
（离线可读，不需要联网）。内置 Python 运行时的 PSF 许可证由 `scripts/build_runtime.ps1`
放进 `resources/python-runtime/LICENSE-CPython.txt`，缺许可证会直接构建失败。

## 6. 环境变量（可选）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `QIO_DATA_DIR` | `%APPDATA%\qio` | 数据目录（app.db / models / logs） |
| `QIO_MODELS_DIR` | `<data_dir>/models` | 模型目录（覆盖默认） |
| `QIO_PORT` / `QIO_HOST` | `8734` / `127.0.0.1` | 后端监听 |
| `PYTHONPATH` | — | 仅裸解释器运行时需要指向 `backend/src`；`uv run` 已自动处理 |
| `QIO_SESSION_TOKEN` | — | 本机 API 的会话令牌（桌面壳/开发脚本注入）。设置即强制认证 |
| `QIO_SESSION_TOKEN_FILE` | — | 让后端把自己的令牌写到这个文件（桌面壳用；0600，绝不进日志） |
| `QIO_DEV_INSECURE` | `0` | `1` = 显式开发豁免：不要求令牌（只允许本机 dev 用） |
| `QIO_ENABLE_TEST_EVENTS` | `0` | `1` = 注册开发用的 `POST /api/events/test`（生产构建里不注册） |
| `QIO_ALLOWED_ORIGINS` | — | 追加允许的 WebView origin（逗号分隔） |
| `QIO_TOOL_PYTHON` | — | 开发/诊断用的逃生口：指定跑工具 worker 的解释器（绝对路径）。正式版不需要设 |
| `QIO_DB_BASELINE` | — | 把数据库身份基线放到指定 JSON 文件（默认 Windows 落注册表 `HKCU\Software\qio\QIO`；测试/隔离实例用） |
| `QIO_DISABLE_DB_CHECK` | `0` | `1` = 关闭数据库身份自检（隔离实例、跑测试时用；避免污染正式库的基线） |
| `QIO_FFMPEG` | — | 指定 ffmpeg 可执行文件（音频抽取 / 视频抽样用）。不设就按资源目录 → PATH → 常见位置查找，找不到时如实降级 |

> 不设任何令牌变量时后端会**自己生成**一个进程内令牌并拒绝所有未带令牌的请求
> （fail-closed，日志只提示、不打印令牌）。要连上它，要么设 `QIO_SESSION_TOKEN`，
> 要么用 `scripts/e2e_up.py`（默认开发豁免口径，`--secure` 为带令牌口径）。
> QIO 自己的 WebView 走的永远是带令牌路径：桌面壳挑一个随机空闲端口，让后端
> 生成令牌写到用户私有临时文件，再通过 `qio_backend_info` 命令交给自己的前端。

**生成工具的执行方式（重要）**：工具代码跑在**独立子进程**里，不在后端主进程中执行。

- 正式版：同一个后端 exe 以 `--tool-worker` 参数启动一次，只执行这一个工具请求然后退出。
  这条分支在加载 uvicorn、数据库、凭据**之前**返回，不启动服务、不跑迁移、不做维护任务。
  所以安装版不需要用户另装 Python，也不需要再打包第二个可执行文件。
- 开发与测试：`python src/agent/tool_worker.py`，与正式版是同一份 worker 源码、同一套协议。
- 两者协议一致：请求从标准输入传一个 JSON（代码 + 参数），结果只从标准输出读**一行** JSON；
  工具自己的打印与异常栈被收进结果的 `stdout` / `stderr` 字段，保证结果通道干净。
- 工具崩溃、超时或取消只会结束这一次调用对应的进程树（Windows 按 PID 用
  `taskkill /PID <pid> /T /F`，不按可执行文件名称批量结束），不会影响后端服务。

> 独立子进程**不是安全沙箱**：它隔离的是崩溃、超时与资源占用，不是能力边界。能访问什么
> 由执行策略与用户审批决定（见 `docs/architecture.md` 的工具章节）。

### 数据目录与数据库身份自检

数据目录默认是 `%APPDATA%\qio`，可以用 `QIO_DATA_DIR` 指向别处（例如 `D:\QIO-data`）。
**换目录不只是偏好的问题**：有些安全软件 / 沙箱 / 容器会在某个**路径**上给进程
一份"影子副本"，于是应用读到的是另一个（可能是空的）数据库，表现为"聊天记录凭空
消失"，而真实数据其实完好。我们实测过这种环境：重定向只认那一个路径，换目录即可绕开。

为了在**任何环境**下都不再"无声地被骗"，后端每次启动会做一次身份自检：

* 数据库自己有身份证（`settings.db.instance_id`，首次创建时生成）——跟着数据走，
  拷贝、搬家都不变；
* 文件身份（卷 + 文件号 + 大小）记在数据库之外（Windows 注册表），用来发现
  "同一个库被换成了另一份文件"；
* 结论通过 `GET /api/instance` 的 `db` 字段给出：
  `first_run` / `ok` / `replaced_same_database`（轻提示）/ `different_database`（强告警）；
* 用户确认"以当前数据库为准"时调 `POST /api/db-integrity/accept` 重新记基线。

基线**按数据目录分别记录**，所以开发实例（`QIO_DATA_DIR=%TEMP%\...`）不会污染
正式库的基线；跑测试时默认用 `QIO_DISABLE_DB_CHECK=1` 关掉自检。

## 7. 启动

```powershell
# 后端（PowerShell，已 uv sync 过）
$env:QIO_DATA_DIR = "$env:TEMP\qio-dev"      # 或任意数据目录
cd backend
uv run --frozen uvicorn agent.main:create_app --factory --host 127.0.0.1 --port 8734

# 前端 dev（另开终端）
cd frontend
npm run dev      # Vite 端口见 vite.config.ts（默认 1420；e2e 用 5199）
```

参考脚本：`scripts/e2e_up.py`（一键拉起后端 + 前端，pid 写入 `scripts/.e2e-pids`）。

```powershell
python scripts/e2e_up.py             # 开发豁免口径（QIO_DEV_INSECURE=1 + 测试事件口）
python scripts/e2e_up.py --secure    # 带令牌口径：令牌只写进文件，终端只打印路径
python scripts/e2e_down.py           # 停止（按 pid + 真实端口探测确认已停）
python scripts/verify_stage1.py [--secure --token-file <path>]   # 第一阶段 HTTP 层验收
```

> 不用 uv、直接跑裸解释器时才需要 `$env:PYTHONPATH = "backend/src"`（或 `src`，视当前目录而定）。

## 8. 验证

下面的命令是既有的本地 / CI 验证入口；常规自动化测试与日常回归默认模拟，产品真实使用与经授权真实实测的边界见本节[模型调用与验证边界](#模型调用与验证边界)。

```powershell
# 文档一致性（里程碑状态、被引用的路径与命令、与 CI 的命令对齐）
python scripts/check_docs.py

# 发布闸门自检：确认闸门自己会红（注入哈希不符 / 安装包比后端旧两种缺陷）
# 只验闸门本身，不构建安装包、不联网、不需要 dist
python scripts/release_gate.py --selftest

# 第三方声明覆盖率：锁文件里的组件一个都不能少（离线、stdlib）
python scripts/licenses/check_third_party.py
python scripts/licenses/check_third_party.py --selftest

# ---- 后端测试（全量唯一入口；本地与 CI 同一条命令）----------------------------
# 从 backend 目录执行（CI 的 working-directory 也是 backend）：
cd backend
uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit

# 阶段一：pytest -m "not serial" -n <workers>       → junit/pytest-parallel.xml
# 阶段二：pytest -m serial -p no:xdist              → junit/pytest-serial.xml
# 两阶段都会跑完再汇总退出码；任一阶段失败 → 非 0。两组并集 = 全量、交集 = 空。
# 运行器在正常执行中记录完整发现/选中/执行清单并交叉校验（无 marker 不额外收集；
# 仅 --marker 非空时多一次 collect-only 取得环境筛选后的全集）；
# 同时生成 junit/suite-run.json、test-performance.json、test-performance-summary.md。
# worker 数显式给（本机 16 逻辑核建议 4；机器更小就用 2；**不要用 auto**）。
# ONNX/数值线程上限（OMP/OPENBLAS/MKL 等）由 tests/conftest.py 在测试进程内
# 统一设为 1，只影响测试进程，不改生产行为。

# Windows CI 同一条入口 + 排除需要真实 docker 守护进程的用例
# （GitHub 的 windows runner 只有 docker CLI、没有 daemon；requires_docker 用例
# 由 ubuntu 任务真跑）。--marker 与两组是 AND 叠加，不会漏跑也不会重复跑）：
uv run --frozen python ../scripts/run_backend_suite.py --workers 4 --junit-dir junit --marker "not requires_docker"

# 手动只读复核分区（日常完整运行已由上面的统一入口机器校验，无需再跑）：
# 无 marker 2 次、有 marker 3 次 collect-only；不执行用例、不额外收集未筛全集。
python ../scripts/test_partition_check.py

# 定向用例（先 cd backend；跑单个文件或 nodeid，不要跑全量）：
uv run --frozen pytest tests/test_storage.py -q
uv run --frozen pytest tests/test_api_auth.py::test_health_is_public -q

# 串行组是什么：只有依赖「真实进程清理 / 共享系统资源（如真 docker 守护进程）/
# 固定端口 / 严格时序」的用例才标 serial，由入口脚本第二阶段以单进程执行。
# 清单与逐条原因集中写在 backend/tests/support/serial_registry.py 的 SERIAL_MODULES / SERIAL_NODEIDS
# （显式 marker serial；不按名字/路径排除、不用它掩盖失败）。普通用例不要标 serial。
# 同理，迁移 / 升级 / 旧版本 / 结构缺失 / 损坏自愈 / DB 初始化 / 持久性类用例标
# real_migrations，逐次对独立空库真实重放迁移；其余用例用每 worker 一次生成的
# 模板库克隆（sqlite3 backup）。要强制**全部**用例走真实迁移做对比：
#   $env:QIO_TEST_REAL_MIGRATIONS = "1"; uv run --frozen pytest -q

# Linux CI 同款的真 worker 冒烟（源码路径，三项协议检查；不依赖 docker 守护进程）：
uv run --frozen python ../scripts/frozen_worker_smoke.py --script src/agent/tool_worker.py

# 前端测试 / 类型 / 构建（与 CI 顺序一致；typecheck 只在 CI 单独跑一次，build:ci 不再重复）
cd frontend
npm ci
npm run typecheck
npm test
npm run build:ci
# 本地/打包仍可使用完整构建（内含 vue-tsc --noEmit && vite build，行为不变）：
# npm run build

# 壳单元测试（含 Windows 专属的启动超时用例；CI 在 windows 任务里跑）
cd src-tauri
cargo test

# 健康检查
curl http://127.0.0.1:8734/api/health   # -> {"status":"ok"}
```

以上是本地或 CI 各自使用的验证入口，本地验证与远程 CI 分别判断。`ci.yml` 对所有分支 push（含 `fix/pm-*`、`verify/pm-*` 之外的全部普通分支）、tag push、PR 与按完整 SHA 锁定的 `workflow_dispatch` 触发。`plan` 任务先按事件与当前变更分类：PR、main、tag、release* 分支、`workflow_dispatch`，以及测试基础设施/CI、迁移、依赖/打包、混合/未知/历史不可靠等改动一律完整矩阵；只有普通非 main 开发分支的单提交 push 才可能降级为白名单纯文档（仅 docs 检查）、纯 `frontend/src/**`（frontend + 静态确认读取前端源码的 6 个跨语言后端测试；共享事件协议 `frontend/src/services/events.ts` / `frontend/src/stores/events.ts` 回退完整矩阵）、纯 `frontend/src-tauri/src/**/*.rs`（rust + rust-windows + frontend，因前端测试读取 Rust 源码）、或唯一已审计的纯逻辑后端模块 `backend/src/agent/eval/boundary_eval.py` 及其测试 `backend/tests/test_boundary_eval_cases.py`（该模块无其它导入者/调用测试，测试不依赖 DB/app/Windows/共享串行资源；只跑该测试文件的直接 pytest，Linux py3.11/3.12，Windows 不跑），其余默认完整验证。`ci-gate` 汇总并校验计划要求执行的 job 必须真实成功，被错误跳过或失败都会使门禁失败；PR/main/tag/release/dispatch 的完整验证不会因普通分支推送被取消（PR 按 PR 号、普通分支按分支名取消旧运行，main/tag/release/dispatch 各自独立且不自动取消）。推送前应核对当前触发条件和已有跳过机制；`[skip ci]` 是单次任务按约定使用的跳过方式，不是所有提交的默认要求，也不能假定 PR 同样跳过；不得修改共享工作流规避验证。

`.github/workflows/targeted-verify.yml` 仅支持手动 `workflow_dispatch` 触发，按完整 40 位 SHA 与指定筛选项局部补验（筛选为空则不跑对应测试），没有 push/PR 自动触发。它的 `targets=all` 只覆盖该入口列出的单项，不等于完整 CI，不能代替 CI 矩阵或完整安装包 E2E；本轮纯文档任务不手动派发。


### 定向验证选择器（只给建议，不执行验证）

[`scripts/select_checks.py`](../scripts/select_checks.py) 按实际变更路径给出本地验证建议。它只输出计划，**不运行**推荐命令、不联网、不执行 `git fetch`、不安装依赖、不写报告或工作树；规则本身不是测试已执行或规则已被强制保护的证明。

```powershell
# 只读取当前工作目录：已暂存、未暂存、未忽略未跟踪文件（递归展开目录）
python -B scripts/select_checks.py

# 相对指定本机提交：merge-base(REF, HEAD) 到 HEAD 的已提交差异，再并入完整工作树修改
python -B scripts/select_checks.py --base main --json

# 显式指定仓库相对路径：任务开始前预判或分析特定范围，路径不必已存在
python -B scripts/select_checks.py --files backend/src/agent/questions/tool.py frontend/src/styles/tokens.css
```

- **参数与优先级。** 默认只覆盖工作树的暂存、未暂存与非忽略未跟踪修改（新增、删除、重命名两端；同一路径多个状态只保留一次），不把分支早先已提交而当前无差异的内容自动算进来。`--base` 按 `merge-base` 共同祖先语义计算，不直接比较两个树，也不推断远程开发基线或静默改用其他 ref；错误基线与无共同祖先都明确失败。`--files` 仅接受仓库相对文件路径，统一 Windows 分隔符、去重并拒绝盘符、绝对路径、越界 `.git` 或目录式尾部斜杠；`--files` 与 `--base` 互斥。`--json` 可与任一模式组合，输出稳定字段供脚本解析。`--help` 跟进参数含义。
- **分类。** “直接相关验证”是有明确路径关联的定向检查或人工核对；“相邻回归”是可能受影响的依赖方或关联功能；“人工核对”是程序无法独立判断的视觉、交互、语义或兼容边界；“未确定范围”列出没有规则依据的文件。同一检查跨规则命中时按直接 > 相邻 > 人工分层只保留一次并合并推荐依据；相同命令去重。未识别文件同时在 `unmatched_files` 和 `warnings` 报告，不能当作无需验证。
- **输出与退出状态。** 文本简短列出修改、三类检查、推荐命令、未确定范围、警告和“仅建议”说明。`--json` 的 `schema_version=1`、`rules_version`、`mode`、`status`、`changed_files`、`matched_rules`、`required_checks`、`adjacent_checks`、`manual_checks`、`unmatched_files`、`warnings`、`commands`、`notice` 从同一计划派生；命令是 `cwd` + `argv`（不是 Shell 字符串）。已生成计划返回 0；`status=ok` 表示当前规则有依据，`needs_manual_review`（未识别或目标缺失）仍返回 0 但须人工判断。输入非法返回 2；Git 不可用、非仓库、基线无效/无共同祖先、规则自身错误等返回 3；错误时 `--json` 为 `status=error` 和 `error={code,message}`，不会返回虚假空计划。
- **目标缺失。** 推荐命令引用的脚本或测试必须仍是仓库内普通文件。目标失效时撤回该“可执行”命令、告警 `target_missing` 并置 `needs_manual_review`，不继续把它显示为可复制运行的结果；对应检查项和核对要求保留。

选择器只提供路径级建议，不识别全部动态依赖、跨模块语义、授权或设计判断：还需结合实际调用关系补充验证并处理人工项。本地定向验证、[离线评估](#离线评估agentevalrun)、后端完整入口、GitHub Actions 分别判断；定向计划不等于已运行，不因路径命中而自动推荐整套后端/前端或所有离线评估。发布、集成或明确要求完整验证时继续用本节上面的真实完整入口与发布流程，用户限定范围不擅自扩大；离线评估仍须按它的时机和前后对照要求显式执行，不得由选择器自动运行或覆盖正式基线。

规则唯一维护来源是 [`scripts/check_selection_rules.py`](../scripts/check_selection_rules.py) 的 `CHECKS`、`RULES` 与 `MANUAL_CHECKS`；选择器的范围识别/去重/渲染在 `scripts/select_checks.py`。新增验证规则的最小成本：先确认真实目标文件与仓库已有入口，再添加/调整规则和人工说明，并在 [`scripts/tests/test_select_checks.py`](../scripts/tests/test_select_checks.py) 加一个针对性反例或正例。该定向测试由维护者按需执行 `python -B -m pytest scripts/tests/test_select_checks.py -q`，不进入默认推送或 CI；常规维护不必为本节复制完整测试路径清单。
### 离线评估（`agent.eval.run`）

离线评估与上面的测试入口不是同一件事：本地定向验证是按影响只跑直接相关用例；后端完整测试是 `scripts/run_backend_suite.py` 的并行组 + 串行组全量入口；离线评估是按固定样本直接比较话题判断、检索和锚点延续指标，不走完整测试分组，也不替代业务测试。GitHub Actions 在远程 runner 上按工作流运行其既有矩阵，是另一套执行环境；本地结果与远程结果分别判断，不因本地通过而推定远程已跑，也不要求局部改动默认触发或扩成全量 CI。

- **何时执行。** 涉及话题判断、检索、锚点延续，以及实际影响这些行为的运行逻辑、预算或工具策略变更时，在所属范围内执行相关离线评估并对照修改前后结果。普通界面、纯样式、文档或无关局部修改无需重跑；离线评估不进入默认 CI，也不允许调用真实密钥、外网或付费模型。
- **实际目录、命令与范围。** 在 `backend` 目录执行 `uv run --frozen python -m agent.eval.run`（即 `cd backend; uv run --frozen python -m agent.eval.run`）。入口为 `backend/src/agent/eval/run.py`，确定性、离线，固定读取 `backend/evals/topic_prediction/cases.jsonl`、`backend/evals/retrieval/cases.jsonl`、`backend/evals/anchor_continuation/cases.jsonl`，将 `topic_prediction`、`retrieval`、`anchor_continuation` 的指标 JSON 打印到标准输出。入口不做命令行解析，也不提供 `--help`；唯一识别的开关是 `--baseline`，只要它出现在命令行就触发写入，其余参数被忽略。
- **修改前记录与修改后对照。** 在干净修改前先用不含 `--baseline` 的命令运行，把标准输出（整份指标 JSON）另存为 `backend/evals/baseline.json` 之外的临时或证据文件；完成改动后再用同一命令运行并保存第二份，逐项对照 `topic_prediction` 与 `retrieval` 的指标、`anchor_continuation` 下的 `baseline`／`focus_only`／`anchor_distance`／`decision`。入口只打印本次指标，不会自动读取或比较基线，也不把差异归因为回归或改进；应如实记录两份结果、变化项及其方向和影响，不能用单次输出直接宣称无退化。
- **已有基线的作用。** `backend/evals/baseline.json` 是版本库中已有的离线指标基线（当前包含上述三组套件的结果），本身不是某次运行的临时输出。`backend/tests/test_eval_regression.py` 读取它作回归断言；人工对照也以它或保存的修改前结果为准。已有基线不是运行缓存，也不证明当前任务已执行过对照。
- **`--baseline` 的副作用和限制。** 追加 `--baseline` 会在打印指标后，用本次结果**原地覆盖** `backend/evals/baseline.json`（`run.py` 的 `EVALS_DIR / "baseline.json"`；临时文件仅用于记录修改前结果，不是 `--baseline` 的目标）。未经明确授权，不得用该参数或其他方式覆盖正式评估基线；它还会改变后续回归测试的比较基线，不能用重写基线掩盖退化。只记录修改前后结果时不加此参数。

### 模型调用与验证边界

> 依据：负责人已确认的 Q007。本节区分自动化测试的模拟要求、产品真实使用与专项真实实测；不改变现有安装、验证命令或 CI 配置，不新增测试程序、入口或命令，也不授予任何实际调用、工具或数据权限。

#### 场景与调用方式

1. **常规自动化测试默认模拟。** 单元测试、常规集成中的模型交互、默认回归与 CI、离线评估，以及异常、超时等故障模拟，使用 fake/mock 模型提供方、固定应答或可控替身。不得依赖真实 API Key、访问真实模型的外网端点或产生真实付费调用；测试继续不引入依赖真 Key 或联网的用例。
2. **日常开发回归默认离线、可重复。** 界面、动画、数据、性能、保存和普通功能的日常回归先走离线可重复的验证。不因所验功能最终会调用模型，就自动要求开发或回归发起真实开发调用；只有模拟不足以支撑结论时，才需要下面单列的授权实测。
3. **真实专项实测独立授权。** 模拟无法充分验证某项能力时，可在负责人明确授权后开展独立的真实实测。授权范围可以包括意图理解、主动提问、记忆理解与召回、话题判断、提示词效果、工具选择与使用、真人连续操作、完成完整任务、模型兼容性，以及实际 token 用量与费用观察；具体覆盖哪些由授权写明，不默认全部。
   - 授权应明确模型来源、目的与验证范围、调用次数或费用预算、可使用和可能外发的数据范围、允许访问的网络范围、实际工具权限，以及可能对用户数据和外部系统造成的影响。
   - 在一次已明确授权的模型来源、目的、数据、网络、工具与次数或费用预算内，不必为每次调用反复请求同一批准。超出其中任一范围，包括更换模型或服务端点、扩大数据或网络范围、增加工具能力或对数据、外部系统的写入影响、追加调用次数或费用，都应重新确认。
   - 授权仅覆盖所列实测，不自动批准新的工具能力、敏感权限或危险操作，也不能自动进入普通 CI 的默认测试；开发脚本或默认回归不得据此自行触发真实调用。没有授权或范围不清时，不启动真实实测。
4. **用户正常使用按真实配置调用。** 用户在产品中正常使用时，按实际配置的模型服务、凭据、权限与计费方式真实调用。自动化测试的模拟限制不外推为禁止生产用途的真实调用。用户在设置页或首次引导中主动发起的凭据验证、模型获取、连接检查等，按所选通道的真实规则联网并使用凭据，具体操作可能产生费用，不是自动化测试的 fake/mock；它们也不构成 Agent 自行发起真实专项实测或扩大权限的依据。

#### 模型来源的标注

验收或实测记录应写明实际模型来源和验证方式，不能只写“已用模型验证”。下列类别可以并存，同一任务中也要逐项说清实际用了哪一种。

| 模型来源 / 参与方式 | 实际含义 | 结论边界 |
| --- | --- | --- |
| 固定模拟 | 固定 fake/mock 响应、可控替身、预设剧本或故障注入，不调用真实模型 | 可验证 QIO 对给定响应的处理与流程，不证明真实服务可达或真实模型会产生同样回答。 |
| Coding Agent 参与探索交互 | Coding Agent 参与交互、复述回答或代答，例如读上下文后自行生成回复、提问或操作建议 | 必须说明实际由谁、用什么方式生成回答。若由 Coding Agent 读取上下文后代答，即使它背后是真实模型，也只能记录为这种参与式的模拟或探索，不能称 QIO 正式模型接口已完整接通。不要假定 Coding Agent 自身有 QIO 可直接调用的模型接口；只有 QIO 实际经模型通道调用时，才按对应的真实模型来源记录。 |
| 本地真实模型 | 在本机真实加载并运行模型，不是固定应答 | 可观察该本地模型在授权范围内的真实输出；不等同于外部服务商的认证、联网、兼容性或计费已经验证。 |
| 外部真实 API | 经 QIO 的模型通道，用真实凭据调用外部服务商的真实端点 | 可观察授权范围内真实服务的输出、模型行为与费用；结论受所用模型、配置、样本、场景和授权范围限制，不能推及所有服务商、模型或用户。 |

真实专项实测若由真人或 Coding Agent 以角色扮演、手工供给回答等方式参与，应注明参与者和实际交互方式；这种参与不是 QIO 对外部模型接口的自动调用，不能替代对应层的证据。

#### 验收报告能说明什么

| 验证层次 | 典型方式 | 可以支持的说法 | 不能扩大为 |
| --- | --- | --- | --- |
| 程序逻辑验证 | 单元、组件或接口测试，用 fake 提供方、固定数据或受控响应检查处理分支 | 在这些输入和条件下，校验、保存、失败反馈、数据流等逻辑按预期工作 | 真实模型服务可达，或真实模型会遵循提示词、作出相同判断 |
| 模拟模型流程验证 | 用 fake/mock 模型、脚本化回复或故障注入驱动完整流程 | QIO 能处理这些预设回复、工具调用或异常路径，相关流程在模拟下成立 | 真实模型具备同样行为；不能写成真实模型行为已经通过 |
| 真实模型行为验证 | 在已授权的来源、数据、工具与预算内，经真实模型通道取得实际输出并记录观察 | 本次授权范围内、实际观察到的场景与样本表现，例如是否在该次流程中主动提问 | 所有用户意图都已被理解、真实模型主动提问已普遍实测，或所有模型、服务商都兼容 |

结论只写实际验证过的层次、模型来源、授权范围、场景与样本：定向流程通过就写定向流程通过。未执行真实模型调用时，不写成真实行为通过；程序逻辑或模拟流程通过也不替代真实模型实测。人工参与、Coding Agent 代答或固定剧本不能写成正式模型接口完整接通或真实模型主动提问已经验证；报告还要列出未覆盖的范围和未执行的验证，不能靠某一层的结果推断其他层已经通过。

以上是模型调用与验证口径，不改变本节既有入口与命令；凭据使用、费用、工具权限和数据外发仍以用户实际配置与既有审批规则为准。

## 9. 常见问题

- **保存后提示「尚未通过验证」**：保存与验证是两件事 —— 配置已经写进本机，但那次真实调用没成功。
  按提示里的中文原因处理：Key 无效 / 没有该模型权限 / 服务不可达 / 额度不足；改完在凭据卡「更多操作 → 重新验证」重试（作用在同一条记录上，不会重复创建）。
  QIO 不会把同一把 Key 发给别的厂商来「试试看」，所以厂商要自己选对，地址与模型要和服务匹配。
- **embedding 不可用**：检查模型文件是否存在（见 §5）；后端日志会打印 `onnx embedding backend: model files missing; falling back`。
- **凭据测试报 402**：key 有效但余额不足（OpenAI 系），与 QIO 无关。
- **登录状态不生效 / 功能异常**：前端刷新加 `?fresh=N`（应用内浏览器对模块缓存不重新校验）。
