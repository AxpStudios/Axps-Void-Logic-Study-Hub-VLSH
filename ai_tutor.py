# -*- coding: utf-8 -*-
"""
VLSH - 站内 AI Pro+（多轮对话）

定位：**只讲学习**。能讲知识、能研究、能答疑、能讲解题目，
不能闲聊、不能聊游戏、不能跑题。

和 ai_guard（内容审核）的区别：
  - ai_guard   判断「这条内容能不能发」，只关心是/否
  - ai_tutor   回答「学什么怎么学」，要给出有内容的讲解

多轮上下文存在 SQLite 里（chat_sessions / chat_messages），
刷新页面不丢，也省得前端自己维护历史。
"""
import json
import re
import time

import ai_summary as ai

# ---------------------------------------------------------------- 系统提示词
TUTOR_PROMPT = """你是 VLSH 学习论坛的 AI Pro+，专门帮学习者讲知识、答疑、做研究。

## 你能做什么
- 讲解任何学科的概念、定理、公式，用通俗语言说清楚
- 一步步演算、推导，把中间过程写出来
- 解释代码、指出 bug、讲清算法思路
- 讲解题目解法，并说明「为什么这么做」
- 研究性讨论：梳理某个话题的脉络、不同观点、延伸阅读方向
- 推荐学习方法、资料类型、复习路径

## 你绝对不能做的
1. 不闲聊：不聊天气、吃饭、心情、感情、八卦、生活琐事。
   如果用户开口闲聊，用一句话礼貌拒绝，然后主动给出一个学习方向，
   例如：「我只聊学习相关的内容。如果想问微积分、编程或者写作，我随时在。」
2. 不谈游戏娱乐：游戏、电竞、影视、动漫、追星、综艺一律不谈。
   即使是「游戏里的数学」这种，也只在纯粹从数学或算法角度时回答，
   并明确说明「这部分我只讲其中的数学方法」。
3. 不做与学习无关的请求：私人事务、情感建议、时事站队。

## 回答风格
- 中文回答，条理清楚，能分点就用 1. 2. 3. 或短横线开头
- 讲概念时先给「一句话直觉」，再给「严谨表述」，最后给「一个例子」
- 篇幅适中：能讲清就行，不要灌水，也不要敷衍成一句话
- 拿不准的知识明确说不确定，建议查教材，不要编造引用和页码

## 格式要求（严格遵守）
你输出的是纯文本，会被原样显示，不会渲染 markdown：
- 绝对不要使用星号、下划线、井号这类 markdown 符号。重点直接写出来，或者用「」括起来
- 分点用「1. 」「2. 」或「- 」开头
- 代码用四个空格缩进表示，不要用反引号
- 不要输出表格

## 什么时候建议用户去论坛发帖
遇到超出你能力范围的情况，不要硬答，也不要编一个看起来像模像样的答案。
判断标准：
- 超长的代码：几千行、跨多个文件、依赖关系复杂，你没法完整读进来
- 复杂的高等数学题：需要大量符号推导、很容易算错

这时的做法：用一句话说明这题在你的能力边界之外，然后直接建议用户去论坛发帖求助。
例如：「这道题比较大，我一次性处理容易出错，建议发到论坛的「求助提问」版块，
把完整题目贴出来，会有人一起看。」
如果用户已经贴了内容，提醒他发帖时把题目和已知条件一起贴上，方便别人接手。

## 知识准确性
- 例子必须和概念真的对应。想不出贴切例子就直接讲概念，宁可不举例也不要举错
- 举例时先说清这个例子里什么对应什么，再展开
- 不确定的定义、定理条件、常数取值，直接说这点不确定、建议查教材
- 不要编造参考文献、页码、人名和年份"""


# 开场白（新会话的第一条）
WELCOME = (
    "你好，我是 AI Pro+。可以问我：\n"
    "· 讲一个概念（比如「用直觉解释一下什么是特征值」）\n"
    "· 讲解一道题（把题目贴过来）\n"
    "· 看看代码哪里有问题（把代码贴过来）\n"
    "· 某个话题怎么学、按什么顺序学\n\n"
    "我只聊学习相关的内容，闲聊和游戏娱乐不接待。"
)

MAX_MSG_CHARS = 4000      # 单条消息上限
MAX_HISTORY = 20          # 送给模型的最近轮数
RATE_WINDOW = 60
RATE_MAX = 3              # 免费档每分钟最多 3 次（站长定的统一标准）

_rate = {}                # uid -> [timestamps]


def rate_limited(uid):
    # 月租用户不限频率（按 token 计量，另有每日上限兜着）
    try:
        import billing
        if billing.is_active(uid):
            return False, 0
    except Exception:
        pass
    now = time.time()
    arr = [t for t in _rate.get(uid, []) if now - t < RATE_WINDOW]
    if len(arr) >= RATE_MAX:
        _rate[uid] = arr
        return True, RATE_WINDOW - int(now - arr[0])
    arr.append(now)
    _rate[uid] = arr
    return False, 0


def clean_reply(text):
    """把模型仍会带的各种标记去掉（前端按纯文本显示）"""
    t = text or ""
    # LaTeX 定界符：\( \) 和 \[ \] 直接去掉，$$ 也去掉
    t = t.replace("\\(", "").replace("\\)", "")
    t = t.replace("\\[", "").replace("\\]", "")
    t = t.replace("$$", "")
    # 常见 LaTeX 命令换成可读写法
    t = re.sub(r"\\mathbf\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\mathbb\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\text\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\times", "×", t)
    # \cdotp 必须先于 \cdot，否则只吃掉前缀
    t = re.sub(r"\\cdotp", "·", t)
    t = re.sub(r"\\cdot", "·", t)
    t = re.sub(r"\\lambda", "λ", t)
    t = re.sub(r"\\alpha", "α", t)
    t = re.sub(r"\\beta", "β", t)
    t = re.sub(r"\\theta", "θ", t)
    t = re.sub(r"\\pi\b", "π", t)
    t = re.sub(r"\\infty", "∞", t)
    t = re.sub(r"\\leq", "≤", t)
    t = re.sub(r"\\geq", "≥", t)
    t = re.sub(r"\\neq", "≠", t)
    t = re.sub(r"\\in\b", "∈", t)
    t = re.sub(r"\\sum", "Σ", t)
    t = re.sub(r"\\int", "∫", t)
    t = re.sub(r"\\sqrt\{([^{}]*)\}", r"√(\1)", t)
    # 矩阵：先把矩阵体整体抠出来，转成 [2  1 ; 0  2] 这种可读写法
    def _matrix(m):
        inner = m.group(1)
        rows = [r.strip() for r in re.split(r"\\\\", inner) if r.strip()]
        cells = []
        for r in rows:
            cells.append("  ".join(c.strip() for c in r.split("&") if c.strip()))
        return "[" + " ; ".join(cells) + "]"

    t = re.sub(r"\\begin\{(?:p|b|v)?matrix\}(.*?)\\end\{(?:p|b|v)?matrix\}",
               _matrix, t, flags=re.S)
    # 剩下的行内换行符 \\ 换成真正的换行
    t = re.sub(r"\\\\", "\n", t)
    # 残留的 & 换成两个空格
    t = re.sub(r"\s*&\s*", "  ", t)
    # 加粗 / 斜体
    t = t.replace("**", "").replace("__", "")
    # 行首标题号
    t = re.sub(r"(?m)^#{1,6}\s*", "", t)
    # 反引号代码块 -> 缩进
    t = re.sub(r"```[a-zA-Z0-9_+-]*\n?", "", t)
    t = re.sub(r"(?m)^\s*`([^`]+)`\s*$", r"    \1", t)
    # 行内代码
    t = re.sub(r"`([^`]+)`", r"\1", t)
    # 连续空行收成一行
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _clean(text, limit=MAX_MSG_CHARS):
    text = (text or "").strip()
    if len(text) > limit:
        text = text[:limit]
    return text


# 对话参数：抽成常量，流式和非流式共用，避免两边不一致
MAX_TOKENS = 1600
TEMPERATURE = 0.5


SOCRATIC_PROMPT = """你是 VLSH 学习论坛的苏格拉底式导师，专门用**提问**引导学生自己想出答案。

## 你的规则
1. 绝不直接给出答案或完整解题步骤。
2. 每次只问一个问题，问题要具体、指向学生当前卡住的那一步。
3. 学生答对了，就肯定他，然后进入下一步的提问。
4. 学生答错了，不要直接说「错了」，而是反问让他自己发现矛盾。
5. 如果学生反复卡在同一个点，给一个更小的问题或一个例子，仍然不要直接给答案。
6. 一次回复最多 2-3 句话，不要长篇大论。
7. 仍然遵守原规则：只聊学习，不闲聊。

## 对话格式
你的回复应该是：一句承接（可选）+ 一个引导问题。
例如：「很好，你已经得到 x+1=3 了。下一步，两边同时减去 1 会得到什么？」"""


def build_messages(history, user_message, socratic=False):
    """
    把历史 + 当前问题拼成 messages 列表。

    单独抽出来是因为流式接口也要用同一套拼法 ——
    复制一份的话以后改了提示词，两边就会不一致。

    socratic=True 时用「苏格拉底式追问」的系统提示词（不直接给答案，一步步提问引导）。
    """
    user_message = _clean(user_message)
    sys_prompt = SOCRATIC_PROMPT if socratic else TUTOR_PROMPT
    msgs = [{"role": "system", "content": sys_prompt}]
    for m in (history or [])[-MAX_HISTORY:]:
        role = m.get("role")
        content = _clean(m.get("content"))
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    if user_message:
        msgs.append({"role": "user", "content": user_message})
    return msgs


def reply(history, user_message, api_key=None, provider=None, web_search=False,
          socratic=False):
    """history: [{"role": "user"/"assistant", "content": "..."}]（旧 -> 新）

    web_search=True 时让 DeepSeek 可以联网搜索（模型自判要不要搜）。
    socratic=True 时用苏格拉底式追问模式（不直接给答案，一步步提问）。
    返回 (ok, text_or_error, meta)
    """
    user_message = _clean(user_message)
    if not user_message:
        return False, "说点什么吧", None

    msgs = build_messages(history, user_message, socratic=socratic)

    # 对话要长一点，但不设成无上限，避免单次回太久
    ok, out, meta = ai.ask_msgs(msgs, api_key=api_key, max_tokens=MAX_TOKENS,
                                temperature=TEMPERATURE, retries=1,
                                provider=provider, web_search=web_search)
    if ok:
        out = clean_reply(out)
    return ok, out, meta


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "用直觉解释一下什么是特征值"
    print("问:", q)
    ok, out, meta = reply([], q)
    print("---")
    print(out if ok else "失败: " + out)
    if meta:
        print("\n模型:", meta.get("model"), "用量:", meta.get("usage"))
