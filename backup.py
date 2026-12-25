# -*- coding: utf-8 -*-
"""VLSH 在线一致性备份：SQLite backup API + 配置快照 + 滚动保留。"""
import datetime as _dt
import glob
import json
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile

import db
import accounts as acct


DEFAULT_BACKUP_DIR = os.path.join(os.path.dirname(db.HERE), "backup")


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
