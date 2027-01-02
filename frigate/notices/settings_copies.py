"""Notices about the copies of the settings that the installation kit makes.

Every night the kit (installer/offline/install.sh) copies the settings, the
users, and the action log to the recordings disk and, if chosen, to a second
place. It leaves a small file here that says when the last good copy was made.
"""

import json
import logging
import os
import time

from frigate.const import CONFIG_DIR
from frigate.notices import raise_notice, resolve_notice

logger = logging.getLogger(__name__)

COPIES_FILE = ".settings-copies.json"
SECONDS_PER_DAY = 86400
# one missed night is made up for by the kit, so it is no reason to worry
MAX_AGE_DAYS = 3

# place in the file -> notice
_PLACES = {"archive": "settings_copy_old", "second": "settings_second_copy_old"}


def check_settings_copies(path: str | None = None) -> None:
    """Raise a notice for each place without a good copy for some days.

    Without the file the program was not installed by the kit, or by an older
    one, and nothing is known about copies. Never raises.
    """
    try:
        with open(path or os.path.join(CONFIG_DIR, COPIES_FILE)) as file:
            copies = json.load(file)
    except FileNotFoundError:
        copies = {}
    except (OSError, ValueError) as e:
        logger.warning("Unable to read when the settings were copied: %s", e)
        return

    if not isinstance(copies, dict):
        return

    for place, kind in _PLACES.items():
        made_at = copies.get(place)

        if not isinstance(made_at, (int, float)):
            # this place is not in use
            resolve_notice(kind)
            continue

        days = int((time.time() - made_at) // SECONDS_PER_DAY)

        if days >= MAX_AGE_DAYS:
            raise_notice(kind, params={"days": days})
        else:
            resolve_notice(kind)
