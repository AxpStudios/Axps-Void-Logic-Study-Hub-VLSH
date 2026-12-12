# -*- coding: utf-8 -*-
"""
VLSH - AI 内容审核（语义判定，补词表兜不住的漏）

词表只能拦「明显提到游戏」的字面词，拦不住这两类：
  1. 闲聊：「今天心情不错」「中午吃啥」「有人吗」
  2. 绕过的游戏话题：「那个能打怪升级的」「你最近在肝什么」

这里让智谱模型判断内容**到底是不是在学习/研究**。
返回严格 JSON，解析失败按「放行」处理——宁可漏过，不可误杀真学习内容。

三道防线
--------
1. content_policy  词表（本地，毫秒级，确定性）
2. ai_guard        模型语义审核（网络，秒级，可能有误判）
3. moderated 开关   后台编辑可人工放过

拿不准时一律放行，把判定理由记进日志，站长可以在后台复核。
"""
import json
import re

import ai_summary as ai

# 判定类别
VERDICT_OK = "ok"           # 学习 / 研究内容
VERDICT_OFFTOPIC = "offtopic"   # 闲聊、生活琐事，与学习无关
VERDICT_GAME = "game"       # 游戏 / 娱乐话题
VERDICT_UNCLEAR = "unclear"     # 拿不准

LABELS = {
    VERDICT_OK: "学习内容",
    VERDICT_OFFTOPIC: "闲聊",
    VERDICT_GAME: "游戏娱乐",
    VERDICT_UNCLEAR: "拿不准",
}

GUARD_PROMPT = """你是学习论坛的内容审核员。这个论坛只允许**学习、研究、问答、笔记、资料**类内容。

## 一律放行（ok）
任何学科都行，不限领域：
- 数学、物理、化学、生物、地理、医学、工程、计算机
- 语文、英语、历史、政治、哲学、法学、经济、文学、艺术、心理学
- 考试经验、学习笔记、资料分享、求助提问、解题过程、读书摘录
- 学习方法、时间管理、工具使用（只要能归到学习上）
判断标准就一条：**内容能对应到某个学科/知识/学习方法上。**

## 一律拒绝
1. **game** —— 游戏、电子竞技、娱乐综艺、影视剧、动漫、明星、追星、
   网络段子、以及「打怪升级」「肝」「开黑」「上分」这类游戏玩法描述。
   注意：以「研究游戏设计/心理学/算法」为名义但实际在聊玩游戏的，也算 game。
2. **offtopic** —— 闲聊和与学习无关的生活话题：
   天气、吃饭、心情、交友、恋爱、相亲、旅游、购物、八卦、牢骚、
   求职抱怨（不含求职的**方法与经验**）、纯问候（「在吗」「有人吗」「你好」）。
3. 内容为空、乱码、纯表情、纯符号、无意义重复。

## 判断示例
- 「今天好烦」「在吗」「中午吃啥」→ offtopic
- 「求生词条在哪刷」→ game
- 「这个英雄强度怎么样」→ game
- 「考研复试怎么准备」→ ok（考试经验）
- 「求推荐学单词的 App」→ ok（学习方法）
- 「向量点积的几何意义」→ ok（数学）
- 「帮我看看这段代码哪里错了」→ ok（计算机）
- 「据说有人靠这个游戏月入过万」→ game

## 输出格式
只输出一行 JSON，不要任何解释、不要 markdown 代码块：
{"verdict":"ok|offtopic|game|unclear","reason":"不超过20字的理由"}

拿不准时给 "unclear"，不要硬猜。"""


# 纯问候、纯水贴：这种不用劳烦模型，直接判 offtopic
_GREETING_WORDS = (
    "在吗", "在么", "有人吗", "有人么", "你好", "您好", "哈喽", "hello", "hi",
    "签到", "打卡", "冒泡", "路过", "顶", "ding", "占楼", "沙发", "板凳",
    "前", "空", "嗯", "哦", "啊", "哈", "喵", "水", "test", "测试",
)


def _is_pure_noise(title, body):
    """整条内容去掉标点空白后，只剩问候、水词或单字重复"""
    import re as _re
    txt = (title + body).strip().lower()
    txt = _re.sub(r"[\s\W_]+", "", txt)
    if not txt:
        return True                       # 全是符号
    if len(txt) > 20:
        return False                      # 太长了，肯定有实质内容
    # 同一个字重复（啊啊啊啊、哈哈哈）
    if len(txt) >= 2 and len(set(txt)) == 1:
        return True
    # 把已知问候/水词整段剔掉，剩下什么都不剩 → 纯水贴
    rest = txt
    for w in sorted(_GREETING_WORDS, key=len, reverse=True):
        rest = rest.replace(w, "")
    if not rest:
        return True
    # 剩下的只是极短的重复（「在吗在吗在吗」）
    if rest and len(rest) <= 2:
        return True
    return False


def _extract_json(text):
    """模型有时会包一层 ```json ``` 或加点前后缀，尽量把它抠出来"""
    if not text:
        return None
    t = text.strip()
    # 去掉代码块围栏
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    # 直接是 JSON
    try:
        v = json.loads(t)
        if isinstance(v, dict):
            return v
    except Exception:
        pass
    # 从文本里找第一个 {...}
    m = re.search(r"\{[^{}]*\}", t, re.S)
    if m:
        try:
            v = json.loads(m.group(0))
            if isinstance(v, dict):
                return v
        except Exception:
            pass
    # 兜底：只靠关键词判断
    low = t.lower()
    for key in (VERDICT_GAME, VERDICT_OFFTOPIC, VERDICT_OK, VERDICT_UNCLEAR):
        if key in low:
            return {"verdict": key, "reason": "文本解析"}
    return None


def review(title, body, kind="帖子", api_key=None, has_media=False):
    """审核一段内容。

    返回 dict:
        allowed  bool      能不能发
        verdict  str       ok / offtopic / game / unclear
        reason   str       给用户看的原因
        skipped  bool      是否因为没配 Key 而跳过（放行）
    """
    title = (title or "").strip()
    body = (body or "").strip()

    # 纯问候 / 纯符号 / 单字重复：本地就判掉，省一次模型调用
    # 例外：带了图片或视频就不算水贴（「看图」这种是正常配图说明）
    if not has_media and _is_pure_noise(title, body):
        return {"allowed": False, "verdict": VERDICT_OFFTOPIC,
                "reason": "本站只讨论学习内容，请不要发问候或水贴。"
                          "有问题就直接把问题写出来，大家才好帮你。",
                "skipped": False}

    # 太短但有实质内容（比如「求推荐教材」）：不值得调模型，放行
    if len(title) + len(body) < 6:
        return {"allowed": True, "verdict": VERDICT_OK, "reason": "", "skipped": True}

    # 带图的短说明：也只做本地判定，不调模型
    if has_media and len(title) + len(body) < 12:
        return {"allowed": True, "verdict": VERDICT_OK, "reason": "", "skipped": True}

    limit = 3000
    if len(body) > limit:
        body = body[:limit] + "\n……（已截断）"

    user = "类型：%s\n标题：%s\n正文：\n%s" % (kind, title, body)
    ok, out, meta = ai.ask(GUARD_PROMPT, user, api_key=api_key,
                           max_tokens=120, temperature=0.0)
    if not ok:
        # 模型不可用时不拦人，记录原因交给后台复核
        return {"allowed": True, "verdict": VERDICT_UNCLEAR,
                "reason": "AI 审核暂不可用（%s），已放行" % out, "skipped": True}

    parsed = _extract_json(out)
    if not parsed:
        return {"allowed": True, "verdict": VERDICT_UNCLEAR,
                "reason": "AI 审核结果无法解析，已放行", "skipped": True}

    verdict = str(parsed.get("verdict") or "").strip().lower()
    reason = str(parsed.get("reason") or "").strip()[:60]
    if verdict not in LABELS:
        verdict = VERDICT_UNCLEAR

    allowed = verdict in (VERDICT_OK, VERDICT_UNCLEAR)

    if not allowed:
        if verdict == VERDICT_GAME:
            msg = "本站只讨论学习内容，这条像是游戏或娱乐话题"
        else:
            msg = "本站只讨论学习内容，这条像是闲聊，跟学习无关"
        if reason:
            msg += "（%s）" % reason
        msg += "。如果确实是学习内容，可以补充更具体的学科背景后重发。"
        return {"allowed": False, "verdict": verdict, "reason": msg, "skipped": False}

    return {"allowed": True, "verdict": verdict, "reason": reason,
            "skipped": False, "model": (meta or {}).get("model", "")}


if __name__ == "__main__":
    import sys
    samples = [
        ("向量点积的几何意义", "把 b 拆成沿 a 方向和垂直方向两部分，点积量的是沿 a 那部分乘 |a|。"),
        ("今天心情不太好", "下雨了，有点烦。"),
        ("求个学习 App 推荐", "背单词用什么软件比较好"),
        ("那个能打怪升级的游戏", "最近在肝，快满级了"),
        ("考研复试怎么准备", "初试过了，想了解复试流程和导师联系时机"),
        ("在吗", "有人吗"),
    ]
    for t, b in samples:
        r = review(t, b)
        flag = "放行" if r["allowed"] else "拒绝"
        print("[%s] %-22s → %-9s %s" % (flag, t[:20], LABELS.get(r["verdict"], r["verdict"]),
                                        r["reason"][:40]))
