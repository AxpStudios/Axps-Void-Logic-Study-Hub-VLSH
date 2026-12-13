# -*- coding: utf-8 -*-
# --- 路径引导（重构时自动插入）---
# 测试已从根目录移到 tests/，但测试里大量用 `os.path.join(HERE, "forum.html")`
# 这种写法。这里把 HERE 重新定义成**仓库根**，
# 覆盖下面原有的 `HERE = dirname(__file__)` —— 原代码一行不用改。
import os as _os
import sys as _sys
HERE = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
_sys.path.insert(0, HERE)                              # colorlog / db / ...
_sys.path.insert(0, _os.path.join(HERE, "tools"))      # testenv
# --- 引导结束 ---
"""
AI 工具接口测试（真实调用智谱 GLM）

覆盖：出题 / 学习卡 / 关键词 / 相关推荐 / 翻译 / 润色
重点验：
  1. 功能真能跑通（不是 mock）
  2. 缓存生效（第二次明显快）
  3. 内容改了指纹变了，缓存失效
  4. 边界：未登录、空内容、超长、帖子不存在
  5. 输出结构合法（题目选项有 answer、卡片有正反面）
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

# 用脚本自身所在目录，别写死本机路径（别人 clone 到哪都能跑）
import colorlog as _cl
_cl.install()
BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []

import accounts as acct   # noqa: E402
import db                 # noqa: E402
import forum as fm        # noqa: E402


def call(method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode("utf-8")), (time.time() - t0) * 1000
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8")), (time.time() - t0) * 1000
        except Exception:
            return e.code, {}, (time.time() - t0) * 1000
    except Exception as e:
        return 0, {"error": str(e)}, (time.time() - t0) * 1000



def call_ai(method, path, body=None, token=None, tries=6, wait=20):
    """
    调 AI 接口，遇到 429 自动重试。

    为什么要这个：智谱服务端有自己的限流（按账号/IP），
    我们看不到它的窗口，等固定时长也可能撞上。
    测试要测「功能对不对」，不是「限流准不准」，
    所以这里退避重试，最多 tries 次。
    """
    last = None
    for i in range(tries):
        st, r, raw = call(method, path, body, token)
        last = (st, r, raw)
        if st != 429:
            return last
        if i + 1 < tries:
            time.sleep(wait)
    return last

def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


S = uuid.uuid4().hex[:6]
NAME = "ait_" + S
st, r, _ = call("POST", "/api/auth/register",
                {"name": NAME, "password": "pw123456",
                 "phone": "13709913002", "handle": "ait" + S})
TOK = r.get("token")
check("注册测试账号", bool(TOK), r)

# 这套测试会连着调很多次 AI 工具。免费档每分钟 3 次，跑到后面必撞 429。
# 开一个月租：月租用户不限频率（按 token 计量），测试才能稳定。
try:
    import billing
    for _k, _v in acct.load_users().items():
        if _v.get("name") == NAME:
            billing.grant(_k, amount=1, note="selftest_ai_tools")
            break
except Exception as _e:
    print("     [i] 开月租失败:", _e)

db.init()
TITLE = "导数的几何意义是什么"
BODY = ("导数是描述函数变化快慢的量。对于函数 y=f(x)，在点 x0 处的导数 f'(x0) "
        "表示曲线在该点切线的斜率。导数为正曲线上升，导数为负曲线下降，"
        "导数为 0 可能有极值。例如 y=x^2，导数是 y'=2x，在 x=1 处切线斜率是 2。")

# 造一篇真实帖子
post, err = fm.create_post("u_aitest", NAME, TITLE, BODY, "math", ["导数"])
pid = (post or {}).get("id") if isinstance(post, dict) else post
check("造出测试帖子", bool(pid), err)

# ============================================================ A. 出题
print("\n--- A. AI 出题 ---")
st, r, ms = call("POST", "/api/ai/quiz", {"id": pid, "count": 2}, TOK)
check("出题成功", r.get("ok"), (st, r.get("error")))
qs = r.get("questions") or []
check("返回了题目", len(qs) >= 1, len(qs))
check("首次不是缓存", r.get("cached") is False, r.get("cached"))
if qs:
    q = qs[0]
    check("题目有题干", bool(q.get("q")), q)
    check("选项至少 2 个", len(q.get("options") or []) >= 2, q.get("options"))
    check("answer 是合法下标",
          0 <= q.get("answer", -1) < len(q.get("options") or []), q.get("answer"))
    check("有解析", bool(q.get("explain")), q.get("explain"))
    # 选项不能带 A. 前缀（前端自己标）
    import re
    has_prefix = any(re.match(r"^\s*[A-D][\.、\)]", o) for o in q.get("options") or [])
    check("选项不带重复字母前缀", not has_prefix, q.get("options"))

t0 = time.time()
st, r2, ms2 = call("POST", "/api/ai/quiz", {"id": pid, "count": 2}, TOK)
check("第二次命中缓存", r2.get("cached") is True, r2.get("cached"))
check("缓存快得多", ms2 < ms * 0.3, "首次 %.0fms, 缓存 %.0fms" % (ms, ms2))
check("缓存内容一致", (r2.get("questions") or []) == qs)

# ============================================================ B. 学习卡
print("\n--- B. AI 学习卡 ---")
st, r, ms = call("POST", "/api/ai/cards", {"id": pid}, TOK)
check("学习卡成功", r.get("ok"), (st, r.get("error")))
cards = r.get("cards") or []
check("有卡片", len(cards) >= 1, len(cards))
if cards:
    check("卡片有正面", bool(cards[0].get("front")), cards[0])
    check("卡片有反面", bool(cards[0].get("back")), cards[0])
    check("卡片不超过 6 张", len(cards) <= 6, len(cards))
st, r, ms = call("POST", "/api/ai/cards", {"id": pid}, TOK)
check("学习卡有缓存", r.get("cached") is True, r.get("cached"))

# ============================================================ C. 关键词
print("\n--- C. AI 关键词 ---")
st, r, _ = call("POST", "/api/ai/keywords", {"id": pid}, TOK)
check("关键词成功", r.get("ok"), (st, r.get("error")))
kws = r.get("keywords") or []
check("有关键词", len(kws) >= 1, kws)
check("关键词不超过 8 个", len(kws) <= 8, len(kws))
check("关键词都不太长", all(len(k) <= 12 for k in kws), kws)

# ============================================================ D. 相关推荐
print("\n--- D. AI 相关推荐 ---")
p2, _ = fm.create_post("u_aitest", NAME, "矩阵的秩怎么求", "矩阵的秩是指矩阵中线性无关的行的最大数目。" * 3, "math", ["矩阵"])
p3, _ = fm.create_post("u_aitest", NAME, "积分与导数的关系", "微积分基本定理说明积分和导数是互逆运算。" * 3, "math", ["积分"])
pid2 = (p2 or {}).get("id") if isinstance(p2, dict) else p2
pid3 = (p3 or {}).get("id") if isinstance(p3, dict) else p3
st, r, _ = call("POST", "/api/ai/related", {"id": pid}, TOK)
check("相关推荐成功", r.get("ok"), (st, r.get("error")))
ids = r.get("ids") or []
check("返回的是 id 数组", isinstance(ids, list), type(ids))
check("不超过 4 篇", len(ids) <= 4, len(ids))
check("推荐里不含自己", pid not in ids, ids)

# ============================================================ E. 翻译
print("\n--- E. AI 翻译 ---")
st, r, _ = call("POST", "/api/ai/translate",
                {"text": "The derivative at a point is the slope of the tangent line."}, TOK)
check("翻译成功", r.get("ok"), (st, r.get("error")))
txt = r.get("text") or ""
check("译文中含中文", any("\u4e00" <= c <= "\u9fff" for c in txt), txt[:80])
check("译文不太短", len(txt) > 40, len(txt))

# ============================================================ F. 润色
print("\n--- F. AI 润色 ---")
st, r, _ = call("POST", "/api/ai/refine",
                {"title": "导数问题", "body": "想问下导数到底啥意思 我看书看不懂 求大佬讲讲 谢谢"}, TOK)
check("润色成功", r.get("ok"), (st, r.get("error")))
check("有润色后标题", bool(r.get("title")), r.get("title"))
check("有润色后正文", bool(r.get("body")), r.get("body"))
check("说明了改了什么", isinstance(r.get("changes"), list), r.get("changes"))

# ============================================================ G. 边界
print("\n--- G. 边界与报错 ---")
st, r, _ = call("POST", "/api/ai/quiz", {"id": pid})
check("未登录被拒", st == 401, st)
st, r, _ = call("POST", "/api/ai/quiz", {"id": "p_nonexistent_xyz"}, TOK)
check("帖子不存在 404", st == 404, st)
st, r, _ = call("POST", "/api/ai/translate", {"text": ""}, TOK)
check("空翻译被拒", not r.get("ok"), r)
st, r, _ = call("POST", "/api/ai/translate", {"text": "a" * 2001}, TOK)
check("超长翻译被拒", not r.get("ok"), r)
st, r, _ = call("POST", "/api/ai/refine", {"title": "x", "body": ""}, TOK)
check("空正文润色被拒", not r.get("ok"), r)

# ============================================================ H. 缓存失效
print("\n--- H. 内容变了缓存失效 ---")
st, r, _ = call("POST", "/api/ai/keywords", {"id": pid}, TOK)
before_kw = r.get("keywords") or []
fm.update_post(pid, "u_aitest", body=BODY + "\n\n补充：二阶导数表示凹凸性。")
st, r, _ = call("POST", "/api/ai/keywords", {"id": pid}, TOK)
check("改内容后不是缓存", r.get("cached") is False, r.get("cached"))
after_kw = r.get("keywords") or []
check("关键词跟着变了", before_kw != after_kw, (before_kw, after_kw))

# 缓存表里确实有记录
conn = db._connect()
n_cache = conn.execute("SELECT COUNT(*) FROM ai_cache WHERE postId=?", (pid,)).fetchone()[0]
check("缓存表有记录", n_cache > 0, n_cache)

# ============================================================ I. 模型
print("\n--- I. 用的是哪个模型 ---")
# 前面几次都是真实调用模型，同功能连点会撞「每分钟 N 次」的限流。
# 这里是测试脚本，等够一个完整窗口再继续。
# 之前只等 11 秒，连跑整套时前面的套件刚把窗口打满，这里必然 429。
# 全量跑时前面的套件可能刚把额度打满，等一个完整窗口（60s）+ 余量。
# 固定 sleep 容易因为执行顺序不同而偶发失败，改成等够一个窗口。
time.sleep(70)
# 这一条最容易偶发 429（前面调用太多），用带重试的版本
st, r, _ = call_ai("POST", "/api/ai/quiz", {"id": pid, "force": True}, TOK)
check("force 绕过缓存", r.get("cached") is False, r.get("cached"))
check("返回了模型名", bool(r.get("model")), r.get("model"))
check("用的是 GLM", "glm" in (r.get("model") or "").lower(), r.get("model"))

# ============================================================ 清理
for p in (pid, pid2, pid3):
    conn.execute("DELETE FROM ai_cache WHERE postId=?", (p,))
    conn.execute("DELETE FROM replies WHERE postId=?", (p,))
    conn.execute("DELETE FROM posts WHERE id=?", (p,))
users = acct.load_users()
for uid, u in list(users.items()):
    if u.get("name") == NAME:
        users.pop(uid)
acct.save_users(users)

# ============================================================ J. 前端
print("\n--- J. 前端 ---")
# 读 forum.html + style.css（CSS 已拆成独立文件）
def READ_PAGE():
    import os as _o
    _root = _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))
    _h = open(_o.path.join(_root, 'forum.html'), encoding='utf-8').read()
    _c = _o.path.join(_root, 'style.css')
    # CSS 必须拼在**最前面**：测试普遍用
    #   CSS = HTML[HTML.find("<style>"):HTML.find("</style>")]
    # 取「第一个 style 块」。forum.html 拆出 CSS 后还留着一个 <style>，
    # 但那是 JS 字符串里的沙盒 iframe 样式。拼在末尾的话 find 拿到的就是那个，
    # 所有样式断言都会失败。
    if _o.path.isfile(_c):
        _h = ('<style>\n' + open(_c, encoding='utf-8').read() + '\n</style>\n') + _h
    return _h

HTML = READ_PAGE()
for tool in ("quiz", "cards", "keywords", "related", "translate"):
    check("前端有 %s 工具" % tool, 'data-tool="%s"' % tool in HTML)
check("有工具箱容器", 'id="aiToolBody"' in HTML)
check("有工具切换栏", "aiToolTabs" in HTML)
check("发帖页有润色按钮", 'id="btnRefine"' in HTML)
check("发帖页有关键词按钮", 'id="btnAutoTags"' in HTML)
check("答题有计分", "updateQuizScore" in HTML)
check("答错时标出正确答案", "reveal" in HTML)
check("学习卡可翻转", "bindCards" in HTML)
check("相关推荐可点击跳转", "bindRelated" in HTML)
check("换帖子会重置工具", "resetAiTools" in HTML)
check("默认 tab 点了也会加载", "same && loaded" in HTML)

# ============================================================ K. 分功能限流
print("\n--- K. 分功能限流 ---")
import ai_summary as _ai
check("有分功能限流函数", hasattr(_ai, "rate_limited_tool"))
check("各功能额度独立", isinstance(_ai.TOOL_RATE_MAX, dict) and
      _ai.TOOL_RATE_MAX.get("quiz") != _ai.TOOL_RATE_MAX.get("related"),
      _ai.TOOL_RATE_MAX)

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
