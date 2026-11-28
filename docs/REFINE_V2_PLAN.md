# 飞幕「真·无损精修 2K/4K」端到端实施方案（Refine v2）

> 状态：已立项（2026-11-28）
> 目标：让平台内 **任意来源** 生成的视频与图片（Flow / Vertex AI / Gemini API / OpenAI / H3）都能执行真正高质量的 **保构图 2K / 4K 无损精修**，绝不限制 Flow、绝不做擅自回退重拍、绝不做假 FFmpeg 拉伸，并全程以真实前后 1:1 细节裁切图验收效果。

---

## 一、现状实测结论（2026-11-28 已核实）

1. **已实测 Flow 原生 1080p 视频增强（`gflow video upscale --scale 1080p`）**：
   - 测试片：`41e017d1b1bf47e8ae1c8b3d808a7ffe`（15s 9:16 竖屏粗陶冷萃样片）。
   - 原片：`720×1280` @ 24fps，`2.73 Mbps`（5.5 MB）。
   - Flow 1080p 增强后：`1080×1920` @ 24fps，`5.25 Mbps`（9.7 MB），保留 AAC 140 kbps 原声，0 积分，首次耗时 `56.5s`（缓存命中 `12.5s`）。
   - **1:1 视觉裁切客观评价**：压缩块减少、冰晶边缘略更干净，但仅 1.5 倍提升到 1080p，**远达不到 2K/4K 电影级清晰度**；且**仅限 Flow 原片**，无法服务 Vertex / Gemini API / H3 生成的视频。
2. **已实测 Flow 原生 4K 图像超分（`gflow image upscale --scale 4k`）**：
   - 耗时 `31.8s`、0 积分，实出 `3584×4800`（9.1 MB，300 DPI），但同样仅限 Flow 原图。
3. **已核实云端 GPU 算力就绪（无需新增付费账单）**：
   - `jiesong-vps` 上 `/var/lib/h3-autowake/.config/colab-cli/token.json` 经 `/opt/h3-studio/autowake-venv/bin/python` 实测 OAuth 有效（`PublicColab.list_assignments()` 正常返回）。
   - `ultra1` 账号 Colab 算力余额实查 **`1,925.23 compute units`**（单次 L4/A100 跑 15–30s 视频 2K/4K 超分耗约 0.05–0.15 units，几乎零边际成本）。

---

## 二、核心产品原则（硬红线）

1. **全平台来源无差别支持**：无论原片来自 Flow、Vertex AI、Gemini API、OpenAI 还是 H3，只要是我们平台生成的已完成视频/图片，全部可直接走「无损精修 2K / 4K」。
2. **绝不做静默回退/自动改走重拍**：用户点「无损精修」就严格走真 GPU 无损超分与细节修复（保 100% 原构图、原动作、原人物五官与 100% 原声 `-c:a copy`），不灰掉非 Flow 视频，也不把无损精修偷偷降级成重拍或普通 FFmpeg 插值。
3. **真 2K / 4K 可选交付**：
   - 视频支持 **2K**（`1440×2560` / `2560×1440`）与 **4K**（`2160×3840` / `3840×2160`）两档；
   - 图片支持 **2K** 与 **4K** 真超分，100% 像素级锁定原构图。
4. **方案 A（高阶模型重拍）作为独立可选路线**：仅当用户主动切换「高阶模型重拍」并希望重新调整光影/人物/动作时才启用（Gemini 4 Neon 多模态看样片+参考图调优 -> 重拍 -> 可选直接衔接 GPU 2K/4K 精修）。

---

## 三、分阶段推进路线（Phase 1 -> Phase 4）

### Phase 1：云端 GPU 真实画质盲测与选型（已实测验收并锁定主引擎）
- **实测环境**：`jiesong-vps` 直连 Colab GPU（隔离实例 `rf-bench-*` / `rf-sv-*`，`T4` 分配仅 `4.6–5.6s`，测完自动释放，零残留）。
- **测试素材（2 条真实平台视频 + 1 张真实 API 图片）**：
  1. 微距材质片：`41e017d1b1bf47e8ae1c8b3d808a7ffe`（`720×1280 @24fps` 粗陶冰霜微距）
  2. 真人剧情片：`2ceed813a32d403e9189e2de9128aa9d`（`720×1280 @24fps` 夜间人脸特写 `t=20.5–22.5s`）
  3. API 生成图：`06b93adb8bb640d296c1f0bffcfc9195`（`1024×1536` OpenAI GPT Image 2.6，含铝制水平尺刻度与浅景深人像）
- **实测耗时与 1:1 裁切肉眼验收对照**：
  - `2xNomosUni_span_multijpg`：2K 视频 `0.55s/帧`（12.9 Mbps，原声 AAC 无损直通）、4K 图 `2.2s`；微距/人像/金属拉丝全部保持真实摄影肌理，零塑料磨皮、零五官变形；
  - `4xNomosUni_span_multijpg`：2K 视频 `0.77s/帧`、4K 视频 `1.84s/帧`、4K 图 `3.5s`；真 4× 神经超分下采至 `2160×3840`，4K 锐度与微距晶格显著优于 2× 拉伸且保持自然颗粒；
  - `4xNomos8kSC`：4K 图片 `11.2s`（单帧极快），刻度数字、金属拉丝与气泡细节达到中画幅级；视频约 `5.9s/帧` 偏慢，适合专供静图 2K/4K；
  - `realesr-general-x4v3 (dn=0.4)` 与 `RealESRGAN_x4plus`：在皮肤与微距冰霜上均出现明显磨皮/油画涂抹感，且 `x4plus` 耗时达 10 倍，已淘汰；
  - `SeedVR2-3B`：在 14.6 GB T4 上必须开启 CPU block-swap，部署重且推理长，暂不作为默认在线引擎。
- **锁定生产主引擎矩阵**：
  - 视频 **2K**（`1440×2560` / `2560×1440`）：`2xNomosUni_span_multijpg` + `libx264 CRF 15` + `-c:a copy`
  - 视频 **4K**（`2160×3840` / `3840×2160`）：`4xNomosUni_span_multijpg` + `libx264 CRF 15` + `-c:a copy`
  - 图片 **2K / 4K**（长边 `2560` / `4096`，100% 保原构图与浅景深）：`4xNomos8kSC` 无损 PNG 输出

### Phase 2：生产级云端 GPU 精修执行层（`jiesong-vps` -> Colab GPU 常驻按需池）
- **架构设计**：
  - 在 `jiesong-vps` 新增独立守护进程 `h3-refine-gpu.service`（复刻 `h3-autowake` 的成熟 `PublicColab` + `RuntimeFiles` 机制，独立 notebook UUID，互不干扰 H3 生视频）：
    - 平时 **0 GPU 占用**（按需唤醒）；
    - SQLite 出现 `quality IN ('refine_2k','refine_4k')` 排队任务时自动分配 Colab `A100`（回退 `L4` / `H100`），启动轻量化远程精修脚本（权重缓存到 Google Drive `/content/drive/MyDrive/feimu-refine-models/`，二次唤醒热启动 `< 25s`）；
    - 无新精修任务闲置 `10 分钟` 自动释放 GPU（`IDLE=600`），省算力且连续精修多条视频免冷启动！
    - 远程脚本通过直连 GCS 签名 URL（或 HTTPS 分片上传）拉取源片、GPU 逐帧无损超分 + 原声 `-c:a copy` 无损封轨（高码率 visually-lossless H.264 `CRF 15` + `+faststart`）-> 回传发布至 `media.py` & GCS -> 实时更新 `jobs` 进度条（拉片 -> 唤醒 GPU -> 逐帧精修 `x%` -> 无损封轨 -> 完成）。
  - 彻底移除 `refine.py` / `studio_routes.py` 中「仅限 Flow 原片」「自动回退重拍」的限制。

### Phase 3：极简前端升级（支持 2K / 4K 选档与真实进度）
- 更新 [js/refine.js](file:///Users/helena/Documents/ChatGPT/%E6%94%BE%E6%98%A0%E5%AE%A4/yingshi-studio/js/refine.js) 与 [css/refine.css](file:///Users/helena/Documents/ChatGPT/%E6%94%BE%E6%98%A0%E5%AE%A4/yingshi-studio/css/refine.css)：
  - 「无损画质精修」对**所有已完成视频与图片永久可用**（不灰显、不限 Flow），内嵌极简两档清晰度切换：**`2K`**（默认，极速高质）/ **`4K`**（母版交付）；
  - 「高阶模型重拍」保留为独立第 2 选项（Neon 多模态调优重拍 + 可选直出 2K/4K）；
  - 任务卡片直接展示真实分辨率与引擎徽标（如 `GPU 2K 无损精修` / `GPU 4K 无损精修`）和实时逐帧百分比进度。

### Phase 4：全链路真机验收与持续回归
- 在生产环境（`https://studio.withkeya.com/`）对以下 4 类真实素材跑完完整端到端精修，全部 `ffprobe` 校验分辨率/码率/原声音轨 + 抽帧 1:1 视觉验片：
  1. Flow 生成视频 -> 2K & 4K 无损精修
  2. Vertex / Gemini API 生成视频 -> 2K 无损精修（验证非 Flow 来源 100% 畅通）
  3. OpenAI / Vertex API 生成图片 -> 4K 保构图无损精修
  4. 高阶模型重拍（方案 A）-> Neon 调优 + 精修出片
- 补齐 `validate_refine.py` 自动化测试覆盖 GPU 精修任务领取、进度上报、断线重排与隔离；同步结果至 Notion 温层页 `4255804f-e023-8101-ac9f-e1c3fa33ad2b`。

---

## 四、关键文件路径速查
- 仓库根目录：`/Users/helena/Documents/ChatGPT/放映室/yingshi-studio`
- 当前线上版本：`clean66`（提交 `d09ed6d`）
- 精修核心模块：`refine.py`、`studio_routes.py`、`flow_worker.py`、`imgapi.py`、`js/refine.js`、`css/refine.css`、`validate_refine.py`
- VPS Colab 唤醒基建参考：`jiesong-vps:/opt/h3-studio/autowake/controller.py`、`jiesong-vps:/var/lib/h3-autowake/.config/colab-cli/token.json`
- 本机 Colab 工具参考：`/Users/helena/.ultra-kit/colab_oss_media.py`
- Notion 温层真源页：`4255804f-e023-8101-ac9f-e1c3fa33ad2b`
