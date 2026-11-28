import type { ProjectStatus } from "@/api/projects";

/** Labels for the statuses the API derives (version_status in the API). */
export const STATUS_LABELS: Record<ProjectStatus, string> = {
  draft: "Draft",
  needs_regeneration: "Needs regeneration",
  validated: "Validated",
  sandbox_applied: "Sandbox applied",
};

export const STATUS_ORDER: ProjectStatus[] = [
  "draft",
  "needs_regeneration",
  "validated",
  "sandbox_applied",
];
