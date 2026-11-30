# Sandbox deployment: verification

What was run, what it proves, and what it does not. Nothing here has run against a real AWS
account or a real `terraform plan` or `apply`.

## Suites (all green at the end of this work)

| Suite | Result |
| --- | --- |
| API (`pytest`) | 888 passed |
| Tenant-access guard | OK |
| Worker | 341 passed, 5 skipped (real-tool tests, need the validator image) |
| Common | 167 passed |
| Web (typecheck, lint, 248 tests, build) | pass |
| Infra: `terraform fmt`, `validate` (staging, prod), module tests with a mocked provider | pass |

`test_project_list_meets_the_target_at_pilot_scale` failed once under load and passed alone and in
the later full run. It is a timing test.

## Live plan check (real AWS, plan only, nothing applied)

`worker/tools/live_plan_check.py` ran against account 950224715972 (IAM user `nova`, us-east-1),
creating only helpers: two S3 buckets, one secret, four managed policies and one read-only plan
role. It created no apply role and ran no `terraform apply`. It removed every helper, and a
separate query afterwards found none left. The final run passed.

How to run it again (the account's keys stay in `~/.aws`, mounted read-only into a throwaway
container; nothing is written to `.env`):

```
docker compose --profile sandbox run --rm --no-deps \
  -v "$PWD/templates:/app/templates:ro" -v "$PWD/api:/app/api:ro" -v "$HOME/.aws:/root/.aws:ro" \
  -e HOME=/root -e LIVE_EXPECT_ACCOUNT=<account id> --entrypoint sh plan-worker \
  -c "unset AWS_ENDPOINT_URL AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY; python tools/live_plan_check.py"
```

**What it proved**

- The real `VerifyHandler` and `PlanHandler` work end to end: real STS `AssumeRole` with the
  external id read from Secrets Manager, real S3 reads and writes, real `terraform init` with the
  baked provider mirror and the S3 backend, real `terraform plan -out`, `show -json`.
- The read-only plan role is enough for `terraform plan` of the whole startup template: 51
  resources to add, 0 to change, 0 to destroy, plan hash and state serial 0 reported, 88 s.
  Nothing was written to the state bucket by a plan.
- The plan role cannot write: `CreateVpc`, `CreateSecurityGroup`, `CreateInternetGateway` dry runs
  all returned `UnauthorizedOperation`, while `DescribeVpcs` worked.
- A wrong external id and an `lusiform-apply-*` session name cannot assume the plan role.

**Defect found and fixed**

IAM refuses `${aws:PrincipalAccount}` in the account part of an ARN (`The policy failed legacy
parsing`). The template's `sandbox-policy.json` uses it throughout, so a partner could not have
created either role from the setup view. Access Analyzer and `SimulateCustomPolicy` accept it, so
only a real `CreatePolicy` showed it. The API now writes the partner's account id into the plan and
apply documents when it builds the setup view (`policies.for_account`, tested). The vendored file
still equals the template's. The template itself should use the account id (or `*`) in its next
version.

**Still not verified**

- Apply, drift and teardown against AWS (task 12.1 is not complete: it needs the apply role).
- The `state` profile on ECS. The check gave that profile static test keys; on Fargate the SDK has
  to fall back to the task role from the container credentials endpoint. The failed run showed the
  SDK does fall through to the instance/container providers, but this was not run on Fargate.
- The `credential_source = EcsContainer` partner profile (the check used `Environment`).

## Approval, apply, destroy and the cross-account roles

**Verified (by tests)**

- No apply or destroy without an approval row whose hash equals the plan's
  (`test_sandbox_api.py`: `NOT_APPROVED`, `HASH_MISMATCH`, `ALREADY_APPROVED`, `ALREADY_RUN`).
- The state serial is checked at approve, at apply and when the stage opens. A change marks the plan
  stale, writes a `drift.refused` audit row, returns 409 `STATE_CHANGED`, and no request field skips
  it. A stale plan stays stale even if the serial returns.
- The apply worker re-checks on its own, with the API bypassed: recomputed plan hash against the
  approved hash (`PLAN_MISMATCH`), state serial (`STATE_CHANGED`), saved plan file hash, role in the
  onboarded account (`WRONG_ACCOUNT`). Terraform is never called when one fails
  (`worker/tests/test_sandbox.py`).
- The agent has two functions (`request_sandbox_plan`, `get_plan`), with inputs that forbid extra
  fields. A context marked `via_agent` is refused by approve, apply and destroy
  (`test_sandbox_agent.py`).
- Teardown needs its own plan and its own approval; an apply approval does not run a destroy and
  the other way round.
- Approvals are append-only in the database (trigger) and there is no route to revoke one.
- The external id appears only in the setup view, which needs a sign-in within five minutes
  (`REAUTH_REQUIRED` otherwise) and is sent `no-store`. It is absent from other responses, audit
  rows and logs.
- Secrets: sensitive plan values are removed from `plan.json`, `plan.txt`, the apply log and
  outputs (including `resource_drift`); sensitive outputs are dropped. Terraform's error text is
  never sent in a message. The real runner passes no `AWS_ACCESS_KEY_ID`/secret and never
  `-auto-approve`.
- Policies: the vendored apply policy equals the template's `sandbox-policy.json`; the plan policy
  is read-only, a subset of the apply policy and cannot read secret values; each trust policy names
  one worker role (not a root), the external id and a session-name prefix.
- IAM (module tests): the plan worker cannot write state (lock file only), neither worker can
  receive from the results queue, the apply worker writes only its log, the API cannot write state
  or receive plan/apply jobs, the live-report task has no task role.
- Tenant isolation: every new route is in the endpoint table; partner B gets 404 for partner A's
  plans, approvals and files.

**Not verified**

- Real Terraform apply and destroy, and ECS tasks. Task 12.1 is not complete (see the live plan
  check above for the plan half, which ran).
- That the `credential_source = EcsContainer` profile works inside Fargate for the provider.
- Network egress (task 9.4, NFR 4): security groups allow HTTPS to any address. Restricting to AWS
  endpoints needs VPC endpoints and a domain-filtering firewall. Not done, task left open.
- Secrets Manager encryption: external ids use the AWS-managed key. A customer-managed key would
  need key policy changes.
- The API reads the whole state object to get its `serial` (IAM cannot limit a read to a field).
- The web screens were built from the Stitch HTML and tested with jsdom. No browser or visual
  check was done. The "Discard plan" button of the Plan Review screen was left out: plans are
  immutable and have no discard route, and "Re-run plan" supersedes the old one.
- After the re-sign-in for the setup view the user returns to the project list, not the page.

## Requirements walk

1. Onboarding: `test_sandbox_api.py` (onboarding, verify, setup view), `test_sandbox_policies.py`,
   worker verify tests.
2. Plan: plan request, hash, supersede, result tests (API and worker), `common/tests/test_sandbox.py`.
3. Approval: approval tests, migration 0008 tests.
4. Apply: apply and worker tests.
5. Drift: stale at approve, apply, open; worker refusal; drift endpoint.
6. Teardown: teardown tests.
7. Audit, isolation, live report: audit coverage test, isolation suite, live report tests.
8. Approval policy: policy tests.
