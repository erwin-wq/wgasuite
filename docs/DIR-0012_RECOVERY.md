# DIR-001.2 recovery checkpoint

- Branch: `feature/dir-0012-user-alias-lifecycle`
- Baseline: `f9bc9b0187624e2fdb6dc036127495293404207a`
- Asana task: `1221501287232710`
- Completed: baseline and official API review; confirmation-table extension; authoritative alias
  inventory; guarded add/remove service; immutable-ID targeting; verified-domain, protected-user,
  collision, deleted-user, quota, state-fingerprint, atomic confirmation, no-retry and bounded
  reconciliation controls; focused backend tests.
- Current validation: 53 focused user creation/update/alias tests pass; Ruff and compilation pass.
- Migration: `0027_google_user_alias_lifecycle` added but not applied to persistent PostgreSQL.
- Live boundary: no Google Workspace write was performed or authorized.
- Next action: add frontend alias management, integrated API tests, PostgreSQL concurrency coverage,
  documentation/parity updates and complete release gates.
