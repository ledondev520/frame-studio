"""Segment stitching, parallel ffprobe, last-frame extraction, and seam checks."""
import base64
import concurrent.futures
import fractions
import io
import json
import os
import subprocess
import threading
from pathlib import Path

FPS = 24
EDGE_FADE = 0.015   # seconds of audio micro-fade on outer edges & hard cuts to prevent clicks
SEAM_BLEND = 1 / FPS  # 1-frame (41.7ms) synchronized visual xfade + audio acrossfade on continuous i2v joins
JUMP_MIN = 14.0     # mean grey-level change (0-255) between neighbouring frames that is never just motion
JUMP_RATIO = 4.0    # ... and it must also stand out from the video's own frame-to-frame change


def _probe(media_mod, path, entries, stream):
    o = media_mod.subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', stream, '-show_entries', entries,
         '-of', 'default=nw=1:nk=1', str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    return o


def _parse_rate(raw):
    try:
        s = str(raw or '').strip()
        if not s or s == '0/0':
            return None
        if '/' in s:
            n, d = s.split('/', 1)
            ni, di = int(n), int(d)
            return fractions.Fraction(ni, di) if ni > 0 and di > 0 else None
        f = fractions.Fraction(s)
        return f if f > 0 else None
    except Exception:
        return None


def _stream_sig(media_mod, p):
    r = media_mod.subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries',
         'format=duration:stream=codec_type,codec_name,profile,width,height,pix_fmt,r_frame_rate,avg_frame_rate,time_base,sample_rate,channels,duration',
         '-of', 'json', str(p)],
        capture_output=True, text=True, check=True, timeout=20,
    )
    d = json.loads(r.stdout)
    vs = next((s for s in d.get('streams', []) if s.get('codec_type') == 'video'), {})
    au = next((s for s in d.get('streams', []) if s.get('codec_type') == 'audio'), None)
    dur = float((d.get('format') or {}).get('duration') or 0)
    vdur = float(vs.get('duration') or dur or 0)
    rf, af = _parse_rate(vs.get('r_frame_rate')), _parse_rate(vs.get('avg_frame_rate'))
    prof, tb = vs.get('profile') or '', vs.get('time_base') or ''
    vfr = (rf is None or af is None or rf != af)
    rfs = f'{rf.numerator}/{rf.denominator}' if rf else ''
    return {
        'v': (vs.get('codec_name'), int(vs.get('width') or 0), int(vs.get('height') or 0), vs.get('pix_fmt'), rfs, prof, tb),
        'a': (au.get('codec_name'), str(au.get('sample_rate') or ''), int(au.get('channels') or 0)) if au else None,
        'w': int(vs.get('width') or 0), 'h': int(vs.get('height') or 0), 'dur': dur, 'vdur': vdur,
        'profile': prof, 'time_base': tb, 'vfr': vfr,
    }


def probe_sigs_parallel(media_mod, clips):
    if len(clips) <= 1:
        return [media_mod._stream_sig(p) for p in clips]
    workers = min(6, len(clips))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(media_mod._stream_sig, clips))


def _try_stitch_copy_with_sigs(media_mod, clips, dest, sigs=None):
    """Fast lossless video concat (-c:v copy) for hard-cut CFR clips with identical video stream specs."""
    if sigs is None:
        try:
            sigs = probe_sigs_parallel(media_mod, clips)
        except Exception:
            return None, None
    v0 = sigs[0]['v'] if sigs else ()
    if not sigs or not v0[0] or sigs[0]['w'] <= 0 or sigs[0]['h'] <= 0 or not v0[3] or not v0[4] or len(v0) < 7 or not v0[6] or v0[6] == '0/0':
        return None, sigs
    if any(s.get('vfr') for s in sigs) or not all(s['v'] == v0 for s in sigs[1:]):
        return None, sigs
    times = []
    cur = 0.0
    for i, s in enumerate(sigs):
        if i > 0:
            times.append(cur)
        cur += s['vdur']
    dst = Path(dest)
    lst = dst.with_name(f'{dst.name}.{os.getpid()}.{threading.get_ident()}.concat.txt')
    try:
        lst.write_text(''.join("file '" + str(Path(p).resolve()).replace("'", "'\\''") + "'\n" for p in clips), encoding='utf-8')
        if len(clips) == 1 and sigs[0]['a'] is not None:
            cmd = [
                'ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(lst),
                '-map', '0:v:0', '-map', '0:a:0', '-c:v', 'copy', '-c:a', 'copy', '-movflags', '+faststart', '-f', 'mp4', str(dst),
            ]
        else:
            cmd = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(lst)]
            for p in clips:
                cmd += ['-i', str(p)]
            aparts = []
            alabels = []
            extra = 1 + len(clips)
            for i, s in enumerate(sigs):
                vdur = max(0.05, s['vdur'])
                if s['a'] is None:
                    cmd += ['-f', 'lavfi', '-t', f'{vdur:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
                    asrc = extra
                    extra += 1
                else:
                    asrc = 1 + i
                fd = min(EDGE_FADE, vdur * 0.25)
                aparts.append(
                    f'[{asrc}:a:0]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,'
                    f'apad,atrim=end={vdur:.6f},afade=t=in:d={fd:.4f},afade=t=out:st={max(vdur - fd, 0):.6f}:d={fd:.4f}[a{i}]'
                )
                alabels.append(f'[a{i}]')
            if len(clips) == 1:
                a_out = '[a0]'
            else:
                aparts.append(f'{"".join(alabels)}concat=n={len(clips)}:v=0:a=1[aout]')
                a_out = '[aout]'
            cmd += ['-filter_complex', ';'.join(aparts), '-map', '0:v:0', '-map', a_out,
                    '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', '-f', 'mp4', str(dst)]
        with media_mod.FFMPEG_SLOTS:
            r = media_mod.subprocess.run(cmd, capture_output=True, timeout=120)
        if r.returncode == 0 and dst.is_file() and dst.stat().st_size > 1024:
            with dst.open('rb') as f:
                if media_mod.video_file(f, dst.stat().st_size):
                    return times, sigs
        dst.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        dst.unlink(missing_ok=True)
    finally:
        lst.unlink(missing_ok=True)
    return None, sigs


def _try_stitch_copy(media_mod, clips, dest):
    times, _ = _try_stitch_copy_with_sigs(media_mod, clips, dest)
    return times


def stitch(media_mod, clips, dest, continued):
    """Join clips in order into one MP4 with no visible or audible seam."""
    sigs = None
    if clips and not any(continued[1:]):
        fast_times, sigs = _try_stitch_copy_with_sigs(media_mod, clips, dest)
        if fast_times is not None:
            return fast_times
    if sigs is None:
        try:
            sigs = probe_sigs_parallel(media_mod, clips)
        except Exception:
            sigs = None
    if sigs and sigs[0]['w'] > 0 and sigs[0]['h'] > 0:
        w, h = sigs[0]['w'], sigs[0]['h']
    else:
        w, h = [int(x) for x in media_mod._probe(clips[0], 'stream=width,height', 'v:0')[:2]]
    cmd = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error']
    parts = []
    times = []
    durs = []
    extra = len(clips)
    for p in clips:
        cmd += ['-i', str(p)]
    for i, p in enumerate(clips):
        if sigs and i < len(sigs):
            vdur = float(sigs[i]['vdur'] or sigs[i]['dur'] or 0)
            has_audio = sigs[i]['a'] is not None
        else:
            vdur = float((media_mod._probe(p, 'stream=duration', 'v:0') or media_mod._probe(p, 'format=duration', 'v:0') or ['0'])[0])
            has_audio = bool(media_mod._probe(p, 'stream=codec_type', 'a:0'))
        if not has_audio:
            cmd += ['-f', 'lavfi', '-t', f'{vdur:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
            asrc = extra
            extra += 1
        else:
            asrc = i
        fade_in = not continued[i]
        fade_out = (i == len(clips) - 1) or (not continued[i + 1])
        af = f'[{asrc}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,atrim=end={vdur:.5f}'
        if fade_in:
            af += f',afade=t=in:d={EDGE_FADE}'
        if fade_out:
            af += f',afade=t=out:st={max(vdur - EDGE_FADE, 0):.5f}:d={EDGE_FADE}'
        parts.append(f'[{i}:v]setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS},scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]')
        parts.append(af + f'[a{i}]')
        durs.append(vdur)
    if len(clips) == 1:
        v_out, a_out = 'v0', 'a0'
    else:
        v_cur, a_cur, cur_dur = 'v0', 'a0', durs[0]
        for i in range(1, len(clips)):
            nv, na = f'vx{i}', f'ax{i}'
            if continued[i] and cur_dur > SEAM_BLEND * 2 and durs[i] > SEAM_BLEND * 2:
                off = cur_dur - SEAM_BLEND
                times.append(off + SEAM_BLEND / 2)
                parts.append(f'[{v_cur}][v{i}]xfade=transition=fade:duration={SEAM_BLEND:.6f}:offset={off:.6f},settb=1/{FPS}[{nv}]')
                parts.append(f'[{a_cur}][a{i}]acrossfade=d={SEAM_BLEND:.6f}:c1=tri:c2=tri[{na}]')
                cur_dur = off + durs[i]
            else:
                times.append(cur_dur)
                parts.append(f'[{v_cur}][{a_cur}][v{i}][a{i}]concat=n=2:v=1:a=1[vc{i}][{na}];[vc{i}]fps={FPS},settb=1/{FPS}[{nv}]')
                cur_dur += durs[i]
            v_cur, a_cur = nv, na
        v_out, a_out = v_cur, a_cur
    cmd += ['-filter_complex', ';'.join(parts), '-map', f'[{v_out}]', '-map', f'[{a_out}]',
            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-c:a', 'aac', '-b:a', '192k',
            '-movflags', '+faststart', '-f', 'mp4', str(dest)]
    with media_mod.FFMPEG_SLOTS:
        media_mod.subprocess.run(cmd, check=True, capture_output=True)
    return times


def _frames(media_mod, path, start, n, size=(64, 36)):
    o = media_mod.subprocess.run(
        ['ffmpeg', '-nostdin', '-loglevel', 'error', '-ss', f'{max(start, 0):.4f}', '-i', str(path),
         '-frames:v', str(n), '-vf', f'scale={size[0]}:{size[1]},format=gray', '-f', 'rawvideo', '-'],
        capture_output=True, check=True,
    ).stdout
    k = size[0] * size[1]
    return [o[i:i + k] for i in range(0, len(o) - k + 1, k)]


def _diff(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def _thumb_jpeg_pil(png_bytes, max_edge=240):
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png_bytes)) as im:
            rgb = im.convert('RGB')
            rgb.thumbnail((max_edge, max_edge), Image.Resampling.BILINEAR)
            buf = io.BytesIO()
            rgb.save(buf, format='JPEG', quality=82)
            out = buf.getvalue()
            return out if len(out) > 100 else b''
    except Exception:
        return b''


def extract_frame_at(media_mod, mp4_path, at_sec=None):
    """Extract a specific timestamp frame (or final frame when at_sec is None) as PNG bytes plus 240px JPEG data URL."""
    if at_sec is None:
        return extract_last_frame(media_mod, mp4_path)
    ts = max(0.0, float(at_sec))
    png_bytes = b''
    with media_mod.FFMPEG_SLOTS:
        r = media_mod.subprocess.run(
            ['ffmpeg', '-nostdin', '-v', 'error', '-ss', f'{ts:.3f}', '-i', str(mp4_path),
             '-update', '1', '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
            capture_output=True, timeout=20,
        )
        if r.returncode == 0 and len(r.stdout) > 100 and r.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
            png_bytes = r.stdout
    if not png_bytes:
        return extract_last_frame(media_mod, mp4_path)
    thumb_b64 = ''
    jpg_bytes = _thumb_jpeg_pil(png_bytes, 240)
    if not jpg_bytes:
        with media_mod.FFMPEG_SLOTS:
            tr = media_mod.subprocess.run(
                ['ffmpeg', '-nostdin', '-v', 'error', '-f', 'png_pipe', '-i', 'pipe:0',
                 '-vf', "scale='min(iw,240)':'min(ih,240)':force_original_aspect_ratio=decrease",
                 '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-q:v', '5', 'pipe:1'],
                input=png_bytes, capture_output=True, timeout=15,
            )
            if tr.returncode == 0 and len(tr.stdout) > 100:
                jpg_bytes = tr.stdout
    if jpg_bytes:
        thumb_b64 = 'data:image/jpeg;base64,' + base64.b64encode(jpg_bytes).decode('ascii')
    return png_bytes, thumb_b64


def extract_last_frame(media_mod, mp4_path):
    """Extract the final frame of an MP4 as full-resolution PNG bytes plus a compact 240px JPEG data URL."""
    png_bytes = b''
    with media_mod.FFMPEG_SLOTS:
        for off in ('-0.12', '-0.5', '-1.5'):
            r = media_mod.subprocess.run(
                ['ffmpeg', '-nostdin', '-v', 'error', '-sseof', off, '-i', str(mp4_path),
                 '-update', '1', '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
                capture_output=True, timeout=20,
            )
            if r.returncode == 0 and len(r.stdout) > 100 and r.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
                png_bytes = r.stdout
                break
        if not png_bytes:
            r = media_mod.subprocess.run(
                ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(mp4_path),
                 '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'],
                capture_output=True, timeout=20,
            )
            if r.returncode == 0 and r.stdout.startswith(b'\x89PNG\r\n\x1a\n'):
                png_bytes = r.stdout
    if not png_bytes:
        raise ValueError('无法读取视频尾帧')
    thumb_b64 = ''
    jpg_bytes = _thumb_jpeg_pil(png_bytes, 240)
    if not jpg_bytes:
        with media_mod.FFMPEG_SLOTS:
            tr = media_mod.subprocess.run(
                ['ffmpeg', '-nostdin', '-v', 'error', '-f', 'png_pipe', '-i', 'pipe:0',
                 '-vf', "scale='min(iw,240)':'min(ih,240)':force_original_aspect_ratio=decrease",
                 '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-q:v', '5', 'pipe:1'],
                input=png_bytes, capture_output=True, timeout=15,
            )
            if tr.returncode == 0 and len(tr.stdout) > 100:
                jpg_bytes = tr.stdout
    if jpg_bytes:
        thumb_b64 = 'data:image/jpeg;base64,' + base64.b64encode(jpg_bytes).decode('ascii')
    return png_bytes, thumb_b64


def stitch_lossless(media_mod, clips, dest, crossfade=False):
    """Stitch multiple videos cleanly: true zero-reencode -c copy when specs match, otherwise CRF 15 master."""
    sigs = probe_sigs_parallel(media_mod, clips)
    total_dur = sum(s['dur'] for s in sigs)
    same_spec = (
        len(clips) >= 2 and sigs[0]['w'] > 0 and len(sigs[0]['v']) >= 7
        and bool(sigs[0]['v'][6]) and sigs[0]['v'][6] != '0/0'
        and not any(s.get('vfr') for s in sigs)
        and all(s['v'] == sigs[0]['v'] and s['a'] == sigs[0]['a'] for s in sigs[1:])
    )
    if same_spec and not crossfade:
        lst = Path(dest).with_suffix('.concat.txt')
        try:
            lst.write_text(''.join("file '" + str(Path(p).resolve()).replace("'", "'\\''") + "'\n" for p in clips), encoding='utf-8')
            with media_mod.FFMPEG_SLOTS:
                r = media_mod.subprocess.run(
                    ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(lst),
                     '-map', '0:v:0', '-map', '0:a:0?', '-c', 'copy', '-movflags', '+faststart', '-f', 'mp4', str(dest)],
                    capture_output=True, timeout=120,
                )
            if r.returncode == 0 and Path(dest).is_file() and Path(dest).stat().st_size > 1024:
                with Path(dest).open('rb') as f:
                    if media_mod.video_file(f, Path(dest).stat().st_size):
                        return {'mode': 'stream_copy', 'duration': round(total_dur, 2), 'w': sigs[0]['w'], 'h': sigs[0]['h']}
        finally:
            lst.unlink(missing_ok=True)
    port = sigs[0]['h'] > sigs[0]['w']
    best = max(sigs, key=lambda s: s['w'] * s['h'])
    tw, th = best['w'] or 1280, best['h'] or 720
    if port and tw > th:
        tw, th = th, tw
    elif not port and th > tw:
        tw, th = th, tw
    tw = max(2, (tw // 2) * 2)
    th = max(2, (th // 2) * 2)
    cmd = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error']
    parts = []
    extra = len(clips)
    durs = []
    for p in clips:
        cmd += ['-i', str(p)]
    for i, s in enumerate(sigs):
        vdur = max(0.2, s['dur'])
        if s['a'] is None:
            cmd += ['-f', 'lavfi', '-t', f'{vdur:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
            asrc = extra
            extra += 1
        else:
            asrc = i
        af = f'[{asrc}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,atrim=end={vdur:.5f}'
        if not crossfade or i == 0:
            af += f',afade=t=in:d={EDGE_FADE}'
        if not crossfade or i == len(clips) - 1:
            af += f',afade=t=out:st={max(vdur - EDGE_FADE, 0):.5f}:d={EDGE_FADE}'
        parts.append(f'[{i}:v]setpts=PTS-STARTPTS,fps={FPS},settb=1/{FPS},scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]')
        parts.append(af + f'[a{i}]')
        durs.append(vdur)
    v_cur, a_cur, cur_dur = 'v0', 'a0', durs[0]
    xf = 0.25
    for i in range(1, len(clips)):
        nv, na = f'vx{i}', f'ax{i}'
        if crossfade and cur_dur > xf * 2 and durs[i] > xf * 2:
            off = cur_dur - xf
            parts.append(f'[{v_cur}][v{i}]xfade=transition=fade:duration={xf:.4f}:offset={off:.4f},settb=1/{FPS}[{nv}]')
            parts.append(f'[{a_cur}][a{i}]acrossfade=d={xf:.4f}:c1=tri:c2=tri[{na}]')
            cur_dur = off + durs[i]
        else:
            parts.append(f'[{v_cur}][{a_cur}][v{i}][a{i}]concat=n=2:v=1:a=1[vc{i}][{na}];[vc{i}]fps={FPS},settb=1/{FPS}[{nv}]')
            cur_dur += durs[i]
        v_cur, a_cur = nv, na
    cmd += ['-filter_complex', ';'.join(parts), '-map', f'[{v_cur}]', '-map', f'[{a_cur}]',
            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '15', '-c:a', 'aac', '-b:a', '256k',
            '-movflags', '+faststart', '-f', 'mp4', str(dest)]
    with media_mod.FFMPEG_SLOTS:
        media_mod.subprocess.run(cmd, check=True, capture_output=True, timeout=300)
    return {'mode': 'crf15_master', 'duration': round(cur_dur, 2), 'w': tw, 'h': th}


def join_report(media_mod, path, times):
    """Check every join of the final video for a visible jump using parallel frame reads."""
    end = float(media_mod._probe(path, 'format=duration', 'v:0')[0])
    mids = [(a + b) / 2 for a, b in zip([0.0] + times, times + [end])]
    jobs = [('m', m, 5) for m in mids] + [('j', t - 3 / FPS, 7) for t in times]
    if len(jobs) <= 1:
        frames_list = [media_mod._frames(path, st, n) for _, st, n in jobs]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(jobs))) as ex:
            frames_list = list(ex.map(lambda item: media_mod._frames(path, item[1], item[2]), jobs))
    mid_frames = frames_list[:len(mids)]
    join_frames = frames_list[len(mids):]
    base = []
    for f in mid_frames:
        base += [_diff(a, b) for a, b in zip(f, f[1:])]
    baseline = sorted(base)[len(base) // 2] if base else 0.0
    joins = []
    for t, f in zip(times, join_frames):
        joins.append({'t': round(t, 2), 'diff': round(max((_diff(a, b) for a, b in zip(f, f[1:])), default=0.0), 2)})
    jumps = [i + 1 for i, j in enumerate(joins) if j['diff'] > max(JUMP_MIN, JUMP_RATIO * baseline)]
    return {'joins': joins, 'baseline': round(baseline, 2), 'jumps': jumps, 'ok': not jumps}
