import asyncio
import logging
import re
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from joserfc.jwk import OctKey
from playhouse.sqliteq import SqliteQueueDatabase
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette_context import middleware, plugins
from starlette_context.plugins import Plugin

from frigate.action_log import ActionLog, ActionLogUnavailable
from frigate.action_log.api import (
    action_log_dependency,
    action_log_middleware_hook,
    flush_failed_logins,
    get_remote_addr,
    get_view_recorder,
    log_failed_login,
    mark_denied,
    setup_action_log,
)
from frigate.api import (
    action_log as action_log_api,
)
from frigate.api import (
    analytics,
    auth,
    camera,
    chat,
    classification,
    debug_replay,
    event,
    export,
    hardware,
    media,
    motion_search,
    notices,
    notification,
    preview,
    record,
    review,
)
from frigate.api import app as main_app
from frigate.api.auth import get_jwt_secret, limiter, require_admin_by_default
from frigate.api.revoked_sessions import RevokedSessionsFile
from frigate.comms.dispatcher import Dispatcher
from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
)
from frigate.config import FrigateConfig
from frigate.config.camera.updater import CameraConfigUpdatePublisher
from frigate.config.holder import ConfigHolder
from frigate.config.profile_manager import ProfileManager
from frigate.const import PRODUCT_NAME
from frigate.debug_replay import DebugReplayManager, debug_replay_auto_stop_watchdog
from frigate.embeddings import EmbeddingsContext
from frigate.genai import GenAIClientManager
from frigate.notices.registry import NoticeRegistry
from frigate.ptz.onvif import OnvifController
from frigate.stats.emitter import StatsEmitter
from frigate.storage import StorageMaintainer

logger = logging.getLogger(__name__)


def check_csrf(request: Request) -> bool:
    if request.method in ["GET", "HEAD", "OPTIONS", "TRACE"]:
        return True
    if "origin" in request.headers and "x-csrf-token" not in request.headers:
        return False

    return True


# Used to retrieve the remote-user header: https://starlette-context.readthedocs.io/en/latest/plugins.html#easy-mode
class RemoteUserPlugin(Plugin):
    key = "Remote-User"


def _login_rate_limited(request: Request, exc: RateLimitExceeded) -> Response:
    """Answer 429 for the optional limit from the settings, and record it.

    The limit works before the handler, which records all other refusals.
    """
    if request.scope["route"].path == "/login":
        log_failed_login(request.app, get_remote_addr(request), None, "rate_limited")
    else:
        # a password change, already in the log with its start entry
        mark_denied(request)
    return _rate_limit_exceeded_handler(request, exc)


def create_fastapi_app(
    frigate_config: FrigateConfig,
    database: SqliteQueueDatabase,
    embeddings: EmbeddingsContext | None,
    detected_frames_processor,
    storage_maintainer: StorageMaintainer,
    onvif: OnvifController,
    stats_emitter: StatsEmitter,
    event_metadata_updater: EventMetadataPublisher,
    config_publisher: CameraConfigUpdatePublisher,
    replay_manager: DebugReplayManager,
    dispatcher: Dispatcher | None = None,
    profile_manager: ProfileManager | None = None,
    enforce_default_admin: bool = True,
    config_holder: ConfigHolder | None = None,
    notice_registry: NoticeRegistry | None = None,
    action_log: ActionLog | ActionLogUnavailable | None = None,
    revoked_sessions_file: RevokedSessionsFile | None = None,
):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("FastAPI started")
        asyncio.create_task(
            debug_replay_auto_stop_watchdog(
                replay_manager, lambda: app.frigate_config, config_publisher
            )
        )
        yield
        await flush_failed_logins(app, everything=True)
        # the archive groups get their `finish`
        await asyncio.to_thread(get_view_recorder(app).close)

    logger.info("Starting FastAPI app")
    admin_check = require_admin_by_default()

    async def check_rights(request: Request) -> None:
        if enforce_default_admin:
            await admin_check(request)
        await auth.check_route_rights(request)

    app = FastAPI(
        title=PRODUCT_NAME,
        debug=False,
        lifespan=lifespan,
        swagger_ui_parameters={"apisSorter": "alpha", "operationsSorter": "alpha"},
        dependencies=(
            [Depends(action_log_dependency), Depends(admin_check)]
            if enforce_default_admin
            else [Depends(action_log_dependency)]
        ),
    )
    setup_action_log(
        app,
        action_log if action_log is not None else ActionLogUnavailable(),
        check_rights,
    )

    # update the request_address with the x-forwarded-for header from nginx
    # https://starlette-context.readthedocs.io/en/latest/plugins.html#forwarded-for
    app.add_middleware(
        middleware.ContextMiddleware,
        plugins=(plugins.ForwardedForPlugin(),),
    )

    # Middleware to connect to DB before and close connection after request
    # https://github.com/fastapi/full-stack-fastapi-template/issues/224#issuecomment-737423886
    # https://fastapi.tiangolo.com/tutorial/middleware/#before-and-after-the-response
    @app.middleware("http")
    async def frigate_middleware(request: Request, call_next):
        # Before request
        if not check_csrf(request):
            return JSONResponse(
                content={"success": False, "message": "Missing CSRF header"},
                status_code=401,
            )

        if database.is_closed():
            database.connect()

        try:
            response = await call_next(request)
        except Exception:
            # a handler that raised still gets its finish entry with result
            # error before the exception travels on
            try:
                await action_log_middleware_hook(request, 500)
            except Exception:  # noqa: BLE001
                logger.exception("Action log hook failed on the exception path")
            raise

        await action_log_middleware_hook(request, response.status_code)

        # After request https://stackoverflow.com/a/75487519
        if not database.is_closed():
            database.close()
        return response

    # Rate limiter (used for login endpoint)
    if frigate_config.auth.failed_login_rate_limit is None:
        limiter.enabled = False
    else:
        auth.rateLimiter.set_limit(frigate_config.auth.failed_login_rate_limit)

    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _login_rate_limited)
    app.add_middleware(SlowAPIMiddleware)

    # Routes
    # Order of include_router matters: https://fastapi.tiangolo.com/tutorial/path-params/#order-matters
    app.include_router(action_log_api.router)
    app.include_router(analytics.router)
    app.include_router(auth.router)
    app.include_router(camera.router)
    app.include_router(chat.router)
    app.include_router(classification.router)
    app.include_router(review.router)
    app.include_router(main_app.router)
    app.include_router(preview.router)
    app.include_router(notification.router)
    app.include_router(export.router)
    app.include_router(hardware.router)
    app.include_router(notices.router)
    app.include_router(event.router)
    app.include_router(media.router)
    app.include_router(motion_search.router)
    app.include_router(record.router)
    app.include_router(debug_replay.router)
    # App Properties
    app.frigate_config = frigate_config
    # snapshot the port nginx bound at startup, the live config can be swapped
    app.auth_internal_port = frigate_config.networking.listen.internal_port
    app.genai_manager = GenAIClientManager(frigate_config)
    app.embeddings = embeddings
    app.detected_frames_processor = detected_frames_processor
    app.storage_maintainer = storage_maintainer
    app.camera_error_image = None
    app.onvif = onvif
    app.stats_emitter = stats_emitter
    app.notice_registry = notice_registry
    app.event_metadata_updater = event_metadata_updater
    app.config_publisher = config_publisher
    app.replay_manager = replay_manager
    app.dispatcher = dispatcher
    app.profile_manager = profile_manager
    app.config_holder = config_holder

    if frigate_config.auth.enabled:
        secret = get_jwt_secret()
        key_bytes = None
        if isinstance(secret, str):
            # If the secret looks like hex (e.g., generated by secrets.token_hex), use raw bytes
            if len(secret) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", secret or ""):
                try:
                    key_bytes = bytes.fromhex(secret)
                except ValueError:
                    key_bytes = secret.encode("utf-8")
            else:
                key_bytes = secret.encode("utf-8")
        elif isinstance(secret, (bytes, bytearray)):
            key_bytes = bytes(secret)
        else:
            key_bytes = str(secret).encode("utf-8")

        app.jwt_token = OctKey.import_key(key_bytes)
        # raw bytes of the same secret, used to sign the "known device" cookie
        app.jwt_secret_bytes = key_bytes
        app.user_sessions = auth.load_user_sessions()
        app.auth_started_at = int(time.time())
        app.revoked_sessions = auth.load_revoked_sessions(revoked_sessions_file)
    else:
        app.jwt_token = None
        app.jwt_secret_bytes = None
        app.user_sessions = {}
        app.revoked_sessions = {}

    app.revoked_sessions_file = revoked_sessions_file

    # Always-on throttle for failed logins and current-password checks.
    app.login_throttle = auth.LoginThrottle()

    return app
