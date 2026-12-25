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
"""AI 总结模块自检：配置读取 / 脱敏 / 限流 / 无 Key 时的错误路径（不真正联网）"""
import json
import os
import sys
import uuid

import colorlog as _cl
_cl.install()
import ai_summary as ai   # noqa: E402

FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (("  " + str(extra)) if not cond else ""))
    if not cond:
        FAILS.append(name)


# 1. 配置读取
cfg = ai.load_config()
check("config loads", isinstance(cfg, dict) and "models" in cfg, cfg)
check("config file exists", os.path.isfile(ai.AI_CONFIG_FILE), ai.AI_CONFIG_FILE)

# 2. 未配置 Key 时明确报错
saved = cfg.get("api_key")
saved_ds = cfg.get("ds_api_key")
# 使用隔离配置验证缺 Key，后续测试不改动真实生产密钥。
saved_path = ai.AI_CONFIG_FILE
import tempfile
_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
ai.AI_CONFIG_FILE = os.path.join(_tmp.name, "ai_config.json")
try:
    # 两个后端的 key 都要清掉，否则另一个还能用，就不会报「没配 key」
    cfg["api_key"] = ""
    cfg["ds_api_key"] = ""
    ai.save_config(cfg)
    ok, msg, _ = ai.summarize("t", "b")
    check("no key -> clear error", (not ok) and ("API Key" in msg or "Key" in msg), msg)

    # 3. key 脱敏
    check("mask short", ai.mask_key("") == "", ai.mask_key(""))
    check("mask long", ai.mask_key("abcdefghijklmnop") == "abcd****mnop", ai.mask_key("abcdefghijklmnop"))
    check("mask no full key leaked", "abcdefghijkl" not in ai.mask_key("abcdefghijklmnop"))

    # 4. 限流
    uid = "u" + uuid.uuid4().hex[:6]
    hits = 0
    for _ in range(ai.RATE_MAX):
        limited, _w = ai.rate_limited(uid)
        if not limited:
            hits += 1
    limited, wait = ai.rate_limited(uid)
    check("rate limit after %d" % ai.RATE_MAX, limited and wait > 0, (limited, wait))
    check("rate allowed on fresh user", ai.rate_limited("u" + uuid.uuid4().hex[:6])[0] is False)

    # 5. 错误的 key 应该给出可读错误（真的会发一次请求，需要网络）
    cfg["models"] = ["glm-4-flash"]
    cfg["api_key"] = "00000000.invalidsecret0000000000000000"
    cfg["timeout"] = 20
    ai.save_config(cfg)
    ok, msg, _ = ai.summarize("测试", "测试内容")
    check("bad key -> handled, no crash",
          ok is False and isinstance(msg, str) and len(msg) > 0, msg)
    print("     错误信息示例:", msg[:90])
finally:
    ai.AI_CONFIG_FILE = saved_path
    print("\n[隔离配置测试完成，生产 AI 配置未改动]")

print()
print("FAILED: %d" % len(FAILS))
sys.exit(1 if FAILS else 0)
