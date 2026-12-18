# -*- coding: utf-8 -*-
r"""
跨平台启动器（任何系统都能用）

用途：
  不是每个环境都有 bash，也不是每个都有 PowerShell。
  这个文件只要有 Python 就能跑，三个系统一致。

    python .start.py            # 启动
    python .start.py --check    # 只检查环境，不启动

和 launch.py 的关系：
  这个文件只负责「找 Python + 自检」，找到后把控制权交给 launch.py
  （真正的启动逻辑只有一份，避免三个平台各写一套走样）。

  在 Linux/macOS 上，用 ./.start.sh；
  在 Windows 上，用 .启动论坛.bat 或 .start.ps1；
  都没有的时候，用这个。
"""
import os
import platform
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MIN_VER = (3, 9)

# stdout 可能是文件/管道（比如被 .bat 或重定向），默认是块缓冲 —— 那样自检横幅
# 会一直卡在缓冲区里，等 launch.py 输出完才一起冒出来，顺序全乱。
# 改成行缓冲，每行即时可见。
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass


def which_python():
    """找解释器。当前这个就是 Python，所以直接返回它自己。"""
    return sys.executable


def check_version():
    cur = sys.version_info[:2]
    if cur < MIN_VER:
        print()
        print("  [错误] Python 版本太低：%d.%d" % cur)
        print("         需要 %d.%d 或更新版本。" % MIN_VER)
        print()
        return False
    return True


def check_files():
    """必需文件在不在"""
    need = ["serve.py", "forum.html", "db.py", "accounts.py", "forum.py"]
    missing = [f for f in need if not os.path.isfile(os.path.join(HERE, f))]
    if missing:
        print()
        print("  [错误] 缺少文件：")
        for m in missing:
            print("         " + m)
        print("         你可能只下载了一部分，重新下载完整包。")
        print()
        return False
    return True


def check_port(port=8921):
    """端口被占了吗"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.4)
    try:
        busy = s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()
    if busy:
        # 是不是已经在跑了？
        import urllib.request
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d/api/site" % port, timeout=2) as r:
                if b'"ok": true' in r.read():
                    print()
                    print("  VLSH 已经在运行了：")
                    print("  http://127.0.0.1:%d/forum.html" % port)
                    print()
                    return "already"
        except Exception:
            pass
        print()
        print("  [错误] 端口 %d 被别的程序占用了。" % port)
        print("         查一下是谁：")
        if os.name == "nt":
            print("           netstat -ano | findstr :%d" % port)
        else:
            print("           lsof -i :%d" % port)
        print()
        return "busy"
    return "free"


def main():
    print()
    print("  ============================================")
    print("   VLSH 启动器")
    print("  ============================================")
    print("  系统    : %s" % platform.platform())
    print("  Python  : %s" % sys.version.split()[0])
    print("  解释器  : %s" % which_python())
    print()

    if not check_version():
        return 1
    if not check_files():
        return 1

    print("  文件检查: 通过")
    # 端口跟着 ANSTUDY_PORT 走（.start.ps1 -Port 会设这个；默认 8921）
    try:
        _port = int(os.environ.get("ANSTUDY_PORT") or 8921)
    except ValueError:
        _port = 8921
    state = check_port(_port)
    if state == "already":
        return 0
    if state == "busy":
        return 1
    print("  端口检查: %d 空闲" % _port)
    print()

    if "--check" in sys.argv:
        print("  [--check] 只做自检，不启动。")
        return 0

    print("  启动中...")
    print()
    # 交给 launch.py —— 那边有端口占用检测、彩色日志、子进程管理
    p = subprocess.call([sys.executable, os.path.join(HERE, "launch.py")],
                        cwd=HERE)
    return p


if __name__ == "__main__":
    sys.exit(main())
