import type { FieldErrors, Resolver } from "react-hook-form";

import intakeSchema from "@/generated/intake.schema.json";

/**
 * Intake validation, generated from the JSON Schema the API exports
 * (`src/generated/intake.schema.json`). The bounds, enum values and required list all come
 * from that file, so the form and the API check the same rules (requirement 2.4).
 */

export const FIELD_NAMES = [
  "workload_type",
  "expected_users",
  "requests_per_day",
  "peak_multiplier",
  "availability_target",
  "data_sensitivity",
  "budget_ceiling_usd",
  "notes",
] as const;

export type FieldName = (typeof FIELD_NAMES)[number];

/** What the form holds: every value is the text the user typed or the option chosen. */
export type IntakeValues = Record<FieldName, string>;

export const LABELS: Record<FieldName | "region", string> = {
  workload_type: "Workload type",
  region: "Primary AWS region",
  expected_users: "Expected users",
  requests_per_day: "Requests per day",
  peak_multiplier: "Peak traffic multiplier",
  availability_target: "Availability target",
  data_sensitivity: "Data sensitivity",
  budget_ceiling_usd: "Monthly budget ceiling",
  notes: "Notes",
};

interface Schema {
  $defs: Record<string, { enum: string[] }>;
  properties: Record<string, Record<string, unknown>>;
  required: string[];
}

const schema = intakeSchema as unknown as Schema;

/** Required form fields. Region is required too but is fixed by the project. */
export const REQUIRED_FIELDS: FieldName[] = schema.required.filter(
  (f): f is FieldName => f !== "region",
);
/** Required fields including the read-only region, as the progress counter shows them. */
export const REQUIRED_COUNT = schema.required.length;

function property(name: string): Record<string, unknown> {
  return schema.properties[name];
}

export function enumValues(name: FieldName): string[] {
  const prop = property(name);
  const ref = prop.$ref as string | undefined;
  if (ref) return schema.$defs[ref.split("/").pop() as string].enum;
  return (prop.enum as string[] | undefined) ?? [];
}

function numberRule(name: FieldName) {
  const p = property(name) as { type: "integer" | "number"; minimum: number; maximum: number };
  return p;
}

export const NOTES_MAX_LENGTH: number = (
  (property("notes").anyOf as { maxLength?: number }[]).find((a) => a.maxLength !== undefined) as {
    maxLength: number;
  }
).maxLength;

const fmt = (n: number) => n.toLocaleString("en-US");

/** Parses typed text to a number, allowing thousands separators. NaN when it is not a number. */
export function parseNumber(raw: string, integer: boolean): number {
  const text = raw.trim().replace(/,/g, "");
  const pattern = integer ? /^-?\d+$/ : /^-?\d+(\.\d+)?$/;
  return pattern.test(text) ? Number(text) : Number.NaN;
}

/** The message for one field's value, or null when it is valid. Messages name the field. */
export function validateField(name: FieldName, raw: string): string | null {
  const label = LABELS[name];
  if (name === "notes") {
    return raw.length > NOTES_MAX_LENGTH
      ? `${label}: use ${fmt(NOTES_MAX_LENGTH)} characters or fewer.`
      : null;
  }
  const options = enumValues(name);
  if (options.length > 0) {
    return options.includes(raw) ? null : `${label}: choose one of the options.`;
  }
  const rule = numberRule(name);
  const integer = rule.type === "integer";
  if (raw.trim() === "") return `${label}: enter ${integer ? "a whole number" : "a number"}.`;
  const value = parseNumber(raw, integer);
  if (Number.isNaN(value)) {
    return `${label}: enter ${integer ? "a whole number" : "a number"} from ${fmt(rule.minimum)} to ${fmt(rule.maximum)}.`;
  }
  if (value < rule.minimum || value > rule.maximum) {
    return `${label}: enter ${integer ? "a whole number" : "a number"} from ${fmt(rule.minimum)} to ${fmt(rule.maximum)}.`;
  }
  return null;
}

/** Form resolver for react-hook-form built on `validateField`. */
export const intakeResolver: Resolver<IntakeValues> = (values) => {
  const errors: FieldErrors<IntakeValues> = {};
  for (const name of FIELD_NAMES) {
    const message = validateField(name, values[name] ?? "");
    if (message) errors[name] = { type: "validate", message };
  }
  return Object.keys(errors).length > 0 ? { values: {}, errors } : { values, errors: {} };
};

/** Number of required fields (region included) with a valid value. */
export function completeCount(values: IntakeValues): number {
  const ok = REQUIRED_FIELDS.filter((f) => validateField(f, values[f] ?? "") === null).length;
  return ok + 1; // region is fixed by the project
}

export function isComplete(values: IntakeValues): boolean {
  return completeCount(values) === REQUIRED_COUNT;
}

/**
 * The fields to send in a draft save: every valid, non-empty field. Invalid or empty fields
 * stay out, so a half-typed value never reaches the API. Empty notes are sent as null only
 * when the draft holds notes that need clearing (`clearNotes`), so an untouched form sends nothing.
 */
export function toPayload(values: IntakeValues, clearNotes = false): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const name of FIELD_NAMES) {
    const raw = values[name] ?? "";
    if (name === "notes") {
      if (validateField(name, raw) !== null) continue;
      if (raw !== "") out.notes = raw;
      else if (clearNotes) out.notes = null;
      continue;
    }
    if (raw.trim() === "" || validateField(name, raw) !== null) continue;
    if (enumValues(name).length > 0) out[name] = raw;
    else out[name] = parseNumber(raw, numberRule(name).type === "integer");
  }
  return out;
}

/** Form values from a saved draft (numbers and nulls become text). */
export function toValues(intake: Record<string, unknown>): IntakeValues {
  const out = {} as IntakeValues;
  for (const name of FIELD_NAMES) {
    const v = intake[name];
    out[name] = v === undefined || v === null ? "" : String(v);
  }
  return out;
}
