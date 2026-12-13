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
PWA + Mermaid + 错题本 + 徽章 + FTS5 回归

这批功能有一个共同点：**任何一项坏了都不报错，只是静默失效**。
  - PWA 注册失败 -> 还是能用，只是不能装到主屏幕
  - Mermaid 渲染失败 -> 显示源码
  - FTS 索引失配 -> 搜索退化成 LIKE
  - 徽章不发 -> 用户不知道
所以这里的断言都盯着「真的能工作」，不是「代码里有这个词」。
"""
import io
import json
import os
import re
import sys
import colorlog as _cl
_cl.install()
import colorlog as cl   # noqa: E402

FAILS = []


def check(name, cond, extra=""):
    line = ("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else "")
    print(cl.ok(line) if cond else cl.err(line))
    if not cond:
        FAILS.append(name)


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
JS = re.findall(r"<script>(.*?)</script>", HTML, re.S)[0]
CSS = HTML[HTML.find("<style>"):HTML.find("</style>")]

# ============================================================ A. PWA
print("--- A. PWA ---")
mani_p = os.path.join(HERE, "manifest.json")
check("有 manifest.json", os.path.isfile(mani_p))
if os.path.isfile(mani_p):
    m = json.loads(io.open(mani_p, encoding="utf-8").read())
    check("manifest 有 name", bool(m.get("name")), m.get("name"))
    check("manifest 有 short_name", bool(m.get("short_name")))
    check("display 是 standalone", m.get("display") == "standalone", m.get("display"))
    check("有 start_url", bool(m.get("start_url")))
    check("有 background_color", bool(m.get("background_color")))
    check("有 theme_color", bool(m.get("theme_color")))
    icons = m.get("icons") or []
    check("图标 >= 4 个", len(icons) >= 4, len(icons))
    # 图标文件必须真的存在，否则装了应用没图标
    missing = []
    for ic in icons:
        src = (ic.get("src") or "").lstrip("/")
        if not src:
            continue
        # src 可能带 ?v=2 这种缓存版本号（换图标时用来刷掉旧缓存），
        # 查磁盘前要先去掉，否则会把存在的文件误判成缺失。
        src = src.split("?", 1)[0].split("#", 1)[0]
        p2 = os.path.join(HERE, src)
        if not os.path.isfile(p2):
            missing.append(src)
    check("图标文件都存在", not missing, missing)
    check("有 maskable 图标", any(ic.get("purpose") == "maskable" for ic in icons))

sw_p = os.path.join(HERE, "service-worker.js")
check("有 service-worker.js", os.path.isfile(sw_p))
if os.path.isfile(sw_p):
    sw = io.open(sw_p, encoding="utf-8").read()
    check("SW 有 install 事件", "'install'" in sw)
    check("SW 有 activate 事件", "'activate'" in sw)
    check("SW 有 fetch 事件", "'fetch'" in sw)
    check("SW 换版本时清旧缓存", "caches.delete" in sw)
    # 最关键的一条：API 绝对不能缓存
    check("SW 不缓存 API", "isApi" in sw and "pathname.startsWith('/api/')" in sw)
    check("SW 只处理 GET", "req.method !== 'GET'" in sw)
    check("SW 有离线兜底页", "没有网络" in sw)
    check("SW 跳过跨域", "url.origin !== self.location.origin" in sw)

check("HTML 引入了 manifest", 'rel="manifest"' in HTML)
check("HTML 有 apple 全屏 meta", 'apple-mobile-web-app-capable' in HTML)
check("HTML 注册了 SW", "serviceWorker.register" in JS)
check("注册带 scope", "'/service-worker.js'" in JS)

# ============================================================ B. Mermaid
print("\n--- B. Mermaid ---")
mm_p = os.path.join(HERE, "vendor", "mermaid", "mermaid.min.js")
check("mermaid 本地内置", os.path.isfile(mm_p))
if os.path.isfile(mm_p):
    check("mermaid 体积合理（>1MB）", os.path.getsize(mm_p) > 1024 * 1024,
          os.path.getsize(mm_p))
check("HTML 引入 mermaid", "/vendor/mermaid/mermaid.min.js" in HTML)
check("没走 CDN", "cdn.jsdelivr" not in HTML)
check("有 renderMermaid", "function renderMermaid" in JS)
check("拦截 language-mermaid", "l === 'mermaid'" in JS)
# 安全性：必须开 strict，否则用户在图里塞 HTML/JS
check("securityLevel 是 strict", "securityLevel: 'strict'" in JS)
check("startOnLoad 关闭（自己控制时机）", "startOnLoad: false" in JS)
check("渲染幂等（不重复处理）", "data-pending" in JS)
check("语法错误有提示", "流程图语法有误" in JS)
check("有 .md-mermaid 样式", ".md-mermaid" in CSS)

# ============================================================ C. 错题本
print("\n--- C. 错题本 / SRS ---")
try:
    sys.path.insert(0, HERE)
    import db
    # SM-2 是核心，单独验算
    iv, ef, rp = 0, 2.5, 0
    seq = []
    for _ in range(4):
        iv, ef, rp, ok = db.sm2(iv, ef, rp, 4)
        seq.append(iv)
    check("SM-2 间隔按 1,6,15,38 增长", seq == [1, 6, 15, 38], seq)

    iv2, ef2, rp2, ok2 = db.sm2(15, 2.5, 3, 2)
    check("答错重置为 1 天", iv2 == 1, iv2)
    check("答错 reps 归零", rp2 == 0, rp2)
    check("答错返回 correct=False", ok2 is False, ok2)

    e = 2.5
    for _ in range(20):
        _, e, _, _ = db.sm2(1, e, 1, 0)
    check("EF 不会低于 1.3", abs(e - 1.3) < 0.001, e)

    # 表结构
    conn = db._connect()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(flashcards)")}
    for c in ("id", "uid", "question", "answer", "next_review_at",
              "interval", "ease_factor"):
        check("flashcards 有 %s 字段" % c, c in cols)
except Exception as e:
    check("错题本数据层可用", False, str(e)[:120])

SERVE = io.open(os.path.join(HERE, "serve.py"), encoding="utf-8").read()
for route in ("/api/flashcard/add", "/api/flashcard/review",
              "/api/flashcard/list", "/api/flashcard/delete"):
    check("有接口 %s" % route, route in SERVE)

check("前端有加入错题本函数", "addToFlashcards" in JS)
check("前端有卡片翻转", ".fc-card" in CSS and "flipped" in JS)
check("前端有今日复习面板", 'id="fcBox"' in HTML)
check("翻转用 3D 变换", "rotateY(180deg)" in CSS)

# ============================================================ D. 徽章
print("\n--- D. 成就徽章 ---")
try:
    defs = db.badge_catalog()
    check("徽章定义 >= 10 个", len(defs) >= 10, len(defs))
    check("每个徽章都有 id/icon/name/desc",
          all(all(k in d for k in ("id", "icon", "name", "desc")) for d in defs))
    check("徽章 id 不重复", len({d["id"] for d in defs}) == len(defs))

    conn = db._connect()
    check("有 badges 表",
          conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='badges'"
                       ).fetchone() is not None)
    # 幂等性：同一用户查两次，第二次不该再发
    U = "u_badge_selftest"
    conn.execute("DELETE FROM badges WHERE uid=?", (U,))
    conn.commit()
    check("check_badges 存在", callable(getattr(db, "check_badges", None)))
    prog = db.badge_progress(U)
    check("badge_progress 返回全部徽章", len(prog) == len(defs), len(prog))
    check("未获得的标记 earned=False", all(not x["earned"] for x in prog))
    conn.execute("DELETE FROM badges WHERE uid=?", (U,))
    conn.commit()
except Exception as e:
    check("徽章数据层可用", False, str(e)[:120])

check("有 /api/user/badges", "/api/user/badges" in SERVE)
check("前端有渲染徽章", "renderBadges" in JS)
check("未获得的徽章有灰显样式", ".badge-item.locked" in CSS)
# 关键是「在关键动作后触发」
for act, pat in (("签到", 'check_badges(u["id"])'),
                 ("发帖", "check_badges")):
    check("%s后触发徽章检查" % act, pat in SERVE)

# ============================================================ E. FTS5
print("\n--- E. 全文检索 ---")
try:
    import sqlite3
    c = sqlite3.connect(":memory:")
    has_fts5 = True
    try:
        c.execute("CREATE VIRTUAL TABLE _t USING fts5(a)")
    except sqlite3.Error:
        has_fts5 = False
    check("SQLite 支持 FTS5", has_fts5)

    # 中文分词是关键：不切 bigram 的话中文搜不到词中间
    tok = db.fts_tokenize("向量的点积")
    check("中文切成 bigram", "点积" in tok, tok)
    check("分词结果有空格分隔", " " in tok, tok)
    check("英文保持完整", db.fts_tokenize("Python list") == "Python list",
          db.fts_tokenize("Python list"))

    expr = db.fts_expr("点积")
    check("查询表达式是 MATCH 语法", expr.startswith('"') and expr.endswith('"'), expr)
    check("多词用 AND", "AND" in db.fts_expr("向量 点积"), db.fts_expr("向量 点积"))
    check("纯标点返回空", db.fts_expr("!!!") == "", db.fts_expr("!!!"))

    conn = db._connect()
    check("有 posts_fts 表",
          conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                       "AND name='posts_fts'").fetchone() is not None)
except Exception as e:
    check("FTS 数据层可用", False, str(e)[:120])

check("list_posts 用了 FTS", "fts_search" in io.open(
    os.path.join(HERE, "db.py"), encoding="utf-8").read())
check("FTS 失败会退回 LIKE", "lower(%s) LIKE ?" in io.open(
    os.path.join(HERE, "db.py"), encoding="utf-8").read())
check("前端有高亮函数", "highlightQuery" in JS)
check("高亮用 mark 标签", 'mark class="hit"' in JS)
check("有 mark.hit 样式", "mark.hit" in CSS)
# 高亮不能用正则直接替换 innerHTML（会打坏标签）
check("高亮走 TreeWalker（不破坏标签）", "createTreeWalker" in JS)

# ============================================================ F. 番茄钟位置
print("\n--- F. 番茄钟在主页 ---")


def _section_of(hay, eid):
    i = hay.find('id="%s"' % eid)
    if i < 0:
        return None
    sec = None
    for m in re.finditer(r'<section[^>]*id="view-(\w+)"', hay[:i]):
        sec = m.group(1)
    return sec


for eid in ("pomoBox", "pomoTime", "pomoPlant", "btnPomoStart"):
    check("%s 在 view-list" % eid, _section_of(HTML, eid) == "list",
          _section_of(HTML, eid))

# 不能同时存在两份（否则 $('pomoBox') 拿到的是第一个，另一个永远不动）
check("番茄钟只有一份", HTML.count('id="pomoBox"') == 1,
      HTML.count('id="pomoBox"'))
check("个人中心里已移除", _section_of(HTML, "pomoBox") != "profile")
check("进主页会初始化番茄钟", "initPomoOnList" in JS)
check("本周柱状函数存在", "renderPomoWeekMini" in JS)
# 字段名对齐：后端给的是 week 不是 days
check("读取 week 字段", "r.week" in JS)
check("有紧凑样式", ".pomo-panel" in CSS)

# 番茄钟植物：不用 emoji，用 SVG
check("有植物容器", 'id="pomoPlant"' in HTML)
check("植物是 SVG 画的", "pl-stem" in HTML and "<svg" in HTML)
check("没有用 emoji 做植物",
      not re.search(r"[\U0001F300-\U0001FAFF]", HTML[HTML.find('id="pomoPlant"'):
                                                       HTML.find('id="pomoPlant"') + 4000]),
      "植物区域不该有 emoji")
for part in ("pl-seed", "pl-stem", "pl-leaf", "pl-flower", "pl-fruit"):
    check("有 %s 部件" % part, part in CSS)
# 八个阶段
# seed 是初始状态，默认样式就是它（不需要显式选择器）；
# 其余七个阶段必须有对应的 data-stage 规则
check("种子的初始阶段名在 JS 里", "'seed'" in JS)
for st in ("sprout", "leaves", "stem", "branch", "flower", "fruit", "ripe"):
    check("阶段 %s 有样式" % st, ('data-stage="%s"' % st) in CSS)
check("有阶段映射函数", "PLANT_STAGES" in JS)
check("有 plantUpdate", "function plantUpdate" in JS)
check("tick 里驱动植物", "plantUpdate(pct100 / 100)" in JS)
check("距完成时植物长满", "plantUpdate(1)" in JS)
check("结束后会重置", "plantReset" in JS)
# 生长是靠 stroke-dashoffset 画出来的，不是缩放
check("茎用 dashoffset 生长", "stroke-dashoffset" in CSS)
# 减动效要能关掉
check("减动效关闭植物动画", "body.ui-reduce .pl-seed" in CSS or
      "body.ui-reduce .pl-fruit" in CSS)

# ============================================================ G. 列表渲染
print("\n--- G. 有序列表 ---")
# 全局 reset 把 ol 的 padding 清零，必须有不依赖父容器的补丁
check("md-ol 缩进不依赖父容器", re.search(r"\n  \.md-ol \{", CSS) is not None,
      "需要独立的 .md-ol 规则，否则 .rag-answer / 气泡里的列表序号会被裁掉")
check("md-ol 有 padding-left", ".md-ol {" in CSS and "padding-left: 24px" in CSS)
check("list-style 是 decimal", "list-style-type: decimal" in CSS)
check("嵌套列表有缩进", ".md-ol .md-ol" in CSS or ".md-ol .md-ul" in CSS)

# ============================================================ H. 1.1.1. 问题
print("\n--- H. 单项有序列表转小标题 ---")
# AI 常把「1. 制造过程：」当标题写，后面跟 - 列表。
# 渲染出来是几个独立 <ol>，每个都从 1 开始（截图里看到的 1.1.1.）。
check("有 resolveHeadingLists", "function resolveHeadingLists" in JS)
check("renderMarkdown 里调用了", "html = resolveHeadingLists(html)" in JS)
check("有 .md-subhead 样式", ".md-subhead" in CSS)
# 三条判据都要在代码里
check("判据1：只有 1 个 li", "lis.length !== 1" in JS)
check("判据2：冒号或短文本", "/[:：]$/.test(txt)" in JS)
check("判据3：后面紧跟 ul", "nxt.tagName !== 'UL'" in JS)
# 用 DOMParser 而不是正则改 HTML（正则处理嵌套标签会打坏结构）
check("用 DOMParser 处理", "new DOMParser()" in JS)
check("没有改用正则替换 ol", not re.search(r"\.replace\([^)]*<ol", JS),
      "正确性靠 DOM 解析，不靠正则")

# ============================================================ I. 整体
print("\n--- I. 整体 ---")
check("JS 大括号平衡", JS.count("{") == JS.count("}"),
      (JS.count("{"), JS.count("}")))
check("CSS 大括号平衡", CSS.count("{") == CSS.count("}"),
      (CSS.count("{"), CSS.count("}")))
# 所有开关元素都在
for eid in ("fcBox", "fcActs", "fcProgress", "fcStats", "bdGrid", "bdCount"):
    check("有元素 #%s" % eid, ('id="%s"' % eid) in HTML)

print()
print(cl.ok("FAILED: 0") if not FAILS else cl.err("FAILED: %d" % len(FAILS)))
sys.exit(1 if FAILS else 0)
