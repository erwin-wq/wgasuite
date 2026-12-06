# MT-002.6-B recovery checkpoint

This file records the recoverable implementation state for permanent local tenant removal.

## Baseline and scope

- Baseline: `4a4c46b9a5d222abb406486e5ca02b5449ecc159` (MT-002.6-A)
- Feature branch: `feature/mt-0026b-permanent-tenant-removal`
- Migration: additive revision `0024_tenant_removal`
- Google Workspace writes: none; permanent removal is local-only
- Persistent database and credential volume: unchanged during implementation validation

## Completed checkpoints

- A: dependency inventory and owner-approved retention architecture
- B: historical ownership anchors, immutable identity reservations, additive migration
- C: server-generated manifests, backup evidence, reauthentication, typed confirmation, and configurable approval policy
- D: transactional allowlisted removal, durable receipts, post-commit credential cleanup, and idempotent execution
- E: operator danger-zone UI and controlled re-registration authorization

## Validation recovered or completed

- Migration `0023 -> 0024 -> 0023 -> 0024` passed on fresh PostgreSQL.
- Migration `0023 -> 0024` passed on an isolated restored copy of the development database.
- Focused removal and onboarding backend tests passed.
- Actual PostgreSQL concurrent execution/idempotency test passed.
- Focused tenant-removal/onboarding/dashboard frontend tests and production build passed.

## Remaining release work

- Complete security and cross-tenant regression coverage.
- Run full backend/frontend, audit, parity, isolated smoke, and browser QA gates.
- Publish through protected GitHub CI, deploy migration non-destructively, and reconcile Asana.

Backup restoration remains a documented operator reconciliation boundary: restoring an older database
cannot prove removals performed after that snapshot. Operators must compare authoritative removal
receipts retained outside the restored snapshot before enabling connector operations.
