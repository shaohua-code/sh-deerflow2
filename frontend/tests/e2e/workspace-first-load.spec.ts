import { expect, test } from "@playwright/test";

import { mockLangGraphAPI } from "./utils/mock-api";

test("keeps the narrow composer reachable and loads the message renderer on first send", async ({
  page,
}) => {
  mockLangGraphAPI(page);
  await page.setViewportSize({ width: 375, height: 640 });
  const probes: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/features")
      probes.push(request.url());
  });
  await page.goto("/workspace/chats/new");
  const composer = page.getByPlaceholder(/how can i assist you/i);
  await expect(composer).toBeInViewport();
  await expect(page.locator("h1")).toBeInViewport();
  await expect(page.getByTestId("main-message-list")).toHaveCount(0);
  await composer.fill("First message");
  await expect.poll(() => probes.length).toBe(1);
  await composer.press("Enter");
  await expect(
    page.getByTestId("main-message-list").getByText("Hello from DeerFlow!"),
  ).toBeVisible();
});

test("keeps recent work above the fold on a laptop", async ({ page }) => {
  mockLangGraphAPI(page);
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto("/workspace");
  await expect(
    page.getByRole("heading", { name: "Recent work" }),
  ).toBeInViewport();
  await expect(
    page.locator('a[aria-current="page"][href="/workspace"]'),
  ).toBeVisible();
});
