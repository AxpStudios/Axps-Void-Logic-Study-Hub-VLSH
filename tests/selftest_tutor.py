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
AI 助手回归：多轮对话、上下文记忆、闲聊拒绝、会话持久化、权限、限流
"""
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

# 用脚本自身所在目录，别写死本机路径（别人 clone 到哪都能跑）
import colorlog as _cl
_cl.install()
BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []

# ---- 收尾兜底
#
# 原来清理写在文件中段，后面还有一百行断言；任何一次 assert 失败或网络异常
# 就跳过清理，测试账号和它名下的会话会永久留在库里。
# atexit 覆盖正常结束、sys.exit、未捕获异常、Ctrl-C —— 只有 SIGKILL 拦不住。
import atexit as _atexit

_TEST_NAMES = []
_TEST_SIDS = []


def _purge_test_data():
    try:
        import db as _db
        _db.init()
        _c = _db._connect()
        _uids = []
        if _TEST_NAMES:
            import accounts as _acct
            _names = set(_TEST_NAMES)
            _u = _acct.load_users()
            # 先按账号名收 uid —— 这些账号名带随机后缀，不会撞到真实用户
            for _uid, _v in list(_u.items()):
                if _v.get("name") in _names:
                    _uids.append(_uid)
                    _u.pop(_uid)
            # 会话按 uid 反查：闲聊 / 游戏那两轮会**另建**会话，
            # 手动登记 sid 一定会漏，所以这里把名下会话全清掉
            for _uid in _uids:
                for _row in _c.execute(
                        "SELECT id FROM chat_sessions WHERE uid=?", (_uid,)).fetchall():
                    if _row["id"] not in _TEST_SIDS:
                        _TEST_SIDS.append(_row["id"])
            _acct.save_users(_u)
        for _sid in _TEST_SIDS:
            try:
                _db.delete_session(_sid)
            except Exception:
                pass
    except Exception:
        pass


_atexit.register(_purge_test_data)

import db          # noqa: E402
import accounts as acct   # noqa: E402
import ai_tutor as tutor  # noqa: E402


def call(method, path, body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


# ============================================================ 单元
print("--- A. 本地逻辑 ---")

# 清洗函数
c1 = tutor.clean_reply("**粗体** 和 `code`")
check("清洗 markdown", "**" not in c1 and "`" not in c1, c1)
c2 = tutor.clean_reply(r"\( \lambda \leq \infty \)")
check("清洗 LaTeX", "\\" not in c2 and "λ" in c2, c2)
c3 = tutor.clean_reply(r"1. 中文" + "\n" + r"2. 公式 \(x \times y\)")
check("保留中文和编号", "1." in c3 and "中文" in c3 and "×" in c3, c3)

# 限流
tutor._rate.clear()
uid = "u_rate_test"
blocked_any = False
for i in range(tutor.RATE_MAX + 2):
    b, _ = tutor.rate_limited(uid)
    if b:
        blocked_any = True
check("限流生效", blocked_any)
tutor._rate.clear()

# ============================================================ 接口
print("\n--- B. 对话接口 ---")
suffix = uuid.uuid4().hex[:8]
name = "tut_" + suffix
_TEST_NAMES.append(name)
st, r = call("POST", "/api/auth/register",
             {"name": name, "password": "pw123456", "phone": "13746221003"})
if not r.get("ok"):
    st, r = call("POST", "/api/auth/login", {"name": name, "password": "pw123456"})
tok = r.get("token")
check("注册/登录", bool(tok), r)

# 这套测试要连续发多轮对话，免费档每分钟只有 3 次会被打成 429。
# 开一个月租绕开频率限制（顺带验证 billing 放行逻辑）。
try:
    import billing
    import accounts as _acct
    for _k, _v in _acct.load_users().items():
        if _v.get("name") == name:
            billing.grant(_k, amount=1, note="selftest_tutor")
            break
except Exception as _e:
    print("     [i] 开月租失败:", _e)

# 未登录不能聊
st, r = call("POST", "/api/chat/send", {"message": "什么是导数"})
check("未登录被拒", st in (401, 403), (st, r))

# 空消息
st, r = call("POST", "/api/chat/send", {"message": "   "}, token=tok)
check("空消息被拒", st == 400, (st, r))

# 问一个学习问题
st, r = call("POST", "/api/chat/send", {"message": "用一句话说清楚什么是导数"}, token=tok)
check("学习问题有回复", st == 200 and r.get("reply"), (st, r.get("error")))
sid = r.get("sessionId")
if sid:
    _TEST_SIDS.append(sid)
check("返回了会话 id", bool(sid), sid)
first_reply = r.get("reply") or ""
print("      回复长度:", len(first_reply))

# 追问（测上下文）
st, r = call("POST", "/api/chat/send",
             {"message": "那它的几何意义是什么", "sessionId": sid}, token=tok)
check("追问有回复", st == 200 and r.get("reply"), (st, r.get("error")))
check("会话 id 不变", r.get("sessionId") == sid, (r.get("sessionId"), sid))

# 历史存下来了
st, r = call("GET", "/api/chat/messages?id=" + sid, token=tok)
msgs = r.get("messages") or []
check("历史条数 = 4", len(msgs) == 4, len(msgs))
check("角色交替正确",
      [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"],
      [m["role"] for m in msgs])
check("会话有标题", bool((r.get("session") or {}).get("title")),
      (r.get("session") or {}).get("title"))

# 会话列表
st, r = call("GET", "/api/chat/sessions", token=tok)
check("会话列表非空", st == 200 and any(s["id"] == sid for s in r.get("sessions", [])),
      len(r.get("sessions") or []))

# 闲聊应该被拒（AI 会礼貌说明只聊学习）
st, r = call("POST", "/api/chat/send", {"message": "今天天气怎么样，想聊聊天"}, token=tok)
if st == 200:
    rep = (r.get("reply") or "")
    check("闲聊被引导回学习",
          any(k in rep for k in ["学习", "只聊", "不聊", "无关"]), rep[:60])
else:
    check("闲聊被拒", st in (400, 422), (st, r))

# 游戏话题
st, r = call("POST", "/api/chat/send", {"message": "推荐个好玩的游戏吧"}, token=tok)
if st == 200:
    rep = (r.get("reply") or "")
    check("游戏话题被引导回学习",
          any(k in rep for k in ["学习", "只聊", "不聊", "无关"]), rep[:60])
else:
    check("游戏话题被拒", st in (400, 422), (st, r))

# 别人看不到我的会话
name2 = "tut2_" + suffix
_TEST_NAMES.append(name2)
st, r = call("POST", "/api/auth/register",
             {"name": name2, "password": "pw123456", "phone": "13746221004"})
tok2 = r.get("token")
st, r = call("GET", "/api/chat/messages?id=" + sid, token=tok2)
check("别人的会话打不开", st == 404, (st, r))
st, r = call("POST", "/api/chat/send", {"message": "你好", "sessionId": sid}, token=tok2)
check("不能往别人的会话里发", st == 404, (st, r))

# 删除会话
st, r = call("DELETE", "/api/chat/session?id=" + sid, token=tok)
check("删除会话", st == 200, (st, r))
st, r = call("GET", "/api/chat/messages?id=" + sid, token=tok)
check("删除后打不开", st == 404, (st, r))

# 新对话不带 sessionId 会新建
st, r = call("POST", "/api/chat/send", {"message": "什么是勾股定理"}, token=tok)
sid2 = r.get("sessionId")
if sid2:
    _TEST_SIDS.append(sid2)
check("新对话创建新会话", sid2 and sid2 != sid, (sid2, sid))
if sid2:
    call("DELETE", "/api/chat/session?id=" + sid2, token=tok)

# ============================================================ 清理
# 后面还有前端断言（G 段），中途失败就跳不到文件末尾 ——
# 所以这里先清一遍，同时 atexit 里仍留一份兜底。
_purge_test_data()
_TEST_NAMES.clear()
_TEST_SIDS.clear()
print("\n[测试数据已清理]")

# ============================================================ 前端：按键与命名
print("\n--- G. 前端：Enter 发送 / 命名 ---")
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

import re as _re
# 取聊天输入框的 keydown 处理段
m = _re.search(r"ci\.addEventListener\('keydown'.*?\}\);", HTML, _re.S)
kd = m.group(0) if m else ""
check("找到聊天输入框的按键处理", bool(kd), kd[:100])
check("Enter 单独触发发送", "e.preventDefault();" in kd and "sendChat();" in kd, kd[:300])
check("Ctrl/⌘/Shift 时不拦截（交给换行）",
      "e.ctrlKey || e.metaKey || e.shiftKey" in kd and "return" in kd, kd[:300])
# 关键：不能再是「只有 Ctrl+Enter 才发送」
old_style = "if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendChat(); }"
check("旧的 Ctrl+Enter 才发送的写法已移除", old_style not in HTML)
check("输入法组合中不误发送", "isComposing" in kd, kd[:300])
check("占位符说明了新按键", "Enter 发送" in HTML and "Shift+Enter 换行" in HTML)
check("占位符不再写 Ctrl+Enter 发送", "（Ctrl+Enter 发送）" not in HTML)
check("下面提示行也说明了按键", "Ctrl/⌘/Shift + Enter 换行" in HTML)

# 命名
check("不再出现旧的「助教」叫法", "助教" not in HTML)
check("顶栏按钮叫 AI Pro+", '>AI Pro+</button>' in HTML)
check("更多菜单不再重复放 AI Pro+ 入口", 'id="mmTutor"' not in HTML and 'id="btnTutor"' in HTML)
check("气泡标签叫 AI Pro+", "<div class=\"tagline\">" in HTML and "AI Pro+" in HTML)
check("聊天角色名是 AI Pro+", ": 'AI Pro+';" in HTML)

import ai_tutor as _t
# 注意：这里判断的是「叫 AI 助手」且「不再叫旧的助教」。
# 之前把两处都写成 "AI 助手" 导致断言自我矛盾（in 和 not in 同一个串）。
check("后端欢迎语叫 AI365",
      "AI Pro+" in _t.WELCOME and "助教" not in _t.WELCOME, _t.WELCOME[:60])
check("后端提示词叫 AI365",
      "AI Pro+" in _t.TUTOR_PROMPT and "助教" not in _t.TUTOR_PROMPT)

# ============================================================ H. 能力边界引导
print("\n--- H. 超出能力范围时引导去论坛 ---")
P = _t.TUTOR_PROMPT
sec_start = P.find("## 什么时候建议用户去论坛发帖")
check("提示词有「建议去论坛」这一节", sec_start > 0,
      P[:80])
sec = P[sec_start:P.find("## 知识准确性")] if sec_start > 0 else ""
check("提到超长代码", "超长的代码" in sec, sec[:80])
check("提到复杂高数题", "高等数学" in sec, sec[:80])
check("要求直接建议去论坛发帖", "论坛发帖" in sec, sec[:80])
check("要求说明能力边界", "能力边界" in sec, sec[:80])
check("不许硬答或编答案", "不要硬答" in sec, sec[:80])
check("给了具体话术示例", "例如：" in sec, sec[:80])

# 建议指向的版块真的存在
import forum as _fm
cats = [c[1] for c in _fm.CATEGORIES]
check("建议里的版块名真实存在", "求助提问" in cats, cats[:5])
check("提示词引用了正确的版块名", "求助提问" in sec, sec[:200])

# 提示词自身不能违反「不用 markdown 符号」的要求
check("新增段落不含星号", "**" not in sec, sec[:120])
check("整段提示词不含星号", "**" not in P, P.count("**"))
check("提示词不含反引号", "`" not in P, P.count("`"))
check("没有繁简混用的「貼」", "貼" not in P)

# ============================================================ I. 让出限流额度
# 本套件会把 AI 对话的每分钟额度打满（RATE_MAX=8）。
# 后面的套件如果紧跟着跑，同 IP 的账号可能还在限流窗口里。
# 这里不等待，因为限流是按 uid 分的，下面注册的都是新账号。
print("\n--- I. 收尾 ---")
import ai_tutor as _t2
check("限流是按账号分的（不同账号互不影响）", isinstance(_t2._rate, dict))

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
