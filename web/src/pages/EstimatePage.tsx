import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ArrowRight,
  CalendarDays,
  CircleAlert,
  Download,
  Info,
  Loader2,
  RefreshCw,
  Save,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import { Link, useParams } from "react-router";

import { ApiError } from "@/api/client";
import {
  ASSUMPTION_FIELDS,
  fetchEstimate,
  fetchEstimateCsv,
  refreshPrices,
  saveAssumptions,
  type AssumptionName,
  type Assumptions,
  type Estimate,
} from "@/api/estimate";
import { fetchGeneration, isActive } from "@/api/generation";
import type { Me } from "@/api/me";
import type { Project } from "@/api/projects";
import { fetchVersion, type Version } from "@/api/versions";
import { useAuth } from "@/auth/context";
import { ProjectLoader } from "@/components/ProjectGate";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { groupedInteger, quantity, unitPrice, usd } from "@/lib/money";
import { formatUtc } from "@/lib/time";
import { cn } from "@/lib/utils";

/** Bounds, as the API enforces them. The API's 422 is the final word; these give early messages. */
const ASSUMPTION_BOUNDS: Record<AssumptionName, { label: string; min: number; max: number; help: string }> = {
  requests_per_month: {
    label: "Requests per month",
    min: 0,
    max: 100_000_000_000,
    help: "Drives load balancer capacity and log volume.",
  },
  database_storage_gb: {
    label: "Database data size (GB)",
    min: 0,
    max: 100_000,
    help: "Expected data size, for the customer conversation. The database line bills the provisioned storage chosen on the Architecture stage.",
  },
  data_transfer_out_gb: {
    label: "Data transfer out per month (GB)",
    min: 0,
    max: 1_000_000,
    help: "Data sent from the load balancer to the internet.",
  },
  runtime_hours_per_month: {
    label: "Runtime hours per month",
    min: 1,
    max: 744,
    help: "Hours a month the tasks and the load balancer run. The database always runs.",
  },
  avg_log_bytes_per_request: {
    label: "Average log size per request (bytes)",
    min: 0,
    max: 1_000_000,
    help: "Drives log ingestion.",
  },
};

type Draft = Record<AssumptionName, string>;

const toDraft = (a: Assumptions): Draft =>
  Object.fromEntries(ASSUMPTION_FIELDS.map((f) => [f, groupedInteger(a[f])])) as Draft;

function parse(name: AssumptionName, raw: string): { value?: number; error?: string } {
  const { label, min, max } = ASSUMPTION_BOUNDS[name];
  const text = raw.trim().replace(/,/g, "");
  if (!/^\d+$/.test(text)) return { error: `${label}: enter a whole number of ${min} or more.` };
  const value = Number(text);
  if (value < min || value > max) {
    return { error: `${label}: enter a value between ${groupedInteger(min)} and ${groupedInteger(max)}.` };
  }
  return { value };
}

function download(filename: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

function describeError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role cannot do this.";
    if (err.status === 409 || err.status === 503 || err.status === 422) return err.message;
  }
  return fallback;
}

function EstimateView({
  me,
  onSignOut,
  project,
  version,
  estimate,
}: {
  me: Me;
  onSignOut: () => void;
  project: Project;
  version: Version;
  estimate: Estimate;
}) {
  const { api } = useAuth();
  const queryClient = useQueryClient();
  const canEdit = me.roles.includes("consultant");
  const key = ["estimate", project.id, version.id];

  const [draft, setDraft] = useState<Draft>(() => toDraft(estimate.assumptions));
  const [errors, setErrors] = useState<Partial<Record<AssumptionName, string>>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const dirty = ASSUMPTION_FIELDS.some(
    (f) => draft[f].trim().replace(/,/g, "") !== String(estimate.assumptions[f]),
  );

  const replace = (next: Estimate) => {
    queryClient.setQueryData(key, next);
    setDraft(toDraft(next.assumptions));
  };

  const save = useMutation({
    mutationFn: (values: Assumptions) => saveAssumptions(api, project.id, version.id, values),
    onSuccess: (next) => {
      replace(next);
      setProblem(null);
      setNotice("Assumptions saved. This is a new estimate; the Terraform project is unchanged.");
    },
    onError: (err) => {
      setNotice(null);
      setProblem(describeError(err, "The assumptions could not be saved. Please try again."));
    },
  });

  const refresh = useMutation({
    mutationFn: () => refreshPrices(api, project.id, version.id),
    onSuccess: (next) => {
      replace(next);
      setProblem(null);
      setNotice("Prices refreshed. This is a new estimate.");
    },
    onError: (err) => {
      setNotice(null);
      setProblem(describeError(err, "Prices could not be refreshed. Please try again."));
    },
  });

  const exportCsv = useMutation({
    mutationFn: () => fetchEstimateCsv(api, project.id, version.id),
    onSuccess: (text) => download(`estimate-${version.label}.csv`, text),
    onError: () => setProblem("The CSV could not be exported. Please try again."),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    const next: Partial<Assumptions> = {};
    const found: Partial<Record<AssumptionName, string>> = {};
    for (const name of ASSUMPTION_FIELDS) {
      const result = parse(name, draft[name]);
      if (result.error) found[name] = result.error;
      else next[name] = result.value;
    }
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate(next as Assumptions);
  }

  const monthly = estimate.monthly_total_usd;
  const budget = estimate.budget;
  const percent = budget ? Math.min(100, Number(budget.percent_used)) : 0;
  const ageDays = Math.floor(estimate.price_snapshot_age_seconds / 86_400);

  const footer = (
    <>
      <p className="text-xs text-muted-foreground">
        {version.label} cost model, saved {formatUtc(estimate.created_at)}
      </p>
      <div className="flex items-center gap-3">
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions/${version.id}/architecture`}>
            <ArrowLeft className="size-4" aria-hidden="true" />
            Back to Architecture
          </Link>
        </Button>
        <Button disabled title="Available in a later release">
          Continue to Terraform
          <ArrowRight className="size-4" aria-hidden="true" />
        </Button>
      </div>
    </>
  );

  return (
    <ProjectWorkspace
      me={me}
      onSignOut={onSignOut}
      project={project}
      stage={4}
      versionId={version.id}
      footer={footer}
    >
      <div className="mx-auto flex max-w-5xl flex-col gap-6">
        <div>
          <p className="text-xs font-semibold tracking-wider text-primary uppercase">
            Cost modelling
          </p>
          <h1 className="text-2xl font-semibold tracking-tight text-navy">Stage 4 of 8: Estimate</h1>
          <p className="text-sm text-muted-foreground">
            Costs for {version.label}, computed from its architecture and the AWS Pricing API.
          </p>
        </div>

        {problem ? (
          <p role="alert" className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-card p-4 text-sm text-destructive">
            <CircleAlert className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
            {problem}
          </p>
        ) : null}
        {notice ? (
          <p role="status" className="rounded-lg border bg-accent/60 p-3 text-sm text-navy">
            {notice}
          </p>
        ) : null}

        <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
          <section aria-label="Monthly total" className="rounded-lg border bg-card p-5">
            <div className="flex items-center justify-between text-xs font-medium text-muted-foreground">
              Monthly total
              <CalendarDays className="size-4" aria-hidden="true" />
            </div>
            <p className="mt-2 text-3xl font-semibold text-navy" data-testid="monthly-total">
              {usd(monthly)}
            </p>
            <p className="text-xs text-muted-foreground">USD / month</p>
            {budget ? (
              <div className="mt-4">
                <div
                  role="progressbar"
                  aria-label="Budget used"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={percent}
                  className="h-1.5 overflow-hidden rounded-full bg-secondary"
                >
                  <div
                    className={cn("h-full rounded-full", budget.over_budget ? "bg-destructive" : "bg-primary")}
                    style={{ width: `${percent}%` }}
                  />
                </div>
                <p
                  className={cn("mt-1.5 text-xs", budget.over_budget ? "font-medium text-destructive" : "text-muted-foreground")}
                  data-testid="budget-use"
                >
                  {budget.percent_used}% of the {usd(budget.ceiling_usd)} budget ceiling from intake
                  {budget.over_budget ? ". Over budget." : ""}
                </p>
              </div>
            ) : null}
          </section>

          <section aria-label="Annual total" className="rounded-lg border bg-card p-5">
            <div className="flex items-center justify-between text-xs font-medium text-muted-foreground">
              Annual total
              <Wallet className="size-4" aria-hidden="true" />
            </div>
            <p className="mt-2 text-3xl font-semibold text-navy" data-testid="annual-total">
              {usd(estimate.annual_total_usd)}
            </p>
            <p className="text-xs text-muted-foreground">USD / year</p>
            <p className="mt-4 flex items-center gap-1.5 text-xs text-muted-foreground">
              <Info className="size-3.5" aria-hidden="true" />
              Annual total = 12 × monthly total
            </p>
          </section>

          <section aria-label="Price snapshot" className="rounded-lg border bg-card p-5">
            <div className="flex items-center justify-between text-xs font-medium text-muted-foreground">
              Price snapshot
              {estimate.stale_prices === 0 ? (
                <span className="flex items-center gap-1 text-success">
                  <ShieldCheck className="size-3.5" aria-hidden="true" />
                  Current
                </span>
              ) : (
                <span className="font-medium text-warning">Old prices</span>
              )}
            </div>
            <p className="mt-2 text-sm text-navy" data-testid="snapshot-text">
              Prices from the AWS Pricing API, {estimate.region}, fetched{" "}
              {formatUtc(estimate.price_snapshot_at)}
            </p>
            {estimate.stale_prices > 0 ? (
              <p role="status" className="mt-2 text-xs text-warning" data-testid="stale-note">
                {estimate.stale_prices} of {estimate.items.length} prices could not be refreshed and are{" "}
                {ageDays >= 1 ? `${ageDays} ${ageDays === 1 ? "day" : "days"}` : "more than a day"} old.
              </p>
            ) : null}
            {canEdit ? (
              <Button
                variant="outline"
                size="sm"
                className="mt-4"
                disabled={refresh.isPending}
                onClick={() => refresh.mutate()}
              >
                {refresh.isPending ? (
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                ) : (
                  <RefreshCw className="size-4" aria-hidden="true" />
                )}
                Refresh prices
              </Button>
            ) : null}
          </section>
        </div>

        <section aria-labelledby="items-heading" className="rounded-lg border bg-card">
          <div className="flex items-center justify-between border-b px-5 py-4">
            <div>
              <h2 id="items-heading" className="text-base font-semibold text-navy">
                Line items
              </h2>
              <p className="text-xs text-muted-foreground">
                {estimate.items.length} billable components mapped to Terraform resources
              </p>
            </div>
            <Button
              variant="outline"
              size="sm"
              disabled={exportCsv.isPending}
              onClick={() => exportCsv.mutate()}
            >
              {exportCsv.isPending ? (
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              ) : (
                <Download className="size-4" aria-hidden="true" />
              )}
              Export CSV
            </Button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Estimate line items</caption>
              <thead className="border-b bg-secondary/50 text-xs text-muted-foreground">
                <tr>
                  <th scope="col" className="px-5 py-3 font-medium">Service</th>
                  <th scope="col" className="px-5 py-3 font-medium">Terraform resource</th>
                  <th scope="col" className="px-5 py-3 font-medium">Billing unit</th>
                  <th scope="col" className="px-5 py-3 text-right font-medium">Unit price</th>
                  <th scope="col" className="px-5 py-3 text-right font-medium">Quantity</th>
                  <th scope="col" className="px-5 py-3 text-right font-medium">Monthly</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {estimate.items.map((item, i) => (
                  <tr key={`${item.terraform_resource}-${item.billing_unit}-${i}`}>
                    <td className="px-5 py-3 text-navy">
                      {item.service}
                      {item.price_stale ? (
                        <span className="ml-2 rounded bg-amber-50 px-1.5 py-0.5 text-[11px] font-medium text-warning">
                          Old price
                        </span>
                      ) : null}
                    </td>
                    <td className="px-5 py-3 font-mono text-xs text-muted-foreground">
                      {item.terraform_resource}
                    </td>
                    <td className="px-5 py-3 text-muted-foreground">{item.billing_unit}</td>
                    <td className="px-5 py-3 text-right font-mono text-xs">{unitPrice(item.unit_price_usd)}</td>
                    <td className="px-5 py-3 text-right font-mono text-xs">{quantity(item.quantity)}</td>
                    <td className="px-5 py-3 text-right font-mono text-xs font-medium text-navy">
                      {usd(item.monthly_usd)}
                    </td>
                  </tr>
                ))}
              </tbody>
              <tfoot className="border-t bg-secondary/40">
                <tr>
                  <th scope="row" colSpan={5} className="px-5 py-3 text-right font-semibold text-navy">
                    Monthly total
                  </th>
                  <td className="px-5 py-3 text-right font-mono text-sm font-semibold text-navy">
                    {usd(monthly)}
                  </td>
                </tr>
              </tfoot>
            </table>
          </div>
          <p className="flex items-center gap-2 border-t px-5 py-3 text-xs text-muted-foreground">
            <ShieldCheck className="size-4 shrink-0" aria-hidden="true" />
            {estimate.basis}
          </p>
        </section>

        <section aria-labelledby="assumptions-heading" className="rounded-lg border bg-card p-5">
          <h2 id="assumptions-heading" className="text-base font-semibold text-navy">
            Assumptions
          </h2>
          <p className="mb-4 text-xs text-muted-foreground">
            Changing an assumption creates a new estimate for this version. The Terraform project is
            not changed.
          </p>
          <form onSubmit={submit} noValidate aria-label="Assumptions">
            <fieldset disabled={!canEdit} className="grid grid-cols-1 gap-5 border-0 p-0 md:grid-cols-2">
              <legend className="sr-only">Assumptions</legend>
              {ASSUMPTION_FIELDS.map((name) => {
                const { label, help } = ASSUMPTION_BOUNDS[name];
                const id = `assumption-${name}`;
                const error = errors[name];
                return (
                  <div key={name} className="flex flex-col gap-1.5">
                    <label htmlFor={id} className="text-sm font-medium text-navy">
                      {label}
                    </label>
                    <Input
                      id={id}
                      inputMode="numeric"
                      autoComplete="off"
                      value={draft[name]}
                      aria-invalid={error ? true : undefined}
                      aria-describedby={error ? `${id}-error ${id}-help` : `${id}-help`}
                      onChange={(e) => {
                        setDraft((d) => ({ ...d, [name]: e.target.value }));
                        setErrors((current) => ({ ...current, [name]: undefined }));
                      }}
                    />
                    {error ? (
                      <p id={`${id}-error`} role="alert" className="flex items-center gap-1 text-xs text-destructive">
                        <CircleAlert className="size-3.5 shrink-0" aria-hidden="true" />
                        {error}
                      </p>
                    ) : null}
                    <p id={`${id}-help`} className="text-xs text-muted-foreground">
                      {help}
                    </p>
                  </div>
                );
              })}
            </fieldset>
            {canEdit ? (
              <div className="mt-5 flex items-center gap-3">
                <Button type="submit" disabled={!dirty || save.isPending}>
                  {save.isPending ? (
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <Save className="size-4" aria-hidden="true" />
                  )}
                  Save assumptions
                </Button>
                {!dirty ? (
                  <span className="text-xs text-muted-foreground">No changes to save.</span>
                ) : null}
              </div>
            ) : (
              <p className="mt-4 text-xs text-muted-foreground">
                Only consultants can change assumptions. You can read them here.
              </p>
            )}
          </form>
        </section>
      </div>
    </ProjectWorkspace>
  );
}

function EstimateLoader({
  me,
  onSignOut,
  project,
}: {
  me: Me;
  onSignOut: () => void;
  project: Project;
}) {
  const { versionId = "" } = useParams();
  const { api } = useAuth();
  const version = useQuery({
    queryKey: ["version", project.id, versionId],
    queryFn: () => fetchVersion(api, project.id, versionId),
  });
  const estimate = useQuery({
    queryKey: ["estimate", project.id, versionId],
    queryFn: () => fetchEstimate(api, project.id, versionId),
    retry: false,
  });
  const generation = useQuery({
    queryKey: ["generation", project.id, versionId],
    queryFn: async () => {
      try {
        return await fetchGeneration(api, project.id, versionId);
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) return null;
        throw err;
      }
    },
    enabled: estimate.isError,
    refetchInterval: (query) => (isActive(query.state.data ?? undefined) ? 2000 : false),
  });

  if (version.isPending || estimate.isPending) {
    return <StatusCard busy title="Loading estimate" body="Pricing the architecture…" />;
  }
  if (version.isError) {
    return (
      <StatusCard title="We couldn't open this version" body="Please try again.">
        <Button onClick={() => void version.refetch()}>Try again</Button>
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions`}>Version history</Link>
        </Button>
      </StatusCard>
    );
  }
  if (estimate.isError) {
    const waiting = estimate.error instanceof ApiError && estimate.error.status === 409;
    const message =
      estimate.error instanceof ApiError &&
      (estimate.error.status === 409 || estimate.error.status === 503)
        ? estimate.error.message
        : "The estimate could not be computed. Please try again.";
    return (
      <StatusCard
        title={waiting ? "The architecture is still being generated" : "No estimate yet"}
        body={
          waiting && isActive(generation.data ?? undefined)
            ? `${message} It will be ready when generation finishes.`
            : message
        }
      >
        <Button onClick={() => void estimate.refetch()}>Try again</Button>
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions/${versionId}/architecture`}>
            Back to Architecture
          </Link>
        </Button>
      </StatusCard>
    );
  }

  return (
    <EstimateView
      me={me}
      onSignOut={onSignOut}
      project={project}
      version={version.data}
      estimate={estimate.data}
    />
  );
}

/** Estimate stage (Stitch "Estimate Stage - Cost Estimation"). */
export function EstimatePage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectLoader>
      {(project) => <EstimateLoader me={me} onSignOut={onSignOut} project={project} />}
    </ProjectLoader>
  );
}
