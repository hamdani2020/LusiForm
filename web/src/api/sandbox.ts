import type { Api } from "./client";

const version = (projectId: string, versionId: string) =>
  `/api/projects/${projectId}/versions/${versionId}/sandbox`;
const plan = (planId: string) => `/api/sandbox/plans/${planId}`;

export type PlanStatus = "queued" | "ready" | "stale" | "superseded" | "failed" | "approved";
export type RunStatus = "queued" | "running" | "succeeded" | "failed";
export type ApprovalPolicy = "any_consultant" | "partner_admin";

export interface Account {
  id: string;
  name: string | null;
  aws_account_id: string;
  region: string | null;
  status: "pending" | "verified" | "failed";
  plan_role_status: "pending" | "verified" | "failed";
  apply_role_status: "pending" | "verified" | "failed";
  plan_role_arn: string | null;
  apply_role_arn: string;
  policy_template_version: string | null;
  verified_at: string | null;
  failure_reason: string | null;
  approval_policy: ApprovalPolicy;
}

export interface Approval {
  approved_by: string;
  approver_name: string | null;
  approved_at: string;
  plan_hash: string;
}

export interface Deployment {
  id: string;
  action: "apply" | "destroy";
  status: RunStatus;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  error_code: string | null;
  error: string | null;
  counts: { added: number; changed: number; destroyed: number } | null;
  outputs: Record<string, unknown> | null;
}

export interface Plan {
  id: string;
  version_id: string;
  action: "apply" | "destroy";
  status: PlanStatus;
  plan_hash: string | null;
  state_serial: number | null;
  stale_serial: number | null;
  counts: { add: number; change: number; destroy: number } | null;
  terraform_version: string | null;
  error: string | null;
  created_at: string;
  approval: Approval | null;
  deployment: Deployment | null;
  can_approve: boolean;
  can_run: boolean;
}

export interface Summary {
  account: Account | null;
  apply_plan: Plan | null;
  destroy_plan: Plan | null;
  live: boolean;
}

export interface PlanRequest {
  container_image: string;
  container_port?: number;
  health_check_path?: string;
  certificate_arn?: string;
}

export interface Change {
  address: string;
  actions: string[];
}

export const fetchSummary = (api: Api, projectId: string, versionId: string) =>
  api.get<Summary>(version(projectId, versionId));

export const requestPlan = (api: Api, projectId: string, versionId: string, body: PlanRequest) =>
  api.post<Plan>(`${version(projectId, versionId)}/plans`, body);

/** Asks for a teardown plan. It destroys nothing: a teardown has its own approval and run. */
export const requestTeardownPlan = (api: Api, projectId: string, versionId: string) =>
  api.post<Plan>(`${version(projectId, versionId)}/teardown-plans`);

export const fetchPlanText = (api: Api, planId: string) => api.getText(`${plan(planId)}/text`);
export const fetchChanges = (api: Api, planId: string) =>
  api.get<Change[]>(`${plan(planId)}/changes`);
export const fetchDrift = (api: Api, planId: string) => api.get<Change[]>(`${plan(planId)}/drift`);
export const fetchLog = (api: Api, planId: string) => api.getText(`${plan(planId)}/log`);

/** Records the caller's approval of this exact hash. It does not run anything. */
export const approvePlan = (api: Api, planId: string, planHash: string) =>
  api.post<Plan>(`${plan(planId)}/approvals`, { plan_hash: planHash });

/** Runs the approved apply plan. Takes no body: there is nothing to override. */
export const applyPlan = (api: Api, planId: string) => api.post<Plan>(`${plan(planId)}/apply`);
/** Runs the approved teardown plan, with its own approval. */
export const destroyPlan = (api: Api, planId: string) => api.post<Plan>(`${plan(planId)}/destroy`);

// -- partner admin ------------------------------------------------------------------------

export interface Role {
  name: string;
  trust_policy: unknown;
  permission_policies: { name: string; policy: unknown }[];
}

export interface Setup {
  plan_role: Role;
  apply_role: Role;
  terraform: string;
  template_version: string | null;
}

export interface LiveResources {
  generated_at: string | null;
  count: number;
  live: {
    project_id: string;
    project_name: string;
    version_number: number;
    applied_at: string | null;
    resources: { added?: number };
  }[];
}

export interface Onboard {
  aws_account_id: string;
  name: string;
  region: string;
  role_base?: string;
}

export const fetchAccount = (api: Api) => api.get<Account | null>("/api/admin/sandbox-accounts");
export const connectAccount = (api: Api, body: Onboard) =>
  api.post<Account>("/api/admin/sandbox-accounts", body);
export const verifyAccount = (api: Api) => api.post<Account>("/api/admin/sandbox-accounts/verify");
/** The roles to create, with the external id. Needs a sign-in within the last five minutes. */
export const fetchSetup = (api: Api) => api.get<Setup>("/api/admin/sandbox-accounts/setup");
export const setApprovalPolicy = (api: Api, approval_policy: ApprovalPolicy) =>
  api.put<{ approval_policy: ApprovalPolicy }>("/api/admin/approval-policy", { approval_policy });
export const fetchLiveResources = (api: Api) => api.get<LiveResources>("/api/admin/live-resources");

/** "sha256:3f9a8d7e...c21e" for display; the full hash is what an approval names. */
export function shortHash(hash: string): string {
  return `sha256:${hash.slice(0, 4)}...${hash.slice(-4)}`;
}

export function maskAccount(id: string): string {
  return `****-****-${id.slice(-4)}`;
}
