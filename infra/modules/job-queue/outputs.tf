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
