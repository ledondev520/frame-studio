# 映室 · H3 视频工作台

输入创意并选择片长，由 Gemini 编排分镜，交给 H3 GPU 工作端渲染、拼接和回传。

生产服务器通过既有部署定时器跟踪 GitHub `main`；合并后执行校验、切换版本并检查健康状态。

## 从哪里修改

| 文件 | 用途 |
| --- | --- |
| `index.html`、`css/*.css`、`js/*.js`、`app.js` | 零构建前端页面、按域拆分的样式与交互模块、时长选择、作品库与预览播放 |
| `director.py`、`h3_guidance.py` | Gemini 调用、导演提示词、分镜输出与校验 |
| `server.py` | HTTP API、SQLite、任务状态、设备绑定 |
| `sampling.py` | 采样设置 |
| `colab-worker.py`、`h3_bf16.py` | GPU 渲染、精度、声音和拼接 |
| `shot_tasks.py`、`shot_relay.py`、`fleet.py` | 分镜分发、片段传输、工作端池 |
| `flow_worker.py`、`imgapi.py`、`refs.py` | Google Flow 渲染进程、图片 API 回退（Gemini / OpenAI）、参考图上传 |
| `autowake/` | 可选的 Colab 自动唤醒控制器 |
| `route.conf`、`h3-studio.service` | 现有 Nginx 路由和 systemd 示例 |

修改工作端后，用 `python3 build_workers.py` 重新生成两个 Colab 笔记本。`autowake/build_worker.py` 用来更新自动唤醒工作端的派生脚本。

## 本地启动页面和后端

Web 后端使用 Python 标准库。GPU 工作端有自己的依赖安装步骤，见 Colab 笔记本；不要在普通开发机直接运行 `colab-worker.py`。

```bash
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

打开 `http://127.0.0.1:18763/` 查看页面；`/api/health` 用于健康检查。生产会话 cookie 使用 `/h3-studio/` 路径，需要设备绑定等完整流程时，应按 `route.conf` 配置该路径的反向代理。

实际生成还需要：

- 在 `/etc/h3-studio/gcp-project`（或环境变量 `H3_GCP_PROJECT`）中配置 Vertex 项目 ID，并在 `STUDIO_KEYS/vertex-api-key` 中保存凭证（兼容直接修改 `director.py`）。密钥只供后端读取。
- 按实际站点配置 `STUDIO_ORIGIN`、Nginx 和工作端中的 `BASE`。源码保留了原站点的公开域名，复用时请改为自己的域名。
- 使用具有足够显存、模型访问权限及配额的 GPU，运行 `colab-worker.ipynb`（量化）或 `colab-worker-bf16.ipynb`（原始 BF16），完成设备配对。
- 自动唤醒是可选部署组件，需要单独配置 `google-auth`、`colab_cli`、OAuth 登录及其运行环境；Colab 配额项目 ID 可保存在 `/etc/h3-studio/colab-project`（或 `H3_COLAB_PROJECT`）。仓库不包含这些登录数据。
- 若需让线上服务器自动跟踪 `main` 分支无损热更，可在服务器上运行一次 `sudo bash deploy/install.sh`：脚本会自动保留现有 GCP 项目配置、在切换 `/opt/h3-studio/current` 软链前执行本地校验并等待编排中任务完成，若健康检查未通过则自动回滚。

没有附带数据库、用户任务、视频、模型权重、API 密钥、OAuth token 或私有部署脚本。不要将这些文件提交到仓库。

## 验证

以下测试使用临时 SQLite，不分配 GPU、不调用付费模型：

```bash
python3 validate_previews.py # 需要本机 ffmpeg / ffprobe（libx264、AAC）
python3 validate_pool.py
python3 validate_scale.py
python3 validate_multiuser.py
python3 validate_worker_loop.py
python3 validate_flow.py   # 假 gflow，不登录、不扣 Flow 额度
python3 validate_filesize.py
for f in app.js admin.js theme.js js/*.js; do node --check "$f"; done
# 片段中转测试需要提供一段很小的测试 MP4：
python3 validate_relay.py /path/to/small-test.mp4
```

## 来源

仓库的起始快照来自 release `sampling-b0f687dbe207`；后续扩容、续跑与连续接单修复见 Git 历史。两个 Google Cloud 项目 ID 在公开源码中使用占位符，部署时须保留自己的真实配置。

`vendor/minimax-h3` 是已有的官方提示词资料快照，来源和固定提交见 [UPSTREAM.md](vendor/minimax-h3/UPSTREAM.md)。第三方资料、模型和依赖仍适用各自许可。本次公开源码未另行授予开源许可证。

## Colab MCP 自动启动

提交图片或视频任务后，现有自动调度器通过 Google 官方 `https://colaboratory.googleapis.com/mcp` 调用 `list_runtimes`、`get_runtime`、`create_runtime` 和 `delete_runtime`，复用服务器私有 OAuth 登录及配额项目。无需每次打开 Colab 网页，也无需新增 API 密钥；GPU 型号、精度、模型、队列和回传流程沿用现有设置。

MCP 返回 JSON 或 SSE；失败时使用原 REST 请求恢复，创建保持相同 `runtimeId`、`requestId` 和规格，避免重复分配，并保留 Google 的额度错误原因。长时间工作仍通过现有 CLI/Jupyter 执行连接运行，持续连接恢复和断点续跑不变。MCP 不提供额外 GPU 配额，不保证库存，也不消除模型下载和加载时间。`python3 validate_colab_mcp.py` 验证协议、运行时复用、创建、释放及失败恢复，不分配真实 GPU。

### Colab 内的 ComfyUI 视频工作流

重型视频直接进入 Colab GPU 队列。量化视频由固定版本的 ComfyUI 执行 H3 节点工作流，服务只监听运行时内部回环地址；BF16 视频继续使用原有 Diffusers 路径。提示词、首帧续拍、模型精度、采样和音画拼接沿用任务设置，同一工作端连续接单时复用 ComfyUI 和模型。

每个 ComfyUI 分镜在提交前先持久保存 UUID，并以相同 ID 提交。响应丢失后只查询、接回原队列或历史结果，避免重复生成。查询错误保留 HTTP 状态，由原租约重连机制恢复；队列与历史都连续三次找不到任务时停止等待并保留标记及已完成片段，不盲目重新提交。由于 ComfyUI 本身不对同 ID 提交去重，无法确认的提交需核对或通过映室新建重试任务。`python3 validate_comfy_workflow.py` 验证响应丢失、旧记录兼容、任务消失、执行失败及查询竞态，不加载模型。

## 断点恢复

每个完成镜头在进入下一镜前上传到 VPS 私有 `shot-checkpoints/`，以任务渲染计划和 SHA-256 校验。换卡或租约过期后先恢复已完成镜头，再生成缺失部分；中转票据清理不再删除持久片段。修改分镜、精度或画质会使旧计划的片段失效。仍未完成的采样步不会跨机器恢复。

自动工作端在 Colab 内核中运行实际任务，避免启动器提前返回导致内核空闲。运行时仍可能被平台回收，故片段备份是必要保障。`validate_resume.py` 验证失联、清理、跨租约恢复及只渲染缺失镜头；`validate_launch.py` 验证启动器不会早于实际工作返回。

约 100 秒未收到工作端心跳后，自动调度会检查原运行时。Colab 确认 404 时立即撤销旧租约、将受影响任务重新排队并按需求补卡，不再等满十分钟；副卡未完成的镜头也会重新开放领取。网络超时和临时服务错误继续重连，不视为运行时被回收。运行时仍在但工作端停止时会尝试重新启动，忙碌内核不强行打断。页面显示自动恢复及换卡准备状态；已完成镜头继续复用，未完成采样仍需重算。

## 多人并发容量

自动 GPU 池最多 16 个槽位（`fleet.MAX_CARDS`），依次申请 A100、G4、H100，不回退到 L4/T4。16 是软件上限，不是 Google 对可用卡数的承诺。只按需求补卡，不接管其他会话；队列清空后，闲置约 10 分钟释放自动申请的卡。

全站最多 320 个编排中、排队或运行任务；每位访客最多 10 个未完成任务；同一 IP 每小时最多 600 次新提交，支持多人共用网络。空闲执行端优先领取匹配的新视频，没有匹配的新视频时才协助独立镜头；同片仍最多一主五副。

显卡租约失效后保留已完成片段并重新排队，不因累计三次断线直接作废；模型实际报错仍按失败处理。没有每日算力预算或任务完成次数限制，有需求就持续使用已获批算力；库存、账号额度或付费单元不足时任务保存并重试。`validate_multiuser.py` 验证十用户、32 路领取、身份隔离、机型准入、断线重排及队列边界；`autowake/check.py` 以模拟云端验证 32 个申请槽，不消耗算力。

短暂断网、429 和服务端暂时错误时，主卡带原租约重连，副卡保留原分镜票据；无需等待租约超时即可续跑，完成后继续领取下一条。实际渲染错误仍标为失败，不做无休止重算。

## 在线预览与高清下载

原片上传并校验后即保存，下载和续拍始终读取原片。Web 服务另用 FFmpeg 在 CPU 上串行生成轻量预览，不重新调用模型；启动后也会补齐已有成片。需安装 `ffmpeg` / `ffprobe` 并启用 libx264、AAC 编码器。

预览按原画幅缩至 1280×720 或 720×1280 以内（不放大），使用 H.264 CRF 26、最高目标码率 2.5 Mbps、AAC 96 kbps、每 2 秒关键帧和 faststart；压缩结果更大时保留原文件大小。限制两条编码线程、降低进程优先级，单次超时 15 分钟，失败至少等 5 分钟再试。预览临时文件验证后原子发布，原片从不覆盖；服务重启可继续补齐。

`/api/preview/<id>` 与原片接口共享鉴权、Range 和 HEAD；仅私有缓存且每次复验权限。准备中或失败会显示状态，并始终提供高清原片下载。`validate_previews.py` 验证真实转码、新上传与旧片补齐、失败重试、原片完整性和权限隔离。

## 商业创意发散、引擎选择与一体化创作台
创作台支持两种自然衔接的用法：直接输入创意选引擎出图/出片，或投喂「客户需求文字 + 产品/参考图」让多模态 Gemini 先做避坑诊断并**发散 3–4 个意想不到的商业破局方向**。每个方向卡支持**无限顺着往下拓子方向**、**卡片内生成视觉概念图**、**点任意概念帧一键图生视频拉动动态样片**，并可**一键导出干净的「甲方提案 HTML 页」**（内联概念图 + 可播放样片链接，隐藏底层提示词）。全部历史项目自动保存在浏览器 `IndexedDB` / `localStorage`，免登录注册。
页面支持自由选择生成引擎，默认均为「自动」：
**图片**：Gemini 4 Hydrogen（LOW）扩写中文画面设计及英文提示词（保留原语言可见文字；视频导演仍使用 Argon），支持在页面选择「自动 / Flow / Gemini API / OpenAI」。选「自动」时依次尝试（同一提示词、同一参考图）：① **Google Flow · Nano Banana 2.1**（`gflow image t2i`；带参考图时 `gflow image i2i`，0 积分）→ ② **Gemini API 图像**（`gemini-nano-banana-2.1`，密钥取自 `/root/.gemini.env` 的 `GEMINI_API_KEY`，由 systemd `EnvironmentFile` 读入，服务用户不接触文件、不写日志、不进任务记录）→ ③ **OpenAI GPT Image 2.6 Sunburst**（API 模型号 `gpt-image-2.6-sunburst`，取自 OpenAI 模型页，可用 `H3_OPENAI_IMAGE_MODEL` 改）。两把密钥都在 `/root/.openai.env`（root 600，同样由 systemd `EnvironmentFile` 读入）：主密钥 `H3_OPENAI_API_KEY` 先用，遇到 401/403/429/额度不足时同一请求改用备用密钥 `H3_OPENAI_API_KEY_2`；任务状态只记录 `primary` 或 `secondary`，从不记录密钥本身。都未设置则跳过，任务里记录“OpenAI 回退未配置”。任务状态（`message`/`gpu`/`note`）记录实际出图的渲染端。默认横图 4:3，另有竖图 3:4 与方幅 1:1。图片不再使用 GPU。
**视频**：支持在页面选择「自动 / Flow / Gemini API / H3 GPU」。选「自动」（默认，无需登录）时依次尝试：① **Google Flow · Omni 1.2 Flash** → ② Flow 未登录、超额度上限或确认技术性失败时自动切换 **Gemini 视频 API**（`gemini-omni-1.2-flash`）→ ③ API 未配置或明确返回错误时，普通无参考图视频自动回退 **H3 Colab GPU**（指定 `Flow` 或 `Gemini API` 时则不回退其他引擎；续拍固定走 H3 GPU）。已出片的保存错误按媒体编号取回；提交结果不明（如超时中断）时停止并提示核对，避免重复生成。总时长 10–120 秒（5 秒一档；自定义分镜支持 3–120 秒），导演按 10/15 秒分段（一段一次 Flow 生成），默认优先 10 秒（前 10 秒 3 积分/秒，11–15 秒 6 积分/秒；10 秒=30、15 秒=60，120 秒最省 12×10=360 积分），提交后任务卡显示预计积分。`H3_FLOW_RESOLUTION`（默认 `720p`）是积分估算的前提。
**无缝衔接**：Flow 计划不使用硬切，每段逐字重述同一批人物外貌、场景、光线与声音，并以上一段末帧作为下一段首帧（图生视频）；若某镜绑定了专属参考图，则该镜优先从其绑定参考图起拍；`media.stitch` 去掉重复首帧、统一尺寸/帧率/音轨并做 10 ms 音频淡入淡出；`media.join_report` 逐个接缝比较前后帧与全片自身运动基线，发现跳变会写入任务状态。
**参考图**：无需登录即可上传或从已有图片作品一键转为参考图（`/api/refs/from-job`）。视频可上传首帧图（`i2v`）或最多 7 张人物/物体/风格参考图（`r2v`，Gemini API 最多 6 张）；图片可上传最多 4 张参考图并用文字写修改要求（`i2i`，无参考图仍为 `t2i`）。带参考图的任务不支持 H3 GPU（不会静默丢弃参考图回退 GPU）。上传文件存于 `/var/lib/h3-studio/refs`（0600，30 天清理）。
Flow 通过独立进程 `flow_worker.py`（systemd 单元 `deploy/h3-flow.service`）调用非官方 CLI `gflow-cli` 驱动 Flow 网页，消耗站主自己的 Flow 额度；Gemini 视频 API 使用工作进程已有的 GEMINI_API_KEY。每镜用 `--max-credits` 设上限（默认 100，超过即拒绝且不扣费），每镜完成即写入断点，进程崩溃后不会重复计费。
配置（环境变量，不是用户选项）：`H3_FLOW_MODEL`（默认 `omni-1.2-flash`）、`H3_FLOW_IMAGE_MODEL`（默认 `nano2.1`）、`H3_FLOW_MAX_CREDITS_PER_CLIP`、`H3_FLOW_PROFILE`（默认 `studio`）、`H3_FLOW_HOME`（持久登录目录，默认 `/var/lib/h3-flow`）。
**一次性安装与登录**（只需真人登录一次；页面没有任何登录步骤）：
1. 服务器安装（幂等，不动网页服务）：`/opt/h3-studio/current/deploy/install-flow.sh`。它会装 gflow-cli、Playwright 自带的 Chromium（`/opt/h3-studio/flow-browsers`）和 `h3-flow` 服务；登录前 Flow 不会被页面使用，视频照常走 GPU。
2. 在站主的 Mac 上用 **internal**（Playwright 自带 Chromium）登录。真 Chrome 的 cookie 用本机系统密钥加密，复制到 Linux 无法解密，internal 的可以。版本必须与服务器一致（Chromium 149；服务器拒绝打开更新版 Chromium 写入的 profile，exit 11）：
   ```bash
   uv tool install gflow-cli==0.105.0
   GFLOW_CLI_HOME=$HOME/gflow-h3 gflow auth login --browser internal --profile studio   # 弹出浏览器，真人完成 Google 登录；完成后自动关闭
   ```
3. 把 profile 目录复制到服务器的 `H3_FLOW_HOME`（`/var/lib/h3-flow`）。profile 名固定为 `studio`（`H3_FLOW_PROFILE`），目录是 `profile_studio`；`Singleton*` 是 Chromium 的占用锁（含 Mac 主机名），不要带上：
   ```bash
   COPYFILE_DISABLE=1 tar -C $HOME/gflow-h3 --exclude='Singleton*' -czf - profile_studio | ssh root@<服务器> \
     'systemctl stop h3-flow 2>/dev/null; mkdir -p /var/lib/h3-flow && rm -rf /var/lib/h3-flow/profile_studio && tar -C /var/lib/h3-flow -xzf - && chown -R h3-studio:h3-studio /var/lib/h3-flow && chmod -R go-rwx /var/lib/h3-flow && systemctl start h3-flow'
   ```
4. 在服务器上验证（以服务用户运行，期望 `cookies_present: True`）：`cd / && runuser -u h3-studio -- env GFLOW_CLI_HOME=/var/lib/h3-flow /opt/h3-studio/flow-venv/bin/gflow auth status --profile studio`。约 30 秒内 `/api/health` 的 `flow` 变为 `ok`，Flow 自动启用；之后会话由服务端用 `gflow auth renew` 保活。
   gflow 文档提示：跨机器复用 profile 可能因设备指纹不一致被 Google 判为可疑；若出现，改在服务器上直接登录（备选，需要 X11 转发）：`ssh -X root@<服务器> 'cd /opt/h3-studio/current && python3 flow_worker.py login'`，它同样使用 `--browser internal`。
健康：`/api/health` 的 `flow` 字段为 `off`（无 Flow 进程）、`offline`、`signed-out`、`ok`，仅供运维。免费报价检查：`python3 flow_worker.py quote 8 [t2v|i2v|r2v]`（`--max-credits 0`，不生成、不扣费）。验证：`python3 validate_flow.py`（假 gflow）与 `python3 validate_images.py`。

## 冷启动与模型缓存

视频 GPU 显示执行端实测的启动环境、下载权重、复用本机权重与加载模型阶段。准备回报不算可接单心跳，不会提前领取任务。权重进度按本机已完整写入且大小符合清单的文件统计，显示已就绪 GB、总 GB、文件数及本次复用量；临时下载文件不计入，文件完成前数字可能保持不变。环境启动和模型加载不显示推算百分比。超过 90 秒没有准备回报时明确标注最后一次实测，避免将停滞包装成持续加载。

同一运行时连续接单复用本机权重。重启进程但保留本机文件时跳过完整文件下载，重新加载模型。Colab 运行时被回收后，其临时磁盘缓存可能消失，新机器仍需要传输权重。量化视频约 40GB 权重先使用快速模型源，源不可用时再从私有 Drive 缓存恢复。Drive 备份不会自动成为新 GPU 的本机缓存。

GPU 准备从分镜编排阶段开始，空闲执行端优先复用；视频申请顺序为 A100 → G4 → H100。空闲十分钟回收保留，不设置全天占卡，也不以循环计算模拟使用。页面分别显示在线、已分配准备中、申请中和 Google 活动运行时限制。

当前量化视频的四个固定权重文件约 40GB，以原仓库 revision 的 SHA-256 校验后保存至私有 Google Drive。缓存索引保存在 `/var/lib/h3-autowake/model-cache-drive.json`，只有 size、sha256 和 Drive 校验结果吻合的文件才发布。Google 凭据留在服务器，已配对执行端通过认证接口流式读取；服务器不落地整套模型。换卡仍需要网络传输和加载，持久缓存不等于零冷启动。

自动工作端先复用完整的本机文件；新机器采用两路并行直连固定版本的模型源，避免把大模型经过 VPS 中转而拖慢启动。原始来源不可用时读取私有持久缓存，支持断点续传，校验完整后原子替换本机文件。当前 BF16 与 Turbo LoRA 仍使用既有下载路径，未宣称其已被缓存。公网无匿名缓存下载入口，也不公开云盘分享权限。

`python3 validate_model_cache.py` 验证鉴权、断点恢复、SHA-256、损坏保护与未发布缓存回退。

图片和视频由两个独立编排循环处理，各自按提交顺序取任务，互不等待对方的模型输出；同类型仍顺序编排。两者均通过 SSE 接收模型输出、持续保存部分文本，前端沿用约 650ms 的编排进度读取；图片先展示中文画面设计，再逐步展开英文生图提示词。只有完整输出通过校验后才进入 GPU 队列。验证：`python3 validate_planning.py`。
