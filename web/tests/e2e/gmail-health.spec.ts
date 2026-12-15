import { expect } from "@playwright/test";
import { test } from "./helpers";

// INB-02: a stopped Gmail shows a dot in the sidebar and a plain message with one
// Reconnect button at the top of Inbox. Every Inbox request below is fictional
// and intercepted; nothing reaches Google.
const lastGood = () => new Date(Date.now() - 33 * 60_000).toISOString();
const stopped = (at: string) => ({
  status: "stopped",
  attention: true,
  tone: "stop",
  last_good_check_at: at,
  reason: "Google ended ACE's permission to read your email.",
});

async function stoppedGmail(page: import("@playwright/test").Page) {
  const at = lastGood();
  const syncs: string[] = [];
  await page.route("**/api/inbox/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    let body: unknown = { items: [] };
    if (path === "/api/inbox/health") body = stopped(at);
    else if (path === "/api/inbox/connection")
      body = {
        available: true, connected: true, state: "error", email: "fixture@example.test", last_synced_at: at,
        following_changes: true, background_sync_enabled: true, coverage: null, auto_outcomes_enabled: false,
        automation_available: false, auto_rejections: true,
        last_error: "Gmail authorization is no longer valid. Reconnect Gmail.", health: stopped(at),
      };
    else if (path === "/api/inbox/messages")
      body = { items: [], total: 0, has_more: false, view: "recruiting", latest_received_at: null,
        counts: { stored: 0, needs_review: 0, automatic: 0, manual: 0, reviewed: 0, receipts: 0, updates: 0, stale: 0 } };
    else if (path === "/api/inbox/sync") syncs.push(path);
    await route.fulfill({ json: body });
  });
  return syncs;
}

test("a stopped Gmail shows the sidebar dot and one Reconnect button, and reads nothing", async ({ page }) => {
  const syncs = await stoppedGmail(page);
  await page.goto("/app/applications/inbox");
  const status = page.locator("section.inbox-status");
  await expect(status.getByRole("heading", { name: /^Gmail stopped after / })).toBeVisible();
  await expect(status).toContainText("Google ended ACE's permission to read your email. Job emails that arrived after");
  await expect(status).toContainText("Last good check: today,");
  // One action for a failed grant: Reconnect. Resume cannot bring a refused grant back.
  await expect(status.locator(".btns button")).toHaveCount(1);
  await expect(status.getByRole("button", { name: "Reconnect Gmail" })).toBeVisible();
  await expect(status.getByRole("button", { name: "Resume sync" })).toHaveCount(0);
  await expect(status).not.toContainText("Gmail needs attention");

  // The sidebar follows Gmail on its own; a visible page asks again at once.
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const inboxLink = page.locator('aside a[href="/app/applications/inbox"]');
  await expect(inboxLink.getByRole("img", { name: "Gmail stopped: needs attention" })).toBeVisible();
  expect(syncs).toEqual([]);
});

test("Coverage, Sources says whether the scheduler and Gmail are running", async ({ page }) => {
  await page.goto("/app/coverage?tab=sources");
  const running = page.getByRole("region", { name: "Is everything running?" });
  await expect(running).toBeVisible();
  await expect(running).toContainText("Scheduler");
  await expect(running).toContainText("Gmail");
});
