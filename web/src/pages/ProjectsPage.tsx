import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  CheckCircle2,
  CloudUpload,
  FolderKanban,
  FolderOpen,
  Loader2,
  PencilRuler,
  Plus,
  ShieldCheck,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import { Link } from "react-router";

import { LIST_LIMIT, listProjects, type Owner, type Project, type ProjectStatus } from "@/api/projects";
import { useAuth } from "@/auth/context";
import { NewProjectDialog } from "@/components/NewProjectDialog";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/input";
import { STAGES } from "@/content/stages";
import { STATUS_LABELS, STATUS_ORDER } from "@/content/status";
import { timeAgo } from "@/lib/time";

export const PAGE_SIZE = 10;

const HIGHLIGHTS = [
  {
    icon: CheckCircle2,
    title: "Validated Terraform",
    body: "fmt, validate, tflint and Checkov run on every generation",
  },
  {
    icon: Wallet,
    title: "Cost estimate",
    body: "Prices from the AWS Pricing API with editable assumptions",
  },
  {
    icon: ShieldCheck,
    title: "Reviewed deployment",
    body: "Sandbox apply only after a named approval of the exact plan",
  },
] as const;

type StatusFilter = ProjectStatus | "all";

function CountCard({
  label,
  value,
  icon: Icon,
}: {
  label: string;
  value: number;
  icon: LucideIcon;
}) {
  return (
    <div className="flex items-center justify-between rounded-lg border bg-card p-4">
      <div>
        <p className="text-xs font-medium text-muted-foreground">{label}</p>
        <p className="mt-1 text-2xl font-semibold text-navy" data-testid={`count-${label}`}>
          {value}
        </p>
      </div>
      <span className="flex size-9 items-center justify-center rounded-md bg-accent text-primary">
        <Icon className="size-5" aria-hidden="true" />
      </span>
    </div>
  );
}

function NewProjectButton({ onClick }: { onClick: () => void }) {
  return (
    <Button onClick={onClick}>
      <Plus className="size-4" aria-hidden="true" />
      New project
    </Button>
  );
}

function EmptyState({ onNew }: { onNew: () => void }) {
  return (
    <>
      <section
        aria-label="No projects"
        className="mx-auto my-2 flex w-full max-w-3xl flex-col items-center rounded-lg border bg-card p-12 text-center"
      >
        <div className="mb-4 flex size-14 items-center justify-center rounded-lg border bg-background text-primary">
          <FolderOpen className="size-7" aria-hidden="true" />
        </div>
        <h2 className="mb-2 text-xl font-semibold text-navy">No projects yet</h2>
        <p className="mb-6 max-w-lg text-sm leading-relaxed text-muted-foreground">
          The first step is intake. Answer questions about the workload to generate a validated
          diagram, cost estimate, and Terraform project.
        </p>
        <NewProjectButton onClick={onNew} />
      </section>

      <section aria-labelledby="stages-heading">
        <h2
          id="stages-heading"
          className="mb-3 px-1 text-xs font-semibold tracking-wider text-muted-foreground uppercase"
        >
          How a project moves
        </h2>
        <ol className="grid grid-cols-2 gap-2.5 md:grid-cols-4 xl:grid-cols-8">
          {STAGES.map((stage, i) => (
            <li key={stage.name} className="flex min-h-[92px] flex-col rounded-md border bg-card p-3">
              <div className="mb-1.5 flex items-center gap-1.5">
                <span className="flex size-4 items-center justify-center rounded-full bg-secondary font-mono text-[11px] font-medium text-muted-foreground">
                  {i + 1}
                </span>
                <span className="text-xs font-semibold text-navy">{stage.name}</span>
              </div>
              <p className="text-[11px] leading-snug text-muted-foreground">{stage.description}</p>
            </li>
          ))}
        </ol>
      </section>

      <div className="mb-8 grid grid-cols-1 gap-6 md:grid-cols-3">
        {HIGHLIGHTS.map(({ icon: Icon, title, body }) => (
          <div key={title} className="flex flex-col rounded-lg border bg-card p-5">
            <div className="mb-2 flex items-center gap-2">
              <Icon className="size-5 text-primary" aria-hidden="true" />
              <h3 className="text-sm font-semibold text-navy">{title}</h3>
            </div>
            <p className="text-xs leading-relaxed text-muted-foreground">{body}</p>
          </div>
        ))}
      </div>
    </>
  );
}

function ProjectTable({ rows }: { rows: Project[] }) {
  return (
    <table className="w-full text-left text-sm">
      <caption className="sr-only">Projects</caption>
      <thead className="border-b bg-secondary/50 text-xs text-muted-foreground">
        <tr>
          <th scope="col" className="px-5 py-3 font-medium">
            Project name
          </th>
          <th scope="col" className="px-5 py-3 font-medium">
            Customer
          </th>
          <th scope="col" className="px-5 py-3 font-medium">
            Region
          </th>
          <th scope="col" className="px-5 py-3 font-medium">
            Status
          </th>
          <th scope="col" className="px-5 py-3 font-medium">
            Current version
          </th>
          <th scope="col" className="px-5 py-3 text-right font-medium">
            Updated
          </th>
        </tr>
      </thead>
      <tbody className="divide-y">
        {rows.map((p) => (
          <tr key={p.id} className="hover:bg-secondary/40">
            <td className="px-5 py-3.5">
              <Link
                to={`/projects/${p.id}/intake`}
                className="font-medium text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              >
                {p.name}
              </Link>
            </td>
            <td className="px-5 py-3.5 text-foreground">{p.customer_name}</td>
            <td className="px-5 py-3.5 font-mono text-xs text-muted-foreground">{p.region}</td>
            <td className="px-5 py-3.5">
              <StatusBadge status={p.status} />
            </td>
            <td className="px-5 py-3.5">
              {p.current_version_label ? (
                <span className="rounded bg-secondary px-1.5 py-0.5 font-mono text-xs text-navy">
                  {p.current_version_label}
                </span>
              ) : (
                <span className="text-muted-foreground">No version yet</span>
              )}
            </td>
            <td className="px-5 py-3.5 text-right text-xs text-muted-foreground">
              {timeAgo(p.updated_at)}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Projects list (Stitch "Projects") and empty state (Stitch "Projects (Empty State)"). */
export function ProjectsPage() {
  const { api } = useAuth();
  const [owner, setOwner] = useState<Owner>("all");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [page, setPage] = useState(0);
  const [dialogOpen, setDialogOpen] = useState(false);

  const query = useQuery({
    queryKey: ["projects", owner],
    queryFn: () => listProjects(api, owner),
  });

  const all = useMemo(() => query.data ?? [], [query.data]);
  const counts = useMemo(() => {
    const by = (s: ProjectStatus) => all.filter((p) => p.status === s).length;
    return {
      total: all.length,
      inProgress: by("draft") + by("needs_regeneration"),
      validated: by("validated"),
      applied: by("sandbox_applied"),
    };
  }, [all]);

  const filtered = status === "all" ? all : all.filter((p) => p.status === status);
  const pageCount = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const current = Math.min(page, pageCount - 1);
  const rows = filtered.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);

  const noProjectsAtAll = query.isSuccess && all.length === 0 && owner === "all";

  return (
    <>
      <div className="flex items-start justify-between">
        <div>
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-semibold tracking-tight text-navy">Projects</h1>
            {query.isSuccess ? (
              <span className="rounded-full border bg-secondary px-2.5 py-0.5 text-xs font-medium text-muted-foreground">
                {counts.total} {counts.total === 1 ? "project" : "projects"}
              </span>
            ) : null}
          </div>
          {query.isSuccess && !noProjectsAtAll ? (
            <p className="mt-1 text-sm text-muted-foreground">
              Manage architecture synthesis and customer workspace projects.
            </p>
          ) : null}
        </div>
        <NewProjectButton onClick={() => setDialogOpen(true)} />
      </div>

      {query.isPending ? (
        <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="size-4 animate-spin" aria-hidden="true" />
          Loading projects…
        </p>
      ) : null}

      {query.isError ? (
        <div role="alert" className="rounded-lg border bg-card p-6">
          <h2 className="text-base font-semibold text-navy">We couldn't load your projects</h2>
          <p className="mt-1 mb-4 text-sm text-muted-foreground">Please try again.</p>
          <Button variant="outline" onClick={() => void query.refetch()}>
            Try again
          </Button>
        </div>
      ) : null}

      {noProjectsAtAll ? <EmptyState onNew={() => setDialogOpen(true)} /> : null}

      {query.isSuccess && !noProjectsAtAll ? (
        <>
          <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
            <CountCard label="Total projects" value={counts.total} icon={FolderKanban} />
            <CountCard label="In progress" value={counts.inProgress} icon={PencilRuler} />
            <CountCard label="Validated" value={counts.validated} icon={CheckCircle2} />
            <CountCard label="Sandbox applied" value={counts.applied} icon={CloudUpload} />
          </div>

          <div className="flex flex-wrap items-center gap-6">
            <div className="flex items-center gap-2">
              <label htmlFor="status-filter" className="text-xs font-medium text-muted-foreground">
                Status
              </label>
              <Select
                id="status-filter"
                className="w-48"
                value={status}
                onChange={(e) => {
                  setStatus(e.target.value as StatusFilter);
                  setPage(0);
                }}
              >
                <option value="all">All</option>
                {STATUS_ORDER.map((s) => (
                  <option key={s} value={s}>
                    {STATUS_LABELS[s]}
                  </option>
                ))}
              </Select>
            </div>
            <div className="flex items-center gap-2">
              <label htmlFor="owner-filter" className="text-xs font-medium text-muted-foreground">
                Owner
              </label>
              <Select
                id="owner-filter"
                className="w-40"
                value={owner}
                onChange={(e) => {
                  setOwner(e.target.value as Owner);
                  setPage(0);
                }}
              >
                <option value="all">All owners</option>
                <option value="me">Me</option>
              </Select>
            </div>
          </div>

          <div className="overflow-hidden rounded-lg border bg-card">
            {rows.length > 0 ? (
              <ProjectTable rows={rows} />
            ) : (
              <p className="p-8 text-center text-sm text-muted-foreground">
                No projects match these filters.
              </p>
            )}
            <div className="flex items-center justify-between border-t px-5 py-3 text-xs text-muted-foreground">
              <span>
                Showing {rows.length} of {filtered.length}{" "}
                {filtered.length === 1 ? "project" : "projects"}
                {all.length >= LIST_LIMIT ? ` (first ${LIST_LIMIT} only)` : ""}
              </span>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={current === 0}
                  onClick={() => setPage(current - 1)}
                >
                  Previous
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={current >= pageCount - 1}
                  onClick={() => setPage(current + 1)}
                >
                  Next
                </Button>
              </div>
            </div>
          </div>
        </>
      ) : null}

      <NewProjectDialog open={dialogOpen} onOpenChange={setDialogOpen} />
    </>
  );
}
