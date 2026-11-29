import type { Api } from "./client";

const base = (projectId: string, versionId: string) =>
  `/api/projects/${projectId}/versions/${versionId}`;

export type DiagramStateName = "none" | "queued" | "running" | "failed" | "ready";
export type CheckState = "pending" | "passed" | "failed";
export type MismatchType =
  | "missing_in_diagram"
  | "extra_in_diagram"
  | "count_mismatch"
  | "edge_without_reference"
  | "dangling_edge";

export interface Mismatch {
  type: MismatchType;
  subject: string;
  where: string;
}

/** GET .../diagram */
export interface Diagram {
  state: DiagramStateName;
  job_id: string | null;
  /** A message safe to show; set when the diagram could not be rendered. */
  error: string | null;
  validation: CheckState;
  validation_problems: string[];
  parity: CheckState;
  mismatches: Mismatch[];
  downloads_allowed: boolean;
  preview_available: boolean;
  finished_at: string | null;
}

export type Layer = "edge" | "compute" | "data" | "monitoring";
export const LAYERS: readonly Layer[] = ["edge", "compute", "data", "monitoring"];

export interface GraphNode {
  id: string;
  type: string;
  layer: Layer;
  group: string;
  tf_address: string;
  attributes: Record<string, unknown>;
}

export interface GraphEdge {
  from: string;
  to: string;
  kind: string;
  port?: number;
}

/** The parts of the architecture graph (GET .../graph) the inspector reads. */
export interface Graph {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

export interface DiagramDownload {
  format: "drawio" | "svg";
  url: string;
  expires_in_seconds: number;
  filename: string;
  sha256: string;
}

export interface DiagramJob {
  id: string;
  version_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  error: string | null;
}

export const fetchDiagram = (api: Api, projectId: string, versionId: string) =>
  api.get<Diagram>(`${base(projectId, versionId)}/diagram`);

/** Asks for the diagram to be drawn again. Takes no content: the worker always draws it from the stored graph. */
export const requestDiagram = (api: Api, projectId: string, versionId: string) =>
  api.post<DiagramJob>(`${base(projectId, versionId)}/diagram`);

export const fetchPreview = (api: Api, projectId: string, versionId: string) =>
  api.getText(`${base(projectId, versionId)}/diagram/preview.svg`);

export const fetchGraph = (api: Api, projectId: string, versionId: string) =>
  api.get<Graph>(`${base(projectId, versionId)}/graph`);

export const requestDiagramDownload = (
  api: Api,
  projectId: string,
  versionId: string,
  format: "drawio" | "svg",
) => api.get<DiagramDownload>(`${base(projectId, versionId)}/diagram.${format}`);

export const MISMATCH_LABELS: Record<MismatchType, { title: string; detail: string }> = {
  missing_in_diagram: {
    title: "Missing in diagram",
    detail: "The Terraform creates this resource but the diagram does not show it.",
  },
  extra_in_diagram: {
    title: "Extra in diagram",
    detail: "The diagram shows this resource but the Terraform does not create it.",
  },
  count_mismatch: {
    title: "Wrong number of instances",
    detail: "The diagram shows a different number of this resource than the Terraform creates.",
  },
  edge_without_reference: {
    title: "Connection without reference",
    detail: "The diagram draws this connection but the Terraform has no reference between them.",
  },
  dangling_edge: {
    title: "Broken connection",
    detail: "A connection in the diagram does not join two shapes.",
  },
};

export const TYPE_LABELS: Record<string, string> = {
  internet_gateway: "Internet gateway",
  load_balancer: "Application Load Balancer",
  nat_gateway: "NAT gateway",
  ecs_service: "ECS service (Fargate)",
  rds_instance: "RDS PostgreSQL",
  log_group: "CloudWatch log group",
  kms_key: "KMS key",
  iam_role: "IAM role",
};
