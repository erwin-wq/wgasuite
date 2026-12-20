# DIR-003.7 recovery checkpoint

- Branch: `feature/dir-0037-ou-delete`
- Baseline: `7de7b88` (main, Alembic head `0033_license_changes`)
- Asana: DIR-003 Organizational Units epic (DIR-003.9 "delete empty OU" in the inventory numbering)
- Scope: guarded delete of one Organizational Unit by immutable ID, **only when WGASuite proves it
  empty**. No rename, reparent, device moves, bulk, CSV or selectors.
- Commit split (independently reviewable, each with green checks):
  1. backend: ChromeOS read-only scope and factories, service, router, schemas, model, migration
     `0034_orgunit_delete`, error codes, lifecycle/removal coverage and tests (SQLite + PostgreSQL);
  2. frontend: client/types, `OrganizationalUnitDelete.tsx` in the OU detail panel, vitest and a
     Playwright/axe release-gate test;
  3. docs and parity.

## Product rule: emptiness proof

An OU may only be deleted when every check below is proven **zero**. "Could not check" is never
"empty": any error, missing scope or exhausted page budget makes the check `unverifiable` and the
delete is refused with `google_orgunit_delete_emptiness_unproven` and the failing check.

| Check | Source | Unverifiable when |
|---|---|---|
| `users` (direct) | exact paginated count via the DIR-003.6 occupancy service (`users.list`, client-side `orgUnitPath` equality) | page budget exhausted with no user found, any read error |
| `child_org_units` | `orgunits.list` (allIncludingParent) | hierarchy read error |
| `chromeos_devices` | `chromeosdevices.list(orgUnitPath=<path without leading />, includeChildOrgunits=false, projection=BASIC)`, max 5 pages × 200, `num_retries=0` | scope `admin.directory.device.chromeos.readonly` not delegated, 403, timeout, page budget exhausted with no device found |
| `admin_role_assignments` | `roleAssignments.list` joined with the OU ID | role read error, assignment with an unrecognised scope |

Tenant-context failures (recovery lockdown, lifecycle block, access denied) are re-raised and never
downgraded to a check result.

Known limitations (shown in the UI): mobile devices have no OU of their own and follow their user
(covered by the user check); Chrome browsers (Chrome Browser Cloud Management), shared drives
assigned to the OU and settings applied directly to the OU are not read. Google's own refusal of a
non-empty OU remains the second line of defence and maps to `google_orgunit_delete_rejected`.

## Checkpoint A — storage and migration

- New table `google_workspace_orgunit_delete_confirmations`, one row per (organization, target OU)
  (`uq_google_orgunit_delete_target`), digest-only `token_digest` (unique).
- CHECK constraints: status as in sibling tables (including `invalidated`); `target_path <> '/'`
  and a non-empty `parent_org_unit_id` (root can never be stored). `reauthentication_grant_id` is
  NOT NULL with FK `ON DELETE RESTRICT`.
- Revision `0034_orgunit_delete` revises `0033_license_changes`. If another branch also adds a
  `0034`, renumber this one at merge time and keep `down_revision` pointing at the actual previous
  head. Downgrade refuses while any row exists.
- Verified on PostgreSQL 16: `alembic upgrade head`, `downgrade -1`, `upgrade head`; constraint and
  concurrency tests in `backend/tests/test_google_workspace_orgunit_delete_postgres.py`.
- The table is part of tenant lifecycle invalidation, the connection-replacement pending guard and
  tenant removal (`CONFIRMATION_MODELS`, `KNOWN_REMOVAL_FK_TABLES`).

## Checkpoint B — service and API

- Endpoints under `/organizations/{id}/google-workspace/orgunits/delete/`: `check`,
  `reauthenticate`, `preview`, `execute`, `reconcile`, `resolve-unknown`. All `no_store`, all
  customer administrator (same role as the other OU writes).
- Google privilege: the delegated admin subject must hold a **customer-scoped super-admin role**.
  This is stricter than the other OU writes on purpose: list calls only return what the delegated
  admin can see, so an OU-scoped admin could see an OU as empty while it is not.
- Clients: `for_orgunit_delete_checks` (admin-gated, ChromeOS read-only scope only) and
  `for_orgunit_delete` (admin-gated, OU scope set). Existing scope sets are not broadened.
- Root `/` and Workspace Guests (plus descendants) are refused by the DIR-003.5 target guard.
- Preview gathers evidence **before** consuming the reauthentication grant, so a refused preview
  does not burn the grant. The confirmation (5 minutes) binds actor, customer, organization,
  connector ID + revision, bearer session, grant, OU identity and a state fingerprint that includes
  the emptiness evidence.
- Pending/executing/unknown sibling writes that touch the OU (user OU move into it, OU creation
  under it, description change on it) block with `google_orgunit_delete_in_progress`.
- Execute: typed `DELETE OU <path>` → local bindings before any Google client → fresh identity and
  emptiness evidence → fingerprint compare → lock + atomic consume → exactly one
  `orgunits.delete(customerId, orgUnitPath=<id>)` with `num_retries=0`.
- Ambiguous (timeout, network, 5xx) → `unknown` + correlation ID. Reconcile (token, original
  actor) and resolve-unknown (correlation ID, any customer admin, typed `ACKNOWLEDGE UNKNOWN`) are
  read-only: OU absent ⇒ `observed_deleted_unattributed` (row `reconciled`), OU present ⇒
  `observed_present` (row `failed`).
- Audit actions: `google_workspace.orgunit.delete_checked`, `delete_reauthenticated`,
  `delete_previewed`, `deleted`, `delete_reconciled`, `delete_resolved`; metadata carries per-check
  status, count and unverifiable reason only.

## Checkpoint C — frontend

- "Delete organizational unit" danger section in the OU detail panel (customer admins, not for
  protected OUs). "Check if empty" shows each check with Empty / Not empty / Not verifiable and the
  count. The delete button stays disabled unless all four checks are proven zero.
- Dialog: password reauthentication → preview with fresh evidence and typed confirmation → one
  delete. Unknown outcome: one automatic read-only reconcile; if still unresolved, the correlation
  ID and an inline resolve-unknown form. Never resubmits. On success the hierarchy reloads.

## Recovery

- If an execution was interrupted (row `executing`), wait for the 10-minute lease, then use
  resolve-unknown with the correlation ID from the audit event
  (`google_workspace.orgunit.deleted`, `outcome=unknown`).
- If a deleted OU must come back: Google cannot undelete an OU. Re-create it (DIR-003.3) under the
  same parent; it gets a new ID, and directly applied settings, OU-scoped admin assignments and any
  references to the old ID must be restored by hand.
- If a tenant is disabled or its connection replaced, pending OU delete confirmations are
  invalidated like the other confirmation families; check any `unknown` row against the Admin
  console before reconnecting.
- Rollback: revert the three commits; the migration downgrade refuses while evidence rows exist
  (archive or delete them deliberately first).

## Live acceptance (not performed)

Mock-tested only. Before marking the capability verified:

1. delegate `https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly` to the
   service account;
2. positive control: put one ChromeOS device in a synthetic test OU and confirm the check reports
   `not_empty` (this also confirms the `orgUnitPath` format without leading `/`);
3. delete one empty synthetic test OU and verify its absence independently in the Admin console.
