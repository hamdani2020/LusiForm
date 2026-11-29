import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Diagram, Graph, Mismatch } from "@/api/diagram";
import type { Role } from "@/api/me";
import type { Project } from "@/api/projects";
import { startDownload } from "@/lib/download";
import { fakeFetch, json, meFor, signInThroughCallback, type Call } from "@/test/helpers";

vi.mock("@/lib/download", () => ({ saveText: vi.fn(), startDownload: vi.fn() }));

const PID = "00000000-0000-0000-0000-000000000001";
const BASE = `/api/projects/${PID}`;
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

const SVG = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 400" width="800" height="400">
<script>window.hacked = true</script>
<g data-node-id="network.aws_internet_gateway.this" data-layer="edge" data-type="internet_gateway"><title>Internet gateway</title><rect width="50" height="50"/></g>
<g data-node-id="compute.aws_lb.this" data-layer="edge" data-type="load_balancer"><title>Application Load Balancer</title><rect width="50" height="50"/></g>
<g data-node-id="database.aws_db_instance.this" data-layer="data" data-type="rds_instance"><title>RDS PostgreSQL</title><rect width="50" height="50"/></g>
<a href="https://evil.example"><text>x</text></a><foreignObject><div>bad</div></foreignObject>
</svg>`;

const GRAPH: Graph = {
  nodes: [
    { id: "network.aws_internet_gateway.this", type: "internet_gateway", layer: "edge", group: "vpc", tf_address: "module.network.aws_internet_gateway.this", attributes: {} },
    { id: "compute.aws_lb.this", type: "load_balancer", layer: "edge", group: "vpc", tf_address: "module.compute.aws_lb.this", attributes: { scheme: "internet-facing" } },
    { id: "database.aws_db_instance.this", type: "rds_instance", layer: "data", group: "subnet-data-a", tf_address: "module.database.aws_db_instance.this", attributes: { engine: "postgres", storage_gb: 50, multi_az: true } },
  ],
  edges: [
    { from: "network.aws_internet_gateway.this", to: "compute.aws_lb.this", kind: "traffic" },
    { from: "compute.aws_lb.this", to: "database.aws_db_instance.this", kind: "data", port: 5432 },
  ],
};

const MISSING: Mismatch = {
  type: "missing_in_diagram",
  subject: "module.monitoring.aws_cloudwatch_log_group.ecs",
  where: "terraform (module monitoring)",
};
const EDGE: Mismatch = {
  type: "edge_without_reference",
  subject: "module.compute.aws_lb.this -> module.database.aws_db_instance.this",
  where: "diagram",
};

function diagram(overrides: Partial<Diagram> = {}): Diagram {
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
    finished_at: "2026-03-02T09:30:00Z",
    ...overrides,
  };
}

interface Options {
  roles?: Role[];
  diagram?: Diagram | (() => Diagram);
  post?: (call: Call) => Response;
  download?: (call: Call) => Response;
}

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function open(options: Options = {}) {
  const calls: Call[] = [];
  const ff = fakeFetch({
    me: () => json(meFor({ roles: options.roles ?? ["consultant"] })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      const method = call.init?.method ?? "GET";
      const v = `${BASE}/versions/v-2`;
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === BASE) return json(PROJECT);
      if (url.pathname === v) return json(VERSION);
      if (url.pathname === `${v}/diagram` && method === "GET") {
        const d = options.diagram ?? diagram();
        return json(typeof d === "function" ? d() : d);
      }
      if (url.pathname === `${v}/diagram` && method === "POST") {
        return options.post
          ? options.post(call)
          : json({ id: "d-2", version_id: "v-2", status: "queued", error: null }, 202);
      }
      if (url.pathname === `${v}/diagram/preview.svg`) {
        return new Response(SVG, { headers: { "Content-Type": "image/svg+xml" } });
      }
      if (url.pathname === `${v}/graph`) return json(GRAPH);
      if (url.pathname.startsWith(`${v}/diagram.`)) {
        const format = url.pathname.endsWith("drawio") ? "drawio" : "svg";
        return options.download
          ? options.download(call)
          : json({ format, url: `https://s3.test/a.${format}`, expires_in_seconds: 300, filename: `architecture-v2.${format}`, sha256: "a".repeat(64) });
      }
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(`/projects/${PID}/versions/v-2/diagram`);
  await screen.findByRole("heading", { name: "Stage 3 of 8: Diagram", level: 1 });
  return { ...ff, calls };
}

const canvas = () => screen.findByRole("group", { name: "Architecture diagram" });

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
  vi.mocked(startDownload).mockClear();
  delete (window as unknown as { hacked?: boolean }).hacked;
});
afterEach(() => vi.restoreAllMocks());

describe("the canvas", () => {
  it("shows the sanitized preview and the two check chips", async () => {
    await open();
    const view = await canvas();
    expect(view.querySelectorAll("[data-node-id]")).toHaveLength(3);
    expect(view.querySelector("script")).toBeNull();
    expect(view.querySelector("a")).toBeNull();
    expect(view.querySelector("foreignObject")).toBeNull();
    expect((window as unknown as { hacked?: boolean }).hacked).toBeUndefined();
    const chips = screen.getByLabelText("Diagram status");
    expect(chips).toHaveTextContent("Diagram valid");
    expect(chips).toHaveTextContent("Parity passed");
  });

  it("zooms and fits", async () => {
    await open();
    await canvas();
    const user = userEvent.setup();
    expect(screen.getByText("100%")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(screen.getByText("125%")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Zoom out" }));
    await user.click(screen.getByRole("button", { name: "Zoom out" }));
    expect(screen.getByText("75%")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Fit" }));
    expect(screen.getByText(/^\d+%$/)).toBeInTheDocument();
  });

  it("filters by layer by dimming the other layers", async () => {
    await open();
    const view = await canvas();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "data" }));
    expect(screen.getByRole("button", { name: "data" })).toHaveAttribute("aria-pressed", "true");
    const opacity = (id: string) => view.querySelector(`[data-node-id="${id}"]`)?.getAttribute("opacity");
    expect(opacity("database.aws_db_instance.this")).toBe("1");
    expect(opacity("compute.aws_lb.this")).toBe("0.2");
    await user.click(screen.getByRole("button", { name: "all" }));
    expect(opacity("compute.aws_lb.this")).toBe("1");
  });

  it("offers the four layers and all", async () => {
    await open();
    await canvas();
    const filter = screen.getByRole("group", { name: "Layer filter" });
    expect(within(filter).getAllByRole("button").map((b) => b.textContent)).toEqual([
      "all",
      "edge",
      "compute",
      "data",
      "monitoring",
    ]);
  });

  it("makes every component reachable and named for keyboard users", async () => {
    await open();
    const view = await canvas();
    const nodes = [...view.querySelectorAll("[data-node-id]")];
    expect(nodes.every((n) => n.getAttribute("tabindex") === "0" && n.getAttribute("role") === "button")).toBe(true);
    expect(nodes[0]).toHaveAttribute("aria-label", "Internet gateway");
  });
});

describe("the inspector", () => {
  it("lists the components until one is selected", async () => {
    await open();
    await canvas();
    const inspector = await screen.findByRole("complementary", { name: "Inspector" });
    expect(await within(inspector).findAllByRole("button", { name: /\(/ })).toHaveLength(3);
  });

  it("shows type, address, attributes, connections and a link to the source", async () => {
    await open();
    const view = await canvas();
    await screen.findByRole("button", { name: /Application Load Balancer \(this\)/ });
    await userEvent.setup().click(view.querySelector('[data-node-id="compute.aws_lb.this"]') as Element);
    const inspector = screen.getByRole("complementary", { name: "Inspector" });
    expect(within(inspector).getByText("Application Load Balancer")).toBeInTheDocument();
    expect(within(inspector).getByText("module.compute.aws_lb.this")).toBeInTheDocument();
    expect(within(inspector).getByText("internet-facing")).toBeInTheDocument();
    expect(within(inspector).getByText(/From Internet gateway \(this\)/)).toBeInTheDocument();
    expect(within(inspector).getByText(/To RDS PostgreSQL \(this\)/)).toHaveTextContent(":5432");
    const link = within(inspector).getByRole("link", { name: "View source in Files" });
    const href = new URL(link.getAttribute("href") ?? "", "http://x");
    expect(href.pathname).toBe(`/projects/${PID}/versions/v-2/terraform`);
    expect(href.searchParams.get("file")).toBe("modules/compute/main.tf");
    expect(href.searchParams.get("find")).toBe('resource "aws_lb" "this"');
  });

  it("selects from the keyboard and closes", async () => {
    await open();
    const view = await canvas();
    await screen.findByRole("button", { name: /RDS PostgreSQL \(this\)/ });
    const db = view.querySelector('[data-node-id="database.aws_db_instance.this"]') as HTMLElement;
    db.focus();
    const user = userEvent.setup();
    await user.keyboard("{Enter}");
    const inspector = screen.getByRole("complementary", { name: "Inspector" });
    expect(within(inspector).getByText("module.database.aws_db_instance.this")).toBeInTheDocument();
    expect(db).toHaveAttribute("aria-pressed", "true");
    await user.click(within(inspector).getByRole("button", { name: "Close inspector" }));
    expect(within(inspector).getByText(/Select a component/)).toBeInTheDocument();
  });
});

describe("downloads", () => {
  it("downloads the .drawio and SVG files through a link when both checks passed", async () => {
    const view = await open();
    await canvas();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Download .drawio" }));
    await waitFor(() => expect(startDownload).toHaveBeenCalledWith("https://s3.test/a.drawio"));
    await user.click(screen.getByRole("button", { name: "Download SVG" }));
    await waitFor(() => expect(startDownload).toHaveBeenCalledWith("https://s3.test/a.svg"));
    expect(view.calls.some((c) => c.url.endsWith("/diagram.drawio"))).toBe(true);
  });

  it("offers no download to a role that cannot use it", async () => {
    await open({ roles: ["partner_admin"] });
    await canvas();
    expect(screen.queryByRole("button", { name: /Download/ })).not.toBeInTheDocument();
  });

  it("shows the API's reason when it refuses", async () => {
    await open({ download: () => json({ detail: "The diagram cannot be downloaded until its checks have passed." }, 409) });
    await canvas();
    await userEvent.setup().click(screen.getByRole("button", { name: "Download SVG" }));
    expect(await screen.findByText(/cannot be downloaded until its checks have passed/)).toBeInTheDocument();
    expect(startDownload).not.toHaveBeenCalled();
  });

  it("continues to the Estimate stage", async () => {
    await open();
    await canvas();
    expect(screen.getByRole("link", { name: /Continue to Estimate/ })).toHaveAttribute(
      "href",
      `/projects/${PID}/versions/v-2/estimate`,
    );
  });
});

describe("a parity mismatch", () => {
  const failed = () =>
    diagram({ parity: "failed", mismatches: [MISSING, EDGE], downloads_allowed: false });

  it("says export is blocked and lists each mismatch with its type and resource", async () => {
    await open({ diagram: failed() });
    const alert = await screen.findByRole("alert", { name: "Why export is blocked" });
    expect(alert).toHaveTextContent("Parity check failed. The diagram and the Terraform project for v2 do not match");
    expect(alert).toHaveTextContent("export and diagram download are blocked");
    const table = screen.getByRole("table", { name: "Mismatches" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent("Missing in diagram");
    expect(rows[1]).toHaveTextContent("module.monitoring.aws_cloudwatch_log_group.ecs");
    expect(rows[1]).toHaveTextContent("Terraform creates this resource but the diagram does not show it");
    expect(rows[2]).toHaveTextContent("Connection without reference");
    expect(screen.getByText("Parity failed")).toBeInTheDocument();
  });

  it("disables both downloads and says why", async () => {
    await open({ diagram: failed() });
    await canvas();
    for (const name of ["Download .drawio", "Download SVG"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    expect(screen.getByText("Blocked by parity failure.")).toBeInTheDocument();
  });

  it("offers Regenerate as the only way forward and no edit or fix", async () => {
    const view = await open({ diagram: failed() });
    await canvas();
    const labels = [...screen.getAllByRole("button"), ...screen.getAllByRole("link")]
      .map((e) => (e.textContent ?? "").trim())
      .join(" | ");
    expect(labels).not.toMatch(/\bedit|\bfix|ignore|override|bypass|force|\bdraw\b|\bmove|rearrange|auto.?layout/i);
    await userEvent.setup().click(screen.getByRole("button", { name: "Regenerate" }));
    await waitFor(() => expect(view.calls.some((c) => c.url.endsWith("/diagram") && c.init?.method === "POST")).toBe(true));
    const post = view.calls.find((c) => c.init?.method === "POST");
    expect(post?.init?.body).toBeUndefined(); // no content: the worker draws from the stored graph
  });

  it("selects the affected component in the canvas", async () => {
    await open({ diagram: failed() });
    await canvas();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Show in canvas" }));
    const inspector = screen.getByRole("complementary", { name: "Inspector" });
    expect(await within(inspector).findByText("module.compute.aws_lb.this")).toBeInTheDocument();
  });

  it("marks the Diagram stage as blocked in the rail", async () => {
    await open({ diagram: failed() });
    await canvas();
    expect(within(screen.getByRole("navigation", { name: "Project stages" })).getByText("Blocked")).toBeInTheDocument();
  });

  it("does not offer Regenerate to a role that cannot use it", async () => {
    await open({ diagram: failed(), roles: ["partner_admin"] });
    await screen.findByRole("alert", { name: "Why export is blocked" });
    expect(screen.queryByRole("button", { name: "Regenerate" })).not.toBeInTheDocument();
  });

  it("lists validation problems when the file itself is invalid", async () => {
    await open({
      diagram: diagram({ validation: "failed", validation_problems: ["Cell x has no valid parent."], downloads_allowed: false }),
    });
    expect(await screen.findByText("Cell x has no valid parent.")).toBeInTheDocument();
    expect(screen.getByText("Diagram invalid")).toBeInTheDocument();
    expect(screen.getByText("Blocked by validation failure.")).toBeInTheDocument();
  });
});

describe("rendering and other states", () => {
  it("shows progress while a job runs, with no invented percentage", async () => {
    await open({ diagram: diagram({ state: "running", preview_available: false, validation: "pending", parity: "pending", downloads_allowed: false }) });
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Rendering the diagram");
    expect(document.body.textContent).not.toMatch(/\d+% complete/);
    expect(screen.getByRole("button", { name: "Download SVG" })).toBeDisabled();
  });

  it("explains a failed render and offers Regenerate", async () => {
    await open({ diagram: diagram({ state: "failed", error: "The graph changed.", preview_available: false, downloads_allowed: false }) });
    expect(await screen.findByText(/The diagram could not be rendered\./)).toBeInTheDocument();
    expect(screen.getByText(/The graph changed\./)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Regenerate" })).toBeEnabled();
  });

  it("says there is no diagram before generation finishes", async () => {
    await open({ diagram: diagram({ state: "none", job_id: null, preview_available: false, downloads_allowed: false }) });
    expect(await screen.findByText("No diagram yet", { selector: "h2" })).toBeInTheDocument();
  });

  it("makes no certification claim and names no out-of-scope service", async () => {
    await open();
    await canvas();
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/SOC ?2|HIPAA|PCI|ISO ?27001|FedRAMP|\bSLA\b|compliance|AST in sync|Governance/i);
    expect(text).not.toMatch(/NAT gateway|Graviton|t4g|Aurora|EKS|CloudFront|WAF/i);
  });
});
