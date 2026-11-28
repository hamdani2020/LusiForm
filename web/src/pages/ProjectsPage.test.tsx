import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { Project, ProjectStatus } from "@/api/projects";
import { fakeFetch, type Call, json, signInThroughCallback } from "@/test/helpers";

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});

function project(n: number, status: ProjectStatus, overrides: Partial<Project> = {}): Project {
  const version = status === "draft" && n % 2 === 0 ? null : 2;
  return {
    id: `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`,
    name: `Project ${n}`,
    customer_name: `Customer ${n}`,
    region: "us-east-1",
    current_version: version,
    current_version_label: version ? `v${version}` : null,
    status,
    created_by: "11111111-1111-1111-1111-111111111111",
    created_at: "2026-01-01T00:00:00Z",
    updated_at: new Date(Date.now() - n * 3_600_000).toISOString(),
    ...overrides,
  };
}

function isProjectPost(c: Call): boolean {
  return c.init?.method === "POST" && c.url.endsWith("/api/projects");
}

async function openApp(projects: Project[]) {
  const ff = fakeFetch({ projects: () => json(projects) });
  await signInThroughCallback(ff.fn);
  return ff;
}

describe("empty state", () => {
  it("shows one New project action and the eight-stage explainer", async () => {
    await openApp([]);
    expect(await screen.findByRole("heading", { name: "No projects yet" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "New project" })).toHaveLength(2);
    expect(
      within(screen.getByRole("region", { name: "How a project moves" })).getAllByRole("listitem"),
    ).toHaveLength(8);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("opens the New project dialog with a read-only template and the three regions", async () => {
    await openApp([]);
    await userEvent.click((await screen.findAllByRole("button", { name: "New project" }))[0]);

    const dialog = await screen.findByRole("dialog", { name: "New project" });
    expect(within(dialog).getByLabelText("Project name")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Customer name")).toBeInTheDocument();
    const options = within(within(dialog).getByLabelText("Target AWS region"))
      .getAllByRole("option")
      .map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(["us-east-1", "us-west-2", "eu-west-1"]);
    await waitFor(() =>
      expect(within(dialog).getByTestId("template-line")).toHaveTextContent(
        "Startup Reference Architecture 1.0.0",
      ),
    );
    // The template is information, not a field.
    expect(within(dialog).queryByLabelText(/template/i)).not.toBeInTheDocument();
  });

  it("names the missing fields and sends nothing when the form is incomplete", async () => {
    const { calls } = await openApp([]);
    await userEvent.click((await screen.findAllByRole("button", { name: "New project" }))[0]);
    const dialog = await screen.findByRole("dialog", { name: "New project" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Start intake" }));

    expect(within(dialog).getByLabelText("Project name")).toHaveAccessibleDescription(
      "Enter a project name.",
    );
    expect(within(dialog).getByLabelText("Customer name")).toHaveAccessibleDescription(
      "Enter the customer name.",
    );
    expect(calls.some(isProjectPost)).toBe(false);
  });

  it("creates the project with an idempotency key", async () => {
    const created = project(1, "draft", { name: "Checkout", customer_name: "Acme" });
    const ff = fakeFetch({
      projects: (call) => {
        if (call.init?.method === "POST") return json(created, 201);
        if (call.url.endsWith("/intake")) {
          return json({ intake: { region: "eu-west-1" }, dismissed_suggestions: [] });
        }
        if (call.url.endsWith(`/api/projects/${created.id}`)) return json(created);
        return json([]);
      },
    });
    await signInThroughCallback(ff.fn);
    await userEvent.click((await screen.findAllByRole("button", { name: "New project" }))[0]);
    const dialog = await screen.findByRole("dialog", { name: "New project" });
    await userEvent.type(within(dialog).getByLabelText("Project name"), "  Checkout ");
    await userEvent.type(within(dialog).getByLabelText("Customer name"), "Acme");
    await userEvent.selectOptions(within(dialog).getByLabelText("Target AWS region"), "eu-west-1");
    await userEvent.click(within(dialog).getByRole("button", { name: "Start intake" }));

    await waitFor(() => expect(ff.calls.some(isProjectPost)).toBe(true));
    const post = ff.calls.find(isProjectPost);
    expect(post?.url).toBe("/api/projects");
    expect(JSON.parse(String(post?.init?.body))).toEqual({
      name: "Checkout",
      customer_name: "Acme",
      region: "eu-west-1",
    });
    const headers = post?.init?.headers as Record<string, string>;
    expect(headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    // After creating, the consultant lands on the new project's intake.
    expect(
      await screen.findByRole("heading", { name: "Stage 1 of 8: Intake" }),
    ).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/projects/${created.id}/intake`);
  });
});

describe("project list", () => {
  const rows: Project[] = [
    project(1, "validated"),
    project(2, "draft"),
    project(3, "needs_regeneration"),
    project(4, "sandbox_applied"),
    project(5, "validated"),
  ];

  it("shows count cards derived from the list", async () => {
    await openApp(rows);
    await screen.findByRole("table", { name: "Projects" });
    expect(screen.getByTestId("count-Total projects")).toHaveTextContent("5");
    expect(screen.getByTestId("count-In progress")).toHaveTextContent("2");
    expect(screen.getByTestId("count-Validated")).toHaveTextContent("2");
    expect(screen.getByTestId("count-Sandbox applied")).toHaveTextContent("1");
  });

  it("shows status as text, the version label, and links to the project", async () => {
    await openApp(rows);
    const table = await screen.findByRole("table", { name: "Projects" });
    const row = within(table).getByRole("row", { name: /Project 3/ });
    expect(within(row).getByText("Needs regeneration")).toBeInTheDocument();
    expect(within(row).getByText("v2")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "Project 3" })).toHaveAttribute(
      "href",
      "/projects/00000000-0000-0000-0000-000000000003/intake",
    );
    const noVersion = within(table).getByRole("row", { name: /Project 2/ });
    expect(within(noVersion).getByText("No version yet")).toBeInTheDocument();
  });

  it("filters by status", async () => {
    await openApp(rows);
    const table = await screen.findByRole("table", { name: "Projects" });
    await userEvent.selectOptions(screen.getByLabelText("Status"), "validated");
    const names = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((r) => within(r).getAllByRole("cell")[0].textContent);
    expect(names).toEqual(["Project 1", "Project 5"]);
    // Counts describe the whole list, not the filtered view.
    expect(screen.getByTestId("count-Total projects")).toHaveTextContent("5");
  });

  it("asks the API for the caller's own projects when Owner is Me", async () => {
    const { calls } = await openApp(rows);
    await screen.findByRole("table", { name: "Projects" });
    await userEvent.selectOptions(screen.getByLabelText("Owner"), "me");
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes("/api/projects?") && c.url.includes("owner=me"))).toBe(
        true,
      ),
    );
  });

  it("says so when no project matches the filters", async () => {
    await openApp([project(1, "draft")]);
    await screen.findByRole("table", { name: "Projects" });
    await userEvent.selectOptions(screen.getByLabelText("Status"), "sandbox_applied");
    expect(screen.getByText("No projects match these filters.")).toBeInTheDocument();
  });

  it("pages through long lists", async () => {
    const many = Array.from({ length: 12 }, (_, i) => project(i + 1, "validated"));
    await openApp(many);
    const table = await screen.findByRole("table", { name: "Projects" });
    expect(within(table).getAllByRole("row")).toHaveLength(11); // header + 10
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(within(table).getAllByRole("row")).toHaveLength(3); // header + 2
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(screen.getByText(/Showing 2 of 12 projects/)).toBeInTheDocument();
  });

  it("renders project names as text, never as markup", async () => {
    await openApp([project(1, "draft", { name: "<img src=x onerror=alert(1)>" })]);
    const table = await screen.findByRole("table", { name: "Projects" });
    expect(within(table).getByRole("link")).toHaveTextContent("<img src=x onerror=alert(1)>");
    expect(table.querySelector("img")).toBeNull();
  });

  it("offers a retry when the list cannot be loaded", async () => {
    let fail = true;
    const ff = fakeFetch({ projects: () => (fail ? json({ detail: "x" }, 500) : json([])) });
    await signInThroughCallback(ff.fn);
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn't load your projects");
    fail = false;
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "No projects yet" })).toBeInTheDocument();
  });
});
