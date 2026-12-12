# -*- coding: utf-8 -*-
r"""
前端删除 2FA：用标记精确裁剪，不用跨段正则

上一次我用 `re.sub(r"  on\('btnCopySecret',.*?\n  \}\);\n", "", s)`，
非贪婪匹配从 btnCopySecret 一路吃到后面某个 `  });` —— 中间隔着一整个
知识图谱函数，结果删了 702 行。

这次先列出每个要删的区间 [起, 止) 的**行号**，逐段从后往前删，
每删一段就重新读一遍行号，不跨越任何不确定的边界。
"""
import io
import re

P = r"D:\dsh\VLSH\forum.html"
s = io.open(P, encoding="utf-8").read()
lines = s.split("\n")


def find_line(pred, start=0):
    for i in range(start, len(lines)):
        if pred(lines[i]):
            return i
    return -1


def find_end_of_view(start):
    """从 <section> 起始行找到对应的 </section>，返回其后一行下标。"""
    for i in range(start, len(lines)):
        if "</section>" in lines[i]:
            return i + 1
    return -1


removed = []

# ================================================================ 1. 三个 2FA 视图
for sec_id in ("view-twofa", "view-twofaEnroll", "view-recovery"):
    i = find_line(lambda l, sid=sec_id: '<section class="view" id="%s">' % sid in l)
    if i < 0:
        print("  视图 %s 未找到" % sec_id)
        continue
    end = find_end_of_view(i)
    # 前面如果有空行也一起吃掉
    start = i
    while start > 0 and lines[start - 1].strip() == "":
        start -= 1
    removed.append((start, end, "视图 " + sec_id))

# ================================================================ 2. 注册页验证码字段
i = find_line(lambda l: "邮箱验证码。只在联系字段填了邮箱时显示" in l)
if i < 0:
    i = find_line(lambda l: 'id="fEmailCode"' in l)
if i >= 0:
    # 往上找注释开始
    start = i
    while start > 0 and "<!--" not in lines[start]:
        start -= 1
    # 往下找这个 div 的结束（id="codeHint" 后面那行 </div> 之后）
    end = -1
    for k in range(i, min(i + 20, len(lines))):
        if 'id="codeHint"' in lines[k]:
            # 再下两行是 </div> </div>
            end = k + 3
            break
    if end > 0:
        while end > 0 and lines[end - 1].strip() == "":
            end -= 1
        removed.append((start, end, "验证码字段"))

# ================================================================ 3. 2FA 的 JS 整段
i = find_line(lambda l: "---------------- 两步验证" in l)
j = find_line(lambda l: "---------------- 第三方登录" in l)
if i >= 0 and j > i:
    removed.append((i, j, "2FA 的 JS 整段"))

# ================================================================ 4. 逐个事件绑定（单行）
single = [
    "on('btnSendCode', () => sendEmailCode());",
    "on('btnDo2FA', () => do2FAVerify());",
    "on('btnDoEnroll', () => doEnroll());",
    "on('btnRecoveryDone', () => finishRecovery());",
    "on('link2FABack', () => { halfToken = ''; show('auth'); });",
    "on('authContact', () => syncEmailCodeRow());",
]
for txt in single:
    i = find_line(lambda l, t=txt: l.strip() == t)
    if i >= 0:
        removed.append((i, i + 1, "绑定 " + txt[:30]))

# btnCopySecret 是多行的，单独找块
i = find_line(lambda l: "on('btnCopySecret'" in l)
if i >= 0:
    end = i + 1
    while end < len(lines) and not lines[end].strip().endswith("});"):
        end += 1
    end += 1
    removed.append((i, end, "绑定 btnCopySecret"))

# ================================================================ 执行删除（从后往前）
removed.sort(key=lambda x: -x[0])
for start, end, label in removed:
    print("  删 L%d-%d  %s" % (start + 1, end, label))
    del lines[start:end]

s = "\n".join(lines)

# ================================================================ 5. 字符串级替换
rep = [
    ("'oauthbind', 'twofa', 'twofaEnroll', 'recovery'].forEach(k => {",
     "'oauthbind'].forEach(k => {"),
    ("""      if (isPhone) body.phone = contact;
      else {
        body.email = contact;
        // 邮箱注册必须带验证码 —— 服务端会拒掉没有码的请求。
        // 前端早点拦下来，省一次往返。
        const ec = ($('authEmailCode').value || '').trim();
        if (!ec) { msg.textContent = '请先获取并填写邮箱验证码'; return; }
        body.emailCode = ec;
      }""",
     """      if (isPhone) body.phone = contact; else body.email = contact;"""),
    ("""      // 邮箱注册刚建号还没绑 2FA，服务端会说明。
      // 这时不能直接进站 —— 要先去绑。
      if (r.mustEnroll2FA) {
        try { setToken(r.token); } catch (e) {}
        state.me = r.user || null;
        startEnroll();
        return;
      }
      afterLogin(r);
      return;""",
     """      afterLogin(r);
      return;"""),
    ("""    const r = await api('/api/auth/login', { method: 'POST', body: { name, password: pass } });
    // 需要两步验证：密码是对的，只差一步。
    // 服务端这时返回 ok:true + need2fa，不是错误。
    if (r.ok && r.need2fa) {
      msg.textContent = '';
      showTwoFA(r);
      return;
    }
    if (!r.ok) { msg.textContent = r.error || '登录失败'; return; }""",
     """    const r = await api('/api/auth/login', { method: 'POST', body: { name, password: pass } });
    if (!r.ok) { msg.textContent = r.error || '登录失败'; return; }"""),
]
for a, b in rep:
    if a in s:
        s = s.replace(a, b, 1)
        print("  替换:", a.strip().split("\n")[0][:50])
    else:
        print("  未匹配:", a.strip().split("\n")[0][:50])

io.open(P, "w", encoding="utf-8", newline="\n").write(s)

# 复核
left = []
for k in ("twofa", "do2FAVerify", "startEnroll", "doEnroll", "finishRecovery",
          "syncEmailCodeRow", "sendEmailCode", "halfToken", "emailCode",
          "mustEnroll2FA", "need2fa", "authEmailCode", "btnSendCode",
          "enrollSecret", "qrSvg", "qrMatrix"):
    n = s.count(k)
    if n:
        left.append("%s:%d" % (k, n))
print()
print("残留:", left if left else "无")
print("行数:", len(s.split("\n")))
