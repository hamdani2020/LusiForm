# The sandbox workers' task roles. Mocked AWS provider: no credentials, no calls.
# Run from modules/sandbox-worker:  terraform init -backend=false && terraform test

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
    url = "https://sqs.us-east-1.amazonaws.com/111111111111/own"
    arn = "arn:aws:sqs:us-east-1:111111111111:own"
  }
  result_queue = {
    url = "https://sqs.us-east-1.amazonaws.com/111111111111/results"
    arn = "arn:aws:sqs:us-east-1:111111111111:results"
  }
  artifact_bucket = {
    name = "artifacts"
    arn  = "arn:aws:s3:::artifacts"
  }
  state_bucket = {
    name = "state"
    arn  = "arn:aws:s3:::state"
  }
}

run "the_plan_worker_cannot_write_state_and_only_assumes_plan_sessions" {
  command = apply # mocked
  variables {
    role = "plan"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid != "WriteState"
    ])
    error_message = "the plan worker must not have the state write statement"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid == "WriteStateLockOnly" && alltrue([for r in s.resources : endswith(r, ".tflock")])
    ])
    error_message = "the plan worker may write only the lock file"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid == "AssumePartnerSandboxRole" && alltrue([
        for c in s.condition : c.variable == "sts:RoleSessionName" && contains(c.values, "lusiform-plan-*") && length(c.values) == 1
      ])
    ])
    error_message = "the plan worker may assume roles only with a lusiform-plan- session name"
  }
}

run "the_apply_worker_writes_state_and_only_assumes_apply_sessions" {
  command = apply # mocked
  variables {
    role = "apply"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid == "WriteState" && contains(s.resources, "${var.state_bucket.arn}/*")
    ])
    error_message = "the apply worker writes the state"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid == "AssumePartnerSandboxRole" && alltrue([
        for c in s.condition : contains(c.values, "lusiform-apply-*") && length(c.values) == 1
      ])
    ])
    error_message = "the apply worker may assume roles only with a lusiform-apply- session name"
  }
}

run "neither_worker_receives_from_the_results_queue_or_touches_a_database" {
  command = apply # mocked
  variables {
    role = "apply"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      !contains(s.actions, "sqs:ReceiveMessage") && !contains(s.actions, "sqs:DeleteMessage")
      if contains(s.resources, var.result_queue.arn)
    ])
    error_message = "the worker may only send to the results queue"
  }

  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.task.statement :
      alltrue([for a in s.actions : !startswith(a, "rds") && !startswith(a, "rds-db")])
    ])
    error_message = "no database access"
  }
}

run "the_apply_worker_cannot_overwrite_plan_files" {
  command = apply # mocked
  variables {
    role = "apply"
  }

  assert {
    condition = anytrue([
      for s in data.aws_iam_policy_document.task.statement :
      s.sid == "WriteRunFiles" && alltrue([for r in s.resources : endswith(r, "apply.log")])
    ])
    error_message = "the apply worker writes only the run log"
  }
}

run "the_role_must_be_plan_or_apply" {
  command = plan
  variables {
    role = "destroy"
  }
  expect_failures = [var.role]
}
