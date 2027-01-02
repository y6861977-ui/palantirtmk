"""Stand-in for the program. Switches in the settings folder:

broken-<version>    this version never becomes healthy
nolog-<version>     this version does not know the action log
newlog-<version>    this version writes the action log in a newer format
"""

import os
import secrets
import signal
import sqlite3
import sys
import time

from storage import ActionLog, NewActionLogEntry

CONFIG = os.environ.get("STANDIN_CONFIG", "/config")
MEDIA = os.environ.get("STANDIN_MEDIA", "/media/frigate")
VERSION = os.environ["STANDIN_VERSION"]


def switch(name):
    return os.path.exists(f"{CONFIG}/{name}-{VERSION}")


def start():
    db = sqlite3.connect(f"{CONFIG}/frigate.db")
    db.execute("pragma journal_mode=wal")
    db.execute("create table if not exists user (name text)")
    db.execute("create table if not exists opened (version text)")
    db.execute("create table if not exists recordings (path text)")
    if not db.execute("select count(*) from user").fetchone()[0]:
        db.execute("insert into user values ('admin')")
        print(f"[2026-01-01] frigate.app INFO : ***    Password: {secrets.token_hex(16)}   ***")
    db.execute("insert into opened values (?)", (VERSION,))
    db.commit()

    log = None
    if not switch("nolog"):
        path = f"{CONFIG}/action_log/action_log.db"
        log = ActionLog.open_or_unavailable(path)
        print(f"action log: {log.cause or 'open'}")
        write(log, f"start.{VERSION}")
        if switch("newlog"):
            sqlite3.connect(path).execute("pragma user_version=2")
    return db, log


def write(log, action):
    if log is not None and log.available:
        log.append(
            NewActionLogEntry(
                ts_ms=int(time.time() * 1000), actor_kind="system", via="system",
                action=action, phase="single", result="ok",
            )
        )


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    db, log = start()
    if not switch("broken"):
        open("/tmp/healthy", "w").close()

    os.makedirs(f"{MEDIA}/recordings", exist_ok=True)
    while True:
        name = f"recordings/{time.time()}.mp4"
        with open(f"{MEDIA}/{name}", "w") as file:
            file.write("video")
        db.execute("insert into recordings values (?)", (name,))
        db.commit()
        write(log, "tick")
        time.sleep(1)


if __name__ == "__main__":
    start() if sys.argv[1:] == ["once"] else main()
