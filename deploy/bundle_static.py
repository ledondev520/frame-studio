#!/usr/bin/env python3
"""Release-time static bundler, minifier (esbuild + safe pure-Python fallback),
inline-theme emitter (index/admin/voice), SW manifest injector, and gzip-9 + brotli-11 pre-compressor.

Runs inside an isolated release staging directory during auto-deploy:
- Concatenates index.html's ordered CSS files -> css/studio-bundle.css
- Concatenates index.html's ordered deferred JS files (incl. js/explore-render.js) -> js/studio-bundle.js
- Minifies bundled CSS/JS, standalone scripts, and lazy chunks via esbuild, or safe pure-Python fallback
- Inlines minified theme.js into staged index.html (plus admin.html/voice.html when present)
  and writes exact CSP sha256 token to .csp-theme-sha256 (zero 'unsafe-inline')
- Injects exact release SHELL_CACHE, PREWARM_CORE, and PREWARM_LAZY URLs into staged sw.js
- Verifies every JS output with `node --check`
- Pre-generates .gz (level 9) and .br (level 11) sidecars for Nginx zero-CPU delivery
"""
import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

CSS_RE = re.compile(r'^\s*<link\s+rel="stylesheet"\s+href="(css/[a-z0-9_-]+\.css)\?v=([^"]+)">\s*$')
JS_RE = re.compile(r'^\s*<script\s+src="((?:js/[a-z0-9_-]+|app)\.js)\?v=([^"]+)"\s+defer></script>\s*$')
THEME_RE = re.compile(r'^\s*<script\s+src="theme\.js(?:\?v=[^"]+)?"></script>\s*$')
MANIFEST_RE = re.compile(r'href="(manifest\.json\?v=[^"]+)"')
LAZY_REF_RE = re.compile(r"""['"]((?:css|js)/[a-z0-9_-]+\.(?:css|js)\?v=[a-zA-Z0-9._-]+)['"]""")
HTML_COMMENT_RE = re.compile(r'<!--[\s\S]*?-->')

_JS_REGEX_PREFIX_KW = frozenset({
    "return", "case", "throw", "typeof", "void", "delete", "in",
    "instanceof", "of", "new", "yield", "await", "else", "do",
})
_JS_REGEX_PREFIX_CH = frozenset("([{,;:=!&|^~+-*/%<>?")
_JS_IDENT_CH = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")
_JS_NO_SPACE_AROUND = frozenset("()[]{};,?:")


def _py_minify_css(src: str) -> str:
    out: list[str] = []
    n = len(src)
    i = 0
    quote = ""
    calc_depth = 0
    paren_stack: list[bool] = []
    prev_space = False

    def _emit_space() -> None:
        nonlocal prev_space
        if out and not prev_space:
            out.append(" ")
            prev_space = True

    def _pop_trailing_space() -> None:
        nonlocal prev_space
        while out and out[-1] == " ":
            out.pop()
        prev_space = False

    while i < n:
        ch = src[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            prev_space = False
            i += 1
            continue

        # CSS block comment
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            i = n if end < 0 else end + 2
            _emit_space()
            continue

        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            prev_space = False
            i += 1
            continue

        # Preserve url(...) verbatim
        if (ch == "u" or ch == "U") and src[i : i + 4].lower() == "url(":
            end = src.find(")", i + 4)
            if end >= 0:
                out.append(src[i : end + 1])
                prev_space = False
                i = end + 1
                continue

        if ch in " \t\r\n\f":
            _emit_space()
            i += 1
            continue

        if ch == "(":
            tail = "".join(out[-8:]).lower()
            is_math = any(tail.endswith(fn) for fn in ("calc", "min", "max", "clamp"))
            paren_stack.append(is_math)
            if is_math:
                calc_depth += 1
            out.append("(")
            prev_space = False
            i += 1
            continue

        if ch == ")":
            _pop_trailing_space()
            if paren_stack:
                if paren_stack.pop():
                    calc_depth = max(0, calc_depth - 1)
            out.append(")")
            prev_space = False
            i += 1
            continue

        if ch in "{};,>":
            if ch == "}":
                _pop_trailing_space()
                if out and out[-1] == ";":
                    out.pop()
            else:
                _pop_trailing_space()
            out.append(ch)
            prev_space = False
            i += 1
            while i < n and src[i] in " \t\r\n\f":
                i += 1
            continue

        if ch == ":":
            out.append(":")
            prev_space = False
            i += 1
            while i < n and src[i] in " \t\r\n\f":
                i += 1
            continue

        if ch in "+-*/" and calc_depth > 0:
            # Preserve math operator spacing inside calc()/min()/max()/clamp()
            out.append(ch)
            prev_space = False
            i += 1
            continue

        out.append(ch)
        prev_space = False
        i += 1

    return "".join(out).strip()


def _py_minify_js(src: str) -> str:
    """State-machine JS comment & whitespace compactor that preserves strings,
    nested template literals, regex literals, and newline ASI boundaries."""
    out: list[str] = []
    n = len(src)
    i = 0
    prev_tok = ""
    tpl_brace_stack: list[int] = []
    in_tpl = False
    pending_space = False
    pending_nl = False

    def _is_regex_allowed() -> bool:
        if not prev_tok:
            return True
        if prev_tok in _JS_REGEX_PREFIX_KW:
            return True
        if prev_tok in ("=>", "...", "++", "--"):
            return prev_tok == "=>"
        return prev_tok[-1] in _JS_REGEX_PREFIX_CH

    def _flush_ws(next_ch: str) -> None:
        nonlocal pending_space, pending_nl
        if pending_nl:
            if out and out[-1] != "\n":
                out.append("\n")
            pending_nl = False
            pending_space = False
            return
        if not pending_space:
            return
        pending_space = False
        if not out:
            return
        last = out[-1][-1]
        if last == "\n":
            return
        # Always separate identifier/number pairs, +/+ or -/- pairs, or regex/slash ambiguity
        if (last in _JS_IDENT_CH and next_ch in _JS_IDENT_CH):
            out.append(" ")
            return
        if (last == "+" and next_ch == "+") or (last == "-" and next_ch == "-") or (last == "/" and next_ch in "/*"):
            out.append(" ")
            return
        if last in _JS_NO_SPACE_AROUND or next_ch in _JS_NO_SPACE_AROUND:
            return
        # Keep space around operators/keywords only when adjacent to ident/quote/number
        if last in _JS_IDENT_CH or next_ch in _JS_IDENT_CH:
            if last in "=!<>+-*%&|^~" or next_ch in "=!<>+-*%&|^~":
                return
            out.append(" ")

    while i < n:
        ch = src[i]

        # Template literal body mode
        if in_tpl:
            if ch == "\\" and i + 1 < n:
                out.append(src[i : i + 2])
                i += 2
                continue
            if ch == "`":
                out.append("`")
                in_tpl = False
                prev_tok = "`"
                i += 1
                continue
            if ch == "$" and i + 1 < n and src[i + 1] == "{":
                out.append("${")
                tpl_brace_stack.append(0)
                in_tpl = False
                prev_tok = "{"
                i += 2
                continue
            out.append(ch)
            i += 1
            continue

        # Whitespace
        if ch in " \t\r":
            pending_space = True
            i += 1
            continue
        if ch == "\n":
            pending_nl = True
            pending_space = False
            i += 1
            continue

        # Line comment //
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            nl = src.find("\n", i + 2)
            if nl < 0:
                break
            pending_nl = True
            pending_space = False
            i = nl + 1
            continue

        # Block comment /* ... */
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            seg = src[i + 2 : n if end < 0 else end]
            if "\n" in seg:
                pending_nl = True
                pending_space = False
            else:
                pending_space = True
            i = n if end < 0 else end + 2
            continue

        # Single / double quoted string literal
        if ch in ('"', "'"):
            _flush_ws(ch)
            q = ch
            j = i + 1
            while j < n:
                c2 = src[j]
                if c2 == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c2 == q:
                    j += 1
                    break
                j += 1
            out.append(src[i:j])
            prev_tok = q
            i = j
            continue

        # Template literal start
        if ch == "`":
            _flush_ws(ch)
            out.append("`")
            in_tpl = True
            i += 1
            continue

        # Regex literal vs division operator
        if ch == "/" and _is_regex_allowed():
            _flush_ws(ch)
            j = i + 1
            in_class = False
            while j < n:
                c2 = src[j]
                if c2 == "\\" and j + 1 < n:
                    j += 2
                    continue
                if c2 == "[":
                    in_class = True
                elif c2 == "]":
                    in_class = False
                elif c2 == "/" and not in_class:
                    j += 1
                    while j < n and src[j].isalpha():
                        j += 1
                    break
                elif c2 == "\n":
                    break
                j += 1
            out.append(src[i:j])
            prev_tok = "/r/"
            i = j
            continue

        # Track nested braces inside template ${ ... }
        if tpl_brace_stack:
            if ch == "{":
                tpl_brace_stack[-1] += 1
            elif ch == "}":
                if tpl_brace_stack[-1] == 0:
                    tpl_brace_stack.pop()
                    _flush_ws("}")
                    out.append("}")
                    in_tpl = True
                    i += 1
                    continue
                tpl_brace_stack[-1] -= 1

        # Identifiers / keywords / numbers
        if ch in _JS_IDENT_CH:
            _flush_ws(ch)
            j = i + 1
            while j < n and src[j] in _JS_IDENT_CH:
                j += 1
            tok = src[i:j]
            out.append(tok)
            prev_tok = tok
            i = j
            continue

        # Multi-char operators we need for prev_tok accuracy
        if ch == "=" and i + 1 < n and src[i + 1] == ">":
            _flush_ws(ch)
            out.append("=>")
            prev_tok = "=>"
            i += 2
            continue
        if (ch == "+" and i + 1 < n and src[i + 1] == "+") or (ch == "-" and i + 1 < n and src[i + 1] == "-"):
            _flush_ws(ch)
            tok = ch + ch
            out.append(tok)
            prev_tok = tok
            i += 2
            continue

        _flush_ws(ch)
        out.append(ch)
        prev_tok = ch
        i += 1

    return "".join(out).strip() + "\n"


def _minify_file(path: Path, kind: str) -> bool:
    if not path.is_file():
        return False
    esbuild = shutil.which("esbuild")
    if esbuild:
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

    # Safe pure-Python minifier fallback when esbuild is unavailable
    raw = path.read_text(encoding="utf-8")
    if kind == "css":
        compacted = _py_minify_css(raw)
        if compacted and len(compacted) < len(raw):
            path.write_text(compacted, encoding="utf-8")
            return True
        return False
    if kind == "js":
        node_bin = shutil.which("node")
        if not node_bin:
            return False
        compacted = _py_minify_js(raw)
        if not compacted or len(compacted) >= len(raw):
            return False
        tmp = path.with_name(path.name + ".pymin.tmp.js")
        try:
            tmp.write_text(compacted, encoding="utf-8")
            chk = subprocess.run([node_bin, "--check", str(tmp)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if chk.returncode == 0:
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


def _inline_theme_into_html(html_path: Path, theme_inline: str) -> bool:
    if not html_path.is_file() or not theme_inline:
        return False
    lines = html_path.read_text(encoding="utf-8").splitlines(keepends=True)
    out = []
    inlined = False
    for line in lines:
        if not inlined and THEME_RE.match(line):
            out.append(f"<script>{theme_inline}</script>\n")
            inlined = True
            continue
        out.append(_compact_html_line(line))
    if inlined:
        html_path.write_text("".join(out), encoding="utf-8")
    return inlined


def _collect_lazy_urls(root: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for rel in ("js/refine.js", "js/explore-tree.js", "js/export.js", "app.js"):
        p = root / rel
        if not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8")
        for m in LAZY_REF_RE.finditer(txt):
            u = m.group(1)
            if "studio-bundle." in u or u in seen:
                continue
            seen.add(u)
            found.append(u)
    return found


def _inject_sw_manifest(root: Path, shell_cache_name: str, core_urls: list[str], lazy_urls: list[str]) -> bool:
    sw_path = root / "sw.js"
    if not sw_path.is_file():
        return False
    txt = sw_path.read_text(encoding="utf-8")
    changed = False
    new_txt = re.sub(
        r"const\s+SHELL_CACHE\s*=\s*(?:/\*__SW_SHELL_CACHE__\*/)?'[^']+';",
        f"const SHELL_CACHE = {json.dumps(shell_cache_name)};",
        txt,
        count=1,
    )
    if new_txt != txt:
        txt = new_txt
        changed = True
    new_txt = re.sub(
        r"const\s+PREWARM_CORE\s*=\s*/\*__SW_CORE_URLS__\*/\[[\s\S]*?\];",
        f"const PREWARM_CORE = {json.dumps(core_urls, ensure_ascii=False)};",
        txt,
        count=1,
    )
    if new_txt != txt:
        txt = new_txt
        changed = True
    if lazy_urls:
        new_txt = re.sub(
            r"const\s+PREWARM_LAZY\s*=\s*/\*__SW_LAZY_URLS__\*/\[[\s\S]*?\];",
            f"const PREWARM_LAZY = {json.dumps(lazy_urls, ensure_ascii=False)};",
            txt,
            count=1,
        )
        if new_txt != txt:
            txt = new_txt
            changed = True
    if changed:
        sw_path.write_text(txt, encoding="utf-8")
    return changed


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

    # Collect runtime lazy URLs from unminified sources before minifying them
    lazy_urls = _collect_lazy_urls(root)

    # Minify standalone scripts and lazy chunks first so theme.js is ready for inlining.
    for extra_js in (
        "theme.js",
        "admin.js",
        "voice.js",
        "js/modals-lazy.js",
        "js/packager-lazy.js",
        "js/explore-sheet.js",
        "js/storyboard-animatic.js",
        "js/storyboard-lazy.js",
        "js/storyboard-pipeline.js",
        "js/pitch-deck-lazy.js",
    ):
        ep = root / extra_js
        if ep.is_file():
            _minify_file(ep, "js")
            if shutil.which("node"):
                subprocess.run(["node", "--check", str(ep)], check=True)
    for extra_css in ("admin.css", "voice.css", "css/refine.css", "css/sheet.css", "css/storyboard.css"):
        ep = root / extra_css
        if ep.is_file():
            _minify_file(ep, "css")

    theme_inline = ""
    theme_path = root / "theme.js"
    if theme_path.is_file():
        raw_theme = theme_path.read_text(encoding="utf-8").strip()
        if raw_theme and "</script" not in raw_theme.lower():
            theme_inline = raw_theme

    raw_idx_text = idx_path.read_text(encoding="utf-8")
    manifest_m = MANIFEST_RE.search(raw_idx_text)
    manifest_url = manifest_m.group(1) if manifest_m else ""
    lines = raw_idx_text.splitlines(keepends=True)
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
    css_hash = ""
    css_bundle_url = ""
    if len(css_files) >= 2:
        css_parts = [f"/* === {rel} === */\n{(root / rel).read_text(encoding='utf-8')}\n" for rel in css_files]
        css_out = root / "css" / "studio-bundle.css"
        css_out.write_text("".join(css_parts), encoding="utf-8")
        css_min = _minify_file(css_out, "css")
        css_hash = hashlib.sha256(css_out.read_bytes()).hexdigest()[:8]
        css_tag = f"{css_ver}-{css_hash}"
        css_bundle_url = f"css/studio-bundle.css?v={css_tag}"
    else:
        out_lines = [l for l in out_lines if l != "__CSS_BUNDLE_SLOT__\n"]

    js_min = False
    js_hash = ""
    js_bundle_url = ""
    if len(js_files) >= 2:
        js_parts = [f"/* === {rel} === */\n{(root / rel).read_text(encoding='utf-8')}\n;\n" for rel in js_files]
        js_out = root / "js" / "studio-bundle.js"
        js_out.write_text("".join(js_parts), encoding="utf-8")
        js_min = _minify_file(js_out, "js")
        if shutil.which("node"):
            subprocess.run(["node", "--check", str(js_out)], check=True)
        js_hash = hashlib.sha256(js_out.read_bytes()).hexdigest()[:8]
        js_tag = f"{js_ver}-{js_hash}"
        js_bundle_url = f"js/studio-bundle.js?v={js_tag}"
    else:
        out_lines = [l for l in out_lines if l != "__JS_BUNDLE_SLOT__\n"]

    if css_bundle_url:
        preload_js = f'<link rel="preload" as="script" href="{js_bundle_url}" fetchpriority="high">\n' if js_bundle_url else ""
        css_block = (
            f'<link rel="preload" as="style" href="{css_bundle_url}" fetchpriority="high">\n'
            f'{preload_js}'
            f'<link rel="stylesheet" href="{css_bundle_url}" fetchpriority="high">\n'
        )
        out_lines = [css_block if l == "__CSS_BUNDLE_SLOT__\n" else l for l in out_lines]
    if js_bundle_url:
        out_lines = [
            f'<script src="{js_bundle_url}" defer fetchpriority="high"></script>\n' if l == "__JS_BUNDLE_SLOT__\n" else l
            for l in out_lines
        ]

    if theme_inlined:
        sha = base64.b64encode(hashlib.sha256(theme_inline.encode("utf-8")).digest()).decode("ascii")
        (root / ".csp-theme-sha256").write_text(f"'sha256-{sha}'\n", encoding="utf-8")
        out_lines = [
            f"<script>{theme_inline}</script>\n" if l == "__THEME_INLINE_SLOT__\n" else l
            for l in out_lines
        ]

    if len(css_files) >= 2 or len(js_files) >= 2 or theme_inlined:
        idx_path.write_text("".join(out_lines), encoding="utf-8")

    # Inline the exact same minified theme.js into admin.html / voice.html when staged
    extra_inlined = 0
    for extra_html in ("admin.html", "voice.html"):
        if _inline_theme_into_html(root / extra_html, theme_inline):
            extra_inlined += 1

    # Inject exact release bundle & lazy URLs into sw.js before minifying & precompressing sw.js
    core_urls = [u for u in (css_bundle_url, js_bundle_url, manifest_url) if u]
    ver_base = js_ver or css_ver or "clean86"
    shell_cache_name = f"feimu-shell-{ver_base}" + (f"-{css_hash[:4]}{js_hash[:4]}" if (css_hash or js_hash) else "")
    _inject_sw_manifest(root, shell_cache_name, core_urls, lazy_urls)
    sw_path = root / "sw.js"
    if sw_path.is_file():
        _minify_file(sw_path, "js")
        if shutil.which("node"):
            subprocess.run(["node", "--check", str(sw_path)], check=True)

    gz_n, br_n = precompress(root)
    print(
        f"[h3-bundle] css={len(css_files)}->1(min={int(css_min)}) "
        f"js={len(js_files)}->1(min={int(js_min)}) "
        f"theme_inline={int(theme_inlined)}+{extra_inlined} "
        f"sw_core={len(core_urls)} sw_lazy={len(lazy_urls)} gz={gz_n} br={br_n}"
    )


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    bundle(target)
