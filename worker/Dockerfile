# Build context is the repo root (lusiform-common lives in ./common).
FROM hashicorp/terraform:1.10.5 AS terraform
FROM ghcr.io/terraform-linters/tflint:v0.54.0 AS tflint

FROM python:3.12-slim AS base
# Optional resolver override for networks where the build's default DNS is flaky.
# Applies to RUN steps only; nothing is persisted in the image.
ARG BUILD_DNS=""
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /uvx /usr/local/bin/
COPY --from=terraform /bin/terraform /usr/local/bin/terraform
COPY --from=tflint /usr/local/bin/tflint /usr/local/bin/tflint
ENV UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/worker/.venv \
    UV_TOOL_DIR=/opt/uv-tools \
    UV_TOOL_BIN_DIR=/usr/local/bin \
    PATH=/app/worker/.venv/bin:$PATH \
    PYTHONPATH=/app/templates \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# Pinned Checkov, isolated from the worker's own environment.
RUN if [ -n "$BUILD_DNS" ]; then echo "nameserver $BUILD_DNS" > /etc/resolv.conf; fi \
    && uv tool install checkov==3.4.3
WORKDIR /app/worker
COPY common /app/common
COPY worker/pyproject.toml worker/uv.lock worker/.python-version ./
RUN if [ -n "$BUILD_DNS" ]; then echo "nameserver $BUILD_DNS" > /etc/resolv.conf; fi \
    && uv sync --frozen

# Pinned tflint AWS ruleset, installed with tflint's own signature-checking `--init` so
# tflint never downloads a plugin at run time. The version is also recorded in a template's
# template.json, and a test fails if the two drift.
ARG TFLINT_RULESET_AWS_VERSION=0.50.0
ENV TFLINT_PLUGIN_DIR=/opt/tflint-plugins
RUN if [ -n "$BUILD_DNS" ]; then echo "nameserver $BUILD_DNS" > /etc/resolv.conf; fi \
    && mkdir -p "$TFLINT_PLUGIN_DIR" /tmp/tflint-init \
    && printf 'plugin "aws" {\n  enabled = true\n  version = "%s"\n  source  = "github.com/terraform-linters/tflint-ruleset-aws"\n}\n' "$TFLINT_RULESET_AWS_VERSION" > /tmp/tflint-init/.tflint.hcl \
    && tflint --init --chdir /tmp/tflint-init \
    && rm -rf /tmp/tflint-init

FROM base AS dev
CMD ["python", "-m", "app.main"]

# The validator: the same tools, plus the AWS provider in a filesystem mirror so that
# `terraform init` needs no network. It runs as its own ECS task in subnets with no internet
# route (validation-and-packaging requirement 1.3). The provider version is the one the
# template's committed lock file records; a test fails if the two drift.
FROM base AS validator-base
ARG AWS_PROVIDER_VERSION=5.100.0
COPY docker/terraform-mirror.rc /etc/terraform-mirror.rc
RUN if [ -n "$BUILD_DNS" ]; then echo "nameserver $BUILD_DNS" > /etc/resolv.conf; fi \
    && mkdir -p /opt/terraform-mirror /tmp/mirror-src \
    && printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "= %s"\n    }\n  }\n}\n' "$AWS_PROVIDER_VERSION" > /tmp/mirror-src/main.tf \
    && cd /tmp/mirror-src && terraform providers mirror /opt/terraform-mirror \
    && rm -rf /tmp/mirror-src
ENV TF_CLI_CONFIG_FILE=/etc/terraform-mirror.rc \
    TF_IN_AUTOMATION=1 \
    WORKER_ROLE=validator

FROM validator-base AS validator-dev
CMD ["python", "-m", "app.main"]

FROM validator-base AS validator
COPY worker/ .
COPY templates/template_tools /app/templates/template_tools
COPY templates/startup /app/templates/startup
RUN useradd --system --uid 10001 lusiform
USER lusiform
CMD ["python", "-m", "app.main"]

# The sandbox workers (plan and apply): the same tools and provider mirror, so `terraform init`
# downloads nothing. The task sets WORKER_ROLE=plan or WORKER_ROLE=apply, each with its own queue
# and IAM role. No template files are needed: the project comes from the artifact bucket.
FROM validator-base AS sandbox
COPY worker/ .
RUN useradd --system --uid 10001 lusiform
USER lusiform
ENV WORKER_ROLE=plan
CMD ["python", "-m", "app.main"]

FROM base AS prod
ENV WORKER_ROLE=generation
COPY worker/ .
# The template versions the renderer builds from, pinned in the image: no network fetch at run time.
COPY templates/template_tools /app/templates/template_tools
COPY templates/startup /app/templates/startup
RUN useradd --system --uid 10001 lusiform
USER lusiform
CMD ["python", "-m", "app.main"]
