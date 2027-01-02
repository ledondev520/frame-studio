# 飞幕 Flow 双工位排障与自动修复手册

本手册记录 Mac 常驻 Ego Lite 双工位（`feimu-flow-A` / `feimu-flow-B`）遇到「异常活动」、工位离线、锁死或空间缺失时的**标准只读排查顺序、已固化的自动修复机制、零破坏人工恢复流程与实测验收方法**。

> 所有现场核对默认只读；未确认服务器无在途单和无未核回执前，严禁点击生成、重提订单、删除原画本或修改账号与订阅。

---

## 一、快速分诊：先查这 5 处只读证据

按顺序执行以下只读检查，通常 2 分钟内即可定位根因：

### 1. 本机工位状态与锁文件（`~/.local/share/feimu-ego/`）

```bash
ls -la ~/.local/share/feimu-ego/worker-*.json ~/.local/share/feimu-ego/project-* ~/.local/share/feimu-ego/draft-*.json 2>/dev/null
cat ~/.local/share/feimu-ego/worker-1.json; echo ""
cat ~/.local/share/feimu-ego/worker-2.json; echo ""
```

| 文件 / 状态 | 含义 | 下一步判断 |
| :--- | :--- | :--- |
| `state="ready", page="ok"` | 工位正常在线接单 | 无需干预 |
| `page="cooldown"` + `project-N.cooldown` | 刚完成自动换画本与整页重载，处于 5 分钟单工位冷却期 | 正常保护态，无需干预；到期后 60 秒内自动删除标记并恢复 `ready`，不影响另一工位 |
| `page="page-held"` + `project-N.pending`（无 `.review`） | 命中单页「异常活动」，等待专岗停单及每 30 秒一次的 `local.feimu.ego.projects` 自动切画本 | 先核服务器原单是否已 `stopped(restricted)`；正常会在 30–60 秒内自动切换并进入 `cooldown` |
| `page="page-held"` + `project-N.pending` + `project-N.review` | **已触发二次保护停工**（新画本首次交回前再次命中异常，或切换过程异常） | 按下方「三、双工位锁死 / 空间缺失的安全人工恢复 SOP」处理 |
| `page="page-missing"` | Ego Lite 中对应常驻空间缺失 | 检查浏览器是否重启或空间被关闭；注意：若同时存在 `project-N.pending`，`keepalive` 会优先报 `page-held`，需直接用 `listTaskSpaces()` 实查 |
| `page="auth"` / `page="restricted"` | 浏览器出现登录失效、人机验证或账号级限制横幅 | 保留现场，严禁绕过验证，交本人处理 |
| `state="reconnecting"` | SSH 隧道重连中（`kickstart` 重启后常出现 3–6 秒属正常） | 核 `launchctl list \| grep feimu` 与网络连通性 |

### 2. 最近工单流水与 `timeOrigin` 轨迹

排查连环「异常活动」时，优先核对最近 `work/<ticket>/` 目录中的 `fast.jsonl`、`click.once`、`project.event`、`project.switched`、`create.once`：

- 若 `project.event` 中 `origin` 长期未变（例如页面连开 4–12 小时以上）且**切完新画本后 `origin` 仍与旧单完全相同**，说明站内无刷新跳转沿用了已劣化的页面/reCAPTCHA 会话。
- 对比相邻两单 `click.once` 间隔与 `at - click.once`：在 1–4 秒内直接报 `restricted` 多为前端提交阶段风控（单页 reCAPTCHA 评分或双工位过密点击），而非后端渲染超时。

### 3. 服务端在途、冷却与页面状态（只读）

通过私有 SSH 别名检查线上只读状态（不修改库、不触发任务）：

```bash
ssh -T -o BatchMode=yes -o ConnectTimeout=8 "${FEIMU_EGO_HOST:-lax-vps}" \
  'runuser -u h3-studio -- /usr/bin/python3 -B -c "
import sys, sqlite3, json; sys.path.insert(0, \"/opt/h3-studio/current\")
import server, flow_pages
now = server.now()
print(\"health:\", server.flow_health(), \"pages:\", flow_pages.status(server.DATA, now))
with server.ro_db() as c:
    print(\"active_handoffs:\", [dict(r) for r in c.execute(\"SELECT id,job,mode,reason,state,result FROM flow_handoffs WHERE state IN (\x27pending\x27,\x27claimed\x27,\x27armed\x27)\")])
    print(\"active_jobs:\", [dict(r) for r in c.execute(\"SELECT id,state,wid,engine FROM jobs WHERE renderer=\x27flow\x27 AND state NOT IN (\x27done\x27,\x27failed\x27,\x27cancelled\x27)\")])
    print(\"holds:\", [dict(r) for r in c.execute(\"SELECT until_ts,review FROM flow_holds\")])
"'
```

### 4. Ego Lite 空间、页面状态与扩展排查（只读）

先执行 `ego-browser skill`，再只读核对 `listTaskSpaces()` 及已开页面：

- 确认 `feimu-flow-A`、`feimu-flow-B` 是否都在 `listTaskSpaces()` 中、归属 `ownership === "agent"`、唯一活动标签 `p1`、`flow-agent-mode-switch` 为关闭（`aria-pressed="false"`）、无登录/验证弹窗。
- **浏览器扩展排查**：Flow「异常活动」弹窗明确提示修改页面的扩展可能触发问题。若同一账号反复在普通负载下触发异常活动，检查所用 Ego Lite Profile 中已启用的第三方扩展，重点排查：
  - 声明 `<all_urls>` 注入脚本/CSS 的扩展（如网页剪藏/聊天自动保存类）；
  - 修改浏览器 `privacy` / WebRTC 策略的扩展（如 WebRTC 防泄漏类）；
  - 持有全站 `debugger` / `scripting` 权限的扩展。
  建议在浏览器扩展设置中对 `flow.google.com` 关闭这些扩展或改为“仅点击时生效”（不擅自篡改用户个人配置）。

### 5. 代理出口一致性排查

- 核对代理规则，确保 `flow.google.com`、`www.google.com`（reCAPTCHA Enterprise 脚本域）与 `www.recaptcha.net` 走**同一稳定出口**，避免同一页面内接口与 reCAPTCHA 校验落到不同出口 IP 或在长驻期间频繁切换节点。
- 历史统计规律：双工位点击间隔 `<15 秒` 时命中「异常活动」的概率显著高于 `30–60 秒` 间隔；若双工位并发期反复撞单页异常，可检查服务端 `h3-flow.service` 的 `H3_FLOW_MIN_GAP_SEC` 与 `H3_FLOW_JITTER_SEC` 配置（改动线上服务配置须经本人确认）。

---

## 二、已固化的自动修复机制（切画本 + 整页重载 + 单工位冷却）

常驻监听与维护由 4 个 macOS LaunchAgent 分工协同：

- `local.feimu.ego.1` / `local.feimu.ego.2`：双工位独立监听，双向心跳上报 `.flow-pages/{1,2}`。
- `local.feimu.ego.keepalive`：每 10 分钟只读保活（不接单、不刷新、不点击），记录 `keepalive.json` 供浏览器重启恢复校验。
- `local.feimu.ego.projects`：每 30 秒执行 `feimu-ego maintain-projects`，承担全部受控自动维护。

单工位提交视频后命中本次新增的「异常活动」失败退款卡时，自动修复闭环如下：

1. **只冻单工位**：`deploy/feimu_flow.js` 写 `work/<ticket>/project.event` 并硬链接到 `project-N.pending`，仅暂停该工位，**另一工位继续正常接单**。
2. **专岗核单停单**：固定浏览器专岗核实原画本确无在途与新成片后执行 `feimu-ego stop <ticket> restricted`，服务器记录 `flow_project_checks` 终态。
3. **自动新建空画本 + 强制整页重载**：`deploy/feimu_ego.py` 的 `project_check()` 核实服务器 `IDLE`、本地工位 `page-offline(page-held)` 且配置未变后，调用 `deploy/feimu_project.js`：
   - 先写排他锁 `create.once` 防重复新建，在原标签页点首页 → 新建空画本（若落入 `/chat/new` 先点回项目媒体库）；
   - **对新空画本 URL 执行一次 `page.goto` 整页重新加载**，丢弃旧 SPA 文档与劣化 reCAPTCHA Enterprise 会话；若新版 Flow 重载后自动展开右侧 `flow-agent-panel` 或默认开启 `Flow 智能体`，则受控关闭右侧智能体面板并切回普通编辑器（`aria-pressed="false"`），再硬校验 `view.origin > before.origin`、画廊为空、普通编辑器开启、无报错与账号一致；
   - 原子写入新绑定到 `profile.json`，写入 `project-N.unproven`，把 `project-N.pending` 归档为 `work/<ticket>/project.switched`。
4. **自动单工位 5 分钟冷却**：`project_check()` 原子写入 `project-N.cooldown`（默认 `PROJECT_COOLDOWN_SECONDS = 300`）。期间：
   - `page_check(lane)` 直接返回 `'cooldown'`，监听器向服务端报 `OFF` 不领单；
   - `check_gap()` 与 `report_gap()` 均不把计划内冷却当作故障弹窗或上报告警；
   - 冷却到期后 60 秒内自动删除 `project-N.cooldown`，复核新页通过即自动恢复 `ready`。
5. **首单成功自动解除观察**：新画本首次成功交回（`finish` / `close`）自动删除 `project-N.unproven`。若首次成功前再次命中「异常活动」，`project_check()` 写 `project-N.review` 并保持 `project-N.pending` 停工等待人工核查，防止无限新建项目。
6. **空闲两阶段整页保鲜与稳定性保护**：
   - `deploy/feimu_transport.py` + `deploy/feimu_refresh.js`：当某工位无锁、无草稿且 `keepalive.json` 显示页面连续驻留超过 12 小时，先写临时 `project-N.refresh` 让对应监听器在心跳期静默进入 `cooldown` 不接单，确认 `page-offline(cooldown)` 后再整页重载同一画本（必要时自动关闭新版右侧智能体栏与开关），成功后清标记并节流 6 小时，防止长驻页 reCAPTCHA 会话退化。
   - `deploy/feimu_flow.js`：素材绑定预览等待放宽至 90 秒（`prepare` 总预算 240 秒），适配 1.5–2.5 MB 竖屏图；下载保存增加 60 秒显式超时，避免下载流挂满 10 分钟。
   - `deploy/feimu_inputs.js`：仅当历史列表全为临时 `thumb:` 视频卡片且卡片数量/状态完全吻合时，容忍 Flow 刷新签名缩略图 URL，避免单条旧视频误判 `gallery-overlap` 停单。
   - `deploy/feimu_ego.py`：后台 `ego-browser skill` 与 `keepalive` 探活超时放宽至 12 秒 / 25 秒，降低低优先级后台 IO 下的误离线。

---

## 三、双工位锁死或空间缺失的安全人工恢复 SOP

当某工位或双工位进入 `project-N.review` 锁死，或 `feimu-flow-A` / `feimu-flow-B` 空间被关闭时，按以下顺序操作（全程可回滚、不丢历史）：

1. **防重前置门禁（必做）**：先运行「一、3」确认服务端 `active_handoffs` 和 `active_jobs` 均为空；若有在途或待核回执，必须先结清原单，严禁跳过。
2. **保持旧锁不动，先在 Ego Lite 重建/切换干净空画本**：
   - 保留现有 `project-N.pending` / `.review`（可阻断后台监听和定时维护抢占页面），在已绑定的同一 Ego Lite Profile 下复用或新建 `feimu-flow-A` / `feimu-flow-B` 空间；
   - 在唯一标签 `p1` 打开 Flow 首页 → 各新建一个全新空画本（保留旧画本不删除）→ 若落入 `/chat/new` 点回项目库 → **对新项目 URL 执行一次 `page.goto` 整页重载**；
   - 实测核验两页均满足：`origin` 刷新、`plainEditor === true`（Flow 智能体关闭）、`cards === 0`、`empty === true`、`busy === false`、`sigIssue === null`、账号与 `profile.json` 完全一致。
3. **备份配置 + 原子换绑 + 归档旧锁**：
   - 复制备份 `profile.json` 为 `profile.before-AB-repair-<时间戳>.json`（权限 `0600`），原子写入新项目编号；
   - 将已结清的旧 `project-{1,2}.pending` / `.review` / `.unproven` / `.cooldown` 与 `draft-{1,2}.json` **移动归档**到 `~/.local/share/feimu-ego/maintenance-archive-AB-<时间戳>/`（不直接删除）。
4. **同步本机脚本并平滑重启监听**：
   - 若仓库代码有更新，先原子覆盖安装到本机：
     - `deploy/feimu_ego.py` → `~/.local/bin/feimu-ego`（`0700`）
     - `deploy/feimu_project.js` / `deploy/feimu_flow.js` / `deploy/feimu_gallery.js` / `deploy/feimu_inputs.js` / `deploy/feimu_park.js` / `deploy/feimu_spaces.js` → `~/.local/share/feimu-ego/`（`0600`）
     - `deploy/flow-browser.md` → `~/.local/share/feimu-ego/操作.md`（`0600`）
   - 确认双工位空闲后执行：
     ```bash
     UID_NUM="$(id -u)"
     launchctl kickstart -k "gui/$UID_NUM/local.feimu.ego.1"
     launchctl kickstart -k "gui/$UID_NUM/local.feimu.ego.2"
     ```
5. **就绪验收（本机 + 服务端双回读）**：
   - 等待数秒重连完成后执行：
     ```bash
     ~/.local/bin/feimu-ego keepalive
     ~/.local/bin/feimu-ego warm-page 1
     ~/.local/bin/feimu-ego warm-page 2
     cat ~/.local/share/feimu-ego/worker-1.json; echo ""
     cat ~/.local/share/feimu-ego/worker-2.json; echo ""
     ```
   - 确认 `warm-page 1/2` 均返回 `ready: true`，`worker-1/2.json` 均为 `state: "ready", page: "ok"`，且服务端 `flow_pages.status` 返回 `{1: 'ready', 2: 'ready'}`、`flow_health()` 为 `'ok'`。

---

## 四、修复后单工位 / 双工位实测验收 SOP

需验证真实出片时，使用服务端内置的私有归档探针（`flow_dispatch.probe_lane`）：

- **请求号格式**：`feimu-probe-A-<32位小写十六进制>` 或 `feimu-probe-B-<32位小写十六进制>`。
- **固定安全参数**：`kind="video"`、`engine="flow"`、`strict_flow=True`、`archived=True`、`seconds=4`、`aspect="16:9"`（最低仅耗 12 会员积分、零新增现金、绝不回落付费视频 API、不污染公开作品库）。
- **避免触发回传中继**：在独立探针命令前加 `env -u T3CODE_THREAD_ID`，直接下载到临时目录核验。
- **验收标准**：
  1. 返回回执 `actual_provider == "flow"`、`strict_flow == True`、`cost_usd_estimated == 0.0`；
  2. `ffprobe` 校验 MP4 为有效 `1280x720`（或 `720x1280`）约 4 秒含音轨视频；
  3. 对应 `worker-N.json` 自动回库并回到 `state="ready", page="ok"`，`project-N.unproven`（若有）自动清除；
  4. 服务端 `flow_health() == "ok"` 且 `flow_pages.status == {1: 'ready', 2: 'ready'}`。

---

## 五、改动代码后的离线回归门禁

修改 `deploy/feimu_*.js`、`deploy/feimu_ego.py` 或 `flow_*.py` 后，提交与本机安装前必须全部通过：

```bash
for f in deploy/feimu_*.js; do node --check "$f"; done
python3 validate_filesize.py
python3 validate_ego_fast.py
uv run --with cryptography --with requests python3 -c "
import subprocess, sys
for t in ['validate_ego_project.py','validate_ego_transport.py','validate_flow_dispatch.py','validate_flow_handoff.py','validate_flow.py','validate_guest_video.py','validate_studio_ops.py']:
    subprocess.run([sys.executable, t], check=True)
"
```

同步本机脚本后务必执行 `diff -q` 核对仓库与 `~/.local/bin/feimu-ego`、`~/.local/share/feimu-ego/*.js`、`操作.md` 完全一致。
