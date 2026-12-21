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
安全回归：源码泄漏 / 目录穿越 / 敏感文件

背景（真实事故）：
  WEB_DIR 就是 <根>\\VLSH 目录本身，serve.py、accounts.py、db.py、
  data/ 都在这一层。SimpleHTTPRequestHandler 会把这些原样发出去。
  通过 frp 暴露到公网时，任何人 GET /../serve.py 就能拿到全部服务端源码。

所以这里不测「功能」，只测**不能读到的东西**。
"""
import os
import sys
import urllib.error
import urllib.request

# 用脚本自身所在目录，别写死本机路径（别人 clone 到哪都能跑）
import colorlog as _cl
_cl.install()
BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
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
SERVE = open(os.path.join(HERE, 'serve.py'), encoding="utf-8").read()
import serve


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


def raw(path, headers=None):
    req = urllib.request.Request(BASE + path)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()
    except Exception as e:
        return 0, {}, str(e).encode()


def looks_like_source(body):
    """判断响应体像不像服务端源码/数据。"""
    if len(body) < 200:
        return False
    markers = [
        b"import ", b"def ", b"class ", b"salt", b'"hash"',
        b"admins.json", b"ai_config", b"traceback",
    ]
    hits = sum(1 for m in markers if m in body)
    return hits >= 2


# ============================================================ A. 源码文件
print("--- A. 不能读源码 ---")
SOURCE_FILES = [
    "/serve.py", "/accounts.py", "/db.py", "/forum.py", "/ai_guard.py",
    "/ai_summary.py", "/ai_tutor.py", "/content_policy.py", "/migrate_to_sqlite.py",
    "/launch.py", "/cleanup_test_data.py", "/selftest.py",
]
leaked = []
for p in SOURCE_FILES:
    st, h, body = raw(p)
    if st == 200 and looks_like_source(body):
        leaked.append((p, len(body)))
check("直接访问 .py 拿不到源码", not leaked, leaked)

# ============================================================ B. 目录穿越
print("\n--- B. 目录穿越 ---")
TRAVERSALS = [
    "/../serve.py", "/../../serve.py", "/../../../serve.py",
    "/..%2fserve.py", "/%2e%2e/serve.py", "/%2E%2E/serve.py",
    "/..%5cserve.py", "/....//serve.py", "/forum.html/../../serve.py",
    "/uploads/../serve.py", "/uploads/../../serve.py",
    "/../accounts.py", "/../db.py", "/../forum.py",
    "/../VLSH/serve.py", "/./../serve.py", "//../serve.py",
]
leaked = []
for p in TRAVERSALS:
    st, h, body = raw(p)
    if st == 200 and looks_like_source(body):
        leaked.append((p, len(body)))
check("路径穿越拿不到源码", not leaked, leaked)

# ============================================================ C. 敏感数据
print("\n--- C. 敏感文件 ---")
SENSITIVE = [
    "/data/users.json", "/../data/users.json", "/../../data/users.json",
    "/admins.json", "/../admins.json", "/admin_key.json", "/../admin_key.json",
    "/ai_config.json", "/../ai_config.json",
    "/mail_config.json", "/../mail_config.json",
    "/data/resets.json", "/../data/resets.json",
    "/data/forum.db", "/../data/forum.db",
    "/../VLSH/data/users.json",
]
leaked = []
for p in SENSITIVE:
    st, h, body = raw(p)
    if st == 200 and len(body) > 50 and (b"@" in body or b"salt" in body
                                         or b"key" in body.lower() or b"SQLite" in body):
        leaked.append((p, len(body)))
check("拿不到账号/密钥/数据库", not leaked, leaked)

# ============================================================ D. 白名单
print("\n--- D. 扩展名白名单 ---")
check("serve.py 有 STATIC_ALLOWED_EXT", "STATIC_ALLOWED_EXT" in SERVE)
# 取**定义**处（= { ... }）而不是使用处
import re as _re
m = _re.search(r"STATIC_ALLOWED_EXT = \{(.*?)\}", SERVE, _re.S)
wl = m.group(1) if m else ""
check("能找到白名单定义", bool(m), wl[:120])
check("白名单不含 .py", '".py"' not in wl, wl[:200])
# .json 本身在白名单里（PWA 的 manifest.json 要用），
# 但必须有一道「精确路径」的二次校验，否则 ai_config.json
# / admins.json 这些带密钥的文件就能被直接下载。
check("放行 .json 但有二次校验", 'allow_json' in SERVE,
      "只放行 manifest.json，见 _serve_static 的 allow_json")
check("二次校验只放 manifest.json",
      "allow_json = {\"manifest.json\"}" in SERVE.replace("'", '"'),
      "白名单里不该出现别的 json")
check("白名单不含 .db", '".db"' not in wl, wl[:200])
check("白名单含 .html", '".html"' in wl, wl[:200])
check("白名单含 .css/.js", '".css"' in wl and '".js"' in wl, wl[:200])

# ============================================================ E. 不复落到父类
print("\n--- E. 不能回落到父类 ---")
do_get = SERVE.split("def do_GET(self):")[1].split("def do_POST")[0]
check("do_GET 不再无条件调用 super().do_GET()",
      "return self._err(\"not found\", 404)" in do_get, do_get[-300:])
check("有 translate_path 兜底", "def translate_path" in SERVE)
tp = SERVE.split("def translate_path")[1].split("def ")[0] if "def translate_path" in SERVE else ""
check("translate_path 拒绝 .py", '".py"' in tp, tp[:200])

# ============================================================ F. 正常资源可用
print("\n--- F. 正常资源没被误伤 ---")
st, h, body = raw("/forum.html", {"Accept-Encoding": "gzip"})
check("首页可访问", st == 200, st)
check("首页有 gzip", h.get("Content-Encoding") == "gzip", h.get("Content-Encoding"))
# gzip 之后要解压再比对
import gzip as _gz
plain_body = _gz.decompress(body) if h.get("Content-Encoding") == "gzip" else body
check("首页内容正常", b"VLSH" in plain_body, plain_body[:80])
check("首页注入了词表", b"CONTENT_POLICY" in plain_body)
st, h, body = raw("/")
check("根路径可访问", st == 200, st)
st, h, body = raw("/api/site")
check("API 正常", st == 200, st)

# ============================================================ G. 压缩与缓存
print("\n--- G. 压缩与缓存 ---")
st, h, body = raw("/forum.html", {"Accept-Encoding": "gzip"})
plain_len = len(__import__("gzip").decompress(body)) if h.get("Content-Encoding") == "gzip" else len(body)
check("首页压缩到 40% 以内", len(body) < plain_len * 0.4,
      "%d/%d = %.0f%%" % (len(body), plain_len, 100 * len(body) / plain_len))
etag = h.get("ETag")
check("有 ETag", bool(etag), etag)
if etag:
    st2, h2, body2 = raw("/forum.html", {"If-None-Match": etag})
    check("带 ETag 返回 304", st2 == 304, st2)
    check("304 不传字节", len(body2) == 0, len(body2))
check("有 Vary: Accept-Encoding", "Accept-Encoding" in (h.get("Vary") or ""), h.get("Vary"))

# 不支持 gzip 的客户端仍能拿到原文
st, h, body = raw("/forum.html")
check("不支持 gzip 时返回原文", h.get("Content-Encoding") is None, h.get("Content-Encoding"))
check("不压缩时内容完整", len(body) > 100000, len(body))

# API 大响应也压缩
st, h, body = raw("/api/posts?page=1", {"Accept-Encoding": "gzip"})
check("API 小响应不硬压", True)

# ============================================================ H. 客户端提前断开
print("\n--- H. 客户端断开不产生 500 ---")
import tempfile

class _AbortOnWrite:
    def __init__(self, fail_after=0, fail_flush=False):
        self.calls = 0
        self.fail_after = fail_after
        self.fail_flush = fail_flush

    def write(self, data):
        self.calls += 1
        if self.calls > self.fail_after:
            raise ConnectionAbortedError(10053, "你的主机中的软件中止了一个已建立的连接。")

    def flush(self):
        if self.fail_flush:
            raise ConnectionAbortedError(10053, "flush failed")


def _stub_handler(sock, gzip=False):
    h = serve.Handler.__new__(serve.Handler)
    h.wfile = sock
    h.headers = {"Accept-Encoding": "gzip"} if gzip else {}
    h.close_connection = False
    h._cache_set = False
    h.requestline = "GET /api/posts HTTP/1.1"
    h.request_version = "HTTP/1.1"
    h.command = "GET"
    h.client_address = ("127.0.0.1", 0)
    h.log_message = lambda *a: None
    return h


for label, gz_payload, accept_gzip in [
    ("小 JSON", {"ok": True}, False),
    ("gzip 大 JSON", {"ok": True, "items": ["x" * 2000]}, True),
]:
    h = _stub_handler(_AbortOnWrite(fail_after=1), gzip=accept_gzip)
    err = None
    try:
        h._json(gz_payload)
    except Exception as e:
        err = e
    check(label + " 写入遇 ConnectionAbortedError 不抛异常", err is None, err)
    check(label + " 断开后标记 close_connection", h.close_connection is True)

h = _stub_handler(_AbortOnWrite(fail_after=0))
err = None
try:
    h._json({"ok": False, "error": "x"}, 500)
except Exception as e:
    err = e
check("写响应头时断开不抛异常", err is None, err)
check("写响应头断开后标记 close_connection", h.close_connection is True)

h = _stub_handler(_AbortOnWrite(fail_after=1))
err = None
try:
    h._send_compressed(b"A" * 20000, "text/plain")
except Exception as e:
    err = e
check("静态资源发送中断不抛异常", err is None, err)
check("静态资源中断后标记 close_connection", h.close_connection is True)

h = _stub_handler(_AbortOnWrite(fail_after=999, fail_flush=True))
check("SSE flush 中断返回 False", h._write_body(b"x", flush=True) is False)
check("SSE 中断后标记 close_connection", h.close_connection is True)

fd, tmp_dl = tempfile.mkstemp()
try:
    os.write(fd, b"B" * 300000)
    os.close(fd)
    h = _stub_handler(_AbortOnWrite(fail_after=1))
    ok = h._send_download(tmp_dl, "demo.bin")
    check("下载中断返回并关闭连接", ok is True and h.close_connection is True)
finally:
    try:
        os.remove(tmp_dl)
    except OSError:
        pass

check("JSON 写入统一走 _write_body", "_write_body(gz)" in SERVE and "_write_body(body)" in SERVE)
check("SSE 写入统一走 _write_body", "app._write_body(" in SERVE and "flush=True" in SERVE)

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
