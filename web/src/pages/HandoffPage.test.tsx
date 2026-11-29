import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Role } from "@/api/me";
import type { Project } from "@/api/projects";
import type { ContentItem, Handoff } from "@/api/terraform";
import { saveText, startDownload } from "@/lib/download";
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

const item = (id: ContentItem["id"], overrides: Partial<ContentItem> = {}): ContentItem => ({
  id,
  name: { terraform_package: "Terraform project", validation_report: "Validation report", estimate_csv: "Cost estimate", diagram: "Architecture diagram" }[id],
  format: { terraform_package: "zip", validation_report: "json", estimate_csv: "csv", diagram: "drawio" }[id],
  size_bytes: null,
  available: true,
  unavailable_reason: null,
  ...overrides,
});

function ready(overrides: Partial<Handoff> = {}): Handoff {
  return {
    version_number: 2,
    gate: { state: "passed", reasons: [] },
    parity: "passed",
    package_state: "ready",
    estimate: { id: "est-3", number: 3, monthly_total_usd: "204.20", annual_total_usd: "2450.40", price_snapshot_at: "2026-03-02T08:30:00Z" },
    sandbox: null,
    can_download: true,
    contents: [
      item("terraform_package", { size_bytes: 49152 }),
      item("validation_report", { size_bytes: 18432 }),
      item("estimate_csv"),
      item("diagram", { size_bytes: 1024 }),
    ],
    ...overrides,
  };
}

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function open(handoff: Handoff, roles: Role[] = ["consultant"]) {
  const calls: Call[] = [];
  const ff = fakeFetch({
    me: () => json(meFor({ roles })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      const v = `${BASE}/versions/v-2`;
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === BASE) return json(PROJECT);
      if (url.pathname === `${v}/handoff`) return json(handoff);
      if (url.pathname === `${v}/downloads`) {
        return json({ kind: "full", url: "https://s3.test/full.zip", expires_in_seconds: 300, filename: "f.zip", sha256: "a".repeat(64), estimate_number: 3 }, 201);
      }
      if (url.pathname === `${v}/validation/report`) return new Response('{"r":1}', { headers: { "Content-Type": "application/json" } });
      if (url.pathname === `${v}/estimate.csv`) return new Response("Version,v2\n", { headers: { "Content-Type": "text/csv" } });
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(`/projects/${PID}/versions/v-2/handoff`);
  await screen.findByRole("heading", { name: "Stage 8 of 8: Handoff", level: 1 });
  return { ...ff, calls };
}

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
  vi.mocked(startDownload).mockClear();
  vi.mocked(saveText).mockClear();
});
afterEach(() => vi.restoreAllMocks());

describe("the Handoff stage", () => {
  it("lists each item with its format and size, each downloadable on its own", async () => {
    await open(ready());
    const list = screen.getByRole("region", { name: "Package contents" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    expect(rows[0]).toHaveTextContent("Terraform project");
    expect(rows[0]).toHaveTextContent("ZIP • 48 KB");
    expect(rows[1]).toHaveTextContent("JSON • 18 KB");
    expect(within(rows[0]).getByRole("button", { name: "Download Terraform project" })).toBeEnabled();
  });

  it("summarizes the gate, parity, sandbox and estimate", async () => {
    await open(ready());
    const summary = screen.getByRole("region", { name: "Summary" });
    expect(summary).toHaveTextContent("Validation gate: Passed");
    expect(summary).toHaveTextContent("Diagram parity: Passed");
    expect(summary).toHaveTextContent("Estimate: $204.20 per month, $2,450.40 per year");
    expect(summary).toHaveTextContent("Estimate 3 of this version.");
  });

  it("says not available yet for inputs that do not exist, instead of a placeholder", async () => {
    await open(
      ready({
        parity: "pending",
        estimate: null,
        sandbox: null,
        gate: { state: "running", reasons: [] },
        package_state: "blocked",
        can_download: false,
        contents: [
          item("terraform_package", { available: false, unavailable_reason: "Blocked until validation passes and the diagram parity check passes." }),
          item("validation_report", { available: false, unavailable_reason: "Validation has not finished." }),
          item("estimate_csv", { available: false, unavailable_reason: "No estimate has been created yet." }),
          item("diagram", { available: false, unavailable_reason: "The diagram has not been generated or has not passed its checks." }),
        ],
      }),
    );
    const summary = screen.getByRole("region", { name: "Summary" });
    expect(summary).toHaveTextContent("Diagram parity: Not available yet");
    expect(summary).toHaveTextContent("Sandbox: Not available yet");
    expect(summary).toHaveTextContent("Estimate: Not available yet");
    expect(summary).toHaveTextContent("Validation gate: Running");
    expect(summary.textContent).not.toMatch(/\$\d|\b0 of\b|\b12 of 12\b/);
    for (const button of screen.getAllByRole("button", { name: /^Download (?!full)/ })) {
      expect(button).toBeDisabled();
    }
    expect(screen.getByRole("button", { name: /Download full package/ })).toBeDisabled();
    expect(screen.getAllByText(/Not available yet:/).length).toBe(4);
  });

  it("shows a failed gate with its reason and no way to download", async () => {
    await open(ready({ gate: { state: "failed", reasons: ["checkov reported 1 high-severity finding(s)"] }, package_state: "blocked", can_download: false }));
    expect(screen.getByRole("region", { name: "Summary" })).toHaveTextContent("checkov reported 1 high-severity finding(s)");
    expect(screen.getByRole("button", { name: /Download full package/ })).toBeDisabled();
    await userEvent.setup().click(screen.getByRole("button", { name: /Download full package/ }));
    expect(startDownload).not.toHaveBeenCalled();
  });

  it("downloads the full package for the estimate shown", async () => {
    const view = await open(ready());
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /Download full package/ }));
    await waitFor(() => expect(startDownload).toHaveBeenCalledWith("https://s3.test/full.zip"));
    const post = view.calls.find((c) => c.url.endsWith("/downloads"));
    expect(JSON.parse(String(post?.init?.body))).toEqual({ kind: "full", estimate_id: "est-3" });
  });

  it("needs an estimate for the full package", async () => {
    await open(ready({ estimate: null }));
    const button = screen.getByRole("button", { name: /Download full package/ });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "Create an estimate to include it in the full package.");
  });

  it("downloads the validation report and the estimate CSV by themselves", async () => {
    await open(ready());
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Download Validation report" }));
    await waitFor(() => expect(saveText).toHaveBeenCalledWith("validation-report-v2.json", '{"r":1}', "application/json"));
    await user.click(screen.getByRole("button", { name: "Download Cost estimate" }));
    await waitFor(() => expect(saveText).toHaveBeenCalledWith("estimate-v2.csv", "Version,v2\n", "text/csv;charset=utf-8"));
  });

  it("only offers download, with no sharing, portal or signing", async () => {
    await open(ready());
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/\bshare\b|portal|e-?sign|invite|public link|copy link/i);
    expect(text).not.toMatch(/SOC ?2|HIPAA|PCI|ISO ?27001|FedRAMP|\bSLA\b|compliance/i);
  });

  it("lets a partner admin read the summary but not download", async () => {
    await open(ready(), ["partner_admin"]);
    expect(screen.getByText(/Only consultants can download the package/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Download full package/ })).not.toBeInTheDocument();
    for (const button of screen.getAllByRole("button", { name: /^Download / })) expect(button).toBeDisabled();
  });
});
