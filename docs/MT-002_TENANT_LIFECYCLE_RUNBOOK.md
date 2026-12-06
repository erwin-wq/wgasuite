# Workspace tenant lifecycle operator runbook

This runbook covers local WGASuite tenant onboarding, diagnostics, connection replacement,
lifecycle control and permanent local removal. None of these workflows edits Google Cloud IAM,
Domain-Wide Delegation (DWD), service-account keys, or Google Workspace resources unless an
explicit domain workflow separately says so.

## Before connecting a tenant

1. Create or select the authorized Customer and Organization.
2. In Google Cloud, enable the Admin SDK, create a dedicated service account and enable DWD.
3. In Google Admin, authorize the service account's numeric OAuth client ID for only the scopes
   selected in WGASuite's backend-owned capability manifest.
4. Choose an active delegated administrator with the required privileges.
5. Prefer a managed credential upload. An external-file reference remains operator-owned and is
   never deleted by WGASuite.
6. Complete the guided or quick draft, verify the authoritative immutable Google Customer ID, and
   activate. A primary domain or email suffix is never accepted as tenant identity.

Drafts are creator-owned, resumable and revision-checked. Cancelling removes only a managed
candidate owned by that draft. Automatic expiry is disabled unless an owner-approved deployment
setting enables it.

## Diagnose and repair

The tenant dashboard loads persisted local evidence and never calls Google automatically. Run an
individual capability check only when its documented scope is authorized. A successful check
proves only the listed request and revision. Gmail has no safe generic diagnostic.

For degraded or failed connections, prepare **Replace or repair**. The active binding remains in
service until the isolated candidate verifies the same immutable customer and all required
historical read capabilities, then passes atomic promotion. Never revoke the old key before the
new binding is authoritatively active.

## Rotate credentials or change the delegated administrator

1. Prepare a customer-admin-owned candidate.
2. Stage the new managed credential or external reference and/or delegated administrator.
3. Verify the exact immutable customer and required capabilities.
4. Review the comparison, then promote using the current connector revision.
5. Resolve any local managed-secret cleanup job.
6. Separately review and, when safe, revoke the obsolete Google Cloud key and DWD entry.

Failed verification or promotion preserves the prior binding. External material is never removed.

## Disable, resume, disconnect and reconnect

- **Disable** is local and reversible. It preserves the binding but blocks ordinary Workspace
  clients before credential resolution.
- **Resume** performs one no-retry read-only identity check. A mismatch or interrupted check leaves
  the tenant disabled.
- **Disconnect** is local. It clears the active binding, invalidates pending mutation
  confirmations and deletes only an exclusively owned managed file through durable post-commit
  cleanup. It does not revoke a Google key or DWD grant.
- **Reconnect** uses a fresh staged candidate and must match the retained immutable customer.

After disconnect, manually review Google Cloud keys, DWD grants and external secret consumers.
Do not remove shared Google-side authorization merely because WGASuite disconnected locally.

## Permanent local removal

Only a disconnected, quiescent tenant can be planned. Create fresh recovery-verified PostgreSQL
and credential backups, then generate a server plan. Review the exact variant, dependency counts,
identity reservation, database/installation identity, expiry and digest. Reauthenticate, type the
exact confirmation and satisfy the configured one- or two-person approval policy.

- **Connector only** deletes the local connector aggregate and retains the live Organization.
- **Connector and Organization** deletes the live Organization only after binding historical
  assessments, assets, findings, DREAD scores and scan history to a Customer-owned historical
  anchor.

Both variants retain the Customer, audit provenance, sanitized mutation evidence, removal receipt
and immutable identity reservation. Unknown dependencies, active work, candidates, pending
confirmations, shared credentials, unresolved cleanup or manifest drift block execution. Removal
never calls Google and never erases backups.

Re-registration requires fresh credentials, a fresh authoritative read-only identity check, the
original Customer, current reservation revision and exact platform-admin authorization. It never
restores old credentials, confirmations or capability assumptions.

## Cleanup and interrupted-operation recovery

Cleanup jobs are exact-reference, ownership-aware, idempotent and durable. A failed job is not
reported as completed; investigate the safe error and retry from the tenant or removal receipt.
Never delete a credential directory recursively. Expired lifecycle leases are failed before a new
operation starts. Repeated idempotency keys return the authoritative prior result.

## Backup restoration and removal reconciliation

An old database snapshot cannot prove removals executed after that snapshot. Restored environments
must therefore start with:

```text
GOOGLE_WORKSPACE_RECOVERY_LOCKDOWN=true
```

While enabled, all Google client construction—including ordinary reads and writes, onboarding
verification, candidate verification, diagnostics and resume—fails closed before credential use.
Keep the restored environment isolated and unavailable to ordinary operators while you:

1. verify database and credential-backup integrity;
2. compare externally retained removal receipts with the restored connector inventory;
3. reconcile immutable identity reservations and historical Organization anchors;
4. disconnect or otherwise quarantine obsolete restored connectors;
5. verify that no obsolete managed or external credential can become operational;
6. document an authorized reconciliation decision for every discrepancy; and
7. explicitly set `GOOGLE_WORKSPACE_RECOVERY_LOCKDOWN=false` and restart only after approval.

The lockdown is technically enforced, but receipt retention outside the restored snapshot,
discrepancy review and the final reopening decision remain operator responsibilities. Automatic
post-snapshot removal reconciliation and backup erasure are not implemented.

Do not use destructive Alembic downgrade paths to remove historical ownership records. Restore or
upgrade into an isolated environment and reconcile forward.
