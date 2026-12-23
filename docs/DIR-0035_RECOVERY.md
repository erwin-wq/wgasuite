# DIR-003.5 recovery checkpoint

- Branch: `feature/dir-0035-ou-write-hardening`
- Baseline: `03710bf` (group member role and group alias post-release hardening, #82), Alembic
  head `0031_user_delete_undelete`.
- Asana task: DIR-003 `1218820346308737` (parent scope; this is increment DIR-003.5, approved by
  the owner as a release-gate item in `docs/DIR-003-004_INVENTORY.md`).
- Scope: retrofit the three pre-existing Organizational Unit write families — OU creation
  (`google_workspace_orgunit_creation.py`), OU description update
  (`google_workspace_orgunit_description.py`) and single-user OU move
  (`google_workspace_user_orgunit.py`) — with the connector/session binding and Google privilege
  preflight that the newer guarded families already use. No new Google operation, scope or
  endpoint; OU rename, reparent and delete remain DIR-003.7–.9.

## Contract

- Binding: each preview stores `connector_config_revision` (from the connector's
  `connection_config_revision`) and `session_binding_digest` (keyed digest of the exact bearer
  token, `get_current_session_binding`) next to the existing `connector_config_id`. Revision
  `0032_orgunit_write_bindings` adds both columns as nullable to
  `google_workspace_orgunit_creation_confirmations`,
  `google_workspace_orgunit_description_confirmations` and
  `google_workspace_user_orgunit_confirmations`. No row is rewritten.
- Execution: after token lookup and expiry, the connector is re-read from the database and
  `connector_session_binding_matches` (mutation-safety kernel) must hold before any Google client
  is built; the same check repeats after read-only revalidation. A different connector ID or
  revision, another bearer session, or a missing binding marks the confirmation `rejected` and
  returns the family's state-changed error (`google_orgunit_create_state_changed`,
  `google_orgunit_description_state_changed`, `google_orgunit_state_changed`, HTTP 409) with zero
  Google writes. The rejection consumes the approval; a new preview is required.
- Legacy rows: confirmations issued before `0032` have NULL bindings and are refused at execution
  as above (never executed unbound). They expire after five minutes anyway; an `unknown` legacy
  row stays reconcilable read-only.
- Reconciliation stays read-only and requires only that the organization's connector is still
  the bound connector record (`bound_connector_is_current`); otherwise
  `*_reconciliation_not_available`. A configuration-revision change deliberately does not block
  observation, so an unknown outcome is never stranded.
- Privilege preflight: `google_workspace_privilege_preflight.require_customer_privileges` (shared
  with DIR-001.3 password and GW-006.3 delete; behavior of those flows unchanged) reads the
  delegated subject's role assignments and requires, at preview and at execution:
  - OU creation: `ORGANIZATION_UNITS_CREATE`, `ORGANIZATION_UNITS_RETRIEVE`;
  - OU description: `ORGANIZATION_UNITS_UPDATE`, `ORGANIZATION_UNITS_RETRIEVE`;
  - user OU move: `USERS_UPDATE`, `USERS_RETRIEVE`, `ORGANIZATION_UNITS_RETRIEVE`.
  Only CUSTOMER-scoped assignments count; a super-administrator role satisfies any set;
  OU-scoped assignments never do. Missing evidence returns `google_orgunit_privilege_required`
  (HTTP 403); at execution the confirmation is `rejected` with no write.
- Description clearing: an empty or whitespace-only description is refused at preview with
  `google_orgunit_description_clear_unsupported` (HTTP 422) before tenant resolution, any Google
  request or any confirmation. DIR-003.4 live evidence: `{"description": ""}` and
  `{"description": null}` were both accepted by Google without clearing the value. The UI refuses
  the empty value locally and also maps the backend code.
- Tenant lifecycle: the new columns live on rows that tenant lifecycle invalidation, the
  connection-replacement pending-confirmation guard and tenant removal already cover; no new table
  or foreign key was added.

## Recovery

- Rejected confirmation after a connection change or new login: preview the operation again in the
  current session. Nothing was sent to Google.
- `google_orgunit_privilege_required`: assign the delegated administrator a customer-scoped role
  with the privileges above (or verify the super-administrator assignment), then preview again.
- Unknown outcome: use the existing reconcile endpoint with the same confirmation token; it reads
  only (`orgunits.list`/`orgunits.get`/`users.get`) and never retries the write.
- Unknown user OU move after the confirmation expired or without its token (added 2026-12-23): any
  customer administrator uses `POST .../users/changes/resolve-unknown` with the correlation ID; see
  `docs/MUTATION_SAFETY.md`.
- Downgrade: `alembic downgrade 0031_user_delete_undelete` is blocked while any OU confirmation row
  carries a binding (`Downgrade blocked: retain bound Organizational Unit write confirmations …`).
  Export or archive those rows deliberately first; do not delete evidence to force a downgrade.
  Running pre-`0032` code against bound rows would execute them unbound.

## Validation (local, mocked Google only)

- Backend (`make backend-checks`): Ruff, full pytest (1163 passed, 24 skipped), compileall,
  parity validation and `git diff --check` pass. New: 50 tests in
  `test_google_workspace_orgunit_write_hardening.py` (per flow: binding stored, exactly one write
  on the happy path, connector revision change, connector ID change, different session, three
  legacy-unbound variants, missing privilege at preview, privilege revoked before execution,
  OU-scoped role refused, exact delegated role accepted, missing role reader fails closed,
  reconciliation on a different connector; all six routes bind the bearer session and map the
  privilege error to 403; empty description API refusal) plus the rewritten empty-description and
  unapplied-update tests in `test_google_workspace_orgunit_description.py`.
- Mutation check: disabling the binding check fails 19 tests, disabling the privilege preflight
  fails 15, restoring the old clear behavior fails 4.
- PostgreSQL suite: 24 passed, including 2 new tests in
  `test_google_workspace_orgunit_write_hardening_postgres.py`.
- Revision `0032` passed `upgrade head -> downgrade -1 -> upgrade head` on a disposable
  PostgreSQL 16 container; with a bound row present the downgrade was refused and the head stayed
  at `0032`.
- Frontend: ESLint, TypeScript, Vitest (43 files, 333 tests), production build, `npm audit`
  (0 vulnerabilities) and Playwright (101 passed, 22 skipped) pass.
- Live boundary: no Google Workspace call was made. Live acceptance of the privilege preflight
  (for example a delegated non-super-admin role) requires separate authorization.

## Open points

- `USERS_UPDATE` is used for the user OU move as the conservative privilege; Google also lists a
  narrower "move users" privilege. A custom role holding only that privilege is refused (fail
  closed) until the exact `privilegeName` is confirmed via `privileges.list` (DIR-004.8).
- Revision `0032` may need renumbering at merge if another branch lands a `0032` first.
- DIR-003.4 still needs its owner-chosen restore route for the QA OU description; DIR-003.5 only
  prevents further clear attempts through WGASuite.
