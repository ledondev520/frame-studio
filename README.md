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
  FLOW -- "自动视频溢出" --> CLOUD["视频接口池"]
  API -- "图片专用模式" --> IMAGE["OpenAI → Gemini Nano Banana 3"]
  IMAGE --> MEDIA
  API --> COLAB["Colab A100/H100 GPU\n(H3 BF16 + 2K/4K 精修)"]
  FLOW & CLOUD & COLAB --> MEDIA["FFmpeg 拼片 + AVIF/WebP"] --> UI
```

## GCP & Colab 权益用法

| 权益通道 | 跑什么 | 配置入口 | 参考消耗 |
| :--- | :--- | :--- | :--- |
| **GCP `$100/月` 抵扣金** | Vertex AI 创意发散、`Nano Banana 2.1` 生图、`Omni 1.2 Flash` 视频溢出（双项目 429 自动切换） | `STUDIO_KEYS/vertex-pool.json` | 视频约 `$0.07/秒`；生图约 `$0.034–0.067/张` |
| **Colab Pro+ / Ultra GPU** | 无头 A100/H100 跑开源 MiniMax H3 BF16 与 2K/4K 精修，`autowake/` 按需唤醒、空闲自动回收 | `colab-worker-bf16.ipynb` + `STUDIO_KEYS/colab-project` | 仅任务期消耗 Compute Units |
| **Google Flow 积分池**（可选） | 单账号默认每小时 8 次，间隔 180 秒，风控时冷却 40–60 分钟 | `flow_worker.py` / `H3_FLOW_*` | 指定 Flow 只用会员通道，自动模式可按配置转 API |
| **OpenAI Image API**（可选） | 主备双 Key 按账单重置日自动轮换，快速概念图与语音转写 | `H3_OPENAI_API_KEY(_2)` | 按量兜底 |

> 密钥与多项目池放在 `STUDIO_KEYS`（默认 `/etc/h3-studio` 或 `./data/secrets`，权限 `0600`），不入 Git。

## 按素材选择生成渠道

在网页服务和生成服务都升级后，检查 `/api/health` 的 `image_api` 和 `banana3`，确认生图接口和备选通道已配置。两者只检查工位配置，不保证额度。需要将 Flow A、B 留给视频时，在共享数据目录 `STUDIO_DATA` 创建空文件 `image-api-only`，再检查 `image_api_only` 已为真。移走该标记可恢复旧的自动分流。切换只影响新单，已创建任务和相同请求的回读保留原通道。

- 网页和各会话的文生图、带参考图生图和图片精修重绘在独立接口队列执行。发图用 `ultra-media image` 或 `feimu-flow image` 默认的 `--engine auto`，视频使用 `--engine flow`。新客户端可指定 `image-api` 请求该策略，服务未升级时拒收。会员专用生图和旧会员单的原路重试不自动转付费。无损超分仍用原有 GPU 路径。
- 图片优先用 OpenAI GPT Image 2.6 Sunburst。未配置或明确因凭据、模型访问或额度无法接单时，用 Gemini API 的 `gemini-nano-banana-3`。两家均不可用时保留失败记录。超时、服务端错误、内容拒绝、空结果、保存失败或回执不明均不跨通道重投。只需一张图，参考图按原序传入。自动生图不使用 Vertex AI，也不回落到浏览器。模型访问权与付费余额需分开核对。
- 旧模式的 `H3_TEXT_IMAGE_VERTEX_ONLY=1` 在没有上述标记时生效，纯文字使用 Vertex AI，参考图使用会员 Flow。单独指定 `vertex` 的纯文字任务仍按原约定处理。

`H3_VERTEX_PROJECTS` 可限定允许使用的 Vertex 项目，`H3_GEMINI_SLOTS` 可限定允许使用的 Gemini 通道（`primary`、`key2` 等）。值用逗号分隔，未设置时沿用原配置，空值停用相应服务。两项均须在网页服务和生成服务同步设置。切换前先确认项目的实际结算归属和赠金。用 `/api/health` 查看分流开关与工位可用状态，用原任务的 `actual_provider` 与 `generation_usage` 确认实际生成渠道。

纯文字生图锁定 Vertex 时，项目明确返回 429 会跳过该项目的其他凭据。最终仍限流时，保留同一订单和渠道，延迟重试最多两次。超时、连接中断或 5xx 不自动重投。等待期间其他订单仍可领取。

图像和视频生成请求通过 `imgapi.open_post` 发送时，连接池遇到断线不会自行重发。上游可能已收到请求，只丢失了回执。核查原单后再决定如何处理。

## 发布期间的 HTTP 连接

系统服务通过 `FileDescriptorStoreMax=1` 保留本机 HTTP 监听端口。正常重启时，新连接排队等候下一版接手。已建立的连接不转交。已安装的服务可单独为 `h3-studio.service` 配置该选项，使用 `systemctl show h3-studio -p NFileDescriptorStore` 确认已保留一个监听端口。首次启用前应确认当前版本和回退版本都支持交接。直接运行 Python 仍可正常启动。

## Ego Lite 双工位和异常接管（可选）

服务启动后，两路视频工位先等同一账号的积分余额读回，再领取需要积分的任务。等待期间不创建项目、不消耗订单尝试次数。零积分图片不受此检查影响。提交前仍须分别确认报价、可用余额和唯一授权。

设置生成服务的 `H3_FLOW_EGO_PROFILE` 指向本机已验证的同一会员配置。保留工作台所有者的原有通道。不要在仓库放账号、连接地址或凭据。

访客视频可单独启用。先更新网页服务、生成服务和两条常驻连接，确认生成服务心跳中 `guest_video` 为真，A、B 已上报页面状态。再在共享数据目录 `STUDIO_DATA` 创建空文件 `guest-flow-only`，检查 `/api/health` 的 `guest_flow_only` 为真。

- 访客从直接生成、分镜、续拍或视频重拍提交的新单只排入 A、B。默认沿用提交的提示词和分镜，长视频在本地拆镜，续拍读取本人原片的末帧并追加新片段。重拍复用原分镜。提交不调用付费视频接口、自动编排、自动改写或自动质检。图片、单独发起的创意工具和无损超分仍沿用各自通道。
- 访客仅可提交自己持有的参考素材。结果保存在发起访客的作品库。服务器按订单核对访客和工位，不转发访客身份。会员积分和并发与所有者共享，原有报价、授权、频率和访客队列限制继续生效。
- 工位忙或离线时保留队列。已经提交但结果不明的任务停在原单核对。禁用时移走标记，只影响新单，旧单和同一请求的回读保持原通道。运行 `python3 validate_guest_video.py` 可用隔离数据和模拟工位验证，不发起真实生成。

- 启用双工位前将 [Mac 客户端](deploy/feimu_ego.py) 和 [网页脚本](deploy/feimu_flow.js) 同步到专岗，检查唤醒任务能按每个交接单号独立运行。生成服务启动时设置 `H3_FLOW_EGO_WORKERS=2`，或在数据目录的 `flow-ego-workers` 文件中写入 `2`。环境变量优先。恢复单工位时设为 `1`，等在途任务完成、生成服务正常换版后生效。
- 两个工位共用同一个队列、账号、余额和限速。已启用的访客视频与所有者任务共同排队。每个工位固定使用自己的现成项目，每单只生成一份。两个工位可以同时准备素材和等待结果，服务器在授权点击前按账号错开时间。第三单排队。旧版未启用页面检查的网页接管超过四分钟无人领取，服务器仅撤回尚未领取且从未授权的单，留在原队列，十分钟后再尝试联系固定工位。投递状态不明时只查原单。
- 单工位模式下，服务器确认未提交的编辑器或驱动故障，以及剩余至少 `H3_FLOW_EGO_MIN_WAIT` 秒的本地限速（默认 30 秒）可以交给网页。正常短间隔留在原队列。
- 常驻 A、B 各按原页实时状态直接接单。历史失败卡和旧复查标记不占用新单，服务重启也不会从历史报错文字推断冷却。某页出现验证或拒绝时保留该单，禁止再次授权。另一页可继续处理独立订单。当前有效的账号冷却、报价、间隔和防重仍按原规则执行。
- 旧版无页面检查的工位仍需只读复查，复查中断时保留未尝试生成的原单。独立驱动收到 Google 拒绝后，只有明确未扣分且冷却前后核对通过，才允许原驱动继续。已有或可能已有消耗的超时任务只能取回原作。未确认、超额、登录或验证问题保留原记录，不转付费。
- 确认未生成后可立即手动重试，不自动重投。超时或没找到匹配作品本身不能解除防重。专岗须按[原项目核查步骤](deploy/flow-browser.md#确认未生成)确认未生成且没有在途任务。只有结果不明的同账号、同内容请求保留原来的 24 小时保护，核查结论逐单生效。指定 Flow 的参考图生图手动重试沿用原提示词、参考图次序和画幅，使用 Nano Banana 3。历史订单和回执仍显示原型号。
- 服务器保留原任务和租约。Mac 端用 [专岗说明](deploy/flow-browser.md) 和 [私有 SSH 客户端](deploy/feimu_ego.py) 领取。上传结果需核对账号、原作、文件摘要、画幅和时长，仍经原有生成工位保存与计量。客户端在返回任务含 `browser_handoff` 时应延长原号等待，不能重新创建任务。

在本机为浏览器专岗配置事件触发任务，过滤 `body.event=feimu.flow.handoff.v1` 并按 `body.delivery` 去重。将私有 T3 Relay 地址保存到服务器密钥目录的 `flow-ego-hook`。通知仅用于唤醒，不能凭通知授权或取件。SSH 客户端通过已有主机别名访问服务用户的 `flow_bridge.py`，不开放公网接管接口。取消配置前先排空在途，删除生成服务的专用环境变量即可关闭接管。用 `python3 validate_flow_handoff.py` 离线验证。

### Mac 常驻领单

Flow 会把历史失败提示放在没有缩略图和播放器的视频卡内。保活、接单和取片时，脚本只从媒体列表排除画本网格内明确显示失败且没有媒体和生成进度的空卡。失败提示仍独立核对，提交后新增的失败卡、验证或限制照常停单。其他缺编号的媒体、重复编号和在途任务仍须核实。

#### 常驻页维护

先更新服务端和 Mac 客户端，把 [画本维护脚本](deploy/feimu_project.js) 与下方三个脚本放在同一私有目录，执行一次 `feimu-ego install-projects`。独立的 macOS 用户任务 `local.feimu.ego.projects` 每 30 秒检查本机待办。两个工位正常接单且没有维护请求时不访问网络或浏览器。运行 `python3 validate_ego_project.py` 可离线验证。

纯文字视频在填词后停单或转交人工，过期后可能留下一段草稿。维护任务只核对暂停接单工位最后一次记录的文字。服务器必须确认原单已结束、从未授权生成、无产物且当前工位没有在途请求。随后在原账号、画本、标签和原页面上两次核对内容，确认没有附件、首尾帧、验证或接管，才点击一次「清除提示」。编辑器分段产生的双换行按实际段落核对，保留手工增加的空行和其他改动。清除后读回空输入框，下一次就绪检查通过后恢复接单。原单目录的 `clear-text.once` 只记录点击尝试，不能当成已清空的凭据。日常保活依旧只读。

只有常驻工位提交视频后新增、提示词匹配且明确显示异常活动和退款的失败卡会暂停该工位。专岗仍在原页核单。服务器确认原单终止、该工位离线、账号正常且没有待核或冷却后，维护程序在原标签复核同一失败卡、账号和空闲状态。只新建一次空画本，核实普通输入框后原子更新该工位。原单不重投，旧画本和作品保留。新画本只接后续独立订单，仍受原有账号限速和防重规则约束。

遇到验证、草稿、接管、回执不明或新画本首次交回前再次发生异常时，保留现场。私有目录的 `project-N.review` 表示需要核查，`project-N.pending` 保持该工位暂停接单。核查原单目录的 `project.before`、`create.once` 和 `project.switched`，分别对应原配置备份、新建尝试和绑定成功。不能凭新建尝试判定成功或重复新建。

#### 常驻工位安装与核对

单工位实测只用于所有者的私有归档视频单。在会员专用入口指定 Flow，使用 `feimu-probe-B-` 或 `feimu-probe-A-` 加 32 位小写十六进制随机数作为原请求号。只有对应的常驻画本就绪时才会领取，仍需核对报价、间隔和唯一授权。实测会消耗会员积分，查状态只读原单。访客请求和普通订单仍由双工位共享调度。

将 [附件核对脚本](deploy/feimu_inputs.js)、[媒体列表脚本](deploy/feimu_gallery.js) 与 [网页脚本](deploy/feimu_flow.js) 一起放到本机私有目录 `~/.local/share/feimu-ego/`。最后更新网页脚本。每个工位只保留一份自己的临时输入标记。上传后按唯一文件名、媒体编号和输入槽缩略图核对。确认原单尚未授权且内容未被改动时，准备失败或下次接单前可自动清理该单的编辑器残留。其他草稿、画本原件与有在途生成的页面均保留。

服务端与客户端更新后，两名固定浏览器专岗分别执行 `feimu-ego install-worker 1` 与 `feimu-ego install-worker 2`。每个工位由用户会话的 launchd 托管，登录后自动启动。保持两条独立的私有 SSH 连接，空闲时等待本机套接字消息。登录会话退出、Mac 睡眠或网络断开期间不能保证实时领单。断线后自动重连。检查本机客户端数据目录的 `worker-1.json`、`worker-2.json` 和服务端的对应监听状态，确认两个进程均已就绪。

双工位按各自当前绑定的项目接单。在本机私有的 `~/.local/share/feimu-ego/profile.json` 中，保留原账号和浏览器配置，增加 `projects` 对象，键 `1`、`2` 各含经核实的标签名 `label` 和对应项目编号 `project`，两项必须不同。配置仅本人可读写，不提交仓库。分别运行 `feimu-ego warm-page 1`、`feimu-ego warm-page 2` 只读核对原页。缺少绑定、标签错位、用户接管或有草稿时保留现场，不另开页面。

在原页面核实后，由固定专岗执行一次 `feimu-ego install-keepalive`。独立的 macOS 用户任务 `local.feimu.ego.keepalive` 在加载时及此后每 10 分钟各检查一次 A、B。只对空闲且绑定相符的标签取本地只读快照，随即丢弃。不调用生成服务，不唤醒模型，不刷新、点击或切换页面。浏览器退出、接管、验证、草稿或工位忙时跳过，缺失的页面不自动重建。电脑休眠和用户退出登录期间无法保证常驻。

可用 `launchctl print gui/$(id -u)/local.feimu.ego.keepalive` 检查定时任务。在本机私有目录 `~/.local/share/feimu-ego/keepalive.json` 保留最近 288 轮的时间、工位状态、浏览器空间编号与页面启动时间。启用重启恢复时，双页检查通过后还会记录浏览器进程、启动时间与绑定摘要。此任务与两个领单进程独立。

**浏览器重启恢复**由独立的画本维护进程处理。先部署服务端和 Mac 客户端，将 [空间恢复脚本](deploy/feimu_spaces.js) 安装到上述私有目录，在确认两页正常后用 `(umask 077 && touch ~/.local/share/feimu-ego/spaces.enabled)` 开启。下一次双页保活通过后生效。移除该标记可停用。仅在重启前最近一次检查双页正常、浏览器进程已更换、原绑定未变、两个空间都缺失、服务器确认无在途任务或限制时恢复。只新建两个同名浏览器空间，初始标签分别打开原画本。每次重启最多尝试一次，遇登录验证、异常页面或用户接管立即停下。现有空间不动，不主动启动浏览器，不重跑原单。接单状态仍由常驻监听各自核实。

连接重建期间保活仍按原周期运行。空闲工位连接后核对绑定页，正常时约每 5 分钟复查，异常时约每分钟复查。每次领单前再做一次实时核对。发现缺页、验证或未知草稿时暂停该工位，尝试通过 Mac 本地通知提醒。连接连续中断超过 90 秒也会发出本地提醒。期间不会创建页面、修改登录状态或清理草稿。

新版监听器首次联机后启用双向心跳。服务端每 15 秒询问状态，空闲连接没有应答会释放工位锁，50 秒未更新的空闲工位不再参与分配。健康接口的 `flow_pages` 显示可用和正在处理任务的页面总数，未启用页面检查时为 `null`。两页都不可用时，专用 Flow 通道显示离线。未领取且未授权的单遇到缺页留在原队列，允许另一可用工位领取。已领取后的人工协助仍走同一单。升级先发布服务端，再在两个本机工位空闲时分别加载新客户端。

Flow 视频使用 Omni 1.2 Flash。仅在仍允许会员生图的旧模式下，Flow 图片固定使用 Nano Banana 3。新建 Flow 图片、手动重试和图片精修重绘均在入队前固定图片型号，旧客户端传来的型号和旧环境变量不能覆盖。工位收到型号不符的未授权旧单时停止，不重提已结束的订单。单独的 Vertex 纯文字生图和无损超分不走这条生成路径。

生成前记录历史媒体及本单上传的参考图，交回时只认出现的唯一新作品，核对原件编号、提示、型号和规格。成功后原标签停留在同一项目，异常按[专岗说明](deploy/flow-browser.md)处理。

旧视频卡可能只显示播放器。播放器已解码、同源媒体地址一致且有下载和复用提示控件时，脚本可用该地址中的媒体标识排除旧作品。只显示播放器的卡片不能作为新成品交付。缺少编号、缩略图未加载和真实生成占位分别记录。媒体身份不明、编号重复或仍在生成时保留现场。

已启用页面检查的双工位仅在本机核对原页后领单。收到缺页报告时立即撤回尚未领取的交接单，超过 65 秒无人领取时也会重新核对并撤回未授权的交接单。原任务留在队列。只有未启用页面检查的旧版工位才在没有监听进程或通知后六秒未领取时直接唤醒专岗。

脚本不能处理已领任务时，仅交接同一单给固定专岗。断线或授权结果不明时不得再次点击。更新常驻客户端需先排空在途并在登录会话中逐一重载两个用户服务。启用监测后，即使移除本机监听器，服务器仍要求页面通过检查，不会自动切回旧版领取方式。运行 `python3 validate_flow_dispatch.py` 验证领取、断线、并发与交接。

## 将成品交回原 T3 会话

在运行 T3 桌面端的 Mac 上，使用 Python 3.11 或更高版本运行 `python3 -B deploy/install_feimu_returns.py`。安装器备份现有的 `~/.ultra-kit/feimu_flow.py`，接入命令行和 Python 共用的提交入口，注册登录时运行的 `local.feimu.returns`。发单时从 T3 提供的 `T3CODE_THREAD_ID` 记录原会话。服务器只接收随机回传码，私有任务和回传码在同一事务保存。普通网页和缺少来源的调用不推测收件人。

补跑图片用原单的 `retry_image`，其他原样补跑传 `resume_of` 和新的请求号，也兼容 `feimu-resume-<原任务号>`。仅在原任务失败且输入核对一致时沿用回传关系。既有生成、计费和防重检查照常生效。回传程序不会创建生成任务。

每 30 秒检查到期记录。成品按任务独立保存在 `~/Movies/飞幕回传/`，核对原件摘要并对视频做本机检查。原会话忙或等待本人答复时延后。Mac 后台直接将成品交给原会话。空队列、正常收件、已送达和等待处理都不会唤醒管理会话。已归档的原会话会临时恢复，回读收件消息后仅在本轮仍是最后一轮且已空闲时恢复原来的收尾和归档状态。

收尾与归档操作复用 T3 Code Beta 0.1.17 自带的命令行会话组件，适配文件为 `deploy/feimu_return_tools.js`。升级桌面端后需核对组件版本。组件不兼容、目标不符或回执异常时保留记录，使用原有专用唤醒地址通知管理会话核查。地址存放在 `~/.local/share/feimu-returns/relay`，仅本人可读写。唤醒不包含成品或会话信息，收件目标只取自本机记录。

收到 HTTP 202 和投递编号后，同一段未解除的异常不反复提醒。`~/.local/share/feimu-returns/relay-status.json` 记录最近一次通知的时间、脱敏结果和重试时间。通知失败时只重试唤醒，间隔从 1 分钟递增至最多 5 分钟。

只有原会话实际消息内的成品路径和回传标记都匹配才记为送达。回执不明时只核对原消息，不重复发送。Mac 睡眠或 T3 离线时保留记录，恢复后接续。运行 `python3 ~/.ultra-kit/feimu_return.py status` 核对进度，`verify` 只核对已发出的回执。`python3 validate_returns.py` 在隔离环境验证这些行为。

## Flow 网页驱动

双工位只在已关闭 Flow 智能体的普通输入框工作。设置面板中选图片或视频，首尾帧视频选「帧」，文生和参考图视频选「素材」。智能体开关缺失、开启或出现指令标签时保留原页，禁止自动切换。只有未绑定常驻项目的临时新版编辑器使用斜杠指令。选好模式后读取页面积分，绑定媒体和提示后再检查一次，点击前复核。模式、模型、单份数量或报价不符时停止。扣分状态不明时查原任务和用量，禁止重新创建。

`deploy/install-flow.sh` 将登录与生成驱动分开安装。同一版本号可能包含不同的页面适配代码。已有工位可在发布前执行 `python3 flow_runtime.py --install "$(command -v uv)"` 安装指定修订，再用 `python3 flow_runtime.py` 校验。源码归档及关键模块均按 SHA-256 校验。更新基础环境不会覆盖生成驱动。

`python3 flow_worker.py quote 3 i2v` 只做本地估算。加 `--project <测试项目ID>` 可在原工位用户、浏览器挂载及登录配置下读两次页面报价，固定横屏、单份。使用已有的专用空白测试项目。读取器不上传图片、不输入创作提示、不调用生成命令，操作设置时拦截网络写请求。独立终端缺少服务的浏览器挂载时应回到原工位运行，勿修改目录权限。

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
