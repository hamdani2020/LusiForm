import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Ban,
  CircleAlert,
  CircleCheck,
  Download,
  Focus,
  Loader2,
  Lock,
  RefreshCw,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { Link, useParams } from "react-router";

import { ApiError } from "@/api/client";
import {
  LAYERS,
  MISMATCH_LABELS,
  TYPE_LABELS,
  fetchDiagram,
  fetchGraph,
  fetchPreview,
  requestDiagram,
  requestDiagramDownload,
  type Diagram,
  type Graph,
  type GraphNode,
  type Layer,
} from "@/api/diagram";
import type { Me } from "@/api/me";
import type { Project } from "@/api/projects";
import { fetchVersion } from "@/api/versions";
import { useAuth } from "@/auth/context";
import { DiagramCanvas } from "@/components/DiagramCanvas";
import { ProjectLoader } from "@/components/ProjectGate";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { startDownload } from "@/lib/download";
import { svgSize } from "@/lib/svg";
import { cn } from "@/lib/utils";

const ZOOM_STEP = 0.25;
const ZOOM_MIN = 0.25;
const ZOOM_MAX = 2;

function problem(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role cannot do this.";
    if ([409, 422, 503].includes(err.status)) return err.message;
  }
  return fallback;
}

const nodeName = (node: GraphNode): string => {
  const name = node.tf_address.split(".").pop()?.replace(/\[.*$/, "") ?? node.id;
  return `${TYPE_LABELS[node.type] ?? node.type} (${name})`;
};

/** `module.compute.aws_lb.this` -> the module's file and the line that declares the resource. */
function sourceLink(projectId: string, versionId: string, node: GraphNode): string {
  const [, module, type, name] = node.tf_address.replace(/\[.*$/, "").split(".");
  const query = new URLSearchParams({
    tab: "files",
    file: `modules/${module}/main.tf`,
    find: `resource "${type}" "${name}"`,
  });
  return `/projects/${projectId}/versions/${versionId}/terraform?${query.toString()}`;
}

function Inspector({
  projectId,
  versionId,
  graph,
  selected,
  layer,
  onSelect,
}: {
  projectId: string;
  versionId: string;
  graph: Graph | undefined;
  selected: string | null;
  layer: Layer | "all";
  onSelect: (id: string | null) => void;
}) {
  const nodes = graph?.nodes ?? [];
  const node = nodes.find((n) => n.id === selected);
  const byId = new Map(nodes.map((n) => [n.id, n]));

  return (
    <aside aria-label="Inspector" className="w-full shrink-0 rounded-lg border bg-card lg:w-80">
      <div className="flex items-center justify-between border-b px-4 py-2.5">
        <h2 className="text-sm font-semibold text-navy">
          {node ? "Component" : "Components"}
        </h2>
        {node ? (
          <button
            type="button"
            aria-label="Close inspector"
            onClick={() => onSelect(null)}
            className="rounded p-1 text-muted-foreground hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            <X className="size-4" aria-hidden="true" />
          </button>
        ) : null}
      </div>
      {node ? (
        <div className="flex flex-col gap-4 p-4 text-sm">
          <div>
            <p className="font-medium text-navy">{TYPE_LABELS[node.type] ?? node.type}</p>
            <p className="text-xs text-muted-foreground capitalize">{node.layer} layer</p>
          </div>
          <dl className="flex flex-col gap-2">
            <div>
              <dt className="text-xs text-muted-foreground">Terraform address</dt>
              <dd className="font-mono text-xs break-all text-navy">{node.tf_address}</dd>
            </div>
            {Object.entries(node.attributes).map(([key, value]) => (
              <div key={key}>
                <dt className="text-xs text-muted-foreground">{key.replace(/_/g, " ")}</dt>
                <dd className="font-mono text-xs text-navy">{String(value)}</dd>
              </div>
            ))}
          </dl>
          <div>
            <h3 className="mb-1 text-xs font-semibold tracking-wider text-muted-foreground uppercase">
              Connections
            </h3>
            {(() => {
              const links = (graph?.edges ?? []).filter((e) => e.from === node.id || e.to === node.id);
              if (links.length === 0) return <p className="text-xs text-muted-foreground">None.</p>;
              return (
                <ul className="flex flex-col gap-1">
                  {links.map((e) => {
                    const outgoing = e.from === node.id;
                    const other = byId.get(outgoing ? e.to : e.from);
                    return (
                      <li key={`${e.from}>${e.to}>${e.kind}`} className="text-xs text-navy">
                        {outgoing ? "To" : "From"} {other ? nodeName(other) : "another component"}
                        <span className="text-muted-foreground">
                          {" "}
                          · {e.kind}
                          {e.port ? ` :${e.port}` : ""}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              );
            })()}
          </div>
          <Button asChild variant="outline" size="sm">
            <Link to={sourceLink(projectId, versionId, node)}>View source in Files</Link>
          </Button>
        </div>
      ) : (
        <div className="p-2">
          <p className="px-2 pb-2 text-xs text-muted-foreground">
            Select a component in the diagram, or choose one here.
          </p>
          <ul>
            {nodes
              .filter((n) => layer === "all" || n.layer === layer)
              .map((n) => (
                <li key={n.id}>
                  <button
                    type="button"
                    onClick={() => onSelect(n.id)}
                    className="w-full rounded px-2 py-1.5 text-left text-xs text-navy hover:bg-secondary focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                  >
                    {nodeName(n)}
                  </button>
                </li>
              ))}
          </ul>
        </div>
      )}
    </aside>
  );
}

function Chip({ tone, children }: { tone: "good" | "bad" | "wait"; children: React.ReactNode }) {
  const Icon = tone === "good" ? CircleCheck : tone === "bad" ? Ban : Loader2;
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium",
        tone === "good" && "border-primary/30 bg-accent text-primary",
        tone === "bad" && "border-red-200 bg-red-50 text-destructive",
        tone === "wait" && "bg-secondary text-muted-foreground",
      )}
    >
      <Icon className="size-3.5" aria-hidden="true" />
      {children}
    </span>
  );
}

function DiagramView({
  me,
  onSignOut,
  project,
  versionId,
  versionLabel,
  diagram,
}: {
  me: Me;
  onSignOut: () => void;
  project: Project;
  versionId: string;
  versionLabel: string;
  diagram: Diagram;
}) {
  const { api } = useAuth();
  const queryClient = useQueryClient();
  const isConsultant = me.roles.includes("consultant");
  const [zoom, setZoom] = useState(1);
  const [layer, setLayer] = useState<Layer | "all">("all");
  const [selected, setSelected] = useState<string | null>(null);
  const viewport = useRef<HTMLDivElement | null>(null);

  const preview = useQuery({
    queryKey: ["diagram-preview", project.id, versionId, diagram.job_id],
    queryFn: () => fetchPreview(api, project.id, versionId),
    enabled: diagram.preview_available,
  });
  const graph = useQuery({
    queryKey: ["graph", project.id, versionId],
    queryFn: () => fetchGraph(api, project.id, versionId),
    enabled: diagram.preview_available,
  });

  const regenerate = useMutation({
    mutationFn: () => requestDiagram(api, project.id, versionId),
    onSuccess: () => {
      setSelected(null);
      void queryClient.invalidateQueries({ queryKey: ["diagram", project.id, versionId] });
    },
  });
  const download = useMutation({
    mutationFn: (format: "drawio" | "svg") =>
      requestDiagramDownload(api, project.id, versionId, format),
    onSuccess: (link) => startDownload(link.url),
  });

  const rendering = diagram.state === "queued" || diagram.state === "running";
  const ready = diagram.state === "ready";
  const parityFailed = ready && diagram.parity === "failed";
  const validationFailed = ready && diagram.validation === "failed";
  const blocked = parityFailed || validationFailed;
  const version = versionLabel;

  const fit = () => {
    const natural = preview.data ? svgSize(preview.data) : null;
    const width = viewport.current?.clientWidth ?? 0;
    if (!natural || width === 0) return setZoom(1);
    setZoom(Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Math.floor((width / natural.width) * 20) / 20)));
  };

  const blockedReason = parityFailed
    ? "Blocked by parity failure"
    : validationFailed
      ? "Blocked by validation failure"
      : rendering
        ? "Available when rendering finishes"
        : "Not available yet";

  const nodeTf = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of graph.data?.nodes ?? []) map.set(n.tf_address, n.id);
    return map;
  }, [graph.data]);

  const footer = (
    <>
      <p className="text-sm text-muted-foreground">
        {rendering
          ? "Rendering the diagram"
          : blocked
            ? "Export is blocked"
            : ready
              ? "Diagram checks passed"
              : "No diagram yet"}
      </p>
      <Button asChild>
        <Link to={`/projects/${project.id}/versions/${versionId}/estimate`}>
          Continue to Estimate
          <ArrowRight className="size-4" aria-hidden="true" />
        </Link>
      </Button>
    </>
  );

  return (
    <ProjectWorkspace
      me={me}
      onSignOut={onSignOut}
      project={project}
      stage={3}
      versionId={versionId}
      blockedStages={blocked ? [3] : []}
      footer={footer}
    >
      <div className="mx-auto flex max-w-7xl flex-col gap-5">
        <header className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="text-[11px] font-semibold tracking-widest text-primary uppercase">
              Architecture diagram
            </p>
            <h1 className="text-2xl font-semibold tracking-tight text-navy">Stage 3 of 8: Diagram</h1>
            <p className="mt-1 text-sm text-muted-foreground">
              Drawn from the same architecture graph as the Terraform, so the two always describe
              the same resources.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2" aria-label="Diagram status">
            {ready ? (
              <>
                <Chip tone={diagram.validation === "passed" ? "good" : "bad"}>
                  {diagram.validation === "passed" ? "Diagram valid" : "Diagram invalid"}
                </Chip>
                <Chip tone={diagram.parity === "passed" ? "good" : "bad"}>
                  {diagram.parity === "passed" ? "Parity passed" : "Parity failed"}
                </Chip>
              </>
            ) : (
              <Chip tone="wait">{rendering ? "Rendering" : "No diagram yet"}</Chip>
            )}
          </div>
        </header>

        {parityFailed || validationFailed ? (
          <section
            role="alert"
            aria-label="Why export is blocked"
            className="flex flex-col gap-3 rounded-lg border border-red-200 bg-red-50 p-4"
          >
            <div className="flex items-start gap-3">
              <CircleAlert className="mt-0.5 size-5 shrink-0 text-destructive" aria-hidden="true" />
              <div>
                <h2 className="text-sm font-semibold text-destructive">
                  {parityFailed
                    ? `Parity check failed. The diagram and the Terraform project for ${version} do not match, so export and diagram download are blocked.`
                    : `The diagram for ${version} did not pass validation, so export and diagram download are blocked.`}
                </h2>
                <p className="mt-1 text-sm text-navy">
                  Both are generated from the same architecture graph, so a mismatch means the
                  render needs to run again. If it persists after regenerating, the template or
                  renderer needs a fix from the platform team. You cannot correct a diagram by
                  editing it.
                </p>
              </div>
            </div>
            {isConsultant ? (
              <div>
                <Button
                  variant="outline"
                  disabled={regenerate.isPending}
                  onClick={() => regenerate.mutate()}
                >
                  {regenerate.isPending ? (
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <RefreshCw className="size-4" aria-hidden="true" />
                  )}
                  Regenerate
                </Button>
                {regenerate.isError ? (
                  <p role="alert" className="mt-2 text-xs text-destructive">
                    {problem(regenerate.error, "The diagram could not be requested.")}
                  </p>
                ) : null}
              </div>
            ) : null}
          </section>
        ) : null}

        {parityFailed && diagram.mismatches.length > 0 ? (
          <section aria-labelledby="mismatch-heading" className="rounded-lg border bg-card">
            <div className="flex items-center gap-2 border-b px-4 py-3">
              <h2 id="mismatch-heading" className="text-sm font-semibold text-navy">
                Mismatches
              </h2>
              <span className="rounded bg-red-50 px-1.5 py-0.5 text-xs font-medium text-destructive">
                {diagram.mismatches.length}
              </span>
            </div>
            <div className="overflow-x-auto">
              <table aria-label="Mismatches" className="w-full text-left text-sm">
                <thead className="border-b bg-secondary/40 text-[11px] tracking-wider text-muted-foreground uppercase">
                  <tr>
                    <th scope="col" className="px-4 py-2.5 font-medium">Type</th>
                    <th scope="col" className="px-4 py-2.5 font-medium">Resource or connection</th>
                    <th scope="col" className="px-4 py-2.5 font-medium">Detail</th>
                    <th scope="col" className="px-4 py-2.5 font-medium">
                      <span className="sr-only">Canvas</span>
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {diagram.mismatches.map((m, i) => {
                    const first = m.subject.split(" -> ")[0].split(":")[0];
                    const target = nodeTf.get(first);
                    return (
                      <tr key={`${m.type}-${m.subject}-${i}`}>
                        <td className="px-4 py-3 font-medium whitespace-nowrap text-destructive">
                          {MISMATCH_LABELS[m.type].title}
                        </td>
                        <td className="px-4 py-3 font-mono text-xs break-all text-navy">{m.subject}</td>
                        <td className="px-4 py-3 text-muted-foreground">
                          {MISMATCH_LABELS[m.type].detail}{" "}
                          <span className="text-xs">({m.where})</span>
                        </td>
                        <td className="px-4 py-3">
                          {target ? (
                            <Button variant="ghost" size="sm" onClick={() => setSelected(target)}>
                              <Focus className="size-4" aria-hidden="true" />
                              Show in canvas
                            </Button>
                          ) : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        ) : null}

        {validationFailed && diagram.validation_problems.length > 0 ? (
          <section aria-label="Validation problems" className="rounded-lg border bg-card p-4">
            <h2 className="mb-1 text-sm font-semibold text-navy">Validation problems</h2>
            <ul className="list-disc pl-5 text-sm text-muted-foreground">
              {diagram.validation_problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          </section>
        ) : null}

        {diagram.state === "failed" ? (
          <section role="alert" className="flex flex-col gap-3 rounded-lg border border-red-200 bg-red-50 p-4">
            <p className="text-sm text-destructive">
              <strong>The diagram could not be rendered.</strong> {diagram.error ?? ""}
            </p>
            {isConsultant ? (
              <div>
                <Button variant="outline" disabled={regenerate.isPending} onClick={() => regenerate.mutate()}>
                  <RefreshCw className="size-4" aria-hidden="true" />
                  Regenerate
                </Button>
              </div>
            ) : null}
          </section>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2">
          <div className="flex flex-wrap items-center gap-3">
            <div role="group" aria-label="Zoom" className="flex items-center gap-1">
              <Button
                variant="ghost"
                size="sm"
                aria-label="Zoom out"
                disabled={zoom <= ZOOM_MIN}
                onClick={() => setZoom((z) => Math.max(ZOOM_MIN, z - ZOOM_STEP))}
              >
                <ZoomOut className="size-4" aria-hidden="true" />
              </Button>
              <span aria-live="polite" className="w-12 text-center text-xs tabular-nums text-navy">
                {Math.round(zoom * 100)}%
              </span>
              <Button
                variant="ghost"
                size="sm"
                aria-label="Zoom in"
                disabled={zoom >= ZOOM_MAX}
                onClick={() => setZoom((z) => Math.min(ZOOM_MAX, z + ZOOM_STEP))}
              >
                <ZoomIn className="size-4" aria-hidden="true" />
              </Button>
              <Button variant="ghost" size="sm" onClick={fit}>
                Fit
              </Button>
            </div>
            <div role="group" aria-label="Layer filter" className="flex items-center gap-1">
              {(["all", ...LAYERS] as const).map((l) => (
                <button
                  key={l}
                  type="button"
                  aria-pressed={layer === l}
                  onClick={() => setLayer(l)}
                  className={cn(
                    "rounded-md px-2.5 py-1 text-xs font-medium capitalize focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                    layer === l ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:bg-secondary",
                  )}
                >
                  {l}
                </button>
              ))}
            </div>
          </div>
          {isConsultant ? (
            <div className="flex items-center gap-2">
              {(["drawio", "svg"] as const).map((format) => (
                <Button
                  key={format}
                  variant="outline"
                  size="sm"
                  disabled={!diagram.downloads_allowed || download.isPending}
                  title={diagram.downloads_allowed ? undefined : blockedReason}
                  onClick={() => download.mutate(format)}
                >
                  {diagram.downloads_allowed ? (
                    <Download className="size-4" aria-hidden="true" />
                  ) : (
                    <Lock className="size-4" aria-hidden="true" />
                  )}
                  {format === "drawio" ? "Download .drawio" : "Download SVG"}
                </Button>
              ))}
            </div>
          ) : null}
        </div>
        {!diagram.downloads_allowed && isConsultant ? (
          <p className="-mt-3 text-xs text-muted-foreground">{blockedReason}.</p>
        ) : null}
        {download.isError ? (
          <p role="alert" className="text-xs text-destructive">
            {problem(download.error, "The download could not be started.")}
          </p>
        ) : null}

        <div className="flex flex-col gap-4 lg:flex-row">
          <div ref={viewport} className="relative min-w-0 flex-1">
            {rendering ? (
              <div
                role="status"
                className="flex min-h-80 flex-col items-center justify-center gap-3 rounded-lg border bg-card p-8 text-center"
              >
                <Loader2 className="size-8 animate-spin text-primary" aria-hidden="true" />
                <h2 className="text-base font-semibold text-navy">Rendering the diagram</h2>
                <p className="max-w-sm text-sm text-muted-foreground">
                  Drawing the architecture graph and checking it against the Terraform resources.
                  This page updates when it finishes.
                </p>
                <div className="h-1.5 w-56 overflow-hidden rounded-full bg-secondary" aria-hidden="true">
                  <div className="h-full w-1/3 animate-pulse rounded-full bg-primary" />
                </div>
              </div>
            ) : preview.data ? (
              <DiagramCanvas
                svg={preview.data}
                zoom={zoom}
                layer={layer}
                selected={selected}
                onSelect={setSelected}
                className="max-h-[70vh]"
              />
            ) : preview.isPending && diagram.preview_available ? (
              <p role="status" className="p-6 text-sm text-muted-foreground">
                Loading the diagram…
              </p>
            ) : preview.isError ? (
              <p role="alert" className="p-6 text-sm text-destructive">
                {problem(preview.error, "The diagram could not be loaded.")}
              </p>
            ) : (
              <div className="flex min-h-80 flex-col items-center justify-center gap-2 rounded-lg border border-dashed bg-card p-8 text-center">
                <h2 className="text-base font-semibold text-navy">No diagram yet</h2>
                <p className="max-w-sm text-sm text-muted-foreground">
                  The diagram is drawn when generation finishes. Generate the project from the
                  Architecture stage first.
                </p>
              </div>
            )}
          </div>
          {diagram.preview_available ? (
            <Inspector
              projectId={project.id}
              versionId={versionId}
              graph={graph.data}
              selected={selected}
              layer={layer}
              onSelect={setSelected}
            />
          ) : null}
        </div>
      </div>
    </ProjectWorkspace>
  );
}

function DiagramLoader({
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
  const versionQuery = useQuery({
    queryKey: ["version", project.id, versionId],
    queryFn: () => fetchVersion(api, project.id, versionId),
  });
  const diagram = useQuery({
    queryKey: ["diagram", project.id, versionId],
    queryFn: () => fetchDiagram(api, project.id, versionId),
    refetchInterval: (q) =>
      q.state.data?.state === "queued" || q.state.data?.state === "running" ? 2000 : false,
  });

  if (diagram.isPending || versionQuery.isPending) {
    return <StatusCard busy title="Loading diagram" body="Opening the architecture diagram…" />;
  }
  if (diagram.isError || versionQuery.isError) {
    const failure = diagram.error ?? versionQuery.error;
    const notFound = failure instanceof ApiError && failure.status === 404;
    return (
      <StatusCard
        title={notFound ? "Version not found" : "We couldn't open the diagram"}
        body={notFound ? "It may belong to another project." : "Please try again."}
      >
        {notFound ? null : <Button onClick={() => void diagram.refetch()}>Try again</Button>}
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions/${versionId}/architecture`}>
            Back to Architecture
          </Link>
        </Button>
      </StatusCard>
    );
  }
  return (
    <DiagramView
      me={me}
      onSignOut={onSignOut}
      project={project}
      versionId={versionId}
      versionLabel={versionQuery.data.label}
      diagram={diagram.data}
    />
  );
}

/** Diagram stage (Stitch "Diagram Stage - Full Screen Architecture Canvas" and "Parity Mismatch"). */
export function DiagramPage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectLoader>
      {(project) => <DiagramLoader me={me} onSignOut={onSignOut} project={project} />}
    </ProjectLoader>
  );
}
