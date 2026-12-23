# Roadmap

WGASuite is in early development. This roadmap describes direction, not delivery dates or
commitments. The README is authoritative for current capabilities.

## Foundations available today

- React/TypeScript frontend and FastAPI/PostgreSQL backend
- Alembic migration chain
- development authentication and role foundations
- customers, organizations and customer memberships
- backend customer data scoping
- assessments, assets, findings and DREAD scoring
- report view and browser/PDF printing flow
- selected support-access audit events
- read-only Platform Admin overview
- connector configuration metadata
- tenant-scoped file credential provider, service-account Domain-Wide Delegation and generic,
  explicitly scoped Google API client factory
- Google Workspace check catalog and mock scans
- real read-only Google connection testing, paginated user directory and exact user/alias lookup
- bounded, read-only selected-user direct group context with verified tenant ownership and roles
- guarded Gmail mailbox delegate listing, creation and removal with owner impersonation and audit
- customer-scoped Google Groups discovery and guarded direct internal-user membership changes
- read-only Organizational Units hierarchy with guarded OU creation, description-only editing and
  single-user OU moves (DIR-003)
- read-only domains/domain aliases, admin roles, role assignments with OU paths, privilege
  catalogue and per-user direct/indirect assignments (DIR-004); domain, role and assignment writes
  are deferred
- guided offboarding of one user over the existing guarded single-item flows, with a printable
  report; mock-tested only (see [OFFBOARDING_ASSISTANT.md](OFFBOARDING_ASSISTANT.md))

## v0.2.0 — Directory integration foundation

The objective for `v0.2.0` is to prove WGASuite's production-oriented Google integration
architecture with a real, tenant-scoped Directory API workflow. This is a focused direction, not a
promise of broad Google Workspace administration coverage. The architecture decision and product
principles are documented in [PRODUCT_STRATEGY.md](PRODUCT_STRATEGY.md).

### 1. Production identity foundation

- define and implement the production OIDC direction;
- add revocable server-side session behavior;
- preserve a clear boundary between local development authentication and deployed identity.

### 2. Secure Google connector credentials

- build on the available external file-provider boundary and service-account Domain-Wide Delegation
  model without moving credential material into connector metadata;
- support credential rotation and deletion without returning secrets through the API or UI;
- add managed secret-provider options for deployed environments;
- preserve a path to keyless deployment where the hosting environment supports it.

### 3. Real connector validation

- validate credentials and the delegated administrator identity;
- verify the intended tenant/domain, required scopes and API access;
- return structured, actionable failure states without exposing sensitive values.

### 4. Direct Directory API foundation

- introduce a tenant-bound abstraction for official Admin SDK Directory API access;
- define pagination, quota handling, error classification and test boundaries;
- keep read-only and mutation scopes separable.

### 5. User directory inventory

- exact lookup by primary email or user alias and focused user details are implemented;
- bounded customer-scoped list/filter inventory with opaque pagination is implemented;
- expose freshness, loading and structured error states clearly.

### 6. Group membership context

- tenant group search/details and paginated direct-member listing are implemented;
- guarded add/remove for direct internal users is implemented with explicit nested, external,
  owner and special-group limitations;
- selected-user reverse membership context is implemented with opaque pagination and bounded,
  per-candidate tenant/direct-role verification.

### 7. Audited, guarded suspend and restore

This mutation follows the proven read workflow; it is not a prerequisite for initial connector
validation or inventory.

- authorize and revalidate the operation in the correct customer/organization context;
- show an explicit preview and require confirmation;
- behave idempotently where possible;
- record structured success and failure audit events;
- return a structured operation result or error.

### 8. Evidence-based Workspace checks

- replace a small, selected subset of mock checks with evidence retrieved from Google APIs;
- record evidence source, freshness and check version;
- keep unsupported checks clearly marked as mock or planned rather than implying broad coverage.

## Later themes

The following themes remain directional and are not release commitments:

- broader frontend integration/browser coverage and production hardening;
- bulk operations and CSV planning;
- durable background jobs with retries, progress, cancellation and per-target results;
- approval and separation-of-duty workflows;
- ChromeOS, mobile and endpoint inventory and administration;
- broader Gmail settings/message workflows, Drive and license administration;
- Organizational Unit rename and reparent (deferred beyond the Administration gate). Delete of a
  single OU is available (DIR-003.7) only when WGASuite proves it empty of users, child OUs,
  ChromeOS devices and OU-scoped admin assignments;
- domain, domain-alias, admin-role and role-assignment writes (deferred; DIR-004 is a read-only
  release);
- expanded security posture, audit-event and remediation workflows;
- just-in-time administration;
- notifications, automation and scheduling;
- broader delegated MSP workflows;
- production deployment, backup, monitoring and recovery guidance.

WGASuite is an independent open-source project and is not affiliated with or endorsed by Google.
