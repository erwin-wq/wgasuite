# Google Workspace mutation safety

WGASuite exposes deliberately narrow Google Workspace mutation families: Gmail mailbox delegate
create/remove, direct Google Group member add/remove and role change, eligible Directory user
suspend/reactivate, standard-user creation, guarded user-alias add/remove, guarded group-alias
add/remove, guarded single-group create, name/description update and delete, user Organizational Unit movement, and selected
Organizational Unit changes. They retain separate API scopes and operation-specific eligibility
rules, but share a small safety kernel in `google_workspace_mutation_safety.py`.

## Safety contract

Every mutation follows the same sequence:

1. Authenticate the actor and authorize customer-administrator access to the organization before
   resolving connector credentials.
2. Resolve canonical Google identities with read-only clients, prove Google customer ownership,
   and validate the operation-specific current state and eligibility rules.
3. Return an impact preview with a random five-minute confirmation secret. Persist only its SHA-256
   digest and bindings to the actor, organization, action and canonical targets.
4. On confirmation, repeat tenant, identity, eligibility and expected-state validation. Atomically
   change the unexpired confirmation from `pending` to `executing` before contacting a write API.
5. Send exactly one operation-scoped Google write with client-library retries disabled. A replay,
   concurrent request or expired confirmation cannot acquire the confirmation again.
6. Record a confirmed success, definitive failure, or unknown outcome. Timeouts, network failures
   and upstream 5xx responses are unknown because Google may have accepted the request. HTTP 429
   and explicit API rejections are definitive for that attempt and are never retried automatically.
7. For an unknown outcome, allow only bounded, operation-specific reads. Reconciliation observes
   current state and never claims causation or resubmits the write.
8. Emit separate preview, mutation and reconciliation audit events. Mutation metadata is checked
   for sensitive keys and JSON-safe values; confirmation secrets, credentials, headers, raw Google
   responses and full profiles are forbidden.

The shared kernel owns confirmation issuance/digests/expiry, atomic consumption, safe status
transitions, ambiguous-error classification, bounded reconciliation timing and mutation-audit
metadata validation. Authorization, connector resolution, Google clients, identity checks,
eligibility and the read/write calls remain in the family services. This keeps the common
invariants testable without creating a generic framework that could widen privileges.

## Conditional status transitions

There is no unconditional confirmation status write. Every transition is a compare-and-set
against the state it may legally come from **and the token digest of the attempt the caller
holds** (`transition_confirmation_status(..., token_digest=...)`):

| Transition | Allowed prior state | Kernel helper |
| --- | --- | --- |
| `pending` → `executing` | `pending`, unexpired, matching token digest | `consume_confirmation` |
| → `rejected` / `expired` (pre-consume) | `pending`, this attempt's digest | `reject_pending_confirmation` |
| → `succeeded` / `failed` / `unknown` (post-write) | `executing`, this attempt's digest (the row this request consumed) | `finish_confirmation_execution` |
| → `reconciled` / `failed` (reconcile, resolve-unknown) | `unknown`, this attempt's digest | `conclude_unknown_confirmation`, `mark_confirmation_reconciled` |
| → `reconciled` / `failed` (stale-lease resolver) | `unknown`, or `executing` consumed more than `EXECUTION_LEASE` (10 min) ago, this attempt's digest | `conclude_unresolved_confirmation` |
| preview re-issue of the existing row → `pending` (new token) | exactly the status **and** token digest the preview read, never `executing`/`unknown` (opt-in exception below) | `reissue_confirmation` |

`set_confirmation_status` maps a target status onto these rules (`failed` means post-write
there; a reconciliation that concludes `failed` calls `conclude_unknown_confirmation`). Because a
row is reused per target, the token-digest binding matters: without it a late outcome, reconcile
or rejection of attempt 1 (matching only id + status) could close attempt 2 after a new preview
re-issued the row. Execute and reconcile paths take the digest from the token the request holds
(captured before any commit, never re-read from a row that a commit may have reloaded); resolvers
that work by correlation ID capture the row's digest when they read and check it.

A stale transition is a logged no-op, so a late post-write outcome can never overwrite a row that
a reconcile, resolve-unknown or stale-lease resolver already concluded, and two concurrent
reconciles conclude once. A caller that *concludes* an outcome (reconcile, resolve-unknown) must
check the boolean and report "not available" when nothing changed; only post-write `finish` results
may be ignored, because the request then reports what Google answered to it.

`backend/tests/test_confirmation_stale_transitions.py` proves this per family (including late
outcome, late reconcile and stale reject across two attempts) and holds an AST guard over the
service modules that rejects: direct `.status`/`.token_digest`/`.expires_at`/`.consumed_at`
assignments, any `setattr()` on a row, `.values(status=...)` without a status condition,
`.values(**mapping)` (which would hide the columns written), a kernel transition call without
`token_digest=`, and an unused result of a concluding transition (`conclude_*`,
`mark_confirmation_reconciled`, `finalize_unresolved_confirmation`, or a `"reconciled"`
`set_confirmation_status`). The guard skips only two modules: the kernel itself
(`google_workspace_mutation_safety.py`) and `google_workspace_connection.py` (connector/evidence
status, not a confirmation family); every confirmation family is covered. The group
create/update/delete family (`google_workspace_group_changes.py`, DIR-002.2/002.3) adopted the
binding: every transition carries the attempt's digest, reconcile and resolve-unknown close the
attempt they read via `conclude_unresolved_confirmation` and report "not available" when nothing
changed, and previews re-issue via `reissue_confirmation` (strict; groups have a resolver, so no
`recover_stale_in_flight`) while succeeded/reconciled rows still move to a history key first. The
DIR-001.5 user-security writes (`google_workspace_user_security_writes.py`) follow the same
pattern: they re-issue through `reissue_confirmation`, move a final row to its history claim with
the same status-and-digest compare-and-set, bind every transition to the attempt's digest and
check the result of their concluding transitions (they have a resolver, so no
`recover_stale_in_flight`). Every kernel helper, `transition_confirmation_status` included,
requires the digest. The guard only sees calls of the kernel helpers by name: a
family wrapper (for example `self._status(...)`) is checked where it calls the kernel.

A preview that reuses a target's existing row must call `reissue_confirmation`: a conditional
UPDATE `WHERE id = … AND status = <read status> AND token_digest = <read digest>`. It refuses an
`executing`/`unknown` row, and it refuses a row whose status or digest was expired (for example by
a commit) after the preview read and validated it, rather than silently re-reading it. If no row
matches, the family refuses the preview with its "confirmation in use" error. Without this, an
execute that consumed the row and wrote to Google between the preview's read and its unconditional
ORM overwrite would see its row reset to `pending` with a fresh token, and a second execute could
send a second write. `backend/tests/test_confirmation_reissue_race.py` injects that consume + write
into the re-issue window for all 19 families (incl. group create, update and delete) (and `..._postgres.py` across real sessions for
Gmail delegation and user status); user status execute also takes the preview's `user:` claim.

### User changes: customer-admin resolver by correlation ID

`POST /api/v1/organizations/{id}/google-workspace/users/changes/resolve-unknown` (body
`correlation_id`, typed `ACKNOWLEDGE UNKNOWN`) closes one stuck user status, OU move, profile,
primary-email rename or user alias confirmation
(`google_workspace_user_change_resolution.py`). It exists because those rows lock *every* write
workflow of that user, while reconcile needs the unexpired token of the original actor and a new
preview is refused when Google already applied the change ("already suspended", "unchanged").

- Any customer administrator of the organization may call it, also after expiry and without the
  token. The ID comes from the unknown-outcome message, or from the audit log (every
  covered preview audits it, so it is also available when the request itself was interrupted).
- It performs read-only Google calls only and never sends or resends the change. The result says
  what Google shows, never that WGASuite caused it.
- A row that is `executing` inside `EXECUTION_LEASE` is refused before any Google read.

| Google shows | Row becomes | Result | When |
| --- | --- | --- | --- |
| the requested state | `reconciled` | `observed_unattributed` | any time; a late write can only set the same state |
| the previous state | `failed` | `observed_not_applied` | once `EXECUTION_LEASE` has passed since consumption |
| another state (moved or renamed elsewhere) | `failed` | `observed_not_visible`, naming the observed value: not visible now, may have been applied earlier | same |
| no such user | `failed` | `observed_not_visible` | same, and only with the evidence below |
| a changed profile | `reconciled` | `acknowledged_not_comparable` | same; only a digest of the requested values is stored, so no outcome is claimed |

The audit event has outcome `success` only for `observed_unattributed` and `failure` for
`observed_not_applied`; `observed_not_visible` and `acknowledged_not_comparable` are audited as
`unknown`, because the evidence does not say whether the change was ever applied.

Before the lease has passed, every conclusion except the requested state returns
`user_change_resolution_too_early` and the row stays, because Google may still apply the write.

A missing user is believed only when the delegated administrator belongs to the same verified
Google customer and is a super administrator or holds customer-scoped `USERS_RETRIEVE`; otherwise
an OU-scoped role would look like a deletion. The refusal is
`user_change_resolution_privilege_required` or `google_tenant_mismatch`. A replaced connector or
customer binding is `user_change_resolution_connection_changed`; a new configuration revision of
the same connector is allowed. Eligibility rules (administrator, archived, guest) are not applied
to the observation, otherwise a user promoted in the meantime would stay locked.

A row resolved as `reconciled` keeps the normal claim until its five-minute confirmation window
ends; `failed` releases it at once.

Known limit: a requested state may be concluded before the lease ends, so the user can be free for
other workflows while the original request could in theory still reach Google. If another change
is made in that gap, such a late write would set the requested state again. This is accepted: the
request is sent once without retries, and the alternative is a longer lock after a visible result.

Delete, restore and password rows keep their
platform-administrator endpoint (`users/unresolved-changes/resolve`). Standard-user creation rows
are not covered: they deliberately claim the address, so closing one is an address-claim decision.

### Recovery by a new preview

Gmail delegation, group membership add/remove, group member role, OU create and OU description
have no reconcile-by-correlation or stale-lease resolver; their only way out of a timed-out write
is a new preview. User OU move and user status also keep this path, next to the resolver above;
it helps only while the user still differs from the requested state. These families pass
`reissue_confirmation(..., recover_stale_in_flight=True)` and gate the preview with
`confirmation_blocks_preview_without_resolver`, which agree on one rule
(`confirmation_is_stale_in_flight`):

* `unknown` stays blocking until its five-minute confirmation window has expired;
* `executing` stays blocking until it was consumed more than `EXECUTION_LEASE` ago, so a live
  request is never overwritten (past the five-minute window but inside the lease still blocks);
* the status + digest compare-and-set still applies, so a row a resolver concluded or another
  preview replaced meanwhile is refused.

A fresh in-flight row gives the family's normal "confirmation in use" error. User OU move and
user status also skip only their *own* stale row in the shared user claim
(`conflicting_user_mutation_exists(..., own_model_recovering_stale=...)`); for every other user
workflow that row stays an active claim until it is replaced or resolved. The conflict check
reads every row of the user in each table (user status keeps one row per operation), so a final or
stale row never hides a live one. The OU delete conflict check treats
a stale in-flight user OU move, OU create or OU description row as no longer conflicting (the same
rule); standard-user creation rows stay strict. All other families keep the strict re-issue. `backend/tests/test_confirmation_stale_in_flight_recovery.py` covers every family and
status (fresh blocked, inside-lease blocked, aged recoverable).

## Claim-lock order

Cross-workflow claims are PostgreSQL transaction-scoped advisory locks taken with
`acquire_mutation_claim_lock(db, organization_id, "<kind>:<key>")`. Within one transaction kinds
must be taken in this global order (and, within one kind, in ascending key order):

`user` < `group` < `group-member` < `group-owners` < `address` < `orgunit`

This matches the existing workflows (user/group before the address they touch, membership before
the group-owner lock) and puts the OU last, because a user creation, restore or move only knows
its destination OU after the user/address claim. The kernel fails closed with
`MutationClaimLockOrderError` *before* locking when a transaction would take a lower-ranked lock
after a higher-ranked one or uses an unranked kind; the check runs on every dialect, so the SQLite
suite enforces it. The kernel tracks the *set* of keys held in the transaction: re-acquiring any
key already held is allowed (advisory locks are re-entrant), a new key must sort after every key
held. A new lock kind must be added to `MUTATION_CLAIM_LOCK_ORDER` deliberately.

Known limit: the static AST lock-order test checks the order of `acquire_mutation_claim_lock`
calls *within one function*. Order across helper calls is only enforced at runtime (by the kernel
check, which every test exercising a flow hits), not statically.

The `orgunit:<id>` claim (`orgunit_claim()`, ID without the `id:` prefix) is shared by the OU
delete and every workflow that puts something into an OU or changes it: user OU move
(destination), OU create (parent), OU description, standard-user creation and user restore (target
OU). Those refuse with `google_orgunit_delete_pending` while a delete of the OU is pending,
executing or unknown (`orgunit_delete_is_active`), at preview and again under the claim right
before consumption.

## Before/after matrix

| Control | Gmail delegates before | Groups before | User status before | Standardized result |
| --- | --- | --- | --- | --- |
| Actor and tenant authorization | Customer-admin and organization scoped | Customer-admin and organization scoped | Customer-admin plus customer/connector binding | Preserved; checked before credential-backed clients |
| Canonical targets | Directory owner/delegate identities and customer match | Verified group customer plus canonical internal user | Immutable Directory user and customer match | Preserved in each family; never reduced to email suffix checks |
| Least-privilege clients | Separate Gmail read/write scopes and owner subject | Separate group read/member scopes | Separate user read/write scopes | Preserved; no shared broad-scope client |
| Preview validity | Five-minute actor/tenant/action/identity token | Five-minute actor/tenant/action/identity token | Five-minute actor/customer/org/connector/action/state token | One issuer, digest and expiry policy; stronger user-status bindings retained |
| Replay/concurrency | Atomic pending-to-executing transition | Atomic pending-to-executing transition | Atomic pending-to-executing transition | One shared expiry-aware compare-and-set primitive |
| Stale state | Owner/delegate state re-read | Direct membership re-read | User status and protections re-read | Preserved immediately before confirmation consumption |
| Google write | One call, retries disabled | One call, retries disabled | One minimal `users.update`, retries disabled | Preserved; frontend same-tick in-flight locks add defense in depth |
| Error outcome | Timeout/network/5xx unknown | Timeout/network/5xx unknown | Timeout/network/5xx unknown | One classifier; 429 and explicit rejections remain definitive failures |
| Reconciliation | Bounded `delegates.list` only | Bounded direct `members.list` only | Bounded `users.get` only | One timing window; each read-only implementation remains separate |
| Audit privacy | Sanitized family metadata | Sanitized family metadata | Sanitized family metadata | All mutation metadata passes a shared fail-closed validator |

The refactor intentionally does not change endpoint paths, request/response schemas, confirmation
lifetimes, OAuth scopes, supported actions, role rules, frontend workflows or database schema. No
Alembic migration is required.

## Operation-specific protections

- Gmail rejects owner/delegate self-pairs and ineligible, cross-customer or non-mailbox users. The
  write client impersonates the canonical mailbox owner and can only manage delegates.
- Groups proves group ownership through the verified Google customer, supports direct internal
  users only, adds only `MEMBER`, and protects owners, nested/external/customer-wide and special
  groups. Add/remove confirmations (CORE-003 binding) are also bound to the WGASuite customer,
  connector ID and revision, the member's Google customer and the bearer session. Execution
  re-checks those local bindings before any Google request and again under the membership lock
  right before the confirmation is consumed; any difference is `group_confirmation_invalid` with
  the confirmation `rejected` and no Google write. A pending confirmation issued before this
  binding (NULL binding columns) is never executed unbound; it is rejected the same way and the
  administrator previews again. Reconciliation requires the same connector ID and revision but not
  the same session.
- Group member role change (GW-007.1) sends one role-only `members.patch` per confirmation. Its
  confirmation additionally binds the customer, connector ID and revision, observed and requested
  roles, a membership state fingerprint and the bearer session; any difference at execution is
  `group_role_state_changed` with no Google write. Granting or revoking `OWNER` also requires a
  session-, revision-, target- and role-bound password reauthentication grant, typed confirmation
  of the member address and a bound direct-owner count; the last direct owner cannot be demoted.
  The actor, delegated administrator and service identity are protected, and add/remove and role
  changes for the same membership cannot be in flight together: both execute paths re-check this
  under a shared membership advisory lock in the transaction that consumes the confirmation. Owner
  demotions also take a group-level lock and count recent WGASuite demotions from the local
  ledger, so a lagging Directory listing cannot leave a group without a direct owner.
- User status protects super/delegated admins, the DWD subject, identifiable acting admin, service
  identities and archived/deleted users. Reactivation is limited to verified administrator-driven
  suspensions and writes only the `suspended` property.
- Standard-user creation accepts one verified primary or secondary domain and one existing,
  non-guest Organizational Unit. It rejects active user/alias and recently deleted-user conflicts,
  requires a super-administrator delegated subject, keeps the initial password out of persistence
  and audit data, and sends exactly one allowlisted `users.insert` request with conflict takeover
  disabled. Submitted or uncertain addresses remain durable claims; reconciliation is read-only
  and never attributes an observed account to an ambiguous request.
- User-alias lifecycle resolves the user and alias inventory authoritatively by immutable ID,
  accepts only verified primary or secondary tenant domains, rejects primary/non-editable/guest,
  privileged, duplicate, deleted-user and quota-conflicting addresses, coordinates durable address
  claims with user creation and rename, and sends exactly one alias insert or delete with retries
  disabled. Reconciliation lists aliases read-only and never repeats an uncertain write.
- Group-alias lifecycle resolves the group by immutable ID inside the verified customer, reconciles
  `groups.aliases.list` with the group record, binds the confirmation to the exact bearer session,
  connector ID and revision, group and alias state, re-checks those local bindings before any
  Google request, and applies the same domain, collision, deleted-user, quota and cross-workflow
  address-claim rules as user aliases; user creation, rename and user-alias previews in turn
  respect pending or unresolved group-alias claims. It sends exactly one `groups.aliases` insert
  or delete with the `admin.directory.group` scope and retries disabled, and reconciles read-only.
  Transient read failures before the write leave the confirmation pending. Reconciliation
  concludes from a successful observation (approved state visible: reconciled; still absent or
  present at the end of the window: failed), and a customer administrator can close an unknown
  outcome by correlation id after one fresh read-only observation, so an unresolved write cannot
  lock the group's aliases forever.

- Group create and update (DIR-002.2) use `google_workspace_group_change_confirmations` with one
  active row per target (`email:<addr>` for create, `group:<id>` for update). Create requires a
  reauthentication grant bound to a digest of email, name and description plus the typed
  acknowledgement `CREATE GROUP <email>`; the preview fingerprints the address as absent after
  checking users, aliases, groups, deleted users and pending local claims, and a pending create
  claims the address for all other address-creating workflows. Update binds name, description and
  etag and patches only those fields. Each execute sends exactly one `groups.insert` or
  `groups.patch` with the `admin.directory.group` scope and retries disabled. Reconciliation is
  read-only (create: by address; update: by immutable ID); a conflicting observation stays
  `unknown` until a customer administrator closes it via resolve-unknown.

- Group delete (DIR-002.3) uses the same table with operation `group_delete` and target
  `group:<id>` (shared with update, so both serialize per group). The preview needs a
  reauthentication grant bound to the group ID; execution needs the typed acknowledgement
  `DELETE GROUP <address>`. Evidence (identity/etag, exact direct members within a page budget,
  aliases, administrator role assignments held by the group, parent groups, special-group and
  in-flight guards) is read at preview and again under the group lock immediately before the
  write and is part of the fingerprint; any role assignment held by the group or by one of its
  parent groups, an exceeded member/parent budget (`group_too_large_to_verify`) or unverifiable
  evidence refuses.
  Exactly one `groups.delete(groupKey=<id>)` with retries disabled. A 404 from the write itself is
  `unknown`. Reconciliation requires a verified same-customer observer with a customer-scoped
  super-admin or `GROUPS_RETRIEVE`/`GROUPS_ALL` role, then observes by immutable ID: absent =
  deleted; present stays `unknown` within a 10-minute minimum age (Google
  can still show a just-deleted group) and is concluded as not applied only afterwards. An
  executing or unknown deletion keeps the group's primary address claimed for all other
  address-creating workflows. WGASuite cannot restore a deleted group.

- Organizational Unit writes (DIR-003.5 retrofit): OU creation, OU description update and the
  single-user OU move bind their confirmation at preview to the connector ID, its
  `connection_config_revision` and the exact bearer session (additive nullable columns, revision
  `0032`). Execution re-checks these bindings from the database before any Google client is built
  and again after the read-only revalidation; any difference — including a legacy row issued
  before `0032` without bindings — marks the confirmation `rejected` with the family's
  state-changed error and sends no Google write. Reconciliation stays read-only and only requires
  the same connector record, so a revision change cannot strand an unknown outcome. Previews and
  executions also run a shared, read-only privilege preflight
  (`google_workspace_privilege_preflight.py`, also used by password and delete): customer-scoped
  role evidence of the delegated subject must grant `ORGANIZATION_UNITS_CREATE` (creation) or
  `ORGANIZATION_UNITS_UPDATE` (description), each with `ORGANIZATION_UNITS_RETRIEVE`, or
  `USERS_UPDATE` + `USERS_RETRIEVE` + `ORGANIZATION_UNITS_RETRIEVE` (user move); a super-admin
  role satisfies any set, OU-scoped assignments never do, and missing evidence fails closed with
  `google_orgunit_privilege_required`. An empty or whitespace-only description is refused at
  preview (`google_orgunit_description_clear_unsupported`) because Google was live-observed to
  ignore both `""` and `null`, so a clear could only end as an unknown outcome.

- User deletion (GW-006.3) reuses the shared protected-standard-user policy (admins and role
  holders, the delegated subject, the acting administrator, service identities, guests and archived
  users are protected), requires `USERS_DELETE` evidence, a separate `google_workspace_user_delete`
  reauthentication grant, a data-impact acknowledgement and a typed `DELETE <address>`
  confirmation, and sends exactly one `users.delete`. Reconciliation reads `users.get` and the
  deleted-user inventory only and never claims causation; it is conclusive (no longer active →
  `reconciled`, still active after the bounded window → `failed`) so an unknown outcome cannot
  lock the target forever.

- User restore (GW-006.3) is a separate workflow with its own `google_workspace_user_undelete`
  reauthentication grant, operation `user_undelete` and typed `RESTORE <address>` confirmation; a
  delete grant or confirmation is never accepted for a restore and vice versa. It requires the
  WGASuite `platform_admin` role on every restore endpoint and a delegated subject verified as
  super administrator, resolves the deleted record by immutable ID, warns explicitly when the
  account was (or may have been) an administrator, refuses protected identities, unknown or
  expired restore windows and an
  address that is in use or claimed by a pending creation/rename/alias, verifies the target OU by
  ID (never Workspace Guests) and sends exactly one `users.undelete`. Any change after preview is
  `google_user_undelete_state_changed` before the write. Reconciliation reads `users.get` and the
  deleted-user inventory only; an observed active account is reported as unattributed and the
  message never claims data was fully restored; an account that stays deleted closes the
  confirmation as `failed`. The live address check also refuses an address held by a Google group
  or group alias (`groups.get`, read-only group scope, 404 = free). A completed delete of the same
  account no longer blocks a restore preview; an unresolved one does.

- Unresolved user-update confirmations (GW-006.3 review fix): an `executing` delete/restore row
  past a 10-minute lease (twice the confirmation lifetime) is treated like `unknown`. A
  `platform_admin` can close an `unknown`/stale delete, restore or password confirmation of the
  tenant by correlation ID without the original token: one fresh read-only observation (none for
  password operations, which are acknowledged without a success claim), then an atomic
  compare-and-set to `reconciled` or `failed`. It never writes to Google or retries and is
  audited.

- License changes (LIC-001.2) live in their own table (`google_workspace_license_change_confirmations`,
  revision `0033`), one row per user, and send exactly one `licenseAssignments.insert` (assign),
  `patch` (reassign within one product) or `delete` (remove) through the customer-admin-gated
  `for_licensing_writes` factory. Only reviewed per-user SKUs are writable. The confirmation binds
  customer, connector ID and revision, bearer session, target ID and primary email, product/SKU(s),
  the intent and a fingerprint of the user's observed assignments for the product (one
  `licenseAssignments.get` per catalogued SKU of that product). Remove and reassign also require a
  reauthentication grant whose purpose embeds a digest of the exact product/SKU change and a typed
  `REMOVE LICENSE`/`CHANGE LICENSE <address>` confirmation; administrators are protected from both.
  Local bindings are checked before any Google client and again under the per-user claim lock.
  412 seat shortages, 400/404/409 rejections and 429 are definitive failures; reconciliation and
  the customer-admin resolve-unknown use `licenseAssignments.get` only.

- OU delete (DIR-003.7) lives in its own table (`google_workspace_orgunit_delete_confirmations`,
  revision `0034`), one row per OU, and sends exactly one `orgunits.delete` by immutable ID through
  the customer-admin-gated `for_orgunit_delete` factory. It is only offered when four emptiness
  checks (direct users, child OUs, ChromeOS devices, OU-scoped admin assignments) are proven zero;
  an unverifiable check blocks. The evidence is part of the state fingerprint and is re-read
  immediately before the write. Requires a customer-scoped super-admin delegated subject, an
  OU-bound reauthentication grant and a typed `DELETE OU <path>`. 400/409/412 are definitive
  `google_orgunit_delete_rejected` failures; reconciliation and resolve-unknown observe only
  presence or absence of the OU.

- User-security writes (DIR-001.5) live in their own table
  (`google_workspace_user_security_confirmations`, revision `0037`), one live row per (user,
  operation, item) with succeeded/reconciled rows kept as history, take part in the `user:<id>`
  cross-workflow claim (executing/unknown security rows block sibling user writes; active sibling
  claims block security previews and executes), and send exactly one
  `tokens.delete(userKey, clientId)` or `asps.delete(userKey, codeId)` through the customer-admin-gated `for_user_security_writes` factory (same isolated
  `admin.directory.user.security` scope as the DIR-001.4 reads; the read factory is unchanged and
  only backs the list calls). The state fingerprint covers the user identity and admin flags plus
  the item (client ID + scope digest, or code ID + name + creation time); the item is re-read under
  the `user:<id>` advisory lock immediately before the write. Requires a customer-scoped super-admin
  delegated subject, a user- and operation-bound reauthentication grant and a typed
  `REVOKE APP <clientId>` / `DELETE APP PASSWORD <codeId>`. Administrator targets need the platform
  administrator role; the delegated subject, self, service account, guests, archived and deleted
  users are always refused. 404 is a definitive `user_security_write_item_not_found`, 400/409/412
  `user_security_write_rejected`; reconciliation and resolve-unknown observe only presence or
  absence of the item.

Automated regression tests use mocked Google clients. Running the test suite does not authorize or
perform live Google Workspace writes.
