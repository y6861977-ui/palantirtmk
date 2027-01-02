"""Stand-in for licenses/collect.py: the same commands, nothing to collect."""

import io
import sys
import tarfile
from pathlib import Path

command = sys.argv[1]
if command == "export":
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
        archive.add(__file__, "licenses/collect.py")
        text = b"stand-in, no licenses\n"
        index = tarfile.TarInfo("licenses/INDEX.txt")
        index.size = len(text)
        archive.addfile(index, io.BytesIO(text))
elif command == "sources":
    folder = Path(sys.argv[2])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SOURCES.txt").write_text("", "utf-8")
    (folder / "MISSING.txt").write_text("", "utf-8")
