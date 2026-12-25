# -*- coding: utf-8 -*-
"""VLSH 在线一致性备份：SQLite backup API + 配置快照 + 滚动保留。"""
import datetime as _dt
import glob
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile

import db
import accounts as acct


DEFAULT_BACKUP_DIR = os.path.join(os.path.dirname(db.HERE), "backup")
_state_lock = threading.RLock()
_schedule_write_lock = threading.RLock()
_schedule_thread = None
_stop_event = threading.Event()
_next_backup_at = 0.0
_last_backup = None
_last_run = None


def backup_dir():
    return os.environ.get("VLSH_BACKUP_DIR", DEFAULT_BACKUP_DIR)


def _copy_json(path, out_zip, name):
    if os.path.isfile(path):
        try:
            with open(path, "rb") as f: raw = f.read()
            out_zip.writestr(name, raw)
        except OSError:
            pass


def create_backup(dest_dir=None, keep=14):
    """返回备份 zip 路径；forum.db 采用 SQLite Connection.backup() 生成一致性快照。"""
    dest = os.path.abspath(dest_dir or backup_dir())
    os.makedirs(dest, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d-%H%M%S")
    out = os.path.join(dest, "VLSH-%s.zip" % stamp)
    # 避免同一秒重复覆盖
    i = 1
    while os.path.exists(out):
        out = os.path.join(dest, "VLSH-%s-%d.zip" % (stamp, i)); i += 1
    tmpdir = tempfile.mkdtemp(prefix="vls-backup-")
    try:
        snap = os.path.join(tmpdir, "forum.db")
        db.init()
        with db._write_lock:
            src = db._connect()
            dst = sqlite3.connect(snap)
            try: src.backup(dst)
            finally: dst.close()
        # SQLite 备份已含 WAL 已提交事务，写进 zip 的只是主库快照，不拷 -wal/-shm。
        fd, tmpzip = tempfile.mkstemp(prefix=".vls-backup-", suffix=".zip", dir=dest); os.close(fd)
        try:
            with zipfile.ZipFile(tmpzip, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(snap, "forum.db")
                # accounts.json 等 JSON 文件可能正在写：读一个稳定字节流即可，写采用临时文件+replace
                _copy_json(acct.USERS_FILE, z, "users.json")
                _copy_json(acct.ADMINS_FILE, z, "admins.json")
                oauth = os.path.join(acct.DATA_ROOT, "oauth.json")
                _copy_json(oauth, z, "oauth.json")
                z.writestr("manifest.json", json.dumps({"createdAt": int(time.time() * 1000),
                           "files": ["forum.db", "users.json", "admins.json", "oauth.json"]}, ensure_ascii=False))
            os.replace(tmpzip, out)
        finally:
            if os.path.exists(tmpzip): os.remove(tmpzip)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    # 保留最近 keep 份；不删除其他文件名，也不动真实数据库
    try:
        keep = max(1, int(keep))
        files = sorted(glob.glob(os.path.join(dest, "VLSH-*.zip")), key=os.path.getmtime, reverse=True)
        for old in files[keep:]:
            os.remove(old)
    except Exception:
        pass
    return out


def _settings_path(dest_dir=None):
    return os.path.join(os.path.abspath(dest_dir or backup_dir()), "schedule.json")


def get_schedule(dest_dir=None):
    """返回自动备份配置；默认开启每天 03:00（本地时间）并保留 14 份。"""
    with _state_lock:
        path = _settings_path(dest_dir)
        data = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            pass
    enabled = data.get("enabled", True) is not False
    hhmm = data.get("time") if isinstance(data.get("time"), str) else "03:00"
    try:
        hh, mm = [int(x) for x in hhmm.split(":")]
    except Exception:
        hh, mm = 3, 0
    hh = max(0, min(23, hh)); mm = max(0, min(59, mm))
    try:
        keep = max(1, min(60, int(data.get("keep", 14))))
    except Exception:
        keep = 14
    last_day = data.get("lastScheduledDay") if isinstance(data.get("lastScheduledDay"), str) else ""
    return {"enabled": enabled, "time": "%02d:%02d" % (hh, mm), "keep": keep,
            "lastScheduledDay": last_day, "lastBackup": _last_backup,
            "lastRun": _last_run, "nextBackupAt": int(_next_backup_at * 1000),
            "destination": os.path.abspath(dest_dir or backup_dir())}


def set_schedule(enabled, time_str="03:00", keep=14, dest_dir=None):
    if time_str is None:
        time_str = "03:00"
    if not isinstance(time_str, str) or not _dt.datetime.strptime(time_str.strip(), "%H:%M"):
        raise ValueError("时间格式必须为 HH:MM")
    hh, mm = [int(x) for x in time_str.strip().split(":")]
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("时间超出范围")
    try:
        keep = int(keep)
    except (TypeError, ValueError):
        raise ValueError("保留份数必须是整数")
    if not 1 <= keep <= 60:
        raise ValueError("保留份数范围 1-60")
    dest = os.path.abspath(dest_dir or backup_dir())
    with _schedule_write_lock:
        os.makedirs(dest, exist_ok=True)
        path = _settings_path(dest)
        try:
            with open(path, "r", encoding="utf-8") as f:
                old = json.load(f)
        except Exception:
            old = {}
        data = {"enabled": bool(enabled), "time": "%02d:%02d" % (hh, mm), "keep": keep,
                "lastScheduledDay": old.get("lastScheduledDay", "") if isinstance(old, dict) else ""}
        fd, tmp = tempfile.mkstemp(prefix=".schedule-", suffix=".json", dir=dest); os.close(fd)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp): os.remove(tmp)
    return get_schedule(dest)


def _mark_scheduled_day(day, dest_dir=None):
    with _schedule_write_lock:
        dest = os.path.abspath(dest_dir or backup_dir())
        path = _settings_path(dest)
        data = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = get_schedule(dest_dir)
        data["lastScheduledDay"] = day
        fd, tmp = tempfile.mkstemp(prefix=".schedule-", suffix=".json", dir=dest); os.close(fd)
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp): os.remove(tmp)


def run_scheduled_once(settings=None, now=None, dest_dir=None):
    """测试/worker 共用：一天最多一次，失败不标记当天已做，下次 tick 会重试。"""
    global _last_backup, _last_run
    cfg = settings or get_schedule(dest_dir)
    now = time.time() if now is None else float(now)
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if not cfg.get("enabled") or cfg.get("lastScheduledDay") == day:
        return None
    if dest_dir is None and os.path.abspath(backup_dir()) != cfg.get("destination"):
        return None
    try:
        out = create_backup(dest_dir, keep=cfg.get("keep", 14))
        _mark_scheduled_day(day, dest_dir)
        _last_backup = {"name": os.path.basename(out), "at": int(time.time() * 1000), "ok": True}
        _last_run = {"day": day, "ok": True, "name": os.path.basename(out), "at": int(time.time() * 1000)}
        return out
    except Exception as e:
        _last_run = {"day": day, "ok": False, "error": str(e)[:200], "at": int(time.time() * 1000)}
        raise


def next_due(cfg, now=None):
    now = time.time() if now is None else float(now)
    if not cfg.get("enabled"):
        return 0.0
    today = time.localtime(now)
    hh, mm = [int(x) for x in (cfg.get("time") or "03:00").split(":")]
    target = time.mktime((today.tm_year, today.tm_mon, today.tm_mday, hh, mm, 0, today.tm_wday, today.tm_yday, -1))
    if time.strftime("%Y-%m-%d", today) == cfg.get("lastScheduledDay"):
        target += 86400
    elif target < now:
        target += 86400
    return target


def scheduler_tick(now=None, dest_dir=None, sleep=30):
    global _next_backup_at
    cfg = get_schedule(dest_dir)
    now_val = time.time() if now is None else float(now)
    today = time.strftime("%Y-%m-%d", time.localtime(now_val))
    _next_backup_at = next_due(cfg, now_val)
    if not cfg.get("enabled"):
        return None
    hh, mm = [int(x) for x in cfg["time"].split(":")]
    local = time.localtime(now_val)
    if cfg.get("lastScheduledDay") != today and (local.tm_hour, local.tm_min) >= (hh, mm):
        out = run_scheduled_once(cfg, now_val, dest_dir)
        if out:
            cfg = get_schedule(dest_dir)
            _next_backup_at = next_due(cfg, now_val)
        return out
    return None


def start_scheduler(dest_dir=None, poll=30):
    """后台守护线程：在 VLSH 主进程存活时每分钟检查一次；随进程退出。"""
    global _schedule_thread, _stop_event, _next_backup_at
    if _schedule_thread is not None and _schedule_thread.is_alive():
        return _schedule_thread
    _stop_event = threading.Event()
    def _worker():
        global _next_backup_at
        while not _stop_event.is_set():
            try:
                scheduler_tick()
            except Exception as exc:
                print("   [backup] 定时备份失败：%s" % str(exc)[:160], flush=True)
                try:
                    cfg = get_schedule(dest_dir)
                    _next_backup_at = next_due(cfg, time.time())
                except Exception:
                    _next_backup_at = 0.0
            _stop_event.wait(max(1.0, float(poll)))
    _schedule_thread = threading.Thread(target=_worker, daemon=True, name="vls-backup-schedule")
    _schedule_thread.start()
    return _schedule_thread


def stop_scheduler():
    global _schedule_thread
    _stop_event.set()
    t = _schedule_thread
    if t is not None and t is not threading.current_thread():
        t.join(timeout=2)
    _schedule_thread = None


def list_backups(dest_dir=None):
    dest = os.path.abspath(dest_dir or backup_dir())
    if not os.path.isdir(dest): return []
    out = []
    for f in glob.glob(os.path.join(dest, "VLSH-*.zip")):
        try:
            s = os.stat(f)
            out.append({"name": os.path.basename(f), "size": s.st_size, "mtime": int(s.st_mtime * 1000)})
        except OSError: pass
    return sorted(out, key=lambda x: x["mtime"], reverse=True)[:30]


def validate_backup(zip_path):
    """验证备份 zip 的 manifest、数据库完整性与配置 JSON，返回解压数据。"""
    try:
        with zipfile.ZipFile(zip_path, "r") as z:
            names = set(z.namelist())
            if "manifest.json" not in names or "forum.db" not in names:
                raise ValueError("备份文件缺少 manifest.json 或 forum.db")
            manifest = json.loads(z.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
                raise ValueError("备份清单无效")
            data = {}
            for required in ("forum.db", "users.json", "admins.json"):
                if required not in names:
                    raise ValueError("备份缺少 %s" % required)
                data[required] = z.read(required)
            for opt in ("oauth.json",):
                if opt in names:
                    data[opt] = z.read(opt)
            for name in ("users.json", "admins.json", "oauth.json"):
                if name in data:
                    parsed = json.loads(data[name].decode("utf-8"))
                    if not isinstance(parsed, dict):
                        raise ValueError("%s 不是 JSON 对象" % name)
            tmpdir = tempfile.mkdtemp(prefix="vls-restore-check-")
            try:
                dbpath = os.path.join(tmpdir, "forum.db")
                with open(dbpath, "wb") as fh:
                    fh.write(data["forum.db"])
                c = sqlite3.connect(dbpath)
                try:
                    if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("SQLite 完整性检查失败")
                    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='posts'").fetchone():
                        raise ValueError("备份数据库缺少 posts 表")
                finally:
                    c.close()
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
            return data
    except zipfile.BadZipFile:
        raise ValueError("不是有效的 ZIP 备份文件")


def _atomic_write(path, data):
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".restore-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def restore_backup(zip_path):
    """站长确认后从备份恢复 forum.db 和 JSON 配置；恢复前自动生成当前快照。"""
    data = validate_backup(zip_path)
    # 恢复前先做当前快照，失败不往下执行。
    safety = create_backup(backup_dir(), keep=60)
    db.init()
    tmpdir = tempfile.mkdtemp(prefix="vls-restore-")
    try:
        incoming = os.path.join(tmpdir, "incoming.db")
        with open(incoming, "wb") as f:
            f.write(data["forum.db"])
        # 替换 SQLite 文件前，关掉本线程旧连接并让进程重新打开；其他请求在写锁内串行。
        with db._write_lock:
            old = getattr(db._local, "conn", None)
            if old is not None:
                try: old.close()
                except Exception: pass
                db._local.conn = None
            old_db = db.DB_FILE
            try:
                src = sqlite3.connect(incoming)
                dst = sqlite3.connect(old_db, timeout=15)
                try:
                    dst.execute("PRAGMA busy_timeout=15000")
                    src.backup(dst)
                    dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError("恢复后数据库完整性检查失败")
                finally:
                    src.close(); dst.close()
            finally:
                db._initialized = False
                db._local.conn = None
        # 配置恢复按账号系统和本地数据目录。
        with getattr(acct, "_lock", threading.RLock()):
            _atomic_write(acct.USERS_FILE, data["users.json"])
            _atomic_write(acct.ADMINS_FILE, data["admins.json"])
            oauth_path = os.path.join(acct.DATA_ROOT, "oauth.json")
            if "oauth.json" in data:
                _atomic_write(oauth_path, data["oauth.json"])
            _tokens = getattr(acct, "_tokens", None)
            if isinstance(_tokens, dict):
                _tokens.clear()
        db.init()
        conn = db._connect()
        stats = {"posts": conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0],
                 "users": len(acct.load_users()), "safetyBackup": os.path.basename(safety)}
        print("   [backup] 已从 %s 恢复：帖子 %d、用户 %d；恢复前快照 %s" %
              (os.path.basename(zip_path), stats["posts"], stats["users"], stats["safetyBackup"]), flush=True)
        return stats
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
