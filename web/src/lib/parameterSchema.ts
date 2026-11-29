/**
 * Template parameters: what the Architecture form edits, validated from the template's own
 * schema (`GET /api/templates/startup/current/schema`). Options and bounds come from that
 * schema, never from this file, so a new template version changes the form without a code change.
 *
 * Parameters are addressed as `<module>.<name>`, for example `compute.min_tasks`. The rules
 * mirror the API's validator (enum, integer range, and `x-rules` comparisons between two
 * parameters), so the form refuses what the API would refuse.
 */

export type ParamValue = string | number;

export interface ParamSpec {
  title: string;
  description?: string;
  type: "integer" | "string";
  enum?: ParamValue[];
  minimum?: number;
  maximum?: number;
  default: ParamValue;
}

export interface Rule {
  id: string;
  left: string;
  operator: ">=";
  right: string;
}

export interface TemplateParameterSchema {
  properties: Record<string, { properties: Record<string, ParamSpec> }>;
  "x-rules"?: Rule[];
}

/** Parameters as the API stores them: nested by module. */
export type Params = Record<string, Record<string, ParamValue>>;
/** Form state: every value as the text or option the user chose, keyed by dotted path. */
export type FormValues = Record<string, string>;

export interface Change {
  path: string;
  from: string;
  to: string;
}

/** Display order and titles of the modules in the form (the schema has no ordering). */
export const MODULE_ORDER = ["compute", "database", "network", "monitoring"] as const;
export const MODULE_TITLES: Record<string, string> = {
  compute: "Compute (ECS Fargate)",
  database: "Database (RDS PostgreSQL)",
  network: "Network",
  monitoring: "Monitoring",
};

export function paramPaths(schema: TemplateParameterSchema): string[] {
  return Object.entries(schema.properties).flatMap(([module, m]) =>
    Object.keys(m.properties).map((name) => `${module}.${name}`),
  );
}

export function specOf(schema: TemplateParameterSchema, path: string): ParamSpec {
  const [module, name] = path.split(".");
  return schema.properties[module].properties[name];
}

export function toForm(schema: TemplateParameterSchema, params: Params): FormValues {
  const out: FormValues = {};
  for (const path of paramPaths(schema)) {
    const [module, name] = path.split(".");
    out[path] = String(params[module]?.[name] ?? specOf(schema, path).default);
  }
  return out;
}

/** Form text back to typed values: integers become numbers, numeric enums stay numbers. */
export function toParams(schema: TemplateParameterSchema, values: FormValues): Params {
  const out: Params = {};
  for (const path of paramPaths(schema)) {
    const [module, name] = path.split(".");
    const spec = specOf(schema, path);
    const raw = values[path] ?? "";
    (out[module] ??= {})[name] = spec.type === "integer" ? Number(raw) : raw;
  }
  return out;
}

/** The message for one value, or null when it is valid. */
export function validateParam(spec: ParamSpec, raw: string): string | null {
  if (spec.enum) {
    const allowed = spec.enum.map(String);
    return allowed.includes(raw.trim()) ? null : `Choose one of: ${allowed.join(", ")}.`;
  }
  if (spec.type === "integer") {
    const text = raw.trim();
    if (!/^-?\d+$/.test(text)) return "Enter a whole number.";
    const value = Number(text);
    const { minimum: min, maximum: max } = spec;
    if (min !== undefined && max !== undefined && (value < min || value > max)) {
      return `Enter a value between ${min} and ${max}.`;
    }
    if (min !== undefined && value < min) return `Enter a value of ${min} or more.`;
    if (max !== undefined && value > max) return `Enter a value of ${max} or less.`;
  }
  return null;
}

/** Every problem, by dotted path. A cross-field rule is skipped if an operand is already bad. */
export function validateAll(
  schema: TemplateParameterSchema,
  values: FormValues,
): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const path of paramPaths(schema)) {
    const message = validateParam(specOf(schema, path), values[path] ?? "");
    if (message) errors[path] = message;
  }
  for (const rule of schema["x-rules"] ?? []) {
    if (errors[rule.left] || errors[rule.right]) continue;
    if (Number(values[rule.left]) < Number(values[rule.right])) {
      errors[rule.left] =
        `${specOf(schema, rule.left).title} must be at least ${specOf(schema, rule.right).title}.`;
    }
  }
  return errors;
}

export function changesBetween(
  schema: TemplateParameterSchema,
  saved: FormValues,
  current: FormValues,
): Change[] {
  return paramPaths(schema)
    .filter((path) => saved[path].trim() !== (current[path] ?? "").trim())
    .map((path) => ({ path, from: saved[path], to: (current[path] ?? "").trim() }));
}

const TASK_SIZE = /^(\d+(?:\.\d+)?)vcpu-(\d+(?:\.\d+)?)gb$/;
const UNITS: Record<string, string> = {
  "database.storage_gb": " GB",
  "database.backup_retention_days": " days",
  "monitoring.log_retention_days": " days",
};

/** A parameter value as people read it: "0.5 vCPU / 1 GB", "30 days", "2 AZs". */
export function displayValue(path: string, raw: string): string {
  if (path === "compute.task_size") {
    const match = TASK_SIZE.exec(raw);
    if (match) return `${match[1]} vCPU / ${match[2]} GB`;
  }
  if (path === "network.az_count") return raw === "1" ? "1 AZ" : `${raw} AZs`;
  return `${raw}${UNITS[path] ?? ""}`;
}
