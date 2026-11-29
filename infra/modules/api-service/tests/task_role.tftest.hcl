# The API's task role: send jobs, consume results, read artifacts, read prices. Mocked AWS
# provider. Run from modules/api-service:  terraform init -backend=false && terraform test

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111111111111" }
  }
  mock_data "aws_region" {
    defaults = { name = "us-east-1" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111111111111:role/mocked" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = {
      arn                  = "arn:aws:ecs:us-east-1:111111111111:task-definition/mock:1"
      arn_without_revision = "arn:aws:ecs:us-east-1:111111111111:task-definition/mock"
    }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

variables {
  container_port             = 8000
  name_prefix                = "lusiform-test"
  environment                = "staging"
  cluster_id                 = "arn:aws:ecs:us-east-1:111111111111:cluster/test"
  image                      = "111111111111.dkr.ecr.us-east-1.amazonaws.com/api:test"
  ecr_repository_arn         = "arn:aws:ecr:us-east-1:111111111111:repository/api"
  subnet_ids                 = ["subnet-0123456789abcdef0"]
  security_group_id          = "sg-0123456789abcdef0"
  target_group_arn           = "arn:aws:elasticloadbalancing:us-east-1:111111111111:targetgroup/t/0123456789abcdef"
  load_balancer_listener_arn = "arn:aws:elasticloadbalancing:us-east-1:111111111111:listener/app/a/0123456789abcdef/0123456789abcdef"
  kms_key_arn                = "arn:aws:kms:us-east-1:111111111111:key/00000000-0000-0000-0000-000000000000"
  database = {
    address                = "db.example.internal"
    port                   = 5432
    name                   = "lusiform"
    username               = "lusiform"
    master_user_secret_arn = "arn:aws:secretsmanager:us-east-1:111111111111:secret:db"
  }
  cognito = {
    user_pool_id  = "us-east-1_test"
    web_client_id = "client"
  }
  job_queue = {
    url = "https://sqs.us-east-1.amazonaws.com/111111111111/jobs"
    arn = "arn:aws:sqs:us-east-1:111111111111:jobs"
  }
  validation_queue = {
    url = "https://sqs.us-east-1.amazonaws.com/111111111111/validation"
    arn = "arn:aws:sqs:us-east-1:111111111111:validation"
  }
  result_queue = {
    url = "https://sqs.us-east-1.amazonaws.com/111111111111/results"
    arn = "arn:aws:sqs:us-east-1:111111111111:results"
  }
  artifact_bucket = {
    name = "artifacts"
    arn  = "arn:aws:s3:::artifacts"
  }
  sandbox = {
    plan_queue = {
      url = "https://sqs.us-east-1.amazonaws.com/111111111111/plan"
      arn = "arn:aws:sqs:us-east-1:111111111111:plan"
    }
    apply_queue = {
      url = "https://sqs.us-east-1.amazonaws.com/111111111111/apply"
      arn = "arn:aws:sqs:us-east-1:111111111111:apply"
    }
    state_bucket = {
      name = "state"
      arn  = "arn:aws:s3:::state"
    }
    plan_worker_role_arn  = "arn:aws:iam::111111111111:role/plan-worker"
    apply_worker_role_arn = "arn:aws:iam::111111111111:role/apply-worker"
  }
}

run "api_sends_jobs_and_consumes_results" {
  command = apply # mocked

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      contains(s.actions, "sqs:SendMessage") && contains(s.resources, var.job_queue.arn)
    ])
    error_message = "the API must be able to enqueue jobs"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      contains(s.actions, "sqs:ReceiveMessage") && contains(s.actions, "sqs:DeleteMessage") && contains(s.resources, var.result_queue.arn)
    ])
    error_message = "the API must be able to consume results"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:ReceiveMessage") if contains(s.resources, var.job_queue.arn)
    ])
    error_message = "the API must not consume the jobs queue"
  }
}

run "api_reads_prices_with_get_products_only" {
  command = apply # mocked

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.actions == toset(["pricing:GetProducts"])
    ])
    error_message = "the Pricing API grant must be exactly pricing:GetProducts"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement : alltrue([
        for a in s.actions : a != "*" && !endswith(a, ":*")
      ])
    ])
    error_message = "no wildcard actions on the API task role"
  }
}

run "api_sends_validation_jobs_and_writes_only_packages" {
  command = apply # mocked

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      contains(s.actions, "sqs:SendMessage") && contains(s.resources, var.validation_queue.arn)
    ])
    error_message = "the API must be able to enqueue validation jobs"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:ReceiveMessage") if contains(s.resources, var.validation_queue.arn)
    ])
    error_message = "the API must not consume the validation queue"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      alltrue([for r in s.resources : endswith(r, "/packages/*")]) if contains(s.actions, "s3:PutObject")
    ])
    error_message = "the API may write only under a version's packages/ folder"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement : contains(s.actions, "s3:PutObject")
    ])
    error_message = "the API must be able to cache the full package"
  }
}

run "api_sends_plan_and_apply_jobs_but_cannot_receive_them" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:ReceiveMessage")
      if contains(s.resources, var.sandbox.plan_queue.arn) || contains(s.resources, var.sandbox.apply_queue.arn)
    ])
    error_message = "the API only sends to the plan and apply queues"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      contains(s.actions, "sqs:SendMessage") && contains(s.resources, var.sandbox.apply_queue.arn)
    ])
    error_message = "the API must be able to queue an apply"
  }
}

run "api_reads_state_but_cannot_write_it_and_reaches_only_external_id_secrets" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "s3:PutObject") && !contains(s.actions, "s3:DeleteObject")
      if contains(s.resources, "${var.sandbox.state_bucket.arn}/*")
    ])
    error_message = "the API must never write the sandbox state"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid == "ManageExternalIds" && alltrue([for r in s.resources : endswith(r, "/sandbox-external-id-*")])
    ])
    error_message = "the API reaches only the external id secrets"
  }
}

run "the_live_report_task_has_no_task_role_so_it_cannot_call_aws" {
  command = apply # mocked

  assert {
    condition     = aws_ecs_task_definition.live_report.task_role_arn == null || aws_ecs_task_definition.live_report.task_role_arn == ""
    error_message = "the live report must run without a task role"
  }

  assert {
    condition     = aws_cloudwatch_event_rule.live_report.schedule_expression == "cron(0 6 * * ? *)"
    error_message = "the report runs once a day"
  }
}
