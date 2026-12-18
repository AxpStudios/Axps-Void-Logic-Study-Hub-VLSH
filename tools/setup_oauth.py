# -*- coding: utf-8 -*-
r"""
GitHub OAuth 配置向导

用法：
    python tools/setup_oauth.py

它做四件事：
  1. 交互式收 clientId / clientSecret
  2. 自动探测站点地址（本地 + frp），列出可用的 redirect_uri
  3. 写入 data/oauth.json
  4. 用填好的凭证真的去请求一次 GitHub 授权端点，验证 client_id 有效

第 4 步是关键 —— 前面三步都是抄写，只有真的发一次请求才知道
client_id 拼错了没有。GitHub 对无效 client_id 会返回 404 或带着
error=invalid_client 的跳转，很好判断。

安全：secret 只写进本地 data/oauth.json，那个目录在 .gitignore 里，
不会进仓库。
"""
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

CONF = os.path.join(HERE, "data", "oauth.json")


def ask(label, default="", secret=False):
    if secret:
        import getpass
        try:
            v = getpass.getpass("  %s: " % label)
        except Exception:
            v = input("  %s: " % label)
    else:
        v = input("  %s%s: " % (label, (" [%s]" % default) if default else ""))
    v = (v or "").strip()
    if not v and default:
        return default
    return v


def detect_base():
    """
    猜站点对外地址。

    本机固定 8921；frp 的域名端口我不知道，所以让用户确认。
    主节点是 HK（xg-2.frp.one:47419）——比 UK 快一个数量级。
    另外两个节点（UK / LT）也能用，回调地址各自指向自己。
    """
    cands = [
        "http://xg-2.frp.one:47419",
        "http://uk.frp.one:23282",
        "http://ltw.frp.one:46975",
        "http://127.0.0.1:8921",
    ]
    return cands


def check_client(client_id, redirect_uri):
    """
    真的去问一次 GitHub：这个 client_id 认不认。

    发一个 HEAD/GET 到授权端点，看返回：
      302 / 200  → 认（会重定向到登录页或返回授权页）
      404        → 不认（client_id 不存在）
    """
    q = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "read:user user:email",
        "state": "probe",
    })
    url = "https://github.com/login/oauth/authorize?" + q

    class NR(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NR)
    try:
        with opener.open(url, timeout=20) as r:
            return True, "HTTP %d" % r.status
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False, "GitHub 返回 404 —— client_id 不存在（检查有没有抄错）"
        if e.code in (301, 302, 303, 307):
            loc = e.headers.get("Location") or ""
            if "error=invalid_client" in loc or "error=redirect_uri_mismatch" in loc:
                return False, "GitHub 拒绝：" + urllib.parse.unquote(loc[-90:])
            return True, "HTTP %d -> %s" % (e.code, loc[:60])
        return False, "HTTP %d" % e.code
    except Exception as e:
        return False, "连不上 GitHub：%s" % str(e)[:70]


def main():
    print()
    print("  VLSH · GitHub OAuth 配置向导")
    print("  " + "-" * 46)
    print()

    # 读已有配置当默认值
    cur = {}
    if os.path.isfile(CONF):
        try:
            cur = json.load(io.open(CONF, encoding="utf-8"))
        except Exception:
            cur = {}

    g = cur.get("github") or {}
    old_id = g.get("clientId") or ""
    old_secret = g.get("clientSecret") or ""

    # ---- 1. baseUrl
    print("  站点对外地址（GitHub 回跳要用这个）")
    for i, c in enumerate(detect_base(), 1):
        print("    %d) %s" % (i, c))
    print("    或直接输入其它地址")
    base = ask("地址", cur.get("baseUrl") or "http://xg-2.frp.one:47419")
    base = base.rstrip("/")
    if not base.startswith("http"):
        base = "http://" + base
    print("    → %s" % base)
    print()

    redirect = base + "/api/oauth/github/callback"
    print("  GitHub OAuth App 里要填：")
    print("    主页网址    %s" % base)
    print("    重定向 URI  %s" % redirect)
    print()

    # ---- 2. clientId
    print("  GitHub OAuth App 的 Client ID")
    print("  （https://github.com/settings/developers → 你的 App）")
    cid = ask("Client ID", old_id)
    if not cid:
        print()
        print("  [ERROR] Client ID 不能为空")
        return 1
    print()

    # ---- 3. clientSecret
    print("  Client Secret")
    print("  （App 页面点 Generate a new client secret，只显示一次）")
    hint = "（已有 %s…，回车保留）" % old_secret[:6] if old_secret else ""
    if hint:
        print("  " + hint)
    sec = ask("Client Secret", old_secret, secret=True)
    if not sec:
        print()
        print("  [ERROR] Client Secret 不能为空")
        return 1
    print()

    # ---- 4. 验证
    print("  正在向 GitHub 验证 Client ID…")
    ok, msg = check_client(cid, redirect)
    if ok:
        print("    有效：%s" % msg)
    else:
        print("    失败：%s" % msg)
        again = ask("仍然保存吗？(y/N)", "N").lower()
        if again != "y":
            print()
            print("  已取消，什么都没写。")
            return 1
    print()

    # ---- 5. 写盘
    out = {
        "baseUrl": base,
        "github": {"clientId": cid, "clientSecret": sec},
    }
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    with io.open(CONF, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print("  已写入 %s" % CONF)
    print()
    print("  下一步：重启服务，登录页就会显示 GitHub 按钮")
    print("    python launch.py")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
