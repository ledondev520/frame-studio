# 飞幕（frame-studio）项目开发约定

- **零构建前端**：保持无打包、无 npm 构建步骤。页面静态资源按职责拆分为 `css/*.css`（按层叠顺序在 `index.html` 中通过 `<link>` 加载）和 `js/*.js` + 根目录 `app.js`（按依赖顺序在 `index.html` 中通过 `<script defer>` 加载）。修改前端资源时统一递增 `index.html` 中的 `?v=cleanXX` 版本号。
- **单文件行数门禁**：单个源码文件（`.js`、`.css`、`.py`、`.html`、`.sh`）目标控制在 **1000 行以内**，硬上限 **1100 行**。接近上限时按职责拆分，不在文件末尾继续堆叠补丁；提交前运行 `python3 validate_filesize.py`（已接入 `deploy/auto-deploy.sh` 与 `.github/workflows/ci.yml`）。
- **静态资源路由**：`server.py` 自动放行 `/js/<name>.js` 和 `/css/<name>.css`（目录与后缀严格匹配），新增子模块无需改静态白名单。
- **前端语法检查**：所有 JS 均须通过 `node --check app.js admin.js theme.js js/*.js`。
- **视觉验收与记忆门禁**：改动前端视觉后用 `decide-ui <390px.png> <1440px.png>` 做亮色双端截图验收；沉淀长期结论写入真源前先过 `decide --preset memory_gate`。
