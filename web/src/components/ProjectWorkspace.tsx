import { useState, type ReactNode } from "react";
import { Ban, Bot, ChevronRight, Clock, LogOut, PanelRightOpen } from "lucide-react";
import { Link } from "react-router";

import type { Me } from "@/api/me";
import { roleLabel } from "@/api/me";
import type { Project } from "@/api/projects";
import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/button";
import { STAGES } from "@/content/stages";
import { cn } from "@/lib/utils";

interface ProjectWorkspaceProps {
  me: Me;
  onSignOut: () => void;
  project: Project;
  /** 1 to 8, the stage this page belongs to, or 0 for project-level pages such as version history. */
  stage: number;
  /** The version being worked on. Stages that belong to a version link only when this is set. */
  versionId?: string;
  /** Stage numbers marked "Stale" because the parameters changed and are not applied yet. */
  staleStages?: readonly number[];
  /** Stage numbers marked "Blocked" because the stage's gate failed. */
  blockedStages?: readonly number[];
  footer?: ReactNode;
  children: ReactNode;
}

function initials(name: string): string {
  const parts = name.replace(/@.*/, "").split(/[\s._-]+/).filter(Boolean);
  return (parts.length > 1 ? parts[0][0] + parts[1][0] : name.slice(0, 2)).toUpperCase();
}

/** Where each stage page lives. Stages not listed have no page yet. */
function stagePath(n: number, projectId: string, versionId?: string): string | null {
  if (n === 1) return `/projects/${projectId}/intake`;
  if (!versionId) return null;
  if (n === 2) return `/projects/${projectId}/versions/${versionId}/architecture`;
  if (n === 3) return `/projects/${projectId}/versions/${versionId}/diagram`;
  if (n === 4) return `/projects/${projectId}/versions/${versionId}/estimate`;
  if (n === 5) return `/projects/${projectId}/versions/${versionId}/terraform`;
  if (n === 6) return `/projects/${projectId}/versions/${versionId}/terraform?tab=validation`;
  if (n === 7) return `/projects/${projectId}/versions/${versionId}/sandbox`;
  if (n === 8) return `/projects/${projectId}/versions/${versionId}/handoff`;
  return null;
}

/**
 * Layout for a project's stage pages (Stitch "Project Workspace - Intake Stage"): header with
 * the project and region, the eight-stage rail, the page, a collapsible assistant panel and
 * a sticky footer for save status and actions.
 *
 * Only Intake has a page so far; the other stages are listed so the flow is visible, but they
 * are not links until their specs land.
 */
export function ProjectWorkspace({
  me,
  onSignOut,
  project,
  stage,
  versionId,
  staleStages = [],
  blockedStages = [],
  footer,
  children,
}: ProjectWorkspaceProps) {
  const [assistantOpen, setAssistantOpen] = useState(true);
  const name = me.display_name || me.email;

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b bg-card px-6">
        <div className="flex min-w-0 items-center gap-4">
          <Link to="/" aria-label="Lusiform projects" className="shrink-0">
            <BrandMark />
          </Link>
          <nav aria-label="Breadcrumb" className="min-w-0">
            <ol className="flex items-center gap-2 text-xs">
              <li>
                <Link to="/" className="font-medium text-muted-foreground hover:text-navy">
                  Projects
                </Link>
              </li>
              <li aria-hidden="true">
                <ChevronRight className="size-3.5 text-border" />
              </li>
              <li aria-current="page" className="truncate font-medium text-navy">
                {project.name}
              </li>
              <li className="rounded bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                {project.region}
              </li>
              {project.current_version_label ? (
                <li className="rounded bg-secondary px-1.5 py-0.5 font-mono text-[11px] text-navy">
                  {project.current_version_label}
                </li>
              ) : null}
            </ol>
          </nav>
        </div>
        <div className="flex items-center gap-3">
          <span
            aria-hidden="true"
            className="flex size-7 items-center justify-center rounded-full bg-mint text-xs font-semibold text-navy"
          >
            {initials(name)}
          </span>
          <div className="flex flex-col leading-tight">
            <span className="text-xs font-medium text-navy">{name}</span>
            <span className="text-[11px] text-muted-foreground">{roleLabel(me.roles)}</span>
          </div>
          <button
            type="button"
            onClick={onSignOut}
            aria-label="Sign out"
            title="Sign out"
            className="rounded-md p-1.5 text-muted-foreground hover:bg-secondary hover:text-navy focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            <LogOut className="size-4" aria-hidden="true" />
          </button>
        </div>
      </header>

      <div className="flex flex-1">
        <aside className="hidden w-56 shrink-0 flex-col justify-between border-r bg-background p-4 lg:flex">
          <nav aria-label="Project stages">
            <h2 className="px-2 pb-2 text-xs font-semibold tracking-wider text-muted-foreground uppercase">
              Stages
            </h2>
            <ol className="flex flex-col gap-1">
              {STAGES.map((s, i) => {
                const n = i + 1;
                const active = n === stage;
                const to = stagePath(n, project.id, versionId);
                const stale = staleStages.includes(n);
                const blocked = blockedStages.includes(n);
                const className = cn(
                  "flex items-center gap-2.5 rounded-md px-2 py-2 text-sm",
                  active ? "bg-accent font-medium text-primary" : "text-muted-foreground",
                  !to && !active && "opacity-70",
                  to && !active && "hover:bg-secondary hover:text-navy",
                );
                const content = (
                  <>
                    <span className="flex size-5 items-center justify-center rounded-full bg-secondary font-mono text-[11px] text-muted-foreground">
                      {n}
                    </span>
                    <span className="flex-1">{s.name}</span>
                    {stale ? (
                      <span className="flex items-center gap-1 text-[11px] font-medium text-warning">
                        <Clock className="size-3" aria-hidden="true" />
                        Stale
                      </span>
                    ) : null}
                    {blocked ? (
                      <span className="flex items-center gap-1 text-[11px] font-medium text-destructive">
                        <Ban className="size-3" aria-hidden="true" />
                        Blocked
                      </span>
                    ) : null}
                  </>
                );
                return (
                  <li key={s.name}>
                    {to ? (
                      <Link to={to} aria-current={active ? "step" : undefined} className={className}>
                        {content}
                      </Link>
                    ) : (
                      <span
                        aria-current={active ? "step" : undefined}
                        aria-disabled={active ? undefined : true}
                        className={className}
                      >
                        {content}
                      </span>
                    )}
                  </li>
                );
              })}
            </ol>
          </nav>
          <dl className="flex flex-col gap-2 border-t pt-4 text-xs">
            <div>
              <dt className="text-muted-foreground">Template</dt>
              <dd className="font-medium text-navy">Startup Reference Architecture</dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Region</dt>
              <dd className="font-mono font-medium text-navy">{project.region}</dd>
            </div>
          </dl>
        </aside>

        <main className="min-w-0 flex-1 overflow-y-auto p-8 pb-28">{children}</main>

        {assistantOpen ? (
          <aside
            aria-label="Assistant"
            className="hidden w-80 shrink-0 flex-col border-l bg-card xl:flex"
          >
            <div className="flex items-center justify-between border-b px-4 py-3">
              <div className="flex items-center gap-2">
                <span className="flex size-8 items-center justify-center rounded-md bg-accent text-primary">
                  <Bot className="size-4" aria-hidden="true" />
                </span>
                <h2 className="text-sm font-semibold text-navy">Lusiform Assistant</h2>
              </div>
              <Button variant="ghost" size="sm" onClick={() => setAssistantOpen(false)}>
                Hide assistant
              </Button>
            </div>
            <div className="flex flex-1 flex-col gap-2 p-4 text-sm text-muted-foreground">
              <p className="font-medium text-navy">The assistant isn't available yet.</p>
              <p>
                You can complete the whole intake without it. Once it is switched on, it will
                answer questions about your answers and the suggestions shown here.
              </p>
            </div>
          </aside>
        ) : (
          <div className="hidden xl:block">
            <Button
              variant="outline"
              size="sm"
              className="fixed top-20 right-4"
              onClick={() => setAssistantOpen(true)}
            >
              <PanelRightOpen className="size-4" aria-hidden="true" />
              Show assistant
            </Button>
          </div>
        )}
      </div>

      {footer ? (
        <footer className="fixed inset-x-0 bottom-0 z-20 flex items-center justify-between border-t bg-card px-6 py-3 lg:left-56">
          {footer}
        </footer>
      ) : null}
    </div>
  );
}
