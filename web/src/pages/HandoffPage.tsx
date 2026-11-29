import { useQuery, useMutation } from "@tanstack/react-query";
import {
  Ban,
  CircleCheck,
  Clock,
  Download,
  FileJson,
  FolderArchive,
  Image,
  Loader2,
  Table2,
} from "lucide-react";
import { Link, useParams } from "react-router";

import { ApiError } from "@/api/client";
import { fetchEstimateCsv } from "@/api/estimate";
import type { Me } from "@/api/me";
import type { Project } from "@/api/projects";
import {
  fetchHandoff,
  fetchReport,
  requestDownload,
  type ContentItem,
  type Handoff,
} from "@/api/terraform";
import { useAuth } from "@/auth/context";
import { ProjectLoader } from "@/components/ProjectGate";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { bytes } from "@/lib/bytes";
import { saveText, startDownload } from "@/lib/download";
import { usd } from "@/lib/money";
import { cn } from "@/lib/utils";

const ICONS: Record<ContentItem["id"], typeof FolderArchive> = {
  terraform_package: FolderArchive,
  validation_report: FileJson,
  estimate_csv: Table2,
  diagram: Image,
};

function problem(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role cannot download the package.";
    if ([409, 422, 503].includes(err.status)) return err.message;
  }
  return "The download could not be started.";
}

type Tone = "good" | "bad" | "wait";

function SummaryRow({ tone, title, detail }: { tone: Tone; title: string; detail: string }) {
  const Icon = tone === "good" ? CircleCheck : tone === "bad" ? Ban : Clock;
  return (
    <li className="flex items-start gap-3">
      <Icon
        aria-hidden="true"
        className={cn(
          "mt-0.5 size-5 shrink-0",
          tone === "good" && "text-success",
          tone === "bad" && "text-destructive",
          tone === "wait" && "text-muted-foreground",
        )}
      />
      <div>
        <p className="text-sm font-medium text-navy">{title}</p>
        <p className="text-xs text-muted-foreground">{detail}</p>
      </div>
    </li>
  );
}

function gateRow(h: Handoff) {
  switch (h.gate.state) {
    case "passed":
      return <SummaryRow tone="good" title="Validation gate: Passed" detail="All four checks passed with no high-severity findings." />;
    case "failed":
      return (
        <SummaryRow
          tone="bad"
          title="Validation gate: Failed"
          detail={h.gate.reasons[0] ?? "Export is blocked."}
        />
      );
    case "running":
      return <SummaryRow tone="wait" title="Validation gate: Running" detail="Not available yet. Validation has not finished." />;
    default:
      return <SummaryRow tone="wait" title="Validation gate: Not available yet" detail="Validation has not started." />;
  }
}

function HandoffView({
  me,
  onSignOut,
  project,
  versionId,
  handoff,
}: {
  me: Me;
  onSignOut: () => void;
  project: Project;
  versionId: string;
  handoff: Handoff;
}) {
  const { api } = useAuth();
  const isConsultant = me.roles.includes("consultant");
  const link = useMutation({
    mutationFn: (kind: "base" | "full") =>
      requestDownload(api, project.id, versionId, kind, handoff.estimate?.id),
    onSuccess: (d) => startDownload(d.url),
  });
  const file = useMutation({
    mutationFn: async (id: ContentItem["id"]) => {
      if (id === "validation_report") {
        saveText(`validation-report-v${handoff.version_number}.json`, await fetchReport(api, project.id, versionId), "application/json");
      } else if (id === "estimate_csv") {
        saveText(`estimate-v${handoff.version_number}.csv`, await fetchEstimateCsv(api, project.id, versionId), "text/csv;charset=utf-8");
      }
    },
  });

  const blocked = handoff.package_state === "blocked";
  const fullReady = handoff.can_download && handoff.estimate !== null;
  const fullWhy = !handoff.can_download
    ? blocked
      ? "Blocked until validation and the diagram parity check pass."
      : "The package is being prepared."
    : handoff.estimate === null
      ? "Create an estimate to include it in the full package."
      : undefined;

  const download = (item: ContentItem) => {
    if (item.id === "terraform_package") return link.mutate("base");
    if (item.id === "validation_report" || item.id === "estimate_csv") return file.mutate(item.id);
  };
  // The diagram's own download arrives with the diagram stage; until then it is listed as unavailable.
  const downloadable = (item: ContentItem) =>
    item.available && isConsultant && item.id !== "diagram";

  const footer = (
    <>
      <p className="text-sm text-muted-foreground">
        {handoff.package_state === "ready"
          ? "The package is ready to download."
          : blocked
            ? "The package is blocked."
            : "The package is being prepared."}
      </p>
      <div className="flex items-center gap-3">
        {link.isError ? (
          <span role="alert" className="text-xs text-destructive">
            {problem(link.error)}
          </span>
        ) : null}
        {isConsultant ? (
          <Button disabled={!fullReady || link.isPending} title={fullWhy} onClick={() => link.mutate("full")}>
            {link.isPending ? (
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            ) : (
              <Download className="size-4" aria-hidden="true" />
            )}
            Download full package (.zip)
          </Button>
        ) : null}
      </div>
    </>
  );

  return (
    <ProjectWorkspace
      me={me}
      onSignOut={onSignOut}
      project={project}
      stage={8}
      versionId={versionId}
      blockedStages={handoff.gate.state === "failed" ? [6] : []}
      footer={footer}
    >
      <div className="mx-auto flex max-w-6xl flex-col gap-6">
        <header>
          <p className="text-[11px] font-semibold tracking-widest text-primary uppercase">
            Stage 8 of 8: Handoff
          </p>
          <h1 className="text-2xl font-semibold tracking-tight text-navy">Stage 8 of 8: Handoff</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            Package for version v{handoff.version_number}. Download it from here.
          </p>
        </header>

        {!isConsultant ? (
          <p className="rounded-lg border bg-card px-4 py-3 text-sm text-muted-foreground">
            Only consultants can download the package. You can read the summary.
          </p>
        ) : null}

        <div className="grid gap-6 lg:grid-cols-[3fr_2fr]">
          <section aria-labelledby="contents-heading" className="rounded-lg border bg-card">
            <div className="flex items-center justify-between border-b px-5 py-3">
              <h2 id="contents-heading" className="text-base font-semibold text-navy">
                Package contents
              </h2>
              <span className="text-xs text-muted-foreground">{handoff.contents.length} items</span>
            </div>
            <ul className="divide-y">
              {handoff.contents.map((item) => {
                const Icon = ICONS[item.id];
                return (
                  <li key={item.id} className="flex items-center justify-between gap-4 px-5 py-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <span className="flex size-9 shrink-0 items-center justify-center rounded-md bg-accent text-primary">
                        <Icon className="size-4" aria-hidden="true" />
                      </span>
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-navy">{item.name}</p>
                        <p className="text-xs text-muted-foreground">
                          {item.format.toUpperCase()}
                          {item.size_bytes !== null ? ` • ${bytes(item.size_bytes)}` : ""}
                          {!item.available && item.unavailable_reason
                            ? ` • Not available yet: ${item.unavailable_reason}`
                            : ""}
                        </p>
                      </div>
                    </div>
                    <Button
                      variant="outline"
                      size="sm"
                      aria-label={`Download ${item.name}`}
                      disabled={!downloadable(item) || link.isPending || file.isPending}
                      onClick={() => download(item)}
                    >
                      <Download className="size-4" aria-hidden="true" />
                      Download
                    </Button>
                  </li>
                );
              })}
            </ul>
            {file.isError ? (
              <p role="alert" className="border-t px-5 py-2 text-xs text-destructive">
                {problem(file.error)}
              </p>
            ) : null}
          </section>

          <section aria-labelledby="summary-heading" className="rounded-lg border bg-card p-5">
            <h2 id="summary-heading" className="mb-4 text-base font-semibold text-navy">
              Summary
            </h2>
            <ul className="flex flex-col gap-4">
              {gateRow(handoff)}
              {handoff.parity === "passed" ? (
                <SummaryRow tone="good" title="Diagram parity: Passed" detail="The diagram matches the Terraform resources." />
              ) : (
                <SummaryRow tone="wait" title="Diagram parity: Not available yet" detail="The parity check has not run." />
              )}
              {handoff.sandbox ? (
                <SummaryRow tone="good" title="Sandbox" detail={handoff.sandbox} />
              ) : (
                <SummaryRow tone="wait" title="Sandbox: Not available yet" detail="No sandbox deployment for this version." />
              )}
              {handoff.estimate ? (
                <SummaryRow
                  tone="good"
                  title={`Estimate: ${usd(handoff.estimate.monthly_total_usd)} per month, ${usd(handoff.estimate.annual_total_usd)} per year`}
                  detail={`Estimate ${handoff.estimate.number} of this version.`}
                />
              ) : (
                <SummaryRow tone="wait" title="Estimate: Not available yet" detail="No estimate has been created." />
              )}
            </ul>
            <p className="mt-5 border-t pt-3 text-xs text-muted-foreground">
              <Link
                className="text-primary hover:underline"
                to={`/projects/${project.id}/versions/${versionId}/terraform?tab=validation`}
              >
                See validation details
              </Link>
            </p>
          </section>
        </div>
      </div>
    </ProjectWorkspace>
  );
}

function HandoffLoader({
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
  const handoff = useQuery({
    queryKey: ["handoff", project.id, versionId],
    queryFn: () => fetchHandoff(api, project.id, versionId),
    refetchInterval: (q) => (q.state.data?.package_state === "preparing" ? 3000 : false),
  });
  if (handoff.isPending) {
    return <StatusCard busy title="Loading Handoff" body="Collecting the package…" />;
  }
  if (handoff.isError) {
    return (
      <StatusCard title="We couldn't open Handoff" body="Please try again.">
        <Button onClick={() => void handoff.refetch()}>Try again</Button>
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions/${versionId}/terraform`}>Back to Terraform</Link>
        </Button>
      </StatusCard>
    );
  }
  return (
    <HandoffView
      me={me}
      onSignOut={onSignOut}
      project={project}
      versionId={versionId}
      handoff={handoff.data}
    />
  );
}

/** Handoff stage (Stitch "Handoff Stage - Package Delivery"). */
export function HandoffPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectLoader>
      {(project) => <HandoffLoader me={me} onSignOut={onSignOut} project={project} />}
    </ProjectLoader>
  );
}
