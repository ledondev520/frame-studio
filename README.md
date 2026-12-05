# 飞幕 · Frame

[![CI](https://img.shields.io/github/actions/workflow/status/ledondev520/frame-studio/ci.yml?branch=main&style=flat-square&label=CI&color=1f4a2c)](https://github.com/ledondev520/frame-studio/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-MIT-1f4a2c?style=flat-square)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-2f3e34?style=flat-square)](https://www.python.org/)
[![Zero-Build](https://img.shields.io/badge/Frontend-Zero--Build-2f3e34?style=flat-square)](#目录)
[![GCP](https://img.shields.io/badge/GCP-Vertex%20AI%20%2B%20Colab%20GPU-1f4a2c?style=flat-square)](#gcp--colab-权益用法)
[![Inspiration Box](https://img.shields.io/badge/Sister-灵感盒-556b5d?style=flat-square)](https://github.com/ledondev520/inspiration-box)

商业创意发散与 AI 视频 / 图像生成工作台。零前端构建、纯 Python 标准库 + SQLite WAL，一台 1C2G VPS 即可调度 **GCP Vertex AI 抵扣金 + Colab A100/H100 GPU + Google Flow 轻缓池**。

## 一条命令启动

```bash
git clone https://github.com/ledondev520/frame-studio.git && cd frame-studio
./start.sh
```

打开 `http://127.0.0.1:18763/`（首次自动生成 `data/secrets/{admin-key,worker-key}`；预览与拼片需安装 `ffmpeg`）。

## 调度架构

```mermaid
flowchart LR
  UI["零构建前端"] --> API["server.py + SQLite WAL"]
  API --> DIR["Vertex AI 创意发散\n(gemini-4-neon)"]
  API --> FLOW["Google Flow 轻缓池\n(8/h · 180s 间隔 · 40m 冷却)"]
  FLOW -- "冷却自动溢出" --> CLOUD["20 并发 API 池\n(Vertex 双项目 -> Gemini -> OpenAI)"]
  API --> COLAB["Colab A100/H100 GPU\n(H3 BF16 + 2K/4K 精修)"]
  FLOW & CLOUD & COLAB --> MEDIA["FFmpeg 拼片 + AVIF/WebP"] --> UI
```

## GCP & Colab 权益用法

| 权益通道 | 跑什么 | 配置入口 | 参考消耗 |
| :--- | :--- | :--- | :--- |
| **GCP `$100/月` 抵扣金** | Vertex AI 创意发散、`Nano Banana 2.1` 生图、`Omni 1.2 Flash` 视频溢出（双项目 429 自动切换） | `STUDIO_KEYS/vertex-pool.json` | 视频约 `$0.07/秒`；生图约 `$0.034–0.067/张` |
| **Colab Pro+ / Ultra GPU** | 无头 A100/H100 跑开源 MiniMax H3 BF16 与 2K/4K 精修，`autowake/` 按需唤醒、空闲自动回收 | `colab-worker-bf16.ipynb` + `STUDIO_KEYS/colab-project` | 仅任务期消耗 Compute Units |
| **Google Flow 积分池**（可选） | 默认承接视频，单账号 `8 次/小时`、`180s` 间隔、风控自动冷却 `40–60 分钟` 并无缝转 API | `flow_worker.py` / `H3_FLOW_*` | 会员积分，超频自动走 API |
| **OpenAI Image API**（可选） | 主备双 Key 按账单重置日自动轮换，快速概念图与语音转写 | `H3_OPENAI_API_KEY(_2)` | 按量兜底 |

> 密钥与多项目池放在 `STUDIO_KEYS`（默认 `/etc/h3-studio` 或 `./data/secrets`，权限 `0600`），不入 Git。

## 目录

| 路径 | 职责 |
| :--- | :--- |
| `start.sh` / `server.py` | 一键启动、HTTP/1.1 服务、SQLite 读写分离 |
| `index.html` / `css/` / `js/` / `app.js` | 零构建亮暗双语前端、发散树、作品库 |
| `flow_worker.py` / `flow_pacing.py` / `imgapi.py` / `videoapi.py` | Flow 轻缓限频、WAF 冷却溢出、Vertex/Gemini/OpenAI 级联 |
| `colab-worker-bf16.ipynb` / `h3_bf16.py` / `autowake/` | Colab GPU 工作端与自动唤醒控制器 |
| `refine.py` / `packager.py` / `deploy/` | 2K/4K 精修、云端成片打包、原子热更（`deploy/install.sh`） |

## 验证与许可

```bash
python3 validate_filesize.py && python3 validate_flow.py && python3 validate_usage.py
```

姊妹开源项目：[灵感盒 (Inspiration Box)](https://github.com/ledondev520/inspiration-box) · [MIT License](LICENSE)
