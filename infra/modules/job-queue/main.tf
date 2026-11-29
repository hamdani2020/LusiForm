# SQS queues between the API and the worker, each with a dead-letter queue. KMS-encrypted,
# TLS-only.
#
# - jobs:    API -> worker. A job whose type has no handler yet, or that keeps failing, moves to
#            the DLQ after `max_receive_count` receives instead of being lost.
# - validation: API -> validator. The validator is a separate task with no internet route, so it has
#            its own queue; on the shared jobs queue a message could reach the wrong worker type and
#            be pushed toward the DLQ by failed receives.
# - plan, apply: API -> the plan worker and the apply worker (sandbox deployment). Each worker has
#            its own queue and IAM role, so a plan worker can never receive an apply job. The apply
#            queue gives a job one receive: an apply that crashed half way is never re-run by the
#            queue, it goes to the DLQ and the consultant is asked for a new plan.
# - results: worker -> API. The worker has no database access (security.md), so it reports job
#            results here and only the API writes them to the tenant database.

resource "aws_sqs_queue" "dlq" {
  name                              = "${var.name_prefix}-jobs-dlq"
  message_retention_seconds         = 1209600 # 14 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300
}

resource "aws_sqs_queue" "jobs" {
  name                              = "${var.name_prefix}-jobs"
  visibility_timeout_seconds        = var.visibility_timeout_seconds
  receive_wait_time_seconds         = 20     # long polling, matching the worker
  message_retention_seconds         = 345600 # 4 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.max_receive_count
  })
}

resource "aws_sqs_queue" "validation_dlq" {
  name                              = "${var.name_prefix}-validation-dlq"
  message_retention_seconds         = 1209600 # 14 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300
}

resource "aws_sqs_queue" "validation" {
  name                              = "${var.name_prefix}-validation"
  visibility_timeout_seconds        = var.validation_visibility_timeout_seconds
  receive_wait_time_seconds         = 20
  message_retention_seconds         = 345600 # 4 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.validation_dlq.arn
    maxReceiveCount     = var.max_receive_count
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "validation_dlq" {
  queue_url = aws_sqs_queue.validation_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.validation.arn]
  })
}

resource "aws_sqs_queue" "results_dlq" {
  name                              = "${var.name_prefix}-results-dlq"
  message_retention_seconds         = 1209600 # 14 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300
}

resource "aws_sqs_queue" "results" {
  name                              = "${var.name_prefix}-results"
  visibility_timeout_seconds        = var.results_visibility_timeout_seconds
  receive_wait_time_seconds         = 20     # long polling, matching the consumer
  message_retention_seconds         = 345600 # 4 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.results_dlq.arn
    maxReceiveCount     = var.results_max_receive_count
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "results_dlq" {
  queue_url = aws_sqs_queue.results_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.results.arn]
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.jobs.arn]
  })
}

resource "aws_sqs_queue" "plan_dlq" {
  name                              = "${var.name_prefix}-plan-dlq"
  message_retention_seconds         = 1209600 # 14 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300
}

resource "aws_sqs_queue" "plan" {
  name                              = "${var.name_prefix}-plan"
  visibility_timeout_seconds        = var.plan_visibility_timeout_seconds
  receive_wait_time_seconds         = 20
  message_retention_seconds         = 345600 # 4 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.plan_dlq.arn
    maxReceiveCount     = var.plan_max_receive_count
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "plan_dlq" {
  queue_url = aws_sqs_queue.plan_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.plan.arn]
  })
}

resource "aws_sqs_queue" "apply_dlq" {
  name                              = "${var.name_prefix}-apply-dlq"
  message_retention_seconds         = 1209600 # 14 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300
}

resource "aws_sqs_queue" "apply" {
  name                              = "${var.name_prefix}-apply"
  visibility_timeout_seconds        = var.apply_visibility_timeout_seconds
  receive_wait_time_seconds         = 20
  message_retention_seconds         = 345600 # 4 days
  kms_master_key_id                 = var.kms_key_arn
  kms_data_key_reuse_period_seconds = 300

  # One receive: an apply is never run twice by the queue.
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.apply_dlq.arn
    maxReceiveCount     = 1
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "apply_dlq" {
  queue_url = aws_sqs_queue.apply_dlq.id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.apply.arn]
  })
}

data "aws_iam_policy_document" "deny_insecure_transport" {
  for_each = {
    plan           = aws_sqs_queue.plan.arn
    plan_dlq       = aws_sqs_queue.plan_dlq.arn
    apply          = aws_sqs_queue.apply.arn
    apply_dlq      = aws_sqs_queue.apply_dlq.arn
    jobs           = aws_sqs_queue.jobs.arn
    dlq            = aws_sqs_queue.dlq.arn
    results        = aws_sqs_queue.results.arn
    results_dlq    = aws_sqs_queue.results_dlq.arn
    validation     = aws_sqs_queue.validation.arn
    validation_dlq = aws_sqs_queue.validation_dlq.arn
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [each.value]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_sqs_queue_policy" "jobs" {
  queue_url = aws_sqs_queue.jobs.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["jobs"].json
}

resource "aws_sqs_queue_policy" "dlq" {
  queue_url = aws_sqs_queue.dlq.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["dlq"].json
}

resource "aws_sqs_queue_policy" "results" {
  queue_url = aws_sqs_queue.results.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["results"].json
}

resource "aws_sqs_queue_policy" "results_dlq" {
  queue_url = aws_sqs_queue.results_dlq.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["results_dlq"].json
}

resource "aws_sqs_queue_policy" "validation" {
  queue_url = aws_sqs_queue.validation.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["validation"].json
}

resource "aws_sqs_queue_policy" "validation_dlq" {
  queue_url = aws_sqs_queue.validation_dlq.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["validation_dlq"].json
}

resource "aws_sqs_queue_policy" "plan" {
  queue_url = aws_sqs_queue.plan.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["plan"].json
}

resource "aws_sqs_queue_policy" "plan_dlq" {
  queue_url = aws_sqs_queue.plan_dlq.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["plan_dlq"].json
}

resource "aws_sqs_queue_policy" "apply" {
  queue_url = aws_sqs_queue.apply.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["apply"].json
}

resource "aws_sqs_queue_policy" "apply_dlq" {
  queue_url = aws_sqs_queue.apply_dlq.id
  policy    = data.aws_iam_policy_document.deny_insecure_transport["apply_dlq"].json
}
