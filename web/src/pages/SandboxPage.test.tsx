import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { Role } from "@/api/me";
import type { Project } from "@/api/projects";
import type { Account, Deployment, Plan, Summary } from "@/api/sandbox";
import { fakeFetch, json, meFor, signInThroughCallback, type Call } from "@/test/helpers";

const PID = "00000000-0000-0000-0000-000000000001";
const BASE = `/api/projects/${PID}`;
const V = `${BASE}/versions/v-2`;
const HASH = "3f9a8d7e".padEnd(60, "0") + "c21e";
const OTHER_HASH = "aa71d9e2".padEnd(60, "0") + "04f1";
const PROJECT: Project = {
  id: PID,
  name: "Checkout",
  customer_name: "Acme",
  region: "us-east-1",
  current_version: 2,
  current_version_label: "v2",
  status: "draft",
  created_by: "u1",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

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

const plan = (over: Partial<Plan> = {}): Plan => ({
  id: "plan-1",
  version_id: "v-2",
  action: "apply",
  status: "ready",
  plan_hash: HASH,
  state_serial: 14,
  stale_serial: null,
  counts: { add: 14, change: 2, destroy: 0 },
  terraform_version: "1.10.5",
  error: null,
  created_at: "2026-03-01T10:00:00Z",
  approval: null,
  deployment: null,
  can_approve: true,
  can_run: true,
  ...over,
});

const approval = {
  approved_by: "u2",
  approver_name: "Hamdani Gandi",
  approved_at: "2026-03-01T10:05:00Z",
  plan_hash: HASH,
};

const run = (over: Partial<Deployment> = {}): Deployment => ({
  id: "dep-1",
  action: "apply",
  status: "succeeded",
  started_at: "2026-03-01T10:06:00Z",
  finished_at: "2026-03-01T10:12:00Z",
  created_at: "2026-03-01T10:06:00Z",
  error_code: null,
  error: null,
  counts: { added: 14, changed: 0, destroyed: 0 },
  outputs: { alb_dns_name: "lb.example.com", vpc_id: "vpc-0aa" },
  ...over,
});

function summary(over: Partial<Summary> = {}): Summary {
  return { account: account(), apply_plan: null, destroy_plan: null, live: false, ...over };
}

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function open(
  s: Summary,
  opts: { roles?: Role[]; post?: (call: Call) => Response } = {},
) {
  const calls: Call[] = [];
  const ff = fakeFetch({
    me: () => json(meFor({ roles: opts.roles ?? ["consultant"] })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === BASE) return json(PROJECT);
      if (url.pathname === V) return json({ id: "v-2", number: 2, label: "v2" });
      if (url.pathname === `${V}/sandbox`) return json(s);
      if (url.pathname.endsWith("/text")) return new Response("+ aws_vpc.main\n", { headers: { "Content-Type": "text/plain" } });
      if (url.pathname.endsWith("/log")) return new Response("module.network.aws_vpc.main: Creating...\n");
      if (url.pathname.endsWith("/drift")) return json([{ address: "aws_security_group.ingress_alb", actions: ["update"] }]);
      if (call.init?.method === "POST" && opts.post) return opts.post(call);
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(`/projects/${PID}/versions/v-2/sandbox`);
  await screen.findByRole("heading", { name: "Stage 7 of 8: Sandbox", level: 1 });
  return { ...ff, calls };
}

const posts = (calls: Call[]) => calls.filter((c) => c.init?.method === "POST");

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});

describe("the Sandbox stage", () => {
  it("asks for a verified sandbox account first", async () => {
    await open(summary({ account: account({ status: "pending" }) }));
    expect(await screen.findByText("The sandbox account is not connected yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Request plan" })).not.toBeInTheDocument();
  });

  it("requests a plan with the container image and nothing else of the caller's choosing", async () => {
    const view = await open(summary(), {
      post: () => json(plan({ status: "queued", plan_hash: null }), 202),
    });
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Container image"), "registry.example.com/app:1");
    await user.click(screen.getByRole("button", { name: "Request plan" }));
    await waitFor(() => expect(posts(view.calls)).toHaveLength(1));
    const call = posts(view.calls)[0];
    expect(call.url).toBe(`${V}/sandbox/plans`);
    expect(JSON.parse(String(call.init?.body))).toEqual({
      container_image: "registry.example.com/app:1",
      container_port: 8080,
      health_check_path: "/",
    });
  });

  describe("plan review", () => {
    it("shows the hash, serial, counts and plan output, and records an approval that applies nothing", async () => {
      const view = await open(summary({ apply_plan: plan() }), {
        post: () => json(plan({ approval }), 201),
      });
      expect(await screen.findByText("Plan for v2")).toBeInTheDocument();
      expect(screen.getByText(/State serial 14/)).toBeInTheDocument();
      expect(screen.getByLabelText("Resource changes")).toHaveTextContent("+14");
      expect(screen.getAllByText("sha256:3f9a...c21e").length).toBeGreaterThan(0);
      expect(await screen.findByText(/\+ aws_vpc\.main/)).toBeInTheDocument();
      expect(screen.getByText(/only if the state serial is still 14/)).toBeInTheDocument();

      // Approve and apply are different buttons, and apply is not on this view at all.
      expect(screen.queryByRole("button", { name: /apply to sandbox/i })).not.toBeInTheDocument();
      const approve = screen.getByRole("button", { name: "Approve plan" });
      expect(approve).toBeDisabled();
      const user = userEvent.setup();
      await user.click(screen.getByRole("checkbox", { name: /I reviewed this plan and approve plan hash/ }));
      expect(approve).toBeEnabled();
      await user.click(approve);
      await waitFor(() => expect(posts(view.calls)).toHaveLength(1));
      const call = posts(view.calls)[0];
      expect(call.url).toBe("/api/sandbox/plans/plan-1/approvals");
      expect(JSON.parse(String(call.init?.body))).toEqual({ plan_hash: HASH });
      expect(view.calls.some((c) => c.url.endsWith("/apply"))).toBe(false);
    });

    it("says why a user who may not approve cannot", async () => {
      await open(summary({ apply_plan: plan({ can_approve: false }) }));
      await screen.findByText("Plan for v2");
      expect(screen.getByText(/cannot approve under your partner's approval policy/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Approve plan" })).toBeDisabled();
    });

    it("shows the refusal when the state moved during approval", async () => {
      await open(summary({ apply_plan: plan() }), {
        post: () =>
          json({ detail: { code: "STATE_CHANGED", message: "The sandbox changed since this plan was made." } }, 409),
      });
      const user = userEvent.setup();
      await user.click(await screen.findByRole("checkbox", { name: /I reviewed this plan/ }));
      await user.click(screen.getByRole("button", { name: "Approve plan" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("The sandbox changed since this plan was made.");
    });
  });

  describe("apply confirmation", () => {
    const approved = () => summary({ apply_plan: plan({ approval }) });

    it("shows the approval record and asks for a second, separate confirmation to apply", async () => {
      const view = await open(approved(), { post: () => json(plan({ approval }), 202) });
      expect(await screen.findByText("Plan hash matches approval")).toBeInTheDocument();
      expect(screen.getByText("Hamdani Gandi")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Approve plan" })).not.toBeInTheDocument();
      expect(screen.queryByText(/cryptographic/i)).not.toBeInTheDocument();

      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: "Apply to sandbox" }));
      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("123456789012".slice(-4));
      expect(dialog).toHaveTextContent("us-east-1");
      expect(dialog).toHaveTextContent("It is refused if the sandbox state has changed since planning (state serial 14)");
      const confirm = within(dialog).getByRole("button", { name: "Confirm and apply" });
      expect(confirm).toBeDisabled();
      expect(posts(view.calls)).toHaveLength(0);
      await user.click(within(dialog).getByRole("checkbox"));
      await user.click(confirm);
      await waitFor(() => expect(posts(view.calls)).toHaveLength(1));
      const call = posts(view.calls)[0];
      expect(call.url).toBe("/api/sandbox/plans/plan-1/apply");
      expect(call.init?.body).toBeUndefined(); // nothing to override
    });
  });

  describe("progress and outputs", () => {
    it("shows the log, the counts and non-secret outputs, with teardown only as a request", async () => {
      const view = await open(
        summary({ apply_plan: plan({ approval, deployment: run() }), live: true }),
        { post: () => json(plan({ action: "destroy", plan_hash: OTHER_HASH, status: "queued" }), 202) },
      );
      expect(await screen.findByText("14 created / 0 changed / 0 destroyed")).toBeInTheDocument();
      expect(screen.getByText("alb_dns_name")).toBeInTheDocument();
      expect(screen.getByText("lb.example.com")).toBeInTheDocument();
      expect(await screen.findByText(/aws_vpc\.main: Creating/)).toBeInTheDocument();
      expect(screen.getByText("Opens a teardown plan requiring explicit approval.")).toBeInTheDocument();

      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: "Request teardown" }));
      await waitFor(() => expect(posts(view.calls)).toHaveLength(1));
      expect(posts(view.calls)[0].url).toBe(`${V}/sandbox/teardown-plans`);
    });

    it("has no teardown schedule, timer, lease or expiry anywhere", async () => {
      await open(summary({ apply_plan: plan({ approval, deployment: run() }), live: true }));
      await screen.findByText("alb_dns_name");
      expect(document.body.textContent).not.toMatch(
        /\b(ttl|lease|expires?|auto-?destroy|scheduled teardown|ephemeral|48[- ]hour|hours? remaining|OpenTofu|auto-approve)\b/i,
      );
    });

    it("shows a failed run with the sandbox's condition, not a success", async () => {
      await open(
        summary({
          apply_plan: plan({
            approval,
            deployment: run({ status: "failed", outputs: null, counts: null, error: "Terraform stopped before finishing." }),
          }),
        }),
      );
      expect(await screen.findByText(/Terraform stopped before finishing\./)).toBeInTheDocument();
      expect(screen.getByText(/The sandbox may be partly changed/)).toBeInTheDocument();
    });
  });

  describe("state drift", () => {
    it("refuses the apply and offers only a new plan, with no way around it", async () => {
      const view = await open(
        summary({ apply_plan: plan({ status: "stale", approval, stale_serial: 15 }) }),
        { post: () => json(plan({ status: "queued", plan_hash: null }), 202) },
      );
      expect(await screen.findByText(/Apply is refused/)).toBeInTheDocument();
      expect(screen.getByText(/plan 14, sandbox now 15/)).toBeInTheDocument();
      expect(await screen.findByText(/aws_security_group\.ingress_alb \(update\)/)).toBeInTheDocument();
      expect(screen.getByText("A new plan needs a new approval.")).toBeInTheDocument();

      const names = screen.getAllByRole("button").map((b) => b.textContent ?? "");
      expect(names.some((n) => /override|ignore|acknowledge|force|anyway|apply/i.test(n))).toBe(false);
      expect(screen.getByRole("button", { name: "Re-run plan" })).toBeInTheDocument();
      expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
      expect(document.body.textContent).not.toMatch(/break-?glass|cryptographic/i);
      expect(posts(view.calls)).toHaveLength(0);
    });
  });

  describe("teardown", () => {
    const destroy = (over: Partial<Plan> = {}) =>
      plan({ id: "plan-2", action: "destroy", plan_hash: OTHER_HASH, state_serial: 15, counts: { add: 0, change: 0, destroy: 14 }, created_at: "2026-03-02T10:00:00Z", ...over });

    it("needs its own plan and its own approval, separate from apply", async () => {
      const view = await open(
        summary({ apply_plan: plan({ approval, deployment: run() }), destroy_plan: destroy(), live: true }),
        { post: () => json(destroy({ approval: { ...approval, plan_hash: OTHER_HASH } }), 201) },
      );
      expect(await screen.findByText(/Destroy plan for v2/)).toBeInTheDocument();
      expect(screen.getByText(/own plan and its own approval, separate from apply/)).toBeInTheDocument();
      expect(screen.getByText(/Teardown is never automatic/)).toBeInTheDocument();
      expect(screen.queryByText(/ephemeral|cryptographic/i)).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /run teardown/i })).not.toBeInTheDocument();

      const approve = screen.getByRole("button", { name: "Approve teardown plan" });
      expect(approve).toBeDisabled();
      const user = userEvent.setup();
      await user.click(screen.getByRole("checkbox", { name: /I reviewed this destroy plan/ }));
      await user.click(approve);
      await waitFor(() => expect(posts(view.calls)).toHaveLength(1));
      expect(posts(view.calls)[0].url).toBe("/api/sandbox/plans/plan-2/approvals");
      expect(JSON.parse(String(posts(view.calls)[0].init?.body))).toEqual({ plan_hash: OTHER_HASH });
    });

    it("runs an approved teardown through the destroy endpoint after its own confirmation", async () => {
      const view = await open(
        summary({
          apply_plan: plan({ approval, deployment: run() }),
          destroy_plan: destroy({ approval: { ...approval, plan_hash: OTHER_HASH } }),
          live: true,
        }),
        { post: () => json(destroy(), 202) },
      );
      const user = userEvent.setup();
      await user.click(await screen.findByRole("button", { name: "Run teardown" }));
      const dialog = await screen.findByRole("dialog");
      await user.click(within(dialog).getByRole("checkbox"));
      await user.click(within(dialog).getByRole("button", { name: "Confirm and destroy" }));
      await waitFor(() => expect(posts(view.calls)).toHaveLength(1));
      expect(posts(view.calls)[0].url).toBe("/api/sandbox/plans/plan-2/destroy");
    });
  });
});
