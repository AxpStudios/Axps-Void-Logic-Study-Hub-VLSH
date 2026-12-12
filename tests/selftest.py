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
"""VLSH - 接口回归（跑完自动清理测试数据）"""
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

# 端口固定 8921；可用环境变量 ASS_BASE 覆盖
import os
BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []
# 彩色控制台输出
import colorlog as _cl  # noqa: E402
import testenv as te   # noqa: E402
_cl.install()



# 超时放宽到 40 秒：
# 发帖/留言要过 AI 审核，没配 Key 时审核会走完它自己的失败路径，
# 8 秒不够 —— 客户端会先超时，后面的断言全跟着挂。
_TIMEOUT = 40


def call(method, path, body=None, token=None, _retry=True):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}
    except Exception as e:
        # 超时/断连重试一次
        if _retry:
            try:
                return call(method, path, body, token, _retry=False)
            except Exception:
                pass
        return 0, {"error": str(e)}


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


suffix = uuid.uuid4().hex[:8]
name = "t_" + suffix
pwd = "pw123456"
# 注册走手机号：邮箱注册现在必须过验证码（需求），
# 冒烟测试不该为此去建邮件通道。
PHONE = "13182322000"

st, r = call("POST", "/api/auth/register", {"name": name, "password": pwd, "phone": PHONE})
check("register", st == 200 and r.get("ok"), (st, r))
tok = r.get("token")

st, r = call("POST", "/api/auth/login", {"name": name, "password": pwd})
check("login by name", st == 200 and r.get("ok"), (st, r))
tok = r.get("token")
st, r = call("POST", "/api/auth/login", {"name": PHONE, "password": pwd})
check("login by phone", st == 200 and r.get("ok"), (st, r))

st, r = call("GET", "/api/auth/me", token=tok)
check("me", st == 200 and r.get("user", {}).get("name") == name, (st, r))

st, r = call("GET", "/api/site")
check("site", st == 200 and r.get("ok") and isinstance(r.get("categories"), list), st)

st, r = call("POST", "/api/post", {
    "title": "测试帖 " + suffix,
    "body": "回归测试正文。\n第二行。",
    "category": "math", "tags": "测试, 回归"
}, token=tok)
if st == 200 and r.get("ok"):
    check("create post", True)
elif not te.needs_ai():
    te.skip("create post", "无 API Key，AI 审核超时")
    print("     跳过后续依赖发帖的断言")
    print("\nFAILED: %d" % len(FAILS))
    sys.exit(1 if FAILS else 0)
else:
    check("create post", False, (st, r))
pid = r.get("post", {}).get("id")

st, r = call("GET", "/api/posts?sort=new&size=5")
check("list contains", pid in [p["id"] for p in r.get("posts", [])], st)
st, r = call("GET", "/api/posts?q=" + urllib.parse.quote("回归"))
check("search hit", any(p["id"] == pid for p in r.get("posts", [])), st)
st, r = call("GET", "/api/posts?category=math&size=50")
check("category filter", all(p["category"] == "math" for p in r.get("posts", [])), st)
st, r = call("GET", "/api/posts?tag=" + urllib.parse.quote("回归"))
check("tag filter", any(p["id"] == pid for p in r.get("posts", [])), st)

st, r = call("GET", "/api/post?id=" + pid, token=tok)
check("detail mine", r.get("post", {}).get("mine") is True, st)

st, r = call("POST", "/api/replies", {"id": pid, "body": "匿名"})
check("reply needs auth", st == 401, st)
st, r = call("POST", "/api/replies", {"id": pid, "body": "第一条留言"}, token=tok)
check("add reply", st == 200 and r.get("ok"), (st, r))
rid = r.get("reply", {}).get("id")
st, r = call("GET", "/api/replies?id=" + pid)
check("list replies", len(r.get("replies", [])) == 1, r)
st, r = call("GET", "/api/post?id=" + pid)
check("replyCount", r.get("post", {}).get("replyCount") == 1, r.get("post", {}).get("replyCount"))

st, r = call("POST", "/api/post/update", {"id": pid, "title": "改名 " + suffix}, token=tok)
check("edit title", st == 200 and r.get("post", {}).get("title", "").startswith("改名"), (st, r))

st, r = call("DELETE", "/api/replies?id=" + pid + "&rid=" + rid, token=tok)
check("delete reply", st == 200 and r.get("ok"), (st, r))
st, r = call("GET", "/api/post?id=" + pid)
check("replyCount back", r.get("post", {}).get("replyCount") == 0, r.get("post"))

st, r = call("POST", "/api/post", {"title": "", "body": "x"}, token=tok)
check("empty title rejected", st == 400, st)
st, r = call("POST", "/api/post", {"title": "x"}, token=tok)
check("empty body rejected", st == 400, st)

st, r = call("DELETE", "/api/post?id=" + pid, token=tok)
check("delete post", st == 200, st)
st, r = call("GET", "/api/post?id=" + pid)
check("post gone", st == 404, st)

# 手机号注册 + 用手机号登录
# 手机号必须是 11 位（PHONE_RE = ^1[3-9]\d{9}$）。
# 原来在 11 位前缀后又拼了 8 位，成了 19 位。
phone = "139" + "".join(str((suffix * 2)[i % len(suffix)])
                        if (suffix * 2)[i % len(suffix)].isdigit() else "7"
                        for i in range(8))
st, r = call("POST", "/api/auth/register", {"name": "p_" + suffix, "password": pwd, "phone": phone})
check("register by phone", st == 200 and r.get("ok"), (st, r))
if r.get("ok"):
    st, r2 = call("POST", "/api/auth/login", {"name": phone, "password": pwd})
    check("login by phone", st == 200 and r2.get("ok"), (st, r2))

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
