# -*- coding: utf-8 -*-
"""新功能（画像/组卷/路线图/知识点/代码报错）的权限与数据边界回归。"""
import os, sys, json, uuid, tempfile, urllib.request, urllib.error, subprocess
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
import colorlog as _cl; _cl.install()
import accounts as acct, db, forum as fm, ai_tools
BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []
def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond: FAILS.append(name)
def call(path, method="GET", body=None, tok=None):
    if path.endswith('/api/auth/register') and isinstance(body,dict) and not body.get('email'):
        raise ValueError('Registration tests require a disposable root / ASS_TEST_MODE=1 and test email.')
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if tok: req.add_header("Authorization", "Bearer " + tok)
    try:
        with urllib.request.urlopen(req, timeout=40) as r: return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try: return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except Exception: return e.code, {}
# 1. 解析重试最多 2 次调用（用假 ask_msgs 计数）
seq = ["不是 JSON", '{"tags": [], "concepts": ["测试"]}']; calls = []; orig = ai_tools.ai.ask_msgs
def fake(*args, **kw):
    calls.append(kw.get("retries")); return True, seq[len(calls) - 1], {}
ai_tools.ai.load_config = lambda: dict(ai_tools.ai.DEFAULT_CONFIG, enabled=True, api_key='qa-only')
try:
    ok, res = ai_tools.post_tags_concepts("标题", "正文")
    check("JSON retry makes at most 2 calls", ok and len(calls) == 2 and calls == [0, 0], (ok, calls))
finally:
    ai_tools.ai.ask_msgs = orig
    ai_tools.ai.load_config = ai_tools.ai._file_defaults
# 1b. 发版前文案/入口回归（纯本地，不依赖模型）
h = open(os.path.join(ROOT, "forum.html"), encoding="utf-8").read()
aicfg = open(os.path.join(ROOT, "ai_config.example.json"), encoding="utf-8").read()
check("retired GLM removed from UI/config/defaults",
      "glm-4.7-flash" in h and "claude-sonnet-5-6" in h
      and "gpt-6.2-sol" in h and "glm-4.7-flash" in aicfg and "glm-4.5-flash" not in aicfg, "stale model string")
check("pay QR wording has no local absolute path",
      "D:\\ltcs" not in h and "pay-qr.png" not in h and "收款码由站长在后台配置" in h)
check("forgot ids unique", h.count('id="fCode"') == 1 and 'id="forgotFCode"' in h)
check("recovery wording email-only", "邮箱（用于找回密码）" in h and "二选一" not in h)
check("no default admin key wording", "默认密钥" not in h and "恢复为默认密钥" not in h)
check("timer copy matches server-side timing", "时间照样算" not in h and "切走也会继续计时" in h)
check("today recommendation UI exists", 'id="todayRec"' in h)
check("post tag and sandbox explainer entries exist",
      "/api/ai/post-tags" in h and "AI 解释报错" in h)

# 2. 注册测试用户
suffix = uuid.uuid4().hex[:8]; name = "t_" + suffix
msg = "t_" + uuid.uuid4().hex[:8]; mail = msg + "@example.com"
st, r = call("/api/auth/register", "POST", {"name": name, "email": mail, "password": "pw123456", "phone": "131" + str(int(str(suffix).replace("a", "1").replace("b", "2").replace("c", "3").replace("d", "4").replace("e", "5").replace("f", "6"), 16))[-8:].zfill(8)})
tok = r.get("token")
if not tok: raise SystemExit("cannot register test user: %s" % r)
u = next(v for v in acct.load_users().values() if v.get("name") == name); uid = u["id"]
try:
    # 画像两次 GET 都命中缓存不 500
    check("profile GET cache", call("/api/me/ai-profile", tok=tok)[0] == 200 and call("/api/me/ai-profile", tok=tok)[0] == 200)
    # 代码错误长度边界
    check("code error length limit", call("/api/ai/code-error", "POST", {"code": "x" * 12001, "error": "e"}, tok)[0] == 413)
    check("code error error limit", call("/api/ai/code-error", "POST", {"code": "x", "error": "e" * 3001}, tok)[0] == 413)
    # 作文长度与类型
    check("feedback length limit", call("/api/ai/feedback", "POST", {"text": "a" * 4001}, tok)[0] == 400)
    check("feedback type", call("/api/ai/feedback", "POST", {"text": ["x"]}, tok)[0] == 400)
    # 画像每日配额普通用户 2 次
    codes = [call("/api/me/ai-profile/refresh", "POST", {}, tok)[0] for _ in range(3)]
    check("profile refresh quota 2/day", codes[0] == 200 and codes[1] == 200 and codes[2] == 429, codes)
    # 路线图仅本人可 toggle；非法 step 不写入
    rm = db.roadmap_add(uid, "测试目标", [{"week": 1, "theme": "t", "tasks": ["a"], "posts": []}])
    check("roadmap own toggle", call("/api/roadmaps/toggle", "POST", {"id": rm["id"], "step": 0}, tok)[0] == 200)
    check("roadmap invalid step", call("/api/roadmaps/toggle", "POST", {"id": rm["id"], "step": 99}, tok)[0] == 400)
    other = db.roadmap_add("u_other_not_a_real_user", "x", [{"week": 1, "theme": "t", "tasks": ["a"], "posts": []}])
    check("roadmap other rejected toggle", call("/api/roadmaps/toggle", "POST", {"id": other["id"], "step": 0}, tok)[0] == 400)
    call("/api/roadmaps/delete", "POST", {"id": other["id"]}, tok)
    check("roadmap other not deleted", db.roadmap_get("u_other_not_a_real_user", other["id"]) is not None)
    # 组卷：客户端不能篡改题目/答案；响应不含正确；重复提交拒绝；错题去重一张
    qs = [{"question": "一加一等于几？", "options": ["2", "3"], "answer": 0, "explain": "x"},
          {"question": "2x=4", "options": ["1", "2"], "answer": 1, "explain": "x"}]
    ckey = "paper|%s|%s|5" % (uid, "安全测试题"); db.ai_cache_put(ckey, "paper", uid, {"questions": qs}, ttl_seconds=86400)
    st, saved = call("/api/quiz/save", "POST", {"topic": "安全测试题", "count": 5, "questions": [{"options": ["hijack"], "answer": 0}]}, tok)
    p = saved.get("paper") or {}; pid = p.get("id", "")
    check("save takes server questions", st == 200 and all(set(x) == {"question", "options"} for x in p.get("questions", [])), saved)
    check("save stores no client hijack", st == 200 and p.get("questions", [{}])[0].get("options") == ["2", "3"], p)
    st, got = call("/api/quiz/paper?id=" + pid, tok=tok)
    gq = (got.get("paper") or {}).get("questions", [])
    check("paper read hides answers", st == 200 and all("answer" not in x and "explain" not in x for x in gq), got)
    st, grade = call("/api/quiz/submit", "POST", {"id": pid, "answers": [1, 1]}, tok)
    check("submit grades server answers", st == 200 and grade.get("right") == 1 and grade.get("flashcards_added") == 1, grade)
    st2, again = call("/api/quiz/submit", "POST", {"id": pid, "answers": [0, 1]}, tok)
    check("submit twice rejected", st2 == 400, (st2, again))
    cards = [c for c in db.flash_list(uid, False, 20) if pid in (c.get("question") or "")]
    check("wrong card added once", len(cards) == 1, len(cards))
    # 修改正文清除知识点；知识点去重
    post, err = fm.create_post(uid, name, "知识点测试", "二次函数和方程", "math", [])
    check("create own post", bool(post), err)
    if post:
        db.post_concepts_set(post["id"], ["二次函数", " 二次函数 ", "二次函数"])
        check("concept dedup", db.post_concepts_get(post["id"]) == ["二次函数"], db.post_concepts_get(post["id"]))
        fm.update_post(post["id"], uid, None, body="新的正文内容")
        check("edit clears concepts", db.post_concepts_get(post["id"]) == [])
    # 空库建表 41（不含 FTS shadow）
    fd, tmp = tempfile.mkstemp(suffix=".db"); os.close(fd); os.remove(tmp)
    oldf = db.DB_FILE; db.DB_FILE = tmp; db._initialized = False
    try:
        db.init(); c = db._connect()
        n = c.execute("select count(*) from sqlite_master where type='table' and name not like 'posts_fts_%'").fetchone()[0]
        check("fresh DB has 45 tables (excluding FTS shadow tables)", n == 45, n)
        check("fresh DB has posts_fts", bool(c.execute("select 1 from sqlite_master where name='posts_fts'").fetchone()))
    finally:
        db._initialized = False; db.DB_FILE = oldf
        try: db._local.conn = None
        except Exception: pass
        for x in (tmp, tmp + "-wal", tmp + "-shm"):
            try: os.remove(x)
            except Exception: pass
finally:
    try:
        # 只清本次测试用户及其数据
        conn = db._connect(); users = acct.load_users(); users.pop(uid, None); acct.save_users(users)
        for tbl in ("flashcards", "quiz_papers", "ai_feedback", "study_roadmaps", "user_ai_profile", "user_profile_quota", "user_daily_picks", "sponsors"):
            try: conn.execute("DELETE FROM %s WHERE uid=?" % tbl, (uid,))
            except Exception: pass
    except Exception: pass
    db.clear_test_data()

# 1c. 验证码/密钥的离线边界（不改动真实数据文件）
import tempfile as _tf, shutil as _sh
_orig_key = acct.load_owner_key
_tmp = _tf.mkdtemp(prefix="aicfg_")
try:
    acct.EMAIL_SEND_LOG_FILE = os.path.join(_tmp, "email_send_log.json")
    email = "t_%s@example.com" % uuid.uuid4().hex[:8]
    ok1, _ = acct._send_allowed(email, "127.0.0.1")
    acct._send_mark(email, "127.0.0.1")
    ok2, why = acct._send_allowed(email, "127.0.0.1")
    check("sendcode first allowed then minute-blocked", ok1 and not ok2 and "频繁" in why, (ok1, ok2, why))
    # missing key denies unlock, ensure generates random and never reuses
    acct.KEY_FILE = os.path.join(_tmp, "admin_key.json")
    check("missing admin key denies unlock", acct.check_owner_key("anything", "127.0.0.9")[0] is False)
    k1, gen1 = acct.ensure_owner_key(); k2, gen2 = acct.ensure_owner_key()
    check("admin key random-generated once", gen1 and not gen2 and k1 == k2 and k1.startswith("vls"), (gen1, gen2))
    os.remove(acct.KEY_FILE)
    k3, gen3 = acct.ensure_owner_key()
    check("deleted admin key regenerates a new random key", gen3 and k3 != k1)
finally:
    acct.KEY_FILE = os.path.join(acct.DATA_ROOT, "admin_key.json")
    acct.EMAIL_SEND_LOG_FILE = os.path.join(acct.DATA_DIR, "email_send_log.json")
    _sh.rmtree(_tmp, ignore_errors=True)

print("\nFAILED: %d" % len(FAILS)); sys.exit(1 if FAILS else 0)
