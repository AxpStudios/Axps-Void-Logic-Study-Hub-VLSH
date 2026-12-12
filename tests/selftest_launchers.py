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
多系统启动脚本回归

五个入口都指向同一份 launch.py：
    .启动论坛.bat        Windows 双击（batch）
    .start.ps1           Windows PowerShell
    .start.sh            Linux / macOS
    .启动论坛.command     macOS 双击
    .start.py            只要有 Python 就行

重点检查的是「跨平台真的能用」而不只是「文件存在」：
  - bash 脚本必须是 LF 行尾（CRLF 会让 Linux/macOS 报 bad interpreter）
  - .ps1 必须带 UTF-8 BOM（否则 PowerShell 5.1 按 GBK 读，中文变乱码）
  - .bat 必须是纯 ASCII（cmd 对编码极不友好）
  - 都不能写死本机路径
  - 都要能真的找到 Python 并启动
"""
import io
import os
import re
import subprocess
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


def read_bytes(name):
    p = os.path.join(HERE, name)
    if not os.path.isfile(p):
        return None
    return io.open(p, "rb").read()


def read_text(name):
    b = read_bytes(name)
    return None if b is None else b.decode("utf-8", errors="replace")


SCRIPTS = [".启动论坛.bat", ".start.ps1", ".start.sh", ".启动论坛.command", ".start.py"]

# ============================================================ A. 都存在
print("--- A. 五个入口都在 ---")
for s in SCRIPTS:
    check("有 %s" % s, os.path.isfile(os.path.join(HERE, s)))

# ============================================================ B. 行尾
print("\n--- B. 行尾（跨平台最容易踩的坑）---")
# bash 脚本必须是 LF —— CRLF 会让 shebang 变成 `#!/usr/bin/env bash\r`
for s in (".start.sh", ".启动论坛.command"):
    b = read_bytes(s)
    if b is None:
        check("%s 存在" % s, False)
        continue
    check("%s 用 LF 行尾" % s, b"\r\n" not in b,
          "发现 CRLF，Linux/macOS 会报 bad interpreter")

# shebang 必须在第一行且完整
for s in (".start.sh", ".启动论坛.command"):
    t = read_text(s)
    if t:
        first = t.split("\n")[0].rstrip()
        check("%s 有正确 shebang" % s, first in ("#!/usr/bin/env bash", "#!/bin/bash"), first)

# ============================================================ C. 编码
print("\n--- C. 编码 ---")
# .ps1 必须带 BOM：没 BOM 的 UTF-8 会被 PowerShell 5.1 当 GBK 读
b = read_bytes(".start.ps1")
if b:
    check(".start.ps1 有 UTF-8 BOM",
          b[:3] == b"\xef\xbb\xbf",
          "没有 BOM，PowerShell 5.1 会把中文读成乱码")

# .bat 必须纯 ASCII
b = read_bytes(".启动论坛.bat")
if b:
    non_ascii = [x for x in b if x > 127]
    check(".启动论坛.bat 是纯 ASCII", len(non_ascii) == 0,
          "有 %d 个非 ASCII 字节" % len(non_ascii))

# bash 脚本里要设编码，否则 Git Bash 下中文乱码
for s in (".start.sh", ".启动论坛.command"):
    t = read_text(s) or ""
    check("%s 设置 LANG" % s, "LANG=" in t)
    check("%s 设置 PYTHONIOENCODING" % s, "PYTHONIOENCODING" in t)

# launch.py 也要处理输出编码
lp = read_text("launch.py") or ""
check("launch.py 处理输出编码", "reconfigure" in lp)

# ============================================================ D. 不能写死本机路径
print("\n--- D. 不写死本机路径 ---")
for s in SCRIPTS:
    t = read_text(s) or ""
    bad = re.search(r'[A-Za-z]:\\\\?(Users|dsh)\\\\', t)
    # 只在代码里查，注释里的说明不算
    code_lines = [ln for ln in t.split("\n")
                  if not ln.strip().startswith(("#", "REM", "::", "'"))]
    code = "\n".join(code_lines)
    hit = re.search(r"[A-Za-z]:\\\\Users\\\\|D:\\\\dsh\\\\VLSH", code)
    check("%s 没有硬编码路径" % s, hit is None, hit.group(0) if hit else "")

# ============================================================ E. 都指向 launch.py
print("\n--- E. 都交给 launch.py（逻辑只有一份）---")
for s in (".启动论坛.bat", ".start.ps1", ".start.sh", ".启动论坛.command", ".start.py"):
    t = read_text(s) or ""
    check("%s 调用 launch.py" % s, "launch.py" in t)

# ============================================================ F. 找 Python 的方式一致
print("\n--- F. 找 Python 的方式一致 ---")
sh = read_text(".start.sh") or ""
check("sh 先看 DSH_PYTHON", "DSH_PYTHON" in sh)
check("sh 再看 .venv", ".venv/bin" in sh)
check("sh 最后用 PATH", "python3" in sh)
check("sh 检查版本 >= 3.9", "3, 9" in sh or "(3,9)" in sh)

ps = read_text(".start.ps1") or ""
check("ps1 先看 DSH_PYTHON", "DSH_PYTHON" in ps)
check("ps1 再看 .venv", ".venv\\Scripts" in ps or ".venv/Scripts" in ps)
check("ps1 最后用 PATH", "python.exe" in ps)
check("ps1 检查版本", "version_info" in ps)

sp = read_text(".start.py") or ""
check(".start.py 检查版本", "MIN_VER" in sp)
check(".start.py 检查必需文件", "check_files" in sp)
check(".start.py 检查端口", "check_port" in sp)

# ============================================================ G. launch.py 跨平台
print("\n--- G. launch.py 跨平台 ---")
check("launch.py 支持 .venv/bin（Linux/macOS）",
      '"bin", "python"' in lp or "'bin', 'python'" in lp)
check("launch.py 按平台选解释器名", 'os.name == "nt"' in lp)
check("launch.py 支持 ANSTUDY_PORT", "ANSTUDY_PORT" in lp)
check("launch.py 把端口传给 serve.py", '"--port"' in lp)

# ============================================================ H. 实跑
print("\n--- H. 实际运行 ---")
PY = sys.executable

# .start.py --check
r = subprocess.run([PY, os.path.join(HERE, ".start.py"), "--check"],
                   cwd=HERE, capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=60)
check(".start.py --check 通过", r.returncode == 0, r.stdout[-300:] + r.stderr[-200:])
check(".start.py 输出解释器路径", "解释器" in r.stdout or "Python" in r.stdout)

# .start.py 语法
for s in (".start.py", "launch.py"):
    p = subprocess.run([PY, "-m", "py_compile", os.path.join(HERE, s)],
                       capture_output=True, text=True)
    check("%s 语法正确" % s, p.returncode == 0, p.stderr[-200:])

# bash 语法（有 bash 就查）
BASHES = [
    r"D:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\bin\bash.exe",
    "/bin/bash", "/usr/bin/bash", "/usr/local/bin/bash",
]
bash = next((b for b in BASHES if os.path.isfile(b)), None)
if bash:
    for s in (".start.sh", ".启动论坛.command"):
        p = subprocess.run([bash, "-n", os.path.join(HERE, s)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        check("%s bash 语法正确" % s, p.returncode == 0, p.stderr[-200:])
else:
    print("     [i] 没有 bash，跳过语法检查")

# ============================================================ I. 跨平台纯净度
print("\n--- I. 运行时代码不能有平台专属依赖 ---")
# 这些文件是 Mac/Linux 用户会真正执行的
_RUNTIME = ["launch.py", "serve.py", "db.py", "accounts.py", "forum.py",
            ".start.py"]
for _f in _RUNTIME:
    _p = os.path.join(HERE, _f)
    if not os.path.isfile(_p):
        check("%s 存在" % _f, False)
        continue
    _src = io.open(_p, encoding="utf-8").read()
    # 1. 不能有盘符绝对路径
    _drive = re.findall(r"""['"][A-Za-z]:[\\/]""", _src)
    check("%s 没有盘符路径" % _f, not _drive, _drive[:3])
    # 2. netstat/findstr 必须包在 os.name 分支里（否则 Mac 上提示错命令）
    if "netstat" in _src:
        # 只检查**代码行**里的 netstat —— 注释里提到它是说明文字，不算
        # （第一版没排除注释，launch.py 那句「写死 netstat 在 macOS 上跑不起来」
        #   被当成了实际问题，报了一次假错）
        _bad = []
        _lines = _src.split("\n")
        for _i, _line in enumerate(_lines):
            if "netstat" not in _line:
                continue
            if _line.strip().startswith("#"):
                continue                      # 注释，跳过
            _ctx = "\n".join(_lines[max(0, _i - 6):_i])
            if 'os.name == "nt"' not in _ctx and "os.name == 'nt'" not in _ctx:
                _bad.append(_i + 1)
        check("%s 的 netstat 有平台分支" % _f, not _bad, _bad)

# launch.py 找解释器必须同时覆盖 Windows 和 POSIX 布局
_lp = io.open(os.path.join(HERE, "launch.py"), encoding="utf-8").read()
check("launch.py 找 .venv/bin", '"bin", "python"' in _lp, "Linux/macOS 的 venv 布局")
check("launch.py 找 .venv/Scripts", '"Scripts", "python.exe"' in _lp, "Windows 的 venv 布局")
check("launch.py 按平台选解释器名", 'os.name == "nt"' in _lp)

print()
print(cl.ok("FAILED: 0") if not FAILS else cl.err("FAILED: %d" % len(FAILS)))
sys.exit(1 if FAILS else 0)
