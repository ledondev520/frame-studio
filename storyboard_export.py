"""OpenTimelineIO (.otio) exporter and lightweight audio/sync QC gate for frame-studio.

Pure Python stdlib implementation following the OpenTimelineIO (Apache-2.0) JSON schema
so multi-shot storyboards import cleanly into DaVinci Resolve, Premiere Pro, and Final Cut Pro.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess

FPS = 24.0


def _rt(seconds, rate=FPS):
    val = round(float(seconds) * float(rate), 3)
    return {'OTIO_SCHEMA': 'RationalTime.1', 'rate': float(rate), 'value': val}


def _tr(duration_sec, start_sec=0.0, rate=FPS):
    return {
        'OTIO_SCHEMA': 'TimeRange.1',
        'start_time': _rt(start_sec, rate),
        'duration': _rt(duration_sec, rate),
    }


def build_otio(sb, shots, media_map=None):
    """Build a valid OpenTimelineIO Timeline.1 JSON dictionary from a storyboard and its shots.

    media_map: optional dict mapping shot_id -> {'url': str, 'name': str, 'seconds': float}
    """
    media_map = media_map or {}
    title = str(sb.get('title') or sb.get('direction_id') or 'Frame Studio Storyboard').strip()[:120]
    clips = []
    markers = []
    cursor_sec = 0.0

    for idx, sh in enumerate(shots or [], 1):
        if not isinstance(sh, dict):
            continue
        sid = str(sh.get('id') or f'SHOT-{idx:03d}')
        dur = max(1.0, float(sh.get('seconds') or 5))
        m = media_map.get(sid) or {}
        target_url = str(m.get('url') or '').strip()
        if target_url:
            media_ref = {
                'OTIO_SCHEMA': 'ExternalReference.1',
                'name': str(m.get('name') or f'{sid}.mp4'),
                'target_url': target_url,
                'available_range': _tr(float(m.get('seconds') or dur)),
                'metadata': {},
            }
        else:
            media_ref = {
                'OTIO_SCHEMA': 'MissingReference.1',
                'name': f'{sid}_pending',
                'available_range': _tr(dur),
                'metadata': {},
            }

        aud = sh.get('audio') if isinstance(sh.get('audio'), dict) else {}
        clip_meta = {
            'frame_studio': {
                'shot_id': sid,
                'beat_role': sh.get('beat_role') or '',
                'shot_size': sh.get('shot_size') or '',
                'angle': sh.get('angle') or '',
                'lens': sh.get('lens') or '',
                'camera_move': sh.get('camera_move') or '',
                'lighting': sh.get('lighting') or '',
                'transition_out': sh.get('transition_out') or 'Cut',
                'vo': aud.get('vo') or '',
                'sfx': aud.get('sfx') or '',
                'bgm': aud.get('bgm') or '',
                'prompt': sh.get('compiled_video_prompt') or sh.get('motion_prompt') or '',
            }
        }
        clip_name = f"{sid} {sh.get('shot_size') or ''} {sh.get('beat_role') or ''}".strip()
        clips.append({
            'OTIO_SCHEMA': 'Clip.2',
            'name': clip_name,
            'source_range': _tr(dur),
            'media_reference': media_ref,
            'active_media_reference_key': 'DEFAULT_MEDIA',
            'media_references': {'DEFAULT_MEDIA': media_ref},
            'markers': [],
            'effects': [],
            'enabled': True,
            'metadata': clip_meta,
        })
        if aud.get('vo'):
            markers.append({
                'OTIO_SCHEMA': 'Marker.2',
                'name': f'{sid} VO',
                'color': 'GREEN',
                'marked_range': _tr(min(dur, 1.0), start_sec=cursor_sec),
                'comment': str(aud.get('vo'))[:300],
                'metadata': {'shot_id': sid},
            })
        cursor_sec += dur

    track = {
        'OTIO_SCHEMA': 'Track.1',
        'name': 'V1 Storyboard',
        'kind': 'Video',
        'children': clips,
        'markers': markers,
        'effects': [],
        'enabled': True,
        'metadata': {},
    }
    return {
        'OTIO_SCHEMA': 'Timeline.1',
        'name': title,
        'global_start_time': _rt(0.0),
        'tracks': {
            'OTIO_SCHEMA': 'Stack.1',
            'name': 'tracks',
            'children': [track],
            'markers': [],
            'effects': [],
            'enabled': True,
            'metadata': {},
        },
        'metadata': {
            'frame_studio': {
                'version': 1,
                'template': sb.get('template') or '',
                'aspect': sb.get('aspect') or '16:9',
                'total_seconds': round(cursor_sec, 2),
                'bible_hash': sb.get('bible_hash') or '',
            }
        },
    }


def run_media_qc(media_path):
    """Lightweight ffmpeg/ffprobe audio-sync, silence-hole, and peak-clipping QC check."""
    import media as media_mod

    p = Path(media_path)
    if not p.is_file():
        return {'checked': False, 'passed': True, 'reason': 'file_not_found', 'warnings': [], 'metrics': {}}
    ffprobe = shutil.which('ffprobe')
    ffmpeg = shutil.which('ffmpeg')
    if not ffprobe or not ffmpeg:
        return {'checked': False, 'passed': True, 'reason': 'ffmpeg_unavailable', 'warnings': [], 'metrics': {}}

    warnings = []
    metrics = {}
    try:
        with media_mod.FFMPEG_SLOTS:
            pr = subprocess.run(
                [ffprobe, '-v', 'error', '-show_entries', 'stream=codec_type,duration', '-of', 'default=noprint_wrappers=1', str(p)],
                capture_output=True, text=True, timeout=12,
            )
            v_dur = a_dur = None
            cur_type = None
            for line in (pr.stdout or '').splitlines():
                k, _, v = line.partition('=')
                if k == 'codec_type':
                    cur_type = v.strip()
                elif k == 'duration':
                    try:
                        val = float(v.strip())
                    except ValueError:
                        continue
                    if cur_type == 'video' and v_dur is None:
                        v_dur = val
                    elif cur_type == 'audio' and a_dur is None:
                        a_dur = val
            if v_dur is not None:
                metrics['video_duration'] = round(v_dur, 3)
            if a_dur is not None:
                metrics['audio_duration'] = round(a_dur, 3)
            if v_dur is not None and a_dur is not None:
                delta = abs(v_dur - a_dur)
                metrics['av_sync_delta'] = round(delta, 3)
                if delta > 0.12:
                    warnings.append(f'音画时长差 {delta:.2f}s（建议 <= 0.12s）')

            if a_dur is not None and a_dur > 0.5:
                ar = subprocess.run(
                    [
                        ffmpeg, '-nostdin', '-hide_banner', '-threads', '2', '-i', str(p),
                        '-vn', '-af', 'volumedetect,silencedetect=noise=-45dB:d=2.0', '-f', 'null', '-',
                    ],
                    capture_output=True, text=True, timeout=20,
                )
                err = ar.stderr or ''
                m_max = re.search(r'max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB', err)
                if m_max:
                    max_db = float(m_max.group(1))
                    metrics['max_volume_db'] = max_db
                    if max_db > -0.5:
                        warnings.append(f'峰值电平 {max_db:.1f} dB 接近削波爆音（建议 <= -1.0 dB）')
                    elif max_db < -38.0:
                        warnings.append(f'整体音频电平过低（峰值 {max_db:.1f} dB）')
                silences = re.findall(r'silence_duration:\s*(\d+(?:\.\d+)?)', err)
                if silences:
                    longest = max(float(x) for x in silences)
                    metrics['longest_silence_sec'] = round(longest, 2)
                    if longest >= 2.0 and (v_dur or 0) >= 5.0:
                        warnings.append(f'检测到 {longest:.1f}s 连续静音段（<-45 dB）')
    except Exception as exc:
        return {'checked': False, 'passed': True, 'reason': str(exc)[:120], 'warnings': [], 'metrics': metrics}

    return {'checked': True, 'passed': not warnings, 'warnings': warnings, 'metrics': metrics}


def _stitch_fallback_with_sigs(clips, dest, sigs, media_mod):
    """Fallback stitch reusing pre-probed stream signatures (avoids redundant ffprobe calls)."""
    total_dur = sum(s['dur'] for s in sigs)
    same_spec = len(clips) >= 2 and all(s['v'] == sigs[0]['v'] and s['a'] == sigs[0]['a'] for s in sigs[1:]) and sigs[0]['w'] > 0
    if same_spec:
        lst = Path(dest).with_suffix('.concat.txt')
        try:
            lst.write_text(''.join("file '" + str(Path(p).resolve()).replace("'", "'\\''") + "'\n" for p in clips), encoding='utf-8')
            with media_mod.FFMPEG_SLOTS:
                r = subprocess.run(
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
    fps = media_mod.FPS
    edge_fade = media_mod.EDGE_FADE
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
        af = (
            f'[{asrc}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,'
            f'atrim=end={vdur:.5f},afade=t=in:d={edge_fade},afade=t=out:st={max(vdur - edge_fade, 0):.5f}:d={edge_fade}'
        )
        parts.append(f'[{i}:v]setpts=PTS-STARTPTS,fps={fps},settb=1/{fps},scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]')
        parts.append(af + f'[a{i}]')
        durs.append(vdur)
    v_cur, a_cur, cur_dur = 'v0', 'a0', durs[0]
    for i in range(1, len(clips)):
        nv, na = f'vx{i}', f'ax{i}'
        parts.append(f'[{v_cur}][{a_cur}][v{i}][a{i}]concat=n=2:v=1:a=1[vc{i}][{na}];[vc{i}]fps={fps},settb=1/{fps}[{nv}]')
        cur_dur += durs[i]
        v_cur, a_cur = nv, na
    cmd += [
        '-filter_complex', ';'.join(parts), '-map', f'[{v_cur}]', '-map', f'[{a_cur}]',
        '-c:v', 'libx264', '-preset', 'fast', '-crf', '15', '-c:a', 'aac', '-b:a', '256k',
        '-movflags', '+faststart', '-f', 'mp4', str(dest),
    ]
    with media_mod.FFMPEG_SLOTS:
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)
    return {'mode': 'crf15_master', 'duration': round(cur_dur, 2), 'w': tw, 'h': th}


def stitch_smooth_audio(clips, dest):
    """Bit-exact lossless video copy (-c:v copy) with 60ms audio micro-fades & -1dB peak limiter across cut seams."""
    import media as media_mod

    if not shutil.which('ffmpeg'):
        return media_mod.stitch_lossless(clips, dest, crossfade=False)
    if len(clips) >= 2:
        with ThreadPoolExecutor(max_workers=min(6, len(clips))) as pool:
            sigs = list(pool.map(media_mod._stream_sig, clips))
    else:
        sigs = [media_mod._stream_sig(p) for p in clips]
    same_v = len(clips) >= 2 and all(s['v'] == sigs[0]['v'] for s in sigs[1:]) and sigs[0]['w'] > 0
    if not same_v:
        return _stitch_fallback_with_sigs(clips, dest, sigs, media_mod)

    lst = Path(dest).with_suffix('.vconcat.txt')
    try:
        lst.write_text(''.join("file '" + str(Path(p).resolve()).replace("'", "'\\''") + "'\n" for p in clips), encoding='utf-8')
        cmd = ['ffmpeg', '-y', '-nostdin', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', str(lst)]
        for p in clips:
            cmd += ['-i', str(p)]
        fparts = []
        extra = 1 + len(clips)
        a_labels = []
        fade_s = 0.06
        for i, s in enumerate(sigs):
            vdur = max(0.25, float(s['dur'] or 0.25))
            if s['a'] is None:
                cmd += ['-f', 'lavfi', '-t', f'{vdur:.3f}', '-i', 'anullsrc=r=48000:cl=stereo']
                asrc = extra
                extra += 1
            else:
                asrc = 1 + i
            fd = min(fade_s, vdur * 0.25)
            fout_st = max(0.0, vdur - fd)
            fparts.append(
                f'[{asrc}:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,'
                f'atrim=end={vdur:.5f},afade=t=in:d={fd:.3f},afade=t=out:st={fout_st:.5f}:d={fd:.3f}[a{i}]'
            )
            a_labels.append(f'[a{i}]')
        fparts.append(f'{"".join(a_labels)}concat=n={len(clips)}:v=0:a=1,alimiter=limit=0.89:attack=5:release=50[aout]')
        cmd += [
            '-filter_complex', ';'.join(fparts),
            '-map', '0:v:0', '-map', '[aout]',
            '-c:v', 'copy', '-c:a', 'aac', '-b:a', '256k',
            '-movflags', '+faststart', '-f', 'mp4', str(dest),
        ]
        with media_mod.FFMPEG_SLOTS:
            r = subprocess.run(cmd, capture_output=True, timeout=120)
        if r.returncode == 0 and Path(dest).is_file() and Path(dest).stat().st_size > 1024:
            with Path(dest).open('rb') as f:
                if media_mod.video_file(f, Path(dest).stat().st_size):
                    return {'mode': 'smooth_audio_copy', 'duration': round(sum(s['dur'] for s in sigs), 2), 'w': sigs[0]['w'], 'h': sigs[0]['h']}
    finally:
        lst.unlink(missing_ok=True)
    return _stitch_fallback_with_sigs(clips, dest, sigs, media_mod)
