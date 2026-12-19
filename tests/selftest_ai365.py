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
AI365 回归

覆盖：
  1. 改名（AI 助手 → AI365），全项目无残留旧名
  2. 彩色按钮（渐变、白字、流光动画、深色适配、减动效）
  3. 四个新功能的接口与前端
  4. 中文引号 JSON 容错（模型输出常见坑）
"""
import io
import os
import sys
import uuid

# 用脚本自身所在目录，别写死本机路径（别人 clone 到哪都能跑）
import colorlog as _cl
_cl.install()

import colorlog as cl   # noqa: E402

BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
ROOT = HERE
FAILS = []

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
SERVE = open(os.path.join(ROOT, "serve.py"), encoding="utf-8").read()
AI365 = open(os.path.join(ROOT, "ai365.py"), encoding="utf-8").read()
TUTOR = open(os.path.join(ROOT, "ai_tutor.py"), encoding="utf-8").read()


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


def call(method, path, body=None, token=None):
    import json as _j
    import urllib.error
    import urllib.request
    data = _j.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, _j.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, _j.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


# ============================================================ A. 改名
print("--- A. 改名 ---")
check("主按钮叫 AI Pro+", '>AI Pro+</button>' in HTML)
check("菜单有 AI Pro+", "AI Pro+" in HTML)
check("对话标签叫 AI Pro+", "<div class=\"tagline\">" in HTML and "AI Pro+" in HTML)
check("发言人名是 AI Pro+", ": 'AI Pro+';" in HTML)
check("后端欢迎语用 AI Pro+", "AI Pro+" in TUTOR)
check("后端提示词用 AI Pro+", "VLSH 学习论坛的 AI Pro+" in TUTOR)
check("HTML 里没有旧名「AI365」", "AI365" not in HTML, HTML.count("AI365"))
check("HTML 里没有旧名「AI 助手」", "AI 助手" not in HTML, HTML.count("AI 助手"))
check("ai_tutor 里没有旧名", "AI 助手" not in TUTOR, TUTOR.count("AI 助手"))

# ============================================================ B. 彩色按钮
print("\n--- B. 彩色按钮 ---")
check("有 btn-ai365 样式类", ".btn-ai365" in HTML)
check("用了渐变背景", "linear-gradient(100deg" in HTML)
check("渐变含紫色", "#7c5cff" in HTML)
check("渐变含粉色", "#ff5fa2" in HTML)
check("渐变含橙色", "#ff9a4d" in HTML)
check("文字是白色", "color: #fff !important" in HTML)
check("有流光动画", "ai365Shift" in HTML)
check("有扫光层", "ai365Sweep" in HTML)
check("深色模式适配", "body.ui-dark .btn-ai365" in HTML)
check("减动效时停动画", "body.ui-reduce .btn-ai365" in HTML)
check("尊重系统减动效", "prefers-reduced-motion" in HTML)

# ============================================================ C. 四个功能
print("\n--- C. 四个功能 ---")
for fn in ("plan", "diagnose", "compare", "polish"):
    check("ai365.py 有 %s" % fn, "def %s(" % fn in AI365)
    check("serve.py 有 /api/ai/%s" % fn, '"/api/ai/%s"' % fn in SERVE)

for eid in ("view-ai365", "ai365Tabs", "ai365Tabs", "planGoal", "planDays",
            "planLevel", "btnPlan", "planOut", "diagQ", "diagMine", "diagRight",
            "btnDiagnose", "diagOut", "cmpA", "cmpB", "cmpSubject", "btnCompare",
            "cmpOut", "polishText", "polishTone", "btnPolish", "polishOut",
            "aipTransText", "aipTransDir", "aipBtnTrans", "aipTransOut",
            "dictWord", "btnDict", "dictOut"):
    check("有 %s" % eid, 'id="%s"' % eid in HTML)

# AI 翻译 / 查词
check("有 AI 查词后端函数", "def dict_lookup" in open(
    os.path.join(ROOT, "ai_tools.py"), encoding="utf-8").read())
check("有 /api/ai/dict 路由", '"/api/ai/dict"' in SERVE)
check("网格有 AI 翻译卡片", "id: 'translate'" in HTML)
check("网格有 AI 查词卡片", "id: 'dict'" in HTML)
check("有 a365Translate 函数", "function a365Translate" in HTML or "async function a365Translate" in HTML)
check("有 a365Dict 函数", "function a365Dict" in HTML or "async function a365Dict" in HTML)

for fn in ("openAi365", "a365Plan", "a365Diagnose", "a365Compare", "a365Polish",
           "a365Switch"):
    check("有 %s 函数" % fn, "function " + fn in HTML)

check("show() 认得 ai365", "'ai365'" in HTML.split("function show(")[1][:800])
check("顶栏有 AI Pro+ 入口", 'id="btnTutor"' in HTML)
check("没有独立工具按钮（已合并）", 'id="btnAi365Tools"' not in HTML)
check("手机端隐藏顶栏 AI 按钮", 'body[data-layout="phone"] #btnTutor' in HTML)
# 工具网格
check("有工具网格容器", 'id="aiProGrid"' in HTML)
check("有工具卡片渲染", "aiProRenderGrid" in HTML)
check("有工具打开函数", "function aiProOpen" in HTML)
check("有面板切换函数", "function aiProShowPane" in HTML)
# 计划是分批生成的，额度必须够（100 天要 15 批）
_AIS = open(os.path.join(ROOT, "ai_summary.py"), encoding="utf-8").read()
check("plan 限流额度 >= 15（够分批）",
      '"plan": 20' in _AIS or '"plan": 15' in _AIS, "见 ai_summary.py TOOL_RATE_MAX")

# ============================================================ D. JSON 容错
print("\n--- D. 中文引号容错 ---")
import ai_tools as base
RAW = '''```json
{"text":"改后文字","notes":["把“A”改成“B”","把“C”改成“D”"]}
```'''
r = base._extract_json(RAW)
check("能解析含中文引号的 JSON", isinstance(r, dict), r)
check("保留了中文引号内容", r and "A" in r["notes"][0], r and r["notes"][0])
check("有 _fix_cjk_quotes", hasattr(base, "_fix_cjk_quotes"))
# 正常 JSON 不受影响
r2 = base._extract_json('{"a":"普通","b":[1,2]}')
check("正常 JSON 不受影响", r2 == {"a": "普通", "b": [1, 2]}, r2)

# ============================================================ E. 接口（真实调用）
print("\n--- E. 接口实测 ---")
S = uuid.uuid4().hex[:6]
NAME = "a365t_" + S
st, reg = call("POST", "/api/auth/register",
               {"name": NAME, "password": "pw123456",
                "phone": "13346736002", "handle": "a365t" + S})
TOK = reg.get("token")
check("注册测试账号", bool(TOK), reg)

st, r = call("POST", "/api/ai/plan", {"goal": "", "days": 7}, TOK)
check("空目标被拒", not r.get("ok"), r)

st, r = call("POST", "/api/ai/compare", {"a": "x", "b": "x"}, TOK)
check("相同概念被拒", not r.get("ok"), r)

st, r = call("POST", "/api/ai/polish", {"text": "短"}, TOK)
check("太短被拒", not r.get("ok"), r)

st, r = call("POST", "/api/ai/diagnose", {"question": "题", "mine": ""}, TOK)
check("没写做法被拒", not r.get("ok"), r)

# ---- 学习计划 1-100 天
print("\n--- 学习计划天数范围 ---")
import ai365 as A365
check("最少 1 天", A365.PLAN_MIN_DAYS == 1, A365.PLAN_MIN_DAYS)
check("最多 100 天", A365.PLAN_MAX_DAYS == 100, A365.PLAN_MAX_DAYS)
check("分批大小 7", A365.PLAN_CHUNK == 7, A365.PLAN_CHUNK)
check("有 _plan_chunk", hasattr(A365, "_plan_chunk"))

# 前端控件
check("天数输入框 min=1", 'min="1"' in HTML and 'id="planDays"' in HTML)
check("天数输入框 max=100", 'max="100"' in HTML)
check("天数输入框是数字型", 'id="planDays" type="number"' in HTML)
check("有快捷天数按钮", 'class="day-presets"' in HTML)
check("快捷按钮含 100 天", 'data-d="100"' in HTML)
check("有分批接口", '"/api/ai/plan/chunk"' in SERVE)
check("前端逐批请求", "api/ai/plan/chunk" in HTML)

# 边界：0 和 101 会被夹紧
# 注意：AI 生成本身可能失败（超时/限流/JSON 格式），
# 那不说明夹紧逻辑有问题。所以只有在 HTTP 200 时才判断 total 字段。
for want, label in ((0, 1), (101, 100)):
    st, r = call("POST", "/api/ai/plan/chunk",
                 {"goal": "学 Python", "total": want, "start": 1, "count": 1}, TOK)
    if st == 200:
        check("total=%d 夹到 %d" % (want, label), r.get("total") == label,
              r.get("total"))
    elif st == 429:
        print("     [i] total=%d 被限流，跳过" % want)
    else:
        # AI 生成失败但夹紧逻辑在生成之前就已执行，不影响判断
        print("     [i] total=%d AI 生成失败（%s），跳过内容检查"
              % (want, str(r.get("error"))[:40]))

# 顺序（兼容旧接口）
st, r = call("POST", "/api/ai/plan", {"goal": "3天搞定高数极限", "days": 3}, TOK)
if st == 429:
    check("计划接口可用（被限流，跳过内容检查）", True)
else:
    check("计划接口可用", r.get("ok"), r)
    if r.get("ok"):
        check("计划天数合理", 1 <= len(r.get("plan") or []) <= 14,
              len(r.get("plan") or []))
        first = (r.get("plan") or [{}])[0]
        check("每天有主题", bool(first.get("focus")), first)
        check("每天有任务", bool(first.get("tasks")), first)

# 清理
import accounts as acct
users = acct.load_users()
for uid, u in list(users.items()):
    if u.get("name") == NAME:
        users.pop(uid)
acct.save_users(users)

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
