# Workspace tenant connection diagnostics

MT-002.4 adds explicit, revision-bound, read-only diagnostics to the Workspace tenant details
view. Loading the dashboard reads only local persisted evidence. A Google request occurs only when
an authorized operator selects **Run check** for one supported capability.

## Probe contracts

| Capability | Exact Google method | Scope | Maximum requests | Successful evidence and boundary |
| --- | --- | --- | ---: | --- |
| `directory.users.read` | `users.get` for the configured delegated administrator | `admin.directory.user.readonly` | 1 | Returned administrator and immutable customer match. Does not prove lists or writes. |
| `directory.groups.read` | `groups.list(customer, maxResults=1)` | `admin.directory.group.readonly` | 1 | Google accepted a customer-scoped list, including an empty result. Does not prove member reads or writes. |
| `directory.orgunits.read` | `orgunits.list` for immediate children of `/` | `admin.directory.orgunit.readonly` | 1 | Google accepted a customer/root-scoped list with minimal ID fields, including an empty result. Does not retrieve deeper descendants, user assignments, or prove writes. |
| `directory.domains.read` | `domains.list(customer)` | `admin.directory.domain.readonly` | 1 | Google accepted a customer-scoped domain list. Does not prove domain-alias reads, DNS ownership, or writes. |
| `directory.roles.read` | `roles.list(customer, maxResults=1)` | `admin.directory.rolemanagement.readonly` | 1 | Google accepted a customer-scoped role list. Does not prove assignments, principal resolution, effective access, or writes. |
| `gmail.delegation.read` | Unsupported generic probe | `gmail.settings.sharing` | 0 | Delegate reads require an explicitly selected mailbox owner; diagnostics do not probe arbitrary mailboxes. |

Every supported operation uses a fresh operation-scoped client, minimal response fields, and
`num_retries=0`. Temporary clients are closed. No check calls a mutation method, requests a write
scope, scans pages, changes Domain-Wide Delegation, or proves that an optional write scope is
granted.

## Authorization and evidence

The service checks tenant ownership and operator role, active Customer and connector lifecycle,
verified immutable Google Customer ID, configured delegated administrator, current connector
revision, and per-capability concurrency before credential resolution. Unsupported checks and
unauthorized requests therefore cannot construct a Google client.

Evidence stores the capability and configuration revision, probe contract, API method, exact read
scope, timestamps of the latest check/success/failure, request count, and a sanitized result. Raw
Google responses, access tokens, credential content, delegated-administrator addresses, and secret
paths are not stored. Evidence becomes stale when its connector revision no longer matches. It has
no automatic expiry; adding one requires a product decision.

Lifecycle, connection health, and capability evidence remain independent. A failed users identity
probe makes health `failed`; another current capability failure makes health `degraded`. When the
current failed evidence is successfully rechecked, health is recomputed. Untested and unsupported
capabilities are not failures.

## Errors and remediation

Known credential, delegation, authentication, permission, API availability, tenant mismatch,
not-found, rate-limit, service, timeout, and network failures are normalized to safe codes. A
generic Google 403 remains ambiguous: the UI suggests checking API enablement, the exact DWD scope,
administrator privileges, and tenant selection without claiming which one is wrong. Raw upstream
error bodies are not returned or persisted.

The UI shows the backend-owned API/scope manifest, evidence boundaries, official documentation,
and role-gated numeric OAuth client ID metadata. Scopes are copyable and wrap on narrow screens.
Operators must compare these values manually with the existing Admin Console DWD entry. WGASuite
does not enumerate or edit Google Cloud IAM or DWD grants.

## Recovery record

- Baseline: `18af11db18ea190789d2e2ea6830aea23395ba83`, Alembic `0020`.
- Branch: `feature/mt-0024-connection-diagnostics`.
- Checkpoint B: canonical six-capability manifest, additive evidence migration `0021`, five bounded
  probes, lifecycle/RBAC/revision/concurrency gates, safe audit and error persistence.
- Checkpoint C: tenant detail diagnostics, explicit state counts, individual run action,
  troubleshooting, scope and DWD guidance, cancellation and responsive layout.
- Validation checkpoint: 664 backend and 232 frontend tests passed; lint, compilation, typecheck,
  production build, both npm audits, the 709-capability parity validator, restored-database
  migration upgrade/downgrade/upgrade, and isolated API smoke passed. The audit-discovered
  `cross-spawn` development dependency was updated compatibly from 7.0.6 to 7.1.2.
- Remaining before release: browser QA, protected pull request/CI, persistent deployment, bounded
  read-only live acceptance, and Asana reconciliation.
