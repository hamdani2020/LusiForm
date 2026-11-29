import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { Role } from "@/api/me";
import type { Account } from "@/api/sandbox";
import { fakeFetch, json, meFor, signInThroughCallback, type Call } from "@/test/helpers";

const EXTERNAL_ID = "external-id-for-the-test-only";
const account = (over: Partial<Account> = {}): Account => ({
  id: "acc-1",
  name: "partner-sandbox-01",
  aws_account_id: "123456789012",
  region: "us-east-1",
  status: "verified",
  plan_role_status: "verified",
  apply_role_status: "verified",
  plan_role_arn: "arn:aws:iam::123456789012:role/LusiformSandboxPlan",
  apply_role_arn: "arn:aws:iam::123456789012:role/LusiformSandboxApply",
  policy_template_version: "1.0.0",
  verified_at: "2026-03-01T10:00:00Z",
  failure_reason: null,
  approval_policy: "any_consultant",
  ...over,
});

const setup = {
  plan_role: {
    name: "LusiformSandboxPlan",
    trust_policy: { Statement: [{ Condition: { StringEquals: { "sts:ExternalId": EXTERNAL_ID } } }] },
    permission_policies: [{ name: "plan-part1", policy: { Version: "2012-10-17" } }],
  },
  apply_role: {
    name: "LusiformSandboxApply",
    trust_policy: { Statement: [{ Condition: { StringEquals: { "sts:ExternalId": EXTERNAL_ID } } }] },
    permission_policies: [{ name: "part1", policy: { Version: "2012-10-17" } }],
  },
  terraform: 'resource "aws_iam_role" "plan" {}',
  template_version: "1.0.0",
};

async function open(
  acct: Account | null,
  opts: { roles?: Role[]; setup?: () => Response } = {},
) {
  const calls: Call[] = [];
  const ff = fakeFetch({
    me: () => json(meFor({ roles: opts.roles ?? ["partner_admin"] })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      if (url.pathname === "/api/projects") return json([]);
      if (url.pathname === "/api/admin/sandbox-accounts") return json(acct);
      if (url.pathname === "/api/admin/sandbox-accounts/setup") {
        return opts.setup ? opts.setup() : json(setup);
      }
      if (url.pathname === "/api/admin/live-resources") {
        return json({
          generated_at: "2026-03-02T06:00:00Z",
          count: 1,
          live: [{ project_id: "p1", project_name: "Acme SaaS", version_number: 2, applied_at: "2026-03-01T10:12:00Z", resources: { added: 14 } }],
        });
      }
      if (call.init?.method === "PUT") return json({ approval_policy: "partner_admin" });
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await act(async () => {
    window.history.pushState(null, "", "/admin/sandbox");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  await screen.findByRole("heading", { name: "Sandbox account", level: 1 });
  return { ...ff, calls };
}

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});

describe("Admin: sandbox account", () => {
  it("is for partner admins only", async () => {
    await open(null, { roles: ["consultant"] });
    expect(screen.getByText(/Only partner admins manage the sandbox account/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect account" })).not.toBeInTheDocument();
  });

  it("offers to connect an account when there is none", async () => {
    await open(null);
    expect(await screen.findByRole("button", { name: "Connect account" })).toBeDisabled();
  });

  it("shows the account's trust status for both roles and the masked account id", async () => {
    await open(account());
    expect(await screen.findByText("partner-sandbox-01", { selector: "h2" })).toBeInTheDocument();
    expect(screen.getByText("****-****-9012")).toBeInTheDocument();
    const status = screen.getByRole("list", { name: "Trust status" });
    expect(within(status).getByText("Plan role: Verified")).toBeInTheDocument();
    expect(within(status).getByText("Apply role: Verified")).toBeInTheDocument();
    expect(screen.getByText(/Nothing is destroyed automatically/)).toBeInTheDocument();
    expect(await screen.findByText("Acme SaaS")).toBeInTheDocument();
  });

  it("keeps the external id out of the page until the setup view is opened", async () => {
    const view = await open(account());
    await screen.findByText("partner-sandbox-01", { selector: "h2" });
    expect(document.body.textContent).not.toContain(EXTERNAL_ID);
    expect(view.calls.some((c) => c.url.endsWith("/setup"))).toBe(false);

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "View setup policies" }));
    expect(await screen.findAllByText(new RegExp(EXTERNAL_ID))).not.toHaveLength(0);
    expect(screen.getByRole("button", { name: "Copy Plan role trust policy" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Hide setup details" }));
    expect(document.body.textContent).not.toContain(EXTERNAL_ID);
  });

  it("asks for a fresh sign-in instead of showing the external id when the session is old", async () => {
    await open(account(), {
      setup: () => json({ detail: { code: "REAUTH_REQUIRED", message: "Sign in again to view the setup details." } }, 401),
    });
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "View setup policies" }));
    expect(await screen.findByRole("button", { name: "Sign in again" })).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(EXTERNAL_ID);
    // The session is still there: the page did not drop to the sign-in screen.
    expect(screen.getByRole("heading", { name: "Sandbox account", level: 1 })).toBeInTheDocument();
  });

  it("saves the approval policy", async () => {
    const view = await open(account());
    const user = userEvent.setup();
    await user.click(await screen.findByRole("radio", { name: /Only partner admins can approve/ }));
    await user.click(screen.getByRole("button", { name: "Save policy" }));
    await waitFor(() => expect(view.calls.some((c) => c.init?.method === "PUT")).toBe(true));
    const put = view.calls.find((c) => c.init?.method === "PUT");
    expect(put?.url).toBe("/api/admin/approval-policy");
    expect(JSON.parse(String(put?.init?.body))).toEqual({ approval_policy: "partner_admin" });
  });
});
