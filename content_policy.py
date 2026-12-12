# -*- coding: utf-8 -*-
"""
VLSH - 内容策略（唯一词表）

本站只讨论学习内容。前端页面会拿到 CONTENT_POLICY 做本地预检，
服务端用同一份词表做最终校验 —— 改词表只改这里。

中文没有词边界，按子串匹配；英文按单词边界匹配，避免误伤（如 game / gamestop）。
"""
import re

BLOCK_ZH = [
    # ---- 游戏本terms
    "游戏", "打砖块", "玩家", "网游", "手游", "端游", "电竞", "开黑", "上分", "掉分",
    "通关", "关卡", "副本", "外挂", "私服", "氪金", "抽卡", "打怪", "BOSS", "联机",
    "皮肤", "公会", "战场", "吃鸡", "王者", "荣耀", "原神", "我的世界",
    "英雄联盟", "绝地求生", "守望先锋", "炉石", "星际", "魔兽", "塞尔达",
    "Steam", "Epic", "主机", "手柄", "摇杆", "街机", "小游戏",
    "肝帝", "刷本", "段位", "排位", "吃鸡", "开黑", "单机", "多人在线",
    "游戏机", "任天堂", "索尼", "微软Xbox", "掌机", "竞速", "闯关",
    "王者荣耀", "和平精英", "三角洲", "瓦罗兰特", "无畏契约", "永劫无间",
    "逆水寒", "明日方舟", "崩坏", "怪物猎人", "暗黑", "艾尔登", "宝可梦",
    "使命召唤", "战地", "红色警戒", "帝国时代", "文明6", "我的三体",
    "StarCraft", "Dota", "League of Legends", "Minecraft", "Roblox", "Fortnite",
    # ---- 泛娱乐
    "娱乐", "消遣", "解闷", "摸鱼", "打发时间", "追剧", "看剧", "刷剧",
    "综艺", "番剧", "新番", "追番", "动漫", "二次元", "同人", "cosplay",
    "追星", "饭圈", "爱豆", "演唱会", "选秀", "短视频", "刷抖音", "刷快手",
    # ---- 纯闲聊话题
    "闲聊", "随便聊聊", "聊聊人生", "吹水", "灌水", "水一贴", "求赞", "求关注",
    "心情不好", "好无聊", "有人在吗", "在吗", "签到", "打卡水",
]

BLOCK_EN = [
    "game", "games", "gaming", "gamer", "gamers", "videogame", "videogames",
    "playstation", "xbox", "nintendo", "switch", "steam", "epicgames",
    "minecraft", "tetris", "arcade", "esports", "mmorpg", "rpg", "fps",
    "breakout", "dota", "dota2", "lol", "wc3", "csgo", "cs2",
    "garena", "roblox", "fortnite", "genshin", "honkai", "pubg",
    "anime", "waifu", "vtuber", "netflix",
]

_EN_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in BLOCK_EN) + r")\b", re.I)

# 注入到页面的紧凑结构
CONTENT_POLICY = {"zh": BLOCK_ZH, "en": BLOCK_EN}


def find_forbidden(text):
    """返回命中的第一个词；没有就返回 None。"""
    if not text:
        return None
    low = str(text).lower()
    for w in BLOCK_ZH:
        if w.lower() in low:
            return w
    m = _EN_RE.search(str(text))
    return m.group(0) if m else None


def check_text(*parts):
    """标题 / 正文 / 标签（可为列表）依次检查，返回 (ok, 命中的词)。"""
    for p in parts:
        if isinstance(p, (list, tuple)):
            for item in p:
                hit = find_forbidden(item)
                if hit:
                    return False, hit
        else:
            hit = find_forbidden(p)
            if hit:
                return False, hit
    return True, None


def reject_message(hit, kind="帖子"):
    return ("本站只讨论学习内容，%s里不能出现「%s」这类娱乐/游戏话题。"
            "闲聊、生活琐事也请到别处，这里只留和学习研究有关的内容。"
            % (kind, hit))
