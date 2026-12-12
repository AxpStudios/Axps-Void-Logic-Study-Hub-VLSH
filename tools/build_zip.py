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
打包 VLSH.zip 用于发布

关键设计：
  1. **只打包仓库里跟踪的文件** —— 和 GitHub 上完全一致，
     不会混进 data/、uploads/、ai_config.json

  2. **加一层 VLSH/ 目录** —— 解压后是一个干净的文件夹，
     不会散落一地

  3. **打包前再验一遍** —— 万一有人改了 .gitignore，
     也不会把数据库打进去

  4. **附一份首次运行说明** —— 下载的人不知道要配 AI Key
"""
import os
import subprocess
import sys
import zipfile

# 输出统一按 UTF-8。Windows 控制台默认 GBK，下面打清单用的 ✓/✗ 会抛
# UnicodeEncodeError —— 包其实已经打好，却报成失败退出。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = HERE
OUT_DIR = r"D:\dsh"          # 和 VLSH 同级
OUT_ZIP = os.path.join(OUT_DIR, "VLSH.zip")
GIT = r"D:\Program Files\Git\cmd\git.exe"
if not os.path.isfile(GIT):
    GIT = "git"

# 打死不能进包的东西
FORBIDDEN = ("data/", "uploads/", "ai_config.json", "admins.json",
             "admin_key.json", "__pycache__/", ".git/")

HERE = """VLSH - 首次运行说明
================================================

一、环境
    需要 Python 3.9 或更新版本。没有的去 https://www.python.org/downloads/
    安装时记得勾选 "Add Python to PATH"。

二、启动
    双击 .启动论坛.bat
    或者命令行：python launch.py

    服务启动在 8921 端口，浏览器打开：
    http://127.0.0.1:8921/forum.html

    不会自动开浏览器，地址要自己复制。

三、第一次进后台
    启动时控制台会打印一行「站长密钥: anstudy-xxxxx」
    把它记下来 —— 进后台需要输入它。

    这个密钥是首次运行时随机生成的，存在上一级目录的
    admin_key.json 里。丢了就在那个文件里找。

四、配置 AI（可选）
    AI 功能需要 API Key。不配也能用论坛，只是 AI 按钮会提示未配置。

    1. 复制 ai_config.example.json 到上一级目录，改名为 ai_config.json
       即：项目目录放在 D:\\dsh\\VLSH，配置就放在 D:\\dsh\\ai_config.json
    2. 填 api_key（智谱 GLM 的 Key，https://open.bigmodel.cn/ 免费申请）
    3. 或者用本地模型：装 Ollama，拉一个模型，
       把 default_provider 改成 "deepseek"

五、数据存在哪
    数据库：data/forum.db
    上传的图片视频：uploads/
    备份就拷这两个。

六、常见问题
    - 端口被占用：启动器会提示，8921 是固定的（配了 frp 穿透）
    - 中文乱码：用 Windows Terminal 或 PowerShell，别用老 cmd
    - AI 报 429：调用太频繁，等一分钟

许可证：AGPL-3.0，见 LICENSE
仓库：https://github.com/AxpStudios/Axps-Void-Logic-Study-Hub-VLSH
"""


def main():
    # ---- 1. 从 git 拿跟踪的文件列表（和仓库完全一致）
    p = subprocess.run([GIT, "ls-files"], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        print("拿不到 git 文件列表:", p.stderr[:200])
        return 1
    files = [l.strip() for l in p.stdout.splitlines() if l.strip()]

    # ---- 2. 拦一道
    bad = [f for f in files for pat in FORBIDDEN if f.startswith(pat)]
    if bad:
        print("!! 以下敏感文件在跟踪列表里，中止打包：")
        for b in bad:
            print("   " + b)
        return 1

    print("待打包 %d 个文件" % len(files))

    # ---- 3. 写 zip
    if os.path.exists(OUT_ZIP):
        os.remove(OUT_ZIP)
    added = 0
    total_size = 0
    with zipfile.ZipFile(OUT_ZIP, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            src = os.path.join(ROOT, f.replace("/", os.sep))
            if not os.path.isfile(src):
                print("  [跳过] 文件不存在: " + f)
                continue
            z.write(src, "VLSH/" + f)
            added += 1
            total_size += os.path.getsize(src)

        # 附一份说明
        z.writestr("VLSH/首次运行说明.txt", HERE)

    size = os.path.getsize(OUT_ZIP)
    print()
    print("=" * 56)
    print("  VLSH.zip")
    print("=" * 56)
    print("  文件数: %d" % added)
    print("  原始大小: %.2f MB" % (total_size / 1048576))
    print("  压缩后: %.2f MB" % (size / 1048576))
    print("  压缩率: %.0f%%" % (100.0 * size / max(total_size, 1)))
    print("  路径: " + OUT_ZIP)

    # ---- 4. 验证 zip 内容
    print()
    print("  内容抽查：")
    with zipfile.ZipFile(OUT_ZIP) as z:
        names = z.namelist()
        must = ["VLSH/forum.html", "VLSH/serve.py", "VLSH/README.md",
                "VLSH/LICENSE", "VLSH/.启动论坛.bat", "VLSH/首次运行说明.txt"]
        for m in must:
            print("    %-40s %s" % (m, "✓" if m in names else "✗ 缺失"))
        # 确认没有敏感文件
        leak = [n for n in names if any(k in n for k in FORBIDDEN)]
        print("    %-40s %s" % ("敏感文件检查",
                               "✓ 无" if not leak else "✗ " + str(leak[:3])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
