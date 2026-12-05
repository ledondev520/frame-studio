# 飞幕 · Frame

[![CI](https://img.shields.io/github/actions/workflow/status/ledondev520/frame-studio/ci.yml?branch=main&style=flat-square&label=CI&color=1f4a2c)](https://github.com/ledondev520/frame-studio/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-MIT-1f4a2c?style=flat-square)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-2f3e34?style=flat-square)](https://www.python.org/)
[![Frontend](https://img.shields.io/badge/Frontend-Zero--Build-2f3e34?style=flat-square)](#目录结构)
[![Cloud](https://img.shields.io/badge/GCP-Vertex%20AI%20%2B%20Colab%20A100%2FH100%20%2B%20Flow-1f4a2c?style=flat-square)](#如何把-gcp-费用与-colab-gpu-权益跑起来)
[![Inspiration Box](https://img.shields.io/badge/Sister-灵感盒%20Inspiration%20Box-556b5d?style=flat-square)](https://github.com/ledondev520/inspiration-box)

商业创意发散与 AI 视频 / 图像生成一体化工作台。

无需复杂前端构建链，后端仅依赖 Python 标准库 + SQLite（WAL）+ FFmpeg，把 **GCP Vertex AI 抵扣金（多项目故障转移池）、Google Colab 无头 A100/H100 GPU、Google Flow 会员积分池与 OpenAI / Gemini API** 编排在同一套工作台里，实现「创意提案 -> 视觉概念图 -> 图生视频 / 分镜成片 -> 多段无缝拼片 -> 2K/4K 无损精修 -> 甲方提案页导出」的完整创作闭环。

姊妹开源项目：**[灵感盒 (Inspiration Box)](https://github.com/ledondev520/inspiration-box)** —— 基于 GCP / Google AI Ultra 权益的 24/7 云端知识选题、Vertex AI 撰稿与杂志封面自动化阅读站。

---

## 一条命令直接拉起

本地体验仅需 **Python 3.10+**（预览转码、缩略图与拼片建议安装 `ffmpeg` / `ffprobe`），首次运行自动生成本地 `0600` 密钥与隔离 SQLite 数据目录：

```bash
git clone https://github.com/ledondev520/frame-studio.git
cd frame-studio
chmod +x start.sh
./start.sh
```

启动后打开 `http://127.0.0.1:18763/` 即可直接进入工作台，`/api/health` 返回服务健康状态；如需启用真实生图/生视频，按下方说明填入你的 GCP Vertex AI / Gemini / OpenAI / Colab 凭证即可。

---

## 全链路调度架构（Vertex AI + Colab GPU + 轻缓 Flow 池）

```mermaid
flowchart LR
  U["零构建前端\n(商业创意发散 / 分镜台 / 作品库)"] --> S["server.py\n(纯 Python HTTP + SQLite WAL)"]
  S --> D["导演与发散引擎\n(Vertex AI gemini-4-neon / 3.8-flash)"]
  S --> Q["统一任务队列"]
  Q --> F["Google Flow 单账号轻缓池\n(flow_pacing.py: 8/h · 180s 间隔 · 40m 风控冷却)"]
  F -- "冷却 / 限频 / 并发自动溢出" --> A["20 并发云端 API 池\n(Vertex 双项目池 -> Gemini API -> OpenAI)"]
  Q --> C["Google Colab GPU 池\n(colab-worker-bf16.ipynb + autowake/ 自动唤醒)"]
  C --> R["MiniMax H3 BF16 生成 & 2K/4K 无损精修"]
  F --> M["media.py\nFFmpeg 无缝拼片 + AVIF/WebP 缩略图 + 可选 GCS"]
  A --> M
  R --> M
  M --> U
```

---

## 如何把 GCP 费用与 Colab GPU 权益跑起来

飞幕的设计目标就是**用一台极轻量的 VPS（1C2G 即可）做控制面，把所有重算力与模型调用智能路由到你已有的 GCP 抵扣金、Colab GPU 算力点与会员积分上，既不浪费权益，也不容易打穿单账号风控。**

| 权益 / 算力通道 | 对应模块 | 怎么用 / 跑什么 | 费用与防打穿策略 |
| :--- | :--- | :--- | :--- |
| **GCP Developer Cloud Credit**（Google AI Ultra 含 `$100 / 月`） | `director.py`、`imgapi.py`、`videoapi.py`、`STUDIO_KEYS/vertex-pool.json` | 支撑创意发散（`gemini-4-neon`）、生图（`gemini-nano-banana-2.1`）与视频 API 溢出（`gemini-omni-1.2-flash`）；支持 `vertex-pool.json` 多项目按序自动故障转移（项目 1 遇 429 自动切项目 2，再回退 Gemini Developer API） | 参考公开单价（见 `usage_ledger.py`）：Omni 1.2 Flash 视频约 `$0.07 / 秒`；Nano Banana 2.1 生图约 `$0.034–0.067 / 张`；全部优先消耗 GCP 抵扣金 |
| **Google Colab Pro+ / AI Ultra Compute Units**（A100 / H100 / L4 / T4） | `colab-worker.py`、`colab-worker-bf16.ipynb`、`h3_bf16.py`、`autowake/` | 打开 `colab-worker-bf16.ipynb`（或接入 `autowake/` 自动按需唤醒），挂载无头 Colab A100/H100 跑开源 MiniMax H3 BF16 视频生成与 2K/4K 云端精修；支持多卡并行分镜、断点续跑与闲置自动释放 | 仅在有 GPU 队列需求时通过 `autowake/` 按需唤醒，无任务自动休眠，不白烧算力点 |
| **Google Flow 会员积分池**（可选） | `flow_worker.py`、`flow_pacing.py`、`flow_parallel.py` | 优先承接视频生成（`Omni 1.2 Flash`），内置**单账号轻缓保护**：默认每账号 `8 次/小时`、`180 秒`最小间隔、遇 `PUBLIC_ERROR_UNUSUAL_ACTIVITY` 自动进入 `40–60 分钟`冷却不断登 | 处于间隔、小时上限或风控冷却时，高并发请求（含 `engine=auto` 与 `engine=flow`）自动无感溢出至 Vertex AI / Gemini / OpenAI API |
| **OpenAI Image API（可选）** | `imgapi.py`、`openai_tools.py` | 支持主备双 Key（`H3_OPENAI_API_KEY` / `H3_OPENAI_API_KEY_2`）按月度重置日自动轮换，负责快速概念图与语音转写 | 按账单重置日优先消耗即将过期的额度 |

### 3 步接入你的 GCP Vertex AI 池与 Colab GPU

1. **配置 Vertex AI 双项目池（消耗 `$100/月` GCP 抵扣金）**
   在 `STUDIO_KEYS` 目录（默认 `/etc/h3-studio` 或本地 `./data/secrets`）放入密钥文件并建 `vertex-pool.json`：
   ```json
   [
     {"label": "vertex", "project": "YOUR_GCP_PROJECT_ID", "api_key_file": "vertex-api-key", "sa_file": "gcs-sa.json"},
     {"label": "vertex2", "project": "YOUR_BACKUP_GCP_PROJECT_ID", "api_key_file": "vertex-api-key-2", "sa_file": "vertex-sa-2.json"}
   ]
   ```
   系统启动后自动识别 Vertex 文本、生图与视频槽位，并在后台账单页实时记录每次调用的 Token 与估算美元成本。
2. **接入 Google Colab A100 / H100 GPU 工作端**
   - 手动模式：将 `colab-worker-bf16.ipynb`（或轻量版 `colab-worker.ipynb`）上传至 Google Colab，选择 A100 / H100 / L4 运行时，填入站点地址与 `worker-key` 即可自动领单渲染。
   - 自动唤醒模式：配置 `STUDIO_KEYS/colab-project` 并启用 `autowake/`，仅在有 GPU 任务排队时自动拉起 Colab 实例，空闲自动回收。
   - 修改 `colab-worker.py` / `h3_bf16.py` 后运行 `python3 build_workers.py` 即可同步重建 Colab 笔记本。
3. **可选：开启 Google Flow 单账号轻缓保护参数**
   在 `h3-flow.service` 环境变量中按需调节（以下为默认安全值）：
   - `H3_FLOW_MAX_PER_HOUR=8`（每账号滚动 60 分钟上限）
   - `H3_FLOW_MIN_GAP_SEC=180`（同账号两次任务最小间隔秒数）
   - `H3_FLOW_WAF_COOLDOWN_SEC=2400`（触发风控后的冷却秒数，连续再触发升至 `3600`）
   - `H3_FLOW_COOLDOWN_OVERFLOW=1`（冷却/限频期间自动将超额请求溢出到 API）

---

## 核心能力

- **商业创意发散与提案树**：输入需求文字与参考图，多模态模型先输出避坑诊断，再并行发散 3–4 个破局方向；支持向下拓子方向、概念图、图生视频样片，以及一键导出独立 HTML 甲方提案页。
- **多引擎自动调度与回退**：
  - **图片**：自动 / Google Flow / Vertex AI / Gemini API / OpenAI Image API（支持 `1:1`、`4:3`、`3:4`、`16:9`、`9:16` 与多参考图 `i2i`）。
  - **视频**：自动 / Google Flow / Vertex AI & Gemini 视频 API / H3 Colab GPU（支持 10–120 秒自动分镜、首帧 `i2v`、多参考图 `r2v`、无缝接缝校验与断点续跑）。
- **无损拼片与 2K/4K 画质精修**：支持作品库多选片段无损拼接，并对成品图或成片触发 2K/4K 精修放大。
- **高性能零构建交付**：发布时由 `deploy/bundle_static.py` 自动合并压缩并预生成 Gzip-9 / Brotli-11；Service Worker App-Shell 缓存、真分页与 `ro_db()` 读写分离、AVIF/WebP 缩略图协商与 Nginx `X-Accel-Redirect` 零拷贝直出。

---

## 目录结构

| 文件 / 目录 | 用途 |
| --- | --- |
| `start.sh` | 一键本地启动脚本（自动生成 `0600` 密钥与 SQLite 数据目录） |
| `index.html`、`css/*.css`、`js/*.js`、`app.js`、`theme.js` | 模块化零构建前端、昼夜主题、双语、发散树、作品库分页与 GitHub Star 入口 |
| `sw.js`、`manifest.json` | App-Shell Service Worker 与 PWA 清单 |
| `server.py`、`studio_query.py`、`studio_ops.py` | Python 标准库 HTTP/1.1 服务、SQLite WAL 持久化与分页检索 |
| `media.py`、`refs.py`、`gcs_store.py` | 媒体存储、AVIF/WebP 缩略图、FFmpeg 预览与拼片、可选 GCS 归档 |
| `director.py`、`explore_director.py`、`h3_guidance.py` | 分镜编排、商业创意发散流式输出与结构校验 |
| `flow_worker.py`、`flow_pacing.py`、`flow_parallel.py`、`imgapi.py`、`videoapi.py` | Google Flow 轻缓限频调度、WAF 冷却溢出、Vertex / Gemini / OpenAI 多级联 API |
| `refine.py`、`packager.py`、`usage_ledger.py` | 2K/4K 精修放大、云端成片打包与精准美元账单统计 |
| `colab-worker.py`、`colab-worker-bf16.ipynb`、`h3_bf16.py`、`fleet.py`、`autowake/` | Colab A100/H100 无头 GPU 工作端、断点续跑、多卡调度与自动唤醒 |
| `deploy/` | 静态打包（`bundle_static.py`）、原子热更（`auto-deploy.sh`）与 systemd 模板 |

---

## 关键配置与密钥说明

仓库不包含任何数据库、媒体文件、模型权重、API 密钥、OAuth Token 或站点私钥，自托管部署时按需通过环境变量或 `STUDIO_KEYS` 目录提供：

| 变量 / 密钥文件 | 说明 | 必需性 |
| --- | --- | --- |
| `STUDIO_DATA` / `STUDIO_KEYS` | SQLite、媒体与密钥目录（默认 `/var/lib/h3-studio`、`/etc/h3-studio`） | 必填 |
| `STUDIO_ORIGIN` / `STUDIO_PUBLIC_ORIGIN` | 站点公开访问源站 URL（用于 Origin 校验与 Cookie 作用域） | 生产必填 |
| `STUDIO_KEYS/admin-key`、`worker-key` | 管理后台与工作端鉴权密钥（权限 `0600`） | 必填 |
| `STUDIO_KEYS/vertex-pool.json` 或 `GEMINI_API_KEY` | Vertex AI 双项目池或 Gemini 文本/图像/视频 API 凭证 | 启用生成时必填 |
| `H3_OPENAI_API_KEY` / `H3_OPENAI_API_KEY_2` | OpenAI 图像 API 回退与语音转写主备密钥 | 可选 |
| `H3_FLOW_HOME` / `H3_FLOW_PROFILE` / `H3_FLOW_MAX_PER_HOUR` | Google Flow 渲染进程与单账号轻缓限频配置 | 可选 |
| `STUDIO_KEYS/gcs-bucket` / `STUDIO_KEYS/packager-bucket` | 可选的 GCS 媒体冷归档与云端成片渲染桶名 | 可选 |
| `H3_COLAB_PROJECT` / `STUDIO_KEYS/colab-project` | 可选的 Colab MCP 自动唤醒配额项目 ID | 可选 |

---

## 生产部署与自动化测试

- 运行 `sudo bash deploy/install.sh` 可安装原子发布器：自动跑完 20 项本地校验与静态打包，等待编排任务排空后原子切换 `/opt/h3-studio/current` 软链并校验 `/api/health`，异常自动回滚。
- 全部测试均使用隔离临时目录与临时 SQLite，不分配 GPU、不调用外部付费模型：

```bash
python3 validate_filesize.py
python3 validate_flow.py
python3 validate_images.py
python3 validate_usage.py
python3 validate_refine.py
python3 validate_storyboard.py
for f in app.js admin.js voice.js theme.js sw.js js/*.js; do node --check "$f"; done
```

## 第三方组件与许可证

- 本项目源码以 [MIT License](LICENSE) 开源。
- `vendor/minimax-h3` 为上游提示词参考快照，来源与固定版本见 [vendor/minimax-h3/UPSTREAM.md](vendor/minimax-h3/UPSTREAM.md)；第三方模型、依赖与外部服务均遵循其各自许可协议。
