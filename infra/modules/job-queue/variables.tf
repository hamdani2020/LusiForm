variable "name_prefix" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "visibility_timeout_seconds" {
  description = "How long a received job stays hidden from other workers. Longer than the slowest job."
  type        = number
  default     = 900
}

variable "max_receive_count" {
  description = "Receives before a job moves to the dead-letter queue. Three: the worker retries a transient failure twice, then reports a failed result on the third attempt."
  type        = number
  default     = 3
}

variable "results_visibility_timeout_seconds" {
  description = "How long a received result stays hidden from other consumers. Longer than one result takes to apply."
  type        = number
  default     = 60
}

variable "results_max_receive_count" {
  description = "Receives before a result moves to the results dead-letter queue."
  type        = number
  default     = 5
}

variable "validation_visibility_timeout_seconds" {
  description = "How long a received validation job stays hidden. Longer than the validator's four tool timeouts together."
  type        = number
  default     = 300
}

variable "plan_visibility_timeout_seconds" {
  description = "How long a received plan job stays hidden. Longer than the plan worker's Terraform timeout."
  type        = number
  default     = 3300
}

variable "plan_max_receive_count" {
  description = "Receives before a plan job moves to its dead-letter queue."
  type        = number
  default     = 3
}

variable "apply_visibility_timeout_seconds" {
  description = "How long a received apply job stays hidden. Longer than the apply worker's Terraform timeout."
  type        = number
  default     = 3600
}
