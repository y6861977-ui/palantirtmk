import os
import secrets
import signal
import sqlite3
import sys
import time

version = os.environ["STANDIN_VERSION"]
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

db = sqlite3.connect("/config/frigate.db")
db.execute("pragma journal_mode=wal")
db.execute("create table if not exists user (name text)")
db.execute("create table if not exists opened (version text)")
if not db.execute("select count(*) from user").fetchone()[0]:
    db.execute("insert into user values ('admin')")
    print(f"[2026-01-01] frigate.app INFO : ***    Password: {secrets.token_hex(16)}   ***")
db.execute("insert into opened values (?)", (version,))
db.commit()

# "broken-<version>" in the settings makes this version never healthy
if not os.path.exists(f"/config/broken-{version}"):
    open("/tmp/healthy", "w").close()

os.makedirs("/media/frigate/recordings", exist_ok=True)
while True:
    with open("/media/frigate/recordings/segments.log", "a") as f:
        f.write(f"{time.time()}\n")
    time.sleep(1)
