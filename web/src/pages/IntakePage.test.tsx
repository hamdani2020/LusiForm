import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import type { IntakeDraft } from "@/api/intake";
import type { Project } from "@/api/projects";
import type { Role } from "@/api/me";
import { fakeFetch, json, meFor, signInThroughCallback, type Call } from "@/test/helpers";

const PID = "00000000-0000-0000-0000-000000000001";

const PROJECT: Project = {
  id: PID,
  name: "Checkout",
  customer_name: "Acme",
  region: "eu-west-1",
  current_version: null,
  current_version_label: null,
  status: "draft",
  created_by: "11111111-1111-1111-1111-111111111111",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const COMPLETE = {
  workload_type: "saas_web_app_api",
  expected_users: 500,
  requests_per_day: 200000,
  peak_multiplier: 3,
  availability_target: "99.5",
  data_sensitivity: "internal",
  budget_ceiling_usd: 800,
};

function draft(intake: Record<string, unknown> = {}, extra: Partial<IntakeDraft> = {}): IntakeDraft {
  return {
    intake: { region: "eu-west-1", ...intake },
    dismissed_suggestions: [],
    updated_at: null,
    updated_by: null,
    updated_by_name: null,
    ...extra,
  };
}

interface Options {
  draft?: IntakeDraft;
  roles?: Role[];
  putStatus?: number;
  versionStatus?: number;
}

async function openIntake(options: Options = {}) {
  const saved: Call[] = [];
  let current = options.draft ?? draft();
  const ff = fakeFetch({
    me: () => json(meFor({ roles: options.roles ?? ["consultant"] })),
    projects: (call) => {
      const path = new URL(call.url, "http://x").pathname;
      const method = call.init?.method ?? "GET";
      if (path === "/api/projects") return json([PROJECT]);
      if (path === `/api/projects/${PID}`) return json(PROJECT);
      if (path === `/api/projects/${PID}/intake` && method === "GET") return json(current);
      if (path === `/api/projects/${PID}/intake` && method === "PUT") {
        if (options.putStatus) return json({ detail: "no" }, options.putStatus);
        saved.push(call);
        const body = JSON.parse(String(call.init?.body)) as {
          intake: Record<string, unknown>;
          dismissed_suggestions?: string[];
        };
        current = {
          ...current,
          intake: { ...current.intake, ...body.intake },
          dismissed_suggestions: body.dismissed_suggestions ?? current.dismissed_suggestions,
          updated_at: new Date().toISOString(),
          updated_by_name: "Casey Consultant",
        };
        return json(current);
      }
      if (path === `/api/projects/${PID}/versions` && method === "POST") {
        if (options.versionStatus) {
          return json(
            { detail: [{ field: "expected_users", msg: "expected_users: too large" }] },
            options.versionStatus,
          );
        }
        return json({ id: "v-1", number: 1, label: "v1" }, 201);
      }
      if (path === `/api/projects/${PID}/versions`) return json([]);
      return json({ detail: "unexpected" }, 500);
    },
  });
  await signInThroughCallback(ff.fn);
  await userEvent.click(await screen.findByRole("link", { name: "Checkout" }));
  await screen.findByRole("heading", { name: "Stage 1 of 8: Intake" });
  return { ...ff, saved };
}

async function fillAll() {
  await userEvent.selectOptions(screen.getByLabelText(/Workload type/), "saas_web_app_api");
  await userEvent.type(screen.getByLabelText(/Expected users/), "500");
  await userEvent.type(screen.getByLabelText(/Requests per day/), "200000");
  await userEvent.type(screen.getByLabelText(/Peak traffic multiplier/), "3");
  await userEvent.selectOptions(screen.getByLabelText(/Availability target/), "99.5");
  await userEvent.click(screen.getByRole("radio", { name: "Internal" }));
  await userEvent.type(screen.getByLabelText(/Monthly budget ceiling/), "800");
}

const createButton = () => screen.getByRole("button", { name: /Create version and continue/ });

beforeEach(() => {
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState(null, "", "/");
});

describe("intake form", () => {
  it("shows the six sections, the stage heading and a locked region", async () => {
    await openIntake();
    for (const title of [
      "Workload Specification",
      "Traffic & Volume",
      "High Availability & Resiliency",
      "Data Sensitivity",
      "Budget Target",
      "Notes (free text)",
    ]) {
      expect(screen.getByRole("heading", { name: title })).toBeInTheDocument();
    }
    const region = screen.getByLabelText("Primary AWS region");
    expect(region).toHaveValue("eu-west-1 (Ireland)");
    expect(region).toHaveAttribute("readonly");
    // No failover region, compliance baseline or cost guardrail.
    expect(screen.queryByText(/failover|compliance baseline|guardrail/i)).not.toBeInTheDocument();
  });

  it("restores a saved draft and counts complete required fields", async () => {
    await openIntake({
      draft: draft({ workload_type: "internal_tool", expected_users: 25000, notes: "hello" }),
    });
    expect(screen.getByLabelText(/Workload type/)).toHaveValue("internal_tool");
    expect(screen.getByLabelText(/Expected users/)).toHaveValue("25000");
    expect(screen.getByLabelText("Notes")).toHaveValue("hello");
    expect(screen.getByTestId("progress-text")).toHaveTextContent("3 of 8 complete");
    expect(screen.getByText(/5 required fields need attention/)).toBeInTheDocument();
  });

  it("keeps Create version disabled until all required fields are valid", async () => {
    await openIntake();
    expect(createButton()).toBeDisabled();
    expect(screen.getByText(/Complete the 7 remaining required fields/)).toBeInTheDocument();
    await fillAll();
    expect(screen.getByTestId("progress-text")).toHaveTextContent("8 of 8 complete");
    expect(createButton()).toBeEnabled();
    // An invalid value disables it again.
    await userEvent.clear(screen.getByLabelText(/Expected users/));
    await userEvent.type(screen.getByLabelText(/Expected users/), "0");
    expect(createButton()).toBeDisabled();
  });

  it("names the field in an error tied to the input, and does not save the bad value", async () => {
    const { saved } = await openIntake();
    const input = screen.getByLabelText(/Requests per day/);
    await userEvent.type(input, "-120");
    await userEvent.tab();

    const message = await screen.findByText(
      "Requests per day: enter a whole number from 0 to 1,000,000,000.",
    );
    expect(message).toHaveAttribute("role", "alert");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input.getAttribute("aria-describedby")).toContain(message.id);
    expect(saved).toHaveLength(0);
  });

  it("accepts thousands separators and decimals", async () => {
    await openIntake();
    await userEvent.type(screen.getByLabelText(/Expected users/), "25,000");
    await userEvent.type(screen.getByLabelText(/Peak traffic multiplier/), "3.5");
    expect(screen.getByTestId("progress-text")).toHaveTextContent("3 of 8 complete");
  });

  it("limits notes and shows the count", async () => {
    await openIntake();
    await userEvent.type(screen.getByLabelText("Notes"), "abc");
    expect(screen.getByText("3 / 4,000")).toBeInTheDocument();
  });

  it("offers no agent dependency: the assistant panel hides and shows", async () => {
    await openIntake();
    const panel = screen.getByRole("complementary", { name: "Assistant" });
    expect(within(panel).getByText("The assistant isn't available yet.")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Hide assistant" }));
    expect(screen.queryByRole("complementary", { name: "Assistant" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show assistant" }));
    expect(screen.getByRole("complementary", { name: "Assistant" })).toBeInTheDocument();
  });
});

describe("autosave", () => {
  it("saves the valid fields when a field loses focus, with an idempotency key", async () => {
    const { saved } = await openIntake();
    await userEvent.type(screen.getByLabelText(/Expected users/), "500");
    await userEvent.type(screen.getByLabelText(/Requests per day/), "abc"); // invalid: not sent
    await userEvent.tab();

    await waitFor(() => expect(saved.length).toBeGreaterThan(0));
    const last = saved[saved.length - 1];
    expect(JSON.parse(String(last.init?.body))).toEqual({ intake: { expected_users: 500 } });
    expect((last.init?.headers as Record<string, string>)["Idempotency-Key"]).toBeTruthy();
    expect(await screen.findByTestId("save-status")).toHaveTextContent(/Draft saved/);
  });

  it("saves after a pause in typing without leaving the field", async () => {
    const { saved } = await openIntake();
    await userEvent.type(screen.getByLabelText(/Expected users/), "500");
    expect(saved).toHaveLength(0);
    await waitFor(() => expect(saved).toHaveLength(1), { timeout: 4000 });
    expect(JSON.parse(String(saved[0].init?.body))).toEqual({ intake: { expected_users: 500 } });
  });

  it("clears saved notes when the field is emptied", async () => {
    const { saved } = await openIntake({ draft: draft({ notes: "old note" }) });
    await userEvent.clear(screen.getByLabelText("Notes"));
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(JSON.parse(String(saved[0].init?.body))).toEqual({ intake: { notes: null } });
  });

  it("'Save draft' saves immediately", async () => {
    const { saved } = await openIntake();
    await userEvent.type(screen.getByLabelText(/Expected users/), "75");
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(await screen.findByTestId("save-status")).toHaveTextContent("Draft saved just now");
  });

  it("says when the draft could not be saved", async () => {
    await openIntake({ putStatus: 500 });
    await userEvent.type(screen.getByLabelText(/Expected users/), "75");
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText("The draft could not be saved.")).toBeInTheDocument();
    // The form keeps what was typed.
    expect(screen.getByLabelText(/Expected users/)).toHaveValue("75");
  });

  it("shows who last saved the draft", async () => {
    await openIntake({
      draft: draft({}, { updated_at: new Date().toISOString(), updated_by_name: "Sam Lee" }),
    });
    expect(screen.getByTestId("save-status")).toHaveTextContent("Draft saved just now by Sam Lee");
  });
});

describe("AZ suggestion", () => {
  it("appears for a 99.9% target and not for 99.5%", async () => {
    await openIntake();
    await userEvent.selectOptions(screen.getByLabelText(/Availability target/), "99.5");
    expect(screen.queryByRole("group", { name: "Topology recommendation" })).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText(/Availability target/), "99.9");
    const box = screen.getByRole("group", { name: "Topology recommendation" });
    expect(within(box).getByText("Suggested: 2 Availability Zones.")).toBeInTheDocument();
  });

  it("records a dismissal in the draft and lets the consultant undo it", async () => {
    const { saved } = await openIntake({ draft: draft({ availability_target: "99.9" }) });
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(JSON.parse(String(saved[0].init?.body)).dismissed_suggestions).toEqual([
      "network.az_count",
    ]);
    expect(screen.queryByRole("group", { name: "Topology recommendation" })).not.toBeInTheDocument();
    expect(screen.getByText(/Suggestion dismissed/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(saved).toHaveLength(2));
    expect(JSON.parse(String(saved[1].init?.body)).dismissed_suggestions).toEqual([]);
    expect(screen.getByRole("group", { name: "Topology recommendation" })).toBeInTheDocument();
  });

  it("stays dismissed when the draft is reopened", async () => {
    await openIntake({
      draft: draft({ availability_target: "99.9" }, { dismissed_suggestions: ["network.az_count"] }),
    });
    expect(screen.queryByRole("group", { name: "Topology recommendation" })).not.toBeInTheDocument();
    expect(screen.getByText(/Suggestion dismissed/)).toBeInTheDocument();
  });

  it("accepting confirms two zones without recording a dismissal", async () => {
    const { saved } = await openIntake({ draft: draft({ availability_target: "99.9" }) });
    await userEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(screen.getByText(/Two Availability Zones will be used/)).toBeInTheDocument();
    expect(saved).toHaveLength(0);
  });
});

describe("create version", () => {
  it("creates the version from the saved draft and moves on to the Architecture stage", async () => {
    const { calls, saved } = await openIntake({ draft: draft(COMPLETE) });
    expect(createButton()).toBeEnabled();
    await userEvent.click(createButton());

    await waitFor(() =>
      expect(window.location.pathname).toBe(`/projects/${PID}/versions/v-1/architecture`),
    );
    const post = calls.find(
      (c) => c.init?.method === "POST" && c.url.endsWith(`/api/projects/${PID}/versions`),
    );
    expect(post).toBeTruthy();
    expect((post?.init?.headers as Record<string, string>)["Idempotency-Key"]).toBeTruthy();
    expect(saved.length).toBeLessThanOrEqual(1);
  });

  it("shows the API's message and stays on the form when the version is refused", async () => {
    await openIntake({ draft: draft(COMPLETE), versionStatus: 422 });
    await userEvent.click(createButton());
    expect(await screen.findByText("expected_users: too large")).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/projects/${PID}/intake`);
  });
});

describe("roles", () => {
  it("lets a partner admin read the intake but not change it", async () => {
    await openIntake({ draft: draft(COMPLETE), roles: ["partner_admin"] });
    expect(screen.getByLabelText(/Expected users/)).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Create version/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    expect(screen.getByText(/Only consultants can edit the intake/)).toBeInTheDocument();
  });
});

describe("accessibility", () => {
  it("gives every control on the form an accessible name", async () => {
    await openIntake();
    const form = screen.getByRole("form", { name: "Intake" });
    const controls = form.querySelectorAll("input, select, textarea");
    expect(controls.length).toBeGreaterThanOrEqual(9); // 3 radios + 6 other fields + region
    for (const control of controls) {
      const name = control.id
        ? (document.querySelector(`label[for="${control.id}"]`)?.textContent ?? "")
        : (control.closest("label")?.textContent ?? "");
      expect(name.trim(), control.outerHTML.slice(0, 80)).not.toBe("");
    }
    // The radio group is named as a group, and required fields say so to screen readers.
    expect(screen.getByRole("radiogroup", { name: /Data sensitivity/ })).toBeInTheDocument();
    expect(screen.getByLabelText(/Expected users/)).toHaveAccessibleName("Expected users, required");
  });

  it("uses no positive tabindex, so tab order follows the page", async () => {
    await openIntake();
    expect(document.querySelectorAll("[tabindex]:not([tabindex='0']):not([tabindex='-1'])")).toHaveLength(0);
  });

  it("announces an error as an alert and ties it to its field", async () => {
    await openIntake();
    const input = screen.getByLabelText(/Expected users/);
    await userEvent.type(input, "0");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/^Expected users: enter a whole number from 1 to 1,000,000\.$/);
    expect(input).toHaveAccessibleDescription(expect.stringContaining("Expected users: enter"));
    // Fixing the value removes the alert and the invalid state.
    await userEvent.clear(input);
    await userEvent.type(input, "10");
    await waitFor(() => expect(input).not.toHaveAttribute("aria-invalid", "true"));
    expect(screen.queryByText(/Expected users: enter/)).not.toBeInTheDocument();
  });

  it("announces save status politely", async () => {
    await openIntake();
    const status = screen.getByTestId("save-status");
    expect(status).toHaveAttribute("role", "status");
    expect(status).toHaveAttribute("aria-live", "polite");
  });

  it("lets the whole intake be completed and submitted with the keyboard", async () => {
    const { calls } = await openIntake();
    const user = userEvent.setup();
    screen.getByLabelText(/Workload type/).focus();

    // Selects have no keyboard emulation in jsdom, so those two use selectOptions; every
    // other step is a key press, and focus must land on the next control each time.
    await user.selectOptions(screen.getByLabelText(/Workload type/), "internal_tool");
    await user.tab(); // region is read-only and still reachable
    expect(screen.getByLabelText("Primary AWS region")).toHaveFocus();
    await user.tab();
    expect(screen.getByLabelText(/Expected users/)).toHaveFocus();
    await user.keyboard("1200");
    await user.tab();
    expect(screen.getByLabelText(/Requests per day/)).toHaveFocus();
    await user.keyboard("50000");
    await user.tab();
    expect(screen.getByLabelText(/Peak traffic multiplier/)).toHaveFocus();
    await user.keyboard("2.5");
    await user.tab();
    expect(screen.getByLabelText(/Availability target/)).toHaveFocus();
    await user.selectOptions(screen.getByLabelText(/Availability target/), "99.5");
    await user.tab();
    expect(screen.getAllByRole("radio")[0]).toHaveFocus();
    await user.keyboard("[ArrowDown]"); // Internal
    await user.keyboard("[Space]");
    expect(screen.getByRole("radio", { name: "Internal" })).toBeChecked();
    await user.tab();
    expect(screen.getByLabelText(/Monthly budget ceiling/)).toHaveFocus();
    await user.keyboard("450");
    await user.tab();
    expect(screen.getByLabelText("Notes")).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("button", { name: "Hide assistant" })).toHaveFocus(); // optional panel
    await user.tab();
    expect(screen.getByRole("button", { name: "Save draft" })).toHaveFocus();
    await user.tab();
    const create = createButton();
    expect(create).toHaveFocus();
    expect(create).toBeEnabled();
    await user.keyboard("[Enter]");

    await waitFor(() =>
      expect(
        calls.some((c) => c.init?.method === "POST" && c.url.endsWith(`/api/projects/${PID}/versions`)),
      ).toBe(true),
    );
  });
});
