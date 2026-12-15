import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

test("creates an agent directly, edits its details, and exposes API examples", async ({
  page,
}) => {
  const displayName = "项目助理";
  let agent: Record<string, unknown> = {
    model: null,
    description: "",
    skills: null,
    tool_groups: null,
    soul: "",
  };
  mockLangGraphAPI(page);
  await page.route("**/api/product/v1/bootstrap", (route) =>
    route.fulfill({
      json: {
        api_version: 1,
        product: {
          name: "Flow Desk",
          name_zh: "Flow Desk",
          features: {
            overview: true,
            chats: true,
            agents: true,
            scheduled_tasks: true,
            capabilities: true,
            files: true,
            data_privacy: true,
            administration: false,
          },
        },
        user: { id: "default", is_admin: true },
      },
    }),
  );
  await page.route("**/api/product/v1/settings", (route) =>
    route.fulfill({ json: { api_version: 1, settings: [] } }),
  );
  await page.route("**/api/subagents", (route) =>
    route.fulfill({ json: { subagents: [] } }),
  );
  await page.route("**/api/agents/capabilities/catalog", (route) =>
    route.fulfill({
      json: { tool_groups: ["web"], mcp_servers: ["documents"] },
    }),
  );
  let tokens: { id: string; name: string; expires_at: string }[] = [];
  await page.route("**/api/agents/*/application-tokens", async (route) => {
    if (route.request().method() === "POST") {
      const { name } = route.request().postDataJSON() as { name: string };
      const token = { id: "test-id", name, expires_at: "2027-01-01T00:00:00Z" };
      tokens = [token];
      await route.fulfill({
        status: 201,
        json: { ...token, token: "dfa_test-secret" },
      });
      return;
    }
    await route.fulfill({ json: { available: true, tokens } });
  });
  await page.route("**/api/v1/auth/pats/test-id", async (route) => {
    expect(route.request().method()).toBe("DELETE");
    tokens = [];
    await route.fulfill({ json: { message: "Token revoked" } });
  });
  await page.route("**/api/agents", async (route) => {
    if (route.request().method() === "POST") {
      const request = route.request().postDataJSON() as Record<string, unknown>;
      expect(request.display_name).toBe(displayName);
      expect(request.name).toMatch(/^agent-[a-f0-9-]+$/);
      agent = { ...agent, ...request };
      await route.fulfill({ status: 201, json: agent });
    } else {
      await route.fulfill({ json: { agents: agent.name ? [agent] : [] } });
    }
  });
  await page.route("**/api/agents/agent-*", async (route) => {
    if (route.request().method() === "PUT") {
      const update = route.request().postDataJSON() as Record<string, unknown>;
      expect(update.mcp_servers).toEqual([]);
      agent = { ...agent, ...update };
    }
    await route.fulfill({ json: agent });
  });
  const runRequests: string[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      /\/runs(?:\/|$)/.test(new URL(request.url()).pathname)
    ) {
      runRequests.push(request.url());
    }
  });

  await page.goto("/workspace/agents/new");
  await page
    .getByRole("textbox", { name: "Name your new Agent" })
    .fill(displayName);
  await page.getByRole("button", { name: "Create agent", exact: true }).click();
  await expect(page).toHaveURL(
    /\/workspace\/agents\/agent-[a-f0-9-]+\/details$/,
  );
  await expect(page.getByRole("heading", { name: displayName })).toBeVisible();
  await expect(page.getByRole("tabpanel")).toContainText(
    `/api/agents/${String(agent.name)}/invoke`,
  );
  await page.getByRole("tab", { name: "PowerShell" }).click();
  await expect(page.getByRole("tabpanel")).toContainText("$env:DEERFLOW_TOKEN");
  await page
    .getByRole("textbox", { name: "Application name" })
    .fill("Project backend");
  await page.getByRole("button", { name: "Create token" }).click();
  await expect(page.getByText("dfa_test-secret")).toBeVisible();
  await page.getByRole("button", { name: "Revoke" }).click();
  await expect(page.getByText("dfa_test-secret")).toHaveCount(0);

  await page.getByRole("button", { name: "Edit configuration" }).click();
  const dialog = page.getByRole("dialog", { name: "Agent settings" });
  await dialog.getByLabel("Description").fill("Helps with projects");
  await dialog.getByLabel("Instructions").fill("Answer in Chinese.");
  const mcpServers = dialog.getByRole("group", { name: "MCP servers" });
  await mcpServers
    .getByRole("checkbox", { name: "Use the deployment defaults" })
    .uncheck();
  await mcpServers.getByRole("checkbox", { name: "documents" }).uncheck();
  await dialog.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("Helps with projects")).toBeVisible();
  await expect(page.getByText("Answer in Chinese.")).toBeVisible();

  await page.getByRole("link", { name: "Back to Gallery" }).click();
  await expect(
    page.getByRole("link", { name: `View details for ${displayName}` }),
  ).toBeVisible();
  expect(runRequests).toEqual([]);
});
