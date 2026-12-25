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
import time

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
    if not isinstance(s, str):
        return ""
    s = s.strip()
    return s[:n]


def _truncate(s, n):
    """截断到 n 个字符，用于喂给模型。"""
    if not isinstance(s, str):
        return ""
    s = s.strip()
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
    return True, {"questions": qs, "model": (meta or {}).get("model", ""),
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")}}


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
    return True, {"text": out, "model": (meta or {}).get("model", ""),
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")}}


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
    return True, {"word": word, "text": out, "model": (meta or {}).get("model", ""),
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")}}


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


def parse_json_retry(system, user, normalize, *, max_tokens, temperature,
                     provider=None, max_retries=1, backoff=0.25):
    """统一 JSON 校验：最多 2 次模型调用（1 次重试），失败返回错误。

    ask_msgs(retries=0) 保证每次调用是一次 HTTP 尝试；退避在重试间隔执行。
    """
    meta = {}
    for attempt in range(max(0, min(1, max_retries)) + 1):
        ok, text, meta = ai.ask_msgs(
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            max_tokens=max_tokens, temperature=temperature,
            retries=0, provider=provider)
        if not ok:
            return False, text
        data = _extract_json(text)
        if isinstance(data, dict):
            parsed, error = normalize(data)
            if error is None:
                parsed["model"] = (meta or {}).get("model", "")
                if meta:
                    parsed["_meta"] = meta
                return True, parsed
            last = str(error)
        else:
            last = "AI 返回的不是有效 JSON"
        if attempt < min(1, max_retries) and backoff > 0:
            time.sleep(backoff)
    return False, last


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
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")},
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
    return True, {"cards": out, "model": (meta or {}).get("model", ""),
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")}}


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
    return True, {"keywords": kws, "model": (meta or {}).get("model", ""),
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")}}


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
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")},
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

    return True, {"ids": out, "model": (meta or {}).get("model", ""),
    "_meta": {k: v for k, v in (meta or {}).items() if k in ("provider", "model", "usage")}}

# ================================================================== 新功能：画像 / 组卷 / 代码报错 / 标签知识点 / 作文批改 / 路线图

# ---------- 1. 学习画像的「解读 + 建议」
PROFILE_REVIEW_SYS = (
    "你是学习教练。给你一个学习者的学习统计（薄弱知识点、遗忘曲线、活跃时段、"
    "常错题型、最近 7 天活跃）。请用 80 字以内给出解读和下一步建议。\n"
    "只基于给的数据，不要编造。严格 JSON：\n"
    "{\"summary\":\"一句解读\",\"next\":[\"建议1\",\"建议2\"]}"
)


def profile_review(stats, provider=None):
    """把本地算好的统计交给模型做解读。返回 (ok, {summary, next} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    # 只喂聚合后的数据（不是原始流水）
    brief = {
        "daily": stats.get("daily", {}),
        "flash_due": stats.get("flash_due", 0),
        "weak_cards": stats.get("weak_cards", [])[:5],
        "wrong_daily": stats.get("wrong_daily", [])[:3],
        "peak_hour": stats.get("peak_hour", -1),
        "wrong_kinds": stats.get("wrong_kinds", [])[:5],
        "focus": stats.get("focus", {}),
        "ai": stats.get("ai", {}),
        "last7": stats.get("last7", []),
    }
    def _normalize(data):
        if not isinstance(data.get("summary"), str) or not data["summary"].strip():
            return None, "AI 返回内容缺少解读"
        nxt = data.get("next") or []
        if isinstance(nxt, str):
            nxt = [nxt]
        return {"summary": _clip(data.get("summary"), 200),
                "next": [_clip(x, 100) for x in nxt if isinstance(x, str) and x.strip()][:4]}, None

    return parse_json_retry(
        PROFILE_REVIEW_SYS, json.dumps(brief, ensure_ascii=False), _normalize,
        max_tokens=300, temperature=0.4, provider=provider)


# ---------- 2. 智能组卷：补题（AI 只补题和排序）
PAPER_SYS = (
    "你是出题助手。给定一批已有题目（题干/选项/答案）和一个知识点，"
    "请只补充 1-3 道同知识点缺少的新题，然后给出排序建议。\n"
    "严格 JSON：{\"questions\":[{\"question\":\"题干\",\"options\":[\"A\",\"B\",\"C\",\"D\"],"
    "\"answer\":0,\"explain\":\"解析\"}]}\n"
    "answer 是正确选项下标（0 开始）。选项不要带字母前缀。"
)


def paper_questions(topic, existing, count=3, level="", provider=None):
    """补题 + 排序：根据已有题，AI 补充新题。返回 (ok, {questions:[...]} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    if not topic:
        return False, "缺少知识点"
    ex_lines = []
    for q in existing[:12]:
        ex_lines.append("- " + str(q.get("question", ""))[:80])
    user = ("知识点：%s\n已有题目：\n%s\n请补充 %d 道同知识点新题，难度：%s"
            % (topic, "\n".join(ex_lines) or "(暂无)", count, level or "中等"))
    def _normalize(data):
        qs = []
        for q in (data.get("questions") or [])[:count] if isinstance(data.get("questions"), list) else []:
            if not isinstance(q, dict):
                continue
            raw_opts = q.get("options")
            if not isinstance(raw_opts, list):
                continue
            opts = [re.sub(r"^[A-Da-d][\.\、\)）:：]\s*", "", o.strip()).strip()
                    for o in raw_opts if isinstance(o, str) and o.strip()][:4]
            if len(opts) < 2 or not isinstance(q.get("question"), str) or not q["question"].strip():
                continue
            try:
                ans = int(q.get("answer", 0))
            except (TypeError, ValueError):
                ans = 0
            if ans < 0 or ans >= len(opts):
                continue
            qs.append({"question": _clip(q.get("question"), 500),
                       "options": opts, "answer": ans,
                       "explain": _clip(q.get("explain"), 400)})
        if not qs:
            return None, "AI 返回内容没有可用的题目"
        return {"questions": qs}, None

    return parse_json_retry(PAPER_SYS, user, _normalize,
                            max_tokens=1600, temperature=0.5, provider=provider)


# ---------- 3. 代码沙盒报错解释
CODE_ERR_SYS = (
    "你是编程助教。给你一段代码和它的运行报错，请分析原因、给出修复建议、"
    "并返回修改后的完整代码。\n"
    "严格 JSON：{\"cause\":\"可能原因\",\"fix\":\"修复建议\",\"code\":\"修改后的完整代码\"}\n"
    "只输出 JSON。code 里用 \\n 换行（JSON 字符串内自然转义）。"
)


def code_error(code, error, lang="js", provider=None):
    """解释代码沙盒里的运行错误。返回 (ok, {cause, fix, code, model} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    code = _clip(code, 6000)
    error = _clip(error, 1000)
    if not code:
        return False, "代码是空的"
    if not error:
        return False, "没有错误信息"
    user = ("语言：%s\n代码：\n" % (lang or "js")) + code + "\n报错：" + error
    def _normalize(data):
        if not all(isinstance(data.get(k), str) and data[k].strip()
                   for k in ("cause", "fix", "code")):
            return None, "AI 返回缺少原因、建议或代码"
        return {"cause": _clip(data["cause"], 500), "fix": _clip(data["fix"], 500),
                "code": _clip(data["code"], 6000)}, None

    return parse_json_retry(CODE_ERR_SYS, user, _normalize,
                            max_tokens=1600, temperature=0.3, provider=provider)


# ---------- 4. 帖子自动标签 + 知识点抽取
TAG_CONCEPT_SYS = (
    "你是学习论坛的内容分析助手。给你一篇帖子的标题和正文，请提取：\n"
    "1. tags：1-5 个标签（短词，不超过 12 字，可带中文）\n"
    "2. concepts：1-6 个知识点（短名称，如「二次函数」「现在进行时」）\n"
    "严格 JSON：{\"tags\":[],\"concepts\":[]}，只输出 JSON。"
)


def post_tags_concepts(title, body, provider=None):
    """从帖子抽标签 + 知识点。返回 (ok, {tags, concepts} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    t = _clip(title, 120)
    b = _truncate(body, 2000)
    if not t and not b:
        return False, "帖子没有内容"
    def _clean_list(xs, n):
        out, seen = [], set()
        if not isinstance(xs, list):
            return out
        for x in xs:
            s = " ".join(x.split()) if isinstance(x, str) else ""
            if 1 < len(s) <= 20 and s.casefold() not in seen:
                seen.add(s.casefold())
                out.append(s)
            if len(out) >= n:
                break
        return out

    def _normalize(data):
        tags = _clean_list(data.get("tags"), 5)
        concepts = _clean_list(data.get("concepts"), 6)
        if "tags" not in data or "concepts" not in data or not concepts:
            return None, "AI 返回内容缺少标签或知识点"
        return {"tags": tags, "concepts": concepts}, None

    ok, parsed = parse_json_retry(TAG_CONCEPT_SYS, "标题：%s\n正文：%s" % (t, b), _normalize,
                                  max_tokens=400, temperature=0.3, provider=provider)
    if not ok:
        return False, parsed
    # 本地关键词匹配：命中已有标签时不重复让模型补这行。
    tags = parsed["tags"]
    if not tags:
        for needle in ("数学", "物理", "化学", "英语", "语文", "Python", "C++", "语法"):
            if needle.lower() in (t + " " + b).lower():
                tags.append(needle)
    parsed["tags"] = tags[:5]
    return True, parsed


# ---------- 5. 作文/答案批改
FEEDBACK_SYS = (
    "你是语文 / 英语作文批改老师。给一段学生文字，从四方面点评：\n"
    "结构、论据、语言、改进版。\n"
    "严格 JSON：{\"structure\":\"结构点评\",\"evidence\":\"论据点评\","
    "\"language\":\"语言点评\",\"improved\":\"改进版（改写全文）\"}\n"
    "只输出 JSON。点评各 60 字以内；improved 不超过原文的 1.5 倍。"
)


def essay_feedback(text, title="", provider=None):
    """批改一段作文/答案。返回 (ok, {structure, evidence, language, improved} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    body = _clip(text, 4000)
    if len(body.strip()) < 20:
        return False, "文字太短（至少 20 字）"
    user = ("题目/要求：%s\n\n原文：\n%s" % (_clip(title, 100), body)) if title else body
    def _normalize(data):
        fields = ("structure", "evidence", "language", "improved")
        if not all(isinstance(data.get(k), str) and data[k].strip() for k in fields):
            return None, "AI 返回内容缺少点评字段"
        return {"structure": _clip(data["structure"], 300),
                "evidence": _clip(data["evidence"], 300),
                "language": _clip(data["language"], 300),
                "improved": _clip(data["improved"], 4000)}, None

    ok, parsed = parse_json_retry(FEEDBACK_SYS, user, _normalize,
                                  max_tokens=2400, temperature=0.4, provider=provider)
    if ok:
        return True, parsed
    return False, parsed


# ---------- 6. 学习路线图
ROADMAP_SYS = (
    "你是学习规划师。给定学习目标和时长，输出 4 周路线图：\n"
    "每周有主题 + 3-5 个任务；每周可关联 0-2 篇站内帖子（只给候选列表里的 id）。\n"
    "严格 JSON：{\"weeks\":[{\"week\":1,\"theme\":\"主题\","
    "\"tasks\":[\"任务1\",\"任务2\"],\"posts\":[\"帖子id\"]}]}\n"
    "只输出 JSON。"
)


def study_roadmap(goal, days=30, candidates=None, provider=None):
    """生成学习路线图。返回 (ok, {weeks:[...]} 或错误)。"""
    if not _ready():
        return False, "AI 功能未启用或没配置 Key"
    goal = _clip(goal, 200)
    if not goal:
        return False, "缺少学习目标"
    try:
        days = max(7, min(120, int(days)))
    except (TypeError, ValueError):
        days = 30
    cand_lines = []
    for c in (candidates or [])[:20]:
        cand_lines.append("- id=%s 标题=%s" % (str(c.get("id", ""))[:40],
                                              str(c.get("title", ""))[:60]))
    user = ("目标：%s\n总时长：%d 天\n站内候选帖子：\n%s"
            % (goal, days, "\n".join(cand_lines) or "(无)"))
    valid_ids = {str(c.get("id", "")) for c in (candidates or [])}

    def _normalize(data):
        raw_weeks = data.get("weeks")
        if not isinstance(raw_weeks, list) or len(raw_weeks) > 6:
            return None, "AI 返回的路线图周数不对"
        weeks = []
        for wi, wk in enumerate(raw_weeks):
            if not isinstance(wk, dict) or not isinstance(wk.get("tasks"), list):
                return None, "AI 返回的路线图结构不对"
            tasks = [_clip(t, 100) for t in wk["tasks"][:6] if isinstance(t, str) and t.strip()]
            if not tasks:
                return None, "AI 返回的路线图缺少任务"
            raw_posts = wk.get("posts") if isinstance(wk.get("posts"), list) else []
            posts = [p for p in raw_posts if isinstance(p, str) and p in valid_ids][:2]
            weeks.append({"week": wi + 1, "theme": _clip(wk.get("theme"), 60),
                          "tasks": tasks, "posts": list(dict.fromkeys(posts))})
        if not weeks:
            return None, "AI 没生成出路线图"
        return {"weeks": weeks}, None

    return parse_json_retry(ROADMAP_SYS, user, _normalize,
                            max_tokens=1800, temperature=0.4, provider=provider)
