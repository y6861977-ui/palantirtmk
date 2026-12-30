import sys
from typing import Any

sys.path.insert(0, "/opt/frigate")
from frigate.util.config import load_startup_config, resolve_ffmpeg_path

sys.path.remove("/opt/frigate")

config: dict[str, Any] = load_startup_config()

path = config.get("ffmpeg", {}).get("path", "default")
service = sys.argv[1] if len(sys.argv) > 1 else "frigate"
print(resolve_ffmpeg_path(str(path), "ffmpeg", service))
