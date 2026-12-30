"""Registry of notices and per-kind occurrence counts."""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from peewee import OperationalError

from frigate.const import REPLAY_CAMERA_PREFIX
from frigate.models import Notice, NoticeStats
from frigate.notices.types import CHECK_KINDS, NOTICE_KINDS, SEVERITY_ORDER, notice_id

logger = logging.getLogger(__name__)


@dataclass
class _HeldRepeats:
    kind: str
    count: int
    last_seen: float
    params: dict[str, Any]


class NoticeRegistry:
    """Owns the notice tables. Lives in the main process only.

    Producers call the functions in frigate.notices, which reach this object
    directly in the main process and through the dispatcher everywhere else.
    It holds no rules for particular kinds; those live in NOTICE_KINDS.

    A muted notice stays in the table when its condition ends, or the mute would
    be forgotten and the next occurrence shown. A count of 0 marks such a row.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listeners: list[Callable[[], None]] = []

        # row id -> repeats of a batch_repeats kind that flush() writes
        self._held: dict[str, _HeldRepeats] = {}

        # row id -> notice the full settings disk could not take. They are shown
        # all the same, but cannot be hidden
        self._unsaved: dict[str, Notice] = {}

    def subscribe(self, listener: Callable[[], None]) -> None:
        """Call listener after every change to the notices."""
        self._listeners.append(listener)

    def _notify(self) -> None:
        for listener in self._listeners:
            try:
                listener()
            except Exception:
                logger.exception("Notice listener failed")

    def apply(self, update: dict[str, Any]) -> None:
        """Apply one update message built by frigate.notices."""
        kind = update.get("kind")

        if not isinstance(kind, str):
            logger.warning("Ignoring notice update without a kind")
            return

        match update.get("action"):
            case "raise":
                self.raise_notice(
                    kind, scope=update.get("scope"), params=update.get("params")
                )
            case "resolve":
                self.resolve(kind, update.get("scope"))
            case "resolve_kind":
                self.resolve_kind(kind)
            case action:
                logger.warning("Ignoring notice update with action %s", action)

    def raise_notice(
        self,
        kind: str,
        *,
        scope: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        """Insert a notice or count another occurrence of it.

        Another occurrence shows an acknowledged notice again. A muted notice
        stays hidden.
        """
        definition = NOTICE_KINDS.get(kind)

        if definition is None:
            logger.warning("Ignoring notice of unknown kind %s", kind)
            return

        if (
            definition.category == "camera"
            and scope
            and scope.startswith(REPLAY_CAMERA_PREFIX)
        ):
            return

        now = datetime.now().timestamp()
        row_id = notice_id(kind, scope)
        params = params or {}

        with self._lock:
            existing = Notice.get_or_none(Notice.id == row_id)

            if existing is None:
                # repeats held for a row that has since been deleted are stale
                self._held.pop(row_id, None)
                unsaved = self._unsaved.get(row_id)
                notice = Notice(
                    id=row_id,
                    kind=kind,
                    scope=scope,
                    params=params,
                    first_seen=unsaved.first_seen if unsaved else now,
                    last_seen=now,
                    count=1,
                )

                try:
                    notice.save(force_insert=True)
                except OperationalError as e:
                    # the notice about a full settings disk can't be stored on it
                    logger.debug("Showing notice %s without saving it: %s", row_id, e)
                    self._unsaved[row_id] = notice

                    if unsaved is None or unsaved.params != params:
                        self._notify()
                    return

                self._unsaved.pop(row_id, None)
                self._bump_occurrences(kind, 1, now)

                if definition.keep_latest is not None:
                    self._prune(kind, definition.keep_latest)
            elif existing.count == 0:
                # muted, and its condition had ended: this is a new occurrence
                self._held.pop(row_id, None)
                Notice.update(
                    params=params, first_seen=now, last_seen=now, count=1
                ).where(Notice.id == row_id).execute()
                self._bump_occurrences(kind, 1, now)
            elif not definition.counts_repeats:
                # the same condition repeating stays quiet, but new params
                # (e.g. a different failure reason) must reach the row
                if existing.params != params:
                    Notice.update(params=params, last_seen=now).where(
                        Notice.id == row_id
                    ).execute()
                    self._notify()
                return
            elif definition.batch_repeats:
                held = self._held.setdefault(row_id, _HeldRepeats(kind, 0, now, params))
                held.count += 1
                held.last_seen = now
                held.params = params
                return
            else:
                self._write_repeats(existing, kind, 1, now, params)

        self._notify()

    def flush(self) -> None:
        """Write the repeats that batch_repeats kinds held back."""
        with self._lock:
            written = self._write_held()

        if written:
            self._notify()

    def resolve(self, kind: str, scope: str | None = None) -> None:
        """Delete a notice if present, but remember that it was muted.

        Safe to call when it is absent.
        """
        row_id = notice_id(kind, scope)

        with self._lock:
            changed = self._unsaved.pop(row_id, None) is not None
            existing = Notice.get_or_none(Notice.id == row_id)

            # reading first keeps the frequent calls for an absent notice from
            # failing on a full settings disk
            if existing is None:
                pass
            elif existing.muted_at is None:
                Notice.delete_by_id(row_id)
                changed = True
            elif existing.count != 0:
                Notice.update(count=0).where(Notice.id == row_id).execute()
                changed = True

        if changed:
            self._notify()

    def resolve_kind(self, kind: str) -> None:
        """Delete every notice of a kind, for scopes that never come back.

        Muted ones go too: a release that is installed is not offered again.
        """
        with self._lock:
            unsaved = [i for i, n in self._unsaved.items() if n.kind == kind]

            for row_id in unsaved:
                del self._unsaved[row_id]

            deleted = Notice.delete().where(Notice.kind == kind).execute()

        if deleted or unsaved:
            self._notify()

    def resolve_camera(self, camera: str) -> None:
        """Drop the notices and check mutes of a camera being deleted."""
        camera_kinds = [
            key
            for key, definition in NOTICE_KINDS.items()
            if definition.category == "camera"
        ]

        with self._lock:
            deleted = (
                Notice.delete()
                .where(
                    Notice.kind.in_(camera_kinds),
                    Notice.scope == camera,
                )
                .execute()
            )

            # a stream id names its camera first; a config id ends with camera.<name>
            for check in self.muted_checks():
                check_id = check["id"]

                if check_id.startswith(f"stream:{camera}:") or (
                    check_id.startswith("config:")
                    and check_id.endswith(f":camera.{camera}")
                ):
                    Notice.delete_by_id(check_id)

        if deleted:
            self._notify()

    def acknowledge(self, row_id: str) -> bool:
        """Hide a notice until it happens again.

        Returns False for an unknown id or a kind that never happens again, such
        as a check row or the update notice.
        """
        with self._lock:
            existing = Notice.get_or_none(Notice.id == row_id)

            if existing is None:
                return False

            definition = NOTICE_KINDS.get(existing.kind)

            if definition is None or not definition.acknowledgeable:
                return False

            if existing.acknowledged_at is not None or existing.muted_at is not None:
                return True

            Notice.update(acknowledged_at=datetime.now().timestamp()).where(
                Notice.id == row_id
            ).execute()
            NoticeStats.update(acknowledgements=NoticeStats.acknowledgements + 1).where(
                NoticeStats.kind == existing.kind
            ).execute()

        self._notify()
        return True

    def mute(self, row_id: str) -> bool:
        """Hide a notice or check row for good. Returns False for an unknown id."""
        now = datetime.now().timestamp()

        with self._lock:
            existing = Notice.get_or_none(Notice.id == row_id)

            if existing is None:
                # a check row gets a notice row only once it is muted
                kind, _, scope = row_id.partition(":")

                if kind not in CHECK_KINDS or not scope:
                    return False

                Notice.create(
                    id=row_id,
                    kind=kind,
                    scope=scope,
                    params={},
                    first_seen=now,
                    last_seen=now,
                    count=1,
                    muted_at=now,
                )
                return True

            if existing.muted_at is not None:
                return True

            if existing.kind not in NOTICE_KINDS:
                return False

            Notice.update(acknowledged_at=None, muted_at=now).where(
                Notice.id == row_id
            ).execute()
            NoticeStats.update(mutes=NoticeStats.mutes + 1).where(
                NoticeStats.kind == existing.kind
            ).execute()

        self._notify()
        return True

    def unhide(self, row_id: str) -> bool:
        """Show an acknowledged or muted row again. Returns False for an unknown id."""
        with self._lock:
            existing = Notice.get_or_none(Notice.id == row_id)

            if existing is None:
                return False

            if existing.kind in CHECK_KINDS:
                Notice.delete_by_id(row_id)
                return True

            if existing.count == 0:
                # nothing is wrong now, so there is nothing to show
                Notice.delete_by_id(row_id)
            else:
                Notice.update(acknowledged_at=None, muted_at=None).where(
                    Notice.id == row_id
                ).execute()

        self._notify()
        return True

    def unhide_all(self) -> None:
        """Show every acknowledged and muted row again."""
        with self._lock:
            for check in self.muted_checks():
                Notice.delete_by_id(check["id"])

            ended = Notice.delete().where(Notice.count == 0).execute()
            shown = (
                Notice.update(acknowledged_at=None, muted_at=None)
                .where(
                    Notice.acknowledged_at.is_null(False)
                    | Notice.muted_at.is_null(False)
                )
                .execute()
            )

        if shown or ended:
            self._notify()

    def muted_checks(self) -> list[dict[str, Any]]:
        """Muted config and stream check rows, newest first."""
        rows = (
            Notice.select()
            .where(Notice.kind.in_(list(CHECK_KINDS)))
            .order_by(Notice.muted_at.desc())
        )
        return [{"id": row.id, "muted_at": row.muted_at} for row in rows]

    def active(self, include_hidden: bool = False) -> list[dict[str, Any]]:
        """Notices most severe first, then most recent first.

        Args:
            include_hidden: Also return acknowledged and muted notices, for the
                hidden list
        """
        rows: list[dict[str, Any]] = []
        saved = list(Notice.select())
        saved_ids = {row.id for row in saved}
        unsaved = [n for i, n in list(self._unsaved.items()) if i not in saved_ids]

        for row in (*saved, *unsaved):
            definition = NOTICE_KINDS.get(row.kind)

            if definition is None:
                continue

            hidden = row.acknowledged_at is not None or row.muted_at is not None

            if hidden and not include_hidden:
                continue

            rows.append(
                {
                    "id": row.id,
                    "kind": row.kind,
                    "severity": definition.severity.value,
                    "category": definition.category,
                    "scope": row.scope,
                    "params": row.params,
                    "link": definition.link_for(row.params),
                    "first_seen": row.first_seen,
                    "last_seen": row.last_seen,
                    "count": row.count,
                    "acknowledgeable": definition.acknowledgeable,
                    "acknowledged_at": row.acknowledged_at,
                    "muted_at": row.muted_at,
                }
            )

        rows.sort(
            key=lambda n: (
                SEVERITY_ORDER[NOTICE_KINDS[n["kind"]].severity],
                -n["last_seen"],
            )
        )
        return rows

    def stats(self) -> list[dict[str, Any]]:
        """Lifetime counts per kind, for later analytics."""
        return [
            {
                "kind": row.kind,
                "occurrences": row.occurrences,
                "acknowledgements": row.acknowledgements,
                "mutes": row.mutes,
                "first_seen": row.first_seen,
                "last_seen": row.last_seen,
                "reported_occurrences": row.reported_occurrences,
                "reported_acknowledgements": row.reported_acknowledgements,
                "reported_mutes": row.reported_mutes,
            }
            for row in NoticeStats.select()
            if row.kind in NOTICE_KINDS
        ]

    def reset_analytics_baseline(self) -> None:
        """Count analytics notices from now on, for a new analytics install ID."""
        with self._lock:
            # held repeats were raised before the reset, so they join the baseline
            written = self._write_held()
            NoticeStats.update(
                reported_occurrences=NoticeStats.occurrences,
                reported_acknowledgements=NoticeStats.acknowledgements,
                reported_mutes=NoticeStats.mutes,
            ).execute()

        if written:
            self._notify()

    def _write_held(self) -> bool:
        # called with the lock held
        held, self._held = self._held, {}
        written = False

        for row_id, repeats in held.items():
            row = Notice.get_or_none(Notice.id == row_id)

            # resolved while its repeats waited
            if row is None or row.count == 0:
                continue

            self._write_repeats(
                row,
                repeats.kind,
                repeats.count,
                repeats.last_seen,
                repeats.params,
            )
            written = True

        return written

    def _write_repeats(
        self,
        row: Notice,
        kind: str,
        count: int,
        last_seen: float,
        params: dict[str, Any],
    ) -> None:
        # called with the lock held; held repeats from before an acknowledgement
        # still count but leave the notice hidden
        still_acknowledged = row.acknowledged_at is not None and (
            last_seen <= cast(float, row.acknowledged_at)
        )

        Notice.update(
            count=row.count + count,
            last_seen=last_seen,
            params=params,
            acknowledged_at=row.acknowledged_at if still_acknowledged else None,
        ).where(Notice.id == row.id).execute()
        self._bump_occurrences(kind, count, last_seen)

    def _prune(self, kind: str, keep: int) -> None:
        # called with the lock held
        newest = (
            Notice.select(Notice.id)
            .where(Notice.kind == kind)
            .order_by(Notice.first_seen.desc())
            .limit(keep)
        )
        Notice.delete().where(
            Notice.kind == kind,
            Notice.id.not_in(newest),
        ).execute()

    def _bump_occurrences(self, kind: str, count: int, now: float) -> None:
        # called with the lock held
        try:
            stats = NoticeStats.get_or_none(NoticeStats.kind == kind)

            if stats is None:
                NoticeStats.create(
                    kind=kind,
                    occurrences=count,
                    acknowledgements=0,
                    mutes=0,
                    first_seen=now,
                    last_seen=now,
                )
            else:
                NoticeStats.update(
                    occurrences=NoticeStats.occurrences + count, last_seen=now
                ).where(NoticeStats.kind == kind).execute()
        except OperationalError as e:
            # e.g. a full disk: the notice itself matters more than its count
            logger.warning("Unable to count notice %s: %s", kind, e)
