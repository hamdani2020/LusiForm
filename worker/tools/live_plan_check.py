# ruff: noqa: S101, SIM105
# mypy: ignore-errors
"""Live check of the sandbox PLAN path against a real AWS account. It never applies anything.

Run only against a disposable account, from a throwaway container that has the account's
credentials mounted (see the command in `.kiro/specs/sandbox-deployment/verification.md`):

    python tools/live_plan_check.py

What it does, in order:

1. Creates test-only helpers: an artifact bucket, a state bucket, an external id secret, and one
   read-only IAM role (the plan role, built from the vendored policy) with the same trust shape
   the product gives a partner (one principal, external id, `lusiform-plan-*` session name).
   There is NO apply role: nothing here can change the account beyond these helpers.
2. Renders the real startup template into the artifact bucket.
3. Runs the real `VerifyHandler` and `PlanHandler` (real STS, S3, Secrets Manager, Terraform).
4. Checks the plan role refuses writes (`DryRun` calls), and that a wrong external id and a wrong
   session name cannot assume it.
5. Deletes every helper it created, and lists what is left.

No credential or the external id is printed. Terraform's own output is not printed either.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, "/app/worker")

from lusiform_common.messages import (  # noqa: E402
    GenerationSucceeded,
    PlanFailed,
    PlanJob,
    PlanReady,
    VerifyFinished,
    VerifyJob,
)
from lusiform_common.sandbox import (  # noqa: E402
    PLAN_JSON,
    PLAN_TEXT,
    external_id_name,
    sandbox_prefix,
)

from app.config import WorkerSettings  # noqa: E402
from app.generation import GenerationHandler  # noqa: E402
from app.jobs import Job  # noqa: E402
from app.sandbox import handlers as sandbox  # noqa: E402
from app.sandbox.access import S3StateSerial, SecretsExternalIds, StsRoleChecker  # noqa: E402
from app.sandbox.terraform import (  # noqa: E402
    SubprocessTerraform,
    TerraformError,
    write_access_config,
)
from tests.templates_support import TEMPLATES_ROOT  # noqa: E402
from tests.test_generation import FakeResults, envelope, make_job  # noqa: E402

REGION = os.environ.get("LIVE_REGION", "us-east-1")
RUN = "lt" + uuid.uuid4().hex[:8]
TAG = [{"Key": "lusiform-live-test", "Value": RUN}]


def say(step: str, **facts: Any) -> None:
    print(json.dumps({"step": step, **facts}, default=str), flush=True)


def load_policies() -> Any:
    path = Path("/app/api/app/sandbox/policies.py")
    spec = importlib.util.spec_from_file_location("lusiform_api_policies", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["lusiform_api_policies"] = module
    spec.loader.exec_module(module)
    return module


class LiveTerraform(SubprocessTerraform):
    def _run(self, workdir: Path, *args: str) -> str:
        try:
            return super()._run(workdir, *args)
        except TerraformError as exc:
            # Test account only: show why Terraform stopped (the product never sends this text).
            tail = exc.output.replace(os.environ.get("LIVE_EXTERNAL_ID", "\0"), "(external id)")
            say("terraform failed", command=args[0], timed_out=exc.timed_out, output=tail[-1800:])
            raise

    """The real runner, plus the test credentials. Production drops AWS_ACCESS_KEY_ID and friends
    (the task role comes from the container endpoint); a laptop has only keys."""

    PASS = (
        *SubprocessTerraform.PASS,
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    )


def main() -> int:
    session = boto3.Session(region_name=REGION)
    creds = session.get_credentials().get_frozen_credentials()
    os.environ["AWS_ACCESS_KEY_ID"] = creds.access_key
    os.environ["AWS_SECRET_ACCESS_KEY"] = creds.secret_key
    if creds.token:
        os.environ["AWS_SESSION_TOKEN"] = creds.token
    sts, iam, s3, sm = (session.client(n) for n in ("sts", "iam", "s3", "secretsmanager"))
    ident = sts.get_caller_identity()
    account, caller = ident["Account"], ident["Arn"]
    say("identity", account=account, principal=caller, region=REGION, run=RUN)
    expected = os.environ.get("LIVE_EXPECT_ACCOUNT")
    if expected and expected != account:
        say("refused", reason="the credentials are for a different account than expected")
        return 2

    policies = load_policies()
    partner_id = uuid.uuid4()
    external_id = uuid.uuid4().hex + uuid.uuid4().hex
    os.environ["LIVE_EXTERNAL_ID"] = external_id
    artifacts = f"lusiform-{RUN}-artifacts-{account}"
    state = f"lusiform-{RUN}-state-{account}"
    role_name = f"LusiformLive{RUN}Plan"
    role_arn = f"arn:aws:iam::{account}:role/{role_name}"
    policy_arns: list[str] = []
    secret_name = external_id_name(partner_id)
    ok = True

    try:
        # -- 1. helpers ----------------------------------------------------------------------
        for bucket in (artifacts, state):
            kwargs: dict[str, Any] = {"Bucket": bucket}
            if REGION != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": REGION}
            s3.create_bucket(**kwargs)
            s3.put_public_access_block(
                Bucket=bucket,
                PublicAccessBlockConfiguration={
                    "BlockPublicAcls": True,
                    "IgnorePublicAcls": True,
                    "BlockPublicPolicy": True,
                    "RestrictPublicBuckets": True,
                },
            )
            s3.put_bucket_tagging(Bucket=bucket, Tagging={"TagSet": TAG})
        sm.create_secret(Name=secret_name, SecretString=external_id, Tags=TAG)
        apply_docs = policies.apply_documents("startup", "1.0.0")
        # The same step the setup view takes: IAM refuses ${aws:PrincipalAccount} in an ARN.
        plan_docs = policies.for_account(policies.plan_documents(apply_docs), account)
        for doc in plan_docs:
            try:
                made = iam.create_policy(
                    PolicyName=f"LusiformLive{RUN}-{doc.name}",
                    PolicyDocument=json.dumps(doc.policy),
                    Tags=TAG,
                )
            except ClientError as exc:
                say(
                    "policy rejected",
                    document=doc.name,
                    characters=doc.characters,
                    code=exc.response["Error"]["Code"],
                    message=exc.response["Error"]["Message"],
                )
                raise
            policy_arns.append(made["Policy"]["Arn"])
        trust = policies.trust_policy(caller, external_id, policies.PLAN_SESSION)
        iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(trust),
            Tags=TAG,
            MaxSessionDuration=3600,
        )
        for arn in policy_arns:
            iam.attach_role_policy(RoleName=role_name, PolicyArn=arn)
        say(
            "helpers created",
            artifact_bucket=artifacts,
            state_bucket=state,
            plan_role=role_arn,
            plan_policies=len(policy_arns),
        )
        time.sleep(15)  # IAM is eventually consistent

        # -- 2. render the real template -----------------------------------------------------
        settings = WorkerSettings(
            job_queue_url="http://unused/q",
            artifact_bucket=artifacts,
            state_bucket=state,
            templates_dir=TEMPLATES_ROOT,
            worker_role="plan",
            aws_region=REGION,
        )
        results = FakeResults()
        gen = make_job("minimum", partner_id=partner_id)
        GenerationHandler(settings, s3, results, "http://unused/r")(envelope(gen))
        made = [m for m in results.messages() if isinstance(m, GenerationSucceeded)]
        assert made, "the project could not be rendered"
        manifest_sha = made[0].manifest.sha256
        say("project rendered", files=made[0].file_count, region=gen.region)

        # -- 3. the real handlers ------------------------------------------------------------
        def write_config(folder: Path, **kw: Any) -> Any:
            """The product's config, except the `state` profile gets the test keys. On ECS that
            profile has no keys and the SDK uses the task role from the container endpoint, which
            cannot be reproduced on a laptop."""
            access = write_access_config(folder, credential_source="Environment", **kw)
            text = access.config_file.read_text().replace(
                "[profile state]\n",
                "[profile state]\n"
                f"aws_access_key_id = {creds.access_key}\n"
                f"aws_secret_access_key = {creds.secret_key}\n"
                + (f"aws_session_token = {creds.token}\n" if creds.token else ""),
            )
            access.config_file.write_text(text)
            return access

        sandbox.write_access_config = write_config  # type: ignore[assignment]
        parts: dict[str, Any] = {
            "externals": SecretsExternalIds(sm),
            "roles": StsRoleChecker(sts, REGION),
            "state": S3StateSerial(s3, state),
            "terraform": lambda access: LiveTerraform(access, timeout_seconds=1500),
        }
        out = FakeResults()
        verify = VerifyJob(
            job_id=uuid.uuid4(),
            partner_id=partner_id,
            role="plan",
            account_id=account,
            role_arn=role_arn,
            region=REGION,
        )
        sandbox.VerifyHandler(settings, s3, out, "http://unused/r", **parts)(
            Job("verify", verify.job_id, json.loads(verify.model_dump_json()))
        )
        verified = [m for m in out.messages() if isinstance(m, VerifyFinished)][-1]
        say("verify plan role", ok=verified.ok, reason=verified.reason)
        ok &= verified.ok

        plan = PlanJob(
            job_id=uuid.uuid4(),
            partner_id=partner_id,
            project_id=gen.project_id,
            version_id=gen.version_id,
            version_number=gen.version_number,
            action="apply",
            template="startup",
            template_version="1.0.0",
            region=gen.region,
            account_id=account,
            role_arn=role_arn,
            manifest_sha256=manifest_sha,
            variables={
                "container_image": "public.ecr.aws/nginx/nginx:stable",
                "container_port": 80,
                "health_check_path": "/",
                "certificate_arn": "",
                "deletion_protection": False,
                "skip_final_snapshot": True,
            },
        )
        started = time.time()
        sandbox.PlanHandler(settings, s3, out, "http://unused/r", **parts)(
            Job("plan", plan.job_id, json.loads(plan.model_dump_json()))
        )
        final = out.messages()[-1]
        if isinstance(final, PlanReady):
            prefix = sandbox_prefix(partner_id, gen.project_id, gen.version_number, plan.job_id)
            text = (
                s3.get_object(Bucket=artifacts, Key=f"{prefix}{PLAN_TEXT}")["Body"].read().decode()
            )
            document = json.loads(
                s3.get_object(Bucket=artifacts, Key=f"{prefix}{PLAN_JSON}")["Body"].read()
            )
            say(
                "plan ready",
                seconds=round(time.time() - started),
                counts=final.counts.model_dump(),
                state_serial=final.state_serial,
                terraform=final.terraform_version,
                plan_hash=final.plan_hash[:16] + "...",
                resources=len(document.get("resource_changes", [])),
                plan_text_lines=len(text.splitlines()),
                lock_or_state_written=[
                    o["Key"] for o in s3.list_objects_v2(Bucket=state).get("Contents", [])
                ],
            )
        else:
            assert isinstance(final, PlanFailed)
            say("plan FAILED", code=final.code, message=final.message)
            ok = False

        # -- 4. what the plan role can and cannot do ----------------------------------------
        def assume(external: str, session_name: str) -> dict[str, Any] | None:
            try:
                return sts.assume_role(  # type: ignore[no-any-return]
                    RoleArn=role_arn, RoleSessionName=session_name, ExternalId=external
                )["Credentials"]
            except ClientError:
                return None

        granted = assume(external_id, "lusiform-plan-probe")
        say("assume with right id and session", allowed=granted is not None)
        ok &= granted is not None
        wrong_id = assume("not-the-external-id", "lusiform-plan-probe")
        say("assume with wrong external id", allowed=wrong_id is not None)
        ok &= wrong_id is None
        wrong_session = assume(external_id, "lusiform-apply-probe")
        say("assume with an apply session name", allowed=wrong_session is not None)
        ok &= wrong_session is None
        if granted:
            ec2 = boto3.client(
                "ec2",
                region_name=REGION,
                aws_access_key_id=granted["AccessKeyId"],
                aws_secret_access_key=granted["SecretAccessKey"],
                aws_session_token=granted["SessionToken"],
            )
            ec2.describe_vpcs()
            say("plan role can read", describe_vpcs=True)
            for label, call in (
                ("create_vpc", lambda: ec2.create_vpc(CidrBlock="10.99.0.0/16", DryRun=True)),
                (
                    "create_security_group",
                    lambda: ec2.create_security_group(GroupName="x", Description="x", DryRun=True),
                ),
                ("create_internet_gateway", lambda: ec2.create_internet_gateway(DryRun=True)),
            ):
                try:
                    call()
                    code = "ALLOWED (dry run succeeded)"
                except ClientError as exc:
                    code = exc.response["Error"]["Code"]
                denied = code in ("UnauthorizedOperation", "AccessDenied")
                say("plan role write attempt", call=label, result=code, denied=denied)
                ok &= denied
    except Exception as exc:  # noqa: BLE001 - report, then clean up
        say("test error", type=type(exc).__name__, detail=str(exc)[:300])
        ok = False
    finally:
        cleanup(iam, s3, sm, role_name, policy_arns, [artifacts, state], secret_name)
        left = leftovers(iam, s3, sm, role_name, policy_arns, [artifacts, state], secret_name)
        say("cleanup", remaining=left)
        ok &= not left
    say("RESULT", ok=ok)
    return 0 if ok else 1


def cleanup(
    iam: Any, s3: Any, sm: Any, role: str, policies: list[str], buckets: list[str], secret: str
) -> None:
    def quiet(fn: Any, **kw: Any) -> None:
        try:
            fn(**kw)
        except ClientError:
            pass

    for arn in policies:
        quiet(iam.detach_role_policy, RoleName=role, PolicyArn=arn)
    quiet(iam.delete_role, RoleName=role)
    for arn in policies:
        quiet(iam.delete_policy, PolicyArn=arn)
    quiet(sm.delete_secret, SecretId=secret, ForceDeleteWithoutRecovery=True)
    for bucket in buckets:
        try:
            pages = s3.get_paginator("list_object_versions").paginate(Bucket=bucket)
            for page in pages:
                items = [
                    {"Key": v["Key"], "VersionId": v["VersionId"]}
                    for v in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]
                ]
                if items:
                    s3.delete_objects(Bucket=bucket, Delete={"Objects": items})
        except ClientError:
            pass
        quiet(s3.delete_bucket, Bucket=bucket)


def leftovers(
    iam: Any, s3: Any, sm: Any, role: str, policies: list[str], buckets: list[str], secret: str
) -> list[str]:
    left: list[str] = []
    try:
        iam.get_role(RoleName=role)
        left.append(f"role {role}")
    except ClientError:
        pass
    for arn in policies:
        try:
            iam.get_policy(PolicyArn=arn)
            left.append(f"policy {arn}")
        except ClientError:
            pass
    for bucket in buckets:
        try:
            s3.head_bucket(Bucket=bucket)
            left.append(f"bucket {bucket}")
        except ClientError:
            pass
    try:
        # A force-deleted secret can answer for a few seconds with a DeletedDate.
        for _ in range(10):
            if "DeletedDate" in (found := sm.describe_secret(SecretId=secret)):
                break
            time.sleep(2)
        else:
            left.append(f"secret {found['Name']}")
    except ClientError:
        pass
    return left


if __name__ == "__main__":
    sys.exit(main())
