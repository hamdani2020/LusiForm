import type { Api } from "./client";

/** Derived by the API from stored facts; the UI never works status out itself. */
export type ProjectStatus = "draft" | "needs_regeneration" | "validated" | "sandbox_applied";

/** Response of GET /api/projects and GET /api/projects/{id}. */
export interface Project {
  id: string;
  name: string;
  customer_name: string;
  region: string;
  /** Highest version number, or null before the first version is cut. */
  current_version: number | null;
  current_version_label: string | null;
  status: ProjectStatus;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface NewProject {
  name: string;
  customer_name: string;
  region: string;
}

export type Owner = "all" | "me";

/** The API's largest page. The list screen filters and pages within it. */
export const LIST_LIMIT = 200;

export function listProjects(api: Api, owner: Owner): Promise<Project[]> {
  const params = new URLSearchParams({ owner, limit: String(LIST_LIMIT) });
  return api.get<Project[]>(`/api/projects?${params}`);
}

export function fetchProject(api: Api, id: string): Promise<Project> {
  return api.get<Project>(`/api/projects/${id}`);
}

export function createProject(api: Api, input: NewProject): Promise<Project> {
  return api.post<Project>("/api/projects", input);
}

/** Response of GET /api/templates/startup/current/schema. */
export interface TemplateSchema {
  template_version: string;
  status: string;
  schema: Record<string, unknown>;
}

export function fetchCurrentTemplate(api: Api): Promise<TemplateSchema> {
  return api.get<TemplateSchema>("/api/templates/startup/current/schema");
}
