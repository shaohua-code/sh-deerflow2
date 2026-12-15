"""CRUD API for custom agents."""

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.gateway.action_audit import notify_action_audit
from app.gateway.agent_deletion import delete_agent_with_memory_cancel
from app.gateway.auth.pat import agent_token_scope, generate_agent_token, pat_token_digest
from app.gateway.auth_disabled import AUTH_SOURCE_PAT, AUTH_SOURCE_SESSION
from app.gateway.authz import require_iam_data_scope_for_request, require_permission, supports_agent_application_tokens
from app.gateway.deps import get_pat_repo, get_run_manager, get_stream_bridge
from app.gateway.run_models import RunCreateRequest
from app.gateway.services import start_run, wait_for_run_completion
from deerflow.config.agents_api_config import get_agents_api_config
from deerflow.config.agents_config import (
    AGENT_NAME_PATTERN,
    AgentConfig,
    AgentDisplayName,
    AgentModelSettings,
    preserve_non_managed_fields,
)
from deerflow.config.app_config import get_app_config
from deerflow.config.extensions_config import ExtensionsConfig
from deerflow.config.paths import get_paths
from deerflow.persistence.agents import AgentDeleteOutcome, AgentExistsError, AgentStore, get_agent_store
from deerflow.persistence.agents.base import AGENT_CREATE_FINGERPRINT, AgentDefinition, AgentRevisionConflict
from deerflow.runtime.runs.schemas import RunStatus
from deerflow.runtime.user_context import get_effective_user_id
from deerflow.utils.thread_id import resolve_thread_id

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["agents"])

ReasoningEffort = Literal["low", "medium", "high"]
_CAPABILITY_FIELDS = ("tool_groups", "skills", "allowed_subagents", "mcp_servers")

# Fields carrying a custom agent's per-agent model behavior (issue #4336),
# shared by the create/update request bodies and the response so the three
# stay in lockstep. ``model`` picks the profile; the rest layer on top of it.
_MODEL_BEHAVIOR_FIELDS = ("model", "model_settings", "thinking_enabled", "reasoning_effort")


class AgentResponse(BaseModel):
    """Response model for a custom agent."""

    name: str = Field(..., description="Agent name (hyphen-case)")
    display_name: AgentDisplayName | None = Field(default=None, description="Optional Unicode display name; name remains the stable identifier")
    description: str = Field(default="", description="Agent description")
    model: str | None = Field(default=None, description="Optional model override")
    tool_groups: list[str] | None = Field(default=None, description="Optional tool group whitelist")
    mcp_servers: list[str] | None = Field(default=None, description="MCP server allowlist (null=inherit, []=none)")
    skills: list[str] | None = Field(default=None, description="Optional skill whitelist (None=all, []=none)")
    allowed_subagents: list[str] | None = Field(default=None, description="Subagent allowlist (None=all enabled, []=none)")
    model_settings: AgentModelSettings | None = Field(default=None, description="Per-agent sampling overrides (temperature / max_tokens)")
    thinking_enabled: bool | None = Field(default=None, description="Per-agent thinking-mode default (None = runtime default)")
    reasoning_effort: ReasoningEffort | None = Field(default=None, description="Per-agent reasoning-effort default (None = runtime default)")
    soul: str | None = Field(default=None, description="SOUL.md content")
    revision: str | None = None


class AgentsListResponse(BaseModel):
    """Response model for listing all custom agents."""

    agents: list[AgentResponse]


class AgentCreateRequest(BaseModel):
    """Request body for creating a custom agent."""

    name: str = Field(..., description="Agent name (must match ^[A-Za-z0-9-]+$, stored as lowercase)")
    display_name: AgentDisplayName | None = None
    description: str = Field(default="", description="Agent description")
    model: str | None = Field(default=None, description="Optional model override")
    tool_groups: list[str] | None = Field(default=None, description="Optional tool group whitelist")
    mcp_servers: list[str] | None = Field(default=None, description="MCP server allowlist (null=inherit, []=none)")
    skills: list[str] | None = Field(default=None, description="Optional skill whitelist (None=all enabled, []=none)")
    allowed_subagents: list[str] | None = Field(default=None, description="Subagent allowlist (None=all enabled, []=none)")
    model_settings: AgentModelSettings | None = Field(default=None, description="Per-agent sampling overrides (temperature / max_tokens)")
    thinking_enabled: bool | None = Field(default=None, description="Per-agent thinking-mode default (None = runtime default)")
    reasoning_effort: ReasoningEffort | None = Field(default=None, description="Per-agent reasoning-effort default (None = runtime default)")
    soul: str = Field(default="", description="SOUL.md content — agent personality and behavioral guardrails")
    creation_id: UUID | None = None


class AgentUpdateRequest(BaseModel):
    """Request body for updating a custom agent."""

    display_name: AgentDisplayName | None = Field(default=None, description="Updated display name; null clears it")
    description: str | None = Field(default=None, description="Updated description")
    model: str | None = Field(default=None, description="Updated model override")
    tool_groups: list[str] | None = Field(default=None, description="Updated tool group whitelist")
    mcp_servers: list[str] | None = Field(default=None, description="Updated MCP server allowlist (null=inherit, []=none)")
    skills: list[str] | None = Field(default=None, description="Updated skill whitelist (None=all, []=none)")
    allowed_subagents: list[str] | None = Field(default=None, description="Updated subagent allowlist (None=all, []=none)")
    model_settings: AgentModelSettings | None = Field(default=None, description="Updated per-agent sampling overrides")
    thinking_enabled: bool | None = Field(default=None, description="Updated per-agent thinking-mode default")
    reasoning_effort: ReasoningEffort | None = Field(default=None, description="Updated per-agent reasoning-effort default")
    soul: str | None = Field(default=None, description="Updated SOUL.md content")
    revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _validate_agent_name(name: str) -> None:
    """Validate agent name against allowed pattern.

    Args:
        name: The agent name to validate.

    Raises:
        HTTPException: 422 if the name is invalid.
    """
    if not AGENT_NAME_PATTERN.fullmatch(name):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid agent name '{name}'. Must match ^[A-Za-z0-9-]+$ (letters, digits, and hyphens only).",
        )


def _normalize_agent_name(name: str) -> str:
    """Normalize agent name to lowercase for filesystem storage."""
    return name.lower()


def _require_agents_api_enabled() -> None:
    """Reject access unless the custom-agent management API is explicitly enabled."""
    if not get_agents_api_config().enabled:
        raise HTTPException(
            status_code=403,
            detail=("Custom-agent management API is disabled. Set agents_api.enabled=true to expose agent and user-profile routes over HTTP."),
        )


def _validate_model_exists(model: str | None) -> None:
    """Reject an agent ``model`` that is not a configured profile.

    Mirrors the ``update_agent`` harness tool: without this, an unknown model
    silently falls back to the default at runtime and the user sees confusing
    repeated warnings on every later turn instead of an actionable error here.
    ``None``/empty means "use the global default" and is always allowed.

    Best-effort: if the app config cannot be loaded (e.g. no ``config.yaml`` on
    disk in a bare/test deployment), skip the check rather than failing the
    write — the runtime still falls back to the default for an unknown model.
    """
    if not model:
        return
    try:
        app_config = get_app_config()
    except Exception:
        logger.warning("Could not load app config to validate agent model %r; skipping model existence check.", model)
        return
    if app_config.get_model_config(model) is None:
        raise HTTPException(status_code=422, detail=f"Unknown model '{model}'. Use a model name defined under `models:` in config.yaml.")


def _merge_model_settings_update(value: AgentModelSettings, existing: AgentModelSettings | None) -> dict:
    """Merge an explicit ``model_settings`` update with existing sub-fields.

    The top-level ``model_settings`` key is optional in update requests:
    omitted means "preserve the current block", while explicit ``null`` means
    "clear the block". Inside the block, omitted sub-fields should behave the
    same way. This lets API callers update only ``temperature`` without
    accidentally clearing an existing ``max_tokens``.
    """
    merged = existing.model_dump(exclude_none=True) if existing is not None else {}
    for field in value.model_fields_set:
        field_value = getattr(value, field)
        if field_value is None:
            merged.pop(field, None)
        else:
            merged[field] = field_value
    return merged


def _apply_model_behavior(config_data: dict, source: BaseModel, existing: AgentConfig | None = None) -> None:
    """Write the model-behavior fields (issue #4336) onto ``config_data``.

    Only fields explicitly set on ``source`` (``model_fields_set``) are taken
    from it; the rest fall back to ``existing`` (on update) so an omitted field
    is preserved rather than cleared. A resulting ``None`` is dropped so the
    persisted YAML stays minimal and "unset" round-trips cleanly.
    """
    for field in _MODEL_BEHAVIOR_FIELDS:
        if field in source.model_fields_set:
            value = getattr(source, field)
        else:
            value = getattr(existing, field, None) if existing is not None else None
        if value is None:
            continue
        if field == "model_settings" and isinstance(value, AgentModelSettings):
            dumped_settings = _merge_model_settings_update(value, existing.model_settings if existing is not None else None)
            if dumped_settings:
                config_data[field] = dumped_settings
            continue
        config_data[field] = value.model_dump(exclude_none=True) if isinstance(value, BaseModel) else value


def _agent_config_to_response(definition: AgentDefinition) -> AgentResponse:
    """Convert AgentConfig to AgentResponse."""
    agent_cfg = definition.config
    return AgentResponse(
        name=agent_cfg.name,
        display_name=agent_cfg.display_name,
        description=agent_cfg.description,
        model=agent_cfg.model,
        tool_groups=agent_cfg.tool_groups,
        mcp_servers=agent_cfg.mcp_servers,
        skills=agent_cfg.skills,
        allowed_subagents=agent_cfg.allowed_subagents,
        model_settings=agent_cfg.model_settings,
        thinking_enabled=agent_cfg.thinking_enabled,
        reasoning_effort=agent_cfg.reasoning_effort,
        soul=definition.soul or "",
        revision=definition.revision,
    )


@router.get(
    "/agents",
    response_model=AgentsListResponse,
    summary="List Custom Agents",
    description="List all custom agents available in the agents directory, including their soul content.",
)
@require_permission("agents", "read", request_parameter="http_request")
async def list_agents(http_request: Request = None) -> AgentsListResponse:
    """List all custom agents.

    Returns:
        List of all custom agents with their metadata and soul content.
    """
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(http_request, None, target="agents:read")

    user_id = get_effective_user_id()

    def _list() -> AgentsListResponse:
        definitions = get_agent_store().list_definitions(user_id=user_id)
        return AgentsListResponse(agents=[_agent_config_to_response(definition) for definition in definitions])

    try:
        return await asyncio.to_thread(_list)
    except Exception as e:
        logger.error(f"Failed to list agents: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to list agents: {str(e)}")


@router.get(
    "/agents/check",
    summary="Check Agent Name",
    description="Validate an agent name and check if it is available (case-insensitive).",
)
@require_permission("agents", "read", request_parameter="http_request")
async def check_agent_name(name: str | None = None, http_request: Request = None) -> dict:
    """Check whether an agent name is valid and not yet taken.

    Args:
        name: The agent name to check.

    Returns:
        ``{"available": true/false, "name": "<normalized>"}``

    Raises:
        HTTPException: 422 if the name is invalid.
    """
    if name is None:
        # The historical name-check route also overlaps with this agent ID.
        try:
            return (await get_agent("check", http_request)).model_dump()
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            raise HTTPException(status_code=422, detail="name is required") from None
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(http_request, None, target="agents:read")
    _validate_agent_name(name)
    normalized = _normalize_agent_name(name)
    user_id = get_effective_user_id()

    # Availability is defined by the active backend and stays consistent with
    # create()'s conflict rule (file: per-user or legacy dir; db: a row). The
    # exists() probe is filesystem IO / a DB round trip, so keep it off the loop.
    def _exists() -> bool:
        return get_agent_store().exists(normalized, user_id=user_id)

    exists = await asyncio.to_thread(_exists)
    return {"available": not exists, "name": normalized}


class AgentCapabilities(BaseModel):
    tool_groups: list[str]
    mcp_servers: list[str]


@router.get("/agents/capabilities/catalog", response_model=AgentCapabilities)
@require_permission("agents", "read")
async def get_agent_capabilities(request: Request) -> AgentCapabilities:
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(request, None, target="agents:read")

    def _catalog() -> AgentCapabilities:
        config = get_app_config()
        groups = {group.name for group in config.tool_groups} | {tool.group for tool in config.tools}
        return AgentCapabilities(tool_groups=sorted(groups), mcp_servers=sorted(ExtensionsConfig.from_file().get_enabled_mcp_servers()))

    return await asyncio.to_thread(_catalog)


@router.get(
    "/agents/{name}",
    response_model=AgentResponse,
    summary="Get Custom Agent",
    description="Retrieve details and SOUL.md content for a specific custom agent.",
)
@require_permission("agents", "read", request_parameter="http_request")
async def get_agent(name: str, http_request: Request = None) -> AgentResponse:
    """Get a specific custom agent by name.

    Args:
        name: The agent name.

    Returns:
        Agent details including SOUL.md content.

    Raises:
        HTTPException: 404 if agent not found.
    """
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(http_request, None, target="agents:read")
    _validate_agent_name(name)
    name = _normalize_agent_name(name)
    user_id = get_effective_user_id()

    def _get() -> AgentResponse:
        # Worker thread: config read + SOUL read must stay off the event loop.
        definition = get_agent_store().read_definition(name, user_id=user_id)
        return _agent_config_to_response(definition)

    try:
        return await asyncio.to_thread(_get)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
    except Exception as e:
        logger.error(f"Failed to get agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to get agent: {str(e)}")


@router.post(
    "/agents",
    response_model=AgentResponse,
    status_code=201,
    summary="Create Custom Agent",
    description="Create a new custom agent with its config and SOUL.md.",
)
@require_permission("agents", "write", request_parameter="http_request")
@require_permission("agents", "read", request_parameter="http_request")
async def create_agent_endpoint(request: AgentCreateRequest, http_request: Request = None) -> AgentResponse:
    """Create a new custom agent.

    Args:
        request: The agent creation request.

    Returns:
        The created agent details.

    Raises:
        HTTPException: 409 if agent already exists, 422 if name is invalid.
    """
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(http_request, None, target="agents:read")
    await require_iam_data_scope_for_request(http_request, None, target="agents:write", action="write")
    _validate_agent_name(request.name)
    _validate_model_exists(request.model)
    normalized_name = _normalize_agent_name(request.name)
    user_id = get_effective_user_id()

    # Config document — only the fields the caller set, matching the historical
    # writer (an omitted field stays absent rather than being materialized).
    config_data: dict = {"name": normalized_name}
    if request.display_name:
        config_data["display_name"] = request.display_name
    if request.description:
        config_data["description"] = request.description
    for field in _CAPABILITY_FIELDS:
        if (value := getattr(request, field)) is not None:
            config_data[field] = value
    # model / model_settings / thinking_enabled / reasoning_effort (issue #4336).
    _apply_model_behavior(config_data, request)
    fingerprint = hashlib.sha256(request.model_copy(update={"name": normalized_name}).model_dump_json(exclude_none=True).encode()).hexdigest() if request.creation_id is not None else None
    if fingerprint is not None:
        config_data[AGENT_CREATE_FINGERPRINT] = fingerprint

    def _create_agent() -> tuple[AgentResponse, bool]:
        # Worker thread: existence checks + persistence (file IO or a DB round
        # trip) must stay off the event loop.
        store = get_agent_store()
        try:
            store.create(normalized_name, config_data, request.soul, user_id=user_id)
        except AgentExistsError as conflict:
            if fingerprint is None:
                raise
            try:
                definition = store.read_definition(normalized_name, user_id=user_id)
            except FileNotFoundError:
                raise conflict from None
            if definition.create_fingerprint != fingerprint:
                raise
            return _agent_config_to_response(definition), False
        definition = store.read_definition(normalized_name, user_id=user_id)
        return _agent_config_to_response(definition), True

    try:
        response, created = await asyncio.to_thread(_create_agent)
        if created and http_request is not None:
            # 审计只记录稳定 Agent ID 与动作码，不写入 SOUL、描述或模型配置。
            await notify_action_audit(http_request, action="custom_agent.create", resource_type="custom_agent", resource_id=normalized_name)
        return response
    except AgentExistsError:
        raise HTTPException(status_code=409, detail=f"Agent '{normalized_name}' already exists")
    except Exception as e:
        logger.error(f"Failed to create agent '{request.name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to create agent: {str(e)}")


@router.put(
    "/agents/{name}",
    response_model=AgentResponse,
    summary="Update Custom Agent",
    description="Update an existing custom agent's config and/or SOUL.md.",
)
@require_permission("agents", "write", request_parameter="http_request")
@require_permission("agents", "read", request_parameter="http_request")
async def update_agent(name: str, request: AgentUpdateRequest, http_request: Request = None) -> AgentResponse:
    """Update an existing custom agent.

    Args:
        name: The agent name.
        request: The update request (all fields optional).

    Returns:
        The updated agent details.

    Raises:
        HTTPException: 404 if agent not found.
    """
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(http_request, None, target="agents:read")
    await require_iam_data_scope_for_request(http_request, None, target="agents:write", action="write")
    _validate_agent_name(name)
    name = _normalize_agent_name(name)
    user_id = get_effective_user_id()

    try:
        store, original = await asyncio.to_thread(_get_agent_definition, name, user_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")

    def _is_legacy_only_layout() -> bool:
        # Require config.yaml, not bare directory existence — a per-user agent
        # directory can exist containing only memory.json (written the first
        # time this user chats with a legacy shared agent, before this route
        # is ever called). Bare .exists() would miss that case and let this
        # fall through to a silent fork of a brand-new config.yaml/SOUL.md
        # into the memory-only directory instead of blocking (mirrors
        # resolve_agent_dir's guard, see #3390). The db backend has no legacy
        # shared layout, so this file-only guard is a no-op there. The .exists()
        # probes are filesystem IO, so they run off the event loop.
        if original.identity is not None:
            return False
        paths = get_paths()
        agent_dir = paths.user_agent_dir(user_id, name)
        legacy_dir = paths.agent_dir(name)
        return not (agent_dir / "config.yaml").exists() and (legacy_dir / "config.yaml").exists()

    if await asyncio.to_thread(_is_legacy_only_layout):
        raise HTTPException(
            status_code=409,
            detail=(f"Agent '{name}' only exists in the legacy shared layout and is not scoped to a user. Run scripts/migrate_user_isolation.py to move legacy agents into the per-user layout before updating."),
        )

    if "model" in request.model_fields_set:
        _validate_model_exists(request.model)

    try:
        agent_cfg = original.config
        if request.revision is not None and request.revision != original.revision:
            raise AgentRevisionConflict
        # Update config if any config fields changed
        # Use model_fields_set to distinguish "field omitted" from "explicitly set to null".
        # This is critical for skills where None means "inherit all" (not "don't change").
        fields_set = request.model_fields_set
        config_changed = bool(fields_set & {"display_name", "description", *_CAPABILITY_FIELDS, *_MODEL_BEHAVIOR_FIELDS})

        updated: dict | None = None
        if config_changed:
            updated = {
                "name": agent_cfg.name,
                "description": (request.description or "") if "description" in fields_set else agent_cfg.description,
            }
            if "display_name" in fields_set:
                updated["display_name"] = request.display_name or None

            # model / model_settings / thinking_enabled / reasoning_effort:
            # take explicitly-set request fields, else preserve the existing
            # value (issue #4336).
            _apply_model_behavior(updated, request, existing=agent_cfg)

            # Carry forward every top-level AgentConfig field this route does
            # not manage (currently ``github:``, plus any future field added
            # to :class:`AgentConfig`). The harness ``update_agent`` tool uses
            # the same helper, so an operator editing the agent description
            # from the Web UI does not silently strip a hand-authored
            # ``github:`` binding — which would otherwise leave the next
            # webhook delivery unable to find the agent in the registry and
            # silently no-op.
            for key, value in preserve_non_managed_fields(agent_cfg).items():
                updated.setdefault(key, value)
            for field in _CAPABILITY_FIELDS:
                value = getattr(request if field in fields_set else agent_cfg, field)
                if value is None:
                    updated.pop(field, None)
                else:
                    updated[field] = value

        # Persist config (when changed) and/or soul (when provided) off the
        # event loop. A no-change PATCH commits nothing and re-reads current state.
        changed = updated is not None or request.soul is not None
        if changed:

            def _update_agent() -> None:
                store.update(name, updated, request.soul, user_id=user_id, expected_revision=original.revision)

            await asyncio.to_thread(_update_agent)

        logger.info(f"Updated agent '{name}'")

        def _refresh() -> AgentResponse:
            # Worker thread: re-read config + SOUL off the event loop.
            definition = store.read_definition(name, user_id=user_id)
            return _agent_config_to_response(definition)

        response = await asyncio.to_thread(_refresh)
        if changed and http_request is not None:
            # 更新审计仅携带稳定 ID；Agent 文本和运行参数留在用户数据存储中。
            await notify_action_audit(http_request, action="custom_agent.update", resource_type="custom_agent", resource_id=name)
        return response

    except AgentRevisionConflict:
        raise HTTPException(status_code=409, detail="agent_revision_conflict") from None
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to update agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update agent: {str(e)}")


def _get_agent_definition(name: str, user_id: str) -> tuple[AgentStore, AgentDefinition]:
    store = get_agent_store()
    return store, store.read_definition(name, user_id=user_id)


class AgentApplicationToken(BaseModel):
    id: str
    name: str
    expires_at: str | None


class AgentApplicationTokens(BaseModel):
    available: bool
    tokens: list[AgentApplicationToken] = Field(default_factory=list)


class AgentApplicationTokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    expires_in_days: int = Field(default=90, ge=1, le=365)


class AgentApplicationTokenCreated(AgentApplicationToken):
    token: str


def _require_application_session(request: Request) -> None:
    _require_agents_api_enabled()
    if getattr(request.state, "auth_source", None) != AUTH_SOURCE_SESSION:
        raise HTTPException(status_code=403, detail="session_required")


async def _owned_agent_definition(name: str, owner: str) -> AgentDefinition:
    _validate_agent_name(name)
    try:
        _, definition = await asyncio.to_thread(_get_agent_definition, name, owner)
        return definition
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="agent_not_found") from None


@router.get("/agents/{name}/application-tokens", response_model=AgentApplicationTokens)
@require_permission("agents", "read")
@require_permission("runs", "create")
async def list_agent_application_tokens(name: str, request: Request, response: Response) -> AgentApplicationTokens:
    _require_application_session(request)
    await require_iam_data_scope_for_request(request, None, target="agents:read")
    response.headers["Cache-Control"] = "no-store"
    owner = str(request.state.user.id)
    definition = await _owned_agent_definition(_normalize_agent_name(name), owner)
    if not definition.identity or getattr(request.app.state, "pat_repo", None) is None:
        return AgentApplicationTokens(available=False)
    records = await get_pat_repo(request).list_for_user(owner)
    scope = agent_token_scope(definition.identity)
    now = datetime.now(UTC)
    return AgentApplicationTokens(
        available=supports_agent_application_tokens(),
        tokens=[
            AgentApplicationToken(id=record["id"], name=record["name"], expires_at=record["expires_at"])
            for record in records
            if record["scopes"] == [scope] and record["revoked_at"] is None and (record["expires_at"] is None or datetime.fromisoformat(record["expires_at"]) > now)
        ],
    )


@router.post("/agents/{name}/application-tokens", response_model=AgentApplicationTokenCreated, status_code=201)
@require_permission("agents", "read")
@require_permission("agents", "write")
@require_permission("runs", "create")
async def create_agent_application_token(name: str, body: AgentApplicationTokenCreate, request: Request, response: Response) -> AgentApplicationTokenCreated:
    _require_application_session(request)
    await require_iam_data_scope_for_request(request, None, target="agents:read")
    await require_iam_data_scope_for_request(request, None, target="agents:write", action="write")
    if not supports_agent_application_tokens():
        raise HTTPException(status_code=403, detail="application_tokens_unavailable")
    owner = str(request.state.user.id)
    definition = await _owned_agent_definition(_normalize_agent_name(name), owner)
    if not definition.identity:
        raise HTTPException(status_code=409, detail="application_tokens_require_database_agent")
    token = generate_agent_token()
    record = await get_pat_repo(request).create(
        user_id=owner,
        name=body.name,
        scopes=[agent_token_scope(definition.identity)],
        token_digest=pat_token_digest(token),
        expires_at=datetime.now(UTC) + timedelta(days=body.expires_in_days),
    )
    await notify_action_audit(request, action="auth.pat.create", resource_type="personal_access_token", resource_id=record["id"])
    response.headers["Cache-Control"] = "no-store"
    return AgentApplicationTokenCreated(id=record["id"], name=record["name"], expires_at=record["expires_at"], token=token)


class AgentInvokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32_000)]


class AgentInvokeResponse(BaseModel):
    run_id: str
    thread_id: str
    status: RunStatus
    output: str | None = None
    error_code: Literal["run_failed", "run_timeout", "run_interrupted", "run_incomplete", "run_stopped", "input_required", "output_unavailable"] | None = None


@router.post("/agents/{name}/invoke", response_model=AgentInvokeResponse)
@require_permission("runs", "create")
async def invoke_agent(name: str, body: AgentInvokeRequest, request: Request, response: Response) -> AgentInvokeResponse:
    _require_agents_api_enabled()
    token_identity = getattr(request.state, "agent_token_identity", None)
    if getattr(request.state, "auth_source", None) != AUTH_SOURCE_PAT or token_identity is None:
        raise HTTPException(status_code=403, detail="application_token_required")
    if not supports_agent_application_tokens():
        raise HTTPException(status_code=403, detail="application_tokens_unavailable")
    user = request.state.user
    await require_iam_data_scope_for_request(request, user, target="runs:create", action="create")
    definition = await _owned_agent_definition(name, str(user.id))
    if definition.identity != token_identity:
        raise HTTPException(status_code=404, detail="agent_not_found")

    # Each invocation owns a fresh thread. The caller only supplies user text.
    thread_id = resolve_thread_id(None)
    try:
        record = await start_run(
            RunCreateRequest(assistant_id=name, input={"messages": [{"role": "user", "content": body.message}]}),
            thread_id,
            request,
            application_agent=definition,
        )
    except HTTPException as exc:
        if exc.status_code == 409:
            raise HTTPException(status_code=409, detail="run_admission_conflict") from None
        raise
    except Exception:
        logger.exception("Could not admit application run for thread %s", thread_id)
        raise HTTPException(status_code=503, detail="run_unavailable") from None
    completed = await wait_for_run_completion(get_stream_bridge(request), record, request, get_run_manager(request))
    response.headers["Cache-Control"] = "no-store"
    result = AgentInvokeResponse(run_id=record.run_id, thread_id=thread_id, status=record.status)
    if not completed:
        result.error_code = "run_incomplete"
    elif record.status != RunStatus.success:
        result.error_code = {
            RunStatus.timeout: "run_timeout",
            RunStatus.interrupted: "run_interrupted",
            RunStatus.error: "run_failed",
        }.get(record.status, "run_incomplete")
    elif record.application_input_required:
        result.error_code = "input_required"
    elif record.stop_reason:
        result.error_code = "run_stopped"
    elif record.application_output is None:
        result.error_code = "output_unavailable"
    else:
        result.output = record.application_output
    return result


class UserProfileResponse(BaseModel):
    """Response model for the global user profile (USER.md)."""

    content: str | None = Field(default=None, description="USER.md content, or null if not yet created")


class UserProfileUpdateRequest(BaseModel):
    """Request body for setting the global user profile."""

    content: str = Field(default="", description="USER.md content — describes the user's background and preferences")


@router.get(
    "/user-profile",
    response_model=UserProfileResponse,
    summary="Get User Profile",
    description="Read the deployment-wide USER.md file injected into all custom agents; requires agents:admin.",
)
@require_permission("agents", "admin", request_parameter="http_request")
async def get_user_profile(http_request: Request = None) -> UserProfileResponse:
    """Return the current USER.md content.

    Returns:
        UserProfileResponse with content=None if USER.md does not exist yet.
    """
    _require_agents_api_enabled()

    try:
        user_md_path = get_paths().user_md_file
        if not user_md_path.exists():
            return UserProfileResponse(content=None)
        raw = user_md_path.read_text(encoding="utf-8").strip()
        return UserProfileResponse(content=raw or None)
    except Exception as e:
        logger.error(f"Failed to read user profile: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to read user profile: {str(e)}")


@router.put(
    "/user-profile",
    response_model=UserProfileResponse,
    summary="Update User Profile",
    description="Update the deployment-wide USER.md file injected into all custom agents; requires agents:admin.",
)
@require_permission("agents", "admin", request_parameter="http_request")
async def update_user_profile(request: UserProfileUpdateRequest, http_request: Request = None) -> UserProfileResponse:
    """Create or overwrite the global USER.md.

    Args:
        request: The update request with the new USER.md content.

    Returns:
        UserProfileResponse with the saved content.
    """
    _require_agents_api_enabled()

    try:
        paths = get_paths()
        paths.base_dir.mkdir(parents=True, exist_ok=True)
        paths.user_md_file.write_text(request.content, encoding="utf-8")
        logger.info(f"Updated USER.md at {paths.user_md_file}")
        if http_request is not None:
            # USER.md 可能含个人信息，审计事件不得复制其正文或摘要。
            await notify_action_audit(http_request, action="user_profile.update", resource_type="user_profile", resource_id=None)
        return UserProfileResponse(content=request.content or None)
    except Exception as e:
        logger.error(f"Failed to update user profile: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to update user profile: {str(e)}")


@router.delete(
    "/agents/{name}",
    status_code=204,
    summary="Delete Custom Agent",
    description="Delete a custom agent and all its files (config, SOUL.md, memory).",
)
@require_permission("agents", "delete", request_parameter="http_request")
async def delete_agent(name: str, http_request: Request = None) -> None:
    """Delete a custom agent.

    Args:
        name: The agent name.

    Raises:
        HTTPException: 404 if no per-user copy exists; 409 if only a legacy
            shared copy exists (suggesting the migration script).
    """
    _require_agents_api_enabled()
    await require_iam_data_scope_for_request(http_request, None, target="agents:delete", action="delete")
    _validate_agent_name(name)
    name = _normalize_agent_name(name)
    user_id = get_effective_user_id()

    try:
        # Off the event loop: resolve store + cancel → delete → cancel-on-success
        # (get_agent_store / memory manager do blocking config and FS I/O).
        outcome = await asyncio.to_thread(_delete_agent_with_memory_cancel, name, user_id)
    except Exception as e:
        logger.error(f"Failed to delete agent '{name}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to delete agent: {str(e)}")

    if outcome == "legacy":
        raise HTTPException(
            status_code=409,
            detail=(f"Agent '{name}' only exists in the legacy shared layout and is not scoped to a user. Run scripts/migrate_user_isolation.py to move legacy agents into the per-user layout before deleting."),
        )
    if outcome == "missing":
        raise HTTPException(status_code=404, detail=f"Agent '{name}' not found")
    if outcome == "not-custom-agent":
        raise HTTPException(
            status_code=409,
            detail=(f"Directory for '{name}' contains memory data but is not a custom agent because config.yaml is missing; it was preserved."),
        )

    logger.info(f"Deleted agent '{name}'")
    if http_request is not None:
        await notify_action_audit(http_request, action="custom_agent.delete", resource_type="custom_agent", resource_id=name)


def _delete_agent_with_memory_cancel(name: str, user_id: str | None) -> AgentDeleteOutcome:
    """Cancel buffered memory, delete the agent, then cancel again on success.

    Runs entirely in a worker thread so blocking store/memory/config I/O stays
    off the event loop. Pre-delete cancel closes the debounce-timer race during
    rmtree; post-success cancel covers work enqueued mid-delete. A rejected
    delete may still drop buffered work; that update is re-fed on the next turn.
    """
    return delete_agent_with_memory_cancel(get_agent_store(), name, user_id)
