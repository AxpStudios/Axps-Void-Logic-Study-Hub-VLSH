# -*- coding: utf-8 -*-
r"""
站点洞察回归

这张面板要出错的点很集中，测试也照这些点写：

1. **时间戳单位不统一**
   posts / replies / focus_sessions / review_logs 存**毫秒**，
   checkins / points_ledger 存**秒**。按错单位算，时间窗永远是空的
   或者把 1970 年也算进来。这个坑在学习提醒的幂等判断上翻过车。

2. **日期必须补零**
   GROUP BY 出来只有有数据的日期。前端柱状图按数组下标画，
   少几天就会把 12-01 和 12-05 连在一起，看起来中间一直在活动。

3. **除零**
   环形图的 arc 长度 = 周长 × 占比。总数是 0 时占比无意义，
   必须提前拦掉，否则 NaN 会写进 stroke-dasharray，整张图变空白。

4. **days 夹取**
   7..180。传 9999 要夹到 180，传 abc 要退回 30，不能崩。

5. **非零 baseline 的稳定性**
   这些断言用「存在性 + 类型 + 边界」而不是写死数字，
   因为数据库里的数据会随开发和清理变化。
"""
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "tools"))

import colorlog as _cl
_cl.install()
import db  # noqa: E402

BASE = os.environ.get("ASS_BASE", "http://127.0.0.1:8921")
FAILS = []


def check(name, cond, extra=""):
    line = ("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else "")
    print(_cl.ok(line) if cond else _cl.err(line))
    if not cond:
        FAILS.append(name)


def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=40) as x:
            return x.status, json.loads(x.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


db.init()

# ============================================================ A. 结构完整
print("--- A. 返回结构 ---")

d = db.site_insights(30)
need = ("kpi", "window", "daily", "heat", "categories", "studyKinds",
        "postKinds", "topTags", "topAuthors", "topCategories",
        "recentPosts", "topPoints", "topFocus", "topReviews")
for k in need:
    check("有字段 %s" % k, k in d, list(d.keys())[:8])

check("days 回显", d["days"] == 30, d["days"])
check("kpi 是对象", isinstance(d["kpi"], dict), type(d["kpi"]))
for k in ("posts", "replies", "users", "focusMinutes", "reviews", "points"):
    check("kpi.%s 是非负整数" % k,
          isinstance(d["kpi"].get(k), int) and d["kpi"][k] >= 0, d["kpi"].get(k))

# ============================================================ B. 日期补零
print("\n--- B. 日期连续性 ---")

check("daily 长度等于天数", len(d["daily"]) == 30, len(d["daily"]))
check("heat 长度等于天数", len(d["heat"]) == 30, len(d["heat"]))

days_list = [x["day"] for x in d["daily"]]
check("daily 日期是升序", days_list == sorted(days_list), days_list[:3])
check("daily 无重复日期", len(set(days_list)) == len(days_list), len(set(days_list)))

# 相邻两天必须相差一天 —— 这是「补零」有没有做对的直接判据
import datetime as _dt
gaps = []
for i in range(1, len(days_list)):
    a = _dt.date.fromisoformat(days_list[i - 1])
    b = _dt.date.fromisoformat(days_list[i])
    gaps.append((b - a).days)
check("相邻两天间隔都是 1（补零生效）", all(g == 1 for g in gaps),
      [g for g in gaps if g != 1][:5])

check("最后一天是今天",
      days_list[-1] == _dt.date.today().isoformat(), days_list[-1])
check("heat 日期与 daily 一致",
      [x["day"] for x in d["heat"]] == days_list,
      "不一致")

# 每条都必须带齐计数字段，前端画柱状图要读
bad = [x for x in d["daily"] if not all(k in x for k in ("posts", "replies", "n"))]
check("daily 每条都有 posts/replies/n", not bad, bad[:2])
bad = [x for x in d["heat"] if not all(k in x for k in ("uv", "n"))]
check("heat 每条都有 uv/n", not bad, bad[:2])

# 天数换一个值，长度跟着变
d7 = db.site_insights(7)
check("days=7 时 daily 长 7", len(d7["daily"]) == 7, len(d7["daily"]))
check("days=7 时 heat 长 7", len(d7["heat"]) == 7, len(d7["heat"]))

# ============================================================ C. 参数夹取
print("\n--- C. days 夹取 ---")

check("days=1 夹到 7", db.site_insights(1)["days"] == 7, db.site_insights(1)["days"])
check("days=0 夹到 7", db.site_insights(0)["days"] == 7, db.site_insights(0)["days"])
check("days=9999 夹到 180", db.site_insights(9999)["days"] == 180,
      db.site_insights(9999)["days"])
check("days='abc' 退回 30", db.site_insights("abc")["days"] == 30,
      db.site_insights("abc")["days"])
check("days=None 退回 30", db.site_insights(None)["days"] == 30,
      db.site_insights(None)["days"])

# ============================================================ D. 时间窗真的生效
print("\n--- D. 时间窗 ---")

# 窗口内的帖子数不能大于总量
check("窗口内帖子 ≤ 总量",
      d["window"]["posts"] <= d["kpi"]["posts"],
      (d["window"]["posts"], d["kpi"]["posts"]))
check("窗口内回复 ≤ 总量",
      d["window"]["replies"] <= d["kpi"]["replies"],
      (d["window"]["replies"], d["kpi"]["replies"]))

# 180 天的窗口内数量必须 ≥ 30 天窗口，否则说明单位算错了
d180 = db.site_insights(180)
check("180 天窗口内帖子 ≥ 30 天窗口",
      d180["window"]["posts"] >= d["window"]["posts"],
      (d180["window"]["posts"], d["window"]["posts"]))

# daily 里所有天的总数，应该等于窗口内的动态总数
daily_sum = sum(x["n"] for x in d["daily"])
check("daily 求和 = window 发帖+回复",
      daily_sum == d["window"]["posts"] + d["window"]["replies"],
      (daily_sum, d["window"]["posts"] + d["window"]["replies"]))

# ============================================================ E. 分布数据
print("\n--- E. 分布 ---")

for k in ("categories", "studyKinds", "postKinds", "topTags", "topCategories"):
    items = d[k]
    check("%s 是列表" % k, isinstance(items, list), type(items))
    if items:
        check("%s 每项有 key 和 n" % k,
              all(("key" in x and "n" in x) for x in items), items[:1])
        check("%s 的 n 全是正整数" % k,
              all(int(x["n"]) > 0 for x in items), [x["n"] for x in items][:5])
        check("%s 按 n 降序" % k,
              [x["n"] for x in items] == sorted([x["n"] for x in items], reverse=True),
              [x["n"] for x in items][:5])

check("topTags 不超过 12", len(d["topTags"]) <= 12, len(d["topTags"]))
check("topAuthors 不超过 12", len(d["topAuthors"]) <= 12, len(d["topAuthors"]))
check("topCategories 不超过 12", len(d["topCategories"]) <= 12, len(d["topCategories"]))

# 分类分布求和 = 帖子总数
cat_sum = sum(x["n"] for x in d["categories"])
check("分类分布求和 = 帖子总数", cat_sum == d["kpi"]["posts"],
      (cat_sum, d["kpi"]["posts"]))

# 帖子类型三项求和 = 帖子总数
kind_sum = sum(x["n"] for x in d["postKinds"])
check("帖子类型求和 = 帖子总数", kind_sum == d["kpi"]["posts"],
      (kind_sum, d["kpi"]["posts"]))

# ============================================================ F. 排行
print("\n--- F. 排行榜 ---")

for k in ("topPoints", "topFocus", "topReviews", "topAuthors"):
    items = d[k]
    check("%s 是列表" % k, isinstance(items, list), type(items))
    if items:
        check("%s 每项有 uid/name/n" % k,
              all(all(f in x for f in ("uid", "name", "n")) for x in items),
              items[0])
        check("%s 的 n 降序" % k,
              [x["n"] for x in items] == sorted([x["n"] for x in items], reverse=True),
              [x["n"] for x in items])
        check("%s 不超过 8 条" % k, len(items) <= 8, len(items))

# ============================================================ G. 帖子卡墙
print("\n--- G. 最近帖子 ---")

rec = d["recentPosts"]
check("recentPosts 是列表", isinstance(rec, list), type(rec))
check("recentPosts 不超过 12", len(rec) <= 12, len(rec))
if rec:
    p0 = rec[0]
    for f in ("id", "title", "name", "replyCount", "chars", "kind"):
        check("帖卡有字段 %s" % f, f in p0, list(p0.keys()))
    check("帖卡 id 非空", bool(p0["id"]), p0["id"])
    # 按活跃时间倒序
    ts = [x.get("lastReplyAt") or x.get("createdAt") or 0 for x in rec]
    check("帖卡按活跃时间倒序", ts == sorted(ts, reverse=True), ts[:5])

# ============================================================ H. HTTP
print("\n--- H. HTTP 接口 ---")

st, r = get("/api/insights?days=30")
check("接口 200", st == 200 and r.get("ok"), (st, r.get("error")))
check("接口返回 days", r.get("days") == 30, r.get("days"))

st, r2 = get("/api/insights?days=9999")
check("HTTP 层也夹取到 180", r2.get("days") == 180, r2.get("days"))

st, r3 = get("/api/insights?days=abc")
check("非法 days 不崩", st == 200 and r3.get("ok"), (st, r3.get("error")))
check("非法 days 退回 30", r3.get("days") == 30, r3.get("days"))

# 缓存：两次请求结果必须一致
st, r4 = get("/api/insights?days=30")
check("两次请求结果一致（缓存不串数据）",
      json.dumps(r4, sort_keys=True) == json.dumps(r, sort_keys=True),
      "不一致")

# 不同 days 拿到不同长度
check("days=7 与 days=30 长度不同",
      len(r.get("daily", [])) != len(get("/api/insights?days=7")[1].get("daily", [])),
      "相同")

# 未登录也能看（这是全站统计，不是私有数据）
st, r5 = get("/api/insights")
check("未登录可访问", st == 200 and r5.get("ok"), (st, r5.get("error")))

# ============================================================ I. 前端
print("\n--- I. 前端 ---")


def read_page():
    h = open(os.path.join(HERE, "forum.html"), encoding="utf-8").read()
    cf = os.path.join(HERE, "style.css")
    if os.path.isfile(cf):
        h = ("<style>\n" + open(cf, encoding="utf-8").read() + "\n</style>\n") + h
    return h


HTML = read_page()
JS = re.findall(r"<script>(.*?)</script>", HTML, re.S)[0]

check("有 view-insights", 'id="view-insights"' in HTML)
check("show 列表含 insights",
      "'learning', 'insights'" in JS or '"learning", "insights"' in JS, "未找到")
check("有 openInsights", "function openInsights" in JS)
check("有 loadInsights", "function loadInsights" in JS)
check("有 renderInsDonut", "function renderInsDonut" in JS)
check("有 renderInsHeat", "function renderInsHeat" in JS)
check("有 renderInsRank", "function renderInsRank" in JS)
check("有 renderInsWall", "function renderInsWall" in JS)
check("有 fmtNum", "function fmtNum" in JS)

check("入口按钮存在", 'id="btnOpenInsights"' in HTML)
check("入口按钮已绑定", "on('btnOpenInsights'" in JS or 'on("btnOpenInsights"' in JS)
check("返回按钮已绑定", "on('btnInsBack'" in JS or 'on("btnInsBack"' in JS)
check("范围切换已绑定", "on('insRange'" in JS or 'on("insRange"' in JS)

# 分类名必须复用运行时表，不能硬编码
check("分类名复用 catName", "insCatName" in JS)
check("没有硬编码的分类表", "INS_CAT_NAMES" not in JS)

# 除零保护
check("环形图有总数保护", "if (!list.length)" in JS)

# 导出到 window
check("导出到 window.VLSH", "window.VLSH" in JS)

check("有 ins-kpis 样式", ".ins-kpis" in HTML)
check("有 ins-bars 样式", ".ins-bars" in HTML)
check("有 ins-heat 样式", ".ins-heat" in HTML)
check("有 ins-donut 样式", ".ins-donut-svg" in HTML)
check("有 ins-wall 样式", ".ins-wall-card" in HTML)
check("JS 括号平衡", JS.count("{") == JS.count("}"))
check("CSS 括号平衡", HTML.count("{") == HTML.count("}"))

print()
print(_cl.ok("FAILED: 0") if not FAILS else _cl.err("FAILED: %d" % len(FAILS)))
sys.exit(1 if FAILS else 0)
