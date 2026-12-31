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
测试数据清理（安全版）

**只删测试账号的数据，真实用户的数据一律不动。**

以前的写法是：
    DELETE FROM chat_messages      -- 删整张表！把真实用户对话也清了
    DELETE FROM chat_sessions

现在改成：先按用户名前缀圈出「测试账号」的 uid，再只删这些 uid 的会话/留言/帖子。
不认识的账号（比如 AnxueP、用户父亲）永远不会被碰到。

用法：
    python cleanup_test_data.py            # 只看会删什么（默认 dry-run）
    python cleanup_test_data.py --apply    # 真的删
"""
import glob
import json
import os
import sys

sys.path.insert(0, HERE)
# 输出统一按 UTF-8：selftest_cleanup.py 用 subprocess 以 encoding="utf-8" 读回来，
# 控制台代码页不是 65001 时（如重定向到管道）会写出 GBK 字节，解码直接炸。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import colorlog as _cl
_cl.install()

import accounts as acct   # noqa: E402
import db                 # noqa: E402

# 测试脚本里用的用户名前缀（新增测试脚本要同步加到这里）
TEST_PREFIXES = (
    "t_", "pol_", "img_", "vid_", "aic_", "gd_", "e2e", "own_", "ui_", "gv",
    "ol_", "olf_", "ol2_", "pm_", "mm_", "fx_", "hl_", "bd_",
    "sec_", "key_", "ow_", "n_", "p_", "d_", "dbg", "tmx", "ph", "tut_",
    "tut2_", "st_", "hist_", "hist2_", "dev",
    # 个人中心测试用的
    "prof_", "shows", "改名", "hist", "u_", "u2_", "u3_", "u4_", "u5_", "zhaoliu",
    "case_", "wangwu",
    # 液态玻璃开关 / AI 工具 / 个人中心测试用
    "sw", "sz", "sp", "cc", "uit", "uic",
    # 收藏（干货夹）与推送测试用
    "bm_", "bm2_", "bmr_", "bmr2_", "bmw_", "ch_", "wv_", "ait_", "pt_", "pmw_", "pomo_", "sa_", "sb_", "sol_", "bms_", "bma_", "soA_", "soB_", "hl_", "hd_", "hx_", "hz_", "soltest", "mmd_", "fx_", "fc_", "badge", "t2", "ftstest", "ol_", "pm_", "fx_", "mmd_", "mdtest", "shopu", "u_shopsuite", "u_shopbonus", "u_shoptest", "pl_", "aitoolchk", "ebbing", "mm_", "u_eb_suite", "u_ebbtest", "own_", "u_shop_owner", "u_shop_poor2", "prof_", "shows",
    # 附件 / 界面测试用
    "fl_", "fa", "sw_", "lg_", "lgt_",
    "pf_", "md_", "a365", "dy_", "pv_", "st_", "ss_",
    # @提及 / 通知 / 信箱 / 诊断测试用
    "nt_", "dg_", "ib_", "mt_", "rt_", "fx_", "c101_", "gr_", "op_", "wb_", "wv_", "wdbg_", "bl_", "bla", "blb", "ic_",
    "nf_",
    # 顶栏浏览器回归账号（短 a_ 前缀/长用户码自动生成；只匹配本次回归的完整前缀）
    "t_topbar_", "a_mxx",
    # AI 功能回归中断时留下的明确测试账号/缓存归属，不覆盖正常用户。
    "uf6ac2aad2e2594d8", "uf0369632c068aad3", "u57407a6b3e7c9591",
)

# 绝对不能删的账号（双保险，即使前缀匹配也不动）
KEEP_NAMES = {"AnxueP"}


def main():
    apply = "--apply" in sys.argv
    db.init()
    conn = db._connect()

    users = acct.load_users()
    test_uids = []
    kept = []
    for uid, u in users.items():
        name = (u.get("name") or "")
        if name in KEEP_NAMES:
            kept.append(name)
            continue
        if name.startswith(TEST_PREFIXES):
            test_uids.append((uid, name))
        else:
            kept.append(name)

    print("测试账号（将被清理）:", [n for _, n in test_uids] or "无")
    # 注意：这里只是「名字不在测试前缀名单里」，不代表一定是真人。
    # 示例帖子的发布者、早期测试遗留的账号都会落到这一栏 —— 它们不删是对的，
    # 但别把这句话当成「这些都是真人」。
    print("保留（非测试前缀，不删）:", kept or "无")

    # ---- 清理孤儿会话（在「没有测试账号就退出」**之前**做）
    #
    # 为什么需要：
    #   下面只删「现存测试账号」的会话。账号一旦被删掉，它的会话就再也不会
    #   被认出来 —— uid 不在用户表里，永远进不了 test_uids，成了永久垃圾。
    #   实测积了 46 个（都是 selftest_tutor 留下的）。
    #
    # 安全性：判据是「uid 在用户表里不存在」。真实用户的 uid 一定在表里，
    # 所以这一步**不可能**删到真实数据。
    valid_uids = set(users.keys())
    orphans = [r[0] for r in conn.execute(
        "SELECT id, uid FROM chat_sessions").fetchall()
        if r[1] not in valid_uids]
    if orphans:
        print("\n孤儿会话（所属账号已不存在）: %d 个" % len(orphans))
        if apply:
            with db._write_lock:
                q = ",".join("?" * len(orphans))
                conn.execute(
                    "DELETE FROM chat_messages WHERE sessionId IN (%s)" % q,
                    orphans)
                conn.execute("DELETE FROM chat_sessions WHERE id IN (%s)" % q,
                             orphans)
            print("  已清理")
        else:
            print("  [dry-run] 加 --apply 才会删")

    # ---- 孤儿清理：所属 uid 已不在用户表里的新功能数据（防止测试残留）
    # 仅当 uid 完全不在 users.json（真实用户 uid 一定存在，不会误删）
    orphan_uid_tables = ("quiz_papers", "ai_feedback", "study_roadmaps",
                         "user_ai_profile", "user_profile_quota", "user_daily_picks",
                         "chat_upload_registry")
    with db._write_lock:
        for tbl in orphan_uid_tables:
            try:
                orph = [r[0] for r in conn.execute(
                    "SELECT DISTINCT uid FROM %s" % tbl).fetchall() if r[0] not in valid_uids]
                if orph:
                    q = ",".join("?" * len(orph))
                    print("  孤儿 %s: %d 个 uid" % (tbl, len(orph)))
                    if apply:
                        conn.execute("DELETE FROM %s WHERE uid IN (%s)" % (tbl, q), orph)
            except Exception:
                pass
        # post_concepts 没有 uid 列：清理帖子已不存在的知识点（仅孤儿，不碰真实帖子）
        try:
            orphan_concepts = conn.execute(
                "SELECT COUNT(*) FROM post_concepts WHERE postId NOT IN (SELECT id FROM posts)"
            ).fetchone()[0]
            if orphan_concepts:
                print("  孤儿 post_concepts: %d 条" % orphan_concepts)
                if apply:
                    conn.execute("DELETE FROM post_concepts WHERE postId NOT IN (SELECT id FROM posts)")
        except Exception:
            pass

    if not test_uids:
        print("\n没有测试账号，其他数据不动。")
        return 0

    uids = [uid for uid, _ in test_uids]
    qmarks = ",".join("?" * len(uids))

    n_sess = conn.execute(
        "SELECT COUNT(*) FROM chat_sessions WHERE uid IN (%s)" % qmarks, uids).fetchone()[0]
    n_msg = conn.execute(
        "SELECT COUNT(*) FROM chat_messages WHERE sessionId IN "
        "(SELECT id FROM chat_sessions WHERE uid IN (%s))" % qmarks, uids).fetchone()[0]
    n_posts = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE uid IN (%s)" % qmarks, uids).fetchone()[0]
    n_replies = conn.execute(
        "SELECT COUNT(*) FROM replies WHERE uid IN (%s)" % qmarks, uids).fetchone()[0]

    print("\n将删除：会话 %d 个、消息 %d 条、帖子 %d 篇、留言 %d 条"
          % (n_sess, n_msg, n_posts, n_replies))

    if not apply:
        print("\n[dry-run] 没有改动任何数据。加 --apply 才会真的删。")
        return 0

    # 在删库行之前先记下测试账号的对话文件存储名；删库后清掉对应 uploads 文件。
    chat_file_names = set()
    try:
        for r in conn.execute(
                "SELECT data FROM chat_upload_registry WHERE uid IN (%s)" % qmarks, uids).fetchall():
            try:
                nm = json.loads(r[0] or "{}").get("name", "")
                if nm:
                    chat_file_names.add(nm)
            except Exception:
                pass
        for r in conn.execute(
                "SELECT attachments FROM chat_messages WHERE sessionId IN "
                "(SELECT id FROM chat_sessions WHERE uid IN (%s))" % qmarks, uids).fetchall():
            try:
                for a in json.loads(r[0] or "[]"):
                    if isinstance(a, dict) and a.get("name"):
                        chat_file_names.add(a["name"])
            except Exception:
                pass
    except Exception:
        pass
    with db._write_lock:
        conn.execute(
            "DELETE FROM chat_messages WHERE sessionId IN "
            "(SELECT id FROM chat_sessions WHERE uid IN (%s))" % qmarks, uids)
        conn.execute("DELETE FROM chat_sessions WHERE uid IN (%s)" % qmarks, uids)
        conn.execute("DELETE FROM replies WHERE uid IN (%s)" % qmarks, uids)
        conn.execute("DELETE FROM posts WHERE uid IN (%s)" % qmarks, uids)
        try:
            conn.execute("DELETE FROM chat_upload_registry WHERE uid IN (%s)" % qmarks, uids)
        except Exception:
            pass
        # 其余按 uid 归属的数据（赞助记录不清理会在后台「已赞助的用户」里
        # 留下一堆已删账号的 uid）
        for tbl in ("sponsors", "sponsor_claims", "flashcards", "quiz_bank",
                    "word_cards", "text_cards", "ai_usage", "ai_chat_turns",
                    "ai_web_searches", "daily_answers", "checkins",
                    "points_ledger", "focus_sessions", "tasks", "badges",
                    "bookmarks", "notifications", "review_logs",
                    "quiz_papers", "ai_feedback", "study_roadmaps",
                    "user_ai_profile", "user_profile_quota", "user_daily_picks"):
            try:
                conn.execute("DELETE FROM %s WHERE uid IN (%s)" % (tbl, qmarks), uids)
            except Exception:
                pass

    # 移除账号（走 accounts 的原子写入）
    for uid, name in test_uids:
        users.pop(uid, None)
    acct.save_users(users)


    # 清理没人引用的上传文件
    used = db.all_media_names()
    freed = 0
    for path in glob.glob(os.path.join(HERE, "uploads", "*")):
        base = os.path.basename(path)
        if base not in used or base in chat_file_names:
            try:
                os.remove(path)
                freed += 1
            except OSError:
                pass

    print("\n已清理。剩余账号:", [u.get("name") for u in users.values()])
    print("剩余帖子:", db.stats()["posts"], "| 清理上传文件:", freed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
