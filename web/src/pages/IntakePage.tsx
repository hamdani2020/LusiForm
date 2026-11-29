import { useCallback, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  Info,
  Loader2,
  Lock,
  Sparkles,
} from "lucide-react";
import { useForm, useWatch, type UseFormRegisterReturn } from "react-hook-form";
import { Link, useNavigate, useParams } from "react-router";

import { ApiError } from "@/api/client";
import { createVersion, fetchIntake, type IntakeDraft } from "@/api/intake";
import type { Me } from "@/api/me";
import { fetchProject, type Project } from "@/api/projects";
import { useAuth } from "@/auth/context";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/input";
import { regionLabel } from "@/content/regions";
import { useDraftSaver } from "@/hooks/useDraftSaver";
import {
  completeCount,
  enumValues,
  FIELD_NAMES,
  intakeResolver,
  isComplete,
  LABELS,
  NOTES_MAX_LENGTH,
  REQUIRED_COUNT,
  toPayload,
  toValues,
  validateField,
  type FieldName,
  type IntakeValues,
} from "@/lib/intakeSchema";
import { timeAgo } from "@/lib/time";
import { cn } from "@/lib/utils";

/** The suggestion id stored in the draft when the consultant dismisses the AZ suggestion. */
export const AZ_SUGGESTION = "network.az_count";

const WORKLOAD_LABELS: Record<string, string> = {
  saas_web_app_api: "SaaS web app or API",
  customer_portal_spa_backend: "Customer portal or SPA backend",
  internal_tool: "Internal tool",
  mobile_app_backend: "Mobile app backend",
};

const SENSITIVITY_LABELS: Record<string, string> = {
  public: "Public",
  internal: "Internal",
  confidential: "Confidential",
};

function Section({ n, title, aside, children }: { n: number; title: string; aside?: string; children: ReactNode }) {
  const id = `section-${n}`;
  return (
    <section aria-labelledby={id} className="rounded-lg border bg-card">
      <div className="flex items-center justify-between border-b px-6 py-4">
        <div className="flex items-center gap-3">
          <span
            aria-hidden="true"
            className="flex size-6 items-center justify-center rounded-full bg-accent font-mono text-xs font-semibold text-primary"
          >
            {n}
          </span>
          <h2 id={id} className="text-base font-semibold text-navy">
            {title}
          </h2>
        </div>
        {aside ? <span className="text-xs text-muted-foreground">{aside}</span> : null}
      </div>
      <div className="flex flex-col gap-5 p-6">{children}</div>
    </section>
  );
}

/** A labelled field with a hint and an error tied to the control by id. */
function Field({
  name,
  label,
  required,
  hint,
  error,
  children,
}: {
  name: string;
  label: string;
  required?: boolean;
  hint?: string;
  error?: string;
  children: (describedBy: string | undefined) => ReactNode;
}) {
  const hintId = `${name}-hint`;
  const errorId = `${name}-error`;
  const describedBy = [error ? errorId : null, hint ? hintId : null].filter(Boolean).join(" ");
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={name} className="text-sm font-medium text-navy">
        {label}
        {required ? (
          <span aria-hidden="true" className="ml-0.5 text-destructive">
            *
          </span>
        ) : null}
        {required ? <span className="sr-only">, required</span> : null}
      </label>
      {children(describedBy || undefined)}
      {error ? (
        <p id={errorId} role="alert" className="flex items-center gap-1 text-xs text-destructive">
          <CircleAlert className="size-3.5 shrink-0" aria-hidden="true" />
          {error}
        </p>
      ) : null}
      {hint ? (
        <p id={hintId} className="text-xs text-muted-foreground">
          {hint}
        </p>
      ) : null}
    </div>
  );
}

function WithUnit({ unit, children }: { unit: string; children: ReactNode }) {
  return (
    <div className="relative">
      {children}
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground"
      >
        {unit}
      </span>
    </div>
  );
}

interface FormProps {
  me: Me;
  onSignOut: () => void;
  project: Project;
  draft: IntakeDraft;
}

function IntakeForm({ me, onSignOut, project, draft }: FormProps) {
  const { api } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const canEdit = me.roles.includes("consultant");

  const {
    register,
    control,
    getValues,
    trigger,
    setFocus,
    formState: { errors },
  } = useForm<IntakeValues>({
    resolver: intakeResolver,
    mode: "onChange",
    defaultValues: toValues(draft.intake),
  });
  const values = useWatch({ control });
  const current = { ...toValues({}), ...values } as IntakeValues;

  const [dismissed, setDismissed] = useState<string[]>(draft.dismissed_suggestions);
  const [accepted, setAccepted] = useState(false);

  // True once the server holds notes, so emptying the field clears them.
  const serverHasNotes = useRef(typeof draft.intake.notes === "string" && draft.intake.notes !== "");
  const getPayload = useCallback(() => {
    const payload = toPayload(getValues(), serverHasNotes.current);
    if (typeof payload.notes === "string") serverHasNotes.current = true;
    else if (payload.notes === null) serverHasNotes.current = false;
    return payload;
  }, [getValues]);
  const saver = useDraftSaver({
    api,
    projectId: project.id,
    getPayload,
    initialSavedAt: draft.updated_at,
    initialSavedBy: draft.updated_by_name,
    enabled: canEdit,
  });

  const complete = completeCount(current);
  const remaining = REQUIRED_COUNT - complete;
  const allValid = isComplete(current);

  const field = (name: FieldName): UseFormRegisterReturn =>
    register(name, { onChange: saver.schedule, onBlur: () => void saver.flush() });
  const message = (name: FieldName) => errors[name]?.message;
  const invalid = (name: FieldName) => (errors[name] ? true : undefined);

  const [createError, setCreateError] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: async () => {
      setCreateError(null);
      const valid = await trigger();
      if (!valid) {
        const first = FIELD_NAMES.find((n) => validateField(n, getValues(n)) !== null);
        if (first) setFocus(first);
        throw new Error("invalid");
      }
      if (!(await saver.flush())) throw new Error("save-failed");
      return createVersion(api, project.id);
    },
    onSuccess: async (version) => {
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      await queryClient.invalidateQueries({ queryKey: ["versions", project.id] });
      // On to stage 2, which shows the new version's generation progress.
      void navigate(`/projects/${project.id}/versions/${version.id}/architecture`);
    },
    onError: (err) => {
      if (!(err instanceof Error) || err.message === "invalid") return;
      if (err.message === "save-failed") {
        setCreateError("The draft could not be saved, so no version was created.");
      } else if (err instanceof ApiError && err.fields.length > 0) {
        setCreateError(err.message);
      } else if (err instanceof ApiError && err.status === 403) {
        setCreateError("Your role cannot create versions.");
      } else if (err instanceof ApiError && err.status === 409) {
        setCreateError("No template version is available in this environment.");
      } else {
        setCreateError("The version could not be created. Please try again.");
      }
    },
  });

  const showAzSuggestion =
    current.availability_target === "99.9" && !dismissed.includes(AZ_SUGGESTION);
  const azDismissed = dismissed.includes(AZ_SUGGESTION);

  async function dismiss() {
    const next = [...dismissed, AZ_SUGGESTION];
    setDismissed(next);
    setAccepted(false);
    await saver.saveDismissed(next);
  }
  async function undoDismiss() {
    const next = dismissed.filter((d) => d !== AZ_SUGGESTION);
    setDismissed(next);
    await saver.saveDismissed(next);
  }

  const notesLength = current.notes.length;
  const readOnly = !canEdit;

  let saveText: ReactNode;
  if (saver.status === "saving") {
    saveText = (
      <>
        <Loader2 className="size-4 animate-spin" aria-hidden="true" />
        Saving…
      </>
    );
  } else if (saver.status === "error") {
    saveText = (
      <span role="alert" className="flex items-center gap-2 text-destructive">
        <CircleAlert className="size-4" aria-hidden="true" />
        {saver.errorMessage}
      </span>
    );
  } else if (saver.savedAt) {
    saveText = (
      <>
        <CheckCircle2 className="size-4 text-success" aria-hidden="true" />
        Draft saved {timeAgo(saver.savedAt)}
        {saver.savedBy ? ` by ${saver.savedBy}` : ""}
      </>
    );
  } else {
    saveText = "Not saved yet";
  }

  const footer = (
    <>
      <div
        role="status"
        aria-live="polite"
        className="flex items-center gap-2 text-xs text-muted-foreground"
        data-testid="save-status"
      >
        {saveText}
      </div>
      {canEdit ? (
        <div className="flex items-center gap-3">
          {createError ? (
            <span role="alert" className="text-xs text-destructive">
              {createError}
            </span>
          ) : !allValid ? (
            <span className="text-xs text-muted-foreground">
              Complete the {remaining} remaining required {remaining === 1 ? "field" : "fields"} to
              continue
            </span>
          ) : null}
          <Button variant="outline" onClick={() => void saver.flush()}>
            Save draft
          </Button>
          <Button disabled={!allValid || create.isPending} onClick={() => create.mutate()}>
            {create.isPending ? (
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            ) : null}
            Create version and continue
            <ArrowRight className="size-4" aria-hidden="true" />
          </Button>
        </div>
      ) : (
        <span className="text-xs text-muted-foreground">
          Only consultants can edit the intake. You can read it here.
        </span>
      )}
    </>
  );

  return (
    <ProjectWorkspace me={me} onSignOut={onSignOut} project={project} stage={1} footer={footer}>
      <form
        onSubmit={(e) => e.preventDefault()}
        noValidate
        aria-label="Intake"
        className="mx-auto flex max-w-3xl flex-col gap-6"
      >
        <div className="flex flex-col gap-4">
          <div>
            <p className="text-xs font-semibold tracking-wider text-primary uppercase">
              Requirement synthesis
            </p>
            <h1 className="text-2xl font-semibold tracking-tight text-navy">Stage 1 of 8: Intake</h1>
            <p className="text-sm text-muted-foreground">Describe the customer workload.</p>
          </div>
          <div className="rounded-lg border bg-card p-4">
            <div className="mb-2 flex items-center justify-between text-xs">
              <span className="font-medium text-muted-foreground">Required fields</span>
              <span className="font-medium text-navy" data-testid="progress-text">
                {complete} of {REQUIRED_COUNT} complete
              </span>
            </div>
            <div
              role="progressbar"
              aria-label="Required fields complete"
              aria-valuemin={0}
              aria-valuemax={REQUIRED_COUNT}
              aria-valuenow={complete}
              className="h-1.5 overflow-hidden rounded-full bg-secondary"
            >
              <div
                className="h-full rounded-full bg-primary transition-all"
                style={{ width: `${(complete / REQUIRED_COUNT) * 100}%` }}
              />
            </div>
            {remaining > 0 ? (
              <p className="mt-2 text-xs text-muted-foreground">
                {remaining} required {remaining === 1 ? "field needs" : "fields need"} attention
              </p>
            ) : null}
          </div>
        </div>

        <fieldset disabled={readOnly} className="flex flex-col gap-6 border-0 p-0">
          <legend className="sr-only">Intake answers</legend>

          <Section n={1} title="Workload Specification">
            <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
              <Field
                name="workload_type"
                label={LABELS.workload_type}
                required
                hint="Sets the ingress layout and container sizing presets."
                error={message("workload_type")}
              >
                {(describedBy) => (
                  <Select
                    id="workload_type"
                    aria-invalid={invalid("workload_type")}
                    aria-describedby={describedBy}
                    {...field("workload_type")}
                  >
                    <option value="">Select a workload type</option>
                    {enumValues("workload_type").map((v) => (
                      <option key={v} value={v}>
                        {WORKLOAD_LABELS[v] ?? v}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>

              <Field
                name="region"
                label={LABELS.region}
                hint="Set when the project was created. To use another region, start a new project."
              >
                {(describedBy) => (
                  <div className="relative">
                    <Input
                      id="region"
                      readOnly
                      value={regionLabel(project.region)}
                      aria-describedby={describedBy}
                      className="bg-secondary pr-20 text-muted-foreground"
                    />
                    <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center gap-1 text-xs text-muted-foreground">
                      <Lock className="size-3" aria-hidden="true" />
                      Locked
                    </span>
                  </div>
                )}
              </Field>
            </div>
          </Section>

          <Section n={2} title="Traffic & Volume">
            <div className="grid grid-cols-1 gap-5 md:grid-cols-3">
              <Field
                name="expected_users"
                label={LABELS.expected_users}
                required
                hint="Monthly active user estimate."
                error={message("expected_users")}
              >
                {(describedBy) => (
                  <WithUnit unit="MAU">
                    <Input
                      id="expected_users"
                      inputMode="numeric"
                      autoComplete="off"
                      className="pr-12"
                      aria-invalid={invalid("expected_users")}
                      aria-describedby={describedBy}
                      {...field("expected_users")}
                    />
                  </WithUnit>
                )}
              </Field>
              <Field
                name="requests_per_day"
                label={LABELS.requests_per_day}
                required
                hint="Average requests across a day."
                error={message("requests_per_day")}
              >
                {(describedBy) => (
                  <WithUnit unit="req/day">
                    <Input
                      id="requests_per_day"
                      inputMode="numeric"
                      autoComplete="off"
                      className="pr-16"
                      aria-invalid={invalid("requests_per_day")}
                      aria-describedby={describedBy}
                      {...field("requests_per_day")}
                    />
                  </WithUnit>
                )}
              </Field>
              <Field
                name="peak_multiplier"
                label={LABELS.peak_multiplier}
                required
                hint="Ratio of peak to average demand."
                error={message("peak_multiplier")}
              >
                {(describedBy) => (
                  <WithUnit unit="×">
                    <Input
                      id="peak_multiplier"
                      inputMode="decimal"
                      autoComplete="off"
                      className="pr-8"
                      aria-invalid={invalid("peak_multiplier")}
                      aria-describedby={describedBy}
                      {...field("peak_multiplier")}
                    />
                  </WithUnit>
                )}
              </Field>
            </div>
          </Section>

          <Section n={3} title="High Availability & Resiliency">
            <Field
              name="availability_target"
              label={LABELS.availability_target}
              required
              hint="A design target used to size the architecture. It is not an uptime guarantee."
              error={message("availability_target")}
            >
              {(describedBy) => (
                <Select
                  id="availability_target"
                  className="md:w-72"
                  aria-invalid={invalid("availability_target")}
                  aria-describedby={describedBy}
                  {...field("availability_target")}
                >
                  <option value="">Select a target</option>
                  {enumValues("availability_target").map((v) => (
                    <option key={v} value={v}>
                      {v}%
                    </option>
                  ))}
                </Select>
              )}
            </Field>

            {showAzSuggestion && !accepted ? (
              <div
                role="group"
                aria-label="Topology recommendation"
                className="flex flex-col gap-3 rounded-lg border border-primary/30 bg-accent/60 p-4 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="flex gap-3">
                  <Sparkles className="mt-0.5 size-5 shrink-0 text-primary" aria-hidden="true" />
                  <div>
                    <p className="text-sm font-semibold text-navy">
                      Suggested: 2 Availability Zones.
                    </p>
                    <p className="text-xs text-muted-foreground">
                      Reason: a 99.9% target needs resources in two zones.
                    </p>
                  </div>
                </div>
                {canEdit ? (
                  <div className="flex shrink-0 gap-2">
                    <Button variant="outline" size="sm" onClick={() => void dismiss()}>
                      Dismiss
                    </Button>
                    <Button size="sm" onClick={() => setAccepted(true)}>
                      Accept
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null}
            {showAzSuggestion && accepted ? (
              <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
                <CheckCircle2 className="size-4 text-success" aria-hidden="true" />
                Two Availability Zones will be used. You can change this on the Architecture stage.
              </p>
            ) : null}
            {current.availability_target === "99.9" && azDismissed ? (
              <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
                <Info className="size-4" aria-hidden="true" />
                Suggestion dismissed. The version will keep one Availability Zone.
                {canEdit ? (
                  <button
                    type="button"
                    onClick={() => void undoDismiss()}
                    className="font-medium text-primary underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                  >
                    Undo
                  </button>
                ) : null}
              </p>
            ) : null}
          </Section>

          <Section n={4} title="Data Sensitivity">
            <div role="radiogroup" aria-labelledby="sensitivity-label" className="flex flex-col gap-2">
              <span id="sensitivity-label" className="text-sm font-medium text-navy">
                {LABELS.data_sensitivity}
                <span aria-hidden="true" className="ml-0.5 text-destructive">
                  *
                </span>
                <span className="sr-only">, required</span>
              </span>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {enumValues("data_sensitivity").map((v) => (
                  <label
                    key={v}
                    className={cn(
                      "flex cursor-pointer items-center gap-2 rounded-md border bg-card px-3 py-2.5 text-sm",
                      current.data_sensitivity === v && "border-primary bg-accent text-primary",
                    )}
                  >
                    <input
                      type="radio"
                      value={v}
                      className="accent-primary"
                      aria-describedby="sensitivity-hint"
                      {...field("data_sensitivity")}
                    />
                    {SENSITIVITY_LABELS[v] ?? v}
                  </label>
                ))}
              </div>
              {message("data_sensitivity") ? (
                <p role="alert" className="flex items-center gap-1 text-xs text-destructive">
                  <CircleAlert className="size-3.5" aria-hidden="true" />
                  {message("data_sensitivity")}
                </p>
              ) : null}
              <p id="sensitivity-hint" className="text-xs text-muted-foreground">
                This records the customer's own classification. Encryption at rest with KMS and TLS
                in transit are applied by the template whatever you choose.
              </p>
            </div>
          </Section>

          <Section n={5} title="Budget Target">
            <Field
              name="budget_ceiling_usd"
              label={`${LABELS.budget_ceiling_usd} (USD)`}
              required
              hint="The estimate stage compares its total with this ceiling."
              error={message("budget_ceiling_usd")}
            >
              {(describedBy) => (
                <div className="relative md:w-72">
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute inset-y-0 left-3 flex items-center text-sm text-muted-foreground"
                  >
                    $
                  </span>
                  <Input
                    id="budget_ceiling_usd"
                    inputMode="decimal"
                    autoComplete="off"
                    className="pr-20 pl-7"
                    aria-invalid={invalid("budget_ceiling_usd")}
                    aria-describedby={describedBy}
                    {...field("budget_ceiling_usd")}
                  />
                  <span
                    aria-hidden="true"
                    className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground"
                  >
                    / month
                  </span>
                </div>
              )}
            </Field>
          </Section>

          <Section n={6} title="Notes (free text)" aside="Optional">
            <Field
              name="notes"
              label={LABELS.notes}
              hint="Notes are treated as data only. They are never used in names or commands."
              error={message("notes")}
            >
              {(describedBy) => (
                <>
                  <textarea
                    id="notes"
                    rows={5}
                    autoComplete="off"
                    aria-invalid={invalid("notes")}
                    aria-describedby={describedBy}
                    className="w-full rounded-md border border-input bg-card px-3 py-2 text-sm placeholder:text-muted-foreground/70 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none aria-[invalid=true]:border-destructive disabled:bg-secondary"
                    {...field("notes")}
                  />
                  <p
                    className={cn(
                      "text-right text-xs",
                      notesLength > NOTES_MAX_LENGTH ? "text-destructive" : "text-muted-foreground",
                    )}
                    aria-live="off"
                  >
                    {notesLength.toLocaleString("en-US")} / {NOTES_MAX_LENGTH.toLocaleString("en-US")}
                  </p>
                </>
              )}
            </Field>
          </Section>
        </fieldset>
      </form>
    </ProjectWorkspace>
  );
}

/** Intake stage page: loads the project and its draft, then shows the form. */
export function IntakePage({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  const { projectId = "" } = useParams();
  const { api } = useAuth();
  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => fetchProject(api, projectId),
  });
  const draft = useQuery({
    queryKey: ["intake", projectId],
    queryFn: () => fetchIntake(api, projectId),
    // The form owns the values once loaded; refetching would not replace them.
    staleTime: Infinity,
    gcTime: 0,
  });

  if (project.isPending || draft.isPending) {
    return <StatusCard busy title="Loading intake" body="Opening the project…" />;
  }
  const notFound =
    (project.error instanceof ApiError && project.error.status === 404) ||
    (draft.error instanceof ApiError && draft.error.status === 404);
  if (project.isError || draft.isError) {
    return (
      <StatusCard
        title={notFound ? "Project not found" : "We couldn't open this project"}
        body={
          notFound
            ? "It may have been removed, or it belongs to another partner."
            : "Please try again."
        }
      >
        {notFound ? null : (
          <Button
            onClick={() => {
              void project.refetch();
              void draft.refetch();
            }}
          >
            Try again
          </Button>
        )}
        <Button asChild variant="outline">
          <Link to="/">Back to projects</Link>
        </Button>
      </StatusCard>
    );
  }
  return <IntakeForm me={me} onSignOut={onSignOut} project={project.data} draft={draft.data} />;
}
