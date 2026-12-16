import { afterEach, expect, it, rs } from "@rstest/core";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";

rs.mock("@/core/api/fetcher", () => ({ fetch: rs.fn() }));
rs.mock("@/core/config", () => ({ getBackendBaseURL: () => "" }));

import { fetch } from "@/core/api/fetcher";
import {
  useBrowserControlEnabled,
  useConversationReferencesCapability,
  useMcpTasksEnabled,
  useSubagentBatchesCapability,
} from "@/core/features/hooks";

afterEach(() => {
  cleanup();
  rs.mocked(fetch).mockReset();
});

function mountFeatures(client: QueryClient) {
  return renderHook(
    () => ({
      browser: useBrowserControlEnabled(),
      tasks: useMcpTasksEnabled(),
      batch: useSubagentBatchesCapability(),
      references: useConversationReferencesCapability(),
    }),
    {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  );
}

it("shares one Gateway snapshot across chat controls and isolates workspace clients", async () => {
  rs.mocked(fetch).mockImplementation(async () =>
    Response.json({
      agents_api: { enabled: true },
      browser_control: { enabled: true },
      mcp_tasks: { enabled: false },
      subagent_batches: { enabled: true, max_running: 4 },
      conversation_references: { enabled: true, max_references: 3 },
    }),
  );
  const first = new QueryClient();
  const second = new QueryClient();
  const { result } = mountFeatures(first);
  await waitFor(() => expect(result.current.browser.enabled).toBe(true));
  expect(result.current.tasks.enabled).toBe(false);
  expect(result.current.batch).toMatchObject({
    workerRunning: true,
    repositoryAvailable: true,
    maxRunning: 4,
  });
  expect(result.current.references.maxReferences).toBe(3);
  expect(fetch).toHaveBeenCalledTimes(1);
  mountFeatures(first);
  expect(fetch).toHaveBeenCalledTimes(1);
  rs.mocked(fetch).mockRejectedValueOnce(new Error("offline"));
  const other = mountFeatures(second);
  await waitFor(() =>
    expect(other.result.current.browser.isLoading).toBe(false),
  );
  expect(other.result.current.browser.enabled).toBe(false);
  expect(other.result.current.references.enabled).toBe(false);
  expect(fetch).toHaveBeenCalledTimes(2);
  cleanup();
  first.clear();
  second.clear();
});
