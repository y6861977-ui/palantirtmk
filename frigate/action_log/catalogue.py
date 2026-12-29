"""Catalogue of API routes for the action log.

Every API route must be either in CATALOGUE (an entry is written for it) or
in NO_LOG (with a reason). The coverage test walks all routes of the live
app and fails on a route that is in neither, so a new route cannot be added
without a decision. Design section 1.3 defines the events; routes without a
special event follow its default rule: any POST/PUT/PATCH/DELETE is
`other.change` (strict), any other GET is not logged.

Keying by path keeps the catalogue stable across method changes: the camera
probe routes accept both GET and POST, which fits this branch and PR 18 at
the same time.
"""

from dataclasses import dataclass, field

# type flags matching design section 1.3
STRICT = "strict"  # С: not logged, not executed
MILD = "mild"  # М: executed, the entry follows

# route is logged by a dedicated handler instead of the generic dependency:
# "auth" (login/logout and the /auth download check live in frigate/api/auth.py),
# "handler" (download clips and case ZIP, logged in their media handlers),
# "part5" (chat, VLM monitoring, WebSocket, MQTT)
SPECIAL_AUTH = "auth"
SPECIAL_HANDLER = "handler"
SPECIAL_PART5 = "part5"


@dataclass(frozen=True)
class ActionSpec:
    """How one route is logged.

    Attributes:
        action: Event code from design section 1.2.
        type: STRICT or MILD.
        methods: HTTP methods the spec applies to.
        camera_param: Path parameter holding the camera name, if any.
        object_param: Path parameter for object_id (event, export, user...).
        range_params: Path parameters (start, end) of a video range.
        special: None, or where the entry is written instead.
    """

    action: str
    type: str = MILD
    methods: frozenset = field(default_factory=lambda: frozenset({"GET"}))
    camera_param: str | None = None
    object_param: str | None = None
    range_params: tuple[str, str] | None = None
    special: str | None = None


def _specs(*entries: tuple[str, ActionSpec]) -> dict[tuple[str, str], ActionSpec]:
    catalogue: dict[tuple[str, str], ActionSpec] = {}
    for path, spec in entries:
        for method in spec.methods:
            catalogue[(path, method)] = spec
    return catalogue


GET = frozenset({"GET"})
GET_POST = frozenset({"GET", "POST"})
POST = frozenset({"POST"})
PUT = frozenset({"PUT"})
PATCH = frozenset({"PATCH"})
DELETE = frozenset({"DELETE"})

CATALOGUE: dict[tuple[str, str], ActionSpec] = _specs(
    # sign-in and sign-out are written inside the auth handlers
    ("/login", ActionSpec("auth.login", methods=POST, special=SPECIAL_AUTH)),
    ("/logout", ActionSpec("auth.logout", methods=GET, special=SPECIAL_AUTH)),
    # the nginx auth subrequest is logged with downloads in part 3
    ("/auth", ActionSpec("access.check", methods=GET, special=SPECIAL_AUTH)),
    # chat and VLM monitoring arrive with part 5
    ("/chat/tools", ActionSpec("chat.tools", methods=GET, special=SPECIAL_PART5)),
    (
        "/chat/completion",
        ActionSpec("chat.completion", methods=POST, special=SPECIAL_PART5),
    ),
    ("/chat/execute", ActionSpec("chat.execute", methods=POST, special=SPECIAL_PART5)),
    ("/vlm/monitor", ActionSpec("ai.watch", methods=DELETE, special=SPECIAL_PART5)),
    ("/vlm/monitor", ActionSpec("ai.watch", methods=GET_POST, special=SPECIAL_PART5)),
    # live and archive viewing, grouped by the dependency (part 4 refines)
    ("/{camera_name}", ActionSpec("view.live", camera_param="camera_name")),
    (
        "/{camera_name}/latest.{extension}",
        ActionSpec("view.live", camera_param="camera_name"),
    ),
    (
        "/{camera_name}/grid.jpg",
        ActionSpec("view.images", camera_param="camera_name"),
    ),
    (
        "/{camera_name}/recordings/{frame_time}/snapshot.{format}",
        ActionSpec("view.images", camera_param="camera_name"),
    ),
    (
        "/{camera_name}/{label}/snapshot.jpg",
        ActionSpec("view.images", camera_param="camera_name", object_param="label"),
    ),
    (
        "/{camera_name}/{label}/best.jpg",
        ActionSpec("view.images", camera_param="camera_name", object_param="label"),
    ),
    (
        "/{camera_name}/{label}/thumbnail.jpg",
        ActionSpec("view.images", camera_param="camera_name", object_param="label"),
    ),
    (
        "/events/{event_id}/snapshot.jpg",
        ActionSpec("view.images", object_param="event_id"),
    ),
    (
        "/events/{event_id}/snapshot-clean.webp",
        ActionSpec("view.images", object_param="event_id"),
    ),
    (
        "/events/{event_id}/thumbnail.{extension}",
        ActionSpec("view.images", object_param="event_id"),
    ),
    (
        "/events/{event_id}/preview.gif",
        ActionSpec("view.images", object_param="event_id"),
    ),
    (
        "/review/{event_id}/preview",
        ActionSpec("view.images", object_param="event_id"),
    ),
    (
        "/preview/{camera_name}/start/{start_ts}/end/{end_ts}",
        ActionSpec("view.images", camera_param="camera_name"),
    ),
    (
        "/preview/{camera_name}/start/{start_ts}/end/{end_ts}/frames",
        ActionSpec("view.images", camera_param="camera_name"),
    ),
    ("/preview/{file_name}/thumbnail.jpg", ActionSpec("view.images")),
    ("/preview/{file_name}/thumbnail.webp", ActionSpec("view.images")),
    (
        "/preview/{year_month}/{day}/{hour}/{camera_name}",
        ActionSpec("view.images", camera_param="camera_name"),
    ),
    (
        "/preview/{year_month}/{day}/{hour}/{camera_name}/{tz_name}",
        ActionSpec("view.images", camera_param="camera_name"),
    ),
    ("/vod/event/{event_id}", ActionSpec("view.archive", object_param="event_id")),
    (
        "/vod/clip/{camera_name}/start/{start_ts}/end/{end_ts}",
        ActionSpec(
            "view.archive",
            camera_param="camera_name",
            range_params=("start_ts", "end_ts"),
        ),
    ),
    (
        "/vod/{camera_name}/start/{start_ts}/end/{end_ts}",
        ActionSpec(
            "view.archive",
            camera_param="camera_name",
            range_params=("start_ts", "end_ts"),
        ),
    ),
    (
        "/vod/{camera_name}/{stream}/start/{start_ts}/end/{end_ts}",
        ActionSpec(
            "view.archive",
            camera_param="camera_name",
            range_params=("start_ts", "end_ts"),
        ),
    ),
    (
        "/vod/{year_month}/{day}/{hour}/{camera_name}",
        ActionSpec("view.archive", camera_param="camera_name"),
    ),
    (
        "/vod/{year_month}/{day}/{hour}/{camera_name}/{tz_name}",
        ActionSpec("view.archive", camera_param="camera_name"),
    ),
    (
        "/review/{review_id}/clip.mp4",
        ActionSpec(
            "download.clip", STRICT, object_param="review_id", special=SPECIAL_HANDLER
        ),
    ),
    (
        "/{camera_name}/start/{start_ts}/end/{end_ts}/preview.gif",
        ActionSpec(
            "view.archive",
            camera_param="camera_name",
            range_params=("start_ts", "end_ts"),
        ),
    ),
    (
        "/{camera_name}/start/{start_ts}/end/{end_ts}/preview.mp4",
        ActionSpec(
            "view.archive",
            camera_param="camera_name",
            range_params=("start_ts", "end_ts"),
        ),
    ),
    # archive motion search is analysis of footage, not a change: it stays
    # allowed when the log is down, like archive viewing
    (
        "/{camera_name}/search/motion",
        ActionSpec("view.archive", methods=POST, camera_param="camera_name"),
    ),
    (
        "/{camera_name}/search/motion/{job_id}",
        ActionSpec("view.archive", camera_param="camera_name"),
    ),
    (
        "/{camera_name}/search/motion/{job_id}/cancel",
        ActionSpec("view.archive", methods=POST, camera_param="camera_name"),
    ),
    # downloads leave the system, so they are strict
    (
        "/events/{event_id}/clip.mp4",
        ActionSpec(
            "download.clip", STRICT, object_param="event_id", special=SPECIAL_HANDLER
        ),
    ),
    (
        "/{camera_name}/start/{start_ts}/end/{end_ts}/clip.mp4",
        ActionSpec(
            "download.clip",
            STRICT,
            camera_param="camera_name",
            range_params=("start_ts", "end_ts"),
            special=SPECIAL_HANDLER,
        ),
    ),
    (
        "/{camera_name}/{label}/clip.mp4",
        ActionSpec(
            "download.clip",
            STRICT,
            camera_param="camera_name",
            object_param="label",
            special=SPECIAL_HANDLER,
        ),
    ),
    (
        "/cases/{case_id}/download",
        ActionSpec(
            "download.case", STRICT, object_param="case_id", special=SPECIAL_HANDLER
        ),
    ),
    # exports and deletions
    (
        "/export/{camera_name}/start/{start_time}/end/{end_time}",
        ActionSpec(
            "export.create",
            STRICT,
            methods=POST,
            camera_param="camera_name",
            range_params=("start_time", "end_time"),
        ),
    ),
    (
        "/export/custom/{camera_name}/start/{start_time}/end/{end_time}",
        ActionSpec(
            "export.create",
            STRICT,
            methods=POST,
            camera_param="camera_name",
            range_params=("start_time", "end_time"),
        ),
    ),
    ("/exports/batch", ActionSpec("export.create", STRICT, methods=POST)),
    (
        "/exports/delete",
        ActionSpec("export.delete", STRICT, methods=POST),
    ),
    ("/exports/reassign", ActionSpec("other.change", STRICT, methods=POST)),
    ("/events/", ActionSpec("event.delete", STRICT, methods=DELETE)),
    (
        "/events/{event_id}",
        ActionSpec("event.delete", STRICT, methods=DELETE, object_param="event_id"),
    ),
    (
        "/cases/{case_id}",
        ActionSpec("case.delete", STRICT, methods=DELETE, object_param="case_id"),
    ),
    (
        "/recordings/start/{start}/end/{end}",
        ActionSpec(
            "video.delete", STRICT, methods=DELETE, range_params=("start", "end")
        ),
    ),
    ("/reviews/delete", ActionSpec("video.delete", STRICT, methods=POST)),
    ("/media/sync", ActionSpec("media.sync", STRICT, methods=POST)),
    # camera probes, GET on this branch and POST on PR 18
    ("/ffprobe", ActionSpec("camera.probe", methods=GET_POST)),
    ("/ffprobe/snapshot", ActionSpec("camera.probe", methods=GET_POST)),
    ("/reolink/detect", ActionSpec("camera.probe", methods=GET_POST)),
    ("/onvif/probe", ActionSpec("camera.probe", methods=GET_POST)),
    ("/keyframe_analysis", ActionSpec("camera.probe", methods=GET_POST)),
    # restart must run even when the log is down, so it is mild
    ("/restart", ActionSpec("system.restart", MILD, methods=POST)),
    # settings; camera.add/camera.change are derived from cameras.* keys
    ("/config/set", ActionSpec("config.change", STRICT, methods=PUT)),
    ("/config/save", ActionSpec("config.change", STRICT, methods=POST)),
    # camera management
    (
        "/cameras/{camera_name}",
        ActionSpec("camera.delete", STRICT, methods=DELETE, camera_param="camera_name"),
    ),
    (
        "/camera/{camera_name}/set/{feature}",
        ActionSpec("camera.command", STRICT, methods=PUT, camera_param="camera_name"),
    ),
    (
        "/camera/{camera_name}/set/{feature}/{sub_command}",
        ActionSpec("camera.command", STRICT, methods=PUT, camera_param="camera_name"),
    ),
    (
        "/{camera_name}/region_grid",
        ActionSpec("other.change", STRICT, methods=DELETE, camera_param="camera_name"),
    ),
    # user management; passwords are never logged
    ("/users", ActionSpec("user.create", STRICT, methods=POST)),
    (
        "/users/{username}/role",
        ActionSpec("user.role", STRICT, methods=PUT, object_param="username"),
    ),
    (
        "/users/{username}/password",
        ActionSpec("user.password", STRICT, methods=PUT, object_param="username"),
    ),
    (
        "/users/{username}",
        ActionSpec("user.delete", STRICT, methods=DELETE, object_param="username"),
    ),
    # everything else that changes state, per the design default rule
    ("/audio/transcribe", ActionSpec("other.change", STRICT, methods=PUT)),
    ("/cases", ActionSpec("other.change", STRICT, methods=POST)),
    ("/cases/{case_id}", ActionSpec("other.change", STRICT, methods=PATCH)),
    (
        "/classification/generate_examples/object",
        ActionSpec("other.change", STRICT, methods=POST),
    ),
    (
        "/classification/generate_examples/state",
        ActionSpec("other.change", STRICT, methods=POST),
    ),
    (
        "/classification/{name}",
        ActionSpec("other.change", STRICT, methods=DELETE, object_param="name"),
    ),
    (
        "/classification/{name}/dataset/categorize",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/classification/{name}/dataset/{category}/create",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/classification/{name}/dataset/{category}/delete",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/classification/{name}/dataset/{category}/reclassify",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/classification/{name}/dataset/{old_category}/rename",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="name"),
    ),
    (
        "/classification/{name}/train",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/classification/{name}/train/delete",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    ("/debug_replay/start", ActionSpec("other.change", STRICT, methods=POST)),
    (
        "/debug_replay/start_from_export",
        ActionSpec("other.change", STRICT, methods=POST),
    ),
    ("/debug_replay/stop", ActionSpec("other.change", STRICT, methods=POST)),
    ("/description/generate", ActionSpec("other.change", STRICT, methods=POST)),
    (
        "/events/{camera_name}/{label}/create",
        ActionSpec("other.change", STRICT, methods=POST, camera_param="camera_name"),
    ),
    (
        "/events/{event_id}/attributes",
        ActionSpec("other.change", STRICT, methods=POST, object_param="event_id"),
    ),
    (
        "/events/{event_id}/description",
        ActionSpec("other.change", STRICT, methods=POST, object_param="event_id"),
    ),
    (
        "/events/{event_id}/description/regenerate",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="event_id"),
    ),
    (
        "/events/{event_id}/end",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="event_id"),
    ),
    (
        "/events/{event_id}/false_positive",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="event_id"),
    ),
    (
        "/events/{event_id}/plus",
        ActionSpec("other.change", STRICT, methods=POST, object_param="event_id"),
    ),
    (
        "/events/{event_id}/recognized_license_plate",
        ActionSpec("other.change", STRICT, methods=POST, object_param="event_id"),
    ),
    (
        "/events/{event_id}/sub_label",
        ActionSpec("other.change", STRICT, methods=POST, object_param="event_id"),
    ),
    (
        "/export/{event_id}/rename",
        ActionSpec("other.change", STRICT, methods=PATCH, object_param="event_id"),
    ),
    ("/faces/recognize", ActionSpec("other.change", STRICT, methods=POST)),
    ("/faces/reprocess", ActionSpec("other.change", STRICT, methods=POST)),
    (
        "/faces/train/{name}/classify",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/faces/{name}/create",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/faces/{name}/delete",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/faces/{name}/reclassify",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/faces/{name}/register",
        ActionSpec("other.change", STRICT, methods=POST, object_param="name"),
    ),
    (
        "/faces/{old_name}/rename",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="old_name"),
    ),
    ("/genai/probe", ActionSpec("other.change", STRICT, methods=POST)),
    (
        "/go2rtc/streams/{stream_name}",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="stream_name"),
    ),
    (
        "/go2rtc/streams/{stream_name}",
        ActionSpec("other.change", STRICT, methods=DELETE, object_param="stream_name"),
    ),
    ("/lpr/reprocess", ActionSpec("other.change", STRICT, methods=PUT)),
    ("/notices/acknowledge", ActionSpec("other.change", STRICT, methods=POST)),
    ("/notices/hidden", ActionSpec("other.change", STRICT, methods=DELETE)),
    ("/notices/mute", ActionSpec("other.change", STRICT, methods=POST)),
    ("/notices/unhide", ActionSpec("other.change", STRICT, methods=POST)),
    ("/notifications/register", ActionSpec("other.change", STRICT, methods=POST)),
    ("/plus/validate", ActionSpec("other.change", STRICT, methods=POST)),
    ("/reindex", ActionSpec("other.change", STRICT, methods=PUT)),
    (
        "/review/{review_id}/regenerate_description",
        ActionSpec("other.change", STRICT, methods=PUT, object_param="review_id"),
    ),
    (
        "/review/{review_id}/viewed",
        ActionSpec("other.change", STRICT, methods=DELETE, object_param="review_id"),
    ),
    (
        "/review/summarize/start/{start_ts}/end/{end_ts}",
        ActionSpec("other.change", STRICT, methods=POST),
    ),
    ("/reviews/viewed", ActionSpec("other.change", STRICT, methods=POST)),
    ("/trigger/embedding", ActionSpec("other.change", STRICT, methods=POST)),
    (
        "/trigger/embedding/{camera_name}/{name}",
        ActionSpec("other.change", STRICT, methods=PUT, camera_param="camera_name"),
    ),
    (
        "/trigger/embedding/{camera_name}/{name}",
        ActionSpec("other.change", STRICT, methods=DELETE, camera_param="camera_name"),
    ),
    (
        "/{camera_name}/plus/{frame_time}",
        ActionSpec("other.change", STRICT, methods=POST, camera_param="camera_name"),
    ),
)

# read-only GET routes that are not logged, each with a reason
_NO_LOG_REASONS = {
    "public info": ["/", "/version", "/config/schema.json"],
    "API documentation": [
        "/docs",
        "/docs/oauth2-redirect",
        "/openapi.json",
        "/redoc",
    ],
    "login state check": ["/auth/first_time_login"],
    "own profile read": ["/profile", "/profile/active", "/profiles"],
    "technical telemetry and logs": [
        "/metrics",
        "/stats",
        "/stats/history",
        "/logs/{service}",
    ],
    "hardware info": ["/vainfo", "/nvinfo", "/hardware/hwaccel", "/hardware/probe"],
    "reference data": [
        "/audio_labels",
        "/categorized_object_names",
        "/classification/attributes",
        "/ffmpeg/presets",
        "/genai/models",
        "/genai/roles",
        "/labels",
        "/plus/models",
        "/recognized_license_plates",
        "/sub_labels",
    ],
    "config read; contains secrets and is never logged": [
        "/config",
        "/config/raw",
        "/config/raw_paths",
    ],
    "read-only lists": [
        "/analytics/preview",
        "/cases",
        "/cases/{case_id}",
        "/debug_replay/status",
        "/event_ids",
        "/events",
        "/events/explore",
        "/events/search",
        "/events/summary",
        "/events/{event_id}",
        "/exports",
        "/exports/{export_id}",
        "/faces",
        "/go2rtc/streams",
        "/go2rtc/streams/{stream_name}",
        "/go2rtc/streams/{stream_name}/bitrate",
        "/jobs/export",
        "/jobs/export/{export_id}",
        "/media/sync/current",
        "/media/sync/status/{job_id}",
        "/notices",
        "/notices/muted_checks",
        "/notices/stats",
        "/notifications/pubkey",
        "/recordings/storage",
        "/recordings/summary",
        "/recordings/unavailable",
        "/review",
        "/review/activity/motion",
        "/review/event/{event_id}",
        "/review/{review_id}",
        "/review/summary",
        "/review_ids",
        "/timeline",
        "/timeline/hourly",
        "/triggers/status/{camera_name}",
        "/users",
        "/classification/{name}/dataset",
        "/classification/{name}/train",
    ],
    "camera state reads": [
        "/{camera_name}/ptz/info",
        "/{camera_name}/recordings",
        "/{camera_name}/recordings/coverage",
        "/{camera_name}/recordings/summary",
    ],
}

NO_LOG: dict[str, str] = {}
for reason, paths in _NO_LOG_REASONS.items():
    for path in paths:
        NO_LOG[path] = reason

#: routes a HEAD request may map to when the GET route is catalogued
_HEAD_EQUIVALENTS = ("/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc")


def lookup(method: str, path: str) -> ActionSpec | None:
    """Return the catalogue spec for a route, None when it must not be logged.

    Raises KeyError when the route is in neither the catalogue nor the no-log
    list, which the coverage test turns into a failure.
    """
    if method == "HEAD" and path in _HEAD_EQUIVALENTS:
        method = "GET"

    if path in NO_LOG and method == "GET":
        return None

    spec = CATALOGUE.get((path, method))
    if spec is not None:
        return spec

    raise KeyError(f"{method} {path} is neither catalogued nor explicitly not logged")
