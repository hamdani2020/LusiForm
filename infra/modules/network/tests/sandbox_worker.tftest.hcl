# The sandbox workers' security group: no ingress, HTTPS egress only. Mocked AWS provider.
# Run from modules/network: terraform init -backend=false && terraform test
#
# Known limit (sandbox-deployment NFR 4): a security group cannot allow-list domains, so the
# egress rule is 443 to any address. Restricting it to AWS endpoints needs VPC endpoints and a
# domain-filtering firewall, which this template does not include.

mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["us-east-1a", "us-east-1b", "us-east-1c"] }
  }
  mock_data "aws_region" {
    defaults = { name = "us-east-1" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{}" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:us-east-1:111111111111:log-group:/lusiform/test/vpc-flow-logs" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111111111111:role/lusiform-test-vpc-flow-logs" }
  }
}

variables {
  name_prefix             = "lusiform-test"
  environment             = "staging"
  vpc_cidr                = "10.30.0.0/16"
  kms_key_arn             = "arn:aws:kms:us-east-1:111111111111:key/test"
  nat_gateway_count       = 0
  tasks_in_public_subnets = true
}

run "sandbox_workers_allow_only_https_out_and_nothing_in" {
  command = apply # mocked

  assert {
    condition = alltrue([
      aws_vpc_security_group_egress_rule.sandbox_worker_https.from_port == 443,
      aws_vpc_security_group_egress_rule.sandbox_worker_https.to_port == 443,
      aws_vpc_security_group_egress_rule.sandbox_worker_https.ip_protocol == "tcp",
    ])
    error_message = "sandbox workers may only send HTTPS"
  }

  assert {
    condition     = length(aws_security_group.sandbox_worker.ingress) == 0
    error_message = "sandbox workers accept no inbound traffic"
  }
}
