output "url" {
  value = aws_sqs_queue.jobs.url
}

output "arn" {
  value = aws_sqs_queue.jobs.arn
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}

output "dlq_arn" {
  value = aws_sqs_queue.dlq.arn
}

output "results_url" {
  value = aws_sqs_queue.results.url
}

output "results_arn" {
  value = aws_sqs_queue.results.arn
}

output "results_dlq_url" {
  value = aws_sqs_queue.results_dlq.url
}

output "results_dlq_arn" {
  value = aws_sqs_queue.results_dlq.arn
}

output "validation_url" {
  value = aws_sqs_queue.validation.url
}

output "validation_arn" {
  value = aws_sqs_queue.validation.arn
}

output "validation_dlq_url" {
  value = aws_sqs_queue.validation_dlq.url
}

output "validation_dlq_arn" {
  value = aws_sqs_queue.validation_dlq.arn
}

output "plan_url" {
  value = aws_sqs_queue.plan.url
}

output "plan_arn" {
  value = aws_sqs_queue.plan.arn
}

output "plan_dlq_url" {
  value = aws_sqs_queue.plan_dlq.url
}

output "plan_dlq_arn" {
  value = aws_sqs_queue.plan_dlq.arn
}

output "apply_url" {
  value = aws_sqs_queue.apply.url
}

output "apply_arn" {
  value = aws_sqs_queue.apply.arn
}

output "apply_dlq_url" {
  value = aws_sqs_queue.apply_dlq.url
}

output "apply_dlq_arn" {
  value = aws_sqs_queue.apply_dlq.arn
}
