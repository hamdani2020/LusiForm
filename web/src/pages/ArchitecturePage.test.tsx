import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { Job } from "@/api/generation";
import type { Diagram } from "@/api/diagram";
import type { Role } from "@/api/me";
import type { Project } from "@/api/projects";
import type { Version } from "@/api/versions";
import { SCHEMA } from "@/test/templateSchema";
import { fakeFetch, json, meFor, signInThroughCallback, type Call } from "@/test/helpers";

const PID = "00000000-0000-0000-0000-000000000001";

const PROJECT: Project = {
  id: PID,
  name: "Checkout",
  customer_name: "Acme",
  region: "us-east-1",
  current_version: 1,
  current_version_label: "v1",
  status: "draft",
  created_by: "u1",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

function version(n: number, parameters: Version["parameters"]): Version {
  return {
    id: `v-${n}`,
    project_id: PID,
    number: n,
    label: `v${n}`,
    template_version: "1.0.0",
    status: "draft",
    source_version_id: null,
    created_by: "u1",
    created_by_name: "Casey",
    created_at: "2026-03-01T10:00:00Z",
    intake: {},
    parameters,
  };
}

const PARAMS: Version["parameters"] = {
  network: { az_count: 2 },
  compute: { task_size: "0.5vcpu-1gb", min_tasks: 2, max_tasks: 6 },
  database: { instance_class: "db.t3.small", storage_gb: 50, backup_retention_days: 7 },
  monitoring: { log_retention_days: 30 },
};

function job(status: Job["status"], error: string | null = null, id = "job-1"): Job {
  return {
    id,
    version_id: "v-1",
    status,
    error,
    created_at: "2026-03-01T10:00:00Z",
    started_at: null,
    finished_at: null,
  };
}

const PREVIEW =
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200" width="400" height="200"><script>alert(1)</script><g data-node-id="network.aws_internet_gateway.this" data-layer="edge"><title>Internet gateway</title><rect width="50" height="50"/></g></svg>';

function diagramState(overrides: Partial<Diagram> = {}): Diagram {
  return {
    state: "ready",
    job_id: "d-1",
    error: null,
    validation: "passed",
    validation_problems: [],
    parity: "passed",
    mismatches: [],
    downloads_allowed: true,
    preview_available: true,
    finished_at: "2026-03-01T10:00:00Z",
    ...overrides,
  };
}

interface Options {
  jobs?: (Job | null)[]; // served in order, the last repeating
  roles?: Role[];
  putResponse?: () => Response;
  generate?: () => Response;
  diagram?: Diagram;
}

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function openArchitecture(options: Options = {}) {
  const jobs = [...(options.jobs ?? [job("succeeded")])];
  const calls: Call[] = [];
  const ff = fakeFetch({
    me: () => json(meFor({ roles: options.roles ?? ["consultant"] })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      const method = call.init?.method ?? "GET";
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === `/api/projects/${PID}`) return json(PROJECT);
      if (url.pathname === `/api/projects/${PID}/versions/v-1`) return json(version(1, PARAMS));
      if (url.pathname === `/api/projects/${PID}/versions/v-2`) return json(version(2, PARAMS));
      if (url.pathname === `/api/projects/${PID}/versions/v-1/generation`) {
        const next = jobs.length > 1 ? jobs.shift() : jobs[0];
        return next ? json(next) : json({ detail: "Not found" }, 404);
      }
      if (url.pathname === `/api/projects/${PID}/versions/v-1/diagram`) {
        return json(options.diagram ?? diagramState({ state: "queued" }));
      }
      if (url.pathname === `/api/projects/${PID}/versions/v-1/diagram/preview.svg`) {
        return new Response(PREVIEW, { headers: { "Content-Type": "image/svg+xml" } });
      }
      if (url.pathname === `/api/projects/${PID}/versions/v-1/generate` && method === "POST") {
        return options.generate ? options.generate() : json(job("queued", null, "job-2"), 202);
      }
      if (url.pathname === `/api/projects/${PID}/versions/v-1/parameters` && method === "PUT") {
        return options.putResponse
          ? options.putResponse()
          : json({ version: version(2, PARAMS), changed: [] }, 201);
      }
      return json({ detail: "unexpected" }, 500);
    },
    template: () => json({ template_version: "1.0.0", status: "published", schema: SCHEMA }),
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(`/projects/${PID}/versions/v-1/architecture`);
  await screen.findByRole("heading", { name: "Stage 2 of 8: Architecture" });
  return { ...ff, calls };
}

const field = (name: RegExp | string) => screen.getByLabelText(name);
const regenerateButtons = () => screen.getAllByRole("button", { name: "Regenerate" });

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});

describe("the parameter form", () => {
  it("builds its fields, options and bounds from the template schema", async () => {
    await openArchitecture();
    expect(field("Task size")).toHaveValue("0.5vcpu-1gb");
    const sizes = within(field("Task size")).getAllByRole("option").map((o) => o.textContent);
    expect(sizes).toEqual(["0.25 vCPU / 0.5 GB", "0.5 vCPU / 1 GB", "1 vCPU / 2 GB", "2 vCPU / 4 GB"]);
    const classes = within(field("Instance class")).getAllByRole("option").map((o) => o.textContent);
    expect(classes).toEqual(["db.t3.micro", "db.t3.small", "db.t3.medium"]);
    expect(screen.getByText("Allowed: 1 to 10")).toBeInTheDocument();
    expect(screen.getByText("Allowed: 20 to 1000")).toBeInTheDocument();
    expect(field("Minimum tasks")).toHaveValue("2");
    expect(field("Storage (GB)")).toHaveValue("50");
    const zones = screen.getByRole("radiogroup", { name: "Availability Zones" });
    expect(within(zones).getByRole("radio", { name: "2 AZs" })).toBeChecked();
    expect(within(zones).getByRole("radio", { name: "1 AZ" })).not.toBeChecked();
  });

  it("shows the modules in order and no out-of-scope services", async () => {
    await openArchitecture();
    const headings = screen
      .getAllByRole("heading", { level: 2 })
      .map((h) => h.textContent)
      .filter((t) => /Compute|Database|Network|Monitoring/.test(t ?? ""));
    expect(headings).toEqual([
      "Compute (ECS Fargate)",
      "Database (RDS PostgreSQL)",
      "Network",
      "Monitoring",
    ]);
    const text = document.body.textContent ?? "";
    for (const banned of [/NAT/, /Graviton|t4g/, /Aurora|EKS|CloudFront|WAF/]) {
      expect(text).not.toMatch(banned);
    }
  });

  it("shows progress in the diagram slot while the diagram renders", async () => {
    await openArchitecture();
    const slot = screen.getByRole("region", { name: "Diagram" });
    expect(await within(slot).findByText(/Rendering the diagram for v1/)).toBeInTheDocument();
  });

  it("shows the same preview as the Diagram stage, sanitized, with its check results", async () => {
    await openArchitecture({ diagram: diagramState() });
    const slot = screen.getByRole("region", { name: "Diagram" });
    const canvas = await within(slot).findByRole("group", { name: "Architecture diagram" });
    expect(canvas.querySelector("[data-node-id]")).not.toBeNull();
    expect(canvas.querySelector("script")).toBeNull();
    expect(within(slot).getByText("Diagram valid · Parity passed")).toBeInTheDocument();
    expect(within(slot).getByRole("link", { name: "Open in the Diagram stage" })).toHaveAttribute(
      "href",
      `/projects/${PID}/versions/v-1/diagram`,
    );
  });

  it("says when a check failed instead of showing a pass", async () => {
    await openArchitecture({ diagram: diagramState({ parity: "failed" }) });
    const slot = screen.getByRole("region", { name: "Diagram" });
    expect(await within(slot).findByText("Diagram valid · Parity failed")).toBeInTheDocument();
  });

  it("starts clean: nothing unapplied, Regenerate disabled", async () => {
    await openArchitecture();
    expect(screen.getByTestId("unapplied-status")).toHaveTextContent("Status: no unapplied changes");
    expect(screen.queryByTestId("unapplied-banner")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Regenerate" })).toBeDisabled();
  });
});

describe("validation", () => {
  it("shows the bound inline and blocks Regenerate", async () => {
    await openArchitecture();
    const input = field("Minimum tasks");
    await userEvent.clear(input);
    await userEvent.type(input, "12");
    const alert = await screen.findByText("Enter a value between 1 and 10.");
    expect(alert).toHaveAttribute("role", "alert");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input.getAttribute("aria-describedby")).toContain(alert.id);
    expect(screen.getByText("Fix input validation errors to regenerate")).toBeInTheDocument();
    for (const button of regenerateButtons()) expect(button).toBeDisabled();
  });

  it("enforces maximum at least minimum", async () => {
    await openArchitecture();
    const min = field("Minimum tasks");
    await userEvent.clear(min);
    await userEvent.type(min, "8");
    expect(
      await screen.findByText("Maximum tasks must be at least Minimum tasks."),
    ).toBeInTheDocument();
    for (const button of regenerateButtons()) expect(button).toBeDisabled();
  });

  it("clears the error when the value is fixed", async () => {
    await openArchitecture();
    const input = field("Backup retention (days)");
    await userEvent.clear(input);
    await userEvent.type(input, "99");
    await screen.findByText("Enter a value between 1 and 35.");
    await userEvent.clear(input);
    await userEvent.type(input, "14");
    await waitFor(() => expect(screen.queryByText(/Enter a value between 1 and 35/)).not.toBeInTheDocument());
  });
});

describe("unapplied changes", () => {
  it("marks the outputs stale and lists each change with old and new values", async () => {
    await openArchitecture();
    const max = field("Maximum tasks");
    await userEvent.clear(max);
    await userEvent.type(max, "8");
    await userEvent.selectOptions(field("Instance class"), "db.t3.medium");

    expect(await screen.findByTestId("unapplied-banner")).toHaveTextContent(
      "You have 2 unapplied changes.",
    );
    expect(screen.getByTestId("unapplied-status")).toHaveTextContent("Status: 2 unapplied changes");
    expect(document.body.textContent).not.toMatch(/mutation|uncommitted|commit/i); // no git terms
    const rail = screen.getByRole("navigation", { name: "Project stages" });
    for (const stage of ["Diagram", "Estimate", "Terraform"]) {
      expect(within(rail).getByText(stage).closest("li")).toHaveTextContent("Stale");
    }
    expect(within(rail).getByText("Intake").closest("li")).not.toHaveTextContent("Stale");

    const list = screen.getByRole("region", { name: "Unapplied changes" });
    expect(within(list).getByText("compute.max_tasks")).toBeInTheDocument();
    expect(within(list).getByText("database.instance_class")).toBeInTheDocument();
    expect(screen.getByText("Changed: 6 → 8")).toBeInTheDocument();
    expect(screen.getByText(/Out of date. It shows v1/)).toBeInTheDocument();
  });

  it("uses the singular for one change", async () => {
    await openArchitecture();
    await userEvent.selectOptions(field("Task size"), "1vcpu-2gb");
    expect(await screen.findByTestId("unapplied-banner")).toHaveTextContent("You have 1 unapplied change.");
  });

  it("undoes a single change", async () => {
    await openArchitecture();
    const max = field("Maximum tasks");
    await userEvent.clear(max);
    await userEvent.type(max, "8");
    await userEvent.selectOptions(field("Task size"), "2vcpu-4gb");
    await userEvent.click(await screen.findByRole("button", { name: "Undo change to Maximum tasks" }));
    expect(max).toHaveValue("6");
    expect(screen.getByTestId("unapplied-banner")).toHaveTextContent("1 unapplied change");
  });

  it("reverts everything", async () => {
    await openArchitecture();
    await userEvent.selectOptions(field("Task size"), "2vcpu-4gb");
    await userEvent.selectOptions(field("Instance class"), "db.t3.micro");
    await userEvent.click(await screen.findByRole("button", { name: "Revert changes" }));
    expect(field("Task size")).toHaveValue("0.5vcpu-1gb");
    expect(field("Instance class")).toHaveValue("db.t3.small");
    expect(screen.queryByTestId("unapplied-banner")).not.toBeInTheDocument();
  });

  it("keeps Continue to Estimate off while changes are unapplied", async () => {
    await openArchitecture();
    expect(screen.getByRole("link", { name: /Continue to Estimate/ })).toHaveAttribute(
      "href",
      `/projects/${PID}/versions/v-1/estimate`,
    );
    await userEvent.selectOptions(field("Task size"), "2vcpu-4gb");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Continue to Estimate/ })).toBeDisabled(),
    );
  });
});

describe("regenerate", () => {
  it("sends the full typed parameter set with an idempotency key and opens the new version", async () => {
    const { calls } = await openArchitecture();
    const max = field("Maximum tasks");
    await userEvent.clear(max);
    await userEvent.type(max, "8");
    await userEvent.click(screen.getAllByRole("button", { name: "Regenerate" })[0]);

    await waitFor(() =>
      expect(window.location.pathname).toBe(`/projects/${PID}/versions/v-2/architecture`),
    );
    const put = calls.find((c) => c.init?.method === "PUT");
    expect(put?.url).toBe(`/api/projects/${PID}/versions/v-1/parameters`);
    expect(JSON.parse(String(put?.init?.body))).toEqual({
      parameters: {
        ...PARAMS,
        compute: { task_size: "0.5vcpu-1gb", min_tasks: 2, max_tasks: 8 },
      },
    });
    expect((put?.init?.headers as Record<string, string>)["Idempotency-Key"]).toBeTruthy();
  });

  it("shows the API's messages on the fields it refused and keeps the form", async () => {
    await openArchitecture({
      putResponse: () =>
        json(
          { detail: [{ field: "compute.min_tasks", msg: "compute.min_tasks must be at most 10" }] },
          422,
        ),
    });
    await userEvent.selectOptions(field("Task size"), "2vcpu-4gb");
    await userEvent.click(screen.getAllByRole("button", { name: "Regenerate" })[0]);
    expect(await screen.findByText("compute.min_tasks must be at most 10")).toBeInTheDocument();
    expect(field("Task size")).toHaveValue("2vcpu-4gb");
    expect(window.location.pathname).toBe(`/projects/${PID}/versions/v-1/architecture`);
  });

  it("explains a refusal of the role", async () => {
    await openArchitecture({ putResponse: () => json({ detail: "Forbidden" }, 403) });
    await userEvent.selectOptions(field("Task size"), "2vcpu-4gb");
    await userEvent.click(screen.getAllByRole("button", { name: "Regenerate" })[0]);
    expect(await screen.findByText("Your role cannot change parameters.")).toBeInTheDocument();
  });
});

describe("generation progress", () => {
  it("shows progress while the job runs, then lets the consultant continue", async () => {
    await openArchitecture({ jobs: [job("queued"), job("running"), job("succeeded")] });
    const status = await screen.findByText(/Generating v1\./);
    expect(status.closest("[role=status]")).toBeInTheDocument();
    expect(screen.getByText(/Waiting for a worker/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to Estimate/ })).toBeDisabled();

    // The job is polled every two seconds until it finishes.
    expect(await screen.findByText("v1 is generated.", {}, { timeout: 6000 })).toBeInTheDocument();
    expect(screen.queryByText(/Generating v1\./)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Continue to Estimate/ })).toBeInTheDocument();
  }, 10000);

  it("shows a safe error for a failed job and starts a new one on request", async () => {
    const { calls } = await openArchitecture({
      jobs: [job("failed", "Artifact storage was unavailable after several attempts.")],
    });
    const alert = await screen.findByText(/Generation of v1 failed\./);
    expect(alert.closest("[role=alert]")).toHaveTextContent(
      "Artifact storage was unavailable after several attempts.",
    );
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Generating v1\./)).toBeInTheDocument();
    expect(calls.some((c) => c.url.endsWith("/v-1/generate") && c.init?.method === "POST")).toBe(true);
  });

  it("offers Generate for a version that never had a job", async () => {
    await openArchitecture({ jobs: [null] });
    expect(await screen.findByText("No generation has run for v1 yet.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Generate" })).toBeInTheDocument();
  });

  it("never starts a job just by opening the page", async () => {
    const { calls } = await openArchitecture({ jobs: [job("failed", "It failed.")] });
    await screen.findByText(/Generation of v1 failed\./);
    expect(calls.some((c) => c.url.endsWith("/generate"))).toBe(false);
  });
});

describe("roles", () => {
  it("lets a partner admin read the parameters but not change them", async () => {
    await openArchitecture({ roles: ["partner_admin"] });
    expect(field("Minimum tasks")).toBeDisabled();
    expect(field("Task size")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Regenerate" })).not.toBeInTheDocument();
    expect(screen.getByText(/Only consultants can change parameters/)).toBeInTheDocument();
  });
});

describe("accessibility", () => {
  it("names every control and ties hints and errors to their fields", async () => {
    await openArchitecture();
    const form = screen.getByRole("form", { name: "Architecture parameters" });
    for (const control of form.querySelectorAll("input, select")) {
      const label = control.id ? document.querySelector(`label[for="${control.id}"]`) : null;
      expect(label?.textContent?.trim(), control.outerHTML.slice(0, 60)).toBeTruthy();
    }
    expect(field("Minimum tasks").getAttribute("aria-describedby")).toContain("-hint");
  });

  it("reaches every parameter with the keyboard in reading order", async () => {
    await openArchitecture();
    const user = userEvent.setup();
    field("Task size").focus();
    for (const name of ["Minimum tasks", "Maximum tasks", "Instance class", "Storage (GB)", "Backup retention (days)"]) {
      await user.tab();
      expect(field(name)).toHaveFocus();
    }
    await user.tab();
    expect(screen.getByRole("radio", { name: "2 AZs" })).toHaveFocus();
    // Arrow keys change the choice, and the group is a single tab stop.
    await user.keyboard("[ArrowLeft]");
    expect(screen.getByRole("radio", { name: "1 AZ" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "1 AZ" })).toHaveFocus();
    await user.tab(); // the change now offers an Undo
    expect(screen.getByRole("button", { name: "Undo change to Availability Zones" })).toHaveFocus();
    await user.tab();
    expect(field("Log retention (days)")).toHaveFocus();
  });
});
