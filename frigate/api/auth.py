"""Auth apis."""

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

import requests
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from joserfc import jwt
from peewee import DoesNotExist, OperationalError
from slowapi import Limiter

from frigate.action_log.api import (
    get_remote_addr,
    log_auth_event,
    log_failed_login,
    log_nameless_logout,
    mark_denied,
    set_finish_details,
)
from frigate.action_log.media_auth import log_media_denial, log_media_request
from frigate.api.defs.request.app_body import (
    AppPostLoginBody,
    AppPostUsersBody,
    AppPutPasswordBody,
    AppPutRoleBody,
)
from frigate.api.defs.tags import Tags
from frigate.api.media_auth import (
    check_camera_access,
    deny_response_for_media_uri,
    is_role_restricted,
    normalize_request_path,
    split_request_uri,
)
from frigate.api.revoked_sessions import RevokedSessionsFile
from frigate.config import AuthConfig, ProxyConfig
from frigate.const import (
    CONFIG_DIR,
    JWT_SECRET_ENV_VAR,
    PASSWORD_HASH_ALGORITHM,
    REPLAY_CAMERA_PREFIX,
)
from frigate.models import RevokedToken, User
from frigate.notices import raise_notice
from frigate.util.live_streams import is_transcode_stream_name
from frigate.util.origin import origin_allowed

logger = logging.getLogger(__name__)

# In-memory cache to track which clients we've logged for an anonymous access event.
# Keyed by a hashed value combining remote address + user-agent. The value is
# an expiration timestamp (float).
FIRST_LOAD_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
_first_load_seen: dict[str, float] = {}


# the checks made by the factories below, which need only the request
_rights_checkers: set[Callable] = set()


def _rights_checker(checker: Callable) -> Callable:
    _rights_checkers.add(checker)
    return checker


async def check_route_rights(request: Request) -> None:
    """Run the rights checks of the matched route before its handler.

    The action log calls this ahead of everything else, so a caller without
    rights is refused as such even while the log is unavailable. The route
    runs the same checks again as its own dependencies.

    Raises:
        HTTPException: The caller may not use the route.
    """
    overrides = request.app.dependency_overrides

    for dependency in request.scope["route"].dependencies:
        check = dependency.dependency
        if check in overrides:
            continue
        if check in _rights_checkers:
            await check(request)
        elif check is require_camera_access:
            await require_camera_access(
                request.path_params.get("camera_name"), request=request
            )


def require_admin_by_default():
    """
    Global admin requirement dependency for all endpoints by default.

    This is set as the default dependency on the FastAPI app to ensure all
    endpoints require admin access unless explicitly overridden with
    allow_public(), allow_any_authenticated(), or require_role().

    Internal port always has admin role set by the /auth endpoint,
    so this check passes automatically for internal requests.

    Certain paths are exempted from the global admin check because they must
    be accessible before authentication (login, auth) or they have their own
    route-level authorization dependencies that handle access control.
    """
    # Paths that have route-level auth dependencies and should bypass global admin check
    # These paths still have authorization - it's handled by their route-level dependencies
    EXEMPT_PATHS = {
        # Public auth endpoints (allow_public)
        "/auth",
        "/auth/first_time_login",
        "/login",
        "/logout",
        # Authenticated user endpoints (allow_any_authenticated)
        "/profile",
        "/profiles",
        # Public info endpoints (allow_public)
        "/",
        "/version",
        "/config/schema.json",
        # Admin endpoints that enforce require_role on the route
        "/metrics",
        "/stats/history",
        # Authenticated user endpoints (allow_any_authenticated)
        "/stats",
        "/config",
        "/vainfo",
        "/nvinfo",
        "/labels",
        "/sub_labels",
        "/categorized_object_names",
        "/plus/models",
        "/recognized_license_plates",
        "/classification/attributes",
        "/timeline",
        "/timeline/hourly",
        "/recordings/storage",
        "/recordings/summary",
        "/recordings/unavailable",
        "/go2rtc/streams",
        "/event_ids",
        "/events",
        "/cases",
        "/exports",
        "/jobs/export",
    }

    # Path prefixes that should be exempt (for paths with parameters)
    EXEMPT_PREFIXES = (
        "/logs/",  # /logs/{service}
        "/review",  # /review, /review/{id}, /review/summary, /review_ids, etc.
        "/reviews/",  # /reviews/viewed, /reviews/delete
        "/events/",  # /events/{id}/thumbnail, /events/summary, etc. (camera-scoped)
        "/export/",  # /export/{camera}/start/..., /export/{id}/rename, /export/{id}
        "/go2rtc/streams/",  # /go2rtc/streams/{camera}
        "/users/",  # /users/{username}/password (has own auth)
        "/preview/",  # /preview/{file}/thumbnail.jpg
        "/cases/",  # /cases/{case_id}
        "/exports/",  # /exports/{export_id}
        "/jobs/export/",  # /jobs/export/{export_id}
        "/vod/",  # /vod/{camera_name}/...
        "/notifications/",  # /notifications/pubkey, /notifications/register
    )

    async def admin_checker(request: Request):
        path = request.url.path

        # Check exact path matches
        if path in EXEMPT_PATHS:
            return

        # Check prefix matches for parameterized paths
        if path.startswith(EXEMPT_PREFIXES):
            return

        # Camera routes enforce per-camera access via route-level dependencies
        # (e.g. require_camera_access). Match on the route template, not the raw
        # path, so a camera named like another namespace (e.g. "faces") can't
        # waive the admin check for that namespace's routes.
        route = request.scope.get("route")
        if (
            route is not None
            and route.path.startswith("/{camera_name}")
            and request.path_params.get("camera_name")
            in request.app.frigate_config.cameras
        ):
            return

        # For all other paths, require admin role
        # Internal port requests have admin role set automatically
        role = request.headers.get("remote-role")
        if role == "admin":
            return

        raise HTTPException(
            status_code=403,
            detail="Access denied. A user with the admin role is required.",
        )

    return admin_checker


def _is_authenticated(request: Request) -> bool:
    """
    Helper to determine if a request is from an authenticated user.

    Returns True if the request has a valid authenticated user (not anonymous).
    Internal port requests are considered anonymous despite having admin role.
    """
    username = request.headers.get("remote-user")
    return username is not None and username != "anonymous"


def allow_public():
    """
    Override dependency to allow unauthenticated access to an endpoint.

    Use this for endpoints that should be publicly accessible without
    authentication, such as login page, health checks, or pre-auth info.

    Example:
        @router.get("/public-endpoint", dependencies=[Depends(allow_public())])
    """

    @_rights_checker
    async def public_checker(request: Request):
        return  # Always allow

    return public_checker


def allow_any_authenticated():
    """
    Override dependency to allow any request that passed through the /auth endpoint.

    Allows:
    - Port 5000 internal requests (remote-user: "anonymous", remote-role: "admin")
    - Authenticated users with JWT tokens (remote-user: username)
    - Unauthenticated requests when auth is disabled (remote-user: "viewer")

    Rejects:
    - Requests with no remote-user header (did not pass through /auth endpoint)
    - External port requests with anonymous user (auth disabled, no proxy auth)

    Example:
        @router.get("/authenticated-endpoint", dependencies=[Depends(allow_any_authenticated())])
    """

    @_rights_checker
    async def auth_checker(request: Request):
        # Ensure a remote-user has been set by the /auth endpoint
        username = request.headers.get("remote-user")

        # Internal port requests have admin role and should be allowed
        role = request.headers.get("remote-role")

        if role != "admin":
            if username is None or not _is_authenticated(request):
                raise HTTPException(status_code=401, detail="Authentication required")

        return

    return auth_checker


router = APIRouter(tags=[Tags.auth])


@router.get("/auth/first_time_login", dependencies=[Depends(allow_public())])
def first_time_login(request: Request):
    """Return whether the admin first-time login help flag is set in config.

    This endpoint is intentionally unauthenticated so the login page can
    query it before a user is authenticated.
    """
    auth_config = request.app.frigate_config.auth

    return JSONResponse(
        content={
            "admin_first_time_login": auth_config.admin_first_time_login
            or auth_config.reset_admin_password
        }
    )


class RateLimiter:
    _limit = ""

    def set_limit(self, limit: str):
        self._limit = limit

    def get_limit(self) -> str:
        return self._limit


rateLimiter = RateLimiter()

# a failed login this long after the user's previous one opens a new burst
FAILED_LOGIN_BURST_GAP_S = 300

# the username comes from the request, so it is cut before it reaches a notice
MAX_NOTICE_USERNAME = 64

# unknown usernames are unbounded, so past this many open bursts a new one only
# reaches the log
MAX_OPEN_BURSTS = 100


class FailedLoginTracker:
    """Groups each user's failed logins into bursts, one notice per burst."""

    def __init__(self) -> None:
        self._lock = threading.Lock()

        # user -> (burst start, last attempt), stalest attempt first
        self._bursts: dict[str, tuple[int, float]] = {}

    def record(self, user: str, now: float, *, known: bool = False) -> None:
        """Count a failed login toward the user's open burst, or open a new one.

        Once MAX_OPEN_BURSTS are open, only a known user opens another.
        """
        user = user[:MAX_NOTICE_USERNAME]

        with self._lock:
            # bursts that went quiet are over
            while self._bursts:
                stalest = next(iter(self._bursts))

                if now - self._bursts[stalest][1] < FAILED_LOGIN_BURST_GAP_S:
                    break

                del self._bursts[stalest]

            if (
                not known
                and user not in self._bursts
                and len(self._bursts) >= MAX_OPEN_BURSTS
            ):
                return

            start, _ = self._bursts.pop(user, (int(now), now))
            self._bursts[user] = (start, now)

        raise_notice("failed_login", scope=f"{user}:{start}", params={"user": user})


failed_logins = FailedLoginTracker()


# Always-on protection against password guessing. An attempt takes a token from
# every bucket it belongs to BEFORE the password is checked; with any of them
# empty the password is not looked at. A device that never signed in as the user
# draws on three buckets: address and username together, the username over all
# addresses, and the address over all usernames. A known device (cookie below)
# has a bucket of its own, so others guessing cannot use up its tokens.
#
# Each limit is (burst, tokens added per minute). The steady refill bounds the
# checks per hour (burst + 60 * refill) without ever building up a longer wait:
# an empty bucket has a token again after at most a minute. The username refills
# faster than one address can drain it, so a single guesser cannot use up a
# username for devices at other addresses.
LOGIN_LIMIT_PAIR = (5, 1)
LOGIN_LIMIT_USER = (10, 2)
LOGIN_LIMIT_ADDR = (20, 4)
LOGIN_LIMIT_KNOWN = (10, 2)

# Names and addresses come from the request, so the buckets kept are capped.
# Past the cap new keys share one bucket per scope: memory stays bounded and
# filling the table does not switch the limit off.
MAX_THROTTLE_KEYS = 8192

TOO_MANY_ATTEMPTS_MESSAGE = "Too many failed attempts. Try again later."

# (scope kind, key within that kind, (burst, tokens per minute))
ThrottleScope = tuple[str, str, tuple[int, int]]


class LoginThrottle:
    """Token buckets for password checks, in memory (a restart refills them)."""

    def __init__(self, max_keys: int = MAX_THROTTLE_KEYS) -> None:
        self._lock = threading.Lock()
        self._max_keys = max_keys

        # (kind, key) -> (tokens, last update, limit)
        self._buckets: dict[tuple[str, str], tuple[float, float, tuple[int, int]]] = {}

    @staticmethod
    def _refilled(bucket: tuple[float, float, tuple[int, int]], now: float) -> float:
        tokens, updated, (burst, per_minute) = bucket
        return min(burst, tokens + (now - updated) * per_minute / 60)

    def _resolve(self, kind: str, key: str, now: float) -> tuple[str, str]:
        """Return the bucket to use, the shared one if the table is full."""
        if (kind, key) in self._buckets or len(self._buckets) < self._max_keys:
            return (kind, key)

        # a full bucket is the same as no bucket
        self._buckets = {
            k: b for k, b in self._buckets.items() if self._refilled(b, now) < b[2][0]
        }

        if len(self._buckets) < self._max_keys:
            return (kind, key)

        return (kind, "")

    def reserve(
        self, scopes: list[ThrottleScope], now: float | None = None
    ) -> list[tuple[str, str]] | None:
        """Take one token from every scope, or from none if any is empty.

        Returns:
            The buckets charged, for refund(), or None when over a limit
        """
        # monotonic, so correcting the wall clock neither blocks nor refills
        now = time.monotonic() if now is None else now

        with self._lock:
            charged: dict[tuple[str, str], tuple[float, float, tuple[int, int]]] = {}

            for kind, key, limit in scopes:
                bucket_id = self._resolve(kind, key, now)
                bucket = self._buckets.get(bucket_id, (float(limit[0]), now, limit))
                tokens = self._refilled(bucket, now)

                if tokens < 1:
                    return None

                charged[bucket_id] = (tokens - 1, now, limit)

            self._buckets.update(charged)
            return list(charged)

    def refund(self, bucket_ids: list[tuple[str, str]]) -> None:
        """Give back the tokens of an attempt whose password was right.

        Only its own tokens: emptying the counters would let anyone with an
        account of their own reset the limit for their address.
        """
        with self._lock:
            for bucket_id in bucket_ids:
                if bucket_id in self._buckets:
                    tokens, updated, limit = self._buckets[bucket_id]
                    self._buckets[bucket_id] = (
                        min(limit[0], tokens + 1),
                        updated,
                        limit,
                    )


def login_scopes(
    addr: str, username: str, device_id: str | None
) -> list[ThrottleScope]:
    """The buckets one password check draws on."""
    user = username[:MAX_NOTICE_USERNAME]

    if device_id is not None:
        return [("known", f"{device_id}|{user}", LOGIN_LIMIT_KNOWN)]

    return [
        ("pair", f"{addr}|{user}", LOGIN_LIMIT_PAIR),
        ("user", user, LOGIN_LIMIT_USER),
        ("addr", addr, LOGIN_LIMIT_ADDR),
    ]


# "known device" cookie: a signed, HttpOnly marker a browser keeps after it has
# signed in as a user. It never carries a password and never logs anyone in; it
# only moves the request onto its own throttle scope so guessing by others from
# the same address cannot starve the real user. It is bound to the user's
# current password hash, so it stops selecting that scope the moment the
# password changes.
KNOWN_DEVICE_TTL_S = 400 * 24 * 3600


def known_device_cookie_name(auth_config: AuthConfig) -> str:
    return f"{auth_config.cookie_name}_known_device"


def _known_device_binding(user: "User | None") -> str:
    # Ties the cookie to the current password: changing the password changes the
    # stored hash and so invalidates every known-device cookie for that user.
    return (user.password_hash or "") if user is not None else ""


def _sign_known_device(
    secret: bytes, username: str, device_id: str, binding: str
) -> str:
    msg = f"known-device\x00{username}\x00{device_id}\x00{binding}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def make_known_device_cookie(
    secret: bytes, username: str, device_id: str, binding: str
) -> str:
    user_b64 = base64.urlsafe_b64encode(username.encode("utf-8")).decode("ascii")
    sig = _sign_known_device(secret, username, device_id, binding)
    return f"{user_b64}.{device_id}.{sig}"


def read_known_device(
    request: Request,
    auth_config: AuthConfig,
    secret: bytes | None,
    username: str,
    binding: str,
) -> str | None:
    """Return the device id when the request carries a valid known-device cookie
    for this username bound to the current password, else None."""
    if secret is None:
        return None
    raw = request.cookies.get(known_device_cookie_name(auth_config))
    if not raw or raw.count(".") != 2:
        return None
    user_b64, device_id, sig = raw.split(".")
    if not re.fullmatch(r"[0-9a-f]{32}", device_id) or not re.fullmatch(
        r"[0-9a-f]{64}", sig
    ):
        return None
    try:
        cookie_user = base64.urlsafe_b64decode(user_b64.encode("ascii")).decode("utf-8")
    except Exception:
        return None
    if cookie_user != username:
        return None
    expected = _sign_known_device(secret, username, device_id, binding)
    if not secrets.compare_digest(sig, expected):
        return None
    return device_id


def set_known_device_cookie(
    request: Request,
    response: Response,
    username: str,
    password_hash: str,
    device_id: str | None,
) -> None:
    """Mark this browser as one that signed in, keeping its id if it has one."""
    secret = getattr(request.app, "jwt_secret_bytes", None)

    if secret is None:
        return

    response.set_cookie(
        key=known_device_cookie_name(request.app.frigate_config.auth),
        value=make_known_device_cookie(
            secret, username, device_id or secrets.token_hex(16), password_hash
        ),
        httponly=True,
        max_age=KNOWN_DEVICE_TTL_S,
        secure=is_secure_request(request),
        samesite="lax",
    )


def _throttle_addr(request: Request) -> str:
    """The client address used for throttling, IPv6 grouped by /64 so a client
    cannot cheaply change address within its own prefix."""
    addr = get_remote_addr(request)
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if ip.version == 6 and ip.ipv4_mapped is not None:
        # otherwise every IPv4 client would share ::/64
        return str(ip.ipv4_mapped)
    if ip.version == 6:
        net = ipaddress.ip_network(f"{addr}/64", strict=False)
        return f"{net.network_address}/64"
    return str(ip)


def _cleanup_first_load_seen() -> None:
    """Cleanup expired entries in the in-memory first-load cache."""
    now = time.time()
    # Build list for removal to avoid mutating dict during iteration
    expired = [k for k, exp in _first_load_seen.items() if exp <= now]
    for k in expired:
        del _first_load_seen[k]


def get_jwt_secret() -> str:
    jwt_secret = None
    # check env var
    if JWT_SECRET_ENV_VAR in os.environ:
        logger.debug(
            f"Using jwt secret from {JWT_SECRET_ENV_VAR} environment variable."
        )
        jwt_secret = os.environ.get(JWT_SECRET_ENV_VAR)
    # check docker secrets
    elif os.path.isfile(os.path.join("/run/secrets", JWT_SECRET_ENV_VAR)):
        logger.debug(f"Using jwt secret from {JWT_SECRET_ENV_VAR} docker secret file.")
        jwt_secret = (
            Path(os.path.join("/run/secrets", JWT_SECRET_ENV_VAR)).read_text().strip()
        )
    # check for the add-on options file
    elif os.path.isfile("/data/options.json"):
        with open("/data/options.json") as f:
            raw_options = f.read()
        logger.debug("Using jwt secret from Home Assistant Add-on options file.")
        options = json.loads(raw_options)
        jwt_secret = options.get("jwt_secret")

    if jwt_secret is None:
        jwt_secret_file = os.path.join(CONFIG_DIR, ".jwt_secret")
        # check .jwt_secrets file
        if not os.path.isfile(jwt_secret_file):
            logger.debug(
                "No jwt secret found. Generating one and storing in .jwt_secret file in config directory."
            )
            jwt_secret = secrets.token_hex(64)
            try:
                fd = os.open(
                    jwt_secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
                )
                with os.fdopen(fd, "w") as f:
                    f.write(str(jwt_secret))
            except Exception:
                logger.warning(
                    "Unable to write jwt token file to config directory. A new jwt token will be created at each startup."
                )
        else:
            logger.debug("Using jwt secret from .jwt_secret file in config directory.")
            with open(jwt_secret_file) as f:
                try:
                    jwt_secret = f.readline().strip()
                except Exception:
                    logger.warning(
                        "Unable to read jwt token from .jwt_secret file in config directory. A new jwt token will be created at each startup."
                    )
                    jwt_secret = secrets.token_hex(64)

    if len(jwt_secret) < 64:
        logger.warning("JWT Secret is recommended to be 64 characters or more")

    return jwt_secret


def hash_password(password: str, salt=None, iterations=600000):
    if salt is None:
        salt = secrets.token_hex(16)
    assert salt and isinstance(salt, str) and "$" not in salt
    assert isinstance(password, str)
    pw_hash = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
    )
    b64_hash = base64.b64encode(pw_hash).decode("ascii").strip()
    return "{}${}${}${}".format(PASSWORD_HASH_ALGORITHM, iterations, salt, b64_hash)


def verify_password(password, password_hash):
    if (password_hash or "").count("$") != 3:
        return False
    algorithm, iterations, salt, b64_hash = password_hash.split("$", 3)
    iterations = int(iterations)
    assert algorithm == PASSWORD_HASH_ALGORITHM
    compare_hash = hash_password(password, salt, iterations)
    return secrets.compare_digest(password_hash, compare_hash)


MIN_PASSWORD_LENGTH = 12

# Names that must not appear inside a password. The product names are always
# rejected; the account's own username is added per call.
FORBIDDEN_PASSWORD_WORDS = ("frigate", "palantirmk", "palantirtmk")

# A small offline list of weak passwords to refuse even when they meet the
# length rule. Kept short on purpose: the length rule and the trivial-pattern
# check below already remove most weak choices, and NIST advises screening
# against a list of known-bad values rather than imposing composition rules
# (https://pages.nist.gov/800-63-3/sp800-63b.html). All entries are lowercase.
COMMON_PASSWORDS = frozenset(
    {
        "password",
        "password1",
        "password12",
        "password123",
        "password1234",
        "passwordpassword",
        "passw0rd",
        "passw0rd123",
        "administrator",
        "admin123456",
        "adminadmin",
        "letmein12345",
        "iloveyou1234",
        "welcome12345",
        "welcome123456",
        "changeme1234",
        "changemenow",
        "qwertyuiop12",
        "qwerty123456",
        "1qaz2wsx3edc",
        "zaq12wsxcde3",
        "123456789012",
        "1234567890123",
        "0123456789012",
        "111111111111",
        "000000000000",
        "monkey123456",
        "football12345",
        "baseball12345",
        "dragon123456",
        "superman1234",
        "trustno1trust",
        "whatever12345",
        "sunshine12345",
        "princess12345",
        "camera123456",
        "security12345",
        "frigatefrigate",
    }
)


def _is_trivial_password(password: str) -> bool:
    """Reject a single repeated character or a straight run of characters."""
    if len(set(password)) == 1:
        return True

    codes = [ord(c) for c in password]
    ascending = all(b - a == 1 for a, b in zip(codes, codes[1:]))
    descending = all(a - b == 1 for a, b in zip(codes, codes[1:]))
    return ascending or descending


def validate_password_strength(
    password: str, username: str | None = None
) -> tuple[bool, str | None]:
    """
    Validate password strength at the time a password is set.

    Returns a tuple of (is_valid, error_message). The check runs only when a
    password is created or changed, so passwords set before these rules were
    added keep working for login.

    Longer passwords are harder to crack than shorter complex ones.
    https://pages.nist.gov/800-63-3/sp800-63b.html
    """
    if not password:
        return False, "Password cannot be empty"

    if len(password) < MIN_PASSWORD_LENGTH:
        return (
            False,
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long",
        )

    lowered = password.lower()

    if lowered in COMMON_PASSWORDS:
        return False, "Password is too common; choose a less predictable password"

    if _is_trivial_password(password):
        return False, "Password is too simple; choose a less predictable password"

    for word in FORBIDDEN_PASSWORD_WORDS:
        if word in lowered:
            return False, "Password must not contain the product name"

    if username and len(username) >= 3 and username.lower() in lowered:
        return False, "Password must not contain the username"

    return True, None


def create_encoded_jwt(user, role, expiration, secret, sid=None, session_start=None):
    """Encode a session JWT.

    Every token carries a random session id (``sid``) so a single session can
    be signed out server-side, and the session start time (``sst``) so an
    absolute maximum lifetime can be enforced that refreshing cannot exceed.
    A refresh passes the existing ``sid``/``session_start`` through; a brand
    new session leaves them unset and gets fresh values.
    """
    if sid is None:
        sid = secrets.token_hex(16)
    if session_start is None:
        session_start = int(time.time())
    return jwt.encode(
        {"alg": "HS256"},
        {
            "sub": user,
            "role": role,
            "exp": expiration,
            "iat": int(time.time()),
            "sid": sid,
            "sst": int(session_start),
        },
        secret,
    )


# A sign-out is kept at least this long after the session began, also when the
# settings now allow less: copies may have been issued under longer limits,
# and those may come back.
MIN_REVOCATION_S = 30 * 24 * 3600


def load_revoked_sessions(file: RevokedSessionsFile | None = None) -> dict[str, int]:
    """Load the signed-out session ids, pruning those no token can use now.

    The file also knows the sign-outs that the database could not store
    because the disk was full. They are added to the database here.
    """
    now = int(time.time())
    revoked = file.open() if file is not None else {}
    try:
        RevokedToken.delete().where(RevokedToken.expires_at <= now).execute()
        stored = {row.sid: row.expires_at for row in RevokedToken.select()}
        for sid, ends_at in revoked.items():
            if stored.get(sid, 0) < ends_at:
                RevokedToken.insert(
                    sid=sid, expires_at=ends_at
                ).on_conflict_replace().execute()
        for sid, ends_at in stored.items():
            revoked[sid] = max(ends_at, revoked.get(sid, 0))
    except Exception as e:
        logger.warning("Could not load revoked sessions: %s", e)
    return revoked


def _revocation_end(auth_config: AuthConfig, claims: dict, now: int) -> int:
    """When the last token of a session is dead, whichever copy it is.

    A refresh keeps the session id and moves ``exp``, so a copied cookie can
    outlive the token that signs out. No refresh goes past the maximum
    lifetime. The end is fixed at sign-out, so changing the settings later
    does not shorten it.
    """
    session_start = int(claims.get("sst") or now)
    return max(
        session_start + max(auth_config.session_max_length, MIN_REVOCATION_S),
        # a copy refreshed just now, if the maximum has been lowered since
        now + auth_config.session_length,
        int(claims.get("exp", 0)),
    )


def revoke_session(request: Request, claims: dict) -> None:
    """Sign out the session of a token with a valid signature.

    The token itself may have expired: a refreshed copy can still be alive.

    Kept both in memory (checked on every /auth) and in the database (so it
    survives a restart), one entry per session. Entries that ended are pruned
    on every write, so both stay bounded by the sign-outs within one maximum
    session lifetime. A small file of fixed size has it as well, for a disk
    that is too full for the database.
    """
    sid = claims.get("sid")
    if not sid:
        # from before session ids, see _is_legacy_session
        return

    now = int(time.time())
    revoked = getattr(request.app, "revoked_sessions", None)
    if revoked is None:
        revoked = request.app.revoked_sessions = {}

    ends_at = max(
        _revocation_end(request.app.frigate_config.auth, claims, now),
        revoked.get(sid, 0),
    )
    revoked[sid] = ends_at
    for stale in [s for s, end in revoked.items() if end <= now]:
        revoked.pop(stale, None)

    file: RevokedSessionsFile | None = getattr(
        request.app, "revoked_sessions_file", None
    )
    if file is not None:
        file.add(sid, ends_at)

    try:
        RevokedToken.delete().where(RevokedToken.expires_at <= now).execute()
        RevokedToken.insert(sid=sid, expires_at=ends_at).on_conflict_replace().execute()
    except Exception as e:
        logger.warning("Could not persist revoked session: %s", e)


DISK_FULL_MESSAGE = (
    "The disk is full, nothing was changed. Free some space and try again"
)
NOT_SAVED_MESSAGE = "The database cannot be written, nothing was changed"


def _save_user(write: Callable[[], object]) -> None:
    """Write one change of a user, or refuse the request with a plain message.

    The write is one statement, which the database stores as a whole or not at
    all, and it waits for the result. So nothing is reported as done and lost.
    """
    try:
        write()
    except OperationalError as err:
        logger.error("Unable to store the change of a user: %s", err)
        message = DISK_FULL_MESSAGE if "full" in str(err) else NOT_SAVED_MESSAGE
        raise HTTPException(status_code=503, detail=message) from err


def _user_session(user: User) -> tuple[str, int | None]:
    changed_at = user.password_changed_at

    # floored like iat, so a login in the same second as the change stays valid
    return user.role, int(changed_at.timestamp()) if changed_at else None


def load_user_sessions() -> dict[str, tuple[str, int | None]]:
    """Map each username to its role and password change time for /auth."""
    return {user.username: _user_session(user) for user in User.select()}


def refresh_user_session(request: Request, username: str) -> None:
    """Sync the /auth session map after a user is created, changed or deleted."""
    user = User.get_or_none(User.username == username)
    if user is None:
        request.app.user_sessions.pop(username, None)
    else:
        request.app.user_sessions[username] = _user_session(user)


def _is_legacy_session(claims: dict) -> bool:
    """Whether a token is from before session ids and start times.

    Such tokens stay valid until their own ``exp`` (at most one session
    length), but cannot be signed out server-side or capped. A refresh
    upgrades them to a tracked session with a fresh ``sid``/``sst``.
    """
    return claims.get("sid") is None or claims.get("sst") is None


def _session_refusal(request: Request, claims: dict) -> str | None:
    """Why a token with a valid signature is no session any more, or None.

    The one rule for /auth and for the name of a sign-out in the action log.
    """
    if "sub" not in claims or "exp" not in claims:
        return "user or expiry not set"

    session = request.app.user_sessions.get(claims["sub"])
    if session is None:
        return "user no longer exists"

    role, password_changed_at = session
    if (
        password_changed_at is not None
        and int(claims.get("iat", 0)) < password_changed_at
    ):
        return "issued before password change"

    now = int(time.time())
    if int(claims["exp"]) <= now:
        return "expired"

    auth_config: AuthConfig = request.app.frigate_config.auth
    if not _is_legacy_session(claims):
        if claims["sid"] in getattr(request.app, "revoked_sessions", {}):
            return "signed out"
        # absolute maximum lifetime since the user first signed in
        if now >= int(claims["sst"]) + auth_config.session_max_length:
            return "maximum lifetime reached"

    if role not in auth_config.roles:
        return "role is not in the config"

    return None


def is_secure_request(request: Request) -> bool:
    """Check the cookie setting and nginx's forwarded scheme for HTTPS."""
    # nginx sets X-Forwarded-Proto to its own scheme, replacing any client value
    return (
        request.app.frigate_config.auth.cookie_secure
        or request.headers.get("x-forwarded-proto") == "https"
    )


def set_jwt_cookie(response: Response, cookie_name, encoded_jwt, max_age, secure):
    # Starlette sets SameSite=Lax by default. The cookie is still sent to
    # same-site iframes (e.g. Home Assistant on the same host or domain), but
    # not to cross-site ones. CSRF is also mitigated by requiring a custom
    # X-CSRF-TOKEN header, which cross-origin pages cannot set without a CORS
    # preflight that Frigate never grants (see check_csrf in api/fastapi_app.py).
    response.set_cookie(
        key=cookie_name,
        value=encoded_jwt,
        httponly=True,
        max_age=max_age,
        secure=secure,
    )


async def get_current_user(request: Request):
    username = request.headers.get("remote-user")
    role = request.headers.get("remote-role")

    if not username or not role:
        return JSONResponse(
            content={"message": "No authorization headers."}, status_code=401
        )

    return {"username": username, "role": role}


def require_role(required_roles: list[str]):
    @_rights_checker
    async def role_checker(request: Request):
        proxy_config: ProxyConfig = request.app.frigate_config.proxy
        config_roles = list(request.app.frigate_config.auth.roles.keys())

        # Get role from header (could be comma-separated)
        role_header = request.headers.get("remote-role")
        roles = (
            [r.strip() for r in role_header.split(proxy_config.separator)]
            if role_header
            else []
        )

        # Check if we have any roles
        if not roles:
            raise HTTPException(status_code=403, detail="Role not provided")

        # enforce config roles
        valid_roles = [r for r in roles if r in config_roles]
        if not valid_roles:
            raise HTTPException(
                status_code=403,
                detail=f"No valid roles found in {roles}. Required: {', '.join(required_roles)}. Available: {', '.join(config_roles)}",
            )

        if not any(role in required_roles for role in valid_roles):
            raise HTTPException(
                status_code=403,
                detail=f"Role {', '.join(valid_roles)} not authorized. Required: {', '.join(required_roles)}",
            )

        return next(
            (role for role in valid_roles if role in required_roles), valid_roles[0]
        )

    return role_checker


def resolve_role(
    headers: dict, proxy_config: ProxyConfig, config_roles: set[str]
) -> str:
    """
    Determine the effective role for a request based on proxy headers and configuration.

    Order of resolution:
            1. If a role header is defined in proxy_config.header_map.role:
                 - If a role_map is configured, treat the header as group claims
                     (split by proxy_config.separator) and map to roles.
                     Admin matches short-circuit to admin.
                 - If no role_map is configured, treat the header as role names directly.
      2. If no valid role is found, return proxy_config.default_role if it's valid in config_roles, else 'none'.
         The literal value 'none' means access should be denied.
      A role_map match whose mapped roles no longer exist in config_roles also resolves to 'none'.

    Args:
        headers (dict): Incoming request headers (case-insensitive).
        proxy_config (ProxyConfig): Proxy configuration.
        config_roles (set[str]): Set of valid roles from config.

    Returns:
        str: Resolved role (one of config_roles or validated default).
    """
    default_role = proxy_config.default_role
    role_header = proxy_config.header_map.role

    # Role names match case-insensitively, as header values are lowercased.
    # "none" is the deny sentinel; an unknown or missing default also denies,
    # since falling back to viewer would grant every camera.
    roles_by_name = {r.lower(): r for r in config_roles}
    validated_default = roles_by_name.get((default_role or "").lower(), "none")

    if not role_header:
        logger.debug(
            "No role header configured in proxy_config.header_map. Returning validated default role '%s'.",
            validated_default,
        )
        return validated_default

    raw_value = headers.get(role_header, "")
    logger.debug("Raw role header value from '%s': %r", role_header, raw_value)

    if not raw_value:
        logger.debug(
            "Role header missing or empty. Returning validated default role '%s'.",
            validated_default,
        )
        return validated_default

    # role_map configured, treat header as group claims
    if proxy_config.header_map.role_map:
        groups = [
            g.strip() for g in raw_value.split(proxy_config.separator) if g.strip()
        ]
        logger.debug("Parsed groups from role header: %s", groups)

        matched_roles = {
            role_name.lower()
            for role_name, required_groups in proxy_config.header_map.role_map.items()
            if any(group in groups for group in required_groups)
        }
        logger.debug("Matched roles from role_map: %s", matched_roles)

        # If admin matches, prioritize it to avoid accidental downgrade when
        # users belong to both admin and lower-privilege groups.
        if "admin" in matched_roles and "admin" in config_roles:
            logger.debug("Resolved role (with role_map) to 'admin'.")
            return "admin"

        # A mapped role that was deleted or renamed denies rather than
        # widening to the default role
        if matched_roles:
            resolved = next(
                (r for r in config_roles if r.lower() in matched_roles), "none"
            )
            logger.debug("Resolved role (with role_map) to '%s'.", resolved)
            return resolved

        logger.debug(
            "No role_map match for groups '%s'. Using validated default role '%s'.",
            raw_value,
            validated_default,
        )
        return validated_default

    # no role_map, treat as role names directly
    roles_from_header = [
        r.strip().lower() for r in raw_value.split(proxy_config.separator) if r.strip()
    ]
    logger.debug("Parsed roles directly from header: %s", roles_from_header)

    resolved = next(
        (r for r in config_roles if r.lower() in roles_from_header),
        validated_default,
    )
    if resolved == validated_default and roles_from_header:
        logger.debug(
            "Provided proxy role header values '%s' did not contain a valid role. Using validated default role '%s'.",
            raw_value,
            validated_default,
        )
    else:
        logger.debug("Resolved role (direct header) to '%s'.", resolved)

    return resolved


# Endpoints


def _check_media_request(
    request: Request, *, actor_kind: str, actor: str | None, role: str | None
) -> int | None:
    """Check and log a request for a file or live video that nginx serves.

    Returns the status to refuse with, None when nginx may go on. Runs before
    nginx sends a byte, so a download that cannot be logged is refused.
    """
    original_url = request.headers.get("x-original-url")
    # the internal port has no role and may see every camera
    deny_status = (
        deny_response_for_media_uri(original_url, role, request.app.frigate_config)
        if actor_kind == "user"
        else None
    )
    if deny_status is None:
        # go2rtc runs the producer an unknown src describes for any caller
        deny_status = deny_response_for_go2rtc_stream(original_url, role, request)
    if deny_status is not None:
        log_media_denial(request, actor_kind=actor_kind, actor=actor, role=role)
        return deny_status

    return log_media_request(request, actor_kind=actor_kind, actor=actor, role=role)


def _secrets_match(sent: str, configured: str) -> bool:
    """Constant-time comparison that copes with any characters.

    compare_digest raises on non-ASCII str, so both sides are encoded
    first; on bytes it only ever returns False for unequal inputs.
    """
    return secrets.compare_digest(
        sent.encode("utf-8", "ignore"), configured.encode("utf-8", "ignore")
    )


def _initial_password_change_allowed(
    request: Request, original_url: str | None, user: str
) -> bool:
    """Paths that stay reachable while the generated password is unchanged.

    The admin created at the first start keeps the printed password until it
    is changed; `password_changed_at` stays empty until then. Until it is
    changed, only the interface itself and the sign-in and own-password
    routes may pass, so the change cannot be postponed and the generated
    password cannot silently stay in use for years.
    """
    if original_url is None:
        # the direct /auth check the interface makes to learn its session
        # state is refused on purpose: the 403 with the header tells it a
        # password change is required before anything else
        return False
    path = original_url.split("?", 1)[0]
    # only the interface itself may load: its document, static assets and
    # manifests. Data and streaming paths (/ws, /live/, /vod/, /clips/,
    # /recordings/, /stream/) are not "the interface" and must not pass just
    # because they have no /api/ prefix. FRIGATE_BASE_PATH deployments see the
    # prefix in x-original-url, so the checks look at the tail too.
    base = os.environ.get("FRIGATE_BASE_PATH", "").rstrip("/")
    if path == "/" or (base and path == f"{base}/"):
        return True
    if path in ("/index.html", f"{base}/index.html" if base else ""):
        return True
    if "/assets/" in path or "/locales/" in path:
        return True
    if path.endswith((".webmanifest", ".ico")):
        return True
    if path.startswith("/api/") or (base and path.startswith(f"{base}/api/")):
        api_path = path[len(base) :] if base else path
        if api_path in ("/api/login", "/api/logout", "/api/auth/first_time_login"):
            return True
        if api_path == f"/api/users/{user}/password":
            return True
    return False


@router.get(
    "/auth",
    dependencies=[Depends(allow_public())],
    summary="Authenticate request",
    description=(
        "Authenticates the current request based on proxy headers or JWT token. "
        "This endpoint verifies authentication credentials and manages JWT token refresh. "
        "On success, no JSON body is returned; authentication state is communicated via response headers and cookies."
    ),
    status_code=202,
    responses={
        202: {
            "description": "Authentication Accepted (no response body)",
            "headers": {
                "remote-user": {
                    "description": 'Authenticated username or "viewer" in proxy-only mode',
                    "schema": {"type": "string"},
                },
                "remote-role": {
                    "description": "Resolved role (e.g., admin, viewer, or custom)",
                    "schema": {"type": "string"},
                },
                "Set-Cookie": {
                    "description": "May include refreshed JWT cookie when applicable",
                    "schema": {"type": "string"},
                },
            },
        },
        401: {"description": "Authentication Failed"},
        403: {
            "description": "Access Denied (proxy user resolved to a default role of 'none')"
        },
    },
)
def auth(request: Request):
    response = _authenticate(request)
    if response.status_code == 401:
        log_media_denial(request, actor_kind="unknown", actor=None, role=None)
    return response


def _authenticate(request: Request) -> Response:
    auth_config: AuthConfig = request.app.frigate_config.auth
    proxy_config: ProxyConfig = request.app.frigate_config.proxy

    success_response = Response("", status_code=202)

    original_url = request.headers.get("x-original-url")

    if _is_cross_origin_stream_request(original_url, request):
        logger.warning(
            "Rejected cross-origin request: origin=%s, host=%s, x-forwarded-host=%s",
            request.headers.get("origin"),
            request.headers.get("x-original-host"),
            request.headers.get("x-forwarded-host"),
        )
        log_media_denial(request, actor_kind="unknown", actor=None, role=None)
        return Response("", status_code=403)

    # dont require auth if the request is on the internal port
    # this header is set by Frigate's nginx proxy, so it cant be spoofed.
    # the port is the boot-time snapshot rather than the live config value:
    # nginx's listeners are fixed at container start, so an in-memory config
    # change must never move the port that is trusted here
    if (
        int(request.headers.get("x-server-port", default=0))
        == request.app.auth_internal_port
    ):
        deny_status = _check_media_request(
            request, actor_kind="internal_port", actor=None, role=None
        )
        if deny_status is not None:
            return Response("", status_code=deny_status)

        success_response.headers["remote-user"] = "anonymous"
        success_response.headers["remote-role"] = "admin"
        return success_response

    fail_response = Response("", status_code=401)

    # ensure the proxy secret matches if configured; constant-time so the
    # comparison does not leak the secret byte by byte
    if proxy_config.auth_secret is not None and not _secrets_match(
        request.headers.get("x-proxy-secret", ""), proxy_config.auth_secret
    ):
        logger.debug("X-Proxy-Secret header does not match configured secret value")
        return fail_response

    # if auth is disabled, just apply the proxy header map and return success
    if not auth_config.enabled:
        # pass the user header value from the upstream proxy if a mapping is specified
        # or use viewer if none are specified
        user_header = proxy_config.header_map.user
        success_response.headers["remote-user"] = (
            request.headers.get(user_header, default="viewer")
            if user_header
            else "viewer"
        )

        # parse header and resolve a valid role
        config_roles_set = set(auth_config.roles.keys())
        role = resolve_role(request.headers, proxy_config, config_roles_set)

        if role == "none":
            logger.debug("Resolved role is 'none', denying access")
            log_media_denial(
                request,
                actor_kind="user",
                actor=success_response.headers["remote-user"],
                role=role,
            )
            return Response("", status_code=403)

        success_response.headers["remote-role"] = role

        deny_status = _check_media_request(
            request,
            actor_kind="user",
            actor=success_response.headers["remote-user"],
            role=role,
        )
        if deny_status is not None:
            return Response("", status_code=deny_status)

        return success_response

    # now apply authentication
    fail_response.headers["location"] = "/login"

    JWT_COOKIE_NAME = request.app.frigate_config.auth.cookie_name
    JWT_REFRESH = request.app.frigate_config.auth.refresh_time
    JWT_SESSION_LENGTH = request.app.frigate_config.auth.session_length

    jwt_source = None
    encoded_token = None
    if "authorization" in request.headers and request.headers[
        "authorization"
    ].startswith("Bearer "):
        jwt_source = "authorization"
        logger.debug("Found authorization header")
        encoded_token = request.headers["authorization"].replace("Bearer ", "")
    elif JWT_COOKIE_NAME in request.cookies:
        jwt_source = "cookie"
        logger.debug("Found jwt cookie")
        encoded_token = request.cookies[JWT_COOKIE_NAME]

    if encoded_token is None:
        logger.debug("No jwt token found")
        return fail_response

    try:
        token = jwt.decode(encoded_token, request.app.jwt_token)
        refusal = _session_refusal(request, token.claims)
        if refusal is not None:
            logger.debug("jwt session refused: %s", refusal)
            return fail_response

        user = token.claims["sub"]
        role, changed_at = request.app.user_sessions[user]

        # the first, generated password must be changed before anything else
        # is allowed; password_changed_at stays empty until the change
        if (
            role == "admin"
            and changed_at is None
            and not (_initial_password_change_allowed(request, original_url, user))
        ):
            logger.warning(
                "initial password of '%s' must be changed before other access",
                user,
            )
            refusal = Response(
                '{"message": "initial password change required"}',
                status_code=403,
                media_type="application/json",
            )
            refusal.headers["x-password-change-required"] = "true"
            return refusal

        expiration = int(token.claims["exp"])
        current_time = int(time.time())
        sid = token.claims.get("sid")
        session_start = token.claims.get("sst")

        # refreshing can never carry a session past this point
        absolute_deadline: int | None = None
        if not _is_legacy_session(token.claims):
            absolute_deadline = int(session_start) + auth_config.session_max_length

        # if the jwt cookie is expiring soon
        if jwt_source == "cookie" and expiration - JWT_REFRESH <= current_time:
            logger.debug("jwt token expiring soon, refreshing cookie")
            new_expiration = current_time + JWT_SESSION_LENGTH
            if absolute_deadline is not None:
                # never refresh past the absolute deadline
                new_expiration = min(new_expiration, absolute_deadline)
            # a legacy token (sid/session_start None) is upgraded here to a
            # tracked session with a fresh sid/sst
            new_encoded_jwt = create_encoded_jwt(
                user,
                role,
                new_expiration,
                request.app.jwt_token,
                sid=sid,
                session_start=session_start,
            )
            set_jwt_cookie(
                success_response,
                JWT_COOKIE_NAME,
                new_encoded_jwt,
                JWT_SESSION_LENGTH,
                is_secure_request(request),
            )

        success_response.headers["remote-user"] = user
        success_response.headers["remote-role"] = role

        deny_status = _check_media_request(
            request, actor_kind="user", actor=user, role=role
        )
        if deny_status is not None:
            return Response("", status_code=deny_status)

        return success_response
    except Exception as e:
        logger.error(f"Error parsing jwt: {e}")
        return fail_response


@router.get(
    "/profile",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Get user profile",
    description="Returns the current authenticated user's profile including username, role, allowed cameras, and whether the user can access every enabled camera. This endpoint requires authentication and returns information about the user's permissions.",
)
def profile(request: Request):
    username = request.headers.get("remote-user", "viewer")
    role = request.headers.get("remote-role", "viewer")

    all_camera_names = set(request.app.frigate_config.cameras.keys())
    roles_dict = request.app.frigate_config.auth.roles
    allowed_cameras = User.get_allowed_cameras(role, roles_dict, all_camera_names)

    # /config only returns the caller's cameras, so the UI can't work out on
    # its own whether the caller can see every camera (needed for Birdseye
    # and camera groups)
    enabled_cameras = {
        name
        for name, camera in request.app.frigate_config.cameras.items()
        if camera.enabled_in_config and not name.startswith(REPLAY_CAMERA_PREFIX)
    }
    full_camera_access = bool(enabled_cameras) and enabled_cameras.issubset(
        allowed_cameras
    )

    response = JSONResponse(
        content={
            "username": username,
            "role": role,
            "allowed_cameras": allowed_cameras,
            "full_camera_access": full_camera_access,
        }
    )

    if username == "anonymous":
        try:
            remote_addr = get_remote_addr(request)
        except Exception:
            remote_addr = (
                request.client.host if hasattr(request, "client") else "unknown"
            )

        ua = request.headers.get("user-agent", "")
        key_material = f"{remote_addr}|{ua}"
        cache_key = hashlib.sha256(key_material.encode()).hexdigest()

        _cleanup_first_load_seen()
        now = time.time()
        if cache_key not in _first_load_seen:
            _first_load_seen[cache_key] = now + FIRST_LOAD_TTL_SECONDS
            logger.info(f"Anonymous user access from {remote_addr} ua={ua[:200]}")

    return response


@router.get(
    "/logout",
    dependencies=[Depends(allow_public())],
    summary="Logout user",
    description="Logs out the current user by clearing the session cookie. After logout, subsequent requests will require re-authentication.",
)
def logout(request: Request):
    auth_config: AuthConfig = request.app.frigate_config.auth
    base_path = request.headers.get("x-ingress-path", "").rstrip("/")
    response = RedirectResponse(f"{base_path}/login", status_code=303)

    # The name for the log comes only from the verified session, because auth
    # is disabled for this route and a remote-user header could be spoofed. A
    # token that /auth would refuse gives no name: otherwise a stolen copy
    # could still write sign-outs for the person it was taken from.
    username = None
    role = None
    encoded_token = request.cookies.get(auth_config.cookie_name)
    if encoded_token is None:
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            encoded_token = authorization[len("Bearer ") :]

    if encoded_token is not None and request.app.jwt_token is not None:
        try:
            claims = jwt.decode(encoded_token, request.app.jwt_token).claims
            if _session_refusal(request, claims) is None:
                username = claims["sub"]
                role = request.app.user_sessions[username][0]
            # Revoke just this session on the server so a copied token stops
            # working at once, while the user's other devices (different
            # session ids) stay signed in. Also for an expired token, because
            # a copy may have been refreshed.
            revoke_session(request, claims)
        except Exception as e:
            logger.debug("Could not read the session on logout: %s", e)

    if username is None:
        log_nameless_logout(request.app, get_remote_addr(request))
    else:
        log_auth_event(
            request.app.action_log,
            action="auth.logout",
            username=username,
            role=role,
            ip=get_remote_addr(request),
            result="ok",
        )

    response.delete_cookie(auth_config.cookie_name)
    return response


limiter = Limiter(key_func=get_remote_addr)


@router.post(
    "/login",
    dependencies=[Depends(allow_public())],
    summary="Login with credentials",
    description='Authenticates a user with username and password. Returns a JWT token as a secure HTTP-only cookie that can be used for subsequent API requests. The JWT token can also be retrieved from the response and used as a Bearer token in the Authorization header.\n\nExample using Bearer token:\n```\ncurl -H "Authorization: Bearer <token_value>" https://frigate_ip:8971/api/profile\n```',
)
@limiter.limit(limit_value=rateLimiter.get_limit)
def login(request: Request, body: AppPostLoginBody):
    if not request.app.frigate_config.auth.enabled:
        return JSONResponse(
            content={"message": "Authentication is disabled"}, status_code=404
        )

    auth_config: AuthConfig = request.app.frigate_config.auth
    JWT_COOKIE_NAME = auth_config.cookie_name
    JWT_SESSION_LENGTH = auth_config.session_length
    user = body.user
    password = body.password

    # the log needs the real address, the limits a coarser one for IPv6
    remote_addr = get_remote_addr(request)
    secret_bytes = getattr(request.app, "jwt_secret_bytes", None)

    # Look the user up first so the known-device cookie can be checked against
    # the current password hash. A missing user still runs exactly one password
    # hash below, so the response time never reveals which usernames exist; the
    # reply text ("Login failed") is identical for a wrong password and an
    # unknown user.
    try:
        db_user: User | None = User.get_by_id(user)
    except DoesNotExist:
        db_user = None

    binding = _known_device_binding(db_user)
    device_id = read_known_device(request, auth_config, secret_bytes, user, binding)
    scopes = login_scopes(_throttle_addr(request), user, device_id)
    now = time.time()

    def record_failure(reason: str) -> None:
        # Every refused attempt reaches both the grouped notice and the action
        # log. A username that exists is marked "known" so it keeps getting a
        # notice even under a flood of attempts on made-up names. A made-up
        # name never enters the action log.
        if db_user is not None:
            failed_logins.record(user, now, known=True)
            log_failed_login(request.app, remote_addr, user, reason)
        else:
            failed_logins.record(user, now)
            log_failed_login(request.app, remote_addr, None, reason)

    def refused_response(reason: str) -> JSONResponse:
        record_failure(reason)
        return JSONResponse(content={"message": "Login failed"}, status_code=401)

    # Reserve the attempt before any password check. If the client is over a
    # limit the password is never verified and the guess is simply refused, so a
    # guesser gets only a fixed low number of real checks per minute and per
    # hour (also when they change address or username), and parallel requests
    # cannot slip past.
    charged = request.app.login_throttle.reserve(scopes)
    if charged is None:
        record_failure("throttled")
        logger.warning(f"Login throttled for user '{user}' from {remote_addr}")
        return JSONResponse(
            content={"message": TOO_MANY_ATTEMPTS_MESSAGE}, status_code=429
        )

    if db_user is None:
        # equalise timing with the real-user path so existence does not leak
        hash_password(password, iterations=auth_config.hash_iterations)
        logger.warning(f"Login failed for unknown user '{user}' from {remote_addr}")
        return refused_response("unknown_user")

    if not verify_password(password, db_user.password_hash):
        logger.warning(
            f"Login failed for user '{user}' (invalid password) from {remote_addr}"
        )
        return refused_response("invalid_password")

    role = db_user.role
    if role not in auth_config.roles:
        logger.warning(
            "Login refused for user '%s' with role '%s', which is not in the config",
            user,
            role,
        )
        return refused_response("role_not_allowed")

    # a successful login does not count toward the limits
    request.app.login_throttle.refund(charged)
    expiration = int(now) + JWT_SESSION_LENGTH
    encoded_jwt = create_encoded_jwt(user, role, expiration, request.app.jwt_token)
    response = Response("", 200)
    set_jwt_cookie(
        response,
        JWT_COOKIE_NAME,
        encoded_jwt,
        JWT_SESSION_LENGTH,
        is_secure_request(request),
    )

    set_known_device_cookie(request, response, user, db_user.password_hash, device_id)

    log_auth_event(
        request.app.action_log,
        action="auth.login",
        username=user,
        role=role,
        ip=remote_addr,
        result="ok",
    )

    # Clear admin_first_time_login flag after successful admin login so the
    # UI stops showing the first-time login documentation link.
    if role == "admin":
        auth_config.admin_first_time_login = False

    return response


@router.get(
    "/users",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get all users",
    description="Returns a list of all users with their usernames and roles. Requires admin role. Each user object contains the username and assigned role.",
)
def get_users():
    exports = (
        User.select(User.username, User.role).order_by(User.username).dicts().iterator()
    )
    return JSONResponse([e for e in exports])


@router.post(
    "/users",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Create new user",
    description="Creates a new user with the specified username, password, and role. Requires admin role. Password must be at least 12 characters long.",
)
def create_user(
    request: Request,
    body: AppPostUsersBody,
):
    HASH_ITERATIONS = request.app.frigate_config.auth.hash_iterations
    config_roles = list(request.app.frigate_config.auth.roles.keys())

    if not re.match(r"^(?!\.+$)[A-Za-z0-9._]+$", body.username):
        return JSONResponse(content={"message": "Invalid username"}, status_code=400)

    if len(body.username) > 100:
        # usernames are display names in the action log, which cuts at 100
        return JSONResponse(
            content={"message": "Username must be at most 100 characters"},
            status_code=400,
        )

    if body.role not in config_roles:
        return JSONResponse(
            content={"message": f"Role must be one of: {', '.join(config_roles)}"},
            status_code=400,
        )

    # Validate password strength
    is_valid, error_message = validate_password_strength(body.password, body.username)
    if not is_valid:
        return JSONResponse(
            content={"message": error_message},
            status_code=400,
        )

    role = body.role or "viewer"
    password_hash = hash_password(body.password, iterations=HASH_ITERATIONS)
    _save_user(
        User.insert(
            {
                User.username: body.username,
                User.password_hash: password_hash,
                User.role: role,
                User.password_changed_at: datetime.now(),
                User.notification_tokens: [],
            }
        ).execute
    )
    refresh_user_session(request, body.username)
    request.app.config_publisher.publisher.publish("config/auth", None)
    return JSONResponse(content={"username": body.username})


@router.delete(
    "/users/{username}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete user",
    description="Deletes a user by username. The built-in admin user cannot be deleted. Requires admin role. Returns success message or error if user not found.",
)
def delete_user(request: Request, username: str):
    # Prevent deletion of the built-in admin user
    if username == "admin":
        return JSONResponse(
            content={"message": "Cannot delete admin user"}, status_code=403
        )

    _save_user(lambda: User.delete_by_id(username))
    refresh_user_session(request, username)
    request.app.config_publisher.publisher.publish("config/auth", None)
    return JSONResponse(content={"success": True})


@router.put(
    "/users/{username}/password",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Update user password",
    description="Updates a user's password. Users can only change their own password unless they have admin role. Requires the current password to verify identity for non-admin users. Password must be at least 12 characters long. If user changes their own password, a new JWT cookie is automatically issued.",
)
@limiter.limit(limit_value=rateLimiter.get_limit)
async def update_password(
    request: Request,
    username: str,
    body: AppPutPasswordBody,
):
    current_user = await get_current_user(request)
    if isinstance(current_user, JSONResponse):
        # auth failed
        return current_user

    current_username = current_user.get("username")
    current_role = current_user.get("role")

    # Only admins may target another account. This has to cover every non-admin
    # role rather than just viewer, since custom roles are arbitrary names
    if current_role != "admin" and current_username != username:
        raise HTTPException(
            status_code=403, detail="Users can only update their own password"
        )

    HASH_ITERATIONS = request.app.frigate_config.auth.hash_iterations

    try:
        user = User.get_by_id(username)
    except DoesNotExist:
        return JSONResponse(content={"message": "User not found"}, status_code=404)

    # Require old_password when non-admin user is changing any password
    # Admin users changing passwords do NOT need to provide the current password
    device_id = None
    if current_role != "admin":
        # Throttle the current-password check the same way as login, reserving
        # the attempt before the check, so this route cannot be used to
        # brute-force a password (GHSA-74fj-g666-3rv9) and a client that is over
        # a limit gets no check at all.
        auth_config: AuthConfig = request.app.frigate_config.auth
        remote_addr = _throttle_addr(request)
        secret_bytes = getattr(request.app, "jwt_secret_bytes", None)
        binding = _known_device_binding(user)
        device_id = read_known_device(
            request, auth_config, secret_bytes, username, binding
        )
        scopes = login_scopes(remote_addr, username, device_id)
        now = time.time()

        if not body.old_password:
            return JSONResponse(
                content={"message": "Current password is required"},
                status_code=400,
            )

        charged = request.app.login_throttle.reserve(scopes)
        if charged is None:
            # a refused attempt still reaches the grouped failed-login entry
            failed_logins.record(username, now, known=True)
            mark_denied(request)
            return JSONResponse(
                content={"message": TOO_MANY_ATTEMPTS_MESSAGE},
                status_code=429,
            )

        if verify_password(body.old_password, user.password_hash):
            request.app.login_throttle.refund(charged)
        else:
            failed_logins.record(username, now, known=True)
            return JSONResponse(
                content={"message": "Current password is incorrect"},
                status_code=401,
            )

    # Validate new password strength
    is_valid, error_message = validate_password_strength(body.password, username)
    if not is_valid:
        return JSONResponse(
            content={"message": error_message},
            status_code=400,
        )

    password_hash = hash_password(body.password, iterations=HASH_ITERATIONS)
    _save_user(
        User.update(
            {
                User.password_hash: password_hash,
                User.password_changed_at: datetime.now(),
            }
        )
        .where(User.username == username)
        .execute
    )
    refresh_user_session(request, username)

    response = JSONResponse(content={"success": True})

    # If user changed their own password, issue a new JWT to keep them logged in
    if current_username == username:
        JWT_COOKIE_NAME = request.app.frigate_config.auth.cookie_name
        JWT_SESSION_LENGTH = request.app.frigate_config.auth.session_length

        expiration = int(time.time()) + JWT_SESSION_LENGTH
        encoded_jwt = create_encoded_jwt(
            username, current_role, expiration, request.app.jwt_token
        )
        # Set new JWT cookie on response
        set_jwt_cookie(
            response,
            JWT_COOKIE_NAME,
            encoded_jwt,
            JWT_SESSION_LENGTH,
            is_secure_request(request),
        )
        # the old cookie died with the old password
        set_known_device_cookie(request, response, username, password_hash, device_id)

    return response


@router.put(
    "/users/{username}/role",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Update user role",
    description="Updates a user's role. The built-in admin user's role cannot be modified. Requires admin role. Valid roles are defined in the configuration.",
)
async def update_role(
    request: Request,
    username: str,
    body: AppPutRoleBody,
):
    current_user = await get_current_user(request)
    if isinstance(current_user, JSONResponse):
        # auth failed
        return current_user

    current_role = current_user.get("role")
    # viewers can't change anyone's role
    if current_role == "viewer":
        raise HTTPException(
            status_code=403, detail="Admin role is required to change user roles"
        )
    if username == "admin":
        return JSONResponse(
            content={"message": "Cannot modify admin user's role"}, status_code=403
        )
    config_roles = list(request.app.frigate_config.auth.roles.keys())
    if body.role not in config_roles:
        return JSONResponse(
            content={"message": f"Role must be one of: {', '.join(config_roles)}"},
            status_code=400,
        )

    target = User.get_or_none(User.username == username)
    if target is not None:
        set_finish_details(request, {"old_role": target.role, "role": body.role})

    _save_user(lambda: User.set_by_id(username, {User.role: body.role}))
    refresh_user_session(request, username)
    request.app.config_publisher.publisher.publish("config/auth", None)
    return JSONResponse(content={"success": True})


async def require_camera_access(
    camera_name: str | None = None,
    request: Request = None,
):
    """Dependency to enforce camera access based on user role."""
    if camera_name is None:
        return  # For lists, filter later

    current_user = await get_current_user(request)
    if isinstance(current_user, JSONResponse):
        detail = "Authentication required"
        try:
            error_payload = json.loads(current_user.body)
            detail = (
                error_payload.get("message") or error_payload.get("detail") or detail
            )
        except Exception:
            pass

        raise HTTPException(status_code=current_user.status_code, detail=detail)

    role = current_user["role"]
    frigate_config = request.app.frigate_config

    if check_camera_access(role, camera_name, frigate_config):
        return

    all_camera_names = set(frigate_config.cameras.keys())
    allowed_cameras = User.get_allowed_cameras(
        role, frigate_config.auth.roles, all_camera_names
    )
    raise HTTPException(
        status_code=403,
        detail=f"Access denied to camera '{camera_name}'. Allowed: {allowed_cameras}",
    )


def _get_stream_owner_cameras(request: Request, stream_name: str) -> set[str]:
    owner_cameras: set[str] = set()

    for camera_name, camera in request.app.frigate_config.cameras.items():
        if stream_name == camera_name:
            owner_cameras.add(camera_name)
            continue

        if stream_name in camera.live.streams.values():
            owner_cameras.add(camera_name)

    return owner_cameras


def _is_existing_go2rtc_stream(request: Request, stream_name: str) -> bool:
    """Check that `stream_name` names a stream go2rtc already knows about.

    go2rtc turns any `src` that is not an existing stream name into a new ad hoc
    stream and starts the producer it describes, so the proxied live-stream
    paths must only ever reference existing streams.
    """
    frigate_config = request.app.frigate_config

    # live.streams values are free-form config, so only names Frigate controls
    # skip the lookup
    if any(
        stream_name == camera or is_transcode_stream_name(camera, stream_name)
        for camera in frigate_config.cameras
    ):
        return True

    config_streams = getattr(frigate_config.go2rtc, "streams", None) or {}
    if stream_name in config_streams:
        return True

    # streams added at runtime through PUT /go2rtc/streams only exist in go2rtc
    try:
        r = requests.get("http://127.0.0.1:1984/api/streams", timeout=2)
    except requests.RequestException:
        logger.warning("Unable to fetch streams from go2rtc to authorize request")
        return False

    if not r.ok:
        return False

    try:
        return stream_name in r.json()
    except ValueError:
        return False


# nginx proxies these paths straight to go2rtc with authentication-only checks
# (see auth_request.conf). Each names the desired stream via the `src` query
# param, so the camera-level check must happen here in the `/auth` subrequest —
# `require_go2rtc_stream_access` only guards the REST `/go2rtc/streams/{name}`
# endpoint, not these proxied live-stream paths. The nginx locations are prefix
# matches, so anything under these paths is proxied too.
GO2RTC_STREAM_PROXY_PATHS = frozenset(
    {
        "/live/mse/api/ws",
        "/live/webrtc/api/ws",
        "/api/go2rtc/webrtc",
    }
)


def _is_go2rtc_stream_proxy_request(path: str, request: Request) -> bool:
    # nginx marks requests routed through the go2rtc stream locations, and the
    # normalized path catches them if that marker is ever missing
    if request.headers.get("x-go2rtc-stream-proxy") == "1":
        return True

    normalized = normalize_request_path(path)
    return any(normalized.startswith(p) for p in GO2RTC_STREAM_PROXY_PATHS)


def _is_cross_origin_stream_request(original_url: str | None, request: Request) -> bool:
    # the internal port grants admin, so a browser on another site must be
    # stopped before that early return
    upgrade = request.headers.get("x-original-upgrade", "").lower()
    path = split_request_uri(original_url or "")[0]
    if upgrade != "websocket" and not _is_go2rtc_stream_proxy_request(path, request):
        return False

    return not origin_allowed(
        request.headers.get("origin"),
        request.headers.get("x-original-host"),
        request.headers.get("x-forwarded-host"),
    )


def deny_response_for_go2rtc_stream(
    original_url: str | None, role: str | None, request: Request
) -> int | None:
    """Block go2rtc live-stream requests the current role may not make.

    Returns 403 when any `src` named in `original_url` is not an existing go2rtc
    stream (for every role), or when it resolves to a camera outside a
    restricted role's allow-list (or no `src` is provided for such a role),
    otherwise None. Mirrors the resolution logic in
    `require_go2rtc_stream_access` so substream names map to their owning
    camera correctly.
    """
    if not original_url:
        return None

    path, query = split_request_uri(original_url)
    if not _is_go2rtc_stream_proxy_request(path, request):
        return None

    frigate_config = request.app.frigate_config
    sources = parse_qs(query, keep_blank_values=True).get("src", [])

    # an unknown src would make go2rtc create an ad hoc stream from it, which
    # bypasses the restricted-source checks on PUT /go2rtc/streams
    for src in sources:
        if not _is_existing_go2rtc_stream(request, src):
            return 403

    # admin and full-access roles (no allow-list) bypass the camera check
    if not role or not is_role_restricted(role, frigate_config):
        return None

    if not sources:
        # a stream-proxy request naming no stream has nothing legitimate to
        # show a restricted user
        return 403

    allowed_cameras = set(
        User.get_allowed_cameras(
            role,
            frigate_config.auth.roles,
            set(frigate_config.cameras.keys()),
        )
    )

    # deny if any requested source resolves outside the allow-list
    for src in sources:
        if not (_get_stream_owner_cameras(request, src) & allowed_cameras):
            return 403

    return None


async def require_go2rtc_stream_access(
    stream_name: str | None = None,
    request: Request = None,
):
    """Dependency to enforce go2rtc stream access based on owning camera access."""
    if stream_name is None:
        return

    current_user = await get_current_user(request)
    if isinstance(current_user, JSONResponse):
        detail = "Authentication required"
        try:
            error_payload = json.loads(current_user.body)
            detail = (
                error_payload.get("message") or error_payload.get("detail") or detail
            )
        except Exception:
            pass

        raise HTTPException(status_code=current_user.status_code, detail=detail)

    role = current_user["role"]
    all_camera_names = set(request.app.frigate_config.cameras.keys())
    roles_dict = request.app.frigate_config.auth.roles
    allowed_cameras = User.get_allowed_cameras(role, roles_dict, all_camera_names)

    # Admin or full access bypasses
    if role == "admin" or not roles_dict.get(role):
        return

    owner_cameras = _get_stream_owner_cameras(request, stream_name)

    if owner_cameras & set(allowed_cameras):
        return

    raise HTTPException(
        status_code=403,
        detail=f"Access denied to camera '{stream_name}'. Allowed: {allowed_cameras}",
    )


async def get_allowed_cameras_for_filter(request: Request):
    """Dependency to get allowed_cameras for filtering lists."""
    current_user = await get_current_user(request)
    if isinstance(current_user, JSONResponse):
        return []  # Unauthorized: no cameras

    role = current_user["role"]
    all_camera_names = set(request.app.frigate_config.cameras.keys())
    roles_dict = request.app.frigate_config.auth.roles
    return User.get_allowed_cameras(role, roles_dict, all_camera_names)


async def require_full_camera_access(
    request: Request,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Dependency for endpoints returning data that spans every camera.

    Some responses cannot be meaningfully scoped to a subset of cameras, so
    rather than filter them the endpoint is limited to callers who can already
    see every camera. Admin and viewer always qualify; a custom role qualifies
    only when its camera list covers all configured cameras.
    """
    all_camera_names = set(request.app.frigate_config.cameras.keys())

    if not all_camera_names.issubset(allowed_cameras):
        raise HTTPException(
            status_code=403,
            detail="Access to all cameras is required for this endpoint",
        )
