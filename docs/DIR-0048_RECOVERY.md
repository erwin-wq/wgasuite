# DIR-004.8 recovery checkpoint

- Branch: `feature/dir-0047-0048-reconcile-and-reads`
- Baseline: `03710bf` (post-release group member role and alias hardening, #82); DIR-004.7
  reconciliation is the preceding commit on the same branch.
- Asana: parent DIR-004 task `1218820278533716` (no separate DIR-004.8 subtask id recorded).
- Scope (owner decision 6, 2026-12-19): read-only privilege catalogue and OU-path rendering of
  OU-scoped role assignments. `customers.get` is excluded; no new DWD scope, no write path.
- Privilege catalogue: `POST /organizations/{id}/google-workspace/admin-privileges/list`.
  Connector-operation access to the tenant's customer is checked before the service is built
  (cross-customer actors get 403 and a `rejected` audit with `{"read_only": true}`). The service
  verifies the immutable customer ID, then makes one `privileges.list(customer=<id>)` call with
  only `admin.directory.rolemanagement.readonly` and `num_retries=0`. The nested
  `childPrivileges` tree is flattened depth-first (sorted by service and privilege name) with
  parent name and depth; maximum depth 8 and 10,000 entries; malformed shapes, control
  characters and duplicate `(service, privilege, parent)` entries fail closed as
  `google_api_error`; over-budget is `google_operation_budget_exceeded`. A child without
  `serviceId` inherits its parent's service. Audit metadata is count-only (`privilege_count`,
  `service_count`).
- OU paths: role inventory, assignment detail, principal resolution and per-user assignments add
  `org_unit_path` and `org_unit_resolution` (`not_applicable` | `resolved` | `unknown` |
  `unavailable`) to each assignment. Only when at least one assignment is OU-scoped, the service
  makes one bounded `orgunits.list(type=allIncludingParent)` call for the already verified
  customer with `admin.directory.orgunit.readonly` (new `list_path_index` on the OU service; the
  same hierarchy validation as the OU inventory). IDs are compared without Google's `id:` prefix.
  Unknown IDs are `unknown`; Google read failures (permission, 5xx, invalid hierarchy) degrade to
  `unavailable` without hiding the assignment; tenant-context failures (recovery lockdown,
  lifecycle block, unverified identity, access denied, tenant mismatch) are re-raised. Audits
  record only counts (`org_unit_paths_resolved/unknown/unavailable`) or the resolution value, never
  OU IDs or paths.
- Frontend: `AdminPrivilegeCatalog` (on-demand "Load catalogue", search, service name,
  parent/indent, OU-scopable badge, scope-specific error message, reset on tenant switch) below
  the admin-roles inventory; role details show readable service names once the catalogue is
  loaded. `orgUnitScopeLabel` renders the path, "Unknown OU (id)" or "OU path unavailable (id)" in
  the role's assignment list, the assignment detail (with the immutable ID kept visible) and the
  per-user assignment view. A path is shown only when the backend marked it `resolved`.
- Tests: new `backend/tests/test_google_workspace_admin_privileges.py` (service contract, fail-closed
  shapes, depth/budget, error mapping, OU resolution/unknown/unavailable/context-error
  propagation, single OU read per request, detail/principal/per-user enrichment, cross-tenant user
  rejection before any OU read, endpoint contract, cross-customer 403, sanitized error mapping,
  count-only audits). Frontend: `adminRoleScope.test.ts`, new cases in
  `AdminRolesInventory.test.tsx` and `UserAdminRoleAssignments.test.tsx`. Playwright: new
  mocked-API test with axe (WCAG 2.0/2.1/2.2 A/AA) on the admin-roles view before and after
  loading the catalogue on desktop, laptop and mobile.
- Validation: `make backend-checks` passed (1152 passed, 22 opt-in PostgreSQL skips; parity valid
  at 709 rows); the 22 PostgreSQL-only tests passed on disposable PostgreSQL 16. ESLint,
  TypeScript, 341 frontend unit tests (44 files), production build and `npm audit` (0
  vulnerabilities) passed; Playwright passed 104 tests with 22 intentional skips.
- Parity: `directory.privileges.list` is `implemented`/`partial` with automated evidence only
  (`live_google=false`); `directory.role_assignments.list/get` keep `verified` for the previously
  live-accepted reads and note that the OU-path enrichment is mock-tested only.
- Migration: none.
- Known limits: `recovery_lockdown` on the admin-role and privilege endpoints still maps to 502
  through the shared lookup status map (pre-existing sibling behavior; group endpoints already
  map it to 503). Tenants without the `orgunit.readonly` grant see OU paths as unavailable.
- Live boundary: mocked Google only; no live read or write was performed. Live read-only
  acceptance (catalogue and OU-path comparison against an independent read) needs per-increment
  owner approval (decision 9).
- Next action: review and merge; then, if approved, a live read-only comparison as in DIR-004.3/.4.
