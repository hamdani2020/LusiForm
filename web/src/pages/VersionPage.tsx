import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Loader2, Lock } from "lucide-react";
import { Link, useParams } from "react-router";

import { ApiError } from "@/api/client";
import type { Me } from "@/api/me";
import { fetchVersion } from "@/api/versions";
import { useAuth } from "@/auth/context";
import { ProjectGate } from "@/components/ProjectGate";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { formatValue } from "@/lib/format";
import { LABELS } from "@/lib/intakeSchema";
import { formatUtc } from "@/lib/time";

function Stored({ projectId }: { projectId: string }) {
  const { versionId = "" } = useParams();
  const { api } = useAuth();
  const query = useQuery({
    queryKey: ["version", projectId, versionId],
    queryFn: () => fetchVersion(api, projectId, versionId),
  });

  const back = (
    <Button asChild variant="outline">
      <Link to={`/projects/${projectId}/versions`}>
        <ArrowLeft className="size-4" aria-hidden="true" />
        Version history
      </Link>
    </Button>
  );

  if (query.isPending) {
    return (
      <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" aria-hidden="true" />
        Loading version…
      </p>
    );
  }
  if (query.isError) {
    const notFound = query.error instanceof ApiError && query.error.status === 404;
    return (
      <div role="alert" className="mx-auto max-w-3xl rounded-lg border bg-card p-6">
        <h1 className="text-base font-semibold text-navy">
          {notFound ? "Version not found" : "We couldn't load this version"}
        </h1>
        <div className="mt-3 flex gap-2">
          {notFound ? null : <Button onClick={() => void query.refetch()}>Try again</Button>}
          {back}
        </div>
      </div>
    );
  }

  const v = query.data;
  const intakeKeys = Object.keys(v.intake).sort(
    (a, b) => Object.keys(LABELS).indexOf(a) - Object.keys(LABELS).indexOf(b),
  );
  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-tight text-navy">Version {v.label}</h1>
            <StatusBadge status={v.status} />
          </div>
          <p className="mt-1 flex items-center gap-1.5 text-sm text-muted-foreground">
            <Lock className="size-3.5" aria-hidden="true" />
            Stored exactly as created. It cannot be changed; edits create a new version.
          </p>
        </div>
        {back}
      </div>

      <dl className="grid grid-cols-2 gap-4 rounded-lg border bg-card p-5 text-sm md:grid-cols-4">
        <div>
          <dt className="text-xs text-muted-foreground">Created by</dt>
          <dd className="font-medium text-navy">{v.created_by_name ?? "Unknown user"}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Created</dt>
          <dd className="font-medium text-navy">{formatUtc(v.created_at)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Template</dt>
          <dd className="font-mono font-medium text-navy">{v.template_version}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Source</dt>
          <dd className="font-medium text-navy">
            {v.source_version_id ? "Edited parameters" : "Cut from intake"}
          </dd>
        </div>
      </dl>

      <section aria-labelledby="stored-intake" className="rounded-lg border bg-card">
        <h2 id="stored-intake" className="border-b px-5 py-3 text-sm font-semibold text-navy">
          Intake
        </h2>
        <dl className="divide-y text-sm">
          {intakeKeys.map((key) => (
            <div key={key} className="grid grid-cols-3 gap-4 px-5 py-3">
              <dt className="text-muted-foreground">{LABELS[key as keyof typeof LABELS] ?? key}</dt>
              <dd className="col-span-2 break-words whitespace-pre-wrap text-navy">
                {formatValue(v.intake[key])}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      <section aria-labelledby="stored-params" className="rounded-lg border bg-card">
        <h2 id="stored-params" className="border-b px-5 py-3 text-sm font-semibold text-navy">
          Parameters
        </h2>
        <dl className="divide-y text-sm">
          {Object.entries(v.parameters).flatMap(([group, values]) =>
            Object.entries(values).map(([name, value]) => (
              <div key={`${group}.${name}`} className="grid grid-cols-3 gap-4 px-5 py-3">
                <dt className="font-mono text-xs text-muted-foreground">
                  {group}.{name}
                </dt>
                <dd className="col-span-2 font-mono text-xs text-navy">{formatValue(value)}</dd>
              </div>
            )),
          )}
        </dl>
      </section>
    </div>
  );
}

/** One version, read-only, exactly as stored. */
export function VersionPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectGate me={me} onSignOut={onSignOut} stage={0}>
      {(_project, projectId) => <Stored projectId={projectId} />}
    </ProjectGate>
  );
}
