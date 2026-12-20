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
性能优化与阅读体验回归

A. 性能：backdrop 层、contain、动画暂停、省电模式
B. 阅读进度条 + 回到顶部
C. 键盘快捷键
D. 筛选记忆
"""
import io
import json
import os
import re
import sys

# 用脚本自身所在目录，别写死本机路径（别人 clone 到哪都能跑）
import colorlog as _cl
_cl.install()
import colorlog as cl   # noqa: E402

ROOT = HERE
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
FAILS = []


def check(name, cond, extra=""):
    line = ("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else "")
    print(cl.ok(line) if cond else cl.err(line))
    if not cond:
        FAILS.append(name)


# ============================================================ A. 性能
print("--- A. 性能优化 ---")

# 1. liquidSheen 必须用 transform 而不是 background-position
check("liquidSheen 用 transform", "translateX(52%)" in CSS)
check("liquidSheen 不再改 background-position",
      "background-position: 140%" not in CSS)

# 2. backdrop 半径降低
check("基础 blur <= 24px", "blur(22px)" in CSS)
m = re.search(r"--glass-blur: blur\((\d+)px\)", CSS)
check("glass-blur 半径合理", m and int(m.group(1)) <= 24, m.group(0) if m else "没找到")

# 3. contain 限制重绘
check("glass 有 contain", "contain: layout paint style" in CSS)
check("modal/toast 例外处理", "contain: layout style" in CSS)

# 4. 滚动时暂停动画
check("有 is-scrolling 规则", "body.is-scrolling" in CSS)
check("暂停用 animation-play-state", "animation-play-state: paused" in CSS)
check("JS 加了 scroll 监听", "addEventListener('scroll'" in JS)
check("scroll 用 passive", "{ passive: true }" in JS)

# 5. 手机端降档
check("手机端 blur 更小", 'body[data-layout="phone"] {' in CSS and
      "blur(16px)" in CSS)

# 6. 省电模式
check("有 is-lite 模式", "body.is-lite" in CSS)
check("is-lite 关 backdrop", "backdrop-filter: none !important" in CSS)
check("有自动降级逻辑", "autoLite" in JS)
check("检测 deviceMemory", "deviceMemory" in JS)
check("检测 CPU 核数", "hardwareConcurrency" in JS)

# 7. 隐藏 view 的 backdrop 关闭
check("隐藏 view 关闭 backdrop", ".view:not(.active) .glass" in CSS)

# 8. 滚动暂停动画的 JS
check("滚动加 is-scrolling", "classList.add('is-scrolling')" in JS)
check("滚动停 150ms 恢复", "150" in JS and "classList.remove('is-scrolling')" in JS)

# ============================================================ B. 阅读进度
print("\n--- B. 阅读进度条 ---")
check("有进度条元素", 'id="readProgress"' in HTML)
check("有进度条样式", ".read-progress" in CSS)
check("有回顶按钮", 'id="toTop"' in HTML)
check("有回顶样式", ".to-top" in CSS)
check("有 updateScrollUI", "function updateScrollUI" in JS)
check("有 initScrollUI", "function initScrollUI" in JS)
check("进度条只在帖子页显示", "state.view === 'post'" in JS)
check("回顶用 smooth", "behavior: 'smooth'" in JS)

# ============================================================ C. 快捷键
print("\n--- C. 键盘快捷键 ---")
check("有 initShortcuts", "function initShortcuts" in JS)
check("有 isTyping 判断", "function isTyping" in JS)
check("有移动选中逻辑", "function moveSel" in JS)
check("'/' 聚焦搜索", "e.key === '/'" in JS)
check("Esc 处理", "e.key === 'Escape'" in JS)
check("j/k 导航", "e.key === 'j'" in JS and "e.key === 'k'" in JS)
check("Enter 打开", "e.key === 'Enter' && state.view === 'list'" in JS)
check("g h 回首页", "e.key === 'h' && Date.now() - gPressed" in JS)
check("'?' 帮助", "e.key === '?'" in JS)
check("有快捷键帮助弹窗", 'id="kbHelp"' in HTML)
check("输入框里不触发", "if (isTyping()) return;" in JS)
check("有修饰键不拦截", "e.ctrlKey || e.metaKey || e.altKey" in JS)
check("卡片选中用 data-id", "cur.dataset.id" in JS)

# ============================================================ D. 筛选记忆
print("\n--- D. 筛选记忆 ---")
check("有 saveFilters", "function saveFilters" in JS)
check("有 loadFilters", "function loadFilters" in JS)
check("存储键已定义", "xxwz_filters_v1" in JS)
check("分类切换时保存", "state.filters.category = c.dataset.cat;" in JS)
check("排序切换时保存", "state.filters.sort = b.dataset.sort;" in JS)
check("搜索时保存", "state.filters.q = $('searchInput').value.trim();" in JS)
check("标签切换时保存", "state.filters.tag = state.filters.tag === c.dataset.tag" in JS)
# 启动时恢复
check("boot 里恢复筛选", "const savedF = loadFilters();" in JS)
check("恢复时同步搜索框", "$('searchInput').value = savedF.q" in JS
      or "if (si) si.value = savedF.q" in JS)
check("恢复时同步排序段控", "b.dataset.sort === savedF.sort" in JS)
# loadFilters 有校验，不能被坏数据搞崩
check("loadFilters 校验 sort 值", "['active', 'new', 'hot'].indexOf(f.sort)" in JS)
check("loadFilters 校验 page", "Number.isFinite(f.page)" in JS)

# ============================================================ E2. 信箱按钮
print("\n--- E2. 信箱按钮 ---")
# 要求：按钮是「信箱」两个字，不是 🔔 图标
# （图标在不同系统上字形差别大：有的是彩色 emoji，有的是黑白线条）
# 按钮是 JS 里拼的字符串。检查思路：
#   1. btnBell 按钮的存在
#   2. 紧跟着的文字是 '信箱'
#   3. 徽章元素还在
i_bell = JS.find('id="btnBell"')
check("有 btnBell 按钮", i_bell > 0)
seg = JS[i_bell:i_bell + 300] if i_bell > 0 else ""
check("按钮文字是「信箱」", "'信箱'" in seg and "bellDot" in seg,
      seg[:120])
check("没有铃铛图标", "🔔" not in seg, seg[:80])
check("没有铃铛图标", "🔔</span>" not in HTML)
check("有 aria-label", 'aria-label="信箱"' in HTML)
check("徽章有 hidden 时的样式", ".bell-dot[hidden]" in CSS)
# 徽章动画不能改尺寸（会超出按钮边界）
check("徽章动画只改透明度",
      "@keyframes bellPulse {" in CSS and
      re.search(r"@keyframes bellPulse \{[^}]*\{[^}]*opacity", CSS) is not None)
check("徽章动画不含 scale",
      not re.search(r"@keyframes bellPulse[\s\S]{0,200}scale", CSS),
      "found scale in bellPulse")
# JS 写入未读数
check("JS 写入未读数字", "dot.textContent = n > 99" in JS)
check("超过 99 显示 99+", "'99+'" in JS)

# ============================================================ E3. 品牌图标
print("\n--- E3. 品牌图标 ---")
ASSETS = os.path.join(ROOT, "assets")
for name, want in [("icon-32.png", 32), ("icon-64.png", 64), ("icon-180.png", 180),
                   ("icon-192.png", 192), ("icon-512.png", 512), ("icon-logo.png", 136),
                   ("favicon.ico", None)]:
    path = os.path.join(ASSETS, name)
    ok = os.path.isfile(path) and os.path.getsize(path) > 200
    check("有图标文件 %s" % name, ok, path)

# 图标必须带透明通道（原图是白底 JPEG，没抠底会露出白色方角）
try:
    from PIL import Image
    im = Image.open(os.path.join(ASSETS, "icon-180.png"))
    check("图标有透明通道", im.mode == "RGBA", im.mode)
    # 四角应该透明
    corners = [im.getpixel(p) for p in
               [(0, 0), (im.width - 1, 0), (0, im.height - 1),
                (im.width - 1, im.height - 1)]]
    check("四角是透明的", all(c[3] < 30 for c in corners), corners)
except ImportError:
    print("     [i] 没有 PIL，跳过透明度检查")

# 页面引用
# 图标 URL 后面会跟 ?v=2 这类缓存版本号（换图标时刷掉旧缓存），
# 比对前先去掉，免得每次升版本号都要改测试。
HTML_NOQ = re.sub(r"\?v=\d+", "", HTML)
check("logo 用 img 标签", '<img class="mark" src="/assets/icon-logo.png"' in HTML_NOQ)
check("没有旧的文字 logo", '<div class="mark">A</div>' not in HTML)
check("favicon 指向新图标", '/assets/icon-32.png' in HTML_NOQ)
check("有 64px favicon（高分屏）", '/assets/icon-64.png' in HTML_NOQ)
check("有 apple-touch-icon", 'rel="apple-touch-icon" href="/assets/icon-180.png"' in HTML_NOQ)
check("没有旧的内联 svg favicon", 'rel="icon" href="data:image/svg' not in HTML)
check("有 theme-color", 'name="theme-color"' in HTML)
# .mark 样式改成了图片，不能再有渐变背景（那是给字母方块用的）
ii = HTML.find(".logo .mark {")
seg = HTML[ii:ii + 400] if ii > 0 else ""
check("mark 样式不再有渐变背景", "linear-gradient" not in seg, seg[:120])
check("mark 用 object-fit", "object-fit: contain" in seg)

# ---- 品牌系统：本地字体、矢量资产、顶栏字标与 PWA 元数据 ----
_brand_dir = os.path.join(ASSETS, "brand")
for _name in ("VLSH-mark.svg", "VLSH-logo-primary-light.svg",
              "VLSH-logo-dark.svg", "VLSH-social-square.png"):
    _p = os.path.join(_brand_dir, _name)
    check("品牌资产存在 %s" % _name, os.path.isfile(_p) and os.path.getsize(_p) > 1000)
_fonts_dir = os.path.join(ASSETS, "fonts")
for _name in ("vlsh-outfit-latin-var.woff2", "vlsh-manrope-latin-var.woff2",
              "OFL-Outfit.txt", "OFL-Manrope.txt"):
    _p = os.path.join(_fonts_dir, _name)
    check("品牌字体/许可存在 %s" % _name, os.path.isfile(_p) and os.path.getsize(_p) > 1000)
check("字体本地自托管", 'font-family: "VLSH Outfit"' in CSS and
      'font-family: "VLSH Manrope"' in CSS and
      "/assets/fonts/vlsh-outfit-latin-var.woff2" in CSS and
      "/assets/fonts/vlsh-manrope-latin-var.woff2" in CSS and
      "fonts.googleapis.com" not in CSS and "fonts.gstatic.com" not in CSS)
check("顶栏使用新字标结构",
      '<b class="logo-wordmark">VLSH</b>' in HTML and
      '<small class="logo-sub">Axp\'s Void Logic Study Hub</small>' in HTML)
_manifest = json.load(open(os.path.join(ROOT, "manifest.json"), encoding="utf-8"))
check("PWA 主题色/背景色同步新品牌",
      _manifest.get("theme_color") == "#15112E" and
      _manifest.get("background_color") == "#F7F5FF", _manifest.get("theme_color"))
check("PWA 图标已刷新缓存版本",
      bool(_manifest.get("icons")) and
      all("?v=3" in _i.get("src", "") for _i in _manifest["icons"]))

# ============================================================ E. 文件自检
print("\n--- E. 语法与规模 ---")
check("JS 大括号平衡", JS.count("{") == JS.count("}"),
      (JS.count("{"), JS.count("}")))
check("CSS 大括号平衡", CSS.count("{") == CSS.count("}"),
      (CSS.count("{"), CSS.count("}")))
# 主样式表不能出现两份。
#
# 原来断言的是「</head> 之前只有一个 <style>」。
# CSS 拆到 style.css 之后，read_page() 会把 CSS 前置拼进来，
# forum.html 里还留着一个 <style>（沙盒 iframe 用的），数量就成了 2。
# 但真正要防的是「同一份样式被复制两遍」—— 那会让体积翻倍、
# 规则互相覆盖。所以改成检查样式表头是否重复。
_main_css_marker = "VLSH 主样式表"
check("主样式表只有一个", HTML.count(_main_css_marker) == 1,
      HTML.count(_main_css_marker))
# style.css 确实被引用了
check("引用了 style.css", "/style.css" in HTML)

# 检查是否有明显的选择器冲突：.modal 类没样式
check("kbHelp 用 modal-mask", 'class="modal-mask" id="kbHelp"' in HTML)
check("modal-mask[hidden] 有规则", ".modal-mask[hidden]" in CSS)

print()
print(cl.ok("FAILED: 0") if not FAILS else cl.err("FAILED: %d" % len(FAILS)))
sys.exit(1 if FAILS else 0)
