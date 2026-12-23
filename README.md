# WGASuite

**Open-source administration and security for Google Workspace.**

WGASuite is an open-source web platform for Google Workspace administration, security checks,
assessments, and operational workflows. It aims to make common administration and security tasks
more approachable through a web interface instead of requiring every workflow to be performed in
an admin console or custom script.

> **Project status:** early development / pre-release. The current repository provides a working
> local foundation, service-account authentication/client infrastructure, a real read-only
> Google Workspace connection test, paginated user directory, exact user and alias lookup,
> read-only domains and domain aliases,
> Organizational Units hierarchy with guarded creation, description editing and single-user OU
> moves, verified user-to-group
> context, and guarded Gmail
> mailbox delegation and Google Groups
> direct-membership management. This remains
> pre-production software.

WGASuite is an independent open-source project and is not affiliated with or endorsed by Google.

## Overview

Google Workspace teams often combine the Google Admin console, API scripts and command-line tools
to operate their environments. WGASuite is exploring a focused web-based layer for those
workflows, with customer scoping, security assessment data and auditable operational context in one
application.

The default interface now focuses on working customer context, connection management, exact
Directory user browsing and exact user/alias lookup, guarded Gmail delegate changes, and
customer-scoped Google Groups membership administration. The earlier assessment workflow and mock Google Workspace security
checks remain in the codebase for future evidence-backed work, but are hidden from standard
navigation. WGASuite must not yet be treated as a production Google Workspace management platform.

## Current capabilities

Implemented today:

- local development authentication with signed bearer tokens and environment-configured
  credentials;
- platform roles and customer memberships;
- customer and organization context with backend-enforced customer data scoping;
- assessments, assets, findings and DREAD risk scoring;
- assessment reports suitable for browser printing or saving as PDF;
- support-access audit events for selected customer, connector, scan and report reads;
- a read-only Platform Admin overview for platform administrators and support roles;
- Google Workspace connector configuration metadata and status overview;
- a Workspace tenant dashboard with independent lifecycle, connection-health, and immutable
  Google customer identity-verification states;
- a resumable, tenant-scoped Workspace onboarding flow with quick and guided paths, staged
  credentials, backend-owned capability scopes, read-only identity verification, and explicit
  activation or cancellation;
- revision-bound, on-demand connection diagnostics for five bounded Directory read capabilities,
  with distinct verified, failed, stale, untested and unsupported states, safe remediation guidance,
  and no automatic Google requests on dashboard load;
- customer-admin-only staged credential rotation, delegated-administrator change, and active
  connection repair with immutable-tenant verification, capability comparison, atomic promotion,
  and recoverable ownership-aware managed-secret cleanup;
- customer-admin-only disable, verified resume, local disconnect and staged reconnect, plus
  platform-admin permanent local connector or connector-and-Organization removal with short-lived
  impact plans, reauthentication, approvals, historical ownership anchors, durable receipts and
  controlled immutable-identity re-registration;
- a tenant-scoped file credential provider plus reusable service-account Domain-Wide Delegation
  and explicitly scoped Google API client factories;
- a real, organization-scoped Admin SDK Directory API connection test with persisted status and
  sanitized audit/error reporting;
- exact, read-only Google Directory user lookup by primary email or user alias, with tenant-scoped
  authorization and safe account details;
- read-only, customer-scoped Directory user listing with server-side search and filters, supported
  sorting, opaque-token pagination, and selection into the exact user detail workflow;
- guarded practical work-profile updates and primary-email rename as separate immutable-ID user
  workflows, with authoritative repeated-array preservation, protected-account checks, typed
  confirmation for rename, no-retry writes and read-only ambiguous-outcome reconciliation;
- read-only, customer-scoped domain and domain-alias inventory with primary/secondary/alias
  classification, verification metadata and duplicate-safe alias reconciliation;
- read-only Google Workspace license inventory (LIC-001.1): on-demand per-product/SKU assignment
  counts for a bounded, documented catalogue and per-user license lookup through the Enterprise
  License Manager API, with not-available and incomplete-over-budget states (mock-tested only;
  requires the `apps.licensing` DWD grant, which has no read-only variant);
- guarded single-user license assign, reassign within a product and remove (LIC-001.2) for
  reviewed per-user SKUs: customer-administrator scope, five-minute digest-only confirmation bound
  to tenant, connector revision, session, target and the user's current assignments, SKU-bound
  reauthentication plus typed confirmation for remove/reassign, exactly one no-retry
  `licenseAssignments` insert/patch/delete and read-only reconciliation of unknown outcomes
  (mock-tested only; no live license write performed);
- read-only user security panel (DIR-001.4) for one verified user: 2-Step Verification
  enrollment/enforcement, connected OAuth apps with their scopes, app-specific passwords and the
  number of available backup verification codes (never the code values), with a per-section
  "scope missing"/unavailable state (mock-tested only; requires the
  `admin.directory.user.security` DWD grant, which has no read-only variant);
- guarded revoke of one connected OAuth app and delete of one app-specific password for one
  verified user (DIR-001.5): reauthentication, preview with a state fingerprint, typed
  confirmation, exactly one no-retry `tokens.delete`/`asps.delete` and read-only reconciliation of
  unknown outcomes; administrator targets need the platform administrator role (mock-tested only);
- read-only, customer-scoped Organizational Units hierarchy and identifier-based details, with
  fail-closed parent/cycle validation and no persisted Directory data;
- on-demand, read-only OU occupancy for one selected unit (direct and subtree user counts with an
  explicit incomplete-over-budget state, child counts and OU-scoped admin assignments on the unit and
  its ancestors) using only existing read-only scopes (DIR-003.6, mock-tested; counts only);
- guarded, single-user Organizational Unit moves between verified existing units, with immutable
  user IDs, one-time confirmation, no-retry writes and read-only ambiguous-outcome reconciliation;
- guarded Organizational Unit creation and description-only editing for ordinary units, with
  immutable parent/target IDs, stale-state protection, one-time confirmation, no-retry writes and
  read-only ambiguous-outcome reconciliation;
- bounded, read-only reverse group membership pages for a canonical user, with current-customer
  ownership and direct MEMBER/MANAGER/OWNER role verification;
- Gmail mailbox delegate listing plus explicit-preview, one-time-confirmation create/remove
  operations for authorized administrators, with owner impersonation and structured auditing;
- customer-ID-scoped Google Groups search/details, direct-member pagination, and confirmed add or
  remove operations for existing internal users, with read-only reconciliation after ambiguous
  writes;
- guarded single-membership role changes between MEMBER, MANAGER and OWNER for direct internal
  users (mocked acceptance only), with session-bound reauthentication and typed confirmation for
  ownership changes and last-owner protection;
- customer-admin-only Google Workspace user suspension and safe reactivation of verified
  administrator-suspended accounts, with protected-admin checks, one-time confirmation and
  read-only reconciliation after ambiguous writes;
- a catalog of Google Workspace security checks;
- mock scan runs, generated demo findings and recent scan-run history.

The assessment and mock-scan capabilities above are preserved development foundations. They are
not shown in the standard administration interface and must not be interpreted as live Workspace
security evidence.

Mock/demo-only today:

- Google Workspace scans use fictitious local data;
- all check-catalog entries have `mock_only` status;
- generated findings demonstrate the assessment and DREAD reporting flow only.

The standard navigation contains Dashboard, Customer Context, Organizations, Google Workspace and,
for authorized platform roles, Platform Admin. A development-only demonstration flag can expose the
preserved assessment screens locally; it is disabled by default and ignored by production builds.

Not implemented today:

- unrestricted or bulk Google Workspace user updates, deleted-user recovery, bulk export, group
  creation/deletion, bulk group role changes, Gmail message access or broader Gmail settings
  administration;
- OAuth admin-consent authentication or external cloud secret-manager integrations;
- production identity management, SSO, account recovery or hardened session management;
- unrestricted user/group administration, ChromeOS/device administration, Organizational Unit
  rename/reparent/delete and device movement, bulk OU administration, or license administration;
- a complete production deployment and operations model.

## Google Workspace status

The Workspace tenant dashboard supports customer-admin-only local disable, read-only verified
resume, local disconnect, and staged verified reconnect. Platform administrators can permanently
remove a disconnected local connector or, with a separate confirmation, its live Organization
while preserving Customer-scoped business history, audit provenance and immutable identity
reservation. These operations never delete Google Workspace resources or automatically revoke
Google Cloud keys or Domain-Wide Delegation. Backup reconciliation and Google-side revocation
remain explicit operator responsibilities.

WGASuite provides a five-step connection wizard and can perform a real connection test through
`admin.directory_v1.users.get` for the
configured delegated administrator, using only the
`https://www.googleapis.com/auth/admin.directory.user.readonly` scope. The result and timestamp are
persisted, while the returned Google profile is discarded. Connector records store only non-secret
metadata and safe service-account identifiers; service-account JSON is stored only in a protected,
backend-only credential volume (or an operator-provisioned read-only file), never the database or
API. Credential upload is customer-admin-only.

Authorized administrators can also perform an exact `users.get` lookup using either a primary
email address or user alias. The result shows the canonical user, aliases, account state,
organizational unit, mailbox-setup state and an allowlisted practical work profile when Google
supplies them. Personal/recovery contacts and custom schemas are not requested; restricted,
unsupported and unconfigured values are labeled explicitly. Profiles are not persisted, searched
addresses and profile values are not written to lookup audit metadata, and Group aliases are
intentionally outside this MVP. The same existing read-only Directory scope is used. After lookup,
administrators can load the selected user's Gmail delegates. Gmail calls impersonate the
canonical mailbox owner—not the connector administrator—and use `gmail.settings.basic` for
listing or `gmail.settings.sharing` for create/delete. Writes require a server-issued,
short-lived, single-use confirmation after canonical owner/delegate revalidation. If Google does
not return a reliable mutation response, WGASuite never resubmits the write: it can only reconcile
the current state through bounded, read-only delegate-list calls. The mock scanner remains entirely
local and fictional.

The **User Directory** uses `users.list(customer=<verified customerId>)`, `projection=basic`, and
`viewType=admin_view` with the same read-only Directory scope. It supports Google-backed search,
account/admin/archive and organizational-unit filters, email/given/family-name ordering, page sizes
of 25, 50 or 100, and opaque next-page tokens. Results can include users from every verified domain
in the customer and are not persisted. Google does not provide a total result count, and page
tokens may expire. Selecting a result opens the existing exact lookup rather than expanding the
list response or granting any write capability. The unified detail also lists bounded pages of
verified direct group memberships and can open a selected group in the existing Groups tool.

Customer administrators can also prepare one guarded standard-user creation from the User
Directory. WGASuite accepts only a verified primary or secondary tenant domain and an existing,
eligible Organizational Unit, checks current users, aliases and recently deleted accounts, and
requires the configured delegated subject to be a super administrator. The initial password is
generated and held only in browser memory, is sent once at confirmation, and is never persisted or
logged. Confirmation sends one `users.insert` with automatic retries disabled and requires a
password change at first sign-in. Tenant policy may still assign licenses, services or billing.
Guest accounts, bulk/CSV creation, aliases, licenses and recovery data remain unsupported. This
workflow is implemented and mock-tested but is not yet independently verified against a live
Google tenant.

Customer administrators can manage one existing standard user's editable aliases from User
Detail. WGASuite reconciles `users.aliases.list` with the immutable-ID user record, separates
Google-managed non-editable aliases, and offers only verified primary or secondary tenant domains.
Add/remove actions use short-lived single-use confirmations, coordinate address claims with user
creation and primary-email rename, submit exactly one no-retry Google alias write, and use only
read-only reconciliation for ambiguous outcomes. Primary/non-editable aliases, guest and privileged
accounts, collisions, deleted-user addresses and quota overflow fail closed. This workflow is
implemented and mock-tested; no live Google alias mutation is claimed.

Customer administrators can also add or remove one editable alias on an existing Google Group
from Group Detail (DIR-002.1). The group is resolved by immutable ID inside the verified customer,
`groups.aliases.list` is reconciled with the group record, and adds are limited to verified primary
or secondary domains after user, group, deleted-user, quota and pending-claim collision checks.
Each change uses a five-minute single-use confirmation bound to the actor's session, tenant,
connector revision, group and alias state, submits exactly one no-retry write with the
`admin.directory.group` scope, and reconciles ambiguous outcomes read-only. This workflow is
implemented and mock-tested; no live Google group-alias mutation is claimed.

Customer administrators can delete one group from Group Detail (DIR-002.3). A read-only check
shows direct members, owners, aliases (deleted with the group), administrator role assignments
held by the group and the groups it belongs to. A group that holds any administrator role
assignment, a dynamic/special group, a group with an unresolved WGASuite change, or any check
that cannot be verified is refused. Deleting requires password reauthentication and the typed
`DELETE GROUP <address>`; all evidence is re-read under a lock right before exactly one no-retry
`groups.delete`. Ambiguous outcomes are reconciled read-only. WGASuite cannot restore a deleted
group. This workflow is implemented and mock-tested; no live Google group delete is claimed.

The **Organizational Units** tool verifies the immutable Google customer ID through the configured
delegated administrator, then calls `orgunits.list` with `type=allIncludingParent` and the
least-privilege `admin.directory.orgunit.readonly` scope. It normalizes unordered results into a
stable expandable hierarchy, rejects duplicate, orphaned or cyclic structures, and exposes a
separate identifier-only `orgunits.get` endpoint. OU data is never persisted or cached between
customers. Guarded single-user movement, child-OU creation and description-only editing are
available to customer administrators through separately confirmed write flows. The root and
Workspace Guests subtree are protected from description edits. Rename, reparent, delete, device
movement and bulk/CSV OU administration remain unavailable. Write flows use the separately
authorized `admin.directory.orgunit` scope; the connection test and hierarchy reads remain
read-only and do not prove write access.

Reverse membership discovery calls `groups.list(userKey=<immutable user ID>)`. Because Google does
not permit `userKey` and `customer` together, every candidate is separately matched by ID and
primary email through an exact `groups.list(customer=<verified customerId>)` query before
`members.get` establishes a direct role. External candidates and indirect-only memberships are
omitted with page-level counts. Pages are limited to 10 or 25 candidates and at most 50 ownership
and membership verification calls; no tenant-wide scan, membership cache or shadow directory is
created. The response remains explicit about verification and preserves Google's opaque
continuation token, including when filtering leaves an empty page. This path uses only the existing
user and group read-only scopes and never invokes a group mutation.

The **Groups** tool searches with `groups.list(customer=<verified customerId>)`, so secondary-domain
groups remain in tenant scope without relying on email suffixes. It shows group details and direct
members only. Existing internal users may be added as `MEMBER`; direct internal non-owner members
may be removed after a server-issued, one-time confirmation, and a direct internal user's role can
be changed between MEMBER, MANAGER and OWNER through a separate guarded workflow. Nested,
external, customer-wide, dynamic and other unsupported memberships remain visible but read-only;
owner memberships cannot be removed. Read and write
clients use separate `admin.directory.group.readonly` and `admin.directory.group.member` scopes.
Ambiguous writes are never replayed and can only be checked with bounded direct-member reads.

The central user detail also allows customer administrators to suspend an eligible standard user
or reactivate a user only when Google reports an administrator-controlled suspension. Super and
delegated administrators, the configured DWD administrator, the identifiable acting administrator,
archived/deleted accounts, configured service identities and unknown or Google-enforced suspension
reasons are blocked server-side. Preview creates an actor/customer/organization/connector/user/
action/state-bound five-minute confirmation whose token is stored only as a digest. Confirmation
revalidates the current account and sends one `users.update` request by immutable Google user ID
with only `{"suspended": true}` or `{"suspended": false}` and `num_retries=0`. Ambiguous responses
are never replayed; bounded `users.get` calls using the read-only scope can verify only the current
state. This capability requires separately authorizing
`https://www.googleapis.com/auth/admin.directory.user`; the existing read-only connection test does
not verify write permission. Suspension restricts service access without deleting data and license
charges may continue. Reactivation is not deleted-user recovery.

User Detail also provides two separate, customer-admin-only user update workflows. Practical
profile editing is limited to names, primary work organization/title/department/location, one
manager relation, work telephone numbers and additional work emails. The server transiently reads
and merges complete Google arrays so hidden personal and unrelated entries are preserved but never
returned, stored or audited. Primary-email rename uses the immutable user ID, verified tenant
domains, collision checks and exact typed confirmation. Both use digest-only single-use previews,
one `users.update(...).execute(num_retries=0)` call and bounded read-only reconciliation. Google
normally retains the old address as an alias and propagation may take up to 10 minutes. Automated
tests mock these writes; no live profile or rename operation is claimed.

User Detail also includes two guarded password-administration workflows for eligible standard
users: reset a Google password with an optional next-login change requirement, or change only
`changePasswordAtNextLogin`. Both require recent server-verified WGASuite reauthentication,
operation-specific delegated-administrator privileges, a short-lived single-use preview and one
`users.update(...).execute(num_retries=0)` submission. Password material exists only in the
execution request and is never placed in previews, confirmations, audit records or reconciliation.
If a reset response is ambiguous, WGASuite keeps the outcome **unknown** because Directory reads
cannot verify a password value; it never retries or signs in as the target user. These writes are
implemented and mock-tested only—no live password change is claimed. See
[Password lifecycle](docs/GOOGLE_WORKSPACE_PASSWORD_LIFECYCLE.md).

The **Deleted users** page (GW-006.3) is a read-only inventory of recently deleted Directory
users from `users.list(customer=<verified customerId>, showDeleted=true)` with the read-only user
scope. It shows the last primary address, last Organizational Unit, deletion time and an
*estimated* end of Google's documented 20-day restore window; Google remains authoritative for
restore eligibility. Listing is customer-administrator only, tenant-bound, not persisted and audited
with counts only. It is mock-tested; no live acceptance is claimed.

User Detail also has a separate **Delete user** danger workflow (GW-006.3) for one eligible
standard user. Super/delegated administrators and any administrator-role holder, the delegated
admin subject, the acting WGASuite administrator, the connector service identity, guests and
archived users are never deletable. Deletion requires recent WGASuite reauthentication bound to the
exact session, tenant, connector revision and target, verified `USERS_DELETE` delegated privileges,
a fixed reason, an explicit acknowledgement that data transfer/export is the operator's
responsibility (WGASuite transfers nothing), a typed `DELETE <address>` confirmation and one
`users.delete(...).execute(num_retries=0)` request. Ambiguous results remain **unknown** and are
only observed through bounded read-only reconciliation. Implemented and mock-tested only—no live
deletion is claimed. Reconciliation is conclusive (no longer active → reconciled, still active →
failed), and a platform administrator can close an unresolved delete, restore or password change
by its correlation ID with a read-only observation and no retry. See
[GW-006.3 recovery checkpoint](docs/GW-006.3_RECOVERY.md).

Each eligible row on **Deleted users** has a separate **Restore** danger workflow (GW-006.3). It
requires the highest WGASuite role (`platform_admin`); customer administrators see the inventory
with an explanation instead of the action. Google-side, only a delegated admin subject that Google
reports as a super administrator (user record *and* customer-scoped super-admin role) can restore.
The deleted account is resolved by immutable ID, must be within the estimated restore window and
must not be the admin subject, the acting WGASuite administrator or the connector service identity.
Former administrators (and accounts whose admin flags Google does not report) can be restored, with
an explicit warning that administrator privileges can return with the account. Its last
address must be unused in Google (no user, user alias, group or group alias) and unclaimed by
pending WGASuite changes, and the target
Organizational Unit is chosen from the verified OU list (Workspace Guests excluded) and re-read by
ID. Restore uses its own reauthentication grant, a fixed reason, an acknowledgement that a restore
returns the account but not necessarily all data, licenses or memberships, a typed
`RESTORE <address>` confirmation and exactly one `users.undelete(...).execute(num_retries=0)`.
Success is worded as Google *accepting* the restore request; WGASuite never claims data was fully
restored. Implemented and mock-tested only—no live restore is claimed.

The **Domains** tool uses the independently verified immutable Google customer ID for
`domains.list`, `domainAliases.list`, `domains.get` and `domainAliases.get` with only the
`admin.directory.domain.readonly` scope. It keeps primary, secondary and alias records distinct,
reconciles aliases that Google returns through both resources, and fails closed on conflicting or
orphaned relationships. Operators can select an inventory row to inspect authoritative individual
metadata and domain-to-alias relationships. Domain data is displayed read-only and is not
persisted. Domain and alias creation, update, deletion and bulk export are not implemented.

The **Admin roles** tool uses `roles.list`, `roles.get`, direct `roleAssignments.list`, and
`roleAssignments.get` results for the
independently verified immutable customer ID with only the
`admin.directory.rolemanagement.readonly` scope. It paginates both resources with bounded
budgets, disables automatic retries, and never substitutes `my_customer`. The interface shows
system, custom and super-administrator roles, safe privilege summaries, opaque assignee types and
IDs, customer/OU scope, conditions, and expiration metadata returned by Google. Individual detail
reads use immutable numeric resource IDs and remain tenant-scoped. On demand, a direct assignment's
authoritative `USER` or `GROUP` type can be resolved with the existing user/group read-only scopes.
User results must match both immutable ID and customer; group results must match the immutable ID
and a customer-scoped group inventory. If Google omits the type, bounded complete customer-scoped
user and group ID inventories must establish one unique match before detail lookup; conflicts,
unsupported identities, and unavailable lookups remain explicit instead of being guessed. The tool
also offers an on-demand view for one already verified user. That request uses the immutable user
ID with `includeIndirectRoleAssignments=true`, continues through empty pages with continuation
tokens, and distinguishes exact direct matches from independently verified group principals and
unknown provenance. It displays Google-reported indirect records without reconstructing membership
paths or claiming to calculate effective administrator permissions. OU-scoped assignments show the
Organizational Unit path, resolved through one read-only `orgunits.list` per request with the
existing `admin.directory.orgunit.readonly` scope; unmatched IDs stay visible as "Unknown OU (id)"
and a failed OU lookup is shown as unavailable rather than hiding the assignment. An on-demand
privilege catalogue (`privileges.list`, same read-only role-management scope) shows readable
service names and which privileges can be OU-scoped. These DIR-004.8 enrichments are mock-tested
only. No role or assignment mutation is implemented.

The **Licenses** tool (LIC-001.1) reads Google's Enterprise License Manager API with only the
`https://www.googleapis.com/auth/apps.licensing` scope, isolated in its own scope set. Google offers
no read-only licensing scope, so WGASuite enforces read-only use in code: it only calls
`licenseAssignments.listForProduct` (tenant summary, aggregate counts only) and
`licenseAssignments.get` (one verified user, by immutable ID, sent as batch requests), without
retries, with bounded page, request and time budgets and an explicit incomplete state. Products the tenant does not have are
shown as not available; a missing DWD grant is shown as a scope message. Nothing is persisted.
Guarded single-user license assignment, reassignment within one product and removal (LIC-001.2)
use a separate, customer-administrator-gated write client and the mutation-safety kernel: one
`licenseAssignments.insert`, `patch` or `delete` per confirmation, `num_retries=0`, and only for
reviewed per-user SKUs. Remove and reassign also need SKU-bound WGASuite reauthentication and a
typed confirmation. Bulk, CSV, selectors and SKU synchronization are not implemented. See
[LIC-001 licensing](docs/LIC-001_LICENSING.md). License reads were live read-only verified on 2026-12-19; the write flows are mock-tested only.

The **Security** section of the exact user detail (DIR-001.4) is loaded on demand by a customer
administrator. 2-Step Verification state comes from the existing read-only `users.get`. Connected
apps (`tokens.list`), app-specific passwords (`asps.list`) and backup verification codes
(`verificationCodes.list`) need `https://www.googleapis.com/auth/admin.directory.user.security`,
isolated in its own scope set and client factory (`for_user_security_reads`). Google offers no
read-only variant, so WGASuite enforces read-only use in code: only the three `list` methods are
called, as one Directory batch without retries, with explicit field masks. Backup codes are
requested with `fields=items(kind)` and only counted: code values are never returned, logged or
audited. Without the grant each of those three sections shows a scope message while 2SV still
loads. Each connected app row has a **Revoke** action and each app password row a **Delete**
action (DIR-001.5): a separate guarded flow through its own write factory that removes exactly one
item and refreshes the panel; revoking does not block the app (see
[DIR-001.5 recovery](docs/DIR-0015_RECOVERY.md)). Generating/invalidating backup codes, sign-out
and turning off 2SV are not implemented.

The **Offboarding** page guides a customer administrator through seven steps for one user: mailbox
delegates, suspension, connected apps, app passwords, group memberships, organizational unit and
licenses. Every change uses the existing guarded flow for that single item; there is no bulk action
and no new scope. A step counts as done only after a complete, fresh read. The page can print a
report, which is not stored. It does not transfer data, forward mail or remove administrator roles.
Mock-tested only; no live offboarding is claimed. See
[Offboarding assistant](docs/OFFBOARDING_ASSISTANT.md).

See [Google Workspace connector](docs/GOOGLE_WORKSPACE_CONNECTOR.md) for setup, scope,
security and live-verification instructions, and [mutation safety](docs/MUTATION_SAFETY.md) for the
shared confirmation, single-execution, outcome and audit contract. Gmail delegation cannot read or
modify messages, and Groups management can delete only one group at a time through the guarded
DIR-002.3 flow; it cannot rename group addresses, change group settings or perform bulk operations.

After a successful connection, the Google Workspace page shows a compact persisted connection
status and provides dedicated **Users & aliases**, **Groups**, **Domains**, **Admin roles**, and
**Organizational Units** routes. The users area opens on
the paginated Directory and retains a separate exact lookup view. Select **Manage
connection** to reopen the existing five-step wizard. Unconfigured organizations show the wizard
prominently, while failed connectors show their persisted sanitized failure and an inspection
action. The page never tests Google automatically on load.

## Screenshots

Screenshots have not been added yet. When representative UI captures are available, place them in
`docs/screenshots/` and reference them here. Do not use screenshots containing real tenant names,
email addresses, credentials or customer data.

## Architecture

- React 18 and TypeScript frontend built with Vite 6
- FastAPI backend on Python 3.12
- SQLAlchemy data access and Pydantic request/response models
- PostgreSQL 16 for local persistent storage
- Alembic migration chain
- REST API with development bearer-token authentication
- Docker Compose local environment
- GitLab CI and GitHub Actions checks

The backend currently keeps assessment and administration foundations in one API. PostgreSQL names
such as the default development database/user `dread` and DREAD schema fields are retained for
backwards compatibility; they do not represent the WGASuite product name.

## Requirements

Recommended local setup:

- Docker Engine with Docker Compose
- GNU Make
- Node.js 22 and npm for host-side frontend checks
- Python 3.12 for host-side backend checks

The Docker workflow is the simplest way to run the full stack.

## Quick start

Clone the repository and create local configuration:

```sh
git clone YOUR_REPOSITORY_URL wgasuite
cd wgasuite
cp .env.example .env
```

Edit `.env` and replace every `replace-with-...` placeholder. Choose unique local values for the
database password, signing key and development-admin password. Never commit `.env`.

Check the local tools and start the stack:

```sh
make check-env
make docker-up
make db-upgrade
```

`make db-upgrade` applies the migration chain and then explicitly creates or updates the local
development administrator from `DEVELOPMENT_ADMIN_EMAIL` and `DEVELOPMENT_ADMIN_PASSWORD`. This
credential operation does not run during ordinary API startup.

Open:

- frontend: <http://localhost:5173>
- API health: <http://localhost:8000/health>
- API documentation: <http://localhost:8000/docs>

Optionally verify the running API:

```sh
make smoke-api
```

The smoke target creates a uniquely named, temporary PostgreSQL and backend Compose project. Its
database has no host port, its backend uses a random loopback port, and neither local Google
credential directory nor the managed credential volume is mounted. Synthetic rows exist only in
that disposable database, which is removed on success, failure or interruption. The normal
WGASuite stack remains running and unchanged.

Stop the local stack with:

```sh
make docker-down
```

## Configuration

`.env.example` contains placeholders and non-secret local defaults only.

| Variable | Required | Purpose |
| --- | --- | --- |
| `APP_NAME` | No | API title; defaults to `WGASuite API` in the example. |
| `ENVIRONMENT` | No | Runtime environment label. |
| `POSTGRES_DB` | Yes for Compose | Local database name; `dread` is retained for compatibility. |
| `POSTGRES_USER` | Yes for Compose | Local database user; `dread` is retained for compatibility. |
| `POSTGRES_PASSWORD` | Yes | Unique database password; Docker Compose fails closed if absent. |
| `AUTH_SECRET_KEY` | Yes | Signing key of at least 32 characters; replace the placeholder. |
| `AUTH_TOKEN_EXPIRES_MINUTES` | No | Development bearer-token lifetime. |
| `DEVELOPMENT_ADMIN_EMAIL` | Yes for local login | Explicit local development administrator email. |
| `DEVELOPMENT_ADMIN_PASSWORD` | Yes for local login | Explicit local development password; no default is provided. |
| `BACKEND_CORS_ORIGINS` | No | Comma-separated allowed frontend origins. |
| `VITE_API_BASE_URL` | No | API base URL used by the frontend. |
| `VITE_ENABLE_DEMO_FEATURES` | No | Development-only opt-in for preserved mock assessment screens; defaults to `false` and is ignored by production builds. |
| `GOOGLE_WORKSPACE_CONNECTOR_ENABLED` | No | Reserved connector rollout setting. |
| `GOOGLE_WORKSPACE_CREDENTIALS_DIRECTORY` | No | Read-only root for organization-partitioned service-account files. |
| `GOOGLE_WORKSPACE_MANAGED_CREDENTIALS_DIRECTORY` | No | Backend-only persistent root for wizard-uploaded credentials. |
| `GOOGLE_WORKSPACE_CREDENTIAL_MAX_BYTES` | No | Maximum JSON credential upload size; defaults to 65536 bytes. |
| `GOOGLE_WORKSPACE_REQUEST_TIMEOUT_SECONDS` | No | Bounded Google HTTP timeout; defaults to 20 seconds and must be at most 60. |

Outside Docker Compose, `DATABASE_URL` can be supplied as an explicit alternative to the three
`POSTGRES_*` connection values. Do not duplicate a password in both forms unless a separate runtime
requires it.

## Development

Create the backend development environment once:

```sh
python3 -m venv backend/.venv
backend/.venv/bin/pip install -r backend/requirements-dev.txt \
  -c backend/requirements-dev.lock
```

`requirements.txt` and `requirements-dev.txt` express direct dependency intent. Their corresponding
`.lock` constraints pin the tested Python 3.12 resolution used by Docker, CI and local development.
See [CONTRIBUTING.md](CONTRIBUTING.md#backend-dependency-locks) for regeneration instructions.

Run backend lint, tests, compile checks and whitespace validation:

```sh
make backend-checks
```

Run individual backend checks when needed:

```sh
backend/.venv/bin/ruff check backend
backend/.venv/bin/pytest backend/tests
```

Install and validate the frontend:

```sh
npm --prefix frontend ci
npm --prefix frontend audit
npm --prefix frontend audit --omit=dev
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
```

Start only the frontend development server with:

```sh
make frontend-dev
```

Apply migrations and explicitly configure the development administrator in the running stack:

```sh
make db-upgrade
```

The frontend component suite uses Vitest, jsdom and Testing Library and runs in CI.

### Read-only smoke-record inventory

Older versions of the API smoke test wrote synthetic records to the normal development database.
Inventory those legacy rows using strict, correlated smoke-script fingerprints without printing
names, IDs, domains, emails or credential references:

```sh
docker compose exec -T backend python -m app.maintenance.synthetic_record_inventory
```

This command sets its PostgreSQL transaction to read-only and emits aggregate counts plus
association and deletion-impact guidance. It never deletes records. See
[Synthetic data cleanup](docs/SYNTHETIC_DATA_CLEANUP.md) for the private review-plan workflow,
backup/approval requirements, guarded one-time executor, read-only reconciliation and disposable
committed-path validation. A plan alone is never deletion authorization.

## Security

- Never commit `.env`, credentials, API keys, tokens, private keys or service-account JSON.
- Development authentication is a local foundation, not production identity management.
- Production use requires stronger identity controls, secret management, rate limiting, session
  policies and deployment hardening.
- Do not include secrets, active vulnerabilities or customer data in public issues.
- See [SECURITY.md](SECURITY.md) for responsible disclosure guidance.

## Project status

WGASuite is in early development and is not production-ready. The assessment, scoping, audit,
mock-scan, Google authentication/client foundation, read-only connection test, paginated Directory,
and exact user/alias lookup can be exercised locally. Guarded Gmail and Groups writes exist, but
broader write administration and production operations remain future work.

## Roadmap

Potential future work includes:

- broader user export and other feature-specific Google API operations;
- user and group administration workflows;
- ChromeOS and device administration;
- organizational-unit and license management;
- expanded security posture checks and audit/event workflows;
- production-ready authentication, SSO and authorization administration;
- broader frontend integration and browser coverage;
- external cloud secret-manager providers and automated credential rotation;
- production deployment, backup and monitoring guidance.

Roadmap items are directional and have no committed delivery dates. See
[docs/ROADMAP.md](docs/ROADMAP.md) for the working project roadmap and
[docs/PRODUCT_STRATEGY.md](docs/PRODUCT_STRATEGY.md) for the direct-API architecture decision and
product direction. The versioned PSGSuite/GAM comparison and reproducible capability inventory are
in [docs/parity/README.md](docs/parity/README.md).

## Contributing

Contributions and focused review feedback are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for
setup, validation and pull-request expectations.

## License

WGASuite is licensed under the [Apache License 2.0](LICENSE).

## Disclaimer

WGASuite is an independent open-source project and is not affiliated with or endorsed by Google.
Google Workspace and related product names are trademarks of Google LLC.
