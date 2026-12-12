# -*- coding: utf-8 -*-
r"""
一键启动 VLSH（端口固定 8921）

这个文件只做「启动」这一件事，三个平台的启动脚本都指向它：
    .启动论坛.bat        Windows 双击
    .start.ps1           Windows PowerShell（彩色、报错更清楚）
    .start.sh            Linux / macOS
    .启动论坛.command     macOS 双击
    .start.py            只要有 Python 就能跑，不依赖 bash/PowerShell

不会自动打开浏览器 —— 只在窗口里打印地址，要访问自己点/复制。
配合 frp 使用时直接走外网地址。
"""
import os
import subprocess
import sys
import time
import urllib.request

# ---------------------------------------------------------------- 输出编码
#
# 为什么要管这个：
#   同一份中文，在不同终端下的默认编码不一样 ——
#     Windows cmd / Git Bash   GBK(936)
#     Windows Terminal / 新版 PowerShell  UTF-8
#     Linux / macOS             UTF-8
#   不处理的话，在 Git Bash 里跑 .start.sh 会看到一屏乱码（实测过）。
#
# 做法：尽量把 stdout/stderr 切到 UTF-8；
# 切不动（老终端）就退回 ASCII 化输出，至少不会出现乱码方块。
def _setup_io():
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            # Python < 3.7 或流被重定向到不支持 reconfigure 的对象
            pass


_setup_io()

HERE = os.path.dirname(os.path.abspath(__file__))

# 端口默认 8921（frp 指向它，不能随便改）。
# ANSTUDY_PORT 只给本地临时调试用 —— 换了端口外网就穿不进来了。
PORT = 8921
_env_port = (os.environ.get("ANSTUDY_PORT") or "").strip()
if _env_port.isdigit():
    PORT = int(_env_port)

HOME = "forum.html"
HOST = "127.0.0.1"
URL = "http://%s:%d/%s" % (HOST, PORT, HOME)

# 彩色控制台输出
# 用 HERE 而不是写死的绝对路径 —— 否则别人把项目 clone 到别的位置就跑不起来
sys.path.insert(0, HERE)
import colorlog as _cl  # noqa: E402
_cl.install()


# 候选解释器：先看环境变量，再退回系统 PATH。
#
# 不再硬编码本机路径 —— 那会把用户名和目录结构带进公开仓库，
# 而且别人 clone 下来也找不到那个路径。
CANDIDATES = []

# DSH 自带的 Python（如果这个仓库正好跑在 DSH 环境里）
_env_py = os.environ.get("DSH_PYTHON") or ""
if _env_py and os.path.isfile(_env_py):
    CANDIDATES.append(_env_py)

# 仓库自己的虚拟环境。
# venv 的目录结构随平台不同：
#   Windows  .venv\Scripts\python.exe
#   Linux/macOS  .venv/bin/python
for _sub in (("Scripts", "python.exe"), ("bin", "python"), ("bin", "python3")):
    _venv = os.path.join(HERE, ".venv", *_sub)
    if os.path.isfile(_venv):
        CANDIDATES.append(_venv)

if os.name == "nt":
    CANDIDATES += ["python.exe", "py.exe"]
else:
    CANDIDATES += ["python3", "python"]


def find_python():
    from shutil import which
    for c in CANDIDATES:
        if os.path.isabs(c):
            if os.path.isfile(c):
                return c
        else:
            w = which(c)
            if w:
                return w
    return None


def port_busy():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        return s.connect_ex((HOST, PORT)) == 0
    finally:
        s.close()


def is_ours():
    """8921 上响应的确实是 VLSH"""
    try:
        with urllib.request.urlopen("http://%s:%d/api/site" % (HOST, PORT), timeout=2) as r:
            return b'"ok": true' in r.read()
    except Exception:
        return False


def main():
    if port_busy():
        if is_ours():
            print()
            print("  VLSH is already running.")
            print("  " + URL)
            print()
            time.sleep(1.0)
            return 0
        print()
        print("  [ERROR] Port %d is used by another program." % PORT)
        print("          frp points to this port, so it cannot be changed.")
        # 按平台给对应的命令 —— 写死 netstat 在 macOS/Linux 上跑不起来
        if os.name == "nt":
            print("          Check who holds it:  netstat -ano | findstr :%d" % PORT)
        else:
            print("          Check who holds it:  lsof -i :%d" % PORT)
        print()
        return 1

    py = find_python()
    if not py:
        print()
        print("  [ERROR] Python not found.")
        print()
        return 1

    print()
    print("  Starting VLSH on port %d ..." % PORT)
    print("  Local : " + URL)
    print("  Keep this window open; type  stop  + Enter to quit.")
    print()

    # 带上 FORCE_COLOR：本机环境默认设了 NO_COLOR=1，
    # 不覆盖的话子进程日志会没颜色。
    env = dict(os.environ)
    env["FORCE_COLOR"] = "1"
    env.pop("NO_COLOR", None)
    # 把端口显式传给 serve.py。
    # 不传的话它自己会用 FIXED_PORT（8921），
    # ANSTUDY_PORT 就只在 launch.py 这一层生效、子进程不知道，两边不一致。
    cmd = [py, os.path.join(HERE, "serve.py")]
    if PORT != 8921:
        cmd += ["--port", str(PORT)]
    try:
        return subprocess.call(cmd, cwd=HERE, env=env)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
