# Verification: Diagram

Paths are relative to `api/tests/` unless they start with `worker/`, `common/` or `web/`.

## Run (9.1)

| Check | Command | Result |
| --- | --- | --- |
| API tests | `docker compose run --rm api uv run pytest -q` | 804 passed |
| API lint, format, types, tenant-access guard | `ruff`, `mypy`, `python -m tools.check_tenant_access app` | clean (129 files; 64 scanned) |
| Worker tests | `docker compose run --rm --no-deps worker uv run pytest -q` | 305 passed, 5 skipped (validator-container tests) |
| Worker lint, format, types | `ruff`, `mypy` | clean |
| Shared contracts | `pytest` in `common/` | 142 passed |
| Web tests | `docker compose run --rm --no-deps web pnpm test --run` | 230 passed (the Terraform page file now has 23) |
| Web lint, types, build | `pnpm lint`, `pnpm typecheck`, `pnpm build` | clean |

The template suite (`templates/scripts/run-tests.sh`) was not re-run after this spec. It renders through
the worker's renderer, which this spec did not change; the only change to `worker/app/graph.py` is a
public wrapper, `expected_count`.

**Timing (NFR 1).** `worker/tests/test_diagram.py::test_a_diagram_job_for_a_standard_project_takes_well_under_ten_seconds`
asserts under 10 s; the real figure for render, validate and parity is about 0.05 s per fixture. A local
round trip through the compose stack (generation, diagram job, results queue, API) finished the diagram
job 9.1 s after the version was cut, including generation.

**Parity on the template fixtures (NFR 3).** `test_every_template_fixture_has_zero_mismatches` passes for
all five fixtures (`az1`, `az2`, `default`, `maximum`, `minimum`). The local round trip stored
`validation=passed`, `parity=passed`, no mismatches, and the package job then ran by itself.

## Requirements (9.2)

| Req | Criterion | Proof |
| --- | --- | --- |
| 1.1 | Generation success enqueues a diagram job | `isolation/test_diagram_api.py::test_a_successful_generation_queues_one_diagram_job_through_the_outbox` |
| 1.2 | A live or finished job is returned, no duplicate | `test_requesting_a_diagram_returns_the_live_job_and_starts_no_duplicate`, `test_only_a_failed_diagram_job_is_replaced`, `test_a_repeated_generation_result_queues_no_second_diagram_job` |
| 1.3 | `.drawio` and SVG from the stored graph | `worker/tests/test_diagram.py::test_the_job_writes_both_files_and_reports_the_checks`; the job reads `graph.json` and checks it against `graph_sha256` (`test_a_graph_that_differs_from_its_recorded_hash_stops_the_job`) |
| 1.4 | No XML, layout or drawn input | `test_the_diagram_message_cannot_carry_xml_or_layout`, `test_the_job_message_has_no_field_for_diagram_xml_or_layout`, `test_the_diagram_request_takes_no_body_that_could_carry_xml`, `test_the_function_inputs_refuse_xml_and_layout`, `test_a_diagram_cannot_be_edited_or_replaced` (405) |
| 2.1 | One fixed algorithm, no auto-layout | `compute_layout` is a pure function of the graph; `test_the_same_graph_always_gives_the_same_layout`; golden layouts in `worker/tests/golden/diagram/` |
| 2.2 | Byte-identical files | `test_both_files_are_byte_identical_across_runs`, `test_two_jobs_for_the_same_version_write_identical_files` |
| 2.3 | Region, VPC, zones and subnet tiers as containers; every node inside its group | `test_every_node_is_inside_its_group_and_every_group_inside_its_parent`, `test_siblings_never_overlap`, `test_zones_are_columns_with_the_subnet_tiers_in_a_fixed_order`, `test_one_zone_still_shows_both_columns...` |
| 2.4 | Approved icons only | `test_every_drawn_node_type_is_in_the_approved_icon_set`, `test_an_unapproved_shape_fails` |
| 2.5 | No credentials, account IDs or notes | `test_the_files_hold_no_timestamp_host_account_or_note`, `test_no_intake_text_reaches_the_diagram_files` |
| 3.1 to 3.3 | Well-formed, edges reference existing shapes, approved shapes | `test_a_file_that_is_not_well_formed_fails`, `test_an_edge_to_a_missing_shape_is_dangling`, `test_an_edge_to_a_group_is_caught_by_parity_as_dangling`, `test_a_duplicate_id_and_a_missing_parent_fail`, `test_entity_expansion_is_rejected_not_expanded`, `test_an_external_entity_is_rejected` |
| 3.4 | Result stored with the artifact | `test_a_finished_diagram_is_stored_with_its_checks_and_audited`; `test_migrations_0007.py` |
| 4.1 | Every Terraform resource drawn or listed hidden | `test_missing_in_diagram_when_a_block_is_neither_drawn_nor_hidden`, `..._the_terraform_has_a_resource_the_graph_does_not_know` |
| 4.2 | Every drawn node has a block, with the expected count | `test_extra_in_diagram_when_a_drawn_resource_has_no_terraform_block`, `test_count_mismatch_*`, `test_a_count_that_follows_the_parameters_is_expected_not_mismatched` |
| 4.3 | Every edge has a Terraform reference | `test_edge_without_reference_when_two_drawn_resources_are_not_connected_in_terraform`, `test_an_edge_is_not_supported_just_because_both_ends_reference_the_vpc`, `test_the_parsed_terraform_finds_the_blocks_and_the_cross_module_references` |
| 4.4 | Each mismatch lists type, subject and place | `test_each_mismatch_names_its_type_subject_and_place`; `isolation/test_diagram_api.py::test_the_state_lists_each_mismatch...`; web mismatch table test |
| 4.5 | Failed parity blocks export and diagram download | `test_a_failed_parity_blocks_packaging_in_either_order`, `test_a_download_is_refused_until_validation_and_parity_pass`, `test_a_diagram_that_failed_validation_is_not_downloadable` |
| 4.6 | Parity reaches the status module and the export gate | `test_the_version_is_validated_only_when_parity_and_the_gate_both_pass`, `test_the_newest_diagram_result_decides_parity`; `isolation/test_status_derivation.py` |
| 4.7 | Only "Regenerate" | `web/src/pages/DiagramPage.test.tsx::offers Regenerate as the only way forward and no edit or fix`; `test_a_diagram_whose_parity_failed_is_rendered_again_on_request` |
| 5.1 | Preview with zoom, fit, layer filter | `DiagramPage.test.tsx` ("the canvas") |
| 5.2 | Inspector: type, address, attributes, connections, Files link | `DiagramPage.test.tsx::shows type, address, attributes, connections and a link to the source`; `TerraformPage.test.tsx::opens a file at the line that declares a resource` |
| 5.3 | Validation and parity status; mismatches on failure | `DiagramPage.test.tsx` ("a parity mismatch") |
| 5.4 | Downloads when both checks pass | `test_a_passing_diagram_downloads_through_a_five_minute_link_and_is_audited`; `DiagramPage.test.tsx` ("downloads") |
| 5.5 | Architecture canvas slot shows the same preview | `web/src/pages/ArchitecturePage.test.tsx::shows the same preview as the Diagram stage, sanitized...` |
| 5.6 | Progress while a job runs | `DiagramPage.test.tsx::shows progress while a job runs`; `ArchitecturePage.test.tsx::shows progress in the diagram slot` |
| 6.1 | `build_architecture_model`, `render_drawio`, `get_diagram_validation` with schema-checked inputs | `test_render_drawio_returns_the_same_job_as_the_endpoint`, `test_get_diagram_validation_matches_the_endpoint`, `test_build_architecture_model_returns_the_stored_graph`, `test_the_function_inputs_refuse_xml_and_layout` |
| 6.2 | Partner and project scoped, logged | `test_the_functions_refuse_another_partners_version`, `test_each_call_is_logged_with_project_user_and_parameters` |
| 6.3 | No model-written XML | the same input tests; the functions return the graph, a job, or results only |
| 7.1 | Endpoints through repositories and in the isolation suite | `isolation/endpoints.py` (five diagram routes); `test_isolation.py` (`diagram_artifacts` is now repository covered); tenant-access guard clean |
| 7.2 | Partner prefix and short-lived presigned links | `diagram_keys` puts the partner id first; `S3ArtifactStore.presign` refuses another partner's key and anything over 300 s |
| 7.3 | Audit on finish | `test_a_finished_diagram_is_stored_with_its_checks_and_audited` (`diagram.requested`, `.started`, `.finished`, `.failed`, `.downloaded`) |
| NFR 2 | Server-side SVG, no third party | `worker/app/diagram/svg.py` draws directly; `test_the_svg_is_inert_and_selectable` |

## Not done, and known gaps

- **Icon terms were not read.** At your instruction the SVG preview now embeds the official AWS
  Architecture Icons (package `Icon-package_07312026`, downloaded from
  <https://aws.amazon.com/architecture/icons/>). The files are in `worker/app/diagram/assets/aws/`,
  unmodified, with a `manifest.json` of SHA-256 hashes (a test fails if a file changes) and a
  `NOTICE.md`. The page that publishes the package does not give its terms in text this project
  could read, and the package has no licence file, so the terms themselves have not been checked.
  Someone should read them before a release ships the worker image or customer files. The embedded
  artwork is only scaled, never recoloured or redrawn.
- **Shape names** were checked against draw.io's own palette source (`jgraph/drawio`, `Sidebar-AWS4.js`):
  every node shape and the region, VPC, availability zone and subnet group styles appear there. The
  private and data subnet colours were corrected to match. No file was opened in draw.io itself.
- **Dark mode (open question 2):** not built. The screen `c97b4669...` was not used.
- **Parity strictness (open question 1):** every mismatch type blocks, as the design defaults. The
  reference check accepts a path through resources that are not drawn (and through subnets), so it cannot
  catch two resources that are only connected through such a path being wrongly joined.
- **Screens:** built from the three Stitch screens with these differences: no NAT gateway, private
  application subnet, Graviton instance class, "Sync State", undo/redo or assistant panel (none exist in
  the template); no percentage on the rendering state (the job has no progress to report); "Status: AST
  in sync" and "Monitoring & Security Governance" are not shown; "Regenerate" renders the diagram again,
  because a version's Terraform cannot be regenerated (versions are immutable).
- **The preview is served by the API** (`GET .../diagram/preview.svg`, with a locked-down
  Content-Security-Policy), not through a presigned link as the design says, so the browser needs no
  cross-origin access to the bucket. Downloads still use presigned links.
- **Not run:** no browser or visual check of the SVG or the page; no file opened in draw.io; the
  template suite was not re-run; the worker and validator images were not rebuilt for the two new
  dependencies (`python-hcl2` 7.3.1, `defusedxml` 0.7.1), only the local venv volume has them.
