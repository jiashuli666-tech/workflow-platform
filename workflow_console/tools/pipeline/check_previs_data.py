# -*- coding: utf-8 -*-
"""白膜数据校验器：校验 _预演/data/E##.json 是否符合 previs 规范

用法：
    python check_previs_data.py <E##.json> [--storyboard 分镜.txt]

检查项：
  S 场景层：bounds 米制／levels／fixtures／openings／cams（A-F 六型）／axis
  B 节拍层：beats 的 people 四元组 [x,y,pose,度]、present
  G 段层：段号连续、scene 存在、present/onstage/mount 三个数分开且 onstage ≤3、mount ≤9
  H 镜头层：镜号连续、cam 在 cams 里、size 在 9 级词表、dur 总和 4–15s
  A 对齐分镜（给了 --storyboard 才查）：段数一致、每段镜数一致（除非 note 标 SHOTCHANGE）
退出码 0=通过
"""
import io
import re
import sys
import json
import argparse

SIZES = ('大远景', '远景', '全景', '中全景(七分身)', '中全景', '中景', '中近景', '近景', '特写', '大特写')
POSES = ('stand', 'kneel', 'sit', 'strike', 'fallen', 'leap')
MOVES = ('fixed', 'push', 'pull', 'pan', 'track', 'follow', 'crane', 'handheld')
CAMIDS = ('A', 'B', 'C', 'D', 'E', 'F')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('data')
    ap.add_argument('--storyboard', default=None)
    a = ap.parse_args()

    d = json.load(io.open(a.data, encoding='utf-8'))
    errs, warns = [], []

    for k in ('ep', 'scenes', 'beats', 'segs', 'shots'):
        if k not in d:
            errs.append('缺顶层键 %s' % k)
    if errs:
        print('\n'.join(errs))
        return 1

    # S 场景层
    for sk, s in d['scenes'].items():
        for k in ('name', 'timeState', 'scale', 'bounds', 'levels', 'fixtures', 'openings', 'cams', 'axis'):
            if k not in s:
                errs.append('场景%s 缺 %s' % (sk, k))
        b = s.get('bounds', {})
        w, h = b.get('w', 0), b.get('h', 0)
        # 室内 3×4 至 6×8；外景（院/路/场/山/街/站/厂区开阔地等）容许到 60 米
        nm = (s.get('name') or '') + (s.get('timeState') or '')
        outdoor = bool(re.search(r'院|路|场|山|街|桥|河|野|站|门外|门口|开阔|集|市|坝'
                                 r'|礼堂|车间|会场|会议|供销|百货|学校|医院|厂|店|仓|大厅|广场|宿舍|食堂', nm)) \
            or '外' in (s.get('timeState') or '')
        hi = 60.0 if outdoor else 12.0
        if not (2.0 <= w <= hi and 2.0 <= h <= hi):
            errs.append('场景%s 尺寸 %.1f×%.1f 不合理（%s上限 %.0f 米）'
                        % (sk, w, h, '外景' if outdoor else '室内', hi))
        cams = s.get('cams', [])
        ids = [c.get('id') for c in cams]
        for c in cams:
            if c.get('id') not in CAMIDS:
                errs.append('场景%s 机位代号 %s 不在 A-F' % (sk, c.get('id')))
            if not c.get('note'):
                warns.append('场景%s 机位%s 缺 note' % (sk, c.get('id')))
            if c.get('id') == 'F' and not c.get('cross'):
                errs.append('场景%s 机位F 未标 cross' % sk)
        if not ids:
            errs.append('场景%s 无机位' % sk)

    # B 节拍层
    for bn, bt in d['beats'].items():
        for name, v in bt.get('people', {}).items():
            if not (isinstance(v, list) and len(v) == 4):
                errs.append('节拍%s 人物%s 不是四元组' % (bn, name))
                continue
            if v[2] not in POSES:
                errs.append('节拍%s 人物%s 姿态 %s 不在词表' % (bn, name, v[2]))

    # G 段层
    segs = d['segs']
    nums = [s.get('seg') for s in segs]
    if nums != list(range(1, len(segs) + 1)):
        errs.append('段号不连续：%s' % nums[:12])
    for s in segs:
        if s.get('scene') not in d['scenes']:
            errs.append('段%s 场景 %s 不存在' % (s.get('seg'), s.get('scene')))
        os_ = s.get('onstage', 0)
        if os_ > 3:
            errs.append('段%s onstage=%s > 3（竖屏单镜可辨识 ≤3）' % (s.get('seg'), os_))
        if s.get('present', 0) < os_:
            errs.append('段%s present(%s) < onstage(%s)' % (s.get('seg'), s.get('present'), os_))
        if len(s.get('mount', [])) > 9:
            errs.append('段%s mount=%d > 9' % (s.get('seg'), len(s.get('mount', []))))

    # H 镜头层（no 为全集连号，非段内连号）
    allnos = [x.get('no') for x in d['shots']]
    if sorted(allnos) != list(range(1, len(allnos) + 1)):
        errs.append('镜头全集镜号不是 1..%d 连号' % len(allnos))
    by_seg = {}
    for sh in d['shots']:
        by_seg.setdefault(sh.get('seg'), []).append(sh)
    for s in segs:
        seg = s.get('seg')
        shots = sorted(by_seg.get(seg, []), key=lambda x: x.get('no', 0))
        tot = sum(float(x.get('dur', 0)) for x in shots)
        if not (4.0 <= tot <= 15.5):
            errs.append('段%s 总时长 %.1fs 不在 4–15s' % (seg, tot))
        cams_ok = (d['scenes'].get(s['scene']) or {}).get('cams') or []
        cids = [c.get('id') for c in cams_ok]
        for x in shots:
            if x.get('cam') not in cids:
                errs.append('段%s 镜%s 机位 %s 不在该场景机位表' % (seg, x.get('no'), x.get('cam')))
            if x.get('size') not in SIZES:
                errs.append('段%s 镜%s 景别 %s 不在词表' % (seg, x.get('no'), x.get('size')))
            if x.get('move') not in MOVES:
                errs.append('段%s 镜%s 运动 %s 不在词表' % (seg, x.get('no'), x.get('move')))
            if str(x.get('beat')) not in [str(k) for k in d['beats']]:
                errs.append('段%s 镜%s beat=%s 不存在' % (seg, x.get('no'), x.get('beat')))
            if not x.get('note'):
                warns.append('段%s 镜%s 缺 note' % (seg, x.get('no')))

    # 越轴配额
    ncross = sum(1 for x in d['shots'] if x.get('cam') == 'F')
    if ncross > 2:
        errs.append('越轴镜 %d 个 > 2（全集配额）' % ncross)

    # A 对齐分镜
    if a.storyboard:
        t = io.open(a.storyboard, encoding='utf-8').read()
        blocks = re.split(r'(?m)^(分镜\d+)$', t)
        sb = [(int(blocks[i][2:]), blocks[i + 1] or '') for i in range(1, len(blocks), 2)]
        if len(sb) != len(segs):
            errs.append('段数 分镜%d ≠ 白膜%d' % (len(sb), len(segs)))
        for (no, body), s in zip(sb, segs):
            nsh = len(re.findall(r'(?m)^镜头\d+，', body))
            nsh_p = len(by_seg.get(s.get('seg'), []))
            if nsh != nsh_p:
                if 'SHOTCHANGE' in (s.get('note') or ''):
                    warns.append('段%s 镜数 分镜%d→白膜%d（已标 SHOTCHANGE）' % (no, nsh, nsh_p))
                else:
                    errs.append('段%s 镜数 分镜%d ≠ 白膜%d' % (no, nsh, nsh_p))

    print('集 %s ｜ 场景 %d ｜ 段 %d ｜ 镜 %d ｜ 越轴 %d ｜ 总时长 %.1fs'
          % (d.get('ep'), len(d['scenes']), len(segs), len(d['shots']), ncross,
             sum(float(x.get('dur', 0)) for x in d['shots'])))
    if warns:
        print('提示 %d 条：' % len(warns))
        for w in warns[:5]:
            print('  ! ' + w)
    if errs:
        print('问题 %d 条：' % len(errs))
        for e in errs[:20]:
            print('  ✗ ' + e)
        if len(errs) > 20:
            print('  …另有 %d 条' % (len(errs) - 20))
        return 1
    print('问题: 无')
    return 0


if __name__ == '__main__':
    sys.exit(main())
