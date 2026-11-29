import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Estimate } from "@/api/estimate";
import type { Role } from "@/api/me";
import type { Project } from "@/api/projects";
import { fakeFetch, json, meFor, signInThroughCallback, type Call } from "@/test/helpers";

const PID = "00000000-0000-0000-0000-000000000001";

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

const VERSION = {
  id: "v-2",
  project_id: PID,
  number: 2,
  label: "v2",
  template_version: "1.0.0",
  status: "draft",
  source_version_id: null,
  created_by: "u1",
  created_by_name: "Casey",
  created_at: "2026-03-01T10:00:00Z",
  intake: {},
  parameters: {},
};

function estimate(overrides: Partial<Estimate> = {}): Estimate {
  return {
    id: "est-1",
    version_id: "v-2",
    created_at: "2026-03-02T09:30:00Z",
    region: "us-east-1",
    monthly_total_usd: "204.20",
    annual_total_usd: "2450.40",
    price_snapshot_at: "2026-03-02T08:30:00Z",
    price_snapshot_age_seconds: 3600,
    stale_prices: 0,
    assumption_set_id: "set-1",
    assumptions: {
      requests_per_month: 12500000,
      database_storage_gb: 20,
      data_transfer_out_gb: 450,
      runtime_hours_per_month: 730,
      avg_log_bytes_per_request: 1024,
    },
    items: [
      {
        service: "AWS Fargate",
        terraform_resource: "module.compute.aws_ecs_service.app",
        billing_unit: "vCPU-hour",
        unit_price_usd: "0.0404800000",
        quantity: "365.0000000000",
        monthly_usd: "14.7752000000",
        price_stale: false,
      },
      {
        service: "Amazon RDS for PostgreSQL",
        terraform_resource: "module.database.aws_db_instance.this",
        billing_unit: "instance-hour",
        unit_price_usd: "0.0320000000",
        quantity: "730.0000000000",
        monthly_usd: "23.3600000000",
        price_stale: false,
      },
      {
        service: "Amazon CloudWatch Logs",
        terraform_resource: "module.monitoring.aws_cloudwatch_log_group.ecs",
        billing_unit: "GB ingested",
        unit_price_usd: "0.5000000000",
        quantity: "11.9209289551",
        monthly_usd: "5.9604644775",
        price_stale: false,
      },
    ],
    budget: { ceiling_usd: "600.0", percent_used: "34.0", over_budget: false },
    basis:
      "On-demand prices from the AWS Pricing API for the project's region, in US dollars. Excludes the free tier, taxes, support plans and credits.",
    ...overrides,
  };
}

interface Options {
  roles?: Role[];
  estimate?: () => Response;
  put?: (call: Call) => Response;
  refresh?: () => Response;
  csv?: () => Response;
}

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function openEstimate(options: Options = {}) {
  const calls: Call[] = [];
  const ff = fakeFetch({
    me: () => json(meFor({ roles: options.roles ?? ["consultant"] })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      const method = call.init?.method ?? "GET";
      const base = `/api/projects/${PID}`;
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === base) return json(PROJECT);
      if (url.pathname === `${base}/versions/v-2`) return json(VERSION);
      if (url.pathname === `${base}/versions/v-2/estimate`) {
        return options.estimate ? options.estimate() : json(estimate());
      }
      if (url.pathname === `${base}/versions/v-2/assumptions` && method === "PUT") {
        return options.put ? options.put(call) : json(estimate({ id: "est-2" }));
      }
      if (url.pathname === `${base}/versions/v-2/estimate/refresh` && method === "POST") {
        return options.refresh ? options.refresh() : json(estimate({ id: "est-3" }));
      }
      if (url.pathname === `${base}/versions/v-2/estimate.csv`) {
        return options.csv
          ? options.csv()
          : new Response("Version,v2\n", { headers: { "Content-Type": "text/csv" } });
      }
      if (url.pathname === `${base}/versions/v-2/generation`) {
        return json({ id: "j", version_id: "v-2", status: "running", error: null, created_at: "", started_at: null, finished_at: null });
      }
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(`/projects/${PID}/versions/v-2/estimate`);
  return { ...ff, calls };
}

const loaded = () => screen.findByRole("heading", { name: "Stage 4 of 8: Estimate" });

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});
afterEach(() => vi.restoreAllMocks());

describe("the estimate", () => {
  it("shows the monthly and annual totals, the budget use and the snapshot", async () => {
    await openEstimate();
    await loaded();
    expect(screen.getByTestId("monthly-total")).toHaveTextContent("$204.20");
    expect(screen.getByTestId("annual-total")).toHaveTextContent("$2,450.40");
    expect(screen.getByText("Annual total = 12 × monthly total")).toBeInTheDocument();
    expect(screen.getByTestId("budget-use")).toHaveTextContent(
      "34.0% of the $600.00 budget ceiling from intake",
    );
    expect(screen.getByRole("progressbar", { name: "Budget used" })).toHaveAttribute("aria-valuenow", "34");
    expect(screen.getByTestId("snapshot-text")).toHaveTextContent(
      "Prices from the AWS Pricing API, us-east-1, fetched Mar 2, 2026, 08:30 UTC",
    );
    expect(screen.queryByTestId("stale-note")).not.toBeInTheDocument();
  });

  it("lists each line item with service, resource, unit, price, quantity and monthly cost", async () => {
    await openEstimate();
    await loaded();
    const table = screen.getByRole("table", { name: "Estimate line items" });
    const row = within(table).getByRole("row", { name: /AWS Fargate/ });
    const cells = within(row).getAllByRole("cell").map((c) => c.textContent);
    expect(cells).toEqual([
      "AWS Fargate",
      "module.compute.aws_ecs_service.app",
      "vCPU-hour",
      "$0.04048",
      "365",
      "$14.78",
    ]);
    const logs = within(table).getByRole("row", { name: /CloudWatch/ });
    expect(within(logs).getAllByRole("cell")[4]).toHaveTextContent("11.9209");
    expect(within(table).getByRole("row", { name: /Monthly total/ })).toHaveTextContent("$204.20");
    expect(screen.getByText("3 billable components mapped to Terraform resources")).toBeInTheDocument();
  });

  it("states its basis and makes no claim beyond it", async () => {
    await openEstimate();
    await loaded();
    expect(screen.getByText(/On-demand prices from the AWS Pricing API/)).toBeInTheDocument();
    expect(screen.getByText(/Excludes the free tier, taxes, support plans and credits/)).toBeInTheDocument();
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/NAT|Graviton|t4g|guarantee|SLA\b|SOC ?2|HIPAA/i);
  });

  it("warns about old prices and how old they are", async () => {
    await openEstimate({
      estimate: () =>
        json(
          estimate({
            stale_prices: 2,
            price_snapshot_age_seconds: 3 * 86_400,
            items: estimate().items.map((i, n) => ({ ...i, price_stale: n < 2 })),
          }),
        ),
    });
    await loaded();
    expect(screen.getByTestId("stale-note")).toHaveTextContent(
      "2 of 3 prices could not be refreshed and are 3 days old.",
    );
    expect(screen.getByText("Old prices")).toBeInTheDocument();
    expect(screen.getAllByText("Old price")).toHaveLength(2); // the two affected rows
  });

  it("flags a monthly total over the budget ceiling", async () => {
    await openEstimate({
      estimate: () =>
        json(estimate({ budget: { ceiling_usd: "150.0", percent_used: "136.1", over_budget: true } })),
    });
    await loaded();
    expect(screen.getByTestId("budget-use")).toHaveTextContent("136.1% of the $150.00 budget ceiling");
    expect(screen.getByTestId("budget-use")).toHaveTextContent("Over budget.");
    expect(screen.getByRole("progressbar", { name: "Budget used" })).toHaveAttribute("aria-valuenow", "100");
  });

  it("shows no budget bar when the intake has no ceiling", async () => {
    await openEstimate({ estimate: () => json(estimate({ budget: null })) });
    await loaded();
    expect(screen.queryByRole("progressbar", { name: "Budget used" })).not.toBeInTheDocument();
  });
});

describe("assumptions", () => {
  it("shows the five assumptions with separators and the 'Terraform not changed' note", async () => {
    await openEstimate();
    await loaded();
    expect(screen.getByLabelText("Requests per month")).toHaveValue("12,500,000");
    expect(screen.getByLabelText("Database data size (GB)")).toHaveValue("20");
    expect(screen.getByLabelText("Data transfer out per month (GB)")).toHaveValue("450");
    expect(screen.getByLabelText("Runtime hours per month")).toHaveValue("730");
    expect(screen.getByLabelText("Average log size per request (bytes)")).toHaveValue("1,024");
    expect(screen.getByText(/Changing an assumption creates a new estimate for this version/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save assumptions" })).toBeDisabled();
  });

  it("saves an edit as a new estimate and shows it", async () => {
    const { calls } = await openEstimate({
      put: () => json(estimate({ id: "est-2", monthly_total_usd: "310.55", annual_total_usd: "3726.60" })),
    });
    await loaded();
    const requests = screen.getByLabelText("Requests per month");
    await userEvent.clear(requests);
    await userEvent.type(requests, "30,000,000");
    await userEvent.click(screen.getByRole("button", { name: "Save assumptions" }));

    expect(await screen.findByText(/This is a new estimate; the Terraform project is unchanged/)).toBeInTheDocument();
    expect(screen.getByTestId("monthly-total")).toHaveTextContent("$310.55");
    expect(screen.getByTestId("annual-total")).toHaveTextContent("$3,726.60");
    const put = calls.find((c) => c.init?.method === "PUT");
    expect(JSON.parse(String(put?.init?.body))).toEqual({
      requests_per_month: 30000000,
      database_storage_gb: 20,
      data_transfer_out_gb: 450,
      runtime_hours_per_month: 730,
      avg_log_bytes_per_request: 1024,
    });
    expect((put?.init?.headers as Record<string, string>)["Idempotency-Key"]).toBeTruthy();
  });

  it("refuses a bad value inline and sends nothing", async () => {
    const { calls } = await openEstimate();
    await loaded();
    const hours = screen.getByLabelText("Runtime hours per month");
    await userEvent.clear(hours);
    await userEvent.type(hours, "999");
    await userEvent.click(screen.getByRole("button", { name: "Save assumptions" }));
    const alert = await screen.findByText("Runtime hours per month: enter a value between 1 and 744.");
    expect(alert).toHaveAttribute("role", "alert");
    expect(hours).toHaveAttribute("aria-invalid", "true");
    expect(hours.getAttribute("aria-describedby")).toContain(alert.id);
    expect(calls.some((c) => c.init?.method === "PUT")).toBe(false);
  });

  it.each(["abc", "-5", "1.5", ""])("refuses %j", async (bad) => {
    await openEstimate();
    await loaded();
    const requests = screen.getByLabelText("Requests per month");
    await userEvent.clear(requests);
    if (bad) await userEvent.type(requests, bad);
    await userEvent.click(screen.getByRole("button", { name: "Save assumptions" }));
    expect(await screen.findByText(/Requests per month: enter a whole number/)).toBeInTheDocument();
  });

  it("shows the API's message when a price is missing and keeps the current estimate", async () => {
    await openEstimate({
      put: () =>
        json(
          {
            detail:
              "No price is available for AWS Fargate, vCPU-hour, for module.compute.aws_ecs_service.app in us-east-1. The AWS Pricing API could not be reached and no earlier price is saved.",
          },
          503,
        ),
    });
    await loaded();
    const requests = screen.getByLabelText("Requests per month");
    await userEvent.clear(requests);
    await userEvent.type(requests, "1");
    await userEvent.click(screen.getByRole("button", { name: "Save assumptions" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("No price is available for AWS Fargate, vCPU-hour");
    expect(alert).toHaveTextContent("us-east-1");
    expect(screen.getByTestId("monthly-total")).toHaveTextContent("$204.20");
  });
});

describe("refreshing prices", () => {
  it("fetches a new estimate", async () => {
    const { calls } = await openEstimate({
      refresh: () => json(estimate({ id: "est-3", monthly_total_usd: "219.00", annual_total_usd: "2628.00" })),
    });
    await loaded();
    await userEvent.click(screen.getByRole("button", { name: "Refresh prices" }));
    expect(await screen.findByText("Prices refreshed. This is a new estimate.")).toBeInTheDocument();
    expect(screen.getByTestId("monthly-total")).toHaveTextContent("$219.00");
    expect(calls.some((c) => c.url.endsWith("/estimate/refresh") && c.init?.method === "POST")).toBe(true);
  });

  it("says so when prices could not be refreshed and keeps the old estimate", async () => {
    await openEstimate({
      refresh: () => json({ detail: "Prices could not be refreshed from the AWS Pricing API." }, 503),
    });
    await loaded();
    await userEvent.click(screen.getByRole("button", { name: "Refresh prices" }));
    expect(
      await screen.findByText("Prices could not be refreshed from the AWS Pricing API."),
    ).toBeInTheDocument();
    expect(screen.getByTestId("monthly-total")).toHaveTextContent("$204.20");
  });
});

describe("CSV export", () => {
  it("downloads the file the API produced", async () => {
    const created: Blob[] = [];
    // jsdom has no object URLs; give it just these two for the test and put it back after.
    const target = URL as unknown as Record<string, unknown>;
    const original = { create: target.createObjectURL, revoke: target.revokeObjectURL };
    target.createObjectURL = (blob: Blob) => {
      created.push(blob);
      return "blob:test";
    };
    target.revokeObjectURL = vi.fn();
    const clicked: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicked.push(this.download);
    });
    const { calls } = await openEstimate({
      csv: () => new Response("Version,v2\nRegion,us-east-1\n", { headers: { "Content-Type": "text/csv" } }),
    });
    await loaded();
    await userEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    await waitFor(() => expect(clicked).toEqual(["estimate-v2.csv"]));
    expect(created).toHaveLength(1);
    expect(await created[0].text()).toBe("Version,v2\nRegion,us-east-1\n");
    expect(calls.some((c) => c.url.endsWith("/estimate.csv"))).toBe(true);
    target.createObjectURL = original.create;
    target.revokeObjectURL = original.revoke;
  });

  it("reports a failed export", async () => {
    await openEstimate({ csv: () => json({ detail: "x" }, 503) });
    await loaded();
    await userEvent.click(screen.getByRole("button", { name: "Export CSV" }));
    expect(await screen.findByText("The CSV could not be exported. Please try again.")).toBeInTheDocument();
  });
});

describe("when there is no estimate", () => {
  it("explains that generation has not finished", async () => {
    await openEstimate({
      estimate: () => json({ detail: "The architecture graph is not ready yet." }, 409),
    });
    expect(await screen.findByText("The architecture is still being generated")).toBeInTheDocument();
    expect(await screen.findByText(/It will be ready when generation finishes/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to Architecture" })).toHaveAttribute(
      "href",
      `/projects/${PID}/versions/v-2/architecture`,
    );
  });

  it("names the missing price when the Pricing API is down and nothing is cached", async () => {
    await openEstimate({
      estimate: () =>
        json(
          {
            detail:
              "No price is available for Amazon RDS for PostgreSQL, instance-hour, for module.database.aws_db_instance.this in us-east-1. The AWS Pricing API could not be reached and no earlier price is saved.",
          },
          503,
        ),
    });
    expect(await screen.findByText("No estimate yet")).toBeInTheDocument();
    expect(screen.getByText(/No price is available for Amazon RDS for PostgreSQL/)).toBeInTheDocument();
  });
});

describe("roles", () => {
  it("lets a partner admin read the estimate but not change anything", async () => {
    await openEstimate({ roles: ["partner_admin"] });
    await loaded();
    expect(screen.getByLabelText("Requests per month")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save assumptions" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Refresh prices" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeInTheDocument();
  });
});

describe("navigation", () => {
  it("links back to Architecture and holds Terraform for a later release", async () => {
    await openEstimate();
    await loaded();
    expect(screen.getByRole("link", { name: /Back to Architecture/ })).toHaveAttribute(
      "href",
      `/projects/${PID}/versions/v-2/architecture`,
    );
    expect(screen.getByRole("button", { name: /Continue to Terraform/ })).toBeDisabled();
    const rail = screen.getByRole("navigation", { name: "Project stages" });
    expect(within(rail).getByRole("link", { name: /Estimate/ })).toHaveAttribute("aria-current", "step");
    expect(within(rail).getByRole("link", { name: /Architecture/ })).toHaveAttribute(
      "href",
      `/projects/${PID}/versions/v-2/architecture`,
    );
  });
});
