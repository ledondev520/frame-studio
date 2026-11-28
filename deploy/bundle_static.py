#!/usr/bin/env python3
"""Release-time static bundler & level-9 gzip pre-compressor for Yingshi H3 Studio.

Runs inside an isolated release staging directory during auto-deploy:
- Concatenates index.html's ordered CSS files -> css/studio.bundle.css
- Concatenates index.html's ordered deferred JS files -> js/studio.bundle.js
- Rewrites only the staged index.html (source files stay 100% modular in git)
- Pre-generates .gz sidecars for Nginx `gzip_static on` zero-CPU delivery
"""
import gzip
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CSS_RE = re.compile(r'^\s*<link\s+rel="stylesheet"\s+href="(css/[a-z0-9_-]+\.css)\?v=([^"]+)">\s*$')
JS_RE = re.compile(r'^\s*<script\s+src="((?:js/[a-z0-9_-]+|app)\.js)\?v=([^"]+)"\s+defer></script>\s*$')


def precompress(root: Path) -> int:
    targets = []
    for sub in ("css", "js"):
        d = root / sub
        if d.is_dir():
            targets.extend(sorted(d.glob(f"*.{sub}")))
    for name in ("app.js", "theme.js", "admin.js", "admin.css", "voice.js", "voice.css", "studio-art.svg"):
        p = root / name
        if p.is_file():
            targets.append(p)
    count = 0
    for src in targets:
        raw = src.read_bytes()
        if len(raw) < 256:
            continue
        gz_data = gzip.compress(raw, compresslevel=9, mtime=0)
        if len(gz_data) >= len(raw):
            continue
        gz_path = src.with_name(src.name + ".gz")
        gz_path.write_bytes(gz_data)
        st = src.stat()
        os.utime(gz_path, (st.st_atime, st.st_mtime))
        count += 1
    return count


def bundle(root: Path) -> None:
    idx_path = root / "index.html"
    if not idx_path.is_file():
        return
    lines = idx_path.read_text(encoding="utf-8").splitlines(keepends=True)
    css_files, js_files = [], []
    css_ver = js_ver = ""
    out_lines = []
    css_inserted = js_inserted = False

    for line in lines:
        mc = CSS_RE.match(line)
        if mc:
            css_files.append(mc.group(1))
            css_ver = mc.group(2)
            if not css_inserted:
                out_lines.append("__CSS_BUNDLE_SLOT__\n")
                css_inserted = True
            continue
        mj = JS_RE.match(line)
        if mj:
            js_files.append(mj.group(1))
            js_ver = mj.group(2)
            if not js_inserted:
                out_lines.append("__JS_BUNDLE_SLOT__\n")
                js_inserted = True
            continue
        out_lines.append(line)

    if len(css_files) >= 2:
        css_parts = [f"/* === {rel} === */\n{(root / rel).read_text(encoding='utf-8')}\n" for rel in css_files]
        (root / "css" / "studio-bundle.css").write_text("".join(css_parts), encoding="utf-8")
        out_lines = [
            f'  <link rel="stylesheet" href="css/studio-bundle.css?v={css_ver}">\n' if l == "__CSS_BUNDLE_SLOT__\n" else l
            for l in out_lines
        ]
    else:
        out_lines = [l for l in out_lines if l != "__CSS_BUNDLE_SLOT__\n"]

    if len(js_files) >= 2:
        js_parts = [f"/* === {rel} === */\n{(root / rel).read_text(encoding='utf-8')}\n;\n" for rel in js_files]
        js_out = root / "js" / "studio-bundle.js"
        js_out.write_text("".join(js_parts), encoding="utf-8")
        if shutil.which("node"):
            subprocess.run(["node", "--check", str(js_out)], check=True)
        out_lines = [
            f'  <script src="js/studio-bundle.js?v={js_ver}" defer></script>\n' if l == "__JS_BUNDLE_SLOT__\n" else l
            for l in out_lines
        ]
    else:
        out_lines = [l for l in out_lines if l != "__JS_BUNDLE_SLOT__\n"]

    if len(css_files) >= 2 or len(js_files) >= 2:
        idx_path.write_text("".join(out_lines), encoding="utf-8")

    gz_n = precompress(root)
    print(f"[h3-bundle] css={len(css_files)}->1 js={len(js_files)}->1 gz_files={gz_n}")


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    bundle(target)
