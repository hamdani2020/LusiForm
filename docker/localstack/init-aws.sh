#!/bin/sh
# Runs inside LocalStack when it is ready. Local dev resources only.
#
# The queues mirror infra/modules/job-queue: a jobs queue (API -> worker) and a validation queue
# (API -> validator) that each redrive to a
# dead-letter queue after three receives, and a results queue (worker -> API) with its own
# dead-letter queue. Visibility timeouts are short here so retries are quick to try locally.
# Safe to run twice: creating a queue that exists is a no-op and the attributes are re-applied.
set -eu

awslocal s3 mb s3://lusiform-artifacts-local || true

# queue NAME DLQ_NAME MAX_RECEIVES VISIBILITY_SECONDS
queue() {
  name="$1"; dlq="$2"; max="$3"; visibility="$4"
  awslocal sqs create-queue --queue-name "$dlq" >/dev/null
  dlq_url=$(awslocal sqs get-queue-url --queue-name "$dlq" --query QueueUrl --output text)
  dlq_arn=$(awslocal sqs get-queue-attributes --queue-url "$dlq_url" \
    --attribute-names QueueArn --query Attributes.QueueArn --output text)
  awslocal sqs create-queue --queue-name "$name" >/dev/null
  url=$(awslocal sqs get-queue-url --queue-name "$name" --query QueueUrl --output text)
  awslocal sqs set-queue-attributes --queue-url "$url" --attributes "{
    \"VisibilityTimeout\": \"$visibility\",
    \"RedrivePolicy\": \"{\\\"deadLetterTargetArn\\\":\\\"$dlq_arn\\\",\\\"maxReceiveCount\\\":\\\"$max\\\"}\"
  }"
}

queue lusiform-jobs-local lusiform-jobs-dlq-local 3 30
queue lusiform-validation-local lusiform-validation-dlq-local 3 60
queue lusiform-plan-local lusiform-plan-dlq-local 3 900
queue lusiform-apply-local lusiform-apply-dlq-local 1 3600
queue lusiform-results-local lusiform-results-dlq-local 5 30
