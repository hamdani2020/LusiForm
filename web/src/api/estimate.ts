import type { Api } from "./client";

export interface LineItem {
  service: string;
  terraform_resource: string;
  billing_unit: string;
  unit_price_usd: string;
  quantity: string;
  monthly_usd: string;
  price_stale: boolean;
}

export interface Budget {
  ceiling_usd: string;
  percent_used: string;
  over_budget: boolean;
}

export const ASSUMPTION_FIELDS = [
  "requests_per_month",
  "database_storage_gb",
  "data_transfer_out_gb",
  "runtime_hours_per_month",
  "avg_log_bytes_per_request",
] as const;

export type AssumptionName = (typeof ASSUMPTION_FIELDS)[number];
export type Assumptions = Record<AssumptionName, number>;

/** Response of the estimate endpoints. Money is a decimal string, never a float. */
export interface Estimate {
  id: string;
  version_id: string;
  created_at: string;
  region: string;
  monthly_total_usd: string;
  annual_total_usd: string;
  price_snapshot_at: string;
  price_snapshot_age_seconds: number;
  stale_prices: number;
  assumptions: Assumptions;
  assumption_set_id: string;
  items: LineItem[];
  budget: Budget | null;
  basis: string;
}

const base = (projectId: string, versionId: string) =>
  `/api/projects/${projectId}/versions/${versionId}`;

export const fetchEstimate = (api: Api, projectId: string, versionId: string) =>
  api.get<Estimate>(`${base(projectId, versionId)}/estimate`);

export const saveAssumptions = (
  api: Api,
  projectId: string,
  versionId: string,
  assumptions: Assumptions,
) => api.put<Estimate>(`${base(projectId, versionId)}/assumptions`, assumptions);

export const refreshPrices = (api: Api, projectId: string, versionId: string) =>
  api.post<Estimate>(`${base(projectId, versionId)}/estimate/refresh`);

export const fetchEstimateCsv = (api: Api, projectId: string, versionId: string) =>
  api.getText(`${base(projectId, versionId)}/estimate.csv`);
