#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拆集质检：验证「原剧本 → 分集 TXT」是否零丢失、零改写。

用法：
    python check_split.py <原始剧本.docx|.txt> <分集TXT目录> <剧名>

检查四项：
1. 命名规范：`剧名-NN.txt`，两位集号；总纲为 `剧名-00-总纲与人物小传.txt`
2. 集号连续：1..N 无缺号、无重号
3. 逐字无损：全部 TXT（含总纲）去空白后拼起来，与原 docx 去空白后拼起来**完全相等**
4. 规模统计：单集字数区间、场次（`N-M：` 行）区间、总字数

退出码：0 全过；1 有问题。

为什么第 3 项这样比：
分集只允许「切」不允许「改」。去空白后比全文，任何一处漏句、改字、调序都会导致字符串不等。
比完若不等，会打印首个差异位置及前后文，便于定位。
"""
import os
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
EP_FILE = re.compile(r'^(?P<drama>.+)-(?P<num>\d{2,3})\.txt$')
HEAD_SUFFIX = '-00-总纲与人物小传.txt'
SCENE_RE = re.compile(r'^\d+-\d+[：:\s]')
WS = re.compile(r'\s+')


def q(tag):
    return '{%s}%s' % (NS, tag)


def read_docx_text(path):
    """读原文纯文本。支持 .docx 与 .txt；.doc 不支持（请先另存为 docx）。"""
    low = path.lower()
    if low.endswith('.txt'):
        for enc in ('utf-8-sig', 'utf-8', 'gbk'):
            try:
                return open(path, encoding=enc).read()
            except UnicodeDecodeError:
                continue
        return open(path, encoding='utf-8', errors='ignore').read()
    if low.endswith('.doc'):
        raise SystemExit('[错误] 不支持 .doc，请先用 Word 另存为 .docx 或 .txt')
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read('word/document.xml'))
    paras = []
    for p in root.find(q('body')).iter(q('p')):
        paras.append(''.join((t.text or '') for t in p.iter(q('t'))))
    return '\n'.join(paras)


def squash(s):
    return WS.sub('', s)


def first_diff(a, b, ctx=40):
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    lo = max(0, i - ctx)
    return i, a[lo:i + ctx], b[lo:i + ctx]


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    src, txt_dir, drama = sys.argv[1], sys.argv[2], sys.argv[3]
    errs, warns = [], []

    if not os.path.isfile(src):
        print('[错误] 原始剧本不存在：%s' % src)
        return 1
    if not os.path.isdir(txt_dir):
        print('[错误] 分集目录不存在：%s' % txt_dir)
        return 1

    files = sorted(f for f in os.listdir(txt_dir) if f.lower().endswith('.txt'))
    if not files:
        print('[错误] 分集目录里没有 txt')
        return 1

    # 1 命名规范
    eps, head_file, other = [], None, []
    for f in files:
        if f == drama + HEAD_SUFFIX:
            head_file = f
            continue
        m = EP_FILE.match(f)
        if m and m.group('drama') == drama:
            eps.append((int(m.group('num')), f))
        else:
            other.append(f)
    if other:
        errs.append('命名不符合「%s-NN.txt」的文件 %d 个：%s' % (drama, len(other), other[:5]))
    if not eps:
        errs.append('没有识别到任何分集文件（期望 %s-01.txt 这种）' % drama)

    # 2 集号连续
    nums = sorted(n for n, _ in eps)
    if nums:
        miss = [n for n in range(1, nums[-1] + 1) if n not in nums]
        dup = sorted({n for n in nums if nums.count(n) > 1})
        if miss:
            errs.append('缺集：%s' % miss)
        if dup:
            errs.append('重号：%s' % dup)
        if nums[0] != 1:
            warns.append('起始集号是 %d，不是 1' % nums[0])

    # 3 逐字无损（含总纲）
    concat = []
    for _, f in eps:
        concat.append(open(os.path.join(txt_dir, f), encoding='utf-8', errors='ignore').read())
    if head_file:
        concat.insert(0, open(os.path.join(txt_dir, head_file),
                              encoding='utf-8', errors='ignore').read())
    got = squash(''.join(concat))
    want = squash(read_docx_text(src))
    lossless = (got == want)

    print('=' * 60)
    print('拆集质检：%s' % drama)
    print('=' * 60)
    print('  原始剧本     %s' % os.path.basename(src))
    print('  分集文件     %d 个（含总纲 %s）' % (len(files), '有' if head_file else '无'))
    print('  集号         %s' % ('%d–%d，共 %d 集' % (nums[0], nums[-1], len(nums)) if nums else '未识别'))
    print('  原文字符     %d（去空白）' % len(want))
    print('  分集字符     %d（去空白）' % len(got))
    print('  逐字无损     %s' % ('是' if lossless else '否'))

    if not lossless:
        i, a, b = first_diff(got, want)
        print()
        print('  首处差异位于第 %d 字符' % i)
        print('    分集：…%s…' % a)
        print('    原文：…%s…' % b)
        errs.append('分集与原文不一致（第 %d 字符起），存在漏句/改字/调序' % i)

    # 4 规模统计
    if eps:
        stat = []
        for n, f in eps:
            t = open(os.path.join(txt_dir, f), encoding='utf-8', errors='ignore').read()
            scenes = sum(1 for ln in t.splitlines() if SCENE_RE.match(ln.strip()))
            stat.append((n, len(t), scenes))
        chars = [s[1] for s in stat]
        sc = [s[2] for s in stat]
        print('  单集字数     %d–%d（均 %d）' % (min(chars), max(chars), sum(chars) // len(chars)))
        print('  单集场次     %d–%d' % (min(sc), max(sc)))
        zero = [n for n, _, s in stat if s == 0]
        if zero:
            warns.append('无场次标记（`N-M：` 行）的集：%s' % zero[:8])
        thin = [n for n, c, _ in stat if c < 800]
        if thin:
            warns.append('字数偏少（<800）的集：%s' % thin[:8])

    if errs:
        print('\n[错误] %d 项' % len(errs))
        for e in errs:
            print('  - %s' % e)
    if warns:
        print('\n[警告] %d 项' % len(warns))
        for w in warns:
            print('  - %s' % w)
    print('\n结论：%s' % ('不通过，先修错误项' if errs else '通过（逐字无损、集号连续）'))
    return 0 if not errs else 1


if __name__ == '__main__':
    sys.exit(main())
