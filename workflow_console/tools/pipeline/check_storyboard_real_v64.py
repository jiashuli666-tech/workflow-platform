# -*- coding: utf-8 -*-
"""仿真人分镜 v6.4 校验器（时序绑定版）

相对 v6.3 新增/变更的检查项：
  A 画风行末句必须是「画面为纯画面，不含任何文字图层。」
  B 段尾三行负向必须逐字照抄（v6.4 §3-A 三），后接防畸变行
  C 单镜台词 ≤35 字符（v6.4 §5-A 四）
  D 每个台词镜的情绪括号内必须带时序型标记 ①/②/③/④（§5-A 一）
  E OS 镜头：心想句必须写嘴部闭合；同镜不得同时有说道与心想（§2.7–2.9）
  F 三层空间：角色站位行须写明前景/中景/远景（§9-A）
  G 剧本动作顺序与台词逐字同序（沿用 v6.3）
  H 资产白名单、禁词、音色槽（沿用 v6.3，并入 v6.4 新禁词）

用法：
  python check_storyboard_real_v64.py <分镜.txt> <剧本.txt> [--assets 白名单.md]
退出码 0=通过，1=有错
"""
import io
import re
import sys
import os
import argparse

SIZES = ('大远景', '远景', '全景', '中全景(七分身)', '中全景', '中景', '中近景', '近景', '特写', '大特写')

STYLE_TAIL = '画面为纯画面，不含任何文字图层。'
TAIL3 = (
    '【画面零文字】本段画面内无台词字幕、无字幕条、无花字、无标题、无片名、无角标、无台标、无滚动字幕、无弹幕、无贴纸、无水印、无logo、无签名、无时间码、无进度条。',
    '【文字无落脚】画面下缘不设文字带，底部直接是场景本身（地面、衣物下摆、道具），没有任何空白横条可供放置文字。',
    '【台词只走音轨】{} 内台词经音轨与口型呈现，画面中不出现对应文字。',
)
TAIL4 = '人物形象无变形、无面部崩坏，视频全程不要在同一画面中复制相同人物，不要多人同脸。'
FIELDS = ('画面质感与风格：', '光影设定：', '场景：', '角色站位及装备态：', '镜头内容：')

# v6.4 硬约束 3 新增禁区
BAN_SOFT = ('慢慢地', '缓缓地', '渐渐地', '准备', '开始', '即将', '正要', '想要', '徐徐', '款款')
BAN_EYE = ('眼神泛光', '眼中闪着光', '眼底有光芒', '目光发亮', '眼睛放光')
BAN_REF = ('承接上段', '延续上一镜组', '影调同上段', '光影承接前段', '色温延续上段', '场景同上段', '同上段')
BAN_MISC = ('抖音爆款', '清晰地', '清晰可见')

SEQ_MARK = ('①', '②', '③', '④')
SEQ_MARK_OS = ('⑤', '⑤内心独白')
# OS 口型闭合：语义相同的写法都认。模型换说法（唇部/嘴唇、闭合/自然闭合）
# 不该被判定为缺约束——报给人看只会得到「这不就是一样的吗」。
OS_CLOSE = ('嘴唇自然闭合', '唇部自然闭合', '唇部闭合', '嘴唇闭合', '唇部放松闭合')


def load_assets(path):
    if not path or not os.path.exists(path):
        return None
    t = io.open(path, encoding='utf-8').read()
    names = set()
    for line in t.split('\n'):
        if line.startswith('#') or '`' in line or line.startswith('>'):
            continue
        for x in re.split(r'[、,，\s]+', line.strip()):
            if x:
                names.add(x)
    return names


def script_lines(path):
    out = []
    for ln in io.open(path, encoding='utf-8'):
        s = ln.strip()
        if not s or s.startswith('△') or s.startswith('出场人物'):
            continue
        if re.match(r'^\d+-\d+[：:]', s):
            continue
        m = re.match(r'^([^：:]{1,12})(（[^）]*）)?[：:](.+)$', s)
        if m:
            out.append(m.group(3).strip())
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('storyboard')
    ap.add_argument('script')
    ap.add_argument('--assets', default=None)
    a = ap.parse_args()

    t = io.open(a.storyboard, encoding='utf-8').read()
    known = load_assets(a.assets)
    errs, warns = [], []

    blocks = re.split(r'(?m)^(分镜(\d+))$', t)
    segs = [(int(blocks[i + 1]), blocks[i + 2]) for i in range(1, len(blocks), 3)]
    if not segs:
        print('未找到「分镜N」段标题')
        return 1

    nums = [n for n, _ in segs]
    if nums != list(range(1, len(nums) + 1)):
        errs.append('段号不连续：%s' % nums[:12])

    tot_shots = tot_dlg = 0
    for no, body in segs:
        shots = re.findall(r'(?m)^镜头(\d+)，([^，]*)', body)
        idx = [int(x[0]) for x in shots]
        if idx != list(range(1, len(idx) + 1)):
            errs.append('段%d：镜号不连续 %s' % (no, idx))
        if not (3 <= len(shots) <= 7):
            errs.append('段%d：镜数 %d 不在 3–7' % (no, len(shots)))
        for n, sz in shots:
            if sz.strip() not in SIZES:
                errs.append('段%d 镜%s：景别「%s」不在词表' % (no, n, sz.strip()))
        for f in FIELDS:
            if f not in body:
                errs.append('段%d：缺字段 %s' % (no, f))
        # A 画风行末句
        mm = re.search(r'(?m)^画面质感与风格：(.*)$', body)
        if mm and not mm.group(1).rstrip().endswith(STYLE_TAIL):
            errs.append('段%d：画风行未以「%s」结尾' % (no, STYLE_TAIL))
        # B 段尾三行
        for line in TAIL3:
            if line not in body:
                errs.append('段%d：段尾缺或改动了「%s…」' % (no, line[:8]))
        if TAIL4 not in body:
            errs.append('段%d：缺防畸变行' % no)
        # F 三层空间
        st = re.search(r'(?m)^角色站位及装备态：(.*)$', body)
        if st:
            seg_txt = st.group(1)
            for w in ('前景', '中景', '远景'):
                if w not in seg_txt:
                    warns.append('段%d：站位未写「%s」' % (no, w))
        # 台词
        dlg = re.findall(r'\{([^}]+)\}', body)
        if len(dlg) > 3:
            errs.append('段%d：台词 %d 句 > 3' % (no, len(dlg)))
        if sum(len(d) for d in dlg) > 70:
            errs.append('段%d：台词 %d 字 > 70' % (no, sum(len(d) for d in dlg)))
        # C 单镜 35 + D 时序标记 + E OS
        for ln in body.split('\n'):
            if not ln.startswith('镜头') or ln.startswith('镜头内容'):
                continue
            for m in re.finditer(r'\{([^}]+)\}', ln):
                if len(m.group(1)) > 35:
                    errs.append('段%d：单镜台词 %d 字 > 35「%s」' % (no, len(m.group(1)), m.group(1)[:20]))
            has_say = '说道' in ln
            has_os = '心想' in ln
            # 时序标记分两套（提示词 v6.4 §5-A + ⑤内心独白）：
            #   现场说话（说道）→ ①边说边做/②话音刚落即做/③做完才说/④说着说着做
            #   内心 OS（心想）→ ⑤内心独白 —— OS 是内心音轨、无口型（硬约束 2.7），
            #   ①-④的「话音与动作时序」对它不适用，标 ①-④ 反而是错的。
            # 两类不得混标、不得漏标。
            if has_say:
                if not any(s in ln for s in SEQ_MARK):
                    errs.append('段%d：台词镜缺时序型标记 ①/②/③/④' % no)
            if has_os:
                if not any(s in ln for s in SEQ_MARK_OS):
                    errs.append('段%d：OS 镜缺时序型标记 ⑤内心独白' % no)
            if has_say and has_os:
                errs.append('段%d：同一镜同时有说道与心想' % no)
            if has_os or '<内心OS>' in ln or '回忆OS' in ln:
                if not any(k in ln for k in OS_CLOSE):
                    errs.append('段%d：OS 镜头缺「嘴唇自然闭合」' % no)
        tot_shots += len(shots)
        tot_dlg += len(dlg)

    # G 台词逐字同序
    src = script_lines(a.script)
    got = re.findall(r'\{([^}]+)\}', t)
    if src != got:
        if len(src) != len(got):
            errs.append('台词条数 剧本%d ≠ 成稿%d' % (len(src), len(got)))
        for i in range(max(len(src), len(got))):
            x = src[i] if i < len(src) else '(缺)'
            y = got[i] if i < len(got) else '(缺)'
            if x != y:
                errs.append('第%d句不一致 剧本「%s」／成稿「%s」' % (i + 1, x[:24], y[:24]))
                if i > 6:
                    errs.append('…台词差异过多，后续从略')
                    break

    # H 资产
    if known is not None:
        for n in sorted(set(re.findall(r'@([^\s、，。｜（）]+)', t))):
            if re.fullmatch(r'E\d{2}_\d{2}|E\d{2}-S\d', n) or n.endswith('参考音色'):
                continue
            if n not in known:
                errs.append('资产「@%s」不在白名单' % n)

    # H 单段资产数 ≤9（v6.4 硬约束）
    for m in re.finditer(r'(?m)^分镜(\d+)$', t):
        seg = m.group(1)
        rest = t[m.end():]
        nxt = re.search(r'(?m)^分镜\d+$', rest)
        body = rest[:nxt.start()] if nxt else rest
        la = re.search(r'(?m)^(@[^\n]+)$', body)
        if not la:
            continue
        cnt = len([x for x in re.findall(r'@([^\s、，是]+)', la.group(1)) if not x.endswith('参考音色')])
        if cnt > 9:
            errs.append('段%s 挂了 %d 个资产（上限 9）' % (seg, cnt))

    # H 禁词
    body_only = re.sub(r'(?m)^分镜\d+$', '', t)
    for w in BAN_MISC + BAN_EYE:
        if w in body_only:
            errs.append('出现禁词「%s」' % w)
    for w in BAN_REF:
        if w in body_only:
            errs.append('出现指代词「%s」（须写实际内容）' % w)
    for w in BAN_SOFT:
        if w in body_only:
            warns.append('出现拖沓副词「%s」' % w)
    if re.search(r'分镜\s*\d', body_only):
        errs.append('正文出现「分镜N」')
    for w in ('·@', '｜@'):
        if w in t:
            errs.append('@ 紧贴符号「%s」（须各留半角空格）' % w)

    print('段数 %d ｜ 镜头 %d ｜ 台词 %d 句 ｜ 剧本 %d 句' % (len(segs), tot_shots, tot_dlg, len(src)))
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
