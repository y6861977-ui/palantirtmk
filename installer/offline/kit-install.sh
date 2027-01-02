#!/usr/bin/env bash
# What the installer person starts from the USB stick: sudo bash install.sh
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/install.sh" "$@"
