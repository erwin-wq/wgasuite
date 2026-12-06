# MT-002 integrated tenant lifecycle acceptance

Date: 2026-12-06

Candidate baseline: `4940361ffcd532285babcae77632ac3ca7a827f0` plus the focused MT-002.7
acceptance branch.

## Acceptance boundary

The integrated lifecycle journey uses disposable databases, fictional Customers and Organizations,
temporary credential roots and mocked no-retry Google reads. The existing persistent tenant was
not disabled, rotated, disconnected, removed or re-registered. Recovered MT-002.4 evidence proves
only the five bounded Directory read probes recorded at its verified connector revision: users,
groups, Organizational Units, domains and administrator roles. It does not prove Google writes,
complete DWD grants, deep OU hierarchy, group memberships, role assignments/effective permissions,
domain aliases or generic Gmail diagnostics.

## Delivery and acceptance matrix

| Capability | Implementation | Security boundary | Acceptance evidence | Result / limitation |
|---|---|---|---|---|
| Lifecycle foundation and dashboard | `connector_config.py`, `workspace_tenants.py`, `WorkspaceTenantsDashboard.tsx` | Customer-scoped read; admin-only actions; immutable Google ID | Inventory, RBAC and frontend regression suites | Accepted |
| Quick/guided onboarding and drafts | `workspace_onboarding.py`, `WorkspaceTenantOnboarding.tsx` | Creator ownership, Customer admin/platform admin, revision CAS | Draft, duplicate-ID, cancellation and integrated-journey tests | Accepted; expiry opt-in only |
| Capability diagnostics | `workspace_tenant_diagnostics.py` | Per-capability scope, active tenant, one no-retry read | Mock failure matrix plus recovered bounded live evidence | Accepted with live-evidence limits above |
| Credential/admin replacement and repair | `workspace_connection_replacement.py` | Customer admin, isolated candidates, immutable-ID equality, CAS | Rollback/cleanup/concurrency tests and integrated rotation | Accepted; no live rotation |
| Disable/resume | `workspace_tenant_lifecycle.py` | Customer admin, lifecycle revision, lease, pre-secret gate | Failure, idempotency, PostgreSQL and integrated-journey tests | Accepted; no live transition |
| Disconnect/reconnect | lifecycle and replacement services | Exact acknowledgement, durable owned cleanup, staged reconnect | Managed/external cleanup and integrated-journey tests | Accepted; Google-side revocation is manual |
| Connector-only removal | `workspace_tenant_removal.py`, `WorkspaceTenantRemoval.tsx` | Platform admin, reauth, digest plan, approval, final locks | Retention, drift, replay and PostgreSQL tests | Accepted; local-only |
| Connector + Organization removal | removal service, historical anchors | Separate typed scope; Customer-owned retained history | Historical preservation and integrated-journey tests | Accepted; Customer purge unavailable |
| Identity reservation/re-registration | onboarding and removal services | Original Customer, exact Google ID, revision and typed authorization | Cross-customer rejection, race and two re-registration paths | Accepted |
| Backup/recovery | removal retention contract and operator runbook | Recovery-verified backups plus global recovery lockdown | Isolated restore evidence and lockdown regression | Accepted with operator reconciliation limitation |

## Integrated journey

`test_workspace_tenant_lifecycle_integration.py` performs one coherent fictional journey: create a
draft, stage a managed credential, verify immutable identity, activate, reject a wrong-customer
rotation while preserving the active binding, rotate the credential and administrator, disable,
resume, disconnect, reconnect, remove connector-only, re-register, remove connector plus live
Organization, prove history/receipts survive and re-register through the reservation workflow.
Every transition asserts authoritative state before proceeding.

The existing focused suites separately cover invalid uploads, path/symlink resistance, promotion
commit failure, cleanup restart, inactive and cross-tenant access, stale revisions, duplicate
identity, abandoned leases, pending confirmations, manifest tampering, expiry, dependency drift,
approval replay and distinct two-person approval.

## Threat register

| Risk | Severity | Control and evidence | Residual risk / disposition |
|---|---|---|---|
| RBAC/IDOR or cross-Customer access | Critical | Server Customer ownership checks precede secret resolution; direct API tests | Broader MT-001 remains open; MT-002 paths accepted |
| Credential disclosure or unsafe deletion | Critical | Sanitized schemas/audit, private storage, explicit ownership, exact-reference cleanup | External secret lifecycle remains operator-owned |
| Path traversal, symlink or candidate substitution | Critical | Strict references, containment/no-follow checks, candidate/tenant/revision binding | Accepted |
| Duplicate Google identity or ownership transfer | Critical | Database uniqueness, reservation locks, original-Customer re-registration | Accepted |
| Stale/concurrent lifecycle changes | Critical | Row locks, revisions, leases, idempotency and PostgreSQL tests | Accepted |
| Removal tampering, drift or approval bypass | Critical | Short-lived digest manifest, reauth, exact confirmation, policy-bound approvals, final recompute | Accepted |
| Historical data loss or cross-Customer reassignment | Critical | Historical anchor and Customer-scoped authorization | Customer purge intentionally unavailable |
| Cleanup failure after commit | High | Durable receipt/job, truthful pending/failed state, restart retry | Manual intervention may be required; non-blocking |
| Restoring obsolete connectors from an old snapshot | Critical | `GOOGLE_WORKSPACE_RECOVERY_LOCKDOWN` blocks all Google client paths during reconciliation | Receipt comparison/reopening remain operator-controlled |
| Frontend stale tenant data | High | Abort/generation guards, route remount, selection/confirmation reset and browser tests | Accepted within tested workflows |
| Complete DWD or effective-permission assumptions | High | Evidence is revision- and probe-specific; UI/docs state limitations | No automatic grant inventory; non-blocking |

No unresolved release-blocking cross-tenant exposure, authorization bypass, secret disclosure,
identity transfer, historical loss, destructive-operation, concurrency or recovery finding remains
in MT-002 scope.

## PostgreSQL and failure recovery

PostgreSQL-specific suites exercise activation uniqueness, diagnostics claim locking, promotion
serialization, concurrent disable/resume, concurrent removal/idempotency and identity reservation
claims using real PostgreSQL behavior. The normal SQLite suite's PostgreSQL-only skips are reported
separately and are not counted as passes. The previous nullable outer-join `FOR UPDATE` defect is
covered by a direct regression.

Failure injection covers invalid/wrong-tenant candidates, failed commit, failed post-commit file
cleanup, abandoned resume leases, stale plans, dependency drift, repeated execution and missing or
unsafe files. A database commit is never described as successful secret cleanup, and a Google
outcome is never inferred from local audit data.

## Historical ownership and recovery limitations

Both approved removal variants preserve the Customer, audit provenance, sanitized mutation
history, business history and immutable identity reservation. Organization removal makes the live
Organization absent and binds retained records to a durable Customer-owned historical anchor.

Backups retain data until the operator's external retention policy expires. WGASuite neither
automatically erases backups nor automatically reconciles post-snapshot removals. The enforced
recovery lockdown prevents restored credentials from becoming operational while the documented
receipt/reservation reconciliation is performed.

## Candidate release gates

- Backend: 694 passed, four PostgreSQL-only tests skipped in the SQLite run; the same four passed
  separately against disposable PostgreSQL. One upstream Starlette/httpx deprecation warning
  remains non-blocking.
- Frontend: 242 passed; ESLint, TypeScript typecheck and production Vite build passed.
- Chrome/Playwright: 60 passed and 15 intentional project-specific skips at 1440x1000, 1280x800
  and 390x844. All three themes and both densities are represented. Route, authentication,
  tenant-switch, replacement, lifecycle and removal flows had no accessibility, console, network,
  clipping or horizontal-overflow failures; every intercepted write remained rejected.
- Security/dependencies: both npm audits reported zero vulnerabilities. Focused secret-pattern,
  sensitive-data, generated-artifact and diff reviews passed.
- Data/migrations: isolated `0023 -> 0024 -> 0023 -> 0024` passed. A fresh restricted PostgreSQL
  backup restored at `0024` with 33 public tables. The restricted credential archive recovered all
  five files with an aggregate checksum match.
- Integration: isolated Docker/API smoke passed from an empty database through migration `0024`.
  The parity validator remained deterministic at 709 capabilities.

## Release decision

Decision: **accepted with documented non-blocking limitations**, subject to the final candidate
revision passing the complete backend, PostgreSQL, frontend, dependency, parity, isolated smoke,
migration, backup-restore and Chrome release gates and protected CI. This decision applies to the
MT-002 lifecycle epic, not to production readiness of the whole WGASuite application or completion
of MT-001.
