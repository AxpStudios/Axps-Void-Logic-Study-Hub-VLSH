# -*- coding: utf-8 -*-
r"""
VLSH - AI 学习工具集

全部走 ai_summary.ask_msgs，和 AI 摘要共用同一套
  配置（ai_config.json）、限流、重试、多模型回退。

功能：
    quiz(title, body)          出练习题      -> JSON
    translate(text)            中英互译      -> 纯文本
    cards(title, body)         复习卡片      -> JSON 数组
    keywords(title, body)      关键词/标签    -> JSON 数组
    refine(title, body)        润色标题正文   -> JSON
    related(title, body, cands) 相关推荐      -> JSON 数组

设计原则：
  1. 每个函数都返回 (ok, data_or_error)，不抛异常
  2. JSON 一律用 _extract_json 容错解析（模型爱加 ```json 围栏）
  3. 所有输出都过一遍长度/数量上限，防止模型胡来把页面撑爆
"""
import json
import re

import ai_summary as ai

# ------------------------------------------------------------------ 限额
QUIZ_MAX_Q = 5          # 最多几道题
QUIZ_MAX_OPTS = 4       # 选择题几个选项
CARDS_MAX = 6           # 最多几张卡片
KEYWORDS_MAX = 8        # 最多几个关键词
RELATED_MAX = 4         # 最多推荐几篇
TEXT_IN_MAX = 4000      # 喂给模型的正文上限
TRANSLATE_MAX = 2000    # 翻译文本上限


# ------------------------------------------------------------------ 内部工具
def _extract_json(text):
    """
    从模型输出里抠出 JSON。

    模型常见毛病：
      - 包在 ```json ... ``` 里
      - 前后加一句「好的，这是结果：」
      - 用中文引号
    这里统一处理。
    """
    if not text:
        return None
    t = text.strip()

    # 去 markdown 围栏
    m = re.search(r"```(?:json)?\s*(.+?)\s*```", t, re.S)
    if m:
        t = m.group(1).strip()

    # 直接尝试
    for cand in (t,):
        try:
            return json.loads(cand)
        except Exception:
            pass

    # ---- 先整体修一次坏括号再解析
    #
    # 为什么放在「按 { 或 [ 抠片段」之前：
    #   模型坏输出 {"plan":[{...}],{...}],{...}]}
    #   如果先按 [ 抠片段，会得到 [{...}],{...}],{...}]   —— 丢掉外层 {"plan":
    #   所以必须先修整段，再尝试。
    fixed_full = _fix_stray_bracket(t)
    if fixed_full != t:
        for cand in (fixed_full, _fix_cjk_quotes(fixed_full)):
            try:
                return json.loads(cand)
            except Exception:
                pass

    # 从第一个 { 或 [ 到最后一个 } 或 ]
    for open_c, close_c in (("{", "}"), ("[", "]")):
        i, j = t.find(open_c), t.rfind(close_c)
        if i >= 0 and j > i:
            frag = t[i:j + 1]
            # 去掉尾逗号
            frag = re.sub(r",\s*([}\]])", r"\1", frag)
            try:
                return json.loads(frag)
            except Exception:
                pass

            # 模型常在字符串**内部**写中文引号（比如 notes 里说「把“A”改成“B”」），
            # 这会把 JSON 字符串提前截断。
            # 处理：把字符串里的中文引号换成安全的白名单字符。
            fixed = _fix_cjk_quotes(frag)
            try:
                return json.loads(fixed)
            except Exception:
                pass

            # 最后再试一次：整体把中文引号换成英文
            try:
                return json.loads(frag.replace("“", '"').replace("”", '"'))
            except Exception:
                pass

            # 模型还有一种坏法：数组元素之间多塞一个 "] ,"
            # 例如 {"plan":[{...}],{...}],{...}]}
            # 它把「元素分隔」和「数组结束」搞混了。
            # 实测排 5 天计划时出现过，导致整个计划解析失败。
            broken = _fix_stray_bracket(frag)
            if broken != frag:
                try:
                    return json.loads(broken)
                except Exception:
                    pass
                try:
                    return json.loads(_fix_cjk_quotes(broken))
                except Exception:
                    pass
    return None


def _fix_stray_bracket(s):
    """
    修模型输出里「数组元素被多余的 ] 隔开」的坏结构。

    坏：
        {"plan":[{...}],{...}],{...}]}      ← 元素之间多一个 ]
        {"plan":[{...},{...},{...数组闭合  ← 最后一个对象没闭合
    好：
        {"plan":[{...},{...},{...}]}

    为什么不用「逐字符替换」：
      这类坏法有好几种变体（多 ], 漏 }, 二者混合），
      逐字符改容易顾此失彼 —— 实测我前两版都改出了新 bug。

    改用「重新拼装」：
      1. 找到所有顶层对象的 [ 起止位置（按括号深度扫描）
      2. 把每个对象单独抠出来验证能否解析
      3. 能解析的重新拼成 [{...},{...}]
      4. 再把外围的 "键名" : 补上

    这样无论中间有多少个多余的 ], ��个漏写 }，结果都是干净的。
    """
    import json as _json

    # ---- 1. 找第一个 [ 的位置
    lb = s.find("[")
    if lb < 0:
        return s

    # ---- 2. 扫描出所有「顶层对象」的原文
    objs = []
    depth = 0
    obj_start = -1
    in_str = False
    esc = False
    i = lb
    n = len(s)
    while i < n:
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == chr(34):
                in_str = False
            i += 1
            continue
        if ch == chr(34):
            in_str = True
            i += 1
            continue
        if ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and obj_start >= 0:
                frag = s[obj_start:i + 1]
                try:
                    _json.loads(frag)
                    objs.append(frag)
                except Exception:
                    pass
                obj_start = -1
        i += 1

    if not objs:
        return s

    # ---- 3. 用干净的对象重新拼
    clean_arr = "[" + ",".join(objs) + "]"

    # ---- 4. 外围：找到 [ 之前的 "键名" :
    head = s[:lb]
    # 结尾从 clean_arr 之后接第一个 } 之前的部分（通常没有）
    return head + clean_arr + "}"


def _fix_cjk_quotes(s):
    """
    只在 JSON 字符串**内部**替换中文引号，避免破坏结构。

    做法：逐字符扫描，跟踪当前是否在字符串里（注意转义）。
    字符串内部的中文引号替换成「」以外的占位，保证不截断。
    """
    out = []
    in_str = False
    esc = False
    for ch in s:
        if esc:
            out.append(ch)
            esc = False
            continue
        if ch == "\\":
            out.append(ch)
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if in_str and ch in ("“", "”"):
            # 用全角左/右单引号替换，语义上还是引号，但不会破坏 JSON
            out.append("「" if ch == "“" else "」")
            continue
        out.append(ch)
    return "".join(out)


def _clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n]


def _truncate(s, n):
    """截断到 n 个字符，用于喂给模型。"""
    s = (s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def _ready():
    return ai.load_config().get("enabled") and ai.is_configured()


# ------------------------------------------------------------------ 出题
QUIZ_SYS = (
    "你是学习网站的出题助手。根据用户给的帖子内容出练习题。\n"
    "要求：\n"
    "1. 只出能直接从材料里判断答案的题，不要凭空编造材料外的知识\n"
    "2. 概念题优先，避免脑筋急转弯\n"
    "3. 选择题必须 4 个选项且只有一个正确\n"
    "4. 解析要说明为什么对、为什么错，50 字以内\n"
    "5. 严格输出 JSON，不要任何多余文字\n"
    "格式：{\"questions\":[{\"q\":\"题干\",\"options\":[\"A项\",\"B项\",\"C项\",\"D项\"],"
    "\"answer\":0,\"explain\":\"解析\"}]}\n"
    "answer 是正确选项的下标（0 开始）。"
)


def quiz(title, body, count=3, provider=None):
    """出练习题。返回 (ok, {questions:[...]} 或错误串)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    count = max(1, min(int(count or 3), QUIZ_MAX_Q))
    content = "标题：%s\n\n正文：%s" % (_clip(title, 120), _truncate(body, TEXT_IN_MAX))

    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": QUIZ_SYS},
         {"role": "user", "content": "出 %d 道题。\n\n%s" % (count, content)}],
        max_tokens=1200, temperature=0.4,
        provider=provider,
    )
    if not ok:
        return False, text

    data = _extract_json(text)
    if not isinstance(data, dict):
        return False, "AI 返回的不是有效 JSON"

    qs = []
    for item in (data.get("questions") or [])[:QUIZ_MAX_Q]:
        if not isinstance(item, dict):
            continue
        q = _clip(item.get("q"), 300)
        opts = []
        for o in (item.get("options") or []):
            o = _clip(o, 160)
            if not o:
                continue
            # 模型常自作主张加 "A. " / "A、" / "(A)" 前缀，
            # 前端会自己标 A/B/C/D，这里去掉避免出现 "A. A. 选项"
            # 只在「字母后面跟着明确的分隔符」时才算前缀：
            #   "A. xxx"  "B、xxx"  "(C) xxx"  "D) xxx"  "A: xxx"
            # 不能把 "D 周期性" 这种字母开头的正常选项误伤
            o = re.sub(
                r"^\s*(?:[\(（]\s*[A-Da-d]\s*[\)）]|[A-Da-d]\s*[\.,、:：\)）])\s*",
                "", o)
            opts.append(o.strip())
        opts = [o for o in opts if o]
        if not q or len(opts) < 2:
            continue
        opts = opts[:QUIZ_MAX_OPTS]
        try:
            ans = int(item.get("answer", 0))
        except Exception:
            ans = 0
        if ans < 0 or ans >= len(opts):
            ans = 0
        qs.append({
            "q": q,
            "options": opts,
            "answer": ans,
            "explain": _clip(item.get("explain"), 300),
        })

    if not qs:
        return False, "AI 没生成出有效的题目"
    return True, {"questions": qs, "model": (meta or {}).get("model", "")}


# ------------------------------------------------------------------ 翻译
TRANS_SYS = (
    "你是翻译助手，服务对象是学英语的中国学生。\n"
    "规则：\n"
    "1. 英文译成中文，中文译成英文，自动判断方向\n"
    "2. 英文句子要先给出流畅的译文\n"
    "3. 然后拆解关键语法点（主谓宾、从句、时态），用 - 开头的列表\n"
    "4. 列出 3-5 个值得记的生词，格式：单词 词性 释义\n"
    "5. 用纯文本，不要 markdown 标题，不要代码块"
)


def translate(text, provider=None, direction="auto"):
    """翻译 + 语法讲解。返回 (ok, text 或错误)。

    direction: auto（自动判断）/ en2zh（英文→中文）/ zh2en（中文→英文）。
    """
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    text = _clip(text, TRANSLATE_MAX)
    if not text:
        return False, "没有要翻译的内容"

    sys_prompt = TRANS_SYS
    if direction == "en2zh":
        sys_prompt = ("【本次翻译方向】把用户给出的内容译成中文（若原文已是中文，保持中文）。"
                      "这条优先级高于下面的自动判断规则。\n\n") + sys_prompt
    elif direction == "zh2en":
        sys_prompt = ("【本次翻译方向】把用户给出的内容译成英文（若原文已是英文，保持英文）。"
                      "这条优先级高于下面的自动判断规则。\n\n") + sys_prompt

    ok, out, meta = ai.ask_msgs(
        [{"role": "system", "content": sys_prompt},
         {"role": "user", "content": text}],
        max_tokens=900, temperature=0.3,
        provider=provider,
    )
    if not ok:
        return False, out
    return True, {"text": out, "model": (meta or {}).get("model", "")}


# ------------------------------------------------------------------ 查词
DICT_SYS = (
    "你是英语词典助手，服务对象是中国学生。\n"
    "用户会给你一个英文单词、短语或少量文字，你要按下面的格式回答：\n"
    "1. 先给出这个词的中文释义（若有多个词性，分行列出，如 n. ... / v. ...）\n"
    "2. 音标（IPA）\n"
    "3. 2-3 个例句，每个例句后给中文翻译\n"
    "4. 常见搭配或短语（如有）\n"
    "5. 近义词/反义词（如有）\n"
    "6. 记忆提示：词根词缀或联想记忆\n"
    "规则：\n"
    "- 只查用户给的那个词，不要跑题\n"
    "- 如果用户给的是一段话而不是单词，先说明并在能查的前提下给出关键词的释义\n"
    "- 用纯文本输出，不要 markdown 标题，不要代码块\n"
    "- 中文作答"
)

DICT_MAX = 200  # 一次最多查多少个字符


def dict_lookup(word, provider=None):
    """查单词/短语。返回 (ok, {word, text, model} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    word = _clip(word, DICT_MAX)
    if not word:
        return False, "没有要查的词"

    ok, out, meta = ai.ask_msgs(
        [{"role": "system", "content": DICT_SYS},
         {"role": "user", "content": word}],
        max_tokens=700, temperature=0.3,
        provider=provider,
    )
    if not ok:
        return False, out
    return True, {"word": word, "text": out, "model": (meta or {}).get("model", "")}


# ------------------------------------------------------------------ 单词例句
WORD_EX_SYS = (
    "你是语言学习助手，服务对象是学英语 / 日语的学生。\n"
    "用户会给你一个单词，请输出它的学习资料，严格用 JSON：\n"
    "{\"example\":\"一个例句\",\"example_trans\":\"例句的中文翻译\","
    "\"pos\":\"词性\",\"synonyms\":[\"近义词1\",\"近义词2\"]}\n"
    "如果是日语词，再加两个字段：\n"
    "\"kana\":\"假名\",\"romaji\":\"罗马音\"\n"
    "规则：\n"
    "1. 例句要自然、体现这个词的常见用法\n"
    "2. 只输出 JSON，不要多余文字\n"
    "3. 不确定的字段填空字符串或空数组"
)


def word_example(word, lang="en", provider=None):
    """给单词生成例句 / 词性 / 近义词（日语带假名罗马音）。
    返回 (ok, dict 或错误)。lang: 'en' 或 'ja'。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    w = _clip(word, 80)
    if not w:
        return False, "没有单词"
    user = w + ("\n（这是一个日语词）" if lang == "ja" else "")
    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": WORD_EX_SYS},
         {"role": "user", "content": user}],
        max_tokens=400, temperature=0.4, provider=provider)
    if not ok:
        return False, text
    data = _extract_json(text)
    if not isinstance(data, dict):
        return False, "AI 返回的不是有效 JSON"
    out = {
        "example": _clip(data.get("example"), 300),
        "example_trans": _clip(data.get("example_trans"), 200),
        "pos": _clip(data.get("pos"), 40),
        "synonyms": [str(x) for x in (data.get("synonyms") or [])][:5],
    }
    if lang == "ja":
        out["kana"] = _clip(data.get("kana"), 40)
        out["romaji"] = _clip(data.get("romaji"), 60)
    return True, out


# ------------------------------------------------------------------ 变式题
VARIANT_SYS = (
    "你是出题助手。用户给你一道错题（题干+答案/解析），请围绕同一个知识点"
    "生成 1 道变式题，换一个问法或换个数值，不能照抄原题。\n"
    "规则：\n"
    "1. 只考原题同一个知识点，难度相当\n"
    "2. 4 个选项，只有一个正确\n"
    "3. 选项内容不要带 A./B. 之类字母前缀\n"
    "4. 严格输出 JSON，不要多余文字\n"
    "格式：{\"question\":\"题干\",\"options\":[\"A项\",\"B项\",\"C项\",\"D项\"],"
    "\"answer\":0,\"explain\":\"解析\"}\n"
    "answer 是正确选项的下标（0 开始）。"
)


def variant(question, answer_hint="", provider=None):
    """按错题生成一道变式题。返回 (ok, {question, options, answer, explain} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    q = _clip(question, 1000)
    if not q:
        return False, "原题是空的"
    hint = _clip(answer_hint, 500)
    user = "原题：%s\n%s" % (q, ("原题答案/解析：%s" % hint) if hint else "")

    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": VARIANT_SYS},
         {"role": "user", "content": user}],
        max_tokens=900, temperature=0.4,
        provider=provider,
    )
    if not ok:
        return False, text
    data = _extract_json(text)
    if not isinstance(data, dict):
        return False, "AI 返回的不是有效 JSON"
    def _strip_opt(x):
        # 模型有时会给选项加「A. 」「A、」前缀，前端会再拼一次字母，去掉免得重复
        t = str(x).strip()
        return re.sub(r"^[A-Da-d][\.\、\)）:：]\s*", "", t).strip()
    opts = [_strip_opt(o) for o in (data.get("options") or [])
            if str(o).strip()][:4]
    if len(opts) < 2:
        return False, "选项少于 2 个"
    try:
        ans = int(data.get("answer", 0))
    except (TypeError, ValueError):
        ans = 0
    if ans < 0 or ans >= len(opts):
        ans = 0
    return True, {
        "question": _clip(data.get("question"), 500),
        "options": opts,
        "answer": ans,
        "explain": _clip(data.get("explain"), 500),
        "model": (meta or {}).get("model", ""),
    }


# ------------------------------------------------------------------ 学习卡
CARDS_SYS = (
    "你是学习助手，把帖子内容提炼成便于复习的记忆卡片。\n"
    "要求：\n"
    "1. 每张卡片：正面是一个问题或概念名，反面是一句话答案（60 字以内）\n"
    "2. 只提炼材料里有的内容，不要加料\n"
    "3. 覆盖全文要点，不要只看开头\n"
    "4. 严格输出 JSON，不要多余文字\n"
    "格式：{\"cards\":[{\"front\":\"正面\",\"back\":\"反面\"}]}"
)


def cards(title, body, provider=None):
    """复习卡片。返回 (ok, {cards:[...]} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    content = "标题：%s\n\n正文：%s" % (_clip(title, 120), _truncate(body, TEXT_IN_MAX))

    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": CARDS_SYS},
         {"role": "user", "content": "最多 %d 张。\n\n%s" % (CARDS_MAX, content)}],
        max_tokens=1000, temperature=0.3,
        provider=provider,
    )
    if not ok:
        return False, text

    data = _extract_json(text)
    if not isinstance(data, dict):
        return False, "AI 返回的不是有效 JSON"

    out = []
    for c in (data.get("cards") or [])[:CARDS_MAX]:
        if not isinstance(c, dict):
            continue
        f = _clip(c.get("front"), 120)
        b = _clip(c.get("back"), 300)
        if f and b:
            out.append({"front": f, "back": b})

    if not out:
        return False, "AI 没生成出有效的卡片"
    return True, {"cards": out, "model": (meta or {}).get("model", "")}


# ------------------------------------------------------------------ 关键词
KW_SYS = (
    "你是内容标注助手。从帖子中提取可用于检索和分类的关键词。\n"
    "要求：\n"
    "1. 只提取帖子里确实出现的主题词，不要发散\n"
    "2. 每个词 2-6 个字，优先学科术语\n"
    "3. 去掉「什么」「怎么」「问题」这类无意义词\n"
    "4. 严格输出 JSON：{\"keywords\":[\"词1\",\"词2\"]}"
)


def keywords(title, body, provider=None):
    """关键词提取。返回 (ok, {keywords:[...]} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    content = "标题：%s\n\n正文：%s" % (_clip(title, 120), _truncate(body, TEXT_IN_MAX))

    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": KW_SYS},
         {"role": "user", "content": "最多 %d 个。\n\n%s" % (KEYWORDS_MAX, content)}],
        max_tokens=400, temperature=0.2,
        provider=provider,
    )
    if not ok:
        return False, text

    data = _extract_json(text)
    kws = []
    if isinstance(data, dict):
        raw = data.get("keywords") or []
    elif isinstance(data, list):
        raw = data
    else:
        raw = []

    seen = set()
    for w in raw:
        w = _clip(str(w), 20).strip("#＃ ")
        if not w or len(w) > 12:
            continue
        low = w.lower()
        if low in seen:
            continue
        seen.add(low)
        kws.append(w)
        if len(kws) >= KEYWORDS_MAX:
            break

    if not kws:
        return False, "AI 没提取出关键词"
    return True, {"keywords": kws, "model": (meta or {}).get("model", "")}


# ------------------------------------------------------------------ 润色
REFINE_SYS = (
    "你是学习论坛的写作助手，帮学生把帖子整理得更清楚。\n"
    "要求：\n"
    "1. 保留作者原意和全部信息，不要删减事实\n"
    "2. 标题要具体（说明是哪门课的什么问题），不超过 30 字\n"
    "3. 正文分段，必要的步骤用 1. 2. 3.\n"
    "4. 改正错别字和病句，但不要改变语气\n"
    "5. 不要添加原文没有的内容\n"
    "6. 严格输出 JSON：{\"title\":\"新标题\",\"body\":\"新正文\","
    "\"changes\":[\"改了什么\"]}"
)


def refine(title, body, provider=None):
    """润色标题和正文。返回 (ok, {title, body, changes} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    content = "原标题：%s\n\n原正文：%s" % (_clip(title, 120), _truncate(body, TEXT_IN_MAX))

    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": REFINE_SYS},
         {"role": "user", "content": content}],
        max_tokens=1400, temperature=0.4,
        provider=provider,
    )
    if not ok:
        return False, text

    data = _extract_json(text)
    if not isinstance(data, dict):
        return False, "AI 返回的不是有效 JSON"

    nt = _clip(data.get("title"), 60)
    nb = (data.get("body") or "").strip()
    if not nt or not nb:
        return False, "AI 没返回有效的润色结果"

    changes = []
    for c in (data.get("changes") or [])[:6]:
        c = _clip(str(c), 80)
        if c:
            changes.append(c)

    return True, {
        "title": nt,
        "body": nb[:8000],
        "changes": changes,
        "model": (meta or {}).get("model", ""),
    }


# ------------------------------------------------------------------ 相关推荐
REL_SYS = (
    "你是内容推荐助手。给定一篇帖子，从候选列表里挑出最相关的几篇。\n"
    "要求：\n"
    "1. 只从候选列表里挑，不要编造\n"
    "2. 按相关度从高到低排\n"
    "3. 学科相同、话题接近的才算相关；只是都在「学习」不算\n"
    "4. 宁可少给也别硬凑，没有相关的就返回空数组\n"
    "5. 严格输出 JSON：{\"ids\":[\"候选id1\",\"候选id2\"]}"
)


def related(title, body, candidates, provider=None):
    """
    相关推荐。

    candidates: [{"id":..., "title":..., "category":...}, ...]
    返回 (ok, {ids:[...]} 或错误)。
    """
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    if not candidates:
        return True, {"ids": [], "model": ""}

    cand_lines = []
    for c in candidates[:24]:
        cand_lines.append("- id=%s | 标题：%s | 分类：%s" % (
            c.get("id"), _clip(c.get("title"), 60), c.get("category", "")))

    prompt = ("当前帖子：\n标题：%s\n正文：%s\n\n候选列表：\n%s"
              % (_clip(title, 120), _truncate(body, 1500), "\n".join(cand_lines)))

    ok, text, meta = ai.ask_msgs(
        [{"role": "system", "content": REL_SYS},
         {"role": "user", "content": prompt}],
        max_tokens=300, temperature=0.2,
        provider=provider,
    )
    if not ok:
        return False, text

    data = _extract_json(text)
    ids = []
    if isinstance(data, dict):
        ids = data.get("ids") or []
    elif isinstance(data, list):
        ids = data

    # 只保留确实在候选里的 id
    valid = {c.get("id") for c in candidates}
    out = []
    for i in ids:
        i = str(i).strip()
        if i in valid and i not in out:
            out.append(i)
        if len(out) >= RELATED_MAX:
            break

    return True, {"ids": out, "model": (meta or {}).get("model", "")}
