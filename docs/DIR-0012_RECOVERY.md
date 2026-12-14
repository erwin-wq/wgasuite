# DIR-001.2 recovery checkpoint

- Branch: `feature/dir-0012-user-alias-lifecycle`
- Baseline: `f9bc9b0187624e2fdb6dc036127495293404207a`
- Asana task: `1221501287232710`
- Backend checkpoint: `b547f83` (`feat: add guarded user alias backend`).
- Completed: baseline and official API review; confirmation-table extension; authoritative alias
  inventory; guarded add/remove service; immutable-ID targeting; verified-domain, protected-user,
  collision, deleted-user, quota, state-fingerprint, atomic confirmation, no-retry and bounded
  reconciliation controls; responsive alias-management UI; immutable-ID refresh; tenant-switch
  cancellation; frontend and PostgreSQL concurrency regression coverage.
- Current validation: 54 focused SQLite backend tests pass, one disposable-PostgreSQL-only test is
  skipped without its opt-in URL, and 23 focused frontend tests pass. Ruff, frontend lint and
  TypeScript compilation pass.
- Migration: `0027_google_user_alias_lifecycle` added but not applied to persistent PostgreSQL.
- Live boundary: no Google Workspace write was performed or authorized.
- Next action: commit the frontend/concurrency checkpoint, update documentation and parity evidence,
  then complete PostgreSQL, migration, full-suite, browser, Docker and release gates.
