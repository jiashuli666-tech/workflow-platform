# -*- coding: utf-8 -*-
"""3D 漫剧分镜质检器 v2.12（对齐 3D 漫剧分镜提示词 v2.12 预演锚定版 + 3D 资产 V16.3 口径）
用法: python check_storyboard_3d.py <分镜txt> <剧本txt> [--assets 资产清单.json]
检查: 八段字段(3D版)/CG写实风格锚/渲染锚/负面词尾/3-7镜顺次/台词≤3句≤70字/
      逐字命中与全覆盖/资产≤9/音色≤3/禁词/服饰/正文@/道具挂载(镜头资产扫描)/末镜有人
"""
import argparse
import io, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

FIELDS = ['画面质感与风格：', '光影与渲染设定：', '场景：', '角色站位及装备态：', '镜头内容：', '保持无字幕']
BANNED = ['脚踝', '慢慢地', '缓缓地', '渐渐地', '即将', '正要', '一群人', '所有人', '众人', '他们',
          '面无表情', '眼神泛光', '目光发亮', '眼睛放光', '眼中闪着光', '眼底有光芒', '黑压压']
CLOTH = ['穿着', '身着', '身穿', '外穿', '上衣', '裤腿', '棉袄', '衬衫', '外套']
ALIAS = {
    '拐杖': '旧木拐杖', '挎包': '陈秋霞的帆布挎包', '药箱': '家庭医药箱',
    '手帕': '染血手帕', '钱票': '补偿钱票', '粮票': '全国粮票',
    '存折': '陆致远的存折', '存单': '定期储蓄存单', '招工通知': '机械总厂招工通知',
    '报名表': '下乡报名表', '公文包': '陈国海的公文包', '皮带': '陈国海的皮带',
    '诊疗记录': '陈秋霞的诊疗记录', '手电筒': '手电筒', '闹钟': '闹钟',
    '水壶': '铁皮水壶', '行李箱': '下乡行李箱', '三轮车': '自行三轮车',
    '腕表': '顾建军的腕表', '镜子': '小镜子', '搪瓷碗': '茄子醡搪瓷碗',
    '合影': '援边医疗队合影',
}


def load_manifest(path):
    if not path or not os.path.exists(path):
        return [], set()
    try:
        d = json.load(io.open(path, encoding='utf-8'))
    except Exception:
        return [], set()
    out = []
    for x in d.get('道具设定', []):
        full = x.get('道具名称')
        if not full:
            continue
        stem = full.split('_')[0]
        keys = {stem}
        m = re.match(r'^(.+?)的(.+)$', stem)
        if m:
            keys.add(m.group(2))
        out.append((stem, keys))
    names = set()
    for key in ('人物设定', '场景设定', '道具设定'):
        for item in d.get(key, []):
            names.add(item.get('角色名称') or item.get('场景名称') or item.get('道具名称'))
    names.discard(None)
    return out, names


PROPS = []
ASSET_NAMES = set()


def check(path, script):
    t = io.open(path, encoding='utf-8').read()
    parts = re.split(r'(?m)^分镜(\d+)\n', t)
    rows, errs = [], []
    nums = [int(parts[i]) for i in range(1, len(parts), 2)]
    if nums != list(range(1, len(nums) + 1)):
        errs.append('段号不连续')
    for i in range(1, len(parts), 2):
        n, b = parts[i], parts[i + 1]
        lines = [l for l in b.split('\n') if l.strip()]
        if not lines:
            errs.append('分镜%s 为空' % n); continue
        head, body = lines[0], '\n'.join(lines[1:])
        shots = re.findall(r'镜头(\d+)，', body)
        dlg = re.findall(r'\{([^}]*)\}', b)
        chars = sum(len(x) for x in dlg)
        assets = head.count('@')
        voices = len(set(re.findall(r'@([^@\s，、]+?参考音色)', b)))
        f = []
        if not 3 <= len(shots) <= 7:
            f.append('镜头%d' % len(shots))
        elif [int(x) for x in shots] != list(range(1, len(shots) + 1)):
            f.append('镜头号跳号')
        if len(dlg) > 3: f.append('台词%d句' % len(dlg))
        if chars > 70: f.append('台词%d字' % chars)
        if assets > 9: f.append('资产%d' % assets)
        if voices > 3: f.append('音色%d' % voices)
        miss = [x for x in FIELDS if x not in b]
        if miss: f.append('缺字段' + '/'.join(m.strip('：') for m in miss))
        # 3D 专属
        for l in lines:
            if l.startswith('画面质感与风格：'):
                if '电影级CG写实渲染' not in l: f.append('风格锚缺失')
                if '国漫' in l: f.append('出现国漫')
                for kw in ('精品3D动画风格', '皮克斯', '虚幻', '卡通化'):
                    if kw in l: f.append('出现动画风:' + kw)
                if '8K超清' not in l: f.append('画质锁非8K')
            if l.startswith('光影与渲染设定：') and 'PBR' not in l:
                f.append('缺PBR渲染锚')
            if l.startswith('保持无字幕'):
                for kw in ('非真人实拍', '非2D', '非胶片实拍'):
                    if kw not in l: f.append('末行缺' + kw)
        plain = re.sub(r'\{[^}]*\}', '', b)
        for w in BANNED:
            if w in plain: f.append('禁词:' + w)
        for w in CLOTH:
            if w in plain: f.append('疑似服饰:' + w); break
        body2 = re.sub(r'@[^@\s，、]+?参考音色', '', b)
        bl = [l for l in body2.split('\n') if l.strip()]
        if len(bl) > 1 and '@' in ''.join(bl[1:]):
            f.append('正文出现@')
        bad = [x for x in dlg if x not in script]
        if bad: f.append('台词非原文%d句' % len(bad))
        # 道具挂载
        tagged = set(re.findall(r'@([^ 、\s]+) 是', head))
        stems = set()
        for x in tagged:
            s = x.split('_')[0]
            stems.add(s)
            m = re.match(r'^(.+?)的(.+)$', s)
            if m: stems.add(m.group(2))
        # @ 名称必须在资产清单内
        if ASSET_NAMES:
            invalid = [x for x in tagged if x not in ASSET_NAMES]
            if invalid: f.append('资产越界:' + '/'.join(invalid[:3]))
        missp = []
        for stem, keys in PROPS:
            if stem in stems: continue
            hit = any(k in body for k in keys if len(k) >= 2)
            if not hit:
                for a, tgt in ALIAS.items():
                    if a in body and tgt == stem:
                        hit = True; break
            if hit: missp.append(stem)
        if missp: f.append('道具缺挂:' + '/'.join(missp[:3]))
        # 末镜有人
        last = [l for l in body.split('\n') if l.startswith('镜头')]
        if last and not any(ch in last[-1] for ch in re.findall(r'@([^_ 、\s]+)', head)):
            f.append('末镜疑无人')
        rows.append((n, len(shots), len(dlg), chars, assets, voices, f))
        if f: errs.append('分镜%s: %s' % (n, '、'.join(f)))
    if script:
        src, _ = coverage(script, t)
        total = sum(r[2] for r in rows)
        if total < len(src):
            errs.append('台词条数少于剧本(%d<%d，疑同一句重复覆盖)' % (total, len(src)))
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
        if re.match(r'^\d+-\d+$', key) or re.match(r'^第?\d+集$', key) or \
           any(k in key for k in ('出场', '人物', '场景', '地点', '时间', '备注', '镜头')):
            continue
        if m.group(2).strip():
            src.append(m.group(2).strip())
    missed = [x for x in src if x not in storyboard]
    return src, missed


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('storyboard')
    ap.add_argument('script')
    ap.add_argument('--assets', default=None)
    a = ap.parse_args()
    PROPS, ASSET_NAMES = load_manifest(a.assets)
    p = a.storyboard
    s = io.open(a.script, encoding='utf-8').read() if a.script else ''
    rows, errs = check(p, s)
    print('段数 %d  总镜头 %d  总台词 %d 句' % (len(rows), sum(r[1] for r in rows), sum(r[2] for r in rows)))
    for r in rows:
        print('  分镜%-3s 镜%d 台词%d句 %d字 资产%d 音色%d %s' %
              (r[0], r[1], r[2], r[3], r[4], r[5], ('← ' + '、'.join(r[6])) if r[6] else ''))
    if s:
        src, missed = coverage(s, io.open(p, encoding='utf-8').read())
        print('剧本台词 %d 句，已覆盖 %d 句' % (len(src), len(src) - len(missed)))
        if missed:
            print('  ✗ 漏台词 %d 句:' % len(missed))
            for x in missed[:6]:
                print('     -', x[:30])
            errs.append('漏台词%d句' % len(missed))
    print('问题:', '无' if not errs else '')
    for e in errs:
        print('  ✗', e)
    sys.exit(0 if not errs else 1)
