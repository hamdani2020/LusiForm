import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  CircleAlert,
  Clock,
  GitCompareArrows,
  Loader2,
  RefreshCw,
  Undo2,
  Workflow,
} from "lucide-react";
import { Link, useNavigate, useParams } from "react-router";

import { ApiError } from "@/api/client";
import { fetchGeneration, isActive, requestGeneration, type Job } from "@/api/generation";
import type { Me } from "@/api/me";
import { fetchCurrentTemplate, type Project } from "@/api/projects";
import { fetchVersion, updateParameters, type Version } from "@/api/versions";
import { useAuth } from "@/auth/context";
import { ProjectLoader } from "@/components/ProjectGate";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import {
  changesBetween,
  displayValue,
  MODULE_ORDER,
  MODULE_TITLES,
  specOf,
  toForm,
  toParams,
  validateAll,
  type FormValues,
  type ParamSpec,
  type Params,
  type TemplateParameterSchema,
} from "@/lib/parameterSchema";
import { cn } from "@/lib/utils";

/** Stages whose output is out of date while parameter changes are unapplied. */
const STALE_STAGES = [3, 4, 5] as const;
const POLL_MS = 2000;

const fieldId = (path: string) => `param-${path.replace(".", "-")}`;

function ParameterField({
  path,
  spec,
  value,
  error,
  savedValue,
  disabled,
  onChange,
}: {
  path: string;
  spec: ParamSpec;
  value: string;
  error?: string;
  savedValue: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const id = fieldId(path);
  const changed = value.trim() !== savedValue.trim();
  const range =
    spec.minimum !== undefined && spec.maximum !== undefined
      ? `Allowed: ${spec.minimum} to ${spec.maximum}`
      : undefined;
  const describedBy = [error ? `${id}-error` : null, range ? `${id}-hint` : null]
    .filter(Boolean)
    .join(" ");

  let control: ReactNode;
  if (spec.enum && spec.enum.length === 2 && spec.type === "integer") {
    control = (
      <div
        role="radiogroup"
        aria-labelledby={`${id}-label`}
        className="inline-flex rounded-md border bg-secondary p-0.5"
      >
        {spec.enum.map((option, index, all) => {
          const text = String(option);
          const selected = value === text;
          const move = (step: number) => {
            const next = String(all[(index + step + all.length) % all.length]);
            onChange(next);
            // Focus follows the selection, as in a native radio group.
            document.getElementById(`${id}-${next}`)?.focus();
          };
          return (
            <button
              key={text}
              id={`${id}-${text}`}
              type="button"
              role="radio"
              aria-checked={selected}
              // One tab stop for the group (the selected option); arrow keys move within it.
              tabIndex={selected ? 0 : -1}
              disabled={disabled}
              onClick={() => onChange(text)}
              onKeyDown={(e) => {
                if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                  e.preventDefault();
                  move(1);
                } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                  e.preventDefault();
                  move(-1);
                }
              }}
              className={cn(
                "rounded px-3 py-1 text-sm font-medium focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
                selected ? "bg-card text-primary shadow-sm" : "text-muted-foreground",
              )}
            >
              {displayValue(path, text)}
            </button>
          );
        })}
      </div>
    );
  } else if (spec.enum) {
    control = (
      <Select
        id={id}
        value={value}
        disabled={disabled}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy || undefined}
        onChange={(e) => onChange(e.target.value)}
      >
        {spec.enum.map((option) => (
          <option key={String(option)} value={String(option)}>
            {displayValue(path, String(option))}
          </option>
        ))}
      </Select>
    );
  } else {
    control = (
      <Input
        id={id}
        inputMode="numeric"
        autoComplete="off"
        value={value}
        disabled={disabled}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy || undefined}
        onChange={(e) => onChange(e.target.value)}
      />
    );
  }

  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex items-baseline justify-between gap-2">
        <label
          id={`${id}-label`}
          htmlFor={spec.enum && spec.enum.length === 2 && spec.type === "integer" ? undefined : id}
          className="text-sm font-medium text-navy"
        >
          {spec.title}
        </label>
        {range ? (
          <span id={`${id}-hint`} className="text-xs text-muted-foreground">
            {range}
          </span>
        ) : null}
      </div>
      {control}
      {changed ? (
        <p className="flex items-center gap-2 text-xs text-warning">
          <span>
            Changed: {displayValue(path, savedValue)} → {displayValue(path, value.trim())}
          </span>
          {!disabled ? (
            <button
              type="button"
              onClick={() => onChange(savedValue)}
              className="font-medium underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              aria-label={`Undo change to ${spec.title}`}
            >
              Undo
            </button>
          ) : null}
        </p>
      ) : null}
      {error ? (
        <p id={`${id}-error`} role="alert" className="flex items-center gap-1 text-xs text-destructive">
          <CircleAlert className="size-3.5 shrink-0" aria-hidden="true" />
          {error}
        </p>
      ) : null}
    </div>
  );
}

function GenerationBanner({
  job,
  version,
  canEdit,
  onRetry,
  retrying,
}: {
  job: Job | null;
  version: Version;
  canEdit: boolean;
  onRetry: () => void;
  retrying: boolean;
}) {
  if (job === null) {
    return (
      <div role="status" className="flex items-center justify-between gap-3 rounded-lg border bg-card p-4">
        <p className="text-sm text-muted-foreground">
          No generation has run for {version.label} yet.
        </p>
        {canEdit ? (
          <Button size="sm" onClick={onRetry} disabled={retrying}>
            Generate
          </Button>
        ) : null}
      </div>
    );
  }
  if (isActive(job)) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex items-center gap-3 rounded-lg border border-primary/30 bg-accent/60 p-4 text-sm text-navy"
      >
        <Loader2 className="size-4 animate-spin text-primary" aria-hidden="true" />
        <span>
          <strong className="font-semibold">Generating {version.label}.</strong>{" "}
          {job.status === "queued"
            ? "Waiting for a worker to pick it up."
            : "Building the graph and the Terraform project."}
        </span>
      </div>
    );
  }
  if (job.status === "failed") {
    return (
      <div
        role="alert"
        className="flex items-center justify-between gap-3 rounded-lg border border-destructive/40 bg-card p-4"
      >
        <p className="text-sm text-destructive">
          <strong className="font-semibold">Generation of {version.label} failed.</strong>{" "}
          {job.error ?? "Please try again."}
        </p>
        {canEdit ? (
          <Button size="sm" variant="outline" onClick={onRetry} disabled={retrying}>
            Try again
          </Button>
        ) : null}
      </div>
    );
  }
  return (
    <p role="status" className="text-xs text-muted-foreground">
      {version.label} is generated.
    </p>
  );
}

interface FormProps {
  me: Me;
  onSignOut: () => void;
  project: Project;
  version: Version;
  schema: TemplateParameterSchema;
  templateVersion: string;
  job: Job | null;
  onRetryGeneration: () => void;
  retrying: boolean;
}

function ArchitectureForm({
  me,
  onSignOut,
  project,
  version,
  schema,
  templateVersion,
  job,
  onRetryGeneration,
  retrying,
}: FormProps) {
  const { api } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const canEdit = me.roles.includes("consultant");

  const saved: FormValues = toForm(schema, version.parameters as Params);
  const [values, setValues] = useState<FormValues>(saved);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const changes = changesBetween(schema, saved, values);
  const clientErrors = validateAll(schema, values);
  const errors = { ...serverErrors, ...clientErrors };
  const invalid = Object.keys(clientErrors).length > 0;
  const stale = changes.length > 0;

  const regenerate = useMutation({
    mutationFn: () => updateParameters(api, project.id, version.id, toParams(schema, values)),
    onSuccess: async (result) => {
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      await queryClient.invalidateQueries({ queryKey: ["versions", project.id] });
      void navigate(`/projects/${project.id}/versions/${result.version.id}/architecture`);
    },
    onError: (err) => {
      const next: Record<string, string> = {};
      if (err instanceof ApiError && err.fields.length > 0) {
        for (const f of err.fields) next[f.field] = f.msg;
        setServerErrors(next);
        setFormError("Some parameters were refused. Fix them and try again.");
      } else {
        setFormError(
          err instanceof ApiError && err.status === 403
            ? "Your role cannot change parameters."
            : "The new version could not be created. Please try again.",
        );
      }
    },
  });

  function change(path: string, value: string) {
    setValues((current) => ({ ...current, [path]: value }));
    setServerErrors((current) => {
      if (!(path in current)) return current;
      const rest = { ...current };
      delete rest[path];
      return rest;
    });
    setFormError(null);
  }

  function revert() {
    setValues(saved);
    setServerErrors({});
    setFormError(null);
  }

  const modules = MODULE_ORDER.filter((m) => m in schema.properties);
  const generated = job?.status === "succeeded";

  const footer = (
    <>
      <div className="flex items-center gap-4 text-xs text-muted-foreground">
        <span>Template: Startup Reference Architecture {templateVersion}</span>
        <span
          className={cn("flex items-center gap-1.5 font-medium", stale && "text-warning")}
          data-testid="unapplied-status"
        >
          {stale ? <span className="size-2 rounded-full bg-amber-500" aria-hidden="true" /> : null}
          {stale
            ? `Status: ${changes.length} unapplied ${changes.length === 1 ? "change" : "changes"}`
            : "Status: no unapplied changes"}
        </span>
      </div>
      {generated && !stale ? (
        <Button asChild>
          <Link to={`/projects/${project.id}/versions/${version.id}/estimate`}>
            Continue to Estimate
            <ArrowRight className="size-4" aria-hidden="true" />
          </Link>
        </Button>
      ) : (
        <Button
          disabled
          title={
            stale ? "Regenerate or revert your changes first" : "Waiting for generation to finish"
          }
        >
          Continue to Estimate
          <ArrowRight className="size-4" aria-hidden="true" />
        </Button>
      )}
    </>
  );

  return (
    <ProjectWorkspace
      me={me}
      onSignOut={onSignOut}
      project={project}
      stage={2}
      versionId={version.id}
      staleStages={stale ? STALE_STAGES : []}
      footer={footer}
    >
      <div className="mx-auto flex max-w-6xl flex-col gap-6">
        <div>
          <p className="text-xs font-semibold tracking-wider text-primary uppercase">
            Architecture
          </p>
          <h1 className="text-2xl font-semibold tracking-tight text-navy">
            Stage 2 of 8: Architecture
          </h1>
          <p className="text-sm text-muted-foreground">
            Review the parameters for {version.label}. Changes create a new version when you
            regenerate.
          </p>
        </div>

        <GenerationBanner
          job={job}
          version={version}
          canEdit={canEdit}
          onRetry={onRetryGeneration}
          retrying={retrying}
        />

        {stale ? (
          <div
            role="status"
            className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-300 bg-amber-50 p-4"
          >
            <div className="flex items-start gap-3">
              <Clock className="mt-0.5 size-5 shrink-0 text-warning" aria-hidden="true" />
              <div>
                <p className="text-sm font-semibold text-navy" data-testid="unapplied-banner">
                  You have {changes.length} unapplied {changes.length === 1 ? "change" : "changes"}.
                </p>
                <p className="text-xs text-muted-foreground">
                  The diagram, estimate and Terraform still reflect {version.label}. Regenerate to
                  create a new version.
                </p>
              </div>
            </div>
            {canEdit ? (
              <div className="flex gap-2">
                <Button variant="outline" size="sm" onClick={revert}>
                  Revert changes
                </Button>
                <Button
                  size="sm"
                  disabled={invalid || regenerate.isPending}
                  onClick={() => regenerate.mutate()}
                >
                  {regenerate.isPending ? (
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <RefreshCw className="size-4" aria-hidden="true" />
                  )}
                  Regenerate
                </Button>
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="grid grid-cols-1 gap-6 xl:grid-cols-[22rem_1fr]">
          <form
            aria-label="Architecture parameters"
            noValidate
            onSubmit={(e) => e.preventDefault()}
            className="flex flex-col gap-5"
          >
            <fieldset disabled={!canEdit} className="flex flex-col gap-5 border-0 p-0">
              <legend className="sr-only">Architecture parameters</legend>
              {modules.map((module) => (
                <section
                  key={module}
                  aria-labelledby={`module-${module}`}
                  className="flex flex-col gap-4 rounded-lg border bg-card p-5"
                >
                  <h2 id={`module-${module}`} className="text-sm font-semibold text-navy">
                    {MODULE_TITLES[module] ?? module}
                  </h2>
                  {Object.keys(schema.properties[module].properties).map((name) => {
                    const path = `${module}.${name}`;
                    return (
                      <ParameterField
                        key={path}
                        path={path}
                        spec={specOf(schema, path)}
                        value={values[path]}
                        savedValue={saved[path]}
                        error={errors[path]}
                        disabled={!canEdit}
                        onChange={(v) => change(path, v)}
                      />
                    );
                  })}
                </section>
              ))}
            </fieldset>

            {canEdit ? (
              <div className="flex flex-col gap-2">
                <div className="flex gap-2">
                  <Button type="button" variant="outline" disabled={!stale} onClick={revert}>
                    <Undo2 className="size-4" aria-hidden="true" />
                    Revert
                  </Button>
                  <Button
                    type="button"
                    disabled={!stale || invalid || regenerate.isPending}
                    onClick={() => regenerate.mutate()}
                  >
                    {regenerate.isPending ? (
                      <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                    ) : (
                      <RefreshCw className="size-4" aria-hidden="true" />
                    )}
                    Regenerate
                  </Button>
                </div>
                {invalid ? (
                  <p className="flex items-center gap-1 text-xs text-destructive">
                    <CircleAlert className="size-3.5" aria-hidden="true" />
                    Fix input validation errors to regenerate
                  </p>
                ) : null}
                {formError ? (
                  <p role="alert" className="text-xs text-destructive">
                    {formError}
                  </p>
                ) : null}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                Only consultants can change parameters. You can read them here.
              </p>
            )}
          </form>

          <div className="flex flex-col gap-4">
            <section
              aria-label="Diagram"
              className="relative flex min-h-80 flex-col items-center justify-center gap-3 rounded-lg border border-dashed bg-card p-8 text-center"
            >
              <Workflow className="size-8 text-muted-foreground" aria-hidden="true" />
              <h2 className="text-base font-semibold text-navy">Architecture diagram</h2>
              <p className="max-w-sm text-sm text-muted-foreground">
                The diagram for {version.label} appears here once the Diagram stage is available.
                It is drawn from the same architecture graph as the Terraform.
              </p>
              {stale ? (
                <p
                  role="status"
                  className="flex items-center gap-1.5 rounded-md bg-amber-50 px-3 py-1.5 text-xs font-medium text-warning"
                >
                  <Clock className="size-3.5" aria-hidden="true" />
                  Out of date. It shows {version.label}. Regenerate to update it.
                </p>
              ) : null}
            </section>

            {stale ? (
              <section aria-labelledby="changes-heading" className="rounded-lg border bg-card p-5">
                <h2
                  id="changes-heading"
                  className="mb-3 flex items-center gap-2 text-sm font-semibold text-navy"
                >
                  <GitCompareArrows className="size-4 text-primary" aria-hidden="true" />
                  Unapplied changes
                </h2>
                <ul className="flex flex-col gap-2 text-sm">
                  {changes.map((c) => (
                    <li key={c.path} className="flex items-center gap-3">
                      <code className="rounded bg-secondary px-1.5 py-0.5 font-mono text-xs text-navy">
                        {c.path}
                      </code>
                      <span className="font-mono text-xs text-muted-foreground">
                        {displayValue(c.path, c.from)}
                      </span>
                      <ArrowRight className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      <span className="font-mono text-xs text-navy">
                        {displayValue(c.path, c.to)}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
          </div>
        </div>
      </div>
    </ProjectWorkspace>
  );
}

function Architecture({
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
  const queryClient = useQueryClient();

  const version = useQuery({
    queryKey: ["version", project.id, versionId],
    queryFn: () => fetchVersion(api, project.id, versionId),
  });
  const template = useQuery({
    queryKey: ["template", "startup", "current"],
    queryFn: () => fetchCurrentTemplate(api),
    staleTime: 5 * 60_000,
  });
  const generation = useQuery({
    queryKey: ["generation", project.id, versionId],
    queryFn: async (): Promise<Job | null> => {
      try {
        return await fetchGeneration(api, project.id, versionId);
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) return null;
        throw err;
      }
    },
    // Poll while a job is queued or running; stop once it has finished.
    refetchInterval: (query) => (isActive(query.state.data ?? undefined) ? POLL_MS : false),
  });
  const retry = useMutation({
    mutationFn: () => requestGeneration(api, project.id, versionId),
    onSuccess: (job) => queryClient.setQueryData(["generation", project.id, versionId], job),
  });

  if (version.isPending || template.isPending) {
    return <StatusCard busy title="Loading architecture" body="Opening the version…" />;
  }
  if (version.isError || template.isError) {
    const notFound = version.error instanceof ApiError && version.error.status === 404;
    return (
      <StatusCard
        title={notFound ? "Version not found" : "We couldn't open this version"}
        body={notFound ? "It may belong to another project." : "Please try again."}
      >
        {notFound ? null : (
          <Button
            onClick={() => {
              void version.refetch();
              void template.refetch();
            }}
          >
            Try again
          </Button>
        )}
        <Button asChild variant="outline">
          <Link to={`/projects/${project.id}/versions`}>Version history</Link>
        </Button>
      </StatusCard>
    );
  }

  return (
    <ArchitectureForm
      // A different version is a different form: nothing carries over between versions.
      key={version.data.id}
      me={me}
      onSignOut={onSignOut}
      project={project}
      version={version.data}
      schema={template.data.schema as unknown as TemplateParameterSchema}
      templateVersion={template.data.template_version}
      job={generation.data ?? null}
      onRetryGeneration={() => retry.mutate()}
      retrying={retry.isPending}
    />
  );
}

/** Architecture stage (Stitch "Architecture Stage - Default" and "- Stale State"). */
export function ArchitecturePage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  return (
    <ProjectLoader>
      {(project) => <Architecture me={me} onSignOut={onSignOut} project={project} />}
    </ProjectLoader>
  );
}
