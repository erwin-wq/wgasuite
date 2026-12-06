# MT-002.1 Tenant Lifecycle Audit and Architecture

Status: accepted design proposal; MT-002.2 foundation implemented in the application afterward.

Date: 2026-11-29

Baseline: `449336f0be048cc9bcabbbb970ccc7dbabad0312`

This audit defines the target lifecycle for Google Workspace tenants in WGASuite. It records what
the application does today, identifies unsafe or missing behavior, and supplies contracts for
MT-002.2 through MT-002.7. It does not change Google Workspace, credentials, Domain-Wide
Delegation (DWD), database data, or application behavior.

> Implementation note (MT-002.2, 2026-11-29): the lifecycle foundation described here is now
> implemented as additive connector metadata, centralized pre-credential enforcement, immutable
> Google customer identity persistence, a revision-bound capability-evidence foundation, and a
> local Workspace Tenants projection/dashboard. Legacy connectors remain `legacy_unverified`
> until the existing read-only connection test re-verifies and persists their Google customer ID.
> Transition operations, staged onboarding/rotation, diagnostics, and removal remain assigned to
> later MT-002 tasks.

> **MT-002.6 Phase-A implementation note (2026-12-04):** disable, resume, disconnect, and
> reconnect now follow the revision-checked, customer-admin-only, audited state machine described
> here. Disconnect reuses durable ownership-aware cleanup and reconnect reuses staged candidate
> promotion. Permanent removal remains unavailable pending the owner decisions in this document.
> See `docs/MT-002_TENANT_LIFECYCLE_OPERATIONS.md` for the implemented operational contract.

> **MT-002.6 Phase-B and MT-002.7 implementation note (2026-12-06):** the approved
> connector-only and connector-plus-Organization removal variants, historical ownership anchors,
> immutable identity reservations, durable receipts and controlled re-registration are now
> implemented. Integrated acceptance also adds a default-off disaster-recovery lockdown that
> blocks every Google client path while an old snapshot is reconciled. The earlier removal blockers
> and owner-decision sections below remain as historical design evidence; current contracts are in
> `docs/MT-002_TENANT_REMOVAL_RETENTION.md`, `docs/MT-002_TENANT_LIFECYCLE_RUNBOOK.md` and
> `docs/MT-002_RELEASE_ACCEPTANCE.md`.

## Executive summary

WGASuite has a strong connector foundation: tenant-scoped authorization, managed credential file
hardening, fresh operation-scoped Google clients, real read-only connection testing, and guarded
Workspace mutations. It does not yet have a coherent tenant lifecycle.

Today, tenant creation is split across Customer, Organization, and Connection screens. A connector
has a health-like status, but no lifecycle state. There is no supported disable, disconnect, or
remove operation. Credential and delegated-administrator replacement modify the active connector
in place; managed credential import is not staged and cannot atomically roll back a failed file
write. Customer `inactive` does not currently disable connector operations. Database cascades and
filesystem credentials also have different transaction boundaries, so direct deletion would be
unsafe.

The recommended architecture is a connector-backed Workspace tenant aggregate with:

- immutable, server-verified Google customer identity;
- independent lifecycle, health, and capability-verification dimensions;
- staged candidate credentials and delegated administrators;
- revision-bound, explicit capability probes;
- atomic compare-and-swap promotion of verified candidates;
- idempotent disable, resume, disconnect, and removal transitions;
- an outbox for post-commit managed-secret cleanup;
- impact manifests and explicit retention policy before permanent removal.

Permanent removal must not be implemented until product owners decide the retention, audit,
backup-erasure, duplicate-identity, and authorization questions in this document.

## Scope and terminology

### Current local entities

- **Customer** is the authorization and membership boundary.
- **Organization** is a local operating environment belonging to zero or one customer.
- **Connector configuration** binds one Organization to a connector type and credential provider.
- **Google customer** is Google's immutable Workspace customer identifier, discovered from an
  authoritative Google response.

### Target aggregate

In this proposal, a **Workspace tenant** is the aggregate of a Customer-scoped Organization, its
Google Workspace connector, the active provider binding, verified Google customer identity,
delegated administrator, lifecycle metadata, and capability evidence. It is not a replacement for
Customer or Organization in MT-002. It is the boundary on which lifecycle transitions operate.

A primary domain is an attribute, not tenant identity. Email-domain similarity must never establish
tenant ownership.

## Method and reproducibility

The audit was performed against the baseline above using read-only repository, database-schema,
container, UI, and GitHub/Asana inspection. No Google write was performed and no credential
contents were read into the report.

Primary implementation evidence:

| Concern | Source |
| --- | --- |
| Customer and Organization ownership | `backend/app/models/customer.py`, `organization.py`, `customer_membership.py` |
| Connector metadata | `backend/app/models/connector_config.py` |
| Authorization rules | `backend/app/api/deps.py`, `backend/app/api/v1/router.py` |
| Credential import and storage | `backend/app/services/google_workspace_credential_import.py`, `backend/app/connectors/google_workspace_credentials.py` |
| Connection verification | `backend/app/services/google_workspace_connection.py` |
| Google client construction | `backend/app/connectors/google_workspace_client.py` |
| Foreign keys and cascades | `backend/alembic/versions/`, `backend/app/models/` |
| Wizard and tenant switching | `frontend/src/`, especially Connections, Customers, Organizations, and AppShell context code |
| Scope declarations | `frontend/src/features/google-workspace/scopes.ts`, connector services, and operation-specific backends |
| Existing expectations | `README.md`, `docs/GOOGLE_WORKSPACE_CONNECTOR.md`, `docs/DEVELOPMENT_RULES.md` |

Reproduction commands used or suitable for repeating the audit:

```sh
git status --short
git rev-parse HEAD
rg "@router\\.(get|post|patch|delete)" backend/app/api
rg "ondelete=|cascade=" backend/app/models backend/alembic/versions
rg "credential_provider|credential_ref|admin_subject_email" backend frontend/src
python scripts/parity/validate_parity.py
docker compose ps
docker compose exec -T backend alembic current
```

Browser QA used installed Chrome through Playwright because the Browser plugin was unavailable.
The temporary test used fictional fixtures, exercised desktop 1440x1000 and mobile 390x844, and
was removed with its screenshots and output afterward. Both viewports passed without horizontal
overflow, console errors, page errors, or rejected network requests. It did not mutate persistent
data.

## Official platform constraints

The design relies on these official Google contracts:

- Workspace credentials and authentication overview:
  <https://developers.google.com/workspace/guides/create-credentials> and
  <https://developers.google.com/workspace/guides/auth-overview>
- API enablement: <https://developers.google.com/workspace/guides/enable-apis>
- Service accounts and DWD:
  <https://developers.google.com/identity/protocols/oauth2/service-account>
- Admin Console DWD authorization: <https://support.google.com/a/answer/162106>
- Service-account key guidance:
  <https://cloud.google.com/iam/docs/best-practices-for-managing-service-account-keys>
- Workload Identity Federation:
  <https://cloud.google.com/iam/docs/workload-identity-federation>
- IAM Credentials `signJwt`:
  <https://cloud.google.com/iam/docs/reference/credentials/rest/v1/projects.serviceAccounts/signJwt>
- Service-account permissions:
  <https://cloud.google.com/iam/docs/service-account-permissions>

DWD authorization requires the service account's numeric OAuth client ID and an explicit list of
scopes, authorized by a Workspace super administrator. Propagation is not necessarily immediate.
The required Google APIs must also be enabled in the Google Cloud project.

Workload Identity Federation removes a long-lived service-account key for Google Cloud access, but
does not by itself perform Workspace user impersonation. A possible keyless DWD design is ambient
or federated credentials calling IAM Credentials `signJwt` for a narrowly authorized service
account, followed by the normal OAuth JWT assertion exchange containing `sub`, `scope`, and the
OAuth audience. This requires `iam.serviceAccounts.signJwt` (often supplied by Service Account
Token Creator), which is powerful and must be narrowly bound. It remains a prototype candidate,
not a committed production provider. `generateAccessToken` alone is not equivalent to a DWD
subject assertion.

User OAuth, Google Workspace Marketplace automatic grants, and direct service-account admin roles
are distinct authentication models. None should be presented as a transparent replacement for the
current DWD model without a separate product and threat-model decision.

## Current lifecycle

```mermaid
flowchart LR
    C[Create Customer] --> O[Create Organization]
    O --> K[Upsert connector config]
    K --> P{Credential source}
    P -->|Upload| M[Write managed credential]
    P -->|Path| E[Select external credential]
    M --> A[Set delegated admin and optional domain]
    E --> A
    A --> T[Run narrow connection test]
    T -->|success| H[status = connected]
    T -->|failure| F[status = connection_failed]
    H --> R[Use domain workflows]
    F --> A
```

There is no supported edge from the current connector to disabled, disconnected, or removed.
Editing active fields and replacing credentials are the only practical reconfiguration mechanisms.

### Creation and onboarding

> **MT-002.3 implementation note (2026-11-30):** the separate-screen flow described below remains
> available for existing connections, while new tenant setup now has a creator-owned, resumable
> draft and explicit activation boundary. Quick and guided paths share the same backend capability
> manifest, tenant authorization, immutable-Customer-ID verification, duplicate prevention, and
> candidate cleanup rules. Managed candidates are isolated under the draft identity and promoted
> only after a fresh read-only verification; cancellation removes only that candidate. Automatic
> expiry is configurable but disabled by default because the proposed retention window has not yet
> received product-owner approval. The historical paragraphs below are retained as baseline audit
> evidence rather than current behavior.

The operator currently creates three local objects on separate screens. The Connections wizard
then presents five steps:

1. Google Cloud project, Admin SDK, service account, DWD, and JSON-key guidance.
2. Managed upload or externally mounted credential selection.
3. DWD client ID and a fixed read-only scope list.
4. Delegated administrator and optional primary domain.
5. One real connection test.

Wizard progress is inferred from the active connector config. There is no durable draft, candidate,
cancel, expiry, or cleanup model. An abandoned upload can leave connector metadata and a managed
file. The operator acknowledgement that delegation is authorized is not evidence; only a later
Google request can provide partial evidence.

The current test executes one `users.get` for the delegated administrator with
`admin.directory.user.readonly`, `num_retries=0`, and a bounded timeout. It verifies the returned
identity and obtains a customer ID for that response, but the connector does not persist the
authoritative Google customer ID. Success proves user-read access only. It does not prove every
scope or API required by Groups, Gmail, OUs, domains, or roles.

### Active configuration and health

`ConnectorConfig.status` combines setup and last-test health in four values:
`not_configured`, `configured`, `connected`, and `connection_failed`. Critical edits invalidate the
connection result and revision/generation guards prevent stale test completion from overwriting a
newer config. The model does not separately retain last success, last failure, per-capability
evidence, lifecycle state, or a verified Google customer identity.

Google clients are created fresh from tenant-bound credential metadata and explicit operation
scopes. There is no shared discovery-client cache. This is a good isolation property and should be
preserved.

### Credential replacement

> **MT-002.5 implementation note (2026-12-01):** active verified connectors now reject direct
> credential and delegated-administrator replacement. Customer administrators prepare a
> creator-owned, connector/customer/revision-bound candidate; verify the exact immutable Google
> customer and explicitly selected MT-002.4 read capabilities; and promote with separate row locks,
> revision CAS, idempotency, and durable ownership-aware cleanup. External credentials are never
> deleted. Reconnect from `disconnected` remains assigned to MT-002.6. The historical unsafe flow
> below is retained as baseline evidence.

Managed import performs strong syntactic and filesystem validation: bounded JSON, required fields,
trusted token URI, numeric client ID, private-key parsing, tenant-partitioned paths, traversal and
symlink resistance, atomic file replacement, directory mode 0700, and file mode 0600.

The lifecycle transaction is nevertheless unsafe:

1. active connection state and service-account metadata are cleared and committed;
2. the credential file is stored or overwritten;
3. provider reference and new metadata are committed.

If file storage fails after step 1, the active connector is already degraded. A syntactically valid
candidate also becomes active before Google identity and capability probes succeed. External-file
selection similarly replaces the active binding in place. Switching providers does not have an
explicit, ownership-aware cleanup contract for the old managed credential.

### Delegated administrator changes

The delegated administrator is an editable active field. Current connector-write authorization
allows a customer user to update ordinary connector fields; only credential provider/reference
fields receive the stronger customer-admin check. A customer user can therefore change the DWD
subject. This is a security gap. Subject rotation must be staged, verified, audited, and restricted
to a customer administrator (or stricter role).

### Disable, disconnect, and removal

There are no connector, Organization, or Customer delete endpoints and no supported disable or
disconnect transition. Changing `Customer.status` to `inactive` does not currently make connector
authorization fail closed, so it is not a security disable control.

This absence is safer than exposing raw cascade deletion, but it leaves operators without supported
offboarding and creates pressure for manual database/filesystem intervention.

### Authorization observations

| Operation | Current effective boundary | Finding |
| --- | --- | --- |
| Create Customer | Platform admin | Appropriate |
| Create Organization | Customer write | Customer user can create; product decision needed |
| Read connector config | Customer read membership | Viewers receive operational identity metadata; minimize response |
| Edit connector config | Customer write | Too broad for delegated-admin changes |
| Import/select credentials | Customer admin | Appropriate baseline |
| Test connection | Connector operator | Support and customer users can test; document intent |
| Guarded Workspace mutations | Operation-specific authorization | Preserve existing kernel |
| Disable/disconnect/remove | Not implemented | New explicit permissions required |

Platform support can read and test but cannot perform guarded Workspace writes. That distinction
should remain explicit.

## Persistence and deletion impact

Current foreign-key behavior is not a lifecycle policy:

- deleting an Organization cascades assessments, assets, connector accounts/configurations, and
  multiple mutation-confirmation tables;
- deleting an Assessment cascades findings and scan runs; findings cascade DREAD scores;
- deleting a Customer cascades memberships and some customer-bound confirmation rows;
- deleting a Customer sets `organizations.customer_id` and audit `customer_id` to null;
- deleting an audit actor sets `actor_user_id` to null while textual object references remain;
- managed credential files live outside PostgreSQL and are not covered by database transactions.

A raw Organization deletion could erase business and mutation-safety evidence while leaving a
managed secret. A raw Customer deletion could leave orphaned Organizations. Therefore database
cascades must not be exposed as the product removal contract.

Audit retention, confirmation retention, and managed-secret deletion must be designed explicitly.
Externally managed paths must never be deleted by WGASuite. Backup copies cannot be promised as
immediately erased by an online delete operation.

## UX findings

The premium UI is coherent, responsive, and usable at the audited desktop and mobile sizes. The
global tenant selector and route remounting provide a strong basis. Remaining lifecycle issues are:

- creation is fragmented across Customers, Organizations, and Connections;
- the wizard is a long mobile flow and lacks a durable draft/resume model;
- scopes are duplicated across UI and backend rather than generated from one capability manifest;
- the wizard's displayed scope set is incomplete for all implemented capabilities;
- the optional primary domain is displayed without distinguishing operator input from Google
  verification;
- the single connector badge overstates what a narrow connection test proves;
- no cross-tenant lifecycle dashboard exists;
- no disable, resume, disconnect, credential rotation, admin rotation, or removal experience exists;
- request-generation guards reject stale responses, but connector requests are not consistently
  cancelled at transport level on a tenant switch.

## Target architecture

### Independent state dimensions

Do not add more meanings to the current `status` field. Model three dimensions:

1. **Lifecycle**: `draft`, `active`, `disabled`, `disconnected`.
2. **Health**: `unknown`, `untested`, `healthy`, `degraded`, `failed`, `stale`.
3. **Capability evidence**: one revision-bound result per capability probe, including scope/API,
   result, safe error category, checked time, and expiry/staleness.

Permanent removal is an operation on a disconnected aggregate, not a durable lifecycle state.

### State machine

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> active: verified activation
    draft --> [*]: expire/cancel draft and clean owned candidate
    active --> disabled: disable
    disabled --> active: resume + revalidate
    active --> disconnected: disconnect
    disabled --> disconnected: disconnect
    disconnected --> active: reconnect + verify
    disconnected --> [*]: approved permanent removal
```

| Transition | Preconditions | Secret behavior | Google behavior | Audit |
| --- | --- | --- | --- | --- |
| Activate | Candidate identity and required probes verified; CAS revision current | Promote candidate atomically | Read-only probes only | Actor, revisions, verified customer ID, safe results |
| Disable | Active and authorized | Preserve active binding | No Google request required | Reason and prior revision |
| Resume | Disabled and authorized | Reuse binding | Required read-only probes | Outcome and new evidence revision |
| Disconnect | Active/disabled and authorized | Remove owned managed binding after commit; retain external path ownership outside WGASuite | No claim that Google key/DWD was revoked | Local effect and external revocation checklist |
| Reconnect | Disconnected with verified candidate | Promote candidate | Read-only identity/capability probes | Same as activate |
| Remove | Disconnected; fresh approved impact manifest; retention decisions satisfied | Delete only WGASuite-owned secret through outbox | Never mutates Workspace | Manifest digest, counts, preserved/detached audit evidence |

Every transition must be idempotent, use a client idempotency key and connector revision
compare-and-swap, lock the aggregate row, and return the authoritative resulting state. Lifecycle
gates must be checked before credential resolution so disabled/disconnected tenants cannot read a
secret or construct a Google client.

### Authoritative tenant identity

Activation must obtain `google_customer_id` from an authoritative Directory user response for the
verified delegated administrator. The server persists it on the aggregate. All later probes and
operations must match that ID where the API exposes customer identity, or use an existing
customer-scoped ownership proof where it does not.

The browser must never submit or override this identifier. A different candidate Google customer
ID must fail rotation rather than silently rebind the local tenant. Whether the same Google
customer may be connected to multiple local Organizations is an owner decision; until decided,
activation should fail closed on duplicates.

### Candidate and promotion contract

Credential or delegated-admin rotation must not edit the active binding directly.

```mermaid
sequenceDiagram
    participant UI
    participant API
    participant DB
    participant SecretStore
    participant Google
    UI->>API: create candidate (idempotency key)
    API->>SecretStore: store isolated owned candidate, if managed
    API->>DB: persist candidate reference and expected active revision
    UI->>API: verify candidate
    API->>Google: bounded read-only identity/capability probes
    Google-->>API: authoritative evidence
    API->>DB: store safe, revision-bound evidence
    UI->>API: promote verified candidate
    API->>DB: row lock + compare-and-swap active revision
    API->>DB: atomically promote reference + enqueue old-secret cleanup
    DB-->>API: commit
    API->>SecretStore: idempotent cleanup of old owned secret
    API-->>UI: active revision and cleanup status
```

Candidate paths must be unpredictable, Organization-partitioned, non-active, and excluded from
normal credential resolution. Candidate expiry/cancellation schedules cleanup. Promotion must not
overwrite the current active file before commit. If post-commit cleanup fails, the active binding
remains valid and an operator-visible outbox job retries only local secret cleanup.

Provider metadata must explicitly record ownership:

- `managed_file`: WGASuite owns lifecycle and may delete the exact referenced file;
- `external_file`: operator owns lifecycle; WGASuite only forgets the reference;
- future `keyless_dwd`: no private key file; provider configuration points to a verified signing
  identity and includes its own health evidence.

Never infer ownership from a path prefix alone.

### Capability and scope manifest

The backend must be the canonical source for capabilities, required APIs, minimal OAuth scopes,
probe implementation, write/read classification, and whether live verification is possible. The UI
renders setup instructions from that manifest.

Read scopes and write scopes must be separate opt-ins. Activation should require only the selected
read capabilities. Enabling a write capability requires explicit scope review and a read-only
verification where possible; it must never test access by performing a write.

Probe results must name exactly what was proven. For example, a successful delegated-user lookup
does not prove Gmail delegation, Groups membership writes, OU writes, or role-management reads.
Dashboard loads consume persisted evidence and must not fan out to Google automatically.

### Proposed APIs

All endpoints are tenant-scoped and return sanitized metadata only.

```text
POST /workspace-tenants/drafts
PATCH /workspace-tenants/{id}/draft
POST /workspace-tenants/{id}/credential-candidates
POST /workspace-tenants/{id}/admin-candidates
POST /workspace-tenants/{id}/candidates/{candidate_id}/verify
POST /workspace-tenants/{id}/candidates/{candidate_id}/promote
GET  /workspace-tenants
GET  /workspace-tenants/{id}
POST /workspace-tenants/{id}/capabilities/{capability_id}/verify
POST /workspace-tenants/{id}/disable
POST /workspace-tenants/{id}/resume
POST /workspace-tenants/{id}/disconnect
POST /workspace-tenants/{id}/reconnect
POST /workspace-tenants/{id}/removal-plans
POST /workspace-tenants/{id}/remove
GET  /workspace-tenants/{id}/operations/{operation_id}
```

Mutation responses must not contain credential material, raw Google responses, access tokens,
private account data, confirmation tokens in audit metadata, or filesystem paths beyond an opaque
provider label.

### Wizard and dashboard

The replacement wizard should be one resumable server-side draft:

1. local Customer/Organization identity and authorization;
2. provider choice and ownership explanation;
3. Google Cloud project/API requirements;
4. dynamic DWD scope manifest for selected capabilities;
5. delegated administrator;
6. candidate verification and immutable Google customer discovery;
7. review and activation.

Cancel and expiry must clean only owned candidate secrets. The review page must distinguish
operator-provided, syntactically validated, Google-verified, and unverified values.

The tenant dashboard is a projection of authoritative lifecycle/health/evidence records, not a
second source of state. It should show lifecycle, last successful and failed verification,
credential provider and ownership, delegated admin, verified Google customer identity, capability
coverage/staleness, pending cleanup, and scoped actions. Sensitive identity fields follow the
minimum role necessary.

Tenant switching must abort in-flight requests, increment the existing request generation,
invalidate tenant-scoped caches, clear selections and confirmations, remount domain workflows, and
re-authorize the destination route. A late response may never update the new tenant view.

## Removal and retention contract

MT-002.6 must use a two-phase, short-lived removal plan similar to the proven synthetic-cleanup
safety model:

1. read-only plan computes exact aggregate IDs, relationship counts, secret ownership, audit impact,
   blockers, database identity, and current revision;
2. operator reviews a private exact allowlist and safe aggregate summary;
3. execution requires the plan digest, fresh expiry, actor authorization, unchanged revision and
   dependency counts, and a row/advisory lock;
4. transaction preserves or detaches audit evidence according to approved policy and enqueues
   exact managed-secret cleanup;
5. post-commit verification proves target absence, unrelated tenant integrity, and cleanup outcome.

Removal must refuse ambiguous or mixed-tenant relationships, active lifecycle, pending mutations,
unexpected dependencies, shared secret references, external credentials, stale plans, or changed
counts. It must not use broad filesystem deletion or Docker volume operations.

Recommended default: implement connector offboarding while retaining the Organization and business
history. Customer or Organization purge is a distinct data-governance feature and should not be
smuggled into connector removal.

## Gap and risk matrix

| Gap | Risk | Severity | Required control | Owner |
| --- | --- | --- | --- | --- |
| No lifecycle state or gate | Inactive tenants can still call Google | Critical | Lifecycle field checked before secret access/client creation | MT-002.2/.6 |
| `Customer.inactive` does not fail closed | Misleading administrative control | High | Define semantics; enforce centrally or decouple label | Product + MT-002.2/.6 |
| Active credential overwritten in place | Outage or unverifiable tenant rebinding | Critical | Candidate storage, verify, CAS promotion, cleanup outbox | MT-002.5 |
| Delegated admin edited in place by customer user | Privilege/identity substitution | Critical | Customer-admin-only staged rotation | MT-002.2/.5 |
| Google customer ID not persisted | Domain-based ambiguity and rotation drift | Critical | Server-discovered immutable identity | MT-002.2/.3 |
| One connection badge for many capabilities | False confidence | High | Per-capability revision-bound evidence | MT-002.2/.3 |
| Scope lists duplicated/incomplete | Setup failures and excess grants | High | Backend capability/scope manifest | MT-002.3 |
| No durable draft/cancel | Orphaned configs and candidate secrets | High | Draft expiry and ownership-aware cleanup | MT-002.3 |
| No disable/disconnect | Unsafe manual offboarding | High | Idempotent explicit transitions | MT-002.6 |
| DB cascades differ from secret lifecycle | Data loss plus secret orphaning | Critical | Removal plan, retention policy, outbox | MT-002.6 |
| External and managed cleanup not explicit | Deleting operator-owned material | Critical | Persist provider ownership | MT-002.5/.6 |
| No lifecycle dashboard | Stale or failed tenants unnoticed | Medium | Read-model dashboard and filters | MT-002.2 |
| Stale UI protection lacks uniform abort | Waste and possible transient data mixing | Medium | AbortController plus generation guard | MT-002.2/.7 |
| Viewer sees operational connector identity | Unnecessary information exposure | Medium | Role-specific response schemas | MT-002.2 |
| Key-based provider only | Long-lived key burden | High | Research/prototype keyless DWD provider | MT-002.5 |

## Verification strategy

### Backend contract and security tests

- state-transition table, illegal transitions, authorization matrix, and inactive gating;
- tenant/customer mismatch and duplicate Google customer rejection;
- candidate isolation, expiry, cancellation, failed verification, and promotion CAS conflicts;
- exactly one active revision under concurrent promotion;
- no active-state loss on secret-store or database failure;
- managed versus external cleanup ownership;
- outbox idempotency and restart recovery;
- capability evidence revision, staleness, and safe error normalization;
- no Google client/secret resolution for disabled or disconnected tenants;
- removal manifest freshness, dependency drift, replay, cross-tenant edges, and rollback;
- audit redaction and confirmation-token exclusion;
- no automatic retry of Google writes.

### Frontend tests

- resumable/cancelled/expired draft behavior;
- dynamic scope manifest and read/write separation;
- verified versus operator-provided labels;
- lifecycle dashboard loading, empty, error, stale, and pending-cleanup states;
- role-aware action visibility without relying on UI enforcement;
- tenant switch cancellation, cache invalidation, selection/confirmation clearing, and late-response
  rejection;
- responsive and keyboard-accessible wizard, dashboard, dialogs, and impact review;
- all themes and density modes.

### Integration and operational tests

- isolated database and temporary credential root only;
- fault injection between candidate store, DB commit, promotion, and cleanup;
- restart during each transition;
- migration upgrade/downgrade and existing-connector backfill;
- exact credential ownership/mode checks without reading secret contents;
- mocked Google identity changes, DWD propagation, revoked scopes, and ambiguous responses;
- live acceptance restricted to separately authorized read-only probes; no test Workspace write is
  implied by MT-002.

## Work-package mapping

| Task | Contract and dependencies | Exit evidence |
| --- | --- | --- |
| MT-002.2 Tenant dashboard and lifecycle foundation | Add aggregate identity, separate lifecycle/health/evidence, centralized gates, projection API/UI; resolve duplicate identity and inactive semantics | Migration/backfill, authorization/state tests, dashboard QA |
| MT-002.3 Guided onboarding | Server-side drafts, dynamic capability manifest, immutable customer discovery, review/activate, cancel/expiry | Draft cleanup/failure tests and read-only activation acceptance |
| MT-002.4 Diagnostics and repair guidance | Health history, capability diagnostics, sanitized failure evidence, and operator repair guidance without credential mutation | Failure fixtures, read-only diagnostics acceptance, privacy review |
| MT-002.5 Credential and delegated-admin rotation | Candidate provider model, staged verification, CAS promotion, cleanup outbox, admin-only subject rotation; keyless prototype decision | Fault/concurrency tests, ownership proof, rotation acceptance |
| MT-002.6 Disable, resume, disconnect, and removal | Idempotent transitions, revalidation on resume, revocation checklist, and then the approved two-phase removal contract | No-client-on-disabled tests, transition audit evidence, isolated cascade proof |
| MT-002.7 Hardening and operational acceptance | Cross-flow concurrency, observability, recovery runbooks, browser/security QA | Full regression, failure drills, operational documentation |

The removal portion of MT-002.6 is deliberately blocked until the owner decisions below are recorded. MT-002.2 may start
with additive fields and fail-closed gates while the other decisions are resolved.

## Required owner decisions

1. Does permanent removal mean connector-only offboarding, Organization purge, Customer purge, or
   separately authorized variants?
2. Which assessments, assets, findings, scan runs, confirmations, and audit events are retained,
   detached, redacted, or deleted for each variant?
3. How long are audit and mutation-confirmation records retained, and what legal basis applies?
4. May one immutable Google customer be connected to more than one local Organization/Customer?
5. Does `Customer.inactive` disable every connector and job, or remain a commercial label while
   connector lifecycle is independent?
6. Which roles may create, rotate, disable, disconnect, reconnect, plan removal, and execute removal?
   The recommendation is customer admin for lifecycle/rotation and platform admin plus a second
   approval for permanent removal.
7. How long are drafts and candidates retained, and who can resume another operator's draft?
8. What can be promised about erasure from backups and disaster-recovery copies?
9. Which deployment environments can support a keyless signer, and which principal may receive
   `iam.serviceAccounts.signJwt`?
10. What manual Admin Console/Cloud revocation checklist is mandatory after local disconnect, given
    WGASuite cannot claim to revoke a key, DWD grant, or external secret automatically?

## Acceptance conclusion

MT-002.1 is complete as an audit/design task when this document is reviewed and merged. It provides
the current-state trace, Google prerequisites and alternatives, state and API contracts, UX model,
retention/removal safety design, gap/risk matrix, reproducible test strategy, task mapping, and the
decisions that must precede destructive lifecycle work.

It does not claim that any target lifecycle behavior is implemented. The parent MT-002 epic and
MT-002.2 through MT-002.7 remain open.
