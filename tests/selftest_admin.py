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
r"""VLSH 后台回归：密钥门 + 角色 + 后台增删改（临时把 owner 换成测试账号，跑完还原）"""
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
# admins.json 的位置由 accounts 决定（数据根是 VLSH 的父目录），
# 测试里不要再算一遍路径 —— 搬家一次就会错一次。
ADMINS = None   # 下面 import accounts 之后再赋值
FAILS = []
# 彩色控制台输出
import colorlog as _cl   # noqa: E402
import accounts as acct  # noqa: E402
_cl.install()
ADMINS = acct.ADMINS_FILE

BACKUP = None

# ---- 收尾兜底
#
# 这个套件用**固定手机号**（13176346004/5/6）注册三个账号。原来只在成功路径里
# 走到 finally，而 finally 只还原 admins.json，账号一个都不删 —— 一旦中途挂掉，
# 这三个号就永久占住了，下次再跑必然报「该手机号已注册」，从此再也过不了。
# atexit 覆盖正常结束 / sys.exit / 未捕获异常 / Ctrl-C。
import atexit as _atexit

_TEST_NAMES = []


def _purge_test_accounts():
    try:
        _u = acct.load_users()
        _names = set(_TEST_NAMES)
        _hit = [k for k, v in _u.items() if v.get("name") in _names]
        if _hit:
            for _k in _hit:
                _u.pop(_k)
            acct.save_users(_u)
    except Exception:
        pass


_atexit.register(_purge_test_accounts)


def call(method, path, body=None, token=None, admin=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if admin:
        req.add_header("X-Admin-Token", admin)
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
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


def set_admins(obj):
    tmp = ADMINS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ADMINS)


suffix = uuid.uuid4().hex[:8]
OWNER = "ow_" + suffix
_TEST_NAMES.extend([OWNER, "n_" + suffix, "d_" + suffix])
PWD = "owner123456"

try:
    with open(ADMINS, "r", encoding="utf-8") as f:
        BACKUP = f.read()

    # 普通用户
    st, r = call("POST", "/api/auth/register",
                 {"name": "n_" + suffix, "password": "pw123456", "phone": "13176346004"})
    check("register normal user", st == 200 and r.get("ok"), (st, r))
    tok = r.get("token")
    check("normal user has no role", (r.get("user", {}).get("role") or "") == "", r.get("user"))

    st, r = call("POST", "/api/admin/unlock", {"key": acct.load_owner_key()}, token=tok)
    check("normal user blocked", st == 403, (st, r))
    st, r = call("POST", "/api/admin/unlock", {"key": acct.load_owner_key()})
    check("anon blocked", st == 401, (st, r))
    st, r = call("GET", "/api/admin/overview", token=tok)
    check("admin api needs unlock", st == 401, (st, r))

    # 临时站长
    st, r = call("POST", "/api/auth/register",
                 {"name": OWNER, "password": PWD, "phone": "13176346005"})
    check("register temp owner", st == 200 and r.get("ok"), (st, r))
    owner_tok = r.get("token")
    set_admins({"owner": OWNER, "names": [OWNER]})

    st, r = call("GET", "/api/auth/me", token=owner_tok)
    check("role = owner", r.get("user", {}).get("role") == "owner", r.get("user"))
    check("isOwner flag", r.get("user", {}).get("isOwner") is True, r.get("user"))

    st, r = call("POST", "/api/admin/unlock", {"key": "wrong"}, token=owner_tok)
    check("wrong key rejected", st == 403 and not r.get("ok"), (st, r))

    st, r = call("POST", "/api/admin/unlock", {"key": acct.load_owner_key()}, token=owner_tok)
    check("correct key unlocks", st == 200 and r.get("ok") and r.get("adminToken"), (st, r))
    adm = r.get("adminToken")
    check("unlock role owner", r.get("role") == "owner", r.get("role"))

    st, r = call("GET", "/api/admin/session", token=owner_tok, admin=adm)
    check("session valid", st == 200 and r.get("ok"), (st, r))

    st, r = call("GET", "/api/admin/overview", token=owner_tok, admin=adm)
    check("overview", st == 200 and "accounts" in r.get("stats", {}), (st, r))

    # 帖子：前台过滤照旧，后台放行
    st, r = call("POST", "/api/post", {"title": "数学笔记", "body": "正常内容"}, token=owner_tok)
    check("post created", st == 200, (st, r))
    pid = r.get("post", {}).get("id")

    st, r = call("POST", "/api/post/update", {"id": pid, "body": "改成聊游戏"}, token=owner_tok)
    check("filter still on in front", st == 400, (st, r))
    st, r = call("POST", "/api/post/update",
                 {"id": pid, "body": "改成聊游戏", "backstage": True}, token=owner_tok, admin=adm)
    check("backstage bypasses filter", st == 200 and r.get("ok"), (st, r))

    st, r = call("POST", "/api/post/update",
                 {"id": pid, "pinned": True, "backstage": True}, token=owner_tok, admin=adm)
    check("backstage pin", st == 200 and r.get("post", {}).get("pinned") is True, (st, r))

    st, r = call("GET", "/api/admin/posts?size=5", token=owner_tok, admin=adm)
    check("admin posts list", st == 200 and any(p["id"] == pid for p in r.get("posts", [])), (st, r))

    st, r = call("POST", "/api/replies", {"id": pid, "body": "一条留言"}, token=owner_tok)
    check("reply created", st == 200, (st, r))
    rid = r.get("reply", {}).get("id")
    st, r = call("GET", "/api/admin/replies?size=5", token=owner_tok, admin=adm)
    check("admin replies list", st == 200 and any(x["id"] == rid for x in r.get("replies", [])), (st, r))
    st, r = call("DELETE", "/api/replies?id=%s&rid=%s" % (pid, rid), token=owner_tok, admin=adm)
    check("admin delete reply", st == 200, (st, r))

    st, r = call("GET", "/api/admin/users", token=owner_tok, admin=adm)
    check("admin users list", st == 200 and r.get("owner") == OWNER, (st, r))

    st, r = call("POST", "/api/admin/purge", {}, token=owner_tok, admin=adm)
    check("purge runs", st == 200 and r.get("ok") and len(r.get("posts", [])) >= 1, (st, r))

    st, r = call("POST", "/api/admin/clear", {"confirm": "NOPE"}, token=owner_tok, admin=adm)
    check("clear needs confirm", st == 400, (st, r))

    st, r = call("POST", "/api/admin/lock", {}, token=owner_tok, admin=adm)
    check("lock", st == 200, (st, r))
    st, r = call("GET", "/api/admin/overview", token=owner_tok, admin=adm)
    check("locked token rejected", st == 401, (st, r))

    # 删账号 / 不能删站长
    st, r = call("POST", "/api/auth/register",
                 {"name": "d_" + suffix, "password": "pw123456", "phone": "13176346006"})
    victim = r.get("user", {}).get("id")
    st, r = call("POST", "/api/admin/unlock", {"key": acct.load_owner_key()}, token=owner_tok)
    adm2 = r.get("adminToken")
    st, r = call("DELETE", "/api/admin/user?id=" + victim, token=owner_tok, admin=adm2)
    check("delete account", st == 200, (st, r))

    st, r = call("GET", "/api/auth/me", token=owner_tok)
    my_id = r.get("user", {}).get("id")
    st, r = call("DELETE", "/api/admin/user?id=" + my_id, token=owner_tok, admin=adm2)
    check("owner cannot be deleted", st == 403, (st, r))

finally:
    if BACKUP is not None:
        with open(ADMINS, "w", encoding="utf-8") as f:
            f.write(BACKUP)
    # 账号也一并清掉 —— 手机号是固定的，留着下次就跑不了了
    _purge_test_accounts()

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
