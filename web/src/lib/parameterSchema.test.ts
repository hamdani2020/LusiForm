import { describe, expect, it } from "vitest";

import { SCHEMA } from "@/test/templateSchema";
import {
  changesBetween,
  displayValue,
  paramPaths,
  toForm,
  toParams,
  validateAll,
  validateParam,
  type FormValues,
  type Params,
} from "./parameterSchema";

const SAVED: Params = {
  network: { az_count: 2 },
  compute: { task_size: "0.5vcpu-1gb", min_tasks: 2, max_tasks: 6 },
  database: { instance_class: "db.t3.small", storage_gb: 50, backup_retention_days: 7 },
  monitoring: { log_retention_days: 30 },
};

describe("form conversion", () => {
  it("lists every parameter as module.name", () => {
    expect(paramPaths(SCHEMA)).toHaveLength(8);
    expect(paramPaths(SCHEMA)).toContain("compute.min_tasks");
  });

  it("turns saved parameters into text and back into typed values", () => {
    const form = toForm(SCHEMA, SAVED);
    expect(form["network.az_count"]).toBe("2");
    expect(form["compute.task_size"]).toBe("0.5vcpu-1gb");
    expect(toParams(SCHEMA, form)).toEqual(SAVED);
  });

  it("falls back to the schema default for a missing parameter", () => {
    expect(toForm(SCHEMA, {})["compute.min_tasks"]).toBe("2");
  });
});

describe("validation", () => {
  const form = (): FormValues => toForm(SCHEMA, SAVED);

  it("accepts the saved parameters", () => {
    expect(validateAll(SCHEMA, form())).toEqual({});
  });

  it.each([
    ["compute.min_tasks", "12", "Enter a value between 1 and 10."],
    ["compute.min_tasks", "0", "Enter a value between 1 and 10."],
    ["database.storage_gb", "19", "Enter a value between 20 and 1000."],
    ["database.backup_retention_days", "36", "Enter a value between 1 and 35."],
    ["compute.min_tasks", "2.5", "Enter a whole number."],
    ["compute.min_tasks", "", "Enter a whole number."],
    ["compute.min_tasks", "abc", "Enter a whole number."],
    ["compute.task_size", "9vcpu-9gb", "Choose one of: 0.25vcpu-0.5gb, 0.5vcpu-1gb, 1vcpu-2gb, 2vcpu-4gb."],
    ["network.az_count", "3", "Choose one of: 1, 2."],
    ["monitoring.log_retention_days", "10", "Choose one of: 7, 14, 30, 90, 365."],
  ])("%s = %s is refused: %s", (path, value, message) => {
    expect(validateAll(SCHEMA, { ...form(), [path]: value })[path]).toBe(message);
  });

  it("enforces maximum tasks being at least minimum tasks", () => {
    const errors = validateAll(SCHEMA, { ...form(), "compute.min_tasks": "8", "compute.max_tasks": "5" });
    expect(errors["compute.max_tasks"]).toBe("Maximum tasks must be at least Minimum tasks.");
  });

  it("does not stack the comparison on top of a bound error", () => {
    const errors = validateAll(SCHEMA, { ...form(), "compute.min_tasks": "99", "compute.max_tasks": "5" });
    expect(errors["compute.min_tasks"]).toBe("Enter a value between 1 and 10.");
    expect(errors["compute.max_tasks"]).toBeUndefined();
  });

  it("validates a single value from the spec alone", () => {
    expect(validateParam(SCHEMA.properties.compute.properties.min_tasks, "5")).toBeNull();
  });
});

describe("changes", () => {
  it("lists only what differs, with old and new values", () => {
    const saved = toForm(SCHEMA, SAVED);
    const now = { ...saved, "compute.max_tasks": "8", "database.instance_class": "db.t3.medium" };
    expect(changesBetween(SCHEMA, saved, now)).toEqual([
      { path: "compute.max_tasks", from: "6", to: "8" },
      { path: "database.instance_class", from: "db.t3.small", to: "db.t3.medium" },
    ]);
    expect(changesBetween(SCHEMA, saved, saved)).toEqual([]);
  });

  it("ignores stray spaces", () => {
    const saved = toForm(SCHEMA, SAVED);
    expect(changesBetween(SCHEMA, saved, { ...saved, "compute.min_tasks": " 2 " })).toEqual([]);
  });
});

describe("display", () => {
  it.each([
    ["compute.task_size", "0.5vcpu-1gb", "0.5 vCPU / 1 GB"],
    ["compute.task_size", "2vcpu-4gb", "2 vCPU / 4 GB"],
    ["network.az_count", "1", "1 AZ"],
    ["network.az_count", "2", "2 AZs"],
    ["database.storage_gb", "50", "50 GB"],
    ["monitoring.log_retention_days", "30", "30 days"],
    ["compute.min_tasks", "3", "3"],
  ])("%s %s", (path, raw, expected) => {
    expect(displayValue(path, raw)).toBe(expected);
  });
});
