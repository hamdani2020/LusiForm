# Verification: Validation and Packaging

Result of the final check (tasks 11.1 and 11.2). Paths are relative to `api/tests/` unless they
start with `worker/`, `common/`, `web/`, `infra/` or `templates/`.

## Run (11.1)

| Check | Command | Result |
| --- | --- | --- |
| API tests | `docker compose run --rm api uv run pytest -q` | 746 passed |
| API lint, format, types, tenant-access guard | `ruff check .`, `ruff format --check .`, `mypy .`, `python -m tools.check_tenant_access app` | clean (124 files; 62 scanned) |
| Worker tests | `docker compose run --rm worker uv run pytest -q` | 210 passed, 5 skipped |
| Worker tests with the real tools | `docker compose run --rm --no-deps validator uv run --no-sync pytest -q tests/test_validation.py` | 22 passed (the 5 skipped above) |
| Worker lint, format, types | `ruff`, `mypy` | clean |
| Shared contracts | `docker compose run --rm --no-deps -w /app/common api pytest -q` | 142 passed |
| Template suite | `templates/scripts/run-tests.sh -q` | 471 passed |
| Web tests | `docker compose run --rm --no-deps web pnpm test --run` | 204 passed |
| Web lint, types, build | `pnpm lint`, `pnpm typecheck`, `pnpm build` | clean |
| Infra | `terraform fmt -check -recursive`, `terraform test` in `job-queue`, `network`, `api-service`, `worker-service`, `validator-service`, `terraform validate` for staging and prod | all pass |

**Timing (NFR 1).** In the validator container, with the real pinned tools, the known-good rendered
project passes all four validators in 7.6 s (limit 40 s;
`worker/tests/test_validation.py::test_real_a_known_good_project_passes_the_gate_within_40_seconds`).
A local round trip through the compose stack (generation, outbox, validator on the internal-only
network, results queue, gate, base package) finished in 19 s.

**Pilot template (NFR 2).** The same round trip reported Checkov `0 high-severity findings, 2 medium,
7 low`, and `terraform fmt`, `validate` and `tflint` clean. Tool versions reported: Terraform 1.10.5,
tflint 0.54.0, Checkov 3.4.3.

## Requirements (11.2)

| Req | Criterion | Proof |
| --- | --- | --- |
| 1.1 | Generation success enqueues validation | `isolation/test_validation_pipeline.py::test_a_successful_generation_queues_one_validate_job_through_the_outbox`, `...a_repeated_generation_result_queues_no_second...` |
| 1.2 | All four validators run, each recorded | `worker/tests/test_validation.py` (real-tools tests; `run_all` returns four results in order); `isolation/test_validation_pipeline.py::test_finished_stores_one_run_per_tool_and_the_findings` |
| 1.3 | Isolated task, pinned tools, no network, no database | `worker/tests/test_validation.py::test_real_there_is_no_outbound_network`, `test_the_image_mirrors_the_provider_version...`, `test_the_tflint_ruleset_pin...`, `worker/tests/test_boundary.py`; `infra/modules/network/tests/validator.tftest.hcl` (no route, endpoints only; mutation-checked); `infra/modules/validator-service/tests/task_role.tftest.hcl` |
| 1.4 | Time budget | Timing above |
| 1.5 | Timeout or crash is `errored`, gate fails closed | `worker/tests/test_validation.py::test_a_tool_that_overruns_is_killed_and_reported_errored`, `test_checkov_parse_errors_and_bad_output_are_errored`; `isolation/test_validation_pipeline.py::test_an_errored_validator_refuses_the_download` |
| 2.1 | Per tool results stored | `isolation/test_terraform_stage_api.py::test_results_match_the_stored_runs`; `test_migrations_0006.py` |
| 2.2 | Findings stored with tool, rule, severity, message, file, line | `isolation/test_validation_pipeline.py::test_finished_stores_one_run_per_tool_and_the_findings`; `test_migrations_0006.py` |
| 2.3 | Validation view shows status, version, totals, filterable findings | `web/src/pages/TerraformPage.test.tsx` ("the Validation view"); `isolation/test_terraform_stage_api.py::test_findings_filter_by_severity_and_tool_and_page` |
| 2.4 | Finding opens the file at the line | `TerraformPage.test.tsx::links a finding's file and line into the Files view`, `opens a named file at a named line` |
| 2.5 | Report produced and in the package | `worker/tests/test_validation.py::test_the_report_is_deterministic...`; `worker/tests/test_packaging.py::test_builds_the_package_with_project_manifest_and_report`; `isolation/test_terraform_stage_api.py::test_the_report_downloads_as_stored` |
| 3.1 | Gate rule | `common/tests/test_validation.py` (truth table); `isolation/test_validation_pipeline.py::test_a_failed_or_errored_tool_blocks_the_gate...` |
| 3.2 | Versioned severity map tied to the Checkov pin | `worker/tests/test_severity.py` (map version must equal the installed Checkov) |
| 3.3 | Unmapped failing check is HIGH | `worker/tests/test_severity.py`; `worker/tests/test_validation.py::test_checkov_severity_comes_from_the_map_and_unknown_checks_are_high`; coverage test lists every Terraform check of Checkov 3.4.3 |
| 3.4 | No bypass, override, ignore | `isolation/test_validation_pipeline.py::test_the_gate_function_has_no_way_to_skip_a_check`, `test_no_route_can_override_the_gate`, `test_the_gate_is_computed_from_the_results_not_from_the_report`; `TerraformPage.test.tsx::disables download and continue, and offers no way around the block` |
| 3.5 | Failed gate blocks download; UI explains why and what to do | `isolation/test_packaging_api.py::test_a_failing_validator_refuses_the_download_for_both_kinds`, `test_a_passing_gate_with_pending_parity_is_refused`; `worker/tests/test_packaging.py::test_a_report_that_does_not_pass_the_gate_is_refused_even_when_asked`; `TerraformPage.test.tsx` ("the blocked state"). Sandbox planning belongs to the sandbox spec; the gate function it must call is `pipeline.export_allowed`. |
| 3.6 | Low, medium and warnings shown, not blocking | `common/tests/test_validation.py`; `worker/tests/test_validation.py::test_tflint_errors_fail_but_warnings_do_not`; the local round trip (2 medium, 7 low, gate passed) |
| 4.1 | File tree and read-only content with line numbers | `TerraformPage.test.tsx::shows the tree, the open file with line numbers...`; `isolation/test_terraform_stage_api.py::test_the_tree_is_the_manifest...`, `test_content_has_the_text_and_a_line_count` |
| 4.2 | Template version, manifest hash, Terraform and provider versions | same tests (`Project facts`) |
| 4.3 | Only manifest files, other paths rejected | `isolation/test_terraform_stage_api.py::test_any_path_outside_the_manifest_is_a_404_and_nothing_else_is_read` (20 paths), `test_a_stored_file_that_differs_from_the_manifest_is_refused` |
| 4.4 | No editing | `isolation/test_terraform_stage_api.py::test_there_is_no_way_to_write_a_file_or_a_result` (405); no text input in the viewer |
| 5.1 | Base package for a version that passes the gate | `worker/tests/test_packaging.py`; `isolation/test_validation_pipeline.py::test_a_passing_validation_with_parity_queues_the_package_job`; local round trip |
| 5.2 | Deterministic zip, SHA-256 recorded | `worker/tests/test_packaging.py::test_two_builds_of_the_same_version_are_byte_identical`, `test_the_same_entries_give_the_same_bytes_whatever_their_order`; `package_base` artifact row (`isolation/test_packaging_api.py`) |
| 5.3 | Full package with diagram and the viewed estimate, named | `isolation/test_packaging_api.py::test_the_full_package_adds_the_estimate_csv_named_with_its_number`, `..._includes_the_diagram_files_that_exist`, `test_the_same_inputs_reuse_the_stored_full_package` |
| 5.4 | Presigned URL, five minutes, after partner and gate checks | `isolation/test_packaging_api.py::test_the_base_download_is_a_five_minute_link...`, `test_a_link_cannot_outlive_five_minutes`, `test_the_other_partner_gets_a_404_not_a_link` |
| 5.5 | Gate failure refuses the URL | `isolation/test_packaging_api.py` ("blocked" tests); `web` `does not start a download when the button is pressed while blocked` |
| 5.6 | Audit row per download | `isolation/test_packaging_api.py::test_every_issued_link_appends_an_audit_row` |
| 6.1 | Contents list, individual downloads | `web/src/pages/HandoffPage.test.tsx::lists each item...`, `downloads the validation report and the estimate CSV by themselves` |
| 6.2 | Summary of gate, parity, sandbox, estimate | `HandoffPage.test.tsx::summarizes the gate, parity, sandbox and estimate`; `isolation/test_packaging_api.py` ("Handoff summary") |
| 6.3 | Download only, no sharing | `HandoffPage.test.tsx::only offers download, with no sharing, portal or signing` |
| 6.4 | Missing inputs say so | `HandoffPage.test.tsx::says not available yet for inputs that do not exist...`; `isolation/test_packaging_api.py::test_the_summary_says_what_is_not_available...` |
| 7.1 | Validated only when the gate and parity pass | `isolation/test_status_derivation.py` (status by run `status`, errored never validates, latest job decides); `isolation/test_validation_pipeline.py::test_a_passing_validation_without_parity_queues_no_package` |
| 7.2 | New endpoints in the isolation suite | `isolation/endpoints.py` (files, files/content, validation, findings, report, handoff, downloads); `test_isolation.py` (`validation_runs`, `validation_findings`, `diagram_artifacts` now repository covered); isolation suite passes |
| 7.3 | Audit on job start and finish | `isolation/test_validation_pipeline.py::test_started_marks_the_job_running_once`, `test_finished_stores_one_run_per_tool_and_the_findings` (`validation.started`, `validation.finished`, `validation.failed`, `package.*`) |
| NFR 3 | Tool versions match the pins | `worker/tests/test_validation.py::test_a_tool_at_the_wrong_version_fails_the_job`; the pins tests above |

## Not verified, and known gaps

- **Infra** is checked only with mocked AWS (`terraform test`, `validate`). Nothing was planned or
  applied against a real account, so the VPC endpoints, task definition and queue policies have not
  run for real. The interface endpoints cost money while they exist (five, in two subnets).
- **The severity map** (`worker/app/resources/checkov-severity.json`) is generated by rules and needs
  review by an AWS expert before the pilot. OSS Checkov 3.4.3 reports no severity of its own.
- **Parity** reads pending until the diagram spec writes `diagram_artifacts`, so no version is
  downloadable in a real deployment yet. That spec must call `pipeline.maybe_enqueue_package` when
  parity passes. The local round trip inserted a passed diagram row by hand.
- **Deploy order:** deploy the worker before the API. A `package` message reaching a worker without
  that handler is retried three times and moves to the dead-letter queue.
- **Sandbox planning** is out of this spec; it must use `pipeline.export_allowed`.
- **Screens:** built from the four Stitch screens with these deliberate differences. The
  "Re-run checks" button is not built (no endpoint reruns validation). "Continue to Sandbox" is
  "Continue to Handoff", because the Sandbox stage does not exist yet. The diagram preview and
  sandbox figures on the Handoff screen are not shown. The Validation eyebrow reads "Validation
  checks". The rail heading is the standard stage rail.
- **No browser or visual check** was done; the web checks are component tests in jsdom.
- **Download requests skip the idempotency store**, so each link is minted and audited per request.
