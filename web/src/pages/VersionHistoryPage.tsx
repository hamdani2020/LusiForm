import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ArrowLeftRight, ArrowRight, Loader2, Lock } from "lucide-react";
import { Link } from "react-router";

import { compareVersions, listVersions, type FieldChange, type VersionSummary } from "@/api/versions";
import type { Me } from "@/api/me";
import { useAuth } from "@/auth/context";
import { ProjectGate } from "@/components/ProjectGate";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/input";
import { formatValue } from "@/lib/format";
import { LABELS } from "@/lib/intakeSchema";
import { formatUtc } from "@/lib/time";

type Op = "~" | "+" | "−";

function opOf(change: FieldChange): Op {
  if (change.old === null || change.old === undefined) return "+";
  if (change.new === null || change.new === undefined) return "−";
  return "~";
}

const OP_LABEL: Record<Op, string> = { "~": "Changed", "+": "Added", "−": "Removed" };

function DiffTable({
  caption,
  rows,
  nameOf,
  base,
  target,
}: {
  caption: string;
  rows: FieldChange[];
  nameOf: (field: string) => string;
  base: string;
  target: string;
}) {
  return (
    <div className="overflow-hidden rounded-lg border bg-card">
      <h3 className="border-b bg-secondary/50 px-5 py-3 text-sm font-semibold text-navy">
        {caption}
      </h3>
      {rows.length === 0 ? (
        <p className="p-5 text-sm text-muted-foreground">No differences.</p>
      ) : (
        <table className="w-full text-left text-sm">
          <caption className="sr-only">{caption} that differ</caption>
          <thead className="border-b text-xs text-muted-foreground">
            <tr>
              <th scope="col" className="w-24 px-5 py-2.5 font-medium">
                Change
              </th>
              <th scope="col" className="px-5 py-2.5 font-medium">
                Field
              </th>
              <th scope="col" className="px-5 py-2.5 font-medium">
                {base}
              </th>
              <th scope="col" className="px-5 py-2.5 font-medium">
                {target}
              </th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {rows.map((row) => {
              const op = opOf(row);
              return (
                <tr key={row.field}>
                  <td className="px-5 py-3">
                    <span className="font-mono text-xs text-navy" aria-hidden="true">
                      {op}
                    </span>
                    <span className="sr-only">{OP_LABEL[op]}</span>
                  </td>
                  <td className="px-5 py-3 font-medium text-navy">{nameOf(row.field)}</td>
                  <td className="px-5 py-3 font-mono text-xs break-words text-muted-foreground">
                    {formatValue(row.old)}
                  </td>
                  <td className="px-5 py-3 font-mono text-xs break-words text-navy">
                    {formatValue(row.new)}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}

function ComparePanel({ projectId, versions }: { projectId: string; versions: VersionSummary[] }) {
  const { api } = useAuth();
  // Newest first: the default compares the previous version with the newest.
  const [base, setBase] = useState(versions[1]?.id ?? "");
  const [target, setTarget] = useState(versions[0]?.id ?? "");
  const ready = base !== "" && target !== "" && base !== target;

  const diff = useQuery({
    queryKey: ["compare", projectId, base, target],
    queryFn: () => compareVersions(api, projectId, base, target),
    enabled: ready,
  });

  if (versions.length < 2) {
    return (
      <p className="rounded-lg border bg-card p-5 text-sm text-muted-foreground">
        Comparing needs at least two versions. Create another version to compare.
      </p>
    );
  }

  const label = (v: VersionSummary) => `${v.label} (${formatUtc(v.created_at).split(",")[0]})`;
  const options = versions.map((v) => (
    <option key={v.id} value={v.id}>
      {label(v)}
    </option>
  ));
  const baseLabel = versions.find((v) => v.id === base)?.label ?? "Base";
  const targetLabel = versions.find((v) => v.id === target)?.label ?? "Target";
  const total = diff.data ? diff.data.intake.length + diff.data.parameters.length : 0;
  const count = (op: Op) =>
    diff.data ? [...diff.data.intake, ...diff.data.parameters].filter((c) => opOf(c) === op).length : 0;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor="compare-base" className="text-xs font-medium text-muted-foreground">
            Base
          </label>
          <Select
            id="compare-base"
            className="w-52"
            value={base}
            onChange={(e) => setBase(e.target.value)}
          >
            {options}
          </Select>
        </div>
        <ArrowRight className="mb-2.5 size-4 text-muted-foreground" aria-hidden="true" />
        <div className="flex flex-col gap-1">
          <label htmlFor="compare-target" className="text-xs font-medium text-muted-foreground">
            Target
          </label>
          <Select
            id="compare-target"
            className="w-52"
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          >
            {options}
          </Select>
        </div>
        <Button
          variant="outline"
          size="sm"
          className="mb-0.5"
          onClick={() => {
            setBase(target);
            setTarget(base);
          }}
        >
          <ArrowLeftRight className="size-4" aria-hidden="true" />
          Swap
        </Button>
      </div>

      {!ready ? (
        <p role="status" className="text-sm text-muted-foreground">
          Choose two different versions to compare.
        </p>
      ) : null}
      {ready && diff.isPending ? (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          Comparing…
        </p>
      ) : null}
      {ready && diff.isError ? (
        <p role="alert" className="text-sm text-destructive">
          The versions could not be compared. Please try again.
        </p>
      ) : null}

      {ready && diff.data ? (
        <>
          <p role="status" className="text-sm text-navy" data-testid="diff-summary">
            {total === 0
              ? `${baseLabel} and ${targetLabel} have the same intake and parameters.`
              : `${count("~")} changed, ${count("+")} added, ${count("−")} removed.`}
          </p>
          <DiffTable
            caption="Intake"
            rows={diff.data.intake}
            nameOf={(f) => LABELS[f as keyof typeof LABELS] ?? f}
            base={baseLabel}
            target={targetLabel}
          />
          <DiffTable
            caption="Parameters"
            rows={diff.data.parameters}
            nameOf={(f) => f}
            base={baseLabel}
            target={targetLabel}
          />
        </>
      ) : null}
    </div>
  );
}

function History({ projectId }: { projectId: string }) {
  const { api } = useAuth();
  const query = useQuery({
    queryKey: ["versions", projectId],
    queryFn: () => listVersions(api, projectId),
  });
  const versions = query.data ?? [];
  const labelById = new Map(versions.map((v) => [v.id, v.label]));

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-8">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-tight text-navy">Version history</h1>
            <span className="flex items-center gap-1 rounded-full border bg-secondary px-2.5 py-0.5 text-xs font-medium text-muted-foreground">
              <Lock className="size-3" aria-hidden="true" />
              Append-only and immutable
            </span>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            Each version is immutable. Editing the intake or the parameters creates a new version.
          </p>
        </div>
        <Button asChild variant="outline">
          <Link to={`/projects/${projectId}/intake`}>
            <ArrowLeft className="size-4" aria-hidden="true" />
            Back to intake
          </Link>
        </Button>
      </div>

      {query.isPending ? (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          Loading versions…
        </p>
      ) : null}
      {query.isError ? (
        <div role="alert" className="rounded-lg border bg-card p-6">
          <h2 className="text-base font-semibold text-navy">We couldn't load the versions</h2>
          <Button className="mt-3" variant="outline" onClick={() => void query.refetch()}>
            Try again
          </Button>
        </div>
      ) : null}

      {query.isSuccess && versions.length === 0 ? (
        <section
          aria-label="No versions"
          className="rounded-lg border bg-card p-8 text-center text-sm text-muted-foreground"
        >
          <p className="mb-3 font-medium text-navy">No versions yet.</p>
          <p className="mb-4">Complete the intake and choose "Create version and continue".</p>
          <Button asChild>
            <Link to={`/projects/${projectId}/intake`}>Go to intake</Link>
          </Button>
        </section>
      ) : null}

      {query.isSuccess && versions.length > 0 ? (
        <>
          <section aria-labelledby="versions-heading" className="flex flex-col gap-3">
            <div className="flex items-baseline justify-between">
              <h2 id="versions-heading" className="text-base font-semibold text-navy">
                Project versions
              </h2>
              <span className="text-xs text-muted-foreground">
                Newest first · {versions.length} {versions.length === 1 ? "version" : "versions"}
              </span>
            </div>
            <div className="overflow-hidden rounded-lg border bg-card">
              <table className="w-full text-left text-sm">
                <caption className="sr-only">Project versions, newest first</caption>
                <thead className="border-b bg-secondary/50 text-xs text-muted-foreground">
                  <tr>
                    <th scope="col" className="px-5 py-3 font-medium">
                      Version
                    </th>
                    <th scope="col" className="px-5 py-3 font-medium">
                      Status
                    </th>
                    <th scope="col" className="px-5 py-3 font-medium">
                      Created by
                    </th>
                    <th scope="col" className="px-5 py-3 font-medium">
                      Created
                    </th>
                    <th scope="col" className="px-5 py-3 font-medium">
                      Template
                    </th>
                    <th scope="col" className="px-5 py-3 text-right font-medium">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {versions.map((v, i) => (
                    <tr key={v.id} className="hover:bg-secondary/40">
                      <td className="px-5 py-3.5">
                        <span className="rounded bg-secondary px-1.5 py-0.5 font-mono text-xs font-medium text-navy">
                          {v.label}
                        </span>
                        {i === 0 ? (
                          <span className="ml-2 text-xs text-muted-foreground">Latest</span>
                        ) : null}
                        {v.source_version_id ? (
                          <span className="mt-1 block text-xs text-muted-foreground">
                            Edited from {labelById.get(v.source_version_id) ?? "an earlier version"}
                          </span>
                        ) : null}
                      </td>
                      <td className="px-5 py-3.5">
                        <StatusBadge status={v.status} />
                      </td>
                      <td className="px-5 py-3.5">{v.created_by_name ?? "Unknown user"}</td>
                      <td className="px-5 py-3.5 text-xs text-muted-foreground">
                        {formatUtc(v.created_at)}
                      </td>
                      <td className="px-5 py-3.5 font-mono text-xs text-muted-foreground">
                        {v.template_version}
                      </td>
                      <td className="px-5 py-3.5 text-right">
                        <Button asChild variant="outline" size="sm">
                          <Link
                            to={`/projects/${projectId}/versions/${v.id}`}
                            aria-label={`Open ${v.label}`}
                          >
                            Open
                          </Link>
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section aria-labelledby="compare-heading" className="flex flex-col gap-3">
            <div>
              <h2 id="compare-heading" className="text-base font-semibold text-navy">
                Compare versions
              </h2>
              <p className="text-sm text-muted-foreground">
                Pick two versions to see which intake answers and parameters differ.
              </p>
            </div>
            <ComparePanel projectId={projectId} versions={versions} />
          </section>
        </>
      ) : null}
    </div>
  );
}

/** Version history and compare (Stitch "Project - Version History & Compare"). */
export function VersionHistoryPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectGate me={me} onSignOut={onSignOut} stage={0}>
      {(_project, projectId) => <History projectId={projectId} />}
    </ProjectGate>
  );
}
