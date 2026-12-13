# -*- coding: utf-8 -*-
r"""
VLSH - 彩色控制台日志

配色规则（用户指定）：
    绿色  —— 正常结果：200 OK、PASS、Success
    黄色  —— 需要留意：Warning、404、429、4xx
    红色  —— 出错：Error、500、Traceback、5xx
    白色  —— 普通信息、系统日志、时间戳

在 Windows 上要显式打开 VT 转义序列支持，否则是一堆 [32m 乱码。
Windows Terminal / PowerShell 7 默认支持，旧版 cmd 需要 SetConsoleMode。
"""
import collections
import os
import re
import sys
import threading
import time

# ---------------------------------------------------------------- 日志缓冲区
# 后台「日志」页要能看到运行日志，所以要留住。
# 环形缓冲：只保留最近 N 行，进程跑久了也不会吃内存。
LOG_MAX = 800
_logs = collections.deque(maxlen=LOG_MAX)
_log_lock = threading.Lock()
_log_seq = [0]


def _classify(line):
    """给一行日志打级别标签，和颜色规则一致。"""
    c = pick_color_for(line)
    return {GREEN: "ok", YELLOW: "warn", RED: "error"}.get(c, "info")


def push(line):
    """记一行到缓冲区（纯文本，不带转义码）。"""
    text = (line or "").rstrip("\r\n")
    if not text.strip():
        return
    with _log_lock:
        _log_seq[0] += 1
        _logs.append({
            "seq": _log_seq[0],
            "at": int(time.time() * 1000),
            "text": text,
            "level": _classify(text),
        })


def tail(limit=200, after_seq=0, level=""):
    """
    取最近的日志。

    limit     取多少条
    after_seq 只要 seq 大于它的（增量拉取用）
    level     只看某个级别：ok / warn / error / info
    """
    with _log_lock:
        items = list(_logs)
    if after_seq:
        items = [x for x in items if x["seq"] > after_seq]
    if level and level != "all":
        items = [x for x in items if x["level"] == level]
    if limit and len(items) > limit:
        items = items[-limit:]
    return items


def stats():
    """给后台显示的统计。"""
    with _log_lock:
        items = list(_logs)
    out = {"total": len(items), "ok": 0, "warn": 0, "error": 0, "info": 0,
           "lastSeq": _log_seq[0]}
    for x in items:
        out[x["level"]] = out.get(x["level"], 0) + 1
    return out


def clear():
    with _log_lock:
        _logs.clear()

# ---------------------------------------------------------------- 颜色码
RESET = "\033[0m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
WHITE = "\033[37m"
MAGENTA = "\033[35m"      # 启动横幅用，配合 VLSH 的紫色 logo
BOLD = "\033[1m"
DIM = "\033[2m"

_enabled = None


def _supports_color():
    """
    判断当前 stdout 能不能上色。

    要同时满足：
      1. 是终端（不是被重定向到文件/管道）
      2. 没设 NO_COLOR 环境变量
      3. Windows 上能成功打开 VT 支持
    """
    global _enabled
    if _enabled is not None:
        return _enabled

    # FORCE_COLOR 优先级最高 —— 它存在的意义就是「我要颜色，别管别的」
    if os.environ.get("FORCE_COLOR"):
        _enabled = True
        return True
    # NO_COLOR 是通用约定，有值就不上色。
    # 但注意：本机环境默认设了 NO_COLOR=1，
    # 所以真正跑服务时用 FORCE_COLOR=1 覆盖它。
    if os.environ.get("NO_COLOR"):
        _enabled = False
        return False

    try:
        if not sys.stdout.isatty():
            _enabled = False
            return False
    except Exception:
        _enabled = False
        return False

    # Windows：老的控制台默认不认 ANSI，要手动开
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # 7 = STD_OUTPUT_HANDLE；4 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            _enabled = True
        except Exception:
            _enabled = True     # 多半是 Windows Terminal，试了才知道
    else:
        _enabled = True
    return _enabled


def colorize(text, color):
    if not _supports_color():
        return text
    return color + text + RESET


# ---------------------------------------------------------------- 按级别上色
def ok(text):
    """正常结果：绿"""
    return colorize(text, GREEN)


def warn(text):
    """警告：黄"""
    return colorize(text, YELLOW)


def err(text):
    """错误：红"""
    return colorize(text, RED)


def info(text):
    """普通信息：白"""
    return colorize(text, WHITE)


def dim(text):
    """更淡的辅助信息"""
    return colorize(text, DIM)


def bold(text):
    return colorize(text, BOLD)


# ---------------------------------------------------------------- HTTP 状态码
def status_code(code):
    """
    按状态码取色：
      2xx -> 绿    4xx -> 黄    5xx -> 红
    """
    try:
        code = int(code)
    except (TypeError, ValueError):
        return info(str(code))
    if 200 <= code < 300:
        return ok(str(code))
    if 400 <= code < 500:
        return warn(str(code))
    if code >= 500:
        return err(str(code))
    return info(str(code))


# ---------------------------------------------------------------- 猜一行日志该用什么颜色
# 关键词优先级：红 > 黄 > 绿 > 白
_RED_WORDS = ("error", "fail", "traceback", "exception", "refused", "denied",
              "failed", "崩溃", "失败", "错误")
_YELLOW_WORDS = ("warn", "warning", "deprecated", "retry", "限流", "警告",
                 "注意", "跳过")
# 绿色关键词要够具体。
# 之前收了「已」和「完成」，结果「[db] 已连接」「初始化完成」全变绿了 ——
# 那些是普通系统日志，应该是白的。
_GREEN_WORDS = ("pass", "success", "成功")


# 「3 位数状态码」只在明显的位置算数：后面跟空格或结尾，且前面不是数字。
# 否则 "2026-11-30T21:00:00" 里的 200 会被误判。
_STATUS_RE = re.compile(r"(?<!\d)([1-5]\d{2})(?![0-9])")


def pick_color_for(line):
    """
    根据一行文本猜颜色。给测试脚本里的 print 用，
    省得每个 print 都手动包函数。

    判断顺序很重要：
      1. 先看关键词（error / traceback / warning）
      2. 再看 3 位状态码 —— 取**最靠后**的一个，因为 HTTP 日志里
         状态码总在末尾，而路径里可能夹着别的数字
      3. 最后看关键词（pass / ok）
    """
    low = (line or "").lower()

    # 测试汇总行：「FAILED: 0」其实是全过，应该是绿的。
    # 这条要放在关键词判断之前，否则会被 "fail" 抢成红色。
    m = re.match(r"^\s*failed:\s*(\d+)\s*$", low)
    if m:
        return GREEN if int(m.group(1)) == 0 else RED

    # 关键词：红 > 黄
    for w in _RED_WORDS:
        if w in low:
            return RED
    for w in _YELLOW_WORDS:
        if w in low:
            return YELLOW

    # 状态码：取最后一个 —— HTTP 日志里它是行尾
    codes = _STATUS_RE.findall(line or "")
    if codes:
        c = codes[-1][0]
        if c == "2":
            return GREEN
        if c == "4":
            return YELLOW
        if c == "5":
            return RED
        return WHITE

    for w in _GREEN_WORDS:
        if w in low:
            return GREEN
    # "ok" 要独立成词才算，避免 book / look / token 误判
    if re.search(r"(?<![a-z])ok(?![a-z])", low):
        return GREEN
    return WHITE


def auto(line):
    """按内容自动上色。"""
    return colorize(line, pick_color_for(line))


# ---------------------------------------------------------------- 安装到 stdout
def install():
    """
    接管 stdout：**总是收集日志**，能上色时再顺便上色。

    两件事分开：
      - 收集：后台要看日志，控制台没颜色（被重定向到文件）时也要收
      - 上色：只在真终端里做
    """
    if getattr(sys.stdout, "_anstudy_color", False):
        return

    real = sys.stdout
    use_color = _supports_color()

    class ColorStdout:
        _anstudy_color = True

        def __init__(self, inner):
            self._inner = inner
            self._buf = ""

        # 把要写的文本压成底层流能接受的编码。
        #
        # 为什么必须做：
        #   GitHub 的 Windows runner 控制台编码是 cp1252，
        #   打印「表补列」这种中文会直接抛 UnicodeEncodeError，
        #   而 print() 抛异常会把整个进程带崩 —— 之前 CI 里
        #   serve.py 启动即退出就是这个原因，本地 chcp 936 复现不出来。
        #   宁可打问号，也不能因为一行日志把服务搞挂。
        def _safe(self, text):
            enc = getattr(self._inner, "encoding", None)
            if not enc:
                return text
            try:
                text.encode(enc)
                return text
            except (UnicodeEncodeError, LookupError):
                return text.encode(enc, "replace").decode(enc, "replace")

        def _emit(self, text):
            if not text:
                return
            try:
                self._inner.write(self._safe(text))
            except Exception:
                # 连 replace 都写不进去（流已关闭等）就别再抛了，
                # 日志写失败不该影响主流程
                pass

        def write(self, s):
            if not s:
                return 0
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                # 先记进缓冲区（纯文本）
                push(line)
                self._emit((auto(line) if use_color else line) + "\n")
            return len(s)

        def flush(self):
            if self._buf:
                push(self._buf)
                self._emit((auto(self._buf) if use_color else self._buf))
                self._buf = ""
            try:
                self._inner.flush()
            except Exception:
                pass

        def __getattr__(self, name):
            return getattr(self._inner, name)

    sys.stdout = ColorStdout(real)

    # stderr 同理。traceback 里也会带中文路径，崩在打印上更冤枉。
    real_err = sys.stderr
    if not getattr(real_err, "_anstudy_color", False):
        sys.stderr = ColorStdout(real_err)


# ---------------------------------------------------------------- 服务端专用
def http_line(prefix, message):
    """服务端 [http] 那一行：按状态码上色。"""
    msg = (prefix or "") + str(message or "")
    return colorize(msg, pick_color_for(msg))
