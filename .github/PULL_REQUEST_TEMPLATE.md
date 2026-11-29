## 改动概览

- 简要说明本次 PR 解决的问题或新增的能力：

## 自检清单

- [ ] 所有 JS 文件均已通过 `node --check app.js admin.js voice.js theme.js sw.js js/*.js`
- [ ] `python3 validate_filesize.py` 通过（单源码文件目标 <= 1000 行，硬上限 1100 行）
- [ ] 相关 `validate_*.py` 自动化校验已通过，非平凡改动已补齐回归覆盖
- [ ] 若修改了前端资源，已递增 `index.html` 的 `?v=cleanXX` 版本号并遵守严格 CSP 与零构建约定
- [ ] 未包含任何密钥、Token、私有路径或 emoji，且已开启 **Allow edits by maintainers**（便于维护者协助修复小问题并快速合并）
