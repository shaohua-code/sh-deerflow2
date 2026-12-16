"""Authentication endpoints."""

import asyncio
import logging
import os
import re
import secrets
import time
import urllib.parse
from datetime import UTC, datetime
from ipaddress import ip_address, ip_network
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictBool, field_validator
from starlette.responses import RedirectResponse

from app.gateway.action_audit import notify_action_audit
from app.gateway.auth import (
    UserResponse,
    create_access_token,
    decode_token,
)
from app.gateway.auth.config import get_auth_config
from app.gateway.auth.errors import AuthErrorCode, AuthErrorResponse
from app.gateway.auth.iam_token_vault import IamTokenVaultError, delete_iam_session, load_iam_authorization_attributes, persist_iam_authentication
from app.gateway.auth.oidc import OIDCError, OIDCProviderError, OIDCService, OIDCValidationError
from app.gateway.auth.oidc_state import (
    OIDCStatePayload,
    compute_code_challenge,
    delete_state_cookie,
    generate_code_verifier,
    generate_nonce,
    generate_oidc_state,
    get_state_cookie,
    set_state_cookie,
)
from app.gateway.auth.pat import PAT_MAX_NAME_LENGTH
from app.gateway.auth.repositories.base import LastActiveAdminError
from app.gateway.auth.session_cookie import ACCESS_TOKEN_COOKIE_NAME, SESSION_PERSISTENCE_COOKIE_NAME, set_session_cookie
from app.gateway.auth.session_cookie_state import SKIP_AUTH_CSRF_COOKIE_STATE_ATTR
from app.gateway.auth.user_provisioning import get_or_provision_oidc_user
from app.gateway.csrf_middleware import CSRF_COOKIE_NAME, _request_origin, auth_csrf_cookie_settings, generate_csrf_token, is_secure_request
from app.gateway.deps import get_current_user_from_request, get_local_provider, require_admin_user
from deerflow.config.auth_config import OIDCProviderConfig

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


# ── Request/Response Models ──────────────────────────────────────────────


class LoginResponse(BaseModel):
    """Response model for login — token only lives in HttpOnly cookie."""

    expires_in: int  # seconds
    needs_setup: bool = False


# Central IAM（统一身份平台）provider 固定 ID，与 config.yaml 的 providers 键一致。
_IAM_PROVIDER_ID = "iam"


class IamResourcesResponse(BaseModel):
    """菜单与按钮显隐管控的数据源。

    controlled=false 表示本次会话不受管控（全量显示）。受控时只回传 IAM 资源树
    已授权节点的 code：menus 驱动侧栏显隐，buttons 驱动按钮显隐；数据规则不下发。
    """

    controlled: bool = False
    menus: list[str] = Field(default_factory=list)
    buttons: list[str] = Field(default_factory=list)


# Top common-password blocklist. Drawn from the public SecLists "10k worst
# passwords" set, lowercased + length>=8 only (shorter ones already fail
# the min_length check). Kept tight on purpose: this is the **lower bound**
# defense, not a full HIBP / passlib check, and runs in-process per request.
_COMMON_PASSWORDS: frozenset[str] = frozenset(
    {
        "password",
        "password1",
        "password12",
        "password123",
        "password1234",
        "12345678",
        "123456789",
        "1234567890",
        "qwerty12",
        "qwertyui",
        "qwerty123",
        "abc12345",
        "abcd1234",
        "iloveyou",
        "letmein1",
        "welcome1",
        "welcome123",
        "admin123",
        "administrator",
        "passw0rd",
        "p@ssw0rd",
        "monkey12",
        "trustno1",
        "sunshine",
        "princess",
        "football",
        "baseball",
        "superman",
        "batman123",
        "starwars",
        "dragon123",
        "master123",
        "shadow12",
        "michael1",
        "jennifer",
        "computer",
    }
)


def _password_is_common(password: str) -> bool:
    """Case-insensitive blocklist check.

    Lowercases the input so trivial mutations like ``Password`` /
    ``PASSWORD`` are also rejected. Does not normalize digit substitutions
    (``p@ssw0rd`` is included as a literal entry instead) — keeping the
    rule cheap and predictable.
    """
    return password.lower() in _COMMON_PASSWORDS


def _validate_strong_password(value: str) -> str:
    """Pydantic field-validator body shared by Register + ChangePassword.

    Constraint = function, not type-level mixin. The two request models
    have no "is-a" relationship; they only share the password-strength
    rule. Lifting it into a free function lets each model bind it via
    ``@field_validator(field_name)`` without inheritance gymnastics.
    """
    if _password_is_common(value):
        raise ValueError("Password is too common; choose a stronger password.")
    return value


class RegisterRequest(BaseModel):
    """Request model for user registration."""

    email: EmailStr
    password: str = Field(..., min_length=8)
    remember_me: bool = True

    _strong_password = field_validator("password")(classmethod(lambda cls, v: _validate_strong_password(v)))


class ChangePasswordRequest(BaseModel):
    """Request model for password change (also handles setup flow)."""

    current_password: str
    new_password: str = Field(..., min_length=8)
    new_email: EmailStr | None = None
    remember_me: bool | None = None

    _strong_password = field_validator("new_password")(classmethod(lambda cls, v: _validate_strong_password(v)))


class MessageResponse(BaseModel):
    """Generic message response."""

    message: str


class AdminUserStatusPatch(BaseModel):
    """The administrator may change account availability only."""

    model_config = ConfigDict(extra="forbid")

    is_active: StrictBool


class AdminUserSummary(BaseModel):
    """Safe account fields for the admin table; credentials stay server-side."""

    id: str
    email: str
    system_role: str
    is_active: bool
    needs_setup: bool
    created_at: datetime


class AdminUserStatusChange(AdminUserSummary):
    """Status-write result, including the outcome of stopping active runs."""

    active_runs_stopped: int = 0
    active_runs_stop_pending: int = 0
    active_runs_stop_failed: int = 0


class AdminUserPage(BaseModel):
    users: list[AdminUserSummary]
    total: int
    limit: int
    offset: int


# ── Helpers ───────────────────────────────────────────────────────────────


def _set_session_cookie(response: Response, token: str, request: Request, *, remember_me: bool | None = None) -> None:
    """Set the access_token HttpOnly cookie on the response."""
    set_session_cookie(response, request, token, remember_me=remember_me)


# ── Rate Limiting ────────────────────────────────────────────────────────
# In-process dict — not shared across workers.
#
# **Limitation**: with multi-worker deployments (e.g., gunicorn -w N), each
# worker maintains its own lockout table, so an attacker effectively gets
# N × max_login_attempts guesses before being locked out everywhere. For
# production multi-worker setups, replace this with a shared store (Redis,
# database-backed counter) to enforce a true per-IP limit.
#
# The policy values are operator-configurable via auth.local.max_login_attempts /
# auth.local.lockout_seconds (read live per call, matching _local_registration_enabled,
# so a config reload applies to the next login without a Gateway restart). The
# no-config.yaml fallback is the LocalAuthConfig model defaults — a single source
# of truth, not a second copy of the numbers.

# ip → (fail_count, locked_at, locked_duration). The stored duration always
# matches the policy the lock was last evaluated under (its creation counts
# as an evaluation, and every check that leaves the lock active commits the
# then-current duration, decreases included): a lowered lockout_seconds
# releases an active lock early, a raised one extends it — and a sentence
# that already served the last-evaluated duration is never resurrected.
_login_attempts: dict[str, tuple[int, float, float]] = {}


def _login_throttle_policy() -> tuple[int, float]:
    """(max_login_attempts, lockout_seconds) from auth.local config, read live.

    Only ``FileNotFoundError`` falls back to the model defaults, matching
    ``_local_registration_enabled``: ``config.yaml`` is absent in bare-app
    contexts that never load it (tests build the gateway without one), and the
    throttle must keep its pre-config-era behavior there. A malformed config
    propagates instead — like every other config consumer, and so an operator
    who tightened the policy never silently gets the more permissive defaults.

    Callers on request paths resolve this at most once per helper invocation;
    ``get_app_config`` re-hashes the config file on every call, and the login
    endpoint is unauthenticated.
    """
    from deerflow.config.app_config import get_app_config
    from deerflow.config.auth_config import LocalAuthConfig

    try:
        local = get_app_config().auth.local
    except FileNotFoundError:
        local = LocalAuthConfig()
    return local.max_login_attempts, local.lockout_seconds


def _trusted_proxies() -> list:
    """Parse ``AUTH_TRUSTED_PROXIES`` env var into a list of ip_network objects.

    Comma-separated CIDR or single-IP entries. Empty / unset = no proxy is
    trusted (direct mode). Invalid entries are skipped with a logger warning.
    Read live so env-var overrides take effect immediately and tests can
    ``monkeypatch.setenv`` without poking a module-level cache.
    """
    raw = os.getenv("AUTH_TRUSTED_PROXIES", "").strip()
    if not raw:
        return []
    nets = []
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            nets.append(ip_network(entry, strict=False))
        except ValueError:
            logger.warning("AUTH_TRUSTED_PROXIES: ignoring invalid entry %r", entry)
    return nets


def _get_client_ip(request: Request) -> str:
    """Extract the real client IP for rate limiting.

    Trust model:

    - The TCP peer (``request.client.host``) is always the baseline. It is
      whatever the kernel reports as the connecting socket — unforgeable
      by the client itself.
    - ``X-Real-IP`` is **only** honored if the TCP peer is in the
      ``AUTH_TRUSTED_PROXIES`` allowlist (set via env var, comma-separated
      CIDR or single IPs). When set, the gateway is assumed to be behind a
      reverse proxy (nginx, Cloudflare, ALB, …) that overwrites
      ``X-Real-IP`` with the original client address.
    - With no ``AUTH_TRUSTED_PROXIES`` set, ``X-Real-IP`` is silently
      ignored — closing the bypass where any client could rotate the
      header to dodge per-IP rate limits in dev / direct-gateway mode.

    ``X-Forwarded-For`` is intentionally NOT used because it is naturally
    client-controlled at the *first* hop and the trust chain is harder to
    audit per-request.
    """
    peer_host = request.client.host if request.client else None

    trusted = _trusted_proxies()
    if trusted and peer_host:
        try:
            peer_ip = ip_address(peer_host)
            if any(peer_ip in net for net in trusted):
                real_ip = request.headers.get("x-real-ip", "").strip()
                if real_ip:
                    return real_ip
        except ValueError:
            # peer_host wasn't a parseable IP (e.g. "unknown") — fall through
            pass

    return peer_host or "unknown"


async def _check_rate_limit(ip: str) -> None:
    """Raise 429 if the IP is currently locked out.

    The record lookup comes before policy resolution on purpose: a clean IP
    (no failed attempts recorded — the overwhelming majority of logins) must
    not pay a config read, and ``get_app_config`` re-hashes config.yaml on
    every call while this endpoint is unauthenticated. When a record exists
    the policy is resolved off the event loop via ``asyncio.to_thread``:
    every request from a recorded IP — including an already-locked attacker
    flooding the endpoint — pays that read on the way to its answer, and the
    stat + hash must not block the loop.
    """
    record = _login_attempts.get(ip)
    if record is None:
        return
    max_attempts, lockout_seconds = await asyncio.to_thread(_login_throttle_policy)
    # The await above is a yield point: while this coroutine was suspended,
    # another request for the same IP may have deleted or replaced the record
    # (the pre-async version was atomic on the loop). The pre-read served only
    # as the cheap clean-IP skip; decide on a fresh snapshot from here on —
    # everything below is synchronous, and every mutation is guarded by
    # re-comparing against that snapshot so a record replaced mid-flight
    # (e.g. a successful login followed by a new failure) is never clobbered.
    record = _login_attempts.get(ip)
    if record is None:
        return
    fail_count, locked_at, locked_duration = record
    if fail_count < max_attempts:
        return
    if locked_at == 0.0:
        # Over the *current* threshold but the lock never started under the
        # threshold these failures accumulated under (the operator tightened
        # max_login_attempts mid-count). Keep the record: the next failure
        # starts the lock and a successful login clears it — deleting here
        # would hand the IP a fresh budget under a stricter policy.
        return
    now = time.time()
    if now >= locked_at + locked_duration:
        # The lock served the full sentence of the duration in force when it
        # started — a later duration increase must not resurrect it.
        if _login_attempts.get(ip) == record:
            del _login_attempts[ip]
        return
    if now < locked_at + lockout_seconds:
        # Still locked. The sentence now follows the current duration, and
        # that evaluation is committed — including decreases — so the stored
        # sentence always matches the policy the lock was last evaluated
        # under; a later raise can never resurrect time the lock already
        # served under a shorter policy.
        if lockout_seconds != locked_duration and _login_attempts.get(ip) == record:
            _login_attempts[ip] = (fail_count, locked_at, lockout_seconds)
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts. Try again later.",
        )
    # Original sentence still running, but the current (lowered) duration has
    # already elapsed — release early.
    if _login_attempts.get(ip) == record:
        del _login_attempts[ip]


_MAX_TRACKED_IPS = 10000


def _record_failure_under_policy(ip: str, max_attempts: int, lockout_seconds: float) -> None:
    """Apply one failed login to the counter under an explicit policy."""
    # Evict expired lockouts when dict grows too large. Expiry is a property
    # of each record's own committed sentence — `t > 0 and now >= t + d` —
    # independent of the live threshold: a record locked under an old, lower
    # threshold must still be swept once its sentence is served, even if the
    # current max has moved past its count. Gating on the current threshold
    # here would retain expired records while the capacity fallback below
    # evicts live counters (they sort first), granting active offenders
    # fresh budgets.
    if len(_login_attempts) >= _MAX_TRACKED_IPS:
        now = time.time()
        expired = [k for k, (c, t, d) in _login_attempts.items() if t > 0.0 and now >= t + d]
        for k in expired:
            del _login_attempts[k]
        # If still too large, evict cheapest-to-lose half ordered by each
        # record's own expiry: never-locked counters (t + d == 0.0) first,
        # then locked records whose committed sentence expires earliest.
        if len(_login_attempts) >= _MAX_TRACKED_IPS:
            by_time = sorted(_login_attempts.items(), key=lambda kv: kv[1][1] + kv[1][2])
            for k, _ in by_time[: len(by_time) // 2]:
                del _login_attempts[k]

    record = _login_attempts.get(ip)
    if record is None:
        _login_attempts[ip] = (1, 0.0, 0.0)
    else:
        new_count = record[0] + 1
        if new_count >= max_attempts:
            _login_attempts[ip] = (new_count, time.time(), lockout_seconds)
        else:
            _login_attempts[ip] = (new_count, 0.0, 0.0)


async def _record_login_failure(ip: str) -> None:
    """Record a failed login attempt for the given IP.

    Policy resolution runs off the event loop (see ``_check_rate_limit``):
    this is the first config read for a previously clean IP, and the login
    endpoint is unauthenticated.
    """
    try:
        max_attempts, lockout_seconds = await asyncio.to_thread(_login_throttle_policy)
    except Exception:
        # A malformed config keeps failing loudly, but dropping the failure
        # here would leave the IP clean — and a clean IP skips the config
        # read in _check_rate_limit, so every subsequent wrong password would
        # reach authenticate() again: unlimited password verification for as
        # long as the file stays broken. Count under the model defaults so
        # the throttle fails closed (the next check reads the broken config
        # before authenticate), then re-raise.
        from deerflow.config.auth_config import LocalAuthConfig

        fallback = LocalAuthConfig()
        _record_failure_under_policy(ip, fallback.max_login_attempts, fallback.lockout_seconds)
        raise
    _record_failure_under_policy(ip, max_attempts, lockout_seconds)


def _record_login_success(ip: str) -> None:
    """Clear failure counter for the given IP on successful login."""
    _login_attempts.pop(ip, None)


# ── Endpoints ─────────────────────────────────────────────────────────────


@router.post("/login/local", response_model=LoginResponse)
async def login_local(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    remember_me: bool = Form(default=True),
):
    """Local email/password login."""
    client_ip = _get_client_ip(request)
    await _check_rate_limit(client_ip)

    user = await get_local_provider().authenticate({"email": form_data.username, "password": form_data.password})

    if user is None:
        await _record_login_failure(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=AuthErrorResponse(code=AuthErrorCode.INVALID_CREDENTIALS, message="Incorrect email or password").model_dump(),
        )

    _record_login_success(client_ip)
    token = create_access_token(str(user.id), token_version=user.token_version)
    _set_session_cookie(response, token, request, remember_me=remember_me)

    return LoginResponse(
        expires_in=get_auth_config().token_expiry_days * 24 * 3600,
        needs_setup=user.needs_setup,
    )


def _iam_password_provider_config() -> OIDCProviderConfig:
    """Resolve the IAM provider allowed to serve password direct login (ROPC)."""
    from deerflow.config.app_config import get_app_config

    oidc_config = get_app_config().auth.oidc
    if not oidc_config.enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO authentication is not enabled")
    provider_config = oidc_config.providers.get(_IAM_PROVIDER_ID)
    if provider_config is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Unknown SSO provider: {_IAM_PROVIDER_ID}")
    if getattr(provider_config, "password_grant_login", False) is not True:
        # ROPC 仅对显式开启 password_grant_login 的 provider 开放（部署方信任的第一方应用）。
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Password login is not enabled for this provider")
    return provider_config


@router.post("/login/iam", response_model=LoginResponse)
async def login_iam(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    remember_me: bool = Form(default=True),
):
    """IAM 统一身份平台账号密码直登（ROPC，不做本地优先回落）。

    登录页提交的凭据直接转发 IAM token 端点（grant_type=password，仅 trusted
    客户端；IAM 侧自带三桶节流与统一 invalid_grant）。成功后开通/关联本地
    账号、令牌写入加密库并签发本地会话；IAM 拒绝即登录失败。
    """
    provider_config = _iam_password_provider_config()

    client_ip = _get_client_ip(request)
    await _check_rate_limit(client_ip)

    overrides = {
        "authorization_endpoint": provider_config.authorization_endpoint,
        "token_endpoint": provider_config.token_endpoint,
        "userinfo_endpoint": provider_config.userinfo_endpoint,
        "jwks_uri": provider_config.jwks_uri,
    }
    service = _get_oidc_service()
    try:
        metadata = await service.discover(provider_config.issuer, overrides)
    except OIDCError as exc:
        logger.error("OIDC discovery failed for IAM password login: %s", exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Failed to connect to the identity platform")

    invalid_credentials = AuthErrorResponse(
        code=AuthErrorCode.INVALID_CREDENTIALS,
        message="Incorrect email or password",
    ).model_dump()
    try:
        authentication = await service.authenticate_password(
            provider_id=_IAM_PROVIDER_ID,
            metadata=metadata,
            client_id=provider_config.client_id,
            client_secret=provider_config.client_secret,
            username=form_data.username,
            password=form_data.password,
            # 密码授权 scope 与 SSO 一致；IAM 侧硬编码白名单校验，不允许自扩。
            scope=" ".join(provider_config.scopes),
            auth_method=provider_config.token_endpoint_auth_method,
        )
    except OIDCProviderError as exc:
        if exc.status_code == 429:
            # IAM 三桶节流：透传 429 让登录页提示稍后再试，不折叠成密码错误。
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Too many login attempts. Please try again later.")
        if exc.status_code == 400 and exc.error_code == "invalid_grant":
            # 密码错误 / 无该应用租户授权：统一折叠为凭据错误，防账号枚举。
            await _record_login_failure(client_ip)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=invalid_credentials)
        # 其余（invalid_client / unauthorized_client / invalid_request …）是客户端或配置被拒，
        # 与用户凭据无关：不计入失败桶，也不伪装成「密码错误」，避免把配置故障误导成账号问题。
        logger.error("IAM password grant rejected: HTTP %s (error=%s)", exc.status_code, exc.error_code)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Failed to connect to the identity platform")
    except OIDCValidationError:
        await _record_login_failure(client_ip)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=invalid_credentials)
    except OIDCError as exc:
        # 网络抖动等传输层失败不消耗本地失败桶，也不暴露 IAM 地址或令牌信息。
        logger.error("IAM password grant transport failure: %s", exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Failed to connect to the identity platform")

    identity = authentication.identity

    # ── 开通 / 关联本地账号（与 SSO 回调同口径）──
    try:
        result = await get_or_provision_oidc_user(_IAM_PROVIDER_ID, provider_config, identity, get_local_provider())
    except HTTPException as exc:
        if exc.status_code == status.HTTP_409_CONFLICT:
            # 同邮箱本地旧账号占用：绝不自动挂接 SSO 身份，提示管理员手动关联。
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=AuthErrorResponse(
                    code=AuthErrorCode.EMAIL_ALREADY_EXISTS,
                    message="An account with this email already exists. Contact your administrator to link it.",
                ).model_dump(),
            )
        raise

    user = result["user"]

    if result.get("created") is True:
        # 首次开通只审计账号 ID，不记录凭据、subject 或身份声明。
        await notify_action_audit(
            request,
            action="auth.iam.provision",
            resource_type="account",
            resource_id=str(user.id),
            actor_user_id=str(user.id),
        )
    else:
        await notify_action_audit(
            request,
            action="auth.iam.password_login",
            resource_type="account",
            resource_id=str(user.id),
            actor_user_id=str(user.id),
        )

    # ── 令牌写入加密库（菜单下发与后续 IAM 会话依赖它）──
    iam_session_id: str | None = None
    if provider_config.iam_token_vault_enabled:
        iam_session_id = str(uuid4())
        try:
            await persist_iam_authentication(
                user=user,
                session_id=iam_session_id,
                provider_id=_IAM_PROVIDER_ID,
                issuer=metadata.issuer,
                authentication=authentication,
            )
        except IamTokenVaultError:
            logger.warning("Failed to prepare IAM token vault for password login")
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Failed to prepare the identity session")

    # ── 签发本地会话 ──
    _record_login_success(client_ip)
    token = create_access_token(str(user.id), token_version=user.token_version, session_id=iam_session_id)
    _set_session_cookie(response, token, request, remember_me=remember_me)
    _set_csrf_cookie(response, request)

    return LoginResponse(
        expires_in=get_auth_config().token_expiry_days * 24 * 3600,
        needs_setup=user.needs_setup,
    )


def _local_registration_enabled() -> bool:
    """Whether visitors may self-register a local account.

    Local registration bypasses the OIDC provisioning policy entirely
    (allowed_email_domains, require_verified_email, auto_create_users are only
    enforced in the SSO callback), so SSO-provisioned deployments need a way to
    close this path.

    ``config.yaml`` is absent in bare-app contexts that never load it (tests build the
    gateway without one). Registration was unconditionally open before this gate existed,
    so an absent config file falls back to that same default rather than turning these two
    endpoints into a hard dependency on the file. Only ``FileNotFoundError`` is caught:
    a malformed config must not silently re-open a closed deployment, so it propagates.

    ``/register`` reads this fresh on every request (``get_app_config`` reloads on file
    change); ``/setup-status`` may serve it up to 60s stale via its per-IP result cache.
    """
    from deerflow.config.app_config import get_app_config

    try:
        return get_app_config().auth.local.allow_registration
    except FileNotFoundError:
        return True


def _iam_registration_url() -> str | None:
    """Expose only the public IAM registration destination, never provider secrets."""
    from deerflow.config.app_config import get_app_config

    try:
        oidc = get_app_config().auth.oidc
    except FileNotFoundError:
        return None
    provider = oidc.providers.get(_IAM_PROVIDER_ID) if oidc.enabled else None
    if provider is None or not provider.password_grant_login:
        return None
    parsed = urllib.parse.urlsplit(provider.issuer)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}):
        return None
    return urllib.parse.urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            "/register",
            urllib.parse.urlencode({"client_id": provider.client_id}),
            "",
        )
    )


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(request: Request, response: Response, body: RegisterRequest):
    """Register a new user account (always 'user' role).

    The first admin is created explicitly through /initialize. This endpoint creates regular users.
    Auto-login by setting the session cookie.

    Returns 403 when ``auth.local.allow_registration`` is false.
    """
    if not _local_registration_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=AuthErrorResponse(code=AuthErrorCode.REGISTRATION_DISABLED, message="Self-registration is disabled on this deployment").model_dump(),
        )

    try:
        user = await get_local_provider().create_user(email=body.email, password=body.password, system_role="user")
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=AuthErrorResponse(code=AuthErrorCode.EMAIL_ALREADY_EXISTS, message="Email already registered").model_dump(),
        )

    token = create_access_token(str(user.id), token_version=user.token_version)
    _set_session_cookie(response, token, request, remember_me=body.remember_me)

    # 注册请求没有既有登录主体；使用成功创建后的主机账号 ID，审计不带邮箱或密码。
    await notify_action_audit(
        request,
        action="auth.account.register",
        resource_type="account",
        resource_id=str(user.id),
        actor_user_id=str(user.id),
    )

    return UserResponse(id=str(user.id), email=user.email, system_role=user.system_role, oauth_provider=user.oauth_provider)


@router.post("/logout", response_model=MessageResponse)
async def logout(request: Request, response: Response):
    """Logout current user by clearing the cookie."""
    access_token = request.cookies.get(ACCESS_TOKEN_COOKIE_NAME)
    if access_token:
        from app.gateway.auth.errors import TokenError

        payload = decode_token(access_token)
        if not isinstance(payload, TokenError) and payload.sid:
            try:
                await delete_iam_session(user_id=payload.sub, session_id=payload.sid)
            except Exception:
                # Logout still clears the browser session; keep the failure
                # generic because database exceptions can contain SQL detail.
                logger.warning("Unable to clear an IAM token-vault session during logout")
    is_https = is_secure_request(request)
    response.delete_cookie(key=ACCESS_TOKEN_COOKIE_NAME, secure=is_https, samesite="lax")
    response.delete_cookie(key=CSRF_COOKIE_NAME, secure=is_https, samesite="strict")
    response.delete_cookie(key=SESSION_PERSISTENCE_COOKIE_NAME, secure=is_https, samesite="lax")
    setattr(request.state, SKIP_AUTH_CSRF_COOKIE_STATE_ATTR, True)
    return MessageResponse(message="Successfully logged out")


@router.post("/change-password", response_model=MessageResponse)
async def change_password(request: Request, response: Response, body: ChangePasswordRequest):
    """Change password for the currently authenticated user.

    Also handles the first-boot setup flow:
    - If new_email is provided, updates email (checks uniqueness)
    - If user.needs_setup is True and new_email is given, clears needs_setup
    - Always increments token_version to invalidate old sessions
    - Re-issues session cookie with new token_version
    """
    from app.gateway.auth.password import hash_password_async, verify_password_async
    from app.gateway.auth_disabled import AUTH_SOURCE_AUTH_DISABLED, AUTH_SOURCE_PAT

    user = await get_current_user_from_request(request)

    if getattr(request.state, "auth_source", None) in {AUTH_SOURCE_PAT, AUTH_SOURCE_AUTH_DISABLED}:
        # PAT-authenticated callers must not alter auth state (#4849 point 6);
        # auth-disabled mode has no passwords to change.
        if getattr(request.state, "auth_source", None) == AUTH_SOURCE_PAT:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Password changes require interactive session authentication",
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=AuthErrorResponse(
                code=AuthErrorCode.INVALID_CREDENTIALS,
                message="Password changes are not available when DEER_FLOW_AUTH_DISABLED=1.",
            ).model_dump(),
        )

    if user.password_hash is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=AuthErrorResponse(code=AuthErrorCode.INVALID_CREDENTIALS, message="OAuth users cannot change password").model_dump())

    if not await verify_password_async(body.current_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=AuthErrorResponse(code=AuthErrorCode.INVALID_CREDENTIALS, message="Current password is incorrect").model_dump())

    provider = get_local_provider()

    # Update email if provided
    if body.new_email is not None:
        existing = await provider.get_user_by_email(body.new_email)
        if existing and str(existing.id) != str(user.id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=AuthErrorResponse(code=AuthErrorCode.EMAIL_ALREADY_EXISTS, message="Email already in use").model_dump())
        user.email = body.new_email

    # Update password + bump version
    user.password_hash = await hash_password_async(body.new_password)
    user.token_version += 1

    # Clear setup flag if this is the setup flow
    if user.needs_setup and body.new_email is not None:
        user.needs_setup = False

    await provider.update_user(user)

    # 只记录账户 ID 与固定动作码，不把新密码、密码摘要或可选邮箱写入产品审计。
    await notify_action_audit(
        request,
        action="auth.password.change",
        resource_type="account",
        resource_id=str(user.id),
    )

    # Re-issue cookie with new token_version
    token = create_access_token(str(user.id), token_version=user.token_version)
    _set_session_cookie(response, token, request, remember_me=body.remember_me)
    _set_csrf_cookie(response, request)

    return MessageResponse(message="Password changed successfully")


@router.get("/me", response_model=UserResponse)
async def get_me(request: Request):
    """Get current authenticated user info, including effective permissions."""
    user = await get_current_user_from_request(request)
    auth = getattr(getattr(request, "state", None), "auth", None)
    if auth is not None:
        # AuthMiddleware already resolved the per-request permission set (with
        # PAT-scope intersection and internal-caller semantics applied) — reuse
        # it instead of evaluating the provider a second time.
        permissions: list[str] = list(auth.permissions)
    else:
        # Middleware-less composition: resolve exactly as _authenticate does.
        from app.gateway.authz import resolve_route_permissions_for_request

        permissions = await resolve_route_permissions_for_request(request, user)
    return UserResponse(
        id=str(user.id),
        email=user.email,
        system_role=user.system_role,
        needs_setup=user.needs_setup,
        oauth_provider=user.oauth_provider,
        permissions=permissions,
    )


def _resolve_oidc_provider_config(provider_id: object) -> OIDCProviderConfig | None:
    """按 provider ID 读取 config.yaml 的 OIDC provider 配置；缺失返回 None。"""
    from deerflow.config.app_config import get_app_config

    if not isinstance(provider_id, str) or not provider_id:
        return None
    return get_app_config().auth.oidc.providers.get(provider_id)


async def _fetch_iam_resource_tree(api_base_url: str, access_token: str, client_id: str) -> list[dict]:
    """调用 IAM ``GET /api/v1/authorization/my-resources``，返回原始资源树。

    与登录链路同用 httpx（只遵循环境变量代理），保证「能登录就能取到资源树」。
    应用身份以服务端验签的 access token 为准；client_id 只做一致性校验。
    任何传输/契约失败抛异常，由调用端点折叠为「未受控」降级；异常信息只含状态码，
    不回显响应体。
    """
    endpoint = api_base_url.rstrip("/") + "/api/v1/authorization/my-resources"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0)) as client:
            response = await client.get(
                endpoint,
                params={"client_id": client_id},
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(f"IAM my-resources failed: HTTP {exc.response.status_code}") from None
    except httpx.RequestError:
        raise RuntimeError("IAM my-resources is unavailable") from None
    except ValueError:
        raise RuntimeError("IAM returned an invalid resources response") from None
    if not isinstance(body, list):
        raise RuntimeError("IAM returned an invalid resources payload")
    return body


def _collect_iam_resource_codes(tree: object, menus: list[str], buttons: list[str]) -> None:
    """深度优先收集资源树中的 menu / button 节点 code；数据规则不下发。

    按钮挂在菜单的 children 里，必须递归到底才能收全；结构异常的节点直接跳过，
    不让一个坏节点中断整棵树的收集。
    """
    if not isinstance(tree, list):
        return
    for node in tree:
        if not isinstance(node, dict):
            continue
        code = node.get("code")
        if isinstance(code, str) and code:
            if node.get("resource_type") == "menu":
                menus.append(code)
            elif node.get("resource_type") == "button":
                buttons.append(code)
        _collect_iam_resource_codes(node.get("children"), menus, buttons)


@router.get("/iam/resources", response_model=IamResourcesResponse)
async def get_iam_resources(request: Request):
    """下发当前会话的 IAM 资源授权（菜单与按钮显隐的唯一数据源）。

    - IAM 会话（provider 开启令牌加密库且令牌可读）：用服务端保管的 access
      token 调 IAM my-resources，只回传已授权的菜单码与按钮码，前端据此显隐。
    - 纯本地账号（无 IAM 身份）或 IAM 暂不可达：controlled=false，前端全量
      显示——管控只约束 IAM 会话，接口判权等其余能力不受影响。
    """
    user = await get_current_user_from_request(request)
    provider_config = _resolve_oidc_provider_config(getattr(user, "oauth_provider", None))
    if provider_config is None or getattr(provider_config, "iam_token_vault_enabled", False) is not True:
        return IamResourcesResponse()

    try:
        attributes = await load_iam_authorization_attributes(
            user=user,
            # 中间件解析会话时已把 JWT sid 落在 request.state；这里是加密库定位键。
            session_id=getattr(request.state, "iam_session_id", None),
            provider_configs={user.oauth_provider: provider_config},
            oidc_service=_get_oidc_service(),
        )
    except Exception as exc:
        # 与 logout 同口径：只记异常类型名，数据库异常可能含 SQL 细节，不输出堆栈。
        logger.warning("Could not resolve the IAM session for menu/button resources (%s)", type(exc).__name__)
        return IamResourcesResponse()
    # 令牌库返回的是 Mapping 能力对象，access token 位于 iam_access_token 键；
    # 读取时若已过期会得到空串，按未受控处理。
    credentials = attributes.get("iam_credentials")
    access_token = credentials.get("iam_access_token") if credentials is not None else None
    if not isinstance(access_token, str) or not access_token:
        return IamResourcesResponse()

    try:
        # IAM 基地址复用 OIDC issuer（同一服务，管理 API 与 OIDC 端点同源）。
        tree = await _fetch_iam_resource_tree(provider_config.issuer, access_token, provider_config.client_id)
    except Exception as exc:
        # IAM 不可达时不吞掉整个侧栏：按未受控降级，下次刷新自动恢复管控。
        # 取数函数的异常信息只含状态码，可直接记录；不输出可能携带令牌的堆栈。
        logger.warning("IAM my-resources request failed; serving menus and buttons uncontrolled: %s", exc)
        return IamResourcesResponse()

    menus: list[str] = []
    buttons: list[str] = []
    _collect_iam_resource_codes(tree, menus, buttons)
    return IamResourcesResponse(controlled=True, menus=menus, buttons=buttons)


# ── Personal Access Tokens (#4849) ────────────────────────────────────────


def require_session_source(request: Request) -> None:
    """Reject non-session credentials from auth-state-altering routes.

    PAT-authenticated callers must not manage PATs or change passwords
    (#4849 point 6): a leaked automation token could otherwise mint fresh
    long-lived credentials or lock out the human owner.
    """
    from app.gateway.auth_disabled import AUTH_SOURCE_SESSION

    if getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This endpoint requires interactive session authentication")


@router.get(
    "/admin/users",
    response_model=AdminUserPage,
    dependencies=[Depends(require_session_source)],
)
async def list_admin_users(
    request: Request,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=1_000_000),
) -> AdminUserPage:
    """List accounts for administrators without exposing password/token data."""
    await require_admin_user(request, detail="Administrator access required")
    provider = get_local_provider()
    users = await provider.list_users(limit=limit, offset=offset)
    return AdminUserPage(
        users=[
            AdminUserSummary(
                id=str(user.id),
                email=user.email,
                system_role=user.system_role,
                is_active=user.is_active,
                needs_setup=user.needs_setup,
                created_at=user.created_at,
            )
            for user in users
        ],
        total=await provider.count_users(),
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/admin/users/{user_id}",
    response_model=AdminUserStatusChange,
    dependencies=[Depends(require_session_source)],
)
async def set_admin_user_status(
    request: Request,
    user_id: str,
    body: AdminUserStatusPatch,
) -> AdminUserSummary:
    """Enable or disable an account; role changes remain outside this action."""
    await require_admin_user(request, detail="Administrator access required")
    actor = await get_current_user_from_request(request)
    if not body.is_active and str(actor.id) == user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Administrators cannot disable their own account",
        )

    try:
        user = await get_local_provider().set_user_active(user_id, body.is_active)
    except LastActiveAdminError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    active_runs_stopped = 0
    active_runs_stop_pending = 0
    active_runs_stop_failed = 0
    if not body.is_active:
        # 账号状态先持久化以阻止新认证，再中止已启动的 run。多 Gateway 部署
        # 通过 RunManager 的持久租约传递取消信号，不能只清本进程中的任务。
        run_manager = getattr(request.app.state, "run_manager", None)
        if run_manager is None:
            active_runs_stop_failed = 1
            logger.error("Run manager is unavailable while disabling account %s", user_id)
        else:
            from deerflow.runtime import CancelOutcome

            try:
                outcomes = await run_manager.cancel_active_runs_for_user(str(user.id))
            except Exception:
                # 账号已停用；将未能检查/中止活动任务的情况显式返回管理员。
                active_runs_stop_failed = 1
                logger.exception("Unable to stop active runs for disabled account %s", user_id)
            else:
                for outcome in outcomes.values():
                    if outcome in {CancelOutcome.cancelled, CancelOutcome.taken_over}:
                        active_runs_stopped += 1
                    elif outcome == CancelOutcome.requested:
                        active_runs_stop_pending += 1
                    elif outcome in {
                        CancelOutcome.unknown,
                        CancelOutcome.not_active_locally,
                        CancelOutcome.lease_valid_elsewhere,
                    }:
                        active_runs_stop_failed += 1
                if active_runs_stop_failed:
                    logger.error(
                        "Could not confirm cancellation for %d active run(s) belonging to disabled account %s",
                        active_runs_stop_failed,
                        user_id,
                    )

    # 只把操作者、目标账号 ID、固定动作码和 Gateway trace ID 交给扩展；
    # 不记录邮箱、凭据或账号的其他个人资料。
    from deerflow_extension_api import AdminActionEvent

    from deerflow.extensions.notify import notify_admin_action
    from deerflow.trace_context import ensure_trace_id

    extensions = getattr(request.app.state, "extensions", None)
    if extensions is not None:
        await notify_admin_action(
            extensions,
            AdminActionEvent(
                actor_user_id=str(actor.id),
                action=("account.status.enable" if body.is_active else "account.status.disable"),
                resource_type="account",
                resource_id=str(user.id),
                outcome="success",
                occurred_at=datetime.now(UTC),
                request_id=ensure_trace_id(),
            ),
        )

    if not body.is_active:
        # Pausing is best-effort across the separate task repository; every
        # scheduler dispatch also checks the owner account before admission.
        task_repo = getattr(request.app.state, "scheduled_task_repo", None)
        if task_repo is not None:
            try:
                for task in await task_repo.list_by_user(user_id):
                    if task.get("status") not in {"enabled", "running"}:
                        continue
                    await task_repo.pause_with_queue_cancellation(
                        str(task["id"]),
                        user_id=user_id,
                        error="scheduled task paused because its owner account was disabled",
                        now=datetime.now(UTC),
                        allow_executing=True,
                    )
            except Exception:
                # The account is already disabled, and the dispatch-time owner
                # check remains authoritative if this convenience pause fails.
                logger.exception("Unable to pause scheduled tasks for a disabled account")

    return AdminUserStatusChange(
        id=str(user.id),
        email=user.email,
        system_role=user.system_role,
        is_active=user.is_active,
        needs_setup=user.needs_setup,
        created_at=user.created_at,
        active_runs_stopped=active_runs_stopped,
        active_runs_stop_pending=active_runs_stop_pending,
        active_runs_stop_failed=active_runs_stop_failed,
    )


class PATCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=PAT_MAX_NAME_LENGTH)
    scopes: list[str] = Field(min_length=1)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)  # None = never expires

    @field_validator("name")
    @classmethod
    def _strip_and_require_non_empty_name(cls, value: str) -> str:
        # A whitespace-only name passes min_length but would persist as an
        # empty label; the trimmed value is what gets stored and shown.
        stripped = value.strip()
        if not stripped:
            raise ValueError("PAT name must contain at least one non-whitespace character")
        return stripped


class PATCreatedResponse(BaseModel):
    """Create response — ``token`` is the raw show-once credential."""

    id: str
    name: str
    scopes: list[str]
    expires_at: str | None
    created_at: str
    token: str


class PATSummaryResponse(BaseModel):
    id: str
    name: str
    scopes: list[str]
    expires_at: str | None
    last_used_at: str | None
    created_at: str
    revoked_at: str | None


def _pat_summary(record: dict) -> PATSummaryResponse:
    return PATSummaryResponse(
        id=str(record["id"]),
        name=str(record["name"]),
        scopes=list(record.get("scopes") or []),
        expires_at=str(record["expires_at"]) if record.get("expires_at") else None,
        last_used_at=str(record["last_used_at"]) if record.get("last_used_at") else None,
        created_at=str(record["created_at"]),
        revoked_at=str(record["revoked_at"]) if record.get("revoked_at") else None,
    )


@router.post("/pats", status_code=status.HTTP_201_CREATED, response_model=PATCreatedResponse, dependencies=[Depends(require_session_source)])
async def create_pat(request: Request, body: PATCreateRequest):
    """Create a personal access token for the session user.

    The raw token is returned exactly once and cannot be retrieved again;
    only its SHA-256 digest is persisted.
    """
    from datetime import UTC, datetime, timedelta

    from app.gateway.auth.pat import generate_pat_token, pat_token_digest, validate_scopes
    from app.gateway.deps import get_pat_repo

    user = await get_current_user_from_request(request)
    try:
        scopes = validate_scopes(body.scopes)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    token = generate_pat_token()
    expires_at = datetime.now(UTC) + timedelta(days=body.expires_in_days) if body.expires_in_days is not None else None
    record = await get_pat_repo(request).create(
        user_id=str(user.id),
        name=body.name.strip(),
        scopes=scopes,
        token_digest=pat_token_digest(token),
        expires_at=expires_at,
    )
    # 只审计已持久化的令牌 ID；名称、权限范围和只返回一次的密钥都不进入事件。
    await notify_action_audit(
        request,
        action="auth.pat.create",
        resource_type="personal_access_token",
        resource_id=str(record["id"]),
    )
    return PATCreatedResponse(
        id=str(record["id"]),
        name=str(record["name"]),
        scopes=list(record.get("scopes") or []),
        expires_at=str(record["expires_at"]) if record.get("expires_at") else None,
        created_at=str(record["created_at"]),
        token=token,
    )


@router.get("/pats", response_model=list[PATSummaryResponse], dependencies=[Depends(require_session_source)])
async def list_pats(request: Request):
    """List the session user's tokens. Never returns digests or raw tokens."""
    from app.gateway.deps import get_pat_repo

    user = await get_current_user_from_request(request)
    records = await get_pat_repo(request).list_for_user(str(user.id))
    return [_pat_summary(record) for record in records]


@router.delete("/pats/{pat_id}", response_model=MessageResponse, dependencies=[Depends(require_session_source)])
async def revoke_pat(request: Request, pat_id: str):
    """Revoke one of the session user's tokens. Revocation is immediate."""
    from app.gateway.deps import get_pat_repo

    user = await get_current_user_from_request(request)
    revoked = await get_pat_repo(request).revoke(pat_id, str(user.id))
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")
    # 令牌不存在或不属于当前用户时，上面已经返回 404；只有成功撤销才写审计。
    await notify_action_audit(
        request,
        action="auth.pat.revoke",
        resource_type="personal_access_token",
        resource_id=pat_id,
    )
    return MessageResponse(message="Token revoked")


# Per-IP cache: ip → (timestamp, result_dict).
# Returns the cached result within the TTL instead of 429, because
# the answer (whether an admin exists) rarely changes and returning
# 429 breaks multi-tab / post-restart reconnection storms.
_SETUP_STATUS_CACHE: dict[str, tuple[float, dict]] = {}
_SETUP_STATUS_CACHE_TTL_SECONDS = 60
_MAX_TRACKED_SETUP_STATUS_IPS = 10000
_SETUP_STATUS_INFLIGHT: dict[str, asyncio.Task[dict]] = {}
_SETUP_STATUS_INFLIGHT_GUARD = asyncio.Lock()


@router.get("/setup-status")
async def setup_status(request: Request):
    """Check if an admin account exists. Returns needs_setup=True when no admin exists."""
    client_ip = _get_client_ip(request)
    now = time.time()

    # Return cached result when within TTL — avoids 429 on multi-tab reconnection.
    cached = _SETUP_STATUS_CACHE.get(client_ip)
    if cached is not None:
        cached_time, cached_result = cached
        if now - cached_time < _SETUP_STATUS_CACHE_TTL_SECONDS:
            return cached_result

    async with _SETUP_STATUS_INFLIGHT_GUARD:
        # Recheck cache after waiting for the inflight guard.
        now = time.time()
        cached = _SETUP_STATUS_CACHE.get(client_ip)
        if cached is not None:
            cached_time, cached_result = cached
            if now - cached_time < _SETUP_STATUS_CACHE_TTL_SECONDS:
                return cached_result

        task = _SETUP_STATUS_INFLIGHT.get(client_ip)
        if task is None:
            # Evict stale entries when dict grows too large to bound memory usage.
            if len(_SETUP_STATUS_CACHE) >= _MAX_TRACKED_SETUP_STATUS_IPS:
                cutoff = now - _SETUP_STATUS_CACHE_TTL_SECONDS
                stale = [k for k, (t, _) in _SETUP_STATUS_CACHE.items() if t < cutoff]
                for k in stale:
                    del _SETUP_STATUS_CACHE[k]
                if len(_SETUP_STATUS_CACHE) >= _MAX_TRACKED_SETUP_STATUS_IPS:
                    by_time = sorted(_SETUP_STATUS_CACHE.items(), key=lambda entry: entry[1][0])
                    for k, _ in by_time[: len(by_time) // 2]:
                        del _SETUP_STATUS_CACHE[k]

            async def _compute_setup_status() -> dict:
                admin_count = await get_local_provider().count_admin_users()
                return {"needs_setup": admin_count == 0, "registration_enabled": _local_registration_enabled(), "iam_registration_url": _iam_registration_url()}

            task = asyncio.create_task(_compute_setup_status())
            _SETUP_STATUS_INFLIGHT[client_ip] = task

    try:
        result = await task
    finally:
        async with _SETUP_STATUS_INFLIGHT_GUARD:
            if _SETUP_STATUS_INFLIGHT.get(client_ip) is task:
                del _SETUP_STATUS_INFLIGHT[client_ip]

    # Cache only the stable "initialized" result to avoid stale setup redirects.
    if result["needs_setup"] is False:
        _SETUP_STATUS_CACHE[client_ip] = (time.time(), result)
    else:
        _SETUP_STATUS_CACHE.pop(client_ip, None)
    return result


class InitializeAdminRequest(BaseModel):
    """Request model for first-boot admin account creation."""

    email: EmailStr
    password: str = Field(..., min_length=8)
    remember_me: bool = True

    _strong_password = field_validator("password")(classmethod(lambda cls, v: _validate_strong_password(v)))


@router.post("/initialize", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def initialize_admin(request: Request, response: Response, body: InitializeAdminRequest):
    """Create the first admin account on initial system setup.

    Only callable when no admin exists. Returns 409 Conflict if an admin
    already exists.

    On success, the admin account is created with ``needs_setup=False`` and
    the session cookie is set.
    """
    admin_count = await get_local_provider().count_admin_users()
    if admin_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=AuthErrorResponse(code=AuthErrorCode.SYSTEM_ALREADY_INITIALIZED, message="System already initialized").model_dump(),
        )

    try:
        user = await get_local_provider().create_user(email=body.email, password=body.password, system_role="admin", needs_setup=False)
    except ValueError:
        admin_count = await get_local_provider().count_admin_users()
        if admin_count == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=AuthErrorResponse(code=AuthErrorCode.EMAIL_ALREADY_EXISTS, message="Email already registered").model_dump(),
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=AuthErrorResponse(code=AuthErrorCode.SYSTEM_ALREADY_INITIALIZED, message="System already initialized").model_dump(),
        )

    token = create_access_token(str(user.id), token_version=user.token_version)
    _set_session_cookie(response, token, request, remember_me=body.remember_me)

    # 首次初始化是匿名入口，明确以本次刚创建的管理员账号作为事件操作者。
    await notify_action_audit(
        request,
        action="auth.admin.initialize",
        resource_type="account",
        resource_id=str(user.id),
        actor_user_id=str(user.id),
    )

    return UserResponse(id=str(user.id), email=user.email, system_role=user.system_role, oauth_provider=user.oauth_provider)


# ── OIDC / SSO Endpoints ────────────────────────────────────────────────

_OIDC_PROVIDER_KEY_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _get_oidc_service() -> OIDCService:
    """Get (or create) the singleton OIDC service instance."""
    if not hasattr(_get_oidc_service, "_instance"):
        _get_oidc_service._instance = OIDCService()  # type: ignore[attr-defined]
    return _get_oidc_service._instance  # type: ignore[attr-defined]


async def close_oidc_service() -> None:
    service = getattr(_get_oidc_service, "_instance", None)
    if service is not None:
        await service.close()
        delattr(_get_oidc_service, "_instance")


def _set_csrf_cookie(response: Response, request: Request) -> None:
    """Set the CSRF double-submit cookie (needed for GET-based OIDC callback)."""
    csrf_token = generate_csrf_token()
    secure, max_age = auth_csrf_cookie_settings(request)
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,  # Must be JS-readable for Double Submit Cookie pattern
        secure=secure,
        samesite="strict",
        # Persist for the same lifetime as the access_token (see _set_session_cookie)
        # so the double-submit pair is evicted together, never leaving a logged-in
        # session whose csrf_token was dropped (e.g. iOS Safari PWA termination).
        max_age=max_age,
    )


def _resolve_oidc_redirect_uri(request: Request, provider_id: str, provider_config: OIDCProviderConfig) -> str:
    """Resolve the redirect URI for an OIDC provider.

    Prefers the explicitly configured ``redirect_uri``. Falls back to
    constructing one from the request's own base URL for development.
    """
    if provider_config.redirect_uri:
        return provider_config.redirect_uri

    # Development fallback: build from the request's proxy-aware origin (honors
    # Forwarded / X-Forwarded-* the same way CSRF origin checks do) rather than
    # the raw Host header, so a spoofed Host cannot steer the IdP redirect_uri
    # and the scheme reflects the real client-facing protocol behind a proxy.
    origin = _request_origin(request)
    if not origin:
        origin = f"{request.url.scheme}://{request.headers.get('host', 'localhost:8001')}"
    return f"{origin}/api/v1/auth/callback/{provider_id}"


@router.get("/providers")
async def list_auth_providers():
    """List enabled SSO providers for the login page.

    Returns only safe frontend metadata — no secrets, endpoints, or
    internal configuration.
    """
    from deerflow.config.app_config import get_app_config

    app_config = get_app_config()
    oidc_config = app_config.auth.oidc

    if not oidc_config.enabled:
        return {"providers": []}

    providers = []
    for provider_id, provider_cfg in oidc_config.providers.items():
        providers.append(
            {
                "id": provider_id,
                "display_name": provider_cfg.display_name,
                "type": "oidc",
            }
        )
    return {"providers": providers}


@router.get("/oauth/{provider}")
async def oauth_login(
    request: Request,
    provider: str,
    next: str | None = None,  # noqa: A002 (shadowing built-in is intentional — this is the query param name)
    remember_me: bool = True,
):
    """Initiate OIDC login flow.

    Redirects to the OIDC provider's authorization URL with state, nonce,
    and PKCE parameters. The ``next`` query parameter specifies where to
    redirect after successful login (default: /workspace).
    """
    from deerflow.config.app_config import get_app_config

    app_config = get_app_config()
    oidc_config = app_config.auth.oidc

    if not oidc_config.enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO authentication is not enabled")

    if not _OIDC_PROVIDER_KEY_RE.match(provider):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid provider ID")

    provider_config = oidc_config.providers.get(provider)
    if not provider_config:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown SSO provider: {provider}")

    # Validate `next` / open redirect prevention
    redirect_path = validate_next_param(next) or "/workspace"

    # Resolve redirect URI
    redirect_uri = _resolve_oidc_redirect_uri(request, provider, provider_config)

    # Generate state, nonce, PKCE
    state_value = generate_oidc_state()
    nonce_value = generate_nonce() if provider_config.nonce_enabled else None
    code_verifier = generate_code_verifier() if provider_config.pkce_enabled else None
    code_challenge = compute_code_challenge(code_verifier) if code_verifier else None

    # Get provider metadata via discovery
    overrides = {
        "authorization_endpoint": provider_config.authorization_endpoint,
        "token_endpoint": provider_config.token_endpoint,
        "userinfo_endpoint": provider_config.userinfo_endpoint,
        "jwks_uri": provider_config.jwks_uri,
    }
    service = _get_oidc_service()
    try:
        metadata = await service.discover(provider_config.issuer, overrides)
    except OIDCError as exc:
        logger.error("OIDC discovery failed for provider %s: %s", provider, exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Failed to connect to SSO provider")

    auth_url = service.build_authorization_url(
        metadata=metadata,
        client_id=provider_config.client_id,
        redirect_uri=redirect_uri,
        scopes=provider_config.scopes,
        state=state_value,
        nonce=nonce_value,
        code_challenge=code_challenge,
    )

    # Set signed state cookie
    state_payload = OIDCStatePayload(
        provider=provider,
        state=state_value,
        nonce=nonce_value,
        code_verifier=code_verifier,
        next_path=redirect_path,
        remember_me=remember_me,
    )
    redirect_response = RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    set_state_cookie(redirect_response, request, state_payload)

    return redirect_response


@router.get("/callback/{provider}")
async def oauth_callback(
    request: Request,
    provider: str,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
):
    """OIDC callback endpoint.

    Handles the OIDC provider's redirect after user authorization.
    Validates the state cookie, exchanges the code for tokens, validates
    the ID token, provisions/links the DeerFlow user, and sets the
    session cookie.
    """
    from deerflow.config.app_config import get_app_config

    app_config = get_app_config()
    oidc_config = app_config.auth.oidc

    # ── Provider error ───────────────────────────────────────────────
    if error:
        logger.warning("OIDC provider returned error for %s: %s (description: %s)", provider, error, error_description)
        redirect = _build_error_redirect(oidc_config.frontend_base_url, "sso_failed")
        return RedirectResponse(url=redirect, status_code=status.HTTP_302_FOUND)

    if not oidc_config.enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO authentication is not enabled")

    if not _OIDC_PROVIDER_KEY_RE.match(provider):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid provider ID")

    provider_config = oidc_config.providers.get(provider)
    if not provider_config:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown SSO provider: {provider}")

    if not code or not state:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing code or state parameter")

    # ── Verify state cookie ──────────────────────────────────────────
    state_payload = get_state_cookie(request, provider)
    if not state_payload:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Missing or expired OIDC state cookie")

    if not secrets.compare_digest(state_payload.state, state):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="OIDC state mismatch")

    # ── Resolve redirect URI ─────────────────────────────────────────
    redirect_uri = _resolve_oidc_redirect_uri(request, provider, provider_config)

    # ── Get metadata ─────────────────────────────────────────────────
    overrides = {
        "authorization_endpoint": provider_config.authorization_endpoint,
        "token_endpoint": provider_config.token_endpoint,
        "userinfo_endpoint": provider_config.userinfo_endpoint,
        "jwks_uri": provider_config.jwks_uri,
    }
    service = _get_oidc_service()
    try:
        metadata = await service.discover(provider_config.issuer, overrides)
    except OIDCError as exc:
        logger.error("OIDC discovery failed for provider %s during callback: %s", provider, exc)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Failed to connect to SSO provider")

    # ── Authenticate ─────────────────────────────────────────────────
    try:
        authentication = await service.authenticate_callback(
            provider_id=provider,
            metadata=metadata,
            client_id=provider_config.client_id,
            client_secret=provider_config.client_secret,
            code=code,
            redirect_uri=redirect_uri,
            code_verifier=state_payload.code_verifier,
            nonce=state_payload.nonce,
            auth_method=provider_config.token_endpoint_auth_method,
        )
        identity = authentication.identity
    except OIDCError as exc:
        logger.error("OIDC callback authentication failed for %s: %s", provider, exc)
        redirect = _build_error_redirect(oidc_config.frontend_base_url, "sso_failed")
        return RedirectResponse(url=redirect, status_code=status.HTTP_302_FOUND)

    # ── Provision / link user ────────────────────────────────────────
    try:
        result = await get_or_provision_oidc_user(provider, provider_config, identity, get_local_provider())
    except HTTPException as exc:
        error_map = {
            status.HTTP_403_FORBIDDEN: "sso_not_allowed",
            status.HTTP_409_CONFLICT: "sso_account_exists",
        }
        error_code = error_map.get(exc.status_code, "sso_failed")
        logger.warning("OIDC user provisioning failed for %s (%s): %s", identity.email, provider, exc.detail)
        redirect = _build_error_redirect(oidc_config.frontend_base_url, error_code)
        return RedirectResponse(url=redirect, status_code=status.HTTP_302_FOUND)

    user = result["user"]

    if result.get("created") is True:
        # OIDC 首次开通在认证回调中完成；仅在仓储明确返回新建后审计账号 ID。
        await notify_action_audit(
            request,
            action="auth.oidc.provision",
            resource_type="account",
            resource_id=str(user.id),
            actor_user_id=str(user.id),
        )
    elif result.get("created") is False:
        # 已有关联账号的登录只记录服务端账号 ID，不记录 provider subject 或身份声明。
        await notify_action_audit(
            request,
            action="auth.oidc.login",
            resource_type="account",
            resource_id=str(user.id),
            actor_user_id=str(user.id),
        )

    # Only explicitly marked IAM providers enter the encrypted token vault.
    # Generic social OIDC providers keep their existing identity-only behavior.
    iam_session_id: str | None = None
    if provider_config.iam_token_vault_enabled:
        iam_session_id = str(uuid4())
        try:
            await persist_iam_authentication(
                user=user,
                session_id=iam_session_id,
                provider_id=provider,
                issuer=metadata.issuer,
                authentication=authentication,
            )
        except IamTokenVaultError:
            # Do not issue a local session that cannot satisfy the configured
            # IAM authorization path. Never log token-bearing exception data.
            logger.warning("Failed to prepare IAM token vault for OIDC provider %s", provider)
            redirect = _build_error_redirect(oidc_config.frontend_base_url, "sso_failed")
            return RedirectResponse(url=redirect, status_code=status.HTTP_302_FOUND)

    # ── Issue DeerFlow session ───────────────────────────────────────
    token = create_access_token(str(user.id), token_version=user.token_version, session_id=iam_session_id)

    # Revalidate as defense-in-depth if future state writers populate this target.
    redirect_target = validate_next_param(state_payload.next_path) or "/workspace"
    frontend_base = oidc_config.frontend_base_url or ""
    callback_redirect = f"{frontend_base}/auth/callback?next={urllib.parse.quote(redirect_target)}"

    redirect_response = RedirectResponse(url=callback_redirect, status_code=status.HTTP_302_FOUND)

    # Set session cookie (reuse existing helper)
    _set_session_cookie(redirect_response, token, request, remember_me=state_payload.remember_me)

    # Set CSRF cookie (callback is a GET, so CSRF middleware won't set it)
    _set_csrf_cookie(redirect_response, request)

    # Delete state cookie
    delete_state_cookie(redirect_response, request, provider)

    return redirect_response


def _build_error_redirect(frontend_base_url: str | None, error_code: str) -> str:
    """Build a frontend redirect URL with an error parameter."""
    base = frontend_base_url or ""
    return f"{base}/login?error={error_code}"


def validate_next_param(next_param: str | None) -> str | None:
    """Validate and sanitize the ``next`` redirect parameter.

    Only allows relative paths starting with ``/``. Rejects protocol-relative
    URLs (``//``), absolute URLs, URLs with embedded protocols, and backslashes
    that URL parsers may reinterpret as forward slashes.
    """
    if not next_param:
        return None
    if not next_param.startswith("/"):
        return None
    if next_param.startswith("//") or next_param.startswith("http://") or next_param.startswith("https://"):
        return None
    if "\\" in next_param:
        return None
    if ":" in next_param:
        return None
    return next_param
