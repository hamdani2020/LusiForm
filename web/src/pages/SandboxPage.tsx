import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Ban,
  CircleCheck,
  CircleDashed,
  Copy,
  Loader2,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { Link, useParams } from "react-router";

import { ApiError } from "@/api/client";
import type { Me } from "@/api/me";
import type { Project } from "@/api/projects";
import {
  applyPlan,
  approvePlan,
  destroyPlan,
  fetchDrift,
  fetchLog,
  fetchPlanText,
  fetchSummary,
  maskAccount,
  requestPlan,
  requestTeardownPlan,
  shortHash,
  type Account,
  type Plan,
  type Summary,
} from "@/api/sandbox";
import { fetchVersion } from "@/api/versions";
import { useAuth } from "@/auth/context";
import { ProjectLoader } from "@/components/ProjectGate";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { formatUtc } from "@/lib/time";

function problem(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role cannot do this.";
    if (err.code || [409, 422, 503].includes(err.status)) return err.message;
  }
  return "That did not work. Please try again.";
}

function CopyButton({ value, label }: { value: string; label: string }) {
  return (
    <button
      type="button"
      aria-label={label}
      onClick={() => void navigator.clipboard?.writeText(value)}
      className="rounded p-1 text-muted-foreground hover:bg-secondary hover:text-navy focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
    >
      <Copy className="size-3.5" aria-hidden="true" />
    </button>
  );
}

function Counts({ plan }: { plan: Plan }) {
  const c = plan.counts ?? { add: 0, change: 0, destroy: 0 };
  return (
    <dl className="flex gap-6" aria-label="Resource changes">
      <div>
        <dt className="text-xs text-muted-foreground">to add</dt>
        <dd className="text-lg font-semibold text-navy">+{c.add}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">to change</dt>
        <dd className="text-lg font-semibold text-navy">~{c.change}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">to destroy</dt>
        <dd className="text-lg font-semibold text-navy">-{c.destroy}</dd>
      </div>
    </dl>
  );
}

function TargetAccount({ account }: { account: Account }) {
  return (
    <section aria-labelledby="target-heading" className="rounded-lg border bg-card p-5">
      <h2 id="target-heading" className="mb-3 text-base font-semibold text-navy">
        Target sandbox account
      </h2>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
        <div>
          <dt className="text-xs text-muted-foreground">Name</dt>
          <dd className="font-medium text-navy">{account.name}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">AWS account</dt>
          <dd className="font-mono text-navy">{maskAccount(account.aws_account_id)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Region</dt>
          <dd className="text-navy">{account.region}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Role trust</dt>
          <dd className="flex items-center gap-1.5 text-navy">
            <CircleCheck className="size-4 text-success" aria-hidden="true" />
            {account.status === "verified" ? "Verified" : "Not verified"}
          </dd>
        </div>
      </dl>
    </section>
  );
}

function PlanHeader({ plan, versionNumber }: { plan: Plan; versionNumber: number }) {
  return (
    <section aria-labelledby="plan-heading" className="rounded-lg border bg-card p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 id="plan-heading" className="text-base font-semibold text-navy">
            {plan.action === "destroy" ? "Destroy plan" : "Plan"} for v{versionNumber}
          </h2>
          <p className="text-xs text-muted-foreground">
            {plan.state_serial !== null ? `State serial ${plan.state_serial}. ` : ""}
            Planned {formatUtc(plan.created_at)}
          </p>
        </div>
        <Counts plan={plan} />
      </div>
      {plan.plan_hash ? (
        <p className="mt-4 flex items-center gap-1 text-xs text-muted-foreground">
          Plan hash:
          <code className="font-mono text-navy" title={plan.plan_hash}>
            {shortHash(plan.plan_hash)}
          </code>
          <CopyButton value={plan.plan_hash} label="Copy plan hash" />
        </p>
      ) : null}
    </section>
  );
}

function PlanText({ plan }: { plan: Plan }) {
  const { api } = useAuth();
  const text = useQuery({
    queryKey: ["sandbox-plan-text", plan.id],
    queryFn: () => fetchPlanText(api, plan.id),
    enabled: plan.status === "ready" || plan.status === "stale",
  });
  return (
    <section aria-labelledby="output-heading" className="rounded-lg border bg-card">
      <div className="flex items-center justify-between border-b px-5 py-3">
        <h2 id="output-heading" className="text-base font-semibold text-navy">
          terraform plan output
        </h2>
        {text.data ? <CopyButton value={text.data} label="Copy raw output" /> : null}
      </div>
      <pre className="max-h-96 overflow-auto p-5 font-mono text-xs whitespace-pre-wrap text-navy">
        {text.isPending ? "Loading the plan…" : text.isError ? "The plan could not be read." : text.data}
      </pre>
    </section>
  );
}

function ApprovalBox({
  plan,
  account,
  noun,
  onApprove,
  pending,
  error,
  onRerun,
  rerunning,
}: {
  plan: Plan;
  account: Account;
  noun: "plan" | "teardown plan";
  onApprove: () => void;
  pending: boolean;
  error: string | null;
  onRerun: () => void;
  rerunning: boolean;
}) {
  const [checked, setChecked] = useState(false);
  const hash = plan.plan_hash ?? "";
  return (
    <section
      aria-labelledby="approval-heading"
      className="flex flex-col gap-4 rounded-lg border bg-card p-5"
    >
      <div>
        <h2 id="approval-heading" className="flex items-center gap-2 text-base font-semibold text-navy">
          <ShieldCheck className="size-5 text-primary" aria-hidden="true" />
          Approval required before {noun === "plan" ? "apply" : "teardown"}
        </h2>
        <p className="text-xs text-muted-foreground">
          Approving records your sign-off. It does not {noun === "plan" ? "apply" : "destroy"}{" "}
          anything.
        </p>
      </div>
      {plan.can_approve ? (
        <label className="flex items-start gap-2 text-sm text-navy">
          <input
            type="checkbox"
            className="mt-1"
            checked={checked}
            onChange={(e) => setChecked(e.target.checked)}
          />
          <span>
            I reviewed this {plan.action === "destroy" ? "destroy plan" : "plan"} and approve plan
            hash <code className="font-mono">{shortHash(hash)}</code> for{" "}
            <strong>{account.name}</strong>
          </span>
        </label>
      ) : (
        <p className="text-sm text-muted-foreground">
          Your role cannot approve under your partner&apos;s approval policy. Ask someone who can.
        </p>
      )}
      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-3">
        <Button disabled={!plan.can_approve || !checked || pending} onClick={onApprove}>
          {pending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
          {noun === "plan" ? "Approve plan" : "Approve teardown plan"}
        </Button>
        <Button variant="outline" disabled={rerunning} onClick={onRerun}>
          <RefreshCw className="size-4" aria-hidden="true" />
          {plan.action === "destroy" ? "Re-run destroy plan" : "Re-run plan"}
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Next: run the approved {noun === "plan" ? "plan on the apply step" : "teardown on the next step"}.
        Who can approve is set by your partner admin.
      </p>
    </section>
  );
}

function RunDialog({
  plan,
  account,
  versionNumber,
  open,
  onOpenChange,
  onConfirm,
  pending,
  error,
}: {
  plan: Plan;
  account: Account;
  versionNumber: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
  pending: boolean;
  error: string | null;
}) {
  const [checked, setChecked] = useState(false);
  const destroy = plan.action === "destroy";
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setChecked(false);
        onOpenChange(next);
      }}
    >
      <DialogContent aria-describedby="run-desc">
        <div className="flex flex-col gap-4 p-6">
          <div>
            <DialogTitle>{destroy ? "Confirm sandbox teardown" : "Confirm sandbox apply"}</DialogTitle>
            <DialogDescription id="run-desc">
              Version v{versionNumber}
            </DialogDescription>
          </div>
          <dl className="grid grid-cols-2 gap-3 text-sm">
            <dt className="text-muted-foreground">Account</dt>
            <dd className="font-mono text-navy">
              {maskAccount(account.aws_account_id)} ({account.name})
            </dd>
            <dt className="text-muted-foreground">Region</dt>
            <dd className="text-navy">{account.region}</dd>
            <dt className="text-muted-foreground">Plan hash</dt>
            <dd className="font-mono text-navy">{shortHash(plan.plan_hash ?? "")}</dd>
            <dt className="text-muted-foreground">Approved by</dt>
            <dd className="text-navy">{plan.approval?.approver_name ?? "—"}</dd>
          </dl>
          <p className="text-sm text-navy">
            This runs <code className="font-mono">terraform {destroy ? "destroy" : "apply"}</code>{" "}
            on the saved, approved plan. It is refused if the sandbox state has changed since
            planning (state serial {plan.state_serial}).
          </p>
          <label className="flex items-start gap-2 text-sm text-navy">
            <input
              type="checkbox"
              className="mt-1"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
            />
            <span>
              I confirm this will run terraform {destroy ? "destroy" : "apply"} on the saved,
              approved plan
            </span>
          </label>
          {error ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : null}
          <div className="flex justify-end gap-3">
            <DialogClose asChild>
              <Button variant="outline">Cancel</Button>
            </DialogClose>
            <Button disabled={!checked || pending} onClick={onConfirm}>
              {pending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
              {destroy ? "Confirm and destroy" : "Confirm and apply"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function ApprovedView({
  plan,
  account,
  versionNumber,
  onRun,
  pending,
  error,
}: {
  plan: Plan;
  account: Account;
  versionNumber: number;
  onRun: () => void;
  pending: boolean;
  error: string | null;
}) {
  const [open, setOpen] = useState(false);
  const approval = plan.approval;
  const destroy = plan.action === "destroy";
  return (
    <>
      <section aria-labelledby="record-heading" className="rounded-lg border bg-card p-5">
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 id="record-heading" className="text-base font-semibold text-navy">
              Approval record
            </h2>
            <p className="text-xs text-muted-foreground">
              Recorded by the API. An approval is permanent and names this plan hash.
            </p>
          </div>
          <span className="flex items-center gap-1.5 text-sm text-navy">
            <CircleCheck className="size-4 text-success" aria-hidden="true" />
            Plan hash matches approval
          </span>
        </div>
        <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
          <div>
            <dt className="text-xs text-muted-foreground">Approved by</dt>
            <dd className="text-navy">{approval?.approver_name ?? "—"}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Approved at</dt>
            <dd className="text-navy">{approval ? formatUtc(approval.approved_at) : "—"}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Plan hash</dt>
            <dd className="font-mono text-navy">{shortHash(plan.plan_hash ?? "")}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">State serial</dt>
            <dd className="text-navy">{plan.state_serial}</dd>
          </div>
        </dl>
      </section>
      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
      <div className="flex items-center gap-3">
        <Button disabled={!plan.can_run} onClick={() => setOpen(true)}>
          {destroy ? "Run teardown" : "Apply to sandbox"}
        </Button>
        {!plan.can_run ? (
          <span className="text-xs text-muted-foreground">Your role cannot run this plan.</span>
        ) : null}
      </div>
      <RunDialog
        plan={plan}
        account={account}
        versionNumber={versionNumber}
        open={open}
        onOpenChange={setOpen}
        onConfirm={onRun}
        pending={pending}
        error={error}
      />
    </>
  );
}

const STEPS = ["Queued", "Running", "Succeeded", "Failed"] as const;

function ProgressView({
  plan,
  project,
  versionId,
  onTeardown,
  teardownPending,
  teardownError,
  canTeardown,
}: {
  plan: Plan;
  project: Project;
  versionId: string;
  onTeardown: () => void;
  teardownPending: boolean;
  teardownError: string | null;
  canTeardown: boolean;
}) {
  const { api } = useAuth();
  const run = plan.deployment!;
  const finished = run.status === "succeeded" || run.status === "failed";
  const log = useQuery({
    queryKey: ["sandbox-log", plan.id, run.status],
    queryFn: () => fetchLog(api, plan.id),
    enabled: run.status !== "queued",
    refetchInterval: finished ? false : 3000,
    retry: false,
  });
  const current = run.status === "queued" ? 0 : run.status === "running" ? 1 : run.status === "succeeded" ? 2 : 3;
  const outputs = Object.entries(run.outputs ?? {});
  const destroy = plan.action === "destroy";
  return (
    <>
      <ol aria-label="Progress" className="flex flex-wrap items-center gap-3">
        {STEPS.map((step, i) => {
          const failedStep = i === 3 && current === 3;
          const done = i < current && i !== 3;
          const active = i === current;
          return (
            <li
              key={step}
              aria-current={active ? "step" : undefined}
              className={`flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs ${
                failedStep
                  ? "border-destructive text-destructive"
                  : active || done
                    ? "border-primary text-primary"
                    : "text-muted-foreground"
              }`}
            >
              {failedStep ? (
                <Ban className="size-3.5" aria-hidden="true" />
              ) : done || (active && i === 2) ? (
                <CircleCheck className="size-3.5" aria-hidden="true" />
              ) : active ? (
                <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <CircleDashed className="size-3.5" aria-hidden="true" />
              )}
              {step}
            </li>
          );
        })}
      </ol>

      {run.status === "failed" ? (
        <p role="alert" className="rounded-lg border border-destructive/40 bg-card px-4 py-3 text-sm text-destructive">
          {run.error ?? "The run stopped before finishing."} The sandbox may be partly changed.
          Run a new plan to see where it stands.
        </p>
      ) : null}

      {run.counts ? (
        <p className="text-sm text-navy" aria-label="Result">
          {run.counts.added} created / {run.counts.changed} changed / {run.counts.destroyed} destroyed
        </p>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-[2fr_3fr]">
        <section aria-labelledby="outputs-heading" className="rounded-lg border bg-card">
          <div className="border-b px-5 py-3">
            <h2 id="outputs-heading" className="text-base font-semibold text-navy">
              Outputs
            </h2>
            <p className="text-xs text-muted-foreground">
              Non-secret values only. Secret values are never shown or logged.
            </p>
          </div>
          {outputs.length === 0 ? (
            <p className="px-5 py-4 text-sm text-muted-foreground">
              {run.status === "succeeded" ? "This run produced no outputs." : "Outputs appear when the run finishes."}
            </p>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-muted-foreground">
                  <th className="px-5 py-2 font-medium">Variable key</th>
                  <th className="px-5 py-2 font-medium">Resolved value</th>
                </tr>
              </thead>
              <tbody>
                {outputs.map(([key, value]) => (
                  <tr key={key} className="border-t">
                    <td className="px-5 py-2 font-mono text-navy">{key}</td>
                    <td className="px-5 py-2 font-mono break-all text-navy">
                      {typeof value === "string" ? value : JSON.stringify(value)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section aria-labelledby="log-heading" className="rounded-lg border bg-card">
          <div className="flex items-center justify-between border-b px-5 py-3">
            <h2 id="log-heading" className="text-base font-semibold text-navy">
              {destroy ? "Teardown log" : "Apply log"}
            </h2>
            {log.data ? <CopyButton value={log.data} label="Copy log" /> : null}
          </div>
          <pre className="max-h-96 overflow-auto p-5 font-mono text-xs whitespace-pre-wrap text-navy">
            {run.status === "queued"
              ? "Waiting for the worker…"
              : log.isError
                ? "The log is not available yet."
                : (log.data ?? "Loading…")}
          </pre>
        </section>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border bg-card px-5 py-4">
        {destroy ? (
          <p className="text-sm text-muted-foreground">
            Teardown is never automatic. Nothing in the sandbox is removed unless someone requests and
            approves it.
          </p>
        ) : (
          <div>
            <Button
              variant="outline"
              disabled={!canTeardown || teardownPending || run.status !== "succeeded"}
              onClick={onTeardown}
            >
              <Trash2 className="size-4" aria-hidden="true" />
              Request teardown
            </Button>
            <p className="mt-1 text-xs text-muted-foreground">
              Opens a teardown plan requiring explicit approval.
            </p>
            {teardownError ? (
              <p role="alert" className="mt-1 text-xs text-destructive">
                {teardownError}
              </p>
            ) : null}
          </div>
        )}
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions/${versionId}/handoff`}>Continue to Handoff</Link>
        </Button>
      </div>
    </>
  );
}

function DriftView({
  plan,
  onRerun,
  pending,
}: {
  plan: Plan;
  onRerun: () => void;
  pending: boolean;
}) {
  const { api } = useAuth();
  const drift = useQuery({
    queryKey: ["sandbox-drift", plan.id],
    queryFn: () => fetchDrift(api, plan.id),
    retry: false,
  });
  return (
    <>
      <section
        role="alert"
        aria-labelledby="drift-heading"
        className="rounded-lg border border-destructive/40 bg-card p-5"
      >
        <h2 id="drift-heading" className="flex items-center gap-2 text-base font-semibold text-destructive">
          <ShieldAlert className="size-5" aria-hidden="true" />
          The sandbox changed since this plan was made. {plan.action === "destroy" ? "Teardown" : "Apply"} is refused.
        </h2>
        <p className="mt-2 text-sm text-navy">
          State serial: plan {plan.state_serial}
          {plan.stale_serial !== null && plan.stale_serial > 0 ? `, sandbox now ${plan.stale_serial}` : ", the sandbox has moved on"}
          .
        </p>
      </section>
      <section aria-labelledby="changed-heading" className="rounded-lg border bg-card p-5">
        <h2 id="changed-heading" className="text-base font-semibold text-navy">
          What changed
        </h2>
        <p className="text-xs text-muted-foreground">
          Changed outside Lusiform (for example in the AWS console)
        </p>
        {drift.data && drift.data.length > 0 ? (
          <ul className="mt-3 flex flex-col gap-1 font-mono text-xs text-navy">
            {drift.data.map((c) => (
              <li key={c.address}>
                {c.address} ({c.actions.join(", ")})
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-3 text-sm text-muted-foreground">
            The plan does not list which resources changed. Run a new plan to see the difference.
          </p>
        )}
      </section>
      <section className="flex flex-col gap-3 rounded-lg border bg-card p-5">
        <dl className="grid grid-cols-2 gap-3 text-sm">
          <dt className="text-muted-foreground">Plan hash</dt>
          <dd className="font-mono text-navy">{shortHash(plan.plan_hash ?? "")} (stale)</dd>
        </dl>
        <p className="text-sm text-muted-foreground">
          This plan can no longer be {plan.action === "destroy" ? "run" : "applied"}. Its approval
          stays on record but cannot be used.
        </p>
        <div>
          <Button disabled={pending} onClick={onRerun}>
            <RefreshCw className="size-4" aria-hidden="true" />
            Re-run plan
          </Button>
          <p className="mt-1 text-xs text-muted-foreground">A new plan needs a new approval.</p>
        </div>
      </section>
    </>
  );
}

function PlanForm({
  onSubmit,
  pending,
  error,
}: {
  onSubmit: (image: string, port: number, path: string) => void;
  pending: boolean;
  error: string | null;
}) {
  const [image, setImage] = useState("");
  const [port, setPort] = useState("8080");
  const [path, setPath] = useState("/");
  return (
    <form
      aria-labelledby="request-heading"
      className="flex max-w-xl flex-col gap-4 rounded-lg border bg-card p-5"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit(image.trim(), Number(port) || 8080, path.trim() || "/");
      }}
    >
      <div>
        <h2 id="request-heading" className="text-base font-semibold text-navy">
          Request a sandbox plan
        </h2>
        <p className="text-xs text-muted-foreground">
          A plan shows what Terraform would create. It changes nothing in the sandbox.
        </p>
      </div>
      <label className="flex flex-col gap-1 text-sm text-navy">
        Container image
        <Input
          value={image}
          onChange={(e) => setImage(e.target.value)}
          placeholder="registry.example.com/app:1.2.3"
          required
        />
      </label>
      <div className="grid grid-cols-2 gap-4">
        <label className="flex flex-col gap-1 text-sm text-navy">
          Container port
          <Input value={port} onChange={(e) => setPort(e.target.value)} inputMode="numeric" />
        </label>
        <label className="flex flex-col gap-1 text-sm text-navy">
          Health check path
          <Input value={path} onChange={(e) => setPath(e.target.value)} />
        </label>
      </div>
      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
      <div>
        <Button type="submit" disabled={pending || image.trim().length < 3}>
          {pending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
          Request plan
        </Button>
      </div>
    </form>
  );
}

function Notice({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <section className="rounded-lg border bg-card p-5">
      <h2 className="text-base font-semibold text-navy">{title}</h2>
      {children ? <div className="mt-1 text-sm text-muted-foreground">{children}</div> : null}
    </section>
  );
}

/** The plan to show: the newest of the apply plan and the teardown plan. */
function currentPlan(s: Summary): Plan | null {
  const { apply_plan: a, destroy_plan: d } = s;
  if (a && d) return new Date(d.created_at) >= new Date(a.created_at) ? d : a;
  return d ?? a;
}

function SandboxView({
  me,
  onSignOut,
  project,
  versionId,
  versionNumber,
  summary,
}: {
  me: Me;
  onSignOut: () => void;
  project: Project;
  versionId: string;
  versionNumber: number;
  summary: Summary;
}) {
  const { api } = useAuth();
  const queryClient = useQueryClient();
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["sandbox", project.id, versionId] });
  const [composing, setComposing] = useState(false);
  const account = summary.account;
  const plan = currentPlan(summary);
  const canAct = me.roles.includes("consultant") || me.roles.includes("partner_admin");

  const request = useMutation({
    mutationFn: (v: { image: string; port: number; path: string }) =>
      requestPlan(api, project.id, versionId, {
        container_image: v.image,
        container_port: v.port,
        health_check_path: v.path,
      }),
    onSuccess: () => {
      setComposing(false);
      void refresh();
    },
  });
  const teardownPlan = useMutation({
    mutationFn: () => requestTeardownPlan(api, project.id, versionId),
    onSuccess: () => void refresh(),
  });
  const approve = useMutation({
    mutationFn: (p: Plan) => approvePlan(api, p.id, p.plan_hash ?? ""),
    onSettled: () => void refresh(),
  });
  const run = useMutation({
    mutationFn: (p: Plan) => (p.action === "destroy" ? destroyPlan(api, p.id) : applyPlan(api, p.id)),
    onSettled: () => void refresh(),
  });

  let body: ReactNode;
  if (!account || account.status !== "verified") {
    body = (
      <Notice title="The sandbox account is not connected yet">
        {me.roles.includes("partner_admin") ? (
          <>
            Connect and verify the sandbox account in{" "}
            <Link className="text-primary hover:underline" to="/admin/sandbox">
              Sandbox Accounts
            </Link>
            .
          </>
        ) : (
          "Ask your partner admin to connect and verify the sandbox account."
        )}
      </Notice>
    );
  } else if (composing || !plan) {
    body = canAct ? (
      <PlanForm
        onSubmit={(image, port, path) => request.mutate({ image, port, path })}
        pending={request.isPending}
        error={request.isError ? problem(request.error) : null}
      />
    ) : (
      <Notice title="No sandbox plan yet">Only consultants can request a plan.</Notice>
    );
  } else {
    const destroy = plan.action === "destroy";
    const rerunPending = destroy ? teardownPlan.isPending : false;
    // A re-run of an apply plan needs the deploy settings again, so it opens the form.
    const rerunAction = destroy ? () => teardownPlan.mutate() : () => setComposing(true);
    if (plan.status === "queued") {
      body = (
        <Notice title={destroy ? "Planning the teardown…" : "Planning…"}>
          A worker is running terraform plan against the sandbox. This page updates by itself.
        </Notice>
      );
    } else if (plan.status === "failed") {
      body = (
        <>
          <Notice title="The plan could not be made">
            {plan.error ?? "Terraform could not produce a plan."}
          </Notice>
          <div>
            <Button onClick={rerunAction}>
              <RefreshCw className="size-4" aria-hidden="true" />
              Run the plan again
            </Button>
          </div>
        </>
      );
    } else if (plan.deployment) {
      body = (
        <>
          <PlanHeader plan={plan} versionNumber={versionNumber} />
          <ProgressView
            plan={plan}
            project={project}
            versionId={versionId}
            onTeardown={() => teardownPlan.mutate()}
            teardownPending={teardownPlan.isPending}
            teardownError={teardownPlan.isError ? problem(teardownPlan.error) : null}
            canTeardown={canAct && summary.live}
          />
          {plan.deployment.status === "succeeded" || plan.deployment.status === "failed" ? (
            <div>
              <Button variant="outline" onClick={() => setComposing(true)}>
                Plan again
              </Button>
            </div>
          ) : null}
        </>
      );
    } else if (plan.status === "stale" || plan.status === "superseded") {
      body = <DriftView plan={plan} onRerun={rerunAction} pending={rerunPending} />;
    } else if (plan.approval) {
      body = (
        <>
          <PlanHeader plan={plan} versionNumber={versionNumber} />
          <ApprovedView
            plan={plan}
            account={account}
            versionNumber={versionNumber}
            onRun={() => run.mutate(plan)}
            pending={run.isPending}
            error={run.isError ? problem(run.error) : null}
          />
        </>
      );
    } else {
      body = (
        <>
          {destroy ? (
            <section className="rounded-lg border border-destructive/40 bg-card p-5">
              <h2 className="flex items-center gap-2 text-base font-semibold text-destructive">
                <ShieldAlert className="size-5" aria-hidden="true" />
                Teardown notice
              </h2>
              <p className="mt-1 text-sm text-navy">
                This will destroy the sandbox resources created for v{versionNumber}. Teardown needs
                its own plan and its own approval, separate from apply.
              </p>
              <p className="mt-1 text-xs text-muted-foreground">
                Teardown is never automatic. Resources stay until someone requests and approves it.
              </p>
            </section>
          ) : null}
          <div className="grid gap-6 lg:grid-cols-[2fr_3fr]">
            <TargetAccount account={account} />
            <PlanHeader plan={plan} versionNumber={versionNumber} />
          </div>
          <p className="rounded-lg border bg-card px-4 py-3 text-sm text-navy">
            This plan was saved. {destroy ? "Teardown" : "Apply"} runs only this saved plan, and only
            if the state serial is still {plan.state_serial}.
          </p>
          <PlanText plan={plan} />
          <ApprovalBox
            plan={plan}
            account={account}
            noun={destroy ? "teardown plan" : "plan"}
            onApprove={() => approve.mutate(plan)}
            pending={approve.isPending}
            error={approve.isError ? problem(approve.error) : null}
            onRerun={rerunAction}
            rerunning={rerunPending}
          />
        </>
      );
    }
  }

  return (
    <ProjectWorkspace me={me} onSignOut={onSignOut} project={project} stage={7} versionId={versionId}>
      <div className="mx-auto flex max-w-6xl flex-col gap-6">
        <header>
          <p className="text-[11px] font-semibold tracking-widest text-primary uppercase">
            Stage 7 of 8: Sandbox
          </p>
          <h1 className="text-2xl font-semibold tracking-tight text-navy">Stage 7 of 8: Sandbox</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Plan, approve and apply to the partner sandbox account. Nothing runs without a named
            approval of the exact plan.
          </p>
        </header>
        {body}
      </div>
    </ProjectWorkspace>
  );
}

function SandboxLoader({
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
  const summary = useQuery({
    queryKey: ["sandbox", project.id, versionId],
    queryFn: () => fetchSummary(api, project.id, versionId),
    refetchInterval: (q) => {
      const s = q.state.data;
      if (!s) return false;
      const plan = currentPlan(s);
      const busy =
        plan?.status === "queued" ||
        plan?.deployment?.status === "queued" ||
        plan?.deployment?.status === "running";
      return busy ? 3000 : false;
    },
  });
  const version = useQuery({
    queryKey: ["version-number", project.id, versionId],
    queryFn: () => fetchVersion(api, project.id, versionId),
  });
  if (summary.isPending || version.isPending) {
    return <StatusCard busy title="Loading Sandbox" body="Checking the sandbox…" />;
  }
  if (summary.isError || version.isError) {
    return (
      <StatusCard title="We couldn't open Sandbox" body="Please try again.">
        <Button onClick={() => void summary.refetch()}>Try again</Button>
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions/${versionId}/terraform`}>Back to Terraform</Link>
        </Button>
      </StatusCard>
    );
  }
  return (
    <SandboxView
      me={me}
      onSignOut={onSignOut}
      project={project}
      versionId={versionId}
      versionNumber={version.data.number}
      summary={summary.data}
    />
  );
}

/** Sandbox stage (Stitch "Sandbox Stage" screens: plan review, apply, progress, drift, teardown). */
export function SandboxPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectLoader>
      {(project) => <SandboxLoader me={me} onSignOut={onSignOut} project={project} />}
    </ProjectLoader>
  );
}
