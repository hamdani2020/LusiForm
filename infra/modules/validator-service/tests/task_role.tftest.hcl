# The validator's task role: the validation queue, the results queue (send only), a version's
# files (read) and its validation reports (write). Mocked AWS provider: no credentials, no calls.
# Run from modules/validator-service:  terraform init -backend=false && terraform test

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
  image              = "111111111111.dkr.ecr.us-east-1.amazonaws.com/validator:test"
  ecr_repository_arn = "arn:aws:ecr:us-east-1:111111111111:repository/validator"
  subnet_ids         = ["subnet-0123456789abcdef0"]
  security_group_id  = "sg-0123456789abcdef0"
  kms_key_arn        = "arn:aws:kms:us-east-1:111111111111:key/00000000-0000-0000-0000-000000000000"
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

run "validator_consumes_validation_jobs_and_only_sends_results" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:ReceiveMessage") && !contains(s.actions, "sqs:DeleteMessage")
      if contains(s.resources, var.result_queue.arn)
    ])
    error_message = "the validator may only send to the results queue"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      contains(s.actions, "sqs:ReceiveMessage") && contains(s.resources, var.validation_queue.arn)
    ])
    error_message = "the validator must consume the validation queue"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:SendMessage") if contains(s.resources, var.validation_queue.arn)
    ])
    error_message = "the validator must not send to the validation queue"
  }
}

run "validator_reads_only_project_files_and_writes_only_reports" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      alltrue([for r in s.resources : r != "${var.artifact_bucket.arn}/*"]) if contains(s.actions, "s3:GetObject") || contains(s.actions, "s3:PutObject")
    ])
    error_message = "no whole-bucket object access"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      alltrue([for r in s.resources : endswith(r, "/validation/*")]) if contains(s.actions, "s3:PutObject")
    ])
    error_message = "the validator may write only under a version's validation/ prefix"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "s3:PutObject") if contains(s.actions, "s3:GetObject")
    ])
    error_message = "read and write are separate statements"
  }
}

run "validator_has_no_database_or_secret_or_wildcard_access_and_no_public_ip" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement : alltrue([
        for a in s.actions :
        !startswith(a, "secretsmanager:") && !startswith(a, "rds") && !startswith(a, "sts:") && !startswith(a, "pricing:") && a != "*" && !endswith(a, ":*")
      ])
    ])
    error_message = "no secrets, database, STS, pricing or wildcard actions on the validator task role"
  }

  assert {
    condition     = aws_ecs_service.this.network_configuration[0].assign_public_ip == false
    error_message = "the validator never gets a public IP"
  }
}
