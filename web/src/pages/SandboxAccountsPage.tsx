import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CircleCheck, CircleX, Copy, Loader2, RefreshCw, ShieldCheck } from "lucide-react";
import { Link } from "react-router";

import { ApiError, REAUTH_REQUIRED } from "@/api/client";
import type { Me } from "@/api/me";
import {
  connectAccount,
  fetchAccount,
  fetchLiveResources,
  fetchSetup,
  maskAccount,
  setApprovalPolicy,
  verifyAccount,
  type Account,
  type ApprovalPolicy,
  type Role,
  type Setup,
} from "@/api/sandbox";
import { useAuth } from "@/auth/context";
import { AppShell } from "@/components/AppShell";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { REGIONS } from "@/content/regions";
import { formatUtc, timeAgo } from "@/lib/time";

function message(err: unknown): string {
  if (err instanceof ApiError && (err.code || [409, 422, 503].includes(err.status))) {
    return err.message;
  }
  return "That did not work. Please try again.";
}

function CopyJson({ value, label }: { value: unknown; label: string }) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return (
    <Button
      variant="outline"
      size="sm"
      aria-label={label}
      onClick={() => void navigator.clipboard?.writeText(text)}
    >
      <Copy className="size-4" aria-hidden="true" />
      Copy
    </Button>
  );
}

function RoleStatus({ label, status }: { label: string; status: Account["status"] }) {
  const Icon = status === "verified" ? CircleCheck : status === "failed" ? CircleX : Loader2;
  return (
    <li className="flex items-center gap-2 text-sm text-navy">
      <Icon
        aria-hidden="true"
        className={`size-4 ${status === "verified" ? "text-success" : status === "failed" ? "text-destructive" : "animate-spin text-muted-foreground"}`}
      />
      {label}: {status === "verified" ? "Verified" : status === "failed" ? "Failed" : "Checking"}
    </li>
  );
}

function ConnectForm() {
  const { api } = useAuth();
  const queryClient = useQueryClient();
  const [accountId, setAccountId] = useState("");
  const [name, setName] = useState("");
  const [region, setRegion] = useState("us-east-1");
  const connect = useMutation({
    mutationFn: () => connectAccount(api, { aws_account_id: accountId.trim(), name: name.trim(), region }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["sandbox-account"] }),
  });
  return (
    <form
      aria-labelledby="connect-heading"
      className="flex max-w-xl flex-col gap-4 rounded-lg border bg-card p-5"
      onSubmit={(e) => {
        e.preventDefault();
        connect.mutate();
      }}
    >
      <div>
        <h2 id="connect-heading" className="text-base font-semibold text-navy">
          Connect your sandbox account
        </h2>
        <p className="text-xs text-muted-foreground">
          Each partner connects one sandbox AWS account. Lusiform deploys only there.
        </p>
      </div>
      <label className="flex flex-col gap-1 text-sm text-navy">
        Name
        <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="partner-sandbox-01" />
      </label>
      <label className="flex flex-col gap-1 text-sm text-navy">
        AWS account ID
        <Input
          value={accountId}
          onChange={(e) => setAccountId(e.target.value)}
          inputMode="numeric"
          maxLength={12}
        />
      </label>
      <label className="flex flex-col gap-1 text-sm text-navy">
        Region
        <select
          className="h-9 rounded-md border bg-background px-3 text-sm"
          value={region}
          onChange={(e) => setRegion(e.target.value)}
        >
          {REGIONS.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
      </label>
      {connect.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {message(connect.error)}
        </p>
      ) : null}
      <div>
        <Button type="submit" disabled={connect.isPending || accountId.trim().length !== 12 || name.trim().length < 2}>
          Connect account
        </Button>
      </div>
    </form>
  );
}

function RoleBlock({ title, role }: { title: string; role: Role }) {
  return (
    <div className="flex flex-col gap-3">
      <h3 className="text-sm font-semibold text-navy">
        {title}: <span className="font-mono">{role.name}</span>
      </h3>
      <div>
        <div className="mb-1 flex items-center justify-between">
          <p className="text-xs font-medium text-muted-foreground">Trust policy (AssumeRole)</p>
          <CopyJson value={role.trust_policy} label={`Copy ${title} trust policy`} />
        </div>
        <pre className="max-h-60 overflow-auto rounded-md border bg-secondary/40 p-3 font-mono text-xs">
          {JSON.stringify(role.trust_policy, null, 2)}
        </pre>
      </div>
      {role.permission_policies.map((p) => (
        <div key={p.name}>
          <div className="mb-1 flex items-center justify-between">
            <p className="text-xs font-medium text-muted-foreground">Permissions policy: {p.name}</p>
            <CopyJson value={p.policy} label={`Copy ${title} policy ${p.name}`} />
          </div>
          <pre className="max-h-60 overflow-auto rounded-md border bg-secondary/40 p-3 font-mono text-xs">
            {JSON.stringify(p.policy, null, 2)}
          </pre>
        </div>
      ))}
    </div>
  );
}

/**
 * The one-time setup view. It holds the external id, so it is fetched only on request, kept in
 * component state, never cached by the query client, and needs a sign-in within five minutes.
 */
function SetupPolicies() {
  const { api, reauthenticate } = useAuth();
  const [setup, setSetup] = useState<Setup | null>(null);
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const show = useMutation({
    mutationFn: () => fetchSetup(api),
    onSuccess: (data) => {
      setNeedsSignIn(false);
      setSetup(data);
    },
    onError: (err) => setNeedsSignIn(err instanceof ApiError && err.code === REAUTH_REQUIRED),
  });
  return (
    <section aria-labelledby="setup-heading" className="rounded-lg border bg-card p-5">
      <h2 id="setup-heading" className="text-base font-semibold text-navy">
        Setup policies
      </h2>
      <p className="text-xs text-muted-foreground">
        Two roles in your sandbox account: a read-only plan role and an apply role limited to the
        resource types the startup template creates.
      </p>
      {setup ? (
        <div className="mt-4 flex flex-col gap-6">
          <p className="rounded-md border border-primary/30 bg-accent px-3 py-2 text-xs text-navy">
            The trust policies below contain your external ID. It is shown here and is never logged.
            Close this page when you have created the roles.
          </p>
          <RoleBlock title="Plan role" role={setup.plan_role} />
          <RoleBlock title="Apply role" role={setup.apply_role} />
          <div>
            <div className="mb-1 flex items-center justify-between">
              <p className="text-xs font-medium text-muted-foreground">The same two roles as Terraform</p>
              <CopyJson value={setup.terraform} label="Copy Terraform" />
            </div>
            <pre className="max-h-72 overflow-auto rounded-md border bg-secondary/40 p-3 font-mono text-xs">
              {setup.terraform}
            </pre>
          </div>
          <div>
            <Button variant="outline" onClick={() => setSetup(null)}>
              Hide setup details
            </Button>
          </div>
        </div>
      ) : (
        <div className="mt-4 flex flex-col gap-3">
          {needsSignIn ? (
            <p role="alert" className="text-sm text-navy">
              To show the external ID, sign in again.{" "}
              <button type="button" className="text-primary underline" onClick={reauthenticate}>
                Sign in again
              </button>
            </p>
          ) : show.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {message(show.error)}
            </p>
          ) : null}
          <div>
            <Button variant="outline" disabled={show.isPending} onClick={() => show.mutate()}>
              View setup policies
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}

const POLICY_OPTIONS: { value: ApprovalPolicy; title: string; detail: string }[] = [
  {
    value: "any_consultant",
    title: "Any consultant can approve plans and teardowns",
    detail: "Any consultant of your partner may approve a plan or a teardown plan.",
  },
  {
    value: "partner_admin",
    title: "Only partner admins can approve plans and teardowns",
    detail: "A partner admin must approve every plan and every teardown plan.",
  },
];

function ApprovalPolicyForm({ account }: { account: Account }) {
  const { api } = useAuth();
  const queryClient = useQueryClient();
  const [value, setValue] = useState<ApprovalPolicy>(account.approval_policy);
  const save = useMutation({
    mutationFn: () => setApprovalPolicy(api, value),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["sandbox-account"] }),
  });
  return (
    <section aria-labelledby="policy-heading" className="rounded-lg border bg-card p-5">
      <h2 id="policy-heading" className="text-base font-semibold text-navy">
        Approval policy
      </h2>
      <p className="text-xs text-muted-foreground">
        Who may approve a sandbox plan or a teardown plan.
      </p>
      <div className="mt-3 flex flex-col gap-3" role="radiogroup" aria-labelledby="policy-heading">
        {POLICY_OPTIONS.map((o) => (
          <label key={o.value} className="flex items-start gap-2 text-sm text-navy">
            <input
              type="radio"
              name="approval-policy"
              className="mt-1"
              checked={value === o.value}
              onChange={() => setValue(o.value)}
            />
            <span>
              {o.title}
              <span className="block text-xs text-muted-foreground">{o.detail}</span>
            </span>
          </label>
        ))}
      </div>
      {save.isError ? (
        <p role="alert" className="mt-2 text-sm text-destructive">
          {message(save.error)}
        </p>
      ) : null}
      <div className="mt-4 flex items-center gap-3">
        <Button disabled={save.isPending || value === account.approval_policy} onClick={() => save.mutate()}>
          Save policy
        </Button>
        <span className="text-xs text-muted-foreground">
          Changes are recorded in the audit log and apply to future approvals.
        </span>
      </div>
    </section>
  );
}

function LiveResources() {
  const { api } = useAuth();
  const live = useQuery({ queryKey: ["sandbox-live"], queryFn: () => fetchLiveResources(api) });
  return (
    <section aria-labelledby="live-heading" className="rounded-lg border bg-card">
      <div className="border-b px-5 py-3">
        <h2 id="live-heading" className="text-base font-semibold text-navy">
          Live sandbox resources (daily report)
        </h2>
        <p className="text-xs text-muted-foreground">
          {live.data?.generated_at
            ? `Reported ${timeAgo(live.data.generated_at)}.`
            : "No report yet. It runs once a day."}
        </p>
      </div>
      {live.data && live.data.live.length > 0 ? (
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-muted-foreground">
              <th className="px-5 py-2 font-medium">Project</th>
              <th className="px-5 py-2 font-medium">Version</th>
              <th className="px-5 py-2 font-medium">Resources</th>
              <th className="px-5 py-2 font-medium">Last applied</th>
            </tr>
          </thead>
          <tbody>
            {live.data.live.map((r) => (
              <tr key={`${r.project_id}-${r.version_number}`} className="border-t">
                <td className="px-5 py-2 text-navy">{r.project_name}</td>
                <td className="px-5 py-2 text-navy">v{r.version_number}</td>
                <td className="px-5 py-2 text-navy">{r.resources.added ?? 0}</td>
                <td className="px-5 py-2 text-navy">{r.applied_at ? formatUtc(r.applied_at) : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="px-5 py-4 text-sm text-muted-foreground">Nothing is deployed in the sandbox.</p>
      )}
      <p className="flex items-center gap-2 border-t px-5 py-3 text-xs text-navy">
        <ShieldCheck className="size-4 text-primary" aria-hidden="true" />
        Nothing is destroyed automatically. Teardown always needs its own plan and approval.
      </p>
    </section>
  );
}

function AccountView({ account }: { account: Account }) {
  const { api } = useAuth();
  const queryClient = useQueryClient();
  const verify = useMutation({
    mutationFn: () => verifyAccount(api),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["sandbox-account"] }),
  });
  return (
    <>
      <section aria-labelledby="account-heading" className="rounded-lg border bg-card p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 id="account-heading" className="text-base font-semibold text-navy">
              {account.name}
            </h2>
            <p className="text-xs text-muted-foreground">
              {account.status === "verified"
                ? `Verified${account.verified_at ? ` ${timeAgo(account.verified_at)}` : ""}`
                : account.status === "failed"
                  ? `Not verified: ${account.failure_reason ?? "a role could not be assumed"}`
                  : "Checking the roles"}
            </p>
          </div>
          <Button variant="outline" disabled={verify.isPending} onClick={() => verify.mutate()}>
            <RefreshCw className="size-4" aria-hidden="true" />
            Verify trust
          </Button>
        </div>
        <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-3 text-sm">
          <div>
            <dt className="text-xs text-muted-foreground">AWS account</dt>
            <dd className="font-mono text-navy">{maskAccount(account.aws_account_id)}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Region</dt>
            <dd className="text-navy">{account.region}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Plan role</dt>
            <dd className="font-mono text-xs break-all text-navy">{account.plan_role_arn}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">Apply role</dt>
            <dd className="font-mono text-xs break-all text-navy">{account.apply_role_arn}</dd>
          </div>
        </dl>
        <ul aria-label="Trust status" className="mt-4 flex flex-col gap-1">
          <RoleStatus label="Plan role" status={account.plan_role_status} />
          <RoleStatus label="Apply role" status={account.apply_role_status} />
        </ul>
        {verify.isError ? (
          <p role="alert" className="mt-2 text-sm text-destructive">
            {message(verify.error)}
          </p>
        ) : null}
      </section>
      <SetupPolicies />
      <ApprovalPolicyForm account={account} />
      <LiveResources />
    </>
  );
}

function Body() {
  const { api } = useAuth();
  const account = useQuery({
    queryKey: ["sandbox-account"],
    queryFn: () => fetchAccount(api),
    refetchInterval: (q) => (q.state.data?.status === "pending" ? 3000 : false),
  });
  let content: ReactNode;
  if (account.isPending) content = <p className="text-sm text-muted-foreground">Loading…</p>;
  else if (account.isError) {
    content = (
      <StatusCard title="We couldn't load the sandbox account" body="Please try again.">
        <Button onClick={() => void account.refetch()}>Try again</Button>
      </StatusCard>
    );
  } else if (!account.data) content = <ConnectForm />;
  else content = <AccountView account={account.data} />;
  return <div className="mx-auto flex w-full max-w-4xl flex-col gap-6">{content}</div>;
}

/** Admin: Sandbox Accounts (Stitch "Admin - Sandbox Accounts"). Partner admins only. */
export function SandboxAccountsPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  const allowed = me.roles.includes("partner_admin");
  return (
    <AppShell me={me} onSignOut={onSignOut} page="Sandbox account">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight text-navy">Sandbox account</h1>
        <p className="mt-1 text-sm text-muted-foreground">
          Each partner connects one sandbox AWS account. Lusiform deploys only there, and only after
          a named approval of the exact plan.
        </p>
      </header>
      {allowed ? (
        <Body />
      ) : (
        <p className="text-sm text-muted-foreground">
          Only partner admins manage the sandbox account. <Link className="text-primary hover:underline" to="/">Back to projects</Link>
        </p>
      )}
    </AppShell>
  );
}
