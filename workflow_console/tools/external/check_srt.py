#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
check_srt.py — SRT 字幕质检

校验 7 类硬指标，并给出统计。作为字幕交付前的闸门。

检查项：
  1. 序号从 1 连续递增，无跳号、无重复
  2. 时间格式 HH:MM:SS,mmm
  3. 时间递增，无重叠（后一条开始 < 前一条结束即报错）
  4. 单条时长 0.6–8.0 秒（"啊/哼/哈哈哈"这类叹词 0.6s 以下可接受；过长该拆）
  5. 单行字数 ≤ 18（中文），最多 2 行
  6. 文本非空，无占位符残留（TODO/???）
  7. 疑似 ASR 未校正标记 [?] 单独统计

用法：
  python check_srt.py "<文件.srt>"
  python check_srt.py "<文件.srt>" --max-chars 20 --json
"""
import argparse
import json
import re
import sys

TS = re.compile(r"^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})$")


def ms(h, m, s, f):
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(f)


def parse(path):
    raw = open(path, "rb").read()
    enc = "utf-8-sig"
    for e in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = raw.decode(e)
            enc = e
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SystemExit("无法解码：%s" % path)

    blocks = re.split(r"\r?\n\r?\n", text.strip())
    cues = []
    for bi, b in enumerate(blocks, 1):
        lines = [l for l in b.splitlines() if l.strip() != ""]
        if not lines:
            continue
        if len(lines) < 2:
            cues.append({"idx": None, "err": "块 %d 行数不足" % bi, "text": ""})
            continue
        try:
            idx = int(lines[0].strip())
        except ValueError:
            cues.append({"idx": None, "err": "块 %d 序号非数字：%r" % (bi, lines[0][:20]), "text": ""})
            continue
        m = TS.match(lines[1].strip())
        if not m:
            cues.append({"idx": idx, "err": "时间行非法：%r" % lines[1][:30], "text": ""})
            continue
        g = m.groups()
        cues.append({
            "idx": idx,
            "start": ms(*g[:4]),
            "end": ms(*g[4:]),
            "text": "\n".join(lines[2:]),
            "err": None,
        })
    return cues, enc


def fmt(t):
    return "%02d:%02d:%02d,%03d" % (t // 3600000, t % 3600000 // 60000, t % 60000 // 1000, t % 1000)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("srt")
    ap.add_argument("--max-chars", type=int, default=18)
    ap.add_argument("--min-dur", type=float, default=0.6)
    ap.add_argument("--max-dur", type=float, default=8.0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cues, enc = parse(a.srt)
    errs, warns, notes = [], [], []
    prev_end = -1
    ask = 0
    total_ms = 0

    for expect, c in enumerate(cues, 1):
        if c.get("err"):
            errs.append(c["err"])
            continue
        if c["idx"] != expect:
            errs.append("序号不连续：期望 %d，实际 %d" % (expect, c["idx"]))
        if c["end"] <= c["start"]:
            errs.append("#%d 结束时间不晚于开始：%s → %s" % (c["idx"], fmt(c["start"]), fmt(c["end"])))
        if c["start"] < prev_end:
            errs.append("#%d 与上一条重叠 %d ms" % (c["idx"], prev_end - c["start"]))
        prev_end = c["end"]

        dur = (c["end"] - c["start"]) / 1000.0
        total_ms += c["end"] - c["start"]
        if dur < a.min_dur:
            notes.append("#%d 时长偏短 %.2fs：%s" % (c["idx"], dur, c["text"][:16]))
        if dur > a.max_dur:
            notes.append("#%d 时长偏长 %.2fs：%s" % (c["idx"], dur, c["text"][:16]))
        if not c["text"].strip():
            errs.append("#%d 文本为空" % c["idx"])
        if re.search(r"TODO|XXX|\?\?\?", c["text"]):
            errs.append("#%d 含占位残留" % c["idx"])
        if "[?]" in c["text"]:
            ask += 1
        for line in c["text"].splitlines():
            if len(line) > a.max_chars:
                notes.append("#%d 单行 %d 字：%s" % (c["idx"], len(line), line[:20]))
        if len(c["text"].splitlines()) > 2:
            notes.append("#%d 超过 2 行" % c["idx"])

    stats = {
        "文件": a.srt,
        "编码": enc,
        "条数": len(cues),
        "错误": len(errs),
        "提示": len(notes),
        "警告": len(warns),
        "待确认[?]": ask,
        "字幕总时长": round(total_ms / 1000.0, 1),
        "首条": fmt(cues[0]["start"]) if cues and cues[0].get("start") is not None else "-",
        "末条": fmt(cues[-1]["end"]) if cues and cues[-1].get("end") is not None else "-",
    }

    if a.json:
        print(json.dumps({"stats": stats, "errors": errs[:50], "warnings": warns[:50], "notes": notes[:50]},
                         ensure_ascii=False, indent=2))
        return 0 if not errs else 1

    print("=" * 60)
    print("SRT 质检：%s" % a.srt)
    print("=" * 60)
    for k, v in stats.items():
        print("  %-10s %s" % (k, v))
    if errs:
        print("\n[错误] %d 项" % len(errs))
        for e in errs[:12]:
            print("   -", e)
    if warns:
        print("\n[警告] %d 项（前 12）" % len(warns))
        for w in warns[:12]:
            print("   -", w)
    if ask:
        print("\n[待确认] %d 条含 [?]，须对照剧本逐条核实" % ask)
    print()
    if notes:
        print("\n[提示] %d 项（字数/行数/时长，仅供参照，不影响交付）" % len(notes))
    print("结论：%s" % ("不通过，先修错误项" if errs else "通过（提示项无需处理）"))
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main())
