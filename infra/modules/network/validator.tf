# The validator network: subnets with no route to the internet, reaching AWS only through VPC
# endpoints (validation-and-packaging requirement 1.3).
#
#   validator task --443--> VPC endpoints (SQS, KMS, ECR, Logs) and the S3 gateway endpoint
#
# The validator runs Terraform, tflint and Checkov on generated code. None of them needs the
# internet: the AWS provider is baked into the image (a filesystem mirror) and Checkov runs with
# --skip-download. These subnets therefore have a route table with no routes beyond the VPC's
# local one, no internet gateway route and no NAT route, and the security group lets the task
# talk only to the endpoints. Even code that tried to call out could not reach anything.

locals {
  region = data.aws_region.current.name

  # Interface endpoints the validator task needs: queue, results queue (SQS), the platform KMS
  # key, image pulls (ECR api and dkr), and its log group.
  validator_interface_endpoints = toset(["sqs", "kms", "ecr.api", "ecr.dkr", "logs"])
}

resource "aws_subnet" "validator" {
  count = 2

  vpc_id                  = aws_vpc.this.id
  availability_zone       = local.azs[count.index]
  cidr_block              = cidrsubnet(var.vpc_cidr, 4, count.index + 12)
  map_public_ip_on_launch = false

  tags = { Name = "${var.name_prefix}-validator-${local.azs[count.index]}" }
}

# No `route` blocks: only the implicit local VPC route (plus the S3 gateway endpoint's prefix-list
# route, which AWS adds for the association below).
resource "aws_route_table" "validator" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name_prefix}-validator" }
}

resource "aws_route_table_association" "validator" {
  count = 2

  subnet_id      = aws_subnet.validator[count.index].id
  route_table_id = aws_route_table.validator.id
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${local.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.validator.id]

  tags = { Name = "${var.name_prefix}-validator-s3" }
}

resource "aws_security_group" "validator_endpoints" {
  name        = "${var.name_prefix}-validator-endpoints"
  description = "VPC endpoints used by the validator: HTTPS from the validator task only"
  vpc_id      = aws_vpc.this.id
}

resource "aws_vpc_security_group_ingress_rule" "endpoints_from_validator" {
  security_group_id            = aws_security_group.validator_endpoints.id
  description                  = "HTTPS from the validator task"
  referenced_security_group_id = aws_security_group.validator.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_endpoint" "interface" {
  for_each = local.validator_interface_endpoints

  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${local.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = aws_subnet.validator[*].id
  security_group_ids  = [aws_security_group.validator_endpoints.id]
  private_dns_enabled = true

  tags = { Name = "${var.name_prefix}-validator-${replace(each.key, ".", "-")}" }
}

resource "aws_security_group" "validator" {
  name        = "${var.name_prefix}-validator"
  description = "Validator tasks: no ingress, HTTPS to the VPC endpoints only, no internet"
  vpc_id      = aws_vpc.this.id
}

resource "aws_vpc_security_group_egress_rule" "validator_to_endpoints" {
  security_group_id            = aws_security_group.validator.id
  description                  = "HTTPS to the interface endpoints (SQS, KMS, ECR, Logs)"
  referenced_security_group_id = aws_security_group.validator_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "validator_to_s3" {
  security_group_id = aws_security_group.validator.id
  description       = "HTTPS to S3 through the gateway endpoint (artifacts and image layers)"
  prefix_list_id    = aws_vpc_endpoint.s3.prefix_list_id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}
