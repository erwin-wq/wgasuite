# DIR-001.5 recovery checkpoint

- Branch: `feature/dir-0015-security-writes`
- Baseline: `8553e33` (main, Alembic head `0035_group_changes`)
- Asana: DIR-001 user administration epic (builds on DIR-001.4, the read-only security panel)
- Scope: for **one** verified user (immutable ID), revoke **one** connected OAuth app
  (`tokens.delete(userKey, clientId)`) or delete **one** app-specific password
  (`asps.delete(userKey, codeId)`). No bulk, CSV, selectors, backup-code generation or
  invalidation, sign-out or 2SV turn-off.
- Commit split (independently reviewable, each with green checks):
  1. backend: write factory, service, router, schemas, model, migration
     `0036_user_security_writes`, error codes, lifecycle/removal/replacement coverage and tests
     (SQLite + PostgreSQL);
  2. frontend: client/types, `UserSecurityWriteDialog.tsx`, Revoke/Delete row actions in
     `UserSecurity.tsx`, vitest and a Playwright/axe release-gate test;
  3. docs and parity.

## What revoking does and does not do

- `tokens.delete` removes the OAuth grant (and so the refresh/access tokens issued under it) that
  one client ID holds for this user. The app loses the access it obtained through that grant; the
  user stays signed in to Google.
- It is **not** an app block. The user can authorize the app again at any time, and Google then
  issues a new grant. Apps that use domain-wide delegation (service accounts) or are installed
  domain-wide do not depend on the user's grant and are not affected. Blocking an app is an
  **app access control** setting in the Admin console (Security > API controls > App access
  control), which WGASuite does not change. The UI, preview warnings and result message say this.
- Consequence for reconciliation: an app that is "present" after an unknown outcome may have been
  re-authorized in the meantime. WGASuite records the row as `failed` (not applied) and says so;
  it never claims causation and never retries.
- Deleting an app password cannot be undone; the device or app that used it can no longer sign in
  with it. App password values are never read (Google's list response has none).

## Authorization and protected targets

- WGASuite role: customer administrator (`require_user_status_admin`, the same rule as the sibling
  password and suspend/restore writes), checked before any Google client.
- Administrator targets (`isAdmin`, `isDelegatedAdmin`, an unknown value, or any admin role
  assignment of the target) are refused with `user_security_write_target_protected` unless the
  acting WGASuite user holds the highest role (`platform_admin`). Revoking a compromised admin's
  tokens is a real need, but it must not be available to every customer administrator.
- Always refused, also for platform administrators, using the shared protected-user guard codes:
  the connector's delegated subject (`google_user_admin_protected`), the actor's own account
  (`google_user_self_protected`), the service account, guests, archived and deleted users, and
  users of another Google customer.
- Google-side privilege: the delegated subject must hold a **customer-scoped super-admin role**
  (`require_customer_super_admin`, fail closed). Google's admin privilege model for user-security
  resources is not mapped to individual privilege names in WGASuite, so the strict check is used.

## Checkpoint A — storage and migration

- New table `google_workspace_user_security_confirmations`, one live row per
  (organization, user ID, operation, item) via `item_claim` (`uq_google_user_security_item`),
  digest-only `token_digest` (unique). A new preview moves a `succeeded`/`reconciled` row to the
  history claim `<item_key>#<row id>` instead of overwriting it (same pattern as DIR-002.2);
  `rejected`/`failed`/`expired` rows are reused in place. An unknown outcome on one item does not
  block another item of the same user.
- An unexpired `pending` preview of another administrator is never replaced: the second preview
  is refused with `user_security_write_in_progress` (409) until it is executed or expires.
- Pre-consume rejections are a compare-and-set on (row id, `pending`, digest of the presented
  token), so a stale execute can never reject a newer preview on the reused row.
- Cross-workflow claim: preview and execute call `conflicting_user_mutation_exists` under the
  `user:<id>` lock (an active status/org-unit/update claim refuses with
  `user_security_write_in_progress`; the pending preview stays usable). Conversely, a security row
  that is `executing` or `unknown` blocks the sibling user write families for that user.
- CHECK constraints: status as in sibling tables (including `invalidated`), operation in
  (`oauth_app_revoke`, `app_password_delete`), non-empty `item_key`. `reauthentication_grant_id`
  is NOT NULL with FK `ON DELETE RESTRICT`.
- Revision `0036_user_security_writes` revises `0035_group_changes`. If another branch also adds a
  `0036`, renumber this one at merge time and keep `down_revision` pointing at the actual previous
  head. Downgrade refuses while any row exists.
- Verified on PostgreSQL 16: `alembic upgrade head`, `downgrade -1`, `upgrade head`; constraint
  and concurrency tests in `backend/tests/test_google_workspace_user_security_writes_postgres.py`.
- Part of tenant lifecycle invalidation, the connection-replacement pending guard and tenant
  removal (`CONFIRMATION_MODELS`, `KNOWN_REMOVAL_FK_TABLES`).
- Stored per row: IDs, the user's primary email at preview, operation, item key (client ID or code
  ID), an item label (app display name or app-password name) and digests. No token or password
  material.

## Checkpoint B — service and API

- Endpoints under `/organizations/{id}/google-workspace/users/security/`: `reauthenticate`,
  `preview`, `execute`, `reconcile`, `resolve-unknown` (the DIR-001.4 read stays `POST
  .../users/security`). All `no_store`.
- Clients: reads (`tokens.list`, `asps.list`) through the unchanged `for_user_security_reads`;
  the single delete through the new `for_user_security_writes` (same scope set, customer-admin
  gated). A static test asserts the module never calls insert/generate/invalidate/update/patch,
  and fakes assert that list calls never go through the write client and vice versa.
- Reauthentication grant: purpose `google_workspace_user_security_write`, bound to actor, bearer
  session, tenant, connector ID + revision, user ID and operation.
- Preview: resolves and guards the user, reads the item **before** consuming the grant (a refused
  preview does not burn it), takes the `user:<id>` advisory lock, refuses while the same item has
  an `executing`/`unknown` row, and binds a five-minute confirmation to actor, customer,
  organization, connector ID + revision, session, grant and a state fingerprint over customer,
  user ID, primary email, admin flags, operation and item (token: client ID + SHA-256 of its
  sorted scopes; ASP: code ID + name + creation time).
- Execute: typed `REVOKE APP <clientId>` / `DELETE APP PASSWORD <codeId>` → local bindings before
  any Google client → user re-resolved and re-guarded → `user:<id>` advisory lock → item re-read →
  fingerprint compare → bindings re-checked → atomic consume → exactly one delete with
  `num_retries=0`. Any mismatch rejects the pending row (compare-and-set) and sends nothing.
- Outcomes: success `succeeded`; 404 `user_security_write_item_not_found`, 400/409/412
  `user_security_write_rejected`, other definitive errors → `failed`; timeout, network, 5xx →
  `unknown` + correlation ID.
- Reconcile (token, original actor) and resolve-unknown (correlation ID, any customer admin, typed
  `ACKNOWLEDGE UNKNOWN`) first re-verify that the delegated subject and the user belong to the
  confirmation's Google customer and that the subject is a customer-scoped super admin; then one
  bounded read-only list: item absent ⇒ `observed_absent_unattributed` (row `reconciled`), item
  present ⇒ `observed_present` (row `failed`).
- Audit actions: `google_workspace.user_security.write_reauthenticated`, `write_previewed`,
  `write_executed`, `write_reconciled`, `write_resolved`. Metadata keys avoid the
  `token`/`password` fragments the sanitizer drops (`security_operation`, `item_id`,
  `confirmation_consumed`, …) and carry only the user ID, operation, client ID or code ID and
  states. A refused preview never audits the raw input (an admin may paste a secret by mistake):
  it records `item_ref`, the first 16 hex characters of its SHA-256; `item_id` is only recorded
  for keys that Google listed for the user.

## Checkpoint C — frontend

- `UserSecurity.tsx`: a **Revoke** button per connected-app row and a **Delete** button per
  app-password row (accessible names include the app/password name). Each opens
  `UserSecurityWriteDialog`: password reauthentication → preview (user, item, client/code ID,
  scope count, effect, warnings) → typed confirmation → one request. On success the dialog closes,
  a status message is shown and the panel reloads. An unknown outcome triggers one automatic
  read-only reconcile; if still unresolved the correlation ID and an inline resolve-unknown form
  are shown. Never resubmits.
- Tests: `UserSecurityWrite.test.tsx` (vitest) and the release-gate Playwright test "revoking one
  connected app …" with axe on the panel, the reauthentication form and the preview.

## Recovery

- Interrupted execution (row `executing`): wait for the 10-minute lease, then resolve-unknown with
  the correlation ID from the audit event (`google_workspace.user_security.write_executed`,
  `outcome=unknown`).
- If the user was deleted outside WGASuite, reconcile and resolve-unknown cannot run (the user
  lookup fails with `google_user_not_found`), so the row stays unresolved. Until then it blocks a
  new preview of that same item and, through the `user:<id>` cross-workflow claim, the other user
  write families for that user (status, org unit, profile, password, alias, delete), **except
  restore**: a token or app-password delete has no ordering interaction with a restore, so the
  undelete preview passes `include_user_security=False`. Way out: restore the user (DIR-001.x
  undelete), then reconcile (original actor, with the token) or resolve-unknown (any customer
  administrator, with the correlation ID and `ACKNOWLEDGE UNKNOWN`); both read the item once and
  close the row as `reconciled` (absent) or `failed` (present). If the user is not to be restored,
  the row stays unresolved and only blocks writes to an account that no longer exists.
- Revoked the wrong app: the user can authorize the app again; nothing on the WGASuite side needs
  restoring.
- Deleted the wrong app password: it cannot be restored; the user creates a new app password in
  their Google Account (if 2SV and app passwords are allowed).
- Tenant disabled or connection replaced: pending confirmations are invalidated like the other
  families; check any `unknown` row against the Admin console before reconnecting.
- Rollback: revert the three commits; the migration downgrade refuses while evidence rows exist
  (archive or delete them deliberately first).

## Live acceptance plan (not performed)

Mock-tested only. No live Google call was made. Before marking the capabilities verified, on a
**synthetic test user** in a test tenant (never a real person's account):

1. Make sure `https://www.googleapis.com/auth/admin.directory.user.security` is delegated (already
   needed for DIR-001.4) and the connector's delegated subject is a super administrator.
2. Prepare the synthetic user: enroll 2SV, create one synthetic app password (for example named
   `wgasuite-acceptance-asp`) and authorize one harmless test OAuth client (for example a
   synthetic test app or the OAuth Playground with a read-only scope).
3. Load the Security panel; confirm both items are listed.
4. Delete the app password via WGASuite as a customer administrator: verify exactly one
   `write_executed` audit event, the item is gone after the automatic refresh, and the Admin
   console (user > Security > App passwords) no longer shows it.
5. Revoke the test OAuth client: verify the audit event and that the Admin console (user >
   Security > Connected applications) no longer lists it. Then re-authorize the same client and
   confirm it re-appears — this documents that revoking is not a block.
6. Negative controls: try both actions on a delegated-admin test user as a customer administrator
   (expect `user_security_write_target_protected`, nothing sent) and on the connector's delegated
   subject (expect `google_user_admin_protected`).
7. Record date, tenant (synthetic), user ID and results in the PROJECT_LOG; then set
   `verification.live_google` for `directory.tokens.remove` and `directory.asps.delete`.

## Follow-ups (out of scope)

- Backup-code generate/invalidate, `users.signOut` and `twoStepVerification.turnOff` each need
  their own guarded design.
- The shared user-claim check (`conflicting_user_mutation_exists`) does not include this table:
  revoking one item does not conflict with a pending status/OU/profile change of the same user,
  and including it would make every pending revoke block those families. Revisit if a user delete
  in progress should block security writes.
