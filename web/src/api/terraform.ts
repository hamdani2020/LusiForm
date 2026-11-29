import type { Api } from "./client";

const base = (projectId: string, versionId: string) =>
  `/api/projects/${projectId}/versions/${versionId}`;

export type Severity = "HIGH" | "MEDIUM" | "LOW";
export type ToolName = "terraform_fmt" | "terraform_validate" | "tflint" | "checkov";

/** GET .../files: the manifest's file list and the facts the Files view shows. */
export interface FilesInfo {
  template: string;
  template_version: string;
  manifest_sha256: string;
  terraform_constraint: string | null;
  aws_provider_constraint: string | null;
  files: { path: string; sha256: string }[];
}

export interface FileContent {
  path: string;
  sha256: string;
  line_count: number;
  content: string;
}

export interface SeverityTotals {
  HIGH: number;
  MEDIUM: number;
  LOW: number;
}

export interface ToolResult {
  tool: ToolName;
  tool_version: string;
  status: "passed" | "failed" | "errored";
  exit_code: number;
  severity_counts: SeverityTotals;
  summary: string;
}

export type ValidationState = "none" | "queued" | "running" | "failed" | "finished";

export interface Validation {
  state: ValidationState;
  job_id: string | null;
  /** A message safe to show; set when validation could not run. */
  error: string | null;
  gate: { passed: boolean; reasons: string[] };
  parity_passed: boolean;
  export_allowed: boolean;
  tools: ToolResult[];
  totals: SeverityTotals;
  report_available: boolean;
  finished_at: string | null;
}

export interface Finding {
  id: string;
  tool: ToolName;
  rule_id: string;
  severity: Severity;
  message: string;
  file: string | null;
  line: number | null;
}

export interface Findings {
  total: number;
  items: Finding[];
}

export interface ContentItem {
  id: "terraform_package" | "validation_report" | "estimate_csv" | "diagram";
  name: string;
  format: string;
  size_bytes: number | null;
  available: boolean;
  unavailable_reason: string | null;
}

export interface Handoff {
  version_number: number;
  gate: { state: "passed" | "failed" | "running" | "none"; reasons: string[] };
  parity: "passed" | "pending";
  package_state: "ready" | "preparing" | "blocked";
  estimate: {
    id: string;
    number: number;
    monthly_total_usd: string;
    annual_total_usd: string;
    price_snapshot_at: string;
  } | null;
  sandbox: string | null;
  contents: ContentItem[];
  can_download: boolean;
}

export interface Download {
  kind: "base" | "full";
  url: string;
  expires_in_seconds: number;
  filename: string;
  sha256: string;
  estimate_number: number | null;
}

export const fetchFiles = (api: Api, projectId: string, versionId: string) =>
  api.get<FilesInfo>(`${base(projectId, versionId)}/files`);

export const fetchFileContent = (api: Api, projectId: string, versionId: string, path: string) =>
  api.get<FileContent>(`${base(projectId, versionId)}/files/content?path=${encodeURIComponent(path)}`);

export const fetchValidation = (api: Api, projectId: string, versionId: string) =>
  api.get<Validation>(`${base(projectId, versionId)}/validation`);

export const fetchFindings = (api: Api, projectId: string, versionId: string) =>
  api.get<Findings>(`${base(projectId, versionId)}/validation/findings?limit=200`);

export const fetchReport = (api: Api, projectId: string, versionId: string) =>
  api.getText(`${base(projectId, versionId)}/validation/report`);

export const fetchHandoff = (api: Api, projectId: string, versionId: string) =>
  api.get<Handoff>(`${base(projectId, versionId)}/handoff`);

/** Asks for a five-minute download link. The API refuses (409) while the export gate is closed. */
export const requestDownload = (
  api: Api,
  projectId: string,
  versionId: string,
  kind: "base" | "full",
  estimateId?: string,
) =>
  api.post<Download>(`${base(projectId, versionId)}/downloads`, {
    kind,
    ...(estimateId ? { estimate_id: estimateId } : {}),
  });

export const TOOL_LABELS: Record<ToolName, { name: string; about: string }> = {
  terraform_fmt: { name: "terraform fmt", about: "Formatting" },
  terraform_validate: { name: "terraform validate", about: "Configuration" },
  tflint: { name: "tflint", about: "AWS ruleset" },
  checkov: { name: "Checkov", about: "Security scanner" },
};

export const SEVERITY_LABELS: Record<Severity, string> = {
  HIGH: "High",
  MEDIUM: "Medium",
  LOW: "Low",
};
