import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { Project } from "@/api/projects";
import type { Version, VersionCompare, VersionSummary } from "@/api/versions";
import { fakeFetch, json, signInThroughCallback, type Call } from "@/test/helpers";

const PID = "00000000-0000-0000-0000-000000000001";

const PROJECT: Project = {
  id: PID,
  name: "Checkout",
  customer_name: "Acme",
  region: "eu-west-1",
  current_version: 3,
  current_version_label: "v3",
  status: "draft",
  created_by: "u1",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

function summary(n: number, overrides: Partial<VersionSummary> = {}): VersionSummary {
  return {
    id: `v-${n}`,
    project_id: PID,
    number: n,
    label: `v${n}`,
    template_version: "1.0.0",
    status: "draft",
    source_version_id: null,
    created_by: "u1",
    created_by_name: "Casey Consultant",
    created_at: `2026-03-0${n}T10:30:00Z`,
    ...overrides,
  };
}

const VERSIONS = [
  summary(3, { source_version_id: "v-2", status: "validated" }),
  summary(2, { source_version_id: "v-1" }),
  summary(1),
];

const COMPARE: VersionCompare = {
  a: VERSIONS[1],
  b: VERSIONS[0],
  intake: [{ field: "notes", old: null, new: "new note" }],
  parameters: [
    { field: "compute.max_tasks", old: 4, new: 8 },
    { field: "compute.spot", old: 1, new: null },
  ],
};

const STORED: Version = {
  ...VERSIONS[2],
  intake: {
    region: "eu-west-1",
    workload_type: "saas_web_app_api",
    expected_users: 500,
    notes: "<b>not markup</b>",
  },
  parameters: { network: { az_count: 2 }, compute: { min_tasks: 2 } },
};

async function goTo(path: string) {
  await act(async () => {
    window.history.pushState(null, "", path);
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
}

async function openHistory(versions: VersionSummary[] = VERSIONS, path = `/projects/${PID}/versions`) {
  const calls: Call[] = [];
  const ff = fakeFetch({
    projects: (call) => {
      calls.push(call);
      const url = new URL(call.url, "http://x");
      if (url.pathname === "/api/projects") return json([PROJECT]);
      if (url.pathname === `/api/projects/${PID}`) return json(PROJECT);
      if (url.pathname === `/api/projects/${PID}/versions`) return json(versions);
      if (url.pathname === `/api/projects/${PID}/versions/compare`) {
        const a = url.searchParams.get("a");
        const b = url.searchParams.get("b");
        return json({ ...COMPARE, a: versions.find((v) => v.id === a), b: versions.find((v) => v.id === b) });
      }
      if (url.pathname === `/api/projects/${PID}/versions/v-1`) return json(STORED);
      if (url.pathname.startsWith(`/api/projects/${PID}/versions/`)) return json({ detail: "x" }, 404);
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await screen.findByRole("heading", { name: "Projects", level: 1 });
  await goTo(path);
  return { ...ff, calls: ff.calls };
}

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});

describe("version history", () => {
  it("lists versions newest first with creator, time, template semver and status", async () => {
    await openHistory();
    const table = await screen.findByRole("table", { name: /Project versions/ });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell")[0].textContent)).toEqual([
      expect.stringContaining("v3"),
      expect.stringContaining("v2"),
      expect.stringContaining("v1"),
    ]);
    const first = rows[0];
    expect(within(first).getByText("Latest")).toBeInTheDocument();
    expect(within(first).getByText("Validated")).toBeInTheDocument();
    expect(within(first).getByText("Casey Consultant")).toBeInTheDocument();
    expect(within(first).getByText("Mar 3, 2026, 10:30 UTC")).toBeInTheDocument();
    expect(within(first).getByText("Edited from v2")).toBeInTheDocument();
    // Template versions are semver and project versions are vN; the two are never mixed up.
    expect(within(first).getByText("1.0.0")).toBeInTheDocument();
  });

  it("explains that versions are immutable and that edits create new versions", async () => {
    await openHistory();
    expect(await screen.findByText("Append-only and immutable")).toBeInTheDocument();
    expect(
      screen.getByText(/Each version is immutable. Editing the intake or the parameters creates a new version./),
    ).toBeInTheDocument();
  });

  it("shows nothing outside the intake and versions scope", async () => {
    await openHistory();
    await screen.findByRole("table", { name: /Project versions/ });
    const text = document.body.textContent ?? "";
    for (const banned of [/download/i, /manifest/i, /soc ?2/i, /\$\d/, /nat gateway/i]) {
      expect(text).not.toMatch(banned);
    }
  });

  it("links each version to its stored view", async () => {
    await openHistory();
    const link = await screen.findByRole("link", { name: "Open v1" });
    expect(link).toHaveAttribute("href", `/projects/${PID}/versions/v-1`);
  });

  it("explains the empty case and points back to the intake", async () => {
    await openHistory([]);
    expect(await screen.findByText("No versions yet.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to intake" })).toHaveAttribute(
      "href",
      `/projects/${PID}/intake`,
    );
  });
});

describe("compare", () => {
  it("compares the previous version with the newest by default and shows the diff", async () => {
    const { calls } = await openHistory();
    await screen.findByTestId("diff-summary");
    expect(screen.getByLabelText("Base")).toHaveValue("v-2");
    expect(screen.getByLabelText("Target")).toHaveValue("v-3");
    const call = calls.find((c) => c.url.includes("/versions/compare"));
    expect(call?.url).toContain("a=v-2");
    expect(call?.url).toContain("b=v-3");

    expect(screen.getByTestId("diff-summary")).toHaveTextContent("1 changed, 1 added, 1 removed.");
    const params = screen.getByRole("table", { name: "Parameters that differ" });
    const row = within(params).getByRole("row", { name: /compute.max_tasks/ });
    expect(within(row).getByText("4")).toBeInTheDocument();
    expect(within(row).getByText("8")).toBeInTheDocument();
    expect(within(row).getByText("Changed")).toBeInTheDocument();
    expect(within(params).getByRole("row", { name: /compute.spot/ })).toHaveTextContent("Removed");
    const intake = screen.getByRole("table", { name: "Intake that differ" });
    expect(within(intake).getByRole("row", { name: /Notes/ })).toHaveTextContent("Added");
  });

  it("shows note text as text, not markup", async () => {
    await openHistory();
    await screen.findByTestId("diff-summary");
    const intake = screen.getByRole("table", { name: "Intake that differ" });
    expect(within(intake).getByText("new note")).toBeInTheDocument();
  });

  it("swaps base and target and asks for the reverse comparison", async () => {
    const { calls } = await openHistory();
    await screen.findByTestId("diff-summary");
    await userEvent.click(screen.getByRole("button", { name: "Swap" }));
    expect(screen.getByLabelText("Base")).toHaveValue("v-3");
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes("a=v-3") && c.url.includes("b=v-2"))).toBe(true),
    );
  });

  it("does not compare a version with itself", async () => {
    const { calls } = await openHistory();
    await screen.findByTestId("diff-summary");
    const before = calls.filter((c) => c.url.includes("/compare")).length;
    await userEvent.selectOptions(screen.getByLabelText("Base"), "v-3");
    expect(screen.getByText("Choose two different versions to compare.")).toBeInTheDocument();
    expect(calls.filter((c) => c.url.includes("/compare"))).toHaveLength(before);
  });

  it("needs two versions", async () => {
    await openHistory([summary(1)]);
    expect(await screen.findByText(/Comparing needs at least two versions/)).toBeInTheDocument();
  });
});

describe("open a version", () => {
  it("shows the intake and parameters exactly as stored, as text", async () => {
    await openHistory(VERSIONS, `/projects/${PID}/versions/v-1`);
    expect(await screen.findByRole("heading", { name: "Version v1" })).toBeInTheDocument();
    const intake = screen.getByRole("region", { name: "Intake" });
    expect(within(intake).getByText("Workload type")).toBeInTheDocument();
    expect(within(intake).getByText("saas_web_app_api")).toBeInTheDocument();
    expect(within(intake).getByText("<b>not markup</b>")).toBeInTheDocument();
    expect(document.querySelector("dd b")).toBeNull();
    const params = screen.getByRole("region", { name: "Parameters" });
    expect(within(params).getByText("network.az_count")).toBeInTheDocument();
    expect(screen.getByText(/It cannot be changed; edits create a new version/)).toBeInTheDocument();
  });

  it("says when the version does not exist", async () => {
    await openHistory(VERSIONS, `/projects/${PID}/versions/missing`);
    expect(await screen.findByText("Version not found")).toBeInTheDocument();
  });
});
