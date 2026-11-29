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
