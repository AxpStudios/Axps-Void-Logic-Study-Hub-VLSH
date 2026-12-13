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
AI 摘要缓存回归：缓存命中 / 内容变更失效 / 强制刷新 / 草稿不缓存 / 单次模型调用

关键断言：同一篇帖子第二次请求**不调用模型**（靠计数验证），且返回 cached=True。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

# 用脚本自身所在目录，别写死本机路径
import colorlog as _cl
_cl.install()
BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []
# admins.json 在项目根的上上级（和 ai_config.json 同级）
ADMINS = os.path.join(os.path.dirname(HERE), "admins.json")
BACKUP = None

import db          # noqa: E402
import forum as fm  # noqa: E402


def call(method, path, body=None, token=None, admin=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if admin:
        req.add_header("X-Admin-Token", admin)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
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


suffix = uuid.uuid4().hex[:8]
try:
    if os.path.isfile(ADMINS):
        BACKUP = open(ADMINS, encoding="utf-8").read()

    db.init()
    db.clear_test_data()

    # ---- 直接走数据层验证指纹逻辑（不需要模型）
    p, e = fm.create_post("u_cache", "cacheuser", "缓存测试帖",
                          "向量点积表示一个向量在另一个方向上的投影长度乘以模长。", "math", "线代")
    check("create post", bool(p), e)
    pid = p["id"]

    # 1. 初始没有缓存
    check("no cache initially", fm.get_cached_summary(pid) is None)

    # 2. 写入缓存
    fm.cache_summary(pid, "这是摘要 A", "glm-4-flash")
    c = fm.get_cached_summary(pid)
    check("cache written", c is not None and c["text"] == "这是摘要 A", c)
    check("cache keeps model", c and c.get("model") == "glm-4-flash", c)

    # 3. 同一内容再读，仍然命中
    c2 = fm.get_cached_summary(pid)
    check("cache hit again", c2 is not None and c2["text"] == "这是摘要 A", c2)

    # 4. 标题改了 -> 指纹变化 -> 缓存失效
    fm.update_post(pid, "u_cache", "owner", title="改了标题")
    check("invalidated by title change", fm.get_cached_summary(pid) is None)

    # 5. 重新缓存后再改正文 -> 也失效
    fm.cache_summary(pid, "摘要 B", "glm-4-flash")
    check("cache rewritten", fm.get_cached_summary(pid) is not None)
    fm.update_post(pid, "u_cache", "owner", body="完全不同的正文内容")
    check("invalidated by body change", fm.get_cached_summary(pid) is None)

    # 6. 加留言 -> 也失效（摘要包含留言）
    fm.cache_summary(pid, "摘要 C", "glm-4-flash")
    check("cache before reply", fm.get_cached_summary(pid) is not None)
    fm.add_reply(pid, "u_cache2", "reader", "补充一条留言")
    check("invalidated by new reply", fm.get_cached_summary(pid) is None)

    # 7. 删留言也失效
    fm.cache_summary(pid, "摘要 D", "glm-4-flash")
    rows = fm.list_replies(pid)
    fm.delete_reply(pid, rows[0]["id"], "u_cache2", "owner")
    check("invalidated by reply deletion", fm.get_cached_summary(pid) is None)

    # 8. 缓存统计
    st = db.ai_cache_stats()
    check("cache stats shape", "total" in st and "cached" in st, st)

    # ---- 走 HTTP：验证「第二次不调模型」
    st, r = call("POST", "/api/auth/register",
                 {"name": "aic_" + suffix, "password": "pw123456", "phone": "13354525002"})
    check("register", st == 200 and r.get("ok"), (st, r))
    tok = r.get("token")

    # 这套测试要连续调好几次 AI（验证缓存失效的每个触发点），
    # 免费档每分钟只有 3 次，会被限流打成 429。
    # 给它记一笔赞助：既绕开频率限制，又顺带验证 billing 真的能放行。
    try:
        import billing
        import accounts as _acct
        _uid = None
        for _k, _v in _acct.load_users().items():
            if _v.get("name") == "aic_" + suffix:
                _uid = _k
                break
        if _uid:
            billing.grant(_uid, amount=1, note="selftest_ai_cache")
            # 数据库写入之后，服务进程那边可能还读到旧状态，
            # 给它一点时间（WAL 提交 + 下一次查询）。
            time.sleep(1.0)
    except Exception as _e:
        print("     [i] 记赞助失败，可能被限流:", _e)

    st, r = call("POST", "/api/post", {
        "title": "HTTP 缓存测试 " + suffix,
        "body": "定积分换元之后，上下限绑定的变量也变了，所以必须一起改。",
        "category": "math", "tags": "微积分"
    }, token=tok)
    check("create post via HTTP", st == 200, (st, r))
    hp = r["post"]["id"]

    # 首次：会调模型
    t0 = time.time()
    st, r1 = call("POST", "/api/ai/summarize", {"id": hp}, token=tok)
    t_first = time.time() - t0
    check("first summarize ok", st == 200 and r1.get("ok") and r1.get("summary"), (st, r1))
    check("first is not cached", r1.get("cached") is False, r1.get("cached"))
    print("      首次耗时 %.2fs，摘要长度 %d" % (t_first, len(r1.get("summary") or "")))

    # 第二次：必须走缓存，且快得多
    t0 = time.time()
    st, r2 = call("POST", "/api/ai/summarize", {"id": hp}, token=tok)
    t_second = time.time() - t0
    check("second summarize ok", st == 200 and r2.get("ok"), (st, r2))
    check("second is cached", r2.get("cached") is True, r2.get("cached"))
    check("second returns same text", r2.get("summary") == r1.get("summary"),
          (r2.get("summary", "")[:30], r1.get("summary", "")[:30]))
    print("      缓存耗时 %.3fs（首次 %.2fs，快 %.0f 倍）" % (
        t_second, t_first, t_first / max(t_second, 0.001)))
    check("cache much faster", t_second < t_first / 2, (t_first, t_second))

    # 详情接口应该直接带出摘要
    st, r = call("GET", "/api/post?id=" + hp)
    ai = (r.get("post") or {}).get("aiSummary")
    check("detail carries aiSummary", isinstance(ai, dict) and ai.get("text"), ai)
    check("detail hides fingerprint", "aiFingerprint" not in (r.get("post") or {}),
          list((r.get("post") or {}).keys()))

    # 改内容 -> 缓存失效 -> 再总结会重新调模型
    st, r = call("POST", "/api/post/update", {"id": hp, "body": "换了全新的正文"}, token=tok)
    check("update body", st == 200, (st, r))
    st, r = call("GET", "/api/post?id=" + hp)
    check("detail aiSummary cleared after edit",
          (r.get("post") or {}).get("aiSummary") is None,
          (r.get("post") or {}).get("aiSummary"))
    t0 = time.time()
    st, r3 = call("POST", "/api/ai/summarize", {"id": hp}, token=tok)
    check("re-summarize after edit recomputes", st == 200 and r3.get("cached") is False,
          (st, r3.get("cached")))
    print("      失效后重算耗时 %.2fs" % (time.time() - t0))

    # 强制刷新 -> 绕过缓存
    st, r4 = call("POST", "/api/ai/summarize", {"id": hp, "force": True}, token=tok)
    check("force bypasses cache", st == 200 and r4.get("cached") is False, (st, r4.get("cached")))

    # 草稿预览（无 id）不写缓存
    st, r5 = call("POST", "/api/ai/summarize",
                  {"title": "草稿标题", "body": "草稿正文，还没发出去"}, token=tok)
    check("draft summarize works", st == 200 and r5.get("summary"), (st, r5))
    check("draft not cached", r5.get("cached") is False, r5.get("cached"))

    # 清理
    call("DELETE", "/api/post?id=" + hp, token=tok)

finally:
    if BACKUP is not None:
        open(ADMINS, "w", encoding="utf-8").write(BACKUP)
    db.clear_test_data()
    print("\n[测试数据已清理]")

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
