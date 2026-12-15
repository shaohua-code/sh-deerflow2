import logging

from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langgraph.types import Command
from pydantic import TypeAdapter, ValidationError

from deerflow.authz.route_permissions import missing_runtime_route_permissions
from deerflow.config.agents_config import SOUL_FILENAME, AgentDisplayName, validate_agent_name
from deerflow.config.paths import get_paths
from deerflow.persistence.agents import get_agent_store
from deerflow.persistence.agents.base import AgentExistsError, AgentRevisionConflict
from deerflow.runtime.user_context import resolve_runtime_user_id
from deerflow.tools.types import Runtime

logger = logging.getLogger(__name__)
_display_name_adapter = TypeAdapter(AgentDisplayName)


@tool(parse_docstring=True)
def setup_agent(
    soul: str,
    description: str,
    runtime: Runtime,
    skills: list[str] | None = None,
) -> Command:
    """Setup the custom DeerFlow agent.

    Args:
        soul: Full SOUL.md content defining the agent's personality and behavior.
        description: One-line description of what the agent does.
        skills: Optional list of skill names this agent should use. None means use all enabled skills, empty list means no skills.
    """

    # Reject empty / whitespace-only soul before touching the filesystem.
    # Without this guard the tool would happily persist an empty SOUL.md and
    # still report success, which caused the frontend to enter the "agent
    # created" state for an unusable agent (issue #3549). Failing loud lets
    # the model retry instead of silently producing a broken artifact and,
    # together with the upstream agent_name fix, prevents the global default
    # SOUL.md from being overwritten with empty content.
    if not soul or not soul.strip():
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content="Error: soul content is empty; refusing to create agent with an empty SOUL.md",
                        tool_call_id=runtime.tool_call_id,
                        status="error",
                    )
                ]
            }
        )

    agent_name: str | None = runtime.context.get("agent_name") if runtime.context else None

    # The Gateway's HTTP agent routes are not involved in bootstrap writes:
    # this tool persists directly to the configured agent store. Enforce the
    # same permissions from the Gateway's server-owned run snapshot.
    required_permissions = ("agents:read", "agents:write") if agent_name else ("agents:admin",)
    missing_permissions = missing_runtime_route_permissions(runtime, required_permissions)
    if missing_permissions:
        return Command(
            update={
                "messages": [
                    ToolMessage(
                        content=f"Error: this operation requires {', '.join(missing_permissions)}.",
                        tool_call_id=runtime.tool_call_id,
                        status="error",
                    )
                ]
            }
        )

    try:
        agent_name = validate_agent_name(agent_name)
        if agent_name:
            context = runtime.context or {}
            create_only = context.get("is_bootstrap") is True and context.get("bootstrap_create_only") is True
            # The older setup flow can update an existing definition. The
            # creation wizard always uses a create-only transaction.
            user_id = resolve_runtime_user_id(runtime)
            config_data: dict = {"name": agent_name}
            store = get_agent_store()
            existing = None
            if not create_only:
                try:
                    existing = store.read_definition(agent_name, user_id=user_id)
                except FileNotFoundError:
                    pass
            if existing is None:
                if context.get("is_bootstrap") is True and context.get("bootstrap_display_name") is not None:
                    try:
                        display_name = _display_name_adapter.validate_python(context["bootstrap_display_name"], strict=True)
                    except ValidationError:
                        return Command(update={"messages": [ToolMessage("Invalid agent display name.", tool_call_id=runtime.tool_call_id, status="error")]})
                    if display_name:
                        config_data["display_name"] = display_name
            else:
                config_data.update(existing.config.model_dump(exclude_unset=True, exclude={"name"}))
            if description:
                config_data["description"] = description
            if skills is not None:
                config_data["skills"] = skills
            if create_only:
                store.create(agent_name, config_data, soul, user_id=user_id)
            else:
                store.update(agent_name, config_data, soul, user_id=user_id, expected_revision=existing.revision if existing else None)
        else:
            # Default agent (no agent_name): SOUL.md lives at the global base
            # dir. It is not a custom-agent record, so it stays file-based
            # regardless of the agent-storage backend.
            paths = get_paths()
            paths.base_dir.mkdir(parents=True, exist_ok=True)
            (paths.base_dir / SOUL_FILENAME).write_text(soul, encoding="utf-8")

        logger.info(f"[agent_creator] Created agent '{agent_name}'")
        return Command(
            update={
                "created_agent_name": agent_name,
                "messages": [ToolMessage(content=f"Agent '{agent_name}' created successfully!", tool_call_id=runtime.tool_call_id)],
            }
        )

    except AgentExistsError:
        return Command(update={"messages": [ToolMessage("An agent with this ID already exists.", tool_call_id=runtime.tool_call_id, status="error")]})
    except AgentRevisionConflict:
        return Command(update={"messages": [ToolMessage("The agent configuration changed. Reload it before saving.", tool_call_id=runtime.tool_call_id, status="error")]})
    except ValueError as e:
        return Command(update={"messages": [ToolMessage(content=f"Error: {e}", tool_call_id=runtime.tool_call_id, status="error")]})
    except Exception as e:
        logger.error(f"[agent_creator] Failed to create agent '{agent_name}': {e}", exc_info=True)
        return Command(update={"messages": [ToolMessage(content="Error: could not save the agent.", tool_call_id=runtime.tool_call_id, status="error")]})
