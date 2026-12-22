# DIR-002.3 recovery checkpoint

- Branch: `feature/dir-0023-group-delete`
- Baseline: `8553e33` (DIR-002.2 guarded group create/update, #99)
- Asana: parent DIR-002 task `1218820278584110` (no separate DIR-002.3 subtask id recorded)
- Scope: guarded deletion of exactly one Google group, resolved by immutable ID inside the
  verified customer. Bulk/CSV/selector deletes, group restore, deleting groups that hold
  administrator role assignments and dynamic/special groups are out of scope.

## Not restorable through WGASuite

The Directory API offers no group restore, and WGASuite has no restore workflow. Google Admin may
allow restoring a recently deleted group for a limited period; WGASuite does not rely on, test or
document that window as a recovery path. Treat every confirmed deletion as permanent: members,
aliases, the conversation archive and any access granted through the group address (shared
drives, files, calendars, sites) end. Re-creating the address creates a new, empty group with a
new immutable ID.

## Contract

- Role: customer administrator (`require_groups_admin`), the same as group create/update, alias
  and member writes. Recovery lockdown is enforced through the shared local authorization helper.
- Scopes: the write reuses `admin.directory.group` (already required by DIR-002.1/DIR-002.2);
  evidence reads use `admin.directory.group.readonly` and the DIR-004 role inventory scope
  `admin.directory.rolemanagement.readonly`. No new scope and no existing scope was broadened.
  Without the role-management grant every deletion is refused as unverifiable.
- Table: the DIR-002.2 family `google_workspace_group_change_confirmations` with operation
  `group_delete`. The target key is `group:<immutable id>`, shared with name/description
  updates, so an update and a deletion of the same group serialize on one row; succeeded and
  reconciled rows still move to a history key (`<target>#<row id>`) when the target is reused.
- Evidence (`GoogleWorkspaceGroupDeleteService._collect_evidence`), read fresh at check, at
  preview and again under the `group:<id>` advisory lock immediately before the write. Every item
  is part of the state fingerprint:
  1. identity: immutable ID, primary address, name, description and `etag`, proven inside the
     verified customer (`groups.get` + `groups.list(customer, query=email:)`);
  2. direct members: exact `members.list(includeDerivedMembership=false)` with at most 10 pages
     of 200 (2,000 members); duplicate IDs, repeated or invalid page tokens or a failed read are
     *unverifiable* and refuse. The fingerprint binds every
     `type:id:role`; owners, managers and nested groups are counted for the administrator. An
     exhausted budget is a permanent refusal (`group_too_large_to_verify`, error
     `group_delete_refused`), not a "try again later" evidence error: retrying cannot help;
  3. aliases (editable and non-editable): shown, deleted together with the group;
  4. administrator role assignments: the DIR-004.6 inventory
     (`roles.list` + `roleAssignments.list` for the verified customer) matched on the group's
     immutable ID, which also covers its aliases. Any assignment refuses the deletion (deleting
     the group would silently revoke administrator rights); a failed read refuses as
     unverifiable;
  5. parent groups: `groups.list(userKey=<group address>)`, at most 5 pages (1,000 parents);
     counted and shown; a failed read refuses as unverifiable and an exhausted budget refuses
     permanently (`group_too_large_to_verify`). A parent group whose immutable ID appears as
     `assignedTo` in the same role inventory refuses the deletion
     (`parent_group_holds_admin_role`). Rationale: both lists are already read, and WGASuite
     does not model whether or how Google extends an administrator role held by a group to the
     members of its nested groups. Removing this group from such a parent could therefore
     silently change who holds administrator rights, so the deletion fails closed instead of
     guessing;
  6. guards: dynamic/special groups (the GW-007 `membership_mutable` rule) are refused, and so is
     a group with an executing or unknown WGASuite membership, member-role, alias, update or
     deletion change.
  Tenant-context failures (lockdown, inactive customer, tenant mismatch, not found) are never
  downgraded to "unverifiable"; they fail the request.
- Flow:
  1. `POST .../groups/delete/check` — read-only evidence, `deletable`, refusal codes, typed
     phrase and known limitations. Stores nothing and issues no approval.
  2. `POST .../groups/delete/reauthenticate` — password grant bound to actor, session, connector
     revision and a digest of the group ID (`google_workspace_group_delete:<digest>`).
  3. `POST .../groups/delete/preview` — refuses locally first if an earlier change of the group is
     unresolved, re-reads all evidence, refuses any refusal (`group_delete_refused`, or
     `group_delete_evidence_unavailable` when only unverifiable items block), takes the group
     lock, consumes the grant and stores a digest-only, five-minute, single-use confirmation.
  4. `POST .../groups/delete/execute` — validates the local bindings (customer, connector id and
     revision, session, consumed grant) before any Google client, checks the typed
     `DELETE GROUP <address>`, verifies the Google customer, takes the group lock, re-reads the
     confirmation (a concurrent execute stops here with `group_change_confirmation_used`),
     re-reads all evidence, compares the fingerprint, re-validates the bindings, atomically
     consumes the confirmation and sends exactly one `groups.delete(groupKey=<immutable id>)`
     with `num_retries=0`.
- Pre-write outcomes: a hard refusal or a fingerprint difference rejects the caller's own pending
  row (token-digest scoped) — `group_delete_refused` / `group_change_state_changed`; a group that
  is gone or outside the customer rejects it too. A transient evidence read failure
  (`group_delete_evidence_unavailable`) leaves it pending for a retry within its lifetime.
- Write outcomes: success (empty response) = `succeeded`. Timeouts, network errors and 5xx =
  `unknown` with a correlation id. A Google 404 from `groups.delete` is also `unknown`
  (`google_group_not_found`): the group may have been deleted by this request whose response
  was lost, or by someone else, so it goes through normal read-only reconciliation instead of
  being recorded as failed. Any other 4xx = `failed` (nothing retried).
- Unknown outcomes use the shared `POST .../groups/changes/reconcile` (original actor, bounded
  window) and `POST .../groups/changes/resolve-unknown` (any customer administrator, typed
  `RESOLVE UNKNOWN`, one fresh read):
  - observer authority first (mirrors DIR-003.7 `_require_reconcile_authority`): a 404 is only
    meaningful when the reader could have seen the group, so before any Google read the verified
    customer must equal the confirmation's `google_customer_id`, and the delegated subject must
    hold a customer-scoped (not org-unit-scoped) super-admin role or `GROUPS_RETRIEVE` /
    `GROUPS_ALL` in the DIR-004 role inventory. Otherwise the request fails with
    `group_change_reconciliation_not_available` and the row stays `unknown`;
  - 404 by immutable ID = observed deleted → `reconciled` (`observed_applied_unattributed`);
  - still present: Google can keep showing a just-deleted group for a short while, so a present
    group stays `unknown` while the write is younger than 10 minutes (reconcile returns
    `unknown`; resolve-unknown returns `group_change_resolution_too_early`), and is recorded as
    not applied (`failed`, `observed_not_applied`) only after that minimum age (the reverse of
    the DIR-002.2 create rule);
  - a read that fails within the window discards earlier observations. Nothing is resubmitted.
- Address claims: an `executing` or `unknown` deletion keeps the group's primary address claimed
  (`group_deletion_claim_exists`, consulted by `group_creation_claim_exists` and the group-create
  address check, and through `group_alias_claim_exists` by user creation, rename and aliases), so
  other workflows should not take the address until the deletion is observed; see follow-up 2
  for the remaining gap. A pending deletion does not claim it
  (the group still owns it in Google), and a succeeded, reconciled or failed one releases it.
  Alias addresses are not separately claimed (see known limits).
- Audit: `google_workspace.group_change.delete_checked|delete_reauthenticated|delete_previewed|
  deleted` plus the shared `reconciled`/`unknown_resolved` events, with group id, address, counts
  and refusal codes only. Names, descriptions, tokens and passwords are never audited. All routes
  call `no_store`.

## Migration

Additive revision `0036_group_delete` (down revision `0035_group_changes`) only replaces the
operation check (`group_create`, `group_update`, `group_delete`) and the reauthentication check
(create and delete require a grant, update never has one). No column is added. Downgrade refuses
while any `group_delete` row exists. If another branch merges a `0036` first, renumber this
revision to the next free number and update `down_revision`.

## Validation (2026-12-22, review fixes)

See the PR #100 report; the 2026-12-20 numbers below are from the first round.

## Validation (2026-12-20)

- Backend (SQLite): 1618 passed, 51 opt-in PostgreSQL skips; ruff clean. 35 new group-delete
  tests (evidence, refusals, budgets, bindings, typed confirmation, fingerprint changes, single
  use, 404/ambiguous outcomes, min-age reconciliation, address claims, API audit/no-store/role).
- PostgreSQL 16 (disposable): group-change suites 17 passed, including the new
  delete-without-grant/without-group constraint cases and a concurrent double execute that
  consumes once and sends exactly one `groups.delete`. `upgrade head -> downgrade -1 -> upgrade
  head` passed with a single head `0036_group_delete`.
- Frontend: ESLint and `tsc -b` clean, vitest 405 passed in 53 files, production build OK.
- Playwright (mocked API, port 4176): 124 passed, 32 intentional skips, including axe checks on
  the delete section, the reauthentication/typed-confirmation dialog and the unknown-resolution
  panel.
- Parity catalog valid (709 capabilities); `directory.groups.delete` is `implemented`/`partial`
  with `live_google: false`.

## Known limits

- Alias addresses of a group with an unknown deletion are not claimed locally; Google's own
  address checks still see them while the group exists.
- Groups with more than 2,000 direct members or more than 1,000 parent groups cannot be deleted
  in WGASuite (permanent refusal `group_too_large_to_verify`).
- A group that is a member of a group holding an administrator role cannot be deleted in
  WGASuite (`parent_group_holds_admin_role`); remove the nesting in Google Admin first.
- `groups.list(userKey=<group address>)` for reverse membership is documented for users; its
  behaviour for a group key is not yet live-verified (a failure refuses safely).
- Groups Settings, the conversation archive and resources shared with the group are not
  inspected.
- The dynamic/special-group guard relies on the same fields as GW-007 (`dynamicGroupMetadata`,
  dynamic `groupTypes`), which the Directory API may not return; any Google refusal of a
  system-managed group is recorded as `failed` without retry.
- Live boundary: mocked Google clients only; no Google Workspace write was performed or
  authorized.

## Live acceptance plan (requires owner approval; not performed)

Run in the synthetic test tenant only, against a synthetic group created for this purpose (for
example `wgasuite-delete-acceptance-<date>@<test domain>` via the DIR-002.2 create flow):

1. Preconditions: DWD grants for `admin.directory.group`, `admin.directory.group.readonly` and
   `admin.directory.rolemanagement.readonly`; customer-administrator WGASuite account; record
   the group's immutable ID.
2. Prepare evidence: add one synthetic user as MEMBER and one as OWNER, add one editable alias,
   make the group a member of a second synthetic parent group.
3. Refusal check: assign a low-privilege custom admin role to the group in Google Admin; run
   *Check* and confirm the deletion is refused with the role listed. Remove the assignment and
   wait until *Check* shows zero assignments.
4. Check: confirm member count 2, owners 1, the alias, and the parent group are shown and match
   Google Admin.
5. Delete: reauthenticate, type `DELETE GROUP <address>`, submit once. Expect `deleted`, exactly
   one `google_workspace.group_change.deleted` audit event and no retries in logs.
6. Verify read-only: `groups.get` by ID returns 404 (allow a few minutes), the parent group no
   longer lists it, the alias address is free, and a new DIR-002.2 create preview for the address
   succeeds (do not execute).
7. Record evidence (timestamps, audit ids, correlation ids) in this file; then set
   `verification.live_google` for `directory.groups.delete` only after owner sign-off.
8. Cleanup: delete the synthetic parent group and users with the existing guarded workflows.

## Follow-ups (out of scope for DIR-002.3, from the independent review)

1. Membership executes (add/remove member, member role) do not serialize with a pending
   deletion of the same group: they take their own locks and do not re-check for an executing
   group deletion. The delete fingerprint catches membership changes made before its write, but
   a membership write racing the delete write can still be sent to a group that is being
   deleted (Google then returns 404 for that membership write).
2. The deletion address claim is not consulted consistently by user create, user/group alias
   add and user rename: those workflows only see it indirectly through the shared claim helpers
   and do not serialize with the deletion (the deletion takes the `group:<id>` lock, not the
   `address:<address>` lock, and has no test coverage from the user-side workflows). They could
   therefore take the address of a group whose deletion is executing or unknown; Google's own
   uniqueness check still applies while the group exists. Follow-up: take the address lock in
   the delete execute and add cross-workflow tests.

## Next action

Independent security review, merge (renumber the migration if needed), then the live acceptance
above after owner approval.
