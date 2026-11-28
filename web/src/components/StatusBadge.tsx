import { CheckCircle2, CloudUpload, FilePen, RefreshCw, type LucideIcon } from "lucide-react";

import type { ProjectStatus } from "@/api/projects";
import { STATUS_LABELS } from "@/content/status";
import { cn } from "@/lib/utils";

const STYLE: Record<ProjectStatus, { icon: LucideIcon; className: string }> = {
  draft: { icon: FilePen, className: "bg-secondary text-muted-foreground" },
  needs_regeneration: { icon: RefreshCw, className: "bg-amber-50 text-warning" },
  validated: { icon: CheckCircle2, className: "bg-accent text-primary" },
  sandbox_applied: { icon: CloudUpload, className: "bg-mint/60 text-navy" },
};

/** Status as icon plus text, so colour is never the only signal. */
export function StatusBadge({ status }: { status: ProjectStatus }) {
  const { icon: Icon, className } = STYLE[status];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap",
        className,
      )}
    >
      <Icon className="size-3.5" aria-hidden="true" />
      {STATUS_LABELS[status]}
    </span>
  );
}
