"""Real HTTP end-to-end verification for issue #2862's setup_agent path.

This test drives the **entire** FastAPI gateway through ``starlette.testclient.TestClient``:

  starlette.testclient.TestClient (real ASGI stack)
    -> AuthMiddleware (real cookie parsing, real JWT decode)
    -> /api/v1/auth/register endpoint (real password hash + sqlite write)
    -> /api/threads/{id}/runs/stream endpoint (real start_run config-assembly)
    -> background asyncio.create_task(run_agent) (real worker, real Runtime)
    -> langchain.agents.create_agent graph (real, with fake LLM)
    -> ToolNode dispatch (real)
    -> setup_agent tool (real file I/O)

The only mock is the LLM (no API key needed). Every layer that participates
in ``user_id`` propagation — auth, ContextVar, ``inject_authenticated_user_context``,
``worker._build_runtime_context``, ``Runtime.merge`` — is the real production
code path. If the chain is broken at any layer, this test fails.

This is what "真实验证" looks like for a server that lives behind authentication:
register a user, log in (cookie), POST to /runs/stream, wait for the run to
finish, then read the filesystem.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from _agent_e2e_helpers import FakeToolCallingModel, build_single_tool_call_model


def _build_fake_create_chat_model(agent_name: str):
    """Return a callable matching the real ``create_chat_model`` signature.

    Whenever the lead agent constructs a chat model during the bootstrap flow,
    we hand it a fake that emits a single setup_agent tool_call on its first
    turn, then a benign final answer on its second turn.
    """

    def fake_create_chat_model(*args: Any, **kwargs: Any) -> FakeToolCallingModel:
        return build_single_tool_call_model(
            tool_name="setup_agent",
            tool_args={
                "soul": f"# Real HTTP E2E SOUL for {agent_name}",
                "description": "real-http-e2e agent",
            },
            tool_call_id="call_real_http_1",
            final_text=f"Agent {agent_name} created via real HTTP e2e.",
        )

    return fake_create_chat_model


@pytest.fixture
def isolated_deer_flow_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Stand up an isolated DeerFlow data root + config under tmp_path.

    - Sets ``DEER_FLOW_HOME`` so paths land under tmp_path, not the real
      ``.deer-flow`` directory.
    - Stages a copy of the project's ``config.yaml`` (or ``config.example.yaml``
      on a fresh CI checkout where ``config.yaml`` is gitignored) and pins
      ``DEER_FLOW_CONFIG_PATH`` to it, so lifespan boot doesn't depend on the
      developer's local config layout.
    - Sets a placeholder OPENAI_API_KEY because the config has
      ``$OPENAI_API_KEY`` that gets resolved at parse time; the LLM itself is
      mocked, so any non-empty value works.
    """
    home = tmp_path / "deer-flow-home"
    home.mkdir()
    monkeypatch.setenv("DEER_FLOW_HOME", str(home))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-key-not-used-because-llm-is-mocked")
    monkeypatch.setenv("OPENAI_API_BASE", "https://example.invalid")

    # Hermetic config: do not depend on whether the dev machine has a real
    # ``config.yaml`` at the repo root. CI's ``actions/checkout`` only ships
    # ``config.example.yaml`` (and its ``models:`` list is commented out, so
    # AppConfig validation would reject it). Write a minimal, self-sufficient
    # config to tmp_path and pin ``DEER_FLOW_CONFIG_PATH`` to it.
    staged_config = tmp_path / "config.yaml"
    staged_config.write_text(_MINIMAL_CONFIG_YAML, encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_CONFIG_PATH", str(staged_config))
    extensions = tmp_path / "extensions_config.json"
    extensions.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("DEER_FLOW_EXTENSIONS_CONFIG_PATH", str(extensions))

    return home


# Minimal config that satisfies AppConfig + LeadAgent's _resolve_model_name.
# The model `use` path must resolve to a real class for config parsing to
# succeed; the test patches ``create_chat_model`` on the lead agent module,
# so the model is never actually instantiated. SandboxConfig.use is required
# at schema level; LocalSandboxProvider is the only sandbox that runs without
# Docker.
_MINIMAL_CONFIG_YAML = """\
log_level: info
models:
  - name: fake-test-model
    display_name: Fake Test Model
    use: langchain_openai:ChatOpenAI
    model: gpt-4o-mini
    api_key: $OPENAI_API_KEY
    base_url: $OPENAI_API_BASE
sandbox:
  use: deerflow.sandbox.local:LocalSandboxProvider
agents_api:
  enabled: true
database:
  backend: sqlite
"""


def _reset_process_singletons(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset every process-wide cache that would survive across tests.

    This fixture stands up a full FastAPI app + sqlite DB + LangGraph runtime
    inside ``tmp_path``. To get true per-test isolation we have to invalidate
    a handful of module-level caches that production normally never resets,
    so they pick up our test-only ``DEER_FLOW_HOME`` and sqlite path:

    - ``deerflow.config.app_config`` caches the parsed ``config.yaml``.
    - ``deerflow.config.paths`` caches the ``Paths`` singleton derived from
      ``DEER_FLOW_HOME`` at first access.
    - ``deerflow.persistence.engine`` caches the SQLAlchemy engine and
      session factory after the first call to ``init_engine_from_config``.

    ``raising=False`` keeps the fixture resilient if upstream renames or
    drops one of these attributes — the test will simply skip that reset
    instead of failing with a confusing AttributeError, and the next test
    to call ``get_app_config()``/``get_paths()`` will surface the real
    incompatibility loudly.
    """
    from deerflow.config import app_config as app_config_module
    from deerflow.config import paths as paths_module
    from deerflow.persistence import engine as engine_module

    for module, attr in (
        (app_config_module, "_app_config"),
        (app_config_module, "_app_config_path"),
        (app_config_module, "_app_config_mtime"),
        (paths_module, "_paths_singleton"),
        (engine_module, "_engine"),
        (engine_module, "_session_factory"),
    ):
        monkeypatch.setattr(module, attr, None, raising=False)


@pytest.fixture
def isolated_app(isolated_deer_flow_home: Path, monkeypatch: pytest.MonkeyPatch):
    """Build a fresh FastAPI app inside a clean DEER_FLOW_HOME.

    Each test gets its own sqlite DB and checkpoint store under ``tmp_path``,
    with no cross-test contamination.
    """
    return isolated_app_factory(isolated_deer_flow_home, monkeypatch)


def isolated_app_factory(isolated_deer_flow_home: Path, monkeypatch: pytest.MonkeyPatch):
    _reset_process_singletons(monkeypatch)

    # Re-resolve the config from the test-only DEER_FLOW_HOME and pin its
    # sqlite path into tmp_path so the lifespan-time engine init lands there.
    from deerflow.config import app_config as app_config_module

    cfg = app_config_module.get_app_config()
    cfg.database.sqlite_dir = str(isolated_deer_flow_home / "db")

    from app.gateway.app import create_app

    return create_app()


@pytest.mark.no_auto_user
def test_application_token_http_lifecycle(isolated_deer_flow_home, monkeypatch):
    from langchain_core.messages import AIMessage
    from starlette.testclient import TestClient

    config = isolated_deer_flow_home.parent / "config.yaml"
    config.write_text(_MINIMAL_CONFIG_YAML + "agent_storage:\n  backend: db\n", encoding="utf-8")
    app = isolated_app_factory(isolated_deer_flow_home, monkeypatch)
    reply = "你好。" * 900
    monkeypatch.setattr(
        "deerflow.agents.lead_agent.agent.create_chat_model",
        lambda *args, **kwargs: FakeToolCallingModel(responses=[AIMessage(content=f"<think>internal</think>{reply}")]),
    )
    with TestClient(app) as client:
        owner = client.post("/api/v1/auth/register", json={"email": "token-owner@example.com", "password": "strong-password-123"})
        assert owner.status_code == 201, owner.text
        session = {"X-CSRF-Token": client.cookies["csrf_token"]}
        target = "/api/agents/reviewer"
        tokens = f"{target}/application-tokens"
        invoke = f"{target}/invoke"
        definition = client.post("/api/agents", json={"name": "reviewer", "skills": [], "mcp_servers": []}, headers=session)
        assert definition.status_code == 201, definition.text
        assert client.post("/api/agents", json={"name": "other"}, headers=session).status_code == 201
        created = client.post(tokens, json={"name": "外部项目"}, headers=session)
        assert created.status_code == 201, created.text
        credential = created.json()
        bearer = {"Authorization": f"Bearer {credential['token']}"}
        listing = client.get(tokens)
        assert listing.json() == {"available": True, "tokens": [{key: credential[key] for key in ("id", "name", "expires_at")}]}
        assert client.post("/api/runs/wait", json={"assistant_id": "reviewer"}, headers=bearer).status_code == 403
        assert client.get(target, headers=bearer).status_code == 403
        assert client.post("/api/agents/other/invoke", json={"message": "你好"}, headers=bearer).status_code == 404
        assert client.post(invoke, json={"message": "你好", "context": {"agent_name": "other"}}, headers=bearer).status_code == 422
        assert client.post(invoke, json={"message": "你好"}, headers=session).status_code == 403

        pat = client.post("/api/v1/auth/pats", json={"name": "normal", "scopes": ["runs:create"]}, headers=session)
        assert pat.status_code == 201, pat.text
        assert client.post(invoke, json={"message": "你好"}, headers={"Authorization": f"Bearer {pat.json()['token']}"}).status_code == 403
        owner_cookies = dict(client.cookies)
        client.cookies.clear()
        called = client.post(invoke, json={"message": "你好"}, headers=bearer)
        assert called.status_code == 200, called.text
        result = called.json()
        assert result == {"run_id": result["run_id"], "thread_id": result["thread_id"], "status": "success", "output": reply, "error_code": None}

        def failing_model(*args, **kwargs):
            raise RuntimeError("private model diagnostics")

        monkeypatch.setattr("deerflow.agents.lead_agent.agent.create_chat_model", failing_model)
        failed = client.post(invoke, json={"message": "你好"}, headers=bearer)
        assert failed.status_code == 200, failed.text
        assert failed.json()["status"] == "error"
        assert failed.json()["error_code"] == "run_failed"
        assert failed.json()["output"] is None
        assert "private model diagnostics" not in failed.text

        other_user = client.post("/api/v1/auth/register", json={"email": "other-owner@example.com", "password": "strong-password-456"})
        assert other_user.status_code == 201, other_user.text
        other_session = {"X-CSRF-Token": client.cookies["csrf_token"]}
        assert client.get(tokens).status_code == 404
        assert client.post("/api/agents", json={"name": "reviewer"}, headers=other_session).status_code == 201
        assert client.get(tokens).json() == {"available": True, "tokens": []}
        assert client.delete(f"/api/v1/auth/pats/{credential['id']}", headers=other_session).status_code == 404

        client.cookies.clear()
        client.cookies.update(owner_cookies)
        assert client.delete(f"/api/v1/auth/pats/{credential['id']}", headers=session).status_code == 200
        assert client.post(invoke, json={"message": "你好"}, headers=bearer).status_code == 401
        rotated = client.post(tokens, json={"name": "新令牌"}, headers=session).json()
        unrevoked = {"Authorization": f"Bearer {rotated['token']}"}
        assert client.delete(target, headers=session).status_code == 204
        assert client.post("/api/agents", json={"name": "reviewer"}, headers=session).status_code == 201
        assert client.post(invoke, json={"message": "你好"}, headers=unrevoked).status_code == 404


def _drain_stream(response, *, timeout: float = 30.0, max_bytes: int = 4 * 1024 * 1024) -> str:
    """Consume an SSE response body until the run terminates and return the text.

    Bounded to keep the test fail-fast:
      - Stops as soon as an ``event: end`` SSE frame is observed (the gateway
        sends this when the background run finishes — see ``services.format_sse``
        and ``StreamBridge.publish_end``).
      - Stops at ``timeout`` seconds wall-clock so a stuck run / runaway heartbeat
        loop surfaces a real failure instead of hanging pytest.
      - Stops at ``max_bytes`` so a runaway producer can't OOM the test process.
    """
    import time as _time

    deadline = _time.monotonic() + timeout
    body = b""
    for chunk in response.iter_bytes():
        body += chunk
        if b"event: end" in body:
            break
        if len(body) >= max_bytes:
            break
        if _time.monotonic() >= deadline:
            break
    return body.decode("utf-8", errors="replace")


def _wait_for_file(path: Path, *, timeout: float = 10.0) -> bool:
    """Block until *path* exists or *timeout* elapses.

    The run completes inside ``asyncio.create_task`` after start_run returns,
    so the test must wait for the background task to flush its writes.
    """
    import time as _time

    deadline = _time.monotonic() + timeout
    while _time.monotonic() < deadline:
        if path.exists():
            return True
        _time.sleep(0.05)
    return False


@pytest.mark.no_auto_user
def test_real_http_create_agent_lands_in_authenticated_user_dir(
    isolated_app: Any,
    isolated_deer_flow_home: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """The full real-server contract test.

    1. Register a real user via POST /api/v1/auth/register (also auto-logs in)
    2. POST to /api/threads/{tid}/runs/stream with the **exact** body shape the
       frontend (LangGraph SDK) sends during the bootstrap flow.
    3. Wait for the background run to finish.
    4. Assert SOUL.md exists under users/<authenticated_uid>/agents/<name>/.
    5. Assert NOTHING exists under users/default/agents/<name>/.
    """
    # ``deerflow.agents.lead_agent.agent`` imports ``create_chat_model`` with
    # ``from deerflow.models import create_chat_model`` at module load time,
    # rebinding the symbol into its own namespace. So the only patch that
    # intercepts the call is the bound name on ``lead_agent.agent`` — patching
    # ``deerflow.models.create_chat_model`` would be too late.
    agent_name = "real-http-agent"

    from starlette.testclient import TestClient

    with (
        patch(
            "deerflow.agents.lead_agent.agent.create_chat_model",
            new=_build_fake_create_chat_model(agent_name),
        ),
        TestClient(isolated_app) as client,
    ):
        # --- 1. Register & auto-login ---
        register = client.post(
            "/api/v1/auth/register",
            json={"email": "e2e-user@example.com", "password": "very-strong-password-123"},
        )
        assert register.status_code == 201, register.text
        registered = register.json()
        auth_uid = registered["id"]
        # The endpoint sets both access_token (auth) and csrf_token (CSRF Double
        # Submit Cookie) cookies; the TestClient cookie jar propagates them.
        assert client.cookies.get("access_token"), "register endpoint must set session cookie"
        csrf_token = client.cookies.get("csrf_token")
        assert csrf_token, "register endpoint must set csrf_token cookie"

        # --- 2. Create a thread (require_existing=True on /runs/stream means
        # we must call POST /api/threads first; the React frontend does the
        # same via the LangGraph SDK's threads.create) ---
        import uuid as _uuid

        thread_id = str(_uuid.uuid4())
        created = client.post(
            "/api/threads",
            json={"thread_id": thread_id, "metadata": {}},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert created.status_code == 200, created.text

        # --- 3. POST /runs/stream with the bootstrap wire format ---
        # This is the EXACT shape the React frontend sends after PR #2784:
        #   thread.submit(input, {config, context}) ->
        #   POST /api/threads/{id}/runs/stream body =
        #     {assistant_id, input, config, context}
        body = {
            "assistant_id": "lead_agent",
            "input": {
                "messages": [
                    {
                        "role": "user",
                        "content": (f"The new custom agent name is {agent_name}. Help me design its SOUL.md before saving it."),
                    }
                ]
            },
            "config": {"recursion_limit": 50},
            "context": {
                "agent_name": agent_name,
                "is_bootstrap": True,
                "bootstrap_create_only": True,
                "bootstrap_display_name": "项目助手",
                "mode": "flash",
                "thinking_enabled": False,
                "is_plan_mode": False,
                "subagent_enabled": False,
            },
            "stream_mode": ["values"],
        }
        # The /stream endpoint returns SSE; we drain it so the server-side
        # background task (run_agent) gets to completion before we look at disk.
        with client.stream(
            "POST",
            f"/api/threads/{thread_id}/runs/stream",
            json=body,
            headers={"X-CSRF-Token": csrf_token},
        ) as resp:
            assert resp.status_code == 200, resp.read().decode()
            transcript = _drain_stream(resp)

        # Sanity: the stream should have produced at least one event
        assert "event:" in transcript, f"no SSE events in response: {transcript[:500]!r}"

        # --- 4. Verify filesystem outcome ---
        expected_dir = isolated_deer_flow_home / "users" / auth_uid / "agents" / agent_name
        default_dir = isolated_deer_flow_home / "users" / "default" / "agents" / agent_name

        # The setup_agent tool runs inside the background asyncio task spawned
        # by start_run; SSE-drain typically waits for it, but we add a bounded
        # poll to be robust against scheduler jitter.
        assert _wait_for_file(expected_dir / "SOUL.md", timeout=15.0), (
            "SOUL.md did not appear under users/<auth_uid>/agents/. "
            f"Expected: {expected_dir / 'SOUL.md'}. "
            f"tmp tree: {sorted(str(p.relative_to(isolated_deer_flow_home)) for p in isolated_deer_flow_home.rglob('SOUL.md'))}. "
            f"SSE transcript tail: {transcript[-1000:]!r}"
        )

        soul_text = (expected_dir / "SOUL.md").read_text()
        assert agent_name in soul_text, f"unexpected SOUL content: {soul_text!r}"
        definition = client.get(f"/api/agents/{agent_name}").json()
        assert definition["display_name"] == "项目助手"
        edited = client.put(
            f"/api/agents/{agent_name}",
            json={"soul": "手动保存的指令", "mcp_servers": []},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert edited.status_code == 200, edited.text
        second_thread = str(_uuid.uuid4())
        assert client.post("/api/threads", json={"thread_id": second_thread}, headers={"X-CSRF-Token": csrf_token}).status_code == 200
        with client.stream("POST", f"/api/threads/{second_thread}/runs/stream", json=body, headers={"X-CSRF-Token": csrf_token}) as duplicate:
            assert duplicate.status_code == 200
            assert "An agent with this ID already exists." in _drain_stream(duplicate)
        assert client.get(f"/api/agents/{agent_name}").json() == edited.json()

        # The smoking-gun assertion: the agent must NOT have landed in default/
        assert not default_dir.exists(), f"REGRESSION: agent landed under users/default/{agent_name} instead of the authenticated user. Default-dir contents: {list(default_dir.rglob('*')) if default_dir.exists() else 'n/a'}"
