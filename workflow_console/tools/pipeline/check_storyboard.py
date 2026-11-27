# -*- coding: utf-8 -*-
"""仿真人分镜自动质检器 v1
用法: python check_storyboard.py <分镜txt> <剧本txt>
检查: 段数/镜头数3-7/台词<=3句<=70字/逐字命中/资产<=10/音色<=3/字段完整/禁词/@越界/服饰
"""
import io, re, sys

BANNED = ['脚踝','慢慢地','缓缓地','渐渐地','即将','正要','一群人','所有人','众人','他们',
          '面无表情','眼神泛光','目光发亮','眼睛放光','眼中闪着光','眼底有光芒','黑压压']
CLOTH = ['穿着','身着','身穿','外穿','上衣','裤腿','棉袄','衬衫','外套']
FIELDS = ['画面质感与风格：','光影设定：','场景：','角色站位及装备态：','镜头内容：','保持无字幕']

def check(path, script):
    t = io.open(path, encoding='utf-8').read()
    parts = re.split(r'(?:^|\n)分镜(\d+)\n', t)
    rows, errs = [], []
    if (len(parts) - 1) % 2:
        errs.append('分段标题格式异常')
    for i in range(1, len(parts), 2):
        n, b = parts[i], parts[i+1]
        shots = len(re.findall(r'镜头\d+，', b))
        dlg = re.findall(r'\{([^}]*)\}', b)
        chars = sum(len(x) for x in dlg)
        head = b.split('\n')[1] if len(b.split('\n')) > 1 else ''
        assets = head.count('@')
        voices = len(re.findall(r'@[^@\s]+?参考音色', b))
        miss = [f for f in FIELDS if f not in b]
        f = []
        if not 3 <= shots <= 7: f.append('镜头%d' % shots)
        if len(dlg) > 3: f.append('台词%d句' % len(dlg))
        if chars > 70: f.append('台词%d字' % chars)
        if assets > 9: f.append('资产%d' % assets)
        if voices > 3: f.append('音色%d' % voices)
        if miss: f.append('缺字段' + '/'.join(m.strip('：') for m in miss))
        plain = re.sub(r'\{[^}]*\}', '', b)
        for w in BANNED:
            if w in plain: f.append('禁词:' + w)
        for w in CLOTH:
            seg = re.sub(r'\{[^}]*\}', '', b)
            if w in seg: f.append('疑似服饰:' + w); break
        body2 = re.sub(r'@[^@\s，、]+?参考音色', '', b)
        lines = [l for l in body2.split('\n') if l.strip()]
        if len(lines) > 1 and '@' in ''.join(lines[1:]): f.append('正文出现@')
        bad = [x for x in dlg if x not in script]
        if bad: f.append('台词非原文%d句' % len(bad))
        rows.append((n, shots, len(dlg), chars, assets, voices, f))
        if f: errs.append('分镜%s: %s' % (n, '、'.join(f)))
    return rows, errs

def coverage(script, storyboard):
    src = []
    for ln in script.split('\n'):
        ln = ln.strip()
        if ln.startswith('△') or not ln:
            continue
        m = re.match(r'^([\u4e00-\u9fa5A-Za-z0-9（）()]{1,10})：(.*)$', ln)
        if not m:
            continue
        key = m.group(1)
        if re.match(r'^\d+-\d+$', key) or re.match(r'^第?\d+集$', key) or any(k in key for k in ('出场','人物','场景','地点','时间','备注','镜头')):
            continue
        if m.group(2).strip():
            src.append(m.group(2).strip())
    missed = [x for x in src if x not in storyboard]
    return src, missed

if __name__ == '__main__':
    p = sys.argv[1]
    s = io.open(sys.argv[2], encoding='utf-8').read() if len(sys.argv) > 2 else ''
    rows, errs = check(p, s)
    print('段数 %d  总镜头 %d  总台词 %d 句' % (len(rows), sum(r[1] for r in rows), sum(r[2] for r in rows)))
    for r in rows:
        print('  分镜%-3s 镜%d 台词%d句 %d字 资产%d 音色%d %s' % (r[0], r[1], r[2], r[3], r[4], r[5], ('← ' + '、'.join(r[6])) if r[6] else ''))
    if s:
        src, missed = coverage(s, io.open(p, encoding='utf-8').read())
        print('剧本台词 %d 句，已覆盖 %d 句' % (len(src), len(src) - len(missed)))
        if missed:
            print('  ✗ 漏台词 %d 句:' % len(missed))
            for x in missed[:6]:
                print('     -', x[:30])
            errs.append('漏台词%d句' % len(missed))
    print('问题:', '无' if not errs else '')
    for e in errs: print('  ✗', e)
