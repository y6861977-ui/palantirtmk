"""Load of the program with a number of invented cameras.

    python scripts/load-figures/load_figures.py --work D:/ptmk-load \
        --clips D:/clips --cameras 1 2 4 8 --minutes 30
    python scripts/load-figures/load_figures.py --work D:/ptmk-load --table

Runs on Windows with Docker Desktop. Needs only Python and Docker. It builds no
image: the sources of --ref are mounted into an image that exists. The page
itself stays the one of the image.

--clips is a folder with four videos of https://github.com/intel-iot-devkit/
sample-videos (CC BY 4.0): people-detection.mp4, car-detection.mp4,
person-bicycle-car-detection.mp4 and store-aisle-detection.mp4.

The archive and the database lie on ext4 in files of a fixed size in --work.
They are deleted after each run, only the figures stay in --work/results.
The computer may be used by others: a run waits until there is room, and stops
at once when memory or drive C gets short.
"""

import argparse
import contextlib
import ctypes
import json
import os
import re
import shutil
import statistics
import subprocess as sp
import sys
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parent.parent
CAMERA_IMAGE = "bluenviron/mediamtx:latest-ffmpeg"
SYSTEM, CAMERAS, VIEWER, NETWORK = (
    "ptmk-load-system",
    "ptmk-load-cameras",
    "ptmk-load-viewer",
    "ptmk-load",
)
CLIPS = ("people", "car", "person-bicycle-car", "store-aisle")
WARM_UP = 180  # seconds that do not count
FPS, GROUP_SECONDS = 20, 2
MEMORY = {SYSTEM: 4700, CAMERAS: 700, VIEWER: 600}  # MB, 6 GB together

LEAST_DOCKER_START, LEAST_DOCKER_RUN = 9000, 3000  # MB available
LEAST_WINDOWS = 1000  # MB
LEAST_SYSTEM_DRIVE = 5000  # MB
FULL_RUN = re.compile(r"unittest discover|unittest\s*$|pytest(?!.*test_)")


class StopRunError(Exception):
    """The computer is needed by others, or something broke."""


def run(*command: str, check: bool = True, **options: Any) -> str:
    # programs of Windows answer in the code page of its language
    result = sp.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **options,
    )

    if check and result.returncode:
        raise StopRunError(f"{' '.join(command)[:300]}: {result.stderr.strip()[-600:]}")

    return result.stdout.strip()


def docker(*arguments: str, **options: Any) -> str:
    return run("docker", *arguments, **options)


def say(text: str) -> None:
    print(time.strftime("%d.%m. %H:%M:%S"), text, flush=True)


# The state of the computer


def free_memory() -> int:
    """Free memory of Windows in MB."""

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong) for name in "abcdefg"
        ]

    status = Status(ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return int(status.b) >> 20


def processor_times() -> tuple[int, int]:
    """Idle and total time of all processors of Windows."""
    idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
    ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    )
    return idle.value, kernel.value + user.value


def docker_memory() -> int:
    """Memory in MB that containers can still get."""
    text = sp.run(
        ["wsl", "-d", "docker-desktop", "free", "-m"], capture_output=True
    ).stdout
    numbers = text.replace(b"\0", b"").decode(errors="replace").partition("Mem:")[2]

    if not numbers:
        raise StopRunError("Docker is not running")

    return int(numbers.split()[5])


def system_drive() -> int:
    return shutil.disk_usage("C:/").free >> 20


def containers() -> dict[str, tuple[float, float]]:
    """Processor in percent of one thread and memory in MB of each container."""
    units = {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "B": 0}
    found = {}

    for line in docker(
        "stats", "--no-stream", "--format", "{{.Name}};{{.CPUPerc}};{{.MemUsage}}"
    ).splitlines():
        name, cpu, memory = line.split(";")
        match = re.match(r"([\d.]+)(\w+)", memory)

        if match and cpu.endswith("%") and cpu != "--%":
            found[name] = (float(cpu[:-1]), float(match[1]) * units.get(match[2], 0))

    return found


def ours(name: str) -> bool:
    return name in MEMORY


def full_test_runs() -> list[str]:
    """Containers of others in which a whole test suite runs."""
    busy = []

    for name in docker("ps", "--format", "{{.Names}}").splitlines():
        if ours(name):
            continue
        commands = docker("top", name, "-eo", "pid,args", check=False).splitlines()
        if any(FULL_RUN.search(command) for command in commands):
            busy.append(name)

    return busy


def obstacle(starting: bool) -> str | None:
    """Why no container may run now."""
    if system_drive() < LEAST_SYSTEM_DRIVE:
        return f"only {system_drive()} MB free on drive C"
    if free_memory() < LEAST_WINDOWS:
        return f"only {free_memory()} MB free in Windows"
    available = docker_memory()
    if available < (LEAST_DOCKER_START if starting else LEAST_DOCKER_RUN):
        return f"only {available} MB available in Docker"
    if starting and (names := full_test_runs()):
        return f"full test run in {', '.join(names)}"
    return None


def asked_to_stop(work: Path) -> bool:
    """Anybody can end the series by putting a file named stop there."""
    return (work / "stop").exists()


def only_one(work: Path) -> Any:
    """Keep a second copy from removing the containers of the first one.

    Windows drops the lock with the process, so a killed series leaves nothing.
    """
    import msvcrt

    lock = (work / "running").open("w")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit("a measurement is running already")
    return lock


def wait_for_room(limit: float, work: Path) -> None:
    end = time.time() + limit * 60
    told = None

    while True:
        if asked_to_stop(work):
            raise StopRunError("asked to stop")
        try:
            # asks Docker itself too, its system can run while it does not
            docker("version")
            reason = obstacle(starting=True)
        except StopRunError as e:
            reason = str(e)
        if not reason:
            return
        if time.time() > end:
            raise StopRunError(f"no room: {reason}")
        if reason.split(" MB")[0][:9] != told:
            say(f"waiting, {reason}")
            told = reason.split(" MB")[0][:9]
        time.sleep(20)


class Watch(threading.Thread):
    """Writes down how busy the computer is, and tells when to stop."""

    def __init__(self, file: Path, work: Path) -> None:
        super().__init__(daemon=True)
        self.work = work
        self.file = file
        self.reason: str | None = None
        self.ended = threading.Event()

    def run(self) -> None:
        before = processor_times()
        short = failed = 0

        with self.file.open("w", encoding="utf-8") as out:
            while not self.ended.wait(20):
                if asked_to_stop(self.work):
                    self.reason = "asked to stop"
                    return
                try:
                    now = processor_times()
                    idle, total = now[0] - before[0], now[1] - before[1]
                    before = now
                    used = containers()
                    line = {
                        "time": time.time(),
                        "windows_busy": round(1 - idle / total, 3) if total else None,
                        "windows_free": free_memory(),
                        "docker_available": docker_memory(),
                        "drive_c": system_drive(),
                        "ours": {k: v for k, v in used.items() if ours(k)},
                        "others": {k: v for k, v in used.items() if not ours(k)},
                    }
                    out.write(json.dumps(line) + "\n")
                    out.flush()
                    reason = obstacle(starting=False)
                    # memory of Windows can be short for a moment
                    short = short + 1 if reason else 0
                    if reason and (short > 1 or "drive C" in reason):
                        self.reason = reason
                        return
                    failed = 0
                except (StopRunError, OSError, ValueError) as e:
                    say(f"watch: {e}")
                    failed += 1
                    if failed == 3:
                        self.reason = f"the computer cannot be watched: {e}"
                        return

    def sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            if self.reason:
                raise StopRunError(self.reason)
            time.sleep(min(2, max(0.0, end - time.time())))


# Preparation


def export_sources(work: Path, ref: str) -> str:
    """Put the sources of ref into the work folder. Returns the commit."""
    commit = run("git", "-C", str(REPOSITORY), "rev-parse", ref)
    target = work / "sources"
    stamp = target / "commit"

    if stamp.exists() and stamp.read_text() == commit:
        return commit

    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    archive = work / "sources.tar"
    # line ends must stay those of Linux
    run(
        *("git", "-C", str(REPOSITORY), "-c", "core.autocrlf=false", "archive"),
        *("-o", str(archive), commit, "frigate", "migrations", "docker/main/rootfs"),
    )
    shutil.unpack_archive(archive, target, filter="data")
    archive.unlink()
    (target / "frigate" / "version.py").write_text(f'VERSION = "0.19.0-{commit[:7]}"\n')
    stamp.write_text(commit)
    return commit


def source_mounts(work: Path, image: str, commit: str) -> list[str]:
    """Mounts for the program, and for files of the image that changed since."""
    version = docker(
        *("run", "--rm", "--network", "none", "--entrypoint", "cat", image),
        "/opt/frigate/frigate/version.py",
    )
    built = re.search(r"-([0-9a-f]{7,})", version)

    if not built:
        raise StopRunError(f"the image does not name its commit: {version}")

    changed = run(
        *("git", "-C", str(REPOSITORY), "diff", "--name-only", "--diff-filter=AM"),
        *(built[1], commit, "--", "docker/main/rootfs"),
    ).splitlines()
    pairs = [
        ("frigate", "/opt/frigate/frigate"),
        ("migrations", "/opt/frigate/migrations"),
    ] + [(name, name.removeprefix("docker/main/rootfs")) for name in changed]
    return [
        part
        for source, target in pairs
        for part in ("-v", f"{(work / 'sources' / source).as_posix()}:{target}:ro")
    ]


def make_clips(work: Path, clips: Path, image: str, bitrate: int) -> None:
    """Bring the videos into the form of the two streams of a camera."""
    target = work / "clips"
    target.mkdir(exist_ok=True)
    group = FPS * GROUP_SECONDS

    for name in CLIPS:
        source = f"{name}-detection.mp4"
        if not (clips / source).exists():
            raise StopRunError(f"{clips / source} is missing")

        for kind, options in {
            # noise like that of a camera in the evening; without it an enlarged
            # picture would not need the bit rate
            "main": f"-vf scale=2560:1440:flags=lanczos,fps={FPS},noise=alls=7:allf=t"
            f",format=yuv420p -c:v libx265 -preset veryfast -b:v {bitrate}k"
            f" -x265-params log-level=error:keyint={group}:min-keyint={group}"
            f":scenecut=0:bframes=0:repeat-headers=1:vbv-maxrate={bitrate}"
            f":vbv-bufsize={bitrate}:strict-cbr=1 -tag:v hvc1",
            "sub": f"-vf scale=640:360,fps={FPS},format=yuv420p -c:v libx264"
            f" -preset veryfast -profile:v main -b:v 512k -maxrate 512k"
            f" -bufsize 512k -g {group} -keyint_min {group} -sc_threshold 0 -bf 0",
        }.items():
            file = f"{name}_{kind}_{bitrate if kind == 'main' else 512}.mp4"
            if (target / file).exists():
                continue
            say(f"making {file}")
            docker(
                *("run", "--rm", "--network", "none", "--memory", "3g", "--cpus", "6"),
                *("--log-driver", "none", "-v", f"{clips.as_posix()}:/from:ro"),
                *("-v", f"{target.as_posix()}:/to", "--entrypoint"),
                *("/usr/lib/ffmpeg/8.0/bin/ffmpeg", image, "-y", "-v", "error"),
                *("-stream_loop", "3", "-i", f"/from/{source}", "-an", "-t", "60"),
                *options.split(" "),
                *("-f", "mp4", f"/to/{file}.part"),
            )
            (target / f"{file}.part").rename(target / file)


def write_configs(folder: Path, cameras: int, detector: str, bitrate: int) -> None:
    """Write the settings of the program and of the invented cameras."""
    folder.mkdir(parents=True, exist_ok=True)
    names = [f"cam{i:02}" for i in range(1, cameras + 1)]
    model = {
        "openvino": """
      - openvino:CPU
    width: 300
    height: 300
    input_tensor: nhwc
    input_pixel_format: bgr
    path: /openvino-model/ssdlite_mobilenet_v2.xml
    labelmap_path: /openvino-model/coco_91cl_bkgr.txt""",
        "cpu": """
      - cpu""",
    }[detector]
    config = f"""mqtt:
  enabled: false
telemetry:
  version_check: false
models:
  - scene: default
    devices:{model}
record:
  enabled: true
  continuous:
    days: 14
snapshots:
  enabled: true
objects:
  track: [person, car]
detect:
  enabled: true
  width: 640
  height: 360
  fps: 5
go2rtc:
  streams:
"""
    server = """logLevel: warn
rtspTransports: [tcp]
rtmp: no
hls: no
webrtc: no
srt: no
moq: no
api: no
paths:
"""

    for name in names:
        for kind in ("main", "sub"):
            config += f"    {name}_{kind}: [rtsp://{CAMERAS}:8554/{name}_{kind}]\n"

    config += "cameras:\n"

    for i, name in enumerate(names):
        config += f"""  {name}:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/{name}_main
          input_args: preset-rtsp-restream
          roles: [record]
        - path: rtsp://127.0.0.1:8554/{name}_sub
          input_args: preset-rtsp-restream
          roles: [detect]
    live:
      streams:
        Main: {name}_main
        Sub: {name}_sub
"""
        clip = CLIPS[i % len(CLIPS)]

        for kind, rate in (("main", bitrate), ("sub", 512)):
            # cameras with the same clip are not at the same place in it
            server += (
                f"  {name}_{kind}:\n    runOnInit: sh -c 'sleep {i * 1.7:.1f};"
                f" exec ffmpeg -nostdin -v error -re -stream_loop -1"
                f" -i /clips/{clip}_{kind}_{rate}.mp4 -c copy -f rtsp"
                f" -rtsp_transport tcp rtsp://127.0.0.1:8554/{name}_{kind}'\n"
                f"    runOnInitRestart: yes\n"
            )

    (folder / "config.yml").write_text(config, encoding="utf-8", newline="\n")
    (folder / "mediamtx.yml").write_text(server, encoding="utf-8", newline="\n")


# Disks: ext4 in a file, so that the size is fixed and nothing lands on drive C


def helper(image: str, work: Path, script: str) -> str:
    return docker(
        *("run", "--rm", "--privileged", "--network", "none", "--memory", "512m"),
        *("--log-driver", "none", "-v", "/dev:/dev", "--entrypoint", "sh"),
        *("-v", f"{(work / 'disks').as_posix()}:/disks", image, "-c", script),
    )


def make_disk(image: str, work: Path, name: str, gigabytes: int) -> None:
    folder = work / "disks"
    folder.mkdir(exist_ok=True)
    file = folder / f"{name}.img"

    # fsutil, since Python fills the file with zeros on Windows
    file.write_bytes(b"")
    run("fsutil", "sparse", "setflag", str(file))
    run("fsutil", "file", "seteof", str(file), str(gigabytes << 30))

    device = helper(
        image,
        work,
        f"mkfs.ext4 -q -m 0 -E nodiscard /disks/{name}.img"
        f" && losetup -f --show /disks/{name}.img",
    )
    docker(
        *("volume", "create", "--driver", "local", "--opt", "type=ext4"),
        *("--opt", f"device={device}", f"ptmk-load-{name}"),
    )


def clean_up(image: str, work: Path) -> None:
    """Remove everything of a run but the figures."""
    docker("rm", "-f", "-v", SYSTEM, CAMERAS, VIEWER, check=False)
    docker("network", "rm", NETWORK, check=False)

    for name in ("config", "media"):
        docker("volume", "rm", f"ptmk-load-{name}", check=False)
        file = work / "disks" / f"{name}.img"
        if file.exists():
            # by file, since after a restart the number can belong to others
            helper(
                image,
                work,
                f"losetup -j /disks/{name}.img | cut -d: -f1 | xargs -r losetup -d",
            )
            file.unlink()


# One run


def in_container(container: str, *arguments: str) -> Any:
    text = docker("exec", container, "python3", "/load/probe.py", *arguments)
    return json.loads(text.splitlines()[-1]) if text else None


def wait_until_recording(watch: Watch, cameras: int) -> None:
    script = (
        "import json,urllib.request as u;"
        "s=json.load(u.urlopen('http://127.0.0.1:5000/api/stats'));"
        "print(sum(c['camera_fps']>4 for c in s['cameras'].values()))"
    )
    end = time.time() + 420

    while time.time() < end:
        watch.sleep(5)
        answer = docker("exec", SYSTEM, "python3", "-c", script, check=False)
        if answer == str(cameras):
            return

    raise StopRunError("not all cameras deliver pictures")


def result_folder(options: argparse.Namespace, cameras: int) -> Path:
    label = f"{cameras:02}-{options.detector}-{options.minutes:g}min"
    return options.work / "results" / label


def finished(folder: Path, commit: str) -> bool:
    """Whether an earlier series measured this to the end, with the same sources."""
    try:
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return result.get("ended") == "complete" and result.get("commit") == commit


def measure(options: argparse.Namespace, cameras: int, commit: str) -> None:
    work: Path = options.work
    folder = result_folder(options, cameras)
    label = folder.name
    wait_for_room(options.patience, work)
    clean_up(options.image, work)
    shutil.rmtree(folder, ignore_errors=True)
    write_configs(folder, cameras, options.detector, options.bitrate)
    say(f"{label}: start")
    names = [f"cam{i:02}" for i in range(1, cameras + 1)]
    limits = {
        name: ("--memory", f"{size}m", "--memory-swap", f"{size}m")
        for name, size in MEMORY.items()
    }
    common = ("--network", NETWORK, "--log-opt", "max-size=5m", "--log-opt")
    common = (*common, "max-file=1", "-v", f"{HERE.as_posix()}:/load:ro")
    watch = Watch(folder / "computer.jsonl", work)
    collector = None
    result: dict[str, Any] = {
        "cameras": cameras,
        "detector": options.detector,
        "minutes": options.minutes,
        "bitrate": options.bitrate,
        "commit": commit,
        "image": docker("image", "inspect", options.image, "-f", "{{.Id}}"),
        "started": time.strftime("%Y-%m-%d %H:%M"),
    }

    try:
        make_disk(options.image, work, "config", 2)
        make_disk(options.image, work, "media", options.disk)
        # no way out of this network, like a shop without internet
        docker("network", "create", "--internal", NETWORK)
        watch.start()
        docker(
            *("run", "-d", "--name", CAMERAS, *common, *limits[CAMERAS]),
            *("-v", f"{(work / 'clips').as_posix()}:/clips:ro"),
            *("-v", f"{(folder / 'mediamtx.yml').as_posix()}:/mediamtx.yml:ro"),
            CAMERA_IMAGE,
        )
        docker(
            *("run", "--rm", "--network", "none", "--entrypoint", "cp"),
            *("-v", "ptmk-load-config:/config", "-v", f"{folder.as_posix()}:/from:ro"),
            *(options.image, "/from/config.yml", "/config/config.yml"),
        )
        docker(
            *("run", "-d", "--name", SYSTEM, *common, *limits[SYSTEM]),
            *("--shm-size", "512m", "--tmpfs", "/tmp/cache:size=1000000000"),
            *("--stop-timeout", "40", "-e", "TZ=Asia/Ashgabat"),
            *source_mounts(work, options.image, commit),
            *("-v", "ptmk-load-config:/config", "-v", "ptmk-load-media:/media/frigate"),
            options.image,
        )
        docker(
            *("run", "-d", "--name", VIEWER, *common, *limits[VIEWER]),
            *("--no-healthcheck", "--entrypoint", "sleep"),
            *(options.image, "infinity"),
        )
        wait_until_recording(watch, cameras)
        out = (folder / "program.jsonl").open("w", encoding="utf-8")
        collector = sp.Popen(
            # privileged, or the memory of the program's processes is hidden
            ["docker", "exec", "--privileged", SYSTEM]
            + ["python3", "/load/probe.py", "collect"],
            stdout=out,
            stderr=sp.DEVNULL,
        )
        watch.sleep(WARM_UP)
        begin = time.time()
        say(f"{label}: measuring for {options.minutes:g} minutes")
        watch.sleep(options.minutes * 60)
        end = time.time()
        result["window"] = [begin, end]
        result["archive"] = in_container(SYSTEM, "report", str(begin), str(end))

        say(f"{label}: live picture and archive")
        listed = ",".join(names)
        result["live"] = in_container(VIEWER, "live", SYSTEM, listed, "10")
        watch.sleep(5)
        result["walls"] = in_container(VIEWER, "walls", SYSTEM, listed, "60")
        seeded = in_container(SYSTEM, "seed", names[0])
        result["hour"] = []

        for turn in range(5):
            in_container(SYSTEM, "forget", names[0])
            result["hour"].append(
                in_container(
                    *(VIEWER, "archive", SYSTEM, names[0]),
                    *(str(seeded["begin"]), str(turn)),
                )
            )

        result["ended"] = "complete"
        say(f"{label}: done")
    except StopRunError as e:
        result["ended"] = str(e)
        say(f"{label}: stopped, {e}")
    finally:
        watch.ended.set()
        logs = sp.run(["docker", "logs", SYSTEM], capture_output=True)
        (folder / "program.log").write_bytes(logs.stdout + logs.stderr)
        docker("stop", SYSTEM, check=False)
        if collector:
            collector.wait(60)
        clean_up(options.image, work)
        (folder / "result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
        )


# The table


def lines(file: Path) -> list[dict[str, Any]]:
    found = []
    for line in file.read_text(encoding="utf-8").splitlines():
        # the last line can be cut off
        with contextlib.suppress(ValueError):
            found.append(json.loads(line))
    return found


def mean(values: Iterable[float | None]) -> float:
    known = [v for v in values if v is not None]
    return statistics.fmean(known) if known else float("nan")


def summary(folder: Path) -> dict[str, Any] | None:
    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    if "window" not in result:
        return None

    begin, end = result["window"]
    program = lines(folder / "program.jsonl")
    inside = [s for s in program if begin <= s["time"] <= end]
    computer = [
        s for s in lines(folder / "computer.jsonl") if begin <= s["time"] <= end
    ]
    seconds = inside[-1]["time"] - inside[0]["time"]
    hours = seconds / 3600

    def threads(samples: list[dict[str, Any]]) -> dict[str, float]:
        """Processor threads in use on average, by process."""
        first, last = samples[0], samples[-1]
        time_between = last["time"] - first["time"]
        return {
            name: (value - first["cpu"].get(name, 0)) / time_between
            for name, value in last["cpu"].items()
        }

    used = threads(inside)
    steps = [sum(threads([a, b]).values()) for a, b in zip(inside, inside[1:])]
    walls = result.get("walls")
    watched = (
        [s for s in program if walls["begin"] - 5 <= s["time"] <= walls["end"] + 5]
        if walls
        else []
    )
    cameras = result["archive"]["cameras"]
    camera_samples = [c for s in inside for c in s.get("cameras", {}).values()]
    memory = [s["memory_by_process"] for s in inside if "memory_by_process" in s]
    names = sorted({name for sample in memory for name in sample})
    return {
        "cameras": result["cameras"],
        "detector": result["detector"],
        "minutes": round(seconds / 60, 1),
        "started": result["started"],
        "ended": result["ended"],
        "threads": round(sum(used.values()), 2),
        "threads_peak": round(sorted(steps)[int(len(steps) * 0.95)], 2),
        "threads_three_viewers": round(sum(threads(watched).values()), 2)
        if len(watched) > 1
        else None,
        "by_process": {k: round(v, 2) for k, v in sorted(used.items())},
        "memory_mb": round(mean(sum(m.values()) for m in memory)),
        "memory_by_process": {
            name: round(mean(m.get(name, 0) for m in memory)) for name in names
        },
        "memory_growth_mb": round(sum(memory[-1].values()) - sum(memory[0].values())),
        "camera_fps": round(mean(c["camera_fps"] for c in camera_samples), 2),
        "skipped_fps": round(mean(c["skipped_fps"] for c in camera_samples), 3),
        "skipped_worst": max(c["skipped_fps"] or 0 for c in camera_samples),
        "detections": round(
            mean(
                sum(c["detection_fps"] or 0 for c in s["cameras"].values())
                for s in inside
                if "cameras" in s
            ),
            1,
        ),
        "inference_ms": round(
            mean(v for s in inside for v in s.get("detectors", {}).values()), 1
        ),
        "gaps": sum(len(c["gaps"]) for c in cameras.values()),
        "gap_seconds": round(sum(sum(c["gaps"]) for c in cameras.values()), 1),
        "recorded_percent": round(
            100 * mean(c["recorded"] / c["span"] for c in cameras.values()), 2
        ),
        "gb_per_hour": round(
            # the program counts in units of 2^20 bytes
            sum(c["mb"] / c["recorded"] for c in cameras.values()) * 3600 * 1.048576e-3,
            2,
        ),
        "pictures_mb_per_hour": round(
            result["archive"]["folders"].get("clips", 0)
            / 1e6
            / ((end - begin + WARM_UP) / 3600)
        ),
        "database_mb_per_hour": round(
            (inside[-1]["database"][0] - inside[0]["database"][0]) / 1e6 / hours, 2
        ),
        "wal_mb": round(max(s["database"][1] for s in inside) / 1e6, 1),
        "rows": result["archive"]["rows"],
        "live": {
            k: [round(statistics.median(v), 2), max(v)]
            for k, v in result.get("live", {}).items()
        },
        "hour_first": sorted(h["first"] for h in result.get("hour", [])),
        "hour_jump": sorted(h["jump"] for h in result.get("hour", [])),
        "windows_busy": round(100 * mean(s["windows_busy"] for s in computer)),
        "others_threads": round(
            mean(sum(c[0] for c in s["others"].values()) / 100 for s in computer), 2
        ),
        "cameras_threads": round(
            mean(s["ours"].get(CAMERAS, [0])[0] / 100 for s in computer), 2
        ),
        "drive_c": [computer[0]["drive_c"], min(s["drive_c"] for s in computer)],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--clips", type=Path)
    parser.add_argument("--cameras", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--minutes", type=float, default=30)
    parser.add_argument("--detector", choices=("openvino", "cpu"), default="openvino")
    parser.add_argument("--bitrate", type=int, default=4000, help="main stream, kbit/s")
    parser.add_argument("--disk", type=int, default=60, help="archive in GB")
    parser.add_argument("--image", default="palantirtmk:test")
    parser.add_argument("--ref", default="origin/main")
    parser.add_argument("--patience", type=float, default=60, help="minutes to wait")
    parser.add_argument(
        "--attempts", type=int, default=2, help="tries for each number of cameras"
    )
    parser.add_argument("--table", action="store_true", help="only print the figures")
    options = parser.parse_args()
    options.work = options.work.resolve()

    if options.table:
        for file in sorted(options.work.glob("results/*/result.json")):
            print(json.dumps(summary(file.parent), ensure_ascii=False, indent=1))
        return

    if sys.platform != "win32" or not options.clips:
        parser.error("measuring needs Windows with Docker Desktop, and --clips")

    options.work.mkdir(parents=True, exist_ok=True)
    os.environ["MSYS_NO_PATHCONV"] = "1"
    lock = only_one(options.work)  # noqa: F841, held until the end
    try:
        wait_for_room(options.patience, options.work)
    except StopRunError as e:
        sys.exit(str(e))
    commit = export_sources(options.work, options.ref)
    make_clips(options.work, options.clips.resolve(), options.image, options.bitrate)

    missing = []

    for cameras in options.cameras:
        folder = result_folder(options, cameras)
        for _ in range(options.attempts):
            if finished(folder, commit) or asked_to_stop(options.work):
                break
            try:
                measure(options, cameras, commit)
            except StopRunError as e:
                say(f"{cameras} cameras: not measured, {e}")
        if finished(folder, commit):
            say(f"{folder.name}: complete")
        else:
            missing.append(folder.name)

    if missing:
        sys.exit(f"not complete: {', '.join(missing)}; the same command goes on")


if __name__ == "__main__":
    main()
