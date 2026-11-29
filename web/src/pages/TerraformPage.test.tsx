import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Role } from "@/api/me";
import type { Project } from "@/api/projects";
import type { Download, FilesInfo, Finding, Handoff, ToolResult, Validation } from "@/api/terraform";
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

const MAIN_TF = 'terraform {\n  required_version = ">= 1.10.0"\n}\n\nmodule "network" {\n  source = "./modules/network"\n}\n';
const MONITORING_TF = Array.from({ length: 20 }, (_, i) => `# line ${i + 1}`).join("\n") + "\n";
const CONTENT: Record<string, string> = {
  "main.tf": MAIN_TF,
  "variables.tf": 'variable "region" {}\n',
  "README.md": "# Checkout\n",
  "modules/network/main.tf": 'resource "aws_vpc" "this" {}\n',
  "modules/monitoring/main.tf": MONITORING_TF,
};
const HASH = "d8a2c1e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9013f19";

const FILES: FilesInfo = {
  template: "startup",
  template_version: "1.0.0",
  manifest_sha256: HASH,
  terraform_constraint: ">= 1.10.0",
  aws_provider_constraint: "~> 5.47",
  files: Object.keys(CONTENT).map((path) => ({ path, sha256: "a".repeat(64) })),
};

const tool = (name: ToolResult["tool"], overrides: Partial<ToolResult> = {}): ToolResult => ({
  tool: name,
  tool_version: { terraform_fmt: "1.10.5", terraform_validate: "1.10.5", tflint: "0.54.0", checkov: "3.4.3" }[name],
  status: "passed",
  exit_code: 0,
  severity_counts: { HIGH: 0, MEDIUM: 0, LOW: 0 },
  summary: "ok",
  ...overrides,
});

function validation(overrides: Partial<Validation> = {}): Validation {
  return {
    state: "finished",
    job_id: "job-1",
    error: null,
    gate: { passed: true, reasons: [] },
    parity_passed: true,
    export_allowed: true,
    tools: [
      tool("terraform_fmt", { summary: "All files are formatted." }),
      tool("terraform_validate", { summary: "The configuration is valid." }),
      tool("tflint", { summary: "0 errors, 0 warnings, 0 notices." }),
      tool("checkov", { severity_counts: { HIGH: 0, MEDIUM: 1, LOW: 1 }, summary: "0 high-severity findings, 1 medium, 1 low." }),
    ],
    totals: { HIGH: 0, MEDIUM: 1, LOW: 1 },
    report_available: true,
    finished_at: "2026-03-02T09:30:00Z",
    ...overrides,
  };
}

const finding = (id: string, severity: Finding["severity"], overrides: Partial<Finding> = {}): Finding => ({
  id,
  tool: "checkov",
  rule_id: `CKV_${id}`,
  severity,
  message: `Message ${id}`,
  file: "modules/monitoring/main.tf",
  line: 12,
  ...overrides,
});

function handoff(overrides: Partial<Handoff> = {}): Handoff {
  return {
    version_number: 2,
    gate: { state: "passed", reasons: [] },
    parity: "passed",
    package_state: "ready",
    estimate: null,
    sandbox: null,
    contents: [],
    can_download: true,
    ...overrides,
  };
}

interface Options {
  roles?: Role[];
  files?: () => Response;
  validation?: Validation;
  findings?: Finding[];
  handoff?: Handoff;
  download?: (call: Call) => Response;
}

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function open(path = "terraform", options: Options = {}) {
  const calls: Call[] = [];
  const findings = options.findings ?? [finding("1", "MEDIUM"), finding("2", "LOW", { file: "main.tf", line: 2 })];
  const ff = fakeFetch({
    me: () => json(meFor({ roles: options.roles ?? ["consultant"] })),
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      const method = call.init?.method ?? "GET";
      const v = `${BASE}/versions/v-2`;
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === BASE) return json(PROJECT);
      if (url.pathname === `${v}/files`) return options.files ? options.files() : json(FILES);
      if (url.pathname === `${v}/files/content`) {
        const text = CONTENT[url.searchParams.get("path") ?? ""];
        return text === undefined
          ? json({ detail: "Not Found" }, 404)
          : json({ path: url.searchParams.get("path"), sha256: "a".repeat(64), line_count: text.split("\n").length - 1, content: text });
      }
      if (url.pathname === `${v}/validation`) return json(options.validation ?? validation());
      if (url.pathname === `${v}/validation/findings`) return json({ total: findings.length, items: findings });
      if (url.pathname === `${v}/validation/report`) return new Response("{}", { headers: { "Content-Type": "application/json" } });
      if (url.pathname === `${v}/handoff`) return json(options.handoff ?? handoff());
      if (url.pathname === `${v}/downloads` && method === "POST") {
        return options.download
          ? options.download(call)
          : json({ kind: "base", url: "https://s3.test/x.zip", expires_in_seconds: 300, filename: "x.zip", sha256: "a".repeat(64), estimate_number: null } satisfies Download, 201);
      }
      if (url.pathname === `${v}/generation`) return json({ detail: "Not Found" }, 404);
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(`/projects/${PID}/versions/v-2/${path}`);
  return { ...ff, calls };
}

const loaded = () => screen.findByRole("heading", { name: "Stage 5 of 8: Terraform" });

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
  vi.mocked(startDownload).mockClear();
  vi.mocked(saveText).mockClear();
});
afterEach(() => vi.restoreAllMocks());

describe("the Files view", () => {
  it("shows the tree, the open file with line numbers, read-only, and the version facts", async () => {
    await open();
    await loaded();
    const tree = screen.getByRole("navigation", { name: "Project files" });
    expect(within(tree).getByRole("link", { name: "main.tf" })).toHaveAttribute("aria-current", "true");
    expect(within(tree).getByText("modules/network")).toBeInTheDocument();
    expect(within(tree).getByText("5 files")).toBeInTheDocument();

    const body = await screen.findByRole("region", { name: "File contents" });
    expect(within(body).getAllByTestId("line-number").map((n) => n.textContent)).toEqual(
      ["1", "2", "3", "4", "5", "6", "7"],
    );
    expect(screen.getByText("READ-ONLY")).toBeInTheDocument();
    expect(screen.getByText(/Generated files are read-only/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();

    const facts = screen.getByLabelText("Project facts");
    expect(facts).toHaveTextContent("Template 1.0.0");
    expect(facts).toHaveTextContent("Terraform >= 1.10.0");
    expect(facts).toHaveTextContent("AWS provider ~> 5.47");
    expect(facts).toHaveTextContent("Manifest sha256:d8a2c1…3f19");
  });

  it("opens another file from the tree", async () => {
    await open();
    await loaded();
    const user = userEvent.setup();
    await user.click(within(screen.getByRole("navigation", { name: "Project files" })).getByRole("link", { name: "variables.tf" }));
    const body = await screen.findByRole("region", { name: "File contents" });
    await waitFor(() => expect(body).toHaveTextContent('variable "region" {}'));
  });

  it("opens a named file at a named line", async () => {
    await open("terraform?tab=files&file=modules/monitoring/main.tf&line=12");
    await loaded();
    const body = await screen.findByRole("region", { name: "File contents" });
    await waitFor(() => expect(body).toHaveTextContent("# line 12"));
    const lines = body.querySelectorAll('[aria-current="location"]');
    expect(lines).toHaveLength(1);
    expect(lines[0]).toHaveAttribute("id", "L12");
  });

  it("opens a file at the line that declares a resource when asked to find it", async () => {
    await open('terraform?tab=files&file=modules/network/main.tf&find=resource "aws_vpc" "this"');
    await loaded();
    const body = await screen.findByRole("region", { name: "File contents" });
    await waitFor(() => expect(body.querySelector('[aria-current="location"]')).toHaveAttribute("id", "L1"));
    expect(body).toHaveTextContent('resource "aws_vpc" "this"');
  });

  it("ignores a file name that is not in the project", async () => {
    await open("terraform?file=../../etc/passwd");
    await loaded();
    expect(await screen.findByRole("region", { name: "File contents" })).toHaveTextContent("required_version");
  });

  it("says when the project has not been generated", async () => {
    await open("terraform", { files: () => json({ detail: "Not Found" }, 404) });
    expect(await screen.findByText("The Terraform project isn't ready yet")).toBeInTheDocument();
  });
});

describe("the Validation view", () => {
  it("shows each validator with its version, the gate banner, and review notes", async () => {
    await open("terraform?tab=validation");
    await loaded();
    expect(await screen.findByText("Terraform gate passed.")).toBeInTheDocument();
    const cards = within(screen.getByRole("region", { name: "Validators" })).getAllByRole("listitem");
    expect(cards.map((c) => c.querySelector("h3")?.textContent)).toEqual(["terraform fmt", "terraform validate", "tflint", "Checkov"]);
    expect(cards[3]).toHaveTextContent("3.4.3");
    expect(cards[3]).toHaveTextContent("Passed");
    expect(screen.getByText("Validation checks")).toBeInTheDocument();
    expect(screen.getByText(/Medium and low findings are shown for review and do not block it/)).toBeInTheDocument();
  });

  it("filters findings by severity", async () => {
    await open("terraform?tab=validation");
    const user = userEvent.setup();
    const table = await screen.findByRole("table", { name: "Findings" });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    await user.click(screen.getByRole("button", { name: "Low (1)" }));
    const rows = within(screen.getByRole("table", { name: "Findings" })).getAllByRole("row");
    expect(rows).toHaveLength(2);
    expect(rows[1]).toHaveTextContent("CKV_2");
    await user.click(screen.getByRole("button", { name: "High (0)" }));
    expect(screen.getByText("No findings at this severity.")).toBeInTheDocument();
  });

  it("links a finding's file and line into the Files view", async () => {
    await open("terraform?tab=validation");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("link", { name: "modules/monitoring/main.tf:12" }));
    const body = await screen.findByRole("region", { name: "File contents" });
    await waitFor(() => expect(body).toHaveTextContent("# line 12"));
    expect(body.querySelector('[aria-current="location"]')).toHaveAttribute("id", "L12");
    expect(screen.getByRole("link", { name: "modules/monitoring/main.tf" })).toHaveAttribute("aria-current", "true");
  });

  it("downloads the validation report", async () => {
    await open("terraform?tab=validation");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: /Download validation report/ }));
    await waitFor(() => expect(saveText).toHaveBeenCalledWith("validation-report.json", "{}", "application/json"));
  });

  it("shows a running validation without results", async () => {
    await open("terraform?tab=validation", {
      validation: validation({ state: "running", tools: [], totals: { HIGH: 0, MEDIUM: 0, LOW: 0 }, gate: { passed: false, reasons: ["validation has not finished"] }, export_allowed: false, report_available: false }),
    });
    expect(await screen.findByText("Validation is running.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to Handoff/ })).toBeDisabled();
  });

  it("says when validation could not run", async () => {
    await open("terraform?tab=validation", {
      validation: validation({ state: "failed", error: "A project file was changed.", tools: [], gate: { passed: false, reasons: ["validation could not run"] }, export_allowed: false, report_available: false }),
    });
    expect(await screen.findByText(/Validation could not run\./)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("A project file was changed.");
  });

  it("keeps Handoff closed while the diagram parity check is pending", async () => {
    await open("terraform?tab=validation", {
      validation: validation({ parity_passed: false, export_allowed: false }),
      handoff: handoff({ package_state: "blocked", can_download: false, parity: "pending" }),
    });
    expect(await screen.findByText(/diagram parity check, which has not passed yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Continue to Handoff/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Download project/ })).toBeDisabled();
  });
});

describe("the blocked state", () => {
  const blockedValidation = () =>
    validation({
      gate: { passed: false, reasons: ["checkov reported 1 high-severity finding(s)"] },
      export_allowed: false,
      tools: [
        tool("terraform_fmt"),
        tool("terraform_validate"),
        tool("tflint"),
        tool("checkov", { status: "failed", exit_code: 1, severity_counts: { HIGH: 1, MEDIUM: 0, LOW: 1 }, summary: "1 high-severity finding, 0 medium, 1 low." }),
      ],
      totals: { HIGH: 1, MEDIUM: 0, LOW: 1 },
    });
  const blockedOptions = (): Options => ({
    validation: blockedValidation(),
    findings: [finding("158", "HIGH", { line: 8 }), finding("338", "LOW")],
    handoff: handoff({ package_state: "blocked", can_download: false, gate: { state: "failed", reasons: ["checkov"] } }),
  });

  it("says export is blocked, why, and what to do", async () => {
    await open("terraform?tab=validation", blockedOptions());
    await loaded();
    const banner = await screen.findByText(/Export is blocked\. 1 high-severity finding\./);
    expect(banner.closest('[role="alert"]')).toHaveTextContent("Blocking findings cannot be ignored or overridden.");
    const why = screen.getByRole("region", { name: "Why export is blocked" });
    expect(why).toHaveTextContent("CKV_158");
    expect(why).toHaveTextContent("modules/monitoring/main.tf");
    expect(why).toHaveTextContent("platform operator fixes it in a new template version");
    expect(screen.getByText("High – blocking")).toBeInTheDocument();
    expect(within(screen.getByRole("navigation", { name: "Project stages" })).getByText("Blocked")).toBeInTheDocument();
  });

  it("disables download and continue, and offers no way around the block", async () => {
    await open("terraform?tab=validation", blockedOptions());
    await screen.findByText(/Export is blocked/);
    expect(screen.getByRole("button", { name: /Download project/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Continue to Handoff/ })).toBeDisabled();
    const labels = [...screen.getAllByRole("button"), ...screen.getAllByRole("link")]
      .map((e) => e.textContent ?? "")
      .join(" | ");
    expect(labels).not.toMatch(/ignore|bypass|override|suppress|skip|quick.?fix|force|accept risk/i);
    expect(await screen.findByRole("link", { name: "View in Files" })).toHaveAttribute("href", expect.stringContaining("file=modules%2Fmonitoring%2Fmain.tf"));
  });

  it("does not start a download when the button is pressed while blocked", async () => {
    const view = await open("terraform?tab=validation", blockedOptions());
    await screen.findByText(/Export is blocked/);
    await userEvent.setup().click(screen.getByRole("button", { name: /Download project/ }));
    expect(view.calls.some((c) => c.url.endsWith("/downloads"))).toBe(false);
    expect(startDownload).not.toHaveBeenCalled();
  });
});

describe("downloading the project", () => {
  it("asks for a link and starts the download", async () => {
    const view = await open();
    await loaded();
    const button = await screen.findByRole("button", { name: /Download project/ });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.setup().click(button);
    await waitFor(() => expect(startDownload).toHaveBeenCalledWith("https://s3.test/x.zip"));
    const post = view.calls.find((c) => c.url.endsWith("/downloads"));
    expect(JSON.parse(String(post?.init?.body))).toEqual({ kind: "base" });
  });

  it("shows why when the API refuses", async () => {
    await open("terraform", { download: () => json({ detail: "Export is blocked: validation has not finished." }, 409) });
    await loaded();
    const button = await screen.findByRole("button", { name: /Download project/ });
    await waitFor(() => expect(button).toBeEnabled());
    await userEvent.setup().click(button);
    expect(await screen.findByText("Export is blocked: validation has not finished.")).toBeInTheDocument();
    expect(startDownload).not.toHaveBeenCalled();
  });

  it("waits while the package is being prepared", async () => {
    await open("terraform", { handoff: handoff({ package_state: "preparing", can_download: false }) });
    await loaded();
    const button = await screen.findByRole("button", { name: /Download project/ });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("title", "The package is being prepared.");
  });

  it("offers no download to a role that cannot use it", async () => {
    await open("terraform", { roles: ["partner_admin"] });
    await loaded();
    expect(screen.queryByRole("button", { name: /Download project/ })).not.toBeInTheDocument();
  });
});

describe("what the stage says", () => {
  it("makes no certification or compliance claim and no sandbox figure", async () => {
    await open("terraform?tab=validation");
    await loaded();
    await screen.findByText("Terraform gate passed.");
    const text = document.body.textContent ?? "";
    expect(text).not.toMatch(/compliance|SOC ?2|PCI|HIPAA|ISO ?27001|FedRAMP|\bSLA\b|NAT gateway|Graviton/i);
    expect(text).toMatch(/not a certification/);
    expect(text).not.toMatch(/\bgit\b|commit|branch/i);
  });
});

describe("the stage rail", () => {
  it("marks Terraform as the current stage and links Validation and Handoff", async () => {
    await open();
    await loaded();
    const rail = screen.getByRole("navigation", { name: "Project stages" });
    expect(within(rail).getByRole("link", { name: /Terraform/ })).toHaveAttribute("aria-current", "step");
    expect(within(rail).getByRole("link", { name: /Validation/ })).toHaveAttribute("href", expect.stringContaining("tab=validation"));
    expect(within(rail).getByRole("link", { name: /Handoff/ })).toHaveAttribute("href", expect.stringContaining("/handoff"));
  });

  it("gives keyboard users labelled tabs and a labelled, focusable file region", async () => {
    await open();
    await loaded();
    const tabs = screen.getByRole("tablist", { name: "Terraform stage" });
    expect(within(tabs).getAllByRole("tab").map((t) => t.textContent)).toEqual(expect.arrayContaining([expect.stringContaining("Files"), expect.stringContaining("Validation")]));
    expect(await screen.findByRole("region", { name: "File contents" })).toHaveAttribute("tabindex", "0");
  });
});
