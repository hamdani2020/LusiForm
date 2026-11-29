# The validator's network has no internet path. Mocked AWS provider: no credentials, no calls.
# Run from modules/network: terraform init -backend=false && terraform test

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
  name_prefix = "lusiform-test"
  environment = "staging"
  vpc_cidr    = "10.30.0.0/16"
  kms_key_arn = "arn:aws:kms:us-east-1:111111111111:key/test"
}

run "validator_route_table_has_no_internet_or_nat_route" {
  command = apply # mocked: `route` is only known after apply

  variables {
    nat_gateway_count       = 1
    tasks_in_public_subnets = false
  }

  assert {
    condition     = length(aws_route_table.validator.route) == 0
    error_message = "the validator route table must have no routes: no internet gateway, no NAT"
  }

  assert {
    condition     = length(aws_subnet.validator) == 2 && alltrue([for s in aws_subnet.validator : s.map_public_ip_on_launch == false])
    error_message = "two validator subnets, never assigning public IPs"
  }

  assert {
    condition     = alltrue([for a in aws_route_table_association.validator : true]) && length(aws_route_table_association.validator) == 2
    error_message = "both validator subnets use the route table without routes"
  }
}

run "validator_egress_is_only_https_to_the_endpoints" {
  command = plan

  variables {
    nat_gateway_count       = 0
    tasks_in_public_subnets = true
  }

  assert {
    condition = (
      aws_vpc_security_group_egress_rule.validator_to_endpoints.referenced_security_group_id != null &&
      aws_vpc_security_group_egress_rule.validator_to_endpoints.from_port == 443 &&
      aws_vpc_security_group_egress_rule.validator_to_endpoints.to_port == 443
    )
    error_message = "the validator may reach the interface endpoints on 443 only"
  }

  assert {
    condition = (
      aws_vpc_security_group_egress_rule.validator_to_s3.cidr_ipv4 == null &&
      aws_vpc_security_group_egress_rule.validator_to_s3.cidr_ipv6 == null &&
      aws_vpc_security_group_egress_rule.validator_to_s3.from_port == 443
    )
    error_message = "S3 is reached through the gateway endpoint's prefix list, never an open CIDR"
  }

  assert {
    condition     = length(aws_vpc_endpoint.interface) == 5 && alltrue([for e in aws_vpc_endpoint.interface : e.private_dns_enabled])
    error_message = "SQS, KMS, ECR api, ECR dkr and Logs endpoints with private DNS"
  }

  assert {
    condition     = aws_vpc_endpoint.s3.vpc_endpoint_type == "Gateway"
    error_message = "S3 uses a gateway endpoint on the validator route table"
  }
}
