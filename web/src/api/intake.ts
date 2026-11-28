import type { Api } from "./client";

/** Response of GET and PUT /api/projects/{id}/intake. */
export interface IntakeDraft {
  intake: Record<string, unknown>;
  dismissed_suggestions: string[];
  updated_at: string | null;
  updated_by: string | null;
  updated_by_name: string | null;
}

export interface IntakeSave {
  /** Only the fields being saved. */
  intake: Record<string, unknown>;
  /** When given, replaces the stored list. */
  dismissed_suggestions?: string[];
}

export function fetchIntake(api: Api, projectId: string): Promise<IntakeDraft> {
  return api.get<IntakeDraft>(`/api/projects/${projectId}/intake`);
}

export function saveIntake(api: Api, projectId: string, body: IntakeSave): Promise<IntakeDraft> {
  return api.put<IntakeDraft>(`/api/projects/${projectId}/intake`, body);
}

/** A project version as returned by the versions endpoints. */
export interface VersionSummary {
  id: string;
  project_id: string;
  number: number;
  label: string;
  template_version: string;
  status: string;
  source_version_id: string | null;
  created_by: string;
  created_at: string;
}

export interface Version extends VersionSummary {
  intake: Record<string, unknown>;
  parameters: Record<string, unknown>;
}

export function createVersion(api: Api, projectId: string): Promise<Version> {
  return api.post<Version>(`/api/projects/${projectId}/versions`);
}
