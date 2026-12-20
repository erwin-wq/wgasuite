# DIR-002.2 recovery checkpoint

- Branch: `feature/dir-0026-group-create`
- Baseline: `7de7b88` (LIC-001.2 guarded license changes, #96)
- Asana: parent DIR-002 task `1218820278584110` (no separate DIR-002.2 subtask id recorded)
- Scope: guarded creation of one Google Workspace group (email, name, description) and guarded
  update of the name and/or description of one existing group. Group delete, email rename, group
  settings (Groups Settings API), description clearing, bulk and CSV are out of scope.

## Contract

- Role: customer administrator (`require_groups_admin`), the same as group alias and member
  writes. Recovery lockdown is enforced through the shared local authorization helper.
- Scope decision: writes reuse `admin.directory.group` (the DWD grant already required for
  DIR-002.1 group aliases and GW-007 member writes); reads keep `admin.directory.group.readonly`.
  No new scope and no existing scope was broadened.
- Validation: name 1–73 characters, description up to 4096 characters, email local part up to 64
  characters matching `^[a-z0-9_'-]+(?:\.[a-z0-9_'-]+)*$`, domain must be a verified primary or
  secondary domain (`GET .../groups/changes/domains`). Control, format, surrogate, private-use and unassigned
  Unicode characters are rejected; newline and tab are allowed in descriptions only.
- Create:
  1. `POST .../groups/create/reauthenticate` issues a reauthentication grant bound to the actor,
     session and a digest of email, name and description.
  2. `POST .../groups/create/preview` checks the address against local claims (pending/unresolved
     user creation, user rename destination, group alias and group create), active users and
     user aliases, groups and group aliases (`groups.get`, 404 = free) and recently deleted users.
     The state fingerprint binds "absent". Returns a digest-only, five-minute, single-use
     confirmation and requires the typed acknowledgement `CREATE GROUP <email>`.
  3. `POST .../groups/create/execute` re-validates all local bindings (session, connector id and
     revision, customer, grant), re-reads the address, then sends exactly one `groups.insert` with
     `num_retries=0`. A 409 maps to `group_change_address_conflict` (failed).
- Update:
  1. `POST .../groups/update/preview` resolves the group by immutable ID inside the verified
     customer (`groups.get` plus `groups.list(customer, query=email:)`), shows a before/after diff
     and binds name, description and etag into the fingerprint. No-ops and description clears are
     refused. Lighter confirmation: an impact checkbox instead of a typed phrase; no
     reauthentication.
  2. `POST .../groups/update/execute` takes the group claim lock, then re-reads the group (etag,
     name, description) under it immediately before the write, compares the fingerprint and
     sends exactly one `groups.patch` containing only `name`/`description`, with
     `num_retries=0`. Residual window: the Directory `groups.patch` is not etag-conditional, so a
     change made in Google Admin between that re-read and the patch (milliseconds) is not
     detected; the response is then verified against the approved values.
- Unknown outcomes: ambiguous transport errors and unverifiable responses record `unknown` with a
  correlation id. `POST .../groups/changes/reconcile` observes read-only within a bounded window
  (create: present with matching content = reconciled; absent or different content = stays
  unknown, because Google can take minutes to show a new group, so the address claim stays
  active; update: approved values = reconciled, previous values = failed). A failed read in the
  window discards any earlier observation, so a stale read never decides the outcome.
  `POST .../groups/changes/resolve-unknown` with `RESOLVE UNKNOWN` lets any customer administrator
  close an unknown outcome after one fresh read-only observation; conflicting observations are
  closed as reconciled with status `observed_conflicting` for manual follow-up. An absent create
  can only be closed as not applied (`failed`) at least 10 minutes after the write was submitted;
  earlier attempts get `group_change_resolution_too_early` (409). Nothing is ever resubmitted.
- Verification of write responses and observations compares name/description after the same
  normalisation as input validation (trim; CRLF to LF; empty description = none) on both sides,
  so harmless whitespace normalisation by Google does not turn a success into `unknown`.
- Confirmation rows are reused per target, but rejecting a pending row always matches the
  caller's token digest, so a failing execute cannot reject another administrator's newer
  preview. Succeeded and reconciled rows are never overwritten: when the target is reused they
  move to a unique history key (`<target>#<row id>`) and a new row takes the target.
- Domain decision: create is limited to verified primary and secondary domains. Google documents
  that users and groups automatically get an address on every domain alias, and the Admin
  console offers only primary/secondary domains for a new group's address; there is no
  authoritative statement that a group primary address on an alias domain is supported, so
  domain aliases are excluded until proven against a live tenant.
- Address claims: a pending or unresolved group-create confirmation blocks the same address in user
  creation, primary-email rename, user aliases, group aliases and user undelete
  (`group_creation_claim_exists` in `google_workspace_address_claims.py`).
- Audit: `google_workspace.group_change.*` events with operation, status, correlation id and
  digests only; names, descriptions and tokens are never stored in audit metadata. All routes
  call `no_store`.

## Migration

Additive revision `0035_group_changes` (down revision `0034_orgunit_delete`) creates
`google_workspace_group_change_confirmations` with one row per target (`email:<addr>` or
`group:<id>`) per organization, check constraints on operation, status, reauthentication grant and
group id, and a RESTRICT foreign key to the reauthentication grants. Downgrade refuses to drop a
non-empty table. Tenant removal, tenant lifecycle and connection replacement include the new
table. Originally numbered `0034`; renumbered to `0035` after DIR-003.7 (#98) took
`0034_orgunit_delete`.

## Validation (2026-12-20)

- Backend (SQLite): 1457 passed, 42 opt-in PostgreSQL skips; ruff clean.
- PostgreSQL 16 (disposable): 42 PostgreSQL-only tests passed, including the new constraint,
  one-row-per-target and concurrent single-consume tests; `upgrade head -> downgrade -1 -> upgrade
  head` passed with a single head `0034_group_changes`.
- Frontend: ESLint and `tsc -b` clean, vitest 386 tests in 50 files passed, production build OK.
- Playwright (mocked API): 119 passed, 28 intentional skips, including axe checks on the create
  dialog and the edit-details/unknown-resolution flow.
- Parity catalog valid (709 capabilities); `directory.groups.create` and `directory.groups.update`
  are `implemented`/`partial` with `live_google: false`; `directory.groups.delete` stays missing.

- After merging `origin/main` (DIR-001.4, #97): backend 1508 passed / 42 skips, PostgreSQL 42
  passed, vitest 391 passed in 51 files, Playwright 121 passed / 29 skips; CI green.
- Fix found by CI: `frontend/src/app.css` on main had an unterminated
  `.user-license-changes__list li > span` rule, which disabled every later rule (including the
  DIR-003.6 OU move coverage styles and this task's styles). Closed it; the "Open <email>" button
  after creation now wraps long addresses on the 390px mobile viewport.

- After the independent review fixes and merging `origin/main` (DIR-003.7, #98; migration
  renumbered to `0035_group_changes`): backend 1583 passed / 48 skips (82 group-change tests);
  PostgreSQL 48 passed; on disposable PostgreSQL 16 `upgrade head -> downgrade -1 -> upgrade head
  -> downgrade 0033_license_changes -> upgrade head` passed with a single head
  `0035_group_changes`; ESLint, `tsc -b`, vitest 399 passed in 52 files, build OK; Playwright
  123 passed / 30 skips.

## Known limits

- Description cannot be cleared (Google's patch semantics for an empty description are not
  verified); email rename is not supported.
- The 73-character name limit follows Google's documentation and is not live-verified.
- New groups get Google's default group settings; WGASuite does not read or change Groups
  Settings.
- Synthetic cleanup tooling does not cover the new table.
- Live boundary: mocked Google clients only; no Google Workspace write was performed or
  authorized.

## Next action

Merge, then a live acceptance on a
synthetic test group in the test tenant after owner approval.
