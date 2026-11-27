#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从单集剧本生成白膜预演数据 JSON（规则骨架版）。

输入：分集 TXT + 已确认资产清单 JSON
输出：可直接交给 build_previs_all.py 的 data/E##.json

这是“先跑通”的骨架生成器：场景几何按 scene_rules 的空间类型模板，
人物按出场顺序落锚点；它不替代人工精修，但能稳定产出可渲染的 16:9 白膜。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import scene_rules as SR


POSE_KEYS = [("坐", "sit"), ("跪", "kneel"), ("躺", "fallen"), ("蹲", "kneel")]
PALETTE = [
    (255, 138, 110), (110, 190, 255), (140, 222, 150), (244, 186, 108),
    (198, 152, 240), (118, 220, 218), (248, 168, 198), (176, 202, 128),
    (158, 170, 232), (232, 202, 118),
]


def color_of(name: str) -> list[int]:
    return list(PALETTE[sum(ord(char) for char in name) % len(PALETTE)])


def parse_script(path: Path) -> tuple[str, list[dict]]:
    title = ""
    scenes: list[dict] = []
    current = None
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line:
            continue
        if not title and line.startswith("第") and "集" in line:
            title = re.sub(r"^第\d+集\s*", "", line).strip()
            continue
        if re.match(r"^\d+-\d+[：:]", line):
            kind, outdoor, tod, name = SR.classify(line)
            current = {
                "raw": line,
                "type": kind,
                "tod": tod,
                "out": outdoor,
                "name": name,
                "people": [],
                "items": [],
            }
            scenes.append(current)
            continue
        if line.startswith("出场人物") and current is not None:
            body = re.split(r"[：:]", line, maxsplit=1)[-1]
            current["people"] = [
                re.sub(r"[（(][^）)]*[）)]", "", item).strip()
                for item in re.split(r"[、,，]", body)
                if item.strip()
            ]
            continue
        if current is None:
            continue
        if line.startswith("△"):
            current["items"].append(("act", line.lstrip("△").strip()))
            continue
        match = re.match(r"^([^\s（(：:]{1,12})(（[^）]*）)?[：:](.+)$", line)
        if match:
            current["items"].append(
                (
                    "say",
                    {
                        "who": match.group(1).strip(),
                        "emo": (match.group(2) or "").strip("（）"),
                        "text": match.group(3).strip(),
                    },
                )
            )
    return title, scenes


def split_segments(items: list[tuple[str, object]]) -> list[list[tuple[str, object]]]:
    segments = []
    buffer = []
    says = 0
    for kind, payload in items:
        buffer.append((kind, payload))
        if kind == "say":
            says += 1
        if says >= 3:
            segments.append(buffer)
            buffer, says = [], 0
        elif says == 0 and len(buffer) >= 3:
            segments.append(buffer)
            buffer = []
    if buffer:
        segments.append(buffer)
    return segments


def pose_of(text: str) -> str:
    for word, pose in POSE_KEYS:
        if word in text:
            return pose
    return "stand"


def load_assets(path: Path | None) -> dict[str, list[str]]:
    index = {"人物": [], "场景": [], "道具": []}
    if not path or not path.exists():
        return index
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
    except Exception:
        return index
    for key, field in (("人物", "角色名称"), ("场景", "场景名称"), ("道具", "道具名称")):
        for item in data.get(key + "设定", []) or []:
            name = (item or {}).get(field)
            if name:
                index[key].append(str(name))
    return index


def _match_key(value: str) -> str:
    return re.sub(r"[·\s_]", "", value or "")


def match_asset(name: str, candidates: list[str]) -> str:
    if not name:
        return name
    if name in candidates:
        return name
    # 资产名常带“·”，而统筹包通常去掉间隔点；先按去标点后的名字精确匹配。
    key = _match_key(name)
    for candidate in candidates:
        if _match_key(candidate) == key:
            return candidate
    for candidate in candidates:
        if candidate.split("_")[0] == name or candidate.startswith(name + "_"):
            return candidate
    for candidate in candidates:
        if _match_key(candidate) in key or key in _match_key(candidate):
            return candidate
    return name


def build_scene_block(skey: str, scene: dict) -> dict:
    template = SR.TEMPLATES[scene["type"]]
    block = {
        "name": scene["name"] or template["label"],
        "timeState": "%s/%s" % (scene["tod"], "外" if scene["out"] else "内"),
        "scale": 15,
        "bounds": copy.deepcopy(template["bounds"]),
        "levels": copy.deepcopy(template.get("levels", [])),
        "fixtures": copy.deepcopy(template["fixtures"]),
        "openings": copy.deepcopy(template["openings"]),
        "crowd": [],
        "cams": copy.deepcopy(template["cams"]),
        "axis": {},
        "crossQuota": copy.deepcopy(template.get("cross", {})),
        "template": scene["type"],
    }
    if not scene["out"]:
        block["bounds"]["w"] = min(float(block["bounds"]["w"]), 12.0)
        block["bounds"]["h"] = min(float(block["bounds"]["h"]), 12.0)
    for cam in block["cams"]:
        cam.setdefault("cross", cam["id"] in block["crossQuota"])
        cam["purpose"] = "%s（%s 模板）" % (cam.get("purpose", ""), template["label"])
        cam.setdefault("note", cam["purpose"])
    return block


# 站位碰撞参数（米）。白膜里角色半径 4.2px / 15px每米 ≈ 0.28，取 0.35 留余量；
# 两人最小间距 0.8 保证画出来不粘连；门口 0.9 净空，免得人堵在门上。
ACTOR_R = 0.35
ACTOR_GAP = 0.8
DOOR_CLEAR = 0.9


def _blocked(x: float, z: float, template: dict, margin: float = ACTOR_R) -> bool:
    """这个点能不能站人：撞墙 / 站进家具 / 堵门，任一命中就算撞。"""
    b = template.get("bounds") or {}
    hw = float(b.get("w") or 6.0) / 2 - margin
    hh = float(b.get("h") or 5.0) / 2 - margin
    if abs(x) > hw or abs(z) > hh:
        return True
    for fx in template.get("fixtures") or []:
        r = fx.get("rect")
        if r and not fx.get("walkable") and r[0] - margin <= x <= r[2] + margin and r[1] - margin <= z <= r[3] + margin:
            return True
        for at in fx.get("at") or []:
            if len(at) >= 2 and math.hypot(x - at[0], z - at[1]) < margin + float(fx.get("r") or 0.3):
                return True
    for op in template.get("openings") or []:
        at = op.get("at") or []
        if len(at) >= 2 and math.hypot(x - at[0], z - at[1]) < DOOR_CLEAR:
            return True
    return False


def _fit(x: float, z: float, template: dict, taken: list[tuple[float, float]]) -> list[float]:
    """锚点撞了（家具/门/墙）或压到已站的人，就按同心方环找最近空位。"""
    def free(cx: float, cz: float) -> bool:
        return not _blocked(cx, cz, template) and all(
            math.hypot(cx - t[0], cz - t[1]) >= ACTOR_GAP for t in taken
        )

    if free(x, z):
        return [round(x, 2), round(z, 2)]

    b = template.get("bounds") or {}
    hw = float(b.get("w") or 6.0) / 2 - ACTOR_R
    hh = float(b.get("h") or 5.0) / 2 - ACTOR_R
    for step in range(1, 13):  # 0.2 米一步，最多挪 2.4 米
        d = 0.2 * step
        cands = []
        for k in range(-step, step + 1):
            cands.append((x + d * k / step, z - d))
            cands.append((x + d * k / step, z + d))
            cands.append((x - d, z + d * k / step))
            cands.append((x + d, z + d * k / step))
        cands.sort(key=lambda p: math.hypot(p[0] - x, p[1] - z))
        for cx, cz in cands:
            cx = max(-hw, min(hw, cx))
            cz = max(-hh, min(hh, cz))
            if free(cx, cz):
                return [round(cx, 2), round(cz, 2)]
    # 人太多 / 场景太小，就近挪不开：全场景网格扫一遍，至少保证不重叠
    step = 0.25
    grid = []
    z = -hh
    while z <= hh:
        x = -hw
        while x <= hw:
            grid.append((x, z))
            x += step
        z += step
    grid.sort(key=lambda p: math.hypot(p[0] - x, p[1] - z))
    for cx, cz in grid:
        if free(cx, cz):
            return [round(cx, 2), round(cz, 2)]
    # 实在挤不下（人太多 / 场景太小）：夹进墙内，至少不穿墙
    return [round(max(-hw, min(hw, x)), 2), round(max(-hh, min(hh, z)), 2)]


def anchors_for(people: list[str], template: dict) -> dict[str, list[float]]:
    anchors = template["anchors"]
    result = {}
    taken: list[tuple[float, float]] = []
    for index, person in enumerate(people[:10]):
        base = anchors[index % len(anchors)]
        ring = index // len(anchors)
        x = base[0] + (1.2 * ring if base[0] >= 0 else -1.2 * ring)
        z = base[1] + (0.9 * ring if base[1] >= 0 else -0.9 * ring)
        fx, fz = _fit(x, z, template, taken)
        taken.append((fx, fz))
        result[person] = [fx, fz, base[2]]
    return result


CAM_BY_ANCHOR = ["A", "D", "E", "C"]


def build(ep: int, script_path: Path, assets_path: Path | None, style: str) -> dict:
    title, scenes = parse_script(script_path)
    if not scenes:
        raise ValueError("没有识别到场次行（N-M：日/内…）")

    assets = load_assets(assets_path)
    data = {
        "ep": ep,
        "title": title or script_path.stem,
        "style": style,
        "colors": {},
        "scenes": {},
        "beats": {},
        "segs": [],
        "shots": [],
    }
    seg_no = 0
    shot_no = 0
    size_cycle = ["中景", "中近景", "近景", "中景"]

    for scene_index, scene in enumerate(scenes, 1):
        skey = "S%d" % scene_index
        block = build_scene_block(skey, scene)
        block["name"] = match_asset(block["name"], assets["场景"])
        data["scenes"][skey] = block
        template = SR.TEMPLATES[scene["type"]]
        people = scene["people"] or ["旁白"]
        positions = anchors_for(people, template)
        for person in people:
            data["colors"].setdefault(person, color_of(person))

        if len(people) >= 2:
            block["axis"] = {
                "from": people[0],
                "to": people[1],
                "bearing": 0,
            }

        first_of_scene = True
        for items in split_segments(scene["items"]):
            seg_no += 1
            says = [payload for kind, payload in items if kind == "say"]
            acts = [payload for kind, payload in items if kind == "act"]
            subjects_seq = list(dict.fromkeys(item["who"] for item in says)) or people[:2]

            beat = {}
            for person, xyz in positions.items():
                pose = pose_of(" ".join(acts)) if acts else "stand"
                beat[person] = [xyz[0], xyz[1], pose, xyz[2]]
            data["beats"][str(seg_no)] = beat

            plan = []
            if first_of_scene:
                plan.append(("establish", subjects_seq[:2]))
            for index, say in enumerate(says):
                plan.append(("say", say["who"]))
                if index % 2 == 1:
                    other = next((person for person in subjects_seq if person != say["who"]), None)
                    if other:
                        plan.append(("react", other))
            for act in acts[:2]:
                plan.append(("act", subjects_seq[0]))
            while len(plan) < 3:
                plan.append(("act", subjects_seq[0]))
            plan = plan[:7]

            seg_shots = []
            for shot_index, (kind, subject) in enumerate(plan, 1):
                shot_no += 1
                lead = subject if isinstance(subject, str) else (subject[0] if subject else people[0])
                anchor_index = people.index(lead) % 4 if lead in people else 0
                cam = "B" if kind == "establish" else CAM_BY_ANCHOR[anchor_index]
                if kind == "establish":
                    size = "中景" if template["bounds"]["w"] < 8 else "中全景(七分身)"
                elif kind == "react":
                    size = "特写"
                else:
                    size = size_cycle[(shot_index - 1) % len(size_cycle)]
                speak = subject if isinstance(subject, str) else ""
                text = next((item["text"] for item in says if item["who"] == speak), "") if speak else ""
                duration = round(min(3.2, max(1.4, len(text) / 4 + 0.8)) if text else 2.0, 1)
                subjects = [subject] if isinstance(subject, str) else list(dict.fromkeys(subject))
                casts = [match_asset(name, assets["人物"]) for name in subjects]
                seg_shots.append(
                    {
                        "seg": seg_no,
                        "no": shot_no,
                        "cam": cam,
                        "move": "fixed",
                        "amount": 0,
                        "dur": duration,
                        "size": size,
                        "beat": seg_no,
                        "subjects": subjects,
                        "casts": casts,
                        "fx": [],
                        "note": "骨架建立镜（类型模板几何，需人工核尺寸）" if kind == "establish" else "",
                        **({"speak": speak} if text else {}),
                    }
                )
            total_duration = sum(shot["dur"] for shot in seg_shots)
            if total_duration > 15.0:
                factor = 14.0 / total_duration
                for shot in seg_shots:
                    shot["dur"] = round(max(0.6, shot["dur"] * factor), 1)
            elif total_duration < 4.0:
                factor = 4.4 / max(total_duration, 0.1)
                for shot in seg_shots:
                    shot["dur"] = round(shot["dur"] * factor, 1)
            data["shots"].extend(seg_shots)

            mount = [block["name"]]
            for person in subjects_seq:
                mount.append(match_asset(person, assets["人物"]))
            action_text = " ".join(acts) + " " + " ".join(item["text"] for item in says)
            for prop in assets["道具"]:
                if prop in action_text or prop.split("_")[0] in action_text:
                    mount.append(prop)
            mount = list(dict.fromkeys(mount))[:9]
            present = max(1, len(people))
            onstage = min(
                3,
                present,
                max(1, len(subjects_seq) if subjects_seq else 2),
            )

            data["segs"].append(
                {
                    "seg": seg_no,
                    "scene": skey,
                    "title": (says[0]["text"][:14] if says else (acts[0][:14] if acts else "过渡")),
                    "beat": seg_no,
                    "present": present,
                    "onstage": onstage,
                    "mount": mount,
                    "gaps": [],
                    "note": "骨架生成：%d 句台词 / %d 条动作" % (len(says), len(acts)),
                }
            )
            first_of_scene = False

    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--script", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--assets", default="")
    parser.add_argument("--ep", type=int, required=True)
    parser.add_argument("--style", choices=("3d", "real"), default="3d")
    args = parser.parse_args()

    data = build(
        args.ep,
        Path(args.script),
        Path(args.assets) if args.assets else None,
        args.style,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        "E%02d %d 场 / %d 段 / %d 镜 -> %s"
        % (data["ep"], len(data["scenes"]), len(data["segs"]), len(data["shots"]), out)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
