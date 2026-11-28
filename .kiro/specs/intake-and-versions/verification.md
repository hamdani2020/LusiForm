# Verification: Intake and Versions

Result of the final check (tasks 13.1 and 13.2). Paths are relative to `api/tests/`
unless they start with `web/`.

## Run (13.1)

| Check | Command | Result |
| --- | --- | --- |
| API tests, including migrations and isolation | `docker compose run --rm api uv run pytest -q` | 439 passed |
| Isolation suite and migrations only | `... pytest -q tests/isolation tests/test_migrations.py tests/test_migrations_0002_0003.py` | 192 passed |
| Lint, format, types | `ruff check .`, `ruff format --check .`, `mypy .` | clean (80 files) |
| Tenant-access guard | `python -m tools.check_tenant_access app` | OK, no violations |
| Web tests | `docker compose run --rm --no-deps web pnpm test --run` | 83 passed |
| Web lint, types, build | `pnpm lint`, `pnpm typecheck`, `pnpm build` | clean |

**500 ms target (NFR 1).** `isolation/test_performance.py` loads one partner with 200 projects,
3 versions each and 4 validation runs per version, then takes the 95th percentile of 20 calls
through the real app and database. Both `GET /api/projects?limit=200` and
`PUT /api/projects/{id}/intake` finish well under the limit (20 list calls took about 0.5 s in
total). This is a test-container measurement, not a staging one.

**Not verified.** Nothing was checked in a real browser, and the screens were not compared
visually with Stitch. The web tests run against a fake server, not the running API. The
accessibility checks are structural (names, descriptions, roles, tab order) and a keyboard
walk-through in jsdom; no screen reader or axe run was done.

## Acceptance criteria (13.2)

### 1. Projects

| Criterion | Proof |
| --- | --- |
| 1.1 Create a project; list shows creator and time | `isolation/test_projects_api.py::test_create_returns_project_and_writes_audit`, `::test_list_is_partner_scoped_and_carries_the_list_fields` |
| 1.2 Only supported regions | `test_intake_model.py::test_region_list_is_one_config_value`, `isolation/test_projects_api.py::test_region_error_names_the_field`; web: `src/pages/ProjectsPage.test.tsx` "opens the New project dialog with a read-only template and the three regions" |
| 1.3 List scoped to partner with name, customer, version, status, updated | `isolation/test_projects_api.py::test_list_is_partner_scoped_and_carries_the_list_fields`, `isolation/test_isolation.py::test_project_collection_is_scoped_to_the_callers_partner` |
| 1.4 Filter by status and owner | `isolation/test_projects_api.py::test_list_get_and_filters`, `::test_owner_filter_separates_consultants_in_one_partner`; `isolation/test_status_derivation.py::test_parameter_edit_after_validation_needs_regeneration`; web: ProjectsPage "filters by status", "asks the API for the caller's own projects" |
| 1.5 Empty state with one primary action, no import | web: ProjectsPage "shows one New project action and the eight-stage explainer" |
| 1.6 Dialog shows the template read-only | web: ProjectsPage "opens the New project dialog with a read-only template" |

### 2. Intake

| Criterion | Proof |
| --- | --- |
| 2.1 The nine fields | `test_intake_model.py::test_nine_fields_eight_required` |
| 2.2 Workload, availability and sensitivity options | `test_intake_model.py::test_bounds_and_enums`; `test_intake_schema_export.py` |
| 2.3 No failover region, compliance baseline or guardrail | `test_intake_model.py::test_removed_fields_rejected`; web: IntakePage "shows the six sections, the stage heading and a locked region" |
| 2.4 Same validation in API and web, message names the field | `test_intake_model.py::test_every_field_error_names_the_field_in_both_paths`, `::test_web_schema_matches_model_bounds_and_enums`, `test_intake_schema_export.py`; web: IntakePage "names the field in an error tied to the input, and does not save the bad value" |
| 2.5 Progress count; Create disabled until valid | web: IntakePage "restores a saved draft and counts complete required fields", "keeps Create version disabled until all required fields are valid" |
| 2.6 Draft saved, last-saved time shown | `isolation/test_intake_draft_api.py::test_partial_saves_merge_and_record_last_saved`; web: IntakePage autosave tests ("saves the valid fields when a field loses focus", "saves after a pause in typing", "shows who last saved the draft") |
| 2.7 Notes: limit, never logged, never in names | `test_intake_model.py::test_notes_limit_is_4000_and_errors_and_logs_do_not_echo_notes`; `isolation/test_intake_draft_api.py::test_notes_are_stored_but_never_logged`; `isolation/test_versions_api.py::test_cut_creates_v1_with_derived_parameters_and_audit` (audit row carries no notes) |

### 3. Suggestions

| Criterion | Proof |
| --- | --- |
| 3.1 Parameters derived from intake and schema defaults | `test_suggestions.py::test_other_defaults_kept_and_sensitivity_changes_nothing`, `::test_against_real_startup_schema_when_available` |
| 3.2 99.9% gives two zones, 99.5% one | `test_suggestions.py::test_az_rule` |
| 3.3 Same intake, same parameters | `test_suggestions.py::test_repeat_calls_identical_and_inputs_unmodified` |
| 3.4 Accept or dismiss, choice recorded | `isolation/test_intake_draft_api.py::test_dismissed_suggestions_are_stored_replaced_and_survive_intake_saves`; web: IntakePage "AZ suggestion" tests. **Partly met:** only a dismissal is stored; accepting records nothing because the default already applies it. |

### 4. Versions

| Criterion | Proof |
| --- | --- |
| 4.1 Create from a valid intake, next number | `isolation/test_versions_api.py::test_cut_creates_v1_with_derived_parameters_and_audit`, `::test_numbers_increase_and_versions_are_not_overwritten`, `::test_incomplete_intake_is_refused_naming_each_missing_field` |
| 4.2 Immutable | `isolation/test_versions_immutability.py::test_the_database_refuses_update_and_delete_of_a_cut_version`, `::test_editing_the_draft_after_a_cut_leaves_the_version_unchanged` |
| 4.3 Template version recorded and allowed in the environment | `isolation/test_versions_api.py` (local environment takes the newer draft; published only elsewhere) |
| 4.4 Idempotent retry | `isolation/test_idempotency_api.py` (all), `isolation/test_versions_parameters.py::test_idempotent_retry_returns_the_same_version` |
| 4.5 Concurrent creation numbers are unique and sequential | `isolation/test_versions_api.py::test_concurrent_cuts_get_unique_sequential_numbers`, `isolation/test_versions_immutability.py::test_create_retries_once_when_the_number_is_taken`; `test_migrations_0002_0003.py::test_version_number_unique_per_project` |

### 5. Parameter editing

| Criterion | Proof |
| --- | --- |
| 5.1 Validated against the version's template schema | `isolation/test_versions_parameters.py::test_edit_keeps_the_source_versions_template`, `test_parameter_schema.py` |
| 5.2 Out of bounds rejects the whole change, no version | `isolation/test_versions_parameters.py::test_out_of_bounds_names_every_bad_parameter_and_creates_no_version`, `::test_incomplete_set_is_rejected` |
| 5.3 Valid change creates a new version; source unchanged | `isolation/test_versions_parameters.py::test_valid_change_creates_a_new_version_and_leaves_the_source_unchanged` |
| 5.4 Returns the new version and the changed list | same test |
| 5.5 Unknown parameters rejected | `isolation/test_versions_parameters.py::test_unknown_parameters_are_rejected` |

Behaviour added beyond the criteria: an edit that changes nothing is refused with 422
(`::test_unchanged_parameters_create_no_version`).

### 6. History and compare

| Criterion | Proof |
| --- | --- |
| 6.1 Newest first with number, creator, time, template version, status | `isolation/test_versions_read_api.py::test_list_is_newest_first_and_open_returns_stored_values`; web: `VersionHistoryPage.test.tsx` "lists versions newest first with creator, time, template semver and status" |
| 6.2 Open returns intake and parameters as stored | `isolation/test_versions_read_api.py` (same test); web: "shows the intake and parameters exactly as stored, as text" |
| 6.3 Compare returns differing fields with old and new | `isolation/test_versions_compare.py`; web: "compares the previous version with the newest by default and shows the diff" |
| 6.4 Immutability explained in the UI | web: "explains that versions are immutable and that edits create new versions" |

### 7. Status

| Criterion | Proof |
| --- | --- |
| 7.1 Derived from stored facts, never stored | `test_version_status.py`; `isolation/test_status_derivation.py` |
| 7.2 Project status is the latest version's, plus needs regeneration | `test_version_status.py::test_project_status`; `isolation/test_status_derivation.py::test_parameter_edit_after_validation_needs_regeneration` |
| 7.3 One place | `app/version_status.py` is the only module that derives status; the routers call it and nothing else computes it |

### 8. Isolation, audit, idempotency

| Criterion | Proof |
| --- | --- |
| 8.1 Every endpoint through the repository layer and in the isolation suite | `isolation/test_isolation.py::test_every_registered_route_is_in_the_endpoint_table`, `::test_tenant_endpoints_refuse_cross_partner_access`; tenant-access guard OK. The schema endpoint is registered as `COLLECTION` because the template catalog is platform-global. |
| 8.2 Audit on project create and version cut | `isolation/test_projects_api.py::test_create_returns_project_and_writes_audit`; `isolation/test_versions_api.py::test_cut_creates_v1_with_derived_parameters_and_audit`; `isolation/test_versions_parameters.py::test_edit_is_audited_without_values` |
| 8.3 Writes accept `Idempotency-Key` | `isolation/test_idempotency_api.py`; web: ProjectsPage "creates the project with an idempotency key", IntakePage autosave tests |

### Non-functional

| Requirement | Proof |
| --- | --- |
| NFR 1: 500 ms | `isolation/test_performance.py` (see above) |
| NFR 2: usable with the agent disabled | web: IntakePage "offers no agent dependency: the assistant panel hides and shows"; the form never calls an agent endpoint |
| NFR 3: design system and accessible forms | web: IntakePage "accessibility" tests (accessible names, no positive tabindex, errors as alerts tied to fields, polite save status, keyboard-only completion and submit). Design match not checked visually. |

## Deviations from the Stitch screens

The PRD and Technical Design win over the screens, so these differ on purpose:

- Projects: no "Last validation" or "Est. monthly" columns and no search box. Those facts belong to later specs.
- New project dialog: the callout says "single VPC, ECS Fargate, managed PostgreSQL on RDS", not "public ALB, multi-AZ".
- Intake: availability options read "99.5%" and "99.9%" with a note that it is a design target, not an uptime guarantee. The assistant panel is a placeholder with no sample dialogue and no model name.
- Version history: no estimate, manifest hash, download, sandbox or compliance content, and no "Create Draft from v2".

## Known limits

- The project list loads at most 200 projects and filters and pages them in the browser. The footer says so at the limit.
- A saved intake field cannot be emptied (the draft merges); notes can be cleared.
- The version status tools are assumed to be `terraform_fmt`, `terraform_validate`, `tflint` and `checkov` (`REQUIRED_TOOLS`). The validation spec must write those names.
- `api/app/parameter_schema.py` is a copy of `templates/template_tools/schema.py`; a test fails if they drift.
- Open questions in `design.md` (launch regions, the traffic-to-task table, `customer_name`) are still open.
