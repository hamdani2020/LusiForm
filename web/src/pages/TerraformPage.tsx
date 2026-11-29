import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  ArrowRight,
  Ban,
  CircleAlert,
  CircleCheck,
  CircleX,
  Copy,
  Download,
  FileText,
  Folder,
  Info,
  Loader2,
  Lock,
  ShieldCheck,
} from "lucide-react";
import { Link, useParams, useSearchParams } from "react-router";

import { ApiError } from "@/api/client";
import { fetchGeneration, isActive } from "@/api/generation";
import type { Me } from "@/api/me";
import type { Project } from "@/api/projects";
import {
  SEVERITY_LABELS,
  TOOL_LABELS,
  fetchFileContent,
  fetchFiles,
  fetchFindings,
  fetchHandoff,
  fetchReport,
  fetchValidation,
  requestDownload,
  type FilesInfo,
  type Finding,
  type Severity,
  type Validation,
} from "@/api/terraform";
import { useAuth } from "@/auth/context";
import { ProjectLoader } from "@/components/ProjectGate";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { shortHash } from "@/lib/bytes";
import { saveText, startDownload } from "@/lib/download";
import { cn } from "@/lib/utils";

type Tab = "files" | "validation";

/** What a failed request says. The API's own text is safe to show for these statuses. */
function problem(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role cannot do this.";
    if ([409, 422, 503].includes(err.status)) return err.message;
  }
  return fallback;
}

// -- Files -----------------------------------------------------------------------------------

interface Tree {
  root: string[];
  folders: { name: string; files: string[] }[];
}

/** Groups the manifest's paths: files at the top, then one group per directory. */
function buildTree(paths: readonly string[]): Tree {
  const root: string[] = [];
  const byFolder = new Map<string, string[]>();
  for (const path of [...paths].sort()) {
    const slash = path.lastIndexOf("/");
    if (slash < 0) root.push(path);
    else byFolder.set(path.slice(0, slash), [...(byFolder.get(path.slice(0, slash)) ?? []), path]);
  }
  return {
    root,
    folders: [...byFolder].map(([name, files]) => ({ name, files })),
  };
}

function fileLink(path: string, line?: number | null): string {
  const query = new URLSearchParams({ file: path });
  if (line) query.set("line", String(line));
  return `?${query.toString()}`;
}

function FileViewer({
  projectId,
  versionId,
  path,
  line: lineParam,
  find,
}: {
  projectId: string;
  versionId: string;
  path: string;
  line: number | null;
  /** Text to look for: the first line containing it is shown, when no line is given. */
  find?: string | null;
}) {
  const { api } = useAuth();
  const content = useQuery({
    queryKey: ["file", projectId, versionId, path],
    queryFn: () => fetchFileContent(api, projectId, versionId, path),
    retry: false,
  });
  const [copied, setCopied] = useState(false);
  const found = useMemo(() => {
    if (lineParam || !find || !content.data) return null;
    const index = content.data.content.split("\n").findIndex((l) => l.includes(find));
    return index < 0 ? null : index + 1;
  }, [lineParam, find, content.data]);
  const line = lineParam ?? found;
  const target = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    target.current?.scrollIntoView?.({ block: "center" });
  }, [content.data, line]);

  const lines = useMemo(() => (content.data ? content.data.content.split("\n") : []), [content.data]);
  // A trailing newline ends the last line; it does not start another one.
  if (lines.length > 1 && lines[lines.length - 1] === "") lines.pop();

  return (
    <section
      aria-label={`File ${path}`}
      className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-lg border bg-slate-950 text-slate-100"
    >
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2">
        <div className="flex items-center gap-2 text-xs">
          <FileText className="size-4 text-slate-400" aria-hidden="true" />
          <span className="font-mono">{path}</span>
          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold tracking-wider text-slate-300">
            READ-ONLY
          </span>
        </div>
        <button
          type="button"
          disabled={!content.data}
          onClick={() => {
            if (!content.data) return;
            void navigator.clipboard?.writeText(content.data.content);
            setCopied(true);
            setTimeout(() => setCopied(false), 1800);
          }}
          className="flex items-center gap-1.5 rounded px-2 py-1 text-xs text-slate-300 hover:bg-slate-800 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50"
        >
          <Copy className="size-3.5" aria-hidden="true" />
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      {content.isPending ? (
        <p role="status" className="p-4 text-sm text-slate-400">
          Loading file…
        </p>
      ) : content.isError ? (
        <p role="alert" className="p-4 text-sm text-red-300">
          {content.error instanceof ApiError && content.error.status === 404
            ? "This file is not part of the project."
            : problem(content.error, "The file could not be loaded.")}
        </p>
      ) : (
        <div
          role="region"
          aria-label="File contents"
          tabIndex={0}
          className="max-h-[70vh] overflow-auto py-2 font-mono text-[13px] leading-5 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {lines.map((text, i) => {
            const n = i + 1;
            const hit = line === n;
            return (
              <div
                key={n}
                id={`L${n}`}
                ref={hit ? target : undefined}
                aria-current={hit ? "location" : undefined}
                className={cn("flex", hit && "bg-amber-400/20")}
              >
                <span
                  aria-hidden="true"
                  data-testid="line-number"
                  className="w-12 shrink-0 pr-3 text-right text-slate-500 select-none"
                >
                  {n}
                </span>
                <span className="pr-4 break-all whitespace-pre-wrap">{text || " "}</span>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

function FilesTab({
  projectId,
  versionId,
  info,
  selected,
  line,
  find,
}: {
  projectId: string;
  versionId: string;
  info: FilesInfo;
  selected: string;
  line: number | null;
  find: string | null;
}) {
  const tree = useMemo(() => buildTree(info.files.map((f) => f.path)), [info.files]);

  const item = (path: string, label: string) => (
    <li key={path}>
      <Link
        to={fileLink(path)}
        aria-label={path}
        aria-current={path === selected ? "true" : undefined}
        className={cn(
          "flex items-center gap-2 rounded px-2 py-1 font-mono text-xs hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
          path === selected ? "bg-accent font-medium text-primary" : "text-muted-foreground",
        )}
      >
        <FileText className="size-3.5 shrink-0" aria-hidden="true" />
        {label}
      </Link>
    </li>
  );

  return (
    <div className="flex flex-col gap-4">
      <p className="flex items-center gap-2 rounded-lg border bg-card px-4 py-3 text-sm text-muted-foreground">
        <Info className="size-4 shrink-0" aria-hidden="true" />
        Generated files are read-only. Change parameters in the Architecture stage and regenerate.
      </p>
      <div className="flex flex-col gap-4 lg:flex-row">
        <nav
          aria-label="Project files"
          className="w-full shrink-0 rounded-lg border bg-card lg:w-72"
        >
          <div className="flex items-center justify-between border-b px-4 py-2.5">
            <span className="text-sm font-semibold text-navy">Project files</span>
            <span className="text-xs text-muted-foreground">{info.files.length} files</span>
          </div>
          <div className="flex flex-col gap-3 p-2">
            <div>
              <p className="px-2 pb-1 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase">
                Root configuration
              </p>
              <ul>{tree.root.map((p) => item(p, p))}</ul>
            </div>
            {tree.folders.map((folder) => (
              <div key={folder.name}>
                <p className="flex items-center gap-1.5 px-2 pb-1 font-mono text-xs text-navy">
                  <Folder className="size-3.5" aria-hidden="true" />
                  {folder.name}
                </p>
                <ul className="pl-3">
                  {folder.files.map((p) => item(p, p.slice(folder.name.length + 1)))}
                </ul>
              </div>
            ))}
          </div>
        </nav>
        <FileViewer projectId={projectId} versionId={versionId} path={selected} line={line} find={find} />
      </div>
    </div>
  );
}

// -- Validation ------------------------------------------------------------------------------

const SEVERITY_STYLE: Record<Severity, string> = {
  HIGH: "bg-red-50 text-destructive border-red-200",
  MEDIUM: "bg-amber-50 text-warning border-amber-200",
  LOW: "bg-secondary text-muted-foreground border-border",
};

function ToolCard({ tool }: { tool: Validation["tools"][number] }) {
  const label = TOOL_LABELS[tool.tool];
  const ok = tool.status === "passed";
  return (
    <li className="flex flex-col justify-between rounded-lg border bg-card p-4">
      <div>
        <div className="mb-1 flex items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-navy">{label.name}</h3>
          <span className="rounded border bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
            {tool.tool_version}
          </span>
        </div>
        <p className="text-xs text-muted-foreground">{label.about}</p>
        <p className="mt-2 text-sm text-muted-foreground">{tool.summary}</p>
      </div>
      <p
        className={cn(
          "mt-4 flex items-center gap-1.5 border-t pt-3 text-sm font-medium",
          ok ? "text-success" : "text-destructive",
        )}
      >
        {ok ? (
          <CircleCheck className="size-4" aria-hidden="true" />
        ) : (
          <CircleX className="size-4" aria-hidden="true" />
        )}
        {tool.status === "passed" ? "Passed" : tool.status === "failed" ? "Failed" : "Did not finish"}
      </p>
    </li>
  );
}

function ValidationTab({
  projectId,
  versionId,
  validation,
  canDownload,
}: {
  projectId: string;
  versionId: string;
  validation: Validation;
  canDownload: boolean;
}) {
  const { api } = useAuth();
  const [filter, setFilter] = useState<Severity | "ALL">("ALL");
  const finished = validation.state === "finished";
  const findings = useQuery({
    queryKey: ["findings", projectId, versionId, validation.job_id],
    queryFn: () => fetchFindings(api, projectId, versionId),
    enabled: finished,
  });
  const report = useMutation({
    mutationFn: () => fetchReport(api, projectId, versionId),
    onSuccess: (text) => saveText("validation-report.json", text, "application/json"),
  });

  const totals = validation.totals;
  const all = findings.data?.items ?? [];
  const shown = filter === "ALL" ? all : all.filter((f) => f.severity === filter);
  const blocked = finished && !validation.gate.passed;
  const blocking = all.filter((f) => f.severity === "HIGH");

  let banner;
  if (validation.state === "failed") {
    banner = (
      <Banner tone="bad" icon={<CircleAlert className="size-5" aria-hidden="true" />}>
        <strong>Validation could not run.</strong> {validation.error ?? "Please try again later."}{" "}
        Export is blocked until it finishes.
      </Banner>
    );
  } else if (!finished) {
    banner = (
      <Banner tone="info" icon={<Loader2 className="size-5 animate-spin" aria-hidden="true" />}>
        <strong>
          {validation.state === "none" ? "Validation has not started." : "Validation is running."}
        </strong>{" "}
        Results appear here when the checks finish. Export stays closed until they pass.
      </Banner>
    );
  } else if (blocked) {
    banner = (
      <Banner tone="bad" icon={<Ban className="size-5" aria-hidden="true" />}>
        <strong>
          Export is blocked.
          {totals.HIGH > 0
            ? ` ${totals.HIGH} high-severity ${totals.HIGH === 1 ? "finding" : "findings"}.`
            : " A validator failed or did not finish."}
        </strong>{" "}
        Blocking findings cannot be ignored or overridden.
      </Banner>
    );
  } else {
    banner = (
      <Banner tone="good" icon={<CircleCheck className="size-5" aria-hidden="true" />}>
        <strong>Terraform gate passed.</strong> 0 blocking findings.
        {validation.parity_passed
          ? " Validation runs automatically on every generation."
          : " Export also needs the diagram parity check, which has not passed yet."}
      </Banner>
    );
  }

  return (
    <div className="flex flex-col gap-4">
      {banner}

      {blocked ? (
        <section aria-label="Why export is blocked" className="grid gap-4 rounded-lg border bg-card p-4 md:grid-cols-2">
          <div>
            <h2 className="text-sm font-semibold text-navy">Why</h2>
            <ul className="mt-1 list-disc pl-5 text-sm text-muted-foreground">
              {blocking.slice(0, 3).map((f) => (
                <li key={f.id}>
                  <span className="font-mono text-xs">{f.rule_id}</span> {f.message}
                  {f.file ? (
                    <>
                      {" "}
                      in <span className="font-mono text-xs">{f.file}</span>
                    </>
                  ) : null}
                </li>
              ))}
              {validation.gate.reasons.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          </div>
          <div>
            <h2 className="text-sm font-semibold text-navy">What to do</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              If a finding follows from your parameters, change them in the Architecture stage and
              regenerate. If it comes from the template, a platform operator fixes it in a new
              template version. You can keep working on intake, architecture and the estimate.
            </p>
            {blocking[0]?.file ? (
              <Button asChild variant="outline" size="sm" className="mt-3">
                <Link to={`?tab=files&${fileLink(blocking[0].file, blocking[0].line).slice(1)}`}>
                  View in Files
                </Link>
              </Button>
            ) : null}
          </div>
        </section>
      ) : null}

      {finished ? (
        <>
          <section aria-label="Validators">
            <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {validation.tools.map((t) => (
                <ToolCard key={t.tool} tool={t} />
              ))}
            </ul>
          </section>

          <section aria-labelledby="findings-heading" className="overflow-hidden rounded-lg border bg-card">
            <div className="flex flex-col gap-3 border-b p-4 sm:flex-row sm:items-center sm:justify-between">
              <h2 id="findings-heading" className="text-base font-semibold text-navy">
                Findings ({totals.HIGH + totals.MEDIUM + totals.LOW})
              </h2>
              <div role="group" aria-label="Filter by severity" className="flex gap-1.5">
                {(["ALL", "HIGH", "MEDIUM", "LOW"] as const).map((key) => {
                  const count =
                    key === "ALL" ? totals.HIGH + totals.MEDIUM + totals.LOW : totals[key];
                  const label = key === "ALL" ? "All" : SEVERITY_LABELS[key];
                  return (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={filter === key}
                      onClick={() => setFilter(key)}
                      className={cn(
                        "rounded-md px-2.5 py-1 text-xs font-medium focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                        filter === key
                          ? "bg-primary text-primary-foreground"
                          : "text-muted-foreground hover:bg-secondary",
                      )}
                    >
                      {label} ({count})
                    </button>
                  );
                })}
              </div>
            </div>
            {findings.isPending ? (
              <p role="status" className="p-4 text-sm text-muted-foreground">
                Loading findings…
              </p>
            ) : findings.isError ? (
              <p role="alert" className="p-4 text-sm text-destructive">
                The findings could not be loaded.
              </p>
            ) : shown.length === 0 ? (
              <p className="p-4 text-sm text-muted-foreground">No findings{filter === "ALL" ? "" : " at this severity"}.</p>
            ) : (
              <div className="overflow-x-auto">
                <table aria-label="Findings" className="w-full text-left text-sm">
                  <thead className="border-b bg-secondary/40 text-[11px] tracking-wider text-muted-foreground uppercase">
                    <tr>
                      <th scope="col" className="px-4 py-2.5 font-medium">Severity</th>
                      <th scope="col" className="px-4 py-2.5 font-medium">Tool</th>
                      <th scope="col" className="px-4 py-2.5 font-medium">Check</th>
                      <th scope="col" className="px-4 py-2.5 font-medium">Message</th>
                      <th scope="col" className="px-4 py-2.5 font-medium">Location</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {shown.map((f) => (
                      <FindingRow key={f.id} finding={f} />
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <p className="border-t bg-secondary/40 px-4 py-3 text-xs text-muted-foreground">
              High findings block export. Medium and low findings are shown for review and do not
              block it.
            </p>
          </section>
        </>
      ) : null}

      {validation.report_available && canDownload ? (
        <div>
          <Button variant="outline" disabled={report.isPending} onClick={() => report.mutate()}>
            <Download className="size-4" aria-hidden="true" />
            Download validation report (JSON)
          </Button>
          {report.isError ? (
            <p role="alert" className="mt-2 text-xs text-destructive">
              {problem(report.error, "The report could not be downloaded.")}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function FindingRow({ finding: f }: { finding: Finding }) {
  return (
    <tr>
      <td className="px-4 py-3 whitespace-nowrap">
        <span
          className={cn(
            "inline-flex items-center rounded border px-2 py-0.5 text-[11px] font-medium",
            SEVERITY_STYLE[f.severity],
          )}
        >
          {f.severity === "HIGH" ? "High – blocking" : SEVERITY_LABELS[f.severity]}
        </span>
      </td>
      <td className="px-4 py-3 whitespace-nowrap text-navy">{TOOL_LABELS[f.tool].name}</td>
      <td className="px-4 py-3 font-mono text-xs whitespace-nowrap">{f.rule_id}</td>
      <td className="px-4 py-3 text-navy">{f.message}</td>
      <td className="px-4 py-3 whitespace-nowrap">
        {f.file ? (
          <Link
            to={`?tab=files&${fileLink(f.file, f.line).slice(1)}`}
            className="font-mono text-xs text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            {f.file}
            {f.line ? `:${f.line}` : ""}
          </Link>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </td>
    </tr>
  );
}

function Banner({
  tone,
  icon,
  children,
}: {
  tone: "good" | "bad" | "info";
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div
      role={tone === "bad" ? "alert" : "status"}
      className={cn(
        "flex items-center gap-3 rounded-lg border p-3.5 text-sm",
        tone === "good" && "border-primary/30 bg-accent text-navy",
        tone === "bad" && "border-red-200 bg-red-50 text-destructive",
        tone === "info" && "bg-card text-navy",
      )}
    >
      {icon}
      <p>{children}</p>
    </div>
  );
}

// -- The page --------------------------------------------------------------------------------

function TerraformView({
  me,
  onSignOut,
  project,
  versionId,
  info,
  validation,
}: {
  me: Me;
  onSignOut: () => void;
  project: Project;
  versionId: string;
  info: FilesInfo;
  validation: Validation;
}) {
  const { api } = useAuth();
  const [params] = useSearchParams();
  const tab: Tab = params.get("tab") === "validation" ? "validation" : "files";
  const isConsultant = me.roles.includes("consultant");

  const requested = params.get("file");
  const selected = info.files.some((f) => f.path === requested)
    ? (requested as string)
    : (info.files.find((f) => f.path === "main.tf")?.path ?? info.files[0]?.path ?? "");
  const lineParam = Number(params.get("line"));
  const line = Number.isInteger(lineParam) && lineParam > 0 ? lineParam : null;

  const handoff = useQuery({
    queryKey: ["handoff", project.id, versionId],
    queryFn: () => fetchHandoff(api, project.id, versionId),
    refetchInterval: (q) => (q.state.data?.package_state === "preparing" ? 3000 : false),
  });
  const canDownload = handoff.data?.can_download === true;
  const download = useMutation({
    mutationFn: () => requestDownload(api, project.id, versionId, "base"),
    onSuccess: (link) => startDownload(link.url),
  });

  const finished = validation.state === "finished" || validation.state === "failed";
  const blocked = finished && !validation.gate.passed;
  const exportAllowed = validation.export_allowed;
  const tabHref = (t: Tab) => (t === "files" ? "?tab=files" : "?tab=validation");

  const why = !exportAllowed
    ? blocked
      ? "Blocked until validation passes."
      : "Available when validation and the diagram parity check pass."
    : !canDownload
      ? "The package is being prepared."
      : null;

  const footer = (
    <>
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <span
          className={cn("size-2 rounded-full", blocked ? "bg-destructive" : exportAllowed ? "bg-success" : "bg-border")}
          aria-hidden="true"
        />
        {blocked
          ? "Validation gate failed"
          : finished
            ? `Evaluated ${validation.tools.length} checks`
            : "Validation in progress"}
      </div>
      <div className="flex items-center gap-2">
        {download.isError ? (
          <span role="alert" className="mr-2 text-xs text-destructive">
            {problem(download.error, "The download could not be started.")}
          </span>
        ) : null}
        {isConsultant ? (
          <Button
            variant="outline"
            disabled={!canDownload || download.isPending}
            title={why ?? undefined}
            onClick={() => download.mutate()}
          >
            {why && blocked ? (
              <Lock className="size-4" aria-hidden="true" />
            ) : (
              <Download className="size-4" aria-hidden="true" />
            )}
            Download project (.zip)
          </Button>
        ) : null}
        {exportAllowed ? (
          <Button asChild>
            <Link to={`/projects/${project.id}/versions/${versionId}/handoff`}>
              Continue to Handoff
              <ArrowRight className="size-4" aria-hidden="true" />
            </Link>
          </Button>
        ) : (
          <Button disabled title="Handoff opens when validation and the diagram parity check pass.">
            <Lock className="size-4" aria-hidden="true" />
            Continue to Handoff
          </Button>
        )}
      </div>
    </>
  );

  return (
    <ProjectWorkspace
      me={me}
      onSignOut={onSignOut}
      project={project}
      stage={5}
      versionId={versionId}
      blockedStages={blocked ? [6] : []}
      footer={footer}
    >
      <div className="mx-auto flex max-w-6xl flex-col gap-5">
        <header>
          <p className="text-[11px] font-semibold tracking-widest text-primary uppercase">
            {tab === "validation" ? "Validation checks" : "Infrastructure as code"}
          </p>
          <h1 className="text-2xl font-semibold tracking-tight text-navy">Stage 5 of 8: Terraform</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {tab === "validation"
              ? "Formatting, syntax, lint and security checks run on the generated files."
              : "Deterministic Terraform generated from the architecture graph and the startup reference template."}
          </p>
          <p
            aria-label="Project facts"
            className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-muted-foreground"
          >
            <span>Template {info.template_version}</span>
            {info.terraform_constraint ? (
              <>
                <span aria-hidden="true">·</span>
                <span>Terraform {info.terraform_constraint}</span>
              </>
            ) : null}
            {info.aws_provider_constraint ? (
              <>
                <span aria-hidden="true">·</span>
                <span>AWS provider {info.aws_provider_constraint}</span>
              </>
            ) : null}
            <span aria-hidden="true">·</span>
            <span title={info.manifest_sha256}>Manifest sha256:{shortHash(info.manifest_sha256)}</span>
          </p>
        </header>

        <div role="tablist" aria-label="Terraform stage" className="flex gap-6 border-b">
          {(["files", "validation"] as const).map((t) => (
            <Link
              key={t}
              role="tab"
              aria-selected={tab === t}
              to={tabHref(t)}
              className={cn(
                "-mb-px flex items-center gap-1.5 border-b-2 pb-2.5 text-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                tab === t
                  ? "border-primary font-semibold text-primary"
                  : "border-transparent text-muted-foreground hover:text-navy",
              )}
            >
              {t === "files" ? "Files" : "Validation"}
              {t === "validation" && finished ? (
                <span
                  className={cn(
                    "rounded px-1.5 py-0.5 text-[11px] font-medium",
                    blocked ? "bg-red-50 text-destructive" : "bg-secondary text-muted-foreground",
                  )}
                >
                  {blocked
                    ? "Blocked"
                    : validation.totals.LOW + validation.totals.MEDIUM > 0
                      ? `${validation.totals.LOW + validation.totals.MEDIUM} to review`
                      : "Passed"}
                </span>
              ) : null}
            </Link>
          ))}
        </div>

        {tab === "files" ? (
          <FilesTab
            projectId={project.id}
            versionId={versionId}
            info={info}
            selected={selected}
            line={line}
            find={params.get("find")}
          />
        ) : (
          <ValidationTab
            projectId={project.id}
            versionId={versionId}
            validation={validation}
            canDownload={isConsultant}
          />
        )}
        <p className="flex items-center gap-2 text-xs text-muted-foreground">
          <ShieldCheck className="size-4 shrink-0" aria-hidden="true" />
          These checks find problems in the generated code. They are not a certification.
        </p>
      </div>
    </ProjectWorkspace>
  );
}

function TerraformLoader({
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
  const files = useQuery({
    queryKey: ["files", project.id, versionId],
    queryFn: () => fetchFiles(api, project.id, versionId),
    retry: false,
  });
  const validation = useQuery({
    queryKey: ["validation", project.id, versionId],
    queryFn: () => fetchValidation(api, project.id, versionId),
    refetchInterval: (q) =>
      q.state.data?.state === "queued" || q.state.data?.state === "running" ? 2000 : false,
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
    enabled: files.isError,
    refetchInterval: (q) => (isActive(q.state.data ?? undefined) ? 2000 : false),
  });

  const back = (
    <Button asChild variant="outline">
      <Link to={`/projects/${project.id}/versions/${versionId}/architecture`}>
        Back to Architecture
      </Link>
    </Button>
  );

  if (files.isPending || validation.isPending) {
    return <StatusCard busy title="Loading Terraform" body="Opening the generated files…" />;
  }
  if (files.isError) {
    const notReady = files.error instanceof ApiError && files.error.status === 404;
    return (
      <StatusCard
        title={notReady ? "The Terraform project isn't ready yet" : "We couldn't open the files"}
        body={
          notReady
            ? isActive(generation.data ?? undefined)
              ? "Generation is still running. The files will be here when it finishes."
              : "Generate the project from the Architecture stage first."
            : problem(files.error, "Please try again.")
        }
      >
        {notReady ? null : <Button onClick={() => void files.refetch()}>Try again</Button>}
        {back}
      </StatusCard>
    );
  }
  if (validation.isError) {
    return (
      <StatusCard title="We couldn't load the validation results" body="Please try again.">
        <Button onClick={() => void validation.refetch()}>Try again</Button>
        {back}
      </StatusCard>
    );
  }
  return (
    <TerraformView
      me={me}
      onSignOut={onSignOut}
      project={project}
      versionId={versionId}
      info={files.data}
      validation={validation.data}
    />
  );
}

/** Terraform stage: the files, and the validation results (Stitch "Terraform Stage"). */
export function TerraformPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectLoader>
      {(project) => <TerraformLoader me={me} onSignOut={onSignOut} project={project} />}
    </ProjectLoader>
  );
}
