# Verification: Generation Pipeline

Result of the final check (tasks 10.1 and 10.3). Paths are relative to `api/tests/` unless they
start with `worker/`, `common/`, `web/` or `infra/`.

## Run (10.1)

| Check | Command | Result |
| --- | --- | --- |
| API tests (migrations, isolation, jobs, estimates) | `docker compose run --rm api uv run pytest -q` | 623 passed |
| API lint, format, types, tenant-access guard | `ruff check .`, `ruff format --check .`, `mypy .`, `python -m tools.check_tenant_access app` | clean (113 files; 56 scanned) |
| Worker tests, including LocalStack | `docker compose run --rm worker uv run pytest -q` | 146 passed |
| Worker lint, format, types | `ruff`, `mypy` | clean |
| Shared contracts | `docker compose run --rm --no-deps -w /app/common api pytest -q` | 43 passed |
| Template suite (now rendered by the real renderer) | `templates/scripts/run-tests.sh -q` | 471 passed |
| Web tests | `docker compose run --rm --no-deps web pnpm test --run` | 173 passed |
| Web lint, types, build | `pnpm lint`, `pnpm typecheck`, `pnpm build` | clean |
| Infra | `terraform fmt -check -recursive`, `terraform test` in six modules, `terraform validate` for staging and prod | all pass |
| Local round trip | a version cut against the running compose stack | `succeeded` in about 1 s |

**Local round trip.** With the compose stack up, a version created through the API went through the
outbox, the LocalStack jobs queue, the worker and S3, then the results queue back to the API. The
job reached `succeeded`, the graph and two artifacts were recorded, and the audit rows
`generation.requested`, `generation.started` and `generation.succeeded` were written. No intake
notes were found in the uploaded objects and the dead-letter queue was empty.

**Performance (NFR 1 and 2).**
- Graph build, render and manifest for all five fixtures: `worker/tests/test_performance.py`, limit
  5 s. The measured time is a few milliseconds.
- An assumption edit with a warm price cache: `isolation/test_estimates_api.py::
  test_an_assumption_edit_with_a_warm_cache_answers_within_three_seconds`, limit 3 s, over ten edits
  through the real app and database. The Pricing API is a stub, so this proves our side of the budget,
  not a live API.

**Not verified.**
- `pricing_map.json` has never been run against the real AWS Pricing API (no credentials were
  available). Run `python -m tools.verify_pricing_map` and correct any entry it reports.
- The infra changes were validated with mocked-provider tests, `fmt` and `validate`. Nothing was
  planned or applied.
- No screen was viewed in a browser or compared visually with Stitch.
- The ±15% estimate target (NFR 3) cannot be judged until the consultants' baselines exist. The
  harness reports "baselines missing" and exits with status 3 until then.

## Acceptance criteria (10.3)

### 1. Generation jobs

| Criterion | Proof |
| --- | --- |
| 1.1 A version creation enqueues a job | `isolation/test_generation_jobs.py::test_cutting_a_version_creates_a_queued_job_and_one_outbox_message`, `::test_a_parameter_edit_enqueues_its_own_job`, `::test_the_job_and_message_exist_if_and_only_if_the_version_does`, `::test_a_message_survives_a_crash_between_commit_and_publish` |
| 1.2 An existing queued, running or succeeded job is returned | `::test_requesting_generation_returns_the_existing_job_without_a_duplicate`, `::test_a_running_or_succeeded_job_is_returned_too`, `::test_only_a_failed_job_is_replaced_by_a_new_one` |
| 1.3 Status and a safe error | `::test_job_status_and_a_safe_error`, `::test_the_latest_job_of_a_version_can_be_read_without_starting_one`; web: `ArchitecturePage.test.tsx` "shows a safe error for a failed job and starts a new one on request" |
| 1.4 Payload: identifiers, template version, region, parameters; no notes or secrets | `::test_the_payload_never_carries_notes_or_secrets`; `common/tests/test_messages.py::test_a_job_cannot_carry_notes_or_anything_unnamed`; `worker/tests/test_generation.py::test_neither_objects_nor_results_contain_notes_or_credentials`. **Exception:** the payload also carries the project and customer names for the README, as `design.md` allows. Requirement 1.4 lists identifiers only. |
| 1.5 Retry, then fail and dead-letter | `worker/tests/test_generation.py::test_a_transient_error_is_retried_with_a_growing_backoff`, `::test_after_the_last_attempt_it_reports_failed_and_leaves_the_message_for_the_dlq`; `worker/tests/test_localstack.py::test_transient_errors_retry_three_times_then_fail_and_dead_letter` (real SQS); `infra/modules/job-queue/tests/queues.tftest.hcl` |
| 1.6 The worker reports without database access | `worker/tests/test_boundary.py`; results flow only through `lusiform_common.messages`; `infra/modules/worker-service/tests/task_role.tftest.hcl` |

### 2. Architecture graph

| Criterion | Proof |
| --- | --- |
| 2.1 Built from the inventory and parameters before rendering | `worker/app/graph.py`; `worker/tests/test_graph.py::test_parameters_reach_node_attributes_and_module_inputs`; the renderer takes only the graph (`worker/tests/test_render.py::test_module_inputs_come_from_the_graph_not_from_other_parameters`) |
| 2.2 Typed nodes, edges, groups for region, VPC, AZs, subnets and layers | `worker/tests/test_graph.py::test_groups_form_a_tree_under_the_region`, `::test_every_node_maps_to_one_address_and_has_a_known_layer`, `::test_edges_join_existing_nodes_and_are_not_duplicated` |
| 2.3 Every node maps to one Terraform address; none for a resource the project does not create | `::test_every_resource_appears_exactly_once_and_nothing_extra`, `::test_no_nat_gateway_and_no_enterprise_services` |
| 2.4 Canonical bytes, SHA-256 stored | `::test_identical_bytes_across_runs`, `::test_bytes_do_not_depend_on_input_order`, `::test_graph_matches_the_stored_golden_file`; `isolation/test_generation_jobs.py::test_success_records_graph_artifacts_and_audit_and_calls_the_hook` |
| 2.5 A stored graph is immutable | database trigger on `architecture_graphs`; `ArchitectureGraphRepository` has no update; `::test_a_different_graph_for_the_same_version_fails_the_job_and_stores_nothing`; no endpoint writes a graph |

### 3. Terraform rendering

| Criterion | Proof |
| --- | --- |
| 3.1 Rendered from the graph and template modules | `worker/tests/test_render.py` (all) |
| 3.2 Modules, root files, variables, tfvars example, README, manifest | `::test_module_files_are_copied_unchanged_and_tests_are_left_out`, `::test_manifest_records_version_parameters_graph_hash_and_every_file_hash` |
| 3.3 Byte-identical output; no timestamps | `::test_same_inputs_render_the_same_bytes_every_time`, `::test_no_timestamps_or_run_specific_values`, `::test_manifest_bytes_are_stable_and_carry_no_timestamps` |
| 3.4 No credentials, account IDs or notes | `::test_no_credentials_or_account_ids`, `::test_display_names_reach_the_readme_only_and_are_escaped` |
| 3.5 Matches the template golden output | `worker/tests/test_render.py::test_output_matches_the_template_golden_files_byte_for_byte`; `templates/tests/test_golden.py` (the template suite now renders through the real renderer) |
| 3.6 Stored under the partner and version prefix and recorded in `artifacts` | `worker/tests/test_generation.py::test_uploads_graph_project_and_manifest_under_the_partner_prefix`; `isolation/test_generation_jobs.py::test_success_records_graph_artifacts_and_audit_and_calls_the_hook` |
| 3.7 Validation hook after success | `app/hooks.py`; `::test_success_records_graph_artifacts_and_audit_and_calls_the_hook`, `::test_a_failing_hook_rolls_the_result_back` (the hook is a no-op until the validation spec) |

### 4. Architecture stage

| Criterion | Proof |
| --- | --- |
| 4.1 Form options and bounds come from the schema | web: `ArchitecturePage.test.tsx` "builds its fields, options and bounds from the template schema"; `lib/parameterSchema.test.ts` |
| 4.2 Unapplied changes, stale marks, Regenerate and Revert | "marks the outputs stale and lists each change with old and new values", "undoes a single change", "reverts everything" |
| 4.3 Regenerate creates a new version through the parameter API; progress shown | "sends the full typed parameter set with an idempotency key and opens the new version", "shows progress while the job runs, then lets the consultant continue" |
| 4.4 An invalid parameter shows its bound and blocks Regenerate | "shows the bound inline and blocks Regenerate", "enforces maximum at least minimum" |
| 4.5 A slot for the diagram | "leaves a slot for the diagram" |

### 5. Cost estimate

| Criterion | Proof |
| --- | --- |
| 5.1 Computed by the estimate service from the graph, assumptions and Pricing API prices | `test_estimate_service.py::test_a_two_zone_project_totals_what_the_formulas_and_prices_say`; `test_estimate_quantities.py` |
| 5.2 Each line: service, resource, unit, price, quantity, monthly cost | `test_estimate_service.py::test_each_line_names_service_resource_unit_price_quantity_and_cost`; web: `EstimatePage.test.tsx` "lists each line item with service, resource, unit, price, quantity and monthly cost" |
| 5.3 Monthly, annual (12 times), snapshot time, region | `test_estimate_service.py::test_every_figure_is_a_decimal_and_the_annual_total_is_twelve_times_the_monthly`; web: "shows the monthly and annual totals, the budget use and the snapshot" |
| 5.4 Budget percentage | `test_estimate_service.py::test_budget_use_is_a_percentage_to_one_decimal`; `isolation/test_estimates_api.py::test_budget_use_compares_with_the_intake_ceiling`; web: "flags a monthly total over the budget ceiling" |
| 5.5 An assumption edit saves a new set and estimate and leaves Terraform unchanged | `isolation/test_estimates_api.py::test_an_assumption_edit_makes_a_new_set_and_estimate_and_leaves_terraform_alone`, `::test_the_old_estimate_and_assumption_set_are_kept`; web: "saves an edit as a new estimate and shows it" |
| 5.6 Basis statement | `test_estimate_service.py::test_the_basis_statement`; web: "states its basis and makes no claim beyond it" |
| 5.7 First set from the partner default, else the platform default | `isolation/test_estimates_api.py::test_the_first_estimate_copies_the_platform_defaults_and_prices_the_graph`, `::test_a_partner_default_takes_precedence_over_the_platform_default`, `::test_another_partners_default_is_never_used`; `test_migrations_0005.py::test_platform_default_row_exists_with_every_assumption` |
| 5.8 Every figure comes from the estimate service | all figures are `Decimal` strings from `app/estimate/`; the web formats strings and computes nothing (`web/src/lib/money.ts`); no model text is involved |

### 6. Price cache

| Criterion | Proof |
| --- | --- |
| 6.1 Cached per region and service code, with a TTL | `test_pricing.py::test_a_miss_calls_the_api_and_caches_the_price`, `::test_an_expired_price_is_fetched_again`, `::test_prices_are_cached_per_region_service_and_filters`; `test_migrations_0005.py` (the `price_cache` table) |
| 6.2 A fresh cached price makes no API call | `test_pricing.py::test_a_cached_price_is_used_without_calling_the_api`; `isolation/test_estimates_api.py::test_a_warm_cache_makes_an_assumption_edit_call_nothing` |
| 6.3 API down: use the cached price and show its age; nothing cached: an error naming the item | `test_pricing.py::test_when_the_api_is_down_an_expired_price_is_used_and_marked_stale`, `::test_when_the_api_is_down_and_nothing_is_cached_the_item_is_named`; `isolation/test_estimates_api.py::test_expired_prices_are_used_and_flagged_when_the_api_is_down`, `::test_a_missing_price_returns_an_error_naming_the_item_and_stores_nothing`; web: "warns about old prices and how old they are", "names the missing price when the Pricing API is down and nothing is cached" |
| 6.4 Refresh prices makes a new estimate | `isolation/test_estimates_api.py::test_refresh_fetches_new_prices_into_a_new_estimate_with_the_same_assumptions`, `::test_refresh_with_the_api_down_fails_and_keeps_the_current_estimate`; web: "fetches a new estimate" |

### 7. CSV export

| Criterion | Proof |
| --- | --- |
| 7.1 Line items, unit prices, quantities, monthly costs, both totals | `isolation/test_estimates_api.py::test_the_csv_has_header_rows_columns_items_and_totals`; `test_estimate_csv.py::test_layout_is_headers_blank_columns_items_totals` |
| 7.2 Region, snapshot time, version number, assumption values | same tests; `::test_the_csv_follows_the_current_estimate` |
| 7.3 Formula injection neutralized in every text cell | `test_estimate_csv.py::test_cells_that_start_like_formulas_get_an_apostrophe`, `::test_hostile_text_in_any_cell_is_neutralized_after_parsing` |

### 8. Isolation, audit, observability

| Criterion | Proof |
| --- | --- |
| 8.1 Every new endpoint through the repository layer and in the isolation suite | `isolation/test_isolation.py::test_every_registered_route_is_in_the_endpoint_table`, `::test_tenant_endpoints_refuse_cross_partner_access`, `::test_every_tenant_table_is_classified`; tenant-access guard clean; `isolation/test_estimates_api.py::test_another_partners_estimates_and_graphs_are_unreadable` |
| 8.2 Artifact keys include the partner id; the API reads only the caller's partner | `worker/tests/test_generation.py::test_uploads_graph_project_and_manifest_under_the_partner_prefix`; `isolation/test_generation_jobs.py::test_keys_outside_the_jobs_own_prefix_are_refused`; `isolation/test_estimates_api.py::test_a_graph_key_outside_the_callers_partner_is_never_read` |
| 8.3 Audit rows when a job starts or finishes | `isolation/test_generation_jobs.py::test_started_marks_the_job_running_and_audits_without_an_actor`, `::test_success_records_graph_artifacts_and_audit_and_calls_the_hook`, `::test_failure_stores_the_safe_message_and_audits_the_code` |
| 8.4 Metrics: job duration and failure rate, Pricing API calls, cache hit rate | `test_metrics.py`; `isolation/test_generation_jobs.py::test_a_finished_job_counts_once_with_its_duration`, `::test_a_failed_job_counts_as_failed`; `PricingApiCalls` and `PriceCacheLookups` in `app/estimate/pricing.py` |

### Non-functional

| Requirement | Proof |
| --- | --- |
| NFR 1: graph build and render under 5 s | `worker/tests/test_performance.py` |
| NFR 2: an assumption edit under 3 s with a warm cache | `isolation/test_estimates_api.py::test_an_assumption_edit_with_a_warm_cache_answers_within_three_seconds` (stubbed Pricing API) |
| NFR 3: within ±15% on 3 of 4 pilot scenarios | not met or missed yet: `api/tools/estimate_accuracy.py` is ready and `test_estimate_accuracy_harness.py` proves it never reports success without baselines. It needs the consultants' manual estimates and a verified pricing map. |

## Departures from `design.md`

The template and the steering files win over the design where they differ:

- **No NAT gateway.** The template has none, so the graph, the pricing map and the estimate have none.
  With two zones the database is one node with `multi_az`, not a second standby node.
- **Manifest location.** `manifest.json` sits at the version prefix root next to `graph.json`, as the
  design's layout shows, and does not list itself.
- **Display names in the job payload.** See criterion 1.4.
- **A read-only generation endpoint** (`GET .../generation`) was added, so a page can show progress or a
  failure without starting a new job.
- **The platform default assumptions are seeded by migration 0005**, although `tech.md` says migrations
  stay data-free. Task 1.2 requires the row to exist; it is reference data, not tenant data.
- **Screens:** the Architecture and Estimate screens show NAT gateways, Graviton instances, a manifest hash
  and a rendered diagram. None of those belong to the template or to this spec, so none was built. The
  stale footer reads "N unapplied changes", as the task note requires. "Back to Diagram" is "Back to
  Architecture" and "Continue to Terraform" is disabled until that stage exists.

## Known limits

- The pricing map is unverified against the live API, and several estimate formulas are simplifications:
  the `database_storage_gb` assumption is recorded but the database line bills the provisioned storage;
  the load balancer's own public IPv4 addresses are not counted; the load balancer capacity formula models
  new connections and bytes only; data transfer and log ingestion use the first paid price tier. The
  platform default assumption values are placeholders.
- The first `GET .../estimate` for a version creates its first assumption set and estimate (a write on a
  read), under any role.
- The worker's retry limit (`MAX_ATTEMPTS`, 3) must equal the jobs queue's `maxReceiveCount` (3 in
  `infra/` and LocalStack); changing one without the other breaks the "report failed once, then
  dead-letter" behaviour.
- `api/tests/estimate_support.py` reads the worker's golden graphs through a read-only mount in
  `compose.yaml`; the tests skip when it is absent.
