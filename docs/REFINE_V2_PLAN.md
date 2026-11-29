# 飞幕「无损精修 2K/4K」架构设计文档（Refine v2）

> 目标：让平台内 **任意来源** 生成的视频与图片（Flow / Vertex AI / Gemini API / OpenAI / H3）都能执行高质量 **保构图 2K / 4K 无损精修**，保留原构图与原声音轨（`-c:a copy`），并保留「高阶模型重拍」作为独立可选路线。

## 一、核心原则

1. **全平台来源无差别支持**：无论原片来自 Flow、Vertex AI、Gemini API、OpenAI 还是 H3，只要是已完成的视频或图片，均可直接进入 2K / 4K 无损精修。
2. **绝不静默降级**：点击「无损精修」严格执行 GPU 神经超分 + 细节修复（视频保留 `-c:a copy` 原声，图片像素级锁定原构图）。
3. **两档清晰度交付**：
   - 视频 **2K**（`1440×2560` / `2560×1440`）：`2xNomosUni_span_multijpg` + `libx264 CRF 15` + `-c:a copy`
   - 视频 **4K**（`2160×3840` / `3840×2160`）：`4xNomosUni_span_multijpg` + `libx264 CRF 15` + `-c:a copy`
   - 图片 **2K / 4K**：`4xNomos8kSC` 无损 PNG 输出
4. **高阶模型重拍作为独立路线**：用于主动重构光影、人物或动作时（多模态看样片调优提示词后重拍）。

## 二、云端按需 GPU 执行层

- 独立守护进程 `h3-refine-gpu.service` 按需分配 Colab GPU（默认 0 占用，有 `refine_2k` / `refine_4k` 任务时分配 `A100` / `L4`，闲置 10 分钟自动释放）。
- 权重持久化至云端存储，二次唤醒热启动低于 25 秒；远程脚本拉取源片、逐帧超分、无损封轨并回传 `media.py` 与可选 GCS 对象存储。

## 三、核心模块

- 后端：`refine.py`、`studio_routes.py`、`refine_worker.py`、`media.py`
- 前端：`js/refine.js`、`css/refine.css`
- 自动化校验：`validate_refine.py`
