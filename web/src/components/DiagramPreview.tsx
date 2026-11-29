import { useQuery } from "@tanstack/react-query";
import { Loader2, Workflow } from "lucide-react";
import { Link } from "react-router";

import { fetchDiagram, fetchPreview } from "@/api/diagram";
import { useAuth } from "@/auth/context";
import { DiagramCanvas } from "@/components/DiagramCanvas";
import { cn } from "@/lib/utils";

/**
 * The diagram in the Architecture stage's canvas slot: the same server-drawn preview as the
 * Diagram stage, read-only, with its two check results. It never draws anything itself.
 */
export function DiagramPreview({
  projectId,
  versionId,
  versionLabel,
}: {
  projectId: string;
  versionId: string;
  versionLabel: string;
}) {
  const { api } = useAuth();
  const diagram = useQuery({
    queryKey: ["diagram", projectId, versionId],
    queryFn: () => fetchDiagram(api, projectId, versionId),
    retry: false,
    refetchInterval: (q) =>
      q.state.data?.state === "queued" || q.state.data?.state === "running" ? 2000 : false,
  });
  const preview = useQuery({
    queryKey: ["diagram-preview", projectId, versionId, diagram.data?.job_id ?? null],
    queryFn: () => fetchPreview(api, projectId, versionId),
    enabled: diagram.data?.preview_available === true,
    retry: false,
  });

  const data = diagram.data;
  const rendering = data?.state === "queued" || data?.state === "running";

  let body;
  if (diagram.isPending) {
    body = (
      <p role="status" className="text-sm text-muted-foreground">
        Loading the diagram…
      </p>
    );
  } else if (diagram.isError || !data) {
    body = (
      <p className="text-sm text-muted-foreground">The diagram could not be loaded right now.</p>
    );
  } else if (rendering) {
    body = (
      <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="size-4 animate-spin" aria-hidden="true" />
        Rendering the diagram for {versionLabel}…
      </p>
    );
  } else if (data.state === "failed") {
    body = (
      <p role="alert" className="text-sm text-destructive">
        The diagram could not be rendered. {data.error ?? ""}
      </p>
    );
  } else if (data.preview_available && preview.data) {
    body = (
      <div className="flex w-full flex-col gap-2">
        <DiagramCanvas svg={preview.data} className="max-h-[28rem] w-full" />
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <span
            className={cn(
              "font-medium",
              data.validation === "passed" && data.parity === "passed"
                ? "text-success"
                : "text-destructive",
            )}
          >
            {data.validation === "passed" && data.parity === "passed"
              ? "Diagram valid · Parity passed"
              : `Diagram ${data.validation === "passed" ? "valid" : "invalid"} · Parity ${data.parity}`}
          </span>
          <Link
            to={`/projects/${projectId}/versions/${versionId}/diagram`}
            className="font-medium text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            Open in the Diagram stage
          </Link>
        </div>
      </div>
    );
  } else if (data.preview_available && preview.isPending) {
    body = (
      <p role="status" className="text-sm text-muted-foreground">
        Loading the diagram…
      </p>
    );
  } else {
    body = (
      <p className="max-w-sm text-sm text-muted-foreground">
        The diagram for {versionLabel} appears here when generation finishes. It is drawn from the
        same architecture graph as the Terraform.
      </p>
    );
  }

  return (
    <section
      aria-label="Diagram"
      className="relative flex min-h-80 flex-col items-center justify-center gap-3 rounded-lg border bg-card p-6 text-center"
    >
      {data?.preview_available && preview.data ? null : (
        <>
          <Workflow className="size-8 text-muted-foreground" aria-hidden="true" />
          <h2 className="text-base font-semibold text-navy">Architecture diagram</h2>
        </>
      )}
      {body}
    </section>
  );
}
