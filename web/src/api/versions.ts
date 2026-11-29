import type { Api } from "./client";

/** A version in the history list (GET /api/projects/{id}/versions). */
export interface VersionSummary {
  id: string;
  project_id: string;
  number: number;
  /** "v1", "v2", ... Project versions are never shown as semver. */
  label: string;
  /** Semver of the template, e.g. "1.0.0". Never shown as "vN". */
  template_version: string;
  status: "draft" | "validated" | "sandbox_applied" | "needs_regeneration";
  source_version_id: string | null;
  created_by: string;
  created_by_name: string | null;
  created_at: string;
}

/** One version with its intake and parameters exactly as stored. */
export interface Version extends VersionSummary {
  intake: Record<string, unknown>;
  parameters: Record<string, Record<string, unknown>>;
}

export interface FieldChange {
  /** Dotted path, e.g. "network.az_count". */
  field: string;
  /** Null when the field is absent from the base version. */
  old: unknown;
  /** Null when the field is absent from the target version. */
  new: unknown;
}

export interface VersionCompare {
  a: VersionSummary;
  b: VersionSummary;
  intake: FieldChange[];
  parameters: FieldChange[];
}

export function listVersions(api: Api, projectId: string): Promise<VersionSummary[]> {
  return api.get<VersionSummary[]>(`/api/projects/${projectId}/versions`);
}

export function fetchVersion(api: Api, projectId: string, versionId: string): Promise<Version> {
  return api.get<Version>(`/api/projects/${projectId}/versions/${versionId}`);
}

export function compareVersions(
  api: Api,
  projectId: string,
  a: string,
  b: string,
): Promise<VersionCompare> {
  const params = new URLSearchParams({ a, b });
  return api.get<VersionCompare>(`/api/projects/${projectId}/versions/compare?${params}`);
}

/** One parameter that changed in an edit: dotted name, old and new value. */
export interface ParameterChange {
  parameter: string;
  from: unknown;
  to: unknown;
}

export interface ParametersEdited {
  version: Version;
  changed: ParameterChange[];
}

/** Creates a new version with the full parameter set. The source version is unchanged. */
export function updateParameters(
  api: Api,
  projectId: string,
  versionId: string,
  parameters: Record<string, Record<string, unknown>>,
): Promise<ParametersEdited> {
  return api.put<ParametersEdited>(
    `/api/projects/${projectId}/versions/${versionId}/parameters`,
    { parameters },
  );
}
