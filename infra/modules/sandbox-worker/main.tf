# A sandbox worker: an ECS Fargate service that long-polls its own queue and runs Terraform against
# the partner's sandbox account. Instantiated twice: role = "plan" and role = "apply". The two have
# separate queues, task roles and log groups; the plan worker can never receive an apply job.
# No database inputs: job data arrives in the message.

locals {
  env = [
    { name = "ENVIRONMENT", value = var.environment },
    { name = "AWS_REGION", value = local.region },
    { name = "SERVICE_NAME", value = "lusiform-${var.role}-worker" },
    { name = "WORKER_ROLE", value = var.role },
    { name = "JOB_QUEUE_URL", value = var.job_queue.url },
    { name = "RESULT_QUEUE_URL", value = var.result_queue.url },
    { name = "ARTIFACT_BUCKET", value = var.artifact_bucket.name },
    { name = "STATE_BUCKET", value = var.state_bucket.name },
    { name = "TERRAFORM_TIMEOUT_SECONDS", value = tostring(var.terraform_timeout_seconds) },
  ]
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/lusiform/${var.environment}/${var.role}-worker"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.kms_key_arn
}

resource "aws_ecs_task_definition" "this" {
  family                   = "${var.name_prefix}-${var.role}-worker"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  # Scratch space for the project, the plan file and Terraform's working folder.
  volume {
    name = "scratch"
  }

  container_definitions = jsonencode([{
    name        = "${var.role}-worker"
    image       = var.image
    essential   = true
    environment = local.env
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.this.name
        awslogs-region        = local.region
        awslogs-stream-prefix = var.role
      }
    }
    readonlyRootFilesystem = true
    user                   = "10001"
    # A running apply is allowed to finish: ECS waits this long after SIGTERM (the maximum on
    # Fargate is 120 s; a longer apply is stopped and reported as failed by the next plan).
    stopTimeout = 120
    mountPoints = [{ sourceVolume = "scratch", containerPath = "/tmp", readOnly = false }]
  }])
}

resource "aws_ecs_service" "this" {
  name            = "${var.role}-worker"
  cluster         = var.cluster_id
  task_definition = aws_ecs_task_definition.this.arn
  desired_count   = var.desired_count
  launch_type     = "FARGATE"

  enable_execute_command = false
  propagate_tags         = "SERVICE"

  network_configuration {
    subnets          = var.subnet_ids
    security_groups  = [var.security_group_id]
    assign_public_ip = var.assign_public_ip
  }

  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100 # never two apply workers at once during a rollout

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
}
