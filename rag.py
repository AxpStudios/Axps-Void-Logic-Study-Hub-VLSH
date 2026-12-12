# -*- coding: utf-8 -*-
r"""
论坛全局 RAG：检索历史帖子，结合内容回答

流程：
  1. 从用户问题里抽关键词（中文分词不方便，用「字二元组 + 停用词过滤」）
  2. 在 SQLite 里做多路检索，合并打分：
       a. 标题命中（权重最高）
       b. 标签命中
       c. 正文命中
       d. 回复命中（很多解答在评论里）
  3. 取前 N 篇帖子，连同它们的回复一起塞进提示词
  4. 让模型基于这些内容回答，并标注引用了哪几篇

为什么不用向量检索：
  环境离线，装不了 embedding 模型，也没有向量库。
  中文短文本用字二元组 + 加权命中，在几千篇的量级上效果够用，
  而且**完全可控** —— 出了问题能看懂为什么这篇被选中。

为什么要把回复也捞进来：
  实测很多问题的答案不在正文，在楼中楼。
  只取正文会漏掉一半有效信息。
"""
import io
import re

# 中文停用词：这些字组合出来的二元组没有检索价值
STOP_CHARS = set(
    "的了是我你他她它在和与及或就都也很还又但从对到把被让使得给为以于之而其这那"
    "什么怎样如何哪吗呢吧啊呀哦嗯个些点有没不要会能可该应该所以因为但是如果"
    "请问一下我们你们他们自己东西问题可以怎么时候"
)
# 英文/技术词的停用
STOP_WORDS = set(
    "the and for with how what why when where which this that from into your "
    "a an is are was were be been do does did can could should would "
    "怎么 如何 什么 为什么 哪里 可以 需要 现在 目前"
)

MAX_POSTS = 6          # 最多带几篇帖子进上下文
MAX_REPLIES = 4        # 每篇最多带几条回复
MAX_POST_CHARS = 1500  # 单篇正文截断
MAX_REPLY_CHARS = 400
MAX_CONTEXT_CHARS = 9000


def _tokens(text):
    """
    把一段文本拆成检索用的 token。

    中文没有空格分词，用「连续汉字串的二元组」代替：
      「Linux 安装报错」→ linux, 安装, 装报, 报错
    二元组比单字精确（单字「装」会命中「服装」这种无关内容）。

    英文/数字按词切，保留技术词（linux / python / apt）。
    """
    if not text:
        return set()
    text = text.lower()
    toks = set()

    # 英文和数字
    for w in re.findall(r"[a-z][a-z0-9_+#.\-]{1,24}|\d{2,}", text):
        w = w.strip(".-")
        if w and w not in STOP_WORDS and len(w) >= 2:
            toks.add(w)

    # 中文二元组
    for run in re.findall(r"[\u4e00-\u9fa5]{2,}", text):
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            # 两个都是停用字就丢掉
            if bg[0] in STOP_CHARS and bg[1] in STOP_CHARS:
                continue
            toks.add(bg)
    return toks


def _score(tokens, title, body, tags, replies_text):
    """
    给一篇帖子打分。返回 (分数, 命中的词列表)。

    权重设计：
      标题命中 3 分，标签命中 3 分，正文命中 1 分，回复命中 0.6 分
      —— 标题和标签是作者主动标的，最能代表主题。
    """
    t_set = _tokens(title)
    tag_set = _tokens(tags)
    b_set = _tokens(body)
    r_set = _tokens(replies_text)

    score = 0.0
    hits = []
    for tk in tokens:
        s = 0
        if tk in t_set:
            s += 3
        if tk in tag_set:
            s += 3
        if tk in b_set:
            s += 1
        if tk in r_set:
            s += 0.6
        if s:
            score += s
            hits.append(tk)

    # 命中面越广越可能是好结果（只命中一个词的，可能是偶然）
    if hits:
        score *= (1 + len(hits) * 0.08)
    return score, hits


def retrieve(question, limit=MAX_POSTS, db=None):
    """
    检索相关帖子。返回 [{post, replies, score, hits}, ...]，按分数降序。

    没有命中任何关键词时，退化成「最近的帖子」，
    而不是返回空 —— 空结果对模型没帮助，还会让它硬编。
    """
    import db as dbm
    conn = dbm._connect()

    tokens = _tokens(question)
    if not tokens:
        # 问题太短/全是停用词，给最近的帖子
        rows = conn.execute(
            "SELECT * FROM posts ORDER BY updatedAt DESC LIMIT ?", (limit,)).fetchall()
        return [{"post": dict(r), "replies": [], "score": 0, "hits": []}
                for r in rows]

    # 先粗筛：任何 token 出现在标题/正文/标签里
    # 用 OR 拼 LIKE，SQLite 能走全表扫（几千行可接受）
    conds, params = [], []
    for tk in list(tokens)[:24]:
        conds.append("(LOWER(title) LIKE ? OR LOWER(body) LIKE ? "
                     "OR LOWER(tags) LIKE ?)")
        like = "%" + tk + "%"
        params.extend([like, like, like])
    sql = "SELECT * FROM posts WHERE " + " OR ".join(conds) + " LIMIT 300"
    try:
        cand = conn.execute(sql, params).fetchall()
    except Exception:
        cand = []

    # 如果粗筛没结果（可能是大小写/特殊字符问题），退化到最近的帖子
    if not cand:
        cand = conn.execute(
            "SELECT * FROM posts ORDER BY updatedAt DESC LIMIT 50").fetchall()

    scored = []
    for r in cand:
        p = dict(r)
        # 取这篇的回复（很多答案在楼中楼）
        reps = conn.execute(
            "SELECT body FROM replies WHERE postId=? ORDER BY createdAt LIMIT ?",
            (p["id"], MAX_REPLIES)).fetchall()
        reps_text = "\n".join((x["body"] or "") for x in reps)
        sc, hits = _score(tokens, p.get("title", ""), p.get("body", ""),
                          p.get("tags", ""), reps_text)
        scored.append({"post": p, "replies": [x["body"] for x in reps],
                       "score": sc, "hits": hits})

    # 去重：同一篇帖子只留一份
    # （粗筛的 SQL 是 OR 拼接，同一篇可能被多个 token 各匹配一次）
    seen_ids = set()
    uniq = []
    for h in scored:
        pid = h["post"].get("id")
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        uniq.append(h)
    scored = uniq

    scored.sort(key=lambda x: (-x["score"], -(x["post"].get("updatedAt") or 0)))

    # 过滤噪音：只命中一两个通用词（比如「解决」「问题」）的帖子不算相关。
    # 阈值取最高分的一定比例，而不是固定值 ——
    # 高分问题（命中很多词）和低分问题（只命中一个词）尺度不一样。
    if scored:
        top = scored[0]["score"]
        # 至少 2 分（一个标题命中），且不低于最高分的 12%
        floor = max(2.0, top * 0.12)
        scored = [h for h in scored if h["score"] >= floor]

    return scored[:limit]


def build_context(hits, budget=MAX_CONTEXT_CHARS):
    """
    把检索结果拼成给模型看的资料文本。
    返回 (context_text, used_list)。

    used_list 用来在前端展示「参考了这几篇」，让用户能自己点进去核对。
    """
    parts = []
    used = []
    total = 0
    for i, h in enumerate(hits, 1):
        p = h["post"]
        title = (p.get("title") or "").strip()
        body = (p.get("body") or "").strip()
        if len(body) > MAX_POST_CHARS:
            body = body[:MAX_POST_CHARS] + "…"

        block = "【资料 %d】标题：%s\n分类：%s\n内容：%s" % (
            i, title, p.get("category") or "-", body)

        reps = h.get("replies") or []
        if reps:
            rs = []
            for x in reps[:MAX_REPLIES]:
                x = (x or "").strip()
                if len(x) > MAX_REPLY_CHARS:
                    x = x[:MAX_REPLY_CHARS] + "…"
                if x:
                    rs.append("  - " + x)
            if rs:
                block += "\n回复：\n" + "\n".join(rs)

        if total + len(block) > budget:
            break
        parts.append(block)
        total += len(block)
        used.append({
            "id": p.get("id"),
            "title": title,
            "category": p.get("category") or "",
            "score": round(h["score"], 1),
            "hits": h["hits"][:6],
        })

    return "\n\n".join(parts), used


RAG_SYS = (
    "你是 VLSH 学习论坛的站内助手。用户会问一个问题，"
    "下面给你从论坛里检索到的历史帖子作为参考资料。\n\n"
    "回答要求：\n"
    "1. **优先用资料里的内容回答**，不要凭空编造\n"
    "2. 资料里没有的部分，可以补充常识，但要说明「资料里没提到，一般做法是…」\n"
    "3. 回答用简体中文，条理清楚，能用分点就用 1. 2. 3.\n"
    "4. 在回答末尾用「参考：」列出你用到了哪几篇（写标题，不要写编号外的格式）\n"
    "5. 如果资料完全不相关，直接说「论坛里还没有相关讨论」，再给一般性建议\n"
    "6. 控制在 400 字以内，微信和网页里看长文都累\n"
)
