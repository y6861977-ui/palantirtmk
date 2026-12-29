import json
import sys
from typing import Any

from ruamel.yaml import YAML

sys.path.insert(0, "/opt/frigate")
from frigate.util.config import find_config_file, resolve_ffmpeg_path

sys.path.remove("/opt/frigate")

yaml = YAML()

config_file = find_config_file()

try:
    with open(config_file) as f:
        # from the file, not a string: a YAML error for a string quotes the
        # faulty line, which can hold a password, into the container log
        if config_file.endswith((".yaml", ".yml")):
            config: dict[str, Any] = yaml.load(f)
        elif config_file.endswith(".json"):
            config: dict[str, Any] = json.load(f)
except FileNotFoundError:
    config: dict[str, Any] = {}

path = config.get("ffmpeg", {}).get("path", "default")
service = sys.argv[1] if len(sys.argv) > 1 else "frigate"
print(resolve_ffmpeg_path(path, "ffmpeg", service))
