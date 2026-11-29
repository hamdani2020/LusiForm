# The four queues, their dead-letter wiring, encryption and TLS-only policies. Uses a mocked
# AWS provider: no credentials, no AWS calls. Run from modules/job-queue:
#   terraform init -backend=false && terraform test

mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }

  mock_resource "aws_sqs_queue" {
    defaults = {
      arn = "arn:aws:sqs:us-east-1:111111111111:mocked"
      url = "https://sqs.us-east-1.amazonaws.com/111111111111/mocked"
    }
  }
}

variables {
  name_prefix = "lusiform-test"
  kms_key_arn = "arn:aws:kms:us-east-1:111111111111:key/00000000-0000-0000-0000-000000000000"
}

run "queues_are_named_and_encrypted" {
  command = apply # mocked

  assert {
    condition = alltrue([
      aws_sqs_queue.jobs.name == "lusiform-test-jobs",
      aws_sqs_queue.dlq.name == "lusiform-test-jobs-dlq",
      aws_sqs_queue.results.name == "lusiform-test-results",
      aws_sqs_queue.results_dlq.name == "lusiform-test-results-dlq",
    ])
    error_message = "queue names must follow <prefix>-jobs, -jobs-dlq, -results, -results-dlq"
  }

  assert {
    condition = alltrue([
      for q in [aws_sqs_queue.jobs, aws_sqs_queue.dlq, aws_sqs_queue.results, aws_sqs_queue.results_dlq] :
      q.kms_master_key_id == var.kms_key_arn
    ])
    error_message = "every queue must be encrypted with the platform key"
  }
}

run "jobs_retry_three_times_then_dead_letter" {
  command = apply # mocked

  assert {
    condition     = jsondecode(aws_sqs_queue.jobs.redrive_policy).maxReceiveCount == 3
    error_message = "a job is received three times (two retries) before it moves to the DLQ"
  }
}

run "results_are_redriven_to_their_own_dead_letter_queue" {
  command = apply # mocked

  assert {
    condition     = jsondecode(aws_sqs_queue.results.redrive_policy).maxReceiveCount == 5
    error_message = "results get five receives before the results DLQ"
  }
}

run "only_the_matching_queue_may_redrive_into_each_dlq" {
  command = apply # mocked

  assert {
    condition     = jsondecode(aws_sqs_queue_redrive_allow_policy.results_dlq.redrive_allow_policy).redrivePermission == "byQueue"
    error_message = "the results DLQ accepts redrive from named queues only"
  }

  assert {
    condition     = jsondecode(aws_sqs_queue_redrive_allow_policy.dlq.redrive_allow_policy).redrivePermission == "byQueue"
    error_message = "the jobs DLQ accepts redrive from named queues only"
  }
}

run "every_queue_denies_plain_http" {
  command = apply # mocked

  assert {
    condition = alltrue([
      for k in ["jobs", "dlq", "results", "results_dlq"] : alltrue([
        for st in data.aws_iam_policy_document.deny_insecure_transport[k].statement :
        st.effect == "Deny" && one(st.condition).variable == "aws:SecureTransport"
      ])
    ])
    error_message = "each queue policy must deny requests without TLS"
  }

  assert {
    condition = alltrue([
      aws_sqs_queue_policy.jobs.queue_url != "",
      aws_sqs_queue_policy.dlq.queue_url != "",
      aws_sqs_queue_policy.results.queue_url != "",
      aws_sqs_queue_policy.results_dlq.queue_url != "",
    ])
    error_message = "a policy must be attached to every queue"
  }
}

run "validation_queue_has_its_own_dead_letter_queue_and_is_encrypted" {
  command = apply # mocked

  assert {
    condition = alltrue([
      aws_sqs_queue.validation.name == "lusiform-test-validation",
      aws_sqs_queue.validation_dlq.name == "lusiform-test-validation-dlq",
      aws_sqs_queue.validation.kms_master_key_id == var.kms_key_arn,
      aws_sqs_queue.validation_dlq.kms_master_key_id == var.kms_key_arn,
    ])
    error_message = "the validation queues must be named <prefix>-validation[-dlq] and encrypted"
  }

  assert {
    condition     = jsondecode(aws_sqs_queue.validation.redrive_policy).maxReceiveCount == 3
    error_message = "a validation job moves to the DLQ after three receives"
  }

  assert {
    condition     = aws_sqs_queue.validation.visibility_timeout_seconds > 120
    error_message = "visibility must outlast the four validator timeouts combined"
  }
}

run "plan_and_apply_have_their_own_queues" {
  command = apply # mocked

  assert {
    condition = alltrue([
      aws_sqs_queue.plan.name == "lusiform-test-plan",
      aws_sqs_queue.apply.name == "lusiform-test-apply",
      aws_sqs_queue.plan.kms_master_key_id == var.kms_key_arn,
      aws_sqs_queue.apply.kms_master_key_id == var.kms_key_arn,
    ])
    error_message = "plan and apply jobs need their own encrypted queues"
  }

  assert {
    condition     = jsondecode(aws_sqs_queue.apply.redrive_policy).maxReceiveCount == 1
    error_message = "an apply job is received once: the queue never runs an apply twice"
  }

  assert {
    condition     = jsondecode(aws_sqs_queue.plan.redrive_policy).maxReceiveCount == 3
    error_message = "a plan job gets the worker's three attempts"
  }
}
