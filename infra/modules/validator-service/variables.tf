# Deliberately no database inputs: the validator has no tenant database access (security.md).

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
  description = "Full validator image URI (the `validator` build target) including the tag."
  type        = string
}

variable "ecr_repository_arn" {
  description = "The validator image repository (the execution role may pull from it only)."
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
  description = "Subnets with no internet route (network module's validator_subnet_ids)."
  type        = list(string)
}

variable "security_group_id" {
  description = "The validator security group (no ingress, HTTPS to the VPC endpoints only)."
  type        = string
}

variable "kms_key_arn" {
  type = string
}

variable "log_retention_days" {
  description = "Days to keep the log groups' events. null keeps them forever (no expiry)."
  type        = number
  default     = null
}

variable "validation_queue" {
  type = object({
    url = string
    arn = string
  })
}

variable "result_queue" {
  description = "Results queue. The validator may only send to it."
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
