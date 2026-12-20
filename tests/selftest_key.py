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
"""后台改密钥回归：权限 / 旧密钥校验 / 持久化 / 新密钥生效 / 改回默认"""
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []
# 彩色控制台输出
import colorlog as _cl   # noqa: E402
import accounts as acct  # noqa: E402
_cl.install()
# 数据根不写死：从 accounts 取，和服务端用同一个算法。
# 以前这里写死 D:\dsh，目录一改名测试就全挂。
ROOT = acct.DATA_ROOT
ADMINS = os.path.join(ROOT, "admins.json")
KEYFILE = os.path.join(ROOT, "admin_key.json")

BACKUP_ADMINS = None
BACKUP_KEY = None


def call(method, path, body=None, token=None, admin=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if admin:
        req.add_header("X-Admin-Token", admin)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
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


def ensure_keyfile_absent():
    if os.path.isfile(KEYFILE):
        os.remove(KEYFILE)


try:
    if os.path.isfile(ADMINS):
        BACKUP_ADMINS = open(ADMINS, encoding="utf-8").read()
    BACKUP_KEY = open(KEYFILE, encoding="utf-8").read() if os.path.isfile(KEYFILE) else None
    # 新语义：没有默认密钥；测试需要一把已初始化的密钥，生成并写入测试密钥后解锁/修改。
    with open(KEYFILE, "w", encoding="utf-8") as f:
        json.dump({"key": "TestKey-" + os.urandom(8).hex(), "updatedAt": 0}, f)
    TEST_KEY = json.load(open(KEYFILE, encoding="utf-8"))["key"]

    # 用临时站长账号（密码已知）
    st, r = call("POST", "/api/auth/register",
                 {"name": "key_owner", "password": "pw123456", "phone": "13846172003"})
    if not r.get("ok"):
        st, r = call("POST", "/api/auth/login", {"name": "key_owner", "password": "pw123456"})
    tok = r.get("token")
    tmp = ADMINS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"owner": "key_owner", "names": ["key_owner"]}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ADMINS)

    # 随机初始化密钥解锁（不存在默认密钥）
    st, r = call("POST", "/api/admin/unlock", {"key": TEST_KEY}, token=tok)
    check("unlock with initialized random key", st == 200 and r.get("ok"), (st, r))
    adm = r.get("adminToken")

    # keyinfo：语义变了（不再有默认密钥）
    st, r = call("GET", "/api/admin/keyinfo", token=tok, admin=adm)
    # 随机密钥已初始化：isDefault 为 False
    check("keyinfo isDefault False after random init", st == 200 and r.get("isDefault") is False, (st, r))

    # 错误当前密钥被拒
    st, r = call("POST", "/api/admin/change-key",
                 {"current": "wrong", "new": "newkey123", "confirm": "newkey123"}, token=tok, admin=adm)
    check("reject wrong current key", st == 403, (st, r))

    # 新密钥太短
    st, r = call("POST", "/api/admin/change-key",
                 {"current": TEST_KEY, "new": "abc", "confirm": "abc"}, token=tok, admin=adm)
    check("reject short key", st == 400, (st, r))

    # 两次不一致
    st, r = call("POST", "/api/admin/change-key",
                 {"current": TEST_KEY, "new": "newkey123", "confirm": "other123"}, token=tok, admin=adm)
    check("reject mismatch", st == 400, (st, r))

    # 与当前密钥相同 -> 拒绝
    st, r = call("POST", "/api/admin/change-key",
                 {"current": TEST_KEY, "new": TEST_KEY, "confirm": TEST_KEY}, token=tok, admin=adm)
    check("reject same as current", st == 400, (st, r))


    # 正常修改
    # 记下原密钥：后面要测「改回来」
    ORIG_KEY = TEST_KEY

    st, r = call("POST", "/api/admin/change-key",
                 {"current": ORIG_KEY, "new": "MyNewKey2026", "confirm": "MyNewKey2026"},
                 token=tok, admin=adm)
    check("change key", st == 200 and r.get("ok"), (st, r))

    # 落盘
    check("key file written", os.path.isfile(KEYFILE), KEYFILE)
    if os.path.isfile(KEYFILE):
        saved = json.load(open(KEYFILE, encoding="utf-8"))
        check("saved key value", saved.get("key") == "MyNewKey2026", saved)

    # 旧密钥失效
    # 用 ORIG_KEY（改之前的原值），不能用 acct.load_owner_key() ——
    # 那已经返回新密钥了
    st, r = call("POST", "/api/admin/unlock", {"key": ORIG_KEY}, token=tok)
    check("old key rejected", st == 403, (st, r))

    # 新密钥可用
    st, r = call("POST", "/api/admin/unlock", {"key": "MyNewKey2026"}, token=tok)
    check("new key works", st == 200 and r.get("ok"), (st, r))
    adm2 = r.get("adminToken")

    # keyinfo 不再是默认
    st, r = call("GET", "/api/admin/keyinfo", token=tok, admin=adm2)
    check("keyinfo 改完后仍非默认", st == 200 and r.get("isDefault") is False, (st, r))

    # 普通用户不能改
    st, r = call("POST", "/api/auth/register",
                 {"name": "key_user", "password": "pw123456", "phone": "13846172004"})
    if not r.get("ok"):
        st, r = call("POST", "/api/auth/login", {"name": "key_user", "password": "pw123456"})
    utok = r.get("token")
    st, r = call("POST", "/api/admin/change-key",
                 {"current": "MyNewKey2026", "new": "hacker123", "confirm": "hacker123"}, token=utok)
    check("non-admin blocked", st in (401, 403), (st, r))

    # 改回原密钥（方便用户，也验证可以来回改）
    # 注意：必须用改之前的备份值，不能用 acct.load_owner_key() ——
    # 那时密钥已经是 MyNewKey2026 了，等于「改成和当前相同」，会被拒。
    st, r = call("POST", "/api/admin/change-key",
                 {"current": "MyNewKey2026", "new": ORIG_KEY, "confirm": ORIG_KEY},
                 token=tok, admin=adm2)
    check("能改回原密钥", st == 200 and r.get("ok"), (st, r))

finally:
    if BACKUP_ADMINS is not None:
        with open(ADMINS, "w", encoding="utf-8") as f:
            f.write(BACKUP_ADMINS)
    if BACKUP_KEY is not None:
        with open(KEYFILE, "w", encoding="utf-8") as f:
            f.write(BACKUP_KEY)
    elif os.path.isfile(KEYFILE):
        os.remove(KEYFILE)
    print("\n[admins.json / admin_key.json 已还原]")

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
