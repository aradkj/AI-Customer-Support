import { expect, test } from "@playwright/test";

test("end-to-end auth, org isolation, ticketing, internal notes, integrations & Persian RTL", async ({
  page,
}) => {
  const suffix = Date.now().toString();
  const email = `e2e-${suffix}@example.com`;
  const password = "StrongPassword123!";

  // A. Register & create two organizations, verify org switching
  await page.goto("/");
  await page.getByRole("button", { name: "Create Account" }).click();
  await page.getByLabel("Full Name").fill("E2E Admin");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Create Account" }).click();

  await expect(page.getByText("Create or join an organization to begin.")).toBeVisible();

  // Create first organization directly through the UI (zero-org onboarding)
  await page.getByRole("button", { name: "Organizations", exact: true }).click();
  await page.getByLabel("Name").fill(`Org One ${suffix}`);
  await page.getByLabel("Slug").fill(`org-one-${suffix}`);
  await page.getByRole("button", { name: "+ Create Org" }).click();
  await expect(page.getByLabel("Organization").locator("option")).toHaveCount(1);

  // Create second organization via API to test tenant isolation switch
  const createdOrg1 = await page.request.post("http://127.0.0.1:8000/api/v1/auth/login", {
    data: { email, password },
  });
  expect(createdOrg1.ok()).toBeTruthy();
  const authJson = (await createdOrg1.json()) as { access_token: string };
  const headers = { Authorization: `Bearer ${authJson.access_token}` };

  const orgsRes = await page.request.get("http://127.0.0.1:8000/api/v1/organizations", {
    headers,
  });
  expect(orgsRes.ok()).toBeTruthy();
  const org1Id = ((await orgsRes.json()) as { items: Array<{ id: string }> }).items[0].id;

  const org2Res = await page.request.post("http://127.0.0.1:8000/api/v1/organizations", {
    headers,
    data: { name: `Org Two ${suffix}`, slug: `org-two-${suffix}` },
  });
  expect(org2Res.ok()).toBeTruthy();

  // Re-login so AuthOrgContext loads both real orgs
  const org2Json = (await org2Res.json()) as { id: string };
  await page.getByRole("button", { name: "Sign Out" }).click();
  // Wait for AuthPage to mount so Email doesn't match OrganizationsPage's invite form.
  await expect(page.getByLabel("Password")).toBeVisible();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page.getByLabel("Organization")).toBeVisible();
  // Explicitly select Org One (list_accessible_organizations orders by created_at DESC)
  await page.getByLabel("Organization").selectOption(org1Id);

  // B. Customer Support Chat: create conversation & send message
  await page.getByRole("button", { name: "Support Chat" }).click();
  await page.getByLabel("New Conversation").fill("E2E Support Chat");
  await page.getByRole("button", { name: "+ New Conversation" }).click();
  await page.getByPlaceholder("Ask a support question...").fill("Please let me talk to a human agent");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/handoff recommended/i)).toBeVisible();

  // C. Operator Inbox: open ticket, add private internal note & customer reply
  await page.getByRole("button", { name: "Operator Inbox" }).click();
  await expect(page.getByText("SUP-000001")).toBeVisible();
  await page.getByText("SUP-000001").click();
  await page.getByRole("button", { name: /Internal Note/i }).click();
  await page.getByPlaceholder(/Private note/i).fill("E2E_SECRET_INTERNAL_NOTE");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("E2E_SECRET_INTERNAL_NOTE")).toBeVisible();

  await page.getByRole("button", { name: /Customer Reply/i }).click();
  await page.getByPlaceholder(/Customer-visible reply/i).fill("E2E_PUBLIC_REPLY");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("E2E_PUBLIC_REPLY")).toBeVisible();

  // Escalate with custom reason & verify Activity Timeline
  await page.getByPlaceholder("Escalation reason...").fill("E2E Tier 2 Review");
  await page.getByRole("button", { name: "Escalate" }).click();
  await expect(page.getByText("Activity Timeline")).toBeVisible();
  await expect(page.getByText(/E2E Tier 2 Review/).first()).toBeVisible();

  // Dashboard: live KPIs & System Readiness panel
  await page.getByRole("button", { name: "Dashboard" }).click();
  await expect(page.getByText("System Readiness")).toBeVisible();
  await expect(page.getByText("Recent Activity")).toBeVisible();
  await expect(page.getByText("Operator Workload")).toBeVisible();

  // Knowledge Base: create collection & upload document, confirm real version v1
  await page.getByRole("button", { name: "Knowledge Base" }).click();
  await page.getByPlaceholder("Collection name").fill("E2E Policies");
  await page.getByRole("button", { name: "+ Add" }).click();
  await expect(page.getByRole("button", { name: "E2E Policies" })).toBeVisible();
  await page.getByLabel("Upload document file").setInputFiles({
    name: "refund-policy.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# Refund Policy\nFull refund within 30 days.\n"),
  });
  await expect(page.getByRole("cell", { name: "v1" }).first()).toBeVisible();
  await expect(page.getByText("vundefined")).toHaveCount(0);

  // Verify internal note NEVER appears in Customer Tickets portal
  await page.getByRole("button", { name: "My Tickets" }).click();
  await expect(page.getByText("SUP-000001").first()).toBeVisible();
  await page.getByText("SUP-000001").first().click();
  await expect(page.getByText("E2E_PUBLIC_REPLY")).toBeVisible();
  await expect(page.getByText("E2E_SECRET_INTERNAL_NOTE")).toHaveCount(0);

  // D. Switch to Org Two -> verify Org One ticket does NOT leak
  await page.getByLabel("Organization").selectOption(org2Json.id);
  await expect(page.getByText("SUP-000001")).toHaveCount(0);

  // E. Integrations: create reference_echo, dispatch test event, disable
  await page.getByRole("button", { name: "Integrations" }).click();
  await page.getByLabel("Name").fill("E2E Echo");
  await page.getByRole("button", { name: "+ Create Integration" }).click();
  await expect(page.getByRole("cell", { name: "E2E Echo" })).toBeVisible();
  await page.getByRole("button", { name: "Test Event" }).click();
  await expect(page.getByText("delivered", { exact: true }).first()).toBeVisible();
  await page.getByRole("button", { name: "Disable" }).click();
  await expect(page.getByText("disabled", { exact: true }).first()).toBeVisible();

  // F. Persian RTL verification
  await page.getByRole("button", { name: /فارسی/ }).click();
  const dir = await page.evaluate(() => document.documentElement.dir);
  expect(dir).toBe("rtl");
  await expect(page.getByRole("button", { name: "گفتگوی پشتیبانی" })).toBeVisible();
});
