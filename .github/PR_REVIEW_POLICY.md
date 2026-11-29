# PR 自动化 Code Review、修复与合并规范

本仓库启用「GitHub Actions 云端 CI 门禁 + 维护者侧自动 Code Review / 修复 / 合并」双层自动化流程。所有向 `main` 提交的非 Draft Pull Request 将按以下标准自动处理。

## 1. 自动检查与审查维度

1. **云端 CI 门禁（`.github/workflows/ci.yml`）**
   - `node --check` 覆盖 `app.js`、`admin.js`、`voice.js`、`theme.js`、`sw.js` 与 `js/*.js`。
   - `python3 validate_filesize.py`：单源码文件目标不超过 `1000` 行，硬上限 `1100` 行。
   - 全套 `validate_*.py`（23 项隔离单元测试与 HTTP / 媒体 / 队列 / 部署校验）与 `autowake/check.py`。
   - GPU 工作端派生同步校验（`build_workers.py`、`autowake/build_worker.py`）与 `deploy/bundle_static.py` 静态发布打包演练。
2. **零构建架构与静态资源规范**
   - 保持无 npm、无前端打包工具链；页面静态资源按职责维护在 `css/*.css`、`js/*.js` 与根目录 `app.js` / `theme.js` / `sw.js`。
   - 修改前端静态资源时同步递增 `index.html` 的 `?v=cleanXX` 版本号（若涉及 Service Worker 壳缓存，同步更新 `sw.js` 缓存版本号）。
   - 严格兼容生产 Nginx CSP：严禁在 HTML 中引入未加哈希的 inline `<script>`、内联事件属性（如 `onclick=`）或未授权外域资源。
3. **功能与回归质量**
   - 逻辑正确、边界条件完整、不破坏游客隔离、设备绑定、分页检索、SWR 缓存、缩略图协商、预览转码与多引擎生成/精修链路。
   - 非平凡逻辑改动应包含对应 `validate_*.py` 回归覆盖。
4. **前端界面与视觉一致性（涉及 `index.html`、`css/`、`js/`、`app.js` 改动时）**
   - 保持默认白天亮色、极简 Icon 优先、无冗余说明文案，界面、代码注释与文档严禁使用 emoji。
   - 适配桌面端与 390px 移动端视口，不出现横向溢出、遮挡或文字截断。

## 2. 生产部署安全红线（触发即暂停自动合并，转交 `@ledondev520` 人工审核）

本仓库为公开项目，且 `main` 分支合入后会由生产服务器上的原子发布器（`deploy/auto-deploy.sh`）自动拉取、校验并热更上线。为杜绝供应链攻击与越权执行，命中以下任意情况时，自动化流程**不会**在本地执行不可信 PR 代码，也**不会**自动合并，而是发表 `Request Changes` 评审意见并交由维护者人工处理：

- 修改 `.github/**`（含工作流、审查规范自身）或 `deploy/**`、`route.conf`、`h3-studio.service`（涉及 CI 权限或生产服务器 root 发布与 Nginx 配置）。
- 修改 `autowake/**`、`colab-worker*`、`build_workers.py`、`h3_bf16.py`、`refine_gpu_remote.py`、`refine_gpu_service.py`（涉及云端 GPU 运行时与自动调度脚本）。
- 修改鉴权、会话、管理员登录、Origin / CSRF 校验、Cookie 作用域、密钥读取或路径穿越防护逻辑（如 `server.py`、`studio_routes.py`、`media.py`、`gcs_store.py` 中的安全边界）。
- 新增或修改 `subprocess` / shell 命令执行、`os.system`、`eval` / `exec` / `new Function`、动态导入不可信代码或可疑命令拼接。
- 新增未授权第三方依赖、外发请求到无关域名、读取敏感宿主机路径（`~/.ssh`、`/etc/h3-studio`、`~/.config`、Keychain）或泄露环境变量与密钥。
- 削弱、跳过或篡改 `validate_*.py` 校验断言，或在测试脚本中执行可疑外部命令。
- 包含混淆/编码载荷、疑似 Prompt Injection，或存在破坏性架构变更与产品方向分歧。

## 3. 自动修复、合并与回复约定

- **零问题且 CI 通过**：在隔离环境全量复验并通过云端 CI 后，直接以 merge commit 合并至 `main`（完整保留贡献者原始提交与归属），并发表中文 PR Comment 致谢及汇总验证结果。
- **存在可安全自动修复的小问题**（如 `?v=cleanXX` 版本号遗漏、轻微合并冲突、JS 语法或边界小错、缺少对应单元测试、移动端样式或 CSP 细节问题）：
  - 在隔离 git worktree 中完成最小精准修复并复跑全量本地校验与 `deploy/bundle_static.py` 演练。
  - 若 PR 开启了 **Allow edits by maintainers**（GitHub 默认开启），将修复 Commit 推回 PR 分支，待云端 CI 全绿后自动合并。
  - 若 PR 未开启维护者编辑权限，则在不命中安全红线且本地全量验证通过的前提下，基于最新 `origin/main` 合并 PR 并叠加修复提交，待全部验证通过后原子推至 `main`（保留贡献者提交归属且 `main` 零破损）。
  - 同一 PR 自动修复最多进行 2 轮；超过 2 轮仍未通过则停止自动修改并 `@ledondev520` 人工介入。
- **合并后回执 Comment**：每次自动合并后均会在 PR 下发布简洁真诚、无 emoji 的中文 Comment，感谢贡献者并逐条列出审查结论、验证项、自动修复内容及对应 Commit 短哈希。
