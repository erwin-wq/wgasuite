# Google Workspace connector

WGASuite provides a five-step wizard, a real read-only connection test, a paginated read-only
Directory, exact user lookup by primary email or user alias, and guarded Gmail mailbox delegate
management using a service account with Domain-Wide Delegation (DWD). It also provides
customer-scoped Google Groups discovery, a read-only Domains inventory, a read-only Organizational
Units tree, a read-only administrator roles inventory with on-demand per-user assignment queries,
and guarded
direct-user membership changes.
Customer administrators can also perform
guarded suspension and safe reactivation from the central user detail. The security-check catalog
remains mock-only as documented in the README.

## Wizard setup flow

Select a customer organization and open **Google Workspace**. For a connected organization, select
**Manage connection** to expand the existing wizard; unconfigured organizations show it
automatically:

1. Follow the official links to select a Google Cloud project, enable Admin SDK, create a service
   account, enable DWD, and download a JSON key. WGASuite does not automate Google Cloud.
2. Upload that JSON key (recommended) or select an operator-provisioned server-file reference.
3. In Google Admin, authorize the numeric client ID shown by the wizard with the exact read-only
   scopes shown below. Each value has a copy button.
4. Save an active delegated administrator email. It may use any domain in the Workspace tenant;
   WGASuite deliberately does not enforce the optional primary-domain suffix.
5. Explicitly click **Test connection**. Tests never run on load or while saving credentials.

The connector stores Google's immutable customer ID only after that read-only probe returns it for
the configured delegated administrator. Older connectors are shown as **legacy unverified** after
migration and cannot construct ordinary Google clients until the probe succeeds. A customer marked
inactive, or a connector in a disabled or disconnected lifecycle state, is rejected before
credential resolution. One verified Google customer ID cannot be attached to multiple connectors.

The **Workspace tenants** page is a bounded local projection of lifecycle, connection health,
identity verification, and revision-bound capability evidence. Loading it never calls Google or
resolves credentials. It omits credential references and delegated-administrator addresses, and
minimizes operational identity fields according to the viewer's role.

An authorized operator may explicitly run one bounded capability check from tenant details. The
five supported Directory checks, Gmail limitation, evidence lifecycle, health semantics, and DWD
troubleshooting contract are documented in
[`MT-002_CONNECTION_DIAGNOSTICS.md`](MT-002_CONNECTION_DIAGNOSTICS.md). A successful read check is
evidence only for its listed API method and scope; it never proves optional write access.

Active verified connections use **Workspace tenants → Replace or repair** for credential rotation,
delegated-administrator changes, and repair. The current binding stays active until an isolated
candidate proves the same immutable Google Customer ID and all previously verified required
capabilities. Promotion uses revision compare-and-swap and durable post-commit cleanup; direct
legacy sensitive edits fail with `staged_replacement_required`. See
[`MT-002_CONNECTION_REPLACEMENT.md`](MT-002_CONNECTION_REPLACEMENT.md).

### Guided tenant onboarding

Authorized administrators can open **Workspace tenants > Connect tenant** and choose a quick or
guided setup path. Progress is stored as a creator-owned, revision-guarded server-side draft, so a
browser reload does not put credential material into browser storage. Platform administrators may
create a new Customer and Organization during activation; customer administrators may onboard only
an existing Customer they administer. Existing Organizations must belong to that Customer.

The credential step stages either a managed JSON candidate in the private credential volume or an
already provisioned external-file reference. API responses expose only safe service-account email
and numeric client-ID metadata. Cancellation removes a managed candidate but never deletes an
operator-provisioned external credential. Draft expiry is intentionally disabled until the product
owner approves a retention policy; deployments may opt in with
`GOOGLE_WORKSPACE_ONBOARDING_DRAFT_EXPIRES_HOURS` while explicit cancellation remains available.

The capability manifest is owned by the backend and separates required read scopes from optional
write scopes. Activation requires only a fresh, no-retry `users.get` probe using
`admin.directory.user.readonly`. That probe verifies the delegated administrator identity and
discovers Google's immutable Customer ID; it does **not** prove any unprobed API or optional scope.
Activation creates or reuses the local Customer and Organization in one guarded database
transaction, rejects duplicate Google tenant identities, promotes the candidate with compensating
cleanup on failure, and records narrowly scoped capability evidence. It performs no Google
Workspace mutation and never changes Domain-Wide Delegation grants.

Reopening the organization restores safe configuration metadata, current status, last test time,
and any sanitized error. It never restores or reveals credential content.

## Google setup

1. Create a dedicated service account in a Google Cloud project.
2. Enable the Admin SDK API for that project.
3. Enable Domain-Wide Delegation on the service account and record its numeric OAuth client ID.
4. In Google Admin, open **Security > Access and data control > API controls > Manage Domain Wide
   Delegation**, add or edit that client ID, and authorize exactly these read-only scopes:

   ```text
   https://www.googleapis.com/auth/admin.directory.user.readonly
   https://www.googleapis.com/auth/admin.directory.domain.readonly
   https://www.googleapis.com/auth/admin.directory.orgunit.readonly
   https://www.googleapis.com/auth/admin.directory.rolemanagement.readonly
   ```

5. Choose an active delegated administrator with permission to read the requested Directory user.
6. Configure that email as `admin_subject_email` in the wizard.

For Gmail delegate management, also enable the Gmail API and add both scopes below to the same DWD
client while preserving the Directory scope:

```text
https://www.googleapis.com/auth/gmail.settings.basic
https://www.googleapis.com/auth/gmail.settings.sharing
```

The first scope is used only to list delegates. The second is used only for confirmed create and
delete calls. WGASuite does not request `mail.google.com`, `gmail.modify`, or `gmail.readonly` as
shortcuts and never modifies DWD grants automatically.

The administrator roles inventory requests only this separate Directory scope:

```text
https://www.googleapis.com/auth/admin.directory.rolemanagement.readonly
```

It uses `roles.list`, `roles.get`, unfiltered `roleAssignments.list`, and `roleAssignments.get` for
the verified immutable customer ID. Detail requests accept only immutable numeric resource IDs,
send no request body to Google, and use `num_retries=0`. Role details preserve Google's privilege
names and opaque service IDs. Assignment details preserve principal type and immutable ID, scope,
OU ID, condition, and timezone-aware expiration metadata when returned. The resulting assignments
are direct assignments only. When an operator opens an assignment, WGASuite can additionally use
the existing `admin.directory.user.readonly` or `admin.directory.group.readonly` grant according to
Google's authoritative assignee type. Users must match the immutable ID and selected customer.
Groups must match the immutable ID and also appear in the selected customer's scoped group
inventory; `groups.get` alone is not accepted as tenant-ownership proof. Service accounts and
unknown types are never inferred from identifier format. When Google omits the type, WGASuite scans
bounded, complete customer-scoped user and group ID inventories and proceeds only for one unique
match. No match remains unresolved, conflicting matches remain ambiguous, and explicit service
accounts remain unsupported because this workflow does not request IAM access. Authentication or
upstream lookup failures remain distinct from a missing identity. For one already verified user,
WGASuite can call `roleAssignments.list` with that immutable ID and
`includeIndirectRoleAssignments=true`. It continues through empty pages that carry a next-page
token, classifies an exact selected-user match as direct, and classifies another principal as
Google-reported group-derived only after tenant-safe group verification. Other records retain
unknown provenance. WGASuite does not reconstruct group membership paths or calculate effective
administrator permissions. The standard connection test does not prove access to these
operation-scoped grants.

DIR-004.8 adds two read-only enrichments without any new scope. The on-demand privilege
catalogue calls `privileges.list` for the verified customer with the same
`admin.directory.rolemanagement.readonly` grant (one call, `num_retries=0`, bounded depth and
size). OU-scoped assignments are rendered with the OU path from one `orgunits.list` per request
using the existing `admin.directory.orgunit.readonly` grant; an ID that is not in the tenant's OU
list is shown as "Unknown OU (id)" and a failed OU lookup is shown as unavailable instead of
hiding the assignment. Tenant-context failures (recovery lockdown, lifecycle block, access
denied) are never downgraded.

The read-only license inventory (LIC-001.1) needs one additional, optional grant and the
**Enterprise License Manager API** enabled in the service account's Cloud project:

```text
https://www.googleapis.com/auth/apps.licensing
```

Google has no read-only licensing scope: this grant would also allow license writes. WGASuite
isolates it in its own scope set (`LICENSING_ALLOWED_SCOPE_SETS`), builds the client through the
dedicated `for_licensing_reads` factory method and only calls `licenseAssignments.listForProduct`
and `licenseAssignments.get` with `num_retries=0`. Without the grant the license views report
`licensing_scope_not_granted`; all other features keep working. See
[LIC-001 licensing](LIC-001_LICENSING.md) for the product/SKU catalogue, budgets and the LIC-001.2
write design.

The read-only user security panel (DIR-001.4) needs one additional, optional grant for connected
apps, app passwords and backup codes:

```text
https://www.googleapis.com/auth/admin.directory.user.security
```

Add it to the connector's Domain-Wide Delegation client in the Google Admin console (Security >
Access and data control > API controls > Domain-wide delegation) next to the existing scopes.
Google has no read-only variant: this grant would also allow revoking OAuth tokens, deleting app
passwords and generating or invalidating backup codes. WGASuite isolates it in its own scope set
(`DIRECTORY_USER_SECURITY_ALLOWED_SCOPE_SETS`), builds the client through the dedicated,
customer-admin-gated `for_user_security_reads` factory method and only calls `tokens.list`,
`asps.list` and `verificationCodes.list` (one Directory batch, `num_retries=0`). Backup codes are
requested with `fields=items(kind)`, so Google does not send the code values; WGASuite only shows
how many are available. Without the grant those three sections report "scope missing"; 2-Step
Verification state (from `users.get` with the read-only user scope) and all other features keep
working.

The same grant backs the guarded single-item writes of DIR-001.5: revoking one connected app
(`tokens.delete` by client ID) and deleting one app password (`asps.delete` by code ID). They use
a separate, customer-admin-gated `for_user_security_writes` factory with the same scope set (Google
has no narrower write scope); the read factory is unchanged. No new grant is needed. Revoking a
token removes the user's existing grant only; it does not block the app. Blocking an app is an app
access control setting (Security > API controls > App access control), which WGASuite does not
change. See [DIR-001.5 recovery](DIR-0015_RECOVERY.md).

The guarded OU delete (DIR-003.7) needs one additional, optional read-only grant to prove that
an OU holds no ChromeOS devices:

```text
https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly
```

It lives in its own scope set (`CHROMEOS_DEVICE_ALLOWED_SCOPE_SETS`) and is only used through the
admin-gated `for_orgunit_delete_checks` factory for a bounded `chromeosdevices.list` of one OU
(`num_retries=0`). Without the grant the device check is reported as not verifiable and OU deletes
stay blocked; all other features keep working. The delete itself uses the existing
`admin.directory.orgunit` grant via `for_orgunit_delete`. See
[DIR-003.7 recovery](DIR-0037_RECOVERY.md).

For Google Groups, add both Directory scopes below while preserving the user and Gmail scopes:

```text
https://www.googleapis.com/auth/admin.directory.group.readonly
https://www.googleapis.com/auth/admin.directory.group.member
```

The first is used for group discovery, details, direct members, group-alias inventory and
reconciliation. The second is used only for a confirmed `members.insert` or `members.delete`.

Guarded group-alias changes (DIR-002.1) additionally need the broader group scope:

```text
https://www.googleapis.com/auth/admin.directory.group
```

It is the narrowest scope Google accepts for `groups.aliases.insert` and `groups.aliases.delete`
(the member scope does not cover aliases). WGASuite requests it alone, only for one confirmed alias
write by a customer administrator; every read keeps using the read-only group scope. Grant it only
when the tenant intends to manage group aliases from WGASuite. Without it, an alias write fails
closed with a scope/permission error after its confirmation is consumed and is never retried. The UI exposes the existing numeric
client ID, each individual scope and one copyable comma-separated scope set. WGASuite never edits
Google Admin DWD grants and never performs a write to test authorization.

Guarded group create, update (DIR-002.2) and delete (DIR-002.3) use the same
`admin.directory.group` scope for their single write. Group delete additionally reads the
administrator role inventory with `admin.directory.rolemanagement.readonly` (already used by the
DIR-004 admin-role views): without that grant every deletion is refused as unverifiable, because
WGASuite cannot prove that the group holds no administrator role assignment.

For user suspension and reactivation, add this separate Directory write scope while preserving
every read-only, Gmail and Groups scope:

```text
https://www.googleapis.com/auth/admin.directory.user
```

This scope is used only after an explicit preview and one-time confirmation. The existing
connection test remains read-only and does not prove that this write grant or the delegated
administrator's write privilege is available. WGASuite never edits DWD grants or performs a test
user write.

For guarded Organizational Unit creation and description-only updates, add the separate broad OU
scope below while preserving the read-only OU scope:

```text
https://www.googleapis.com/auth/admin.directory.orgunit
```

This scope is requested only by a confirmed OU write. Listing, identifier lookup, preflight and
ambiguous-outcome reconciliation continue to use the read-only OU scope. The connection test does
not prove this write grant or the delegated administrator's OU privileges, and WGASuite never
changes Domain-Wide Delegation grants automatically.

See Google's official [service-account credential guide](https://developers.google.com/workspace/guides/create-credentials#service-account),
[API enablement guide](https://developers.google.com/workspace/guides/enable-apis), and
[DWD guide](https://support.google.com/a/answer/162106). The Directory connection test itself still
uses only the user read-only scope and does not prove OU access. The OU scope is requested only by
the operation-scoped Organizational Units client. Google Admin changes can take time to propagate.
WGASuite never changes DWD authorization automatically. Read-only hierarchy operations do not
request the broad `admin.directory.orgunit` scope; guarded OU writes use it separately.

## What the connection test does

After authorization and tenant-scoped configuration resolution, WGASuite constructs fresh
delegated credentials and makes exactly this probe:

```text
Service:    admin
Version:    directory_v1
Method:     users.get
userKey:    configured delegated administrator subject
projection: basic
viewType:   admin_view
fields:     id,primaryEmail,customerId
Scope:      https://www.googleapis.com/auth/admin.directory.user.readonly
```

The request runs once without automatic retries and with a bounded timeout (20 seconds by default,
configured by `GOOGLE_WORKSPACE_REQUEST_TIMEOUT_SECONDS`). The returned profile is discarded.
WGASuite only verifies that its primary email matches the configured subject. It does not compare
the suffix with `primary_domain`, because a Workspace customer may use multiple domains. A success
proves only this one Directory user read; it does not prove Gmail, future write, or mock security-
check access. See the official [`users.get` reference](https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/get).

## User and alias lookup

The **User & Alias Lookup** panel is the primary live administration surface. It uses the active
organization and the same connected credential,
delegated administrator, timeout, and read-only scope as the connection test. It issues one exact
Directory request; it never enumerates the tenant:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/users/lookup
Method:     users.get
userKey:    submitted primary email or user alias
projection: full
viewType:   admin_view
fields:     explicit allowlist of identity/state plus name, primary organization, manager,
            work phone/email and changePasswordAtNextLogin fields
Scope:      https://www.googleapis.com/auth/admin.directory.user.readonly
```

Google resolves both primary addresses and aliases through `userKey`. WGASuite compares the
submitted address case-insensitively with the canonical primary email, editable aliases, and
non-editable aliases, including aliases on another verified Workspace domain. The typed response
contains only the allowlisted fields and a `matched_by` classification. The server normalizes the
practical profile into explicit availability states. Only contacts whose Google type is exactly
`work` are returned. Generic external IDs are not treated as employee IDs. Recovery email/phone,
personal contacts, custom schemas and other profile categories are not requested. Recovery values
remain withheld because customer-administrator access is not, by itself, an approved recovery-data
authorization policy. The result is displayed and discarded; no user profile is stored in
PostgreSQL or browser storage.

The endpoint uses POST so the searched address does not appear in a URL. Access requires a platform
administrator or an active `customer_admin` membership for the organization's customer. Tenant
authorization happens before credential resolution. Audit records contain tenant, actor, outcome,
safe error code, and match type only—not the searched address or returned profile.

This feature searches Directory users only. A not-found result does not prove the address is unused:
Google Groups, Group aliases, external forwarding destinations, contacts, and mailbox messages are
separate resources. `isMailboxSetup` describes Google's reported setup state; it does not grant or
verify Gmail delegation or mailbox access.

## Read-only user directory

The **User Directory** is the default users view for a connected organization. It verifies the
configured administrator with the exact lookup service, takes Google's returned `customerId`, and
then performs a bounded list request:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/users/list
Method:     users.list
customer:   verified customerId
projection: basic
viewType:   admin_view
maxResults: 25, 50 or 100
orderBy:    email, givenName or familyName
sortOrder:  ASCENDING or DESCENDING
Scope:      https://www.googleapis.com/auth/admin.directory.user.readonly
```

Server-side Google query clauses provide general, email/alias, given-name, family-name and full-name
search, plus suspended, super-administrator, delegated-administrator, archived and organizational-
unit filters. An organizational-unit filter includes descendants, matching the Directory API's
query behavior. Multiple active clauses are combined with `AND`; user input is escaped and bounded
before it reaches Google.

The endpoint returns a typed subset of the basic profile: stable ID, primary email, nullable name
fields, nullable organizational unit and state/admin flags, and nullable creation and last-login
timestamps. It does not return custom schemas, phone numbers, addresses or credential data. Every
returned row must carry the same Google `customerId`; one mismatch fails the entire request.

Pagination tokens remain opaque to the browser and are never decoded or persisted. Google does not
return a total user count and may expire a page token; the UI then requires a return to page one.
Directory responses and filter values are not persisted, and audit metadata records only safe
filter categories, request shape and result count—not queries, emails, profile data or page tokens.
Selecting a row passes its canonical primary email to the existing exact lookup, which remains the
only user-details path. This feature performs no Google Workspace mutations.

## Guarded standard-user creation

Customer administrators can create one ordinary user from the User Directory after a protected
preview. The preview verifies the configured delegated subject is a super administrator, resolves
the immutable Google customer, accepts only a verified primary or secondary domain, resolves an
existing Organizational Unit by immutable ID, rejects the Workspace Guests subtree, and checks
active users, aliases and recently deleted users for address conflicts.

The browser generates an initial password with Web Crypto and keeps it only in component memory.
It is omitted from preview requests, local/session storage, persisted confirmations and audit
metadata. Execution revalidates tenant, connector revision, domain, OU and address availability,
atomically consumes an actor-bound five-minute confirmation, and makes exactly one request:

```text
users.insert(
  body={primaryEmail, name, password, changePasswordAtNextLogin: true, orgUnitPath},
  resolveConflictAccount=false,
  num_retries=0
)
```

Only `https://www.googleapis.com/auth/admin.directory.user` is requested for the write. WGASuite
does not create aliases, assign licenses, set recovery data, create guest accounts, accept CSV or
take over unmanaged accounts. Google tenant policy may assign licenses, services or billing. A
timeout, network failure or upstream 5xx is never replayed; bounded read-only lookup can report
whether a matching account is observed without claiming this request created it. This capability
is implemented and covered by mocked and disposable-PostgreSQL tests; no live Google user creation
is authorized or claimed by GW-006.1 implementation validation.

## Guarded practical profile update and primary-email rename

User Detail exposes two separate protected workflows. Profile editing accepts only given/family
name, primary organization title/department/name/location, one manager relation, work telephone
numbers and non-primary work email entries. The backend retrieves the authoritative full Google
arrays immediately before preview and execution, changes only the selected work entries, and sends
the complete merged array required by `users.update`. Hidden personal and unrelated records remain
transient: they are never returned, persisted, audited or logged. Multiple primary organization or
manager records, incomplete administrator-role evidence, and stale state fail closed.

Primary-email rename targets the immutable Google user ID, accepts only a verified primary or
secondary tenant domain, checks active/alias/deleted-account collisions, coordinates its destination
address with guarded user creation, and requires the exact new address as typed confirmation. Google
normally retains the old address as an alias and documents propagation of up to 10 minutes; WGASuite
does not sign the user out or alter aliases, passwords, licenses or external systems.

Both operations bind actor, customer, connector revision, immutable user ID, operation, approved
change digest and a current-state fingerprint to a five-minute digest-only confirmation. Execution
re-reads protected-account and role evidence, atomically consumes the confirmation, and submits at
most one `users.update(...).execute(num_retries=0)`. Timeout/network/5xx outcomes are never retried;
bounded read-only reconciliation reports observed state without claiming attribution. Google does
not document a conditional ETag precondition for this method, so direct concurrent Admin Console
changes remain a residual race after the final re-read.

Automated acceptance mocks all Google writes. No real profile update or primary-email rename is
authorized or claimed by GW-006.2 implementation validation.

## Read-only domains and domain aliases

The **Domains** page resolves the immutable Google customer ID through the configured delegated
administrator and makes bounded, non-retried reads:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/domains/list
Methods:    domains.list + domainAliases.list
customer:   verified customerId (never my_customer)
Scope:      https://www.googleapis.com/auth/admin.directory.domain.readonly
Retries:    0
```

The response preserves Google's primary/secondary classification, verification state and creation
time when supplied. Aliases embedded in domain records are reconciled with the dedicated alias
list by case-insensitive alias name. Conflicting duplicates and aliases whose parent is absent from
the returned customer domain set fail closed. Results and search terms are not persisted; audit
metadata contains only aggregate domain and alias counts. This workflow cannot create, update or
delete a domain or alias, and the standard connection test does not prove this separate scope is
authorized.

Selecting a domain or alias uses its validated canonical name in a request body rather than a URL
path and performs exactly one resource-specific lookup:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/domains/get
Body:       {"name":"<canonical domain name>"}
Method:     domains.get

POST:       /api/v1/organizations/{organization_id}/google-workspace/domain-aliases/get
Body:       {"name":"<canonical alias name>"}
Method:     domainAliases.get

customer:   verified customerId (never my_customer)
Scope:      https://www.googleapis.com/auth/admin.directory.domain.readonly
Retries:    0
```

Detail responses retain nullable verification and creation metadata instead of inventing values.
Google's int64 domain creation timestamps are normalized from the observed Unix-millisecond wire
representation into Unix seconds before the frontend formats them as calendar dates.
Domain details include aliases whose authoritative parent matches the domain; alias details retain
the authoritative parent relationship. Names and response data are not written to audit metadata,
and a tenant switch aborts and invalidates in-flight inventory and detail requests.

## Read-only Organizational Units

The **Organizational Units** tab resolves the immutable Google customer ID through the configured
delegated administrator, then creates a fresh client with only the OU read-only scope:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/orgunits/list
Method:     orgunits.list
customerId: verified customerId
type:       allIncludingParent
Scope:      https://www.googleapis.com/auth/admin.directory.orgunit.readonly
Retries:    0
```

`allIncludingParent` is explicit because Google's default `children` type returns only immediate
children and cannot establish the complete hierarchy. WGASuite requests the root and every
descendant in one bounded call, accepts an empty response, and normalizes unordered results by
immutable `orgUnitId`, `parentOrgUnitId`/path and full `orgUnitPath`. Duplicate IDs or paths,
orphaned parents, inconsistent paths and cycles fail closed instead of being displayed as a
trusted tree. Results are not persisted or cached.

An identifier-only detail endpoint is also available:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/orgunits/get
Body:       {"org_unit_id":"<immutable Google OU ID>"}
Method:     orgunits.get
```

Paths and customer IDs supplied by callers are not accepted. Both endpoints authorize the actor
against the selected organization's customer before credential access, use the same verified
Google customer ID, disable client retries and emit privacy-safe audit metadata. The UI is
explicit about which actions are guarded writes. OU rename, reparent, deletion, device movement
and bulk/CSV workflows remain future DIR-003 work.

## Read-only OU occupancy and admin-coverage impact (DIR-003.6)

The OU detail panel can load, on demand, how many users and OU-scoped administrator assignments
one selected OU carries. No new scope or DWD grant is needed; each read uses its existing
read-only scope set:

```text
POST:       /api/v1/organizations/{organization_id}/google-workspace/orgunits/occupancy
Body:       {"org_unit_id":"<immutable Google OU ID>"}
Methods:    orgunits.list (allIncludingParent)        admin.directory.orgunit.readonly
            users.list (query=orgUnitPath='<path>',   admin.directory.user.readonly
                        viewType=admin_view,
                        fields=users(customerId,orgUnitPath),nextPageToken)
            roles.list, roleAssignments.list          admin.directory.rolemanagement.readonly
Retries:    0 on every call
Budget:     users.list at most 20 pages x 500 users
```

- The OU is resolved by immutable ID in the validated hierarchy (an unknown ID is a 404 before any
  user read); the path sent to Google always comes from that hierarchy, never from the caller.
- Google's `orgUnitPath` search matches the OU and every descendant. The path is always wrapped in
  single quotes with backslashes and single quotes escaped (`\\`, `\'`), so names with spaces or
  quotes cannot end the value or add query clauses. Direct members are filtered client-side
  (case-insensitive path comparison); users returned outside the subtree are not counted and are
  reported as `excluded_user_count`. A user with a different `customerId` fails the read closed.
- When the page budget is exhausted the result is `users.status = "incomplete"` and the counts are
  lower bounds; the UI says "at least". Repeated page tokens fail closed.
- Admin coverage lists only `ORG_UNIT`-scoped assignments on the OU itself or an ancestor
  (`inherited`), with role names from `roles.list`; customer-wide and descendant-scoped assignments
  are counted. If the role-management read fails (for example the scope is not granted) coverage is
  `unavailable` while the user counts are still returned; tenant-context failures are never
  downgraded. Group-derived and effective permissions are not evaluated.
- Counts and identifiers only: no user list is returned or persisted. The response is `no-store`,
  authorization matches the other OU reads (connector-operation access to the customer), and the
  audit event `google_workspace.orgunit.occupancy_viewed` records counts and statuses only.

### Admin-coverage change in the user OU move preview (DIR-003.6 follow-up)

The guarded single-user OU move preview (`POST …/google-workspace/users/orgunit/preview`) also
returns `admin_coverage`: the `ORG_UNIT`-scoped role assignments that **gain** scope over the user
(scoped to the destination OU or an ancestor, not to the source chain), **lose** scope (source
chain only) or keep it (**unchanged**, a common ancestor), each with role ID/name, assignee type and
ID and the scope OU path, plus the count of customer-wide assignments (unaffected by a move). It
reuses one `orgunits.list` and `roles.list` + `roleAssignments.list` with the existing read-only
scopes, read before the preview's claim lock is taken; no user is listed.

- **Informational, not bound.** The coverage is deliberately not part of the confirmation record
  or its bindings: it describes Google's delegated-admin configuration, which can change at any
  time independently of WGASuite and is not something the move writes. Binding it would let
  unrelated role churn or an unavailable role read block a move without making the write safer.
  The existing bindings (connector revision, session, actor, user ID, source path, destination ID
  and path) are unchanged.
- **Never blocks.** Any failure of this read (role-management scope missing, Google error, OU not
  in the hierarchy, even a tenant-context error, since the move verifies the tenant itself)
  returns `status = "unavailable"` with the error code; the preview and confirmation still work
  and the UI shows "Admin coverage unavailable" with that code.
- The response stays `no-store`; the `google_workspace.user.orgunit_move_previewed` audit adds
  only the coverage status, the gained/lost/unchanged counts and the customer-wide count (or the
  unavailable reason). Group-derived and effective permissions are not evaluated.

## Guarded Organizational Unit creation and description editing

Customer administrators can create one child OU beneath a verified ordinary parent or update only
the description of one verified ordinary OU. Both workflows first resolve Google's immutable
customer and OU identities, present the exact change, and issue a five-minute confirmation whose
secret is returned once while only its SHA-256 digest is persisted. Execution atomically consumes
that confirmation and revalidates tenant, connector, immutable identities and the previewed state.

Since DIR-003.5 the confirmation is also bound to the connector ID, its
`connection_config_revision` and the exact bearer session. Execution re-checks these bindings from
the database before any Google client is built; a connection change, another session or a legacy
confirmation issued before revision `0032` is `rejected` with the family's state-changed error and
no Google write. Both previews and executions also require verified customer-scoped privileges of
the delegated administrator (creation: `ORGANIZATION_UNITS_CREATE`; description:
`ORGANIZATION_UNITS_UPDATE`; both with `ORGANIZATION_UNITS_RETRIEVE`; a super-administrator role
satisfies them) and fail closed with `google_orgunit_privilege_required`.

Description updates also revalidate the target name, path, parent and current description, so a
confirmation cannot overwrite a description changed after preview. Root and the Workspace Guests
subtree are protected. Clearing a description is not supported: live tests showed Google accepting
both `{"description": ""}` and `{"description": null}` without clearing the value, so an empty or
whitespace-only description is refused at preview with
`google_orgunit_description_clear_unsupported` before any Google request. Unchanged values and
invalid control content are rejected. The sole Google write is:

```text
Method:      orgunits.patch
customerId:  verified customerId
orgUnitPath: verified immutable orgUnitId
Body:        {"description":"<validated non-empty value>"}
Scope:       https://www.googleapis.com/auth/admin.directory.orgunit
Retries:     0
```

No name or parent field is sent. A timeout, network loss or transient Google outage is never
replayed. Instead, a bounded read-only `orgunits.get` reconciliation can observe whether the exact
previewed description is present; any third state fails closed as an external change. Creation
uses the same confirmation, no-retry, reconciliation and sanitized-audit contract with
`orgunits.insert`. Audit metadata records safe IDs, paths, outcomes and correlation values, never
descriptions, confirmation tokens, credentials or raw Google responses.

## Guarded user alias lifecycle

User Detail loads editable aliases through `users.aliases.list` by immutable Google user ID and
cross-checks them against the tenant-verified `users.get` resource. Google-managed
`nonEditableAliases` remain visible but cannot be removed. Add is limited to a verified primary or
secondary domain from the selected customer; domain aliases are deliberately excluded.

Preview and execution revalidate the immutable user, customer, exact alias inventory, eligible
domain, protected-account status, connector revision, active/deleted-address conflicts, quota and
durable WGASuite address claims. Primary aliases, non-editable aliases, guest/service/admin accounts
and no-op operations fail closed. Execution consumes one five-minute digest-only confirmation and
submits one operation-scoped request with automatic retries disabled:

```text
users.aliases.insert(userKey=<immutable user ID>, body={"alias": "<exact address>"})
users.aliases.delete(userKey=<immutable user ID>, alias=<exact address>)
```

The already authorized full Directory user scope supports the complete lookup, deleted-user
collision and mutation contract; DIR-001.2 does not broaden DWD. A timeout, network interruption or
upstream 5xx is never replayed. Bounded `users.aliases.list` reconciliation reports whether the
approved alias state is observed without attributing causation. Audit metadata contains only safe
immutable IDs, the approved alias, operation/outcome and correlation values—never confirmation
tokens, credentials, raw Google responses or user profiles. Automated validation uses mocked
Google clients; live add/remove acceptance requires separate explicit authorization.

## Deleted users, guarded deletion and restore (GW-006.3)

The **Deleted users** page lists recently deleted users read-only:

```text
users.list(customer=<verified customerId>, showDeleted="true", maxResults=<25|50|100>,
           fields="users(id,primaryEmail,customerId,name(fullName),orgUnitPath,deletionTime,
                   isAdmin,isDelegatedAdmin),nextPageToken")
```

A record that reports a different customer ID fails the response closed; a record that omits
`customerId` is accepted because the listing is requested with `customer=<verified ID>` through
the tenant's own delegated credentials. The page is shown only to customer administrators (and
platform administrators), matching the backend requirement. The UI shows an *estimated* end of
Google's documented 20-day restore window (`deletionTime + 20 days`); Google remains authoritative.

Delete reconciliation and restore resolve one deleted account by **immutable ID**: first through
the address-narrowed `users.list(showDeleted="true", query="email='…'")`, and, if that does not
return the ID (Google may ignore `query` with `showDeleted`), by paging the customer's deleted
listing (500 per page, at most 10 pages). Hitting the page cap fails closed with
`google_deleted_user_lookup_incomplete` instead of reporting "not deleted".

User Detail offers a separate **Delete user** danger workflow:

1. `POST .../users/delete/reauthenticate` verifies the WGASuite password and issues a grant with
   purpose `google_workspace_user_delete`, bound to actor, bearer session, tenant, connector ID and
   `connection_config_revision`, immutable target and operation `user_delete`.
2. `POST .../users/delete/preview` re-resolves the target by immutable ID, applies the shared
   protected-account policy, requires verified customer-scoped `USERS_DELETE` and `USERS_RETRIEVE`
   (or a super-admin role) for the delegated subject, consumes the grant and returns data-impact
   warnings plus a five-minute digest-only confirmation. A fixed reason and an explicit
   acknowledgement that WGASuite does not transfer data are required.
3. `POST .../users/delete` re-validates every bound value (tenant, connector ID and revision,
   target identity and state fingerprint, session) and the typed `DELETE <address>` confirmation,
   atomically consumes the confirmation and sends exactly one request:

```text
users.delete(userKey=<immutable user ID>).execute(num_retries=0)
```

A timeout, network failure or 5xx is recorded as `unknown`. `POST .../users/delete/reconcile`
performs only bounded `users.get` and exact deleted-inventory reads and never repeats the write.
Its result is conclusive: an account that is no longer active closes the confirmation as
`reconciled` (`observed_deleted_unattributed`); an account that stays active for the whole bounded
window closes it as `failed` (`observed_not_deleted`), which frees the target for a new, fully
re-authorized review. An `executing` confirmation older than the 10-minute execution lease (twice
the confirmation lifetime, i.e. an interrupted request) is reconcilable like `unknown`.

Each eligible deleted-user row offers a separate **Restore** danger workflow. Every restore
endpoint requires the WGASuite `platform_admin` role (tenant access is checked first); other roles
get `google_user_undelete_platform_admin_required` (HTTP 403) before any Google call.

1. `POST .../users/undelete/reauthenticate` verifies the WGASuite password, requires the delegated
   subject to be a super administrator (`isAdmin=true` *and* a customer-scoped super-admin role
   assignment), resolves the deleted record by immutable ID (narrowed by its last primary address
   through `users.list(showDeleted="true", query="email='…'")`) and issues a grant with purpose
   `google_workspace_user_undelete` and operation `user_undelete`.
2. `POST .../users/undelete/preview` re-applies those checks, refuses the admin subject, the acting
   administrator, the connector service identity, an unknown or expired estimated restore window,
   an address that an active user or alias holds (`users.get(userKey=<address>)`), an address that
   a Google group or group alias holds (`groups.get(groupKey=<address>, fields="id")` with the
   group read-only scope; only a 404 means free), and an address with a pending creation, rename,
   user-alias or group-alias claim. A *completed* WGASuite delete of the same account (succeeded or
   reconciled) no longer blocks the preview: its row is replaced (the preview returns
   `replaced_completed_delete=true`; the deletion stays in the audit log). A delete that is still
   pending, executing or unknown blocks with `google_user_undelete_delete_unresolved`. It verifies the target OU with
   `orgunits.get(orgUnitPath=<orgUnitId>)` and rejects Workspace Guests and its descendants. A
   fixed reason and a restore-limits acknowledgement are required. Former super or delegated
   administrators are restorable; the preview returns `former_administrator`
   (`super_admin`, `delegated_admin`, `unknown` or `none`) and a warning that administrator
   privileges can return with the account. Unknown flags are treated as a possible administrator.
3. `POST .../users/undelete` re-validates everything (tenant, connector ID and revision, deleted
   record fingerprint including deletion time, OU ID and path, session) and the typed
   `RESTORE <address>` confirmation, consumes the confirmation and sends exactly one request:

```text
users.undelete(userKey=<immutable user ID>, body={"orgUnitPath": <verified OU path>})
     .execute(num_retries=0)
```

A timeout, network failure or 5xx is recorded as `unknown`. `POST .../users/undelete/reconcile`
reads `users.get` by immutable ID and the deleted inventory only; an active account is reported as
`observed_active_unattributed` and closes the confirmation as `reconciled`; an account that stays
deleted (or is no longer listed) for the whole window closes it as `failed`
(`observed_not_restored`). Success and reconciliation messages say Google accepted the restore
for the account; they never claim mail, files, licenses, aliases or memberships were restored.

### Resolving an unresolved user change (platform administrators)

If the original administrator can no longer reconcile an `unknown` delete, restore or password
reset/change-required confirmation (or one stuck `executing` past the 10-minute lease), the
target stays locked for every user workflow. A WGASuite `platform_admin` with access to the tenant
can close it by its correlation ID (shown with every unknown outcome):

```text
POST /api/v1/organizations/{organization_id}/google-workspace/users/unresolved-changes/resolve
{"correlation_id": "<uuid>", "typed_acknowledgement": "ACKNOWLEDGE UNKNOWN"}
```

Delete and restore get one fresh read-only observation (`users.get` + exact deleted-user lookup)
and close as `reconciled` (requested state observed) or `failed` (not observed). Password
operations are closed as an acknowledged unknown without observation or any success claim. No
Google write is sent and nothing is retried; closing is an atomic compare-and-set, so a concurrent
reconcile or second resolver closes the row exactly once. Other roles get
`google_user_mutation_resolution_platform_admin_required` (403); a missing, cross-tenant,
already-resolved or still-leased row gets `google_user_mutation_resolution_not_available` (409).
The action is audited as `google_workspace.user_change.resolved` (operation, correlation ID,
previous/observed/final state, whether the resolver was the original actor; no identities). The
Deleted users page offers this as a small panel for platform administrators.

## Guarded group alias lifecycle

Group Detail shows the primary address, editable aliases and Google-managed non-editable aliases.
For customer administrators it loads the authoritative inventory by immutable group ID:

```text
POST /api/v1/organizations/{organization_id}/google-workspace/groups/aliases/inventory
POST /api/v1/organizations/{organization_id}/google-workspace/groups/aliases/add/preview
POST /api/v1/organizations/{organization_id}/google-workspace/groups/aliases/add
POST /api/v1/organizations/{organization_id}/google-workspace/groups/aliases/remove/preview
POST /api/v1/organizations/{organization_id}/google-workspace/groups/aliases/remove
POST /api/v1/organizations/{organization_id}/google-workspace/groups/aliases/reconcile
```

The group is resolved with `groups.get(groupKey=<immutable ID>)`, its ID must reappear in an exact
`groups.list(customer=<verified customerId>)` response, and the verified customer must equal the
connector's persisted Google customer ID. `groups.aliases.list` rows must belong to the same group
ID and primary address and must equal the group's `aliases` projection; any mismatch fails closed.

Add accepts one address on a verified primary or secondary tenant domain (domain aliases are
excluded) and rejects the group's own primary/non-editable/editable addresses, Google's 30-alias
limit, an existing user or user alias, another group or group alias, a recently deleted user that
still reserves the address, and active WGASuite address claims from user creation, primary-email
rename, user aliases or another group's alias change. Remove accepts only a current editable alias.

Each preview issues a five-minute, digest-only, single-use confirmation stored in
`google_workspace_group_alias_confirmations` (revision `0030`). It binds the actor, the exact bearer
session, organization, customer, connector ID and `connection_config_revision`, verified Google
customer, immutable group ID, expected primary address, the alias and a fingerprint of the alias
state. One active claim is allowed per group; PostgreSQL advisory locks serialize previews per
group and per address. Execution re-checks the tenant, connector ID/revision and session from the
database before any Google request, re-reads the group and alias inventory and the add-collision
checks, and rejects any drift with `google_group_alias_state_changed` without writing. It then
atomically consumes the confirmation and sends exactly one request with retries disabled:

```text
groups.aliases.insert(groupKey=<immutable group ID>, body={"alias": "<exact address>"})
groups.aliases.delete(groupKey=<immutable group ID>, alias=<exact address>)
```

Google `409` on insert is a definitive `google_group_alias_address_conflict`; `404` on delete is a
definitive `google_group_alias_not_found`. Timeouts, network failures and upstream 5xx are unknown
outcomes: the claim remains `unknown`, nothing is resubmitted, and a bounded read-only
`groups.aliases.list` reconciliation reports whether the approved state is visible without claiming
causation. Audit events record only the operation, alias, outcome, safe error code and correlation
ID—never confirmation tokens, session bindings, credentials or raw Google responses.

Customer users and connector operators can still see the aliases returned with the group but receive
no alias controls; inventory, preview, execute and reconciliation require platform-admin or active
customer-admin access and are checked before credentials are loaded. Automated validation uses mocked
Google clients only; no live group-alias write has been performed or authorized.

## User detail and reverse group memberships

The exact user detail combines Directory identity, aliases, account/admin flags and available
timestamps with the existing Gmail delegation section and a read-only direct-group section:

```text
POST /api/v1/organizations/{organization_id}/google-workspace/users/group-memberships
Discovery:    groups.list(userKey=<canonical immutable user ID>)
Ownership:    groups.list(customer=<verified customerId>, query=email=<candidate primary email>)
Direct role:  members.get(groupKey=<verified group ID>, memberKey=<canonical user ID>)
Page sizes:   10 or 25 candidates
Scopes:       admin.directory.user.readonly + admin.directory.group.readonly
```

Google does not allow `userKey` and `customer` in the same `groups.list` call. Candidate discovery
therefore is not treated as tenant or direct-membership proof. WGASuite first resolves the user
through the existing tenant-authorized exact lookup and compares its `customerId`; it then requires
each candidate's immutable ID and primary email to match an exact customer-scoped group result.
Email-domain suffixes are never ownership evidence. Only after that check does `members.get`
establish a direct `MEMBER`, `MANAGER` or `OWNER` role and optional status.

External groups and candidates for which no direct member exists are omitted from the primary list,
with page-level omitted counts. Nested/transitive membership is not represented as direct;
comprehensive transitive relationships may require a future Cloud Identity implementation. The
Google continuation token is preserved even if all candidates on a page are filtered, and the UI
supports that empty-page continuation. No total is invented.

Each page is bounded to 25 candidates and 50 ownership/member verification calls, with
`num_retries=0`; oversized or unsafe work returns an actionable budget error. Rate limits,
expired tokens, permissions, timeouts and outages use the connector's sanitized error mapping.
No profile, membership, query or token is persisted, and audits record only match type, safe
counts, page shape and outcome. Opening a membership reuses the existing customer-verified Groups
screen and its existing authorization. This read path has no access to `members.insert` or
`members.delete`.

## User suspension and reactivation

The central user detail provides guarded suspend/reactivate preview, mutation and reconciliation
endpoints under:

```text
POST /api/v1/organizations/{organization_id}/google-workspace/users/{suspend|reactivate}/preview
POST /api/v1/organizations/{organization_id}/google-workspace/users/{suspend|reactivate}
POST /api/v1/organizations/{organization_id}/google-workspace/users/{suspend|reactivate}/reconcile
```

Only a platform administrator or active customer administrator may use these endpoints. Before
preview and again immediately before a write, WGASuite resolves the configured DWD administrator
and requested user through Directory, compares Google's opaque `customerId`, canonicalizes aliases
and binds the operation to the immutable Google user ID. It never trusts an email suffix or a
browser-supplied customer identifier.

Super administrators, delegated administrators, the configured DWD administrator, an identifiable
acting administrator, the configured service identity, archived/deleted users and accounts already
in the requested state are blocked. Reactivation is available only when Google reports a suspended
account with `suspensionReason=ADMIN`; missing, abuse/security/Terms-of-Service and other reasons
fail closed and must be handled in Google Admin. Administrator accounts remain protected for both
directions in this release.

Preview stores only safe binding data and a SHA-256 confirmation-token digest in
`google_workspace_user_status_confirmations`. The five-minute token is bound to actor, local
customer, organization, connector, Google customer, immutable user, operation and expected state.
Consumption is atomic and single-use. After revalidation the write client uses only
`admin.directory.user` and makes exactly one request with no automatic retries:

```text
users.update(userKey=<immutable user ID>, body={"suspended": true|false})
```

No full profile, alias, name, organizational unit, password, role or membership is submitted.
Suspension restricts access to Google Workspace services but does not delete the user's data;
license charges may continue. Reactivation removes an eligible administrator-controlled suspension
and is not deleted-user recovery (`users.undelete` is never called).

Timeouts, transport interruptions and ambiguous Google 5xx responses move the consumed operation
to `unknown`; the write is never retried. Reconciliation uses only
`admin.directory.user.readonly`, performs at most four `users.get` calls by immutable ID with a
0/0.5/1/2-second backoff, five-second read timeout and 20-second total ceiling, and verifies tenant
and current suspension state. That observation does not prove which request caused the state.
Unknown outcomes remain visible with a **Check status** action.

When that is no longer possible (confirmation expired, token lost, original administrator absent),
any customer administrator can close the unknown status change by its correlation ID:

```text
POST /api/v1/organizations/{organization_id}/google-workspace/users/changes/resolve-unknown
```

The same endpoint covers user OU moves, profile edits, primary-email renames and user aliases. It
needs the typed `ACKNOWLEDGE UNKNOWN`, reads the user once and never resends the change. In the UI
it appears next to the unknown outcome and as **Resolve an earlier unknown user change** on the
user lookup page. The conclusions per observed state are in `docs/MUTATION_SAFETY.md`.

Mutation and reconciliation audits are separate. They retain actor, organization/customer,
immutable target ID, previous/requested state, sanitized outcome/reason, and safe correlation data;
they never store confirmation tokens, credentials, OAuth tokens, raw Google responses or full user
profiles. No live user write is part of automated tests or routine QA.

## Gmail mailbox delegation

After an administrator resolves a Directory user, the **Mailbox Delegates** section lists that
mailbox's delegates and verification states. These POST endpoints keep private addresses out of
logged URL paths:

```text
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/list
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/create/preview
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/create
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/create/reconcile
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/remove/preview
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/remove
POST /api/v1/organizations/{organization_id}/google-workspace/gmail-delegates/remove/reconcile
```

The backend first authenticates the actor and requires platform-admin or active customer-admin
access. It resolves the configured administrator, mailbox owner, and delegate with Directory API
and compares Google's `customerId`; matching email suffixes are never treated as tenant proof.
Aliases are converted to canonical primary emails. Suspended, archived, non-Gmail, self-delegate,
cross-tenant, duplicate-create, and missing-remove targets are rejected before a write.

Gmail DWD credentials impersonate the canonical primary email of the mailbox owner. Calls then use
`userId=me`. The connector's configured administrator subject remains unchanged and continues to
be used for Directory resolution only. The restricted factory accepts only one exact delegate
scope at a time and cannot construct a generic arbitrary-subject Gmail client.

Create and remove require a preview that records canonical identities and issues an opaque,
five-minute confirmation. Only its actor, organization, operation and exact identities may consume
it. Consumption is atomic and one-time before the Google write, so double clicks and replay cannot
repeat a change. Directory identities and the current relationship are revalidated immediately
before consumption. Google requests use bounded timeouts and `num_retries=0`; an ambiguous network
failure is never retried automatically.

The Gmail HTTP transport uses the configured 20-second timeout by default. A timeout proves only
that a response did not arrive in time; Google can still finish the operation. On a timeout,
network interruption or ambiguous Google 5xx response, the consumed confirmation moves to an
explicit `unknown` state and the API returns a safe correlation ID. The UI automatically invokes
the matching reconciliation endpoint and also exposes **Check status** while the outcome remains
unknown.

Reconciliation accepts only the original opaque confirmation token and rebinds it to the original
actor, organization, operation, canonical owner and canonical delegate. It revalidates Directory
identities, then performs at most four `delegates.list` calls using only
`gmail.settings.basic`, a 0/0.5/1/2-second backoff, five-second per-read timeouts and a 20-second
overall ceiling. Create is verified only when the canonical delegate is visible as `Accepted`;
delete is verified only when that delegate is absent. Otherwise the status remains `unknown`.
Observed state verifies the current state, not that the original request caused it. Reconciliation
has no code path to `delegates.create` or `delegates.delete`.

Google requires a delegate's primary email and may take approximately one minute to make new
access usable. Delegate/delegator limits vary by organization; Google documents general limits,
but WGASuite does not encode an approximate number as a universal constant. Google enforces the
applicable tenant limit. Delegates can read, send and delete messages through Gmail, but WGASuite
does not expose Gmail message or contact APIs.

Successful and failed/rejected administrative operations are audited with actor, customer,
organization, operation, outcome, safe reason and the minimal canonical mailbox identities needed
for investigation. An ambiguous mutation retains its original failure audit with a safe correlation
ID and timeout flag; each reconciliation records attempt count plus verified or unknown final state
as a separate event. Confirmation tokens, credentials, OAuth tokens, authorization headers, raw
Google responses and full profiles are never stored in audit metadata.

## Google Groups and direct memberships

The **Groups** tab provides these organization-scoped POST endpoints, keeping addresses and Google
page tokens out of URL paths:

```text
POST /api/v1/organizations/{organization_id}/google-workspace/groups/search
POST /api/v1/organizations/{organization_id}/google-workspace/groups/get
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/list
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/add/preview
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/add
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/add/reconcile
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/remove/preview
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/remove
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/remove/reconcile
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/role/reauthenticate
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/role/preview
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/role
POST /api/v1/organizations/{organization_id}/google-workspace/groups/members/role/reconcile
```

The service resolves the configured delegated administrator with Directory user lookup and takes
Google's returned `customerId` as the tenant boundary. Search always calls
`groups.list(customer=<verified customerId>)`; it never substitutes the configured domain. A group
selected by primary address or alias is canonicalized with `groups.get` and its group ID must also
appear in an exact customer-scoped list response before details or members are used. This supports
multi-domain customers without treating matching email suffixes as ownership proof.

Group results include primary email, aliases, description and Google's direct-member count when
available. Direct members are retrieved with `includeDerivedMembership=false` and paginated with
Google page tokens. User, nested group, customer-wide and external/unknown member types remain
distinct in the UI; an empty page is a successful read.

Add supports only an existing internal Directory user. User aliases resolve to a canonical primary
email and the user's `customerId` must match the verified group customer. New memberships always
use role `MEMBER`; roles are changed only through the separate role-change workflow below. Remove supports only an existing direct internal
user membership. Owner memberships are conservatively protected from all removal in this release,
which also prevents last-owner removal. Nested groups, external/customer-wide identities and
recognized dynamic/special groups are read-only. If Google reports that a group cannot be changed
through Directory API, the operation returns `group_membership_unsupported` rather than trying a
different API or broader scope.

Both mutations require a five-minute, actor/organization/operation/group/user-bound confirmation
that is also bound to the WGASuite customer, the connector ID and `connection_config_revision`, the
member's Google customer and the exact bearer session (keyed digest, never the token). The server
stores only a SHA-256 token digest. Before any Google request it re-checks the connector, revision,
customer and session bindings; a difference, or a legacy pending confirmation issued before these
bindings existed, marks the confirmation `rejected` with `group_confirmation_invalid`. It then
revalidates the canonical group, user, member customer and current direct relationship, re-reads
the connector bindings under the membership lock and atomically consumes the confirmation before
one write with `num_retries=0`. A timeout, network interruption or ambiguous Google 5xx never triggers another
write. Reconciliation requires the bound connector ID and revision to be unchanged (the bearer session
is not required, so a re-login can still observe an unknown outcome), rebinds the original
identities and performs at most four direct-member list
polls with the same 0/0.5/1/2-second backoff, five-second read timeout and 20-second overall ceiling.
Presence verifies add state and absence verifies remove state; neither proves which request caused
the observed state. The original failure audit remains separate from every reconciliation audit.

### Direct member role changes (GW-007.1)

A customer administrator can change the role of one existing direct internal-user membership
between `MEMBER`, `MANAGER` and `OWNER`. The workflow never adds or removes a member: the only
Google write is `members.patch(groupKey=<group ID>, memberKey=<immutable user ID>,
body={"role": <target>})` with `num_retries=0` under the existing `admin.directory.group.member`
scope. The preview re-resolves the canonical group and user exactly like add/remove, lists direct
members, and rejects nested/external/customer-wide/unknown members, unchanged roles, the actor's
own account, the delegated administrator subject and the connector service identity.

The confirmation (five minutes, single use, digest-only) is bound to the actor, organization,
customer, connector ID and `connection_config_revision`, the immutable group/member IDs and
addresses, the member's Google customer, the observed current and requested roles, a state
fingerprint and the exact bearer-session binding. Execution re-reads all of that state and returns
`group_role_state_changed` before any Google write if anything differs, including a connector
revision change. An add/remove and a role change for the same membership cannot be in flight at the
same time.

Granting or revoking `OWNER` is stricter: the administrator must first reauthenticate with their
WGASuite password (a grant bound to the bearer session, tenant, connector revision, group/member
pair and target role, consumed by the preview), must type the member's primary address at
execution, and the group's last direct owner can never be demoted. Ownership previews also bind the
direct-owner count, so a concurrent owner change elsewhere invalidates the approval.

Ambiguous outcomes (timeouts, network errors, 5xx, or an unexpected write response) stay `unknown`
and can only be reconciled with the same bounded direct-member list polls; observing the requested
role verifies the current state but not which request caused it.

Connector operators may use group discovery and direct-member reads. Membership preview, execute
and reconciliation endpoints require platform-admin or active customer-admin access. Backend role
and tenant checks always occur before credential material is loaded. Group creation/deletion,
settings, delivery preferences, dynamic membership rules and bulk operations remain out of scope;
editable group aliases have their own guarded workflow described below.

## Credential security and authorization

The database stores the provider selection plus safe service-account email and numeric client ID.
It never stores the JSON, private key, private key ID, access token, or refresh token. API responses
never contain those values or the opaque `credential_ref`, and no download endpoint exists. Audit
events contain only actor and tenant context, outcome, safe error code, and provider name—never an
upload body, reference, email, client ID, key ID, token, or internal path.

Credential mutation is a customer-admin-only operation. A platform administrator or active
`customer_admin` membership for the connector's customer is required. Customer users, viewers,
platform support, inactive memberships, and actors from another tenant are denied before the body
is processed. Existing connector-operation roles remain unchanged for the manual connection test.

The browser sends an explicit bearer token rather than relying on ambient cookie authority, and the
backend restricts CORS origins. Thus a cross-site form cannot silently authorize an upload;
authorization and tenant scoping remain the primary controls.

### Managed upload (recommended)

`PUT /api/v1/connector-configs/{id}/credentials` accepts a raw JSON body only. The strict 64 KiB
default is configured by `GOOGLE_WORKSPACE_CREDENTIAL_MAX_BYTES`. Validation rejects malformed or
duplicate JSON fields, non-service-account credentials, missing Google fields, nonnumeric client
IDs, unexpected token endpoints, invalid service-account emails, and invalid private keys. Browser
file names and paths are never accepted.

Validated JSON is atomically written beneath:

```text
${GOOGLE_WORKSPACE_MANAGED_CREDENTIALS_DIRECTORY}/<organization-uuid>/service-account.json
```

Directories use `0700`; files use `0600`. Temporary files use exclusive no-follow creation, are
flushed before atomic replacement, and are removed after failures. Every tenant has a fixed
directory and filename. Previous connection success is invalidated before replacement and again
after selection, so a stale in-flight test cannot leave changed credentials marked verified.

Docker Compose runs the backend as unprivileged UID/GID `10001` and mounts a backend-only named
volume at `/var/lib/wgasuite/google-credentials`. It survives container recreation and is not
mounted into the frontend, database, or another service. In production, mount an encrypted,
backend-exclusive persistent volume or deployment-specific secret store at the configured path;
make UID/GID `10001` its owner and restrict host and snapshot access.

Back up the encrypted credential volume together with the database. Recovery requires both, then
migrations and a manual test of every restored connector. A database-only restore cannot reconnect.
For rotation, create a new Google key, prepare it as an isolated replacement candidate, update DWD
for its numeric client ID when required, verify identity and selected read capabilities, and
explicitly promote it. Revoke the old Google key only after promotion and local cleanup are
authoritatively reported. Candidate upload never clears or overwrites the active binding.

### Operator-provisioned file

The alternative `file` provider resolves an opaque reference only beneath:

```text
${GOOGLE_WORKSPACE_CREDENTIALS_DIRECTORY}/<organization-uuid>/<credential-ref>.json
```

Path separators, traversal, and symlinked credential files are rejected. Docker mounts
`./secrets/google` read-only at `/run/secrets/wgasuite/google`; the host directory is ignored by
Git. The wizard validates the file and records only safe metadata. This option supports deployment
tools that inject credentials outside WGASuite. Rotate it by atomically replacing the file,
reselecting the reference, and testing again.

Never put real credentials in source control, `.env`, connector metadata, logs, issues, pull
requests, screenshots, or ordinary backups. Limit Google Cloud access to key administrators and
remove old keys promptly after verified rotation.

## Connector API compatibility

### Tenant lifecycle

Authorized customer administrators can disable, resume, disconnect, and reconnect a verified
Workspace tenant from Administration > Workspace tenants. Disabled and disconnected tenants are
excluded from ordinary Workspace workflows. Resume performs one bounded read-only identity check;
disconnect performs no Google request and never claims to revoke a key or DWD grant. Reconnect uses
the isolated candidate and verified promotion workflow. See
`docs/MT-002_TENANT_LIFECYCLE_OPERATIONS.md` for cleanup, recovery, and manual revocation details.

Platform administrators can also plan permanent local removal for an already disconnected tenant.
The connector-only default retains the live Organization; a separately confirmed variant removes
the live Organization while retaining Customer-scoped historical records through a historical
anchor. Both retain an immutable Google Customer ID reservation and durable receipt, require fresh
backup evidence, reauthentication and digest-bound approval, and never call Google. See
`docs/MT-002_TENANT_REMOVAL_RETENTION.md` and the operator runbook.

The wizard is preferred. A trusted admin may still configure an external opaque reference through
the organization-scoped connector API; it is a reference, not a filesystem path:

```json
{
  "display_name": "Example Google Workspace",
  "primary_domain": "example.invalid",
  "admin_subject_email": "admin@example.invalid",
  "auth_method": "service_account_domain_wide_delegation",
  "credential_provider": "file",
  "credential_ref": "example-workspace",
  "notes": "Read-only Directory connection"
}
```

A configured credential is unverified. Changing the authentication method, subject, provider,
reference, or credential file resets status to `configured` and clears the prior test timestamp and
error. Connection status becomes `connected` only after a new real probe succeeds.

## Troubleshooting

The test persists `last_tested_at`, `connected` or `connection_failed`, a safe error code, and an
optional sanitized message. Common codes include:

| Error code | Check |
| --- | --- |
| `credential_reference_missing` | Configure a credential in wizard step 2. |
| `credentials_not_found` | Check organization UUID, mount, filename, and backend permissions. |
| `invalid_credentials` | Confirm valid service-account JSON and a nonsymlink file. |
| `invalid_admin_subject` | Configure a complete administrator email address. |
| `delegation_rejected` | Verify DWD, numeric client ID, exact scope, and subject. |
| `google_unauthorized` | Verify that the key is active and delegated credentials are correct. |
| `google_subject_not_found` | Verify the administrator account exists and is active. |
| `google_user_not_found` | No exact Directory user or user alias matched; check Groups separately. |
| `google_user_lookup_mismatch` | Google returned an unexpected identity; retry and investigate safely. |
| `google_tenant_mismatch` | Confirm both canonical users belong to the connector's Google customer. |
| `google_group_not_found` | Confirm the group exists in the verified Workspace customer. |
| `google_group_lookup_mismatch` | Google returned a group unrelated to the requested primary address or alias. |
| `group_member_already_exists` / `group_member_not_found` | Refresh direct members before another change. |
| `group_member_unsupported` | External, nested, customer-wide and unknown member types are read-only. |
| `group_owner_protected` | Assign and verify ownership in Google Admin; WGASuite does not remove owners. |
| `group_membership_unsupported` | Manage this dynamic/special group in Google Admin or its owning service. |
| `group_confirmation_invalid` / `group_confirmation_expired` / `group_confirmation_used` | Preview the exact membership change again. |
| `group_reconciliation_not_available` / `group_reconciliation_expired` | Refresh; only the original ambiguous write can be checked within five minutes. |
| `gmail_api_unavailable` | Enable Gmail API in the credential's Cloud project. |
| `gmail_scope_missing` | Add the required Gmail read or sharing DWD scope. |
| `gmail_mailbox_not_configured` | Select an active user with Gmail enabled. |
| `gmail_user_ineligible` | Use active, non-archived, Gmail-enabled accounts. |
| `gmail_delegate_already_exists` | Refresh; the delegate already has access. |
| `gmail_delegate_not_found` | Refresh; the delegation no longer exists. |
| `gmail_confirmation_invalid` / `gmail_confirmation_expired` / `gmail_confirmation_used` | Preview the exact operation again. |
| `gmail_reconciliation_not_available` | Refresh; only the original ambiguous mutation can be reconciled. |
| `gmail_reconciliation_expired` | The five-minute confirmation/reconciliation window ended; refresh the list. |
| `google_forbidden` | Check DWD, scope, API access, and administrator privilege. |
| `missing_scope_or_permission` | Google reported insufficient permission. |
| `google_api_unavailable` | Enable Admin SDK in the credential's Cloud project. |
| `google_rate_limited` | Wait before manually retrying. |
| `google_service_unavailable` | Retry after a transient Google 5xx failure. |
| `google_timeout` / `google_network_error` | Do not resubmit a Gmail or Groups mutation; use **Check current state**. For reads, check outbound HTTPS, DNS, proxy and firewall. |

Raw upstream bodies, stack traces, credentials, internal paths, and Google profiles are never
returned. A generic 403 is intentionally not presented as one specific DWD problem.

## Reproducible live verification

1. Sign in as a platform or customer admin and select the target organization.
2. Complete wizard steps 1–4 with a real JSON key or already provisioned file.
3. Complete Google DWD using the displayed client ID and exact read-only scope.
4. Start the stack and apply migrations with `make docker-up` and `make db-upgrade`.
5. Open step 5 and click **Test connection**.
6. Confirm **connected**, a current timestamp, and no error; refresh and confirm it remains.
7. Review `connector_config.tested` and credential-change audit events for safe metadata only.
8. Recreate only the backend container, reopen the organization, and retest to verify persistence.
9. In **User & alias lookup**, search the delegated administrator's primary email and confirm the
   canonical Directory account appears.
10. If an existing user alias is safely known, search it and confirm it resolves to the same
    canonical primary email. Do not create or modify an alias merely for this test.
11. Enable Gmail API and authorize both Gmail scopes shown by the connection-management panel.
12. Select a known Gmail-enabled mailbox owner and load **Mailbox Delegates**. An empty genuine
    Google result is a successful read verification.
13. Do not confirm **Grant access** or **Revoke access** during verification unless a separately
    approved change identifies the owner and delegate. Automated tests mock every Gmail write.
14. Authorize both Groups scopes shown by the connection-management panel, open **Groups**, and
    search a known group name or full address. A genuine empty customer result is also a valid read.
15. Open a known group and confirm primary address, aliases and direct members. Do not click a final
    add/remove confirmation during verification. Automated tests mock every Groups write, and live
    membership mutation requires separate explicit approval.

`docker compose down` preserves named volumes. `docker compose down --volumes` is destructive and
removes the credential volume. If real credentials and DWD are unavailable, run automated mocked
tests and record live tenant verification as outstanding—never paste a credential into a ticket,
commit, pull request, or log.
