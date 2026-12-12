# -*- coding: utf-8 -*-
r"""
删掉 2FA 和注册邮箱验证码

保留：忘记密码用的重置码（accounts.forgot / reset，走 resets.json）
删除：totp.py 全部、注册时的邮箱验证码、登录时的 2FA 挑战

改动文件
--------
  accounts.py   删 totp_* 系列、send_email_code / verify_email_code、
                半令牌、register 的 emailCode 参数、login 的 2FA 分支
  serve.py      删 /api/auth/emailcode、/api/auth/login2fa、
                /api/me/2fa* 五条路由，register/login 的参数
  forum.html    删两个 2FA 视图、验证码字段、相关 JS
  style.css     删 2FA 样式
  totp.py       整个文件删除
"""
import io
import os
import re

ROOT = r"D:\dsh\VLSH"


def cut_func(src, name, keep_before=""):
    """剪掉一个顶层 def（含前面的空行）。"""
    pat = re.compile(r"\n(?:\n)*def %s\(" % re.escape(name))
    m = pat.search(src)
    if not m:
        return src, False
    start = m.start()
    # 找下一个顶层 def / 顶层注释块
    nxt = re.compile(r"\n(?:\n)*(?:def |# =+ )")
    m2 = nxt.search(src, m.end())
    end = m2.start() if m2 else len(src)
    return src[:start] + src[end:], True


# ================================================================ accounts.py
p = os.path.join(ROOT, "accounts.py")
s = io.open(p, encoding="utf-8").read()

# ---- 1. 删整个「邮箱验证码 + 半令牌 + 2FA」补丁段
marker = "\n# ================================================================ 邮箱验证码\n"
i = s.find(marker)
if i > 0:
    s = s[:i].rstrip("\n") + "\n"
    print("accounts.py: 验证码+2FA 段已删")

# ---- 2. register 去掉 emailCode 参数与校验
s = s.replace(
    'def register(name, password, email="", phone="", handle="",\n             emailCode=""):',
    'def register(name, password, email="", phone="", handle=""):', 1)

old_code_check = '''    # ---- 邮箱注册必须过验证码；手机号注册不用
    #
    # 判定看的是「这次填了什么」而不是「之前有什么」：
    # 填了手机号就算手机号注册，跳过验证码。
    # 两者都填时以手机号为准 —— 手机号本身就是第二因子，
    # 能收短信，不需要再加 TOTP。
    need_code = bool(email) and not (phone or "").strip()
    if need_code:
        okc, errc = verify_email_code(email, emailCode, consume=False)
        if not okc:
            return {"ok": False, "error": errc or "邮箱验证码不正确"}

'''
if old_code_check in s:
    s = s.replace(old_code_check, "", 1)
    print("accounts.py: register 的验证码校验已删")

old_return = '''        save_users(users)
        user = users[uid]
        # 建号成功才消费验证码。失败时保留，用户还能用同一个码重试。
        if need_code:
            try:
                verify_email_code(email, emailCode, consume=True)
            except Exception:
                pass
        return {"ok": True, "token": issue_token(uid), "user": user,
                # 邮箱注册的账号刚建号还没绑 2FA，前端要引导去绑
                "mustEnroll2FA": need_code}'''
new_return = '''        save_users(users)
        user = users[uid]
        return {"ok": True, "token": issue_token(uid), "user": user}'''
if old_return in s:
    s = s.replace(old_return, new_return, 1)
    print("accounts.py: register 返回值已还原")

# ---- 3. login 还原成直接发 token
i = s.find("        import totp as totp_mod\n        uid_v = user[\"id\"]")
if i > 0:
    j = s.find('            "error": "邮箱注册的账号必须开启两步验证",\n        }', i)
    if j > 0:
        end = j + len('            "error": "邮箱注册的账号必须开启两步验证",\n        }')
        s = s[:i] + '        return {"ok": True, "token": issue_token(user["id"]), "user": user}' + s[end:]
        print("accounts.py: login 的 2FA 分支已删")

# 删 login_2fa
s, ok = cut_func(s, "login_2fa")
print("accounts.py: login_2fa", "已删" if ok else "未找到")

# ---- 4. register_oauth 里的 mustEnroll 痕迹（OAuth 建号不走 2FA 了）
io.open(p, "w", encoding="utf-8", newline="\n").write(s)

# 语法检查
import ast
try:
    ast.parse(s)
    print("accounts.py 语法 OK")
except SyntaxError as e:
    print("!! accounts.py 语法错误:", e)
