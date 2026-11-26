# -*- coding: utf-8 -*-
"""
跨设备可用版：草稿目录 / ffmpeg 都可配置，不再依赖某台机器的绝对路径。
配置优先级：命令行参数 > 环境变量 > 同目录 bgm_config.json > 自动探测

  python bgm_tool.py config                                  # 看当前解析到的路径（先跑这个）
  python bgm_tool.py info     "<草稿名>"
  python bgm_tool.py subs     "<草稿名>" [--uuid 前缀]
  python bgm_tool.py catalog  [--grep 关键词] [--limit N]
  python bgm_tool.py apply    "<草稿名>" plan.json [--reset]
  python bgm_tool.py verify   "<草稿名>"
  python bgm_tool.py repair   "<草稿名>"

全局可选参数：--drafts "<草稿目录>"  --ffmpeg "<ffmpeg 可执行文件>"

bgm_config.json（放在本脚本同目录，换电脑只改这个文件）：
{
  "drafts_dir": "D:/我的文件/剪映/草稿/JianyingPro Drafts",
  "ffmpeg": "",
  "target_db": -19.0
}
ffmpeg 留空则自动找（PATH / 常见安装位置 / imageio-ffmpeg）；找不到只影响音量校准，其余照常。
"""
import json, os, re, sys, io, copy, uuid, subprocess, argparse, shutil

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = {'drafts': '', 'ffmpeg': '', 'target_db': -19.0}
CALIB_WARNED = [False]


def _find_ffmpeg():
    w = shutil.which('ffmpeg')
    if w:
        return w
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    for p in (r'C:/Program Files/ffmpeg/bin/ffmpeg.exe',
              r'C:/ffmpeg/bin/ffmpeg.exe',
              '/usr/bin/ffmpeg', '/usr/local/bin/ffmpeg', '/opt/homebrew/bin/ffmpeg'):
        if os.path.exists(p):
            return p
    return ''


def load_cfg(args=None):
    """命令行 > 环境变量 > 同目录 bgm_config.json > 自动探测"""
    c = {'drafts': '', 'ffmpeg': '', 'target_db': -19.0}
    p = os.path.join(HERE, 'bgm_config.json')
    if os.path.exists(p):
        try:
            j = json.load(open(p, 'r', encoding='utf-8'))
            c['drafts'] = j.get('drafts_dir') or ''
            c['ffmpeg'] = j.get('ffmpeg') or ''
            c['target_db'] = float(j.get('target_db', -19.0))
        except Exception as e:
            print(f'[警告] bgm_config.json 读取失败：{e}')
    c['drafts'] = (getattr(args, 'drafts', None) or os.environ.get('BGM_DRAFTS_DIR') or c['drafts'])
    c['ffmpeg'] = (getattr(args, 'ffmpeg', None) or os.environ.get('BGM_FFMPEG') or c['ffmpeg'])
    if not c['ffmpeg'] or not os.path.exists(c['ffmpeg']):
        c['ffmpeg'] = _find_ffmpeg()
    if not c['drafts']:
        guess = [
            r'D:/我的文件/剪映/草稿/JianyingPro Drafts',
            os.path.expanduser('~/Movies/JianyingPro/User Data/Projects/com.lveditor.draft'),
            os.path.expanduser('~/JianyingPro Drafts'),
        ]
        c['drafts'] = next((g for g in guess if os.path.isdir(g)), '')
    c['drafts'] = c['drafts'].replace('\\', '/').rstrip('/')
    CFG.update(c)
    if not CFG['drafts'] and getattr(args, 'cmd', '') not in ('setup', 'config'):
        print('[提示] 还没配置草稿目录。先跑：python tools/bgm_tool.py setup')
    return CFG


# ---------------------------------------------------------------- 基础读写
def die(msg):
    print('错误: ' + msg)
    sys.exit(1)


def check_app():
    """剪映必须完全退出，否则写入会被自动保存覆盖（跨平台）"""
    if os.name == 'nt':
        try:
            out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq JianyingPro.exe'],
                                 capture_output=True).stdout.decode('gbk', 'ignore')
        except Exception:
            return
        if 'JianyingPro' in out:
            die('剪映仍在运行。请完全退出剪映（含托盘）后重试——运行中写入会被自动保存覆盖。')
    else:
        try:
            out = subprocess.run(['pgrep', '-f', 'JianyingPro'], capture_output=True).stdout
        except Exception:
            return
        if out.strip():
            die('剪映仍在运行。请退出剪映后重试。')


def draft_dir(name):
    DRAFTS = CFG['drafts']
    if not DRAFTS or not os.path.isdir(DRAFTS):
        die('草稿目录不存在：' + (DRAFTS or '(未配置)') +
            '\n请先跑 `python tools/bgm_tool.py setup` 走一遍配置向导（它会自动找草稿目录并保存）')
    p = os.path.join(DRAFTS, name)
    if not os.path.isdir(p):
        cand = [d for d in os.listdir(DRAFTS) if name in d and os.path.isdir(os.path.join(DRAFTS, d))]
        if len(cand) == 1:
            p = os.path.join(DRAFTS, cand[0])
        else:
            die(f'找不到草稿：{name}' + (f'（相近：{cand[:5]}）' if cand else ''))
    return p


def tl_uuids(base):
    proj = os.path.join(base, 'Timelines', 'project.json')
    if not os.path.exists(proj):
        return [('', '')], None
    j = json.load(open(proj, 'r', encoding='utf-8'))
    out = [(t.get('id') or t.get('timeline_id'), t.get('name', '')) for t in j.get('timelines', [])]
    return out, j.get('main_timeline_id')


def load_tl(base, u):
    """返回 (json对象, 实际文件名)；优先明文 template.json"""
    d = os.path.join(base, 'Timelines', u)
    for fn in ('template.json', 'draft_content.json', 'template.json.bak'):
        p = os.path.join(d, fn)
        if not os.path.exists(p):
            continue
        try:
            return json.load(open(p, 'r', encoding='utf-8')), fn
        except Exception:
            continue
    return None, None


def save_tl(base, u, obj, fn):
    p = os.path.join(base, 'Timelines', u, fn)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    # 同步 .bak，防剪映崩溃恢复回滚
    bak = p + '.bak' if not fn.endswith('.bak') else p
    if fn != 'template.json.bak':
        with open(bak, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))


def sync_root(base, main_uuid):
    """root 的 draft_content.json / template.json 就是主时间线内容"""
    if not main_uuid:
        return
    src = os.path.join(base, 'Timelines', main_uuid, 'template.json')
    if not os.path.exists(src):
        return
    data = open(src, 'rb').read()
    for fn in ('draft_content.json', 'draft_content.json.bak', 'template.json', 'template.json.bak'):
        with open(os.path.join(base, fn), 'wb') as f:
            f.write(data)


# ---------------------------------------------------------------- 音频素材索引
def build_catalog(verbose=False):
    """扫描全部草稿，收集 曲名 -> 曲库素材条目（要求有 music_id 且缓存文件存在）"""
    cat = {}
    DRAFTS = CFG['drafts']
    if not DRAFTS or not os.path.isdir(DRAFTS):
        die('草稿目录不存在：' + (DRAFTS or '(未配置)'))
    for d in os.listdir(DRAFTS):
        base = os.path.join(DRAFTS, d)
        tlp = os.path.join(base, 'Timelines')
        if not os.path.isdir(tlp):
            continue
        for u in os.listdir(tlp):
            if not os.path.isdir(os.path.join(tlp, u)):
                continue
            for fn in ('template.json', 'draft_content.json', 'template.json.bak'):
                p = os.path.join(tlp, u, fn)
                if not os.path.exists(p):
                    continue
                try:
                    j = json.load(open(p, 'r', encoding='utf-8'))
                except Exception:
                    continue
                for m in j.get('materials', {}).get('audios', []):
                    if not m.get('music_id'):
                        continue
                    name = (m.get('name') or '').strip()
                    if not name:
                        continue
                    path = m.get('path') or ''
                    abs_p = os.path.join(base, path)
                    if not path or not os.path.exists(abs_p):
                        continue
                    key = re.sub(r'\s+', ' ', name)
                    if key not in cat:
                        cat[key] = dict(material=m, abs_path=abs_p)
                break
    if verbose:
        print(f'可解析曲目 {len(cat)} 首')
    return cat


def probe_db(path):
    """测平均电平（dB）；没有 ffmpeg 时返回 None（跳过校准，不影响其余流程）"""
    if not CFG['ffmpeg']:
        return None
    r = subprocess.run([CFG['ffmpeg'], '-hide_banner', '-i', path, '-af', 'volumedetect',
                        '-f', 'null', '-'], capture_output=True)
    txt = r.stderr.decode('utf-8', 'ignore')
    m = re.search(r'mean_volume:\s*(-?\d+\.?\d*)\s*dB', txt)
    return float(m.group(1)) if m else None


def probe_dur(path):
    if not CFG['ffmpeg']:
        return None
    r = subprocess.run([CFG['ffmpeg'], '-hide_banner', '-i', path], capture_output=True)
    txt = r.stderr.decode('utf-8', 'ignore')
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+\.?\d*)', txt)
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


# ---------------------------------------------------------------- 命令
def cmd_info(a):
    base = draft_dir(a.draft)
    tls, main = tl_uuids(base)
    print(f'草稿: {a.draft}\n主时间线: {str(main)[:8]}\n路径: {base}\n')
    for u, name in tls:
        d, fn = load_tl(base, u)
        if d is None:
            print(f'{u[:8]} {name}: 读不到明文（被加密）')
            continue
        auds = {m['id']: m for m in d.get('materials', {}).get('audios', [])}
        segs = [s for tr in d.get('tracks', []) if tr.get('type') == 'audio' for s in tr.get('segments', [])]
        end = max([(s.get('target_timerange') or {}).get('start', 0) +
                   (s.get('target_timerange') or {}).get('duration', 0) for s in segs] or [0])
        cat = [s for s in segs if auds.get(s.get('material_id'), {}).get('music_id')]
        subs = len(d.get('materials', {}).get('texts', []))
        ntr = len([t for t in d.get('tracks', []) if t.get('type') == 'audio'])
        print(f'{u[:8]} {name}: 明文={fn} 音频轨={ntr} 音频段={len(segs)} 曲库段={len(cat)} '
              f'字幕={subs} 末端={end/1e6:.2f}s')


def cmd_subs(a):
    base = draft_dir(a.draft)
    tls, _ = tl_uuids(base)
    for u, name in tls:
        if a.uuid and not u.startswith(a.uuid):
            continue
        d, _ = load_tl(base, u)
        if d is None:
            print(f'## {name} 读不到明文')
            continue
        items = []
        for m in d.get('materials', {}).get('texts', []):
            t = m.get('recognize_text') or m.get('content') or ''
            if not t:
                for w in (m.get('words') or []):
                    t += w.get('text', '')
            if not t.strip():
                continue
            tr = m.get('target_timerange') or {}
            items.append(((tr.get('start', 0)) / 1e6, t.strip()))
        items.sort()
        print(f'\n## {u[:8]} {name}  ({len(items)} 条)')
        for st, t in items:
            print(f'  {st:7.2f}  {t}')


def cmd_catalog(a):
    cat = build_catalog()
    keys = sorted(cat)
    if a.grep:
        keys = [k for k in keys if a.grep in k]
    print(f'匹配 {len(keys)} 首（可用曲目总数 {len(cat)}）：')
    for k in keys[:a.limit]:
        m = cat[k]['material']
        print(f'  {k}    [{m.get("music_id")}]')


def resolve_plan(plan, tls):
    """把 plan 的 key（uuid前缀 / 时间线名）映射到真实 uuid"""
    out = {}
    for u, name in tls:
        for k, v in plan.items():
            if u.startswith(k) or (name and name == k) or (name and name.endswith(k)):
                out[u] = v
                break
    return out


def cmd_repair(a):
    """剪映打开草稿后会改写素材路径（变成 ##_material_placeholder_## 或指向已被清理的缓存）。
    本命令按 music_id 找回缓存文件、复制进草稿并修正 path。"""
    check_app()
    base = draft_dir(a.draft)
    tls, main = tl_uuids(base)
    # 建 music_id -> 可用缓存文件 的索引（跨全部草稿）
    pool = {}
    DRAFTS = CFG['drafts']
    for d in os.listdir(DRAFTS):
        b2 = os.path.join(DRAFTS, d)
        tlp = os.path.join(b2, 'Timelines')
        if not os.path.isdir(tlp):
            continue
        for u in os.listdir(tlp):
            p = os.path.join(tlp, u, 'template.json')
            if not os.path.exists(p):
                continue
            try:
                j = json.load(open(p, 'r', encoding='utf-8'))
            except Exception:
                continue
            for m in j.get('materials', {}).get('audios', []):
                mid = m.get('music_id')
                pa = m.get('path') or ''
                if mid and pa and os.path.exists(os.path.join(b2, pa)):
                    pool.setdefault(str(mid), os.path.join(b2, pa))

    audir = os.path.join(base, 'materials', 'audio')
    os.makedirs(audir, exist_ok=True)
    fixed = stuck = 0
    for u, name in tls:
        d, fn = load_tl(base, u)
        if d is None:
            print(f'{u[:8]} 跳过（无明文）'); continue
        n = 0
        for m in d.get('materials', {}).get('audios', []):
            if not m.get('music_id'):
                continue
            p = m.get('path') or ''
            if p.startswith('materials/') and os.path.exists(os.path.join(base, p)):
                continue
            src = pool.get(str(m['music_id']))
            if not src:
                stuck += 1
                print(f'  无法修复（曲库缓存找不到）: {m.get("name")} [{m.get("music_id")}]')
                continue
            bn = os.path.basename(src)
            dst = os.path.join(audir, bn)
            if not os.path.exists(dst):
                shutil.copy2(src, dst)
            m['path'] = 'materials/audio/' + bn
            n += 1
        if n:
            save_tl(base, u, d, fn)
        fixed += n
        print(f'{u[:8]} {name}: 修复路径 {n} 条')
    sync_root(base, main)
    print(f'完成：修复 {fixed} 条，无法修复 {stuck} 条')


def cmd_apply(a):
    check_app()
    base = draft_dir(a.draft)
    tls, main = tl_uuids(base)
    plan = json.load(open(a.plan, 'r', encoding='utf-8'))
    mapped = resolve_plan(plan, tls)
    if not mapped:
        die('分段表没有匹配到任何时间线，key 请写 UUID 前 8 位或时间线名')

    cat = build_catalog()
    # 规范化曲名索引
    norm = {re.sub(r'\s+', '', k): k for k in cat}
    missing = set()
    for items in mapped.values():
        for it in items:
            if re.sub(r'\s+', '', it['music']) not in norm:
                missing.add(it['music'])
    if missing:
        print('以下曲目在曲库里找不到（请先在剪映里收藏/试听一次，或换曲）：')
        for m in sorted(missing):
            print('  -', m)
        die('存在无法解析的曲目，已中止（未写入任何文件）')

    total = 0
    for u, items in mapped.items():
        d, fn = load_tl(base, u)
        if d is None:
            print(f'{u[:8]} 跳过（无明文）')
            continue
        mats = d.setdefault('materials', {})
        auds = mats.setdefault('audios', [])
        fades = mats.setdefault('audio_fades', [])
        tracks = d.setdefault('tracks', [])
        audio_trs = [t for t in tracks if t.get('type') == 'audio']

        # --reset：若最后一条音频轨全部是曲库段，整轨移除（可重复执行）
        if a.reset and audio_trs:
            last = audio_trs[-1]
            ls = last.get('segments', [])
            idx = {m['id']: m for m in auds}
            if ls and all(idx.get(s.get('material_id'), {}).get('music_id') for s in ls):
                tracks.remove(last)
                audio_trs = [t for t in tracks if t.get('type') == 'audio']
                print(f'{u[:8]} 已移除旧 BGM 轨（{len(ls)} 段）')

        tpl_tr = copy.deepcopy(audio_trs[-1]) if audio_trs else {
            'attribute': 0, 'flag': 0, 'id': str(uuid.uuid4()).upper(),
            'is_default_name': True, 'name': '', 'segments': [],
            'type': 'audio', 'volume': 1.0,
        }
        tpl_tr['id'] = str(uuid.uuid4()).upper()
        tpl_tr['segments'] = []
        for k in ('is_default_name',):
            tpl_tr.setdefault(k, True)

        segs = []
        for it in items:
            key = norm[re.sub(r'\s+', '', it['music'])]
            src = cat[key]['material']
            m = copy.deepcopy(src)
            m['id'] = str(uuid.uuid4()).upper()
            m['name'] = it['music']
            m['material_name'] = it['music']
            dur_us = int(round((it['end'] - it['start']) * 1e6))
            seg = {
                'id': str(uuid.uuid4()).upper(),
                'material_id': m['id'],
                'target_timerange': {'start': int(round(it['start'] * 1e6)), 'duration': dur_us},
                'source_timerange': {'start': int(round(it.get('offset', 0) * 1e6)), 'duration': dur_us},
                'extra_material_refs': [],
                'volume': 1.0,
                'speed': 1.0,
                'source': 'segmentsourcenormal',
                'render_timerange': {},
                'responsive_layout': {},
                'enable_adjust': False, 'enable_adjust_mask': False,
                'enable_hsl': False, 'enable_lut': False,
            }
            fid = str(uuid.uuid4()).upper()
            fades.append({'id': fid, 'type': 'audio_fade',
                          'fade_in_duration': int(min(0.8, (it['end'] - it['start']) * 0.15) * 1e6),
                          'fade_out_duration': int(min(1.5, (it['end'] - it['start']) * 0.25) * 1e6)})
            seg['extra_material_refs'].append(fid)
            # 电平校准
            mean = probe_db(cat[key]['abs_path'])
            if mean is not None:
                seg['volume'] = round(max(0.05, min(1.0, 10 ** ((CFG['target_db'] - mean) / 20.0))), 4)
            elif not CALIB_WARNED[0]:
                CALIB_WARNED[0] = True
                print('[提示] 未找到 ffmpeg，跳过音量校准（BGM 音量保持 1.0）。'
                      '需要校准请装 ffmpeg 或在 bgm_config.json 里指定路径。')
            auds.append(m)
            segs.append(seg)

        tpl_tr['segments'] = segs
        tracks.append(tpl_tr)
        save_tl(base, u, d, fn)
        total += len(segs)
        print(f'{u[:8]} 写入 {len(segs)} 段')

    sync_root(base, main)
    print(f'完成，共 {total} 段。请运行 verify 校验。')


def cmd_verify(a):
    base = draft_dir(a.draft)
    tls, main = tl_uuids(base)
    bad = 0
    for u, name in tls:
        d, fn = load_tl(base, u)
        if d is None:
            print(f'{u[:8]} {name}: 读不到明文'); bad += 1; continue
        auds = {m['id']: m for m in d.get('materials', {}).get('audios', [])}
        fade_ids = {f['id'] for f in d.get('materials', {}).get('audio_fades', [])}
        segs = [s for tr in d.get('tracks', []) if tr.get('type') == 'audio' for s in tr.get('segments', [])]
        cseg = [s for s in segs if auds.get(s.get('material_id'), {}).get('music_id')]
        cseg.sort(key=lambda s: (s.get('target_timerange') or {}).get('start', 0))
        gap = miss = nofade = nameless = over = 0
        prev = 0
        for s in cseg:
            tr = s.get('target_timerange') or {}
            st, du = tr.get('start', 0), tr.get('duration', 0)
            if st - prev > 300000:
                gap += (st - prev) / 1e6
            prev = max(prev, st + du)
            m = auds[s['material_id']]
            p = m.get('path') or ''
            if not p or not os.path.exists(os.path.join(base, p)):
                miss += 1
            if not any(r in fade_ids for r in (s.get('extra_material_refs') or [])):
                nofade += 1
            if not (m.get('name') or '').strip():
                nameless += 1
            sr = s.get('source_timerange') or {}
            if m.get('duration') and (sr.get('start', 0) + sr.get('duration', 0)) > m['duration'] + 1000:
                over += 1
        ok = (miss == 0 and gap == 0 and nofade == 0 and nameless == 0 and over == 0)
        bad += 0 if ok else 1
        print(f'{u[:8]} {name}: 曲库段={len(cseg):2d} 空档={gap:.2f}s 缺文件={miss} '
              f'无淡入淡出={nofade} 无名={nameless} 超界={over} {"OK" if ok else "**问题**"}')
    print('\n结果: ' + ('全部通过' if bad == 0 else f'{bad} 条时间线有问题'))


def count_drafts(p):
    """数一个目录里有多少个剪映草稿文件夹"""
    try:
        n = 0
        for e in os.scandir(p):
            if not e.is_dir():
                continue
            if any(os.path.exists(os.path.join(e.path, k)) for k in
                   ('draft_content.json', 'draft_meta_info.json', 'Timelines', 'draft_virtual_store.json')):
                n += 1
        return n
    except Exception:
        return -1


def scan_candidates():
    """按常见位置找剪映草稿目录"""
    cands = []
    if os.name == 'nt':
        import string
        for d in string.ascii_uppercase:
            root = f'{d}:/'
            if not os.path.exists(root):
                continue
            for s in ('我的文件/剪映/草稿/JianyingPro Drafts', '剪映/草稿/JianyingPro Drafts',
                      'JianyingPro Drafts', '我的文件/剪映/JianyingPro Drafts',
                      'Documents/JianyingPro Drafts'):
                p = root + s
                if os.path.isdir(p):
                    cands.append(p)
        for env in ('LOCALAPPDATA', 'APPDATA'):
            v = os.environ.get(env)
            if v:
                cands.append(os.path.join(v, 'JianyingPro/User Data/Projects/com.lveditor.draft'))
                cands.append(os.path.join(v, 'JianyingPro/User Data/Projects'))
    else:
        home = os.path.expanduser('~')
        for s in ('Movies/JianyingPro/User Data/Projects/com.lveditor.draft',
                  'Library/Application Support/JianyingPro/User Data/Projects/com.lveditor.draft',
                  'JianyingPro Drafts', 'Documents/JianyingPro Drafts'):
            cands.append(os.path.join(home, s))
    out = []
    for p in cands:
        p = p.replace('\\', '/').rstrip('/')
        if os.path.isdir(p) and p not in out:
            out.append(p)
    return out


def cmd_setup(a):
    print('=' * 58)
    print(' 漫剧配乐工作包 · 首次配置向导')
    print('=' * 58)
    print('系统:', 'Windows' if os.name == 'nt' else 'macOS/Linux',
          '  Python:', sys.version.split()[0])
    print()

    # 1) 草稿目录
    print('第 1 步 / 共 3 步：找到剪映的草稿目录')
    print('-' * 58)
    cands = scan_candidates()
    good = [(p, count_drafts(p)) for p in cands]
    good = [(p, n) for p, n in good if n > 0]
    if good:
        print('在你电脑上找到这些（后面的数字是里面有几个草稿）：')
        for i, (p, n) in enumerate(good, 1):
            mark = '  ← 推荐' if i == 1 else ''
            print(f'  [{i}] {p}   ({n} 个草稿){mark}')
    else:
        print('没自动找到。没关系，可以手动指定。')

    given = getattr(a, 'drafts', None)
    interactive = sys.stdin is not None and sys.stdin.isatty() and not a.yes
    chosen = None
    if given:
        chosen = given.replace('\\', '/').rstrip('/')
        print(f'\n使用命令行指定的目录: {chosen}')
    elif interactive:
        print('\n请输入编号选择，或直接粘贴你的草稿目录路径（回车=取消）：')
        try:
            ans = input('  > ').strip().strip('"').strip("'")
        except (EOFError, KeyboardInterrupt):
            ans = ''
        if not ans and good:
            chosen = good[0][0]
            print(f'  未输入，使用推荐: {chosen}')
        elif ans.isdigit() and good and 0 < int(ans) <= len(good):
            chosen = good[int(ans) - 1][0]
            print(f'  已选择: {chosen}')
        elif ans:
            chosen = ans.replace('\\', '/').rstrip('/')
    elif good:
        chosen = good[0][0]
        print(f'\n非交互模式，自动使用: {chosen}')

    if not chosen:
        print('\n[未配置] 你可以稍后手动编辑 tools/bgm_config.json 的 drafts_dir。')
        return

    n = count_drafts(chosen)
    if not os.path.isdir(chosen):
        die(f'目录不存在：{chosen}')
    if n <= 0:
        print(f'\n[注意] 这个目录存在，但没看到草稿文件。请确认它是「草稿位置」而不是上一级目录。')
        print('       在剪映里看：设置（齿轮）→ 草稿位置，那里显示的路径就是。')
        if interactive:
            try:
                if input('  仍要保存这个路径吗？(y/N) ').strip().lower() != 'y':
                    print('  已放弃保存。')
                    return
            except (EOFError, KeyboardInterrupt):
                return
    else:
        print(f'\n✓ 目录有效，里面有 {n} 个草稿')

    # 2) ffmpeg
    print('\n第 2 步 / 共 3 步：检查 ffmpeg（用来校准 BGM 音量，可选）')
    print('-' * 58)
    ff = getattr(a, 'ffmpeg', None) or CFG.get('ffmpeg') or _find_ffmpeg()
    if ff and os.path.exists(ff):
        print('✓ 已找到:', ff)
    else:
        ff = ''
        print('✗ 没找到。不影响使用，只是每段 BGM 音量保持原始值（不会自动压到 -19dB）。')
        print('  想装的话：Windows 装 ffmpeg 后把它加到 PATH；macOS 用 brew install ffmpeg。')

    # 3) 写入配置
    print('\n第 3 步 / 共 3 步：保存配置')
    print('-' * 58)
    cfgp = os.path.join(HERE, 'bgm_config.json')
    cfg = {'drafts_dir': chosen, 'ffmpeg': ff, 'target_db': CFG.get('target_db', -19.0)}
    if os.path.exists(cfgp):
        try:
            old = json.load(open(cfgp, 'r', encoding='utf-8'))
            old.update({k: v for k, v in cfg.items() if v})
            cfg = old
        except Exception:
            pass
    with open(cfgp, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print('✓ 已保存到:', cfgp)
    print(json.dumps(cfg, ensure_ascii=False, indent=2))

    # 自检
    CFG['drafts'] = chosen
    CFG['ffmpeg'] = ff
    print('\n' + '=' * 58)
    print(' 配置完成 · 自检')
    print('=' * 58)
    names = []
    try:
        names = sorted([e.name for e in os.scandir(chosen)
                        if e.is_dir() and not e.name.startswith('.')])[:6]
    except Exception:
        pass
    print(f'草稿数量: {count_drafts(chosen)}')
    print('前几个草稿:', ' / '.join(names) if names else '(无)')
    print('\n下一步（就在本包目录下执行）：')
    print('  python tools/bgm_tool.py config            再看一遍配置')
    print('  python tools/bgm_tool.py info "草稿名"      看这部剧的结构')
    print('\n提示：每次动手前，先完全退出剪映（含托盘/菜单栏图标），否则写入会被覆盖。')


def cmd_config(a):
    print('脚本目录  :', HERE)
    print('草稿目录  :', CFG['drafts'] or '(未配置)',
          '✓ 存在' if CFG['drafts'] and os.path.isdir(CFG['drafts']) else '✗ 不存在')
    print('ffmpeg    :', CFG['ffmpeg'] or '(未找到，音量校准将跳过)')
    print('目标电平  :', CFG['target_db'], 'dB')
    cfgp = os.path.join(HERE, 'bgm_config.json')
    print('配置文件  :', cfgp, '✓' if os.path.exists(cfgp) else '✗ 未创建')
    ok = CFG['drafts'] and os.path.isdir(CFG['drafts'])
    if not ok:
        print('\n[需要配置] 草稿目录没找到。直接跑：python tools/bgm_tool.py setup')
    if ok:
        n = count_drafts(CFG['drafts'])
        print('可见草稿  :', n, '个')
        if n <= 0:
            print('[提示] 这个目录里没看到草稿，可能选错层级了。跑 setup 重新选。')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--drafts', default=None, help='草稿目录（覆盖配置文件）')
    ap.add_argument('--ffmpeg', default=None, help='ffmpeg 可执行文件（覆盖配置文件）')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('setup'); p.add_argument('--yes', action='store_true', help='不提问，自动选推荐目录'); p.set_defaults(func=cmd_setup)
    p = sub.add_parser('config'); p.set_defaults(func=cmd_config)
    p = sub.add_parser('info'); p.add_argument('draft'); p.set_defaults(func=cmd_info)
    p = sub.add_parser('subs'); p.add_argument('draft'); p.add_argument('--uuid', default=''); p.set_defaults(func=cmd_subs)
    p = sub.add_parser('catalog'); p.add_argument('--grep', default=''); p.add_argument('--limit', type=int, default=40); p.set_defaults(func=cmd_catalog)
    p = sub.add_parser('apply'); p.add_argument('draft'); p.add_argument('plan'); p.add_argument('--reset', action='store_true'); p.set_defaults(func=cmd_apply)
    p = sub.add_parser('verify'); p.add_argument('draft'); p.set_defaults(func=cmd_verify)
    p = sub.add_parser('repair'); p.add_argument('draft'); p.set_defaults(func=cmd_repair)
    a = ap.parse_args()
    load_cfg(a)
    a.func(a)


if __name__ == '__main__':
    main()
