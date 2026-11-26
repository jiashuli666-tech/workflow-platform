#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""previs_engine.py — 白膜预演渲染引擎（仿真人 9:16 竖屏版）

与 3D 版的差异（照搬必错，四条）
--------------------------------
1. **视野锥半角 ±13°**（3D 是 ±22°）。同焦段竖屏水平视场角仅横屏 56%：
   tan θv = 0.5625·tan22° ≈ 0.2276 → θv ≈ 12.8°。照搬 22° 会把竖屏拍不到的横向
   空间画进锥里，下游必超框。
2. **九级景别词表**（3D 是七级），多 `极远景`/`远景`/`中全景(七分身)`。
3. **每格叠 9:16 取景框**：以主体为中心、按景别定框高，直接显示这一镜能框进几个人、
   谁会被切掉。这是竖屏预演相对横屏最大的可视化增益。
4. 机位焦段主力 35/50/85，28mm 少用。

数据源与产物结构同 3D 版：`data/E{集}.json` 为唯一真相，本文件不含剧集数据。
"""
import os
import math
import json
from PIL import Image, ImageDraw, ImageFont

SS = 2  # 2 倍超采样，缩回时消锯齿

# ---------------- 配色（沿用 v1，跨集不变） ----------------
BG = (15, 16, 19)
CELL = (23, 25, 32)
CELLBD = (44, 47, 58)
SUB = (18, 19, 24)
TX = (232, 234, 240)
MUT = (140, 146, 164)
DIM = (100, 106, 122)
OK = (46, 196, 182)
CROSS = (255, 159, 67)
MOVE = (245, 216, 110)
EXTRA = (108, 114, 130)

FX_COL = {"spell": (110, 205, 255), "sword": (240, 230, 190), "impact": (255, 138, 92),
          "blast": (255, 210, 74), "throw": (150, 210, 240)}
FX_CN = {"spell": "法术", "sword": "御剑", "impact": "打击", "blast": "爆炸", "throw": "投掷"}
POSE_CN = {"stand": "站", "kneel": "跪", "sit": "坐", "strike": "出手",
           "fallen": "倒地", "fly": "御剑", "leap": "跃下"}
MOTION_CN = {"fixed": "固定", "push": "推", "pull": "拉", "pan": "摇",
             "track": "移", "follow": "跟", "crane": "升降", "handheld": "手持"}

# ---------------- 竖屏参数 ----------------
CONE_HALF = 13          # 视野锥半角（度）。3D 是 22°，竖屏水平视场角仅横屏 56%
FRAME_WH = 9 / 16       # 取景框宽高比

# 九级景别 → 取景框高度占场景高度的比例（同时代表"这一镜框多大一块地"）
SIZE_RATIO = {
    "极远景": 1.60, "远景": 1.35, "全景": 1.05, "中全景(七分身)": 0.90,
    "中景": 0.72, "中近景": 0.58, "近景": 0.44, "特写": 0.28, "大特写": 0.16,
}
SIZE_CN = list(SIZE_RATIO)
SIZE_SHORT = {"极远景": "极大远", "远景": "远", "全景": "全", "中全景(七分身)": "中全",
              "中景": "中", "中近景": "中近", "近景": "近", "特写": "特", "大特写": "大特"}

_FONTS = {}


def font(size, bold=False):
    key = (size, bold)
    if key in _FONTS:
        return _FONTS[key]
    for n in (("msyhbd.ttc", "msyh.ttc") if bold else ("msyh.ttc", "msyhbd.ttc")):
        p = os.path.join(r"C:\Windows\Fonts", n)
        if os.path.exists(p):
            try:
                _FONTS[key] = ImageFont.truetype(p, size)
                return _FONTS[key]
            except Exception:
                pass
    _FONTS[key] = ImageFont.load_default()
    return _FONTS[key]


def bearing(a, b):
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def dash_rect(d, p0, p1, col, s, seg=7):
    """虚线矩形：用于 9:16 取景框。"""
    x0, y0 = p0
    x1, y1 = p1
    for (ax, ay, bx, by) in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)):
        L = math.hypot(bx - ax, by - ay)
        n = max(1, int(L / max(1, seg * s)))
        for k in range(n):
            t0, t1 = k / n, (k + 0.58) / n
            d.line([(ax + (bx - ax) * t0, ay + (by - ay) * t0),
                    (ax + (bx - ax) * t1, ay + (by - ay) * t1)],
                   fill=col, width=max(1, int(1.2 * s)))


def dash_poly(d, pts, col, s, seg=6):
    """沿任意多边形画虚线（取景框是斜的，必须支持旋转）。"""
    n = len(pts)
    for i in range(n):
        ax, ay = pts[i]
        bx, by = pts[(i + 1) % n]
        L = math.hypot(bx - ax, by - ay)
        m = max(1, int(L / max(1, seg * s)))
        for k in range(m):
            t0, t1 = k / m, (k + 0.55) / m
            d.line([(ax + (bx - ax) * t0, ay + (by - ay) * t0),
                    (ax + (bx - ax) * t1, ay + (by - ay) * t1)],
                   fill=col, width=max(1, int(1.2 * s)))


def draw_actor(d, cx, cy, pose, facing, col, s, on=True):
    """头 + 姿态符号 + 朝向线。on=False 表示在场但非本镜主体（灰化）。"""
    P = lambda v: v * s
    c = col if on else EXTRA
    r = P(4.2 if on else 3.0)
    fa = math.radians(facing)
    if pose == "fallen":
        d.ellipse([cx - P(6), cy - P(2.6), cx + P(6), cy + P(2.6)], fill=c)
    else:
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
    if pose in ("stand", "strike", "fly"):
        ex, ey = cx + P(8) * math.cos(fa), cy - P(8) * math.sin(fa)
        d.line([(cx, cy), (ex, ey)], fill=c, width=max(1, int((1.2 if on else 0.8) * s)))
        if pose == "strike":
            for off in (-0.5, 0.5):
                a2 = fa + off
                d.line([(cx, cy), (cx + P(13) * math.cos(a2), cy - P(13) * math.sin(a2))],
                       fill=c, width=max(1, int(1.6 * s)))
        if pose == "fly":
            bx, by = cx, cy + P(7)
            d.polygon([(bx - P(4), by - P(1.5)), (bx + P(4), by - P(1.5)), (bx, by + P(4))], fill=c)
    elif pose == "kneel":
        d.arc([cx - P(6.5), cy - P(3.5), cx + P(6.5), cy + P(8)], 200, 340,
              fill=c, width=max(1, int(1.5 * s)))
    elif pose == "leap":
        # 跃出/坠落：短竖线 + 下箭头，与"御剑"的三角区分
        d.line([(cx, cy + P(4)), (cx, cy + P(12))], fill=c, width=max(1, int(1.5 * s)))
        d.polygon([(cx - P(3.2), cy + P(11)), (cx + P(3.2), cy + P(11)), (cx, cy + P(17))], fill=c)
    elif pose == "sit":
        d.line([(cx - P(5), cy + P(5.5)), (cx + P(5), cy + P(5.5))],
               fill=c, width=max(1, int(2 * s)))


def draw_fx(d, kind, p0, p1, px, scale, s, label=""):
    """五型特效：spell 弧+光点 / sword 直线+速度线 / impact 八向刺 /
    blast 同心环+12 射线 / throw 法线偏移抛物线。p1：spell/blast 为半径(米)，其余为终点(米)。
    scale 传「每米屏幕像素（未乘 SS）」，本函数内部统一用 P() 上采样。"""
    P = lambda v: v * s
    col = FX_COL.get(kind, OK)
    x0, y0 = px(*p0)
    if kind == "impact":
        for k in range(8):
            a = math.radians(k * 45 + 20)
            d.line([(x0 + P(3) * math.cos(a), y0 + P(3) * math.sin(a)),
                    (x0 + P(11) * math.cos(a), y0 + P(11) * math.sin(a))],
                   fill=col, width=max(1, int(1.8 * s)))
    elif kind == "spell":
        R = P(p1 * scale)
        pts = [(x0 + R * math.cos(math.radians(-40 + k * 16)),
                y0 + R * math.sin(math.radians(-40 + k * 16))) for k in range(6)]
        d.line(pts, fill=col, width=max(1, int(1.8 * s)))
        for k in (0, 2, 4):
            d.ellipse([pts[k][0] - P(2), pts[k][1] - P(2),
                       pts[k][0] + P(2), pts[k][1] + P(2)], fill=col)
    elif kind == "blast":
        R = P(p1 * scale)
        for rr, w in ((R, 1.6), (R * 0.62, 1.2), (R * 0.3, 1)):
            d.ellipse([x0 - rr, y0 - rr, x0 + rr, y0 + rr],
                      outline=col, width=max(1, int(w * s)))
        for k in range(12):
            a = math.radians(k * 30)
            d.line([(x0 + R * 0.85 * math.cos(a), y0 + R * 0.85 * math.sin(a)),
                    (x0 + R * 1.18 * math.cos(a), y0 + R * 1.18 * math.sin(a))],
                   fill=col, width=max(1, int(1.2 * s)))
    else:
        x1, y1 = px(*p1)
        if kind == "throw":
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy) or 1
            nx, ny = -dy / L, dx / L          # 法线方向，弧才鼓得出来
            pts = []
            for k in range(9):
                t = k / 8
                off = P(22 + 0.1 * L) * math.sin(math.pi * t)
                pts.append((x0 + dx * t + nx * off, y0 + dy * t + ny * off))
            d.line(pts, fill=col, width=max(1, int(1.6 * s)))
            for k in range(1, 9, 2):
                d.ellipse([pts[k][0] - P(1.6), pts[k][1] - P(1.6),
                           pts[k][0] + P(1.6), pts[k][1] + P(1.6)], fill=col)
            d.ellipse([x1 - P(3.5), y1 - P(3.5), x1 + P(3.5), y1 + P(3.5)],
                      outline=col, width=max(1, int(s)))
        else:  # sword
            d.line([(x0, y0), (x1, y1)], fill=col, width=max(1, int(2.2 * s)))
            ang = math.atan2(y1 - y0, x1 - x0)
            d.polygon([(x1, y1),
                       (x1 - P(9) * math.cos(ang - 0.30), y1 - P(9) * math.sin(ang - 0.30)),
                       (x1 - P(9) * math.cos(ang + 0.30), y1 - P(9) * math.sin(ang + 0.30))], fill=col)
            for off in (-3, 0, 3):
                d.line([(x0 - P(6) * math.cos(ang) + P(off) * math.sin(ang),
                         y0 - P(6) * math.sin(ang) - P(off) * math.cos(ang)),
                        (x0 - P(14) * math.cos(ang) + P(off) * math.sin(ang),
                         y0 - P(14) * math.sin(ang) - P(off) * math.cos(ang))],
                       fill=col, width=max(1, int(s)))
    if label:
        for dx2, dy2 in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            d.text((x0 + P(8) + dx2 * s, y0 - P(5) + dy2 * s), label,
                   font=font(int(9 * s)), fill=(16, 17, 21))
        d.text((x0 + P(8), y0 - P(5)), label, font=font(int(9 * s)), fill=col)


# ---------------- 平面 ----------------
def plan_scale(scene, w, h):
    sw, sh = scene["bounds"]["w"], scene["bounds"]["h"]
    return min((w - 10) / max(sw, 1), (h - 10) / max(sh, 1))


def draw_plan(d, box, scene, state, subj, fx, shot, s, colors, show_note=True, note="", casts=0):
    """画一格平面：房间 → 高台 → 家具 → 门窗 → 群演 → 轴线 → 人 → 特效 → 机位 → 运动。"""
    ox, oy, w, h = box
    P = lambda v: v * s
    sw, sh = scene["bounds"]["w"], scene["bounds"]["h"]
    # 每米多少屏幕像素（未乘 SS）；盒子的 w/h 已乘 SS，故除回来
    scale = plan_scale(scene, w, h) / s
    # 人物与群演的图元尺寸以 14.8 px/m 为基准；场景图更大时同步放大，但封顶 1.8 倍
    # （6.4m 的小房间在 396px 格子里 scale 约 58，不封顶会把人放大 4 倍、字撑满半格）
    kf = min(1.8, max(1.0, scale / 14.8))
    px = lambda mx, mz: (ox + P(w / s / 2 + mx * scale), oy + P(h / s / 2 - mz * scale))

    d.rectangle([ox, oy, ox + w, oy + h], fill=SUB, outline=(34, 36, 44), width=max(1, int(s)))
    r0, r1 = px(-sw / 2, sh / 2), px(sw / 2, -sh / 2)
    d.rectangle([r0[0], r0[1], r1[0], r1[1]], outline=(58, 61, 70), width=max(1, int(s)))

    # 高台/台阶
    for lv in scene.get("levels", []):
        a, b = px(lv["rect"][0], lv["rect"][3]), px(lv["rect"][2], lv["rect"][1])
        d.rectangle([a[0], a[1], b[0], b[1]], fill=(34, 36, 44), outline=(78, 82, 96),
                    width=max(1, int(s)))
        if lv.get("label"):
            d.text((a[0] + P(3), a[1] + P(2)), lv["label"], font=font(int(8 * s)), fill=DIM)

    # 矩形固定物
    for f in scene.get("fixtures", []):
        if f.get("kind") != "rect":
            continue
        a, b = px(f["rect"][0], f["rect"][3]), px(f["rect"][2], f["rect"][1])
        fill = tuple(f["fill"]) if f.get("fill") else (25, 27, 34)
        d.rectangle([a[0], a[1], b[0], b[1]], fill=fill,
                    outline=tuple(f.get("line", (124, 130, 152))), width=max(1, int(s)))

    # 门窗（画在房间边线上，青色粗段）
    for op in scene.get("openings", []):
        mx, mz = op["at"]
        L = op.get("len", 2.0)
        side = op.get("side")
        if side in ("north", "south"):
            p0, p1 = px(mx - L / 2, mz), px(mx + L / 2, mz)
        else:
            p0, p1 = px(mx, mz - L / 2), px(mx, mz + L / 2)
        d.line([p0, p1], fill=(96, 156, 196), width=max(2, int(2.4 * s)))
        lab = op.get("label", "")
        f_lab = font(int(8 * s))
        lw = d.textlength(lab, font=f_lab)
        if side in ("north", "south"):
            lx, ly = (p0[0] + p1[0]) / 2 - lw / 2, p0[1] - P(11)
        elif side == "east":
            lx, ly = p0[0] - lw - P(4), (p0[1] + p1[1]) / 2 - P(5)   # 东侧往框内写
        else:
            lx, ly = p0[0] + P(4), (p0[1] + p1[1]) / 2 - P(5)
        d.text((lx, ly), lab, font=f_lab, fill=(96, 156, 196))

    # 群演阵型
    for g in scene.get("crowd", []):
        for row in g.get("rows", []):
            n = row.get("n", 6)
            for k in range(n):
                t = k / max(1, n - 1)
                z = row["z0"] + (row["z1"] - row["z0"]) * t
                p = px(row["x"], z)
                d.ellipse([p[0] - P(2.4 * kf), p[1] - P(2.4 * kf),
                           p[0] + P(2.4 * kf), p[1] + P(2.4 * kf)],
                          fill=(84, 88, 100))

    # 轴线（关系轴）
    ax = scene.get("axis") or {}
    if ax and ax.get("from") in state and ax.get("to") in state:
        p0 = px(*state[ax["from"]][:2])
        p1 = px(*state[ax["to"]][:2])
        for k in range(0, 8, 2):
            t0, t1 = k / 8, (k + 1) / 8
            d.line([(p0[0] + (p1[0] - p0[0]) * t0, p0[1] + (p1[1] - p0[1]) * t0),
                    (p0[0] + (p1[0] - p0[0]) * t1, p0[1] + (p1[1] - p0[1]) * t1)],
                   fill=(110, 56, 56), width=max(1, int(s)))

    # 点状固定物（立柱、石、桌椅腿等）
    for f in scene.get("fixtures", []):
        if f.get("kind") != "posts":
            continue
        rr = f.get("r", 0.35) * scale
        for (mx, mz) in f.get("at", []):
            p = px(mx, mz)
            d.ellipse([p[0] - rr, p[1] - rr, p[0] + rr, p[1] + rr],
                      outline=tuple(f.get("line", (110, 118, 138))), width=max(1, int(s)))

    # 额外群演（如两名刑堂弟子入场）
    ex = state.get("_extra")
    if ex:
        for (mx, mz) in ex.get("at", []):
            p = px(mx, mz)
            draw_actor(d, p[0], p[1], "stand", 0, tuple(ex.get("color", (150, 158, 176))),
                       s * kf, on=False)

    # 具名角色：全部在场者都画，非本镜主体灰化
    names = [k for k in state if not k.startswith("_")]
    for name in names:
        mx, mz, pose, face = state[name]
        p = px(mx, mz)
        draw_actor(d, p[0], p[1], pose, face, tuple(colors.get(name, (200, 200, 210))),
                   s * kf, on=(name in subj))

    # 主体标签：逐个检测与已放标签的包围盒是否相交，冲突就顺次错开（治同格叠字）
    fs = font(int(10 * s))
    placed = []
    for name in [n for n in subj if n in state and not n.startswith("_")]:
        mx, mz, pose, face = state[name]
        p = px(mx, mz)
        col = tuple(colors.get(name, (210, 210, 220)))
        tw = d.textlength(name, font=fs)
        up = p[1] >= oy + h * 0.35
        for k in range(7):
            ty = (p[1] - P(19) - P(14) * k) if up else (p[1] + P(20) + P(14) * k)
            rect = (p[0] - tw / 2, ty, p[0] + tw / 2, ty + P(13))
            if not any(rect[0] < o[2] and rect[2] > o[0] and rect[1] < o[3] and rect[3] > o[1]
                       for o in placed):
                break
        placed.append(rect)
        lx = p[0] - tw / 2
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            d.text((lx + dx * s, ty + dy * s), name, font=fs, fill=(16, 17, 21))
        d.text((lx, ty), name, font=fs, fill=col)

    # 特效
    for f in fx:
        kind, p0, p1 = f[0], f[1], f[2]
        lab = f[3] if len(f) > 3 else ""
        draw_fx(d, kind, p0, p1, px, scale, s, lab)

    # 9:16 取景框：从机位沿视线、按该焦段的真实水平半角，在主体距离处截出的矩形。
    # 不按世界坐标轴对齐——竖屏的框是斜的，这正是「框得住谁／框不住谁」的真相。
    size = shot.get("size")
    ns_all = [n for n in subj if n in state and not n.startswith("_")]
    cam_map = {c["id"]: c for c in scene.get("cams", [])}
    if size in SIZE_RATIO and ns_all and shot.get("cam") in cam_map:
        # 以「第一主体」为中心（竖屏是单主体镜头），不是全员质心
        ccx, ccz = state[ns_all[0]][0], state[ns_all[0]][1]
        cpos = cam_map[shot["cam"]]["pos"]
        dx, dz = ccx - cpos[0], ccz - cpos[1]
        dist = math.hypot(dx, dz) or 1
        ux, uz = dx / dist, dz / dist
        vx, vz = -uz, ux
        lens = cam_map[shot["cam"]].get("lens", 35) or 35
        half = math.degrees(math.atan(math.tan(math.radians(CONE_HALF)) * 35.0 / lens))
        fw = 2 * dist * math.tan(math.radians(half))
        fh = fw * 16 / 9
        corners = [
            (ccx - vx * fw / 2 + ux * fh / 2, ccz - vz * fw / 2 + uz * fh / 2),
            (ccx + vx * fw / 2 + ux * fh / 2, ccz + vz * fw / 2 + uz * fh / 2),
            (ccx + vx * fw / 2 - ux * fh / 2, ccz + vz * fw / 2 - uz * fh / 2),
            (ccx - vx * fw / 2 - ux * fh / 2, ccz - vz * fw / 2 - uz * fh / 2),
        ]
        ppts = [px(*c) for c in corners]
        dash_poly(d, ppts, (236, 232, 176), s)
        # 框内人数：直接回答「这一镜能框住几个」
        inb = 0
        for n in ns_all:
            nx_, nz_ = state[n][0] - ccx, state[n][1] - ccz
            if abs(nx_ * vx + nz_ * vz) <= fw / 2 and abs(nx_ * ux + nz_ * uz) <= fh / 2:
                inb += 1
        d.text((ppts[0][0] + P(2), ppts[0][1] - P(11)),
               "%s·%.1fm·%d/%d人" % (SIZE_SHORT.get(size, size), dist, inb, len(ns_all)),
               font=font(int(9 * s)), fill=(236, 232, 176))

    # 机位 + 视野锥 + 运动
    cams = {c["id"]: c for c in scene.get("cams", [])}
    cam = shot["cam"]
    if cam in cams:
        cpos = cams[cam]["pos"]
        cross = bool(cams[cam].get("cross"))
        ccol = CROSS if cross else OK
        cx, cy = px(cpos[0], cpos[1])
        tgt = state[subj[0]][:2] if subj and subj[0] in state else (0, 0)
        ang = bearing(cpos, tgt)
        dm = math.hypot(tgt[0] - cpos[0], tgt[1] - cpos[1])
        R = min(max(P(dm * scale), P(72)), P(180))
        HALF = CONE_HALF          # 竖屏 ±13°：3D 为 22°
        mv = shot.get("move", "fixed")
        amount = shot.get("amount", 0)

        if mv == "pan":
            hf = amount / 2
            for a in (ang - hf, ang + hf):
                aa = math.radians(a)
                d.line([(cx, cy), (cx + R * math.cos(aa), cy - R * math.sin(aa))],
                       fill=ccol, width=max(1, int(0.9 * s)))
            pts = [(cx + R * 0.62 * math.cos(math.radians(ang - hf + 2 * hf * k / 12)),
                    cy - R * 0.62 * math.sin(math.radians(ang - hf + 2 * hf * k / 12)))
                   for k in range(13)]
            d.line(pts, fill=ccol, width=max(1, int(0.9 * s)))
        else:
            pts = [(cx, cy)]
            for k in range(9):
                aa = math.radians(ang - HALF + 2 * HALF * k / 8)
                pts.append((cx + R * math.cos(aa), cy - R * math.sin(aa)))
            d.polygon(pts, outline=ccol, width=max(1, int(0.8 * s)), fill=(17, 25, 27))

        d.ellipse([cx - P(7), cy - P(7), cx + P(7), cy + P(7)],
                  fill=(13, 14, 18), outline=ccol, width=max(1, int(2 * s)))
        d.text((cx - P(4.5), cy - P(7.5)), cam, font=font(int(11 * s), True), fill=ccol)

        ra = math.radians(ang)
        LEN = P(34 + amount * 15)
        if mv in ("push", "pull", "track", "follow"):
            if mv == "push":
                ex_, ey_ = cx + LEN * math.cos(ra), cy - LEN * math.sin(ra)
            elif mv == "pull":
                ex_, ey_ = cx - LEN * math.cos(ra), cy + LEN * math.sin(ra)
            elif mv == "track":
                ex_, ey_ = cx + LEN * (-math.sin(ra)), cy + LEN * (-math.cos(ra))
            else:
                tx, ty = px(tgt[0], tgt[1])
                vx, vy = tx - cx, ty - cy
                n = math.hypot(vx, vy) or 1
                ex_, ey_ = cx + vx / n * LEN, cy + vy / n * LEN
            d.line([(cx, cy), (ex_, ey_)], fill=MOVE, width=max(1, int(2 * s)))
            aa2 = math.atan2(ey_ - cy, ex_ - cx)
            d.polygon([(ex_, ey_),
                       (ex_ - P(8) * math.cos(aa2 - 0.44), ey_ - P(8) * math.sin(aa2 - 0.44)),
                       (ex_ - P(8) * math.cos(aa2 + 0.44), ey_ - P(8) * math.sin(aa2 + 0.44))],
                      fill=MOVE)
            d.ellipse([ex_ - P(4), ey_ - P(4), ex_ + P(4), ey_ + P(4)],
                      outline=MOVE, width=max(1, int(s)))
        elif mv == "pan":
            hf = amount / 2
            rr = P(36)
            for k in range(7):
                aa3 = math.radians(ang - hf + 2 * hf * k / 6)
                d.ellipse([cx + rr * math.cos(aa3) - P(1.2), cy - rr * math.sin(aa3) - P(1.2),
                           cx + rr * math.cos(aa3) + P(1.2), cy - rr * math.sin(aa3) + P(1.2)],
                          fill=MOVE)
            aa4 = math.radians(ang + hf)
            tx2, ty2 = cx + rr * 1.5 * math.cos(aa4), cy - rr * 1.5 * math.sin(aa4)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                d.text((tx2 - P(10) + dx * s, ty2 - P(17) + dy * s), "%d°" % amount,
                       font=font(int(10 * s), True), fill=(20, 20, 24))
            d.text((tx2 - P(10), ty2 - P(17)), "%d°" % amount,
                   font=font(int(10 * s), True), fill=MOVE)
        elif mv == "crane":
            d.text((cx + P(11), cy - P(20)), "↓%.1fm" % amount,
                   font=font(int(11 * s), True), fill=MOVE)
        elif mv == "handheld":
            amp = max(1, int(amount * 6)) or 3
            pts = [(cx + P(14 + k * 3.2), cy + P(13 + (amp if k % 2 else -amp))) for k in range(9)]
            d.line(pts, fill=MOVE, width=max(1, int(s)))

    if show_note:
        fs = font(int(10 * s))
        txt = note
        while d.textlength(txt, font=fs) > P(w - 66) and len(txt) > 6:
            txt = txt[:-2]
        if txt != note:
            txt = txt[:-1] + "…"
        d.text((ox + P(1), oy + h + P(7)), txt, font=fs, fill=(176, 182, 198))
        if casts:
            d.text((ox + w - P(62), oy + h + P(7)), "%d人 @%d" % (plays(state, scene), casts),
                   font=font(int(10 * s), True), fill=(120, 170, 220))


def plays(state, scene):
    """在场人数 = 具名角色 + 群演总数 + 额外群演。"""
    n = len([k for k in state if not k.startswith("_")])
    for g in scene.get("crowd", []):
        n += sum(r.get("n", 0) for r in g.get("rows", []))
    ex = state.get("_extra")
    if ex:
        n += ex.get("count", 0)
    return n
