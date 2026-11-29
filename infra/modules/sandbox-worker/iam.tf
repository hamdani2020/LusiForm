# Roles for a sandbox worker.
#
#   execution role  Fargate agent: pull the image, write the logs.
#   task role       the worker application. Its permissions differ by role:
#
#     both    its own queue (receive), the results queue (send only), read of a version's manifest
#             and Terraform files, write of the plan files under .../sandbox/, read of the
#             external id in Secrets Manager, and sts:AssumeRole into a partner's sandbox role.
#             The partner's role is reached only with a session name that starts with
#             lusiform-<role>-, which the partner's trust policy also requires.
#     plan    reads state and writes only the lock file next to it (`*.tflock`). It cannot write
#             a state file.
#     apply   reads and writes state and its lock file; reads the saved plan file.
#
# Neither has database access. Both trust only ECS acting for this account and region.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.name
  partition  = data.aws_partition.current.partition
  is_apply   = var.role == "apply"
}

data "aws_iam_policy_document" "ecs_tasks_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:ecs:${local.region}:${local.account_id}:*"]
    }
  }
}

# --- execution role ---

resource "aws_iam_role" "execution" {
  name               = "${var.name_prefix}-${var.role}-worker-execution"
  description        = "Fargate agent for the ${var.role} worker task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

data "aws_iam_policy_document" "execution" {
  statement {
    sid       = "EcrAuth"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # this action has no resource-level permissions
  }
  statement {
    sid       = "PullImage"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [var.ecr_repository_arn]
  }
  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.this.arn}:*"]
  }
  statement {
    sid       = "DecryptImageLayers"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role_policy" "execution" {
  name   = "${var.role}-worker-execution"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution.json
}

# --- task role ---

resource "aws_iam_role" "task" {
  name               = "${var.name_prefix}-${var.role}-worker-task"
  description        = "Sandbox ${var.role} worker: its queue, the results queue (send), artifacts, state, the external id, and the partner's ${var.role} role"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid = "ConsumeOwnQueue"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueUrl",
      "sqs:GetQueueAttributes",
    ]
    resources = [var.job_queue.arn]
  }
  statement {
    sid       = "PublishResults"
    actions   = ["sqs:SendMessage", "sqs:GetQueueUrl", "sqs:GetQueueAttributes"]
    resources = [var.result_queue.arn]
  }
  statement {
    sid     = "ReadProjectFiles"
    actions = ["s3:GetObject"]
    resources = concat(
      [
        "${var.artifact_bucket.arn}/*/*/*/manifest.json",
        "${var.artifact_bucket.arn}/*/*/*/terraform/*",
      ],
      # The apply worker also reads the saved plan file the plan worker wrote.
      local.is_apply ? ["${var.artifact_bucket.arn}/*/*/*/sandbox/*"] : [],
    )
  }
  statement {
    sid     = "WriteRunFiles"
    actions = ["s3:PutObject"]
    # The plan worker writes the plan files; the apply worker writes only its run log. Neither can
    # overwrite the other's files.
    resources = local.is_apply ? [
      "${var.artifact_bucket.arn}/*/*/*/sandbox/*/apply.log",
      ] : [
      "${var.artifact_bucket.arn}/*/*/*/sandbox/*/tfplan",
      "${var.artifact_bucket.arn}/*/*/*/sandbox/*/plan.txt",
      "${var.artifact_bucket.arn}/*/*/*/sandbox/*/plan.json",
    ]
  }
  statement {
    sid       = "ReadExternalIds"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["arn:${local.partition}:secretsmanager:${local.region}:${local.account_id}:secret:lusiform/*/sandbox-external-id-*"]
  }
  statement {
    sid       = "AssumePartnerSandboxRole"
    actions   = ["sts:AssumeRole"]
    resources = ["arn:${local.partition}:iam::*:role/*"]
    condition {
      test     = "StringLike"
      variable = "sts:RoleSessionName"
      values   = ["lusiform-${var.role}-*"]
    }
  }
  statement {
    sid       = "ListState"
    actions   = ["s3:ListBucket"]
    resources = [var.state_bucket.arn]
  }
  statement {
    sid       = "ReadState"
    actions   = ["s3:GetObject"]
    resources = ["${var.state_bucket.arn}/*"]
  }
  statement {
    sid     = local.is_apply ? "WriteState" : "WriteStateLockOnly"
    actions = ["s3:PutObject", "s3:DeleteObject"]
    # The plan worker may create and remove the lock file only: it can never write a state file.
    resources = local.is_apply ? ["${var.state_bucket.arn}/*"] : ["${var.state_bucket.arn}/*.tflock"]
  }
  statement {
    sid       = "UsePlatformKey"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [var.kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values = [
        "sqs.${local.region}.amazonaws.com",
        "s3.${local.region}.amazonaws.com",
        "secretsmanager.${local.region}.amazonaws.com",
      ]
    }
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "${var.role}-worker-task"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}
