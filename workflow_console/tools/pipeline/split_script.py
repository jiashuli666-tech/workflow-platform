#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按「第N集」标题把剧本拆成逐集 TXT。工作区自带版，不依赖技能目录。

用法：
    python split_script.py <剧本.docx|.txt> <剧名> <输出目录>

规则（与项目既有分集完全一致）：
- 原文件**只读**，不写回、不改名、不移动
- 第 1 集之前的设定/大纲/人物小传 → 单独输出 `<剧名>-00-总纲与人物小传.txt`
- 每集输出 `<剧名>-NN.txt`（两位集号，超过 99 集自动三位）
- 集号不连续 → 报警但继续
- 找不到「第N集」标记 → 直接退出，**不按字数硬切**（硬切必错）
- 纯标准库，不需要 python-docx

拆完必须跑质检：
    python check_split.py <剧本原文> <分集目录> <剧名>
"""
import os
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
EP_RE = re.compile(r'^\s*第\s*(\d+)\s*集')
SCENE_RE = re.compile(r'^\d+-\d+[：:\s]')


def q(tag):
    return '{%s}%s' % (NS, tag)


def read_paragraphs(path):
    """返回段落列表。docx 逐段读；txt 按行读（空行保留，用于还原分集边界）。"""
    low = path.lower()
    if low.endswith('.txt'):
        for enc in ('utf-8-sig', 'utf-8', 'gbk'):
            try:
                raw = open(path, encoding=enc).read()
                break
            except UnicodeDecodeError:
                continue
        else:
            raw = open(path, encoding='utf-8', errors='ignore').read()
        return raw.splitlines()
    if low.endswith('.doc'):
        sys.exit('[错误] 不支持 .doc，请先用 Word 另存为 .docx 或 .txt')
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read('word/document.xml'))
    return [''.join((t.text or '') for t in p.iter(q('t')))
            for p in root.find(q('body')).iter(q('p'))]


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    src, drama, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]

    if not os.path.isfile(src):
        sys.exit('剧本不存在: %s' % src)
    os.makedirs(out_dir, exist_ok=True)

    paras = read_paragraphs(src)
    print('段落 %d / 字符 %d' % (len(paras), sum(len(p) for p in paras)))

    eps = [(i, int(EP_RE.match(p).group(1)), p.strip())
           for i, p in enumerate(paras) if EP_RE.match(p)]
    if len(eps) < 2:
        sys.exit('未找到「第N集」分集标记（命中 %d 处）。\n'
                 '请先确认剧本的分集写法（第1集 / 第01集 / 集数在别处），'
                 '不要按字数硬切——切错整部剧都要返工。' % len(eps))

    nums = [n for _, n, _ in eps]
    gaps = [(a, b) for a, b in zip(nums, nums[1:]) if b != a + 1]
    print('识别到 %d 集，集号 %d–%d' % (len(nums), nums[0], nums[-1]))
    if gaps:
        print('⚠ 集号不连续：%s' % ', '.join('%d→%d' % g for g in gaps))
    if nums[0] != 1:
        print('⚠ 起始集号不是 1，确认是否漏了前面几集')
    dup = sorted({n for n in nums if nums.count(n) > 1})
    if dup:
        print('⚠ 集号重复：%s（后者会覆盖前者，须先确认）' % dup)

    # 总纲：第一集之前的内容
    head = paras[:eps[0][0]]
    if any(x.strip() for x in head):
        p = os.path.join(out_dir, '%s-00-总纲与人物小传.txt' % drama)
        with open(p, 'w', encoding='utf-8') as f:
            f.write('\n'.join(head).strip() + '\n')
        print('总纲 %d 段 → %s' % (len(head), os.path.basename(p)))

    width = 3 if nums[-1] > 99 else 2
    stat = []
    for k, (start, num, title) in enumerate(eps):
        end = eps[k + 1][0] if k + 1 < len(eps) else len(paras)
        block = paras[start:end]
        while block and not block[-1].strip():
            block.pop()
        text = '\n'.join(block)
        p = os.path.join(out_dir, ('%s-%0' + str(width) + 'd.txt') % (drama, num))
        with open(p, 'w', encoding='utf-8') as f:
            f.write(text + '\n')
        scenes = sum(1 for ln in block if SCENE_RE.match(ln.strip()))
        stat.append((num, len(text), scenes))

    print('已输出 %d 集，合计 %d 场' % (len(stat), sum(s for _, _, s in stat)))
    print('单集字数 %d–%d；场次 %d–%d'
          % (min(s[1] for s in stat), max(s[1] for s in stat),
             min(s[2] for s in stat), max(s[2] for s in stat)))
    print('输出目录: %s' % out_dir)
    print('\n下一步：python check_split.py "%s" "%s" "%s"' % (src, out_dir, drama))
    return 0


if __name__ == '__main__':
    sys.exit(main())
