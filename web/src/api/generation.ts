import type { Api } from "./client";

export type JobStatus = "queued" | "running" | "succeeded" | "failed";

/** A generation job (GET .../generation, POST .../generate, GET /api/jobs/{id}). */
export interface Job {
  id: string;
  version_id: string;
  status: JobStatus;
  /** A message safe to show; set only when the job failed. */
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export const isActive = (job: Job | undefined): boolean =>
  job?.status === "queued" || job?.status === "running";

/** The version's most recent job. Reading it never starts one. */
export function fetchGeneration(api: Api, projectId: string, versionId: string): Promise<Job> {
  return api.get<Job>(`/api/projects/${projectId}/versions/${versionId}/generation`);
}

/** The version's live job, or a new one if the last one failed. */
export function requestGeneration(api: Api, projectId: string, versionId: string): Promise<Job> {
  return api.post<Job>(`/api/projects/${projectId}/versions/${versionId}/generate`);
}
