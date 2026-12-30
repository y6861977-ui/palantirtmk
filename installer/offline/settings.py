"""Copy and check the settings folder; run by install.sh inside the image.

The server has no Python of its own that we could rely on, so install.sh feeds
this file to the Python of the system image. Only the standard library is used.

  snapshot FROM TO     copy a folder that is in use; prints the state
  check DIR            prints the state: DB=ok|none|damaged and
                       LOG=none|damaged|<last number>:<its hash>:<schema>
  knows DIR HEAD...    prints every HEAD (<number>:<hash>...) that is an entry of
                       the action log in DIR, that is: this log continues it
"""

import os
import shutil
import sqlite3
import sys

DATABASE = "frigate.db"
LOG = os.path.join("action_log", "action_log.db")
# 64 MB of random data that the program sets aside for a full disk and makes again
RESERVE = os.path.join("action_log", "reserve.bin")
SIDECARS = ("-wal", "-shm", "-journal")


def is_sqlite(path):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    with open(path, "rb") as file:
        return file.read(16) == b"SQLite format 3\0"


def connect(path):
    return sqlite3.connect("file:" + path.replace("?", "%3f") + "?mode=ro", uri=True, timeout=60)


def copy_owner(source, target):
    stat = os.lstat(source)
    os.chown(target, stat.st_uid, stat.st_gid, follow_symlinks=False)
    if not os.path.islink(target):
        os.chmod(target, stat.st_mode & 0o7777)


def copy_database(source, target):
    """The backup API gives one consistent moment while others go on writing."""
    old, new = connect(source), sqlite3.connect(target)
    try:
        # all pages in one step: with small steps every write from outside
        # starts the copy again
        old.backup(new)
    finally:
        new.close()
        old.close()


def copy_plain(source, target):
    try:
        shutil.copyfile(source, target, follow_symlinks=False)
        copy_owner(source, target)
    except FileNotFoundError:
        pass  # a temporary file that is gone again


def snapshot(source, target):
    for folder, folders, files in os.walk(source):
        there = os.path.join(target, os.path.relpath(folder, source))
        os.makedirs(there, exist_ok=True)
        copy_owner(folder, there)
        for name in [n for n in folders if os.path.islink(os.path.join(folder, n))]:
            copy_plain(os.path.join(folder, name), os.path.join(there, name))

        databases = {n for n in files if is_sqlite(os.path.join(folder, n))}
        done = set()
        for name in sorted(databases):
            path, copy = os.path.join(folder, name), os.path.join(there, name)
            try:
                copy_database(path, copy)
                copy_owner(path, copy)
                done.add(name)
            except sqlite3.DatabaseError as err:
                if os.path.relpath(path, source) == DATABASE:
                    raise
                # for example a damaged action log that the program has put
                # aside: keep it as it is, with its sidecar files
                print(f"copied as it is, {name}: {err}", file=sys.stderr)
                databases.discard(name)
                os.unlink(copy)
        for name in files:
            path = os.path.join(folder, name)
            base = next((name.removesuffix(s) for s in SIDECARS if name.endswith(s)), None)
            if name in done or base in done or os.path.relpath(path, source) == RESERVE:
                continue
            if os.path.islink(path) or os.path.isfile(path):
                copy_plain(path, os.path.join(there, name))


def state(folder):
    database, log = "none", "none"
    path = os.path.join(folder, DATABASE)
    if os.path.exists(path):
        try:
            conn = connect(path)
            good = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            conn.close()
        except sqlite3.Error:
            good = False
        database = "ok" if good else "damaged"

    path = os.path.join(folder, LOG)
    if os.path.exists(path):
        try:
            conn = connect(path)
            good = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            last = conn.execute(
                "SELECT seq, hash FROM action_log ORDER BY seq DESC LIMIT 1"
            ).fetchone() or (0, "-")
            schema = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.close()
            log = f"{last[0]}:{last[1]}:{schema}" if good else "damaged"
        except sqlite3.Error:
            log = "damaged"
    print(f"DB={database}\nLOG={log}")
    return database != "damaged"


def knows(folder, heads):
    path = os.path.join(folder, LOG)
    if not os.path.exists(path):
        return
    conn = connect(path)
    for head in heads:
        number, digest = head.split(":")[:2]
        if number == "0" or conn.execute(
            "SELECT 1 FROM action_log WHERE seq=? AND hash=?", (int(number), digest)
        ).fetchone():
            print(head)
    conn.close()


os.umask(0o077)
command, args = sys.argv[1], sys.argv[2:]
if command == "snapshot":
    snapshot(*args)
    sys.exit(0 if state(args[1]) else 1)
elif command == "check":
    sys.exit(0 if state(args[0]) else 1)
elif command == "knows":
    knows(args[0], args[1:])
else:
    sys.exit(f"unknown command {command}")
