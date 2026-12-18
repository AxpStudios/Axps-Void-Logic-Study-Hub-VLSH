#!/usr/bin/env bash
# ============================================================
#  VLSH launcher — Linux / macOS
#
#  只做一件事：找到 Python，然后交给 launch.py。
#  （真正的逻辑在 launch.py 里，三个平台共用同一份，避免各写一套走样。）
#
#  用法：
#      ./.start.sh            # 启动
#      bash .start.sh         # 没执行权限时这样跑
#
#  首次使用可能需要：
#      chmod +x .start.sh
# ============================================================
set -u

# 切到脚本所在目录（不管从哪里调用）
cd "$(dirname "$0")" || exit 1

# 统一 UTF-8。
# 在 Windows 的 Git Bash 里 LANG 通常是空的，Python 会退回 GBK，
# 中文输出就变乱码（实测过）。Linux / macOS 本来就是 UTF-8，设了也无害。
export LANG="${LANG:-en_US.UTF-8}"
export LC_ALL="${LC_ALL:-en_US.UTF-8}"
export PYTHONIOENCODING="utf-8"

# ---- 找 Python --------------------------------------------------
PY=""

# 1. 环境变量显式指定
if [ -n "${DSH_PYTHON:-}" ] && [ -x "$DSH_PYTHON" ]; then
    PY="$DSH_PYTHON"
fi

# 2. 仓库自带的虚拟环境
if [ -z "$PY" ]; then
    for cand in ".venv/bin/python" ".venv/bin/python3"; do
        if [ -x "$cand" ]; then
            PY="$cand"
            break
        fi
    done
fi

# 3. 系统 PATH
if [ -z "$PY" ]; then
    for name in python3 python; do
        if command -v "$name" >/dev/null 2>&1; then
            PY="$name"
            break
        fi
    done
fi

if [ -z "$PY" ]; then
    echo ""
    echo "  [ERROR] 没找到 Python。"
    echo "          装 Python 3.9 或更新版本，确保在 PATH 里。"
    echo ""
    echo "          Ubuntu/Debian:  sudo apt install python3"
    echo "          macOS (brew):   brew install python3"
    echo ""
    exit 1
fi

# ---- 版本检查 ---------------------------------------------------
# 低于 3.9 的 f-string / dict 合并语法会出问题，提前拦住。
"$PY" - <<'PYCHECK' || exit 1
import sys
if sys.version_info < (3, 9):
    print("")
    print("  [ERROR] Python 版本太低：%d.%d" % sys.version_info[:2])
    print("          需要 3.9 或更新版本。")
    print("")
    sys.exit(1)
PYCHECK

echo ""
echo "  用这个 Python: $PY"
# 走 .start.py：它会先把系统/Python/文件/端口自检打出来，再交给 launch.py
exec "$PY" .start.py
