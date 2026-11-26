#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""build_previs_all.py — 白膜预演总入口 v2（读 JSON → 出全套四类产物）

与 v1 的关系
------------
v1 三个脚本（build_previs.py / build_previs_seg.py / build_previs_sheet.py）把 E01 的
厅堂几何与 30 个镜头写死在代码里，工序卡的 `python build_previs_sheet.py` 等命令仍然有效，
本文件**不动它们**，新增一条可跑多集多场景的通道。

用法
----
    python build_previs_all.py            # 全部集
    python build_previs_all.py 1 2 3      # 指定集

产物（工序卡 2.1 规定的 6 类，落在本目录）
------------------------------------------
    E{集}-S{n}.png / .json     场景图与场景数据（每场景一份）
    E{集}_分镜{n}.png / .json  段图与段数据（每段一份）
    E{集}_索引.png             全集节奏索引
    E{集}_段表.md              段号/场景/机位/镜数/时长/人数/@/承上/启下
"""
import os
import re
import sys
import json
import math
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# 自愈：pipeline 会在运行时把 engine_3d/engine_real 复制成 previs_engine.py；
# 但手动直接运行本脚本时该文件可能不存在，这里按需生成，让 `python build_previs_all.py` 也能跑。
if not os.path.exists(os.path.join(HERE, "previs_engine.py")):
    _engine = os.path.join(HERE, "engine_3d.py")
    if os.path.exists(_engine):
        shutil.copy2(_engine, os.path.join(HERE, "previs_engine.py"))

import previs_engine as E
from PIL import Image, ImageDraw

DATA = os.path.join(HERE, "data")
# 自愈：手动运行时 data 目录可能不存在
os.makedirs(DATA, exist_ok=True)
SS = E.SS


TARGET_AR = 16 / 9


def pad_169(img):
    """把画布补成严格 16:9：内容整体居中，多出来的边补底色并勾一条细线标出内容边界。

    为什么必须做这一步：段图高度随镜数、行数变化，比例天然在 0.86–2.28 之间摆动；
    索引随段数摆动。寒霜硬约束宽高比 0.4–2.5，虽都合规，但任何一次版式微调都会越界。
    统一补成 16:9 后比例恒为 1.778，与画幅无关的隐性约束（最小高度、DPI、裁切策略）
    也不会再踩。
    """
    w, h = img.size
    ar = w / h
    if abs(ar - TARGET_AR) < 0.002:
        return img
    if ar > TARGET_AR:                       # 太扁 → 上下补
        nh = int(round(w / TARGET_AR))
        out = Image.new("RGB", (w, nh), E.BG)
        oy = (nh - h) // 2
        out.paste(img, (0, oy))
        box = (0, oy, w - 1, oy + h - 1)
    else:                                    # 太竖 → 左右补
        nw = int(round(h * TARGET_AR))
        out = Image.new("RGB", (nw, h), E.BG)
        ox = (nw - w) // 2
        out.paste(img, (ox, 0))
        box = (ox, 0, ox + w - 1, h - 1)
    ImageDraw.Draw(out).rectangle(box, outline=(44, 48, 58), width=max(1, int(SS)))
    return out


def save_png(img, out, lo=0.55, hi=2.20, max_side=6000, min_side=300):
    """出图：同时满足三道硬约束——16:9、像素 300–6000px、体积 0.4–2.5MB。

    顺序不可换：
      1) 补成 16:9（几何约束，与分辨率无关，先定画幅）；
      2) 长边压到 6000（尺寸先吃满，体积超了再按面积比缩）；
      3) 体积不足 → 逐级降 PNG 压缩级别（9→6→3→1→0），不靠放大像素硬凑。
    """
    img = pad_169(img)
    scale = max_side / max(img.width, img.height)   # 尺寸先吃满，体积超了再缩
    mb = 0.0
    for _ in range(4):
        w = max(min_side, int(img.width * scale))
        h = max(min_side, int(img.height * scale))
        if max(w, h) > max_side:                       # 兜底：任何情况不越 6000
            r = max_side / max(w, h)
            w, h = int(w * r), int(h * r)
        im2 = img if (w, h) == img.size else img.resize((w, h), Image.LANCZOS)
        for comp in (9, 6, 3, 1, 0):
            im2.save(out, "PNG", optimize=True, compress_level=comp)
            mb = os.path.getsize(out) / 1048576
            if mb >= lo:
                break
        if mb <= hi:
            return mb
        scale *= math.sqrt(1.9 / mb)
    return mb


def load(ep):
    p = os.path.join(DATA, "E%02d.json" % ep)
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def shots_of(d, seg):
    return [s for s in d["shots"] if s["seg"] == seg]


def seg_obj(d, seg):
    for s in d["segs"]:
        if s["seg"] == seg:
            return s
    raise KeyError(seg)


def state_of(d, beat):
    return d["beats"][str(beat)]


def scene_of(d, seg):
    return d["scenes"][seg_obj(d, seg)["scene"]]


def dur_of(d, seg):
    return round(sum(s.get("dur", 2.5) for s in shots_of(d, seg)), 1)


def casts_of(d, seg):
    """本段要挂的资产数：仿真人看 seg.mount，3D 看 shots[].casts。"""
    obj = seg_obj(d, seg)
    if obj.get("mount"):
        return len(obj["mount"])
    return max([len(s.get("casts", [])) for s in shots_of(d, seg)] + [0])


def present_of(d, seg):
    """本段场景内总人数（含未入画）。未写则回退为画面人数。"""
    obj = seg_obj(d, seg)
    return obj.get("present") or E.plays(state_of(d, obj["beat"]), scene_of(d, seg))


def onstage_of(d, seg):
    """本段单镜画面内可辨识人数上限。未写则按各镜 subjects 取最大。"""
    obj = seg_obj(d, seg)
    if obj.get("onstage"):
        return obj["onstage"]
    return max([len(s.get("subjects", [])) for s in shots_of(d, seg)] + [0])


def poses(d, beat):
    st = state_of(d, beat)
    return "、".join("%s %s" % (k, E.POSE_CN.get(v[2], v[2]))
                    for k, v in st.items() if not k.startswith("_"))


def carry(d, seg):
    """承上：上一段起点 BEAT → 本段起点 BEAT 的变化（跨场景则声明换景）。"""
    segs = [s["seg"] for s in d["segs"]]
    i = segs.index(seg)
    if i == 0:
        return "本集开场，空间与人位在本图建立，后续各段沿用"
    prev = d["segs"][i - 1]
    cur = seg_obj(d, seg)
    if prev["scene"] != cur["scene"]:
        return "换景：%s → %s，人物位置全部重设，不承接上一场景坐标" % (
            d["scenes"][prev["scene"]]["name"], d["scenes"][cur["scene"]]["name"])
    b0, b1 = state_of(d, prev["beat"]), state_of(d, cur["beat"])
    items = []
    for name in [k for k in b1 if not k.startswith("_")]:
        if name not in b0:
            items.append("%s 入场" % name)
            continue
        p0, p1 = b0[name], b1[name]
        mv = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if p0[2] != p1[2] and mv > 0.6:
            items.append("%s %s→%s（%s）" % (name, E.POSE_CN.get(p0[2], p0[2]),
                                            E.POSE_CN.get(p1[2], p1[2]), human_move(p0, p1)))
        elif p0[2] != p1[2]:
            items.append("%s %s→%s（原地）" % (name, E.POSE_CN.get(p0[2], p0[2]),
                                              E.POSE_CN.get(p1[2], p1[2])))
        elif mv > 0.6:
            items.append("%s %s（%s）" % (name, E.POSE_CN.get(p1[2], p1[2]), human_move(p0, p1)))
    if not b0.get("_extra") and b1.get("_extra"):
        items.append("%s 入场" % b1["_extra"].get("name", "群演"))
    return "；".join(items) if items else "人物位置与姿态未变，直接接上段落幅"


def human_move(p0, p1):
    dx, dz = p1[0] - p0[0], p1[1] - p0[1]
    dist = math.hypot(dx, dz)
    if dist < 0.3:
        return "原地"
    ns = "北" if dz > 0 else "南"
    ew = "东" if dx > 0 else "西"
    if abs(dx) < 0.5:
        where = ns
    elif abs(dz) < 0.5:
        where = ew
    else:
        where = ns + ew
    return "向%s %.1f m" % (where, dist)


def exits(d, seg):
    """启下：本段结束即下一段起点，故取下一段 BEAT 的姿态；末段写收束。"""
    segs = [s["seg"] for s in d["segs"]]
    i = segs.index(seg)
    if i + 1 >= len(segs):
        return poses(d, seg_obj(d, seg)["beat"]) + "（本集收束）"
    nxt = d["segs"][i + 1]
    if nxt["scene"] != seg_obj(d, seg)["scene"]:
        return "换景至 %s" % d["scenes"][nxt["scene"]]["name"]
    return poses(d, nxt["beat"])


# ---------------- 段图 ----------------
def render_seg(d, seg):
    shots = shots_of(d, seg)
    st = scene_of(d, seg)
    obj = seg_obj(d, seg)
    n = len(shots)
    casts = casts_of(d, seg)
    present = present_of(d, seg)
    onstage = onstage_of(d, seg)

    pad, header_h, footer_h = 26, 118, 64
    # 版面改为「以 16:9 为唯一目标」：先定格高（平面 330 + 标题栏 34 + 备注 40），
    # 再按 16:9 反推格宽。此前是定格宽 396，比例随镜数在 0.86–3.0 之间摆动，
    # 只能靠事后补白，左右会各空出一大条；反推之后内容自己填满画幅，不需要补白。
    SUB_MAX = 330
    cell_h = SUB_MAX + 34 + 40
    sw, sh = st["bounds"]["w"], st["bounds"]["h"]

    # 列数不能拍脑袋：定死 3 列时 7 镜会排成 3+3+1，末行空两格、右下角白白空掉 40%。
    # 规则：末行空格 ≤1 的候选里，取「平面占格宽的比率」最高者（格子不空、字不小）。
    # 纯按空格少会选中单列——单列永远 0 空格，却会得到 3800px 宽的格子，整幅缩到
    # 6000 长边后文字反而变小，所以必须用利用率收口。
    best = None
    for pr in range(1, min(n, 5) + 1):
        rws = (n + pr - 1) // pr
        Hc = header_h + rws * cell_h + footer_h
        Wc = int(round(Hc * TARGET_AR))
        cwc = (Wc - pad * 2) // pr
        sw_c = min(cwc - 26, 520)
        if sw_c < 280:                     # 太窄，平面糊，直接排除
            continue
        if rws * pr - n > 1:               # 末行最多空一格
            continue
        plane = min(sw_c, SUB_MAX * sw / sh)      # 平面受高度限制后的真实宽度
        eff = plane / cwc
        score = (-round(eff, 3), pr)
        if best is None or score < best[0]:
            best = (score, pr, rws)
    if best is None:                       # 兜底：任何 n 都能至少单列
        best = ((0, 1), 1, n)
    _, per_row, rows = best
    H = header_h + rows * cell_h + footer_h
    W = int(round(H * TARGET_AR))
    cell_w = (W - pad * 2) // per_row
    W = pad * 2 + per_row * cell_w
    sub_w = min(cell_w - 26, 520)
    sub_h = SUB_MAX
    img = Image.new("RGB", (W * SS, H * SS), E.BG)
    d_ = ImageDraw.Draw(img)
    P = lambda v: v * SS

    segs = [s["seg"] for s in d["segs"]]
    d_.text((P(pad), P(14)), "E%02d · 段%d/%d　%s" % (d["ep"], seg, len(segs), obj["title"]),
            font=E.font(int(21 * SS), True), fill=E.TX)
    fxs = sorted({f[0] for s in shots for f in s.get("fx", [])})
    d_.text((P(pad), P(50)),
            "%s ・%d 镜 ｜ 机位 %s ｜ 场%d / 框%d / @%d ｜ 特效 %s ｜ %.1fs"
            % (st["name"], n, "→".join(s["cam"] for s in shots), present, onstage, casts,
               "、".join(E.FX_CN[k] for k in fxs) if fxs else "无", dur_of(d, seg)),
            font=E.font(int(12 * SS)), fill=E.MUT)
    txt = "承上：" + carry(d, seg)
    limit = P(W - pad * 2 - 6)
    while d_.textlength(txt, font=E.font(int(11 * SS))) > limit and len(txt) > 12:
        txt = txt[:-2]
    d_.text((P(pad), P(78)), txt, font=E.font(int(11 * SS)), fill=(150, 200, 255))
    d_.line([P(pad), P(header_h - 10), P(W - pad), P(header_h - 10)],
            fill=E.CELLBD, width=max(1, int(SS)))

    for k, s in enumerate(shots):
        r, c = divmod(k, per_row)
        x0 = P(pad + c * cell_w)
        y0 = P(header_h + r * cell_h)
        d_.rectangle([x0, y0, x0 + P(cell_w - 14), y0 + P(cell_h - 14)],
                     fill=E.CELL, outline=E.CELLBD, width=max(1, int(SS)))
        d_.text((x0 + P(10), y0 + P(5)), "镜 %02d" % s["no"],
                font=E.font(int(15 * SS), True), fill=E.TX)
        d_.text((x0 + P(68), y0 + P(9)), "段%d｜%s" % (seg, s.get("size") or s.get("sizeRef", "")),
                font=E.font(int(10 * SS)), fill=E.MUT)
        mv = s.get("move", "fixed")
        lab = E.MOTION_CN.get(mv, mv)
        if mv in ("push", "pull", "track", "follow", "crane"):
            lab += " %.1fm" % s.get("amount", 0)
        elif mv == "pan":
            lab += " %d°" % s.get("amount", 0)
        col = E.MOVE if mv != "fixed" else E.DIM
        # 运动量与机位号改为贴格右对齐：格宽现在由 16:9 反推，不再固定 396
        d_.text((x0 + P(cell_w - 46), y0 + P(8)), lab, font=E.font(int(12 * SS), True),
                fill=col, anchor="ra")
        cam = next((c for c in st["cams"] if c["id"] == s["cam"]), {})
        d_.text((x0 + P(cell_w - 16), y0 + P(4)), s["cam"], font=E.font(int(16 * SS), True),
                fill=(E.CROSS if cam.get("cross") else E.OK), anchor="ra")

        # 平面画在独立子图上再贴回：取景框、标签、运动箭头一旦超出格子边界
        # （远机位的 9:16 框会超出房间墙），会被子图边界直接裁掉，不会压到邻格文字
        bw, bh = int(P(sub_w)), int(P(sub_h))
        sub = Image.new("RGB", (bw, bh), E.CELL)
        E.draw_plan(ImageDraw.Draw(sub), (0, 0, bw, bh),
                    st, state_of(d, s["beat"]), s.get("subjects", []), s.get("fx", []), s,
                    SS, d["colors"], show_note=True, note=s.get("note", ""),
                    casts=len(s.get("casts", [])))
        img.paste(sub, (int(x0 + P((cell_w - 14 - sub_w) // 2)), int(y0 + P(34))))

    y = header_h + rows * cell_h + 12
    d_.text((P(pad), P(y)), "启下：" + exits(d, seg), font=E.font(int(11 * SS)), fill=(255, 200, 130))
    d_.text((P(pad), P(y + 24)),
            "跨图一致：场景 %s ｜ 同一坐标系与比例（1 米 = %.1f px）｜ 同一角色配色与姿态图标 ｜ 关系轴 %s↔%s ｜ 越轴机位橙色。"
            "「启下」即下一段「承上」的起点。" % (st["name"], E.plan_scale(st, sub_w, sub_h),
                                                st.get("axis", {}).get("from", "-"),
                                                st.get("axis", {}).get("to", "-")),
            font=E.font(int(10 * SS)), fill=(146, 152, 168))

    # 命名：E{集两位}_{段两位}.png —— 不带「段」「分镜」等中文，纯编号。
    # 「分镜」是寒霜自己的单位名，图名再叠一层会与库内分镜号混淆；两位补零保证段号 ≥10 时排序不乱。
    out = os.path.join(HERE, "E%02d_%02d.png" % (d["ep"], seg))
    save_png(img, out)
    return out, W, H


# ---------------- 场景图 ----------------
def render_scene(d, skey):
    st = d["scenes"][skey]
    pw, ph = 660, 470
    W, H = 1160, 620
    img = Image.new("RGB", (W * SS, H * SS), E.BG)
    d_ = ImageDraw.Draw(img)
    P = lambda v: v * SS

    d_.text((P(26), P(16)), "E%02d-%s　%s" % (d["ep"], skey, st["name"]),
            font=E.font(int(22 * SS), True), fill=E.TX)
    d_.text((P(26), P(52)), "%s ｜ %.0f×%.0f m ｜ 1 米 = %.1f px ｜ 机位 %d 个 ｜ 北为上"
            % (st["timeState"], st["bounds"]["w"], st["bounds"]["h"],
               E.plan_scale(st, pw, ph), len(st["cams"])),
            font=E.font(int(12 * SS)), fill=E.MUT)

    # 用首段 BEAT 的全员站位画场景基线
    first_seg = next((s for s in d["segs"] if s["scene"] == skey), None)
    state = state_of(d, first_seg["beat"]) if first_seg else {}
    names = [k for k in state if not k.startswith("_")]
    E.draw_plan(d_, (P(26), P(86), P(pw), P(ph)), st, state, names, [],
                {"cam": "", "move": "fixed", "amount": 0},
                SS, d["colors"], show_note=False)

    # 全部机位锥：指向在场人物质心，只示意朝向；精确取景看段图
    sc = E.plan_scale(st, P(pw), P(ph)) / SS
    pts = [(v[0], v[1]) for k, v in state.items() if not k.startswith("_")]
    tc = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)) if pts else (0, 0)

    def pxs(mx, mz):
        return (P(26) + P(pw / 2 + mx * sc), P(86) + P(ph / 2 - mz * sc))

    for c in st["cams"]:
        col = E.CROSS if c.get("cross") else E.OK
        cx, cy = pxs(c["pos"][0], c["pos"][1])
        ang = E.bearing(c["pos"], tc)
        R, HALF = P(112), 17
        poly = [(cx, cy)]
        for k in range(9):
            aa = math.radians(ang - HALF + 2 * HALF * k / 8)
            poly.append((cx + R * math.cos(aa), cy - R * math.sin(aa)))
        d_.polygon(poly, outline=col, width=max(1, int(0.8 * SS)))
        d_.ellipse([cx - P(8), cy - P(8), cx + P(8), cy + P(8)],
                   fill=(13, 14, 18), outline=col, width=max(1, int(2 * SS)))
        d_.text((cx - P(5), cy - P(8)), c["id"], font=E.font(int(12 * SS), True), fill=col)

    # 右侧机位表
    x = 26 + pw + 28
    d_.text((P(x), P(86)), "机位表", font=E.font(int(14 * SS), True), fill=E.TX)
    y = 112
    for c in st["cams"]:
        cross = c.get("cross")
        d_.text((P(x), P(y)), c["id"], font=E.font(int(14 * SS), True),
                fill=(E.CROSS if cross else E.OK))
        d_.text((P(x + 26), P(y + 2)),
                "(%+.1f, %+.1f)  %s  %s" % (c["pos"][0], c["pos"][1],
                                            "%dmm" % c["lens"] if c.get("lens") else "—",
                                            "【越轴】" if cross else ""),
                font=E.font(int(11 * SS)), fill=E.MUT)
        if c.get("purpose"):
            d_.text((P(x + 26), P(y + 18)), c["purpose"], font=E.font(int(10 * SS)), fill=E.DIM)
        y += 40

    y += 8
    d_.text((P(x), P(y)), "固定物", font=E.font(int(14 * SS), True), fill=E.TX)
    y += 24
    for f in st.get("fixtures", []):
        nm = f.get("label") or f.get("kind")
        d_.text((P(x), P(y)), "・" + nm, font=E.font(int(10 * SS)), fill=E.MUT)
        y += 18
    for lv in st.get("levels", []):
        d_.text((P(x), P(y)), "・" + (lv.get("label") or "高台"), font=E.font(int(10 * SS)), fill=E.MUT)
        y += 18

    y += 12
    d_.text((P(26), P(566)),
            "本图只建一次：场景几何、固定物、门窗、群演阵型、机位表、关系轴。改它＝整块重建，"
            "同集其他场景不受影响（契约 §六）。", font=E.font(int(10 * SS)), fill=(146, 152, 168))

    out = os.path.join(HERE, "E%02d-%s.png" % (d["ep"], skey))
    save_png(img, out)
    return out, W, H


# ---------------- 索引 ----------------
def render_index(d):
    segs = d["segs"]
    th_w, th_h = 236, 150
    pad, head = 26, 96
    # 宽高比硬约束 0.4–2.5：单列 14 段会到 0.37，故分两列（先填满左列再填右列）
    cols = 2
    col_w = th_w + 600 + 24
    rows = (len(segs) + cols - 1) // cols
    W = pad * 2 + cols * col_w
    H = head + rows * (th_h + 12) + 30
    img = Image.new("RGB", (W * SS, H * SS), E.BG)
    d_ = ImageDraw.Draw(img)
    P = lambda v: v * SS

    total_shots = len(d["shots"])
    total_dur = round(sum(s.get("dur", 2.5) for s in d["shots"]), 1)
    d_.text((P(pad), P(16)), "E%02d %s 全集索引 · %d 段 %d 镜 %.1fs"
            % (d["ep"], d["title"], len(segs), total_shots, total_dur),
            font=E.font(int(20 * SS), True), fill=E.TX)
    d_.text((P(pad), P(48)), "一格一段，自上而下再换列。缩略图只标空间、人位与机位，细节看段图。",
            font=E.font(int(11 * SS)), fill=E.MUT)

    for i, obj in enumerate(segs):
        c, r = divmod(i, rows)
        seg = obj["seg"]
        st = d["scenes"][obj["scene"]]
        shots = shots_of(d, seg)
        y = head + r * (th_h + 12)
        ox, oy = pad + c * col_w, y
        d_.rectangle([P(ox), P(oy), P(ox + th_w), P(oy + th_h)],
                     fill=E.SUB, outline=E.CELLBD, width=max(1, int(SS)))
        sw, sh = st["bounds"]["w"], st["bounds"]["h"]
        sx = min((th_w - 14) / sw, (th_h - 14) / sh)   # 双轴取小，防纵向溢出
        cxp, cyp = ox + th_w / 2, oy + th_h / 2

        def tp(mx, mz):
            return (P(cxp + mx * sx), P(cyp - mz * sx))

        r0, r1 = tp(-sw / 2, sh / 2), tp(sw / 2, -sh / 2)
        d_.rectangle([r0[0], r0[1], r1[0], r1[1]], outline=(56, 60, 70), width=max(1, int(SS)))
        for lv in st.get("levels", []):
            a, b = tp(lv["rect"][0], lv["rect"][3]), tp(lv["rect"][2], lv["rect"][1])
            d_.rectangle([a[0], a[1], b[0], b[1]], fill=(32, 34, 42),
                         outline=(72, 76, 88), width=max(1, int(SS)))

        state = state_of(d, obj["beat"])
        for g in st.get("crowd", []):
            for row in g.get("rows", []):
                n = row.get("n", 6)
                for k in range(n):
                    z = row["z0"] + (row["z1"] - row["z0"]) * k / max(1, n - 1)
                    p = tp(row["x"], z)
                    d_.ellipse([p[0] - P(1.3), p[1] - P(1.3), p[0] + P(1.3), p[1] + P(1.3)],
                               fill=(82, 86, 98))
        for name, v in state.items():
            if name.startswith("_"):
                continue
            p = tp(v[0], v[1])
            col = tuple(d["colors"].get(name, (200, 200, 210)))
            if v[2] == "fallen":
                d_.ellipse([p[0] - P(3.4), p[1] - P(1.6), p[0] + P(3.4), p[1] + P(1.6)], fill=col)
            else:
                d_.ellipse([p[0] - P(2.6), p[1] - P(2.6), p[0] + P(2.6), p[1] + P(2.6)], fill=col)
        used = {s["cam"] for s in shots}
        for c in st["cams"]:
            if c["id"] not in used:
                continue
            p = tp(c["pos"][0], c["pos"][1])
            col = E.CROSS if c.get("cross") else E.OK
            d_.ellipse([p[0] - P(4.2), p[1] - P(4.2), p[0] + P(4.2), p[1] + P(4.2)],
                       fill=(12, 13, 17), outline=col, width=max(1, int(1.6 * SS)))
            d_.text((p[0] - P(2.6), p[1] - P(3.4)), c["id"], font=E.font(int(7 * SS), True), fill=col)

        tx = ox + th_w + 20
        present = present_of(d, seg)
        onstage = onstage_of(d, seg)
        casts = casts_of(d, seg)
        fxs = sorted({f[0] for s in shots for f in s.get("fx", [])})
        d_.text((P(tx), P(oy + 2)), "段%d　%s" % (seg, obj["title"]),
                font=E.font(int(15 * SS), True), fill=E.TX)
        d_.text((P(tx), P(oy + 28)),
                "%s ｜ %d 镜 ｜ 机位 %s ｜ 场%d/框%d/@%d ｜ %s ｜ %.1fs"
                % (obj["scene"], len(shots), "→".join(s["cam"] for s in shots), present, onstage, casts,
                   "、".join(E.FX_CN[k] for k in fxs) if fxs else "无", dur_of(d, seg)),
                font=E.font(int(11 * SS)), fill=E.MUT)
        d_.text((P(tx), P(oy + 52)), "镜号 " + "、".join("%02d" % s["no"] for s in shots),
                font=E.font(int(11 * SS)), fill=E.DIM)
        ct = carry(d, seg)
        parts = ct.split("；")
        if len(parts) > 2:
            ct = "；".join(parts[:2]) + " 等 %d 处变化" % len(parts)
        txt = "承上：" + ct
        while d_.textlength(txt, font=E.font(int(10 * SS))) > P(560) and len(txt) > 12:
            txt = txt[:-2]
        d_.text((P(tx), P(oy + 76)), txt, font=E.font(int(10 * SS)), fill=(150, 200, 255))
        d_.text((P(tx), P(oy + 100)), "启下：" + exits(d, seg),
                font=E.font(int(10 * SS)), fill=(255, 200, 130))

    out = os.path.join(HERE, "E%02d_索引.png" % d["ep"])
    save_png(img, out)
    return out, W, H


# ---------------- 段表 / JSON ----------------
def write_table(d):
    lines = []
    total_shots = len(d["shots"])
    total_dur = round(sum(s.get("dur", 2.5) for s in d["shots"]), 1)
    lines.append("# E%02d %s · 段表" % (d["ep"], d["title"]))
    lines.append("")
    lines.append("> 由 `build_previs_all.py` 从 `data/E%02d.json` 生成，不手改；改数据后重跑。" % d["ep"])
    lines.append("> 共 %d 段 / %d 镜 / %.1fs。" % (len(d["segs"]), total_shots, total_dur))
    lines.append("")
    lines.append("| 段 | 场景 | 标题 | 景别序列 | 机位序列 | 镜数 | 时长 | 场/框/@ | 承上 | 启下 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for obj in d["segs"]:
        seg = obj["seg"]
        shots = shots_of(d, seg)
        sizes = "/".join((s.get("size") or s.get("sizeRef", "")) for s in shots)
        lines.append("| %d | %s | %s | %s | %s | %d | %.1fs | %d/%d/%d | %s | %s |"
                     % (seg, obj["scene"], obj["title"], sizes,
                        "→".join(s["cam"] for s in shots), len(shots), dur_of(d, seg),
                        present_of(d, seg), onstage_of(d, seg), casts_of(d, seg),
                        carry(d, seg).replace("|", "／"), exits(d, seg).replace("|", "／")))
    lines.append("")
    lines.append("## 逐镜")
    lines.append("")
    lines.append("| 镜 | 段 | 场景 | 景别 | 机位 | 运动 | 量 | 时长 | 主体 | 特效 | @数 | 备注 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for s in d["shots"]:
        fx = "、".join("%s%s" % (E.FX_CN.get(f[0], f[0]), ("(%s)" % f[3]) if len(f) > 3 and f[3] else "")
                       for f in s.get("fx", [])) or "—"
        lines.append("| %02d | %d | %s | %s | %s | %s | %s | %.1fs | %s | %s | %d | %s |"
                     % (s["no"], s["seg"], seg_obj(d, s["seg"])["scene"],
                        s.get("size") or s.get("sizeRef", ""), s["cam"],
                        E.MOTION_CN.get(s.get("move", "fixed"), s.get("move")),
                        ("%.1fm" % s["amount"]) if s.get("move") in ("push", "pull", "track", "follow", "crane")
                        else ("%d°" % s["amount"] if s.get("move") == "pan" else "—"),
                        s.get("dur", 2.5), "、".join(s.get("subjects", [])), fx,
                        len(s.get("mount", s.get("casts", []))), s.get("note", "").replace("|", "／")))
    p = os.path.join(HERE, "E%02d_段表.md" % d["ep"])
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return p


def export_json(d):
    made = []
    for skey, st in d["scenes"].items():
        obj = {"schema": "previs.scene/1", "ep": d["ep"], "scene": skey,
               "name": st["name"], "timeState": st["timeState"], "scale": st.get("scale", 15),
               "bounds": st["bounds"], "levels": st.get("levels", []),
               "fixtures": st.get("fixtures", []), "openings": st.get("openings", []),
               "crowd": st.get("crowd", []), "cams": st["cams"],
               "axis": st.get("axis", {}), "crossQuota": st.get("crossQuota", {})}
        p = os.path.join(HERE, "E%02d-%s.json" % (d["ep"], skey))
        with open(p, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        made.append(p)

    for obj in d["segs"]:
        seg = obj["seg"]
        shots = shots_of(d, seg)
        beats = sorted({s["beat"] for s in shots})
        st = d["scenes"][obj["scene"]]
        segs = [s["seg"] for s in d["segs"]]
        i = segs.index(seg)
        prev_beat = seg_obj(d, segs[i - 1])["beat"] if i > 0 else obj["beat"]
        next_beat = seg_obj(d, segs[i + 1])["beat"] if i + 1 < len(segs) else obj["beat"]
        doc = {
            "schema": "previs.seg/1", "ep": d["ep"], "seg": seg, "scene": obj["scene"],
            "title": obj["title"], "beats": beats,
            "present": present_of(d, seg),
            "onstage": onstage_of(d, seg),
            "mount": obj.get("mount", []),
            "gaps": obj.get("gaps", []),
            "prevState": state_of(d, prev_beat),
            "endState": state_of(d, next_beat),
            "shots": [{"no": s["no"], "size": s.get("size") or s.get("sizeRef", ""),
                       "cam": s["cam"], "move": s.get("move", "fixed"),
                       "amount": s.get("amount", 0), "dur": s.get("dur", 2.5),
                       "subjects": s.get("subjects", []),
                       "mount": s.get("mount", s.get("casts", [])),
                       "fx": s.get("fx", []), "note": s.get("note", "")} for s in shots],
        }
        p = os.path.join(HERE, "E%02d_%02d.json" % (d["ep"], seg))
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        made.append(p)
    return made


def build(ep):
    d = load(ep)
    made = []
    for skey in d["scenes"]:
        out, w, h = render_scene(d, skey)
        made.append((out, w, h))
        print("  场景 %-3s %s  (%dx%d)" % (skey, os.path.basename(out), w, h))
    for obj in d["segs"]:
        out, w, h = render_seg(d, obj["seg"])
        made.append((out, w, h))
        print("  段%-2d %s  (%dx%d)" % (obj["seg"], os.path.basename(out), w, h))
    out, w, h = render_index(d)
    print("  索引    %s  (%dx%d)" % (os.path.basename(out), w, h))
    p = write_table(d)
    print("  段表    %s" % os.path.basename(p))
    js = export_json(d)
    print("  JSON    %d 份" % len(js))
    return len(d["segs"]), len(d["shots"])


def sync_upload_dir():
    """把段图单独同步到 `_寒霜上传_分镜图/`：只有 PNG、平铺、`E{集}_{段}.png`。

    为什么要这一步：寒霜一次多选上传，混着 JSON / 段表 / 场景图会挑图挑到崩溃。
    这个目录永远只有段图，按文件名排序即按集分组（E01_01…08 → E02_01…09 → E03_…）。
    """
    dst = os.path.join(HERE, "_寒霜上传_分镜图")
    os.makedirs(dst, exist_ok=True)
    want = set()
    for f in sorted(os.listdir(HERE)):
        if re.fullmatch(r"E\d{2}_\d{2}\.png", f):
            want.add(f)
            shutil.copy2(os.path.join(HERE, f), os.path.join(dst, f))
    for f in os.listdir(dst):          # 清过期：旧命名、被删的段，一律不留
        if f.endswith(".png") and f not in want:
            os.remove(os.path.join(dst, f))
    eps = sorted({f.split("_")[0] for f in want})
    print("  上传目录 _寒霜上传_分镜图/（%d 张，%s）" % (len(want), "、".join(eps)))
    return dst


def main():
    eps = [int(x) for x in sys.argv[1:]] or [1, 2, 3]
    for ep in eps:
        print("E%02d:" % ep)
        try:
            ns, nk = build(ep)
            print("  → %d 段 / %d 镜 完成\n" % (ns, nk))
        except FileNotFoundError:
            print("  跳过：data/E%02d.json 不存在\n" % ep)
    sync_upload_dir()


if __name__ == "__main__":
    main()
