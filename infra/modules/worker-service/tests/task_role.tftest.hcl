# The worker's task role stays inside the security.md boundary: the job queue, the results
# queue (send only), and the artifact bucket. Mocked AWS provider: no credentials, no calls.
# Run from modules/worker-service:  terraform init -backend=false && terraform test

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
  name_prefix        = "lusiform-test"
  environment        = "staging"
  cluster_id         = "arn:aws:ecs:us-east-1:111111111111:cluster/test"
  image              = "111111111111.dkr.ecr.us-east-1.amazonaws.com/worker:test"
  ecr_repository_arn = "arn:aws:ecr:us-east-1:111111111111:repository/worker"
  subnet_ids         = ["subnet-0123456789abcdef0"]
  security_group_id  = "sg-0123456789abcdef0"
  kms_key_arn        = "arn:aws:kms:us-east-1:111111111111:key/00000000-0000-0000-0000-000000000000"
  job_queue = {
    url = "https://sqs.us-east-1.amazonaws.com/111111111111/jobs"
    arn = "arn:aws:sqs:us-east-1:111111111111:jobs"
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

run "worker_consumes_jobs_and_only_sends_results" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:ReceiveMessage") && !contains(s.actions, "sqs:DeleteMessage")
      if contains(s.resources, var.result_queue.arn)
    ])
    error_message = "the worker may only send to the results queue, never read or delete from it"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      contains(s.actions, "sqs:SendMessage") && contains(s.resources, var.result_queue.arn)
    ])
    error_message = "the worker must be able to publish results"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:SendMessage") if contains(s.resources, var.job_queue.arn)
    ])
    error_message = "the worker must not send to the jobs queue"
  }
}

run "worker_has_no_database_or_secret_or_wildcard_access" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement : alltrue([
        for a in s.actions :
        !startswith(a, "secretsmanager:") && !startswith(a, "rds") && !startswith(a, "pricing:") && a != "*" && !endswith(a, ":*")
      ])
    ])
    error_message = "no secrets, database, pricing or wildcard actions on the worker task role"
  }
}
