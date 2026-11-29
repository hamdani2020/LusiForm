output "service_name" {
  value = aws_ecs_service.this.name
}

output "task_role_arn" {
  description = "The role the partner's sandbox role trusts."
  value       = aws_iam_role.task.arn
}

output "execution_role_arn" {
  value = aws_iam_role.execution.arn
}

output "log_group" {
  value = aws_cloudwatch_log_group.this.name
}
