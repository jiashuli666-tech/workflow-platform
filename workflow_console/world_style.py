#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""年代/题材锁定：让资产、场景、道具共用同一套世界设定。

只做规则判断，不调用模型。规则命中后会把结果写入 run.json，并由资产提取、
分镜生成和补录资产共同引用，避免每个环节各猜一个年代。
"""

from __future__ import annotations

import re
from typing import Any


PROFILES: dict[str, dict[str, Any]] = {
    "ancient_household": {
        "label": "古代宅斗",
        "era": "架空古代",
        "genre": "古装宅斗/家宅/情感",
        "weight": 3,
        "signals": (
            "宅斗", "内宅", "后宅", "嫡女", "庶女", "嫡长女", "嫡母",
            "继室", "主母", "妾室", "贵妾", "通房", "姨娘", "庶子",
            "侯府", "国公府", "府邸", "祠堂", "请安", "掌家", "嫁妆",
            "退婚", "赏花宴", "诗画节", "嬷嬷", "丫鬟", "管家",
        ),
        "char_style": (
            "低饱和古装宅斗生活化造型，襦裙/褙子/袄裙/官袍，"
            "真实棉麻与丝绸垂坠，发髻简洁，钗簪少而精，妆面清淡；"
            "非仙侠、非影楼写真、非网红妆"
        ),
        "scene_style": (
            "府邸内宅/庭院/厅堂/祠堂，真实木构青砖与旧木家具，"
            "低饱和自然光，生活化实景；非仙侠特效"
        ),
        "item_style": (
            "真实木器/瓷器/铜器/宣纸/绢帛/金银器，手工旧物感，"
            "低饱和，非发光法宝"
        ),
        "palette": (
            "低饱和暖褐与青灰调，柔和自然光，克制的生活化古装质感"
        ),
        "banned": (
            "仙侠", "影楼", "网红", "高跟", "高跟鞋", "塑料", "拉链",
            "尼龙搭扣", "现代口罩", "耳挂", "大浓妆", "满头珠翠",
            "水晶", "亮片", "发光", "法术", "飞剑", "机甲", "手机",
            "电脑", "西装", "汽车", "玻璃幕墙",
        ),
    },
    "ancient": {
        "label": "古代国风",
        "era": "架空古代/古装",
        "genre": "古装宅斗/权谋/情感",
        "weight": 2,
        "signals": (
            "皇上", "皇帝", "王爷", "侯府", "国公府", "相府", "嫡女", "庶女",
            "丫鬟", "嬷嬷", "银两", "铜钱", "马车", "科举", "宫宴", "圣旨",
            "太子", "长公主", "衙役", "县衙", "客栈", "襦裙", "绣鞋", "官袍",
            "年号", "府邸", "后院", "姨娘", "妾室", "祠堂", "请安", "赏花宴",
        ),
        "char_style": (
            "汉服/襦裙/官袍/劲装，真实丝麻织物垂感与刺绣纹样，发髻发簪，"
            "古典雅致，影视级古装质感"
        ),
        "scene_style": (
            "宫殿/府邸/客栈/庭院，真实木质雕梁、飞檐青瓦、朱红黛瓦，"
            "暖调宫灯与自然天光，古韵实景氛围"
        ),
        "item_style": (
            "真实玉石/青铜/木器/宣纸/绢帛/金银器，手工雕琢纹样，"
            "古朴温润，岁月包浆与做旧痕迹"
        ),
        "palette": (
            "琥珀金褐调，柔和宫灯与自然天光交织，古韵温润的胶片质感"
        ),
        "banned": (
            "手机", "智能手机", "电脑", "西装", "领带", "汽车", "咖啡厅",
            "写字楼", "电梯", "玻璃幕墙", "塑料", "霓虹", "赛博", "机甲",
            "飞船", "民国", "旗袍", "黄包车", "留声机", "的确良", "供销社",
            "粮票", "二八大杠", "筒子楼", "大哥大", "BP机",
        ),
    },
    "modern": {
        "label": "现代都市",
        "era": "当代都市",
        "genre": "都市情感/职场/豪门",
        "weight": 2,
        "signals": (
            "总裁", "集团", "CEO", "公司", "手机", "微信", "合同", "写字楼",
            "咖啡厅", "公寓", "西装", "地铁", "医院", "律师", "娱乐圈", "直播",
            "豪门", "别墅", "酒会", "董事会", "融资", "总裁办", "助理", "项链",
        ),
        "char_style": (
            "现代时装实拍质感，西装/连衣裙/休闲装，真实剪裁与布料垂坠，"
            "精致都市感，时尚干练"
        ),
        "scene_style": (
            "写字楼/公寓/咖啡厅/街道，真实玻璃金属混凝土材质，现代简约实景，"
            "自然光与冷暖灯光，都市实拍氛围"
        ),
        "item_style": (
            "现代工业实物材质（金属/玻璃/塑料/皮革/纸张），精密简约，"
            "真实量产工艺，干净或轻度使用磨损"
        ),
        "palette": (
            "都市电影感色调，通透干净的自然光，冷暖按剧情情感基调克制偏移"
        ),
        "banned": (
            "汉服", "襦裙", "官袍", "银两", "铜钱", "王爷", "皇上", "太子",
            "长公主", "丫鬟", "嬷嬷", "马车", "科举", "宫宴", "圣旨", "仙术",
            "飞剑", "宗门", "灵气", "渡劫", "民国", "旗袍", "黄包车", "留声机",
            "粮票", "供销社", "的确良", "二八大杠", "筒子楼",
        ),
    },
    "republic": {
        "label": "民国年代",
        "era": "民国时期",
        "genre": "民国情感/家族/谍战",
        "weight": 3,
        "signals": (
            "民国", "军阀", "少帅", "洋行", "租界", "旗袍", "长衫", "黄包车",
            "留声机", "戏院", "大宅门", "报馆", "银元", "码头", "公馆", "巡捕",
            "百乐门", "月份牌", "学堂", "学生装", "军装",
        ),
        "char_style": (
            "旗袍/长衫/军装/学生装，真实缎面与呢料质感，复古发型，"
            "怀旧精致，温婉或儒雅"
        ),
        "scene_style": (
            "洋楼/戏院/街巷/大宅，老木地砖与铜艺实景，复古暖黄光，"
            "怀旧胶片氛围"
        ),
        "item_style": (
            "真实黄铜/老木/搪瓷/牛皮纸/胶木，复古工艺，怀旧暖黄，"
            "做旧磨损与年代包浆"
        ),
        "palette": (
            "怀旧暖黄做旧色调，柔和昏黄灯光，复古胶片颗粒质感"
        ),
        "banned": (
            "手机", "智能手机", "电脑", "写字楼", "玻璃幕墙", "霓虹", "赛博",
            "机甲", "飞船", "星际", "仙术", "飞剑", "宗门", "粮票", "供销社",
            "生产队", "人民公社", "大哥大", "BP机",
        ),
    },
    "xianxia": {
        "label": "仙侠玄幻",
        "era": "架空仙侠",
        "genre": "仙侠/玄幻/修真",
        "weight": 3,
        "signals": (
            "修仙", "灵气", "法术", "剑仙", "宗门", "妖魔", "上古", "神兽",
            "飞剑", "渡劫", "仙界", "龙族", "结界", "丹药", "元婴", "筑基",
            "仙门", "灵根", "秘境", "法宝", "洞府", "仙尊",
        ),
        "char_style": (
            "仙侠劲装/广袖仙袍，轻纱雪纺真实飘垂感，流云暗纹，"
            "出尘清冷，影视级仙侠造型"
        ),
        "scene_style": (
            "悬空仙山/宗门大殿/云海/秘境，实景山石与鎏金重檐，"
            "冷调雾气与体积逆光，缥缈实拍氛围"
        ),
        "item_style": (
            "真实玉料/铸铁法器/古纸卷/矿石，细密雕纹与自然光泽，"
            "微光辉映与年代封存感"
        ),
        "palette": (
            "清冷青白色调，微蓝逆光与体积光，缥缈朦胧的电影感"
        ),
        "banned": (
            "手机", "电脑", "西装", "汽车", "写字楼", "玻璃幕墙", "霓虹",
            "赛博", "机甲", "飞船", "星际", "民国", "旗袍", "黄包车",
            "粮票", "供销社", "大哥大", "BP机",
        ),
    },
    "scifi": {
        "label": "未来科幻",
        "era": "未来/星际",
        "genre": "科幻/星际/赛博",
        "weight": 3,
        "signals": (
            "星际", "机甲", "AI", "赛博", "飞船", "纳米", "全息", "星球",
            "基因", "虚拟世界", "能量护盾", "太空", "机器人", "星舰",
            "实验室", "芯片", "仿生人",
        ),
        "char_style": (
            "机甲/战衣/未来时装，真实合金与功能面料质感，发光线条，"
            "冷酷科技感"
        ),
        "scene_style": (
            "星舰/赛博都市/实验室，真实金属玻璃与灯带材质，"
            "冷蓝霓虹与硬光，未来实拍科技氛围"
        ),
        "item_style": (
            "真实合金/复合材料/发光元件，精密加工线条，能量指示灯，"
            "冷硬科技质感"
        ),
        "palette": (
            "冷蓝霓虹色调，高对比硬光，冷峻通透的科技质感"
        ),
        "banned": (
            "汉服", "襦裙", "官袍", "银两", "铜钱", "王爷", "皇上", "太子",
            "长公主", "丫鬟", "嬷嬷", "马车", "科举", "宫宴", "圣旨", "民国",
            "旗袍", "黄包车", "留声机", "粮票", "供销社", "大哥大", "BP机",
        ),
    },
    "70s": {
        "label": "七零年代",
        "era": "1970年代中国",
        "genre": "年代生活/家庭/军旅",
        "weight": 3,
        "signals": (
            "七零", "70年代", "人民公社", "生产队", "知青", "供销社", "粮票",
            "布票", "搪瓷", "二八大杠", "的确良", "大队", "公社", "下乡",
            "插队", "工分", "筒子楼", "赤脚医生", "大队部", "公社食堂",
        ),
        "char_style": (
            "1970年代中国服装，军绿/藏蓝/灰白棉布，中山装、劳动装、"
            "碎花衬衫，真实棉布磨损与补丁，朴素年代感"
        ),
        "scene_style": (
            "公社/生产队/筒子楼/土坯房/供销社，真实砖木与水泥地面，"
            "旧木家具、搪瓷与红砖墙，年代生活实景"
        ),
        "item_style": (
            "搪瓷缸/粮票/布票/老式饭盒/煤油灯/竹壳暖瓶，真实旧物磨损，"
            "年代包浆与使用痕迹"
        ),
        "palette": (
            "低饱和暖褐与军绿色调，自然日光偏灰，朴素年代胶片感"
        ),
        "banned": (
            "手机", "智能手机", "电脑", "写字楼", "玻璃幕墙", "霓虹", "赛博",
            "机甲", "飞船", "星际", "汉服", "襦裙", "官袍", "王爷", "皇上",
            "马车", "仙术", "飞剑", "民国", "旗袍", "黄包车", "大哥大", "BP机",
        ),
    },
    "80s": {
        "label": "八零年代",
        "era": "1980年代中国",
        "genre": "年代生活/改革/家庭",
        "weight": 3,
        "signals": (
            "八零", "80年代", "改革开放", "个体户", "万元户", "录像厅",
            "喇叭裤", "录音机", "国营厂", "供销社", "自行车", "的确良",
            "粮票", "布票", "厂区", "职工宿舍",
        ),
        "char_style": (
            "1980年代中国服装，的确良衬衫、喇叭裤、中山装、连衣裙，"
            "真实棉布与化纤质感，朴素又带新潮感"
        ),
        "scene_style": (
            "国营厂/职工宿舍/供销社/老街，真实砖混建筑、旧木家具与水泥地，"
            "年代生活实景"
        ),
        "item_style": (
            "老式录音机/搪瓷缸/粮票/自行车/铁皮饭盒，真实旧物磨损，"
            "年代包浆"
        ),
        "palette": (
            "暖黄偏灰的年代色调，自然日光与旧灯暖光，朴素胶片感"
        ),
        "banned": (
            "手机", "智能手机", "电脑", "写字楼", "玻璃幕墙", "霓虹", "赛博",
            "机甲", "飞船", "星际", "汉服", "襦裙", "官袍", "王爷", "皇上",
            "马车", "仙术", "飞剑", "民国", "旗袍", "黄包车", "大哥大", "BP机",
        ),
    },
    "90s": {
        "label": "九零年代",
        "era": "1990年代中国",
        "genre": "年代生活/下海/家庭",
        "weight": 3,
        "signals": (
            "九零", "90年代", "下海", "大哥大", "BP机", "录像带", "港风",
            "迪斯科", "股市", "国企改制", "万元户", "个体户", "歌舞厅",
            "传呼机", "磁带",
        ),
        "char_style": (
            "1990年代中国服装，港风衬衫、牛仔、西装外套、连衣裙，"
            "真实棉布与化纤质感，年代新潮感"
        ),
        "scene_style": (
            "歌舞厅/老街/国营厂/商品楼，真实瓷砖、霓虹灯箱与旧木家具，"
            "年代都市实景"
        ),
        "item_style": (
            "大哥大/BP机/磁带/录像带/旧式家电，真实塑料与金属磨损，"
            "年代使用痕迹"
        ),
        "palette": (
            "暖黄与霓虹混色，旧灯与街面反光，年代都市胶片感"
        ),
        "banned": (
            "智能手机", "电脑", "写字楼", "玻璃幕墙", "赛博", "机甲", "飞船",
            "星际", "汉服", "襦裙", "官袍", "王爷", "皇上", "马车", "仙术",
            "飞剑", "民国", "旗袍", "黄包车", "粮票", "供销社",
        ),
    },
    "military": {
        "label": "军旅年代",
        "era": "近现代军旅",
        "genre": "军旅/热血/情感",
        "weight": 2,
        "signals": (
            "部队", "军营", "军装", "军嫂", "团长", "连长", "战士", "军医",
            "文工团", "军区", "训练场", "哨所",
        ),
        "char_style": (
            "军装/训练服/军医白大褂，真实棉布与呢料质感，利落军旅气质，"
            "年代按剧本标注执行"
        ),
        "scene_style": (
            "军营/训练场/军区大院/哨所，真实水泥、红砖与铁艺，"
            "硬朗自然光，军旅实景氛围"
        ),
        "item_style": (
            "军用水壶/搪瓷缸/背包/旧式通讯设备，真实金属与帆布磨损，"
            "年代使用痕迹"
        ),
        "palette": (
            "军绿与灰蓝色调，硬朗自然光，克制写实的军旅质感"
        ),
        "banned": (
            "汉服", "襦裙", "官袍", "王爷", "皇上", "马车", "仙术", "飞剑",
            "赛博", "机甲", "飞船", "星际", "民国", "旗袍", "黄包车",
        ),
    },
}


DEFAULT_PROFILE = "modern"


def _text(value: Any) -> str:
    return str(value or "")


def detect_profile(text: str, style: str | None = None) -> dict[str, Any]:
    """按信号词打分，返回唯一世界设定。"""
    source = _text(text)
    scores: dict[str, int] = {}
    hits: dict[str, list[str]] = {}
    for key, profile in PROFILES.items():
        score = 0
        matched = []
        for signal in profile["signals"]:
            count = source.count(signal)
            if count:
                score += min(count, 6) * int(profile["weight"])
                matched.append(signal)
        if score:
            scores[key] = score
            hits[key] = matched

    if not scores:
        key = DEFAULT_PROFILE
        if style == "3d":
            key = "xianxia"
        return _profile_payload(key, 0, [])

    key = max(
        scores,
        key=lambda item: (
            scores[item],
            len(hits.get(item) or []),
            -list(PROFILES).index(item),
        ),
    )
    return _profile_payload(key, scores[key], hits.get(key) or [])


def _profile_payload(
    key: str,
    score: int,
    matched: list[str],
) -> dict[str, Any]:
    profile = dict(PROFILES.get(key) or PROFILES[DEFAULT_PROFILE])
    profile["id"] = key if key in PROFILES else DEFAULT_PROFILE
    profile["score"] = score
    profile["matched_signals"] = matched
    profile["source"] = "auto"
    return profile


def profile_block(profile: dict[str, Any] | None) -> str:
    if not profile:
        return ""
    banned = "、".join(profile.get("banned") or [])
    return "\n".join(
        [
            "【本剧年代题材锁定 · 最高优先级】",
            f"- 年代：{profile.get('era') or '未标注'}",
            f"- 题材：{profile.get('label') or '未标注'}",
            f"- 人物服饰与气质：{profile.get('char_style') or ''}",
            f"- 场景建筑与光线：{profile.get('scene_style') or ''}",
            f"- 道具材质与年代：{profile.get('item_style') or ''}",
            f"- 全局色调：{profile.get('palette') or ''}",
            f"- 全剧禁止出现：{banned}",
            "- 角色卡硬规则：同一人物所有形态必须使用同一张母脸参考图；"
            "画面严禁文字、标题、字幕、水印、logo、边框；"
            "女性角色一律平底古代布鞋/绣鞋，禁止高跟、厚底、现代鞋；"
            "服装等级必须服从身份：主母 > 小姐 > 嬷嬷 > 婆子 > 丫鬟；"
            "禁止仙侠感、影楼写真、网红妆、满头珠翠。",
            "以上设定优先于模型自动判断；除剧本明确闪回/穿越段落外，"
            "所有人物、场景、道具必须统一遵守，不得混入其他年代。",
        ]
    )


def audit_text(text: str, profile: dict[str, Any] | None) -> list[str]:
    if not text or not profile:
        return []
    cleaned = re.sub(
        r"(严禁出现|禁止出现|不得出现|不要出现|不要|不戴|不穿|不用|不配|不得|禁止|不能|不可|勿|不含|不出现|无|非)[^。；;\n]{0,120}",
        "",
        text,
    )
    hits = []
    for term in profile.get("banned") or []:
        if term and term in cleaned:
            hits.append(term)
    return sorted(set(hits))


def audit_manifest(
    manifest: dict[str, Any],
    profile: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for section, name_field, desc_fields in (
        ("人物设定", "角色名称", ("外观描述", "身份")),
        ("场景设定", "场景名称", ("场景描述",)),
        ("道具设定", "道具名称", ("道具描述", "剧情功能")),
    ):
        for row in manifest.get(section) or []:
            name = _text((row or {}).get(name_field)).strip()
            for field in desc_fields:
                text = _text((row or {}).get(field))
                hits = audit_text(text, profile)
                if hits:
                    issues.append(
                        {
                            "section": section,
                            "name": name,
                            "field": field,
                            "terms": hits,
                        }
                    )
    return issues


def profile_summary(profile: dict[str, Any] | None) -> dict[str, Any]:
    if not profile:
        return {}
    return {
        "id": profile.get("id"),
        "label": profile.get("label"),
        "era": profile.get("era"),
        "score": profile.get("score"),
        "matched_signals": profile.get("matched_signals") or [],
    }


def manifest_profile(profile: dict[str, Any] | None) -> dict[str, Any]:
    if not profile:
        return {}
    return {
        "年代": profile.get("era") or "",
        "题材": profile.get("label") or "",
        "人物画风": profile.get("char_style") or "",
        "场景画风": profile.get("scene_style") or "",
        "道具画风": profile.get("item_style") or "",
        "全局色调": profile.get("palette") or "",
        "禁止项": list(profile.get("banned") or []),
        "检测信号": list(profile.get("matched_signals") or []),
        "检测分数": profile.get("score") or 0,
        "锁定来源": profile.get("source") or "auto",
    }


def negative_block(profile: dict[str, Any] | None) -> str:
    common = (
        "文字、标题、字幕、水印、logo、边框、拼贴感；"
        "手机、手表、眼镜、现代口罩、耳挂、拉链、尼龙搭扣、塑料扣；"
        "高跟鞋、厚底鞋、现代皮靴；仙侠感、影楼写真、网红妆、大浓妆、"
        "满头珠翠、发光特效；换脸、脸部崩坏、五官漂移、多人同脸、"
        "多余手指、鞋底悬空"
    )
    banned = "、".join((profile or {}).get("banned") or [])
    return common + (f"；{banned}" if banned else "")
