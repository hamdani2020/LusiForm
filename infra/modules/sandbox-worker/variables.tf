# Deliberately no database inputs: the sandbox workers have no tenant database access.

variable "role" {
  description = "plan (read-only partner role) or apply (full-policy partner role, also destroy)."
  type        = string

  validation {
    condition     = contains(["plan", "apply"], var.role)
    error_message = "role must be plan or apply."
  }
}

variable "name_prefix" {
  type = string
}

variable "environment" {
  description = "staging or prod. Passed to the app as ENVIRONMENT."
  type        = string
}

variable "cluster_id" {
  type = string
}

variable "image" {
  description = "Full worker image URI (the `sandbox` build target) including the tag."
  type        = string
}

variable "ecr_repository_arn" {
  description = "The worker image repository (the execution role may pull from it only)."
  type        = string
}

variable "cpu" {
  type    = number
  default = 1024
}

variable "memory" {
  type    = number
  default = 2048
}

variable "desired_count" {
  type    = number
  default = 1
}

variable "subnet_ids" {
  type = list(string)
}

variable "assign_public_ip" {
  description = "Give tasks a public IP (only when they run in public subnets, for egress without NAT)."
  type        = bool
  default     = false
}

variable "security_group_id" {
  description = "The sandbox worker security group (no ingress, HTTPS egress only)."
  type        = string
}

variable "kms_key_arn" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = null
}

variable "job_queue" {
  description = "This worker's own queue: plan or apply."
  type = object({
    url = string
    arn = string
  })
}

variable "result_queue" {
  description = "Results queue. The worker may only send to it."
  type = object({
    url = string
    arn = string
  })
}

variable "artifact_bucket" {
  type = object({
    name = string
    arn  = string
  })
}

variable "state_bucket" {
  description = "Terraform state of the sandbox deployments."
  type = object({
    name = string
    arn  = string
  })
}

variable "terraform_timeout_seconds" {
  description = "How long one Terraform command may run before the worker stops it."
  type        = number
  default     = 3000
}
