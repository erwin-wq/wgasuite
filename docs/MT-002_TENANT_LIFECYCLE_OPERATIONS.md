# Workspace tenant lifecycle operations

MT-002.6 supports four local lifecycle transitions for an existing verified Google Workspace
tenant: disable, resume, disconnect, and reconnect. Phase B adds separately confirmed local
connector-only and connector-plus-Organization permanent-removal variants. Customer, business
history, audit history, and Google's immutable customer identity reservation are retained.

## Authorization and state contract

Only a platform administrator or an active customer administrator for the exact tenant may manage
lifecycle state. The API checks authorization, active Customer status, tenant identity, lifecycle
state, configuration revision, and lifecycle revision before resolving a secret or constructing a
Google client. Customer users, viewers, and platform support cannot run these transitions.

Supported transitions are:

| From | To | Operation | Google requests |
| --- | --- | --- | --- |
| active | disabled | disable | none |
| disabled | active | resume | one no-retry read-only identity request |
| active or disabled | disconnected | disconnect | none |
| disconnected | active | verified candidate promotion | bounded read-only candidate verification |

Every completed transition has a durable idempotency record, sanitized audit evidence, and a
monotonic lifecycle revision. Illegal and stale transitions fail without changing state. An open
connection candidate or a leased capability diagnostic blocks disable and disconnect. This avoids
claiming that a local lifecycle gate can cancel work already submitted to Google.

## Disable and resume

Disable preserves the active provider binding, delegated administrator, immutable Google customer
identity, current capability evidence, and all business records. It invalidates pending Workspace
mutation confirmations and prevents new ordinary Google clients through the centralized lifecycle
gate. Existing requests that already constructed a client may finish; the application does not
claim retroactive cancellation.

Resume is a narrow safety-only path, not a generic lifecycle bypass. It requires the preserved
credential and current delegated-user capability evidence, then performs exactly one
`users.get(...).execute(num_retries=0)` with the read-only user scope. The returned administrator
and immutable Google customer must match. A failed, stale, or concurrent verification leaves the
tenant disabled.

## Disconnect and cleanup

Disconnect requires the exact `DISCONNECT` acknowledgement and current revisions. It invalidates
pending mutation confirmations, marks prior capability evidence stale by advancing the connection
revision, clears the active credential reference and safe service-account metadata, and keeps the
delegated administrator and immutable customer identity for a later reconnect.

An exclusively WGASuite-owned managed file receives a durable post-commit cleanup job. Before
unlinking, cleanup rechecks the exact tenant, explicit ownership, storage owner, active references,
candidate references, safe path rules, and symlink/traversal protections. Failure is visible and
retryable after restart. An external file is never deleted; WGASuite only forgets its reference.
Database success never implies that a Google service-account key or DWD grant was revoked.

After local disconnect, the operator must separately:

- review relevant Google Cloud service-account keys and dependencies;
- revoke an unused key only after confirming no other consumer needs it;
- review DWD authorization and remove grants only after checking shared dependencies;
- review externally managed credential usage; and
- retain evidence required by organizational policy.

## Reconnect

Reconnect uses the MT-002.5 candidate store and promotion transaction. A disconnected tenant has no
credential available to ordinary operations. A customer administrator supplies a managed or
external candidate and a delegated administrator, verifies the exact retained immutable Google
customer identity, explicitly runs the required historical read-capability checks, and atomically
promotes the candidate. A different Google customer is rejected. Failed attempts leave the tenant
disconnected and do not create another Customer or Organization.

## Tenant selection

Disabled and disconnected tenants remain visible in the administrative tenant dashboard but are
excluded from the ordinary Workspace switcher. When the selected tenant becomes unavailable, the
frontend advances its request generation, clears connector state, remounts tenant-scoped workflows,
and selects only an authorized active/draft organization where one exists. If none exists, it shows
the existing no-active-workspace state.

## Recovery boundaries

Lifecycle database changes use connector row locks and revision compare-and-swap. Capability runs
and pending resume verifications have bounded leases. A concurrent resume is refused before it can
create a second Google client. After a process restart, an expired pending resume is durably marked
failed before a newly authorized operation may continue. Credential cleanup occurs only after the
disconnect transaction commits and is durable, idempotent, and retryable. Process failure after
commit can leave cleanup pending, but cannot reactivate the tenant or falsely report that
Google-side revocation occurred.

Automated acceptance uses disposable databases, temporary credential roots, and mocked Google
responses. It does not disable, disconnect, reconnect, or replace the persistent connected tenant.

## Permanent local removal

Phase B implements the owner-approved connector-only default and a separately confirmed
connector-plus-live-Organization variant. It does not implement Customer purge. Both require a
disconnected quiescent tenant, recovery-verified backup evidence, a server-generated plan expiring
within ten minutes, current database/installation identity and revisions, exact dependency
inventory, recent platform-admin reauthentication, scope-specific typed confirmation and the
configured one- or two-person approval policy.

Execution recomputes and locks the manifest, retains historical data and audit provenance, creates
a durable receipt, reserves the immutable Google Customer ID, and performs only exact
ownership-aware managed-secret cleanup after commit. Unknown dependencies, active work, candidates,
pending confirmations, shared references or unresolved cleanup fail closed. External credentials
are never deleted, no Google request occurs, and backup erasure is not claimed. See
`MT-002_TENANT_REMOVAL_RETENTION.md` and `MT-002_TENANT_LIFECYCLE_RUNBOOK.md`.
