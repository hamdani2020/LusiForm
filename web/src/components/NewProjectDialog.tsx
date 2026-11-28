import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Blocks, Loader2 } from "lucide-react";
import { useNavigate } from "react-router";

import { ApiError } from "@/api/client";
import { createProject, fetchCurrentTemplate } from "@/api/projects";
import { useAuth } from "@/auth/context";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Input, Select } from "@/components/ui/input";
import { REGIONS, regionLabel } from "@/content/regions";

const MAX_LENGTH = 200;

interface Errors {
  name?: string;
  customer_name?: string;
  form?: string;
}

function check(name: string, customer: string): Errors {
  const errors: Errors = {};
  if (!name.trim()) errors.name = "Enter a project name.";
  else if (name.trim().length > MAX_LENGTH) errors.name = `Use ${MAX_LENGTH} characters or fewer.`;
  if (!customer.trim()) errors.customer_name = "Enter the customer name.";
  else if (customer.trim().length > MAX_LENGTH)
    errors.customer_name = `Use ${MAX_LENGTH} characters or fewer.`;
  return errors;
}

/** The "New project" dialog (Stitch "Projects (Empty State)"). Region is fixed per project. */
export function NewProjectDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { api } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [customer, setCustomer] = useState("");
  const [region, setRegion] = useState(REGIONS[0]);
  const [errors, setErrors] = useState<Errors>({});

  const template = useQuery({
    queryKey: ["template", "startup", "current"],
    queryFn: () => fetchCurrentTemplate(api),
    enabled: open,
    staleTime: 5 * 60_000,
  });

  const create = useMutation({
    mutationFn: () =>
      createProject(api, {
        name: name.trim(),
        customer_name: customer.trim(),
        region,
      }),
    onSuccess: async (project) => {
      await queryClient.invalidateQueries({ queryKey: ["projects"] });
      onOpenChange(false);
      void navigate(`/projects/${project.id}/intake`);
    },
    onError: (err) => {
      const next: Errors = {};
      if (err instanceof ApiError && err.fields.length > 0) {
        for (const f of err.fields) {
          if (f.field === "name" || f.field === "customer_name") next[f.field] = f.msg;
        }
      }
      if (!next.name && !next.customer_name) {
        next.form =
          err instanceof ApiError && err.status === 403
            ? "Your role cannot create projects."
            : "The project could not be created. Please try again.";
      }
      setErrors(next);
    },
  });

  function reset(nextOpen: boolean) {
    if (!nextOpen) {
      setName("");
      setCustomer("");
      setRegion(REGIONS[0]);
      setErrors({});
      create.reset();
    }
    onOpenChange(nextOpen);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const found = check(name, customer);
    setErrors(found);
    if (Object.keys(found).length === 0) create.mutate();
  }

  const version = template.data?.template_version;

  return (
    <Dialog open={open} onOpenChange={reset}>
      <DialogContent aria-describedby="new-project-desc">
        <form onSubmit={submit} noValidate>
          <div className="border-b px-6 py-5">
            <DialogTitle>New project</DialogTitle>
            <DialogDescription id="new-project-desc">
              Initialize a new client architecture workspace
            </DialogDescription>
          </div>

          <div className="flex flex-col gap-4 p-6">
            <div className="flex flex-col gap-1.5">
              <label htmlFor="project-name" className="text-xs font-medium text-navy">
                Project name
              </label>
              <Input
                id="project-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Northwind Core API"
                aria-invalid={errors.name ? true : undefined}
                aria-describedby={errors.name ? "project-name-error" : undefined}
                autoComplete="off"
              />
              {errors.name ? (
                <p id="project-name-error" role="alert" className="text-xs text-destructive">
                  {errors.name}
                </p>
              ) : null}
            </div>

            <div className="flex flex-col gap-1.5">
              <label htmlFor="customer-name" className="text-xs font-medium text-navy">
                Customer name
              </label>
              <Input
                id="customer-name"
                value={customer}
                onChange={(e) => setCustomer(e.target.value)}
                placeholder="e.g. Northwind Traders"
                aria-invalid={errors.customer_name ? true : undefined}
                aria-describedby={errors.customer_name ? "customer-name-error" : undefined}
                autoComplete="off"
              />
              {errors.customer_name ? (
                <p id="customer-name-error" role="alert" className="text-xs text-destructive">
                  {errors.customer_name}
                </p>
              ) : null}
            </div>

            <div className="flex flex-col gap-1.5">
              <label htmlFor="project-region" className="text-xs font-medium text-navy">
                Target AWS region
              </label>
              <Select
                id="project-region"
                value={region}
                onChange={(e) => setRegion(e.target.value)}
                aria-describedby="project-region-note"
              >
                {REGIONS.map((r) => (
                  <option key={r} value={r}>
                    {regionLabel(r)}
                  </option>
                ))}
              </Select>
              <p id="project-region-note" className="text-xs text-muted-foreground">
                The region cannot be changed later. Start a new project to use another one.
              </p>
            </div>

            <div className="flex flex-col gap-1 rounded-lg border bg-accent/50 p-3.5">
              <div className="flex items-center gap-2">
                <Blocks className="size-4 shrink-0 text-primary" aria-hidden="true" />
                <span className="text-xs font-semibold text-navy" data-testid="template-line">
                  Template: Startup Reference Architecture{version ? ` ${version}` : ""} (ECS Fargate +
                  RDS PostgreSQL)
                </span>
              </div>
              <p className="pl-6 text-xs leading-relaxed text-muted-foreground">
                One fixed stack: a single VPC, ECS Fargate services, and managed PostgreSQL on RDS.
                You adjust its parameters after intake.
              </p>
            </div>

            {errors.form ? (
              <p role="alert" className="text-sm text-destructive">
                {errors.form}
              </p>
            ) : null}
          </div>

          <div className="flex items-center justify-end gap-3 border-t bg-secondary/40 px-6 py-4">
            <Button type="button" variant="outline" onClick={() => reset(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={create.isPending}>
              {create.isPending ? (
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              ) : null}
              Start intake
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
