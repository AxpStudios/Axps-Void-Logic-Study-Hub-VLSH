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
r"""
流式输出回归

覆盖：
  A. 后端流式接口能拿到 SSE 事件
  B. 事件格式正确（Content-Type / 不压缩 / X-Accel-Buffering）
  C. 是渐进到达的，不是一次性到
  D. 落库正确（完成后才有记录）
  E. Markdown 列表解析修复
"""
import io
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

import colorlog as cl   # noqa: E402

BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
ROOT = HERE
FAILS = []

# ---- 收尾兜底
#
# 脚本末尾那段清理只在正常跑到底时执行；中途任何 assert / 网络异常都会跳过去，
# 测试账号和它名下的会话就永久留在库里（真实发生过多次孤儿会话）。
# atexit 覆盖正常结束、sys.exit、未捕获异常、Ctrl-C —— 只有 SIGKILL 拦不住。
import atexit as _atexit

_TEST_NAMES = []       # 本套件注册过的账号名
_TEST_SIDS = []        # 本套件产生过的会话 id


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
            # 先按账号名收 uid —— 带随机后缀，不会撞到真实用户
            for _uid, _v in list(_u.items()):
                if _v.get("name") in _names:
                    _uids.append(_uid)
                    _u.pop(_uid)
            # 会话按 uid 反查，不依赖 sessionId 有没有被登记上
            for _uid in _uids:
                for _row in _c.execute(
                        "SELECT id FROM chat_sessions WHERE uid=?", (_uid,)).fetchall():
                    if _row["id"] not in _TEST_SIDS:
                        _TEST_SIDS.append(_row["id"])
            _acct.save_users(_u)
        for _sid in _TEST_SIDS:                     # 先删会话（连同消息）
            try:
                _db.delete_session(_sid)
            except Exception:
                pass
    except Exception:
        pass


_atexit.register(_purge_test_data)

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
SERVE = io.open(os.path.join(ROOT, "serve.py"), encoding="utf-8").read()
AIS = io.open(os.path.join(ROOT, "ai_summary.py"), encoding="utf-8").read()
TUTOR = io.open(os.path.join(ROOT, "ai_tutor.py"), encoding="utf-8").read()


def check(name, cond, extra=""):
    line = ("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else "")
    print(cl.ok(line) if cond else cl.err(line))
    if not cond:
        FAILS.append(name)


def call(method, path, body=None, token=None, timeout=60):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


# ============================================================ A. 代码层面
print("--- A. 实现检查 ---")
check("ai_summary 有 ask_msgs_stream", "def ask_msgs_stream(" in AIS)
check("有 _stream_glm", "def _stream_glm(" in AIS)
check("有 _stream_deepseek", "def _stream_deepseek(" in AIS)
check("两个后端共用 _stream_openai", "def _stream_openai(" in AIS)
check("GLM 流式用 stream:True", '"stream": True' in AIS)
check("serve.py 有 /api/chat/stream", '"/api/chat/stream"' in SERVE)
check("响应头是 text/event-stream", "text/event-stream" in SERVE)
check("设了 X-Accel-Buffering", "X-Accel-Buffering" in SERVE)
check("有 no-transform（防压缩缓冲）", "no-transform" in SERVE)
# 路由迁移后 self. 变成了 app.（处理函数拿 Handler 当参数），
# 两种写法都算对
check("每次写都 flush",
      "self.wfile.flush()" in SERVE or "app.wfile.flush()" in SERVE)
check("tutor 抽出 build_messages", "def build_messages(" in TUTOR)
check("流式和非流式共用参数",
      "MAX_TOKENS" in TUTOR and "TEMPERATURE" in TUTOR)

# 前端
check("前端用 /api/chat/stream", "api/chat/stream" in HTML)
check("前端用 getReader 读流", "getReader" in HTML)
check("用 requestAnimationFrame 合并渲染", "requestAnimationFrame" in HTML)
check("按 SSE 空行切事件", "indexOf('\\n\\n')" in HTML)
check("气泡有 .md-body 容器", "md-body').classList" not in HTML and
      '"md-body"' in HTML)

# ---- 连接管理：SSE 必须声明 Connection: close
#
# 没有 Content-Length 也没有 chunked 的响应，
# HTTP/1.1 只能靠「连接关闭」界定结束。
# 之前写 keep-alive —— 浏览器不知道流什么时候完，
# reader.read() 永远不返回 done，前端外层循环挂死，
# 按钮停在"发送中"，第二次就发不出去。
check("SSE 用 Connection: close", 'send_header("Connection", "close")' in SERVE)
check("SSE 不用 keep-alive",
      'send_header("Connection", "keep-alive")' not in SERVE)
check("SSE 设置 close_connection",
      "self.close_connection = True" in SERVE
      or "app.close_connection = True" in SERVE)
check("SSE 说明为什么用 close",
      "只能靠「连接关闭」" in SERVE or "靠「连接关闭」" in SERVE)

# ---- 前端：流读取必须能正确退出
check("前端有 finished 标志", "let finished = false" in HTML)
check("done 后主动 cancel", "finished = true" in HTML and
      "reader.cancel()" in HTML)
check("外层循环检查 finished",
      "while (!finished)" in HTML or "while(!finished)" in HTML)
check("有读流超时保护", "90000" in HTML)
check("finally 里清 sending", "chat.sending = false;" in HTML)
check("finally 里恢复按钮", "$('btnChatSend').disabled = false;" in HTML)

# ============================================================ B. Markdown 列表
print("\n--- B. Markdown 列表 ---")
# 列表项之间有空行时，不应被切成多个列表
check("空行时向前看", "下一个非空行还是同类列表项" in HTML)
check("closeLists 不重复补 </li>", "不能再补 </li>" in HTML or "不能再补" in HTML)

# 用 node 实测渲染（如果可用）
import subprocess
NODE = r"C:\Program Files\nodejs\node.exe"
if os.path.isfile(NODE):
    # 只截取渲染必需的最小范围：
    #   MD_KEYWORDS / LANG_ALIAS / escHtml / inline / closeLists / renderMarkdown
    # 原来截到「附件」注释之前，会把几十个依赖 $ / api / toast 的函数一起塞进去，
    # 那些在外面没有定义，脚本一跑就崩 —— 之前能过是运气，
    # 加一个 highlightWithHljs 就暴露了。
    src_i = HTML.find("const MD_KEYWORDS")
    src_j = HTML.find("  function bindMarkdown(", src_i)
    if src_j < 0:
        src_j = HTML.find("  // ---------------------------------------------------------------- 附件")
    md_src = HTML[src_i:src_j]
    tmp = os.path.join(os.environ.get("TEMP", "."), "_md_check.js")
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write("// node 里没有 window / document，补个最小替身\n"
                "globalThis.window = { addEventListener(){} };\n"
                "globalThis.document = { querySelectorAll(){ return []; } };\n"
                "const src = " + json.dumps(md_src) + ";\n"
                "const {renderMarkdown} = new Function('toast', src + "
                "'; return {renderMarkdown};')(function(){});\n"
                "const cases = [\n"
                "  ['1. a\\n\\n2. b\\n\\n3. c', 1, 3],\n"
                "  ['- a\\n\\n- b', 1, 2],\n"
                "  ['1. a\\n2. b', 1, 2],\n"
                "  ['1. a\\n2. b\\n\\n正文\\n\\n1. c', 2, 3],\n"
                "];\n"
                "let bad = 0;\n"
                "for (const [md, wantLists, wantItems] of cases) {\n"
                "  const out = renderMarkdown(md);\n"
                "  const lists = (out.match(/<ol /g) || []).length + (out.match(/<ul /g) || []).length;\n"
                "  const items = (out.match(/<li>/g) || []).length;\n"
                "  const extraClose = (out.match(/<\\/li>/g) || []).length - items;\n"
                "  if (lists !== wantLists || items !== wantItems || extraClose !== 0) {\n"
                "    bad++;\n"
                "    console.log('BAD', JSON.stringify(md), 'lists=' + lists, 'items=' + items, 'extra=' + extraClose);\n"
                "  }\n"
                "}\n"
                "console.log('RESULT:' + bad);\n")
    try:
        out = subprocess.run([NODE, tmp], capture_output=True, text=True,
                             timeout=60).stdout
        m = [ln for ln in out.splitlines() if ln.startswith("RESULT:")]
        bad = int(m[0].split(":")[1]) if m else -1
        check("列表渲染 4 个用例全对", bad == 0, out[:300])
    except Exception as e:
        check("列表渲染测试", False, str(e)[:100])
else:
    print("     [i] 没找到 node，跳过渲染实测")

# ============================================================ C. 流式接口实测
print("\n--- C. 流式接口 ---")
S = uuid.uuid4().hex[:6]
NAME = "st_" + S
_TEST_NAMES.append(NAME)
st, reg = call("POST", "/api/auth/register",
               {"name": NAME, "password": "pw123456",
                "phone": "13380818002", "handle": "st" + S})
TOK = reg.get("token")

if not TOK:
    print("     [i] 注册失败，跳过接口实测:", reg)
else:
    check("注册测试账号", bool(TOK))

    st_h, hh = call("GET", "/api/ai/status", token=TOK)
    ready = any(p.get("id") == "glm" and p.get("available")
                for p in (hh.get("providers") or []))
    if not ready:
        print("     [i] AI 未就绪，跳过流式实测")
    else:
        body = json.dumps({"message": "用三句话讲讲什么是导数"}).encode("utf-8")
        req = urllib.request.Request(BASE + "/api/chat/stream", data=body,
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", "Bearer " + TOK)

        t0 = time.time()
        first_at = None
        arrival_times = []
        text = ""
        last = {}
        headers = {}
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                headers = dict(r.headers)
                buf = ""
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        obj = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    if obj.get("t"):
                        if first_at is None:
                            first_at = time.time() - t0
                        arrival_times.append(time.time() - t0)
                        text += obj["t"]
                    if obj.get("done"):
                        last = obj
                        break
        except Exception as e:
            print("     请求异常:", str(e)[:80])

        check("响应是 event-stream",
              "text/event-stream" in (headers.get("Content-Type") or ""),
              headers.get("Content-Type"))
        check("没有 gzip 压缩",
              not headers.get("Content-Encoding"), headers.get("Content-Encoding"))
        check("有 X-Accel-Buffering: no",
              (headers.get("X-Accel-Buffering") or "").lower() == "no",
              headers.get("X-Accel-Buffering"))
        check("收到内容", len(text) > 20, len(text))
        check("收到 done 事件", bool(last.get("done")), last)
        if last:
            check("done 里的 reply 与拼接一致",
                  last.get("reply") == text.strip(), last.get("reply", "")[:60])
            check("done 带 sessionId", bool(last.get("sessionId")), last)
            if last.get("sessionId"):
                _TEST_SIDS.append(last["sessionId"])

        # 渐进性：多个片段在不同时刻到达
        if len(arrival_times) >= 3:
            spread = arrival_times[-1] - arrival_times[0]
            check("片段是渐进到达的", spread > 0.05 and len(arrival_times) > 5,
                  {"n": len(arrival_times), "spread": round(spread, 3)})
            check("首字延迟 < 3 秒", (first_at or 99) < 3.0, round(first_at or 99, 2))
            print("      片段数 %d，首字 %.2fs，总 %.2fs"
                  % (len(arrival_times), first_at or 0, time.time() - t0))
        else:
            check("片段是渐进到达的", False, len(arrival_times))

        # 落库
        time.sleep(0.4)
        st_s, ss = call("GET", "/api/chat/sessions", token=TOK)
        check("对话已落库", len(ss.get("sessions") or []) >= 1, ss)
        for _s in (ss.get("sessions") or []):
            if _s.get("id") and _s["id"] not in _TEST_SIDS:
                _TEST_SIDS.append(_s["id"])

    # 参数校验
    st_e, e = call("POST", "/api/chat/stream", {"message": ""}, TOK)
    check("空消息被拒", not e.get("ok"), e)
    st_e2, e2 = call("POST", "/api/chat/stream", {"message": "x" * 5000}, TOK)
    check("超长消息被拒", not e2.get("ok"), e2)

    # 清理（atexit 里也有一份，这里先删干净，避免残留到下次运行）
    _purge_test_data()
    _TEST_NAMES.clear()
    _TEST_SIDS.clear()

print()
print(cl.ok("FAILED: 0") if not FAILS else cl.err("FAILED: %d" % len(FAILS)))
sys.exit(1 if FAILS else 0)
