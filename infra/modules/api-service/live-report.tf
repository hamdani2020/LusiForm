# The daily live-resources report. EventBridge starts a one-off task from the API image that runs
# `python -m app.live_report`: it reads the deployment history in the database and stores a report
# row per partner. The task has no task role, so it cannot call AWS at all: it cannot change or
# even look at any sandbox account. It never proposes or performs a teardown.

resource "aws_ecs_task_definition" "live_report" {
  family                   = "${var.name_prefix}-live-report"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.execution.arn
  # No task_role_arn on purpose.

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name                   = "live-report"
    image                  = var.image
    essential              = true
    command                = ["python", "-m", "app.live_report"]
    environment            = concat(local.common_env, local.db_env, [{ name = "SERVICE_NAME", value = "lusiform-live-report" }])
    secrets                = local.db_secrets
    logConfiguration       = local.log_config["live-report"]
    readonlyRootFilesystem = true
    user                   = "10001"
  }])
}

data "aws_iam_policy_document" "events_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "live_report_schedule" {
  name               = "${var.name_prefix}-live-report-schedule"
  description        = "EventBridge: start the live-report task, nothing else"
  assume_role_policy = data.aws_iam_policy_document.events_trust.json
}

data "aws_iam_policy_document" "live_report_schedule" {
  statement {
    sid       = "RunLiveReport"
    actions   = ["ecs:RunTask"]
    resources = [aws_ecs_task_definition.live_report.arn_without_revision]
    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = [var.cluster_id]
    }
  }
  statement {
    sid       = "PassExecutionRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.execution.arn]
  }
}

resource "aws_iam_role_policy" "live_report_schedule" {
  name   = "live-report-schedule"
  role   = aws_iam_role.live_report_schedule.id
  policy = data.aws_iam_policy_document.live_report_schedule.json
}

resource "aws_cloudwatch_event_rule" "live_report" {
  name                = "${var.name_prefix}-live-report"
  description         = "Daily live-resources report"
  schedule_expression = var.live_report_schedule
}

resource "aws_cloudwatch_event_target" "live_report" {
  rule      = aws_cloudwatch_event_rule.live_report.name
  target_id = "live-report"
  arn       = var.cluster_id
  role_arn  = aws_iam_role.live_report_schedule.arn

  ecs_target {
    launch_type         = "FARGATE"
    task_count          = 1
    task_definition_arn = aws_ecs_task_definition.live_report.arn

    network_configuration {
      subnets          = var.subnet_ids
      security_groups  = [var.security_group_id]
      assign_public_ip = var.assign_public_ip
    }
  }
}
