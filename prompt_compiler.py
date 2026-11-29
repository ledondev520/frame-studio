"""Model-aware cinematography taxonomy, anti-plastic prompt compiler, and deterministic continuity linter.

Pure Python stdlib module designed for MIT-licensed frame-studio:
- Production-ready cinematography vocabularies (shot sizes, angles, lenses, movements, lighting, transitions, ref roles)
- Model-specific compilers for Nano Banana / OpenAI Image, Google Flow / Veo 3.1, and MiniMax H3 (I2VA/FL2VA/Ref2VA)
- Deterministic Continuity & Commercial QC linter (VO speed budget, single-move guard, Packshot >=3s, Flow end_frame <=10s)
- Stable SHA-256 content hashes for Visual Bible & Shot staleness detection
"""
import hashlib
import json
import re

SHOT_SIZES = {
    'EWS': ('极远景', 'extreme wide establishing shot showing vast environment and scale'),
    'WS': ('全景', 'wide shot framing the full subject grounded in its environment'),
    'FS': ('全身景', 'full-body shot capturing complete posture and surrounding cues'),
    'MFS': ('七分景', 'medium full shot framed from mid-thigh up balancing action and expression'),
    'MS': ('中景', 'medium shot from the waist up for clear commercial storytelling'),
    'MCU': ('中近景', 'medium close-up from chest and shoulders up emphasizing expression'),
    'CU': ('特写', 'close-up isolating the face or hero product feature'),
    'ECU': ('极特写', 'extreme close-up revealing tactile micro-textures and decisive details'),
    'Insert': ('微距插入', 'tight macro insert isolating material craft, mechanism, or sensory proof'),
    'POV': ('第一人称', 'first-person point-of-view perspective immersing the viewer in the action'),
    'OTS': ('过肩镜头', 'over-the-shoulder framing establishing spatial depth and interaction'),
    'Two-Shot': ('双人镜头', 'balanced two-shot capturing relationship tension inside one frame'),
    'Tabletop-3/4': ('英雄3/4桌拍', 'hero three-quarter commercial tabletop framing showcasing product silhouette and front label'),
    'Silhouette-Reveal': ('剪影轮廓', 'dramatic backlit silhouette outline revealing iconic contours before full illumination'),
    'Flat-Lay': ('垂直平铺', '90-degree overhead flat-lay with crisp geometric spacing and studio order'),
    'Packshot': ('英雄落版', 'clean hero packshot with balanced negative space reserved for brand typography and endcard'),
}

CAMERA_ANGLES = {
    'Eye-Level': ('平视', 'eye-level neutral perspective'),
    'Low-Angle': ('低仰拍', 'low-angle upward perspective lending heroic stature and authority'),
    'High-Angle': ('高俯拍', 'high-angle downward perspective revealing layout and tension'),
    'Overhead': ('垂直顶拍', 'vertical top-down bird-eye perspective with geometric clarity'),
    'Dutch': ('倾斜角', 'subtle canted Dutch tilt conveying kinetic energy and visual tension'),
    'Worms-Eye': ('贴地仰拍', 'ultra-low ground-skimming perspective amplifying architectural scale'),
}

# Maps focal/optic choices to BOTH human HUD tags and natural physical optical descriptions
# (avoiding bare numeric focal dumps that image models like Nano Banana tend to ignore).
LENS_OPTICS = {
    '24mm': ('24mm 广角', 'wide-angle spatial perspective with deep environmental context and dynamic depth stretch'),
    '24mm Probe': ('24mm 探针', 'ultra-close bug-eye macro probe perspective with deep focus keeping foreground texture and background context sharp'),
    '35mm': ('35mm 纪实', 'natural documentary-wide perspective keeping subject organically connected to surroundings'),
    '50mm': ('50mm 标准', 'natural human-eye perspective with honest proportions and balanced depth separation'),
    '85mm': ('85mm 人像', 'compressed portrait perspective with shallow depth of field and softly melted background bokeh'),
    '100mm Macro': ('100mm 微距', 'tight macro optical compression with razor-thin shallow depth of field and creamy bokeh isolating micro-texture'),
    '135mm': ('135mm 长焦', 'strong telephoto background compression isolating the hero subject cleanly from distant elements'),
    'Anamorphic': ('变形宽银幕', 'widescreen anamorphic cinema optics with vertical oval bokeh, subtle organic edge falloff, and restrained horizontal flare'),
}

# Maps studio movement codes -> (zh label, Veo/natural prose, exact MiniMax H3 bracket command)
CAMERA_MOVES = {
    'Static': ('固定机位', 'locked-off static tripod shot with zero unintended drift', '[Static shot]'),
    'Dolly-In': ('缓慢推进', 'smooth slow dolly push-in drawing focus steadily toward the subject', '[Push in]'),
    'Dolly-Out': ('缓慢拉远', 'smooth steady dolly pull-out revealing surrounding context', '[Pull out]'),
    'Truck-Left': ('向左横移', 'smooth lateral tracking truck left creating foreground-background parallax', '[Truck left]'),
    'Truck-Right': ('向右横移', 'smooth lateral tracking truck right creating foreground-background parallax', '[Truck right]'),
    'Pan-Left': ('向左摇镜', 'controlled smooth horizontal pan left from clear start to resting end frame', '[Pan left]'),
    'Pan-Right': ('向右摇镜', 'controlled smooth horizontal pan right from clear start to resting end frame', '[Pan right]'),
    'Tilt-Up': ('向上仰摇', 'controlled vertical tilt upward revealing full vertical stature', '[Tilt up]'),
    'Tilt-Down': ('向下俯摇', 'controlled vertical tilt downward settling onto the key detail', '[Tilt down]'),
    'Pedestal-Up': ('垂直升镜', 'smooth vertical pedestal rise maintaining level horizon', '[Pedestal up]'),
    'Pedestal-Down': ('垂直降镜', 'smooth vertical pedestal descent settling cleanly on the hero subject', '[Pedestal down]'),
    'Orbit': ('小幅环绕', 'graceful 30-degree arc orbit gliding smoothly around the stationary hero subject', '[Truck right, Pan left]'),
    'Tracking': ('跟拍穿梭', 'fluid stabilized tracking movement following the subject motion seamlessly', '[Tracking shot]'),
    'Handheld': ('呼吸手持', 'weighted subtle handheld micro-breathing for authentic tactile immediacy', '[Shake]'),
    'Rack-Focus': ('移焦切换', 'locked framing with deliberate optical rack focus gliding from foreground element to sharp hero subject', '[Static shot]'),
    'Whip-Pan': ('甩镜转场', 'rapid directional whip-pan creating clean motion-blur transition energy', '[Pan right]'),
    'Zoom-In': ('光学推焦', 'crisp optical zoom-in tightening rapidly onto the decisive detail', '[Zoom in]'),
}

LIGHTING_STYLES = {
    'High-Key': ('高调通透', 'bright high-key commercial studio lighting (2:1 low contrast) with soft overhead silk diffusion and clean fill'),
    'Low-Key': ('暗调雕塑', 'moody low-key chiaroscuro lighting (8:1 high contrast) shaped by directional key light and deep negative fill'),
    'Reverse-Key': ('逆侧电影光', 'cinematic reverse-key directional lighting from camera-opposite side letting soft sculptural shadows fall toward lens'),
    'Rembrandt': ('伦勃朗光', 'sculptural 45-degree side-top Rembrandt key lighting with gentle fill and crisp catchlight in the eyes'),
    'Rim-Backlight': ('轮廓背光', 'crisp edge rim backlight carving clean subject-background separation and translucent internal glow'),
    'Practical': ('实景动机光', 'naturally motivated practical window and interior fixture lighting with authentic color temperature contrast'),
    'Strip-Specular': ('条形高光', 'controlled strip softbox painting clean uninterrupted specular highlight ribbons along glass and metal surfaces'),
    'Hard-Caustics': ('硬光焦散', 'focused hard directional beam casting crystalline caustic refraction patterns through glass or liquid'),
    'Golden-Hour': ('黄金逆光', 'low warm late-afternoon golden-hour backlight with atmospheric haze and natural shadow stretch'),
    'Blue-Hour': ('蓝调暮光', 'cool twilight blue-hour ambience balanced against warm practical highlights'),
}

TRANSITIONS = {
    'Cut': ('硬切', 'clean motivated hard cut'),
    'Match-Action': ('动作匹配', 'invisible match-on-action cut carried through continuous physical momentum'),
    'Graphic-Match': ('图形匹配', 'graphic match cut bridging shared geometry or silhouette'),
    'Whip-Pan': ('甩镜衔接', 'directional whip-pan blur bridging into matching entry velocity'),
    'J-Cut': ('声先画入', 'J-cut audio pre-lap pulling viewer into the next space'),
    'L-Cut': ('声延画切', 'L-cut carrying lingering voice or ambience over the reaction frame'),
    'Continuous': ('连续接力', 'seamless continuous motion landing cleanly for frame handoff'),
}

REF_ROLES = ('product', 'identity', 'location', 'plate', 'prop', 'frame', 'look')

COMMERCIAL_TEMPLATES = {
    '15s_hook': {
        'label_zh': '15s 单段大片',
        'label_en': '15s Single-Take',
        'total_seconds': 15,
        'target_shots': (1, 1),
        'beats': ('hook_to_packshot',),
        'max_zh_vo': 55,
        'max_en_vo': 35,
        'packshot_min': 3,
        'guidance': 'Keep 15s as ONE unbroken 15s cinematic segment (1x15s, NEVER chop into 3-4s shards): 0-4s visual hook -> 4-11s hero action & sensory climax -> 11-15s camera pull-out settling into clean hero packshot with CTA negative space.',
    },
    '30s_tvc': {
        'label_zh': '30s 商业短片',
        'label_en': '30s Commercial',
        'total_seconds': 30,
        'target_shots': (2, 3),
        'beats': ('hook', 'hero_proof', 'packshot'),
        'max_zh_vo': 110,
        'max_en_vo': 70,
        'packshot_min': 5,
        'guidance': 'Compose 30s strictly from 10s and 15s full-scene segments (default 3x10s or 2x15s, NEVER 3-4s micro-clips): Segment 1 (0-10s) establishing + hook -> Segment 2 (10-20s) hero reveal & tactile proof -> Segment 3 (20-30s) sensory payoff landing smoothly on clean brand packshot.',
    },
    '60s_brand': {
        'label_zh': '60s 商业成片',
        'label_en': '60s Hero Film',
        'total_seconds': 60,
        'target_shots': (4, 6),
        'beats': ('establish', 'tension', 'hero', 'proof', 'emotion', 'packshot'),
        'max_zh_vo': 210,
        'max_en_vo': 140,
        'packshot_min': 5,
        'guidance': 'Compose 60s strictly from 10s and 15s full-scene segments (default 6x10s or 3x10s+2x15s, NEVER 3-4s micro-clips): 0-10s world-building & pattern-interrupt hook -> 10-20s tension escalation -> 20-35s hero reveal & mechanism proof -> 35-50s sensory/lifestyle payoff -> 50-60s dignified hero packshot with negative space.',
    },
    '90s_story': {
        'label_zh': '90s 叙事长片',
        'label_en': '90s Story Film',
        'total_seconds': 90,
        'target_shots': (6, 9),
        'beats': ('establish', 'hook', 'immersion', 'tension', 'turn', 'hero', 'proof', 'payoff', 'packshot'),
        'max_zh_vo': 310,
        'max_en_vo': 200,
        'packshot_min': 5,
        'guidance': 'Compose 90s strictly from 10s and 15s full-scene segments (6-9 segments, e.g. 9x10s or 6x10s+2x15s, NEVER 3-4s micro-clips): 0-15s atmospheric opening -> 15-35s problem immersion & tension -> 35-60s hero breakthrough & tactile proof -> 60-80s emotional payoff -> 80-90s architectural brand packshot.',
    },
    '120s_film': {
        'label_zh': '120s 品牌微电影',
        'label_en': '120s Brand Film',
        'total_seconds': 120,
        'target_shots': (8, 12),
        'beats': ('establish', 'hook', 'world', 'tension', 'conflict', 'turn', 'hero', 'proof', 'climax', 'breathe', 'payoff', 'packshot'),
        'max_zh_vo': 400,
        'max_en_vo': 260,
        'packshot_min': 5,
        'guidance': 'Compose 120s (2-minute film) strictly from 10s and 15s full-scene segments (8-12 segments, e.g. 12x10s or 6x10s+4x15s, NEVER 3-4s micro-clips): Act I (0-30s) world & dramatic hook -> Act II (30-80s) escalation, hero proof & emotional turn -> Act III (80-110s) resonant climax -> Epilogue (110-120s) iconic brand packshot.',
    },
    '30s_tabletop': {
        'label_zh': '30s 奢品静物',
        'label_en': '30s Luxury Tabletop',
        'total_seconds': 30,
        'target_shots': (2, 3),
        'beats': ('silhouette', 'sensory_motion', 'packshot'),
        'max_zh_vo': 45,
        'max_en_vo': 25,
        'packshot_min': 5,
        'guidance': 'Compose 30s luxury tabletop strictly from 3x10s full-motion segments (NEVER 3-4s micro-clips): 0-10s backlit silhouette mystery into macro material craft -> 10-20s high-speed liquid/mechanical climax -> 20-30s sculptural orbit settling into locked architectural packshot with hyper-real Foley.',
    },
}

BRANCH_LENSES = {
    'auto': ('自动', 'Auto', '由 AI 导演根据需求、父方向与视觉圣经自主判断最佳纵深维度'),
    'concept': ('概念深挖', 'Concept', '保持商业命题，将抽象卖点推向更犀利反常规的物理实证与视觉隐喻'),
    'visual': ('光影美术', 'Visual & Light', '锁定核心叙事，系统探索三套截然不同的高阶影棚布光、60-30-10 色板与材质影调'),
    'camera': ('机位调度', 'Camera Craft', '锁定核心主体，切换探针微距、逆向 POV、长焦压缩或一镜到底空间调度语法'),
    'beat': ('节拍叙事', 'Beat & Hook', '重构黄金 3 秒开场钩子、情绪转折节拍与更具转化力的结尾落版'),
}

# Anti-plastic buzzwords stripped automatically during prompt compilation.
_PLASTIC_RE = re.compile(
    r'\b(?:hyper-?realistic|photorealistic|ultra-?detailed|8k(?:\s+resolution)?|4k\s+uhd|'
    r'masterpiece|best\s+quality|trending\s+on\s+artstation|unreal\s+engine(?:\s+\d+)?|'
    r'octane\s+render|flawless\s+skin|porcelain\s+skin|airbrushed|award-?winning\s+photography|'
    r'cgi\s+render)\b'
    r'|超逼真|极致高清|8K超清|大师杰作|无瑕美颜|磨皮质感|电影级大片感|虚幻引擎渲染',
    re.I,
)

# Bare numeric camera specs that image models like Nano Banana may ignore or treat awkwardly.
_RAW_OPTIC_NUM_RE = re.compile(
    r'\b(?:ISO\s*\d{2,5}|f/\d(?:\.\d)?|T\d(?:\.\d)?|1/\d{2,4}s?)\b',
    re.I,
)

# Meta-typography prose that image models literally print onto bottles/packaging if left in prompts.
_META_TYPO_RE = re.compile(
    r'(?:瓶身|罐身|盒身|包装|正面|侧面|标签)?(?:丝印|印有|压印|烫金|镭雕)?[^，。.;；“”"「」『』]{0,16}'
    r'(?:极细|极简|哑光|米白|细小|微缩)[^，。.;；“”"「」『』]{0,10}(?:字样|文字|小字|标识文字|说明文字)'
    r'|(?:瓶身|罐身|盒身|包装)?(?:丝印|印有|压印)[^，。.;；“”"「」『』]{1,14}(?:字样|小字|说明文字)'
    r'|\b(?:tiny|minimalist|micro|subtle|matte)\s+(?:specification|ingredient|typography|lettering|placeholder)\s+(?:text|wording|copy)\b',
    re.I,
)


def strip_plastic(text):
    """Remove AI plastic buzzwords, packaging meta-typography prose, and tidy stray punctuation."""
    s = str(text or '').strip()
    if not s:
        return ''
    s = _PLASTIC_RE.sub('', s)
    s = _META_TYPO_RE.sub('', s)
    s = re.sub(r'[,，、;；]{2,}', '，', s)
    s = re.sub(r'\s{2,}', ' ', s)
    return s.strip(' ,，;；')


def normalize_bible(raw):
    """Normalize a topic Visual Bible dict into a clean, compact, hashable contract."""
    src = raw if isinstance(raw, dict) else {}
    pal = []
    if isinstance(src.get('palette_60_30_10'), list):
        for c in src['palette_60_30_10'][:5]:
            hx = str(c or '').strip()
            if re.fullmatch(r'#[0-9a-fA-F]{6}', hx):
                pal.append(hx.upper())
    ref_roles = []
    if isinstance(src.get('ref_roles'), list):
        for item in src['ref_roles'][:7]:
            if not isinstance(item, dict):
                continue
            rid = str(item.get('ref_id') or item.get('id') or '').strip()[:32]
            role = str(item.get('role') or 'product').strip().lower()
            if role not in REF_ROLES:
                role = 'product'
            view = str(item.get('view') or 'hero').strip().lower()[:16]
            note = str(item.get('note') or '').strip()[:160]
            if rid or note:
                ref_roles.append({'ref_id': rid, 'role': role, 'view': view, 'note': note})
    out = {
        'version': 1,
        'one_liner': str(src.get('one_liner') or '').strip()[:240],
        'product_block': strip_plastic(str(src.get('product_block') or '')[:420]),
        'subject_static': strip_plastic(str(src.get('subject_static') or '')[:360]),
        'subject_dynamic': strip_plastic(str(src.get('subject_dynamic') or '')[:280]),
        'location_time': strip_plastic(str(src.get('location_time') or '')[:280]),
        'lighting_spec': strip_plastic(str(src.get('lighting_spec') or '')[:320]),
        'palette_60_30_10': pal,
        'optics_feel': strip_plastic(str(src.get('optics_feel') or '')[:240]),
        'audio_bed': str(src.get('audio_bed') or '').strip()[:260],
        'imperfections': strip_plastic(str(src.get('imperfections') or '')[:220]),
        'rules': str(src.get('rules') or '').strip()[:320],
        'ref_roles': ref_roles,
    }
    out['content_hash'] = compute_bible_hash(out)
    return out


def compute_bible_hash(bible):
    """SHA-256 hash over prompt-driving Visual Bible fields only (ignores UI metadata)."""
    b = bible if isinstance(bible, dict) else {}
    core = {
        k: b.get(k) for k in (
            'product_block', 'subject_static', 'subject_dynamic',
            'location_time', 'lighting_spec', 'palette_60_30_10',
            'optics_feel', 'audio_bed', 'imperfections', 'rules', 'ref_roles',
        )
    }
    blob = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]


def compute_shot_hash(shot, bible=None, bible_hash=None):
    """SHA-256 hash over fields that drive rendering for a single shot (for fresh/stale detection)."""
    sh = shot if isinstance(shot, dict) else {}
    aud = sh.get('audio') if isinstance(sh.get('audio'), dict) else {}
    bhash = bible_hash if bible_hash is not None else (compute_bible_hash(bible) if bible else '')
    core = {
        'bible_hash': bhash,
        'seconds': sh.get('seconds'),
        'shot_size': sh.get('shot_size'),
        'angle': sh.get('angle'),
        'lens': sh.get('lens'),
        'camera_move': sh.get('camera_move'),
        'lighting': sh.get('lighting'),
        'blocking': sh.get('blocking'),
        'keyframe_prompt': sh.get('keyframe_prompt'),
        'end_keyframe_prompt': sh.get('end_keyframe_prompt'),
        'motion_prompt': sh.get('motion_prompt'),
        'gen_mode': sh.get('gen_mode'),
        'transition_out': sh.get('transition_out'),
        'imperfections': sh.get('imperfections'),
        'rules': sh.get('rules'),
        'product_present': sh.get('product_present', True),
        'audio': {k: aud.get(k) for k in ('mode', 'vo', 'sfx', 'bgm', 'speaker')},
    }
    blob = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]


def derive_style_anchor(bible, _normalized=False):
    """Synthesize a concise legacy styleAnchor line from structured Visual Bible for backward compatibility."""
    b = bible if (_normalized and isinstance(bible, dict)) else normalize_bible(bible)
    parts = [p for p in (
        b['location_time'],
        b['lighting_spec'],
        b['optics_feel'],
        ('/'.join(b['palette_60_30_10']) if b['palette_60_30_10'] else ''),
        b['audio_bed'],
    ) if p]
    return '；'.join(parts)[:1180]


def _lookup(table, key, idx=1):
    if not key:
        return ''
    k = str(key).strip()
    if k in table:
        return table[k][idx]
    kl = k.lower()
    for tk, tv in table.items():
        if tk.lower() == kl or tv[0] == k:
            return tv[idx]
    return ''


def _clean_vo(text):
    return str(text or '').strip().strip('“”"「」『』').strip()


def estimate_vo_seconds(text):
    """Estimate natural commercial voiceover delivery seconds (CN ~4.2 chars/s, EN ~2.4 words/s)."""
    s = _clean_vo(text)
    if not s:
        return 0.0
    cjk = len(re.findall(r'[\u4e00-\u9fff]', s))
    en_words = len(re.findall(r'[A-Za-z0-9]+', s))
    sec = (cjk / 4.2) + (en_words / 2.4)
    return round(sec, 2)


def compile_image_prompt(shot, bible=None, has_refs=False, end_frame=False, engine='auto', lang='zh', _normalized=False):
    """Compile a structured shot + Visual Bible into a Nano Banana / OpenAI Image ready DP prompt."""
    b = (bible if (_normalized and isinstance(bible, dict)) else normalize_bible(bible)) if bible else {}
    sh = shot if isinstance(shot, dict) else {}
    parts = []

    if has_refs:
        role_notes = []
        for idx, rr in enumerate((b.get('ref_roles') or [])[:6], 1):
            if rr.get('note'):
                role_notes.append(f"[Image {idx}: {rr['role']}] {rr['note']}")
        lock = (
            '严格锁定参考图中的主体真实外貌、产品几何轮廓、标签文字与核心材质，仅改变构图、动作与光影环境。'
            if lang != 'en' else
            'Preserve from the attached reference image(s): exact subject identity, product geometry, logo/typography, and surface finish. Change only framing, pose, and lighting.'
        )
        if role_notes:
            lock = lock + ' ' + ' '.join(role_notes)
        parts.append(lock)

    size_desc = _lookup(SHOT_SIZES, sh.get('shot_size'), 1)
    angle_desc = _lookup(CAMERA_ANGLES, sh.get('angle'), 1)
    lens_desc = _lookup(LENS_OPTICS, sh.get('lens'), 1)
    frame_spec = ', '.join(x for x in (size_desc, angle_desc, lens_desc) if x)
    if frame_spec:
        parts.append(frame_spec + '.')

    raw_scene = sh.get('end_keyframe_prompt') if end_frame else (sh.get('keyframe_prompt') or sh.get('image_prompt') or sh.get('visual_metaphor') or sh.get('prompt'))
    scene_txt = strip_plastic(raw_scene)
    if scene_txt:
        parts.append(scene_txt)

    if sh.get('blocking'):
        parts.append(strip_plastic(sh['blocking']))

    prod_on = sh.get('product_present', True) is not False
    if prod_on and b.get('product_block') and not has_refs:
        parts.append(b['product_block'])
    if b.get('subject_static') and not has_refs:
        subj = b['subject_static'] + (f" {b['subject_dynamic']}" if b.get('subject_dynamic') else '')
        parts.append(subj.strip())
    if b.get('location_time'):
        parts.append(b['location_time'])

    light_desc = _lookup(LIGHTING_STYLES, sh.get('lighting'), 1) or b.get('lighting_spec')
    if light_desc:
        parts.append(light_desc + ('' if light_desc.endswith(('.', '。')) else '.'))

    if b.get('palette_60_30_10'):
        parts.append('Color hierarchy 60-30-10: ' + ', '.join(b['palette_60_30_10']) + '.')

    imp = strip_plastic(sh.get('imperfections') or b.get('imperfections'))
    if imp:
        parts.append(imp)
    else:
        parts.append('Authentic tactile micro-textures, natural light falloff, subtle film grain, grounded contact shadows.')

    rules = str(sh.get('rules') or b.get('rules') or '').strip()
    if rules:
        parts.append(rules)
    parts.append('Clean cinematic still frame without watermarks, UI overlays, or gibberish placeholder label text.')

    compiled = ' '.join(p.strip() for p in parts if p and p.strip())
    # For Nano Banana / Gemini Image, strip bare ISO/aperture numbers while preserving optical semantics.
    if engine in ('auto', 'flow', 'gemini'):
        compiled = _RAW_OPTIC_NUM_RE.sub('', compiled)
    compiled = re.sub(r'\s{2,}', ' ', compiled).strip()
    return compiled[:7800]


def compile_video_prompt(shot, bible=None, mode='t2v', engine='flow', lang='zh', _normalized=False):
    """Compile a structured shot + Visual Bible into Flow/Veo 3.1 or MiniMax H3 native prompt.

    Implements:
    - Camera-first 6-part Veo 3.1 formula
    - I2V / first_last static-lock deduplication (do not repeat static visual lock already frozen in start frame)
    - Explicit Audio / SFX / Ambient / Dialogue cues with anti-subtitle burn guardrail
    - MiniMax H3 3-section multimodal format with exact official bracket camera commands
    """
    b = (bible if (_normalized and isinstance(bible, dict)) else normalize_bible(bible)) if bible else {}
    sh = shot if isinstance(shot, dict) else {}
    mode = str(mode or sh.get('gen_mode') or 't2v').strip().lower()
    is_i2v = mode in ('i2v', 'first_frame', 'first_last', 'frame')
    aud = sh.get('audio') if isinstance(sh.get('audio'), dict) else {}
    vo = _clean_vo(aud.get('vo') or sh.get('hook_line'))
    sfx = str(aud.get('sfx') or '').strip()
    bgm = str(aud.get('bgm') or b.get('audio_bed') or '').strip()
    aud_mode = str(aud.get('mode') or 'separate').strip().lower()

    size_desc = _lookup(SHOT_SIZES, sh.get('shot_size'), 1)
    angle_desc = _lookup(CAMERA_ANGLES, sh.get('angle'), 1)
    lens_desc = _lookup(LENS_OPTICS, sh.get('lens'), 1)
    move_desc = _lookup(CAMERA_MOVES, sh.get('camera_move'), 1) or 'controlled steady camera motion'
    h3_move = _lookup(CAMERA_MOVES, sh.get('camera_move'), 2) or '[Static shot]'
    light_desc = _lookup(LIGHTING_STYLES, sh.get('lighting'), 1) or b.get('lighting_spec')
    action_txt = strip_plastic(sh.get('motion_prompt') or sh.get('video_prompt') or sh.get('prompt') or sh.get('visual_metaphor'))
    blocking = strip_plastic(sh.get('blocking'))
    imp = strip_plastic(sh.get('imperfections') or b.get('imperfections'))
    rules = str(sh.get('rules') or b.get('rules') or '').strip()
    prod_on = sh.get('product_present', True) is not False

    if engine == 'h3':
        # MiniMax H3 3-section format with official bracket commands & <d>[Chinese] ... </d> protection.
        vis_bits = [h3_move]
        cam_line = ', '.join(x for x in (size_desc, angle_desc, lens_desc) if x)
        if cam_line:
            vis_bits.append(cam_line + '.')
        if blocking:
            vis_bits.append(blocking)
        if action_txt:
            vis_bits.append(action_txt)
        if not is_i2v:
            if prod_on and b.get('product_block'):
                vis_bits.append(b['product_block'])
            if b.get('location_time'):
                vis_bits.append(b['location_time'])
        if light_desc:
            vis_bits.append(light_desc + '.')
        if vo and aud_mode == 'same_pass':
            spk = str(aud.get('speaker') or 'S1').strip().upper()
            has_cjk = bool(re.search(r'[\u4e00-\u9fff]', vo))
            lang_tag = '[Chinese] ' if has_cjk else ''
            off_screen = aud.get('off_screen', True)
            lip_note = ' (off-screen voiceover, subject lips remain completely closed)' if off_screen else ''
            vis_bits.append(f'({spk}) speaks naturally{lip_note}: <d>{lang_tag}{vo}</d>')
        else:
            vis_bits.append('No spoken dialogue or voiceover; keep subject lips closed.')
        vis_line = ' '.join(x.strip() for x in vis_bits if x and x.strip())
        align = (
            'For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n'
            if is_i2v else ''
        )
        soundscape = sfx or 'clean natural room tone matching visible surface interactions'
        music = bgm or 'N/A'
        return (
            f'{align}integrated_multimodal_description: [Shot 1] {vis_line}\n\n'
            f'overall_soundscape: {soundscape}\n\n'
            f'non_diegetic_music: {music}'
        )[:7800]

    # Google Flow / Veo 3.1 camera-first 6-part compilation.
    segs = []
    cam_head = ', '.join(x for x in (size_desc, angle_desc, lens_desc, move_desc) if x)
    if cam_head:
        segs.append(cam_head + '.')

    if is_i2v:
        if mode == 'first_last':
            segs.append(
                'Maintain the exact subject, product geometry, and visual identity from the first frame while transitioning smoothly and physically into the final frame.'
            )
        else:
            segs.append(
                'Maintain the exact subject, face, product geometry, and wardrobe from the first frame; animate only natural motion, subtle light shifts, and camera travel.'
            )
    else:
        if mode in ('r2v', 'ref_multi') and (b.get('ref_roles') or []):
            tags = [f"reference_{i}: {rr['role']} ({rr['note']})" for i, rr in enumerate(b['ref_roles'][:3], 1) if rr.get('note')]
            if tags:
                segs.append('Lock references (' + '; '.join(tags) + ').')
        if prod_on and b.get('product_block'):
            segs.append(b['product_block'])
        if b.get('subject_static'):
            segs.append((b['subject_static'] + ' ' + b.get('subject_dynamic', '')).strip())
        if b.get('location_time'):
            segs.append(b['location_time'])

    if blocking:
        segs.append(blocking)
    if action_txt:
        segs.append(action_txt)
    if light_desc:
        segs.append(light_desc + ('' if light_desc.endswith(('.', '。')) else '.'))
    if imp:
        segs.append(imp)
    if rules:
        segs.append(rules)

    # Native audio cues with subtitle-burn prevention & clean no-VO default for post TTS.
    audio_bits = []
    if vo and aud_mode == 'same_pass':
        audio_bits.append(f'Voiceover spoken naturally without on-screen captions: {vo}')
    else:
        audio_bits.append('No spoken voiceover, no narration, no dialogue; keep subject lips closed and focus purely on natural physical Foley SFX and subtle ambient room tone.')
    if sfx:
        audio_bits.append(f'SFX: {sfx}')
    if bgm:
        audio_bits.append(f'Ambient noise and score: {bgm}')
    if audio_bits:
        segs.append(' '.join(audio_bits))
    segs.append('Clean cinematic frame without any text overlays, subtitles, captions, or watermarks.')

    compiled = re.sub(r'\s{2,}', ' ', ' '.join(s.strip() for s in segs if s and s.strip())).strip()
    return compiled[:7800]


def lint_storyboard(shots, bible=None, template='60s_brand'):
    """Run zero-LLM deterministic continuity, pacing, VO budget, and model-constraint checks."""
    tpl = COMMERCIAL_TEMPLATES.get(template) or COMMERCIAL_TEMPLATES['60s_brand']
    issues = []
    total_sec = 0
    total_vo_zh = 0
    total_vo_en = 0
    has_packshot = False
    prev = None

    for idx, sh in enumerate(shots or []):
        if not isinstance(sh, dict):
            continue
        code = str(sh.get('id') or f'SHOT-{idx + 1:03d}')
        sec = int(sh.get('seconds') or 5)
        total_sec += sec
        beat = str(sh.get('beat_role') or '').lower()
        size = str(sh.get('shot_size') or '')
        if beat == 'packshot' or size == 'Packshot':
            has_packshot = True
            if sec < tpl['packshot_min']:
                issues.append({
                    'shot_id': code,
                    'severity': 'warn',
                    'code': 'packshot_short',
                    'message': f'{code} 落版时长 {sec}s 偏短（建议 >= {tpl["packshot_min"]}s 保证品牌可读）',
                })

        # Flow end_frame max duration guardrail (verified <= 10s on omni_1_2_flash).
        if str(sh.get('gen_mode') or '') == 'first_last' and sec > 10:
            issues.append({
                'shot_id': code,
                'severity': 'error',
                'code': 'end_frame_duration',
                'message': f'{code} 首尾帧桥接单镜最长 10s（当前 {sec}s），已自动建议压至 10s 内',
            })

        # VO speed guardrail per shot (CN 4.2 chars/s, EN 2.4 words/s + 0.6s breath margin).
        aud = sh.get('audio') if isinstance(sh.get('audio'), dict) else {}
        vo = _clean_vo(aud.get('vo'))
        if vo:
            est = estimate_vo_seconds(vo)
            total_vo_zh += len(re.findall(r'[\u4e00-\u9fff]', vo))
            total_vo_en += len(re.findall(r'[A-Za-z0-9]+', vo))
            if est + 0.6 > sec:
                issues.append({
                    'shot_id': code,
                    'severity': 'warn',
                    'code': 'vo_overflow',
                    'message': f'{code} 旁白约需 {est:.1f}s，超出当前 {sec}s 镜头时长，建议精简文案或延长镜长',
                })

        # Single camera move check for short atomic shots.
        motion = str(sh.get('motion_prompt') or '').lower()
        move_hits = sum(1 for kw in ('dolly', 'pan ', 'tilt', 'orbit', 'zoom', 'crane', 'whip') if kw in motion)
        if sec <= 5 and move_hits >= 3:
            issues.append({
                'shot_id': code,
                'severity': 'warn',
                'code': 'multi_move_stack',
                'message': f'{code} 在 {sec}s 短镜内堆叠了多种运镜，建议收敛为 1 个主运镜防画面畸变',
            })

        # 30-degree cut check between consecutive non-continuous shots.
        if prev and not sh.get('cut_continuous'):
            if prev.get('shot_size') and prev.get('shot_size') == size and prev.get('angle') == sh.get('angle') and prev.get('beat_role') == beat:
                issues.append({
                    'shot_id': code,
                    'severity': 'info',
                    'code': 'thirty_degree_rule',
                    'message': f'{code} 与上一镜景别({size})和角度相同，建议拉开景别或偏转 >=30 度避免跳切',
                })
        prev = sh

    if shots and not has_packshot:
        issues.append({
            'shot_id': '',
            'severity': 'info',
            'code': 'missing_packshot',
            'message': '当前分镜未标注 Packshot 产品落版镜，商业广告建议末镜预留 >=3s 品牌落版',
        })
    if total_vo_zh > tpl['max_zh_vo'] * 1.15:
        issues.append({
            'shot_id': '',
            'severity': 'warn',
            'code': 'total_vo_dense',
            'message': f'全片中文旁白共 {total_vo_zh} 字（{tpl["label_zh"]} 建议 <= {tpl["max_zh_vo"]} 字），建议留出 10%-15% 呼吸气口',
        })

    return {
        'ok': not any(i['severity'] == 'error' for i in issues),
        'total_seconds': total_sec,
        'shot_count': len(shots or []),
        'total_vo_zh': total_vo_zh,
        'total_vo_en': total_vo_en,
        'issues': issues,
    }


def detect_template(brief='', total_seconds=0, style=''):
    """Autonomously infer the optimal commercial pacing template (default 60s long-form 10s/15s segments)."""
    txt = f'{brief} {style}'.lower()
    if total_seconds:
        if total_seconds <= 18:
            return '15s_hook'
        if total_seconds >= 105:
            return '120s_film'
        if total_seconds >= 75:
            return '90s_story'
        if total_seconds >= 45:
            return '60s_brand'
        if re.search(r'静物|桌面|香水|腕表|手表|珠宝|烈酒|威士忌|精华|面霜|瓶身|tabletop|luxury|perfume|watch|macro|bottle', txt):
            return '30s_tabletop'
        return '30s_tvc'
    if re.search(r'120\s*[秒s]|2\s*分钟|两分钟|微电影|2\s*min', txt):
        return '120s_film'
    if re.search(r'90\s*[秒s]|1\s*分半|一分半', txt):
        return '90s_story'
    if re.search(r'15\s*[秒s]|抖音|小红书|reels|tiktok|信息流|强钩子|短平快', txt):
        return '15s_hook'
    if re.search(r'30\s*[秒s]', txt):
        if re.search(r'静物|桌面|香水|腕表|手表|珠宝|烈酒|威士忌|精华|面霜|瓶身|tabletop|luxury|perfume|watch|macro|bottle', txt):
            return '30s_tabletop'
        return '30s_tvc'
    return '60s_brand'


def infer_branch_lens(steer='', parent=None):
    """Autonomously route a user's natural steering phrase to the right director expansion lens."""
    s = str(steer or '').strip().lower()
    if not s:
        return 'auto'
    if re.search(r'分镜|拆镜|多镜|镜头表|shot\s*list|storyboard|完整片子|成片脚本', s):
        return 'storyboard'
    if re.search(r'光影|布光|打光|色调|配色|影调|美术|色彩|暗调|高调|胶片|质感|lighting|palette|color|look|noir|mood', s):
        return 'visual'
    if re.search(r'机位|运镜|镜头|焦段|微距|探针|仰拍|俯拍|一镜到底|手持|环绕|推镜|pov|macro|camera|lens|orbit|dolly|tracking', s):
        return 'camera'
    if re.search(r'节奏|节拍|开场|钩子|台词|旁白|金句|反转|情绪|结尾|落版|hook|beat|pacing|voiceover|ending|cta', s):
        return 'beat'
    return 'concept'
