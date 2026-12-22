# DIR-003 / DIR-004 Organizational Units, domains and admin-role inventory

Date: 2026-12-18

Repository baseline: `eb835ab0095f7fe53a4ba073105fe6506375f5e4` (`main`, "Make the Playwright
dev-server port configurable (#77)")

Scope: read-only repository audit, Asana reconciliation and release planning. No implementation,
no docker, no live Google Workspace operation, no repository change. Asana tasks DIR-003
`1218820346308737`, DIR-004 `1218820278533716`, their subtasks and the release gate
`1221146989694461` were read (notes, completion state and comments) through the Asana MCP.

## Executive summary

**DIR-003 (Organizational Units).** WGASuite already delivers a real, tenant-scoped OU core:
read-only hierarchy and identifier detail (live verified), guarded single-OU creation under a
non-protected parent (live verified), guarded single-user OU move (live verified incl. restore)
and guarded description-only edit. The description edit has a **live-verified non-empty update but
a twice-failed live clear/restore**: both `{"description": ""}` and `{"description": null}` were
accepted without Google changing the value, so the QA OU `/WGASuite-Create-QA` still carries the
test description and DIR-003.4 is stuck open. OU rename, reparent, delete, OU occupancy/impact
reads and device moves are not implemented. The existing OU write confirmations predate the
DIR-001/GW-006 hardening: they are **not bound to the connector configuration revision, have no
reauthentication and no Google-privilege preflight**.

**DIR-004 (Domains, admin roles, delegated administration).** Six read-only increments are
complete and live verified (domains/aliases inventory+detail, roles/assignments inventory+detail,
principal resolution, per-user direct/indirect assignments). The only open item from the task's
own plan is the *conditional, non-blocking* DIR-004.6-A (non-empty group-derived assignment never
observed live; must not be manufactured). No domain, role, assignment or customer write exists,
and the scope allow-lists make such writes structurally impossible today. `privileges.list`,
`customers.get`, OU-path rendering for OU-scoped assignments and any effective-access view are
absent. The parity catalog assigns **101 capabilities to DIR-004, 93 missing**, most of which
(ChromeOS/mobile devices, printers, schemas, tokens, ASPs, verification codes, user photos,
calendar resources, Looker Studio, notes…) are not domain/role/delegation work and should be
re-homed rather than treated as DIR-004 scope.

**Release gate.** The Administration & Tenant Configuration gate requires only: closing DIR-003.4,
reconciling DIR-004 (with 6.4-A explicitly non-blocking), and documenting deferred OU/admin writes.
Advanced OU writes and all admin/domain writes are explicitly "not mandatory" in the gate notes.
This audit recommends one small additional gate item: retrofitting connector-revision binding to
the three existing OU-related write families (MT-001/HARD-001 apply to current increments).

Increments proposed (numbering continues the existing Asana subtasks, so it starts at DIR-003.5 and
DIR-004.7): **DIR-003.5** OU write hardening, **DIR-003.6** OU occupancy & admin-coverage impact
read, **DIR-003.7** rename, **DIR-003.8** reparent, **DIR-003.9** delete empty OU; **DIR-004.7**
reconciliation & parity re-homing (doc), **DIR-004.8** read-only enrichments, then deferred
writes DIR-004.9–.12. Owner decisions are listed at the end.

## Verified baseline

| Area | Evidence on 2026-12-18 |
| --- | --- |
| Git | `main` at `eb835ab0…`; inspection only, nothing changed. Uncommitted state of the main checkout was not altered. |
| Asana DIR-003 | Open. Subtasks DIR-003.1 (completed 2026-10-30), DIR-003.2 (completed 2026-11-07, incl. 003.2a Guests protection), DIR-003.3 (completed 2026-11-12), DIR-003.4 (**open**). No comments on the parent. |
| Asana DIR-004 | Open. Subtasks DIR-004.1 (completed 2026-11-24), 004.2–004.5 (completed per acceptance comments 2026-11-24…28), DIR-004.6 (completed 2026-11-29 with owner-approved partial acceptance), DIR-004.6-A (**open, conditional**). |
| Release gate | `1221146989694461` open; notes: "finish … DIR-003.4 and basic LIC-001. Reconcile DIR-004; DIR-004.6-A conditional live acceptance is non-blocking … advanced OU/admin writes, group settings, bulk and full parity are not mandatory". |
| Parity catalog | `docs/parity/capabilities.yaml` catalog `2026.12.07.1`, 709 rows. DIR-003: 8 rows (4 verified, 1 partial, 3 missing). DIR-004: 101 rows (8 verified, 93 missing). |
| Tests (static count of `def test_`) | orgunits 12, orgunit_creation 20, orgunit_description 17, user_orgunit 17, domains 20, admin_roles 35 (parametrisation may raise actual case counts). Frontend: `OrganizationalUnits`, `OrganizationalUnitCreation`, `OrganizationalUnitDescription`, `UserOrgUnitMove`, `DomainsInventory`, `AdminRolesInventory`, `UserAdminRoleAssignments` each have a `.test.tsx`; `frontend/e2e/release-gate.spec.ts` smoke-visits `/directory/domains`, `/directory/admin-roles` and `/directory/org-units`. Tests were not run for this audit. |

## Existing implementation map

### Backend and Google API

- **Scopes** (`backend/app/connectors/google_workspace_credentials.py:49-62`):
  `admin.directory.orgunit.readonly` and `admin.directory.orgunit` are both allowed scope sets;
  domain and role management allow **only** the `.readonly` scopes
  (`DIRECTORY_DOMAIN_ALLOWED_SCOPE_SETS`, `DIRECTORY_ROLE_MANAGEMENT_ALLOWED_SCOPE_SETS`). No
  customer scope constant exists.
- **OU reads** `backend/app/services/google_workspace_orgunits.py`: `orgunits.list(customerId,
  type="allIncludingParent")` and identifier-only `orgunits.get`, `num_retries=0` (`:111-159`);
  verified customer ID (`:180`); fail-closed hierarchy normalisation for duplicate/orphan/cyclic
  data (`:197-293`); Workspace Guests detection (`:31-66`). No user/device counts.
- **OU create** `google_workspace_orgunit_creation.py`: Guests-subtree parent protection and stale
  hierarchy check (`:329-362`), case-insensitive sibling/path collision (`:442-456`), name/
  description validation (`:397-413`), one `orgunits.insert` with `num_retries=0` using the broad
  OU scope (`:364-395`), path-based read-only reconciliation (`:470+`).
- **OU description** `google_workspace_orgunit_description.py`: root and Guests subtree protected
  (`:365-369`), one `orgunits.patch(orgUnitPath=<id>, body={"description": …})`, `num_retries=0`
  (`:372-404`); empty input normalised to `None` → JSON null (`:406-417`); preview text explicitly
  denies name/parent/user/policy change (`:212-214`).
- **User OU move** `google_workspace_user_orgunit.py`: protects super/delegated admins, DWD subject,
  acting admin, service account, deleted/archived/guest users (`:398-430`); one `users.update` with
  only `orgUnitPath` (`:475-512`).
- **Domains** `google_workspace_domains.py`: `domains.list`, `domainAliases.list`, `domains.get`,
  `domainAliases.get` with domain-readonly scope, `num_retries=0` (`:88-210`); alias reconciliation
  between nested and dedicated alias results (`:228-357`).
- **Admin roles** `google_workspace_admin_roles.py`: paginated `roles.list`/`roleAssignments.list`
  (`:141-175`, `:813-857`), per-user query with `includeIndirectRoleAssignments=True` (`:177-256`),
  `roles.get`/`roleAssignments.get` (`:328-453`), principal resolution via user/group readonly
  scopes and complete customer ID indexes for untyped principals (`:455-740`); role privileges are
  carried as Google `privilegeName`/`serviceId` (`:30-35`, `:884-909`); assignment scope
  `CUSTOMER`/`ORG_UNIT` with raw `orgUnitId` (`:79-80`, `:921-938`).
- **Privilege preflight pattern already exists** (not yet used by OU writes):
  `google_workspace_user_password.py:513-555` derives granted privileges from the DWD subject's
  CUSTOMER-scoped assignments (super admin implies all) and fails closed.
- **Routes** (`backend/app/api/v1/router.py`): admin-roles list/get, assignment get/resolve,
  per-user assignments (`:2703-2974`); domains list/get, domain-alias get (`:3035-3176`); orgunits
  list/get (`:3260`, `:3320`), create preview/execute/reconcile (`:3389-3519`), description
  preview/execute/reconcile (`:3592-3722`); user OU move preview/execute/reconcile (`:5563-5683`).
- **Confirmation models**: `google_workspace_orgunit_creation_confirmation.py`,
  `google_workspace_orgunit_description_confirmation.py`,
  `google_workspace_user_orgunit_confirmation.py` bind organization, customer, `connector_config_id`,
  actor, Google customer, target identity and expected state, but **not**
  `connector_config_revision` or a reauthentication grant — unlike
  `google_workspace_user_update_confirmation.py:58-62`.

### Frontend

- Routes `/directory/org-units`, `/directory/domains`, `/directory/admin-roles`
  (`frontend/src/app/routes.ts:95-117`).
- `OrganizationalUnits.tsx`: keyboard tree/detail; composes `OrganizationalUnitCreation` and
  `OrganizationalUnitDescription` dialogs. No user count, no rename/move/delete actions.
- `UserOrgUnitMove.tsx` within user detail (destination picker, policy-impact warning).
- `DomainsInventory.tsx`: inventory + detail, read-only.
- `AdminRolesInventory.tsx` and `UserAdminRoleAssignments.tsx`: explicit "Direct assignments, not
  effective permissions" alert (`AdminRolesInventory.tsx:333-334`, `:409`); OU-scoped assignments
  shown only as the raw **Organizational unit ID** (`AdminRolesInventory.tsx:422`,
  `UserAdminRoleAssignments.tsx:27-29`), not resolved to a path.

## DIR-003 capability inventory — Organizational Units

Status terminology follows `docs/parity/README.md`; "live verified" means independent
authoritative Google read-back was recorded (Asana acceptance comments / PROJECT_LOG).

### Read

| Capability | Classification and evidence | API / scope | Limitation |
| --- | --- | --- | --- |
| OU tree (list) | **Implemented and live verified** (DIR-003.1, 2026-10-30; parity `directory.orgunits.list` verified/partial) | `orgunits.list type=allIncludingParent`; `admin.directory.orgunit.readonly` | Live tenant had only root + 1–4 shallow OUs; deep nesting not live exercised (MT-002 acceptance doc also says "deep OU hierarchy" unproven). No caching. |
| OU detail (get) | **Implemented and live verified** (`directory.orgunits.get`) | `orgunits.get` by immutable ID | — |
| Direct/descendant user counts per OU | **Not implemented** (`directory.usercountsbyorgunit.list` missing) | `users.list(customer, query="orgUnitPath='<path>'")`; `admin.directory.user.readonly` | Google's `orgUnitPath` query matches the OU *and descendants*; direct counts need client-side equality on returned `orgUnitPath` with a bounded page budget. Needed as impact input for rename/move/delete. |
| Device counts per OU | **Partial (DIR-003.7, 2026-12-20)**: ChromeOS count for one OU as delete evidence only (`for_orgunit_delete_checks`); no per-OU device inventory view | `chromeosdevices.list(orgUnitPath=…)`; `admin.directory.device.chromeos.readonly` (new DWD scope) | Belongs with device epic; without it delete preflight cannot prove "no devices". |
| OU-scoped admin coverage | **Not implemented** | `roleAssignments.list` (already available) joined with the OU tree | Needed to show which delegated admins gain/lose coverage on reparent/delete and on user moves. |
| Effective policy per OU | **Not implemented; not derivable via Directory API** | Policy API (Cloud Identity `policies`) only for some settings | Must keep "effective inherited policy unknown" wording. |

### Write

| Capability | Classification | Google method / narrowest scope | Safety evidence / remaining work |
| --- | --- | --- | --- |
| Create OU | **Implemented and live verified** (DIR-003.3; `directory.orgunits.create` verified/partial) | `orgunits.insert`; `admin.directory.orgunit` | Guests-parent protection, collision check, digest-only single-use confirmation, one no-retry insert, path-based reconciliation. Missing vs newer pattern: connector-revision binding, privilege preflight (`ORGANIZATION_UNITS_CREATE`). Bulk/CSV not supported. |
| Edit description | **Implemented; non-empty update live verified; clearing NOT live verified (two failed restores)** | `orgunits.patch` body `{description}`; `admin.directory.orgunit` | 2026-11-13 merge (#27); live set verified; restore with `""` (pre-#44) and `null` (post-#44, 2026-11-23) both left Google unchanged and were correctly classified `unknown`. DIR-003.4 open; QA OU still carries test description. Parity row is stale (see discrepancies). |
| User OU move | **Implemented and live verified incl. restore** (DIR-003.2; `directory.users.move_orgunit` verified/partial) | `users.update {orgUnitPath}`; `admin.directory.user` | Privileged/self/service/guest protections. Gaps: no connector-revision binding; no OU-scoped admin-coverage impact; bulk/selectors absent. Owned by DIR-003 but used from DIR-001 user detail. |
| Rename OU | **Not implemented** | `orgunits.patch` body `{name}` by `id:` path param; `admin.directory.orgunit` | Changes path of OU, all descendants and every contained user's `orgUnitPath`; breaks anything keyed by path (scripts/CSVs, provisioning rules, WGASuite path-bound confirmations). Not destructive but wide impact. Needs sibling collision (case-insensitive), root/Guests protection, typed acknowledgement of the new path, binding of id/name/path/parent + child-set digest, one no-retry patch, `orgunits.get` reconciliation. |
| Reparent / move OU | **Not implemented** | `orgunits.patch` body `{parentOrgUnitId}` (or `parentOrgUnitPath`); `admin.directory.orgunit` | High impact: inherited policies change (unknowable), OU-scoped delegated admins gain/lose coverage (privilege change!). Needs cycle prevention (destination ≠ self/descendant), Guests protection both directions, impact preview with subtree user counts and admin-coverage delta, typed acknowledgement, recent reauthentication, privilege preflight (`ORGANIZATION_UNITS_UPDATE`), one no-retry patch, reconciliation. |
| Delete OU | **Implemented (DIR-003.7, 2026-12-20, mock-tested)**: proven-empty check (users, child OUs, ChromeOS devices, OU-scoped assignments; unverifiable blocks), customer-scoped super-admin subject, see `docs/DIR-0037_RECOVERY.md` | `orgunits.delete` by `id:`; `admin.directory.orgunit` | **Destructive and irreversible** (re-creation yields a new ID; directly applied settings and OU-scoped assignments referencing it are lost). Restrict to empty leaf OUs: zero direct users, zero children, no OU-scoped role assignments; devices unknown without device scope (Google is expected to reject non-empty OUs — confirm in PAR-003). Root/Guests protected. Typed path acknowledgement, recent reauthentication, privilege preflight (`ORGANIZATION_UNITS_DELETE`), one no-retry delete, reconciliation reports only "observed absent/present". |
| Move ChromeOS devices between OUs | **Not implemented** | `chromeosdevices.moveDevicesToOu` (or `chromeosdevices.update orgUnitPath`); `admin.directory.device.chromeos` | No device code exists anywhere in backend (`grep chromeos` = none). Mobile devices have no OU of their own. Belongs to the device epic; DIR-003 Asana notes mention device moves. |
| Bulk / CSV OU operations | **Not implemented; deferred** | — | Release gate states bulk not mandatory. |
| `blockInheritance` | **Not implemented; do not implement** | deprecated by Google | — |

## DIR-004 capability inventory — domains, admin roles, delegated administration

### Domains and domain aliases

| Capability | Classification and evidence | API / scope | Limitation / requirement |
| --- | --- | --- | --- |
| List domains + aliases | **Implemented and live verified** (DIR-004.1; 4 domains / 1 alias) | `domains.list`, `domainAliases.list`; `admin.directory.domain.readonly` | No usage counts per domain. |
| Domain / alias detail | **Implemented and live verified** (DIR-004.2) | `domains.get`, `domainAliases.get` | — |
| Add secondary domain | **Not implemented** | `domains.insert`; `admin.directory.domain` | Domain is unusable until DNS verification, which is outside the Directory API (Site Verification API, separate scope). Non-destructive but tenant-wide; needs collision/ownership checks, typed acknowledgement, one no-retry insert, `domains.get` reconciliation. |
| Add domain alias | **Not implemented** | `domainAliases.insert`; `admin.directory.domain` | Alters mail routing for every user of the parent domain once verified; same pattern as above. |
| Remove secondary domain / alias | **Not implemented** | `domains.delete`, `domainAliases.delete`; `admin.directory.domain` | **Destructive**: affects addresses/aliases/groups on that domain and mail flow. Primary domain must be protected; preflight must prove no users, user aliases or groups use it (users.list/groups.list `domain=`); typed acknowledgement, reauthentication, super-admin requirement, one no-retry delete. |
| Change primary domain | **Not implemented; do not implement** | `customers.patch customerDomain` | Tenant-identity change; out of scope. |
| Domain verification status / DNS guidance | **Read partially** (`verified` flag shown) | — | No verification workflow. |

### Admin roles, privileges and assignments

| Capability | Classification and evidence | API / scope | Limitation / requirement |
| --- | --- | --- | --- |
| List roles | **Implemented and live verified** (DIR-004.3; 14 roles) | `roles.list`; `admin.directory.rolemanagement.readonly` | — |
| Role detail with privileges | **Implemented and live verified** (DIR-004.4) | `roles.get` | Privileges shown as raw `privilegeName`/`serviceId`; no human-readable catalogue. |
| Privilege catalogue | **Not implemented** (`directory.privileges.list` missing) | `privileges.list(customer)`; rolemanagement.readonly | Needed for readable privilege names, for confirming exact privilege names used by preflights, and before any custom-role editor. |
| List assignments (customer) | **Implemented and live verified** (DIR-004.3; 2 direct) | `roleAssignments.list` | Direct only, by design. |
| Assignment detail | **Implemented and live verified** (DIR-004.4) | `roleAssignments.get` | OU scope shown as raw ID only. |
| Principal identity resolution | **Implemented and live verified** (DIR-004.5) | users/groups readonly + complete ID index | — |
| Per-user direct + indirect assignments | **Implemented; direct and empty-indirect live verified; non-empty group-derived mock-only** (DIR-004.6 closed with owner-approved partial acceptance; DIR-004.6-A open, conditional) | `roleAssignments.list(userKey, includeIndirectRoleAssignments=true)` | Must not manufacture assignments (Asana notes). Membership path and effective permissions not calculated. |
| OU-scoped assignment rendered as OU path | **Not implemented** | join with `orgunits.list` (readonly) | Small read-only UX gap. |
| Effective permission calculation | **Not implemented; intentionally deferred** | Not fully derivable (group nesting, conditions, OU inheritance, expiry) | Keep current "not effective permissions" wording. |
| Create role assignment (grant) | **Not implemented** | `roleAssignments.insert`; `admin.directory.rolemanagement` | **Privilege escalation surface.** Only super admins can grant the super-admin role. Minimum: never grant super-admin role, USER principals only (groups only if security group – overlaps DIR-002), CUSTOMER or verified OU scope, no conditions/expiry in v1, actor ≠ grantee identity, reauthentication, typed acknowledgement, privilege preflight, one no-retry insert, reconciliation by listing assignments for (role, principal, scope). |
| Delete role assignment (revoke) | **Not implemented** | `roleAssignments.delete`; `admin.directory.rolemanagement` | **Lockout surface.** Protect DWD subject's own assignments, last super admin, system-critical assignments; impact preview (what the principal loses); reauthentication; typed acknowledgement; one no-retry delete; reconciliation by `roleAssignments.get` (404 = observed absent only). Re-grant yields a new assignment ID. |
| Create / update / delete custom role | **Not implemented** (`directory.roles.create/delete` missing; `roles.update` unknown) | `roles.insert`, `roles.patch`/`update`, `roles.delete`; `admin.directory.rolemanagement` | Updating a role's privileges silently changes access for every assignee; system roles immutable. Needs privilege catalogue, diff preview listing affected assignees, reauthentication, typed acknowledgement; delete only for roles with zero assignments. |
| Super-admin promotion (`users.makeAdmin`) | **Not implemented; do not implement** | `users.makeAdmin`; `admin.directory.user` | Already listed as deferred in DIR-001 inventory. |

### Tenant / delegated-administration context

| Capability | Classification | API / scope | Note |
| --- | --- | --- | --- |
| Customer (tenant) profile | **Not implemented** (`directory.customers.get` missing) | `customers.get`; `admin.directory.customer.readonly` (new DWD scope) | Useful tenant-configuration context (customer domain, creation time, language); contains contact PII (alternate email, phone, postal address) → allowlist fields. Customer ID is currently derived via the delegated subject (`users.get`), which is fine. |
| Customer profile update | **Not implemented; defer** | `customers.patch`; `admin.directory.customer` | Out of minimum scope. |
| Delegated-admin context of the DWD subject | **Partially implemented** | per-user assignments + privilege preflight (`user_password.py:513-555`) | The preflight logic exists but is family-specific; a shared "DWD subject capability" read would serve OU/domain/role writes and connector diagnostics. |
| MSP/reseller delegated administration | **Not implemented; out of scope** | Reseller API | Separate product question. |

## Docs vs code discrepancies

1. **Parity row `directory.orgunits.update`** still says "no live Google description update has yet
   been authorized or verified" (`docs/parity/capabilities.yaml`), while `docs/PROJECT_LOG.md`
   (2026-11-22) and the DIR-003.4 Asana comments record a live-verified non-empty update and two
   failed clears. Status `partial`/`live_google=false` is conservatively acceptable, but the
   limitation text is stale.
2. **`AGENTS.md`** says "Real Google Admin SDK/API integration is not implemented" and connector
   behaviour should stay mock-only — contradicted by the code and README.
3. **`docs/ROADMAP.md`** lists "organizational-unit, admin-role … administration" under *Later
   themes* and does not mention delivered OU/domain/role reads or writes.
4. **`docs/MUTATION_SAFETY.md`** describes OU changes generically, but the stronger controls added
   for DIR-001/GW-006 (connector-revision binding, reauthentication, privilege preflight) are not
   applied to OU create/description/user-move (confirmation models above). This is a code fact,
   not just a doc gap.
5. **Parity epic assignment**: 93 missing DIR-004 rows cover devices, printers, schemas, tokens,
   ASPs, verification codes, user photos, calendar resources, Looker Studio, notes, invitations,
   etc. — not the task's stated scope. `directory.aliases.*` (GAM generic alias commands) are also
   under DIR-004 although user aliases are implemented under DIR-001 (`directory.users.aliases.*`)
   and group aliases are DIR-002.
6. The DIR-004.3 checkpoint comment mentions "DIR-003.4 pending Google support"; no repository doc
   records a Google support case or its outcome.

## Security architecture review

Reusable controls (must remain authoritative): customer-admin authorization before credential
resolution; verified immutable Google customer ID; immutable OU IDs passed as `id:` path params;
Workspace Guests subtree and root protection; operation-scoped read vs write clients; shared
`google_workspace_mutation_safety.py` (digest-only five-minute single-use confirmations, atomic
pending→executing, one write with `num_retries=0`, `unknown` for timeout/5xx, bounded read-only
reconciliation, fail-closed audit metadata validation); the DIR-001.3 reauthentication grant
(`WorkspaceTenantReauthenticationGrant`) and privilege preflight pattern.

Gaps to solve without a competing architecture:

- **Connector-revision binding** for existing OU writes (additive migration on three confirmation
  tables; reject on revision mismatch). A connection replacement between preview and execute
  currently does not invalidate an OU confirmation (lifecycle/lockdown checks in the client
  factory still apply).
- **Privilege preflight** for OU writes (`ORGANIZATION_UNITS_*`), domain writes and role writes,
  extracted from `user_password.py` into a shared read-only helper rather than copied again. Exact
  privilege names must be confirmed via `privileges.list` (another reason for DIR-004.8).
- **Impact model** for rename/reparent/delete: subtree user counts and OU-scoped admin coverage
  must be computed read-only and bound into the confirmation (digest of child set, counts and
  relevant assignment IDs) so that external change invalidates it.
- **Clearing semantics** for OU descriptions: Google appears not to clear via PATCH with `""` or
  `null`. Until proven otherwise, a clear request will reliably produce an `unknown` outcome; the
  workflow should fail closed on empty descriptions (explicit "clearing unsupported via API") rather
  than consume a write.
- **Role/domain writes** require new write scopes (`admin.directory.rolemanagement`,
  `admin.directory.domain`) which must be added as separate allowed scope sets and separate DWD
  grants, never folded into read clients. Role writes need anti-escalation and anti-lockout rules
  beyond any current family; they are the highest-risk writes in the product.

No release-blocking defect was found in the existing read paths. The risk concentration is (a) the
stuck DIR-003.4 test-state and (b) widening into role/domain writes.

## UX assessment

Strong: dedicated routes, keyboard tree, explicit read-only/limitation messaging, explicit
"not effective permissions" warnings, tenant-switch cancellation. Gaps: no per-OU user count or
"what's in this OU" panel; OU-scoped assignments show an opaque OU ID; no OU actions beyond create
and description; the description dialog permits a clear that Google does not honour; no privilege
names catalogue. Destructive OU delete and any role/domain write need a visually distinct danger
boundary, not another ordinary dialog — consistent with the DIR-001 recommendation.

## Dependencies and overlaps

| Item | Relationship |
| --- | --- |
| DIR-001 / GW-006 | User OU move (DIR-003.2) is surfaced in user detail; user creation and GW-006.3 undelete need a verified target OU (reuse `GoogleWorkspaceOrganizationalUnits`). Per-user admin assignments (DIR-004.6) are already shown in user detail and drive protected-account checks. Privilege preflight pattern originates in DIR-001.3. |
| DIR-002 / GW-007 | Group-derived admin roles (DIR-004.6-A) depend on group membership semantics; role grants to groups require security groups (group labels/settings live in DIR-002). Group domain checks are needed before domain removal. DIR-002.3 group delete reuses the role inventory and refuses any group that holds an administrator role assignment (or whose assignments cannot be read). |
| LIC-001 | No direct dependency; domain removal and OU deletion must not be confused with license impact. |
| MT-001 / HARD-001 | Cross-tenant tests for every new endpoint; connector-revision binding retrofit (DIR-003.5) is the concrete MT-001-style hardening for OU writes. |
| PAR-003 | Confirm exact method/scope for parity rows with `feasibility: unknown` (`orgunits.check`, `usercountsbyorgunit.list`, `privileges.list`, `domains.delete/update`, `roles.update`) and re-home mis-assigned DIR-004 rows. |
| Device epic | ChromeOS device OU moves and device counts per OU. |
| Release gate `1221146989694461` | **Required:** close DIR-003.4; reconcile DIR-004 with DIR-004.6-A non-blocking; document deferred OU/admin writes. **Recommended for gate:** DIR-003.5 hardening. **Not required:** DIR-003.6–.9, DIR-004.8+. |

## Asana reconciliation

| Task | Evidence-based disposition |
| --- | --- |
| Release gate `1221146989694461` | Keep open. DIR-003.4 closure and DIR-004 reconciliation are the only DIR-003/004 gate items. |
| DIR-003 `1218820346308737` | Keep open. 003.1–.3 delivered/live verified; 003.4 open; rename/reparent/delete/device moves undecided per the 2026-12-03 roadmap note. |
| DIR-003.1 `1220045481580599` | Completed; reuse. Deep-nesting not live exercised. |
| DIR-003.2 `1220083367651765` | Completed incl. restore; reuse. |
| DIR-003.3 `1220328715145980` | Completed; reuse. |
| DIR-003.4 `1220506796515515` | Keep open pending owner decision on restore path (see decisions). Non-empty update is live verified; clear is not. |
| DIR-004 `1218820278533716` | Keep open until DIR-004.7 reconciliation is published; then it can close as a *read-only release* with writes explicitly deferred (owner decision), without claiming full parity. |
| DIR-004.1–.5 | Completed and live verified; reuse. |
| DIR-004.6 `1220966438826190` | Completed with owner-approved partial acceptance. |
| DIR-004.6-A `1220971535377786` | Keep open as conditional, non-blocking; never manufacture assignments. Could be moved out from under DIR-004 so it does not block parent closure. |

No new Asana task should be created until the owner reviews the split below.

## Recommended first-release scope

### Required for the Administration gate

1. Resolve DIR-003.4: restore `/WGASuite-Create-QA` to its baseline description by an
   owner-approved route and record clearing semantics honestly.
2. DIR-003.5 hardening of existing OU writes (connector revision, optional privilege preflight,
   fail-closed empty description).
3. DIR-004.7 reconciliation/parity documentation with all writes explicitly deferred.

### Recommended next (valuable, low risk, not gate-blocking)

4. DIR-003.6 OU occupancy & admin-coverage impact read.
5. DIR-004.8 privileges catalogue, OU-path rendering, optional customer profile read.

### Explicitly deferred (owner to confirm)

- OU rename, reparent, delete (DIR-003.7–.9) — ordered for when scheduled;
- ChromeOS device OU moves and device counts (device epic DEV-001, owner decision 5);
- domain/domain-alias add and remove; primary-domain change; customer profile update;
- role assignment grant/revoke; custom role lifecycle; super-admin promotion;
- effective-permission calculation and group-path expansion;
- bulk/CSV OU, domain and role operations; `blockInheritance`.

## Proposed focused increments

Planning identifiers only; do not create tasks before owner review. Every increment: protected PR,
green Backend/Frontend CI, isolated mocked tests incl. cross-tenant denial, responsive/a11y QA,
sanitized audit review, parity update only with real evidence; live Google writes only with a
separately identified target and explicit per-operation authorization.

### DIR-003.4 closure (existing task)

- **Status (2026-12-19):** restore route decided (owner decision 1): the coordinator executes the
  restore outside this repository; API clearing of an OU description is documented as unsupported.
- **Priority:** P0, gate.
- **Scope:** no new write path. Choose restore route (decision 1), verify read-only, update
  PROJECT_LOG/parity text, close.
- **Acceptance:** authoritative `orgunits.get` shows baseline description (or owner-accepted
  documented end state); parity limitation text corrected; clearing documented as unsupported/
  unverified.

### DIR-003.5 — OU write hardening (retrofit)

- **Status (2026-12-19):** approved as a release-gate item (owner decision 2); in progress on a
  separate branch.
- **Priority:** P0, gate item; small.
- **Scope:** add `connector_config_revision` to OU creation, OU description and user-OU-move
  confirmations (additive migration) and reject on mismatch at execute/reconcile; reject empty
  description in preview with a typed "clearing not supported" error until live-proven; optional
  shared privilege preflight helper (extracted from `user_password.py:513-555`) for
  `ORGANIZATION_UNITS_CREATE/UPDATE/RETRIEVE` and `USERS_UPDATE`.
- **Reuse:** user-update confirmation fields, mutation kernel, password privilege logic.
- **Security:** no scope change; fail closed on missing privileges.
- **Acceptance:** mocked tests for revision change between preview and execute, missing privilege,
  empty description; no live write needed.

### DIR-003.6 — OU occupancy and admin-coverage impact (read-only)

- **Status (2026-12-19):** implemented and mock-tested (endpoint
  `POST …/google-workspace/orgunits/occupancy`, OU detail panel "Occupancy and admin coverage"; see
  `docs/GOOGLE_WORKSPACE_CONNECTOR.md`). Live read-only acceptance pending owner approval. The
  optional admin-coverage change in the user OU move preview is built (follow-up done 2026-12-19,
  mock-tested): gained / lost / unchanged OU-scoped assignments plus the customer-wide count,
  informational only, not part of the confirmation bindings, and "unavailable" with the error code
  instead of blocking when the role read fails. The occupancy
  counts are the user and child-OU part of the emptiness proof required by decision 4; the device
  part still needs the ChromeOS read scope (DEV-001).
- **Priority:** P1; prerequisite for any of DIR-003.7–.9 and improves DIR-003.2 previews.
- **Scope:** per selected OU: direct and subtree user counts (bounded `users.list` with
  `orgUnitPath` query + client-side direct filter, explicit "incomplete over budget" state), child
  count, OU-scoped role assignments on the OU and its ancestors (from `roleAssignments.list` joined
  to the tree). Optional: show admin-coverage change in the user OU move preview.
- **Scope/API:** existing `admin.directory.user.readonly`, `orgunit.readonly`,
  `rolemanagement.readonly`. No new DWD grant.
- **Security:** counts and IDs only; no user list persisted; aggregate audit.
- **Acceptance:** live read-only check against the known QA OUs (counts match independent reads).

### DIR-003.7 — Guarded OU rename

- **Status:** deferred beyond the gate (owner decision 3, 2026-12-19); possibly in scope later.
- **Priority:** P2 (deferred unless owner pulls in).
- **Scope:** one non-root, non-Guests OU; `orgunits.patch {name}` only.
- **Security:** sibling collision, new-path length, bind id/name/path/parent + child-set digest,
  typed acknowledgement of the new path, connector revision, privilege preflight, one no-retry
  patch, `orgunits.get` reconciliation. Impact preview lists descendant OUs and user count from
  DIR-003.6.
- **Acceptance:** live rename of `/WGASuite-Create-QA` and separately approved rename back.

### DIR-003.8 — Guarded OU reparent

- **Status:** deferred beyond the gate (owner decision 3, 2026-12-19); possibly in scope later.
- **Priority:** P2/P3; higher risk than rename.
- **Scope:** `orgunits.patch {parentOrgUnitId}` for one OU subtree.
- **Security:** cycle prevention, Guests both directions, impact preview (subtree users, OU-scoped
  admin coverage gained/lost, "inherited policies may change — not evaluated"), typed
  acknowledgement, recent reauthentication, privilege preflight, one no-retry patch,
  reconciliation.
- **Acceptance:** live move of an empty QA OU and separately approved move back.

### DIR-003.9 — Guarded deletion of an empty OU

- **Priority:** P3; destructive/irreversible, last.
- **Status:** deferred beyond the gate (owner decision 3, 2026-12-19); possibly in scope later.
- **Scope:** leaf OU with zero users, zero children and zero OU-scoped role assignments.
- **Mandatory emptiness check (owner decision 4, 2026-12-19):** the preview and the execute step
  must each prove, read-only, that the OU contains no users (direct, incl. suspended/archived), no
  child OUs and no ChromeOS devices. Device proof requires the ChromeOS read scope
  (`admin.directory.device.chromeos.readonly`, new DWD grant). Without a complete proof — missing
  scope, incomplete page budget, read error — the delete is **refused**; it is never left to
  Google's own rejection.
- **Security:** root/Guests protection, typed path acknowledgement, reauthentication, privilege
  preflight, one no-retry `orgunits.delete`, read-only reconciliation reporting "observed absent"
  without causation claims; audit retains immutable ID/path for recovery reference.
- **Acceptance:** mocked tests prove refusal for each non-empty dimension (users, child OUs,
  devices) and for an unprovable device state; live deletion only of a purpose-created empty OU
  after two explicit approvals (create, delete).

### DIR-004.7 — Reconciliation and parity re-homing (documentation)

- **Status (2026-12-19):** done in this branch; see "DIR-004.7 reconciliation" below.
- **Priority:** P0, gate.
- **Scope:** write `docs/DIR-004_…` reconciliation (six read increments, evidence PRs #45–#56),
  record DIR-004.6-A as conditional/non-blocking, list deferred writes, propose parity re-homing of
  non-DIR-004 rows (devices, printers, schemas, tokens, ASPs, verification codes, photos, resources,
  Looker Studio, notes, invitations, generic aliases) via PAR-003; fix stale docs (AGENTS.md,
  ROADMAP.md, parity `orgunits.update` text).
- **Acceptance:** parity validator stays green at 709 rows; no false live claims.

### DIR-004.8 — Read-only enrichments

- **Priority:** P1.
- **Scope (owner decision 6, 2026-12-19):** `privileges.list` catalogue with readable names and
  OU-scoped assignments rendered with the OU path (orgunit.readonly join). `customers.get` is
  **excluded**: no new DWD scope.
- **Security:** existing read-only scopes only.
- **Acceptance:** live read-only comparisons as in DIR-004.3/.4.

### Deferred write increments (only if owner schedules them)

- **DIR-004.9 — Secondary domain / domain-alias add**: `domains.insert`/`domainAliases.insert`,
  new `admin.directory.domain` grant, no verification automation, typed acknowledgement, one write,
  reconciliation. Value limited without verification workflow.
- **DIR-004.10 — Domain / alias removal**: destructive; primary protected; preflight proves no
  users/aliases/groups on the domain; reauthentication; super-admin subject required.
- **DIR-004.11 — Role assignment revoke** then **DIR-004.12 — role assignment grant** (non-super-
  admin roles, USER principals, customer/verified-OU scope, no conditions): new
  `admin.directory.rolemanagement` grant; anti-lockout (DWD subject, last super admin) and
  anti-escalation rules; reauthentication; typed acknowledgement; approval/separation-of-duty
  should be considered first (roadmap "later theme").
- **Custom role lifecycle** after the privilege catalogue; effective-permission calculation stays
  deferred.

## Recommended execution sequence

1. Owner decides DIR-003.4 restore route and the deferral list below.
2. DIR-003.4 closure + DIR-004.7 reconciliation (documentation, parallelisable).
3. DIR-003.5 hardening.
4. Gate review for DIR-003/004.
5. Post-gate, if scheduled: DIR-003.6 → DIR-004.8 → DIR-003.7 → DIR-003.8 → DIR-003.9; domain and
   role writes only after a separate approval/separation-of-duty design.

## Owner decisions required

1. **DIR-003.4 restore route**: (a) clear `/WGASuite-Create-QA` description manually in Google
   Admin Console and let WGASuite verify read-only; (b) accept a neutral non-empty description as
   the new baseline via one more authorized WGASuite update; or (c) authorize investigation of an
   alternative API payload (e.g. full `orgunits.update`) — not recommended (broader write). Recommend
   (a) plus documenting API clearing as unsupported.
2. Approve DIR-003.5 (connector-revision binding + fail-closed empty description) as a gate item.
3. Confirm OU rename, reparent and delete are deferred beyond the gate (gate notes say "not
   mandatory"), and whether they should eventually be in scope at all.
4. If OU delete is ever scheduled: require proof of no devices (new ChromeOS read scope) or rely on
   Google's rejection.
5. Confirm ChromeOS device OU moves move to the device epic rather than DIR-003.
6. Approve whether DIR-004.8 includes `customers.get` (new `admin.directory.customer.readonly` DWD
   grant) or only privileges/OU-path enrichments.
7. Confirm DIR-004 can close as a read-only release with all domain/role/customer writes deferred,
   and DIR-004.6-A remains a conditional non-blocking follow-up (optionally detached from the
   parent).
8. Approve re-homing the ~85 non-domain/role parity rows currently tagged DIR-004 via PAR-003.
9. Any live acceptance target (QA OUs, test domains, test admin assignments) must be approved per
   increment; this document grants no such authorization.

## Owner decisions (2026-12-19)

The owner answered the nine questions above on 2026-12-19. These decisions supersede the
recommendations where they differ.

1. **DIR-003.4 restore route:** the coordinator executes the restore of `/WGASuite-Create-QA`
   separately (outside this repository change). Clearing an OU description through the Directory
   API is documented as **unsupported** (both `""` and `null` were accepted without effect).
2. **DIR-003.5** (connector-revision binding, fail-closed empty description, optional privilege
   preflight) is **approved as a release-gate item**; it is in progress on a separate branch.
3. **OU rename, reparent and delete** (DIR-003.7–.9) are **deferred beyond the gate**. They may come
   into scope later ("maybe someday"); nothing is scheduled.
4. **If OU delete (DIR-003.9) is ever built, it must contain a built-in emptiness check**: refuse
   unless the OU is proven empty — no users, no child OUs and no devices. The device proof needs the
   ChromeOS read scope; without that proof the delete is refused, not left to Google's rejection.
5. **ChromeOS device OU moves** belong to the device epic (**DEV-001**), not DIR-003.
6. **DIR-004.8** includes only the privileges catalogue and OU-path enrichment of OU-scoped role
   assignments. **No `customers.get`** and no new DWD scope.
7. **DIR-004 may close as a read-only release.** All domain, domain-alias, role, role-assignment and
   customer writes are deferred (DIR-004.9–.12 and custom-role lifecycle stay unscheduled).
   DIR-004.6-A remains a conditional, non-blocking follow-up and must never be satisfied with a
   manufactured assignment.
8. **Re-home the non-domain/role parity rows** tagged DIR-004 to their proper epics (done in
   DIR-004.7, see below).
9. **Live acceptance targets** are approved per increment. Nothing live is authorized now; all
   DIR-004.7/.8 evidence is automated and mocked.

### Updated increment list

| Increment | Status after the decisions |
| --- | --- |
| DIR-003.4 | Closed 2026-12-19. Clearing an OU description is unsupported by Google (API and Admin Console both ignore an empty value; non-empty edits apply). Owner accepted the non-empty description `WGASuite DIR-003.4 live acceptance` as the QA OU baseline. |
| DIR-003.5 | Gate item, in progress (separate branch). |
| DIR-003.6 | Implemented 2026-12-19; live read-only acceptance the same day: user/OU counts for `/` (2 direct, 2 subtree, 3 child OUs) and `/WGASuite-Create-QA` (0/0/0) matched the Admin Console user list. OU-scoped admin coverage (none; 2 customer-wide assignments) not independently cross-checked. Follow-up done the same day: admin-coverage change in the user OU move preview (mock-tested; not bound into the confirmation; never blocks the move). |
| DIR-003.7 rename / DIR-003.8 reparent | Deferred beyond the gate; maybe later. |
| DIR-003.9 delete | Deferred beyond the gate; if built, mandatory emptiness proof (users, child OUs, devices via ChromeOS read scope) or refusal. |
| ChromeOS device OU moves / device counts | Moved to DEV-001. |
| DIR-004.7 | Done (this reconciliation). |
| DIR-004.8 | Privileges catalogue + OU-path rendering only; no `customers.get`. Implemented and mock-tested (see `docs/DIR-0048_RECOVERY.md`); live read-only acceptance pending per-increment approval. |
| DIR-004.6-A | Conditional, non-blocking follow-up. |
| DIR-004.9–.12, custom roles, customer update | Deferred; DIR-004 closes as a read-only release. |

## DIR-004.7 reconciliation

### DIR-004 delivered scope (read-only release)

| Increment | Result |
| --- | --- |
| DIR-004.1 | Domains and domain aliases inventory — implemented, live verified. |
| DIR-004.2 | Domain / domain-alias detail — implemented, live verified. |
| DIR-004.3 | Roles and direct role assignments inventory — implemented, live verified. |
| DIR-004.4 | Role and assignment detail — implemented, live verified. |
| DIR-004.5 | Assignment principal resolution — implemented, live verified. |
| DIR-004.6 | Per-user direct and indirect assignments — direct and empty-indirect live verified; non-empty group-derived mock-only (owner-approved partial acceptance). |
| DIR-004.6-A | Conditional, non-blocking; open. |
| DIR-004.7 | This reconciliation and parity re-homing. |
| DIR-004.8 | Privileges catalogue and OU-path rendering (read-only, existing scopes) — implemented, mock-tested; live acceptance pending. |

Deferred (not part of the DIR-004 release): domain/alias add and removal, primary-domain change,
customer profile read/update, role-assignment grant/revoke, custom-role lifecycle, super-admin
promotion, effective-permission calculation and bulk operations.

### Parity re-homing

77 of the 101 parity rows tagged DIR-004 were not domain, role, privilege or tenant/customer
capabilities. Only their `roadmap` assignment (epic, release and task link of the target epic) was
changed; status, parity, evidence and verification were left untouched (all 77 rows were and remain
`missing`). Rationale follows the PAR-003 approach: a capability belongs to the epic that owns the
administered object, not to the epic that happened to host the Directory API family.

| Target epic | Rows | Objects |
| --- | ---: | --- |
| DIR-001 (users) | 40 | generic `aliases` (5; owner of the alias lifecycle, user aliases already in DIR-001), `addresses`, `noinfo` (`whatis`), `asps` (3), `verification_codes` (5), `tokens` (3), `schemas` (5, custom user attributes), `users.photos` (3), `suspended`, `userlist`, `count`, `waitformailbox`, `popimap` (deprovision), `gsuseroffboarding`, `gsusercache`, `userinvitation` (3), `userinvitations`, `isinvitable`, `profile` (2) |
| SVC-001 (other services) | 18 | Looker/Data Studio assets and permissions (10), Keep notes (`note` 3, `noteacl` 2, `noteattachments`, `notes`), `businessprofileaccounts` |
| DEV-001 (devices) | 13 | `chromeosdevices` (4), `mobiledevices` (3), Chrome-managed `printers` (5), `printermodels` |
| CAL-001 (calendar) | 4 | `gsresource` (calendar resources) |
| DIR-002 (groups) | 1 | `grouptree` |
| DIR-003 (OUs) | 1 | `orgtree` |

Remaining in DIR-004 (24 rows): `domains` (5), `domain_aliases` (4), `roles` (5),
`role_assignments` (4), `privileges` (1), `customers` (2), `customerid`, `instance` and
`gcporgid` (tenant context). The roadmap release split changed from 139/570 to 104 (v0.3 Directory
& Identity) / 605 (later). The catalog still holds 709 rows and the validator passes.

### Documentation reconciled

- `AGENTS.md` no longer states that real Google Admin SDK integration is absent (discrepancy 2).
- `docs/ROADMAP.md` lists the delivered OU and domain/role reads and moves the deferred OU
  rename/reparent/delete and domain/role writes to explicit deferred themes (discrepancy 3).
- Discrepancies 1 and 4 (OU write paths, `directory.orgunits.update` row and
  `docs/MUTATION_SAFETY.md`) are handled by DIR-003.5 on its own branch.
- Discrepancy 6: no Google support case is recorded; decision 1 replaces that path.

## Authoritative references

- Google Directory API [orgunits](https://developers.google.com/workspace/admin/directory/reference/rest/v1/orgunits) and [OU guide](https://developers.google.com/workspace/admin/directory/v1/guides/manage-org-units)
- Google [domains](https://developers.google.com/workspace/admin/directory/reference/rest/v1/domains), [domainAliases](https://developers.google.com/workspace/admin/directory/reference/rest/v1/domainAliases)
- Google [roles](https://developers.google.com/workspace/admin/directory/reference/rest/v1/roles), [roleAssignments](https://developers.google.com/workspace/admin/directory/reference/rest/v1/roleAssignments), [privileges](https://developers.google.com/workspace/admin/directory/reference/rest/v1/privileges), [role guide](https://developers.google.com/workspace/admin/directory/v1/guides/manage-roles)
- Google [customers](https://developers.google.com/workspace/admin/directory/reference/rest/v1/customers), [chromeosdevices](https://developers.google.com/workspace/admin/directory/reference/rest/v1/chromeosdevices), [Directory OAuth scopes](https://developers.google.com/workspace/admin/directory/v1/guides/authorizing)
- WGASuite `docs/DIR-001_USER_ADMINISTRATION_INVENTORY.md`, `docs/MUTATION_SAFETY.md`,
  `docs/GOOGLE_WORKSPACE_CONNECTOR.md`, `docs/PROJECT_LOG.md`, `docs/parity/capabilities.yaml`
- Google API facts above (patch semantics for name/parent, delete preconditions, privilege names)
  were not re-fetched for this audit and should be re-confirmed in PAR-003 before implementation.
