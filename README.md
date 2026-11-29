# 飞幕 · Frame

商业创意发散与 AI 视频 / 图像生成一体化工作台。

无需复杂前端构建链，后端仅依赖 Python 标准库 + SQLite（WAL）+ FFmpeg，配合可选的 Google Flow、Gemini API、OpenAI Image API、Colab GPU 工作端与云端精修管线，实现「创意提案 -> 视觉概念图 -> 图生视频 -> 多段无缝拼片 -> 2K/4K 画质升级 -> 甲方提案页导出」的完整创作闭环。

## 核心能力

- **商业创意发散与提案树**：输入需求文字与参考图，多模态模型先输出避坑诊断，再并行发散 3–4 个破局方向；支持在任意方向卡上继续向下拓子方向、直接生成概念图、图生视频样片，以及一键导出独立 HTML 甲方提案页。
- **多引擎自动调度与回退**：
  - **图片**：支持自动 / Google Flow / Gemini API / OpenAI Image API（默认横幅 4:3，可选 3:4 与 1:1，支持最多 4 张参考图 `i2i`）。
  - **视频**：支持自动 / Google Flow / Gemini 视频 API / H3 Colab GPU（10–120 秒，支持首帧 `i2v` 与多参考图 `r2v`，自动分镜、无缝接缝校验与断点续跑）。
- **无损拼片与 2K/4K 画质精修**：支持在作品库多选成品片段做无损拼接，并对任意成品图或成片触发 2K/4K 精修放大。
- **高性能交付架构**：
  - 零构建模块化前端源码，发布时由 `deploy/bundle_static.py` 自动合并、`esbuild` 压缩并生成 Gzip-9 / Brotli-11 静态副产物。
  - Service Worker（`sw.js`）+ Web App Manifest（`manifest.json`）App-Shell 缓存，二次打开首包毫秒级命中。
  - 后端真分页（`/api/state`、`/api/jobs`、`/api/topics/<id>`）、轻量 `f1-` 快速 ETag、前端 SWR 首屏缓存与下一页预取。
  - 异步预烘焙 AVIF + WebP 缩略图协商、目录 `mtime` 内存文件索引缓存、HTTP/1.1 Keep-Alive（`TCP_NODELAY`）与 Nginx `X-Accel-Redirect` 零拷贝直出。
  - SQLite WAL 模式调优与复合覆盖索引，读写分离（`ro_db()`）避免长事务阻塞首屏读取。

## 目录结构

| 文件 / 目录 | 用途 |
| --- | --- |
| `index.html`、`css/*.css`、`js/*.js`、`app.js`、`theme.js` | 模块化零构建前端页面、昼夜主题、双语、发散树、作品库分页、批量归档与预览播放 |
| `sw.js`、`manifest.json` | App-Shell Service Worker（HTML SWR + 静态资源/版本化缩略图缓存）与 PWA 清单 |
| `server.py`、`studio_query.py`、`studio_ops.py` | Python 标准库 HTTP/1.1 服务、SQLite 持久化、分页检索与设备绑定 |
| `media.py`、`refs.py`、`gcs_store.py` | 媒体存储、AVIF/WebP 缩略图协商、FFmpeg 预览转码、无缝拼接、参考图管理与可选 GCS 归档 |
| `director.py`、`explore_director.py`、`h3_guidance.py` | 分镜编排、商业创意发散流式输出、导演提示词与结构校验 |
| `flow_worker.py`、`imgapi.py`、`openai_tools.py` | Google Flow 渲染进程、Gemini / OpenAI 图像回退、语音转写 |
| `refine.py`、`packager.py` | 2K/4K 画质精修（含可选云端 GPU 放大）与云端 HyperFrames 成片打包 |
| `colab-worker.py`、`h3_bf16.py`、`shot_tasks.py`、`shot_relay.py`、`fleet.py` | Colab GPU 工作端渲染、断点恢复、分镜中转与多卡池调度 |
| `autowake/` | 可选的 Colab MCP 自动唤醒控制器 |
| `deploy/` | 发布时合并压缩脚本（`bundle_static.py`）、原子热更脚本（`auto-deploy.sh`）与 systemd 服务样例 |

修改 GPU 工作端源码后，运行 `python3 build_workers.py` 重新生成 Colab 笔记本；自动唤醒派生脚本由 `autowake/build_worker.py` 生成。

## 快速本地启动

Web 服务仅依赖 Python 3.10+ 标准库；生成缩略图、预览与拼片需安装 `ffmpeg` / `ffprobe`（建议包含 `libx264`、`libwebp`、`libsvtav1`、`aac`）。

```bash
git clone https://github.com/ledondev520/yingshi-studio.git
cd yingshi-studio

mkdir -p data/secrets
python3 - <<'PY'
from pathlib import Path
import os, secrets
for name in ('admin-key', 'worker-key'):
    path = Path('data/secrets') / name
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(secrets.token_urlsafe(32))
PY

STUDIO_DATA="$PWD/data" \
STUDIO_KEYS="$PWD/data/secrets" \
STUDIO_ORIGIN="http://127.0.0.1:18763" \
python3 server.py
```

启动后打开 `http://127.0.0.1:18763/` 查看工作台，`/api/health` 返回服务健康状态。

## 关键配置与密钥说明

仓库不包含任何数据库、媒体文件、模型权重、API 密钥、OAuth Token 或站点私钥，自托管部署时按需通过环境变量或 `STUDIO_KEYS` 目录提供：

| 变量 / 密钥文件 | 说明 | 必需性 |
| --- | --- | --- |
| `STUDIO_DATA` / `STUDIO_KEYS` | SQLite、媒体与密钥目录（默认 `/var/lib/h3-studio`、`/etc/h3-studio`） | 必填 |
| `STUDIO_ORIGIN` / `STUDIO_PUBLIC_ORIGIN` | 站点公开访问源站 URL（用于 Origin 校验与 Cookie 作用域） | 生产必填 |
| `STUDIO_KEYS/admin-key`、`worker-key` | 管理后台与工作端鉴权密钥（权限 `0600`） | 必填 |
| `GEMINI_API_KEY`（或 `STUDIO_KEYS/vertex-api-key` + `H3_GCP_PROJECT`） | 创意发散、分镜编排与 Gemini 图像/视频 API 凭证 | 启用生成时必填 |
| `H3_OPENAI_API_KEY` / `H3_OPENAI_API_KEY_2` | OpenAI 图像 API 回退与语音转写主备密钥 | 可选 |
| `H3_FLOW_HOME` / `H3_FLOW_PROFILE` / `H3_FLOW_MODEL` | Google Flow 工作进程配置（需单独运行 `flow_worker.py`） | 可选 |
| `STUDIO_KEYS/gcs-bucket` / `STUDIO_KEYS/packager-bucket` | 可选的 GCS 媒体冷归档与云端成片渲染桶名 | 可选 |
| `H3_COLAB_PROJECT` / `STUDIO_KEYS/colab-project` | 可选的 Colab MCP 自动唤醒配额项目 ID | 可选 |

## 生产部署与零停机热更

- 可参考 `route.conf` 与 `deploy/` 下的 systemd 单元配置 Nginx 反向代理、`X-Accel-Redirect` 零拷贝及静态资源 Brotli/Gzip 直出。
- 运行 `sudo bash deploy/install.sh` 可安装原子发布器：拉取最新提交后先执行全量本地验证与 `deploy/bundle_static.py` 合并压缩，等待编排中任务排空后原子切换 `/opt/h3-studio/current` 软链并校验 `/api/health`，异常自动回滚。

## 自动化测试

以下测试全部使用隔离临时目录与临时 SQLite，不分配 GPU、不调用外部付费模型：

```bash
python3 validate_previews.py       # 需本机 ffmpeg / ffprobe
python3 validate_pool.py
python3 validate_preparation.py
python3 validate_scale.py
python3 validate_launch.py
python3 validate_runtime_lifecycle.py
python3 validate_colab_mcp.py
python3 validate_multiuser.py
python3 validate_worker_loop.py
python3 validate_comfy_workflow.py
python3 validate_images.py
python3 validate_flow.py
python3 validate_planning.py
python3 validate_model_cache.py
python3 validate_gcs.py
python3 validate_usage.py
python3 validate_packager.py
python3 validate_refine.py
python3 validate_filesize.py
for f in app.js admin.js voice.js theme.js sw.js js/*.js; do node --check "$f"; done
```

## 第三方组件与许可证

- 本项目源码以 [MIT License](LICENSE) 开源。
- `vendor/minimax-h3` 为上游提示词参考快照，来源与固定版本见 [vendor/minimax-h3/UPSTREAM.md](vendor/minimax-h3/UPSTREAM.md)；第三方模型、依赖与外部服务均遵循其各自许可协议。
