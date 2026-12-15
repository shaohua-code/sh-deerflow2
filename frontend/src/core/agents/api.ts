import { createGatewayApiError } from "@/core/api/errors";
import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";
export { fetchAgentsApiEnabled } from "@/core/features/api";

import type {
  Agent,
  AgentApplicationToken,
  AgentApplicationTokens,
  AgentCapabilityCatalog,
  CreateAgentRequest,
  UpdateAgentRequest,
} from "./types";

const BACKEND_UNAVAILABLE_STATUSES = new Set([502, 503, 504]);

export class AgentNameCheckError extends Error {
  constructor(
    message: string,
    public readonly reason: "backend_unreachable" | "request_failed",
    /**
     * Raw backend `detail` string when the failure came from a backend
     * response carrying one. `null` when no detail was provided (e.g.
     * network-layer failure, empty response body, unparseable body) — in
     * which case `message` is a generated fallback like "Failed to check
     * agent name: Bad Gateway" and the UI should prefer its own localized
     * fallback instead of surfacing the generated string.
     */
    public readonly detail: string | null = null,
  ) {
    super(message);
    this.name = "AgentNameCheckError";
  }
}

export class AgentsApiDisabledError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "AgentsApiDisabledError";
  }
}

function isAgentsApiDisabledDetail(detail: string | undefined): boolean {
  return typeof detail === "string" && detail.includes("agents_api.enabled");
}

export async function listAgents(
  options: { signal?: AbortSignal } = {},
): Promise<Agent[]> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents`, {
    signal: options.signal,
  });
  if (!res.ok) throw new Error(`Failed to load agents: ${res.statusText}`);
  const data = (await res.json()) as { agents: Agent[] };
  return data.agents;
}

export async function getAgent(
  name: string,
  options: { signal?: AbortSignal } = {},
): Promise<Agent> {
  const res = await fetch(
    `${getBackendBaseURL()}/api/agents/${encodeURIComponent(name)}`,
    {
      signal: options.signal,
    },
  );
  if (!res.ok) {
    // 保留 HTTP 状态供页面区分 404 与暂时性故障；响应正文只用于诊断。
    throw await createGatewayApiError(res, `Failed to load agent '${name}'`);
  }
  return res.json() as Promise<Agent>;
}

export async function getAgentCapabilityCatalog(
  signal: AbortSignal,
): Promise<AgentCapabilityCatalog> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/agents/capabilities/catalog`,
    { signal },
  );
  if (!response.ok)
    throw await createGatewayApiError(
      response,
      "Could not load agent capabilities",
    );
  return response.json() as Promise<AgentCapabilityCatalog>;
}

function agentApplicationTokensUrl(name: string) {
  return `${getBackendBaseURL()}/api/agents/${encodeURIComponent(name)}/application-tokens`;
}

export async function listAgentApplicationTokens(
  name: string,
  signal: AbortSignal,
): Promise<AgentApplicationTokens> {
  const response = await fetch(agentApplicationTokensUrl(name), {
    signal,
    cache: "no-store",
  });
  if (!response.ok)
    throw await createGatewayApiError(
      response,
      "Could not load application tokens",
    );
  return response.json() as Promise<AgentApplicationTokens>;
}

export async function createAgentApplicationToken(
  name: string,
  label: string,
): Promise<AgentApplicationToken & { token: string }> {
  const response = await fetch(agentApplicationTokensUrl(name), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: label, expires_in_days: 90 }),
  });
  if (!response.ok)
    throw await createGatewayApiError(
      response,
      "Could not create application token",
    );
  return response.json() as Promise<AgentApplicationToken & { token: string }>;
}

export async function revokeAgentApplicationToken(id: string): Promise<void> {
  const response = await fetch(
    `${getBackendBaseURL()}/api/v1/auth/pats/${encodeURIComponent(id)}`,
    { method: "DELETE" },
  );
  if (!response.ok)
    throw await createGatewayApiError(
      response,
      "Could not revoke application token",
    );
}

export async function createAgent(request: CreateAgentRequest): Promise<Agent> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  if (!res.ok) {
    const error = await createGatewayApiError(
      res,
      `Failed to create agent: ${res.statusText}`,
    );
    if (isAgentsApiDisabledDetail(error.message)) {
      throw new AgentsApiDisabledError(error.message);
    }
    throw error;
  }
  return res.json() as Promise<Agent>;
}

export async function updateAgent(
  name: string,
  request: UpdateAgentRequest,
): Promise<Agent> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents/${name}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(request),
  });
  if (!res.ok) {
    throw await createGatewayApiError(
      res,
      `Failed to update agent: ${res.statusText}`,
    );
  }
  return res.json() as Promise<Agent>;
}

export async function deleteAgent(name: string): Promise<void> {
  const res = await fetch(`${getBackendBaseURL()}/api/agents/${name}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Failed to delete agent: ${res.statusText}`);
}

export async function checkAgentName(
  name: string,
  options: { signal?: AbortSignal } = {},
): Promise<{ available: boolean; name: string }> {
  let res: Response;
  try {
    res = await fetch(
      `${getBackendBaseURL()}/api/agents/check?name=${encodeURIComponent(name)}`,
      { signal: options.signal },
    );
  } catch (error) {
    // 账号权限变更会主动取消查名；不要把主动取消误报成 Gateway 离线。
    if (options.signal?.aborted) throw error;
    throw new AgentNameCheckError(
      "Could not reach the application server.",
      "backend_unreachable",
    );
  }

  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string };
    if (isAgentsApiDisabledDetail(err.detail)) {
      throw new AgentsApiDisabledError(err.detail!);
    }
    if (BACKEND_UNAVAILABLE_STATUSES.has(res.status)) {
      throw new AgentNameCheckError(
        "Could not reach the application server.",
        "backend_unreachable",
      );
    }
    const backendDetail = typeof err.detail === "string" ? err.detail : null;
    throw new AgentNameCheckError(
      backendDetail ?? `Failed to check agent name: ${res.statusText}`,
      "request_failed",
      backendDetail,
    );
  }
  return res.json() as Promise<{ available: boolean; name: string }>;
}
