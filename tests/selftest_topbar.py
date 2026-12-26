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
顶栏用户码回归（静态检查）

之前出过的问题：
  1. 手机端 .userbox .uname { display: none } —— 用户名和用户码一起藏了
  2. .uname 是 flex 子项，没设 flex-shrink:0，挤不下被压成 0x0
  3. 加了两行后高度超顶栏，被裁掉
  4. 手机端顶栏 flex-wrap: wrap，用户区掉到第二行
  5. 一行放不下，「退出」被挤出屏幕

这些都不是逻辑 bug，是 CSS 布局问题，所以用静态断言 + 浏览器实测两道保险。
"""
import os
import re
import sys

# 用脚本自身所在目录，别写死本机路径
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
FAILS = []
# 彩色控制台输出
import colorlog as _cl  # noqa: E402
_cl.install()



def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


def css_block(start_pat, span=1200):
    i = HTML.find(start_pat)
    return HTML[i:i + span] if i >= 0 else ""


print("--- A. .uname 不能被压缩 ---")
uname_css = css_block(".userbox .uname {", 400)
check("找到 .userbox .uname 规则", bool(uname_css), uname_css[:80])
check("有 flex: 0 0 auto（防被压成 0 宽）",
      "flex: 0 0 auto" in uname_css or "flex-shrink: 0" in uname_css,
      uname_css[:200])
check("有 min-width: 0", "min-width: 0" in uname_css, uname_css[:200])
check("有 line-height（两行不挤在一起）", "line-height" in uname_css, uname_css[:200])
check("max-width 放宽到够显示 @码", "max-width: 150px" in uname_css, uname_css[:200])

print("\n--- B. 手机端保留用户码 ---")
phone_css = css_block('body[data-layout="phone"] .userbox .uname {', 400)
check("找到手机端 .uname 规则", bool(phone_css), phone_css[:80])
# 关键：不能整块 display:none
bad_rule = re.search(
    r'body\[data-layout="phone"\]\s+\.userbox\s+\.uname\s*\{\s*display:\s*none', HTML)
check("手机端不再把 .uname 整个藏掉", bad_rule is None,
      bad_rule.group(0) if bad_rule else "")
check("手机端隐藏的是 .unname（用户名）",
      'body[data-layout="phone"] .userbox .uname .unname { display: none; }' in HTML)
check("手机端 .uhandle 单独恢复字号",
      'body[data-layout="phone"] .userbox .uname .uhandle { font-size: 11px; }' in HTML)

print("\n--- C. 用户名和用户码是两个元素 ---")
check("用户名包了 .unname", '<i class="unname">' in HTML)
check("用户码包了 .uhandle", '<i class="uhandle">@' in HTML)
check("有 handle 才渲染用户码", "state.me.handle ? '<i class=\"uhandle\">@'" in HTML)
check("用户名非空才渲染 .unname", "esc(state.me.name)" in HTML)

print("\n--- D. 顶栏不换行 ---")
topbar_phone = css_block('body[data-layout="phone"] header.topbar {', 400)
check("手机端顶栏 flex-wrap: nowrap",
      'body[data-layout="phone"] header.topbar { flex-wrap: nowrap; }' in HTML,
      "顶栏手机端不换行")
check("手机端缩小按钮字号",
      'body[data-layout="phone"] .userbox .btn-sm' in HTML)
check("手机端缩小徽章",
      'body[data-layout="phone"] .userbox .badge-owner' in HTML)

print("\n--- E. 窄屏收起次要按钮 ---")
check("AI 助手按钮有 id", 'id="btnTutor"' in HTML)
check("按钮文字是 AI Pro+", '>AI Pro+</button>' in HTML)
check("后台按钮有 id", 'id="btnAdminEntry"' in HTML)
check("更多按钮存在", 'id="btnMore"' in HTML)
check("更多按钮只在手机显示", ".only-phone { display: none; }" in HTML)
check("手机显示 more", 'body[data-layout="phone"] .only-phone { display: inline-flex; }' in HTML)
check("手机隐藏 AI 助手", 'body[data-layout="phone"] #btnTutor' in HTML)
check("手机隐藏后台", 'body[data-layout="phone"] #btnAdminEntry' in HTML)
check("退出按钮始终存在", 'id="btnLogout"' in HTML)

print("\n--- F. 更多菜单 ---")
check("有 openMoreMenu", "function openMoreMenu" in HTML)
check("有 closeMoreMenu", "function closeMoreMenu" in HTML)
check("点菜单外收起", "addEventListener('pointerdown', onMoreMenuPointer, true)" in HTML
      and "moreMenuEl.contains(e.target)" in HTML)
check("点 ⋯ 可切换关开", "if (moreMenuEl) closeMoreMenu(); else openMoreMenu();" in HTML)
check("滚动收起", "addEventListener('scroll', closeMoreMenu, true)" in HTML)
check("菜单不出屏幕左", "Math.max(8," in HTML)
check("菜单不出屏幕右", "innerWidth - w - 8" in HTML)
check("菜单里有 AI 助手", "mmTutor" in HTML)
check("菜单里有后台", "mmAdmin" in HTML)
check("菜单元素被清理", "moreMenuEl.remove()" in HTML)

print("\n--- F2. 共用主页顶栏与窄屏收纳 ---")
_topbar_css = READ_PAGE()
_topbar_css = _topbar_css[_topbar_css.find("<style>"):_topbar_css.find("</style>")]
_wide_nav = re.search(r'(?m)^header\.topbar\s*\{([^}]*)\}', _topbar_css)
check("所有页面沿用洞察页的宽幅顶栏，不单独限制其他页面宽度",
      'body:not(.is-insights) header.topbar {' not in _topbar_css and
      _wide_nav is not None and 'margin-inline: auto;' in _wide_nav.group(1)
      and 'width: max-content;' not in _wide_nav.group(1))
check("切换视图时同步洞察页标记",
      "document.body.classList.toggle('is-insights', v === 'insights');" in HTML)
check("窄屏保留 AI Pro+ 顶栏入口", 'body[data-layout="phone"] #btnTutor { display: inline-flex; }' in HTML)
check("更多菜单的 AI/后台入口由顶栏提供",
      "role=\"menuitem\"" in HTML and "id=\"btnTutor\"" in HTML)

print("\n--- F2. 滚动时变为居中浮栏 ---")
_expanded_nav = re.search(r'(?m)^header\.topbar \{([^}]*)\}', _topbar_css)
_surface = _expanded_nav.group(0) if _expanded_nav else ''
check("页首通栏，滚离后胶囊浮在顶部，不拦截滚动", 'body::after {' in _topbar_css
      and 'position: fixed;' in _surface and 'left: 0; right: 0;' in _surface
      and all(x not in css_block(_surface, 120).replace(_surface, '', 1) for x in ('position: sticky;', 'left: 50%;')))
check("平时通栏，滚离页首后切换成居中圆角胶囊", 'body.is-topbar-compact header.topbar {' in _topbar_css
      and 'width: max-content;' in css_block('body.is-topbar-compact header.topbar {', 360)
      and 'margin-inline: auto;' in css_block('body.is-topbar-compact header.topbar {', 360)
      and '--topbar-shape' not in _topbar_css and '--topbar-inbound' not in _topbar_css, _surface[:240])
check("系统减动效时关闭顶栏过渡", '@media (prefers-reduced-motion: reduce) {' in _topbar_css
      and 'body:is(.ui-reduce, .is-topbar-resetting) header.topbar,' in _topbar_css
      and 'body:is(.ui-reduce, .is-topbar-resetting) header.topbar * { transition: none !important; animation: none !important; }' in _topbar_css)
_scroll_js = HTML[HTML.index('(function topbarScroll() {'):]
_scroll_js = _scroll_js[:_scroll_js.index('    })();')]
check("滚动立即收敛，回顶恢复宽栏，不用速度或滚动位置抢坐标", 'const y = Math.max(0, window.scrollY);' in _scroll_js
      and 'const dockPoint = (enter) =>' in _scroll_js
      and 'parked = y > dockPoint(parked);' in _scroll_js
      and "document.body.classList.toggle('is-topbar-compact', parked);" in _scroll_js
      and 'window.scrollTo(' not in _scroll_js)
check("通栏与浮栏之间由原生 CSS 过渡，而不是逐帧设置内联几何",
      'var(--topbar-shape' not in _topbar_css and 'var(--topbar-inbound' not in _topbar_css
      and 'header.style.' not in _scroll_js and '.animate(' not in _scroll_js)
check("宽度过渡覆盖左右居中与圆角，支持系统减动效", all(n in (_expanded_nav.group(1) if _expanded_nav else '') for n in
      ('transition: top ', 'width .34s ', 'padding .34s ', 'border-radius .34s '))
      and 'const reduced = window.matchMedia(' in _scroll_js
      and "document.body.classList.add('is-topbar-resetting');" in _scroll_js
      and "document.body.classList.remove('is-topbar-resetting')" in _scroll_js
      and 'typeof worker' not in _scroll_js)
check("浏览器的焦点、尺寸和系统减动效变化也会刷新顶栏状态", "window.addEventListener('focus', wake" in _scroll_js
      and "window.addEventListener('resize', wake" in _scroll_js
      and "reduced.matches || document.body.classList.contains('ui-reduce')" in _scroll_js)

print("\n--- F3. 手机端菜单可点击并可用键盘操作 ---")
check("更多菜单声明 menu 角色", "el.setAttribute('role', 'menu');" in HTML)
check("更多菜单带展开状态", "btn.setAttribute('aria-expanded', 'true');" in HTML)
check("更多菜单默认焦点在第一项", "moreMenuEl.querySelector('[role=\"menuitem\"]')?.focus();" in HTML)
check("更多按钮有 aria-expanded 默认态", 'aria-expanded="false"' in HTML)
check("Esc 关闭并返还焦点", "if (e.key === 'Escape') { closeMoreMenu(); const b = $('btnMore'); if (b) b.focus(); return; }" in HTML)
check("上下箭头在菜单项间移动", "e.key !== 'ArrowDown' && e.key !== 'ArrowUp'" in HTML and "items[next].focus();" in HTML)
check("关闭时解绑键盘监听", "document.removeEventListener('keydown', onMoreMenuKey, true);" in HTML)
check("关闭时解绑外部指针监听", "document.removeEventListener('pointerdown', onMoreMenuPointer, true);" in HTML)
for fn in ("mmProfile", "mmSettings", "mmInbox", "mmCheckin", "mmAdmin"):
    check("菜单入口 " + fn, "id=\"" + fn + "\"" in HTML)

print("\n--- G. 开关是液态玻璃 ---")
sw = css_block(".switch span {", 4200)
check("找到 .switch span 规则", bool(sw), sw[:80])
check("轨道用渐变而非纯色", "linear-gradient" in sw, sw[:200])
check("轨道有 backdrop-filter", "backdrop-filter" in sw, sw[:200])
check("轨道有内凹阴影", "inset" in sw, sw[:200])
check("轨道半透明（rgba）", "rgba(" in sw, sw[:200])
check("不再用纯色 accent 填充",
      ".switch input:checked + span { background: var(--accent); }" not in HTML)
check("球体是径向渐变", "radial-gradient" in sw, sw[:200])
pri = sw.split("::before")[1] if "::before" in sw else ""
check("球体有内高光", "inset" in pri, pri[:150])
check("球体有投影", "0 2px 4px rgba(20,40,80" in pri, pri[:200])
check("有深色模式适配", "body.ui-dark .switch span" in HTML)
check("有悬停反馈", ".switch:hover span::before" in HTML)
check("有焦点可见样式", ".switch input:focus-visible + span" in HTML)
check("触屏热区加大", "body.is-touch .switch input" in HTML)
check("减动效时关掉动画", "body.ui-reduce .switch span::before" in HTML)
check("尊重系统减动效", "prefers-reduced-motion" in HTML)
check("球体用弹性曲线", "cubic-bezier" in sw, sw[:200])

print("\n--- H. iOS 26 强化玻璃 ---")
# 关键认知：网页调不到苹果原生 Liquid Glass（那是系统控件的内部实现）。
# 这里做的是「能力检测 + 渐进增强」：Safari 26 具备条件时启用更接近系统的玻璃。
check("有 detectLiquid 能力检测", "function detectLiquid" in HTML)
check("检测 backdrop-filter", "backdrop-filter: blur(10px)" in HTML)
check("检测 color-mix", "color-mix(in srgb" in HTML)
check("检测 100dvh", "height: 100dvh" in HTML)
check("检测 clamp 圆角", "border-radius: clamp(8px" in HTML)
check("命中时加 is-liquid", "classList.toggle('is-liquid'" in HTML)
check("dataset 记录模式", "b.dataset.glass" in HTML)
check("有 is-liquid 样式块", "body.is-liquid {" in HTML)
# 性能优化后 blur 从 58px 降到 32px（面积不变时半径对性能影响小，
# 但配 will-change 和 contain 后整体更省），只要比默认 22px 大就算强化。
check("顶栏强化模糊", "blur(32px)" in HTML or "blur(58px)" in HTML)
check("有镜面扫光动画", "liquidSheen" in HTML)
check("深色模式强化", "body.is-liquid.ui-dark" in HTML)
check("分段控件统一胶囊", "body.is-liquid .seg button" in HTML)
check("减动效时停扫光", "body.is-liquid.ui-reduce" in HTML)
# 圆角计算：手机上不能 <= 20px，否则等于没加大
check("圆角用 clamp 且下限 >= 22px",
      "clamp(22px, 1.6vw + 16px, 30px)" in HTML)
# 不能声称调用了原生 API
check("没有虚构的原生 API 调用",
      "webkitLiquidGlass" not in HTML and "navigator.liquidGlass" not in HTML)

print("\n--- I. 结构平衡 ---")
css = HTML[HTML.find("<style>"):HTML.find("</style>")]
check("CSS 花括号平衡", css.count("{") == css.count("}"),
      "%d / %d" % (css.count("{"), css.count("}")))
js = re.findall(r"<script>(.*?)</script>", HTML, re.S)[0]
check("JS 花括号平衡", js.count("{") == js.count("}"),
      "%d / %d" % (js.count("{"), js.count("}")))
# 主样式表不能出现两份。
#
# 原来断言「</head> 之前只有一个 <style>」。CSS 拆到 style.css 之后，
# READ_PAGE() 会把 style.css 前置拼进来，而 forum.html 正文里本来就有一个
# <style>（buildSandboxDoc 给 iframe 用的），split("</head>") 又拿不到 head，
# 于是一路数到 3。真正要防的是「同一份样式被复制两遍」。
check("主样式表只有一个", HTML.count("VLSH 主样式表") == 1,
      HTML.count("VLSH 主样式表"))
check("引用了 style.css", "/style.css" in HTML)

print("\n--- J. 更新后拿到同一版样式，不加载旧壳 ---")
_sw = open(os.path.join(HERE, 'service-worker.js'), encoding='utf-8').read()
check("程序资源先联网，不永久吃旧缓存", 'function isAsset(url)' in _sw and 'isAsset(req)' in _sw or 'if (isAsset(url)) {' in _sw
      and 'return isStatic(url) || /\\.(css|js)$/i.test(url.pathname);' in _sw)
check("缓存写入完成后再返回响应", 'await cache.put(request, resp.clone());' in _sw)
_sw_version = re.search(r"const VERSION = '(anstudy-v\d+)';", _sw)
check("PWA 缓存版本号在两份说明中同步", bool(_sw_version)
      and all(_sw_version.group(1) in open(os.path.join(HERE, name), encoding='utf-8').read()
              for name in ('README.md', 'README.zh-CN.md')))

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
