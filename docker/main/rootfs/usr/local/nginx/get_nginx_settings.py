"""Prints the nginx settings as json to stdout."""

import json
import os
import sys
from typing import Any

from pydantic import TypeAdapter, ValidationError

sys.path.insert(0, "/opt/frigate")
from frigate.util.config import (
    ipv6_listen_address,
    load_startup_config,
    parse_listen_address,
)

sys.path.remove("/opt/frigate")


def section(parent: dict[str, Any], key: str) -> dict[str, Any]:
    """A nested section, empty when it is not one."""
    value = parent.get(key)
    return value if isinstance(value, dict) else {}


config: dict[str, Any] = load_startup_config()

tls_config: dict[str, Any] = config.get("tls", {})
tls_config.setdefault("enabled", True)

networking_config: dict[str, Any] = config.get("networking", {})
ipv6_config: dict[str, Any] = section(networking_config, "ipv6")
ipv6_config.setdefault("enabled", False)

listen_config: dict[str, Any] = section(networking_config, "listen")

# Frigate's own validation runs elsewhere, and a bad value here must not stop nginx
# from serving the safe-mode UI. Valid values are kept so a fallback never widens
# the unauthenticated internal listener beyond the configured address.
for key, default in (("internal", 5000), ("external", 8971)):
    try:
        value, port = parse_listen_address(listen_config.get(key, default))
    except ValueError:
        print(
            f"[WARN] Invalid networking.listen.{key}, using {default}",
            file=sys.stderr,
        )
        value, port = default, default

    listen_config[key] = value
    listen_config[f"{key}_port"] = port
    listen_config[f"{key}_ipv6"] = (
        ipv6_listen_address(value, port) if ipv6_config["enabled"] else None
    )

if listen_config["internal_port"] == listen_config["external_port"]:
    # validation rejects this too, and its page must still be reachable; only the
    # listener that asks for a login moves
    port = 8971 if listen_config["internal_port"] != 8971 else 5000
    print(
        "[WARN] networking.listen.internal and external share a port, "
        f"using {port} for external",
        file=sys.stderr,
    )
    listen_config["external"] = listen_config["external_port"] = port
    listen_config["external_ipv6"] = (
        ipv6_listen_address(port, port) if ipv6_config["enabled"] else None
    )

base_path = os.environ.get("FRIGATE_BASE_PATH", "")

# read like Frigate's own validation does, so `off` means the same in both; what it
# rejects must not switch the protection off
security_config: dict[str, Any] = section(config, "security")
try:
    frame_protection = TypeAdapter(bool).validate_python(
        security_config.get("frame_protection", True)
    )
except ValidationError:
    print(
        "[WARN] Invalid security.frame_protection, keeping the protection on",
        file=sys.stderr,
    )
    frame_protection = True

result: dict[str, Any] = {
    "tls": tls_config,
    "ipv6": ipv6_config,
    "listen": listen_config,
    "base_path": base_path,
    "security": {"frame_protection": frame_protection},
}

print(json.dumps(result))
