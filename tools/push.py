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
一键推送到 GitHub

用法：
    python push.py                     # 自动提交所有改动并推送
    python push.py "改了登录页"         # 指定提交说明
    python push.py --dry               # 只看会提交什么，不实际推

为什么要这个脚本：
  这个网络环境下 github.com 时通时不通，直接 git push 经常 502。
  脚本会自动重试，并在重试前切到 HTTP/1.1（HTTP/2 更容易被打断）。

安全前提：
  .gitignore 已经排除了 data/、uploads/、ai_config.json、admins.json。
  脚本会再检查一遍，绝不让这些文件进仓库。
"""
import os
import subprocess
import sys
import time

# 输出统一按 UTF-8。Windows 控制台默认 GBK，下面打印的 ✓ 等字符会
# 直接抛 UnicodeEncodeError —— 推送其实已经成功了，却报成失败退出。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
GIT = r"D:\Program Files\Git\cmd\git.exe"
if not os.path.isfile(GIT):
    GIT = "git"

# 绝对不能进仓库的路径前缀
FORBIDDEN = [
    "data/", "uploads/", "ai_config.json", "admins.json",
    "admin_key.json", "__pycache__/",
]


def run(args, check=False):
    """跑一条 git 命令，返回 (code, stdout+stderr)"""
    p = subprocess.run([GIT] + args, cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    if check and p.returncode != 0:
        print(out)
        raise SystemExit("git %s 失败" % " ".join(args))
    return p.returncode, out.strip()


def guard():
    """提交前拦一道：敏感文件绝不能进去"""
    _, out = run(["diff", "--cached", "--name-only"])
    staged = [l for l in out.splitlines() if l.strip()]
    bad = [f for f in staged for p in FORBIDDEN if f.startswith(p)]
    if bad:
        print("  [错误] 以下敏感文件被暂存了，已中止：")
        for b in bad:
            print("     " + b)
        print("  检查 .gitignore，或用 git reset HEAD <文件> 撤回")
        raise SystemExit(1)
    return staged


def push_with_retry(tries=5):
    """推送到远端，失败自动重试"""
    for i in range(1, tries + 1):
        code, out = run(["push", "origin", "main"])
        if code == 0:
            return True, out
        # 502 / 连接重置：等一下重试
        if any(k in out for k in ("502", "disconnect", "hung up",
                                   "Connection was reset", "timed out")):
            wait = min(3 * i, 15)
            print("  第 %d 次失败（网络波动），%d 秒后重试..." % (i, wait))
            time.sleep(wait)
            # 第二次起强制 HTTP/1.1
            if i == 1:
                run(["config", "http.version", "HTTP/1.1"])
            continue
        return False, out
    return False, out


def main():
    dry = "--dry" in sys.argv
    msg = " ".join(a for a in sys.argv[1:] if not a.startswith("--")).strip()

    print("=" * 56)
    print("  VLSH -> GitHub")
    print("=" * 56)
    print()

    # 远端可达性
    code, out = run(["ls-remote", "origin", "refs/heads/main"])
    if code != 0:
        print("  [错误] 连不上远端，检查网络")
        print("  " + out[:200])
        return 1
    remote_head = out.split()[0][:7] if out else "(空)"
    local_head = run(["rev-parse", "--short", "HEAD"])[1]
    print("  远端: " + remote_head)
    print("  本地: " + local_head)

    # 暂存
    run(["add", "-A"])
    code, out = run(["diff", "--cached", "--name-only"])
    changed = [l for l in out.splitlines() if l.strip()]

    if not changed:
        print()
        print("  没有改动，无需提交。")
        _, ahead = run(["rev-list", "--count", "origin/main..HEAD"])
        if ahead and ahead.strip() != "0":
            print("  但有 %s 个提交还没推。" % ahead.strip())
            if not dry:
                ok, out2 = push_with_retry()
                print("  " + ("推送完成 ✓" if ok else "推送失败: " + out2[:150]))
                return 0 if ok else 1
        return 0

    staged = guard()
    print()
    print("  改动 %d 个文件:" % len(staged))
    for f in staged[:12]:
        print("     " + f)
    if len(staged) > 12:
        print("     ... 还有 %d 个" % (len(staged) - 12))
    print()

    if dry:
        print("  [dry-run] 不提交、不推送。")
        return 0

    if not msg:
        msg = "Update %d files" % len(staged)
        # 按文件类型给个更有意义的默认说明
        if all(f.endswith(".md") for f in staged):
            msg = "Update docs"
        elif any("selftest" in f for f in staged):
            msg = "Update tests"
    print("  提交说明: " + msg)
    code, out = run(["commit", "-m", msg])
    if code != 0:
        print("  提交失败: " + out[:200])
        return 1
    print("  " + out.splitlines()[0] if out else "")

    print()
    print("  推送到 GitHub...")
    ok, out2 = push_with_retry()
    if ok:
        print("  ✓ 推送成功")
        print("  https://github.com/AxpStudios/Axps-Void-Logic-Study-Hub-VLSH")
        return 0
    print("  ✗ 推送失败:")
    print("  " + out2[:300])
    return 1


if __name__ == "__main__":
    sys.exit(main())
