import type { TemplateParameterSchema } from "@/lib/parameterSchema";

/** The startup template 1.0.0 parameter schema, as the API serves it. */
export const SCHEMA: TemplateParameterSchema = {
  properties: {
    network: {
      properties: {
        az_count: { title: "Availability Zones", type: "integer", enum: [1, 2], default: 1 },
      },
    },
    compute: {
      properties: {
        task_size: {
          title: "Task size",
          type: "string",
          enum: ["0.25vcpu-0.5gb", "0.5vcpu-1gb", "1vcpu-2gb", "2vcpu-4gb"],
          default: "0.25vcpu-0.5gb",
        },
        min_tasks: { title: "Minimum tasks", type: "integer", minimum: 1, maximum: 10, default: 2 },
        max_tasks: { title: "Maximum tasks", type: "integer", minimum: 2, maximum: 20, default: 6 },
      },
    },
    database: {
      properties: {
        instance_class: {
          title: "Instance class",
          type: "string",
          enum: ["db.t3.micro", "db.t3.small", "db.t3.medium"],
          default: "db.t3.micro",
        },
        storage_gb: { title: "Storage (GB)", type: "integer", minimum: 20, maximum: 1000, default: 20 },
        backup_retention_days: {
          title: "Backup retention (days)",
          type: "integer",
          minimum: 1,
          maximum: 35,
          default: 7,
        },
      },
    },
    monitoring: {
      properties: {
        log_retention_days: {
          title: "Log retention (days)",
          type: "integer",
          enum: [7, 14, 30, 90, 365],
          default: 30,
        },
      },
    },
  },
  "x-rules": [
    { id: "max_tasks_gte_min_tasks", left: "compute.max_tasks", operator: ">=", right: "compute.min_tasks" },
  ],
};
