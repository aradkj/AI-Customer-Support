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

  // Navigate to Organizations? Org selector needs first org — create via API in browser context?
  // No: use the Organizations nav button which is visible even before creating first org.
  await page.getByRole("button", { name: "Organizations" }).click();
  // Create org via real backend API when no org exists yet, then reload selector
  const createdOrg1 = await page.request.post("http://127.0.0.1:8000/api/v1/auth/login", {
    data: { email, password },
  });
  expect(createdOrg1.ok()).toBeTruthy();
  const authJson = (await createdOrg1.json()) as { access_token: string };
  const headers = { Authorization: `Bearer ${authJson.access_token}` };

  const org1Res = await page.request.post("http://127.0.0.1:8000/api/v1/organizations", {
    headers,
    data: { name: `Org One ${suffix}`, slug: `org-one-${suffix}` },
  });
  expect(org1Res.ok()).toBeTruthy();
  const org2Res = await page.request.post("http://127.0.0.1:8000/api/v1/organizations", {
    headers,
    data: { name: `Org Two ${suffix}`, slug: `org-two-${suffix}` },
  });
  expect(org2Res.ok()).toBeTruthy();

  // Re-login so AuthOrgContext loads both real orgs
  const org1Json = (await org1Res.json()) as { id: string };
  const org2Json = (await org2Res.json()) as { id: string };
  await page.getByRole("button", { name: "Sign Out" }).click();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page.getByLabel("Organization")).toBeVisible();
  // Explicitly select Org One (list_accessible_organizations orders by created_at DESC)
  await page.getByLabel("Organization").selectOption(org1Json.id);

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
