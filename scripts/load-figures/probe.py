"""Measures from inside the containers. Started by load_figures.py.

collect  processor time and memory by process, and the program's own numbers
seed     an hour of archive made of recordings that exist already
report   gaps, size of the recordings and the database
live     time until a live picture arrives, for one to three viewers
walls    three viewers who watch all cameras for a minute
archive  time until an hour of archive starts to play
"""

import asyncio
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from datetime import UTC, datetime

DATABASE = "/config/frigate.db"
RECORDINGS = "/media/frigate/recordings"
HERTZ = os.sysconf("SC_CLK_TCK")
# what Chrome offers the program, see web/src/components/player/MsePlayer.tsx
CODECS = "avc1.640029,avc1.64002A,avc1.640033,hvc1.1.6.L153.B0,mp4a.40.2,opus"


def read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def process_group(command: str) -> str:
    """A name for the table, without the camera."""
    name = command.split(" ")[0].rsplit("/", 1)[-1]

    if name == "ffmpeg":
        if "/tmp/cache" in command:
            return "ffmpeg: запись"
        return "ffmpeg: малый поток" if "rawvideo" in command else "ffmpeg: прочее"
    if command.startswith("frigate."):
        return command.split(":")[0].split(" ")[0]
    if command.startswith("python3 -u -m frigate"):
        return "frigate (главный)"
    if "nginx" in command:
        return "nginx"
    return "go2rtc" if name == "go2rtc" else "прочее"


def processes() -> dict[int, tuple[str, float, float]]:
    """Group, start time and processor seconds of each process but this one."""
    found = {}

    for pid in filter(str.isdigit, os.listdir("/proc")):
        command = read(f"/proc/{pid}/cmdline").replace("\0", " ").strip()
        stat = read(f"/proc/{pid}/stat")

        if not command or not stat or "probe.py" in command:
            continue

        fields = stat.rsplit(")", 1)[1].split()
        found[int(pid)] = (
            process_group(command),
            int(fields[19]) / HERTZ,
            (int(fields[11]) + int(fields[12])) / HERTZ,
        )

    return found


def collect() -> None:
    """Print one line of JSON every ten seconds until the container ends."""
    used: dict[str, float] = {}
    last: dict[int, tuple[float, float]] = {}
    turn = 0

    while True:
        for pid, (group, started, seconds) in processes().items():
            before = last.get(pid)
            # a process that is new, or a new one with an old number
            known = before[1] if before and before[0] == started else 0.0
            used[group] = used.get(group, 0.0) + seconds - known
            last[pid] = (started, seconds)

        cpu = [int(v) for v in read("/proc/stat").split("\n", 1)[0].split()[1:9]]
        line = {
            "time": time.time(),
            "cpu": {k: round(v, 2) for k, v in used.items()},
            "vm_busy": (sum(cpu) - cpu[3] - cpu[4]) / HERTZ,
            "memory": {
                k: int(v) >> 20
                for k, v in re.findall(
                    r"^(anon|file|shmem|kernel) (\d+)$",
                    read("/sys/fs/cgroup/memory.stat"),
                    re.M,
                )
            },
            "database": [
                os.path.getsize(DATABASE + end) if os.path.exists(DATABASE + end) else 0
                for end in ("", "-wal")
            ],
        }

        try:
            with urllib.request.urlopen("http://127.0.0.1:5000/api/stats") as answer:
                stats = json.load(answer)
            line["cameras"] = {
                name: {
                    key: camera.get(key)
                    for key in (
                        "camera_fps",
                        "process_fps",
                        "skipped_fps",
                        "detection_fps",
                    )
                }
                for name, camera in stats["cameras"].items()
            }
            line["detectors"] = {
                name: detector.get("inference_speed")
                for name, detector in stats["detectors"].items()
            }
        except (OSError, ValueError, KeyError) as e:
            line["error"] = repr(e)

        if turn % 6 == 0:
            share: dict[str, float] = {}

            for pid, (group, _, _) in processes().items():
                pss = re.search(
                    r"^Pss:\s+(\d+)", read(f"/proc/{pid}/smaps_rollup"), re.M
                )
                if pss:
                    share[group] = share.get(group, 0) + int(pss[1]) / 1024

            line["memory_by_process"] = {k: round(v) for k, v in share.items()}

        print(json.dumps(line, ensure_ascii=False), flush=True)
        turn += 1
        time.sleep(max(0.0, 10 - time.time() % 10))


def seed(camera: str) -> None:
    """Fill an hour that lies four hours back with links to real recordings."""
    database = sqlite3.connect(DATABASE, timeout=60)
    database.row_factory = sqlite3.Row
    rows = [
        dict(row)
        for row in database.execute(
            "select * from recordings where camera=? and stream_type='main'"
            " order by start_time",
            (camera,),
        )
    ]
    begin = (int(time.time()) // 3600 - 4) * 3600
    moment = float(begin)
    count = 0

    while moment < begin + 3600:
        row = rows[count % len(rows)]
        source = row["path"]
        name = datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%d/%H/{}/%M.%S.mp4")
        row = {
            **row,
            "id": f"{moment}-seed{count:03}",
            "path": f"{RECORDINGS}/{name.format(camera)}",
            "start_time": moment,
            "end_time": moment + row["duration"],
        }
        os.makedirs(os.path.dirname(row["path"]), exist_ok=True)
        os.link(source, row["path"])
        database.execute(
            f"insert into recordings ({','.join(row)})"
            f" values ({','.join('?' * len(row))})",
            list(row.values()),
        )
        moment = row["end_time"]
        count += 1

    database.commit()
    print(json.dumps({"begin": begin, "segments": count}))


def forget_files(camera: str) -> None:
    """Drop this camera's files from the memory of the system."""
    for folder, _, files in os.walk(RECORDINGS):
        if folder.endswith(f"/{camera}"):
            for name in files:
                fd = os.open(os.path.join(folder, name), os.O_RDONLY)
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                os.close(fd)


def report(begin: float, end: float) -> None:
    database = sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True, timeout=60)
    cameras = {}

    for (camera,) in database.execute("select distinct camera from recordings"):
        rows = database.execute(
            "select start_time, end_time, segment_size, path from recordings"
            " where camera=? and end_time>? and start_time<? order by start_time",
            (camera, begin, end),
        ).fetchall()
        gaps = [
            round(after[0] - before[1], 1)
            for before, after in zip(rows, rows[1:])
            if after[0] - before[1] > 0.5
        ]
        recorded = sum(row[1] - row[0] for row in rows)
        cameras[camera] = {
            "segments": len(rows),
            "recorded": round(recorded, 1),
            "span": round(rows[-1][1] - rows[0][0], 1) if rows else 0,
            "starts_late": round(rows[0][0] - begin, 1) if rows else None,
            "ends_early": round(end - rows[-1][1], 1) if rows else None,
            "gaps": gaps,
            "mb": round(sum(row[2] for row in rows), 1),
            "missing_files": sum(not os.path.exists(row[3]) for row in rows),
        }

    sizes = {}
    for name in os.listdir("/media/frigate"):
        total = 0
        for folder, _, files in os.walk(os.path.join("/media/frigate", name)):
            for file in files:
                try:
                    total += os.path.getsize(os.path.join(folder, file))
                except FileNotFoundError:
                    pass
        sizes[name] = total

    counts = {
        table: database.execute(f"select count(*) from {table}").fetchone()[0]
        for table in ("recordings", "event", "reviewsegment", "timeline")
    }
    print(json.dumps({"cameras": cameras, "folders": sizes, "rows": counts}))


async def picture(host: str, stream: str, hold: asyncio.Event) -> asyncio.Future:
    """Open a live stream like the page does. The result is the waiting time."""
    from websockets.asyncio.client import connect

    result: asyncio.Future = asyncio.get_running_loop().create_future()

    async def watch() -> None:
        begin = time.monotonic()
        try:
            async with connect(
                f"ws://{host}:5000/live/mse/api/ws?src={stream}", max_size=None
            ) as socket:
                await socket.send(json.dumps({"type": "mse", "value": CODECS}))
                closed = asyncio.ensure_future(hold.wait())
                while not closed.done():
                    message = asyncio.ensure_future(socket.recv())
                    await asyncio.wait(
                        {message, closed}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if not message.done():
                        message.cancel()
                        break
                    data = message.result()
                    if isinstance(data, str):
                        if json.loads(data).get("type") == "error":
                            raise RuntimeError(data)
                    # the first part with pictures always begins with a whole one
                    elif not result.done() and b"moof" in data[:4096]:
                        result.set_result(time.monotonic() - begin)
        except Exception as e:
            if not result.done():
                result.set_exception(e)

    result.watcher = asyncio.ensure_future(watch())  # type: ignore[attr-defined]
    return result


async def live(host: str, cameras: list[str], repeats: int) -> None:
    waits: dict[str, list[float]] = {"1": [], "2": [], "3": [], "wall": []}

    for turn in range(repeats):
        hold = asyncio.Event()
        stream = f"{cameras[turn % len(cameras)]}_main"

        for viewer in ("1", "2", "3"):
            waits[viewer].append(
                await asyncio.wait_for(await picture(host, stream, hold), 60)
            )
            # viewers do not come at the same moment between two whole pictures
            await asyncio.sleep(1 + turn * 0.37 % 2)

        hold.set()
        await asyncio.sleep(2)

        # the start page shows the small streams of all cameras
        hold = asyncio.Event()
        waiting = [await picture(host, f"{name}_sub", hold) for name in cameras]
        waits["wall"].append(max(await asyncio.wait_for(asyncio.gather(*waiting), 60)))
        hold.set()
        await asyncio.sleep(1)

    print(json.dumps({key: [round(v, 2) for v in vs] for key, vs in waits.items()}))


async def walls(host: str, cameras: list[str], seconds: float) -> None:
    hold = asyncio.Event()
    waiting = [
        await picture(host, f"{name}_sub", hold) for _ in range(3) for name in cameras
    ]
    await asyncio.wait_for(asyncio.gather(*waiting), 60)
    begin = time.time()
    await asyncio.sleep(seconds)
    broken = sum(future.watcher.done() for future in waiting)  # type: ignore[attr-defined]
    print(json.dumps({"begin": begin, "end": time.time(), "broken": broken}))
    hold.set()
    await asyncio.sleep(1)


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as answer:
        return answer.read()


def archive(host: str, camera: str, begin: int, turn: int) -> None:
    """Load what the player needs before the first picture, and a jump."""
    # another second each time, so nothing prepared before can be used
    base = f"http://{host}:5000/vod/{camera}/start/{begin + turn}/end/{begin + 3600}/"
    started = time.monotonic()
    master = fetch(base + "master.m3u8").decode()
    listed = [line for line in master.splitlines() if line and line[0] != "#"][0]
    index_url = urllib.parse.urljoin(base, listed)
    index = fetch(index_url).decode()
    playlist = time.monotonic() - started
    parts = [line for line in index.splitlines() if line and line[0] != "#"]
    start = re.search(r'#EXT-X-MAP:URI="([^"]+)"', index)
    if start:
        fetch(urllib.parse.urljoin(index_url, start[1]))
    fetch(urllib.parse.urljoin(index_url, parts[0]))
    first = time.monotonic() - started
    started = time.monotonic()
    fetch(urllib.parse.urljoin(index_url, parts[len(parts) // 2]))
    print(
        json.dumps(
            {
                "playlist": round(playlist, 3),
                "first": round(first, 3),
                "jump": round(time.monotonic() - started, 3),
                "parts": len(parts),
            }
        )
    )


if __name__ == "__main__":
    command, *rest = sys.argv[1:]

    if command == "collect":
        collect()
    elif command == "seed":
        seed(rest[0])
    elif command == "forget":
        forget_files(rest[0])
    elif command == "report":
        report(float(rest[0]), float(rest[1]))
    elif command == "live":
        asyncio.run(live(rest[0], rest[1].split(","), int(rest[2])))
    elif command == "walls":
        asyncio.run(walls(rest[0], rest[1].split(","), float(rest[2])))
    elif command == "archive":
        archive(rest[0], rest[1], int(rest[2]), int(rest[3]))
    else:
        sys.exit(f"unknown command {command}")
