# DIR-001 / GW-006 user administration inventory

Date: 2026-12-07

Repository baseline: `14e52bda5ba5d147a0f9d174b9df04e61f5990e9`

Scope: repository audit, parity reconciliation and release planning; no implementation or live
Google Workspace operation

> DIR-001.1 delivery update (2026-12-07): the exact-user detail now includes a typed, allowlisted
> practical work profile. It returns names, primary organization/title/department/location,
> manager, work-only phone/email entries and the next-login password-change flag with explicit
> availability states. Generic external IDs are not inferred to be employee IDs, and recovery
> values are withheld and not requested. No profile value is persisted or audited. This update
> does not add any profile mutation and does not close DIR-001 or GW-006.

## Executive summary

WGASuite already delivers a useful, independently live-verified user-administration core:
customer-scoped user inventory and exact primary-address/alias lookup, immutable user identity,
guarded suspension/reactivation and guarded movement between existing Organizational Units. The
user detail also exposes aliases, account state, direct group relationships and administrator-role
information. The current UI, APIs and audit controls are real; they are not mock-only.

The first Administration release is nevertheless missing the workflows that turn this core into
practical account administration: user creation, practical profile read/update, primary-address
rename, alias add/remove, password reset and next-login change, and deleted-user inventory,
deletion and restoration. License inventory and assignment are also absent, but remain owned by
LIC-001 rather than DIR-001/GW-006.

The recommended first implementation increment is a **read-only practical user profile**. It
should expand the exact immutable-ID detail contract with deliberately selected profile fields and
redaction rules before any general profile writer is introduced. Five further focused increments
can then add creation, profile/rename update, alias lifecycle, password lifecycle and deletion/
restore. The owner should approve this scope and sequencing before Asana subtasks are created.

DIR-001 and GW-006 must remain open. GW-003, GW-004, GW-005, CORE-001 and CORE-003 are completed
delivery evidence and must not be rebuilt.

## Verified baseline

| Area | Evidence on 2026-12-07 |
| --- | --- |
| Git | Local `main` and `github/main` matched `14e52bda5ba5d147a0f9d174b9df04e61f5990e9` before this documentation branch; the tree was clean. |
| Publication | MT-002.7 PR [#66](https://github.com/erwin-wq/wgasuite/pull/66) is merged; required Backend and Frontend checks passed. |
| Runtime | Backend and frontend responded successfully; PostgreSQL reported healthy. Source is bind-mounted from this checkout. |
| Database | Alembic is at `0024_tenant_removal (head)`. No migration is needed for this audit. |
| Credentials | Five managed files remain present, mode `0600`; the managed root remains UID/GID `10001:10001`, mode `0700`. No credential was read or changed. |
| Latest release gates | 694 backend tests passed plus four PostgreSQL-only tests separately; 242 frontend tests passed; Chrome 60 passed with 15 intentional skips; both npm audits were clear; parity remained deterministic at 709 capabilities. These unchanged MT-002.7 results were recovered rather than rerun. |
| Parity catalog | 709 capabilities: 22 `verified`, 3 `partial`, 684 `missing`. All 25 non-missing rows have partial upstream parity. |

The MT-002 acceptance proves tenant lifecycle controls and five bounded Directory diagnostic reads.
It does not itself prove group memberships, role assignments, complete DWD grants, Google writes or
license behavior. The user-specific live evidence below comes from the relevant completed
acceptance tasks and parity references.

## Existing implementation map

### Backend and Google API

- `backend/app/api/v1/router.py` exposes tenant-scoped user list, exact lookup, status preview/
  mutation/reconciliation, OU-move preview/mutation/reconciliation, direct group memberships and
  per-user administrator assignments.
- `backend/app/services/google_workspace_user_directory.py` calls
  `users.list(customer=<verified customerId>)` with server-side search, filters, ordering and opaque
  pagination. It checks every returned `customerId`.
- `backend/app/services/google_workspace_user_lookup.py` calls `users.get` by submitted full address
  or immutable ID, verifies the returned immutable identity and customer, and returns a bounded
  typed projection.
- `backend/app/services/google_workspace_user_status.py` writes only `{"suspended": true|false}` by
  immutable ID with `num_retries=0` after a fresh eligibility and stale-state check.
- `backend/app/services/google_workspace_user_orgunit.py` writes only
  `{"orgUnitPath": "<verified path>"}` by immutable ID with `num_retries=0`.
- `backend/app/services/google_workspace_user_group_memberships.py` discovers candidate groups and
  independently verifies tenant ownership and direct membership role; it omits unverified external
  and indirect results.
- `backend/app/services/google_workspace_admin_roles.py` resolves bounded direct/Google-reported
  indirect administrator assignments without claiming effective permissions.
- `backend/app/connectors/google_workspace_client.py` centralizes Customer authorization,
  lifecycle-state enforcement, recovery lockdown, verified immutable Google Customer ID, scoped
  client construction and credential resolution.

### Frontend

- `/directory/users` renders `UserDirectoryAdministration` and `UserDirectory`: live server-side
  search/filter/sort/pagination with stale-request cancellation.
- `/directory/users/lookup` renders the exact user detail without putting an email address or
  Google ID in the URL.
- `UserLookup` composes identity/status, aliases, OU, direct group relationships, administrator
  assignments, suspend/reactivate, OU move and Gmail delegation.
- `UserStatusManagement` and `UserOrgUnitMove` retain explicit preview/confirmation and unknown-
  result reconciliation.
- Tenant changes clear selected users, abort requests and discard stale responses.

The UI is coherent for inspection and the two existing user mutations, but its “Administration
actions” section is necessarily incomplete. There is no action surface for create, profile edit,
rename, aliases, password or deleted-user recovery. Profile data is sparse, and the directory and
exact-detail routes remain two views rather than a durable identifier-backed detail route (which is
intentional because identities and addresses must not enter URLs).

## Capability inventory

Status terminology follows `docs/parity/README.md`. “Live verified” means authoritative Google API
acceptance was independently established; an operator report alone is called out separately.

### Inventory and discovery

| Capability | Classification and evidence | API / UI | Scope and controls | Limitation |
| --- | --- | --- | --- | --- |
| List users | **Implemented and independently live verified** | `POST .../users/list`; `users.list`; `/directory/users` | `admin.directory.user.readonly`; Customer-admin access, verified customer, no persistence, audited aggregate metadata | Single tenant/page workflow; no bulk export or total count |
| Search users | **Implemented and independently live verified** | Same endpoint; Google query clauses for general, email, given, family and full name | Same read-only boundary; input bounded and escaped | Google search/index semantics; no arbitrary query language |
| Pagination | **Implemented and isolated/mock verified** | Opaque `nextPageToken`, sizes 25/50/100 | Token is not persisted; invalid/expired token is typed | Live tenant fit on one page, so traversal was not independently live exercised |
| Exact primary-email lookup | **Implemented and independently live verified** | `POST .../users/lookup`; `users.get`; `/directory/users/lookup` | Full email only; exact result/customer match; no query value in audit or URL | No partial-name fallback |
| Exact alias lookup | **Implemented and independently live verified** | Same `users.get(userKey=<alias>)` workflow | Editable and non-editable alias match is checked against canonical response | User aliases only; not groups, contacts or forwarding addresses |
| Account-state filter | **Implemented and independently live verified** | `users.list` query for suspended/admin/archive state | Read only; tenant verified | No deleted-user inventory |
| OU filter | **Implemented and independently live verified** | `users.list` query by path | Read only; selected tenant | Path-based Google query; no policy evaluation |
| User detail | **Implemented for the approved DIR-001.1 read contract; prior core fields live verified** | Exact lookup DTO and `UserLookup` | Explicit field mask, typed availability states, no profile persistence | New practical fields require bounded live acceptance; broad upstream profile parity remains partial |
| Immutable Google user identity | **Implemented and independently live verified** | `id` returned and used for protected writes/relationship reads | ID and `customerId` are revalidated | Not exposed as a caller-controlled mutation target without preflight |

Relevant tests include 11 directory, 15 exact-lookup, 13 reverse-membership and 35 administrator-
role backend cases, plus focused frontend suites. The unchanged full-suite release baseline remains
the authoritative total.

### Profile data

| Field/result | Status | Current evidence and gap |
| --- | --- | --- |
| Primary email | **Implemented and live verified (read)** | Directory and exact detail return it; rename is absent. |
| Given/family/full name | **Implemented for read** | Exact detail requests and types the name fields; no update workflow. |
| Display name | **Implemented for read** | Exact detail returns an explicit available/not-configured state. |
| Contact emails | **Partial** | Only structured entries typed exactly `work` are returned. Personal entries are filtered; aliases remain a separate result. |
| Recovery email / phone | **Withheld by policy** | Values are not requested or returned because no narrower recovery-data authorization policy exists. |
| Employee ID / external IDs | **Unsupported in this contract** | Generic `externalIds` are not requested or inferred to be employee IDs. |
| Department, manager, job title, organization | **Implemented for read** | Primary organization and manager relation are allowlisted and normalized; no editor. |
| Addresses and phone numbers | **Partial** | Work phone entries are read; postal addresses and personal phone entries are intentionally excluded. |
| Custom schemas | **Not implemented; defer by default** | Requires schema discovery, field-level typing and privacy policy; not needed for minimum release. |
| Profile visibility | **Not implemented; defer** | `includeInGlobalAddressList` is not surfaced. |

The Google `User` resource supports these fields, but support in the API is not the same as a safe
WGASuite contract. The first release should select only operationally useful fields, preserve
unknown structured entries during changes and avoid exposing unrelated personal data.

### Lifecycle and account management

| Capability | Classification | Google method/scope | Current safety evidence / remaining work |
| --- | --- | --- | --- |
| Create user | **Not implemented** | `users.insert`; `admin.directory.user` | Needs verified domain/OU, duplicate/conflict handling, secret-safe initial password, exact result read-back and propagation-aware reconciliation. Delegated admins have Google limitations. |
| Update practical profile | **Implemented; mocked write acceptance only** | `users.update`; `admin.directory.user` | Allowlisted work fields only; authoritative server-side array merge preserves hidden personal and unrelated entries. Live write not yet authorized. |
| Rename primary email | **Implemented; mocked write acceptance only** | `users.update` using immutable user ID; `admin.directory.user` | Separate verified-domain/collision workflow with typed confirmation and old-address alias observation. Live write not yet authorized. |
| Suspend user | **Implemented and independently live verified** | `users.update` with only `suspended`; `admin.directory.user` | Five-minute digest-only confirmation, admin/self/guest/archive protections, exactly one no-retry write, audit and bounded read reconciliation. |
| Reactivate user | **Implemented and independently live verified** | Same narrow method/scope | Limited to verified administrator-controlled suspension; not undelete. Original active state was restored in acceptance. |
| Archive / unarchive | **Not implemented; defer pending owner decision** | User update; `admin.directory.user` | Google exposes `archived`, but licensing/data/service impact needs separate policy and acceptance. |
| Delete user | **Implemented; mocked write acceptance only (GW-006.3)** | `users.delete`; `admin.directory.user` | Protected-account policy, `USERS_DELETE` evidence, session-bound reauthentication, data-impact acknowledgement (no transfer automation), typed confirmation, connector-revision binding, one no-retry write and read-only reconciliation. Live deletion not yet authorized. |
| List deleted users | **Implemented; mocked acceptance only (GW-006.3)** | `users.list(showDeleted=true)`; read-only user scope | Read-only, tenant-bound inventory with an *estimated* 20-day restore window from `deletionTime`; Google remains authoritative. No live acceptance yet. |
| Undelete user | **Implemented; mocked write acceptance only (GW-006.3)** | `users.undelete`; `admin.directory.user` | WGASuite `platform_admin` only; immutable ID, verified non-guest target OU, verified super-administrator delegated subject (user flag and role inventory), estimated 20-day window, address-conflict and protected-identity checks, former administrators allowed with a privilege-return warning, separate reauthentication purpose, typed `RESTORE` confirmation, connector-revision binding, one no-retry write and read-only reconciliation. Never presented as complete data/service recovery. Live restore not yet authorized. |
| Password reset | **Not implemented** | User update; `admin.directory.user` | Secret must be accepted once, never returned/audited/persisted, and transport/log/UI handling needs dedicated review. |
| Require change at next login | **Not implemented** | User update of `changePasswordAtNextLogin`; `admin.directory.user` | Does not apply to third-party IdP sign-in; should be coupled to the password workflow, not a generic profile patch. |
| Sign out sessions | **Not implemented; defer** | `users.signOut`; broad user scope | Different security result from password reset; deserves a separate impact/acceptance design. |
| 2SV/token/ASP/backup-code overview | **Implemented read-only, mock-tested (DIR-001.4, 2026-12-20)** | `users.get` (`isEnrolledIn2Sv`/`isEnforcedIn2Sv`, read-only user scope) plus `tokens.list`, `asps.list`, `verificationCodes.list`; `admin.directory.user.security` (no read-only variant) | Per-section "scope missing"/unavailable states; backup codes are only counted, never returned/logged/audited. Live read succeeded 2026-12-22, not yet cross-checked in the Admin console. |
| Revoke one connected app / delete one app password | **Implemented guarded, mock-tested (DIR-001.5, 2026-12-20)** | `tokens.delete(userKey, clientId)`, `asps.delete(userKey, codeId)`; `admin.directory.user.security` via the separate `for_user_security_writes` factory | One item per confirmation; reauthentication, fingerprinted preview, typed `REVOKE APP <clientId>` / `DELETE APP PASSWORD <codeId>`, one no-retry delete, read-only reconciliation. Admin targets need the platform administrator role. Revoking does not block the app. See `docs/DIR-0015_RECOVERY.md`. No live write yet. |
| Guided offboarding of one user | **Implemented; mock-tested only (2026-12-23)** | No method or scope of its own; reuses the guarded single-item flows | Seven steps and a printable report, no bulk action. No data transfer, mail forwarding or role removal. See `docs/OFFBOARDING_ASSISTANT.md`. |
| Other 2SV/security management | **Not implemented; defer** | `verificationCodes.generate/invalidate`, `users.signOut`, `twoStepVerification.turnOff`; `admin.directory.user.security` | High-impact security administration; each needs its own guarded write design. |

Google's current official references confirm the methods above. `users.insert` requires
`admin.directory.user`; the User resource includes password, next-login change, profile,
recovery, archive and OU fields; `users.list` can return deleted users; and only a super
administrator can undelete. Google role documentation also establishes operation-specific
privileges—for example user creation requires `USERS_CREATE`, `USERS_UPDATE` and OU retrieval,
while rename and alias operations require their respective user/alias plus retrieval privileges.
Effective delegated privileges must be preflighted; an OAuth grant alone is not proof.

### Aliases

| Capability | Classification | API / scope | Gap |
| --- | --- | --- | --- |
| Show aliases for an exact user | **Implemented; mocked mutation-release evidence, earlier embedded detail independently live verified** | Dedicated `users.aliases.list` reconciled with `users.get`; existing read-only user scope | Dedicated single-user inventory is authoritative and tenant-bound. No bulk/CSV listing; the new dedicated call has not been independently live accepted. |
| Add alias | **Implemented; live acceptance pending** | One `users.aliases.insert` by immutable user ID; existing full user scope | Verified primary/secondary domain, collision/deleted-user/quota and protected-account checks, preview, confirmation, no-retry write and read-back. |
| Remove alias | **Implemented; live acceptance pending** | One `users.aliases.delete` by immutable user ID and exact alias; existing full user scope | Primary and non-editable aliases are protected; exact inventory is bound to the preview and ambiguous outcomes are read-only reconciled. |
| Duplicate prevention | **Implemented with fail-closed local preflight** | Active users, aliases, deleted users and durable local address claims | Google conflict remains authoritative for races outside WGASuite; it is classified as a definitive failed attempt and never retried. |

Google documents alias-only scopes, but WGASuite reuses the already authorized full user scope for
the complete authoritative user, deleted-user and alias preflight. This release does not broaden
DWD. A future scope reduction may use the alias-only scope only after the whole contract is proven.

### Relationships

| Capability | Classification | Evidence / owner |
| --- | --- | --- |
| Current OU | **Implemented and live verified** | Exact detail and directory list; DIR-003. |
| Move user between OUs | **Implemented and independently live verified** | Guarded move and separately approved restoration; DIR-003.2. Policy differences remain unknowable from hierarchy alone. |
| Direct user group memberships and roles | **Implemented and isolated/mock verified; operator-reported live UI acceptance** | Bounded reverse lookup with tenant and direct-role verification; GW-004. Do not equate the operator report with independent API evidence for every role. |
| Add/remove direct group MEMBER | **Implemented and independently live verified** | Exactly one guarded add and removal restored the baseline; CORE-003 / GROUP-VERIFY-002. OWNER removal and role changes remain protected/absent. |
| Administrator-role information | **Implemented with partial live evidence** | Direct assignments were independently observed; non-empty group-derived assignment remains unobserved. Effective permissions are explicitly not calculated; DIR-004. |
| License information | **Implemented read-only, mock-tested (LIC-001.1, 2026-12-19)** | Tenant summary and per-user lookup via License Manager `listForProduct`/`get`; `apps.licensing` (no read-only variant); see `docs/LIC-001_LICENSING.md`. |
| License assignment/removal | **Implemented, mock-tested (LIC-001.2, 2026-12-19)** | Guarded single-user assign/reassign/remove via License Manager `insert`/`patch`/`delete`; `apps.licensing`; see `docs/LIC-001_LICENSING.md`. No live write performed. |

## Security architecture review

### Reusable controls that must remain authoritative

1. **Authorization before secrets.** API routes check Customer ownership/RBAC; the client factory
   checks lifecycle and recovery lockdown before credential resolution.
2. **Immutable tenant and target identity.** The stored verified Google Customer ID and returned
   user `customerId` must match. Existing mutations bind the immutable user ID, not an email suffix.
3. **Operation-scoped clients.** Read and write scopes are constructed separately; clients are not
   shared across tenants or scope sets.
4. **Shared confirmation kernel.** `google_workspace_mutation_safety.py` provides random short-lived
   secrets, digest-only storage, atomic pending-to-executing consumption, expiry, outcome state and
   reconciliation transitions.
5. **Stale-state revalidation.** Status and OU move re-read identity, eligibility and expected state
   immediately before the write.
6. **Exactly one write.** Existing writers use `num_retries=0`; ambiguous network/5xx outcomes are
   `unknown` and only bounded operation-specific reads may reconcile state.
7. **Privacy-safe audit.** Preview, write and reconciliation are separate; credentials, tokens,
   headers, raw Google responses and full profiles are rejected from mutation metadata.
8. **Frontend tenant safety.** Tenant switches abort requests, invalidate selections and prevent
   stale responses or confirmations from carrying across customers.

### Gaps to solve without creating a competing architecture

- Creation has no prior immutable user ID, so confirmation must bind verified customer, exact
  primary address/domain, parent OU, allowed payload digest and authoritative absence/conflict
  evidence. A timeout cannot be retried blindly; bounded lookup by approved address must reconcile.
- Profile update needs a revision/ETag or canonical allowlisted before-state digest. Never send a
  full round-tripped Google profile, because omitted/unknown fields could be overwritten.
- Rename, alias mutation, password reset and delete each need separate operation-specific policy;
  they must not be hidden behind one generic `users.update` endpoint.
- Password values need a request/log/audit redaction path stronger than ordinary profile fields and
  must never appear in confirmation metadata or responses.
- Delete/undelete need super-admin/delegated-admin capability checks, downstream transfer warnings,
  immutable deleted-user identity, time-window semantics and explicit proof that account state—not
  all data—is restored.
- Current confirmations prevent replay/concurrency but are not general business idempotency keys.
  New operations should use the existing single-use state machine and only add idempotency where a
  concrete operation requires it.

No release-blocking defect was found in the existing narrow user workflows. The risk is scope
expansion: reusing the broad user write scope without operation-specific field and eligibility
controls would weaken the current design.

## UX assessment

The premium Users experience is strong for search and inspection: dedicated routes, consistent
AppShell, server-side table controls, accessible loading/error states, keyboard focus transfer,
responsive layout, compact/comfortable density, themes and stale-request cancellation. It also
keeps primary emails and immutable IDs out of URLs.

Release gaps are functional rather than visual:

- the detail shows full name but not the practical profile required for daily administration;
- “Administration actions” contains only status and OU move, so the label implies broader coverage
  than exists;
- aliases are displayed but have no clearly bounded add/remove actions;
- create-user has no page action or guided workflow;
- destructive delete/restore and secret-bearing password operations need visibly separate danger
  and security boundaries rather than another ordinary form section;
- permissions explain missing general access, but not feature-specific Google privilege/scope
  readiness for future actions;
- direct memberships and administrator assignments are useful contextual sections, but must keep
  their current “direct/unknown, not effective permissions” wording.

Future increments should reuse the design system and existing user detail composer. They should not
redesign the AppShell or collapse distinct destructive/security actions into one generic dialog.

## Asana reconciliation

| Task | Evidence-based disposition |
| --- | --- |
| Administration release gate `1221146989694461` | Keep open. MT-002 is complete, but core user/group gaps, DIR-003.4 decision and basic LIC-001 remain. |
| DIR-001 `1218820231919456` | Keep open. This inventory satisfies its audit/reconciliation step, not the feature scope. |
| GW-006 `1218820282366351` | Keep open. Creation, general update, alias/password workflows and delete/undelete are absent. |
| GW-003 `1218820232115147` | Already complete; reuse independently verified directory list/search/filter evidence. |
| GW-004 `1218820346841657` | Already complete; reuse central detail and guarded reverse-membership implementation, retaining its live-evidence limitation. |
| GW-005 `1218820282374715` | Already complete; reuse independently verified suspend/reactivate workflow. |
| CORE-001 `1218823830086381` | Already complete; reuse independently verified exact primary/alias lookup. |
| CORE-003 `1219381264143968` | Already complete; reuse group inventory/member controls. Do not use it as proof of role-change support. |
| DIR-002 / GW-007 | Keep open. Existing MEMBER add/remove is narrower than group lifecycle and MEMBER/MANAGER/OWNER role management. |
| DIR-003 | Keep open under its own scope; user move is complete, broader OU work is separate. |
| DIR-004 | Keep open under its own reconciliation; non-empty group-derived admin-role evidence remains conditional and non-blocking. |
| LIC-001 `1218820050773699` | Keep open and separate; LIC-001.1 read-only inventory exists (2026-12-19), LIC-001.2 writes remain. |
| MT-001 `1218820282412157` | Keep open as the cross-cutting hardening epic even though current user paths contain strong tenant-isolation tests. |

No existing open parent is eligible for closure from this audit. No new Asana task should be
created until the owner reviews the proposed scope.

## Recommended first-release scope

### Required

1. Preserve and release the existing user directory, exact primary/alias lookup, status actions,
   OU move and relationship views.
2. Add a selected practical profile read: name/display name, work title/department/organization,
   manager, employee ID, work contact data and recovery-data presence/value only where explicitly
   authorized. Define privacy and clearing semantics field by field.
3. Create a standard, non-guest user in a verified tenant/domain/OU with a one-time initial secret
   and next-login change option.
4. Update the approved practical profile fields and rename primary email with separate impact
   preview and collision checks.
5. Add/remove editable user aliases with the alias-specific scope where feasible.
6. Reset a password and require change at next login through a secret-safe dedicated workflow.
7. List recently deleted users, safely delete an eligible nonprivileged user, and undelete by
   immutable ID to a verified OU, with separate live approvals and acceptance.
8. Deliver basic license inventory and single-user assignment/removal under LIC-001 after core user
   identity workflows are stable.

### Explicitly deferred

- bulk/CSV operations and full PSGSuite/GAM selector parity;
- guest-user creation and guest lifecycle;
- custom schema editing and schema administration;
- archive/unarchive until licensing/data effects and desired release role are approved;
- 2SV reset, backup-code generation/invalidation, forced sign-out and other security controls
  (single-item OAuth-token revocation and app-password delete shipped in DIR-001.5);
- profile photos, SSH/POSIX fields, IMs, websites, keywords and broad personal-profile editing;
- super-admin promotion, delegated-role mutation or effective-permission calculation;
- automatic group-derived administrator expansion;
- bulk licensing, SKU synchronization and reseller features;
- device, Drive, Calendar, Insights and security-automation capabilities.

## Proposed focused increments

These are planning identifiers only; do not create the tasks before owner review.

### DIR-001.1 — Practical user profile read

- **Priority:** P0; recommended first.
- **Scope:** immutable-ID detail projection and UI for an approved minimal set of practical profile
  fields; no writes.
- **Reuse:** `GoogleWorkspaceUserLookup`, typed DTOs, `UserLookup`, tenant client factory, existing
  stale-request handling.
- **Backend:** define selected fields, bounded `users.get` projection and normalization; avoid raw
  profile proxying and preserve unavailable/unknown distinctions.
- **Frontend:** profile sections with explicit unavailable/redacted states; responsive and
  accessible; no sensitive identity in URLs.
- **Security:** Customer-admin authorization, verified `customerId`, privacy review, audit only
  field categories—not values.
- **Acceptance:** primary and alias selection resolve the same immutable user; allowed fields match
  an authoritative read; cross-tenant/role denials and redaction pass.
- **Tests/live:** field-shape, malformed/partial data, PII audit redaction, tenant switch; authorized
  read-only live acceptance.

### GW-006.1 — Guarded standard-user creation

- **Priority:** P0.
- **Scope:** create one ordinary non-guest user in a verified domain and existing OU; no bulk,
  license or group side effects.
- **Reuse:** onboarding-style step flow, OU service, mutation confirmation kernel, lifecycle/client
  enforcement and audit validator.
- **Backend/frontend:** allowlisted create DTO, verified domain/OU, conflict handling, secret input,
  impact preview and authoritative read-back.
- **Security:** no password persistence/echo/audit; exact payload digest; one no-retry insert;
  ambiguous-result lookup only; effective `USERS_CREATE`/`USERS_UPDATE`/OU-read privilege preflight.
- **Acceptance:** exactly one authorized creation in a noncritical test identity, independently read
  back; no automatic cleanup or second write without separate approval.

### GW-006.2 — Guarded profile update and primary-email rename

- **Priority:** P0.
- **Implementation:** protected backend and responsive User Detail actions implemented in GW-006.2;
  live Google write acceptance remains pending separate authorization.
- **Scope:** approved practical fields; rename as a distinct action. No admin-role, suspension,
  archive, password, OU or alias payload fields.
- **Reuse:** exact lookup, mutation kernel, stale-state binding and bounded read reconciliation.
- **Security:** immutable ID, field allowlist, authoritative transient full-array merge, before-state
  digest, domain/collision checks and one no-retry update. Google exposes no documented conditional
  user-update precondition, so a residual external race remains after immediate revalidation.
- **Acceptance:** external change invalidates confirmation; payload contains only approved fields;
  rename impact and resulting old-address alias are independently verified.

### DIR-001.2 — User alias lifecycle

- **Priority:** P0.
- **Implementation:** dedicated alias list plus guarded add/remove of editable aliases is complete;
  live add/remove acceptance requires separate authorization and is not claimed by this release.
- **Reuse:** exact lookup identity/customer proof and shared confirmation/audit controls.
- **Security:** alias-specific scopes if feasible, verified tenant domain, primary/non-editable/guest
  protections, collision failure, one no-retry write and bounded read-back.
- **Acceptance:** separate approval and verification for add, then separate approval and verification
  for removal restoring baseline.

### DIR-001.3 — Password reset and next-login change

- **Priority:** P0 after profile mutation contract.
- **Scope:** one account, one new password and optional next-login change flag; no password
  generation history, bulk reset or 2SV/token changes.
- **Reuse:** eligibility protections from user status plus mutation kernel.
- **Security:** write-only secret component, no browser persistence, strict log/request-body
  redaction, no confirmation/audit secret, privileged/self/DWD-subject policy, one write.
- **Acceptance:** automated request-contract and secret-leak tests are mandatory; live acceptance
  requires a separately approved noncritical account and must not disclose the secret.

### GW-006.3 — Deleted-user inventory, delete and restore

- **Priority:** P1 and last core user increment because it is destructive.
- **Scope:** read-only deleted inventory first; guarded delete; guarded undelete by immutable ID to a
  verified OU. No data-transfer automation in this increment unless owner makes it a prerequisite.
- **Reuse:** immutable identity, protected-account eligibility, typed acknowledgements, mutation
  state machine, OU verification and recovery-oriented audit patterns.
- **Security:** super-admin/delegated limitations, dependency/retention warning, fresh revision,
  separate delete and restore approvals, exactly one write each, no “data fully restored” claim.
- **Acceptance:** destructive tests only in isolated/mocked infrastructure; any live test requires a
  purpose-created noncritical account and two explicit approvals, and must restore the baseline.

## Recommended execution sequence

1. Owner approves required/deferred fields and whether archive/unarchive belongs in release one.
2. DIR-001.1 practical profile read establishes the canonical typed contract.
3. GW-006.1 creates a safe testable identity without coupling licenses or groups.
4. GW-006.2 adds practical updates and rename through field-specific contracts.
5. DIR-001.2 adds alias lifecycle with narrower authorization.
6. DIR-001.3 adds the secret-bearing password workflow after redaction controls are proven.
7. GW-006.3 adds deleted inventory, deletion and restoration last.
8. LIC-001 adds basic license inventory and single-user changes.
9. Reconcile DIR-001/GW-006, then audit DIR-002/GW-007/CORE-003 before closing the Administration
   release gate.

Each increment should use a protected PR, green Backend/Frontend CI, isolated tests, responsive and
accessibility QA, secret review and evidence-specific live acceptance. Live Google writes always
require a separately identified target and explicit operation authorization.

## Owner decisions required

1. Approve the six-increment split and sequencing before Asana subtasks are created.
2. Approve the exact first-release practical profile field set and whether recovery values are
   shown, masked or presence-only.
3. Decide whether primary-email rename is part of profile update or a separately scheduled task.
4. Decide whether archive/unarchive is required now or deferred until license behavior is built.
5. Decide whether user deletion requires a preceding data-transfer/export capability or only a
   strong warning and operator-owned prerequisite for the first release.
6. Confirm that forced sign-out, 2SV/token security, custom schemas and bulk operations remain
   deferred.
7. Approve the minimum live-acceptance test identities and rollback expectations only when each
   mutation increment is deployed; this document grants no such authorization.

## Authoritative references

- Google Admin SDK Directory API [Users resource and methods](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users)
- Google [users.list](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/list), [users.insert](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/insert) and [user account guide](https://developers.google.com/workspace/admin/directory/v1/guides/manage-users)
- Google [User aliases resource](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users.aliases) and [alias guide](https://developers.google.com/workspace/admin/directory/v1/guides/manage-user-aliases)
- Google [Directory OAuth scopes](https://developers.google.com/workspace/admin/directory/v1/guides/authorizing) and [role/privilege mapping](https://developers.google.com/workspace/admin/directory/v1/guides/manage-roles)
- Google Enterprise License Manager [license assignments](https://developers.google.com/workspace/admin/licensing/reference/rest/v1/licenseAssignments)
- WGASuite `docs/GOOGLE_WORKSPACE_CONNECTOR.md`, `docs/MUTATION_SAFETY.md`,
  `docs/MT-002_RELEASE_ACCEPTANCE.md` and `docs/parity/capabilities.yaml`
