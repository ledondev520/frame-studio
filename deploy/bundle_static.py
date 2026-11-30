#!/usr/bin/env python3
"""Release-time static bundler, minifier, inline-theme emitter, and gzip-9 + brotli-11 pre-compressor.

Runs inside an isolated release staging directory during auto-deploy:
- Concatenates index.html's ordered CSS files -> css/studio-bundle.css
- Concatenates index.html's ordered deferred JS files -> js/studio-bundle.js
- Minifies bundled CSS/JS, standalone scripts, and lazy chunks (js/modals-lazy.js) via esbuild
- Inlines minified theme.js directly into staged index.html (eliminates 1 blocking cold-load RTT)
  and writes exact CSP sha256 token to .csp-theme-sha256 (zero 'unsafe-inline')
- Compacts staged index.html whitespace/comments while preserving inline <script> byte-for-byte
- Verifies JS syntax with `node --check`
- Pre-generates .gz (level 9) and .br (level 11) sidecars for Nginx zero-CPU delivery
"""
import base64
import gzip
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CSS_RE = re.compile(r'^\s*<link\s+rel="stylesheet"\s+href="(css/[a-z0-9_-]+\.css)\?v=([^"]+)">\s*$')
JS_RE = re.compile(r'^\s*<script\s+src="((?:js/[a-z0-9_-]+|app)\.js)\?v=([^"]+)"\s+defer></script>\s*$')
THEME_RE = re.compile(r'^\s*<script\s+src="theme\.js(?:\?v=[^"]+)?"></script>\s*$')
HTML_COMMENT_RE = re.compile(r'<!--[\s\S]*?-->')


def _minify_file(path: Path, kind: str) -> bool:
    esbuild = shutil.which("esbuild")
    if not esbuild or not path.is_file():
        return False
    tmp = path.with_name(path.name + ".min.tmp")
    cmd = [esbuild, str(path), "--minify", "--charset=utf8", f"--outfile={tmp}"]
    if kind == "js":
        cmd.append("--target=es2020")
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if tmp.is_file() and tmp.stat().st_size > 0:
            os.replace(tmp, path)
            return True
    finally:
        tmp.unlink(missing_ok=True)
    return False


def _compact_html_line(line: str) -> str:
    s = line.strip()
    if not s:
        return ""
    s = HTML_COMMENT_RE.sub("", s).strip()
    return (s + "\n") if s else ""


def _brotli_compress(raw: bytes) -> bytes | None:
    try:
        import brotli  # type: ignore

        return brotli.compress(raw, quality=11)
    except Exception:
        pass
    br_bin = shutil.which("brotli")
    if not br_bin:
        return None
    res = subprocess.run([br_bin, "-q", "11", "-c"], input=raw, capture_output=True)
    return res.stdout if res.returncode == 0 and res.stdout else None


def precompress(root: Path) -> tuple[int, int]:
    targets = []
    for sub in ("css", "js"):
        d = root / sub
        if d.is_dir():
            targets.extend(sorted(d.glob(f"*.{sub}")))
    for name in (
        "index.html",
        "admin.html",
        "voice.html",
        "app.js",
        "theme.js",
        "sw.js",
        "manifest.json",
        "admin.js",
        "admin.css",
        "voice.js",
        "voice.css",
        "studio-art.svg",
    ):
        p = root / name
        if p.is_file():
            targets.append(p)
    gz_count = 0
    br_count = 0
    for src in targets:
        raw = src.read_bytes()
        if len(raw) < 256:
            continue
        st = src.stat()
        gz_data = gzip.compress(raw, compresslevel=9, mtime=0)
        if len(gz_data) < len(raw):
            gz_path = src.with_name(src.name + ".gz")
            gz_path.write_bytes(gz_data)
            os.utime(gz_path, (st.st_atime, st.st_mtime))
            gz_count += 1
        br_data = _brotli_compress(raw)
        if br_data and len(br_data) < len(raw):
            br_path = src.with_name(src.name + ".br")
            br_path.write_bytes(br_data)
            os.utime(br_path, (st.st_atime, st.st_mtime))
            br_count += 1
    return gz_count, br_count


def bundle(root: Path) -> None:
    idx_path = root / "index.html"
    if not idx_path.is_file():
        return

    # Minify standalone scripts and lazy chunks first so theme.js is ready for inlining.
    for extra_js in ("theme.js", "sw.js", "admin.js", "voice.js", "js/modals-lazy.js", "js/explore-sheet.js", "js/storyboard-lazy.js", "js/storyboard-pipeline.js", "js/pitch-deck-lazy.js"):
        ep = root / extra_js
        if ep.is_file():
            _minify_file(ep, "js")
            if shutil.which("node"):
                subprocess.run(["node", "--check", str(ep)], check=True)
    for extra_css in ("admin.css", "voice.css", "css/sheet.css", "css/storyboard.css"):
        ep = root / extra_css
        if ep.is_file():
            _minify_file(ep, "css")

    theme_inline = ""
    theme_path = root / "theme.js"
    if theme_path.is_file():
        raw_theme = theme_path.read_text(encoding="utf-8").strip()
        if raw_theme and "</script" not in raw_theme.lower():
            theme_inline = raw_theme

    lines = idx_path.read_text(encoding="utf-8").splitlines(keepends=True)
    css_files, js_files = [], []
    css_ver = js_ver = ""
    out_lines = []
    css_inserted = js_inserted = theme_inlined = False

    for line in lines:
        if theme_inline and not theme_inlined and THEME_RE.match(line):
            out_lines.append("__THEME_INLINE_SLOT__\n")
            theme_inlined = True
            continue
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
        out_lines.append(_compact_html_line(line))

    css_min = False
    if len(css_files) >= 2:
        css_parts = [f"/* === {rel} === */\n{(root / rel).read_text(encoding='utf-8')}\n" for rel in css_files]
        css_out = root / "css" / "studio-bundle.css"
        css_out.write_text("".join(css_parts), encoding="utf-8")
        css_min = _minify_file(css_out, "css")
        css_tag = f"{css_ver}-{hashlib.sha256(css_out.read_bytes()).hexdigest()[:8]}"
        out_lines = [
            f'<link rel="stylesheet" href="css/studio-bundle.css?v={css_tag}">\n' if l == "__CSS_BUNDLE_SLOT__\n" else l
            for l in out_lines
        ]
    else:
        out_lines = [l for l in out_lines if l != "__CSS_BUNDLE_SLOT__\n"]

    js_min = False
    if len(js_files) >= 2:
        js_parts = [f"/* === {rel} === */\n{(root / rel).read_text(encoding='utf-8')}\n;\n" for rel in js_files]
        js_out = root / "js" / "studio-bundle.js"
        js_out.write_text("".join(js_parts), encoding="utf-8")
        js_min = _minify_file(js_out, "js")
        if shutil.which("node"):
            subprocess.run(["node", "--check", str(js_out)], check=True)
        js_tag = f"{js_ver}-{hashlib.sha256(js_out.read_bytes()).hexdigest()[:8]}"
        out_lines = [
            f'<script src="js/studio-bundle.js?v={js_tag}" defer></script>\n' if l == "__JS_BUNDLE_SLOT__\n" else l
            for l in out_lines
        ]
    else:
        out_lines = [l for l in out_lines if l != "__JS_BUNDLE_SLOT__\n"]

    if theme_inlined:
        sha = base64.b64encode(hashlib.sha256(theme_inline.encode("utf-8")).digest()).decode("ascii")
        (root / ".csp-theme-sha256").write_text(f"'sha256-{sha}'\n", encoding="utf-8")
        out_lines = [
            f"<script>{theme_inline}</script>\n" if l == "__THEME_INLINE_SLOT__\n" else l
            for l in out_lines
        ]

    if len(css_files) >= 2 or len(js_files) >= 2 or theme_inlined:
        idx_path.write_text("".join(out_lines), encoding="utf-8")

    gz_n, br_n = precompress(root)
    print(f"[h3-bundle] css={len(css_files)}->1(min={int(css_min)}) js={len(js_files)}->1(min={int(js_min)}) theme_inline={int(theme_inlined)} gz={gz_n} br={br_n}")


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    bundle(target)
