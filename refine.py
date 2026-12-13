"""True lossless & Pro-model refinement engine for Feimu (Route A: Neon + Pro remaster, Route B: Flow native 1080p/4K upscale)."""
import base64
import contextlib
import json
import os
import re
import sqlite3
import subprocess
import urllib.parse
from pathlib import Path

import director
import imgapi
import media
import refs as refs_mod

REFINE_MODEL = director.INSPIRE_MODEL  # gemini-4-neon (director-grade multimodal visual critique)


def _shot_index_from_path(path_str, job_id):
    m = re.search(rf'/flow-scratch/{re.escape(job_id)}/(\d+)\.mp4$', str(path_str or ''))
    return int(m.group(1)) if m else None


def find_flow_assets(job_id, homes):
    """Look up Flow catalog assets (media_id, project_id, profile, home) generated for `job_id`."""
    if not job_id:
        return []
    found = []
    seen_ids = set()
    for prof_hint, home in homes or ():
        db_path = Path(str(home)) / 'gflow.db'
        if not db_path.is_file():
            continue
        try:
            uri = 'file:' + urllib.parse.quote(str(db_path)) + '?mode=ro'
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn:
                rows = conn.execute(
                    """SELECT a.profile_name, a.flow_project_id, a.flow_media_id, a.kind, a.model, lf.path
                       FROM assets a JOIN local_files lf ON lf.asset_id = a.id
                       WHERE lf.path LIKE ? AND a.flow_media_id IS NOT NULL
                       ORDER BY a.id DESC""",
                    (f'%/flow-scratch/{job_id}/%',),
                ).fetchall()
        except Exception:
            continue
        for prof_name, proj_id, media_id, kind, model, lpath in rows:
            if not media_id or media_id in seen_ids:
                continue
            seen_ids.add(media_id)
            ix = _shot_index_from_path(lpath, job_id)
            found.append({
                'shot_ix': 0 if ix is None else ix,
                'profile': prof_name or prof_hint,
                'home': str(home),
                'project_id': proj_id or '',
                'media_id': media_id,
                'kind': kind or '',
                'model': model or '',
                'path': lpath or '',
            })
    # Keep latest asset per shot index, ordered 0..N-1.
    by_shot = {}
    for item in found:
        if item['shot_ix'] not in by_shot:
            by_shot[item['shot_ix']] = item
    return [by_shot[k] for k in sorted(by_shot)]


def source_can_upscale(row):
    """Any completed platform video or image (Flow / Vertex / Gemini / OpenAI / H3) supports universal GPU 2K/4K lossless refinement."""
    return bool(row and row['state'] == 'done')


def source_has_flow_upscale(row):
    """Backwards-compatible alias for universal lossless refinement eligibility."""
    return source_can_upscale(row)


def _image_dims(path):
    """Read (width, height) from PNG/WEBP/JPEG headers in O(1) RAM without loading the full image."""
    try:
        with path.open('rb') as f:
            h = f.read(32)
            if len(h) >= 24 and h[:8] == b'\x89PNG\r\n\x1a\n' and h[12:16] == b'IHDR':
                return int.from_bytes(h[16:20], 'big'), int.from_bytes(h[20:24], 'big')
            if len(h) >= 30 and h[:4] == b'RIFF' and h[8:12] == b'WEBP':
                ck = h[12:16]
                if ck == b'VP8X':
                    return 1 + int.from_bytes(h[24:27], 'little'), 1 + int.from_bytes(h[27:30], 'little')
                if ck == b'VP8L':
                    b = int.from_bytes(h[21:25], 'little')
                    return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
                if ck == b'VP8 ':
                    return int.from_bytes(h[26:28], 'little') & 0x3FFF, int.from_bytes(h[28:30], 'little') & 0x3FFF
            if len(h) >= 4 and h[:2] == b'\xff\xd8':
                f.seek(2)
                while True:
                    b = f.read(1)
                    if not b:
                        break
                    if b != b'\xff':
                        continue
                    while b == b'\xff':
                        b = f.read(1)
                    if not b or b in (b'\xd9', b'\xda'):
                        break
                    m = b[0]
                    if 0xD0 <= m <= 0xD8 or m == 0x01:
                        continue
                    lb = f.read(2)
                    if len(lb) < 2:
                        break
                    seg = int.from_bytes(lb, 'big')
                    if seg < 2:
                        break
                    if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        sof = f.read(5)
                        if len(sof) == 5:
                            return int.from_bytes(sof[3:5], 'big'), int.from_bytes(sof[1:3], 'big')
                        break
                    f.seek(seg - 2, 1)
    except OSError:
        pass
    return 0, 0


def _downscale_jpeg(path, max_edge=1024):
    """Downscale an oversized image cleanly to <= max_edge JPEG bytes (Pillow fast path with ffmpeg fallback)."""
    vf = f"scale='min(iw,{max_edge})':'min(ih,{max_edge})':force_original_aspect_ratio=decrease:force_divisible_by=2"
    try:
        with media.FFMPEG_SLOTS:
            try:
                import io
                from PIL import Image, ImageOps
                with Image.open(path) as raw:
                    im = ImageOps.exif_transpose(raw).convert('RGB')
                    im.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    im.save(buf, format='JPEG', quality=85)
                    out = buf.getvalue()
                    if len(out) > 200:
                        return out
            except Exception:
                pass
            res = subprocess.run(
                ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-i', str(path),
                 '-frames:v', '1', '-vf', vf, '-f', 'image2pipe', '-vcodec', 'mjpeg', '-q:v', '4', 'pipe:1'],
                capture_output=True, timeout=15,
            )
        if res.returncode == 0 and len(res.stdout) > 200:
            return res.stdout
    except Exception:
        pass
    return None


def _image_inline_part(path, max_bytes, max_edge=2048):
    try:
        sz = path.stat().st_size
    except OSError:
        return None
    if sz <= 0:
        return None
    w, h = _image_dims(path)
    if sz > max_bytes or max(w, h) > max_edge:
        jpg = _downscale_jpeg(path, max_edge=1024)
        if jpg and len(jpg) <= max_bytes:
            return {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(jpg).decode('ascii')}}
        return None
    raw = path.read_bytes()
    if len(raw) > max_bytes:
        return None
    return {'inlineData': {'mimeType': imgapi.mime(path), 'data': base64.b64encode(raw).decode('ascii')}}


def _extract_source_frame_part(source_job, data):
    """Return a Gemini inlineData dict from the source PNG or a middle keyframe of the source MP4."""
    is_img = (source_job['precision'] or '') == 'image-bf16'
    src_path = media.path(data, source_job['id'], is_img)
    if not src_path.is_file():
        return None
    if is_img:
        return _image_inline_part(src_path, 12 * 1024 * 1024)
    try:
        with media.FFMPEG_SLOTS:
            res = subprocess.run(
                ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-ss', '1.2', '-i', str(src_path),
                 '-frames:v', '1', '-vf', 'scale=min(960\\,iw):-2', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-q:v', '4', 'pipe:1'],
                capture_output=True, timeout=15,
            )
        if res.returncode == 0 and len(res.stdout) > 1000:
            return {'inlineData': {'mimeType': 'image/jpeg', 'data': base64.b64encode(res.stdout).decode('ascii')}}
    except Exception:
        pass
    return None


def _load_existing_ref_parts(source_job, data):
    ids = []
    if source_job['frame']:
        ids.append(source_job['frame'])
    try:
        ids.extend(json.loads(source_job['refs'] or '[]'))
    except Exception:
        pass
    try:
        for sh in json.loads(source_job['shots'] or '[]'):
            if isinstance(sh, dict):
                if sh.get('frame'):
                    ids.append(sh['frame'])
                ids.extend(sh.get('refs') or [])
    except Exception:
        pass
    out, seen = [], set()
    for rid in ids:
        if not isinstance(rid, str) or not rid or rid in seen:
            continue
        seen.add(rid)
        p = refs_mod.path(data, rid)
        if p and p.is_file():
            part = _image_inline_part(p, 10 * 1024 * 1024)
            if part:
                out.append(part)
        if len(out) >= 3:
            break
    return out


def build_remaster_plan(source_job, note, data, keys, fail):
    """Use Gemini 4 Neon multimodally on the rendered draft + refs + user note to write master-grade refined prompts."""
    is_img = (source_job['precision'] or '') == 'image-bf16'
    raw_shots = json.loads(source_job['shots'] or '[]')
    if not raw_shots:
        raw_shots = [{'prompt': source_job['brief'] or source_job['prompt'] or '', 'seconds': 0 if is_img else (source_job['seconds'] or 15)}]
    orig_prompts = [str(sh.get('h3_prompt') or sh.get('prompt') or '').strip() for sh in raw_shots]
    clean_note = str(note or '').strip()[:600]

    sys_txt = (
        '你是顶级商业广告与电影摄影指导。你正在对一条已生成的样片/概念图做「无损高阶精修重拍」。\n'
        '请结合所附的当前样片画面（第1张图）与原始人物/主体参考图（若有后续图），在严格保持原创意构图、角色身份、叙事节奏与原声设计不变的前提下，'
        '全面升级镜头语言、真实光学质感、微距皮肤/织物/器物材质、暗部光影层次、物理动作自然度与细节锐度；'
        '严禁加入任何屏幕花字、水印、字幕条或多余旁白，严禁使用暴力/危险/敏感隐喻词。\n'
        + ('输出严格 JSON：{"prompts":["精修后的完整生图提示词（180-320字中文，细节极高、无损质感）"],"summary":"18字内精修提升摘要"}'
           if is_img else
           f'原片共 {len(orig_prompts)} 镜，请逐镜精修并保持镜头数严格一致，输出严格 JSON：{{"prompts":["第1镜精修提示词",...],"summary":"18字内精修提升摘要"}}')
    )
    user_ctx = {
        '类型': '概念图高阶重绘' if is_img else f'{len(orig_prompts)}镜高阶重拍',
        '原创意': (source_job['brief'] or '')[:600],
        '原分镜提示词': orig_prompts,
        '用户精修要求': clean_note or '保持人物与主体高度一致，全面提升电影级光影质感、微距材质细节与画面纯净度',
    }
    parts = []
    frame_part = _extract_source_frame_part(source_job, data)
    if frame_part:
        parts.append(frame_part)
    parts.extend(_load_existing_ref_parts(source_job, data))
    parts.append({'text': json.dumps(user_ctx, ensure_ascii=False)})

    body = {
        'systemInstruction': {'parts': [{'text': sys_txt}]},
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {
            'maxOutputTokens': 2048,
            'temperature': 0.4,
            'responseMimeType': 'application/json',
            'responseSchema': {
                'type': 'OBJECT',
                'properties': {
                    'prompts': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
                    'summary': {'type': 'STRING'},
                },
                'required': ['prompts', 'summary'],
            },
        },
    }
    import inspire_fast
    obj, usage = inspire_fast._call_fast_json(keys, body, preferred_model=REFINE_MODEL, thinking_level='LOW', req_timeout=24, hedge=False)
    upgraded = [str(x).strip()[:3600] for x in (obj.get('prompts') or []) if str(x).strip()] if isinstance(obj, dict) else []
    summary = str((obj or {}).get('summary') or '').strip()[:100]
    if len(upgraded) != len(orig_prompts):
        # Graceful fallback: preserve original prompts + append lossless quality directive + user note.
        tail = f'。高阶精修要求：{clean_note or "电影级光学质感、真实皮肤与织物微距细节、高动态暗部层次、严格锁定原人物五官与构图，画面纯净无文字水印。"}'
        upgraded = [(p + tail)[:3600] for p in orig_prompts]
        summary = summary or '已按高阶光学质感与人物一致性强化精修提示词'
    out_shots = []
    for sh, up in zip(raw_shots, upgraded):
        nxt = dict(sh)
        nxt['prompt'] = up
        if 'h3_prompt' in nxt:
            nxt['h3_prompt'] = up
        out_shots.append(nxt)
    return out_shots, summary, usage


def _run_upscale_cmd(run_fn, args, job, out_dir, exts, profile, home):
    out_dir.mkdir(parents=True, exist_ok=True)
    code, out, err = run_fn(args, job=job, limit=300, home=home)
    if code != 0:
        msg = imgapi.scrub((out or err or f'exit {code}').strip()[-220:])
        raise RuntimeError(f'Flow 原生无损增强失败（{code}）：{msg}')
    files = sorted([p for p in out_dir.rglob('*') if p.is_file() and p.suffix.lower() in exts], key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        raise RuntimeError('Flow 原生增强已完成但未找到输出文件')
    return files[0]


def upscale_single_clip(job, job_id, shot_ix, scratch, run_fn, profile, home):
    """Upgrade a freshly rendered Flow video clip in-place to native 1080p Full HD (0 credits)."""
    assets = find_flow_assets(job_id, [(profile, home)])
    hit = next((a for a in assets if a['shot_ix'] == shot_ix and a['kind'] == 'video'), None)
    if not hit and len(assets) == 1:
        hit = assets[0]
    if not hit:
        return None
    up_dir = scratch / f'up1080-{shot_ix}'
    args = ['video', 'upscale', hit['media_id'], '--scale', '1080p', '--profile', hit['profile'], '--out', str(up_dir)]
    if hit['project_id']:
        args += ['--project', hit['project_id']]
    return _run_upscale_cmd(run_fn, args, job, up_dir, ('.mp4',), hit['profile'], hit['home'])


def maybe_upscale_pro_clip(job, jid, ix, total_shots, out, scratch, run_fn, beat_fn, profile, home):
    """Best-effort native 1080p enhancement for a freshly rendered refine_pro Flow shot."""
    try:
        beat_fn(job, int(4 + 85 * (ix + 0.7) / total_shots), f'Flow 1080p 精修增强第 {ix + 1}/{total_shots} 镜')
        up = upscale_single_clip(job, jid, ix, scratch, run_fn, profile, home)
        if up and up.is_file():
            os.replace(up, out)
            return True
    except Exception as exc:
        print('refine_pro 1080p skipped:', type(exc).__name__, imgapi.scrub(exc), flush=True)
    return False


def upscale_single_image(job, job_id, scratch, run_fn, profile, home):
    """Upgrade a freshly rendered Flow image to native 4K (falling back to 2K on non-Ultra accounts, 0 credits)."""
    assets = find_flow_assets(job_id, [(profile, home)])
    hit = next((a for a in assets if a['kind'] == 'image'), None) or (assets[0] if assets else None)
    if not hit:
        return None
    for scale in ('4k', '2k'):
        up_dir = scratch / f'upimg-{scale}'
        args = ['image', 'upscale', hit['media_id'], '--scale', scale, '--profile', hit['profile'], '--out', str(up_dir)]
        if hit['project_id']:
            args += ['--project', hit['project_id']]
        try:
            return _run_upscale_cmd(run_fn, args, job, up_dir, ('.png', '.jpg', '.jpeg', '.webp'), hit['profile'], hit['home']), scale.upper()
        except Exception as exc:
            if scale == '4k' and '22' in str(exc):
                continue
            raise
    return None


def _source_continued_flags(data, source_job_id, assets):
    """Read real per-shot continuation flags from the source job so hard-cut upscales keep -c:v copy."""
    n = len(assets)
    if n <= 1:
        return [False] * n
    default_flags = [False] + [True] * (n - 1)
    if not source_job_id:
        return default_flags
    db_path = Path(data) / 'studio.sqlite'
    if not db_path.is_file():
        return default_flags
    try:
        import db_runtime
        with db_runtime.ro_db(db_path, timeout=5.0, snapshot=True) as c:
            row = c.execute('SELECT shots, route FROM jobs WHERE id=?', (source_job_id,)).fetchone()
        if not row:
            return default_flags
        shots = json.loads(row['shots'] or '[]')
        if not isinstance(shots, list) or not shots:
            return default_flags
        route = row['route'] or ''
        flags = []
        for pos, asset in enumerate(assets):
            if pos == 0:
                flags.append(False)
                continue
            ix = asset.get('shot_ix')
            if isinstance(ix, int) and 0 <= ix < len(shots) and isinstance(shots[ix], dict):
                sh = shots[ix]
                if sh.get('frame'):
                    flags.append(False)
                elif route == 'continuous':
                    flags.append(True)
                else:
                    flags.append(not bool(sh.get('cut')))
            else:
                flags.append(True)
        return flags
    except Exception:
        return default_flags


def run_video_upscale(job, source_job_id, scratch, run_fn, beat_fn, slots, data):
    """Lossless Flow native 1080p upscale of every shot in an existing Flow video, preserving original audio."""
    homes = [(s[0], s[1]) for s in slots]
    assets = [a for a in find_flow_assets(source_job_id, homes) if a['kind'] == 'video']
    if not assets:
        raise RuntimeError('未在 Flow 媒体库找到原片编号（仅 Flow 生成视频支持免重拍 1080p 直出，请改用「高阶模型重拍」）')
    clips = []
    for idx, asset in enumerate(assets):
        beat_fn(job, int(10 + 75 * idx / len(assets)), f'Flow 原生 1080p 无损精修第 {idx + 1}/{len(assets)} 镜')
        up_dir = scratch / f'src-up-{idx}'
        args = ['video', 'upscale', asset['media_id'], '--scale', '1080p', '--profile', asset['profile'], '--out', str(up_dir)]
        if asset['project_id']:
            args += ['--project', asset['project_id']]
        mp4 = _run_upscale_cmd(run_fn, args, job, up_dir, ('.mp4',), asset['profile'], asset['home'])
        clips.append(mp4)
    beat_fn(job, 92, '正在无损封装 1080p 成片')
    out_mp4 = data / 'media' / ('put-refine-' + job['id'] + '.part')
    if len(clips) == 1:
        os.replace(clips[0], out_mp4)
    else:
        continued = _source_continued_flags(data, source_job_id, assets)
        media.stitch(clips, out_mp4, continued)
    return out_mp4, f'已完成 Flow 原生 1080p 无损增强（{len(clips)} 镜，保留 100% 原声与构图）'


def run_image_upscale(job, source_job_id, scratch, run_fn, beat_fn, slots):
    """Lossless Flow native 4K/2K upscale of an existing Flow image (returns (path, scale) or None if non-Flow)."""
    homes = [(s[0], s[1]) for s in slots]
    assets = [a for a in find_flow_assets(source_job_id, homes) if a['kind'] == 'image']
    if not assets:
        return None, ''
    hit = assets[0]
    for scale in ('4k', '2k'):
        beat_fn(job, 35, f'Flow 原生 {scale.upper()} 无损超分精修中')
        up_dir = scratch / f'src-imgup-{scale}'
        args = ['image', 'upscale', hit['media_id'], '--scale', scale, '--profile', hit['profile'], '--out', str(up_dir)]
        if hit['project_id']:
            args += ['--project', hit['project_id']]
        try:
            fp = _run_upscale_cmd(run_fn, args, job, up_dir, ('.png', '.jpg', '.jpeg', '.webp'), hit['profile'], hit['home'])
            return fp, scale.upper()
        except Exception as exc:
            if scale == '4k' and '22' in str(exc):
                continue
            raise
    return None, ''


def run_image_refine(job, qual, shot, prompt, aspect, files, out, scratch, eng, force_api, flow_signed_in,
                     render_fn, image_args_fn, run_fn, beat_fn, slots_fn, profile, home):
    """Execute Flow 4K upscale / Flow Nano-Pro 4K / Pro-2K API image refinement without bloating flow_worker.py."""
    import time
    if qual == 'refine_upscale' and not force_api and flow_signed_in:
        try:
            fp_up, sc = run_image_upscale(job, shot.get('refine_source') or '', scratch, run_fn, beat_fn, slots_fn())
            if fp_up and fp_up.is_file():
                imgapi.save_png(fp_up, out)
                lbl = f'Flow {sc} 无损精修'
                return lbl, lbl, f'已完成 Flow 原生 {sc} 无损超分精修', None
        except Exception as exc:
            if exc.__class__.__name__ == 'LeaseLost' or eng == 'flow':
                raise
            print('flow image upscale fallback to Pro 2K:', type(exc).__name__, imgapi.scrub(exc), flush=True)

    if qual == 'refine_pro' and not force_api and eng not in ('gemini', 'openai') and flow_signed_in:
        try:
            beat_fn(job, 12, 'Flow Nano Banana Pro 正在精修重绘')
            req_fp = scratch / 'flow.png'
            t0 = time.monotonic()
            source = render_fn(job, image_args_fn(aspect, req_fp, files, profile=profile, model='nano-pro') + ['--', prompt], req_fp, '图片精修', profile=profile, home=home)
            lbl = 'Flow Nano Banana Pro 精修'
            try:
                beat_fn(job, 65, 'Flow 4K 原生超分精修中')
                up_res = upscale_single_image(job, job['id'], scratch, run_fn, profile, home)
                if up_res and up_res[0] and up_res[0].is_file():
                    source, sc = up_res
                    lbl = f'Flow Nano Banana Pro · {sc} 精修'
            except Exception as exc:
                print('refine_pro image 4k skipped:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            imgapi.save_png(source, out)
            return lbl, lbl, '', {'provider': 'flow', 'model': 'nano-pro', 'key_label': profile, 'image_count': 1, 'elapsed_ms': int((time.monotonic() - t0) * 1000)}
        except Exception as exc:
            if exc.__class__.__name__ == 'LeaseLost' or eng == 'flow':
                raise
            print('flow nano-pro fallback to API Pro 2K:', type(exc).__name__, imgapi.scrub(exc), flush=True)
            out.unlink(missing_ok=True)

    if eng == 'flow':
        raise RuntimeError('指定 Flow 的精修无法完成，未切换通道')
    beat_fn(job, 25, '正在通过高阶 Pro 2K 图像模型精修')
    t0 = time.monotonic()
    name, trail = imgapi.render_pro(prompt, aspect, files, out)
    u = imgapi.pop_usage() or {'provider': 'gemini', 'model': imgapi.PRO_GEMINI_MODEL, 'image_count': 1}
    u['elapsed_ms'] = int((time.monotonic() - t0) * 1000)
    return name, name, '；'.join(trail), u
