# -*- coding: utf-8 -*-
"""九项个人/社区工具回归：独立临时 SQLite + 临时账号目录，不触碰真实站库。"""
import csv
import io
import json
import os
import pathlib
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import db
import accounts as acct
import forum as fm
import web_feeds
import export_data
import revisions
import backup as backup_mod

FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (("  " + str(detail)[:300]) if not ok else ""))
    if not ok:
        FAILS.append(name)


def call(base, method, path, body=None, token=None, admin=None, raw=False):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if admin:
        req.add_header("X-Admin-Token", admin)
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            rawdata = r.read()
            ctype = r.headers.get("Content-Type", "")
            return r.status, (rawdata if raw else json.loads(rawdata.decode("utf-8"))), ctype
    except urllib.error.HTTPError as e:
        rawdata = e.read()
        try:
            return e.code, json.loads(rawdata.decode("utf-8")), ""
        except Exception:
            return e.code, rawdata, ""
    except Exception as e:
        return 0, {"error": str(e)}, ""


def main():
    # 所有测试都使用临时文件，不修改真实 forum.db / users.json / admins.json。
    tmp = tempfile.TemporaryDirectory(prefix="vls-tools-")
    td = tmp.name
    old = (db.DATA_DIR, db.DB_FILE, db._initialized, acct.DATA_ROOT, acct.DATA_DIR,
           acct.USERS_FILE, acct.ADMINS_FILE, acct.KEY_FILE, backup_mod.DEFAULT_BACKUP_DIR)
    try:
        db.DATA_DIR = os.path.join(td, "sqlite")
        db.DB_FILE = os.path.join(db.DATA_DIR, "forum.db")
        db._initialized = False
        db.init()
        conn = db._connect()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        check("new schema tables exist", {"post_revisions", "collections", "collection_items", "follows",
              "api_tokens", "webhook_events", "webhook_endpoints"}.issubset(tables), tables)
        count = sum(1 for t in tables if not t.startswith("posts_fts_") and t != "sqlite_sequence")
        check("fresh DB has 45 feature tables", count == 45, count)
        # post revision and diff
        p1 = {"id": "pt_" + os.urandom(4).hex(), "title": "第一版", "body": "line one\nline two", "category": "math",
              "tags": ["代数"], "uid": "u_a", "name": "t_a", "createdAt": 1000, "updatedAt": 1000,
              "lastReplyAt": 1000}
        p2 = dict(p1, title="第二版", body="line one\nline TWO")
        db.insert_post(p1)
        db.update_post_row(p1["id"], p2)
        revs = revisions.list_revisions(p1["id"])
        check("post revisions append", len(revs) == 2 and revs[0]["title"] == "第二版" and revs[1]["title"] == "第一版", revs)
        diff = revisions.diff_revisions(p1["id"])
        check("line diff marks changed title and body", any(x.startswith("-") and "第一版" in x for x in diff) and
              any(x.startswith("+") and "line TWO" in x for x in diff), diff)
        oldp, err = revisions.restore_revision(p1["id"], "u_test", 1)
        check("restore old revision creates new one", oldp and oldp["title"] == "第一版" and len(revisions.list_revisions(p1["id"])) == 3, err)

        # collections + visibility + markdown
        ok, col = export_data.collection_add("u_a", "Python 爬虫路线", "学习专题", True)
        check("collection create", ok and col and col["title"] == "Python 爬虫路线")
        ok2, _ = export_data.collection_items_set("u_a", col["id"], [{"postId": p1["id"], "sortOrder": 5}])
        check("collection item add", ok2)
        check("collection visible to public when public", export_data.collection_get(col["id"], viewer="u_b")[0])
        export_data.collection_update("u_a", col["id"], {"isPublic": False})
        check("private collection hides from other viewer", not export_data.collection_get(col["id"], viewer="u_b")[0])
        check("private collection export hides from another viewer", export_data.collection_export_markdown(col["id"], "u_b") is None)
        md = export_data.collection_export_markdown(col["id"], "u_a")
        check("collection markdown includes posts", md and "# Python 爬虫路线".encode() in md and b"line one" in md, md)

        # follows and public feed
        ok, follow = export_data.follow("u_a", "u_b", True)
        check("follow author and counts", ok and follow["following"] and follow["followers"] == 1, follow)
        check("cannot follow self", not export_data.follow("u_a", "u_a", True)[0])
        check("following IDs", export_data.following_ids("u_a") == ["u_b"])

        # PAT create / only hashes / revoke
        ok, tok = export_data.pat_create("u_a", "脚本同步", "write")
        check("PAT plaintext returned once", ok and tok["token"].startswith("vls_"))
        check("PAT only persisted hashed", conn.execute("SELECT tokenHash FROM api_tokens WHERE id=?", (tok["id"],)).fetchone()[0] != tok["token"])
        check("PAT resolves uid + updates lastUsedAt", export_data.pat_resolve(tok["token"]) == "u_a" and
              conn.execute("SELECT lastUsedAt FROM api_tokens WHERE id=?", (tok["id"],)).fetchone()[0] > 0)
        check("PAT read scope denied for write", export_data.pat_create("u_a", "read", "read")[1].get("token") and
              export_data.pat_resolve(export_data.pat_create("u_a", "read2", "read")[1]["token"], need_write=True) is None)
        check("PAT revoke prevents resolve", export_data.pat_revoke("u_a", tok["id"]) and export_data.pat_resolve(tok["token"]) is None)

        # JSON export ZIP: cards, posts, favorites, points, reports
        conn.execute("INSERT INTO flashcards (id,uid,question,answer,createdAt) VALUES (?,?,?,?,?)", ("fc1", "u_a", "1+1?", "2", 1))
        conn.execute("INSERT INTO word_cards (id,uid,word,meaning,createdAt) VALUES (?,?,?,?,?)", ("wd1", "u_a", "apple", "苹果", 1))
        conn.execute("INSERT INTO text_cards (id,uid,subject,title,body,createdAt) VALUES (?,?,?,?,?,?)", ("tx1", "u_a", "english", "Lesson", "Hello, world.", 1))
        conn.execute("INSERT INTO bookmarks (uid,postId,createdAt) VALUES (?,?,?)", ("u_a", p1["id"], 1))
        conn.execute("INSERT INTO points_ledger (id,uid,delta,reason,note,balance,createdAt) VALUES (?,?,?,?,?,?,?)", ("pl1", "u_a", 10, "checkin", "", 10, 1))
        zbytes = export_data.personal_zip("u_a")
        zin = zipfile.ZipFile(io.BytesIO(zbytes))
        names = set(zin.namelist())
        check("personal zip contains all requested files", {"posts.json", "bookmarks.json", "points.json", "weekly-report.json",
              "flashcards.csv", "flashcards-anki.csv", "flashcards.md"}.issubset(names), names)
        check("export zip post title", "第一版" in [(p.get("title") or "") for p in json.loads(zin.read("posts.json").decode("utf-8"))])
        csv_rows = list(csv.reader(io.StringIO(zin.read("flashcards.csv").decode("utf-8-sig"))))
        check("card CSV has BOM header and three card kinds", zin.read("flashcards.csv").startswith(b"\xef\xbb\xbf") and
              {r[0] for r in csv_rows[1:]} == {"flash", "word", "text"}, csv_rows[:3])
        anki = list(csv.reader(io.StringIO(zin.read("flashcards-anki.csv").decode("utf-8-sig"))))
        check("Anki CSV has three fields", len(anki) == 3 and all(len(r) == 3 for r in anki), anki)

        # feed XML well-formed, filtered, escaped
        bad_post = dict(p1, id="pt_xml", title="A & <B>", body="<script>alert(1)</script>", tags=["xml"], createdAt=2000)
        db.insert_post(bad_post)
        from xml.etree import ElementTree as ET
        rss = web_feeds.build_rss("https://example.test", tag="xml")
        atom = web_feeds.build_atom("https://example.test", category="math")
        rroot = ET.fromstring(rss); aroot = ET.fromstring(atom)
        check("RSS item is valid XML and filter contains exact tag", rroot.tag == "rss" and len(rroot.findall("./channel/item")) == 1 and
              rroot.find("./channel/item/title").text == "A & <B>" and "alert(1)" in rroot.find("./channel/item/description").text)
        check("Atom item is valid XML", aroot.tag.endswith("feed") and len(aroot.findall("{http://www.w3.org/2005/Atom}entry")) >= 1)

        # backup is SQLite consistent snapshot, includes json files
        acct.DATA_ROOT = td
        acct.DATA_DIR = os.path.join(td, "data"); os.makedirs(acct.DATA_DIR, exist_ok=True)
        acct.USERS_FILE = os.path.join(acct.DATA_DIR, "users.json")
        acct.ADMINS_FILE = os.path.join(td, "admins.json")
        acct.KEY_FILE = os.path.join(td, "admin_key.json")
        pathlib.Path(acct.USERS_FILE).write_text('{"u_test": {"name":"t_test"}}', encoding="utf-8")
        pathlib.Path(acct.ADMINS_FILE).write_text('{"names":[]}', encoding="utf-8")
        pathlib.Path(os.path.join(td, "oauth.json")).write_text('{}', encoding="utf-8")
        zpath = backup_mod.create_backup(os.path.join(td, "bk"), keep=2)
        bz = zipfile.ZipFile(zpath)
        bnames = bz.namelist()
        bforum = bz.read("forum.db")
        bz.close(); zin.close()
        check("backup contains db + configs", {"forum.db", "users.json", "admins.json", "oauth.json"}.issubset(set(bnames)), bnames)
        snapfile = os.path.join(td, "snap.db"); pathlib.Path(snapfile).write_bytes(bforum)
        import sqlite3
        sc = sqlite3.connect(snapfile)
        check("backup snapshot has intact rows", sc.execute("SELECT COUNT(*) FROM posts").fetchone()[0] >= 2 and sc.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        sc.close()

        # AST safety checker never executes code.
        good = export_data.ast_check("def add(a,b):\n    return a+b\n")
        bad = export_data.ast_check("import os\nos.system('touch pwn')\n")
        check("AST check safe code reports no issues", good["ok"] and good["safe"] and good["executed"] is False)
        check("AST check flags dangerous import/call", bad["ok"] and not bad["safe"])
        # SSRF validation in endpoint_add (before any network).
        ok_ep, bad_ep = web_feeds.endpoint_add("u_a", "http://127.0.0.1/hook")
        check("webhook add rejects loopback SSRF", not ok_ep and "私网" in str(bad_ep), bad_ep)
        # scheduler: persists enable/time/keep, executes once per local day, validates invalid values
        import time as _time
        bk = os.path.join(td, "sched-bk")
        cfg = backup_mod.set_schedule(True, "04:30", 3, bk)
        check("backup schedule persisted", cfg["enabled"] and cfg["time"] == "04:30" and cfg["keep"] == 3, cfg)
        bad_time = False
        try: backup_mod.set_schedule(True, "25:00", 3, bk)
        except ValueError: bad_time = True
        check("backup schedule rejects invalid time", bad_time)
        at = _time.mktime((2026, 1, 2, 4, 31, 0, 0, 0, -1))
        c0 = backup_mod.get_schedule(bk)
        created = backup_mod.scheduler_tick(at, bk)
        check("scheduler runs due daily backup", bool(created) and os.path.isfile(created), created)
        check("scheduler does not run twice same day", backup_mod.scheduler_tick(at + 600, bk) is None)
        c1 = backup_mod.get_schedule(bk)
        check("scheduler records last day and next run", c1["lastScheduledDay"] == "2026-01-02" and c1["nextBackupAt"] > 0, c1)
        # restore: backed up rows/users/admin JSON come back; safety snapshot preserves newer row.
        # use the already prepared temp DB & accounts paths; add a user and post then backup, mutate then restore.
        acct.DATA_ROOT = td
        with open(acct.USERS_FILE, "w", encoding="utf-8") as f: json.dump({"u_a": {"id": "u_a", "name": "t_a"}}, f)
        with open(acct.ADMINS_FILE, "w", encoding="utf-8") as f: json.dump({"names": ["t_a"]}, f)
        bk2 = os.path.join(td, "restore-bk")
        orig_backup_dir = os.environ.get("VLSH_BACKUP_DIR")
        os.environ["VLSH_BACKUP_DIR"] = bk2
        try:
            backup_mod.DEFAULT_BACKUP_DIR = bk2
            snap_path = backup_mod.create_backup(bk2, keep=10)
            post_before = db._connect().execute("SELECT COUNT(*) FROM posts").fetchone()[0]
            users_before = acct.load_users()
            # change data after backup
            db.insert_post(dict(p1, id="pt_post_snapshot", title="snap-only", createdAt=3000, updatedAt=3000, lastReplyAt=3000))
            with open(acct.USERS_FILE, "w", encoding="utf-8") as f: json.dump({"u_a": {"id": "u_a", "name": "t_new"}}, f)
            res = backup_mod.restore_backup(snap_path)
            restore_conn = db._connect()
            check("restore reverts DB to snapshot rows", restore_conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == post_before and res["posts"] == post_before, res)
            check("restore reverts account and admin config", acct.load_users() == users_before and acct.admins() == ["t_a"], (acct.load_users(), acct.admins()))
            safety = os.path.join(bk2, res["safetyBackup"])
            safety_rows = []
            if os.path.isfile(safety):
                import sqlite3 as _sq, tempfile as _tf
                with zipfile.ZipFile(safety) as sf:
                    fd2, sp = _tf.mkstemp(suffix=".db"); os.close(fd2)
                    try:
                        with open(sp, "wb") as of: of.write(sf.read("forum.db"))
                        cx = _sq.connect(sp); safety_rows = cx.execute("SELECT id FROM posts").fetchall(); cx.close()
                    finally:
                        for sx in (sp, sp + "-wal", sp + "-shm"):
                            try: os.remove(sx)
                            except OSError: pass
            check("restore creates safety backup", os.path.isfile(safety) and ("pt_post_snapshot",) in safety_rows, safety_rows)
            badzip = os.path.join(td, "bad.zip")
            with open(badzip, "wb") as f: f.write(b"not a backup")
            invalid = False
            try: backup_mod.restore_backup(badzip)
            except ValueError: invalid = True
            check("invalid backup rejected without restoring", invalid and db._connect().execute("SELECT COUNT(*) FROM posts").fetchone()[0] == post_before)
        finally:
            if orig_backup_dir is None: os.environ.pop("VLSH_BACKUP_DIR", None)
            else: os.environ["VLSH_BACKUP_DIR"] = orig_backup_dir
        # scheduler tick same day / start-stop daemon safe.
        backup_mod.stop_scheduler()
        backup_mod.set_schedule(False, "03:00", 14, bk)
        check("disabled scheduler does nothing", backup_mod.scheduler_tick(at + 86400, bk) is None)

        print("FAILED:", len(FAILS))
        return 1 if FAILS else 0
    finally:
        try:
            conn = db._connect()
            conn.close()
        except Exception:
            pass
        try:
            db._local.conn = None
        except Exception:
            pass
        (db.DATA_DIR, db.DB_FILE, db._initialized, acct.DATA_ROOT, acct.DATA_DIR,
         acct.USERS_FILE, acct.ADMINS_FILE, acct.KEY_FILE, backup_mod.DEFAULT_BACKUP_DIR) = old
        tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
