# Workspace tenant lifecycle operations

MT-002.6 Phase A supports four local lifecycle transitions for an existing verified Google
Workspace tenant: disable, resume, disconnect, and reconnect. Permanent removal is deliberately
not implemented. Customer, Organization, business history, audit history, and Google's immutable
customer identity are retained throughout Phase A.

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

## Phase B permanent-removal recommendation

Permanent removal remains blocked pending owner decisions. The recommended default is connector-only
offboarding from an already disconnected tenant; Customer, Organization, assessments, assets,
findings, DREAD scores, scan runs, audit events, and immutable Google identity reservation remain.
Deleting those records would be a separate data-governance operation.

Before Phase B is designed, owners must decide:

1. connector-only removal versus separately authorized Organization or Customer purge variants;
2. retention and detachment rules for confirmations, capability evidence, cleanup jobs, and audit;
3. audit/legal retention periods and what can truthfully be said about backup erasure;
4. whether the immutable Google customer ID remains permanently reserved after removal;
5. whether execution requires platform-owner approval plus a second human approval;
6. the exact dependency blockers, including running work, candidates, shared/external references,
   and failed cleanup; and
7. the expiry and contents of a fresh private impact manifest and exact allowlist.

Phase B must use a short-lived, digest-bound plan, fresh dependency counts, database identity and
revision attestation, recoverable backups, a row/advisory lock, explicit approval, transactional
database changes, post-commit exact secret cleanup, and unrelated-tenant verification. No endpoint
or frontend control for permanent removal exists in Phase A.
